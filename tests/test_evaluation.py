"""Tests for the human evaluation artifact."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from clipagent.evaluation import _balanced_shortlist, build_evaluation, write_evaluation


def _candidate(clip_id: str, start: float, total: float, interest: float) -> dict:
    return {"clip_id": clip_id, "start": start, "total_score": total, "interest_score": interest}


def test_balanced_shortlist_alternates_both_rankings():
    candidates = [
        _candidate("a", 0.0, 100.0, 10.0),
        _candidate("b", 4.0, 90.0, 99.0),
        _candidate("c", 8.0, 80.0, 50.0),
    ]
    ordered = _balanced_shortlist(candidates, 3)
    assert [item["clip_id"] for item in ordered] == ["a", "b", "c"]


def test_build_evaluation_from_rendered_campaign(render_campaign):
    rendered = render_campaign()
    artifact = build_evaluation(rendered["out_dir"], rendered["brief"], top_n=2)
    assert artifact["campaign_id"] == rendered["brief"].campaign_id
    assert 1 <= artifact["candidate_count"] <= 2
    for candidate in artifact["candidates"]:
        assert candidate["start"] < candidate["end"]
        assert candidate["duration"] > 0
        assert candidate["interest_score"] is not None
        assert {"motion", "sustained"} <= set(candidate["interest_components"])
        assert candidate["ratings"] == {
            "interest": None,
            "context": None,
            "completeness": None,
            "redundancy": None,
            "comments": "",
        }
        assert "technical_quality" in candidate


def test_write_evaluation_is_versioned_and_does_not_touch_state(render_campaign):
    rendered = render_campaign()
    out_dir = rendered["out_dir"]
    state_before = (out_dir / "state.json").read_bytes()
    artifact = build_evaluation(out_dir, rendered["brief"], top_n=2)
    json_path, md_path = write_evaluation(out_dir, artifact)
    assert json_path.is_file() and md_path.is_file()
    assert json.loads(json_path.read_text(encoding="utf-8"))["candidate_count"] == artifact["candidate_count"]
    assert "Rate each candidate" in md_path.read_text(encoding="utf-8")
    assert (out_dir / "state.json").read_bytes() == state_before
    with pytest.raises(FileExistsError):
        write_evaluation(out_dir, artifact)


def test_evaluation_requires_existing_selection(render_campaign):
    rendered = render_campaign()
    out_dir = rendered["out_dir"]
    (out_dir / "selection.json").unlink()
    with pytest.raises(FileNotFoundError):
        build_evaluation(out_dir, rendered["brief"])
