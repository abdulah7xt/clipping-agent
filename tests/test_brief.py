import json
from pathlib import Path

import pytest

from clipagent.brief import (
    ASPECT_SIZES,
    BriefError,
    CampaignBrief,
    load_brief,
    parse_brief_data,
    parse_brief_text,
)

PROJECT_ROOT = Path(__file__).resolve().parent.parent
EXAMPLE = PROJECT_ROOT / "campaigns" / "example.yaml"


def test_audio_normalize_is_tristate() -> None:
    brief = load_brief(EXAMPLE)
    assert brief.audio.normalize is None
    data = brief.model_dump(mode="json")
    data["audio"]["normalize"] = False
    assert parse_brief_data(data).audio.normalize is False
    data["audio"]["normalize"] = True
    assert parse_brief_data(data).audio.normalize is True


def test_export_reframe_defaults_to_crop_and_validates() -> None:
    brief = load_brief(EXAMPLE)
    assert brief.export.reframe == "crop"
    data = brief.model_dump(mode="json")
    data["export"]["reframe"] = "blur_pad"
    assert parse_brief_data(data).export.reframe == "blur_pad"
    data["export"]["reframe"] = "motion"
    assert parse_brief_data(data).export.reframe == "motion"
    data["export"]["reframe"] = "zoom"
    with pytest.raises(BriefError):
        parse_brief_data(data)


def test_load_example_yaml() -> None:
    brief = load_brief(EXAMPLE)
    assert brief.campaign_id == "demo-launch"
    assert brief.title == "Demo Launch"
    assert brief.mandatory_phrases == ["Built for creators"]
    assert brief.hashtags == ["#DemoLaunch", "#ClipAgent"]
    assert brief.mentions == ["@demo_brand"]
    assert brief.logo.required is True
    assert brief.logo.position == "bottom-right"
    assert brief.footage.authorization.is_authorized() is True
    assert brief.audience.geographies == ["US", "CA", "UK"]
    assert brief.aspect_ratio == "9:16"
    assert brief.resolved_dimensions() == (1080, 1920)
    assert brief.duration.min_seconds == 5
    assert brief.duration.max_seconds == 12
    assert brief.selection.clip_count == 2
    assert brief.subtitles_enabled is True


def test_normalization_of_tags_mentions_and_ids() -> None:
    brief = parse_brief_data(
        {
            "campaign_id": "My Campaign!",
            "title": "  Spaced Title  ",
            "hashtags": ["summer", "#Summer", "#summer", "#two_words"],
            "mentions": ["brand", "@brand"],
            "mandatory_phrases": ["Hello there", " hello there "],
        }
    )
    assert brief.campaign_id == "my-campaign"
    assert brief.title == "Spaced Title"
    assert brief.hashtags == ["#summer", "#two_words"]
    assert brief.mentions == ["@brand"]
    assert brief.mandatory_phrases == ["Hello there"]


def test_custom_export_dimensions_override_preset() -> None:
    brief = parse_brief_data(
        {"campaign_id": "widget", "title": "T", "aspect_ratio": "1:1", "export": {"width": 320, "height": 320}}
    )
    assert brief.resolved_dimensions() == (320, 320)
    assert ASPECT_SIZES["9:16"] == (1080, 1920)


def test_json_brief_loads(tmp_path: Path) -> None:
    path = tmp_path / "brief.json"
    path.write_text(json.dumps({"campaign_id": "json-brief", "title": "JSON"}), encoding="utf-8")
    brief = load_brief(path)
    assert brief.campaign_id == "json-brief"


@pytest.mark.parametrize(
    "payload, message",
    [
        ({"campaign_id": "ok-id", "title": "T", "duration": {"min": 20, "max": 5}}, "duration.max"),
        ({"campaign_id": "ok-id", "title": "T", "hashtags": ["#bad tag"]}, "invalid hashtag"),
        ({"campaign_id": "ok-id", "title": "T", "mentions": ["@bad handle"]}, "invalid mention"),
        ({"campaign_id": "ok-id", "title": "   "}, "title"),
        ({"campaign_id": "ok-id", "title": "T", "unknown_key": 1}, "unknown_key"),
        ({"title": "T"}, "campaign_id"),
        ({"campaign_id": "ok-id", "title": "T", "aspect_ratio": "21:9"}, "aspect_ratio"),
    ],
)
def test_invalid_briefs_are_rejected(payload: dict, message: str) -> None:
    with pytest.raises(BriefError) as excinfo:
        parse_brief_data(payload)
    assert message in str(excinfo.value)


def test_missing_or_empty_file_rejected(tmp_path: Path) -> None:
    with pytest.raises(BriefError):
        load_brief(tmp_path / "nope.yaml")
    empty = tmp_path / "empty.yaml"
    empty.write_text("", encoding="utf-8")
    with pytest.raises(BriefError):
        load_brief(empty)


def test_parse_plain_text_brief() -> None:
    text = """
Title: Summer Drop
Campaign ID: summer-drop
Must include: "Shop the drop", "Limited time"
Aspect ratio: 9:16
Duration: 5-12 seconds
Clips: 2
Logo required
Subtitles: off
Allowed footage: footage, alt-footage
Rights holder: Owned by Example Co
Audience geography: US, CA
Demographics: 18-34; runners
Languages: en
Tone: playful
Follow @demo_brand and use #SummerDrop #demo
"""
    brief = parse_brief_text(text)
    assert brief.campaign_id == "summer-drop"
    assert brief.title == "Summer Drop"
    assert brief.mandatory_phrases == ["Shop the drop", "Limited time"]
    assert brief.hashtags == ["#SummerDrop", "#demo"]
    assert brief.mentions == ["@demo_brand"]
    assert brief.aspect_ratio == "9:16"
    assert brief.duration.min_seconds == 5
    assert brief.duration.max_seconds == 12
    assert brief.selection.clip_count == 2
    assert brief.logo.required is True
    assert brief.subtitles_enabled is False
    assert brief.footage.allowed_dirs == ["footage", "alt-footage"]
    assert brief.footage.authorization.confirmed is True
    assert brief.footage.authorization.rights_holder == "Owned by Example Co"
    assert brief.audience.geographies == ["US", "CA"]
    assert brief.audience.demographics == ["18-34", "runners"]
    assert brief.audience.languages == ["en"]
    assert brief.caption.tone == "playful"


def test_plain_text_derives_id_and_requires_title() -> None:
    brief = parse_brief_text("Title: My Cool Campaign\nMust include: hello world")
    assert brief.campaign_id == "my-cool-campaign"
    assert brief.mandatory_phrases == ["hello world"]
    with pytest.raises(BriefError):
        parse_brief_text("just some random words without a title")


def test_public_summary_has_no_unexpected_fields() -> None:
    brief = load_brief(EXAMPLE)
    summary = brief.public_summary()
    assert summary["campaign_id"] == "demo-launch"
    assert summary["resolution"] == "1080x1920"
    assert summary["footage_authorized"] is True
    assert "password" not in json.dumps(summary).lower()

def test_banned_and_onscreen_phrases_are_parsed_and_deduped() -> None:
    brief = parse_brief_data(
        {
            "campaign_id": "rules",
            "title": "Rules",
            "banned_phrases": ["robux", " Robux ", "play now"],
            "onscreen_phrases": ["ForgeGUI MCP"],
        }
    )
    assert brief.banned_phrases == ["robux", "play now"]
    assert brief.onscreen_phrases == ["ForgeGUI MCP"]
    summary = brief.public_summary()
    assert summary["banned_phrases"] == ["robux", "play now"]
    assert summary["onscreen_phrases"] == ["ForgeGUI MCP"]

    with pytest.raises(BriefError):
        parse_brief_data({"campaign_id": "rules", "title": "Rules", "banned_phrases": ["  "]})

    text = parse_brief_text(
        "Title: Plain Rules\nMust include: ForgeGUI MCP\nBanned phrases: robux; play now\nOn-screen text: ForgeGUI MCP\n"
    )
    assert text.banned_phrases == ["robux", "play now"]
    assert text.onscreen_phrases == ["ForgeGUI MCP"]
