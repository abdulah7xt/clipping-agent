import json

import pytest

from clipagent.extract import extract_requirements, parse_model_json


class FakeTransport:
    def __init__(self, content):
        self.content = content
        self.calls = []

    def __call__(self, url, headers, payload, timeout):
        self.calls.append(url)
        return {"choices": [{"message": {"content": self.content}}]}


SOURCE = (
    "Campaign rules: The ForgeGUI MCP showcase is for Roblox game developers. "
    "Always show ForgeGUI MCP. Never promise rewards or robux. "
    "Use #ForgeGUI and tag @forgestudio. Vertical 9:16 only. Tone: confident."
)


def test_extraction_keeps_grounded_fields_and_drops_invented_ones(settings) -> None:
    content = json.dumps(
        {
            "mandatory_phrases": ["ForgeGUI MCP", "Make Money Fast"],
            "hashtags": ["#ForgeGUI", "#Invented"],
            "mentions": ["@forgestudio", "@nobody"],
            "banned_phrases": ["robux", "rewards"],
            "onscreen_phrases": ["ForgeGUI MCP"],
            "allowed_channels": ["instagram", "tiktok"],
            "aspect_ratio": "9:16",
            "description": "A showcase for Roblox game developers.",
            "tone": "confident",
        }
    )
    transport = FakeTransport(content)
    result = extract_requirements(SOURCE, settings, transport=transport)
    assert result["source"] == "gateway"
    fields = result["fields"]
    assert fields["mandatory_phrases"] == ["ForgeGUI MCP"]
    assert fields["hashtags"] == ["#ForgeGUI"]
    assert fields["mentions"] == ["@forgestudio"]
    assert fields["banned_phrases"] == ["robux", "rewards"]
    assert fields["onscreen_phrases"] == ["ForgeGUI MCP"]
    assert fields["allowed_channels"] == ["instagram", "tiktok"]
    assert fields["aspect_ratio"] == "9:16"
    dropped = " | ".join(result["dropped"])
    assert "Make Money Fast" in dropped and "#Invented" in dropped and "@nobody" in dropped


def test_extraction_parses_fenced_json_and_rejects_bad_replies(settings) -> None:
    assert parse_model_json('```json\n{"a": 1}\n```') == {"a": 1}
    assert parse_model_json("Sure! Here it is: {\"a\": 1} hope that helps") == {"a": 1}
    assert parse_model_json("no json here") is None

    fenced = FakeTransport('```json\n{"tone": "warm"}\n```')
    assert extract_requirements(SOURCE, settings, transport=fenced)["fields"]["tone"] == "warm"

    invalid = FakeTransport("I could not do that.")
    result = extract_requirements(SOURCE, settings, transport=invalid)
    assert result["fields"] == {}
    assert result["source"] == "gateway"
    assert any("not valid JSON" in warning for warning in result["warnings"])


def test_extraction_falls_back_when_backends_fail(settings) -> None:
    def boom(url, headers, payload, timeout):
        raise ConnectionError("connection refused")

    result = extract_requirements(SOURCE, settings, transport=boom)
    assert result["fields"] == {}
    assert result["source"] == "none"
    joined = " | ".join(result["warnings"])
    assert "gateway: unavailable" in joined and "ollama: unavailable" in joined

    empty = extract_requirements("   ", settings, transport=boom)
    assert empty["source"] == "none"

@pytest.fixture
def settings(settings):
    import dataclasses

    return dataclasses.replace(settings, llm_base_url="http://127.0.0.1:4000/v1")
