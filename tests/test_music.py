"""Tests for deterministic, license-gated background music selection."""

from __future__ import annotations

import json
from pathlib import Path

from clipagent.brief import parse_brief_data
from clipagent.pipeline import _resolve_music
from conftest import base_brief_data


def _brief(**audio):
    data = base_brief_data("music-camp")
    data["audio"] = audio
    return parse_brief_data(data)


def _library(root: Path, tracks: dict[str, str]) -> Path:
    library = root / "music"
    library.mkdir()
    for name in tracks:
        (library / name).write_bytes(b"fake-audio")
    (library / "LICENSES.json").write_text(json.dumps(tracks), encoding="utf-8")
    return library


def test_music_disabled_by_default(tmp_path):
    path, error, selection = _resolve_music(_brief(), tmp_path)
    assert path is None and error is None
    assert selection["mode"] == "disabled"
    assert selection["ducking"].startswith("not_applied")


def test_explicit_track_is_used_and_missing_track_falls_back(tmp_path):
    track = tmp_path / "track.mp3"
    track.write_bytes(b"audio")
    path, error, selection = _resolve_music(_brief(music="track.mp3"), tmp_path)
    assert path == track and error is None and selection["mode"] == "explicit"
    path, error, selection = _resolve_music(_brief(music="nope.mp3"), tmp_path)
    assert path is None and "not found" in error
    assert selection["fallback_reason"]


def test_auto_music_without_library_is_a_documented_fallback(tmp_path):
    path, error, selection = _resolve_music(_brief(auto_music=True), tmp_path)
    assert path is None
    assert "music_library" in error
    assert selection["mode"] == "auto" and selection["fallback_reason"]


def test_auto_music_requires_a_valid_license_manifest(tmp_path):
    library = tmp_path / "music"
    library.mkdir()
    (library / "a.mp3").write_bytes(b"audio")
    path, error, selection = _resolve_music(_brief(auto_music=True, music_library="music"), tmp_path)
    assert path is None and "manifest unreadable" in error

    (library / "LICENSES.json").write_text("{}", encoding="utf-8")
    path, error, selection = _resolve_music(_brief(auto_music=True, music_library="music"), tmp_path)
    assert path is None and "empty or invalid" in error

    (library / "LICENSES.json").write_text(json.dumps({"missing.mp3": "CC0"}), encoding="utf-8")
    path, error, selection = _resolve_music(_brief(auto_music=True, music_library="music"), tmp_path)
    assert path is None and "no eligible" in error


def test_auto_music_selection_is_deterministic_and_records_rights(tmp_path):
    library = _library(tmp_path, {"a.mp3": "CC0 owner A", "b.mp3": "Licensed owner B"})
    brief = _brief(auto_music=True, music_library="music")
    first = _resolve_music(brief, tmp_path)
    second = _resolve_music(brief, tmp_path)
    assert first[0] is not None
    assert first[0] == second[0]
    assert first[0].parent == library
    assert first[2]["track"] == second[2]["track"]
    assert first[2]["rights"]
