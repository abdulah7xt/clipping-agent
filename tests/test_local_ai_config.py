"""Default AI configuration must stay local and free."""

from __future__ import annotations

from pathlib import Path

from clipagent.config import load_settings

ROOT = Path(__file__).resolve().parent.parent


def test_default_llm_endpoint_is_not_the_gateway() -> None:
    settings = load_settings(env={}, project_root=ROOT, use_dotenv=False)
    assert settings.llm_base_url == ""
    assert "4000" not in settings.llm_base_url
    assert "11434" in settings.ollama_base_url  # local Ollama remains the default


def test_explicit_llm_endpoint_is_still_respected() -> None:
    settings = load_settings(
        env={"LLM_BASE_URL": "http://127.0.0.1:9999/v1"}, project_root=ROOT, use_dotenv=False
    )
    assert settings.llm_base_url == "http://127.0.0.1:9999/v1"


def test_default_caption_attempts_never_target_port_4000(settings) -> None:
    from clipagent.brief import parse_brief_data
    from clipagent.captions import generate_caption

    calls: list[str] = []

    def transport(url, headers, payload, timeout):
        calls.append(url)
        return {"choices": [{"message": {"content": "Built for creators"}}]}

    brief = parse_brief_data(
        {"campaign_id": "local-ai", "title": "Local AI", "mandatory_phrases": ["Built for creators"]}
    )
    generate_caption(brief, settings, clip_index=1, transport=transport)
    assert calls
    assert all("11434" in url for url in calls)
    assert not any("4000" in url for url in calls)
