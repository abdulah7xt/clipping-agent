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
    interest: dict | None = None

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

# Interest heuristics are normalized, explainable signals - never a probability
# or an engagement prediction. Weights are documented and fixed.
INTEREST_WEIGHTS = {"motion": 0.30, "sustained": 0.25, "burst": 0.20, "static": 0.15, "audio": 0.10}
MIN_INTEREST_SAMPLES = 3
SIMILARITY_THRESHOLD = 0.85
INTEREST_SCORE_WEIGHT = 6.0
TECHNICAL_SCORE_WEIGHT = 3.0


def _pacing_penalty(cut_count: int, duration: float) -> tuple[float, str]:
    """Too many cuts per second reads as noise, not interest."""
    if duration <= 0:
        return 0.0, ""
    cuts_per_second = cut_count / duration
    if cuts_per_second <= 4.0:
        return 0.0, ""
    penalty = -min(6.0, (cuts_per_second - 4.0) * 2.0)
    return penalty, f"over-fragmented ({cuts_per_second:.1f} cuts/s)"


def _clamp01(value: float) -> float:
    return max(0.0, min(1.0, value))


def _interest(quality: QualityReport | None, start: float, end: float) -> dict:
    """Explainable relative-interest estimate from local frame/audio samples."""
    if quality is None or quality.error:
        return {"available": False, "score": 0.5, "components": {}, "notes": ["quality analysis unavailable; neutral interest"]}
    samples = [s for s in quality.samples if start <= s.t < end and s.ydif is not None]
    if len(samples) < MIN_INTEREST_SAMPLES:
        return {
            "available": False,
            "score": 0.5,
            "components": {},
            "notes": [f"insufficient frame samples ({len(samples)})"],
        }
    motions = [max(0.0, float(s.ydif)) for s in samples]
    all_motions = sorted(max(0.0, float(s.ydif)) for s in quality.samples if s.ydif is not None)
    if len(all_motions) < MIN_INTEREST_SAMPLES:
        return {"available": False, "score": 0.5, "components": {}, "notes": ["insufficient source samples"]}
    global_p75 = all_motions[int(round(0.75 * (len(all_motions) - 1)))]
    global_p90 = all_motions[int(round(0.90 * (len(all_motions) - 1)))]
    mean_motion = sum(motions) / len(motions)
    threshold = max(global_p75, 1.0)
    sustained = len([value for value in motions if value >= threshold]) / len(motions)
    rolling = [sum(motions[i : i + 3]) / 3.0 for i in range(max(1, len(motions) - 2))]
    burst = max(rolling) if rolling else mean_motion
    window = quality.window(start, end)
    components = {
        "motion": _clamp01(mean_motion / max(global_p75, 1.0)),
        "sustained": _clamp01(sustained),
        "burst": _clamp01(burst / max(global_p90, 1.0)),
        "static": _clamp01(1.0 - window.frozen_ratio),
    }
    notes: list[str] = []
    if window.silent_ratio >= 0.9:
        components["audio"] = 0.0
        notes.append("mostly silent window")
    elif window.silent_ratio > 0.0:
        components["audio"] = _clamp01(1.0 - window.silent_ratio)
    else:
        notes.append("no audio penalty (audio may be absent)")
    weights = {key: INTEREST_WEIGHTS[key] for key in components}
    total = sum(weights.values())
    score = sum(components[key] * weights[key] for key in components) / total
    if sustained < 0.2:
        notes.append("isolated activity rather than a sustained event")
    if mean_motion < 3.0:
        notes.append("low visual activity")
    return {
        "available": True,
        "score": round(_clamp01(score), 4),
        "components": {key: round(value, 4) for key, value in components.items()},
        "notes": notes,
    }


def _signature(quality: QualityReport | None, start: float, end: float) -> tuple[int, ...] | None:
    if quality is None or quality.error:
        return None
    samples = [s for s in quality.samples if start <= s.t < end and s.yavg is not None]
    if len(samples) < 2:
        return None
    return tuple(int(s.yavg // 12) for s in samples[:10])


def _similarity(first: tuple[int, ...], second: tuple[int, ...]) -> float:
    if not first or not second:
        return 0.0
    length = min(len(first), len(second))
    return sum(1 for index in range(length) if first[index] == second[index]) / length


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

    def score_window(start: float) -> tuple[float, str, dict | None, dict]:
        end = start + target
        inner = [c for c in cuts if start + 0.3 < c < end - 0.3]
        on_cut = any(abs(c - start) <= 0.15 for c in cuts)
        # Starting on a scene cut avoids clipping mid-action; it outweighs one
        # extra mid-window cut so selected clips open cleanly.
        score = 2.0 * len(inner) + (2.5 if on_cut else 0.0) + (0.5 if start <= 0.05 else 0.0)
        pacing_penalty, pacing_note = _pacing_penalty(len(inner), target)
        score += pacing_penalty
        parts = []
        parts.append(f"{len(inner)} scene change(s) inside")
        if pacing_note:
            parts.append(pacing_note)
        if on_cut:
            parts.append("starts on a scene cut")
        if start <= 0.05:
            parts.append("includes the opening")
        window_quality: dict | None = None
        if quality is not None and not quality.error:
            wq = quality.window(start, end)
            window_quality = wq.to_dict()
            score += TECHNICAL_SCORE_WEIGHT * wq.score
            parts.append(f"quality {wq.score:.2f}")
            if wq.notes:
                parts.append("; ".join(wq.notes))
        interest = _interest(quality, start, end)
        score += INTEREST_SCORE_WEIGHT * float(interest.get("score") or 0.0)
        parts.append(f"interest {interest.get('score')} {interest.get('components') or {}}")
        if interest.get("notes"):
            parts.append("; ".join(interest["notes"]))
        return score, "; ".join(parts), window_quality, interest

    ranked = []
    for start in sorted(starts):
        score, reason, window_quality, interest = score_window(start)
        ranked.append((score, start, reason, window_quality, interest))
    ranked.sort(key=lambda item: (-item[0], item[1]))

    chosen: list[tuple[float, float, float, str, dict | None, dict]] = []
    chosen_signatures: list[tuple[int, ...] | None] = []
    gap = max(0.0, brief.selection.min_gap_seconds)
    for score, start, reason, window_quality, interest in ranked:
        end = round(start + target, 3)
        conflict = False
        for c_start, c_end, _, _, _, _ in chosen:
            non_conflict = (end + gap <= c_start + 1e-6) or (start >= c_end + gap - 1e-6)
            if not non_conflict:
                conflict = True
                break
        if conflict:
            continue
        signature = _signature(quality, start, end)
        if signature is not None and any(
            other is not None and _similarity(signature, other) >= SIMILARITY_THRESHOLD
            for other in chosen_signatures
        ):
            result.notes.append(f"skipped visually redundant window at {start:g}s")
            continue
        chosen.append((start, end, score, reason, window_quality, interest))
        chosen_signatures.append(signature)
        if len(chosen) >= want:
            break

    if not chosen and target > 0:
        fallback_quality = None
        fallback_interest = _interest(quality, 0.0, target)
        if quality is not None and not quality.error:
            fallback_quality = quality.window(0.0, target).to_dict()
        chosen.append((0.0, target, 0.0, "fallback: full target window from the start", fallback_quality, fallback_interest))

    chosen.sort(key=lambda item: item[0])
    for idx, (start, end, score, reason, window_quality, interest) in enumerate(chosen, start=1):
        result.windows.append(
            ClipWindow(
                index=idx,
                start=round(start, 3),
                end=round(end, 3),
                score=round(score, 2),
                reason=reason,
                quality=window_quality,
                interest=interest,
            )
        )
    if len(result.windows) < want:
        result.notes.append(
            f"Requested {want} clips but only {len(result.windows)} non-overlapping window(s) fit "
            f"in {info.duration:.1f}s with a {target:g}s target and min gap {gap:g}s."
        )
    return result
