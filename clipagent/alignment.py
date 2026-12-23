"""Cue timestamp validation and honest alignment reporting.

This never invents word timestamps. Without a real speech transcript,
word-level alignment is reported as NOT_ASSESSED.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .subtitles import Cue

NOT_ASSESSED = "NOT_ASSESSED"
PARTIAL = "PARTIAL"
ASSESSED = "ASSESSED"


@dataclass
class CueReport:
    ok: bool
    cues: list[Cue] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    cue_validation: str = "PASS"
    word_level_alignment: str = NOT_ASSESSED
    transcript_source: str = "none"
    word_timestamps_available: bool = False
    dropped: int = 0

    def to_dict(self) -> dict:
        return {
            "ok": self.ok,
            "cues": [{"start": cue.start, "end": cue.end, "text": cue.text} for cue in self.cues],
            "errors": self.errors,
            "warnings": self.warnings,
            "cue_validation": self.cue_validation,
            "word_level_alignment": self.word_level_alignment,
            "transcript_source": self.transcript_source,
            "word_timestamps_available": self.word_timestamps_available,
            "dropped": self.dropped,
        }


def validate_cues(
    cues: list[Cue],
    duration: float,
    *,
    allow_clamp: bool = True,
    min_overlap: float = 0.01,
) -> CueReport:
    """Validate, clamp and de-overlap cues inside a clip duration."""
    report = CueReport(ok=True)
    if duration <= 0:
        report.ok = False
        report.errors.append(f"duration must be positive, got {duration!r}")
        return report

    staged: list[Cue] = []
    for index, cue in enumerate(cues):
        start, end = float(cue.start), float(cue.end)
        text = (cue.text or "").strip()
        if not text:
            report.warnings.append(f"cue {index}: empty text dropped")
            report.dropped += 1
            continue
        if end <= start:
            report.warnings.append(f"cue {index}: non-positive duration dropped")
            report.dropped += 1
            continue
        if start < 0:
            if allow_clamp:
                report.warnings.append(f"cue {index}: negative start clamped to 0")
                start = 0.0
            else:
                report.errors.append(f"cue {index}: negative start {start}")
                continue
        if end > duration:
            if allow_clamp:
                report.warnings.append(f"cue {index}: end {end} clamped to {duration}")
                end = duration
            else:
                report.errors.append(f"cue {index}: end {end} beyond duration {duration}")
                continue
        if end <= start:
            report.warnings.append(f"cue {index}: dropped after clamping")
            report.dropped += 1
            continue
        staged.append(Cue(round(start, 3), round(end, 3), text))

    staged.sort(key=lambda item: (item.start, item.end))
    kept: list[Cue] = []
    for cue in staged:
        if not kept:
            kept.append(cue)
            continue
        previous = kept[-1]
        if cue.start < previous.end - min_overlap:
            overlap = previous.end - cue.start
            report.warnings.append(f"overlapping cues trimmed by {overlap:.3f}s")
            if cue.end - previous.end <= 0.05:
                report.dropped += 1
                continue
            cue = Cue(round(previous.end, 3), cue.end, cue.text)
        kept.append(cue)

    starts = [cue.start for cue in kept]
    if starts != sorted(starts):
        report.errors.append("cues are not monotonic after sorting")
    for index, cue in enumerate(kept):
        span = cue.end - cue.start
        chars_per_second = len(cue.text) / span if span > 0 else 0.0
        if chars_per_second > 20:
            report.warnings.append(f"cue {index}: fast reading ({chars_per_second:.0f} chars/s)")
        elif chars_per_second < 2 and span >= 3:
            report.warnings.append(f"cue {index}: slow reading ({chars_per_second:.1f} chars/s)")
    report.cues = kept
    report.ok = not report.errors
    # Cue validation is NOT word-level alignment. The latter stays
    # NOT_ASSESSED unless genuine word timestamps were supplied.
    report.cue_validation = "FAIL" if report.errors else ("PARTIAL" if report.warnings or report.dropped else "PASS")
    return report


def cues_from_segments(segments: list[dict], duration: float) -> CueReport:
    """Convert STT-like segments without inventing missing timestamps."""
    candidates: list[Cue] = []
    report = CueReport(ok=True)
    for index, segment in enumerate(segments or []):
        text = " ".join(str(segment.get("text") or "").split())
        start, end = segment.get("start"), segment.get("end")
        if not text:
            report.warnings.append(f"segment {index}: empty text skipped")
            continue
        if start is None or end is None:
            report.warnings.append(f"segment {index}: missing timestamp skipped (not invented)")
            continue
        confidence = segment.get("confidence")
        if confidence is not None and float(confidence) < 0.5:
            report.warnings.append(f"segment {index}: low confidence {float(confidence):g}")
        candidates.append(Cue(float(start), float(end), text))
    validated = validate_cues(candidates, duration)
    report.cues = validated.cues
    report.errors.extend(validated.errors)
    report.warnings.extend(validated.warnings)
    report.dropped += validated.dropped
    report.ok = not report.errors
    report.cue_validation = validated.cue_validation
    report.transcript_source = "stt_segments" if segments else "none"
    report.word_timestamps_available = any(segment.get("words") for segment in segments or [])
    report.word_level_alignment = ASSESSED if report.word_timestamps_available else NOT_ASSESSED
    return report
