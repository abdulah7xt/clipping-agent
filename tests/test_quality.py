import dataclasses
from pathlib import Path

from clipagent.brief import parse_brief_data
from clipagent.media import MediaInfo, run_command
from clipagent.quality import (
    BLUR_WARN,
    FrameSample,
    Interval,
    QualityReport,
    analyze_media_quality,
)
from clipagent.select import select_clips


def _ffmpeg(settings, args: list) -> None:
    proc = run_command([settings.ffmpeg_bin, "-y", "-hide_banner", "-loglevel", "error", *args], timeout=120)
    assert proc.returncode == 0, proc.stderr[-400:]


def _moving_clip(settings, output: Path, *, blur: bool = False) -> Path:
    filters = [
        "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=25:duration=2",
        "-f", "lavfi", "-i", "sine=frequency=330:sample_rate=44100:duration=2",
    ]
    if blur:
        filters += ["-vf", "gblur=sigma=12"]
    filters += [
        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-shortest", str(output),
    ]
    _ffmpeg(settings, filters)
    return output


def _black_clip(settings, output: Path) -> Path:
    _ffmpeg(
        settings,
        [
            "-f", "lavfi", "-i", "color=c=black:size=320x180:rate=25:duration=2",
            "-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=44100",
            "-t", "2", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-shortest", str(output),
        ],
    )
    return output


def test_moving_clip_has_clean_quality_signals(settings, tmp_path: Path) -> None:
    video = _moving_clip(settings, tmp_path / "clean.mp4")
    report = analyze_media_quality(settings, video, has_audio=True, duration=2.0)
    assert report.error == "" and report.ok
    assert report.black_intervals == []
    assert report.freeze_intervals == []
    assert report.audio_mean_db is not None and report.audio_mean_db > -50
    window = report.window(0.0, 2.0)
    assert window.black_ratio == 0.0 and window.frozen_ratio == 0.0
    assert window.sharpness is not None and window.sharpness < BLUR_WARN
    assert window.score > 0.75
    assert not window.notes


def test_black_and_silent_clip_is_flagged(settings, tmp_path: Path) -> None:
    video = _black_clip(settings, tmp_path / "black.mp4")
    report = analyze_media_quality(settings, video, has_audio=True, duration=2.0)
    assert report.error == "" and report.ok
    assert report.black_intervals and report.black_intervals[0].duration >= 1.0
    assert report.audio_mean_db is None or report.audio_mean_db <= -50
    window = report.window(0.0, 2.0)
    assert window.black_ratio >= 0.5
    assert window.dark_ratio >= 0.5
    assert window.silent_ratio >= 0.5
    assert window.score < 0.6
    notes = " ".join(window.notes)
    assert "black" in notes and "silent" in notes


def test_blurred_clip_has_higher_blur_metric_than_sharp_clip(settings, tmp_path: Path) -> None:
    sharp = analyze_media_quality(
        settings, _moving_clip(settings, tmp_path / "sharp.mp4"), has_audio=True, duration=2.0
    )
    blurred = analyze_media_quality(
        settings, _moving_clip(settings, tmp_path / "blur.mp4", blur=True), has_audio=True, duration=2.0
    )
    sharp_blur = sharp.window(0.0, 2.0).sharpness
    blurred_blur = blurred.window(0.0, 2.0).sharpness
    assert sharp_blur is not None and blurred_blur is not None
    assert blurred_blur > sharp_blur
    assert blurred_blur > BLUR_WARN


def test_analysis_errors_are_returned_not_raised(settings, tmp_path: Path) -> None:
    missing = analyze_media_quality(settings, tmp_path / "missing.mp4")
    assert missing.error and not missing.ok and missing.samples == []
    no_ffmpeg = dataclasses.replace(settings, ffmpeg_bin="")
    disabled = analyze_media_quality(no_ffmpeg, tmp_path / "whatever.mp4")
    assert "ffmpeg not found" in disabled.error


def test_quality_report_window_scores_and_notes() -> None:
    samples = [FrameSample(t / 2.0, blur=5.0, yavg=120.0, ydif=5.0) for t in range(16)]
    report = QualityReport(
        path="fake.mp4",
        duration=8.0,
        samples=samples,
        black_intervals=[Interval(0.0, 4.0)],
        freeze_intervals=[Interval(0.0, 4.0)],
    )
    bad = report.window(0.0, 4.0)
    good = report.window(4.0, 8.0)
    assert bad.score < good.score
    assert bad.black_ratio == 1.0 and bad.frozen_ratio == 1.0
    assert any("frozen" in note for note in bad.notes)
    assert any("black" in note for note in bad.notes)
    assert good.notes == ()


def test_selection_prefers_window_with_better_quality() -> None:
    samples = [FrameSample(t / 2.0, blur=5.0, yavg=120.0, ydif=5.0) for t in range(16)]
    quality = QualityReport(
        path="fake.mp4",
        duration=8.0,
        samples=samples,
        black_intervals=[Interval(0.0, 4.0)],
        freeze_intervals=[Interval(0.0, 4.0)],
    )
    brief = parse_brief_data(
        {
            "campaign_id": "select-quality",
            "title": "Select Quality",
            "duration": {"min": 4, "max": 4},
            "selection": {"clip_count": 1},
        }
    )
    info = MediaInfo(
        path="fake.mp4", duration=8.0, width=640, height=360, fps=25.0,
        video_codec="h264", has_audio=True, size_bytes=1,
    )
    result = select_clips(info, brief, [], quality)
    assert len(result.windows) == 1
    window = result.windows[0]
    assert window.start == 4.0
    assert window.quality is not None and window.quality["score"] > 0.9
    assert "quality" in window.reason
    # Without a quality report the same inputs still select a valid window.
    plain = select_clips(info, brief, [])
    assert plain.windows and plain.windows[0].quality is None
