"""Human review sessions that never touch production approval or publishing state."""

from __future__ import annotations

import json
import uuid
from datetime import datetime
from pathlib import Path

SCHEMA_VERSION = 1
DECISIONS = ("KEEP", "REJECT", "NEEDS_REVISION")
NOTES_LIMIT = 2000


class ReviewSessionError(ValueError):
    """Raised when a review session is malformed or inconsistent with the campaign."""


def validate_review_session(
    payload: dict, *, campaign_id: str, current_clips: dict[str, dict]
) -> list[str]:
    """Return validation errors; empty means the session may be stored."""
    errors: list[str] = []
    if not isinstance(payload, dict):
        return ["review session must be a JSON object"]
    version = payload.get("schema_version")
    if isinstance(version, bool) or not isinstance(version, int) or version != SCHEMA_VERSION:
        errors.append(f"schema_version must be the integer {SCHEMA_VERSION}")
    if payload.get("campaign_id") != campaign_id:
        errors.append(f"campaign id mismatch: expected {campaign_id!r}")
    reviewer = payload.get("reviewer")
    if not isinstance(reviewer, str) or not reviewer.strip():
        errors.append("reviewer must be a non-empty string")
    clips = payload.get("clips")
    if not isinstance(clips, list) or not clips:
        errors.append("clips must be a non-empty list")
        return errors
    seen: set[str] = set()
    for index, item in enumerate(clips):
        if not isinstance(item, dict):
            errors.append(f"clip {index}: must be an object")
            continue
        clip_id = item.get("clip_id")
        if not isinstance(clip_id, str) or clip_id not in current_clips:
            errors.append(f"clip {index}: unknown clip_id {clip_id!r}")
            continue
        if clip_id in seen:
            errors.append(f"clip {clip_id}: duplicate entry")
            continue
        seen.add(clip_id)
        digest = item.get("clip_sha256")
        if not isinstance(digest, str) or digest.lower() != str(current_clips[clip_id].get("sha256", "")).lower():
            errors.append(f"clip {clip_id}: media hash does not match the current clip (stale review)")
        decision = item.get("decision")
        if decision is not None and decision not in DECISIONS:
            errors.append(f"clip {clip_id}: decision must be one of {DECISIONS} or null")
        notes = item.get("notes", "")
        if not isinstance(notes, str) or len(notes) > NOTES_LIMIT:
            errors.append(f"clip {clip_id}: notes must be a string up to {NOTES_LIMIT} characters")
    return errors


def review_sessions_dir(out_dir: str | Path) -> Path:
    return Path(out_dir) / "review-sessions"


def save_review_session(out_dir: str | Path, payload: dict, *, reviewer: str | None = None) -> Path:
    """Store a validated session under a unique name; never overwrites."""
    folder = review_sessions_dir(out_dir)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{datetime.now():%Y%m%dT%H%M%S}-{uuid.uuid4().hex[:6]}.json"
    if path.exists():
        raise FileExistsError(f"refusing to overwrite {path}")
    record = {
        **payload,
        "reviewer": reviewer or payload.get("reviewer"),
        "recorded_at": datetime.now().isoformat(timespec="seconds"),
        "authority": "REVIEW ONLY - does not approve, reject, export or publish",
    }
    path.write_text(json.dumps(record, indent=2, ensure_ascii=False), encoding="utf-8")
    return path


def load_review_sessions(out_dir: str | Path) -> list[dict]:
    sessions: list[dict] = []
    for path in sorted(review_sessions_dir(out_dir).glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            sessions.append({"_file": path.name, "_load_error": str(exc)})
            continue
        if isinstance(data, dict):
            data["_file"] = path.name
            sessions.append(data)
        else:
            sessions.append({"_file": path.name, "_load_error": "not a JSON object"})
    return sessions
