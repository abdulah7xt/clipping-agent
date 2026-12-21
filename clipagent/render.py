"""FFmpeg rendering: trim, reframe, burn subtitles, overlay logo, export H.264/AAC."""

from __future__ import annotations

import re
from pathlib import Path

from .config import Settings
from .media import MediaError, run_command
from .subtitles import Cue, write_ass

AUDIO_BITRATE_RE = re.compile(r"^\d{2,3}k$")
LOGO_POSITIONS = ("top-left", "top-right", "bottom-left", "bottom-right")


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
    logo_path: Path | None = None,
    logo_position: str = "bottom-right",
    logo_width_fraction: float = 0.18,
    logo_opacity: float = 0.9,
    has_audio: bool = True,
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

    args += ["-filter_complex", ";".join(chains), "-map", final_label]
    if has_audio:
        args += ["-map", "0:a:0?"]
    else:
        args += ["-map", f"{silent_index}:a:0"]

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
    logo_path: str | Path | None = None,
    logo_position: str = "bottom-right",
    logo_width_fraction: float = 0.18,
    logo_opacity: float = 0.9,
    has_audio: bool = True,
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

    subtitle_file: str | None = None
    cue_list = [c for c in (cues or []) if c.end > c.start and c.text.strip()]
    if cue_list:
        subtitle_file = "captions.ass"
        write_ass(cue_list, out.parent / subtitle_file, width=width, height=height, font_name=font_name)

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
        logo_path=logo,
        logo_position=logo_position,
        logo_width_fraction=logo_width_fraction,
        logo_opacity=logo_opacity,
        has_audio=has_audio,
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
    }
