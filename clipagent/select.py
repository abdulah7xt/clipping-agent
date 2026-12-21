"""Clip selection: scene detection via FFmpeg plus deterministic window scoring."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from .brief import CampaignBrief
from .config import Settings
from .media import MediaError, MediaInfo, run_command
from .quality import QualityReport


class SelectionError(RuntimeError):
    """Raised when no valid clip window can be selected."""


@dataclass(frozen=True)
class ClipWindow:
    index: int
    start: float
    end: float
    score: float
    reason: str
    quality: dict | None = None

    @property
    def duration(self) -> float:
        return round(self.end - self.start, 3)


@dataclass
class SelectionResult:
    windows: list[ClipWindow] = field(default_factory=list)
    target_duration: float = 0.0
    scene_cuts: list[float] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


_CUT_RE = re.compile(r"pts_time:([0-9]*\.?[0-9]+)")


def detect_scene_cuts(settings: Settings, media_path: str | Path, threshold: float = 0.3) -> list[float]:
    """Return timestamps (seconds) of scene changes detected by FFmpeg."""
    if not settings.ffmpeg_bin:
        raise MediaError("ffmpeg not found; cannot detect scenes")
    proc = run_command(
        [
            settings.ffmpeg_bin, "-hide_banner", "-nostats", "-i", str(media_path), "-an",
            "-vf", f"select='gt(scene,{threshold})',metadata=print:file=-",
            "-f", "null", "-",
        ],
        timeout=300,
    )
    if proc.returncode != 0:
        raise MediaError(f"scene detection failed: {proc.stderr.strip()[-500:]}")
    cuts = sorted({round(float(m), 3) for m in _CUT_RE.findall(proc.stdout)})
    return [c for c in cuts if c > 0.0]


def select_clips(
    info: MediaInfo,
    brief: CampaignBrief,
    scene_cuts: list[float],
    quality: QualityReport | None = None,
) -> SelectionResult:
    """Pick up to clip_count non-overlapping windows inside the duration rules.

    When a ``QualityReport`` is supplied (from :mod:`clipagent.quality`), each
    candidate window is also scored for motion, darkness, freezes, sharpness
    and audio level.  Strong-looking windows win ties over weak/black/silent
    ones, and the reason string explains why a window was chosen.
    """
    min_s = brief.duration.min_seconds
    max_s = brief.duration.max_seconds
    want = brief.selection.clip_count
    result = SelectionResult(scene_cuts=list(scene_cuts))

    if info.duration + 1e-6 < min_s:
        raise SelectionError(
            f"source {Path(info.path).name} is {info.duration:.1f}s long, shorter than the campaign "
            f"minimum of {min_s:g}s. Provide longer footage or lower duration.min in the brief."
        )
    if max_s < min_s:
        raise SelectionError("duration.max is smaller than duration.min")

    target = round(min(max_s, info.duration), 3)
    result.target_duration = target
    span = max(0.0, round(info.duration - target, 3))
    cuts = [c for c in scene_cuts if 0.0 < c < info.duration]

    starts: set[float] = {0.0, span}
    for cut in cuts:
        if cut <= span:
            starts.add(round(cut, 3))
        pre = cut - 0.4
        if 0.0 <= pre <= span:
            starts.add(round(pre, 3))
    if span > 0:
        for i in range(1, 8):
            starts.add(round(span * i / 8, 3))

    def score_window(start: float) -> tuple[float, str, dict | None]:
        end = start + target
        inner = [c for c in cuts if start + 0.3 < c < end - 0.3]
        on_cut = any(abs(c - start) <= 0.15 for c in cuts)
        # Starting on a scene cut avoids clipping mid-action; it outweighs one
        # extra mid-window cut so selected clips open cleanly.
        score = 2.0 * len(inner) + (2.5 if on_cut else 0.0) + (0.5 if start <= 0.05 else 0.0)
        parts = []
        parts.append(f"{len(inner)} scene change(s) inside")
        if on_cut:
            parts.append("starts on a scene cut")
        if start <= 0.05:
            parts.append("includes the opening")
        window_quality: dict | None = None
        if quality is not None and not quality.error:
            wq = quality.window(start, end)
            window_quality = wq.to_dict()
            score += 4.0 * wq.score
            parts.append(f"quality {wq.score:.2f}")
            if wq.notes:
                parts.append("; ".join(wq.notes))
        return score, "; ".join(parts), window_quality

    ranked = []
    for start in sorted(starts):
        score, reason, window_quality = score_window(start)
        ranked.append((score, start, reason, window_quality))
    ranked.sort(key=lambda item: (-item[0], item[1]))

    chosen: list[tuple[float, float, float, str, dict | None]] = []
    gap = max(0.0, brief.selection.min_gap_seconds)
    for score, start, reason, window_quality in ranked:
        end = round(start + target, 3)
        conflict = False
        for c_start, c_end, _, _, _ in chosen:
            non_conflict = (end + gap <= c_start + 1e-6) or (start >= c_end + gap - 1e-6)
            if not non_conflict:
                conflict = True
                break
        if conflict:
            continue
        chosen.append((start, end, score, reason, window_quality))
        if len(chosen) >= want:
            break

    if not chosen and target > 0:
        fallback_quality = None
        if quality is not None and not quality.error:
            fallback_quality = quality.window(0.0, target).to_dict()
        chosen.append((0.0, target, 0.0, "fallback: full target window from the start", fallback_quality))

    chosen.sort(key=lambda item: item[0])
    for idx, (start, end, score, reason, window_quality) in enumerate(chosen, start=1):
        result.windows.append(
            ClipWindow(
                index=idx,
                start=round(start, 3),
                end=round(end, 3),
                score=round(score, 2),
                reason=reason,
                quality=window_quality,
            )
        )
    if len(result.windows) < want:
        result.notes.append(
            f"Requested {want} clips but only {len(result.windows)} non-overlapping window(s) fit "
            f"in {info.duration:.1f}s with a {target:g}s target and min gap {gap:g}s."
        )
    return result
