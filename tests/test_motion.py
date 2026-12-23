"""Tests for motion-centroid reframing helpers and analysis."""

from __future__ import annotations

from pathlib import Path

import numpy as np

from clipagent.motion import (
    METHOD,
    analyze_motion,
    centroid_from_columns,
    smooth_positions,
)


def test_centroid_from_columns_is_normalized_and_directional():
    left = np.array([10.0, 0.0, 0.0, 0.0])
    right = np.array([0.0, 0.0, 0.0, 10.0])
    assert centroid_from_columns(left) == 0.0
    assert centroid_from_columns(right) == 1.0
    assert centroid_from_columns(np.zeros(4)) == 0.5


def test_smoothing_has_deadzone_and_step_cap():
    positions = [0.0, 0.01, 0.9, 0.9, 0.9]
    smoothed = smooth_positions(positions, alpha=0.5, deadzone=0.06, max_step=0.15)
    assert smoothed[0] == 0.0
    assert smoothed[1] == 0.0  # inside the deadzone
    assert smoothed[2] <= 0.15  # step capped
    assert all(0.0 <= value <= 1.0 for value in smoothed)
    assert smooth_positions(positions) == smooth_positions(positions)


def test_analyze_motion_on_real_fixture(settings, synthetic_video: Path):
    report = analyze_motion(settings, synthetic_video, 0.0, 2.0)
    assert report.method == METHOD
    assert 0.0 <= report.confidence <= 1.0
    assert report.available is (not report.fallback)
    assert report.samples >= 0
    if report.smoothed_x is not None:
        assert 0.0 <= report.smoothed_x <= 1.0


def test_analyze_motion_unreadable_source_falls_back(settings, tmp_path: Path):
    bad = tmp_path / "bad.mp4"
    bad.write_bytes(b"not a video")
    report = analyze_motion(settings, bad, 0.0, 2.0)
    assert report.available is False
    assert report.fallback is True
    assert "failed" in report.reason.lower()


def test_analyze_motion_short_window_is_insufficient(settings, synthetic_video: Path):
    report = analyze_motion(settings, synthetic_video, 0.0, 0.1)
    assert report.available is False
    assert report.fallback is True
