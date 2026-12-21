"""FFmpeg/ffprobe helpers and synthetic test-media generation."""

from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

from .config import Settings


class MediaError(RuntimeError):
    """Raised when ffmpeg/ffprobe is missing or fails."""


@dataclass(frozen=True)
class MediaInfo:
    path: str
    duration: float
    width: int
    height: int
    fps: float
    video_codec: str
    has_audio: bool
    size_bytes: int
    pix_fmt: str = ""
    audio_codec: str = ""
    bit_rate: int = 0


def run_command(args: list, *, cwd: Path | None = None, timeout: float = 600) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(
            [str(a) for a in args],
            cwd=str(cwd) if cwd else None,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
    except FileNotFoundError as exc:
        raise MediaError(f"executable not found: {args[0]}") from exc
    except subprocess.TimeoutExpired as exc:
        raise MediaError(f"command timed out after {timeout}s") from exc


def _require_ffmpeg(settings: Settings) -> None:
    if not settings.ffmpeg_bin or not settings.ffprobe_bin:
        raise MediaError(
            "FFmpeg/ffprobe not found. Install FFmpeg or set FFMPEG_BIN and FFPROBE_BIN "
            "(see README: project-local tools/ffmpeg is detected automatically)."
        )


def _rate(value: str | None) -> float:
    if not value:
        return 0.0
    try:
        return float(Fraction(value))
    except (ValueError, ZeroDivisionError):
        return 0.0


def probe(settings: Settings, media_path: str | Path) -> MediaInfo:
    """Inspect a media file with ffprobe."""
    _require_ffmpeg(settings)
    path = Path(media_path)
    if not path.is_file():
        raise MediaError(f"media file not found: {path}")
    proc = run_command(
        [
            settings.ffprobe_bin, "-v", "error", "-print_format", "json",
            "-show_format", "-show_streams", str(path),
        ],
        timeout=120,
    )
    if proc.returncode != 0:
        raise MediaError(f"ffprobe failed for {path.name}: {proc.stderr.strip()[-500:]}")
    try:
        data = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise MediaError(f"ffprobe returned invalid JSON for {path.name}") from exc

    streams = data.get("streams", [])
    video = next((s for s in streams if s.get("codec_type") == "video"), None)
    if video is None:
        raise MediaError(f"{path.name} has no video stream")
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    has_audio = audio is not None

    fmt = data.get("format", {})
    duration = 0.0
    for candidate in (fmt.get("duration"), video.get("duration")):
        try:
            duration = float(candidate)
        except (TypeError, ValueError):
            duration = 0.0
        if duration > 0:
            break
    if duration <= 0:
        raise MediaError(f"could not determine duration of {path.name}")

    fps = _rate(video.get("avg_frame_rate")) or _rate(video.get("r_frame_rate"))
    return MediaInfo(
        path=str(path.resolve()),
        duration=round(duration, 3),
        width=int(video.get("width") or 0),
        height=int(video.get("height") or 0),
        fps=round(fps, 3),
        video_codec=str(video.get("codec_name") or ""),
        has_audio=has_audio,
        size_bytes=path.stat().st_size,
        pix_fmt=str(video.get("pix_fmt") or ""),
        audio_codec=str(audio.get("codec_name") or "") if audio else "",
        bit_rate=int(fmt.get("bit_rate") or 0) if str(fmt.get("bit_rate") or "").isdigit() else 0,
    )


def generate_synthetic_footage(
    settings: Settings,
    output_path: str | Path,
    *,
    total_seconds: float = 36.0,
    segment_seconds: float = 6.0,
    width: int = 640,
    height: int = 360,
    fps: int = 25,
) -> Path:
    """Create an original, locally generated test clip with hard scene changes.

    Uses FFmpeg lavfi sources only (no downloads, no third-party material).
    """
    if not settings.ffmpeg_bin:
        raise MediaError("ffmpeg not found; cannot generate synthetic footage")
    output = Path(output_path)
    output.parent.mkdir(parents=True, exist_ok=True)
    count = max(1, int(round(total_seconds / segment_seconds)))
    sources = ["testsrc2", "smptebars", "testsrc", "rgbtestsrc"]
    args: list = [settings.ffmpeg_bin, "-y", "-hide_banner", "-loglevel", "error"]
    for i in range(count):
        src = sources[i % len(sources)]
        args += ["-f", "lavfi", "-i", f"{src}=size={width}x{height}:rate={fps}:duration={segment_seconds}"]
    args += ["-f", "lavfi", "-i", f"sine=frequency=330:sample_rate=44100:duration={count * segment_seconds}"]
    # Slowly cycle the hue of every segment so even the bar/color test
    # patterns keep changing frame to frame (freeze detection stays clean).
    segment_filters = [
        f"[{i}:v]hue=h=t*24+{i * 37}:s=1,format=yuv420p[s{i}]" for i in range(count)
    ]
    concat_inputs = "".join(f"[s{i}]" for i in range(count))
    filter_complex = ";".join(segment_filters) + f";{concat_inputs}concat=n={count}:v=1:a=0[v]"
    args += [
        "-filter_complex", filter_complex,
        "-map", "[v]", "-map", f"{count}:a",
        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "96k", "-shortest", "-movflags", "+faststart",
        str(output),
    ]
    proc = run_command(args, timeout=300)
    if proc.returncode != 0 or not output.is_file():
        raise MediaError(f"failed to generate synthetic footage: {proc.stderr.strip()[-500:]}")
    return output.resolve()


def generate_demo_logo(settings: Settings, output_path: str | Path, *, width: int = 180, height: int = 64) -> Path:
    """Create a small semi-transparent PNG used as a synthetic brand logo."""
    if not settings.ffmpeg_bin:
        raise MediaError("ffmpeg not found; cannot generate demo logo")
    output = Path(output_path)
    output.parent.mkdir(parents=True, exist_ok=True)
    proc = run_command(
        [
            settings.ffmpeg_bin, "-y", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", f"color=c=0xE11D48:s={width}x{height},format=rgba,colorchannelmixer=aa=0.85",
            "-frames:v", "1", "-update", "1", str(output),
        ],
        timeout=120,
    )
    if proc.returncode != 0 or not output.is_file():
        raise MediaError(f"failed to generate demo logo: {proc.stderr.strip()[-500:]}")
    return output.resolve()
