from pathlib import Path

import pytest

from clipagent.brief import load_brief
from clipagent.media import MediaInfo
from clipagent.select import SelectionError, detect_scene_cuts, select_clips

PROJECT_ROOT = Path(__file__).resolve().parent.parent
EXAMPLE = PROJECT_ROOT / "campaigns" / "example.yaml"


def _info(duration: float) -> MediaInfo:
    return MediaInfo(path="fake.mp4", duration=duration, width=640, height=360, fps=25.0, video_codec="h264", has_audio=True, size_bytes=1)


def test_scene_detection_on_synthetic_video(settings, synthetic_video: Path) -> None:
    cuts = detect_scene_cuts(settings, synthetic_video, threshold=0.3)
    assert len(cuts) >= 3, cuts
    assert all(0 < c < 36 for c in cuts)
    # scenes change every 6 seconds
    near_six = [c for c in cuts if any(abs(c - t) < 0.6 for t in (6, 12, 18, 24, 30))]
    assert len(near_six) >= 3, cuts


def test_example_brief_selects_two_non_overlapping_windows(synthetic_video: Path) -> None:
    brief = load_brief(EXAMPLE)
    info = MediaInfo(path=str(synthetic_video), duration=36.0, width=640, height=360, fps=25.0, video_codec="h264", has_audio=True, size_bytes=1)
    cuts = [6.0, 12.0, 18.0, 24.0, 30.0]
    result = select_clips(info, brief, cuts)
    assert len(result.windows) == 2
    assert result.target_duration == 12.0
    a, b = result.windows
    assert a.start >= 0 and b.end <= 36.0
    assert a.end <= b.start + 1e-6  # non-overlapping
    for w in result.windows:
        assert 5.0 <= w.duration <= 12.0
        assert w.score >= 0
    assert not result.notes


def test_source_shorter_than_minimum_is_rejected() -> None:
    brief = load_brief(EXAMPLE)
    with pytest.raises(SelectionError, match="shorter than the campaign minimum"):
        select_clips(_info(4.9), brief, [])


def test_fewer_windows_than_requested_adds_note() -> None:
    brief = load_brief(EXAMPLE)
    result = select_clips(_info(11.0), brief, [5.5])
    assert len(result.windows) == 1
    assert result.notes and "Requested 2" in result.notes[0]


def test_min_gap_is_respected() -> None:
    brief = load_brief(EXAMPLE)
    brief.selection.clip_count = 3
    brief.selection.min_gap_seconds = 2.0
    result = select_clips(_info(30.0), brief, [6.0, 12.0, 18.0, 24.0])
    starts = [(w.start, w.end) for w in result.windows]
    for (_, end_a), (start_b, _) in zip(starts, starts[1:]):
        assert start_b >= end_a + 2.0 - 1e-6


def test_window_bounds_never_exceed_source() -> None:
    brief = load_brief(EXAMPLE)
    result = select_clips(_info(15.0), brief, [3.0, 9.0])
    for w in result.windows:
        assert 0.0 <= w.start < w.end <= 15.0 + 1e-6
        assert w.duration <= brief.duration.max_seconds + 1e-6
