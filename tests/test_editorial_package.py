"""Tests for evaluation packages and same-clip evaluator comparison."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from clipagent.editorial_package import compare_evaluations, prepare_evaluation_package
from clipagent.external_eval import validate_external_evaluation


def _ids(part):
    return part["settings"], part["brief"], part["brief_path"], part["out_dir"]


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_package_is_complete_and_hashes_match(render_campaign):
    settings, brief, _brief_path, out_dir = _ids(render_campaign())
    state_before = (out_dir / "state.json").read_bytes()
    package = prepare_evaluation_package(settings, brief, clip_ids=["clip-01"], root=out_dir / "pkg-root")
    manifest = json.loads((package / "manifest.json").read_text(encoding="utf-8"))
    item = manifest["clips"][0]
    source = out_dir / "clips" / "clip-01" / "clip.mp4"
    assert item["clip_id"] == "clip-01"
    assert item["sha256"] == _sha256(source)
    assert _sha256(package / "media" / "clip-01.mp4") == item["sha256"]
    assert item["duration"] > 0 and "x" in item["resolution"]
    assert (package / item["storyboard"]).is_file()
    assert item["storyboard_frames"] <= 12
    assert (package / item["timeline"]).is_file()
    assert (package / item["metadata"]).is_file()
    assert (out_dir / "state.json").read_bytes() == state_before


def test_package_templates_are_blank_but_compatible(render_campaign):
    settings, brief, _brief_path, out_dir = _ids(render_campaign())
    package = prepare_evaluation_package(settings, brief, clip_ids=["clip-01"], root=out_dir / "pkg-root")
    evaluators = sorted(path.name for path in (package / "evaluations").iterdir())
    assert evaluators == ["retensis", "second-opinion"]
    for name in evaluators:
        folder = package / "evaluations" / name
        assert (folder / "prompt.md").is_file()
        template = json.loads((folder / "clip-01-template.json").read_text(encoding="utf-8"))
        assert template["clip_id"] == "clip-01"
        known = {"clip-01": {"sha256": template["clip_sha256"], "duration": 4.0}}
        assert validate_external_evaluation(template, known_clips=known)  # unfilled placeholder is rejected
    rating = json.loads((package / "rating-template.json").read_text(encoding="utf-8"))
    assert rating["clips"][0]["ratings"]
    assert all(value is None for value in rating["clips"][0]["ratings"].values())
    assert (package / "README.md").is_file()
    assert (package / "EVALUATION_PROMPT.md").is_file()


def test_packages_are_unique_and_never_overwrite(render_campaign):
    settings, brief, _brief_path, out_dir = _ids(render_campaign())
    root = out_dir / "pkg-root"
    first = prepare_evaluation_package(settings, brief, clip_ids=["clip-01"], root=root)
    second = prepare_evaluation_package(settings, brief, clip_ids=["clip-01"], root=root)
    assert first != second
    assert (first / "manifest.json").is_file()
    assert (second / "manifest.json").is_file()


def test_missing_clip_and_low_disk_space_are_reported(render_campaign, monkeypatch):
    settings, brief, _brief_path, out_dir = _ids(render_campaign())
    with pytest.raises(FileNotFoundError):
        prepare_evaluation_package(settings, brief, clip_ids=["clip-99"], root=out_dir / "pkg-root")

    import clipagent.editorial_package as module

    monkeypatch.setattr(module.shutil, "disk_usage", lambda _path: type("U", (), {"free": 1})())
    with pytest.raises(OSError, match="insufficient disk space"):
        prepare_evaluation_package(settings, brief, clip_ids=["clip-01"], root=out_dir / "pkg-root2")


def _report(clip_id="clip-01", digest="a" * 64, evaluator="Retensis", **overrides) -> dict:
    payload = {
        "evaluator": evaluator,
        "evaluated_at": "2026-12-23",
        "clip_id": clip_id,
        "clip_sha256": digest,
        "hook_assessment": "hook matches the opening",
        "story_and_pacing": "pacing is tight",
        "audio_and_music": "music fits",
        "framing": "framing is fine",
        "timestamped_findings": [{"timestamp": 1.0, "finding": "opening", "severity": "info"}],
        "suggested_changes": ["trim"],
        "confidence": "medium",
        "overall_verdict": "REVISE",
    }
    payload.update(overrides)
    return payload


def test_comparison_of_same_clip_hash():
    result = compare_evaluations(_report(), _report(evaluator="Kabo", overall_verdict="KEEP"))
    assert result["clip_id"] == "clip-01"
    assert result["verdicts"] == {"first": "REVISE", "second": "KEEP"}
    assert result["verdict_agreement"] is False
    assert "hook_assessment" in result["fields"]
    assert "score" not in result  # opinions are never averaged into a fake score


def test_comparison_rejects_different_hash_and_same_evaluator():
    with pytest.raises(ValueError, match="different media hashes"):
        compare_evaluations(_report(), _report(digest="b" * 64))
    with pytest.raises(ValueError, match="same evaluator"):
        compare_evaluations(_report(), _report())


def test_comparison_rejects_malformed_reports():
    with pytest.raises(ValueError, match="malformed"):
        compare_evaluations(_report(), {"clip_id": "clip-01"})
