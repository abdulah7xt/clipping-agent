"""Approval workflow, state persistence, export packaging and publish gating.

Status flow per clip:
    draft -> validated -> approved -> exported -> published
                               \\-> publish_failed (approval kept, retry allowed)

Rules enforced here:
  * only validated clips can be approved;
  * only approved/exported clips can be exported or published;
  * nothing is ever published automatically;
  * when publishing is disabled or unconfigured, publish falls back to export.
"""

from __future__ import annotations

import json
import shutil
import time
import zipfile
from pathlib import Path

from .brief import CampaignBrief
from .config import Settings
from .logging_setup import redact
from .util import utc_now

STATUS_DRAFT = "draft"
STATUS_VALIDATED = "validated"
STATUS_APPROVED = "approved"
STATUS_EXPORTED = "exported"
STATUS_PUBLISHED = "published"
STATUS_PUBLISH_FAILED = "publish_failed"

PUBLISHABLE_STATUSES = {STATUS_APPROVED, STATUS_EXPORTED, STATUS_PUBLISH_FAILED}
REAPPROVABLE_STATUSES = {STATUS_APPROVED, STATUS_EXPORTED, STATUS_PUBLISH_FAILED}


class WorkflowError(RuntimeError):
    """Raised when a requested workflow transition is not allowed."""


def campaign_out_dir(settings: Settings, campaign_id: str) -> Path:
    return (settings.out_dir / campaign_id).resolve()


def new_state(campaign_id: str, brief_path: str | Path = "") -> dict:
    return {
        "campaign_id": campaign_id,
        "brief_path": str(brief_path) if brief_path else "",
        "updated_at": utc_now(),
        "clips": {},
    }


def _write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def state_path(out_dir: str | Path) -> Path:
    return Path(out_dir) / "state.json"


def load_state(out_dir: str | Path, campaign_id: str | None = None) -> dict:
    path = state_path(out_dir)
    if not path.is_file():
        if not campaign_id:
            raise WorkflowError(f"No campaign state found at {path}. Run the pipeline first: python -m clipagent run <brief>")
        return new_state(campaign_id)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise WorkflowError(f"Could not read campaign state {path}: {exc}") from exc
    if not isinstance(data, dict) or "clips" not in data:
        raise WorkflowError(f"Campaign state {path} is malformed.")
    return data


def save_state(out_dir: str | Path, state: dict) -> Path:
    state["updated_at"] = utc_now()
    path = state_path(out_dir)
    _write_json(path, state)
    return path


def _clip_entry(clip_id: str, valid: bool, validation: dict) -> dict:
    return {
        "clip_id": clip_id,
        "status": STATUS_VALIDATED if valid else STATUS_DRAFT,
        "validation": validation,
        "approval": None,
        "export": None,
        "publish": None,
    }


def _clip_summary(clip_report: dict) -> dict:
    checks = clip_report.get("checks", [])
    return {
        "valid": bool(clip_report.get("valid")),
        "failures": sum(1 for c in checks if c.get("status") == "fail"),
        "warnings": sum(1 for c in checks if c.get("status") == "warn"),
        "validated_at": utc_now(),
    }


def state_from_report(campaign_id: str, brief_path: str | Path, report: dict) -> dict:
    """Fresh state after a full pipeline run (previous approvals are reset)."""
    state = new_state(campaign_id, brief_path)
    for clip in report.get("clips", []):
        summary = _clip_summary(clip)
        state["clips"][clip["clip_id"]] = _clip_entry(clip["clip_id"], summary["valid"], summary)
    state["last_validation"] = {"at": utc_now(), "valid": bool(report.get("valid"))}
    return state


def sync_state_with_report(out_dir: str | Path, state: dict, report: dict, brief_path: str | Path | None = None) -> dict:
    """Update state after re-validation, preserving approvals only if still valid.

    A previously approved/exported clip that no longer passes validation is
    downgraded to draft and must be re-approved. Published history is sticky.
    """
    new_clips: dict[str, dict] = {}
    old_clips = state.get("clips", {})
    for clip in report.get("clips", []):
        clip_id = clip["clip_id"]
        summary = _clip_summary(clip)
        old = old_clips.get(clip_id)
        if old and old.get("status") == STATUS_PUBLISHED:
            entry = dict(old)
            entry["validation"] = summary
        elif summary["valid"] and old and old.get("status") in {
            STATUS_VALIDATED, STATUS_APPROVED, STATUS_EXPORTED, STATUS_PUBLISH_FAILED
        }:
            entry = dict(old)
            entry["validation"] = summary
        else:
            entry = _clip_entry(clip_id, summary["valid"], summary)
        new_clips[clip_id] = entry
    for clip_id, old in old_clips.items():
        if clip_id not in new_clips and old.get("status") == STATUS_PUBLISHED:
            new_clips[clip_id] = old
    state["clips"] = new_clips
    state["last_validation"] = {"at": utc_now(), "valid": bool(report.get("valid"))}
    if brief_path:
        state["brief_path"] = str(brief_path)
    save_state(out_dir, state)
    return state


def _failure_lines(out_dir: Path, clip_id: str) -> list[str]:
    report_path = out_dir / "validation_report.json"
    if not report_path.is_file():
        return [f"{clip_id}: not validated yet. Run: python -m clipagent validate <brief>"]
    try:
        report = json.loads(report_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return [f"{clip_id}: validation_report.json is unreadable; re-run validate"]
    lines: list[str] = []
    for clip in report.get("clips", []):
        if clip.get("clip_id") != clip_id:
            continue
        for check in clip.get("checks", []):
            if check.get("status") == "fail":
                line = f"{clip_id}: [{check.get('id')}] {check.get('message')}"
                if check.get("fix"):
                    line += f" Fix: {check.get('fix')}"
                lines.append(line)
    if not lines:
        lines.append(f"{clip_id}: validation has not passed. Run: python -m clipagent validate <brief>")
    return lines


def _resolve_targets(state: dict, clip_ids: list[str] | None) -> list[str]:
    all_ids = list(state.get("clips", {}).keys())
    if not all_ids:
        raise WorkflowError("No clips found for this campaign. Run the pipeline first: python -m clipagent run <brief>")
    if clip_ids is None:
        return all_ids
    targets = list(dict.fromkeys(clip_ids))
    unknown = [cid for cid in targets if cid not in state.get("clips", {})]
    if unknown:
        raise WorkflowError(f"Unknown clip id(s): {', '.join(unknown)}. Available: {', '.join(all_ids)}")
    return targets


def approve_clips(
    settings: Settings,
    brief: CampaignBrief,
    brief_path: str | Path,
    clip_ids: list[str] | None = None,
    *,
    approved_by: str = "cli-user",
) -> dict:
    """Approve validated clips (all clips when clip_ids is None)."""
    out_dir = campaign_out_dir(settings, brief.campaign_id)
    state = load_state(out_dir, brief.campaign_id)
    targets = _resolve_targets(state, clip_ids)

    errors: list[str] = []
    to_approve: list[str] = []
    already: list[str] = []
    already_published: list[str] = []
    for clip_id in targets:
        entry = state["clips"][clip_id]
        status = entry.get("status")
        if status == STATUS_PUBLISHED:
            already_published.append(clip_id)
        elif status in REAPPROVABLE_STATUSES:
            already.append(clip_id)
        elif status == STATUS_VALIDATED and (entry.get("validation") or {}).get("valid"):
            to_approve.append(clip_id)
        else:
            errors.extend(_failure_lines(out_dir, clip_id))

    if errors:
        raise WorkflowError(
            "Cannot approve clip(s) that have not passed validation. Fix these first:\n- " + "\n- ".join(errors)
        )

    if to_approve:
        at = utc_now()
        for clip_id in to_approve:
            entry = state["clips"][clip_id]
            entry["status"] = STATUS_APPROVED
            entry["approval"] = {"by": approved_by, "at": at}
        save_state(out_dir, state)
    return {"out_dir": str(out_dir), "approved": to_approve, "already_approved": already, "already_published": already_published}


def _select_publishable(state: dict, clip_ids: list[str] | None, *, allow_published: bool) -> list[str]:
    targets = _resolve_targets(state, clip_ids)
    errors: list[str] = []
    selected: list[str] = []
    for clip_id in targets:
        status = state["clips"][clip_id].get("status")
        if allow_published and status == STATUS_PUBLISHED:
            selected.append(clip_id)
        elif status in PUBLISHABLE_STATUSES:
            selected.append(clip_id)
        else:
            errors.append(
                f"{clip_id}: status is '{status}' but must be approved or exported. "
                "Approve validated clips first: python -m clipagent approve <brief> --all"
            )
    if errors:
        raise WorkflowError("\n".join(errors))
    return selected


def export_clips(
    settings: Settings,
    brief: CampaignBrief,
    out_dir: str | Path,
    state: dict,
    *,
    clip_ids: list[str] | None = None,
    reason: str = "",
) -> dict:
    """Build the ready-to-post draft package (folder + zip) from approved clips."""
    out_path = Path(out_dir).resolve()
    if clip_ids is None:
        approved = [cid for cid, e in state.get("clips", {}).items() if e.get("status") in PUBLISHABLE_STATUSES]
        if not approved:
            raise WorkflowError(
                "No approved clips available to export. Approve validated clips first: "
                "python -m clipagent approve <brief> --all"
            )
        targets = approved
    else:
        targets = _select_publishable(state, clip_ids, allow_published=False)

    export_dir = out_path / "export"
    if export_dir.exists():
        shutil.rmtree(export_dir)
    export_dir.mkdir(parents=True)

    now = utc_now()
    copied: list[str] = []
    for clip_id in targets:
        meta_path = out_path / "clips" / clip_id / "clip.json"
        if not meta_path.is_file():
            raise WorkflowError(f"{clip_id}: clip.json is missing; re-render before exporting.")
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise WorkflowError(f"{clip_id}: clip.json is unreadable: {exc}") from exc
        media_rel = str((meta.get("media") or {}).get("path") or f"clips/{clip_id}/clip.mp4")
        media_file = (out_path / media_rel).resolve()
        if not media_file.is_file():
            raise WorkflowError(f"{clip_id}: rendered clip is missing ({media_rel}); re-render before exporting.")
        clip_dir = export_dir / clip_id
        clip_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(media_file, clip_dir / "clip.mp4")
        caption_text = str((meta.get("caption") or {}).get("text") or "")
        (clip_dir / "caption.txt").write_text(caption_text + "\n", encoding="utf-8")
        bundle_meta = {
            "clip_id": clip_id,
            "campaign_id": brief.campaign_id,
            "exported_at": now,
            "approval": state["clips"][clip_id].get("approval"),
            "validation": state["clips"][clip_id].get("validation"),
            "clip": meta,
        }
        _write_json(clip_dir / "metadata.json", bundle_meta)
        copied.append(clip_id)

    for name in ("validation_report.md", "validation_report.json"):
        src = out_path / name
        if src.is_file():
            shutil.copy2(src, export_dir / name)

    readme_lines = [
        f"{brief.title} — Instagram draft export ({brief.campaign_id})",
        f"Generated: {now}",
        "",
    ]
    if reason:
        readme_lines += [f"Publishing status: {reason}", ""]
    readme_lines += [
        "NOTHING IN THIS PACKAGE HAS BEEN PUBLISHED.",
        "",
        "Contents:",
        "  validation_report.md / .json — campaign validation results and fixes",
    ]
    for clip_id in copied:
        readme_lines.append(f"  {clip_id}/clip.mp4 — {brief.aspect_ratio} video ready to upload as a Reel")
        readme_lines.append(f"  {clip_id}/caption.txt — caption (copy verbatim, including hashtags and mentions)")
        readme_lines.append(f"  {clip_id}/metadata.json — source, approval and validation details")
    readme_lines += [
        "",
        "Manual posting checklist:",
        "  1. Open Instagram for the approved account and start a new Reel.",
        "  2. Upload <clip_id>/clip.mp4.",
        "  3. Paste <clip_id>/caption.txt as the caption (do not drop required hashtags/mentions).",
        "  4. Confirm the logo/subtitles look right in the preview, then post.",
        "",
        "To publish through the official API instead, configure PUBLISH_ENABLED=true,",
        "IG_ACCESS_TOKEN, IG_USER_ID and a public https IG_MEDIA_BASE_URL, run",
        "`python -m clipagent ig-selftest`, host each clip at <IG_MEDIA_BASE_URL>/<clip_id>.mp4,",
        "then run `python -m clipagent publish <brief>`. Publishing always requires explicit approval.",
        "",
    ]
    (export_dir / "README.txt").write_text("\n".join(readme_lines), encoding="utf-8")

    zip_path = out_path / f"{brief.campaign_id}-export.zip"
    if zip_path.exists():
        zip_path.unlink()
    root_name = f"{brief.campaign_id}-export"
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as archive:
        for file_path in sorted(p for p in export_dir.rglob("*") if p.is_file()):
            rel = file_path.relative_to(export_dir).as_posix()
            compression = zipfile.ZIP_STORED if file_path.suffix.lower() == ".mp4" else zipfile.ZIP_DEFLATED
            archive.write(file_path, f"{root_name}/{rel}", compress_type=compression)

    for clip_id in copied:
        entry = state["clips"][clip_id]
        if entry.get("status") == STATUS_APPROVED:
            entry["status"] = STATUS_EXPORTED
        entry["export"] = {
            "package_dir": str(export_dir),
            "zip": str(zip_path),
            "exported_at": now,
            "reason": reason,
        }
    save_state(out_path, state)
    return {"export_dir": str(export_dir), "zip_path": str(zip_path), "clips": copied, "reason": reason}


def _publish_log_path(out_dir: Path) -> Path:
    return out_dir / "publish_log.json"


def _load_publish_log(out_dir: Path) -> dict:
    path = _publish_log_path(out_dir)
    if not path.is_file():
        return {"published": {}}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"published": {}}
    if not isinstance(data, dict) or not isinstance(data.get("published"), dict):
        return {"published": {}}
    return data


def publish_campaign(
    settings: Settings,
    brief: CampaignBrief,
    out_dir: str | Path,
    state: dict,
    *,
    clip_ids: list[str] | None = None,
    dry_run: bool = False,
    http=None,
    sleep_fn=time.sleep,
    logger=None,
) -> dict:
    """Publish approved clips, or fall back to the export package when not ready.

    Real publishing requires PUBLISH_ENABLED=true, a verified token/user id and
    a public https media base URL; otherwise (or with dry_run) the approved
    clips are packaged into the export folder/zip instead. Never auto-runs.
    """
    from .instagram import PublishError, publish_reel

    out_path = Path(out_dir).resolve()
    ready, missing = settings.instagram_ready()
    if dry_run or not ready:
        reasons = ["dry-run requested"] if dry_run else list(missing)
        reason_text = "; ".join(reasons)
        exported = export_clips(
            settings,
            brief,
            out_path,
            state,
            clip_ids=clip_ids,
            reason=f"Publishing skipped ({reason_text}). Draft export package created instead.",
        )
        if logger:
            logger.info("publish fell back to export package", extra={"campaign_id": brief.campaign_id, "reasons": reasons})
        return {
            "mode": "export_fallback",
            "reasons": reasons,
            "reason_text": reason_text,
            "export": exported,
            "published": [],
            "skipped": [],
            "failed": [],
        }

    targets = _select_publishable(state, clip_ids, allow_published=True)
    log = _load_publish_log(out_path)
    session = http
    if session is None:
        import requests

        session = requests.Session()

    published: list[dict] = []
    skipped: list[dict] = []
    failed: list[dict] = []
    state_changed = False
    for clip_id in targets:
        entry = state["clips"][clip_id]
        prior = log["published"].get(clip_id)
        if entry.get("status") == STATUS_PUBLISHED or prior:
            skipped.append({"clip_id": clip_id, "reason": "already published", "media_id": (prior or {}).get("media_id")})
            if entry.get("status") != STATUS_PUBLISHED:
                entry["status"] = STATUS_PUBLISHED
                state_changed = True
            continue

        meta_path = out_path / "clips" / clip_id / "clip.json"
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            message = f"clip metadata unreadable: {exc}"
            entry["status"] = STATUS_PUBLISH_FAILED
            entry["publish"] = {"error": message, "at": utc_now()}
            failed.append({"clip_id": clip_id, "error": message})
            state_changed = True
            continue

        media_rel = str((meta.get("media") or {}).get("path") or f"clips/{clip_id}/clip.mp4")
        if not (out_path / media_rel).resolve().is_file():
            message = f"rendered clip file is missing: {media_rel}"
            entry["status"] = STATUS_PUBLISH_FAILED
            entry["publish"] = {"error": message, "at": utc_now()}
            failed.append({"clip_id": clip_id, "error": message})
            state_changed = True
            continue
        caption_text = str((meta.get("caption") or {}).get("text") or "").strip()
        if not caption_text:
            message = "caption text is empty"
            entry["status"] = STATUS_PUBLISH_FAILED
            entry["publish"] = {"error": message, "at": utc_now()}
            failed.append({"clip_id": clip_id, "error": message})
            state_changed = True
            continue

        video_url = f"{settings.ig_media_base_url}/{clip_id}.mp4"
        try:
            result = publish_reel(
                settings,
                video_url=video_url,
                caption=caption_text,
                http=session,
                sleep_fn=sleep_fn,
                logger=logger,
            )
        except PublishError as exc:
            message = redact(str(exc), settings.secret_values())
            entry["status"] = STATUS_PUBLISH_FAILED
            entry["publish"] = {"error": message, "at": utc_now(), "video_url": video_url}
            failed.append({"clip_id": clip_id, "error": message})
            state_changed = True
            if logger:
                logger.warning("instagram publish failed", extra={"clip_id": clip_id, "error": message})
            continue

        published_at = utc_now()
        entry["status"] = STATUS_PUBLISHED
        entry["publish"] = {
            "media_id": result["media_id"],
            "container_id": result["container_id"],
            "video_url": video_url,
            "published_at": published_at,
        }
        log["published"][clip_id] = {
            "media_id": result["media_id"],
            "container_id": result["container_id"],
            "published_at": published_at,
            "campaign_id": brief.campaign_id,
        }
        _write_json(_publish_log_path(out_path), log)
        published.append({"clip_id": clip_id, **entry["publish"]})
        state_changed = True
        if logger:
            logger.info("clip published to instagram", extra={"clip_id": clip_id, "media_id": result["media_id"]})

    if state_changed:
        save_state(out_path, state)
    return {
        "mode": "published",
        "reasons": [],
        "reason_text": "",
        "export": None,
        "published": published,
        "skipped": skipped,
        "failed": failed,
    }
