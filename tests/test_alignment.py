"""Tests for cue timestamp validation and honest alignment reporting."""

from __future__ import annotations

from clipagent.alignment import ASSESSED, NOT_ASSESSED, PARTIAL, cues_from_segments, validate_cues
from clipagent.subtitles import Cue


def test_valid_cues_pass_unchanged():
    cues = [Cue(0.0, 1.0, "hello"), Cue(1.0, 2.0, "world")]
    report = validate_cues(cues, 2.0)
    assert report.ok is True
    assert report.cues == cues
    assert report.cue_validation == "PASS"
    assert report.word_level_alignment == NOT_ASSESSED


def test_negative_and_out_of_range_are_clamped_or_rejected():
    cues = [Cue(-1.0, 2.0, "early"), Cue(3.0, 9.0, "late")]
    clamped = validate_cues(cues, 5.0)
    assert clamped.ok is True
    assert clamped.cues[0].start == 0.0
    assert clamped.cues[1].end == 5.0
    assert len(clamped.warnings) == 2
    strict = validate_cues(cues, 5.0, allow_clamp=False)
    assert strict.ok is False
    assert len(strict.errors) == 2


def test_zero_length_and_empty_text_are_dropped():
    report = validate_cues([Cue(1.0, 1.0, "zero"), Cue(0.0, 1.0, "   ")], 5.0)
    assert report.cues == []
    assert report.dropped == 2
    assert report.word_level_alignment == NOT_ASSESSED


def test_overlaps_are_trimmed_and_reported():
    report = validate_cues([Cue(0.0, 2.0, "a"), Cue(1.0, 3.0, "b")], 5.0)
    assert [cue.start for cue in report.cues] == [0.0, 2.0]
    assert any("overlapping" in warning for warning in report.warnings)
    assert report.cue_validation == "PARTIAL"
    assert report.word_level_alignment == NOT_ASSESSED


def test_unsorted_cues_are_sorted():
    report = validate_cues([Cue(2.0, 3.0, "b"), Cue(0.0, 1.0, "a")], 5.0)
    assert [cue.start for cue in report.cues] == [0.0, 2.0]


def test_reading_speed_is_flagged():
    fast = validate_cues([Cue(0.0, 0.5, "x" * 30)], 5.0)
    slow = validate_cues([Cue(0.0, 4.0, "hi")], 5.0)
    assert any("fast reading" in warning for warning in fast.warnings)
    assert any("slow reading" in warning for warning in slow.warnings)


def test_invalid_duration_is_an_error():
    report = validate_cues([Cue(0.0, 1.0, "x")], 0.0)
    assert report.ok is False
    assert "duration must be positive" in report.errors[0]


def test_segments_with_words_mark_word_alignment():
    report = cues_from_segments(
        [{"start": 0.0, "end": 1.0, "text": "hi there", "words": [{"word": "hi", "start": 0.0, "end": 0.5}]}],
        2.0,
    )
    assert report.word_timestamps_available is True
    assert report.word_level_alignment == "ASSESSED"
    assert report.cue_validation == "PASS"


def test_segments_with_missing_timestamps_are_skipped_not_invented():
    report = cues_from_segments(
        [
            {"start": 0.0, "end": 1.0, "text": "kept"},
            {"start": None, "end": 2.0, "text": "missing start"},
            {"start": 2.0, "text": "missing end"},
            {"start": 3.0, "end": 4.0, "text": "low", "confidence": 0.2},
        ],
        5.0,
    )
    assert [cue.text for cue in report.cues] == ["kept", "low"]
    assert any("missing timestamp" in warning for warning in report.warnings)
    assert any("low confidence" in warning for warning in report.warnings)
    assert report.word_level_alignment == NOT_ASSESSED
