"""Tests for non-destructive human review sessions."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from clipagent.review_session import load_review_sessions, save_review_session, validate_review_session

DIGEST = "a" * 64
CURRENT = {"clip-01": {"sha256": DIGEST}, "clip-02": {"sha256": "b" * 64}}


def _session(**overrides) -> dict:
    payload = {
        "schema_version": 1,
        "campaign_id": "camp",
        "reviewer": "Owner",
        "clips": [{"clip_id": "clip-01", "clip_sha256": DIGEST, "decision": "KEEP", "notes": "good hook"}],
    }
    payload.update(overrides)
    return payload


def test_valid_session():
    assert validate_review_session(_session(), campaign_id="camp", current_clips=CURRENT) == []


@pytest.mark.parametrize(
    "override",
    [
        {"schema_version": True},
        {"schema_version": 2},
        {"campaign_id": "other"},
        {"reviewer": ""},
        {"clips": []},
        {"clips": "bad"},
    ],
)
def test_invalid_metadata_is_rejected(override):
    assert validate_review_session(_session(**override), campaign_id="camp", current_clips=CURRENT)


@pytest.mark.parametrize(
    "clips",
    [
        [{"clip_id": "clip-99", "clip_sha256": DIGEST}],
        [{"clip_id": "clip-01", "clip_sha256": DIGEST}, {"clip_id": "clip-01", "clip_sha256": DIGEST}],
        [{"clip_id": "clip-01", "clip_sha256": "b" * 64}],
        [{"clip_id": "clip-01", "clip_sha256": DIGEST, "decision": "MAYBE"}],
        [{"clip_id": "clip-01", "clip_sha256": DIGEST, "notes": 5}],
        [{"clip_id": "clip-01", "clip_sha256": DIGEST, "notes": "x" * 2001}],
    ],
)
def test_unknown_duplicate_stale_and_malformed_entries_are_rejected(clips):
    assert validate_review_session(_session(clips=clips), campaign_id="camp", current_clips=CURRENT)


def test_partial_decisions_are_allowed_and_blanks_stay_null():
    payload = _session(
        clips=[{"clip_id": "clip-01", "clip_sha256": DIGEST, "decision": None, "notes": ""}]
    )
    assert validate_review_session(payload, campaign_id="camp", current_clips=CURRENT) == []


def test_sessions_are_unique_and_append_only(tmp_path: Path):
    first = save_review_session(tmp_path, _session())
    second = save_review_session(tmp_path, _session())
    assert first != second
    assert first.is_file() and second.is_file()
    assert len(load_review_sessions(tmp_path)) == 2
    record = json.loads(first.read_text(encoding="utf-8"))
    assert "does not approve" in record["authority"]


def test_saving_does_not_touch_campaign_or_publishing_state(tmp_path: Path):
    state = tmp_path / "state.json"
    state.write_text('{"clips": {"clip-01": {"status": "validated"}}}', encoding="utf-8")
    before = state.read_bytes()
    save_review_session(tmp_path, _session())
    assert state.read_bytes() == before
    assert not (tmp_path / "publish_log.json").exists()
