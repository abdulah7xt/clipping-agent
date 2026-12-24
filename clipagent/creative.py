"""Local creative helpers adapted from the Instagram agent skill.

Source: https://github.com/Jakeschincariol/instagram-agent-skill
Copyright (c) 2026 Jake Schincariol - MIT License.
See .opencode/skills/instagram-creative/SKILL.md for the license notice.

This is a local, offline reimplementation of the useful parts: hook scoring,
caption checks, beat timing for spoken scripts and text humanization. It has no
network access, no dependencies and never posts anything. The hook score is an
advisory heuristic: the upstream author measured that it catches weak hooks but
does NOT predict which decent hook will perform (AUC 0.56 vs a coin flip).
"""

from __future__ import annotations

import re
import statistics
from collections.abc import Sequence
from dataclasses import dataclass

WORD_RE = re.compile(r"[A-Za-z0-9$%'’-]+")
NUMBER_RE = re.compile(
    r"\$\s?\d[\d,]*(?:\.\d+)?"
    r"|\b\d[\d,]*(?:\.\d+)?\s?(?:%|k\b|x\b|hrs?\b|hours?\b|mins?\b|minutes?\b|days?\b|weeks?\b|months?\b|years?\b)?",
    re.IGNORECASE,
)
PROPER_RE = re.compile(r"(?<!^)\b(?:[A-Z][a-z]{2,}|[A-Z][a-z]+[A-Z][A-Za-z]*)\b")
PROPER_TOKEN_RE = re.compile(r"^(?:[A-Z][a-z]{2,}|[A-Z][a-z]+[A-Z][A-Za-z]*)$")
HASHTAG_RE = re.compile(r"(?:^|\s)(#[A-Za-z0-9_]+)")
MENTION_RE = re.compile(r"(?:^|\s)(@[A-Za-z0-9_.]+)")
EMOJI_RE = re.compile(r"[\U0001F300-\U0001FAFF☀-➿]")
# Numbers, capitalized names and CamelCase brands (ForgeGUI) are all concrete.
CONCRETE_RE = re.compile(
    r"\$\s?\d|\b\d[\d,.]*\b|(?<!^)\b(?:[A-Z][a-z]{2,}|[A-Z][a-z]+[A-Z][A-Za-z]*)\b",
    re.MULTILINE,
)

SPOKEN_NUMBERS = {
    "zero", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten",
    "eleven", "twelve", "fifteen", "twenty", "thirty", "forty", "fifty", "sixty",
    "seventy", "eighty", "ninety", "hundred", "thousand", "million", "billion",
    "dozen", "half", "twice", "triple",
}
MONEY_WORDS = {"dollars", "dollar", "bucks", "grand", "percent", "cents", "revenue", "profit", "salary", "rent"}
STAKES = {
    "stop", "never", "wrong", "mistake", "mistakes", "lost", "lose", "losing", "cost",
    "costs", "broke", "broken", "failed", "failure", "fail", "nobody", "no", "not",
    "don't", "dont", "doesn't", "didn't", "can't", "won't", "quit", "quitting", "fired",
    "deleted", "delete", "killed", "kills", "kill", "replaced", "replaces", "cut", "beat",
    "free", "paid", "charged", "hired", "saved", "first", "banned", "illegal", "worst",
    "hate", "hated", "wasted", "waste", "scam", "lie", "lied", "lying", "truth", "secret",
    "hidden", "stole", "stolen", "before", "until", "instead", "but", "except", "unless",
    "problem", "risk", "danger", "warning", "regret", "wish", "should", "shouldn't",
    "still", "already", "only", "without", "versus", "vs", "actually",
}
WEAK_OPENERS = (
    "so", "ok", "okay", "hey", "hi", "hello", "guys", "yo", "alright", "welcome", "today",
    "basically", "honestly", "look", "listen", "um", "just", "let", "lets", "let's",
    "i wanted", "i want", "one of", "have you", "did you", "do you", "are you", "in this",
    "in today", "the thing", "a lot", "there is", "there are", "this is", "it is", "as a",
    "when it", "if you've", "you know",
)
IMPERATIVES = {
    "stop", "steal", "copy", "delete", "try", "watch", "read", "save", "use", "build",
    "make", "write", "send", "take", "start", "quit", "never", "always", "don't", "dont",
    "do", "put", "run", "check",
}
DEALBREAKERS = (
    (re.compile(r"(?i)^\s*(?:stop scrolling|don'?t scroll)"),
     'Opens with "stop scrolling". Asking for attention proves you have not earned it.'),
    (re.compile(r"(?i)\b(?:in (?:this|today'?s) (?:video|reel)|i'?m going to show you|i'?ll show you how)\b"),
     "Video preamble. Delete it and open on the payoff."),
    (re.compile(r"(?i)^\s*(?:hey |hi |what'?s up |welcome )"),
     "Greeting. Nobody came to the feed to be greeted."),
    (HASHTAG_RE, "Hashtag in the hook. Hashtags belong at the bottom of the caption, if anywhere."),
    (EMOJI_RE, "Emoji in the hook. At hook size there is room for words or an emoji, not both."),
)

# Adapted subset of the source's 26 formulas (template -> intent).
HOOK_FORMULAS: tuple[dict, ...] = (
    {"id": "nobody-tells-you", "template": "Nobody tells you {thing}", "intent": "insider correction"},
    {"id": "the-steal", "template": "Steal this {thing}", "intent": "free shortcut"},
    {"id": "i-lost-x", "template": "I lost {amount} because of {cause}", "intent": "costly mistake"},
    {"id": "contrarian", "template": "Everything you know about {topic} is wrong", "intent": "contrarian flip"},
    {"id": "the-stat", "template": "{number}% of {group} {outcome}", "intent": "statistic"},
    {"id": "the-reveal", "template": "This is why {thing} {happens}", "intent": "explanation"},
    {"id": "someone-else", "template": "A {role} made {amount} with {thing}", "intent": "borrowed proof"},
    {"id": "before-after", "template": "I went from {before} to {after} in {time}", "intent": "transformation"},
    {"id": "mistake", "template": "The {thing} mistake that costs you {cost}", "intent": "warning"},
    {"id": "question", "template": "Should I {action} to {outcome}?", "intent": "open question"},
    {"id": "superlative", "template": "The best {thing} for {audience}", "intent": "ranked pick"},
    {"id": "secret", "template": "The {thing} nobody shows you", "intent": "hidden knowledge"},
)

CAPTION_LIMIT = 2200
FEED_TRUNCATE = 125
HASHTAG_LIMIT = 5
FILLER_TAGS = {
    "#viral", "#fyp", "#explore", "#explorepage", "#foryou", "#foryoupage", "#trending",
    "#instagood", "#love", "#follow", "#like4like", "#reels", "#reelsinstagram",
    "#viralreels", "#instadaily",
}
CONCRETE_RE = re.compile(r"\$\s?\d|\b\d[\d,.]*\b|(?<!^)\b[A-Z][a-z]{2,}\b", re.MULTILINE)
ASKS = (
    (re.compile(r"(?i)\bcomment (?:the word |\")?[A-Z0-9]{2,}\b"), "comment a keyword"),
    (re.compile(r"(?i)\b(?:dm|message) me\b"), "DM me"),
    (re.compile(r"(?i)\bsave (?:this|it)\b"), "save this"),
    (re.compile(r"(?i)\bshare (?:this|it)\b"), "share this"),
    (re.compile(r"(?i)\bfollow (?:me|for)\b"), "follow"),
    (re.compile(r"(?i)\blink in (?:my )?bio\b"), "link in bio"),
    (re.compile(r"(?i)\b(?:swipe|tap) (?:through|left|right|for|to)\b"), "swipe or tap"),
    (re.compile(r"(?i)\btell me\b|\bwhat would you\b|\bwhich one\b"), "answer a question"),
)

INVISIBLE_CHARS = {
    "\u200b", "\u200c", "\u200d", "\u2060", "\ufeff", "\u00ad", "\u180e",
    "\u200e", "\u200f", "\u202a", "\u202b", "\u202c", "\u202d", "\u202e",
    "\u2061", "\u2062", "\u2063", "\u2064",
}
SLOP_LEXICON = {
    "in today's video": "",
    "stop scrolling": "",
    "follow for more": "",
    "tag someone who needs this": "",
    "the algorithm loves": "",
    "run don't walk": "",
    "it's not just": "it is",
    "delve into": "look at",
    "leverage": "use",
    "unlock": "open",
    "game-changer": "useful",
    "seamless": "smooth",
    "elevate": "improve",
    "embark on": "start",
    "testament to": "sign of",
    "at the end of the day": "",
    "needless to say": "",
}
VOICE_TELLS = (
    (re.compile(r"(?i)\bnot just\b.{0,40}\bbut\b"), "not-just-X-but-Y"),
    (re.compile(r"\b\w+, \w+, and \w+\b"), "rule-of-three triad"),
    (re.compile(r"(?m)^\s*[-*]\s*[\U0001F300-\U0001FAFF☀-➿]"), "emoji bullet list"),
    (re.compile(r"\b[A-Z]{4,}\b"), "shouted word"),
    (re.compile(r"(?:#\w+\s*){6,}"), "hashtag wall"),
    (re.compile(r"(?i)\bfollow (?:me|for)\b"), "reflex follow bait"),
)


def _words(text: str) -> list[str]:
    return WORD_RE.findall(re.sub(r"(?<=\d),(?=\d)", "", text or ""))


def _clamp(value: float) -> float:
    return max(0.0, min(100.0, value))


# ---------------------------------------------------------------------------
# Hook scoring (five-property panel)
# ---------------------------------------------------------------------------


def _check_length(text: str) -> tuple[float, str]:
    count = len(_words(text))
    seconds = count / 2.75
    chars = len(text.strip())
    if 5 <= count <= 12:
        score = 100.0
    elif count < 5:
        score = _clamp(100 - (5 - count) * 20)
    else:
        score = _clamp(100 - (count - 12) * 11)
    if chars > 60:
        score -= 12
    return _clamp(score), f"{count} words, {chars} chars, ~{seconds:.1f}s spoken (want 5-12 words)"


def _check_specificity(text: str) -> tuple[float, str]:
    numbers = [n.strip() for n in NUMBER_RE.findall(text) if n.strip()]
    propers = set(PROPER_RE.findall(text))
    low = [w.lower().strip("'’") for w in _words(text)]
    spoken = [w for w in low if w in SPOKEN_NUMBERS or w in MONEY_WORDS]
    hits = len(numbers) + len(propers) + len(spoken)
    score = 15.0 if hits == 0 else _clamp(45 + hits * 30)
    found = ", ".join(numbers[:2] + sorted(propers)[:2] + spoken[:2])
    return score, f"{hits} concrete marker(s)" + (
        f": {found}" if found else " - no number, no name, nothing checkable"
    )


def _check_stakes(text: str) -> tuple[float, str]:
    low = [w.lower().strip("'’") for w in _words(text)]
    markers = sorted({w for w in low if w in STAKES})
    if re.search(r"\$\s?\d", text):
        markers.append("a price")
    count = len(markers)
    score = {0: 20.0, 1: 70.0}.get(count, 100.0)
    detail = f"{count} tension marker(s)" + (
        f": {', '.join(markers[:4])}" if markers else " - nothing is at stake in this line"
    )
    return _clamp(score), detail


def _check_frontload(text: str) -> tuple[float, str]:
    tokens = _words(text)
    if not tokens:
        return 0.0, "empty"
    low = [t.lower().strip("'’") for t in tokens]
    opener = " ".join(low[:2])
    penalty = 0
    weak_hit = None
    for weak in WEAK_OPENERS:
        if opener.startswith(weak) or low[0] == weak:
            penalty, weak_hit = 30, weak
            break
    payload = None
    for index, token in enumerate(low):
        if (
            token in STAKES
            or token in SPOKEN_NUMBERS
            or token in MONEY_WORDS
            or NUMBER_RE.match(tokens[index])
            or (index and PROPER_TOKEN_RE.match(tokens[index]))
        ):
            payload = index
            break
    if payload is None:
        base, where = 30.0, "no payload word anywhere in the line"
    elif payload <= 3:
        base, where = 100.0, f"payload at word {payload + 1}"
    elif payload <= 6:
        base, where = 70.0, f"payload at word {payload + 1}, could move forward"
    else:
        base, where = 40.0, f"payload at word {payload + 1}, too late"
    return _clamp(base - penalty), where + (f'; weak opener "{weak_hit}"' if weak_hit else "")


def _check_address(text: str) -> tuple[float, str]:
    low = text.lower()
    tokens = [t.lower().strip("'’") for t in _words(text)]
    if re.search(r"\b(you|your|you're|youre|yourself)\b", low):
        return 100.0, "speaks to the viewer"
    if tokens and tokens[0] in IMPERATIVES:
        return 90.0, f'imperative opener ("{tokens[0]}")'
    if re.search(r"\b(i|my|me|we|our)\b", low):
        return 70.0, "first person, no viewer named"
    return 35.0, "third person, nobody in the room"


HOOK_CHECKS = ("LENGTH", "SPECIFICITY", "STAKES", "FRONTLOAD", "ADDRESS")


def score_hook(text: str) -> dict:
    """Score one hook 0-100 with the five-property panel (advisory only)."""
    checks = {
        "LENGTH": _check_length(text),
        "SPECIFICITY": _check_specificity(text),
        "STAKES": _check_stakes(text),
        "FRONTLOAD": _check_frontload(text),
        "ADDRESS": _check_address(text),
    }
    flags = [message for pattern, message in DEALBREAKERS if pattern.search(text)]
    scores = [checks[name][0] for name in HOOK_CHECKS]
    overall = _clamp(statistics.mean(scores) * 0.6 + min(scores) * 0.4 - len(flags) * 15)
    if overall >= 70 and min(scores) >= 55 and not flags:
        verdict = "STRONG"
    elif overall >= 50:
        verdict = "OK"
    else:
        verdict = "WEAK"
    weakest = min(HOOK_CHECKS, key=lambda name: checks[name][0])
    return {
        "hook": text.strip(),
        "checks": {name: {"score": round(value, 1), "detail": detail} for name, (value, detail) in checks.items()},
        "weakest": weakest,
        "flags": flags,
        "score": round(overall, 1),
        "verdict": verdict,
        # Explicit limitation, never omit it when showing a score.
        "caveat": "Advisory only: this catches weak hooks; it does not predict views.",
    }


def rank_hooks(hooks: list[str]) -> list[dict]:
    return sorted((score_hook(hook) for hook in hooks if hook.strip()), key=lambda item: -item["score"])


def hook_candidates(topic: str, *, limit: int = 3) -> list[str]:
    """Fill the local formula templates with a topic and rank them."""
    topic = topic.strip().rstrip(".")
    if not topic:
        return []
    filled = []
    for formula in HOOK_FORMULAS:
        template = formula["template"]
        if "{thing}" in template:
            text = template.replace("{thing}", topic)
        elif "{topic}" in template:
            text = template.replace("{topic}", topic)
        else:
            continue
        if "{" in text or "}" in text:
            continue  # never surface an unfilled template placeholder
        filled.append(text)
        if len(filled) >= max(1, limit * 3):
            break
    return [item["hook"] for item in rank_hooks(filled)[:limit]]


def hook_variants_from_caption(caption: str, *, limit: int = 4) -> list[str]:
    """Truthful hook candidates taken from the caption's own clauses.

    Nothing is invented: each variant is an exact substring of the approved
    caption text, trimmed to a hook-sized length. Sentences are split on
    terminal punctuation/newlines, then on comma/semicolon clause boundaries;
    both single clauses and adjacent merged clauses are offered.
    """
    text = caption or ""
    variants: list[str] = []

    def add(candidate: str) -> None:
        cleaned = candidate.strip(" .,;!?-—–")
        if not cleaned or cleaned in variants:
            return
        if 3 <= len(cleaned.split()) <= 14:
            variants.append(cleaned)

    sentences = [
        part.strip()
        for part in re.split(r"(?<=[.!?])\s+|\.\.\.\s*|\n+", text)
        if part.strip()
    ]
    for sentence in sentences:
        bounds = [0]
        for match in re.finditer(r"[,;]", sentence):
            bounds.append(match.end())
        bounds.append(len(sentence))
        for index in range(len(bounds) - 1):
            add(sentence[bounds[index] : bounds[index + 1]])
            if len(variants) >= limit:
                return variants[:limit]
        for first in range(len(bounds) - 1):
            for last in range(first + 2, len(bounds)):
                add(sentence[bounds[first] : bounds[last]])
                if len(variants) >= limit:
                    return variants[:limit]
        add(sentence)
        if len(variants) >= limit:
            return variants[:limit]
    return variants[:limit]


# ---------------------------------------------------------------------------
# Caption checks
# ---------------------------------------------------------------------------


def caption_checks(
    text: str,
    *,
    keywords: Sequence[str] = (),
    truncate: int = FEED_TRUNCATE,
    hashtag_limit: int = HASHTAG_LIMIT,
) -> dict:
    """Lint a caption and show what the feed shows before "... more"."""
    stripped = (text or "").strip()
    chars = len(stripped)
    first_line = stripped.splitlines()[0].strip() if stripped else ""
    tags = HASHTAG_RE.findall(stripped)
    window = stripped if chars <= truncate else stripped[:truncate]
    asks = [name for pattern, name in ASKS if pattern.search(stripped)]
    filler = [tag for tag in tags if tag.lower() in FILLER_TAGS]
    checks: list[dict] = []

    def add(name: str, status: str, detail: str) -> None:
        checks.append({"check": name, "status": status, "detail": detail})

    add("LENGTH", "FAIL" if chars > CAPTION_LIMIT else "PASS", f"{chars} / {CAPTION_LIMIT} characters")
    if not first_line:
        add("FIRST LINE", "FAIL", "the caption opens on a blank line")
    elif first_line.startswith(("#", "@")):
        add("FIRST LINE", "FAIL", "opens on a hashtag or mention instead of a sentence")
    elif len(first_line) > truncate:
        add("FIRST LINE", "WARN", f"{len(first_line)} chars, cut at {truncate} mid-thought")
    else:
        add("FIRST LINE", "PASS", f"{len(first_line)} chars, lands whole")
    add(
        "HOOK IS CONCRETE",
        "PASS" if CONCRETE_RE.search(window) else "WARN",
        f"{len(CONCRETE_RE.findall(window))} number(s)/name(s) in the visible window",
    )
    if len(tags) > hashtag_limit:
        add("HASHTAGS", "FAIL", f"{len(tags)} tags, over the local cap of {hashtag_limit}")
    elif filler:
        add("HASHTAGS", "WARN", f"{len(tags)} tags, {len(filler)} generic ({', '.join(filler[:3])})")
    else:
        add("HASHTAGS", "PASS", f"{len(tags)} tag(s)")
    if len(asks) == 1:
        add("ONE ASK", "PASS", f"one call to action: {asks[0]}")
    elif not asks:
        add("ONE ASK", "WARN", "no call to action")
    else:
        add("ONE ASK", "WARN", f"{len(asks)} asks ({', '.join(asks)})")
    emoji = len(EMOJI_RE.findall(stripped))
    density = emoji * 100 / max(chars, 1)
    add("EMOJI", "WARN" if density > 4 else "PASS", f"{emoji} emoji, {density:.1f} per 100 chars")
    cleaned_keywords = [k.strip() for k in keywords if k.strip()]
    if cleaned_keywords:
        low = stripped.lower()
        found = [k for k in cleaned_keywords if k.lower() in low]
        missing = [k for k in cleaned_keywords if k.lower() not in low]
        add(
            "SEARCH TERMS",
            "PASS" if not missing else ("WARN" if found else "FAIL"),
            f"{len(found)}/{len(cleaned_keywords)} present" + (f". Missing: {', '.join(missing)}" if missing else ""),
        )

    fails = sum(1 for check in checks if check["status"] == "FAIL")
    warns = sum(1 for check in checks if check["status"] == "WARN")
    return {
        "characters": chars,
        "visible": window,
        "truncated": chars > truncate,
        "hashtags": tags,
        "asks": asks,
        "checks": checks,
        "verdict": "FIX" if fails else ("REVIEW" if warns else "READY"),
    }


# ---------------------------------------------------------------------------
# Beat timing for spoken scripts
# ---------------------------------------------------------------------------


def beat_sheet(script: str, *, target_seconds: float = 30.0, wpm: float = 165.0) -> dict:
    """Time a spoken script and flag beats that commonly hurt retention."""
    lines = [line.strip() for line in (script or "").splitlines() if line.strip()]
    if wpm <= 0:
        raise ValueError("wpm must be positive")
    beats = []
    elapsed = 0.0
    for index, line in enumerate(lines):
        words = len(_words(line))
        duration = words / wpm * 60.0
        beats.append(
            {
                "index": index,
                "text": line,
                "start": round(elapsed, 2),
                "end": round(elapsed + duration, 2),
                "duration": round(duration, 2),
                "words": words,
                "concrete": bool(CONCRETE_RE.search(line)),
            }
        )
        elapsed += duration
    flags: list[str] = []
    if beats and beats[0]["duration"] > 3.0:
        flags.append(f'Hook runs {beats[0]["duration"]:.1f}s, past the 3s mark.')
    for beat in beats[1:]:
        if beat["duration"] > 4.0:
            flags.append(f'Beat {beat["index"] + 1} runs {beat["duration"]:.1f}s on one line.')
    for beat in beats:
        if not beat["concrete"]:
            flags.append(f'Line {beat["index"] + 1} has nothing concrete in it.')
    if len(beats) > 1:
        first = set(w.lower() for w in _words(beats[0]["text"]))
        last = set(w.lower() for w in _words(beats[-1]["text"]))
        if not (first & last):
            flags.append("No loop: the last line shares nothing with the hook.")
    return {
        "beats": beats,
        "words": sum(beat["words"] for beat in beats),
        "estimated_seconds": round(elapsed, 2),
        "target_seconds": target_seconds,
        "delta_seconds": round(target_seconds - elapsed, 2),
        "flags": flags,
        "caveat": f"Estimate at {wpm:g} wpm; actual delivery varies.",
    }


# ---------------------------------------------------------------------------
# Humanization and AI-tell detection
# ---------------------------------------------------------------------------


def humanize_text(text: str) -> dict:
    """Clean invisible characters, typography and stock phrases. Local only."""
    changes: list[str] = []
    cleaned = text or ""
    invisible = [char for char in cleaned if char in INVISIBLE_CHARS]
    if invisible:
        cleaned = "".join(char for char in cleaned if char not in INVISIBLE_CHARS)
        changes.append(f"removed {len(invisible)} invisible character(s)")
    if "\u2014" in cleaned or "\u2013" in cleaned:
        cleaned = cleaned.replace("\u2014", ",").replace("\u2013", "-")
        changes.append("normalized em/en dashes")
    if re.search(r"[\u2018\u2019\u201c\u201d]", cleaned):
        cleaned = (
            cleaned.replace("\u2018", "'").replace("\u2019", "'")
            .replace("\u201c", '"').replace("\u201d", '"')
        )
        changes.append("normalized curly quotes")
    if "\u2026" in cleaned:
        cleaned = cleaned.replace("\u2026", "...")
        changes.append("replaced ellipsis character")
    for phrase, replacement in SLOP_LEXICON.items():
        pattern = re.compile(re.escape(phrase), re.IGNORECASE)
        if pattern.search(cleaned):
            cleaned = pattern.sub(replacement, cleaned)
            changes.append(f'slop: "{phrase}"')
    cleaned = re.sub(r"[ \t]+", " ", cleaned)
    cleaned = re.sub(r"\s+([.,!?])", r"\1", cleaned)
    cleaned = re.sub(r",\s*,", ",", cleaned).strip()
    return {"text": cleaned, "changes": changes}


def _sentences(text: str) -> list[str]:
    return [part.strip() for part in re.split(r"(?<=[.!?])\s+", text or "") if part.strip()]


def detect_ai_tells(text: str) -> dict:
    """Five local heuristics: burstiness, specificity, slop, fingerprint, voice."""
    text = text or ""
    words = _words(text)
    word_count = max(len(words), 1)
    sentences = _sentences(text)
    lengths = [len(_words(sentence)) for sentence in sentences] or [0]
    burstiness = _clamp(statistics.pstdev(lengths) / max(statistics.mean(lengths), 1) * 100)
    concrete = len(CONCRETE_RE.findall(text))
    specificity = _clamp(concrete / word_count * 100 * 3)
    slop_hits = sum(
        len(re.findall(re.escape(phrase), text, re.IGNORECASE)) for phrase in SLOP_LEXICON
    )
    slop_score = _clamp(100 - slop_hits / word_count * 100 * 8)
    fingerprints = (
        text.count("\u2014") + text.count("\u2013") + len([ch for ch in text if ch in INVISIBLE_CHARS])
        + len(re.findall(r"[\u2018\u2019\u201c\u201d]", text))
    )
    fingerprint_score = _clamp(100 - fingerprints * 15)
    tells = [label for pattern, label in VOICE_TELLS if pattern.search(text)]
    voice_score = _clamp(100 - len(tells) * 12)
    scores = {
        "BURSTINESS": round(burstiness, 1),
        "SPECIFICITY": round(specificity, 1),
        "SLOP DENSITY": round(slop_score, 1),
        "FINGERPRINT": round(fingerprint_score, 1),
        "VOICE": round(voice_score, 1),
    }
    overall = round(statistics.mean(scores.values()) * 0.6 + min(scores.values()) * 0.4, 1)
    return {
        "scores": scores,
        "overall": overall,
        "verdict": "PASS" if overall >= 70 else ("REVIEW" if overall >= 50 else "FLAGGED"),
        "tells": tells,
        "caveat": "Local heuristics only; not a detector API and not an 'undetectable' claim.",
    }


UNSUPPORTED_CLAIM_WORDS = (
    "surprising", "funny", "impressive", "rare", "mistake", "lost", "nobody",
    "secret", "never", "shocking", "insane", "impossible", "failed", "wrong",
    "everything", "everyone", "steal", "best", "worst", "guaranteed", "hack",
    "trick", "truth", "always",
)


def _contains_word(text: str, word: str) -> bool:
    return re.search(rf"\b{re.escape(word)}\b", text) is not None


def hook_provenance(hook: str, *, caption: str, topic: str) -> dict:
    """Trace a hook's wording and whether local evidence backs its claims.

    A caption or title never proves a visual event; that stays unverified.
    """
    lowered = hook.lower()
    caption_lower = caption.lower()
    unsupported = [
        word
        for word in UNSUPPORTED_CLAIM_WORDS
        if _contains_word(lowered, word) and not _contains_word(caption_lower, word)
    ]
    hook_numbers = set(re.findall(r"\d[\d,.]*", hook))
    caption_numbers = set(re.findall(r"\d[\d,.]*", caption))
    invented = sorted(hook_numbers - caption_numbers)
    if invented:
        unsupported.append("numbers:" + ",".join(invented))
    if hook in hook_variants_from_caption(caption, limit=99):
        source, evidence = "caption", hook
        verification = "unsupported_claim" if unsupported else "caption_backed_visual_unverified"
        reason = "The caption supports the wording; it does not prove a visual event."
    elif hook in hook_candidates(topic, limit=99):
        source, evidence = "template", topic
        verification = "unsupported_claim" if unsupported else "topic_only"
        reason = "Filled from the campaign topic, which does not establish a specific event."
    else:
        source, evidence = "unknown", ""
        verification = "unverified"
        reason = "Wording could not be traced to a local source."
    if unsupported:
        verification = "unsupported_claim"
        reason = "The wording makes claims that the available local evidence does not support."
    return {
        "hook": hook,
        "source": source,
        "evidence": evidence,
        "verification": verification,
        "unsupported_claims": unsupported,
        "reason": reason,
    }


def rank_hook_proposals(topic: str, caption: str, *, limit: int = 3) -> list[dict]:
    """Rank grounded hooks; unsupported claims are excluded, never padded in.

    Caption clauses come first, then templates only if their claims are backed
    by the caption. A neutral topic line is the fallback when nothing is backed.
    """
    caption_limit = max(4, limit * 4)
    hooks = [*hook_variants_from_caption(caption, limit=caption_limit), *hook_candidates(topic, limit=3)]
    source_rank = {"caption": 0, "template": 1}
    proposals: list[dict] = []
    for hook in hooks:
        scored = score_hook(hook)
        provenance = hook_provenance(hook, caption=caption, topic=topic)
        proposals.append({**scored, "source": provenance["source"], "provenance": provenance})
    supported = [
        item for item in proposals if item["provenance"]["verification"] != "unsupported_claim"
    ]
    if not supported:
        neutral = topic.strip() or "Clip preview"
        scored = score_hook(neutral)
        supported = [
            {
                **scored,
                "source": "neutral_fallback",
                "provenance": {
                    "hook": neutral,
                    "source": "neutral_fallback",
                    "evidence": "",
                    "verification": "neutral",
                    "unsupported_claims": [],
                    "reason": "No supported hook was available; using a neutral topic line.",
                },
            }
        ]
    supported.sort(
        key=lambda item: (
            source_rank.get(item["source"], 2),
            -item["score"],
            len(item["hook"]),
        )
    )
    return supported[:limit]
