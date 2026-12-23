"""Motion-guided reframing from sampled grayscale frames.

This is motion-centroid analysis, NOT object detection or semantic subject
tracking. When motion is diffuse, absent or inconsistent the caller must fall
back to a stable centered crop.
"""

from __future__ import annotations

import subprocess
from dataclasses import asdict, dataclass
from pathlib import Path

import numpy as np

from .config import Settings
from .media import MediaError

SAMPLE_FPS = 4
ANALYSIS_WIDTH = 64
ANALYSIS_HEIGHT = 36
EMA_ALPHA = 0.35
DEADZONE = 0.06
MAX_STEP = 0.15
MIN_CONFIDENCE = 0.35
METHOD = "motion-centroid"


@dataclass
class MotionReport:
    available: bool
    method: str
    confidence: float
    fallback: bool
    reason: str
    centroid_x: float | None = None
    smoothed_x: float | None = None
    samples: int = 0
    spread: float = 0.0

    def to_dict(self) -> dict:
        return asdict(self)


def _clamp01(value: float) -> float:
    return max(0.0, min(1.0, float(value)))


def centroid_from_columns(columns: np.ndarray) -> float:
    """Normalized 0-1 horizontal centroid of a 1-D motion-energy profile."""
    total = float(np.sum(columns))
    if total <= 1e-9:
        return 0.5
    index = np.arange(len(columns), dtype=np.float64)
    return _clamp01(float(np.sum(columns * index) / total) / max(1, len(columns) - 1))


def smooth_positions(
    positions: list[float],
    *,
    alpha: float = EMA_ALPHA,
    deadzone: float = DEADZONE,
    max_step: float = MAX_STEP,
) -> list[float]:
    """EMA with a deadzone and a per-sample movement cap (deterministic)."""
    result: list[float] = []
    current: float | None = None
    for position in positions:
        value = _clamp01(position)
        if current is None:
            current = value
        else:
            delta = value - current
            if abs(delta) < deadzone:
                delta = 0.0
            delta = max(-max_step, min(max_step, delta))
            current = _clamp01(current + alpha * delta)
        result.append(round(current, 4))
    return result


def _decode_gray(
    settings: Settings,
    source: str | Path,
    start: float,
    duration: float,
    *,
    fps: int,
    width: int,
    height: int,
) -> np.ndarray:
    if not settings.ffmpeg_bin:
        raise MediaError("ffmpeg not found; cannot analyze motion")
    command = [
        settings.ffmpeg_bin, "-hide_banner", "-loglevel", "error", "-nostats",
        "-ss", f"{max(0.0, start):.3f}", "-t", f"{max(0.1, duration):.3f}", "-i", str(source),
        "-an", "-vf", f"fps={fps},scale={width}:{height},format=gray", "-f", "rawvideo", "-",
    ]
    try:
        proc = subprocess.run(command, capture_output=True, timeout=180)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise MediaError(f"motion analysis failed: {exc}") from exc
    if proc.returncode != 0:
        tail = (proc.stderr or b"").decode("utf-8", "replace").strip()[-300:]
        raise MediaError(f"motion analysis failed: {tail}")
    frame_size = width * height
    count = len(proc.stdout) // frame_size
    if count <= 0:
        raise MediaError("motion analysis produced no frames")
    return np.frombuffer(proc.stdout[: count * frame_size], dtype=np.uint8).reshape(count, height, width)


def analyze_motion(
    settings: Settings,
    source: str | Path,
    start: float,
    duration: float,
    *,
    sample_fps: int = SAMPLE_FPS,
    width: int = ANALYSIS_WIDTH,
    height: int = ANALYSIS_HEIGHT,
) -> MotionReport:
    """Estimate a stable horizontal focus position from frame differences."""
    try:
        frames = _decode_gray(
            settings, source, start, duration, fps=sample_fps, width=width, height=height
        )
    except MediaError as exc:
        return MotionReport(False, METHOD, 0.0, True, str(exc))
    if len(frames) < 3:
        return MotionReport(False, METHOD, 0.0, True, f"insufficient frames ({len(frames)})")

    diffs = np.abs(frames[1:].astype(np.int16) - frames[:-1].astype(np.int16)).astype(np.float32)
    per_transition = diffs.mean(axis=(1, 2))
    columns = diffs.mean(axis=(0, 2)).astype(np.float64)
    total = float(columns.sum())
    if total <= 1e-6:
        return MotionReport(False, METHOD, 0.0, True, "no measurable motion", samples=len(diffs))
    centroid = centroid_from_columns(columns)
    concentration = float(columns.max() / total)
    spread = float((columns > columns.mean()).mean())
    per_centroids = [centroid_from_columns(item.mean(axis=0)) for item in diffs]
    consistency = _clamp01(1.0 - float(np.std(per_centroids)) * 4.0)
    motion_strength = _clamp01(float(per_transition.mean()) / 12.0)
    confidence = round(
        _clamp01(0.4 * motion_strength + 0.3 * _clamp01(concentration / 0.2) + 0.3 * consistency), 4
    )
    smoothed = smooth_positions(per_centroids)[-1]
    if confidence < MIN_CONFIDENCE:
        return MotionReport(
            False, METHOD, confidence, True,
            f"low-confidence motion (confidence {confidence:g}, spread {spread:.2f})",
            centroid_x=round(centroid, 4), smoothed_x=smoothed, samples=len(diffs), spread=round(spread, 3),
        )
    return MotionReport(
        True, METHOD, confidence, False, "localized consistent motion",
        centroid_x=round(centroid, 4), smoothed_x=smoothed, samples=len(diffs), spread=round(spread, 3),
    )
