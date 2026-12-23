import dataclasses

import pytest

from clipagent.brief import parse_brief_data
from clipagent.captions import contains_phrase, generate_caption

GATEWAY_PREFIX = "http://127.0.0.1:4000"
OLLAMA_PREFIX = "http://127.0.0.1:11434"


def make_brief(**overrides):
    data = {
        "campaign_id": "cap-test",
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
    def __init__(self, gateway=None, ollama=None):
        self.gateway = gateway
        self.ollama = ollama
        self.calls = []

    def __call__(self, url, headers, payload, timeout):
        self.calls.append({"url": url, "headers": dict(headers), "payload": payload, "timeout": timeout})
        outcome = self.gateway if url.startswith(GATEWAY_PREFIX) else self.ollama
        if callable(outcome):
            outcome = outcome(url, headers, payload)
        if isinstance(outcome, Exception):
            raise outcome
        if outcome is None:
            raise AssertionError(f"unexpected backend call: {url}")
        return {"choices": [{"message": {"content": outcome}}]}


def test_template_fallback_contains_all_required_elements(settings) -> None:
    brief = make_brief()
    result = generate_caption(brief, settings, clip_index=1, use_llm=False)
    assert result.source == "template"
    assert result.body == "Cap Test — Built for creators"
    assert result.hashtags == ["#TestTag", "#SecondTag"]
    assert result.mentions == ["@test_brand"]
    assert result.text == "Cap Test — Built for creators\n\n@test_brand\n\n#TestTag #SecondTag"
    assert result.warnings == []

    second = generate_caption(brief, settings, clip_index=2, use_llm=False)
    assert second.body == "Cap Test: Built for creators"


def test_template_fallback_uses_custom_templates(settings) -> None:
    brief = make_brief(caption={"max_length": 300, "templates": ["Watch {title}: {phrase}!"]})
    result = generate_caption(brief, settings, clip_index=1, use_llm=False)
    assert result.body == "Watch Cap Test: Built for creators!"

    broken = make_brief(caption={"max_length": 300, "templates": ["{unknown_field}"]})
    result_broken = generate_caption(broken, settings, clip_index=1, use_llm=False)
    assert "Cap Test" in result_broken.body and "Built for creators" in result_broken.text


def test_gateway_success_and_post_processing_enforces_requirements(settings) -> None:
    secret = "sk-test-secret-key-1234567890"
    signed = dataclasses.replace(settings, llm_api_key=secret)
    brief = make_brief()
    transport = FakeTransport(gateway="Big news from the team! #Extra", ollama=AssertionError("should not fall back"))
    result = generate_caption(brief, signed, clip_index=3, use_llm=True, transport=transport)
    assert result.source == "gateway"
    assert len(transport.calls) == 1
    call = transport.calls[0]
    assert call["url"] == f"{GATEWAY_PREFIX}/v1/chat/completions"
    assert call["headers"]["Authorization"] == f"Bearer {secret}"
    assert call["payload"]["model"] == signed.llm_model
    assert call["payload"]["messages"][0]["role"] == "system"
    user_prompt = call["payload"]["messages"][1]["content"]
    assert "Built for creators" in user_prompt
    assert "#TestTag" not in user_prompt  # hashtags are appended by the agent, not the model

    assert result.body.startswith("Big news from the team!")
    assert contains_phrase(result.body, "Built for creators")
    assert "Built for creators." in result.body  # appended sentence
    assert "#Extra" not in result.text
    assert result.hashtags == ["#TestTag", "#SecondTag"]
    assert result.mentions == ["@test_brand"]
    assert result.text.endswith("@test_brand\n\n#TestTag #SecondTag")
    joined_warnings = " | ".join(result.warnings)
    assert "added missing mandatory phrase: Built for creators" in joined_warnings
    assert "ignored unrequested hashtag(s): #Extra" in joined_warnings
    assert secret not in result.text and secret not in joined_warnings


def test_no_api_key_means_no_authorization_header(settings) -> None:
    transport = FakeTransport(gateway="A clean caption body")
    result = generate_caption(make_brief(), settings, use_llm=True, transport=transport)
    assert result.source == "gateway"
    assert "Authorization" not in transport.calls[0]["headers"]


def test_gateway_failure_falls_back_to_ollama(settings) -> None:
    transport = FakeTransport(
        gateway=ConnectionError("gateway down"),
        ollama="Local model caption body",
    )
    result = generate_caption(make_brief(), settings, use_llm=True, transport=transport)
    assert result.source == "ollama"
    assert len(transport.calls) == 2
    assert transport.calls[0]["url"].startswith(GATEWAY_PREFIX)
    assert transport.calls[1]["url"] == f"{OLLAMA_PREFIX}/v1/chat/completions"
    assert transport.calls[1]["payload"]["model"] == settings.ollama_model
    assert "Authorization" not in transport.calls[1]["headers"]
    assert any("gateway: unavailable" in w for w in result.warnings)
    assert "Local model caption body" in result.body


def test_both_backends_failing_uses_template_and_scrubs_secrets(settings) -> None:
    secret = "sk-llm-secret-abcdef123456"
    signed = dataclasses.replace(settings, llm_api_key=secret)
    transport = FakeTransport(
        gateway=RuntimeError(f"401 unauthorized for key {secret}"),
        ollama=ConnectionError("ollama offline"),
    )
    result = generate_caption(make_brief(), signed, use_llm=True, transport=transport)
    assert result.source == "template"
    assert result.body == "Cap Test — Built for creators"
    warnings = " | ".join(result.warnings)
    assert "gateway: unavailable" in warnings
    assert "ollama: unavailable" in warnings
    assert secret not in warnings
    assert "***" in warnings
    assert "#TestTag" in result.text and "@test_brand" in result.text


def test_empty_llm_content_treated_as_failure(settings) -> None:
    transport = FakeTransport(gateway="   ", ollama="Fallback body")
    result = generate_caption(make_brief(), settings, use_llm=True, transport=transport)
    assert result.source == "ollama"
    assert any("empty caption" in w for w in result.warnings)
    assert "Fallback body" in result.body


def test_llm_disabled_never_calls_transport(settings) -> None:
    def boom(*_args):
        raise AssertionError("transport must not be called when use_llm=False")

    result = generate_caption(make_brief(), settings, use_llm=False, transport=boom)
    assert result.source == "template"


def test_model_output_is_cleaned(settings) -> None:
    raw = '```\nHere is the caption: **"Fresh drop today!"**\n```'
    transport = FakeTransport(gateway=raw)
    result = generate_caption(make_brief(), settings, use_llm=True, transport=transport)
    assert result.body.startswith("Fresh drop today!")
    assert "**" not in result.body and "```" not in result.body and "Here is the caption" not in result.body


def test_unrequested_mentions_are_ignored(settings) -> None:
    transport = FakeTransport(gateway="Hello there @random_person and @test_brand")
    result = generate_caption(make_brief(), settings, use_llm=True, transport=transport)
    assert "@test_brand" in result.text
    assert "@random_person" not in result.text
    assert any("ignored unrequested mention(s): @random_person" in w for w in result.warnings)
    assert result.body == "Hello there and Built for creators."


def test_missing_required_hashtags_and_mentions_are_added(settings) -> None:
    transport = FakeTransport(gateway="Short body only.")
    result = generate_caption(make_brief(), settings, use_llm=True, transport=transport)
    assert result.text == "Short body only. Built for creators.\n\n@test_brand\n\n#TestTag #SecondTag"


def test_caption_length_limit_keeps_required_elements(settings) -> None:
    brief = make_brief(caption={"max_length": 80})
    transport = FakeTransport(gateway="word " * 80)
    result = generate_caption(brief, settings, use_llm=True, transport=transport)
    assert len(result.text) <= 80
    assert "Built for creators." in result.body
    assert "#TestTag" in result.text and "#SecondTag" in result.text and "@test_brand" in result.text
    assert any("trimmed to fit 80" in w for w in result.warnings)
    body_without_tail = result.body.rsplit(" Built for creators.", 1)[0]
    assert body_without_tail.endswith("…")


def test_impossible_length_keeps_phrases_and_warns(settings) -> None:
    long_phrase = "This mandatory phrase is far too long to fit into a fifty character caption"
    brief = make_brief(mandatory_phrases=[long_phrase], caption={"max_length": 50})
    transport = FakeTransport(gateway="short")
    result = generate_caption(brief, settings, use_llm=True, transport=transport)
    assert long_phrase in result.text
    assert any("exceeds max_length" in w for w in result.warnings)


def test_phrase_matching_is_case_and_whitespace_insensitive() -> None:
    assert contains_phrase("we are BUILT   for creators!", "Built for creators") is True
    assert contains_phrase("built for creator", "Built for creators") is False

@pytest.fixture
def settings(settings):
    import dataclasses

    return dataclasses.replace(settings, llm_base_url="http://127.0.0.1:4000/v1")
