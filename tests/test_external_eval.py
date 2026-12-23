"""Tests for third-party evaluation import and validation."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from clipagent.external_eval import (
    load_external_evaluations,
    save_external_evaluation,
    validate_external_evaluation,
)


def _known(tmp_path: Path) -> dict[str, dict]:
    clip = tmp_path / "clips" / "clip-01" / "clip.mp4"
    clip.parent.mkdir(parents=True)
    clip.write_bytes(b"media")
    return {"clip-01": {"sha256": hashlib.sha256(b"media").hexdigest(), "duration": 5.0}}


def _payload(clip_sha: str, **overrides) -> dict:
    payload = {
        "evaluator": "Retensis",
        "evaluated_at": "2026-12-23",
        "clip_id": "clip-01",
        "clip_sha256": clip_sha,
        "hook_assessment": "The hook does not match the opening.",
        "story_and_pacing": "Slow middle section.",
        "audio_and_music": "Music is louder than the game audio.",
        "framing": "The crop cuts off the character.",
        "timestamped_findings": [
            {"timestamp": 1.5, "finding": "opening flash", "severity": "minor"},
            {"timestamp": 3.0, "finding": "dead time", "severity": "major"},
        ],
        "suggested_changes": ["Shorten the opening."],
        "confidence": "medium",
        "overall_verdict": "REVISE",
    }
    payload.update(overrides)
    return payload


def test_valid_report_is_accepted(tmp_path: Path):
    known = _known(tmp_path)
    assert validate_external_evaluation(_payload(known["clip-01"]["sha256"]), known_clips=known) == []


def test_unknown_clip_is_rejected(tmp_path: Path):
    known = _known(tmp_path)
    errors = validate_external_evaluation(_payload(known["clip-01"]["sha256"], clip_id="clip-99"), known_clips=known)
    assert any("unknown clip" in error for error in errors)


def test_hash_mismatch_is_rejected(tmp_path: Path):
    known = _known(tmp_path)
    errors = validate_external_evaluation(_payload("0" * 64), known_clips=known)
    assert any("hash mismatch" in error for error in errors)


def test_timestamps_must_be_valid_numbers_inside_duration(tmp_path: Path):
    known = _known(tmp_path)
    digest = known["clip-01"]["sha256"]
    for bad in (6.0, -1.0, True, "2.0"):
        payload = _payload(digest, timestamped_findings=[{"timestamp": bad, "finding": "x"}])
        errors = validate_external_evaluation(payload, known_clips=known)
        assert any("timestamp" in error for error in errors), bad


def test_invalid_verdict_and_confidence_are_rejected(tmp_path: Path):
    known = _known(tmp_path)
    digest = known["clip-01"]["sha256"]
    errors = validate_external_evaluation(_payload(digest, overall_verdict="MAYBE"), known_clips=known)
    assert any("overall_verdict" in error for error in errors)
    errors = validate_external_evaluation(_payload(digest, confidence="sure"), known_clips=known)
    assert any("confidence" in error for error in errors)


def test_malformed_reports_are_rejected(tmp_path: Path):
    known = _known(tmp_path)
    digest = known["clip-01"]["sha256"]
    assert validate_external_evaluation([], known_clips=known)
    errors = validate_external_evaluation(
        _payload(digest, hook_assessment="", suggested_changes=[], timestamped_findings="bad"), known_clips=known
    )
    assert any("hook_assessment" in error for error in errors)
    assert any("suggested_changes" in error for error in errors)
    assert any("timestamped_findings" in error for error in errors)


def test_saved_reports_are_unique_and_labelled_as_opinions(tmp_path: Path):
    known = _known(tmp_path)
    payload = _payload(known["clip-01"]["sha256"])
    first = save_external_evaluation(tmp_path, payload)
    second = save_external_evaluation(tmp_path, payload)
    assert first != second and first.is_file()
    record = json.loads(first.read_text(encoding="utf-8"))
    assert record["third_party_opinion"] is True
    assert record["imported_at"]


def test_loading_groups_multiple_evaluators_and_skips_corrupt(tmp_path: Path):
    known = _known(tmp_path)
    save_external_evaluation(tmp_path, _payload(known["clip-01"]["sha256"]))
    save_external_evaluation(tmp_path, _payload(known["clip-01"]["sha256"], evaluator="Kabo"))
    folder = tmp_path / "external-evaluations"
    (folder / "broken.json").write_text("{not json", encoding="utf-8")
    grouped = load_external_evaluations(tmp_path)
    assert {item["evaluator"] for item in grouped["clip-01"]} == {"Retensis", "Kabo"}


def test_import_never_touches_campaign_state(tmp_path: Path):
    known = _known(tmp_path)
    state = tmp_path / "state.json"
    state.write_text('{"clips": {"clip-01": {"status": "approved"}}}', encoding="utf-8")
    before = state.read_bytes()
    save_external_evaluation(tmp_path, _payload(known["clip-01"]["sha256"]))
    assert state.read_bytes() == before
    assert not (tmp_path / "publish_log.json").exists()


def _valid_report(digest: str, **overrides) -> dict:
    return _payload(digest, **overrides)


def test_empty_current_clip_mapping_marks_reports_unmatched(tmp_path: Path):
    known = _known(tmp_path)
    save_external_evaluation(tmp_path, _valid_report(known["clip-01"]["sha256"]))
    grouped = load_external_evaluations(tmp_path, {})
    assert grouped["clip-01"][0]["_status"] == "unmatched"


def test_missing_one_current_clip_marks_only_that_report_unmatched(tmp_path: Path):
    known = _known(tmp_path)
    save_external_evaluation(tmp_path, _valid_report(known["clip-01"]["sha256"]))
    save_external_evaluation(tmp_path, _valid_report(known["clip-01"]["sha256"], clip_id="clip-02"))
    grouped = load_external_evaluations(tmp_path, known)
    assert grouped["clip-01"][0]["_status"] == "current"
    assert grouped["clip-02"][0]["_status"] == "unmatched"


def test_changed_media_is_stale_and_original_file_is_kept(tmp_path: Path):
    known = _known(tmp_path)
    path = save_external_evaluation(tmp_path, _valid_report(known["clip-01"]["sha256"]))
    grouped = load_external_evaluations(tmp_path, {"clip-01": {"sha256": "f" * 64, "duration": 5.0}})
    assert grouped["clip-01"][0]["_status"] == "stale"
    assert path.is_file()


def test_matching_media_is_current(tmp_path: Path):
    known = _known(tmp_path)
    save_external_evaluation(tmp_path, _valid_report(known["clip-01"]["sha256"]))
    grouped = load_external_evaluations(tmp_path, known)
    assert grouped["clip-01"][0]["_status"] == "current"


@pytest.mark.parametrize(
    "override",
    [
        {"evaluated_at": "not-a-date"},
        {"clip_sha256": "xyz"},
        {"timestamped_findings": [{"timestamp": "1", "finding": "x"}]},
        {"timestamped_findings": [{"timestamp": 1.0, "finding": "x", "severity": "huge"}]},
        {"suggested_changes": []},
        {"confidence": "certain"},
        {"overall_verdict": "MAYBE"},
        {"hook_assessment": ""},
    ],
)
def test_malformed_stored_reports_are_invalid(tmp_path: Path, override):
    known = _known(tmp_path)
    save_external_evaluation(tmp_path, _valid_report(known["clip-01"]["sha256"], **override))
    grouped = load_external_evaluations(tmp_path, known)
    assert grouped["clip-01"][0]["_status"] == "invalid"


def test_timestamp_outside_current_duration_is_invalid(tmp_path: Path):
    known = _known(tmp_path)
    save_external_evaluation(
        tmp_path, _valid_report(known["clip-01"]["sha256"], timestamped_findings=[{"timestamp": 9.0, "finding": "late"}])
    )
    grouped = load_external_evaluations(tmp_path, known)
    assert grouped["clip-01"][0]["_status"] == "invalid"
    assert "outside" in grouped["clip-01"][0]["_status_reason"]


def test_corrupt_json_is_diagnosed_not_assigned(tmp_path: Path):
    folder = tmp_path / "external-evaluations"
    folder.mkdir(parents=True)
    (folder / "broken.json").write_text("{not json", encoding="utf-8")
    grouped = load_external_evaluations(tmp_path, {})
    assert "broken.json" in grouped["_unparseable"][0]["file"]
    assert "clip-01" not in grouped


@pytest.mark.parametrize("bad_duration", [0, 0.0, -1.0, None, float("nan"), float("inf")])
def test_invalid_current_duration_never_marks_current(tmp_path: Path, bad_duration):
    known = _known(tmp_path)
    save_external_evaluation(tmp_path, _valid_report(known["clip-01"]["sha256"]))
    grouped = load_external_evaluations(
        tmp_path, {"clip-01": {"sha256": known["clip-01"]["sha256"], "duration": bad_duration}}
    )
    item = grouped["clip-01"][0]
    assert item["_status"] == "invalid"
    assert "duration is unavailable" in item["_status_reason"]
