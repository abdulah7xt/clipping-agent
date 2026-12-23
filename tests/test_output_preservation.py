"""Reruns must never destroy existing campaign outputs."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from clipagent.pipeline import PipelineError, run_campaign


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_rerun_refuses_to_overwrite_existing_outputs(render_campaign):
    rendered = render_campaign()
    clip = rendered["out_dir"] / "clips" / "clip-01" / "clip.mp4"
    before = _sha256(clip)
    with pytest.raises(PipelineError, match="Refusing to overwrite"):
        run_campaign(rendered["settings"], rendered["brief"], rendered["brief_path"], use_llm=False)
    assert _sha256(clip) == before


def test_new_run_archives_previous_outputs(render_campaign):
    rendered = render_campaign()
    out_dir = rendered["out_dir"]
    old_clip = out_dir / "clips" / "clip-01" / "clip.mp4"
    old_hash = _sha256(old_clip)
    run_campaign(rendered["settings"], rendered["brief"], rendered["brief_path"], use_llm=False, new_run=True)
    archives = list((out_dir / "archive").iterdir())
    assert len(archives) == 1
    assert _sha256(archives[0] / "clips" / "clip-01" / "clip.mp4") == old_hash
    assert (archives[0] / "state.json").is_file()
    assert (out_dir / "clips" / "clip-01" / "clip.mp4").is_file()


def test_archive_names_are_unique(tmp_path):
    from clipagent.pipeline import _archive_outputs

    clips = tmp_path / "clips"
    clips.mkdir()
    (clips / "a.txt").write_text("a", encoding="utf-8")
    first = _archive_outputs(tmp_path, [clips])
    clips.mkdir()
    (clips / "b.txt").write_text("b", encoding="utf-8")
    second = _archive_outputs(tmp_path, [clips])
    assert first != second
    assert (first / "clips" / "a.txt").is_file()
    assert (second / "clips" / "b.txt").is_file()


def test_archive_rolls_back_on_failure(tmp_path, monkeypatch):
    import clipagent.pipeline as pipeline_module
    from clipagent.pipeline import _archive_outputs

    clips = tmp_path / "clips"
    clips.mkdir()
    (clips / "a.txt").write_text("a", encoding="utf-8")
    export = tmp_path / "export"
    export.mkdir()
    (export / "b.txt").write_text("b", encoding="utf-8")
    real_move = pipeline_module.shutil.move

    def flaky(source, destination):
        if Path(source).name == "export":
            raise OSError("disk full")
        return real_move(source, destination)

    monkeypatch.setattr(pipeline_module.shutil, "move", flaky)
    with pytest.raises(OSError):
        _archive_outputs(tmp_path, [clips, export])
    assert (clips / "a.txt").is_file()
    assert (export / "b.txt").is_file()


def test_archive_never_overwrites_an_existing_archive(tmp_path, monkeypatch):
    import clipagent.pipeline as pipeline_module
    from clipagent.pipeline import PipelineError, _archive_outputs

    class FakeUuid:
        hex = "deadbeef" * 4

    monkeypatch.setattr(pipeline_module.uuid, "uuid4", lambda: FakeUuid())
    clips = tmp_path / "clips"
    clips.mkdir()
    (clips / "a.txt").write_text("a", encoding="utf-8")
    _archive_outputs(tmp_path, [clips])
    clips.mkdir()
    (clips / "b.txt").write_text("b", encoding="utf-8")
    with pytest.raises(PipelineError, match="already exists"):
        _archive_outputs(tmp_path, [clips])
    assert (clips / "b.txt").is_file()
