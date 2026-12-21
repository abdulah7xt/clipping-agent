"""FFmpeg-based visual/audio quality analysis.

Used twice:
  * before clip selection, to prefer strong (moving, sharp, audible) windows;
  * during validation, to independently check the rendered file for black
    frames, long freezes, heavy blur and effectively silent audio.

Everything runs locally through FFmpeg filters (blackdetect, freezedetect,
blurdetect, signalstats, silencedetect, volumedetect).  No model downloads and
no third-party services are involved.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .config import Settings
from .media import MediaError, run_command

BLACK_PIX_TH = 0.10
BLACK_MIN_DURATION = 0.3
FREEZE_NOISE_DB = -55
FREEZE_MIN_DURATION = 0.8
SILENCE_NOISE_DB = -45
SILENCE_MIN_DURATION = 0.8
SAMPLE_FPS = 2
ANALYSIS_WIDTH = 160

DARK_YAVG = 24.0
BRIGHT_YAVG = 235.0
BLUR_WARN = 12.0
BLUR_FAIL = 30.0
SILENT_MAX_DB = -60.0
SILENT_MEAN_DB = -50.0

_FRAME_RE = re.compile(r"^frame:\s*\d+.*pts_time:([0-9.]+)")
_METRIC_RE = re.compile(r"^lavfi\.(blur|signalstats\.(?:YAVG|YDIF))=(.+)$")
_BLACK_RE = re.compile(
    r"black_start:([0-9.]+)\s+black_end:([0-9.]+)\s+black_duration:([0-9.]+)"
)
_FREEZE_TOKEN_RE = re.compile(r"freeze_(start|duration|end):\s*([0-9.]+)")
_SILENCE_TOKEN_RE = re.compile(r"silence_(start|end):\s*([0-9.]+)")
_VOLUME_RE = re.compile(r"(mean|max)_volume:\s*(-?[0-9.]+|-inf)\s*dB", re.IGNORECASE)


@dataclass(frozen=True)
class Interval:
    start: float
    end: float

    @property
    def duration(self) -> float:
        return round(max(0.0, self.end - self.start), 3)

    def to_dict(self) -> dict:
        return {"start": round(self.start, 3), "end": round(self.end, 3), "duration": self.duration}


@dataclass(frozen=True)
class FrameSample:
    t: float
    blur: float | None = None
    yavg: float | None = None
    ydif: float | None = None

    def to_dict(self) -> dict:
        return {"t": self.t, "blur": self.blur, "yavg": self.yavg, "ydif": self.ydif}


def _overlap(start_a: float, end_a: float, start_b: float, end_b: float) -> float:
    return max(0.0, min(end_a, end_b) - max(start_a, start_b))


def _overlap_ratio(intervals: list[Interval], start: float, end: float) -> float:
    duration = max(1e-6, end - start)
    covered = sum(_overlap(start, end, item.start, item.end) for item in intervals)
    return round(min(1.0, covered / duration), 4)


def _finite(value: float | None) -> bool:
    return value is not None and value == value and abs(value) != float("inf")


def _parse_samples(stdout: str) -> list[FrameSample]:
    samples: list[FrameSample] = []
    current_t: float | None = None
    blur: float | None = None
    yavg: float | None = None
    ydif: float | None = None

    def flush() -> None:
        nonlocal blur, yavg, ydif
        if current_t is not None:
            samples.append(FrameSample(round(current_t, 3), blur, yavg, ydif))
        blur = yavg = ydif = None

    for raw_line in stdout.splitlines():
        line = raw_line.strip()
        frame = _FRAME_RE.match(line)
        if frame:
            flush()
            current_t = float(frame.group(1))
            continue
        if current_t is None:
            continue
        metric = _METRIC_RE.match(line)
        if not metric:
            continue
        key, raw_value = metric.group(1), metric.group(2).strip()
        try:
            value = float(raw_value)
        except ValueError:
            value = None
        if value is not None and not _finite(value):
            value = None
        if key == "blur":
            blur = value
        elif key == "signalstats.YAVG":
            yavg = value
        elif key == "signalstats.YDIF":
            ydif = value
    flush()
    return samples


def _parse_black(stderr: str) -> list[Interval]:
    return [
        Interval(round(float(start), 3), round(float(end), 3))
        for start, end, _duration in _BLACK_RE.findall(stderr)
        if float(end) > float(start)
    ]


def _parse_tokens(stderr: str, token_re: re.Pattern[str], duration: float, prefix: str) -> list[Interval]:
    intervals: list[Interval] = []
    pending_start: float | None = None
    pending_duration: float | None = None
    for match in token_re.finditer(stderr):
        kind, raw_value = match.group(1), float(match.group(2))
        if kind == "start":
            if pending_start is not None:
                end = pending_start + pending_duration if pending_duration is not None else duration
                if end > pending_start:
                    intervals.append(Interval(round(pending_start, 3), round(min(end, duration or end), 3)))
            pending_start = raw_value
            pending_duration = None
        elif kind == "duration":
            pending_duration = raw_value
        elif kind == "end" and pending_start is not None:
            if raw_value > pending_start:
                intervals.append(Interval(round(pending_start, 3), round(raw_value, 3)))
            pending_start = None
            pending_duration = None
    if pending_start is not None:
        end = pending_start + pending_duration if pending_duration is not None else duration
        if end is not None and end > pending_start:
            intervals.append(Interval(round(pending_start, 3), round(end, 3)))
    return intervals


def _parse_audio(stderr: str, duration: float) -> tuple[list[Interval], float | None, float | None]:
    silence = _parse_tokens(stderr, _SILENCE_TOKEN_RE, duration, "silence")
    mean_db: float | None = None
    max_db: float | None = None
    for label, raw_value in _VOLUME_RE.findall(stderr):
        value = None if raw_value.lower() == "-inf" else float(raw_value)
        if label.lower() == "mean":
            mean_db = value
        else:
            max_db = value
    return silence, mean_db, max_db


@dataclass
class QualityReport:
    path: str
    duration: float
    samples: list[FrameSample] = field(default_factory=list)
    black_intervals: list[Interval] = field(default_factory=list)
    freeze_intervals: list[Interval] = field(default_factory=list)
    silence_intervals: list[Interval] = field(default_factory=list)
    audio_mean_db: float | None = None
    audio_max_db: float | None = None
    error: str = ""
    audio_error: str = ""

    @property
    def ok(self) -> bool:
        return not self.error and bool(self.samples)

    def to_dict(self, *, include_samples: bool = False) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "path": self.path,
            "duration": round(self.duration, 3),
            "sample_count": len(self.samples),
            "black_intervals": [item.to_dict() for item in self.black_intervals],
            "freeze_intervals": [item.to_dict() for item in self.freeze_intervals],
            "silence_intervals": [item.to_dict() for item in self.silence_intervals],
            "audio_mean_db": self.audio_mean_db,
            "audio_max_db": self.audio_max_db,
            "error": self.error,
            "audio_error": self.audio_error,
        }
        if include_samples:
            payload["samples"] = [sample.to_dict() for sample in self.samples]
        return payload

    def window(self, start: float, end: float) -> "WindowQuality":
        duration = max(1e-6, end - start)
        selected = [s for s in self.samples if start <= s.t < end]
        if not selected and self.samples:
            nearest = min(self.samples, key=lambda s: abs(s.t - start))
            selected = [nearest]
        blurs = [s.blur for s in selected if _finite(s.blur)]
        brights = [s.yavg for s in selected if _finite(s.yavg)]
        motions = [s.ydif for s in selected if _finite(s.ydif)]
        sharpness = round(sum(blurs) / len(blurs), 3) if blurs else None
        brightness = round(sum(brights) / len(brights), 2) if brights else None
        motion = round(sum(motions) / len(motions), 2) if motions else 0.0
        dark_ratio = round(len([y for y in brights if y < DARK_YAVG]) / len(brights), 4) if brights else 0.0
        frozen_ratio = _overlap_ratio(self.freeze_intervals, start, end)
        black_ratio = _overlap_ratio(self.black_intervals, start, end)
        silent_ratio = _overlap_ratio(self.silence_intervals, start, end)

        brightness_score = 0.5
        if brightness is not None:
            if brightness >= BRIGHT_YAVG:
                brightness_score = 0.2
            else:
                brightness_score = max(0.0, min(1.0, (brightness - 16.0) / 110.0))
        sharpness_score = 0.5
        if sharpness is not None:
            sharpness_score = max(0.0, min(1.0, (18.0 - sharpness) / 13.0))
        score = (
            0.35 * (1.0 - frozen_ratio)
            + 0.20 * (1.0 - black_ratio)
            + 0.15 * (1.0 - silent_ratio)
            + 0.15 * brightness_score
            + 0.15 * sharpness_score
        )

        notes: list[str] = []
        if frozen_ratio >= 0.6:
            notes.append(f"frozen for {frozen_ratio:.0%} of the window")
        if black_ratio >= 0.3:
            notes.append(f"black for {black_ratio:.0%} of the window")
        if dark_ratio >= 0.5:
            notes.append("mostly dark frames")
        if silent_ratio >= 0.5:
            notes.append("mostly silent audio")
        if sharpness is not None and sharpness > BLUR_WARN:
            notes.append(f"soft/blurry (blur {sharpness:g})")
        if brightness is not None and brightness < DARK_YAVG:
            notes.append(f"very dark (brightness {brightness:g})")
        if brightness is not None and brightness > BRIGHT_YAVG:
            notes.append(f"very bright (brightness {brightness:g})")

        return WindowQuality(
            start=round(start, 3),
            end=round(end, 3),
            duration=round(duration, 3),
            motion=motion,
            frozen_ratio=frozen_ratio,
            black_ratio=black_ratio,
            silent_ratio=silent_ratio,
            dark_ratio=dark_ratio,
            sharpness=sharpness,
            brightness=brightness,
            score=round(max(0.0, min(1.0, score)), 4),
            notes=tuple(notes),
        )


@dataclass(frozen=True)
class WindowQuality:
    start: float
    end: float
    duration: float
    motion: float
    frozen_ratio: float
    black_ratio: float
    silent_ratio: float
    dark_ratio: float
    sharpness: float | None
    brightness: float | None
    score: float
    notes: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "start": self.start,
            "end": self.end,
            "duration": self.duration,
            "motion": self.motion,
            "frozen_ratio": self.frozen_ratio,
            "black_ratio": self.black_ratio,
            "silent_ratio": self.silent_ratio,
            "dark_ratio": self.dark_ratio,
            "sharpness": self.sharpness,
            "brightness": self.brightness,
            "score": self.score,
            "notes": list(self.notes),
        }


def _tail(text: str, limit: int = 500) -> str:
    return " ".join((text or "").strip().split())[-limit:]


def analyze_media_quality(
    settings: Settings,
    media_path: str | Path,
    *,
    has_audio: bool = True,
    duration: float | None = None,
    sample_fps: int = SAMPLE_FPS,
    timeout: float = 240,
) -> QualityReport:
    """Analyze a local media file with FFmpeg filters (never raises)."""
    path = Path(media_path)
    if not settings.ffmpeg_bin:
        return QualityReport(path=str(path), duration=float(duration or 0), error="ffmpeg not found")
    if not path.is_file():
        return QualityReport(path=str(path), duration=float(duration or 0), error="media file not found")

    video_filters = (
        f"scale={ANALYSIS_WIDTH}:-2,"
        f"blackdetect=d={BLACK_MIN_DURATION}:pix_th={BLACK_PIX_TH},"
        f"freezedetect=n={FREEZE_NOISE_DB}dB:d={FREEZE_MIN_DURATION},"
        f"fps={sample_fps},"
        "blurdetect=block_width=16:block_height=16,"
        "signalstats,metadata=print:file=-"
    )
    try:
        proc = run_command(
            [
                settings.ffmpeg_bin,
                "-hide_banner",
                "-nostats",
                "-i",
                str(path),
                "-an",
                "-vf",
                video_filters,
                "-f",
                "null",
                "-",
            ],
            timeout=timeout,
        )
    except MediaError as exc:
        return QualityReport(path=str(path), duration=float(duration or 0), error=str(exc))
    if proc.returncode != 0:
        return QualityReport(
            path=str(path),
            duration=float(duration or 0),
            error=f"visual quality analysis failed: {_tail(proc.stderr or proc.stdout)}",
        )

    samples = _parse_samples(proc.stdout or "")
    inferred = samples[-1].t + 1.0 / max(1, sample_fps) if samples else 0.0
    media_duration = float(duration) if duration and duration > 0 else inferred
    black = _parse_black(proc.stderr or "")
    freeze = _parse_tokens(proc.stderr or "", _FREEZE_TOKEN_RE, media_duration, "freeze")

    silence: list[Interval] = []
    mean_db: float | None = None
    max_db: float | None = None
    audio_error = ""
    if has_audio:
        audio_filter = (
            f"silencedetect=noise={SILENCE_NOISE_DB}dB:d={SILENCE_MIN_DURATION},volumedetect"
        )
        try:
            audio_proc = run_command(
                [
                    settings.ffmpeg_bin,
                    "-hide_banner",
                    "-nostats",
                    "-i",
                    str(path),
                    "-vn",
                    "-af",
                    audio_filter,
                    "-f",
                    "null",
                    "-",
                ],
                timeout=timeout,
            )
            if audio_proc.returncode == 0:
                silence, mean_db, max_db = _parse_audio(audio_proc.stderr or "", media_duration)
            else:
                audio_error = f"audio quality analysis failed: {_tail(audio_proc.stderr)}"
        except MediaError as exc:
            audio_error = str(exc)

    return QualityReport(
        path=str(path),
        duration=round(media_duration, 3),
        samples=samples,
        black_intervals=black,
        freeze_intervals=freeze,
        silence_intervals=silence,
        audio_mean_db=round(mean_db, 2) if mean_db is not None else None,
        audio_max_db=round(max_db, 2) if max_db is not None else None,
        audio_error=audio_error,
    )
