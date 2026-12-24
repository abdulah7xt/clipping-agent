"""Integrated offline review workstation tests (previews, ratings, timeline, evaluators)."""

from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path

from clipagent.editorial_package import (
    EDITORIAL_FIELDS,
    prepare_evaluation_package,
    timeline_for_clip,
    validate_timeline,
)
from clipagent.editorial_ratings import save_editorial_ratings
from clipagent.external_eval import save_external_evaluation
from clipagent.framing_previews import (
    MODES,
    build_framing_previews,
    current_framing_previews,
    ensure_framing_previews,
)
from clipagent.review import build_review_html, write_review_page
from clipagent.review_session import save_review_session


def _ids(part):
    return part["settings"], part["brief"], part["brief_path"], part["out_dir"]


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _report(clip_id: str, digest: str, evaluator: str, verdict: str = "REVISE") -> dict:
    return {
        "evaluator": evaluator,
        "evaluated_at": "2026-12-23",
        "clip_id": clip_id,
        "clip_sha256": digest,
        "hook_assessment": "hook text matches the opening scene",
        "story_and_pacing": "tight opening, slower middle",
        "audio_and_music": "music fits the scene balance",
        "framing": "subject remains visible inside the crop",
        "timestamped_findings": [
            {"timestamp": 0.5, "finding": "opening frame", "severity": "info"},
        ],
        "suggested_changes": ["consider a faster middle"],
        "confidence": "medium",
        "overall_verdict": verdict,
    }


def _ratings_collection(campaign_id: str, template: dict, *, stale: bool = False) -> dict:
    payload = copy.deepcopy(template)
    payload["campaign_id"] = campaign_id
    for clip in payload["clips"]:
        clip["reviewer"] = "Acceptance fixture (not a human owner rating)"
        clip["reviewed_at"] = "2026-12-23"
        clip["ratings"] = {name: 3 for name in EDITORIAL_FIELDS}
        clip["overall_decision"] = "REVISE"
        clip["timestamped_observations"] = [
            {"timestamp": 1.0, "observation": "fixture observation"}
        ]
        if stale:
            clip["clip_sha256"] = "0" * 64
    return payload


def test_previews_reuse_current_and_reject_stale_or_unsafe_paths(render_campaign):
    settings, brief, _brief_path, out_dir = _ids(
        render_campaign(mutate=lambda data: data["selection"].update(clip_count=1))
    )
    original = _sha256(out_dir / "clips" / "clip-01" / "clip.mp4")
    first = ensure_framing_previews(settings, brief, clip_ids=["clip-01"])
    second = ensure_framing_previews(settings, brief, clip_ids=["clip-01"])
    assert first == second
    assert len(list((out_dir / "framing-previews").glob("*/manifest.json"))) == 1
    state = current_framing_previews(out_dir, "clip-01", original)
    assert state["status"] == "CURRENT"
    assert all(state["previews"][mode]["status"] == "OK" for mode in MODES)

    # A manifest describing a previous clip hash is STALE, never reused or shown as current.
    manifest_path = first / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    entry = manifest["clips"][0]
    good_path = entry["previews"]["crop"]["path"]
    entry["original_clip_sha256"] = "0" * 64
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    stale = current_framing_previews(out_dir, "clip-01", original)
    assert stale["status"] == "STALE"
    assert "previous clip hash" in stale["reason"]
    rebuilt = ensure_framing_previews(settings, brief, clip_ids=["clip-01"])
    assert rebuilt != first
    assert current_framing_previews(out_dir, "clip-01", original)["status"] == "CURRENT"
    assert _sha256(out_dir / "clips" / "clip-01" / "clip.mp4") == original

    # Path traversal or absolute paths in a manifest must never be embedded.
    manifest = json.loads((rebuilt / "manifest.json").read_text(encoding="utf-8"))
    entry = manifest["clips"][0]
    entry["previews"]["crop"]["path"] = "../../outside.mp4"
    entry["previews"]["blur_pad"]["path"] = str(out_dir / "outer.mp4")
    (rebuilt / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    unsafe = current_framing_previews(out_dir, "clip-01", original)
    assert unsafe["status"] == "CURRENT"  # entry hash is current, but unsafe modes are invalid
    assert unsafe["previews"]["crop"]["status"] == "INVALID"
    assert unsafe["previews"]["blur_pad"]["status"] == "INVALID"
    assert "url" not in unsafe["previews"]["crop"]
    assert good_path.endswith("crop.mp4")


def test_review_page_integrates_all_current_workstation_evidence(monkeypatch, tmp_path, render_campaign):
    _isolate(monkeypatch, tmp_path)
    settings, brief, brief_path, out_dir = _ids(
        render_campaign(mutate=lambda data: data["selection"].update(clip_count=1))
    )
    digest = _sha256(out_dir / "clips" / "clip-01" / "clip.mp4")
    state_before = (out_dir / "state.json").read_bytes()
    selection_before = (out_dir / "selection.json").read_bytes()

    package = prepare_evaluation_package(settings, brief, clip_ids=["clip-01"])
    previews = ensure_framing_previews(settings, brief, clip_ids=["clip-01"])
    save_external_evaluation(out_dir, _report("clip-01", digest, "Retensis", "KEEP"))
    kabo = _report("clip-01", digest, "Kabo", "REJECT")
    kabo.update(
        hook_assessment="differs sharply on the promised opening",
        story_and_pacing="rapid cuts throughout",
        audio_and_music="original sound dominates",
        framing="head partly cropped at edges",
    )
    save_external_evaluation(out_dir, kabo)
    save_review_session(
        out_dir,
        {
            "schema_version": 1,
            "campaign_id": brief.campaign_id,
            "reviewer": "Acceptance Reviewer",
            "clips": [
                {
                    "clip_id": "clip-01",
                    "clip_sha256": digest,
                    "decision": "KEEP",
                    "notes": "opening reads clearly on desktop playback",
                }
            ],
        },
    )
    template = json.loads((package / "rating-template.json").read_text(encoding="utf-8"))
    save_editorial_ratings(out_dir, _ratings_collection(brief.campaign_id, template))

    html = build_review_html(settings, brief, out_dir, brief_arg=str(brief_path))
    assert "Overall validation: <strong class=\"pass\">PASS</strong>" in html
    assert "Current media check:" in html and "CURRENT" in html
    assert "Re-probed current file: 270x480" in html
    assert "Timeline validated against current clip hash" in html
    assert "clip_start" in html and "subtitle_cue_start" in html
    assert "Timeline evidence INVALID" not in html
    assert "Comparative framing previews (drafts only)" in html
    assert f'Package: <code>{previews.relative_to(out_dir).as_posix()}</code>' in html
    for mode in MODES:
        assert f'data-preview-mode="{mode}"' in html
        assert f'framing-previews/' in html
    assert "Local evaluation package:" in html and ">CURRENT</span>" in html
    assert "package README" in html and "package timeline" in html and "package storyboard" in html
    assert "retensis template" in html and "second-opinion template" in html
    assert "Imported report identities" in html
    assert "Retensis" in html and "Kabo" in html
    assert "Comparison: Kabo vs Retensis" in html
    assert "conflict: True" in html
    assert "ADVISORY_DIVERGENCE" in html
    assert "Fields to inspect manually: hook_assessment" in html
    assert "Lexical overlap (advisory)" in html and "advisory only" in html
    assert "Imported reports for clips that are not in the current campaign" not in html
    assert 'id="saved-reviews"' in html and "Acceptance Reviewer" in html
    assert "opening reads clearly on desktop playback" in html
    assert 'id="saved-editorial-ratings"' in html
    assert "Acceptance fixture (not a human owner rating)" in html
    assert "HUMAN RATINGS ONLY" in html
    assert 'id="download-review"' in html
    assert "<script src" not in html
    assert "http://" not in html and "https://" not in html
    assert (out_dir / "state.json").read_bytes() == state_before
    assert (out_dir / "selection.json").read_bytes() == selection_before
    assert not (out_dir / "publish_log.json").exists()


def test_review_page_marks_stale_and_tampered_evidence(monkeypatch, tmp_path, render_campaign):
    _isolate(monkeypatch, tmp_path)
    settings, brief, _brief_path, out_dir = _ids(
        render_campaign(mutate=lambda data: data["selection"].update(clip_count=1))
    )
    digest = _sha256(out_dir / "clips" / "clip-01" / "clip.mp4")
    package = prepare_evaluation_package(settings, brief, clip_ids=["clip-01"])
    previews = ensure_framing_previews(settings, brief, clip_ids=["clip-01"])

    # Stale timeline inside a package must be marked STALE, not presented as current.
    manifest_path = package / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    timeline_path = package / manifest["clips"][0]["timeline"]
    timeline = json.loads(timeline_path.read_text(encoding="utf-8"))
    timeline["clip_sha256"] = "0" * 64
    timeline_path.write_text(json.dumps(timeline), encoding="utf-8")
    # Stale preview manifest must not embed any preview video.
    preview_manifest_path = previews / "manifest.json"
    preview_manifest = json.loads(preview_manifest_path.read_text(encoding="utf-8"))
    preview_manifest["clips"][0]["original_clip_sha256"] = "0" * 64
    preview_manifest_path.write_text(json.dumps(preview_manifest), encoding="utf-8")
    # Stale saved review session and stale saved editorial ratings.
    save_review_session(
        out_dir,
        {
            "schema_version": 1,
            "campaign_id": brief.campaign_id,
            "reviewer": "Old Reviewer",
            "clips": [{"clip_id": "clip-01", "clip_sha256": "0" * 64, "decision": "KEEP", "notes": "old note"}],
        },
    )
    template = json.loads((package / "rating-template.json").read_text(encoding="utf-8"))
    save_editorial_ratings(out_dir, _ratings_collection(brief.campaign_id, template, stale=True))

    html = build_review_html(settings, brief, out_dir)
    assert 'class="fail">STALE' in html  # package timeline status
    assert "stale timeline" in html or "does not match the current clip" in html
    assert "STALE framing previews" in html
    assert "not shown as current" in html
    assert 'data-preview-mode="' not in html
    assert "Saved review sessions" in html and "Old Reviewer" in html
    assert "STALE - media changed or clip missing" in html
    assert "media hash does not match the current clip (stale rating artifact)" in html
    assert "Saved extended editorial ratings" in html and "old note" in html

    # Tampered package timeline path is rejected as unsafe.
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["clips"][0]["timeline"] = "../../outside.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    # Unsafe preview path is shown as INVALID and never embedded.
    preview_manifest = json.loads(preview_manifest_path.read_text(encoding="utf-8"))
    preview_manifest["clips"][0]["original_clip_sha256"] = digest
    preview_manifest["clips"][0]["previews"]["crop"]["path"] = "../../outside.mp4"
    preview_manifest_path.write_text(json.dumps(preview_manifest), encoding="utf-8")
    html = build_review_html(settings, brief, out_dir)
    assert "timeline file is missing or unsafe in the package" in html
    assert "INVALID preview" in html
    assert 'src="../../outside.mp4"' not in html
    assert 'data-preview-mode="crop"' not in html
    assert 'data-preview-mode="blur_pad"' in html  # other valid modes remain usable


def test_review_page_exposes_missing_malformed_duplicate_and_orphan_reports(monkeypatch, tmp_path, render_campaign):
    _isolate(monkeypatch, tmp_path)
    settings, brief, _brief_path, out_dir = _ids(render_campaign())
    digest = _sha256(out_dir / "clips" / "clip-01" / "clip.mp4")
    save_external_evaluation(out_dir, _report("clip-01", digest, "Retensis", "KEEP"))
    save_external_evaluation(out_dir, _report("clip-01", digest, "Retensis", "REVISE"))
    save_external_evaluation(out_dir, _report("clip-99", "0" * 64, "OrphanAI", "REVISE"))
    (out_dir / "external-evaluations" / "broken.json").write_text("{not json", encoding="utf-8")
    (out_dir / "review-sessions").mkdir(parents=True, exist_ok=True)
    (out_dir / "review-sessions" / "broken.json").write_text("{not json", encoding="utf-8")
    (out_dir / "editorial-ratings").mkdir(parents=True, exist_ok=True)
    (out_dir / "editorial-ratings" / "broken.json").write_text("{not json", encoding="utf-8")

    html = build_review_html(settings, brief, out_dir)
    assert "Unparseable external evaluation file(s)" in html and "broken.json" in html
    assert "Imported reports for clips that are not in the current campaign" in html
    assert "OrphanAI" in html and "UNMATCHED" in html
    assert "Cannot compare" in html and "same evaluator identity" in html
    assert "Comparison: Retensis vs Retensis" not in html
    # The second clip has no reports: missing reports are not agreement.
    assert "Only 0 current report(s) for this clip" in html or "Only 1 current report(s)" in html
    assert "Missing reports are not treated as agreement" in html
    assert "unreadable stored review session" in html
    assert "unreadable stored file" in html


def test_timeline_validation_checks_hashes_ranges_and_measured_evidence():
    meta = {
        "source": {"start": 10.0, "end": 15.0, "campaign_relative": "source.mp4"},
        "media": {"duration": 5.0},
        "render": {"subtitle_validation": {"cues": [{"start": 0.0, "end": 2.0}]}},
    }
    selection = {"scene_cuts_in_source": [9.0, 11.0, 20.0]}
    timeline = timeline_for_clip("clip-01", meta, selection, "a" * 64)
    assert timeline["entries"]
    kwargs = dict(clip_id="clip-01", clip_sha256="a" * 64, duration=5.0, source_start=10.0, source_end=15.0)
    assert validate_timeline(timeline, **kwargs) == []

    stale = copy.deepcopy(timeline)
    stale["clip_sha256"] = "b" * 64
    assert any("stale timeline" in error for error in validate_timeline(stale, **kwargs))

    out_of_range = copy.deepcopy(timeline)
    out_of_range["entries"].append(
        {"t": 9.0, "source_t": 12.0, "kind": "scene_cut", "source": "selection.json", "evidence": "measured"}
    )
    assert any("outside 0-5s" in error for error in validate_timeline(out_of_range, **kwargs))

    bad_source = copy.deepcopy(timeline)
    bad_source["entries"].append(
        {"t": 1.0, "source_t": 99.0, "kind": "scene_cut", "source": "selection.json", "evidence": "measured"}
    )
    assert any("outside 10-15s" in error for error in validate_timeline(bad_source, **kwargs))

    no_bounds = copy.deepcopy(timeline)
    no_bounds["entries"] = [entry for entry in no_bounds["entries"] if entry["kind"] != "clip_end"]
    assert any("clip_start and clip_end" in error for error in validate_timeline(no_bounds, **kwargs))


def test_cli_evaluator_workflow_validates_current_media_and_rejects_stale_duplicate_and_malformed(
    monkeypatch, tmp_path, single_rendered_campaign, capsys
):
    from clipagent.cli import main

    _isolate(monkeypatch, tmp_path)
    settings, brief, brief_path, out_dir = (
        single_rendered_campaign["settings"],
        single_rendered_campaign["brief"],
        single_rendered_campaign["brief_path"],
        single_rendered_campaign["out_dir"],
    )
    digest = _sha256(out_dir / "clips" / "clip-01" / "clip.mp4")
    state_before = (out_dir / "state.json").read_bytes()
    selection_before = (out_dir / "selection.json").read_bytes()

    assert main(["prepare-evaluation", str(brief_path), "--clip", "clip-01"]) == 0
    package_line = next(
        line for line in capsys.readouterr().out.splitlines() if line.startswith("Evaluation package:")
    )
    package = Path(package_line.split(": ", 1)[1])
    assert package.is_dir()
    page = (out_dir / "review.html").read_text(encoding="utf-8")
    assert "Local evaluation package:" in page and "package/timeline match current media hash" in page
    assert "package README" in page and "package timeline" in page and "package storyboard" in page
    assert "retensis template" in page and "second-opinion template" in page

    fixtures = tmp_path / "fixtures"
    fixtures.mkdir()
    first = fixtures / "first.json"
    second = fixtures / "second.json"
    first_report = _report("clip-01", digest, "Retensis", "KEEP")
    second_report = _report("clip-01", digest, "Kabo", "REJECT")
    second_report.update(
        hook_assessment="different opinion about the opening promise",
        story_and_pacing="cuts move quickly with little breathing room",
    )
    first.write_text(json.dumps(first_report), encoding="utf-8")
    second.write_text(json.dumps(second_report), encoding="utf-8")
    assert main(["import-evaluation", str(brief_path), "--file", str(first)]) == 0
    assert main(["import-evaluation", str(brief_path), "--file", str(second)]) == 0
    capsys.readouterr()
    page = (out_dir / "review.html").read_text(encoding="utf-8")
    assert "Imported report identities" in page and "Retensis" in page and "Kabo" in page
    assert "Comparison: Kabo vs Retensis" in page
    assert "conflict: True" in page and "ADVISORY_DIVERGENCE" in page

    assert main(["compare-evaluations", str(brief_path), "--first", str(first), "--second", str(second)]) == 0
    compare_out = capsys.readouterr().out
    assert "Verdicts:" in compare_out and "conflict: True" in compare_out
    assert "Comparison saved:" in compare_out
    comparisons = list((out_dir / "external-evaluations" / "comparisons").glob("*-comparison.json"))
    assert len(comparisons) == 1
    saved = json.loads(comparisons[0].read_text(encoding="utf-8"))
    assert saved["verdict_conflict"] is True
    assert saved["fields"]["hook_assessment"]["agreement_is_advisory"] is True
    assert (out_dir / "state.json").read_bytes() == state_before
    assert (out_dir / "selection.json").read_bytes() == selection_before
    assert not (out_dir / "publish_log.json").exists()

    # Stale report: rejected at import, nothing new stored, nonzero exit.
    stale = fixtures / "stale.json"
    stale.write_text(json.dumps(_report("clip-01", "0" * 64, "OldAI", "KEEP")), encoding="utf-8")
    stale2 = fixtures / "stale2.json"
    stale2.write_text(json.dumps(_report("clip-01", "0" * 64, "OlderAI", "KEEP")), encoding="utf-8")
    before_count = len(list((out_dir / "external-evaluations").glob("*.json")))
    assert main(["import-evaluation", str(brief_path), "--file", str(stale)]) == 1
    assert "clip hash mismatch" in capsys.readouterr().err
    assert len(list((out_dir / "external-evaluations").glob("*.json"))) == before_count
    assert main(["compare-evaluations", str(brief_path), "--first", str(stale), "--second", str(stale2)]) == 1
    assert "stale" in capsys.readouterr().err
    assert main(["compare-evaluations", str(brief_path), "--first", str(stale), "--second", str(second)]) == 1
    assert "different media hashes" in capsys.readouterr().err

    # Malformed JSON and malformed fields: understandable errors and nonzero exits.
    broken = fixtures / "broken.json"
    broken.write_text("{not json", encoding="utf-8")
    assert main(["import-evaluation", str(brief_path), "--file", str(broken)]) == 1
    assert "Could not read evaluation report" in capsys.readouterr().err
    malformed = fixtures / "malformed.json"
    malformed_report = _report("clip-01", digest, "MalformedAI", "KEEP")
    malformed_report["overall_verdict"] = "MAYBE"
    malformed.write_text(json.dumps(malformed_report), encoding="utf-8")
    assert main(["import-evaluation", str(brief_path), "--file", str(malformed)]) == 1
    assert "Invalid external evaluation" in capsys.readouterr().err

    # Duplicate evaluator identity: stored and exposed, but compare refuses it.
    duplicate = fixtures / "duplicate.json"
    duplicate.write_text(json.dumps(_report("clip-01", digest, "Retensis", "REVISE")), encoding="utf-8")
    assert main(["import-evaluation", str(brief_path), "--file", str(duplicate)]) == 0
    capsys.readouterr()
    assert main(["compare-evaluations", str(brief_path), "--first", str(first), "--second", str(duplicate)]) == 1
    assert "same evaluator identity" in capsys.readouterr().err
    page = (out_dir / "review.html").read_text(encoding="utf-8")
    assert "Cannot compare" in page and "same evaluator identity" in page
    assert len(list((out_dir / "external-evaluations" / "comparisons").glob("*-comparison.json"))) == 1
    assert (out_dir / "state.json").read_bytes() == state_before
    assert (out_dir / "selection.json").read_bytes() == selection_before


def test_review_page_ignores_unsafe_clip_ids_and_survives_malformed_artifacts(
    monkeypatch, tmp_path, single_rendered_campaign
):
    _isolate(monkeypatch, tmp_path)
    settings, brief, _brief_path, out_dir = (
        single_rendered_campaign["settings"],
        single_rendered_campaign["brief"],
        single_rendered_campaign["brief_path"],
        single_rendered_campaign["out_dir"],
    )
    state_path = out_dir / "state.json"
    state = json.loads(state_path.read_text(encoding="utf-8"))
    state["clips"]["../escape"] = {"status": "validated"}
    state["clips"]["clip-02"] = {"status": "validated"}
    state_path.write_text(json.dumps(state), encoding="utf-8")

    # Corrupt selection and clip metadata must degrade to explicit warnings, not a traceback.
    selection_path = out_dir / "selection.json"
    selection = json.loads(selection_path.read_text(encoding="utf-8"))
    for item in selection.get("selections") or []:
        item["scene_cuts_in_source"] = ["not-a-number"]
    selection_path.write_text(json.dumps(selection), encoding="utf-8")
    meta_path = out_dir / "clips" / "clip-01" / "clip.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta["render"]["subtitle_validation"] = "malformed"
    meta_path.write_text(json.dumps(meta), encoding="utf-8")
    (out_dir / "external-evaluations" / "broken.json").parent.mkdir(parents=True, exist_ok=True)
    (out_dir / "external-evaluations" / "broken.json").write_text("[]", encoding="utf-8")

    html = build_review_html(settings, brief, out_dir)
    assert "Ignored unsafe clip id(s) from state.json" in html
    assert 'id="../escape"' not in html
    assert "clips/../escape" not in html
    assert "Timeline evidence INVALID" in html
    assert "not-a-number" in html or "scene cut" in html
    assert "clip-02" in html and "Rendered clip.mp4 is missing" in html
    assert "Unparseable external evaluation file(s)" in html and "broken.json" in html
    assert "http://" not in html and "https://" not in html
    assert "<script src" not in html


def _isolate(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("CLIPAGENT_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("CLIPAGENT_OUT_DIR", str(tmp_path / "out"))
    monkeypatch.setenv("CLIPAGENT_CAMPAIGNS_DIR", str(tmp_path / "campaigns"))
    monkeypatch.setenv("PUBLISH_ENABLED", "false")
    monkeypatch.setenv("LOG_LEVEL", "INFO")
    for key in ("IG_ACCESS_TOKEN", "IG_USER_ID", "IG_MEDIA_BASE_URL", "LLM_API_KEY"):
        monkeypatch.setenv(key, "")
