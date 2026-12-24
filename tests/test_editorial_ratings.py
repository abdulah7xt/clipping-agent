"""Tests for the validated, separate extended editorial rating import."""

from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path

import pytest

from clipagent.cli import main
from clipagent.editorial_package import EDITORIAL_FIELDS, prepare_evaluation_package
from clipagent.editorial_ratings import (
    load_editorial_ratings,
    save_editorial_ratings,
    stored_editorial_rating_status,
    validate_editorial_ratings,
)

DIGEST = "a" * 64
CURRENT = {"clip-01": {"sha256": DIGEST, "duration": 5.0}, "clip-02": {"sha256": "b" * 64, "duration": 4.0}}


def _collection(**overrides) -> dict:
    payload = {
        "schema_version": "editorial-rating-collection/v1",
        "campaign_id": "camp",
        "clips": [
            {
                "schema_version": "editorial-rating/v1",
                "clip_id": "clip-01",
                "clip_sha256": DIGEST,
                "clip_duration": 5.0,
                "reviewer": "Owner",
                "reviewed_at": "2026-12-23",
                "ratings": {name: 4 for name in EDITORIAL_FIELDS},
                "overall_decision": "KEEP",
                "timestamped_observations": [{"timestamp": 1.0, "observation": "clear opening"}],
                "revision_instructions": "",
            }
        ],
    }
    payload.update(overrides)
    return payload


def test_valid_collection_is_accepted():
    assert validate_editorial_ratings(_collection(), campaign_id="camp", current_clips=CURRENT) == []


@pytest.mark.parametrize(
    "override",
    [
        {"schema_version": "editorial-rating/v1"},
        {"campaign_id": "other"},
        {"clips": []},
        {"clips": "bad"},
    ],
)
def test_bad_collection_metadata_is_rejected(override):
    assert validate_editorial_ratings(_collection(**override), campaign_id="camp", current_clips=CURRENT)


@pytest.mark.parametrize(
    "mutate",
    [
        lambda c: c["clips"][0].update(clip_id="clip-99"),
        lambda c: c["clips"][0].update(clip_sha256="0" * 64),
        lambda c: c["clips"][0].update(clip_duration=9.0),
        lambda c: c["clips"][0].update(reviewer=""),
        lambda c: c["clips"][0].update(reviewed_at="not-a-date"),
        lambda c: c["clips"][0].update(overall_decision=None),
        lambda c: c["clips"][0].update(overall_decision="MAYBE"),
        lambda c: c["clips"][0].update(schema_version="editorial-rating/v2"),
        lambda c: c["clips"][0]["ratings"].update(interest=True),
        lambda c: c["clips"][0]["ratings"].update(interest="4"),
        lambda c: c["clips"][0]["ratings"].update(interest=6),
        lambda c: c["clips"][0]["ratings"].update(interest=None),
        lambda c: c["clips"][0]["ratings"].pop("interest"),
        lambda c: c["clips"][0]["ratings"].update(extra=3),
        lambda c: c["clips"][0].update(timestamped_observations=[{"timestamp": 9.0, "observation": "late"}]),
        lambda c: c["clips"][0].update(timestamped_observations=[{"timestamp": 1.0, "observation": ""}]),
        lambda c: c["clips"][0].update(timestamped_observations="bad"),
    ],
)
def test_invalid_rating_fields_are_rejected(mutate):
    payload = _collection()
    mutate(payload)
    assert validate_editorial_ratings(payload, campaign_id="camp", current_clips=CURRENT)


def test_duplicate_clips_and_untouched_template_are_rejected():
    payload = _collection()
    payload["clips"].append(copy.deepcopy(payload["clips"][0]))
    assert any("duplicate clip_id" in error for error in validate_editorial_ratings(payload, campaign_id="camp", current_clips=CURRENT))

    template = _collection()
    template["clips"][0]["reviewer"] = ""
    template["clips"][0]["overall_decision"] = None
    template["clips"][0]["ratings"] = {name: None for name in EDITORIAL_FIELDS}
    errors = validate_editorial_ratings(template, campaign_id="camp", current_clips=CURRENT)
    assert errors
    # Untouched placeholder observation is allowed so a partially used sheet remains clear.
    ok = _collection()
    ok["clips"][0]["timestamped_observations"].append({"timestamp": None, "observation": ""})
    assert validate_editorial_ratings(ok, campaign_id="camp", current_clips=CURRENT) == []


def test_storage_is_separate_unique_and_surfaces_stale_status(tmp_path: Path):
    first = save_editorial_ratings(tmp_path, _collection())
    second = save_editorial_ratings(tmp_path, _collection())
    assert first != second and first.parent.name == "editorial-ratings"
    assert len(load_editorial_ratings(tmp_path)) == 2
    state = tmp_path / "state.json"
    state.write_text('{"clips": {"clip-01": {"status": "validated"}}}', encoding="utf-8")
    before = state.read_bytes()
    save_editorial_ratings(tmp_path, _collection())
    assert state.read_bytes() == before

    loaded = load_editorial_ratings(tmp_path)[0]
    assert stored_editorial_rating_status(loaded, campaign_id="camp", current_clips=CURRENT)[0] == "CURRENT"
    changed = {"clip-01": {"sha256": "c" * 64, "duration": 5.0}, "clip-02": CURRENT["clip-02"]}
    status, errors = stored_editorial_rating_status(loaded, campaign_id="camp", current_clips=changed)
    assert status == "STALE" and any("stale" in error for error in errors)
    missing = {"clip-02": CURRENT["clip-02"]}
    status, _errors = stored_editorial_rating_status(loaded, campaign_id="camp", current_clips=missing)
    assert status == "INVALID"  # clip id is not in the current inventory at all

    (tmp_path / "editorial-ratings" / "broken.json").write_text("{not json", encoding="utf-8")
    records = load_editorial_ratings(tmp_path)
    broken = next(record for record in records if record.get("_file") == "broken.json")
    status, errors = stored_editorial_rating_status(broken, campaign_id="camp", current_clips=CURRENT)
    assert status == "INVALID" and any("unreadable" in error for error in errors)


def _fill_template(template: dict) -> dict:
    for clip in template["clips"]:
        clip["reviewer"] = "Import Fixture (not a human owner rating)"
        clip["reviewed_at"] = "2026-12-23"
        clip["ratings"] = {name: 3 for name in EDITORIAL_FIELDS}
        clip["overall_decision"] = "KEEP"
        clip["timestamped_observations"] = [{"timestamp": 0.5, "observation": "test fixture observation"}]
    return template


def test_cli_import_validates_and_never_changes_approval_state(monkeypatch, tmp_path: Path, single_rendered_campaign, capsys):
    _isolate(monkeypatch, tmp_path)
    settings, brief, brief_path, out_dir = (
        single_rendered_campaign["settings"],
        single_rendered_campaign["brief"],
        single_rendered_campaign["brief_path"],
        single_rendered_campaign["out_dir"],
    )
    package = prepare_evaluation_package(settings, brief, clip_ids=["clip-01"], root=out_dir / "pkg-root")
    template = json.loads((package / "rating-template.json").read_text(encoding="utf-8"))
    state_before = (out_dir / "state.json").read_bytes()
    selection_before = (out_dir / "selection.json").read_bytes()

    # The untouched template is rejected with a nonzero exit and nothing saved.
    assert main(["record-editorial-ratings", str(brief_path), "--file", str(package / "rating-template.json")]) == 1
    assert "Invalid editorial ratings" in capsys.readouterr().err
    assert not (out_dir / "editorial-ratings").exists()

    completed = _fill_template(copy.deepcopy(template))
    artifact = tmp_path / "completed-ratings.json"
    artifact.write_text(json.dumps(completed), encoding="utf-8")
    assert main(["record-editorial-ratings", str(brief_path), "--file", str(artifact)]) == 0
    stored = load_editorial_ratings(out_dir)
    assert len(stored) == 1
    assert stored[0]["authority"].startswith("HUMAN RATINGS ONLY")
    assert (out_dir / "state.json").read_bytes() == state_before
    assert (out_dir / "selection.json").read_bytes() == selection_before
    assert not (out_dir / "evaluation" / "submissions").exists()

    stale = copy.deepcopy(completed)
    stale["clips"][0]["clip_sha256"] = "0" * 64
    stale_path = tmp_path / "stale-ratings.json"
    stale_path.write_text(json.dumps(stale), encoding="utf-8")
    assert main(["record-editorial-ratings", str(brief_path), "--file", str(stale_path)]) == 1
    err = capsys.readouterr().err
    assert "Invalid editorial ratings" in err and "stale rating artifact" in err
    assert len(load_editorial_ratings(out_dir)) == 1


def _isolate(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("CLIPAGENT_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("CLIPAGENT_OUT_DIR", str(tmp_path / "out"))
    monkeypatch.setenv("CLIPAGENT_CAMPAIGNS_DIR", str(tmp_path / "campaigns"))
    monkeypatch.setenv("PUBLISH_ENABLED", "false")
    monkeypatch.setenv("LOG_LEVEL", "INFO")
    for key in ("IG_ACCESS_TOKEN", "IG_USER_ID", "IG_MEDIA_BASE_URL", "LLM_API_KEY"):
        monkeypatch.setenv(key, "")
