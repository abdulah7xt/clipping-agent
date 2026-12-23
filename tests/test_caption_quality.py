import pytest

from clipagent.brief import parse_brief_data
from clipagent.captions import (
    assess_caption_quality,
    caption_quality_flags,
    generate_caption,
    manual_caption,
    split_candidates,
)


def make_brief(**overrides):
    data = {
        "campaign_id": "cap-quality",
        "title": "Cap Test",
        "description": "A caption test campaign.",
        "mandatory_phrases": ["Built for creators"],
        "hashtags": ["#TestTag", "#SecondTag"],
        "mentions": ["@test_brand"],
        "caption": {"max_length": 300},
    }
    data.update(overrides)
    return parse_brief_data(data)


class FakeTransport:
    def __init__(self, content):
        self.content = content
        self.calls = []

    def __call__(self, url, headers, payload, timeout):
        self.calls.append(url)
        return {"choices": [{"message": {"content": self.content}}]}


def test_multiple_candidates_are_scored_and_grounded_candidate_wins(settings) -> None:
    brief = make_brief(description="Demo Launch toolkit helps creators publish short clips.")
    transport = FakeTransport(
        "1. Big sale today!\n"
        "2. The Demo Launch toolkit helps creators publish short clips with ease.\n"
        "3. Something vague about stuff.\n"
    )
    result = generate_caption(brief, settings, clip_index=1, use_llm=True, transport=transport)
    assert result.source == "gateway"
    assert len(transport.calls) == 1  # one request asks for several candidates
    quality = result.quality
    assert quality["candidates"] == 3
    assert quality["selected"] == 2
    assert sorted(item["option"] for item in quality["candidate_scores"]) == [1, 2, 3]
    assert quality["final_score"] >= 60
    assert "Demo Launch toolkit helps creators publish short clips" in result.body
    assert "Built for creators" in result.body
    assert any("added missing mandatory phrase: Built for creators" in w for w in result.warnings)


def test_candidate_splitter_handles_numbered_and_prefixed_lines() -> None:
    raw = "Caption 1: First option here.\n2. Second option here.\n- Third option here.\n"
    assert split_candidates(raw) == ["First option here.", "Second option here.", "Third option here."]


def test_duplicate_of_earlier_caption_falls_back_to_template(settings) -> None:
    brief = make_brief()
    transport = FakeTransport("Fresh local caption about this campaign.")
    result = generate_caption(
        brief,
        settings,
        clip_index=2,
        use_llm=True,
        transport=transport,
        used_captions=["Fresh local caption about this campaign."],
    )
    assert result.source == "template"
    assert result.body == "Cap Test: Built for creators"
    assert result.quality.get("fallback") is True
    assert "duplicate of an earlier clip caption" in result.quality.get("fallback_reason", "")
    joined = " | ".join(result.warnings)
    assert "discarded generated caption" in joined and "used template text instead" in joined
    assert "#TestTag #SecondTag" in result.text and "@test_brand" in result.text


def test_placeholder_generated_caption_falls_back_to_template(settings) -> None:
    brief = make_brief()
    transport = FakeTransport("Lorem ipsum dolor sit amet.")
    result = generate_caption(brief, settings, clip_index=1, use_llm=True, transport=transport)
    assert result.source == "template"
    assert "Lorem ipsum" not in result.text
    assert result.quality.get("fallback") is True
    assert any("placeholder text" in warning for warning in result.warnings)


def test_quality_assessment_flags_cliches_invented_numbers_and_placeholders() -> None:
    brief = make_brief()
    assessment = assess_caption_quality(
        brief, "Unleash your inner star and save 50% today with our seamless experience!"
    )
    issues = " | ".join(assessment["issues"])
    assert "generic phrase: unleash your" in issues
    assert "generic phrase: seamless experience" in issues
    assert "unsupported number(s): 50%" in issues
    assert assessment["score"] < 60

    placeholder = assess_caption_quality(brief, "Cap Test [insert link here]")
    assert any("placeholder text" in item for item in placeholder["issues"])
    severe, _mild = caption_quality_flags(placeholder)
    assert severe == ["placeholder text"]


def test_template_and_manual_captions_include_quality_records(settings) -> None:
    brief = make_brief()
    generated = generate_caption(brief, settings, clip_index=1, use_llm=False)
    assert generated.quality["method"] == "heuristic-v1"
    assert "final_score" in generated.quality
    assert generated.quality["final"]["words"] >= 4

    friendly = manual_caption(brief, "New drop is here", exact=False)
    assert friendly.source == "manual"
    assert "Built for creators" in friendly.body
    assert friendly.hashtags == ["#TestTag", "#SecondTag"]
    assert friendly.mentions == ["@test_brand"]
    assert friendly.text.endswith("@test_brand\n\n#TestTag #SecondTag")
    assert friendly.quality["final_score"] > 50

    exact = manual_caption(brief, "New drop is here", exact=True)
    assert exact.text == "New drop is here"
    assert exact.hashtags == [] and exact.mentions == []
    assert "no mandatory phrase" in exact.quality["issues"]

    with pytest.raises(ValueError):
        manual_caption(brief, "   ")

def test_banned_phrase_candidates_are_rejected(settings) -> None:
    brief = make_brief(banned_phrases=["robux", "play now"])
    transport = FakeTransport(
        "1. Free robux for everyone, play now!\n"
        "2. A developer-focused look at the showcase tools.\n"
    )
    result = generate_caption(brief, settings, clip_index=1, use_llm=True, transport=transport)
    assert result.source == "gateway"
    assert "robux" not in result.text.casefold() and "play now" not in result.text.casefold()
    assert "developer-focused look at the showcase tools" in result.body
    assert any("banned phrase: robux" in item["issues"] for item in result.quality["candidate_scores"])
    assert any("added missing mandatory phrase: Built for creators" in w for w in result.warnings)

    assessment = assess_caption_quality(brief, "Free robux now! Built for creators")
    assert any(issue.startswith("banned phrase: robux") for issue in assessment["issues"])
    severe, _mild = caption_quality_flags(assessment)
    assert "banned phrase: robux" in severe


def test_all_banned_candidates_fall_back_to_template(settings) -> None:
    brief = make_brief(banned_phrases=["robux"])
    transport = FakeTransport("1. Free robux!\n2. More robux here.\n")
    result = generate_caption(brief, settings, clip_index=1, use_llm=True, transport=transport)
    assert result.source == "template"
    assert "robux" not in result.text.casefold()
    assert result.quality.get("fallback") is True
    assert "banned phrase" in result.quality.get("fallback_reason", "")

@pytest.fixture
def settings(settings):
    import dataclasses

    return dataclasses.replace(settings, llm_base_url="http://127.0.0.1:4000/v1")
