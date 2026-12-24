"""Validated import of the extended editorial human-rating artifact.

This is deliberately separate from the older selection rating sheet and from
campaign approval/publishing state. Imported records are human ratings only.
"""

from __future__ import annotations

import json
import math
import uuid
from datetime import datetime
from pathlib import Path

from .editorial_package import (
    EDITORIAL_FIELDS,
    EDITORIAL_SCHEMA_VERSION,
    EDITORIAL_VERDICTS,
)

COLLECTION_SCHEMA_VERSION = "editorial-rating-collection/v1"
OBSERVATION_LIMIT = 1000
REVISION_LIMIT = 2000
DURATION_TOLERANCE = 0.15


class EditorialRatingError(ValueError):
    """Raised when an extended editorial rating artifact is invalid."""


def _is_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _valid_iso(value: object) -> bool:
    if not isinstance(value, str) or not value.strip():
        return False
    try:
        datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return False
    return True


def validate_editorial_ratings(
    payload: dict,
    *,
    campaign_id: str,
    current_clips: dict[str, dict],
) -> list[str]:
    """Return actionable validation errors; empty means the artifact is valid."""
    errors: list[str] = []
    if not isinstance(payload, dict):
        return ["editorial rating artifact must be a JSON object"]
    if payload.get("schema_version") != COLLECTION_SCHEMA_VERSION:
        errors.append(f"schema_version must be {COLLECTION_SCHEMA_VERSION!r}")
    if payload.get("campaign_id") != campaign_id:
        errors.append(f"campaign id mismatch: expected {campaign_id!r}")
    clips = payload.get("clips")
    if not isinstance(clips, list) or not clips:
        errors.append("clips must be a non-empty list")
        return errors
    seen: set[str] = set()
    for index, item in enumerate(clips):
        if not isinstance(item, dict):
            errors.append(f"clip {index}: must be an object")
            continue
        prefix = f"clip {index}"
        clip_id = item.get("clip_id")
        if not isinstance(clip_id, str) or not clip_id.strip():
            errors.append(f"{prefix}: clip_id must be a non-empty string")
            continue
        prefix = f"clip {clip_id}"
        if clip_id in seen:
            errors.append(f"{prefix}: duplicate clip_id")
            continue
        seen.add(clip_id)
        if clip_id not in current_clips:
            errors.append(f"{prefix}: unknown clip_id {clip_id!r} (not in the current campaign)")
            continue
        if item.get("schema_version") != EDITORIAL_SCHEMA_VERSION:
            errors.append(f"{prefix}: schema_version must be {EDITORIAL_SCHEMA_VERSION!r}")
        reviewer = item.get("reviewer")
        if not isinstance(reviewer, str) or not reviewer.strip():
            errors.append(f"{prefix}: reviewer must be a non-empty string")
        if not _valid_iso(item.get("reviewed_at")):
            errors.append(f"{prefix}: reviewed_at must be an ISO date or datetime")
        digest = item.get("clip_sha256")
        current = current_clips.get(clip_id) or {}
        current_sha = str(current.get("sha256") or "").lower()
        if not isinstance(digest, str) or not digest.strip():
            errors.append(f"{prefix}: clip_sha256 is required")
        elif not current_sha:
            errors.append(f"{prefix}: current media is missing; stored rating artifact is stale")
        elif digest.strip().lower() != current_sha:
            errors.append(f"{prefix}: media hash does not match the current clip (stale rating artifact)")
        actual_duration = current.get("duration")
        if not _is_number(actual_duration) or not math.isfinite(float(actual_duration)) or float(actual_duration) <= 0:
            errors.append(f"{prefix}: current clip duration is unavailable; cannot validate clip_duration")
            duration = None
        else:
            duration = float(actual_duration)
        declared = item.get("clip_duration")
        if not _is_number(declared) or not math.isfinite(float(declared)) or float(declared) <= 0:
            errors.append(f"{prefix}: clip_duration must be a positive number")
        elif duration is not None and abs(float(declared) - duration) > DURATION_TOLERANCE:
            errors.append(
                f"{prefix}: clip_duration {float(declared):g}s does not match current clip duration {duration:g}s"
            )
        ratings = item.get("ratings")
        if not isinstance(ratings, dict):
            errors.append(f"{prefix}: ratings must be an object")
        else:
            missing = [name for name in EDITORIAL_FIELDS if name not in ratings]
            if missing:
                errors.append(f"{prefix}: missing required rating field(s): {', '.join(missing)}")
            unknown = sorted(set(ratings) - set(EDITORIAL_FIELDS))
            if unknown:
                errors.append(f"{prefix}: unknown rating field(s): {', '.join(unknown)}")
            for name in EDITORIAL_FIELDS:
                if name not in ratings:
                    continue
                value = ratings[name]
                if isinstance(value, bool) or not isinstance(value, int):
                    errors.append(f"{prefix}: {name} must be an integer 1-5 (booleans/strings/null rejected)")
                elif not 1 <= value <= 5:
                    errors.append(f"{prefix}: {name}={value} is outside 1-5")
        decision = item.get("overall_decision")
        if decision not in EDITORIAL_VERDICTS:
            errors.append(f"{prefix}: overall_decision must be one of {list(EDITORIAL_VERDICTS)}")
        observations = item.get("timestamped_observations")
        if not isinstance(observations, list):
            errors.append(f"{prefix}: timestamped_observations must be a list")
        else:
            for obs_index, obs in enumerate(observations):
                if not isinstance(obs, dict):
                    errors.append(f"{prefix}: observation {obs_index} must be an object")
                    continue
                stamp = obs.get("timestamp")
                text = obs.get("observation")
                # An untouched template placeholder is allowed; anything partial is not.
                if stamp is None and text == "":
                    continue
                if not _is_number(stamp) or not math.isfinite(float(stamp)):
                    errors.append(f"{prefix}: observation {obs_index} timestamp must be a number or null placeholder")
                elif duration is not None and not 0 <= float(stamp) <= duration:
                    errors.append(f"{prefix}: observation {obs_index} timestamp {stamp} outside 0-{duration:g}s")
                if not isinstance(text, str) or not text.strip():
                    errors.append(f"{prefix}: observation {obs_index} text is required")
                elif len(text) > OBSERVATION_LIMIT:
                    errors.append(f"{prefix}: observation {obs_index} exceeds {OBSERVATION_LIMIT} characters")
        instructions = item.get("revision_instructions", "")
        if not isinstance(instructions, str):
            errors.append(f"{prefix}: revision_instructions must be a string")
        elif len(instructions) > REVISION_LIMIT:
            errors.append(f"{prefix}: revision_instructions exceeds {REVISION_LIMIT} characters")
    return errors


def editorial_ratings_dir(out_dir: str | Path) -> Path:
    return Path(out_dir) / "editorial-ratings"


def save_editorial_ratings(out_dir: str | Path, payload: dict) -> Path:
    """Persist a validated extended human-rating artifact; never overwrites."""
    folder = editorial_ratings_dir(out_dir)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{datetime.now():%Y%m%dT%H%M%S}-{uuid.uuid4().hex[:6]}.json"
    record = {
        **payload,
        "recorded_at": datetime.now().isoformat(timespec="seconds"),
        "artifact_kind": "extended-editorial-human-ratings",
        "authority": "HUMAN RATINGS ONLY - does not approve, reject, export or publish",
    }
    try:
        with path.open("x", encoding="utf-8") as handle:
            handle.write(json.dumps(record, indent=2, ensure_ascii=False))
    except FileExistsError:
        raise FileExistsError(f"refusing to overwrite {path}") from None
    return path


def load_editorial_ratings(out_dir: str | Path) -> list[dict]:
    """Read stored extended rating collections; unreadable files are surfaced, not hidden."""
    records: list[dict] = []
    for path in sorted(editorial_ratings_dir(out_dir).glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            records.append({"_file": path.name, "_load_error": str(exc)})
            continue
        if isinstance(data, dict):
            data["_file"] = path.name
            records.append(data)
        else:
            records.append({"_file": path.name, "_load_error": "not a JSON object"})
    return records


def stored_editorial_rating_status(
    record: dict,
    *,
    campaign_id: str,
    current_clips: dict[str, dict],
) -> tuple[str, list[str]]:
    """Return (CURRENT|STALE|INVALID, errors) for a stored collection."""
    if "_load_error" in record:
        return "INVALID", [f"unreadable stored file: {record['_load_error']}"]
    errors = validate_editorial_ratings(record, campaign_id=campaign_id, current_clips=current_clips)
    if not errors:
        return "CURRENT", []
    if any("stale rating artifact" in error or "media hash does not match" in error for error in errors):
        return "STALE", errors
    return "INVALID", errors
