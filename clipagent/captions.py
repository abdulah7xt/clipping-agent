"""Caption generation.

Order of attempts:
  1. OpenAI-compatible chat endpoint (LLM_BASE_URL, e.g. the ai-gateway)
  2. Direct local Ollama endpoint (OLLAMA_BASE_URL)
  3. Deterministic campaign templates

Whatever the source, required campaign elements (mandatory phrases, hashtags,
mentions) are enforced and the result is length-checked against the brief.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Callable

from .brief import CampaignBrief
from .config import Settings
from .logging_setup import redact

HASHTAG_RE = re.compile(r"(?<!\w)#[A-Za-z0-9_]+")
MENTION_RE = re.compile(r"(?<![\w@])@[A-Za-z0-9._]{2,}")
MAX_INSTAGRAM_HASHTAGS = 30
HARD_MAX_CAPTION_LENGTH = 2200

Transport = Callable[[str, dict, dict, float], dict]


@dataclass
class CaptionResult:
    body: str
    hashtags: list[str]
    mentions: list[str]
    text: str
    source: str
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "body": self.body,
            "hashtags": list(self.hashtags),
            "mentions": list(self.mentions),
            "text": self.text,
            "source": self.source,
            "warnings": list(self.warnings),
        }


def _default_transport(url: str, headers: dict, payload: dict, timeout: float) -> dict:
    import requests

    response = requests.post(url, headers=headers, json=payload, timeout=timeout)
    response.raise_for_status()
    return response.json()


def _safe_error(exc: Exception, settings: Settings) -> str:
    text = redact(f"{type(exc).__name__}: {exc}", settings.secret_values())
    flat = " ".join(text.split())
    return flat if len(flat) <= 120 else flat[:117] + "..."


def normalize_for_match(text: str) -> str:
    return " ".join(text.casefold().split())


def contains_phrase(text: str, phrase: str) -> bool:
    return normalize_for_match(phrase) in normalize_for_match(text)


def _unique(items: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        key = item.casefold()
        if key not in seen:
            seen.add(key)
            out.append(item)
    return out


def _clean_model_output(raw: str) -> str:
    text = raw.strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    text = re.sub(
        r"^(?:here(?:'s| is)\s+(?:a|the)\s+caption(?:\s+for\s+[^:]+)?|caption)\s*[:\-]\s*",
        "",
        text.strip(),
        flags=re.IGNORECASE,
    )
    text = text.replace("**", "").strip()
    while len(text) >= 2 and text[0] in "\"'“”‘’" and text[-1] in "\"'“”‘’":
        text = text[1:-1].strip()
    return " ".join(text.split())


def _smart_trim(text: str, budget: int) -> str:
    text = " ".join(text.split())
    if budget <= 0:
        return ""
    if len(text) <= budget:
        return text
    if budget == 1:
        return "…"
    cut = text[: budget - 1]
    if " " in cut:
        cut = cut.rsplit(" ", 1)[0]
    cut = cut.rstrip(" ,;:.-—–")
    return (cut + "…") if cut else "…"


def _template_body(brief: CampaignBrief, clip_index: int) -> str:
    phrases = brief.mandatory_phrases
    fallback = brief.description.strip() or brief.title
    phrase = phrases[(clip_index - 1) % len(phrases)] if phrases else fallback
    templates = brief.caption.templates or ["{title} — {phrase}", "{title}: {phrase}"]
    template = templates[(clip_index - 1) % len(templates)]
    try:
        body = template.format(
            title=brief.title, phrase=phrase, campaign=brief.title, campaign_id=brief.campaign_id
        )
    except (KeyError, IndexError, ValueError):
        body = f"{brief.title} — {phrase}"
    return _clean_model_output(body) or brief.title


def _compose(
    brief: CampaignBrief,
    raw_text: str,
    source: str,
    warnings: list[str],
    clip_index: int,
) -> CaptionResult:
    max_len = min(brief.caption.max_length, HARD_MAX_CAPTION_LENGTH)
    raw = _clean_model_output(raw_text)
    if not raw:
        raw = _template_body(brief, clip_index)
        if source != "template":
            warnings.append(f"{source}: empty caption; used template text instead")

    found_hashtags = _unique(HASHTAG_RE.findall(raw))
    found_mentions = _unique(MENTION_RE.findall(raw))
    base = HASHTAG_RE.sub(" ", MENTION_RE.sub(" ", raw))
    base = " ".join(base.split()).strip(" -–—:;,")

    # Hashtags and mentions are appended deterministically from the brief;
    # anything extra a model produced is ignored (brand safety).
    required_hashtags = list(brief.hashtags)
    required_keys = {tag.casefold() for tag in required_hashtags}
    ignored_hashtags = [tag for tag in found_hashtags if tag.casefold() not in required_keys]
    if ignored_hashtags and source != "template":
        warnings.append(f"ignored unrequested hashtag(s): {' '.join(ignored_hashtags)}")
    hashtags = required_hashtags

    required_mentions = list(brief.mentions)
    ignored_mentions = [m for m in found_mentions if m.casefold() not in {r.casefold() for r in required_mentions}]
    if ignored_mentions:
        warnings.append(f"ignored unrequested mention(s): {' '.join(ignored_mentions)}")
    mentions = required_mentions

    if source != "template":
        # Avoid duplicated brand name when the model already wrote a complete line.
        if not base:
            base = _template_body(brief, clip_index)
    if not base:
        base = brief.title

    missing_phrases = [p for p in brief.mandatory_phrases if not contains_phrase(base, p)]
    required_sentences = []
    for phrase in missing_phrases:
        suffix = "" if phrase.rstrip().endswith((".", "!", "?", "…")) else "."
        required_sentences.append(phrase.strip() + suffix)
        warnings.append(f"added missing mandatory phrase: {phrase}")
    required_tail = " ".join(required_sentences)

    mentions_line = " ".join(mentions)
    hashtags_line = " ".join(hashtags)
    separators = 0
    suffix_len = 0
    if mentions_line:
        suffix_len += len(mentions_line)
        separators += 2
    if hashtags_line:
        suffix_len += len(hashtags_line)
        separators += 2 if mentions_line else 2
    allowed_body = max_len - suffix_len - separators

    if required_tail and len(required_tail) > allowed_body:
        # Cannot fit raw text plus requirements: keep requirements and warn.
        body = required_tail
        warnings.append("caption exceeds max_length even after trimming optional text; shorten the brief's phrases")
    elif required_tail:
        raw_budget = allowed_body - len(required_tail) - 1
        if raw_budget >= 12:
            body = f"{_smart_trim(base, raw_budget)} {required_tail}"
            if len(base) > raw_budget:
                warnings.append(f"caption body trimmed to fit {max_len} characters")
        else:
            body = required_tail
            if len(body) > allowed_body:
                warnings.append("caption exceeds max_length; shorten the brief's phrases")
    else:
        body = _smart_trim(base, allowed_body) if len(base) > allowed_body else base
        if len(body) < len(base) and allowed_body >= 12:
            warnings.append(f"caption body trimmed to fit {max_len} characters")
        elif len(base) > allowed_body:
            warnings.append("caption exceeds max_length; shorten the caption or raise caption.max_length")

    parts = [body]
    if mentions_line:
        parts.append(mentions_line)
    if hashtags_line:
        parts.append(hashtags_line)
    text = "\n\n".join(parts).strip()
    return CaptionResult(
        body=body,
        hashtags=hashtags,
        mentions=mentions,
        text=text,
        source=source,
        warnings=warnings,
    )


def _build_prompt(brief: CampaignBrief, clip_index: int) -> tuple[str, str]:
    system = (
        "You write one short social-media caption body for a brand campaign. "
        "Write 1-2 natural sentences in the requested tone. Do not use hashtags, @mentions, "
        "labels, quotes, markdown, bullet points or explanations. Do not list audience data. "
        "Do not invent facts, prices, dates or claims. Return only the caption body."
    )
    lines = [
        f"Campaign: {brief.title}",
        f"Clip number: {clip_index} of {brief.selection.clip_count} (make it different from the other clips)",
        f"Tone: {brief.caption.tone}",
        f"Maximum length: {min(brief.caption.max_length, HARD_MAX_CAPTION_LENGTH)} characters "
        "(required hashtags and mentions are appended automatically later).",
    ]
    if brief.description.strip():
        lines.append(f"Description: {brief.description.strip()}")
    if brief.mandatory_phrases:
        lines.append("Include these phrases verbatim: " + " | ".join(brief.mandatory_phrases))
    lines.append("Return only the caption body text.")
    return system, "\n".join(lines)


def _llm_caption(
    brief: CampaignBrief,
    settings: Settings,
    clip_index: int,
    transport: Transport,
    warnings: list[str],
    logger=None,
) -> tuple[str, str] | None:
    system, user = _build_prompt(brief, clip_index)
    attempts: list[tuple[str, str, dict, str]] = []
    if settings.llm_base_url and settings.llm_model:
        headers = {"Content-Type": "application/json"}
        if settings.llm_api_key:
            headers["Authorization"] = f"Bearer {settings.llm_api_key}"
        attempts.append(("gateway", f"{settings.llm_base_url}/chat/completions", headers, settings.llm_model))
    if settings.ollama_base_url and settings.ollama_model:
        attempts.append(
            ("ollama", f"{settings.ollama_base_url}/chat/completions", {"Content-Type": "application/json"}, settings.ollama_model)
        )
    for source, url, headers, model in attempts:
        payload = {
            "model": model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "temperature": 0.4,
            "max_tokens": 220,
            "stream": False,
        }
        try:
            data = transport(url, headers, payload, settings.llm_timeout)
            content = data["choices"][0]["message"]["content"]
            text = _clean_model_output(content) if isinstance(content, str) else ""
            if text:
                if logger:
                    logger.info("caption generated by LLM backend", extra={"backend": source, "model": model})
                return text, source
            warnings.append(f"{source}: LLM returned an empty caption")
        except Exception as exc:  # noqa: BLE001 - any backend failure falls through
            reason = _safe_error(exc, settings)
            warnings.append(f"{source}: unavailable ({reason})")
            if logger:
                logger.warning("caption LLM backend unavailable", extra={"backend": source, "error": reason})
    return None


def generate_caption(
    brief: CampaignBrief,
    settings: Settings,
    *,
    clip_index: int = 1,
    use_llm: bool = True,
    transport: Transport | None = None,
    logger=None,
) -> CaptionResult:
    """Generate the caption for one clip, never raising for backend outages."""
    warnings: list[str] = []
    if use_llm:
        result = _llm_caption(brief, settings, clip_index, transport or _default_transport, warnings, logger=logger)
        if result is not None:
            text, source = result
            return _compose(brief, text, source, warnings, clip_index)
    body = _template_body(brief, clip_index)
    return _compose(brief, body, "template", warnings, clip_index)
