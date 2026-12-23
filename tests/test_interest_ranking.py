"""Tests for interest scoring, normalization and candidate diversity."""

from __future__ import annotations

from pathlib import Path

import pytest

from clipagent.brief import parse_brief_data
from clipagent.media import MediaInfo
from clipagent.quality import FrameSample, Interval, QualityReport
from clipagent.select import (
    _interest,
    _similarity,
    _signature,
    select_clips,
)
from conftest import base_brief_data


def _brief(*, min_s: float = 3.0, max_s: float = 4.0, clips: int = 1):
    data = base_brief_data("interest-camp")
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


def _report(samples: list[tuple[float, float, float]], *, duration: float = 12.0, silent_from: float | None = None) -> QualityReport:
    report = QualityReport(path="sample.mp4", duration=duration)
    report.samples = [FrameSample(t, 1.0, yavg, ydif) for t, yavg, ydif in samples]
    if silent_from is not None:
        report.silence_intervals = [Interval(silent_from, duration)]
    return report


def _even(start: float, end: float, ydif: float, yavg: float = 100.0) -> list[tuple[float, float, float]]:
    return [(round(start + i * 0.5, 2), yavg, ydif) for i in range(int((end - start) / 0.5))]


def test_high_activity_window_outranks_static_window():
    samples = _even(0, 4, 30.0) + _even(4, 8, 0.5)
    report = _report(samples)
    busy = _interest(report, 0, 4)
    quiet = _interest(report, 4, 8)
    assert busy["available"] and quiet["available"]
    assert busy["score"] > quiet["score"]
    assert busy["components"]["motion"] > quiet["components"]["motion"]


def test_sustained_event_beats_isolated_spike():
    spike = [(0.0, 50.0), (0.5, 1.0), (1.0, 1.0), (1.5, 1.0), (2.0, 1.0), (2.5, 1.0)]
    sustained = [(t, 20.0) for t in (0.0, 0.5, 1.0, 1.5, 2.0, 2.5)]
    filler = _even(3, 9, 5.0)
    spike_report = _report([(t, 100.0, v) for t, v in spike] + filler)
    sustained_report = _report([(t, 100.0, v) for t, v in sustained] + filler)
    spike_result = _interest(spike_report, 0, 3)
    sustained_result = _interest(sustained_report, 0, 3)
    assert sustained_result["components"]["sustained"] > spike_result["components"]["sustained"]


def test_insufficient_frames_is_neutral_and_unavailable():
    report = _report([(0.0, 100.0, 10.0), (0.5, 100.0, 12.0)])
    result = _interest(report, 0, 1)
    assert result["available"] is False
    assert result["score"] == 0.5


def test_missing_audio_is_not_penalized_but_silence_is():
    samples = _even(0, 6, 10.0)
    no_audio = _interest(_report(samples), 0, 4)
    silent = _interest(_report(samples, silent_from=0.0), 0, 4)
    assert "audio" not in (no_audio["components"] or {})
    assert silent["components"]["audio"] == 0.0
    assert silent["score"] < no_audio["score"]


def test_normalization_is_bounded_across_input_ranges():
    huge = _interest(_report(_even(0, 4, 500.0) + _even(4, 8, 1.0)), 0, 4)
    tiny = _interest(_report(_even(0, 4, 0.2) + _even(4, 8, 1.0)), 0, 4)
    assert huge["components"]["motion"] == 1.0
    assert 0.0 <= tiny["components"]["motion"] < 0.5
    assert 0.0 <= huge["score"] <= 1.0


def test_interest_is_deterministic():
    report = _report(_even(0, 8, 12.0))
    assert _interest(report, 0, 4) == _interest(report, 0, 4)


def test_duration_limits_and_timestamp_bounds_are_enforced():
    report = _report(_even(0, 10, 10.0), duration=10.0)
    selection = select_clips(_info(10.0), _brief(), [2.0, 5.0], report)
    assert selection.windows
    for window in selection.windows:
        assert 0.0 <= window.start < window.end <= 10.0
        assert 3.0 - 1e-6 <= window.duration <= 4.0 + 1e-6


def test_source_shorter_than_minimum_is_rejected():
    with pytest.raises(Exception, match="shorter than the campaign"):
        select_clips(_info(2.0), _brief(min_s=3.0, max_s=4.0), [], None)


def test_redundant_windows_are_suppressed_and_noted():
    # Constant visual state: every window has the same signature.
    report = _report(_even(0, 10, 8.0, yavg=100.0), duration=10.0)
    selection = select_clips(_info(10.0), _brief(clips=2), [], report)
    assert len(selection.windows) == 1
    assert any("redundant" in note for note in selection.notes)


def test_distinct_windows_are_kept_for_multiple_candidates():
    samples = _even(0, 4, 8.0, yavg=20.0) + _even(4, 8, 8.0, yavg=180.0) + _even(8, 12, 8.0, yavg=90.0)
    report = _report(samples, duration=12.0)
    selection = select_clips(_info(12.0), _brief(clips=2), [], report)
    assert len(selection.windows) == 2
    assert selection.windows[0].start != selection.windows[1].start


def test_interest_is_separate_from_technical_quality():
    report = _report(_even(0, 6, 10.0), duration=6.0)
    selection = select_clips(_info(6.0), _brief(), [], report)
    window = selection.windows[0]
    assert window.interest is not None
    assert window.quality is not None
    assert "score" in window.interest and "score" in window.quality
    assert "valid" not in window.interest
    assert "ready" not in window.interest


def test_similarity_helper_bounds():
    assert _similarity((1, 2, 3), (1, 2, 3)) == 1.0
    assert _similarity((1, 2, 3), (9, 9, 9)) == 0.0
    assert _signature(_report(_even(0, 4, 5.0)), 0, 4)
    assert _signature(None, 0, 4) is None


def test_pacing_penalty_is_bounded():
    from clipagent.select import _pacing_penalty

    assert _pacing_penalty(10, 4.0) == (0.0, "")
    penalty, note = _pacing_penalty(32, 4.0)
    assert penalty < 0 and "over-fragmented" in note
    assert _pacing_penalty(1000, 4.0)[0] == -6.0
    assert _pacing_penalty(5, 0.0) == (0.0, "")
