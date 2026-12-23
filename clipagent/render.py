"""FFmpeg rendering: trim, reframe, burn subtitles, overlay logo, export H.264/AAC."""

from __future__ import annotations

import re
from pathlib import Path

from .config import Settings
from .media import MediaError, run_command
from .motion import analyze_motion
from .subtitles import Cue, write_ass

AUDIO_BITRATE_RE = re.compile(r"^\d{2,3}k$")
LOGO_POSITIONS = ("top-left", "top-right", "bottom-left", "bottom-right")
REFRAME_MODES = ("crop", "blur_pad", "motion")


class RenderError(RuntimeError):
    """Raised when a clip cannot be rendered."""


def _overlay_position(position: str, margin_x: int, margin_y: int) -> tuple[str, str]:
    if position not in LOGO_POSITIONS:
        raise RenderError(f"unsupported logo position: {position}")
    left, right = str(margin_x), f"main_w-overlay_w-{margin_x}"
    top, bottom = str(margin_y), f"main_h-overlay_h-{margin_y}"
    return {
        "top-left": (left, top),
        "top-right": (right, top),
        "bottom-left": (left, bottom),
        "bottom-right": (right, bottom),
    }[position]


def build_ffmpeg_command(
    settings: Settings,
    *,
    source: Path,
    output: Path,
    start: float,
    duration: float,
    width: int,
    height: int,
    fps: int = 30,
    crf: int = 23,
    preset: str = "veryfast",
    audio_bitrate: str = "128k",
    subtitle_file: str | None = None,
    reframe: str = "crop",
    crop_fraction: float = 0.5,
    logo_path: Path | None = None,
    logo_position: str = "bottom-right",
    logo_width_fraction: float = 0.18,
    logo_opacity: float = 0.9,
    has_audio: bool = True,
    music_path: Path | None = None,
    music_volume: float = 0.25,
    normalize_audio: bool = False,
    loop_music: bool = True,
    fade_out: float = 0.0,
) -> list[str]:
    """Build the ffmpeg argument list (paths inside filters are relative to output dir)."""
    if not settings.ffmpeg_bin:
        raise RenderError("ffmpeg not found; cannot render clips")
    if start < 0 or duration <= 0:
        raise RenderError("start must be >= 0 and duration must be > 0")
    if not AUDIO_BITRATE_RE.match(audio_bitrate):
        raise RenderError(f"invalid audio bitrate: {audio_bitrate!r} (expected e.g. 128k)")
    if not re.fullmatch(r"[a-z]+", preset):
        raise RenderError(f"invalid preset: {preset!r}")
    if reframe not in REFRAME_MODES:
        raise RenderError(f"invalid reframe mode: {reframe!r} (choose {', '.join(REFRAME_MODES)})")
    if not 0.0 <= music_volume <= 2.0:
        raise RenderError("music_volume must be between 0 and 2")

    args: list[str] = [
        settings.ffmpeg_bin, "-y", "-hide_banner", "-loglevel", "error", "-nostats",
        "-ss", f"{start:.3f}", "-i", str(source),
    ]
    next_index = 1
    logo_index: int | None = None
    if logo_path is not None:
        args += ["-i", str(logo_path)]
        logo_index = next_index
        next_index += 1
    silent_index: int | None = None
    if not has_audio:
        args += ["-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=44100"]
        silent_index = next_index
        next_index += 1
    music_index: int | None = None
    if music_path is not None:
        if loop_music:
            args += ["-stream_loop", "-1"]
        args += ["-i", str(music_path)]
        music_index = next_index
        next_index += 1

    if reframe == "blur_pad":
        # Fit the whole frame (nothing cut off) over a blurred, zoomed copy.
        video_chain = (
            f"[0:v]fps={fps},split=2[bg][fg];"
            f"[bg]scale={width}:{height}:force_original_aspect_ratio=increase,"
            f"crop={width}:{height},gblur=sigma=24[bgblur];"
            f"[fg]scale={width}:{height}:force_original_aspect_ratio=decrease[fgscaled];"
            f"[bgblur][fgscaled]overlay=(W-w)/2:(H-h)/2,setsar=1"
        )
    elif reframe == "motion":
        fraction = max(0.0, min(1.0, float(crop_fraction)))
        video_chain = (
            f"[0:v]fps={fps},scale={width}:{height}:force_original_aspect_ratio=increase,"
            f"crop={width}:{height}:(iw-ow)*{fraction:.4f}:0,setsar=1"
        )
    else:
        video_chain = (
            f"[0:v]fps={fps},scale={width}:{height}:force_original_aspect_ratio=increase,"
            f"crop={width}:{height},setsar=1"
        )
    if subtitle_file:
        video_chain += f",subtitles={subtitle_file}"

    chains: list[str] = []
    final_label = "[vout]"
    if logo_index is not None:
        logo_w = max(8, int(round(width * logo_width_fraction)))
        mx = max(8, int(round(width * 0.04)))
        my = max(8, int(round(height * 0.04)))
        x_expr, y_expr = _overlay_position(logo_position, mx, my)
        chains.append(video_chain + "[base]")
        chains.append(
            f"[{logo_index}:v]scale={logo_w}:-2,format=rgba,colorchannelmixer=aa={logo_opacity:.2f}[logo]"
        )
        chains.append(f"[base][logo]overlay={x_expr}:{y_expr}:eof_action=repeat[vout]")
    else:
        chains.append(video_chain + final_label)

    audio_chains: list[str] = []
    audio_map: str
    if music_index is not None or normalize_audio or fade_out > 0:
        base = "[0:a]" if has_audio else f"[{silent_index}:a]"
        mix_label = base
        if music_index is not None:
            audio_chains.append(
                f"[{music_index}:a]volume={music_volume:.3f},atrim=0:{duration:.3f},asetpts=PTS-STARTPTS[music]"
            )
            audio_chains.append(
                f"{base}[music]amix=inputs=2:duration=longest:dropout_transition=0:normalize=0,"
                f"alimiter=limit=0.95[mixed]"
            )
            mix_label = "[mixed]"
        tail: list[str] = []
        if normalize_audio:
            tail.append("loudnorm=I=-16:TP=-1.5:LRA=11")
        if fade_out > 0:
            tail.append(f"afade=t=out:st={max(0.0, duration - fade_out):.3f}:d={min(fade_out, duration):.3f}")
        if tail:
            audio_chains.append(mix_label + ",".join(tail) + "[aout]")
            audio_map = "[aout]"
        else:
            audio_map = mix_label
    elif has_audio:
        audio_map = "0:a:0?"
    else:
        audio_map = f"{silent_index}:a:0"
    args += ["-filter_complex", ";".join(chains + audio_chains), "-map", final_label, "-map", audio_map]

    args += [
        "-c:v", "libx264", "-preset", preset, "-crf", str(crf), "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", audio_bitrate, "-ar", "44100", "-ac", "2",
        "-t", f"{duration:.3f}", "-movflags", "+faststart", str(output),
    ]
    return args


def render_clip(
    settings: Settings,
    *,
    source: str | Path,
    output: str | Path,
    start: float,
    duration: float,
    width: int,
    height: int,
    fps: int = 30,
    crf: int = 23,
    preset: str = "veryfast",
    audio_bitrate: str = "128k",
    cues: list[Cue] | None = None,
    font_name: str = "Arial",
    subtitle_margin_v: float = 0.12,
    reframe: str = "crop",
    logo_path: str | Path | None = None,
    logo_position: str = "bottom-right",
    logo_width_fraction: float = 0.18,
    logo_opacity: float = 0.9,
    has_audio: bool = True,
    music_path: str | Path | None = None,
    music_volume: float = 0.25,
    normalize_audio: bool = False,
    loop_music: bool = True,
    fade_out: float = 0.0,
    music_ducking: str = "none",
    timeout: float = 900,
) -> dict:
    """Render one clip and return a metadata dictionary describing what was applied."""
    src = Path(source).resolve()
    out = Path(output).resolve()
    if not src.is_file():
        raise RenderError(f"source footage not found: {src}")
    if out == src:
        raise RenderError("output path must not overwrite the source footage")
    out.parent.mkdir(parents=True, exist_ok=True)

    logo: Path | None = None
    if logo_path is not None:
        logo = Path(logo_path).resolve()
        if not logo.is_file():
            raise RenderError(f"logo asset not found: {logo}")

    music: Path | None = None
    if music_path is not None:
        music = Path(music_path).resolve()
        if not music.is_file():
            raise RenderError(f"music asset not found: {music}")

    subtitle_file: str | None = None
    cue_list = [c for c in (cues or []) if c.end > c.start and c.text.strip()]
    if cue_list:
        subtitle_file = "captions.ass"
        write_ass(
            cue_list,
            out.parent / subtitle_file,
            width=width,
            height=height,
            font_name=font_name,
            margin_v_fraction=subtitle_margin_v,
        )

    reframe_info = {
        "requested": reframe,
        "effective": reframe,
        "motion_used": False,
        "fallback": False,
        "reason": "",
        "crop_fraction": 0.5,
    }
    if reframe == "motion":
        motion = analyze_motion(settings, src, start, duration)
        reframe_info["motion"] = motion.to_dict()
        if motion.available and motion.smoothed_x is not None:
            reframe_info.update(
                {"effective": "motion", "motion_used": True, "crop_fraction": motion.smoothed_x}
            )
        else:
            reframe_info.update({"effective": "crop", "fallback": True, "reason": motion.reason})

    command = build_ffmpeg_command(
        settings,
        source=src,
        output=out,
        start=start,
        duration=duration,
        width=width,
        height=height,
        fps=fps,
        crf=crf,
        preset=preset,
        audio_bitrate=audio_bitrate,
        subtitle_file=subtitle_file,
        reframe=reframe,
        crop_fraction=reframe_info["crop_fraction"],
        logo_path=logo,
        logo_position=logo_position,
        logo_width_fraction=logo_width_fraction,
        logo_opacity=logo_opacity,
        has_audio=has_audio,
        music_path=music,
        music_volume=music_volume,
        normalize_audio=normalize_audio,
        loop_music=loop_music,
        fade_out=fade_out,
    )
    try:
        proc = run_command(command, cwd=out.parent, timeout=timeout)
    except MediaError as exc:
        raise RenderError(str(exc)) from exc
    if proc.returncode != 0 or not out.is_file() or out.stat().st_size == 0:
        tail = (proc.stderr or proc.stdout or "").strip()[-800:]
        raise RenderError(f"ffmpeg failed (exit {proc.returncode}) rendering {out.name}: {tail}")

    return {
        "path": str(out),
        "width": width,
        "height": height,
        "fps": fps,
        "requested_duration": round(duration, 3),
        "subtitles_applied": bool(subtitle_file),
        "subtitle_file": subtitle_file,
        "subtitle_cues": len(cue_list),
        "logo_applied": logo is not None,
        "logo_asset": str(logo) if logo is not None else None,
        "logo_position": logo_position if logo is not None else None,
        "music_applied": music is not None,
        "music_asset": str(music) if music is not None else None,
        "music_volume": music_volume if music is not None else None,
        "normalized": bool(normalize_audio),
        "fade_out": fade_out if music is not None else 0.0,
        "music_ducking": music_ducking if music is not None else "none",
        "reframe": reframe_info,
    }
