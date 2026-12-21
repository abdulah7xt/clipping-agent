from pathlib import Path

import pytest

from clipagent.media import probe
from clipagent.render import RenderError, build_ffmpeg_command, render_clip
from clipagent.subtitles import build_cues_from_text


def test_build_command_with_logo_subtitles_and_audio(settings, tmp_path: Path) -> None:
    logo = tmp_path / "logo.png"
    logo.write_bytes(b"png")
    args = build_ffmpeg_command(
        settings,
        source=tmp_path / "in.mp4",
        output=tmp_path / "out.mp4",
        start=6.0,
        duration=12.0,
        width=1080,
        height=1920,
        fps=30,
        crf=26,
        preset="veryfast",
        audio_bitrate="128k",
        subtitle_file="captions.ass",
        logo_path=logo,
        logo_position="bottom-right",
        logo_width_fraction=0.18,
        logo_opacity=0.9,
    )
    graph = args[args.index("-filter_complex") + 1]
    assert "scale=1080:1920:force_original_aspect_ratio=increase" in graph
    assert "crop=1080:1920" in graph
    assert "fps=30" in graph
    assert "subtitles=captions.ass" in graph
    assert "scale=194:-2" in graph  # 18% of 1080
    assert "colorchannelmixer=aa=0.90" in graph
    assert "overlay=main_w-overlay_w-43:main_h-overlay_h-77" in graph
    assert graph.endswith("overlay=main_w-overlay_w-43:main_h-overlay_h-77:eof_action=repeat[vout]")
    assert args[args.index("-ss") + 1] == "6.000"
    assert args[args.index("-t") + 1] == "12.000"
    assert args[args.index("-c:v") + 1] == "libx264"
    assert args[args.index("-preset") + 1] == "veryfast"
    assert args[args.index("-crf") + 1] == "26"
    assert args[args.index("-pix_fmt") + 1] == "yuv420p"
    assert args[args.index("-map") + 1] == "[vout]"
    assert "0:a:0?" in args
    assert args[-1].endswith("out.mp4")


def test_build_command_positions_and_silent_audio(settings, tmp_path: Path) -> None:
    logo = tmp_path / "logo.png"
    logo.write_bytes(b"png")
    args = build_ffmpeg_command(
        settings,
        source=tmp_path / "in.mp4",
        output=tmp_path / "out.mp4",
        start=0,
        duration=5,
        width=270,
        height=480,
        logo_path=logo,
        logo_position="top-left",
        has_audio=False,
    )
    graph = args[args.index("-filter_complex") + 1]
    assert "overlay=11:19:eof_action=repeat[vout]" in graph  # 4% of 270 / 480
    assert "anullsrc=channel_layout=stereo:sample_rate=44100" in args
    assert "2:a:0" in args  # logo is input 1, silent audio is input 2
    assert "1:a:0" not in args

    args_no_logo = build_ffmpeg_command(
        settings,
        source=tmp_path / "in.mp4",
        output=tmp_path / "out.mp4",
        start=0,
        duration=5,
        width=270,
        height=480,
        logo_position="top-right",
        has_audio=False,
    )
    graph2 = args_no_logo[args_no_logo.index("-filter_complex") + 1]
    assert "overlay" not in graph2
    assert graph2.endswith("[vout]")
    assert "1:a:0" in args_no_logo


def test_build_command_rejects_bad_arguments(settings, tmp_path: Path) -> None:
    base = dict(source=tmp_path / "in.mp4", output=tmp_path / "out.mp4", start=0, duration=5, width=270, height=480)
    with pytest.raises(RenderError, match="audio bitrate"):
        build_ffmpeg_command(settings, audio_bitrate="128k; rm -rf", **base)
    with pytest.raises(RenderError, match="preset"):
        build_ffmpeg_command(settings, preset="Ultra Fast", **base)
    with pytest.raises(RenderError, match="duration"):
        build_ffmpeg_command(settings, **{**base, "duration": 0})
    with pytest.raises(RenderError, match="start"):
        build_ffmpeg_command(settings, **{**base, "start": -1})
    logo = tmp_path / "logo.png"
    logo.write_bytes(b"png")
    with pytest.raises(RenderError, match="logo position"):
        build_ffmpeg_command(settings, logo_path=logo, logo_position="middle", **base)
    broken = settings.__class__(**{**settings.__dict__, "ffmpeg_bin": ""})
    with pytest.raises(RenderError, match="ffmpeg not found"):
        build_ffmpeg_command(broken, **base)


def test_render_clip_with_subtitles_and_logo(settings, synthetic_video: Path, demo_logo: Path, tmp_path: Path) -> None:
    cues = build_cues_from_text("Built for creators. Second subtitle line here.", 6.0)
    output = tmp_path / "clip.mp4"
    meta = render_clip(
        settings,
        source=synthetic_video,
        output=output,
        start=6.0,
        duration=6.0,
        width=360,
        height=640,
        fps=30,
        crf=30,
        preset="ultrafast",
        cues=cues,
        logo_path=demo_logo,
        logo_position="top-right",
        has_audio=True,
    )
    assert meta["subtitles_applied"] is True
    assert meta["subtitle_cues"] == len(cues) >= 2
    assert (tmp_path / "captions.ass").is_file()
    assert meta["logo_applied"] is True
    info = probe(settings, output)
    assert (info.width, info.height) == (360, 640)
    assert info.video_codec == "h264"
    assert info.pix_fmt == "yuv420p"
    assert abs(info.fps - 30.0) <= 0.2
    assert info.has_audio is True
    assert info.audio_codec == "aac"
    assert abs(info.duration - 6.0) <= 0.2
    assert info.size_bytes > 1000


def test_render_clip_plain_and_silent_source(settings, tmp_path: Path) -> None:
    silent_source = tmp_path / "silent.mp4"
    gen = settings.ffmpeg_bin
    import subprocess

    subprocess.run(
        [gen, "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=size=320x240:rate=25:duration=4",
         "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(silent_source)],
        check=True,
    )
    plain = render_clip(
        settings, source=silent_source, output=tmp_path / "plain.mp4", start=0.5, duration=2.5,
        width=270, height=480, fps=25, preset="ultrafast", has_audio=False,
    )
    assert plain["subtitles_applied"] is False
    assert plain["logo_applied"] is False
    info = probe(settings, tmp_path / "plain.mp4")
    assert (info.width, info.height) == (270, 480)
    assert info.has_audio is True  # silent AAC track was added
    assert info.audio_codec == "aac"
    assert abs(info.duration - 2.5) <= 0.2
    assert not (tmp_path / "captions.ass").exists()


def test_render_clip_rejects_bad_inputs(settings, synthetic_video: Path, tmp_path: Path) -> None:
    with pytest.raises(RenderError, match="source footage not found"):
        render_clip(settings, source=tmp_path / "missing.mp4", output=tmp_path / "o.mp4", start=0, duration=2, width=270, height=480)
    with pytest.raises(RenderError, match="logo asset not found"):
        render_clip(settings, source=synthetic_video, output=tmp_path / "o.mp4", start=0, duration=2, width=270, height=480,
                    preset="ultrafast", logo_path=tmp_path / "missing.png")
    with pytest.raises(RenderError, match="must not overwrite"):
        render_clip(settings, source=synthetic_video, output=synthetic_video, start=0, duration=2, width=270, height=480)
    out = render_clip(settings, source=synthetic_video, output=tmp_path / "short.mp4", start=0, duration=1.5,
                      width=270, height=480, preset="ultrafast")
    assert abs(probe(settings, out["path"]).duration - 1.5) <= 0.2
