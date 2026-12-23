"""Import and validate THIRD-PARTY AI evaluation reports.

Reports are opinions, never ground truth. Importing can never change approval,
quality, publishing or campaign state - it only stores the report.
"""

from __future__ import annotations

import json
import math
import re
import uuid
from datetime import datetime
from pathlib import Path

VERDICTS = {"KEEP", "REVISE", "REJECT"}
CONFIDENCE = {"low", "medium", "high"}
SEVERITIES = {"info", "minor", "major"}
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


class ExternalEvaluationError(ValueError):
    """Raised when an external report is malformed or inconsistent."""


def _is_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def validate_external_evaluation(payload: dict, *, known_clips: dict[str, dict]) -> list[str]:
    """Return validation errors; an empty list means the report may be imported."""
    errors: list[str] = []
    if not isinstance(payload, dict):
        return ["report must be a JSON object"]
    for field in ("evaluator", "evaluated_at", "clip_id", "clip_sha256"):
        if not isinstance(payload.get(field), str) or not payload[field].strip():
            errors.append(f"{field} must be a non-empty string")
    for field in ("hook_assessment", "story_and_pacing", "audio_and_music", "framing"):
        if not isinstance(payload.get(field), str) or not payload[field].strip():
            errors.append(f"{field} must be a non-empty string")
    clip_id = payload.get("clip_id")
    if isinstance(clip_id, str):
        known = known_clips.get(clip_id)
        if known is None:
            errors.append(f"unknown clip id {clip_id!r}")
        else:
            digest = payload.get("clip_sha256")
            if isinstance(digest, str) and digest.lower() != str(known.get("sha256", "")).lower():
                errors.append(f"clip hash mismatch for {clip_id}: report does not match the current media")
            duration = float(known.get("duration") or 0.0)
            findings = payload.get("timestamped_findings")
            if not isinstance(findings, list):
                errors.append("timestamped_findings must be a list")
            else:
                for index, item in enumerate(findings):
                    if not isinstance(item, dict):
                        errors.append(f"finding {index}: must be an object")
                        continue
                    stamp = item.get("timestamp")
                    if not _is_number(stamp):
                        errors.append(f"finding {index}: timestamp must be a number")
                    elif not 0 <= float(stamp) <= duration:
                        errors.append(f"finding {index}: timestamp {stamp} outside 0-{duration:g}s")
                    if not isinstance(item.get("finding"), str) or not item["finding"].strip():
                        errors.append(f"finding {index}: finding text is required")
                    if item.get("severity") is not None and item.get("severity") not in SEVERITIES:
                        errors.append(f"finding {index}: invalid severity {item.get('severity')!r}")
    evaluated_at = payload.get("evaluated_at")
    if isinstance(evaluated_at, str) and evaluated_at:
        try:
            datetime.fromisoformat(evaluated_at.replace("Z", "+00:00"))
        except ValueError:
            errors.append("evaluated_at must be an ISO date or datetime")
    changes = payload.get("suggested_changes")
    if not isinstance(changes, list) or not changes or not all(
        isinstance(item, str) and item.strip() for item in changes
    ):
        errors.append("suggested_changes must be a non-empty list of strings")
    if payload.get("confidence") not in CONFIDENCE:
        errors.append(f"confidence must be one of {sorted(CONFIDENCE)}")
    if payload.get("overall_verdict") not in VERDICTS:
        errors.append(f"overall_verdict must be one of {sorted(VERDICTS)}")
    return errors


def evaluations_dir(out_dir: str | Path) -> Path:
    return Path(out_dir) / "external-evaluations"


def save_external_evaluation(out_dir: str | Path, payload: dict) -> Path:
    """Persist a validated report under a unique name; never overwrites."""
    folder = evaluations_dir(out_dir)
    folder.mkdir(parents=True, exist_ok=True)
    evaluator = re.sub(r"[^a-z0-9]+", "-", str(payload.get("evaluator", "evaluator")).lower()).strip("-") or "evaluator"
    stamp = datetime.now().strftime("%Y%m%dT%H%M%S")
    path = folder / f"{evaluator}-{stamp}-{uuid.uuid4().hex[:6]}.json"
    if path.exists():
        raise FileExistsError(f"refusing to overwrite {path}")
    record = {**payload, "imported_at": datetime.now().isoformat(timespec="seconds"), "third_party_opinion": True}
    path.write_text(json.dumps(record, indent=2, ensure_ascii=False), encoding="utf-8")
    return path


def _structure_errors(data: dict) -> list[str]:
    """Complete structural validation, independent of current media."""
    errors: list[str] = []
    for field in ("evaluator", "evaluated_at", "clip_id", "clip_sha256"):
        if not isinstance(data.get(field), str) or not data[field].strip():
            errors.append(field)
    digest = data.get("clip_sha256")
    if isinstance(digest, str) and digest and not SHA256_RE.match(digest.lower()):
        errors.append("clip_sha256 format must be 64 hex characters")
    evaluated_at = data.get("evaluated_at")
    if isinstance(evaluated_at, str) and evaluated_at:
        try:
            datetime.fromisoformat(evaluated_at.replace("Z", "+00:00"))
        except ValueError:
            errors.append("evaluated_at must be an ISO date or datetime")
    for field in ("hook_assessment", "story_and_pacing", "audio_and_music", "framing"):
        if not isinstance(data.get(field), str) or not data[field].strip():
            errors.append(field)
    findings = data.get("timestamped_findings")
    if not isinstance(findings, list):
        errors.append("timestamped_findings")
    else:
        for index, item in enumerate(findings):
            if not isinstance(item, dict):
                errors.append(f"finding {index}: must be an object")
                continue
            if not _is_number(item.get("timestamp")):
                errors.append(f"finding {index}: timestamp must be a number")
            if not isinstance(item.get("finding"), str) or not item["finding"].strip():
                errors.append(f"finding {index}: finding text is required")
            if item.get("severity") is not None and item.get("severity") not in SEVERITIES:
                errors.append(f"finding {index}: invalid severity {item.get('severity')!r}")
    changes = data.get("suggested_changes")
    if not isinstance(changes, list) or not changes or not all(
        isinstance(item, str) and item.strip() for item in changes
    ):
        errors.append("suggested_changes must be a non-empty list of strings")
    if data.get("confidence") not in CONFIDENCE:
        errors.append(f"confidence must be one of {sorted(CONFIDENCE)}")
    if data.get("overall_verdict") not in VERDICTS:
        errors.append(f"overall_verdict must be one of {sorted(VERDICTS)}")
    return errors


def load_external_evaluations(
    out_dir: str | Path, current_clips: dict[str, dict] | None = None
) -> dict[str, list[dict]]:
    """Read stored evaluations grouped by clip id, marking stale or invalid reports.

    ``current_clips`` is the mapping of clip id -> current media facts. It is
    compared as-is: an explicitly empty mapping makes every stored report
    UNMATCHED. A report is ``current`` only when its structure is valid AND its
    SHA-256 matches the current clip media. Historical files are always kept.
    """
    grouped: dict[str, list[dict]] = {}
    clips = current_clips if current_clips is not None else {}
    for path in sorted(evaluations_dir(out_dir).glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            # Never attach an unparseable file to an arbitrary clip.
            grouped.setdefault("_unparseable", []).append({"file": path.name, "error": str(exc)})
            continue
        if not isinstance(data, dict) or not isinstance(data.get("clip_id"), str):
            grouped.setdefault("_unparseable", []).append(
                {"file": path.name, "error": "not an evaluation object with a clip_id"}
            )
            continue
        data["_file"] = path.name
        errors = _structure_errors(data)
        known = clips.get(data["clip_id"])
        if errors:
            data["_status"] = "invalid"
            data["_status_reason"] = "malformed stored report: " + ", ".join(errors)
        elif known is None:
            data["_status"] = "unmatched"
            data["_status_reason"] = "no current clip with this id"
        elif str(data.get("clip_sha256", "")).lower() != str(known.get("sha256", "")).lower():
            data["_status"] = "stale"
            data["_status_reason"] = "the clip media changed after this report was imported"
        else:
            raw_duration = known.get("duration")
            duration = None
            if (
                isinstance(raw_duration, (int, float))
                and not isinstance(raw_duration, bool)
                and math.isfinite(float(raw_duration))
                and float(raw_duration) > 0
            ):
                duration = float(raw_duration)
            if duration is None:
                data["_status"] = "invalid"
                data["_status_reason"] = "current clip duration is unavailable; timestamps cannot be validated"
            else:
                out_of_range = [
                    item.get("timestamp")
                    for item in data.get("timestamped_findings") or []
                    if isinstance(item, dict)
                    and _is_number(item.get("timestamp"))
                    and not 0 <= float(item["timestamp"]) <= duration
                ]
                if out_of_range:
                    data["_status"] = "invalid"
                    data["_status_reason"] = f"timestamp(s) outside the current clip duration: {out_of_range}"
                else:
                    data["_status"] = "current"
                    data["_status_reason"] = ""
        grouped.setdefault(data["clip_id"], []).append(data)
    return grouped
