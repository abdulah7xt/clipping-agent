"""Focused tests for shot/event-aware selection, boundaries and dead tails."""

from __future__ import annotations

from pathlib import Path

from clipagent.brief import parse_brief_data
from clipagent.media import MediaInfo
from clipagent.quality import FrameSample, QualityReport
from clipagent.select import _interest, select_clips
from conftest import base_brief_data


def _brief(*, min_s: float, max_s: float, clips: int = 1):
    data = base_brief_data("selection-structure")
    data["duration"] = {"min": min_s, "max": max_s}
    data["selection"] = {"clip_count": clips, "scene_threshold": 0.3}
    return parse_brief_data(data)


def _info(duration: float) -> MediaInfo:
    return MediaInfo(
        path=str(Path("sample.mp4")),
        duration=duration,
        width=1920,
        height=1080,
        fps=30.0,
        video_codec="h264",
        has_audio=True,
        size_bytes=1000,
    )


def test_selection_avoids_micro_cut_burst_and_starts_on_held_shot():
    # Rapid cuts between 0.5s and 1.1s are micro-cuts inside a burst. The held
    # shot starting at 6.0s gives a clean 6-12 window, which should win over 0-6.
    selection = select_clips(
        _info(12.0),
        _brief(min_s=3.0, max_s=6.0),
        [0.5, 0.6, 0.7, 0.8, 0.9, 1.0, 1.1, 6.0],
        None,
    )
    assert len(selection.windows) == 1
    window = selection.windows[0]
    assert (window.start, window.end) == (6.0, 12.0)
    assert window.structure is not None
    assert window.structure["start_boundary"] == "held_shot"
    assert window.structure["end_boundary"] == "source_end"
    assert window.structure["micro_cuts"] == 0
    assert window.reason.startswith("0 scene change(s) inside")
    assert "starts on a held shot boundary" in window.reason


def test_selection_trims_low_activity_tail_at_a_held_boundary():
    samples = [
        FrameSample(round(index * 0.5, 2), blur=5.0, yavg=100.0, ydif=30.0 if index < 10 else 0.2)
        for index in range(16)
    ]
    report = QualityReport(path="sample.mp4", duration=8.0, samples=samples)
    selection = select_clips(_info(8.0), _brief(min_s=3.0, max_s=6.0), [5.0], report)
    window = selection.windows[0]
    assert window.start == 0.0
    assert window.end == 5.0
    assert window.structure is not None
    assert window.structure["end_boundary"] == "held_shot"
    assert window.structure["dead_tail"] is False
    assert "low-activity tail" not in window.reason


def test_selection_marks_dead_tail_when_duration_forces_it():
    samples = [
        FrameSample(round(index * 0.5, 2), blur=5.0, yavg=100.0, ydif=30.0 if index < 10 else 0.2)
        for index in range(16)
    ]
    report = QualityReport(path="sample.mp4", duration=8.0, samples=samples)
    selection = select_clips(_info(8.0), _brief(min_s=6.0, max_s=6.0), [5.0], report)
    window = selection.windows[0]
    assert (window.start, window.end) == (0.0, 6.0)
    assert window.structure is not None
    assert window.structure["dead_tail"] is True
    assert "low-activity tail" in window.reason


def test_audio_note_distinguishes_present_audio_from_absent_audio():
    samples = [FrameSample(round(index * 0.5, 2), blur=5.0, yavg=100.0, ydif=10.0) for index in range(12)]
    present = QualityReport(path="sample.mp4", duration=6.0, samples=samples, audio_mean_db=-22.0)
    absent = QualityReport(path="sample.mp4", duration=6.0, samples=samples)
    present_result = _interest(present, 0.0, 4.0)
    absent_result = _interest(absent, 0.0, 4.0)
    assert "audio" not in present_result["components"]
    assert "audio" not in absent_result["components"]
    assert any("audio present" in note for note in present_result["notes"])
    assert not any("may be absent" in note for note in present_result["notes"])
    assert any("may be absent" in note for note in absent_result["notes"])
