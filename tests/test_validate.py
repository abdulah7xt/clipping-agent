import copy
import json
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from clipagent.brief import load_brief
from clipagent.config import PROJECT_ROOT, load_settings
from clipagent.pipeline import run_campaign
from clipagent.validate import render_markdown, validate_campaign, validate_clip
from conftest import base_brief_data


@pytest.fixture(scope="module")
def validated_campaign(tmp_path_factory, synthetic_video: Path, demo_logo: Path):
    root = tmp_path_factory.mktemp("validated")
    settings = load_settings(
        env={"CLIPAGENT_DATA_DIR": str(root / "data"), "CLIPAGENT_OUT_DIR": str(root / "out")},
        project_root=PROJECT_ROOT,
        use_dotenv=False,
    )
    campaign_dir = root / "campaign"
    (campaign_dir / "footage").mkdir(parents=True)
    (campaign_dir / "assets").mkdir()
    shutil.copyfile(synthetic_video, campaign_dir / "footage" / "demo.mp4")
    shutil.copyfile(demo_logo, campaign_dir / "assets" / "logo.png")
    brief_path = campaign_dir / "brief.yaml"
    brief_path.write_text(yaml.safe_dump(base_brief_data("validated-camp"), sort_keys=False), encoding="utf-8")
    brief = load_brief(brief_path)
    run = run_campaign(settings, brief, brief_path, use_llm=False)
    out_dir = Path(run["out_dir"])
    meta = json.loads((out_dir / "clips" / "clip-01" / "clip.json").read_text(encoding="utf-8"))
    report = json.loads((out_dir / "validation_report.json").read_text(encoding="utf-8"))
    return SimpleNamespace(
        settings=settings,
        brief=brief,
        brief_path=brief_path,
        campaign_dir=campaign_dir,
        out_dir=out_dir,
        meta=meta,
        result=run,
        report=report,
    )


def _validate(camp, meta):
    return validate_clip(camp.settings, camp.brief, camp.campaign_dir, camp.out_dir, meta)


def _check(result, check_id):
    matches = [chk for chk in result["checks"] if chk["id"] == check_id]
    assert len(matches) == 1, [chk["id"] for chk in result["checks"]]
    return matches[0]


def test_pipeline_produces_valid_clips(validated_campaign) -> None:
    camp = validated_campaign
    report = camp.report
    assert report["valid"] is True
    assert report["clip_count"] == 2 and report["valid_clips"] == 2
    assert report["summary"]["failed"] == 0
    gate_checks = [chk for clip in report["clips"] for chk in clip["checks"] if chk["id"] == "quality.assessment"]
    assert gate_checks and all(chk["status"] in {"pass", "warn"} for chk in gate_checks)
    other_checks = [chk for clip in report["clips"] for chk in clip["checks"] if chk["id"] != "quality.assessment"]
    assert all(chk["status"] == "pass" for chk in other_checks)
    assert report["brief"]["campaign_id"] == "validated-camp"
    assert len(report["clips"]) == 2
    first_ids = [chk["id"] for chk in report["clips"][0]["checks"]]
    for expected in (
        "media.file", "media.probe", "media.dimensions", "media.duration", "media.codec", "media.fps",
        "provenance.authorization", "provenance.source_file", "provenance.window",
        "branding.logo", "subtitles.burned", "caption.present", "caption.length",
        "caption.hashtag_count", "caption.mandatory_phrases", "caption.required_hashtags",
        "caption.required_mentions",
    ):
        assert expected in first_ids
    state = json.loads((camp.out_dir / "state.json").read_text(encoding="utf-8"))
    assert state["clips"]["clip-01"]["status"] == "validated"
    assert state["clips"]["clip-02"]["status"] == "validated"


def test_pipeline_selection_windows_are_in_range_and_non_overlapping(validated_campaign) -> None:
    camp = validated_campaign
    windows = []
    for clip_id in ("clip-01", "clip-02"):
        meta = json.loads((camp.out_dir / "clips" / clip_id / "clip.json").read_text(encoding="utf-8"))
        src = meta["source"]
        assert src["start"] >= 0
        assert src["end"] <= 36.0
        assert 3.0 <= src["window_duration"] <= 4.0
        assert 3.0 - 0.25 <= meta["media"]["duration"] <= 4.0 + 0.25
        assert meta["caption"]["source"] == "template"
        assert meta["render"]["subtitles_applied"] is True
        assert meta["render"]["logo_applied"] is True
        windows.append((src["start"], src["end"]))
    windows.sort()
    assert windows[0][1] <= windows[1][0] + 1e-6


def test_subtitle_validation_is_recorded(validated_campaign) -> None:
    validation = validated_campaign.meta["render"].get("subtitle_validation")
    assert validation is not None
    # Caption-derived cues validate as cues, but are never word-aligned.
    assert validation["cue_validation"] in {"PASS", "PARTIAL"}
    assert validation["word_level_alignment"] == "NOT_ASSESSED"
    assert validation["word_timestamps_available"] is False


def test_report_files_written_json_and_markdown(validated_campaign) -> None:
    camp = validated_campaign
    md = (camp.out_dir / "validation_report.md").read_text(encoding="utf-8")
    assert "# Validation report — validated-camp" in md
    assert "**Overall result:** **PASS**" in md
    assert "## clip-01 — PASS" in md
    assert "quality.assessment" in md
    assert "Audience:** geographies: US; demographics: 18-34" in md
    assert json.loads((camp.out_dir / "validation_report.json").read_text(encoding="utf-8"))["valid"] is True


def test_missing_mandatory_phrase_fails_with_actionable_fix(validated_campaign) -> None:
    camp = validated_campaign
    meta = copy.deepcopy(camp.meta)
    meta["caption"]["text"] = "Just a plain caption #TestTag #SecondTag @test_brand"
    result = _validate(camp, meta)
    assert result["valid"] is False
    chk = _check(result, "caption.mandatory_phrases")
    assert chk["status"] == "fail"
    assert "Built for creators" in chk["message"]
    assert "verbatim" in chk["fix"] and "Built for creators" in chk["fix"]
    assert chk["details"]["missing"] == ["Built for creators"]


def test_missing_hashtags_mentions_and_hashtag_limit(validated_campaign) -> None:
    camp = validated_campaign
    many_tags = " ".join(f"#tag{i}" for i in range(30))
    meta = copy.deepcopy(camp.meta)
    meta["caption"]["text"] = f"Built for creators #TestTag {many_tags}"
    result = _validate(camp, meta)
    missing_tag = _check(result, "caption.required_hashtags")
    assert missing_tag["status"] == "fail"
    assert "#SecondTag" in missing_tag["message"] and "#SecondTag" in missing_tag["fix"]
    count = _check(result, "caption.hashtag_count")
    assert count["status"] == "fail"
    assert "31" in count["message"] and "30" in count["fix"]

    mention = _check(result, "caption.required_mentions")
    assert mention["status"] == "fail"
    assert "@test_brand" in mention["message"] and "@test_brand" in mention["fix"]


def test_caption_length_limit_fails(validated_campaign) -> None:
    camp = validated_campaign
    meta = copy.deepcopy(camp.meta)
    meta["caption"]["text"] = "Built for creators. " + ("long " * 120)
    length = _check(_validate(camp, meta), "caption.length")
    assert length["status"] == "fail"
    assert "400" in length["message"] and "400" in length["fix"]
    assert length["details"]["limit"] == 400


def test_dimension_mismatch_fails_against_brief_target(validated_campaign) -> None:
    camp = validated_campaign
    brief = camp.brief.model_copy(deep=True)
    brief.export.width = 300
    result = validate_clip(camp.settings, brief, camp.campaign_dir, camp.out_dir, copy.deepcopy(camp.meta))
    dims = _check(result, "media.dimensions")
    assert dims["status"] == "fail"
    assert "270x480" in dims["message"] and "300x480" in dims["message"]
    assert "300x480" in dims["fix"]
    assert dims["details"] == {"actual": "270x480", "expected": "300x480"}
    assert result["valid"] is False


def test_duration_out_of_range_fails(validated_campaign) -> None:
    camp = validated_campaign
    brief = camp.brief.model_copy(deep=True)
    brief.duration.min_seconds = 1
    brief.duration.max_seconds = 2
    result = validate_clip(camp.settings, brief, camp.campaign_dir, camp.out_dir, copy.deepcopy(camp.meta))
    duration = _check(result, "media.duration")
    assert duration["status"] == "fail"
    assert "outside" in duration["message"]
    assert "between 1s and 2s" in duration["fix"]
    assert duration["details"]["duration"] > 2.0


def test_logo_required_but_not_applied_fails(validated_campaign) -> None:
    camp = validated_campaign
    meta = copy.deepcopy(camp.meta)
    meta["render"]["logo_applied"] = False
    meta["render"]["logo_asset"] = None
    meta["render"]["logo_error"] = "logo asset not found: assets/logo.png"
    chk = _check(_validate(camp, meta), "branding.logo")
    assert chk["status"] == "fail"
    assert "logo asset not found" in chk["message"]
    assert "assets/logo.png" in chk["fix"] and "re-render" in chk["fix"]
    assert chk["details"]["applied"] is False

    brief = camp.brief.model_copy(deep=True)
    brief.logo.required = False
    optional = _check(validate_clip(camp.settings, brief, camp.campaign_dir, camp.out_dir, meta), "branding.logo")
    assert optional["status"] == "pass"
    assert "not required" in optional["message"]


def test_subtitles_required_but_missing_fails(validated_campaign) -> None:
    camp = validated_campaign
    meta = copy.deepcopy(camp.meta)
    meta["render"]["subtitles_applied"] = False
    meta["render"]["subtitle_cues"] = 0
    chk = _check(_validate(camp, meta), "subtitles.burned")
    assert chk["status"] == "fail"
    assert "none were burned" in chk["message"]
    assert "re-render" in chk["fix"]

    brief = camp.brief.model_copy(deep=True)
    brief.subtitles_enabled = False
    assert _check(validate_clip(camp.settings, brief, camp.campaign_dir, camp.out_dir, meta), "subtitles.burned")["status"] == "pass"


def test_source_missing_tampered_or_outside_allowed_dirs_fails(validated_campaign, tmp_path: Path) -> None:
    camp = validated_campaign
    meta = copy.deepcopy(camp.meta)
    missing = copy.deepcopy(meta)
    missing["source"]["path"] = str(tmp_path / "gone.mp4")
    res_missing = _validate(camp, missing)
    chk_missing = _check(res_missing, "provenance.source_file")
    assert chk_missing["status"] == "fail" and "missing" in chk_missing["message"]
    assert res_missing["valid"] is False

    (tmp_path / "footage").mkdir()
    source = tmp_path / "footage" / "new.mp4"
    source.write_bytes(b"new unauthorized content")
    tampered = copy.deepcopy(meta)
    tampered["source"]["path"] = str(source)
    tampered["source"]["sha256"] = "0" * 64
    for allowed in (["footage"], ["other"]):
        brief = camp.brief.model_copy(deep=True)
        brief.footage.allowed_dirs = allowed
        chk = _check(validate_clip(camp.settings, brief, tmp_path, camp.out_dir, tampered), "provenance.source_file")
        assert chk["status"] == "fail"
        assert chk["details"]["sha256_matches"] is False
        if allowed == ["footage"]:
            assert "changed since ingestion" in chk["message"]
            assert chk["details"]["inside_allowed_dirs"] is True
        else:
            assert "outside the brief's allowed_dirs" in chk["message"]
            assert chk["details"]["inside_allowed_dirs"] is False
        assert "re-run" in chk["fix"]


def test_unconfirmed_authorization_fails(validated_campaign) -> None:
    camp = validated_campaign
    brief = camp.brief.model_copy(deep=True)
    brief.footage.authorization.confirmed = False
    result = validate_clip(camp.settings, brief, camp.campaign_dir, camp.out_dir, copy.deepcopy(camp.meta))
    chk = _check(result, "provenance.authorization")
    assert chk["status"] == "fail"
    assert "not confirmed" in chk["message"]
    assert "confirmed: true" in chk["fix"]
    assert result["valid"] is False


def test_missing_rendered_file_fails_without_crashing(validated_campaign, tmp_path: Path) -> None:
    camp = validated_campaign
    meta = copy.deepcopy(camp.meta)
    meta["media"]["path"] = "clips/nope/clip.mp4"
    result = _validate(camp, meta)
    assert result["valid"] is False
    assert _check(result, "media.file")["status"] == "fail"
    assert _check(result, "media.probe")["status"] == "fail"
    assert "Re-render" in _check(result, "media.file")["fix"]
    ids = [chk["id"] for chk in result["checks"]]
    assert "media.dimensions" not in ids and "media.duration" not in ids
    assert "caption.mandatory_phrases" in ids  # caption checks still run


def test_markdown_report_explains_failures_and_fixes(validated_campaign) -> None:
    camp = validated_campaign
    bad = copy.deepcopy(camp.meta)
    bad["caption"]["text"] = "Missing everything"
    bad["render"]["logo_applied"] = False
    report = validate_campaign(camp.settings, camp.brief, camp.campaign_dir, camp.out_dir, clip_metas=[bad])
    assert report["valid"] is False
    assert report["summary"]["failed"] >= 3
    md = render_markdown(report)
    assert "## clip-01 — FAIL" in md
    assert "### Failures and fixes" in md
    assert "`caption.mandatory_phrases`" in md
    assert "**Fix:**" in md
    assert "Built for creators" in md
    assert "assets/logo.png" in md
    global_ids = [chk["id"] for chk in report["global_checks"]]
    assert "campaign.clips" in global_ids and "campaign.ingest_manifest" in global_ids


def test_missing_clip_json_and_manifest_are_reported(validated_campaign, tmp_path: Path) -> None:
    camp = validated_campaign
    fake_out = tmp_path / "out"
    (fake_out / "clips" / "clip-01").mkdir(parents=True)
    report = validate_campaign(camp.settings, camp.brief, camp.campaign_dir, fake_out)
    assert report["valid"] is False
    clip = report["clips"][0]
    assert clip["valid"] is False
    assert clip["checks"][0]["id"] == "clip.metadata"
    assert "clip.json" in clip["checks"][0]["message"]
    manifest = next(chk for chk in report["global_checks"] if chk["id"] == "campaign.ingest_manifest")
    assert manifest["status"] == "fail" and "missing" in manifest["message"]

def test_banned_phrase_check_flags_player_hooks(validated_campaign) -> None:
    camp = validated_campaign
    brief = camp.brief.model_copy(deep=True)
    brief.banned_phrases = ["robux"]
    meta = copy.deepcopy(camp.meta)
    ok = _check(validate_clip(camp.settings, brief, camp.campaign_dir, camp.out_dir, meta), "caption.banned_phrases")
    assert ok["status"] == "pass"

    meta["caption"]["text"] += " Free robux for players!"
    result = validate_clip(camp.settings, brief, camp.campaign_dir, camp.out_dir, meta)
    chk = _check(result, "caption.banned_phrases")
    assert chk["status"] == "fail"
    assert "robux" in chk["message"] and "banned" in chk["message"].lower()
    assert result["valid"] is False


def test_onscreen_text_check_requires_burned_subtitles(validated_campaign) -> None:
    camp = validated_campaign
    # The pipeline records the actual burned subtitle text.
    assert camp.meta["render"]["subtitle_text"]
    brief = camp.brief.model_copy(deep=True)
    brief.onscreen_phrases = ["ForgeGUI MCP"]

    meta = copy.deepcopy(camp.meta)
    missing = _check(validate_clip(camp.settings, brief, camp.campaign_dir, camp.out_dir, meta), "subtitles.required_text")
    assert missing["status"] == "fail"
    assert "ForgeGUI MCP" in missing["message"]

    meta["render"]["subtitle_text"] = "Clips about ForgeGUI MCP for Roblox developers."
    present = _check(validate_clip(camp.settings, brief, camp.campaign_dir, camp.out_dir, meta), "subtitles.required_text")
    assert present["status"] == "pass"
    assert "not OCR-verified" in present["message"]

    brief.subtitles_enabled = False
    disabled = _check(validate_clip(camp.settings, brief, camp.campaign_dir, camp.out_dir, meta), "subtitles.required_text")
    assert disabled["status"] == "fail"
    assert "subtitles are disabled" in disabled["message"]

def test_music_check_reports_configured_track(validated_campaign) -> None:
    camp = validated_campaign
    plain = _check(_validate(camp, copy.deepcopy(camp.meta)), "media.music")
    assert plain["status"] == "pass" and "No separate music track" in plain["message"]

    brief = camp.brief.model_copy(deep=True)
    brief.audio.music = "music/track.mp3"
    meta = copy.deepcopy(camp.meta)
    meta["render"].update(
        {"music_configured": True, "music_applied": False, "music_error": "music asset not found: music/track.mp3"}
    )
    failed = _check(validate_clip(camp.settings, brief, camp.campaign_dir, camp.out_dir, meta), "media.music")
    assert failed["status"] == "fail"
    assert "not applied" in failed["message"] and "music/track.mp3" in failed["message"]

    meta["render"].update({"music_applied": True, "music_volume": 0.25, "audio_normalized": True})
    passed = _check(validate_clip(camp.settings, brief, camp.campaign_dir, camp.out_dir, meta), "media.music")
    assert passed["status"] == "pass" and "normalized" in passed["message"]


def test_campaign_required_assets_includes_a_missing_music_file(validated_campaign) -> None:
    camp = validated_campaign
    brief = camp.brief.model_copy(deep=True)
    brief.audio.music = "music/missing.mp3"
    report = validate_campaign(camp.settings, brief, camp.campaign_dir, camp.out_dir)
    chk = next(c for c in report["global_checks"] if c["id"] == "campaign.required_assets")
    assert chk["status"] == "fail"
    assert "music asset music/missing.mp3" in chk["message"]


def test_variations_render_distinct_clips_that_inherit_campaign_rules(render_campaign) -> None:
    def mutate(data: dict) -> None:
        data["selection"]["clip_count"] = 1
        data["selection"]["variations"] = 2

    camp = render_campaign(mutate=mutate)
    result = camp["result"]
    assert result["variations"] == 2
    assert result["rendered_clips"] == 2
    assert len(result["clips"]) == 2
    metas = []
    for clip in result["clips"]:
        assert clip["valid"] is True
        assert clip["logo"] is True
        meta = json.loads(
            (camp["out_dir"] / "clips" / clip["clip_id"] / "clip.json").read_text(encoding="utf-8")
        )
        metas.append(meta)
        # Every variation inherits the campaign's branding and caption rules.
        assert meta["render"]["logo_applied"] is True
        assert "Built for creators" in meta["caption"]["text"]
        assert "#TestTag" in meta["caption"]["text"] and "@test_brand" in meta["caption"]["text"]
        assert meta["selection"]["variations"] == 2
        assert meta["selection"]["window_index"] == 1
    # The variations are genuinely different: different caption, shifted window.
    assert metas[0]["caption"]["text"] != metas[1]["caption"]["text"]
    assert metas[0]["source"]["start"] != metas[1]["source"]["start"]
    assert [m["selection"]["variation"] for m in metas] == [1, 2]
