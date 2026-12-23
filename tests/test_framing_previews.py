"""Tests for non-destructive comparative framing previews."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from clipagent.framing_previews import MODES, build_framing_previews
from clipagent.media import probe
from clipagent.render import RenderError


def _ids(part):
    return part["settings"], part["brief"], part["out_dir"]


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_previews_are_non_destructive_and_manifested(render_campaign):
    settings, brief, out_dir = _ids(render_campaign())
    original = _sha256(out_dir / "clips" / "clip-01" / "clip.mp4")
    package = build_framing_previews(settings, brief, clip_ids=["clip-01"], root=out_dir / "previews")
    manifest = json.loads((package / "manifest.json").read_text(encoding="utf-8"))
    record = manifest["clips"][0]
    assert record["clip_id"] == "clip-01"
    assert record["original_clip_sha256"] == original
    assert record["stale"] is False
    assert _sha256(out_dir / "clips" / "clip-01" / "clip.mp4") == original
    rendered = [mode for mode, item in record["previews"].items() if item["status"] == "OK"]
    assert rendered, record["previews"]
    for mode in rendered:
        item = record["previews"][mode]
        path = package / item["path"]
        assert path.is_file()
        assert _sha256(path) == item["sha256"]
        info = probe(settings, path)
        assert (info.width, info.height) == (1080, 1920)
    assert "not replacements" in manifest["note"]


def test_each_run_is_unique(render_campaign):
    settings, brief, out_dir = _ids(render_campaign())
    first = build_framing_previews(settings, brief, clip_ids=["clip-01"], root=out_dir / "previews")
    second = build_framing_previews(settings, brief, clip_ids=["clip-01"], root=out_dir / "previews")
    assert first != second
    assert (first / "manifest.json").is_file()
    assert (second / "manifest.json").is_file()


def test_render_failure_is_recorded_per_mode(render_campaign, monkeypatch):
    import clipagent.framing_previews as module

    settings, brief, out_dir = _ids(render_campaign())
    real_render = module.render_clip

    def flaky(*args, **kwargs):
        if kwargs.get("reframe") == "blur_pad":
            raise RenderError("simulated failure")
        return real_render(*args, **kwargs)

    monkeypatch.setattr(module, "render_clip", flaky)
    package = build_framing_previews(settings, brief, clip_ids=["clip-01"], root=out_dir / "previews")
    record = json.loads((package / "manifest.json").read_text(encoding="utf-8"))["clips"][0]
    assert record["previews"]["blur_pad"]["status"] == "FAILED"
    assert any(record["previews"][mode]["status"] == "OK" for mode in MODES if mode != "blur_pad")


def test_invalid_clip_id_is_rejected(render_campaign):
    settings, brief, out_dir = _ids(render_campaign())
    with pytest.raises(ValueError):
        build_framing_previews(settings, brief, clip_ids=["../escape"], root=out_dir / "previews")
