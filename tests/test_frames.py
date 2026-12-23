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
