"""Tests for deterministic frame evidence extraction."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from clipagent.frames import NOT_PERFORMED, extract_frame_evidence
from clipagent.media import MediaError


def test_frame_evidence_is_deterministic(settings, synthetic_video: Path, tmp_path: Path):
    first = extract_frame_evidence(settings, synthetic_video, tmp_path / "one", fps=1.0)
    second = extract_frame_evidence(settings, synthetic_video, tmp_path / "two", fps=1.0)
    assert first.frame_count == second.frame_count > 0
    assert first.timestamps == second.timestamps
    assert first.semantic_understanding == NOT_PERFORMED
    assert Path(first.contact_sheet).is_file()
    assert Path(first.frames_dir).is_dir()


def test_provenance_records_hashes_commands_and_no_semantics(settings, synthetic_video: Path, tmp_path: Path):
    evidence = extract_frame_evidence(settings, synthetic_video, tmp_path / "evidence", fps=2.0)
    payload = json.loads(Path(evidence.provenance).read_text(encoding="utf-8"))
    assert payload["source_sha256"] == evidence.source_sha256
    assert len(payload["source_sha256"]) == 64
    assert payload["commands"]["frames"]
    assert payload["commands"]["contact_sheet"]
    assert payload["semantic_understanding"] == NOT_PERFORMED
    assert "no semantic visual understanding" in payload["note"].lower()
    assert payload["timestamps"] == [round(index / 2.0, 3) for index in range(evidence.frame_count)]


def test_existing_evidence_folder_is_never_overwritten(settings, synthetic_video: Path, tmp_path: Path):
    target = tmp_path / "exists"
    target.mkdir()
    with pytest.raises(FileExistsError):
        extract_frame_evidence(settings, synthetic_video, target)


def test_unreadable_source_fails(settings, tmp_path: Path):
    bad = tmp_path / "bad.mp4"
    bad.write_bytes(b"not a video")
    with pytest.raises(MediaError):
        extract_frame_evidence(settings, bad, tmp_path / "out")


def test_clip_storyboard_is_capped_and_maps_source_timestamps(settings, synthetic_video: Path, tmp_path: Path):
    from clipagent.frames import clip_storyboard

    payload = clip_storyboard(settings, synthetic_video, tmp_path / "sb", source_start=2.5, max_frames=6)
    assert payload["frame_limit_respected"] is True
    assert 0 < len(payload["clip_relative_timestamps"]) <= 6
    assert payload["source_relative_timestamps"] == [
        round(2.5 + value, 3) for value in payload["clip_relative_timestamps"]
    ]
    assert Path(payload["contact_sheet"]).is_file()
    assert payload["semantic_understanding"] == "NOT_PERFORMED"


def test_clip_storyboard_refuses_to_overwrite(settings, synthetic_video: Path, tmp_path: Path):
    from clipagent.frames import clip_storyboard

    clip_storyboard(settings, synthetic_video, tmp_path / "sb", max_frames=4)
    with pytest.raises(FileExistsError):
        clip_storyboard(settings, synthetic_video, tmp_path / "sb", max_frames=4)


def test_clip_storyboard_corrupt_video(settings, tmp_path: Path):
    from clipagent.frames import clip_storyboard

    bad = tmp_path / "bad.mp4"
    bad.write_bytes(b"not a video")
    with pytest.raises(MediaError):
        clip_storyboard(settings, bad, tmp_path / "sb")
