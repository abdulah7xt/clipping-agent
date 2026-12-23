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


def _library(root: Path, tracks: dict | None = None, *, version=1) -> Path:
    library = root / "music"
    library.mkdir(exist_ok=True)
    payload = {"version": version, "tracks": tracks if tracks is not None else {}}
    (library / "LICENSES.json").write_text(json.dumps(payload), encoding="utf-8")
    return library


def _track(library: Path, name: str, data: bytes = b"fake-audio") -> Path:
    path = library / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def _permitted(rights: str = "CC0 - owner") -> dict:
    return {"status": "permitted", "rights": rights}


def _auto(tmp_path: Path):
    return _resolve_music(_brief(auto_music=True, music_library="music"), tmp_path)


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


def test_valid_permitted_track_is_selected_with_rights(tmp_path):
    library = _library(tmp_path)
    _track(library, "a.mp3")
    _library(tmp_path, {"a.mp3": _permitted("CC0 - owner A")})
    path, error, selection = _auto(tmp_path)
    assert error is None and path == library / "a.mp3"
    assert selection["rights"] == "CC0 - owner A"
    assert selection["manifest_version"] == 1


def test_missing_or_empty_rights_declaration_rejects_track(tmp_path):
    library = _library(tmp_path)
    _track(library, "a.mp3")
    for entry in ({"status": "permitted", "rights": ""}, {"status": "permitted"}, {"rights": "CC0"}):
        _library(tmp_path, {"a.mp3": entry})
        path, error, selection = _auto(tmp_path)
        assert path is None
        assert "a.mp3" in selection["rejected"]


def test_prohibited_and_unknown_status_reject_track(tmp_path):
    library = _library(tmp_path)
    _track(library, "a.mp3")
    for status in ("prohibited", "unknown", "permitted-for-some-other-use"):
        _library(tmp_path, {"a.mp3": {"status": status, "rights": "stated"}})
        path, error, selection = _auto(tmp_path)
        assert path is None and "not 'permitted'" in selection["rejected"]["a.mp3"]


def test_malformed_manifest_and_entries_fall_back(tmp_path):
    library = _library(tmp_path)
    _track(library, "a.mp3")
    for payload in ('{not json', '[]', '{"version": 1}', '{"version": 1, "tracks": []}'):
        (library / "LICENSES.json").write_text(payload, encoding="utf-8")
        path, error, _selection = _auto(tmp_path)
        assert path is None and error
    _library(tmp_path, {"a.mp3": "CC0"}, version=True)
    path, error, _selection = _auto(tmp_path)
    assert path is None and "must be" in error
    _library(tmp_path, {"a.mp3": "plain string entry"})
    path, _error, selection = _auto(tmp_path)
    assert path is None and selection["rejected"]["a.mp3"] == "entry must be an object"


def test_path_traversal_and_outside_files_are_rejected(tmp_path):
    library = _library(tmp_path)
    outside = tmp_path / "outside.mp3"
    outside.write_bytes(b"audio")
    _library(tmp_path, {"../outside.mp3": _permitted(), str(outside): _permitted()})
    path, _error, selection = _auto(tmp_path)
    assert path is None
    assert all("invalid track name" in reason for reason in selection["rejected"].values())


def test_manifest_and_unsupported_files_are_never_tracks(tmp_path):
    library = _library(tmp_path)
    _track(library, "notes.txt")
    _library(tmp_path, {"LICENSES.json": _permitted(), "notes.txt": _permitted()})
    path, _error, selection = _auto(tmp_path)
    assert path is None
    assert "invalid track name" in selection["rejected"]["LICENSES.json"]
    assert "unsupported file type" in selection["rejected"]["notes.txt"]


def test_no_eligible_tracks_records_fallback(tmp_path):
    _library(tmp_path)
    path, error, selection = _auto(tmp_path)
    assert path is None
    assert error == "no eligible licensed track in the music library"
    assert selection["fallback_reason"] == error


def test_selection_is_deterministic_among_eligible_tracks(tmp_path):
    library = _library(tmp_path)
    _track(library, "a.mp3")
    _track(library, "b.wav")
    _library(tmp_path, {"a.mp3": _permitted("A"), "b.wav": _permitted("B")})
    first = _auto(tmp_path)
    second = _auto(tmp_path)
    assert first[0] is not None
    assert first[0] == second[0]
    assert first[2]["track"] == second[2]["track"]


def test_float_manifest_version_is_rejected(tmp_path):
    library = _library(tmp_path, version=1.0)
    _track(library, "a.mp3")
    _library(tmp_path, {"a.mp3": _permitted()}, version=1.0)
    path, error, _selection = _auto(tmp_path)
    assert path is None
    assert "must be" in error
