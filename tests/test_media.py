from pathlib import Path

import pytest

from clipagent.media import MediaError, probe


def test_probe_synthetic_video(settings, synthetic_video: Path) -> None:
    info = probe(settings, synthetic_video)
    assert abs(info.duration - 36.0) < 0.6
    assert (info.width, info.height) == (640, 360)
    assert abs(info.fps - 25.0) < 0.5
    assert info.video_codec == "h264"
    assert info.has_audio is True
    assert info.size_bytes > 1000


def test_demo_logo_is_png(settings, demo_logo: Path) -> None:
    assert demo_logo.is_file()
    raw = demo_logo.read_bytes()
    assert raw[:8] == b"\x89PNG\r\n\x1a\n"


def test_probe_missing_file_raises(settings, tmp_path: Path) -> None:
    with pytest.raises(MediaError, match="not found"):
        probe(settings, tmp_path / "missing.mp4")


def test_probe_non_video_raises(settings, tmp_path: Path) -> None:
    fake = tmp_path / "fake.mp4"
    fake.write_text("this is not a video", encoding="utf-8")
    with pytest.raises(MediaError):
        probe(settings, fake)


def test_missing_binaries_raise_clear_error(settings, synthetic_video: Path) -> None:
    broken = settings.__class__(**{**settings.__dict__, "ffmpeg_bin": "", "ffprobe_bin": ""})
    with pytest.raises(MediaError, match="FFmpeg/ffprobe not found"):
        probe(broken, synthetic_video)
