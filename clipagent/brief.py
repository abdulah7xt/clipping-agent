"""Campaign brief models and parsers (YAML/JSON files and plain text)."""

from __future__ import annotations

import json
import re
from datetime import date
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

ASPECT_SIZES: dict[str, tuple[int, int]] = {
    "9:16": (1080, 1920),
    "1:1": (1080, 1080),
    "4:5": (1080, 1350),
    "16:9": (1920, 1080),
}

CAMPAIGN_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,48}$")
HASHTAG_RE = re.compile(r"^#[A-Za-z0-9_]+$")
MENTION_RE = re.compile(r"^@[A-Za-z0-9._]+$")


class BriefError(ValueError):
    """Raised when a brief cannot be parsed into a valid CampaignBrief."""


def slugify(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return slug or "campaign"


class _Base(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)


class FootageAuthorization(_Base):
    confirmed: bool = False
    rights_holder: str = ""
    note: str = ""

    def is_authorized(self) -> bool:
        return bool(self.confirmed and self.rights_holder.strip())


class FootageUsageRules(_Base):
    """Optional, machine-checkable rules for how authorized footage may be used."""

    intended_use: str = "instagram-reels"
    allowed_channels: list[str] = Field(default_factory=list)
    prohibited_uses: list[str] = Field(default_factory=list)
    allowed_extensions: list[str] = Field(default_factory=list)
    min_width: int = Field(default=0, ge=0, le=8192)
    min_height: int = Field(default=0, ge=0, le=8192)
    min_source_seconds: float = Field(default=0.0, ge=0)
    max_source_seconds: float | None = Field(default=None, gt=0)
    rights_valid_until: str | None = None
    attribution: str = ""

    @field_validator("intended_use")
    @classmethod
    def _clean_intended_use(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("footage.usage_rules.intended_use must not be empty")
        return cleaned

    @field_validator("allowed_channels", "prohibited_uses")
    @classmethod
    def _clean_rule_list(cls, values: list[str]) -> list[str]:
        cleaned: list[str] = []
        seen: set[str] = set()
        for raw in values:
            item = raw.strip()
            if not item:
                continue
            key = item.casefold()
            if key not in seen:
                seen.add(key)
                cleaned.append(item)
        return cleaned

    @field_validator("allowed_extensions")
    @classmethod
    def _clean_extensions(cls, values: list[str]) -> list[str]:
        cleaned: list[str] = []
        seen: set[str] = set()
        for raw in values:
            item = raw.strip().lower()
            if not item:
                continue
            if not item.startswith("."):
                item = "." + item
            if not re.fullmatch(r"\.[a-z0-9]{1,8}", item):
                raise ValueError(f"invalid footage extension {raw!r}: use values like .mp4 or .mov")
            if item not in seen:
                seen.add(item)
                cleaned.append(item)
        return cleaned

    @field_validator("rights_valid_until")
    @classmethod
    def _check_expiry(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        cleaned = value.strip()
        try:
            return date.fromisoformat(cleaned).isoformat()
        except ValueError as exc:
            raise ValueError("footage.usage_rules.rights_valid_until must be a YYYY-MM-DD date") from exc

    @field_validator("attribution")
    @classmethod
    def _clean_attribution(cls, value: str) -> str:
        return value.strip()

    @model_validator(mode="after")
    def _check_source_window(self) -> "FootageUsageRules":
        if self.max_source_seconds is not None and self.max_source_seconds < self.min_source_seconds:
            raise ValueError("footage.usage_rules.max_source_seconds must be >= min_source_seconds")
        return self


class FootageSpec(_Base):
    allowed_dirs: list[str] = Field(default_factory=list)
    assets: list[str] = Field(default_factory=list)
    authorization: FootageAuthorization = Field(default_factory=FootageAuthorization)
    usage_rules: FootageUsageRules = Field(default_factory=FootageUsageRules)


class LogoSpec(_Base):
    required: bool = False
    asset: str | None = None
    position: Literal["top-left", "top-right", "bottom-left", "bottom-right"] = "bottom-right"
    width_fraction: float = Field(default=0.18, ge=0.05, le=0.5)
    opacity: float = Field(default=0.9, ge=0.1, le=1.0)


class AudienceSpec(_Base):
    geographies: list[str] = Field(default_factory=list)
    demographics: list[str] = Field(default_factory=list)
    languages: list[str] = Field(default_factory=list)


class DurationSpec(_Base):
    min_seconds: float = Field(default=8.0, alias="min", gt=0)
    max_seconds: float = Field(default=30.0, alias="max", gt=0)

    @model_validator(mode="after")
    def _check_order(self) -> "DurationSpec":
        if self.max_seconds < self.min_seconds:
            raise ValueError("duration.max must be greater than or equal to duration.min")
        return self


class SelectionSpec(_Base):
    clip_count: int = Field(default=3, ge=1, le=20)
    scene_threshold: float = Field(default=0.3, ge=0.05, le=0.95)
    min_gap_seconds: float = Field(default=0.0, ge=0.0)
    variations: int = Field(default=1, ge=1, le=5)


class AudioSpec(_Base):
    """Optional separate music track mixed under the footage's own audio."""

    music: str | None = None
    # Optional: pick a deterministic track from a documented, licensed library.
    auto_music: bool = False
    music_library: str | None = None
    music_volume: float = Field(default=0.25, ge=0.0, le=2.0)
    # None = auto: normalize audio-bearing clips. Explicit true/false always wins.
    normalize: bool | None = None
    loop_music: bool = True
    fade_out: float = Field(default=1.0, ge=0.0, le=10.0)

    @field_validator("music")
    @classmethod
    def _clean_music(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None


class ExportSpec(_Base):
    width: int | None = Field(default=None, gt=0, le=4096)
    height: int | None = Field(default=None, gt=0, le=4096)
    fps: int = Field(default=30, ge=1, le=120)
    crf: int = Field(default=23, ge=0, le=51)
    preset: str = Field(default="veryfast")
    audio_bitrate: str = Field(default="128k")
    # "crop" keeps the previous behavior; "blur_pad" fits the whole frame and
    # fills the sides with a blurred, zoomed copy instead of cutting it off.
    reframe: Literal["crop", "blur_pad", "motion"] = "crop"

    @field_validator("preset")
    @classmethod
    def _check_preset(cls, value: str) -> str:
        if not re.fullmatch(r"[a-z]+", value):
            raise ValueError("export.preset must be a lowercase ffmpeg preset name")
        return value


class CaptionSpec(_Base):
    max_length: int = Field(default=2200, ge=50, le=2200)
    tone: str = "clear, upbeat and concise"
    templates: list[str] = Field(default_factory=list)


class CampaignBrief(_Base):
    campaign_id: str
    title: str
    description: str = ""
    mandatory_phrases: list[str] = Field(default_factory=list)
    banned_phrases: list[str] = Field(default_factory=list)
    onscreen_phrases: list[str] = Field(default_factory=list)
    hashtags: list[str] = Field(default_factory=list)
    mentions: list[str] = Field(default_factory=list)
    logo: LogoSpec = Field(default_factory=LogoSpec)
    footage: FootageSpec = Field(default_factory=FootageSpec)
    audience: AudienceSpec = Field(default_factory=AudienceSpec)
    aspect_ratio: Literal["9:16", "1:1", "4:5", "16:9"] = "9:16"
    duration: DurationSpec = Field(default_factory=DurationSpec)
    selection: SelectionSpec = Field(default_factory=SelectionSpec)
    subtitles_enabled: bool = True
    transcribe_audio: bool = False
    # Bottom margin for burned-in subtitles as a fraction of height (platform safe area).
    subtitle_margin_v: float = Field(0.12, ge=0.05, le=0.35)
    export: ExportSpec = Field(default_factory=ExportSpec)
    caption: CaptionSpec = Field(default_factory=CaptionSpec)
    audio: AudioSpec = Field(default_factory=AudioSpec)

    @field_validator("campaign_id")
    @classmethod
    def _check_id(cls, value: str) -> str:
        normalized = slugify(value.strip())
        if not CAMPAIGN_ID_RE.match(normalized):
            raise ValueError("campaign_id must be 2-49 chars of lowercase letters, digits, '-' or '_'")
        return normalized

    @field_validator("title")
    @classmethod
    def _check_title(cls, value: str) -> str:
        title = value.strip()
        if not title:
            raise ValueError("title must not be empty")
        return title

    @field_validator("mandatory_phrases", "banned_phrases", "onscreen_phrases")
    @classmethod
    def _clean_phrases(cls, values: list[str]) -> list[str]:
        cleaned: list[str] = []
        seen: set[str] = set()
        for raw in values:
            phrase = raw.strip()
            if not phrase:
                raise ValueError("phrases must not be empty")
            key = phrase.casefold()
            if key not in seen:
                seen.add(key)
                cleaned.append(phrase)
        return cleaned

    @field_validator("hashtags")
    @classmethod
    def _clean_hashtags(cls, values: list[str]) -> list[str]:
        cleaned: list[str] = []
        seen: set[str] = set()
        for raw in values:
            tag = raw.strip()
            if not tag:
                continue
            if not tag.startswith("#"):
                tag = "#" + tag
            if not HASHTAG_RE.match(tag):
                raise ValueError(f"invalid hashtag {raw!r}: use letters, digits and underscores only")
            key = tag.casefold()
            if key not in seen:
                seen.add(key)
                cleaned.append(tag)
        return cleaned

    @field_validator("mentions")
    @classmethod
    def _clean_mentions(cls, values: list[str]) -> list[str]:
        cleaned: list[str] = []
        seen: set[str] = set()
        for raw in values:
            handle = raw.strip()
            if not handle:
                continue
            if not handle.startswith("@"):
                handle = "@" + handle
            if not MENTION_RE.match(handle):
                raise ValueError(f"invalid mention {raw!r}")
            key = handle.casefold()
            if key not in seen:
                seen.add(key)
                cleaned.append(handle)
        return cleaned

    def resolved_dimensions(self) -> tuple[int, int]:
        base_w, base_h = ASPECT_SIZES[self.aspect_ratio]
        return (self.export.width or base_w, self.export.height or base_h)

    def resolve_asset(self, raw: str | Path | None, campaign_dir: str | Path) -> Path | None:
        """Resolve a brief asset path (logo, music) relative to the campaign folder."""
        if raw is None or not str(raw).strip():
            return None
        path = Path(str(raw))
        return (path if path.is_absolute() else Path(campaign_dir) / path).resolve()

    def public_summary(self) -> dict:
        width, height = self.resolved_dimensions()
        return {
            "campaign_id": self.campaign_id,
            "title": self.title,
            "mandatory_phrases": self.mandatory_phrases,
            "banned_phrases": self.banned_phrases,
            "onscreen_phrases": self.onscreen_phrases,
            "hashtags": self.hashtags,
            "mentions": self.mentions,
            "logo_required": self.logo.required,
            "footage_authorized": self.footage.authorization.is_authorized(),
            "footage_usage_rules": self.footage.usage_rules.model_dump(),
            "audience": self.audience.model_dump(),
            "aspect_ratio": self.aspect_ratio,
            "resolution": f"{width}x{height}",
            "duration_seconds": {"min": self.duration.min_seconds, "max": self.duration.max_seconds},
            "clip_count": self.selection.clip_count,
            "variations": self.selection.variations,
            "subtitles_enabled": self.subtitles_enabled,
            "transcribe_audio": self.transcribe_audio,
            "audio": {
                "music_configured": bool(self.audio.music),
                "music_volume": self.audio.music_volume,
                "normalize": self.audio.normalize,
            },
        }


def _format_validation_error(exc: ValidationError) -> str:
    parts = []
    for err in exc.errors():
        loc = ".".join(str(p) for p in err.get("loc", ())) or "(root)"
        parts.append(f"{loc}: {err.get('msg', 'invalid')}")
    return "; ".join(parts)


def parse_brief_data(data: Any) -> CampaignBrief:
    if not isinstance(data, dict):
        raise BriefError("brief root must be a mapping/object")
    try:
        return CampaignBrief.model_validate(data)
    except ValidationError as exc:
        raise BriefError(f"invalid campaign brief: {_format_validation_error(exc)}") from exc


def load_brief(path: str | Path) -> CampaignBrief:
    brief_path = Path(path)
    if not brief_path.is_file():
        raise BriefError(f"brief file not found: {brief_path}")
    text = brief_path.read_text(encoding="utf-8-sig")
    try:
        if brief_path.suffix.lower() == ".json":
            data = json.loads(text)
        else:
            data = yaml.safe_load(text)
    except (yaml.YAMLError, json.JSONDecodeError) as exc:
        raise BriefError(f"could not parse {brief_path.name}: {exc}") from exc
    if data is None:
        raise BriefError(f"brief file is empty: {brief_path}")
    return parse_brief_data(data)


_SPLIT_ITEMS = re.compile(r"[;,]")


def _split_list(value: str) -> list[str]:
    return [item.strip() for item in _SPLIT_ITEMS.split(value) if item.strip()]


def _extract_phrases(value: str) -> list[str]:
    quoted = re.findall(r"[\"“”']([^\"“”']+)[\"“”']", value)
    if quoted:
        return [q.strip() for q in quoted if q.strip()]
    return _split_list(value)


def _parse_duration(value: str) -> tuple[float | None, float | None]:
    numbers = re.findall(r"\d+(?:\.\d+)?", value)
    if len(numbers) >= 2:
        return float(numbers[0]), float(numbers[1])
    if len(numbers) == 1:
        return float(numbers[0]), None
    return None, None


def parse_brief_text(text: str) -> CampaignBrief:
    """Parse a plain-text campaign brief.

    Recognised directives (case-insensitive, one per line):
      Campaign ID / Title / Must include / Banned phrases / On-screen text /
      Aspect ratio / Duration / Clips / Subtitles / Logo / Allowed footage /
      Rights holder / Audience geography / Demographics / Languages / Tone.

    Hashtags (#tag) and mentions (@handle) are collected from anywhere in the text.
    """
    data: dict[str, Any] = {}
    footage: dict[str, Any] = {}
    authorization: dict[str, Any] = {}
    audience: dict[str, Any] = {}
    caption: dict[str, Any] = {}
    selection: dict[str, Any] = {}
    export: dict[str, Any] = {}
    duration: dict[str, Any] = {}
    logo: dict[str, Any] = {}
    usage_rules: dict[str, Any] = {}

    phrases: list[str] = []
    banned: list[str] = []
    onscreen: list[str] = []
    allowed_dirs: list[str] = []

    for raw_line in text.splitlines():
        line = raw_line.strip().lstrip("-*•").strip()
        if not line:
            continue
        lowered = line.lower()
        if ":" in line:
            key, value = line.split(":", 1)
            key = key.strip().lower()
            value = value.strip()
        else:
            key, value = "", line

        if key in {"campaign id", "campaign_id", "campaign"} and value:
            data["campaign_id"] = value
        elif key == "title" and value:
            data["title"] = value
        elif key in {"description", "summary"} and value:
            data["description"] = value
        elif key in {"must include", "mandatory phrase", "mandatory phrases", "required phrase", "required phrases"}:
            phrases.extend(_extract_phrases(value))
        elif key in {"banned phrases", "banned words", "never say", "avoid phrases", "must not include"}:
            banned.extend(_extract_phrases(value))
        elif key in {"on-screen text", "onscreen text", "on screen text", "must show on screen"}:
            onscreen.extend(_extract_phrases(value))
        elif key == "aspect ratio" and value:
            data["aspect_ratio"] = value.replace(" ", "")
        elif key == "duration" and value:
            low, high = _parse_duration(value)
            if low is not None:
                duration["min"] = low
            if high is not None:
                duration["max"] = high
        elif key in {"clips", "clip count"} and value:
            numbers = re.findall(r"\d+", value)
            if numbers:
                selection["clip_count"] = int(numbers[0])
        elif key == "subtitles" and value:
            data["subtitles_enabled"] = value.strip().lower() not in {"off", "false", "no", "disabled", "0"}
        elif key == "logo" and value:
            if any(word in value.lower() for word in ("required", "yes", "on", "must", "show")):
                logo["required"] = True
            elif any(word in value.lower() for word in ("none", "not required", "no", "optional")):
                logo["required"] = False
        elif key in {"allowed footage", "footage folder", "footage folders", "footage"} and value:
            allowed_dirs.extend(_split_list(value))
        elif key in {"rights holder", "footage owner", "rights"} and value:
            authorization["rights_holder"] = value
            authorization["confirmed"] = True
        elif key in {"audience geography", "audience geographies", "target geography", "geography"} and value:
            audience["geographies"] = _split_list(value)
        elif key in {"demographics", "target demographics", "audience demographics"} and value:
            audience["demographics"] = _split_list(value)
        elif key in {"languages", "language"} and value:
            audience["languages"] = _split_list(value)
        elif key == "tone" and value:
            caption["tone"] = value
        elif key in {"intended use", "footage use", "usage"} and value:
            usage_rules["intended_use"] = value
        elif key in {"allowed channels", "allowed channel"} and value:
            usage_rules["allowed_channels"] = _split_list(value)
        elif key in {"prohibited uses", "prohibited use"} and value:
            usage_rules["prohibited_uses"] = _split_list(value)
        elif key in {"allowed extensions", "allowed file types", "footage file types"} and value:
            usage_rules["allowed_extensions"] = _split_list(value)
        elif key in {"minimum footage resolution", "min footage resolution", "minimum source resolution"} and value:
            numbers = re.findall(r"\d+", value)
            if len(numbers) >= 2:
                usage_rules["min_width"] = int(numbers[0])
                usage_rules["min_height"] = int(numbers[1])
        elif key in {"minimum source duration", "min source duration"} and value:
            numbers = re.findall(r"\d+(?:\.\d+)?", value)
            if numbers:
                usage_rules["min_source_seconds"] = float(numbers[0])
        elif key in {"maximum source duration", "max source duration"} and value:
            numbers = re.findall(r"\d+(?:\.\d+)?", value)
            if numbers:
                usage_rules["max_source_seconds"] = float(numbers[0])
        elif key in {"rights valid until", "rights expiry", "license expiry", "licence expiry"} and value:
            usage_rules["rights_valid_until"] = value
        elif key in {"credit", "footage credit", "attribution"} and value:
            usage_rules["attribution"] = value

    if not data.get("title"):
        if data.get("campaign_id"):
            data["title"] = data["campaign_id"].replace("-", " ").replace("_", " ").title()
        else:
            raise BriefError("plain-text brief needs a 'Title:' line (or a 'Campaign ID:' line)")
    if not data.get("campaign_id"):
        data["campaign_id"] = slugify(data["title"])

    hashtags = list(dict.fromkeys(re.findall(r"(?<!\w)#[A-Za-z0-9_]+", text)))
    mentions = list(dict.fromkeys(re.findall(r"(?<![\w@])@[A-Za-z0-9._]{2,}", text)))

    data["mandatory_phrases"] = list(dict.fromkeys(phrases))
    if banned:
        data["banned_phrases"] = list(dict.fromkeys(banned))
    if onscreen:
        data["onscreen_phrases"] = list(dict.fromkeys(onscreen))
    data["hashtags"] = hashtags
    data["mentions"] = mentions

    lower_text = text.lower()
    if logo and logo.get("required") and "logo required" in lower_text:
        logo["required"] = True
    if "logo required" in lower_text or "must show the logo" in lower_text or "logo must be visible" in lower_text:
        logo["required"] = True
    if "footage is authorized" in lower_text or "authorized footage" in lower_text and not authorization:
        # Only a hint; a named rights holder is still required by the footage gate.
        authorization.setdefault("note", "brief states footage is authorized")

    if allowed_dirs:
        footage["allowed_dirs"] = allowed_dirs
    if usage_rules:
        footage["usage_rules"] = usage_rules
    if authorization:
        footage["authorization"] = authorization
    if footage:
        data["footage"] = footage
    if audience:
        data["audience"] = audience
    if caption:
        data["caption"] = caption
    if selection:
        data["selection"] = selection
    if duration:
        data["duration"] = duration
    if logo:
        data["logo"] = logo
    if export:
        data["export"] = export
    return parse_brief_data(data)
