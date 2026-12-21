from datetime import date
from pathlib import Path

import pytest

from clipagent.brief import BriefError, parse_brief_data, parse_brief_text
from clipagent.footage import discover_footage
from clipagent.usage import evaluate_usage_rules, usage_rules_configured


def _brief(usage_rules: dict | None = None):
    footage: dict = {
        "allowed_dirs": ["footage"],
        "authorization": {"confirmed": True, "rights_holder": "Test Owner"},
    }
    if usage_rules is not None:
        footage["usage_rules"] = usage_rules
    return parse_brief_data({"campaign_id": "usage-test", "title": "Usage Test", "footage": footage})


def test_default_usage_rules_pass() -> None:
    brief = _brief()
    result = evaluate_usage_rules(brief, today=date(2026, 1, 1))
    assert result["ok"] is True
    assert result["failures"] == []
    assert result["not_checked"] == []
    assert usage_rules_configured(brief) is False


def test_campaign_rules_detect_prohibited_channel_and_expired_rights() -> None:
    brief = _brief(
        {
            "intended_use": "resale of footage",
            "prohibited_uses": ["Resale"],
            "allowed_channels": ["youtube"],
            "rights_valid_until": "2020-01-01",
        }
    )
    result = evaluate_usage_rules(brief, today=date(2026, 6, 1))
    assert result["ok"] is False
    joined = " | ".join(result["failures"])
    assert "prohibited footage use" in joined.lower() and "Resale" in joined
    assert "do not allow Instagram" in joined and "youtube" in joined
    assert "expired on 2020-01-01" in joined
    assert usage_rules_configured(brief) is True

    # The same campaign is allowed before expiry on a permitted channel.
    allowed = _brief(
        {
            "intended_use": "instagram-reels",
            "allowed_channels": ["instagram"],
            "rights_valid_until": "2027-12-31",
        }
    )
    assert evaluate_usage_rules(allowed, today=date(2026, 6, 1))["ok"] is True
    future = evaluate_usage_rules(allowed, today=date(2028, 1, 1))
    assert future["ok"] is False and "expired" in future["failures"][0]


def test_asset_rules_check_extension_resolution_and_duration() -> None:
    brief = _brief(
        {
            "intended_use": "instagram-reels",
            "allowed_extensions": [".mp4", ".mov"],
            "min_width": 1080,
            "min_height": 1920,
            "min_source_seconds": 10,
            "max_source_seconds": 60,
        }
    )
    small = {"width": 640, "height": 360, "duration": 5}
    bad = evaluate_usage_rules(brief, "clip.avi", small, today=date(2026, 1, 1))
    assert bad["ok"] is False
    joined = " | ".join(bad["failures"])
    assert ".avi" in joined and "not allowed" in joined
    assert "width 640px is below the required 1080px" in joined
    assert "height 360px is below the required 1920px" in joined
    assert "shorter than the required 10s" in joined

    too_long = evaluate_usage_rules(
        brief, "clip.mp4", {"width": 1080, "height": 1920, "duration": 90}, today=date(2026, 1, 1)
    )
    assert too_long["ok"] is False and "exceeds the maximum 60s" in too_long["failures"][0]

    good = evaluate_usage_rules(
        brief, "clip.MP4", {"width": 1080, "height": 1920, "duration": 20}, today=date(2026, 1, 1)
    )
    assert good["ok"] is True and good["failures"] == []


def test_probe_rules_are_reported_as_not_checked_without_media() -> None:
    brief = _brief({"min_width": 1000, "min_height": 1000})
    result = evaluate_usage_rules(brief, "clip.mp4", media=None)
    assert result["ok"] is True
    assert result["not_checked"] and "not checked" in result["not_checked"][0]
    # Campaign-only evaluation never reports probe rules as not checked.
    campaign = evaluate_usage_rules(brief, None)
    assert campaign["not_checked"] == []


def test_invalid_usage_rules_are_rejected_by_brief_parser() -> None:
    with pytest.raises(BriefError):
        _brief({"rights_valid_until": "next year"})
    with pytest.raises(BriefError):
        _brief({"allowed_extensions": ["mp4;rm -rf"]})
    with pytest.raises(BriefError):
        _brief({"min_source_seconds": 30, "max_source_seconds": 10})
    with pytest.raises(BriefError):
        _brief({"intended_use": "   "})


def test_plain_text_brief_parses_usage_directives() -> None:
    brief = parse_brief_text(
        "\n".join(
            [
                "Title: Plain Usage Campaign",
                "Must include: Built for creators",
                "Footage use: instagram-reels",
                "Allowed channels: instagram; youtube",
                "Prohibited uses: resale; tv broadcast",
                "Allowed file types: mp4; .mov",
                "Minimum footage resolution: 1920x1080",
                "Minimum source duration: 15 seconds",
                "Maximum source duration: 120 seconds",
                "Rights valid until: 2027-06-30",
                "Credit: Footage: Studio Nine",
                "Rights holder: Studio Nine",
            ]
        )
    )
    rules = brief.footage.usage_rules
    assert rules.intended_use == "instagram-reels"
    assert rules.allowed_channels == ["instagram", "youtube"]
    assert rules.prohibited_uses == ["resale", "tv broadcast"]
    assert rules.allowed_extensions == [".mp4", ".mov"]
    assert (rules.min_width, rules.min_height) == (1920, 1080)
    assert (rules.min_source_seconds, rules.max_source_seconds) == (15.0, 120.0)
    assert rules.rights_valid_until == "2027-06-30"
    assert rules.attribution == "Footage: Studio Nine"


def test_ingest_blocks_disallowed_extension_and_blocked_campaign_use(tmp_path: Path) -> None:
    campaign = tmp_path / "campaign"
    footage = campaign / "footage"
    footage.mkdir(parents=True)
    (footage / "clip.avi").write_bytes(b"not really a video")

    brief = _brief({"allowed_extensions": [".mp4"]})
    result = discover_footage(brief, campaign)
    assert result.assets == []
    assert result.rejected and "footage usage rules" in result.rejected[0]["reason"]
    assert ".avi" in result.rejected[0]["reason"]

    (footage / "clip.mp4").write_bytes(b"not really a video either")
    blocked = _brief({"intended_use": "resale", "prohibited_uses": ["resale"]})
    blocked_result = discover_footage(blocked, campaign)
    assert blocked_result.assets == []
    assert any("usage rules block this campaign" in err for err in blocked_result.errors)
