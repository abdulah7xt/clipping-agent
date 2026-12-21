from pathlib import Path

from clipagent.subtitles import (
    Cue,
    build_cues_from_text,
    cues_from_sidecar,
    parse_srt,
    split_caption_text,
    write_ass,
)


def test_write_ass_contains_header_style_and_dialogue(tmp_path: Path) -> None:
    cues = [Cue(0.0, 2.5, "Hello {world}"), Cue(2.5, 6.0, "Second line")]
    out = write_ass(cues, tmp_path / "captions.ass", width=1080, height=1920)
    text = out.read_text(encoding="utf-8")
    assert "PlayResX: 1080" in text
    assert "PlayResY: 1920" in text
    assert "Style: Default,Arial,81,&H00FFFFFF" in text
    assert "Dialogue: 0,0:00:00.00,0:00:02.50,Default,,0,0,0,,Hello (world)" in text
    assert "Dialogue: 0,0:00:02.50,0:00:06.00,Default,,0,0,0,,Second line" in text


def test_ass_style_scales_with_resolution(tmp_path: Path) -> None:
    small = write_ass([Cue(0, 1, "x")], tmp_path / "small.ass", width=270, height=480).read_text(encoding="utf-8")
    assert "Style: Default,Arial,20," in small
    assert "PlayResY: 480" in small


def test_write_ass_skips_invalid_cues(tmp_path: Path) -> None:
    out = write_ass([Cue(2, 2, "zero length"), Cue(3, 1, "reversed"), Cue(0, 1, "  ")], tmp_path / "x.ass", width=100, height=100)
    text = out.read_text(encoding="utf-8")
    assert "Dialogue:" not in text


def test_split_caption_text_removes_tags_and_wraps() -> None:
    text = "Built for creators. #TestTag @test_brand Shop now at the store today!"
    chunks = split_caption_text(text, max_chars=24)
    joined = " ".join(chunks)
    assert "#TestTag" not in joined
    assert "@test_brand" not in joined
    assert "Built for creators." in chunks
    assert all(len(chunk) <= 24 for chunk in chunks)
    long_word_chunks = split_caption_text("word " * 30, max_chars=20)
    assert all(len(chunk) <= 20 for chunk in long_word_chunks)
    assert split_caption_text("", max_chars=20) == []
    assert split_caption_text("   ", max_chars=20) == []


def test_build_cues_covers_duration_monotonically() -> None:
    text = "Built for creators. This campaign shows the quick start guide and the synthetic demo."
    cues = build_cues_from_text(text, 12.0)
    assert len(cues) >= 2
    assert cues[0].start == 0.0
    assert cues[-1].end == 12.0
    for prev, nxt in zip(cues, cues[1:]):
        assert prev.end == nxt.start
    for cue in cues:
        assert cue.end > cue.start
        assert cue.text.strip()


def test_build_cues_handles_zero_duration_and_empty_text() -> None:
    assert build_cues_from_text("Hello there", 0) == []
    assert build_cues_from_text("", 5) == []
    assert build_cues_from_text("#Tag @brand", 5) == []


def test_parse_srt_tolerates_formats() -> None:
    raw = (
        "\ufeff1\r\n00:00:01,000 --> 00:00:02,500\r\nHello\r\nworld\r\n\r\n"
        "2\n00:00:03.000 --> 00:00:04.250\nSecond cue\n\n"
        "not a cue block\n"
    )
    cues = parse_srt(raw)
    assert len(cues) == 2
    assert cues[0].text == "Hello world"
    assert cues[0].start == 1.0 and cues[0].end == 2.5
    assert cues[1].start == 3.0 and cues[1].end == 4.25
    assert parse_srt("") == []


def test_sidecar_srt_is_shifted_clamped_and_filtered(tmp_path: Path) -> None:
    source = tmp_path / "demo.mp4"
    source.write_bytes(b"placeholder")
    (tmp_path / "demo.srt").write_text(
        "1\n00:00:04,000 --> 00:00:05,500\nBefore window\n\n"
        "2\n00:00:06,000 --> 00:00:08,000\nFirst line\n\n"
        "3\n00:00:12,000 --> 00:00:16,000\nClamped cue\n\n"
        "4\n00:00:20,000 --> 00:00:22,000\nAfter window\n",
        encoding="utf-8",
    )
    cues = cues_from_sidecar(source, start=6.0, duration=8.0)
    assert [(c.start, c.end, c.text) for c in cues] == [
        (0.0, 2.0, "First line"),
        (6.0, 8.0, "Clamped cue"),
    ]


def test_sidecar_missing_or_unreadable_is_empty(tmp_path: Path) -> None:
    source = tmp_path / "nothing.mp4"
    assert cues_from_sidecar(source, 0, 5) == []
    source.write_bytes(b"x")
    (tmp_path / "nothing.srt").write_text("garbage without timestamps", encoding="utf-8")
    assert cues_from_sidecar(source, 0, 5) == []
