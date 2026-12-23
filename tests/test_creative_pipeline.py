"""Tests for wiring the creative advisor into the clipping pipeline."""

from __future__ import annotations

import json
from types import SimpleNamespace

from clipagent.pipeline import CREATIVE_PLATFORM_LIMITS, _creative_review
from clipagent.creative import hook_variants_from_caption
from clipagent.subtitles import Cue


def _caption(text: str) -> SimpleNamespace:
    return SimpleNamespace(text=text)


def test_pipeline_records_creative_metadata(render_campaign):
    def _mutate(data: dict) -> None:
        data["selection"]["clip_count"] = 1
        data["footage"]["usage_rules"] = {"allowed_channels": ["instagram", "tiktok"]}

    rendered = render_campaign(mutate=_mutate)
    meta = json.loads(
        (rendered["out_dir"] / "clips" / "clip-01" / "clip.json").read_text(encoding="utf-8")
    )
    creative = meta["creative"]
    assert creative["hook_candidates"]
    assert creative["hook_candidates"][0]["source"] == "caption"
    for source in ("caption", "formula"):
        scores = [hook["score"] for hook in creative["hook_candidates"] if hook["source"] == source]
        assert scores == sorted(scores, reverse=True)
    assert creative["hook_candidates"][0]["hook"] in hook_variants_from_caption(meta["caption"]["text"])
    assert set(creative["caption_checks"]) == {"instagram", "tiktok"}
    assert creative["beat_sheet"] is None
    assert "No spoken script" in creative["beat_timing_skipped"]
    assert "do not predict views" in creative["advisory"]


def test_no_spoken_script_skips_beat_timing(make_campaign):
    brief, _brief_path, _campaign_dir = make_campaign()
    cues = [Cue(0.0, 1.0, "on screen text")]
    record = _creative_review(brief, _caption("Built for creators"), cues, "caption_text")
    assert record["beat_sheet"] is None
    assert "caption_text" in record["beat_timing_skipped"]


def test_spoken_transcript_applies_beat_timing(make_campaign):
    brief, _brief_path, _campaign_dir = make_campaign()
    cues = [Cue(0.0, 1.5, "I lost a contract once."), Cue(1.5, 3.0, "Here is the clause that saved me.")]
    record = _creative_review(brief, _caption("Built for creators"), cues, "speech_transcription")
    assert record["beat_sheet"] is not None
    assert len(record["beat_sheet"]["beats"]) == 2
    assert record["beat_timing_skipped"] is None
    assert "wpm" in record["beat_sheet"]["caveat"]


def test_platform_limits_are_applied_per_channel(make_campaign):
    brief, _brief_path, _campaign_dir = make_campaign()
    brief = brief.model_copy(deep=True)
    brief.footage.usage_rules.allowed_channels = ["youtube"]
    caption = _caption("A caption with four tags #a #b #c #d")
    record = _creative_review(brief, caption, [Cue(0.0, 1.0, "x")], "caption_text")
    check = record["caption_checks"]["youtube"]
    hashtags = [item for item in check["checks"] if item["check"] == "HASHTAGS"][0]
    assert hashtags["status"] == "FAIL"
    assert CREATIVE_PLATFORM_LIMITS["youtube"]["hashtag_limit"] == 3


def test_hooks_are_labelled_advisory_and_never_predict_views(make_campaign):
    brief, _brief_path, _campaign_dir = make_campaign()
    record = _creative_review(brief, _caption("Built for creators"), [Cue(0.0, 1.0, "x")], "caption_text")
    for hook in record["hook_candidates"]:
        assert "does not predict views" in hook["caveat"]
        assert "predicted_views" not in hook
        assert "expected_views" not in hook
