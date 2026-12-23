"""AI-assisted extraction of campaign requirements from unstructured briefs.

The local LLM (gateway then Ollama) is asked for strict JSON; every field is
then sanitized deterministically before it can reach a campaign brief:

* hashtags / mentions / mandatory and on-screen phrases must appear verbatim in
  the source text (the model can never invent brand elements);
* values are de-duplicated and capped;
* any backend or JSON failure falls back to the deterministic brief parser.

No service is assumed to be running: if both backends are unreachable the
result is simply ``source="none"`` with the reason recorded.
"""

from __future__ import annotations

import json
import re
from typing import Callable

from .brief import ASPECT_SIZES, HASHTAG_RE, MENTION_RE
from .config import Settings
from .logging_setup import redact

Transport = Callable[[str, dict, dict, float], dict]

MAX_SOURCE_CHARS = 12000
MAX_LIST_ITEMS = 20
_LIST_FIELDS = (
    "mandatory_phrases",
    "banned_phrases",
    "onscreen_phrases",
    "hashtags",
    "mentions",
    "allowed_channels",
    "prohibited_uses",
)
_STRING_FIELDS = ("description", "intended_use", "aspect_ratio", "tone")
_GROUNDED_FIELDS = {"mandatory_phrases", "onscreen_phrases", "hashtags", "mentions"}

_SYSTEM_PROMPT = (
    "You extract campaign requirements into strict JSON. Use only facts stated in the brief. "
    "Never invent hashtags, mentions, brand phrases, prices, rewards, promo codes or claims. "
    "Omit any field you are unsure about. Return only a JSON object, no prose."
)


class ExtractionError(RuntimeError):
    """Raised only for programming errors; LLM failures are returned as warnings."""


def _default_transport(url: str, headers: dict, payload: dict, timeout: float) -> dict:
    import requests

    response = requests.post(url, headers=headers, json=payload, timeout=timeout)
    response.raise_for_status()
    return response.json()


def _safe_error(exc: Exception, settings: Settings) -> str:
    text = redact(f"{type(exc).__name__}: {exc}", settings.secret_values())
    flat = " ".join(text.split())
    return flat if len(flat) <= 120 else flat[:117] + "..."


def _build_prompt(text: str) -> str:
    return (
        "Campaign brief:\n"
        "<<<\n"
        f"{text[:MAX_SOURCE_CHARS]}\n"
        ">>>\n\n"
        "Return a JSON object with any of these optional keys:\n"
        '  "description": one factual sentence,\n'
        '  "mandatory_phrases": exact phrases the campaign requires,\n'
        '  "banned_phrases": words/phrases the campaign forbids,\n'
        '  "onscreen_phrases": text that must be readable on screen,\n'
        '  "hashtags": only hashtags literally present above,\n'
        '  "mentions": only @handles literally present above,\n'
        '  "allowed_channels": platforms named above (e.g. "instagram", "tiktok"),\n'
        '  "prohibited_uses": uses the brief forbids,\n'
        '  "intended_use": short summary of the intended use,\n'
        '  "aspect_ratio": one of 9:16, 1:1, 4:5, 16:9 if stated,\n'
        '  "tone": requested tone.\n'
        "Lists are arrays of short strings. Omit anything not stated."
    )


def _chat(
    settings: Settings,
    text: str,
    transport: Transport,
    warnings: list[str],
) -> tuple[str, str] | None:
    attempts: list[tuple[str, str, dict, str]] = []
    if settings.llm_base_url and settings.llm_model:
        headers = {"Content-Type": "application/json"}
        if settings.llm_api_key:
            headers["Authorization"] = f"Bearer {settings.llm_api_key}"
        attempts.append(("gateway", f"{settings.llm_base_url}/chat/completions", headers, settings.llm_model))
    if settings.ollama_base_url and settings.ollama_model:
        attempts.append(
            (
                "ollama",
                f"{settings.ollama_base_url}/chat/completions",
                {"Content-Type": "application/json"},
                settings.ollama_model,
            )
        )
    for source, url, headers, model in attempts:
        payload = {
            "model": model,
            "messages": [
                {"role": "system", "content": _SYSTEM_PROMPT},
                {"role": "user", "content": _build_prompt(text)},
            ],
            "temperature": 0.1,
            "max_tokens": 400,
            "stream": False,
        }
        try:
            data = transport(url, headers, payload, settings.llm_timeout)
            content = data["choices"][0]["message"]["content"]
        except Exception as exc:  # noqa: BLE001 - any backend failure falls through
            warnings.append(f"{source}: unavailable ({_safe_error(exc, settings)})")
            continue
        if isinstance(content, str) and content.strip():
            return content, source
        warnings.append(f"{source}: returned an empty extraction")
    return None


def parse_model_json(raw: str) -> dict | None:
    """Parse a JSON object from a model reply (tolerates code fences and prose)."""
    if not raw:
        return None
    cleaned = re.sub(r"```[a-zA-Z]*", "", raw).replace("```", "").strip()
    start, end = cleaned.find("{"), cleaned.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        data = json.loads(cleaned[start : end + 1])
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


def _dedupe(items: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        key = item.casefold()
        if key not in seen:
            seen.add(key)
            out.append(item)
    return out


def _clean_list(field: str, values: object, source_folded: str, dropped: list[str]) -> list[str]:
    if not isinstance(values, list):
        return []
    cleaned: list[str] = []
    for raw in values[:MAX_LIST_ITEMS]:
        if not isinstance(raw, str):
            continue
        item = " ".join(raw.split()).strip()
        if not item:
            continue
        if field == "hashtags":
            if not item.startswith("#"):
                item = "#" + item
            if not HASHTAG_RE.match(item):
                drop_item = item
                dropped.append(f"hashtag {drop_item!r} (invalid)")
                continue
        if field == "mentions":
            if not item.startswith("@"):
                item = "@" + item
            if not MENTION_RE.match(item):
                dropped.append(f"mention {item!r} (invalid)")
                continue
        if field in _GROUNDED_FIELDS and item.casefold() not in source_folded:
            dropped.append(f"{field}: {item!r} (not in the source text)")
            continue
        cleaned.append(item)
    return _dedupe(cleaned)


def _clean_fields(data: dict, text: str) -> tuple[dict, list[str]]:
    source_folded = " ".join(text.casefold().split())
    dropped: list[str] = []
    fields: dict = {}
    for field in _LIST_FIELDS:
        if field in data:
            values = _clean_list(field, data[field], source_folded, dropped)
            if values:
                fields[field] = values
    for field in _STRING_FIELDS:
        value = data.get(field)
        if not isinstance(value, str):
            continue
        cleaned = " ".join(value.split()).strip()
        if not cleaned:
            continue
        if field == "aspect_ratio":
            compact = cleaned.replace(" ", "")
            if compact not in ASPECT_SIZES:
                dropped.append(f"aspect_ratio {cleaned!r} (unsupported)")
                continue
            if compact not in source_folded.replace(" ", ""):
                dropped.append(f"aspect_ratio {cleaned!r} (not in the source text)")
                continue
            cleaned = compact
        if field == "description" and len(cleaned) > 500:
            cleaned = cleaned[:497] + "..."
        fields[field] = cleaned
    return fields, dropped


def extract_requirements(
    text: str,
    settings: Settings,
    *,
    transport: Transport | None = None,
) -> dict:
    """Extract structured campaign fields from free-form brief text.

    Returns ``{"fields": {...}, "source": "gateway"|"ollama"|"none",
    "warnings": [...], "dropped": [...]}`` - never raises for LLM failures.
    """
    warnings: list[str] = []
    if not (text or "").strip():
        return {"fields": {}, "source": "none", "warnings": ["no campaign text to extract from"], "dropped": []}
    reply = _chat(settings, text, transport or _default_transport, warnings)
    if reply is None:
        return {"fields": {}, "source": "none", "warnings": warnings, "dropped": []}
    raw, source = reply
    data = parse_model_json(raw)
    if data is None:
        warnings.append(f"{source}: reply was not valid JSON; keeping the deterministic parse")
        return {"fields": {}, "source": source, "warnings": warnings, "dropped": []}
    fields, dropped = _clean_fields(data, text)
    return {"fields": fields, "source": source, "warnings": warnings, "dropped": dropped}
