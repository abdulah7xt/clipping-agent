from pathlib import Path

import pytest

from clipagent.media import probe
from clipagent.render import RenderError, build_ffmpeg_command, render_clip
from clipagent.subtitles import build_cues_from_text


def _base_args(settings, tmp_path: Path, **kwargs):
    return build_ffmpeg_command(
        settings,
        source=tmp_path / "in.mp4",
        output=tmp_path / "out.mp4",
        start=0.0,
        duration=5.0,
        width=1080,
        height=1920,
        **kwargs,
    )


def test_reframe_defaults_to_previous_center_crop(settings, tmp_path: Path) -> None:
    args = _base_args(settings, tmp_path)
    graph = args[args.index("-filter_complex") + 1]
    assert "force_original_aspect_ratio=increase,crop=1080:1920" in graph
    assert "gblur" not in graph


def test_blur_pad_reframe_keeps_full_frame_over_blurred_background(settings, tmp_path: Path) -> None:
    args = _base_args(settings, tmp_path, reframe="blur_pad", subtitle_file="captions.ass")
    graph = args[args.index("-filter_complex") + 1]
    assert "split=2[bg][fg]" in graph
    assert "gblur=sigma=24" in graph
    assert "force_original_aspect_ratio=decrease[fgscaled]" in graph
    assert "overlay=(W-w)/2:(H-h)/2" in graph
    assert "subtitles=captions.ass" in graph


def test_bad_reframe_mode_is_rejected(settings, tmp_path: Path) -> None:
    with pytest.raises(RenderError):
        _base_args(settings, tmp_path, reframe="zoom")


def test_motion_reframe_uses_bounded_crop_fraction(settings, tmp_path: Path) -> None:
    args = _base_args(settings, tmp_path, reframe="motion", crop_fraction=0.25)
    graph = args[args.index("-filter_complex") + 1]
    assert "crop=1080:1920:(iw-ow)*0.2500:0" in graph
    clamped = _base_args(settings, tmp_path, reframe="motion", crop_fraction=2.0)
    assert "crop=1080:1920:(iw-ow)*1.0000:0" in clamped[clamped.index("-filter_complex") + 1]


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

def test_build_command_mixes_music_normalizes_and_fades(settings, tmp_path: Path) -> None:
    music = tmp_path / "song.mp3"
    music.write_bytes(b"mp3")
    args = build_ffmpeg_command(
        settings,
        source=tmp_path / "in.mp4",
        output=tmp_path / "out.mp4",
        start=0,
        duration=10,
        width=270,
        height=480,
        has_audio=True,
        music_path=music,
        music_volume=0.3,
        normalize_audio=True,
        loop_music=True,
        fade_out=2.0,
    )
    assert args.count("-filter_complex") == 1  # one merged graph, never two
    assert args[args.index("-stream_loop") + 1] == "-1"
    graph = args[args.index("-filter_complex") + 1]
    assert "[1:a]volume=0.300,atrim=0:10.000,asetpts=PTS-STARTPTS[music]" in graph
    assert "[0:a][music]amix=inputs=2:duration=longest:dropout_transition=0:normalize=0" in graph
    assert "alimiter=limit=0.95" in graph  # clipping safeguard after the mix
    assert "loudnorm=I=-16:TP=-1.5:LRA=11" in graph
    assert "afade=t=out:st=8.000:d=2.000" in graph
    maps = [args[i + 1] for i, item in enumerate(args) if item == "-map"]
    assert maps == ["[vout]", "[aout]"]

    # Without music/normalization the command keeps the original audio mapping.
    plain = build_ffmpeg_command(
        settings, source=tmp_path / "in.mp4", output=tmp_path / "out.mp4",
        start=0, duration=5, width=270, height=480, has_audio=True,
    )
    assert "0:a:0?" in plain


def test_render_clip_with_music_track(settings, synthetic_video, tmp_path: Path) -> None:
    from clipagent.media import run_command

    music = tmp_path / "music.mp3"
    proc = run_command(
        [settings.ffmpeg_bin, "-y", "-hide_banner", "-loglevel", "error",
         "-f", "lavfi", "-i", "sine=frequency=220:sample_rate=44100:duration=3",
         "-c:a", "libmp3lame", str(music)],
        timeout=120,
    )
    assert proc.returncode == 0

    info = render_clip(
        settings, source=synthetic_video, output=tmp_path / "clip.mp4",
        start=0, duration=2, width=270, height=480,
        music_path=music, music_volume=0.5, normalize_audio=True, fade_out=0.5,
    )
    assert info["music_applied"] is True
    assert info["music_asset"].endswith("music.mp3")
    assert info["normalized"] is True
    probed = probe(settings, tmp_path / "clip.mp4")
    assert probed.has_audio

    with pytest.raises(RenderError, match="music asset not found"):
        render_clip(
            settings, source=synthetic_video, output=tmp_path / "clip2.mp4",
            start=0, duration=2, width=270, height=480, music_path=tmp_path / "missing.mp3",
        )
