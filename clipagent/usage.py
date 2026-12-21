"""Footage usage-rule evaluation shared by ingest, pipeline and validation.

The brief can restrict how authorized footage may be used (channel, intended
use, file type, minimum resolution, rights expiry, required credit).  The same
evaluator is used at ingest time (before any clip is rendered) and again during
validation, so a brief that changes after ingestion cannot silently bypass a
usage rule.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any

from .brief import CampaignBrief
from .media import MediaInfo

STATUS_PASS = "pass"
STATUS_FAIL = "fail"
STATUS_NOT_CHECKED = "not_checked"


def _normalize(value: str) -> str:
    return " ".join(str(value).replace("-", " ").replace("_", " ").casefold().split())


def _check(rule: str, scope: str, status: str, message: str) -> dict[str, Any]:
    return {
        "rule": rule,
        "scope": scope,
        "status": status,
        "ok": status != STATUS_FAIL,
        "message": message,
    }


def _media_value(media: MediaInfo | dict[str, Any], key: str, default: float = 0.0) -> float:
    if isinstance(media, MediaInfo):
        return float(getattr(media, key, default) or default)
    try:
        return float(media.get(key) or default)
    except (TypeError, ValueError):
        return default


def evaluate_usage_rules(
    brief: CampaignBrief,
    path: str | Path | None = None,
    media: MediaInfo | dict[str, Any] | None = None,
    *,
    today: date | None = None,
) -> dict[str, Any]:
    """Evaluate the brief's footage usage rules.

    ``path=None`` evaluates campaign-wide rules only.  When ``media`` is not
    supplied, rules that need a probe are reported as ``not_checked`` instead of
    silently passing.
    """
    rules = brief.footage.usage_rules
    checks: list[dict[str, Any]] = []

    # Campaign-wide rules -------------------------------------------------
    intended = rules.intended_use.strip()
    checks.append(
        _check(
            "intended_use",
            "campaign",
            STATUS_PASS,
            f"Campaign use is recorded as '{intended or 'unspecified'}'.",
        )
    )

    prohibited = []
    use_text = _normalize(intended)
    for term in rules.prohibited_uses:
        normalized = _normalize(term)
        if normalized and (normalized in use_text or use_text in normalized):
            prohibited.append(term)
    if prohibited:
        checks.append(
            _check(
                "prohibited_uses",
                "campaign",
                STATUS_FAIL,
                "The intended use matches prohibited footage use(s): "
                + ", ".join(prohibited)
                + ".",
            )
        )
    else:
        checks.append(
            _check(
                "prohibited_uses",
                "campaign",
                STATUS_PASS,
                "The intended use does not match any prohibited footage use.",
            )
        )

    if rules.allowed_channels:
        allowed = {_normalize(channel) for channel in rules.allowed_channels}
        channel_ok = "instagram" in allowed
        checks.append(
            _check(
                "allowed_channels",
                "campaign",
                STATUS_PASS if channel_ok else STATUS_FAIL,
                "Footage use is cleared for Instagram."
                if channel_ok
                else "Footage usage rules do not allow Instagram (allowed: "
                + ", ".join(rules.allowed_channels)
                + ").",
            )
        )
    else:
        checks.append(
            _check(
                "allowed_channels",
                "campaign",
                STATUS_PASS,
                "No channel restriction is configured.",
            )
        )

    if rules.rights_valid_until:
        try:
            expiry = date.fromisoformat(rules.rights_valid_until)
        except ValueError:
            checks.append(
                _check(
                    "rights_valid_until",
                    "campaign",
                    STATUS_FAIL,
                    f"Footage rights expiry date is invalid: {rules.rights_valid_until}.",
                )
            )
        else:
            reference = today or date.today()
            valid = reference <= expiry
            checks.append(
                _check(
                    "rights_valid_until",
                    "campaign",
                    STATUS_PASS if valid else STATUS_FAIL,
                    f"Footage rights are valid until {expiry.isoformat()}."
                    if valid
                    else f"Footage rights expired on {expiry.isoformat()}.",
                )
            )
    else:
        checks.append(
            _check(
                "rights_valid_until",
                "campaign",
                STATUS_PASS,
                "No footage rights expiry is configured.",
            )
        )

    if rules.attribution.strip():
        checks.append(
            _check(
                "attribution",
                "campaign",
                STATUS_PASS,
                f"Footage attribution is required in captions: {rules.attribution.strip()}.",
            )
        )

    if path is None:
        failures = [c["message"] for c in checks if c["status"] == STATUS_FAIL]
        return {
            "rules": rules.model_dump(),
            "checks": checks,
            "ok": not failures,
            "failures": failures,
            "not_checked": [],
        }

    # File-level rules ----------------------------------------------------
    asset_path = Path(path)
    suffix = asset_path.suffix.lower()
    if rules.allowed_extensions:
        extension_ok = suffix in rules.allowed_extensions
        checks.append(
            _check(
                "allowed_extensions",
                "asset",
                STATUS_PASS if extension_ok else STATUS_FAIL,
                f"File type {suffix or '(none)'} is allowed."
                if extension_ok
                else f"File type {suffix or '(none)'} is not allowed (allowed: "
                + ", ".join(rules.allowed_extensions)
                + ").",
            )
        )
    else:
        checks.append(
            _check("allowed_extensions", "asset", STATUS_PASS, "No file-type restriction is configured.")
        )

    # Probe-based rules ---------------------------------------------------
    if media is None:
        needs_media = bool(
            rules.min_width
            or rules.min_height
            or rules.min_source_seconds
            or rules.max_source_seconds
        )
        if needs_media:
            checks.append(
                _check(
                    "source_media",
                    "media",
                    STATUS_NOT_CHECKED,
                    "Source resolution/duration rules were not checked because no probe data was supplied.",
                )
            )
    else:
        width = int(_media_value(media, "width"))
        height = int(_media_value(media, "height"))
        duration = _media_value(media, "duration")
        if rules.min_width:
            checks.append(
                _check(
                    "min_width",
                    "media",
                    STATUS_PASS if width >= rules.min_width else STATUS_FAIL,
                    f"Source width {width}px meets the minimum {rules.min_width}px."
                    if width >= rules.min_width
                    else f"Source width {width}px is below the required {rules.min_width}px.",
                )
            )
        if rules.min_height:
            checks.append(
                _check(
                    "min_height",
                    "media",
                    STATUS_PASS if height >= rules.min_height else STATUS_FAIL,
                    f"Source height {height}px meets the minimum {rules.min_height}px."
                    if height >= rules.min_height
                    else f"Source height {height}px is below the required {rules.min_height}px.",
                )
            )
        if rules.min_source_seconds:
            checks.append(
                _check(
                    "min_source_seconds",
                    "media",
                    STATUS_PASS if duration >= rules.min_source_seconds else STATUS_FAIL,
                    f"Source duration {duration:g}s meets the minimum {rules.min_source_seconds:g}s."
                    if duration >= rules.min_source_seconds
                    else f"Source duration {duration:g}s is shorter than the required {rules.min_source_seconds:g}s.",
                )
            )
        if rules.max_source_seconds is not None:
            checks.append(
                _check(
                    "max_source_seconds",
                    "media",
                    STATUS_PASS if duration <= rules.max_source_seconds else STATUS_FAIL,
                    f"Source duration {duration:g}s is within the maximum {rules.max_source_seconds:g}s."
                    if duration <= rules.max_source_seconds
                    else f"Source duration {duration:g}s exceeds the maximum {rules.max_source_seconds:g}s.",
                )
            )

    failures = [c["message"] for c in checks if c["status"] == STATUS_FAIL]
    not_checked = [c["message"] for c in checks if c["status"] == STATUS_NOT_CHECKED]
    return {
        "rules": rules.model_dump(),
        "checks": checks,
        "ok": not failures,
        "failures": failures,
        "not_checked": not_checked,
    }


def usage_rules_configured(brief: CampaignBrief) -> bool:
    rules = brief.footage.usage_rules
    return bool(
        rules.prohibited_uses
        or rules.allowed_channels
        or rules.allowed_extensions
        or rules.min_width
        or rules.min_height
        or rules.min_source_seconds
        or rules.max_source_seconds
        or rules.rights_valid_until
        or rules.attribution.strip()
    )
