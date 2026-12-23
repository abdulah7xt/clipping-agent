"""Tests for platform profiles and their PASS / REVIEW / BLOCKED decisions."""

from __future__ import annotations

from clipagent.platforms import (
    BLOCKED,
    NEEDS_OWNER_REVIEW,
    PASS,
    PROFILES,
    evaluate_all,
    evaluate_platform,
    overall_decision,
)

GOOD = dict(
    width=1080,
    height=1920,
    duration=15.0,
    extension=".mp4",
    video_codec="h264",
    audio_codec="aac",
    has_audio=True,
    caption="A short caption with ForgeGUI MCP.",
    title="ForgeGUI MCP made this Roblox game",
    hashtags=0,
    margin_fraction=0.18,
    campaign_channels=("instagram", "tiktok"),
)


def test_profiles_are_complete_and_vertical():
    assert set(PROFILES) == {"tiktok", "instagram_reels", "youtube_shorts"}
    for profile in PROFILES.values():
        assert (profile.width, profile.height) == (1080, 1920)
        assert profile.allowed_extensions
        assert profile.recommended_bottom_margin >= 0.18
    assert PROFILES["youtube_shorts"].campaign_approved is False
    assert PROFILES["tiktok"].policy_review_required is True


def test_fully_compliant_instagram_export_passes():
    decision = evaluate_platform(PROFILES["instagram_reels"], **GOOD)
    assert decision.decision == PASS


def test_tiktok_is_review_due_to_policy_risk():
    decision = evaluate_platform(PROFILES["tiktok"], **GOOD)
    assert decision.decision == NEEDS_OWNER_REVIEW
    assert any("policy" in reason for reason in decision.reasons)


def test_youtube_is_never_campaign_approved():
    decision = evaluate_platform(PROFILES["youtube_shorts"], **GOOD)
    assert decision.decision == NEEDS_OWNER_REVIEW
    assert any("not approved" in reason for reason in decision.reasons)


def test_technical_violations_block():
    for override in (
        {"width": 720, "height": 1280},
        {"duration": 2000.0},
        {"extension": ".avi"},
        {"video_codec": "vp9"},
        {"has_audio": False},
        {"caption": "x" * 3000},
    ):
        payload = {**GOOD, **override}
        decision = evaluate_platform(PROFILES["instagram_reels"], **payload)
        assert decision.decision == BLOCKED, override
    long_title = evaluate_platform(PROFILES["youtube_shorts"], **{**GOOD, "title": "x" * 200})
    assert long_title.decision == BLOCKED


def test_soft_violations_need_review():
    for override in (
        {"margin_fraction": 0.1},
        {"hashtags": 9},
        {"campaign_channels": ("tiktok",)},
    ):
        payload = {**GOOD, **override}
        decision = evaluate_platform(PROFILES["instagram_reels"], **payload)
        assert decision.decision == NEEDS_OWNER_REVIEW, override


def test_overall_decision_is_worst_case():
    decisions = evaluate_all(**GOOD)
    assert overall_decision(decisions) == BLOCKED or overall_decision(decisions) == NEEDS_OWNER_REVIEW
    good = {"instagram_reels": evaluate_platform(PROFILES["instagram_reels"], **GOOD)}
    assert overall_decision(good) == PASS
