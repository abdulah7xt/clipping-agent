"""Caption generation, quality scoring and manual caption parsing.

Order of attempts:
  1. OpenAI-compatible chat endpoint (LLM_BASE_URL, only when explicitly configured)
  2. Direct local Ollama endpoint (OLLAMA_BASE_URL)
  3. Deterministic campaign templates

For LLM backends a single request asks for several numbered candidates; each
candidate is cleaned and ranked with a deterministic, explainable heuristic
(grounding in the brief, mandatory phrase usage, length, clichés, invented
numbers, repetition, similarity to earlier clips).  Whatever the source,
required campaign elements (mandatory phrases, footage attribution, hashtags,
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
CANDIDATE_COUNT = 3
QUALITY_METHOD = "heuristic-v1"

Transport = Callable[[str, dict, dict, float], dict]

_STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "be", "been", "but", "by", "can", "for",
    "from", "has", "have", "here", "into", "is", "it", "its", "more", "not", "of",
    "on", "or", "our", "out", "that", "the", "their", "them", "then", "there",
    "these", "they", "this", "to", "up", "was", "we", "were", "what", "when",
    "where", "which", "who", "will", "with", "you", "your",
}

_CLICHE_PHRASES = (
    "unleash your",
    "elevate your",
    "game-changer",
    "game changer",
    "in today's fast-paced",
    "in todays fast-paced",
    "revolutionize",
    "take it to the next level",
    "dive into",
    "look no further",
    "without further ado",
    "think outside the box",
    "possibilities are endless",
    "seamless experience",
    "cutting-edge",
    "state-of-the-art",
    "one-stop shop",
    "level up your",
)

_PLACEHOLDER_PATTERNS = (
    re.compile(r"\blorem ipsum\b", re.IGNORECASE),
    re.compile(r"\[[^\]]*\]"),
    re.compile(r"\{[^}]*\}"),
    re.compile(r"\b(?:todo|tbd|placeholder|your caption here|insert .{0,24} here)\b", re.IGNORECASE),
)

_WORD_RE = re.compile(r"[A-Za-z][A-Za-z'-]+")
_NUMBER_RE = re.compile(r"(?<![\w.])(?:[$€£]\s?)?\d[\d,.]*%?")
_FENCE_RE = re.compile(r"```[a-zA-Z]*")
_CANDIDATE_PREFIX_RE = re.compile(
    r"^\s*(?:(?:[-*•])|(?:\d+\s*[.):])|(?:option|choice)\s*\d+\s*[.:)-]|(?:caption)\s*\d*\s*[.:)-])?\s*",
    re.IGNORECASE,
)

SEVERE_QUALITY_ISSUES = (
    "placeholder text",
    "duplicate sentence",
    "duplicate of an earlier clip caption",
    "banned phrase",
)


@dataclass
class CaptionResult:
    body: str
    hashtags: list[str]
    mentions: list[str]
    text: str
    source: str
    warnings: list[str] = field(default_factory=list)
    quality: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "body": self.body,
            "hashtags": list(self.hashtags),
            "mentions": list(self.mentions),
            "text": self.text,
            "source": self.source,
            "warnings": list(self.warnings),
            "quality": dict(self.quality),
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


def split_candidates(raw: str) -> list[str]:
    """Split an LLM response into de-duplicated, cleaned caption candidates."""
    if not raw or not raw.strip():
        return []
    text = _FENCE_RE.sub("", raw).replace("```", "").strip()
    candidates: list[str] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        line = _CANDIDATE_PREFIX_RE.sub("", line, count=1).strip()
        cleaned = _clean_model_output(line)
        if cleaned:
            candidates.append(cleaned)
    if len(candidates) <= 1:
        cleaned = _clean_model_output(text)
        return [cleaned] if cleaned else []
    candidates = _unique(candidates)
    # Models sometimes number the first line and forget the rest: keep all.
    return candidates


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


# --- caption quality scoring ------------------------------------------------


def _content_words(text: str) -> set[str]:
    return {
        word.casefold()
        for word in _WORD_RE.findall(text or "")
        if len(word) >= 4 and word.casefold() not in _STOPWORDS
    }


def _strip_tags(text: str) -> str:
    stripped = HASHTAG_RE.sub(" ", MENTION_RE.sub(" ", text or ""))
    return " ".join(stripped.split()).strip(" -–—:;,")


def _body_from_caption(raw_text: str) -> str:
    return _strip_tags(raw_text)


def _assess_text(
    brief: CampaignBrief,
    raw_text: str,
    *,
    previous: list[str] | tuple[str, ...] = (),
    final: bool = False,
) -> dict:
    """Score one caption candidate (or a final composed caption) deterministically."""
    raw = _clean_model_output(raw_text) if not final else " ".join((raw_text or "").split())
    body = _body_from_caption(raw)
    issues: list[str] = []
    score = 50.0

    words = _WORD_RE.findall(body)
    word_count = len(words)
    if word_count < 4:
        score -= 25
        issues.append("too short")
    elif word_count < 8:
        score -= 5
    elif word_count <= 32:
        score += 15
    elif word_count <= 45:
        score += 5
    else:
        score -= 8
        issues.append("too long")

    sentences = [part.strip() for part in re.split(r"(?<=[.!?])\s+", body.strip()) if part.strip()]
    sentence_count = max(1, len(sentences))
    if len(sentences) <= 2:
        score += 10
    elif len(sentences) == 3:
        score += 2
    else:
        score -= 8
        issues.append("too many sentences")

    matched_phrases = [phrase for phrase in brief.mandatory_phrases if contains_phrase(body, phrase)]
    score += 12.0 * len(matched_phrases)
    if brief.mandatory_phrases and not matched_phrases:
        score -= 5
        issues.append("no mandatory phrase")

    attribution = brief.footage.usage_rules.attribution.strip()
    if attribution and contains_phrase(body, attribution):
        score += 6

    context = _content_words(f"{brief.title} {brief.description} {attribution}")
    body_words = _content_words(body)
    grounded = sorted(context & body_words)
    if context:
        score += min(15.0, 5.0 * len(grounded))
        if not grounded:
            score -= 3
            issues.append("not grounded in brief")
    if _content_words(brief.title) & body_words:
        score += 3

    lowered = body.casefold()
    for phrase in _CLICHE_PHRASES:
        if phrase in lowered:
            score -= 10
            issues.append(f"generic phrase: {phrase}")
    for phrase in brief.banned_phrases:
        if contains_phrase(body, phrase):
            score -= 40
            issues.append(f"banned phrase: {phrase}")
    for pattern in _PLACEHOLDER_PATTERNS:
        if pattern.search(body):
            score -= 40
            issues.append("placeholder text")
            break

    context_numbers = set(
        _NUMBER_RE.findall(
            f"{brief.title} {brief.description} {' '.join(brief.mandatory_phrases)} {attribution}"
        )
    )
    invented = [number for number in _NUMBER_RE.findall(body) if number not in context_numbers]
    if invented:
        score -= 12
        issues.append("unsupported number(s): " + ", ".join(_unique(invented)[:3]))

    normalized_words = [word.casefold() for word in words]
    if word_count >= 6 and len(set(normalized_words)) < max(3, word_count * 0.55):
        score -= 12
        issues.append("repeated wording")

    normalized_sentences = [sentence.casefold().strip(" .!?;:,") for sentence in sentences]
    if len(sentences) >= 2 and len(set(normalized_sentences)) < len(sentences):
        score -= 20
        issues.append("duplicate sentence")

    if body:
        if body[-1] in ".!?":
            score += 3
        elif body.rstrip().endswith(("...", "…", ",", ";", ":", " and", " but", " or", " with", " the", " a")):
            score -= 8
            issues.append("unfinished sentence")

    if not final:
        if HASHTAG_RE.search(raw):
            score -= 3
            issues.append("model included hashtags (removed)")
        if MENTION_RE.search(raw):
            score -= 3
            issues.append("model included mentions (removed)")

    if len(raw) > min(brief.caption.max_length, HARD_MAX_CAPTION_LENGTH):
        score -= 8
        issues.append("over the caption length limit")

    if body:
        normalized_body = normalize_for_match(body)
        for earlier in previous:
            earlier_body = normalize_for_match(_body_from_caption(earlier))
            if not earlier_body:
                continue
            if normalized_body == earlier_body:
                score -= 30
                issues.append("duplicate of an earlier clip caption")
            else:
                a, b = set(normalized_body.split()), set(earlier_body.split())
                union = a | b
                if union and len(a & b) / len(union) >= 0.7:
                    score -= 12
                    issues.append("very similar to an earlier clip caption")

    return {
        "method": QUALITY_METHOD,
        "score": round(max(0.0, min(100.0, score)), 2),
        "issues": _unique(issues),
        "words": word_count,
        "sentences": len(sentences),
        "grounded_terms": grounded,
    }


def assess_caption_quality(
    brief: CampaignBrief,
    text: str,
    *,
    previous: list[str] | tuple[str, ...] = (),
) -> dict:
    """Public quality assessment for a final caption (body + tags)."""
    return _assess_text(brief, text, previous=previous, final=True)


def caption_quality_flags(quality: dict | None) -> tuple[list[str], list[str]]:
    """Return (severe_issues, warning_issues) for a caption quality record."""
    if not isinstance(quality, dict):
        return [], []
    issues: list[str] = []
    for key in ("issues",):
        for item in quality.get(key) or []:
            if item not in issues:
                issues.append(str(item))
    final = quality.get("final")
    if isinstance(final, dict):
        for item in final.get("issues") or []:
            if item not in issues:
                issues.append(str(item))
    severe = [item for item in issues if any(item.startswith(prefix) for prefix in SEVERE_QUALITY_ISSUES)]
    mild = [item for item in issues if item not in severe]
    return severe, mild


# --- composing final caption ------------------------------------------------


def _compose(
    brief: CampaignBrief,
    raw_text: str,
    source: str,
    warnings: list[str],
    clip_index: int,
    *,
    quality: dict | None = None,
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

    attribution = brief.footage.usage_rules.attribution.strip()
    if attribution and not contains_phrase(base, attribution):
        suffix = "" if attribution.endswith((".", "!", "?", "…")) else "."
        required_sentences.append(attribution + suffix)
        warnings.append(f"added missing footage attribution: {attribution}")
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

    banned_found = [phrase for phrase in brief.banned_phrases if contains_phrase(text, phrase)]
    if banned_found:
        warnings.append(
            "caption contains banned phrase(s): "
            + ", ".join(banned_found)
            + "; rewrite the caption (validation will block approval)"
        )

    final_quality = assess_caption_quality(brief, text)
    if quality is None:
        quality_payload = dict(final_quality)
    else:
        quality_payload = dict(quality)
    quality_payload["final"] = final_quality
    quality_payload["final_score"] = final_quality["score"]
    return CaptionResult(
        body=body,
        hashtags=hashtags,
        mentions=mentions,
        text=text,
        source=source,
        warnings=warnings,
        quality=quality_payload,
    )


def manual_caption(
    brief: CampaignBrief,
    text: str,
    *,
    exact: bool = True,
    clip_index: int = 1,
) -> CaptionResult:
    """Build a caption from human-supplied text.

    ``exact=True`` keeps the text exactly as supplied (tags/mentions included)
    and lets validation report anything missing.  ``exact=False`` treats the
    input as body text and deterministically appends required phrases,
    mentions and hashtags (same rules as generated captions).
    """
    cleaned = (text or "").strip()
    if not cleaned:
        raise ValueError("caption text must not be empty")
    if not exact:
        return _compose(brief, cleaned, "manual", [], clip_index)
    hashtags = _unique(HASHTAG_RE.findall(cleaned))
    mentions = _unique(MENTION_RE.findall(cleaned))
    body = _body_from_caption(cleaned) or cleaned
    return CaptionResult(
        body=body,
        hashtags=hashtags,
        mentions=mentions,
        text=cleaned,
        source="manual",
        warnings=[],
        quality=assess_caption_quality(brief, cleaned),
    )


# --- LLM prompting / backends ----------------------------------------------


def _build_prompt(
    brief: CampaignBrief,
    clip_index: int,
    *,
    clip_total: int | None = None,
    used_captions: list[str] | None = None,
) -> tuple[str, str]:
    system = (
        "You write short, natural Instagram caption bodies for a brand campaign. "
        f"Write {CANDIDATE_COUNT} different options, one per line, numbered 1. 2. 3. "
        "Each option must be 1-2 sentences (8-30 words) in the requested tone and use only facts "
        "from the campaign brief. Never invent prices, dates, discounts, statistics or claims. "
        "Avoid generic filler phrases. Do not use hashtags, @mentions, labels, quotes, markdown, "
        "bullet points or explanations. Return only the numbered caption options."
    )
    total = clip_total or brief.selection.clip_count
    lines = [
        f"Campaign: {brief.title}",
        f"Clip: {clip_index} of {total} (each option should take a different angle; clips must not repeat)",
        f"Tone: {brief.caption.tone}",
        f"Maximum length: {min(brief.caption.max_length, HARD_MAX_CAPTION_LENGTH)} characters "
        "(required hashtags and mentions are appended automatically later).",
    ]
    if brief.description.strip():
        lines.append(f"Description: {brief.description.strip()}")
    if brief.mandatory_phrases:
        lines.append("Include these phrases verbatim when possible: " + " | ".join(brief.mandatory_phrases))
    if brief.banned_phrases:
        lines.append("Never use these words or phrases: " + " | ".join(brief.banned_phrases))
    attribution = brief.footage.usage_rules.attribution.strip()
    if attribution:
        lines.append(f"Footage credit that must appear: {attribution}")
    if used_captions:
        earlier = " | ".join(" ".join(item.split())[:160] for item in used_captions[-2:])
        lines.append(f"Do not repeat these captions from earlier clips: {earlier}")
    lines.append("Return only the numbered caption options, one per line.")
    return system, "\n".join(lines)


def _llm_caption(
    brief: CampaignBrief,
    settings: Settings,
    clip_index: int,
    transport: Transport,
    warnings: list[str],
    logger=None,
    *,
    clip_total: int | None = None,
    used_captions: list[str] | None = None,
) -> tuple[list[str], str] | None:
    system, user = _build_prompt(brief, clip_index, clip_total=clip_total, used_captions=used_captions)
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
            "temperature": 0.7,
            "max_tokens": 320,
            "stream": False,
        }
        try:
            data = transport(url, headers, payload, settings.llm_timeout)
            content = data["choices"][0]["message"]["content"]
            candidates = split_candidates(content) if isinstance(content, str) else []
            if candidates:
                if logger:
                    logger.info(
                        "caption candidates generated by LLM backend",
                        extra={"backend": source, "model": model, "candidates": len(candidates)},
                    )
                return candidates, source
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
    clip_total: int | None = None,
    use_llm: bool = True,
    transport: Transport | None = None,
    logger=None,
    used_captions: list[str] | None = None,
) -> CaptionResult:
    """Generate the caption for one clip, never raising for backend outages."""
    warnings: list[str] = []
    previous = list(used_captions or [])
    if use_llm:
        result = _llm_caption(
            brief,
            settings,
            clip_index,
            transport or _default_transport,
            warnings,
            logger=logger,
            clip_total=clip_total,
            used_captions=previous,
        )
        if result is not None:
            candidates, source = result
            scored = []
            for position, candidate in enumerate(candidates, start=1):
                assessment = _assess_text(brief, candidate, previous=previous, final=False)
                scored.append((assessment["score"], -position, candidate, assessment))
            scored.sort(key=lambda item: (-item[0], -item[1]))
            _best_score, neg_position, best_text, best_assessment = scored[0]
            quality = dict(best_assessment)
            quality.update(
                {
                    "candidates": len(candidates),
                    "selected": -neg_position,
                    "candidate_scores": [
                        {"option": -neg_pos, "score": assess["score"], "issues": assess["issues"]}
                        for score, neg_pos, _text, assess in scored
                    ],
                }
            )
            severe, _mild = caption_quality_flags(best_assessment)
            if severe:
                reasons = "; ".join(severe)
                warnings.append(
                    f"{source}: discarded generated caption ({reasons}); used template text instead"
                )
                quality["fallback"] = True
                quality["fallback_reason"] = reasons
                body = _template_body(brief, clip_index)
                return _compose(brief, body, "template", warnings, clip_index, quality=quality)
            return _compose(brief, best_text, source, warnings, clip_index, quality=quality)
    body = _template_body(brief, clip_index)
    return _compose(brief, body, "template", warnings, clip_index)
