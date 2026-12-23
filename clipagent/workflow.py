"""Approval workflow, state persistence, export packaging and publish gating.

Status flow per clip:
    draft -> validated -> approved -> exported -> published
      |          |            |          |
      +----------+------------+----------+-> rejected (can be edited/restored)
                               \\-> publish_failed (approval kept, retry allowed)

Rules enforced here:
  * only validated, non-rejected clips can be approved;
  * only approved/exported clips can be exported or published;
  * editing a caption re-renders the clip, re-validates it and clears approval;
  * rejecting a clip excludes it from approval/export/publish until restored;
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
from .captions import manual_caption
from .config import Settings
from .logging_setup import redact
from .media import MediaError, probe
from .render import RenderError, render_clip
from .subtitles import (
    SUBTITLE_SOURCE_NONE,
    build_cues_from_text,
    cues_from_sidecar,
    sidecar_srt_path,
    subtitle_provenance,
)
from .util import utc_now

STATUS_DRAFT = "draft"
STATUS_VALIDATED = "validated"
STATUS_APPROVED = "approved"
STATUS_EXPORTED = "exported"
STATUS_PUBLISHED = "published"
STATUS_PUBLISH_FAILED = "publish_failed"
STATUS_REJECTED = "rejected"

PUBLISHABLE_STATUSES = {STATUS_APPROVED, STATUS_EXPORTED, STATUS_PUBLISH_FAILED}
REAPPROVABLE_STATUSES = {STATUS_APPROVED, STATUS_EXPORTED, STATUS_PUBLISH_FAILED}
REJECTABLE_STATUSES = {
    STATUS_DRAFT,
    STATUS_VALIDATED,
    STATUS_APPROVED,
    STATUS_EXPORTED,
    STATUS_PUBLISH_FAILED,
}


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
        "rejection": None,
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
        elif old and old.get("status") == STATUS_REJECTED:
            # Rejection is a human decision; re-validating alone does not undo it.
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


QUALITY_CHECK_ID = "quality.assessment"


def _quality_gate(out_dir: Path, clip_id: str) -> dict:
    """Read the existing quality.assessment check - no parallel quality system."""
    report_path = Path(out_dir) / "validation_report.json"
    if not report_path.is_file():
        return {}
    try:
        report = json.loads(report_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    for clip in report.get("clips", []):
        if clip.get("clip_id") != clip_id:
            continue
        for check in clip.get("checks", []):
            if check.get("id") == QUALITY_CHECK_ID:
                details = check.get("details") or {}
                return {
                    "status": check.get("status"),
                    "decision": details.get("decision") or "UNKNOWN",
                    "release_ready": details.get("release_ready"),
                    "warnings": list(details.get("warnings") or []),
                    "hard_failures": list(details.get("hard_failures") or []),
                }
    return {}


def _quality_block_reason(clip_id: str, gate: dict) -> str:
    decision = gate.get("decision")
    if decision == "REJECT":
        return (
            f"{clip_id}: quality assessment is REJECT (hard failures: "
            f"{', '.join(gate.get('hard_failures') or []) or 'see validation report'}). "
            "Approval is blocked; fix the hard failures first."
        )
    warnings = ", ".join(gate.get("warnings") or []) or "see validation report"
    return (
        f"{clip_id}: quality assessment is REVISE (warnings: {warnings}). "
        "Review the clip, then re-run with --accept-quality-review to approve it explicitly."
    )


def _has_quality_ack(entry: dict) -> bool:
    record = ((entry.get("approval") or {}).get("quality_acknowledgement")) or {}
    return bool(record.get("decision"))


def _record_quality_ack(entry: dict, gate: dict, *, approved_by: str, at: str | None = None) -> None:
    approval = entry.setdefault("approval", {"by": approved_by, "at": at or utc_now()})
    approval["quality_acknowledgement"] = {
        "decision": gate.get("decision"),
        "warnings": list(gate.get("warnings") or []),
        "hard_failures": list(gate.get("hard_failures") or []),
        "accepted_by": approved_by,
        "accepted_at": at or utc_now(),
    }


def _require_quality_ack(out_dir: Path, state: dict, clip_ids: list[str]) -> None:
    """Shared safeguard for export/publish: a REVISE clip needs a recorded ack."""
    problems: list[str] = []
    for clip_id in clip_ids:
        gate = _quality_gate(out_dir, clip_id)
        if not gate or gate.get("decision") not in {"READY_FOR_HUMAN_REVIEW", "REVISE", "REJECT"}:
            problems.append(
                f"{clip_id}: no valid quality assessment is recorded; run validate before export/publish"
            )
        elif gate.get("decision") == "REJECT":
            problems.append(_quality_block_reason(clip_id, gate))
        elif gate.get("decision") == "REVISE" and not _has_quality_ack(state["clips"][clip_id]):
            problems.append(_quality_block_reason(clip_id, gate))
    if problems:
        raise WorkflowError("\n".join(problems))


def approve_clips(
    settings: Settings,
    brief: CampaignBrief,
    brief_path: str | Path,
    clip_ids: list[str] | None = None,
    *,
    approved_by: str = "cli-user",
    accept_quality_review: bool = False,
) -> dict:
    """Approve validated clips (all clips when clip_ids is None)."""
    out_dir = campaign_out_dir(settings, brief.campaign_id)
    state = load_state(out_dir, brief.campaign_id)
    targets = _resolve_targets(state, clip_ids)

    errors: list[str] = []
    to_approve: list[str] = []
    already: list[str] = []
    already_published: list[str] = []
    acknowledged: list[str] = []
    quality_gates: dict[str, dict] = {}
    for clip_id in targets:
        entry = state["clips"][clip_id]
        status = entry.get("status")
        if status == STATUS_PUBLISHED:
            already_published.append(clip_id)
        elif status in REAPPROVABLE_STATUSES:
            if accept_quality_review:
                gate = _quality_gate(out_dir, clip_id)
                if gate.get("decision") == "REVISE" and not _has_quality_ack(entry):
                    _record_quality_ack(entry, gate, approved_by=approved_by)
                    acknowledged.append(clip_id)
            already.append(clip_id)
        elif status == STATUS_REJECTED:
            rejection = entry.get("rejection") or {}
            errors.append(
                f"{clip_id}: clip is rejected ({rejection.get('reason', 'no reason given')}). "
                f"Edit its caption (python -m clipagent caption <brief> --clip {clip_id} ...) "
                f"or restore it (python -m clipagent restore <brief> --clip {clip_id}) before approving."
            )
        elif status == STATUS_VALIDATED and (entry.get("validation") or {}).get("valid"):
            gate = _quality_gate(out_dir, clip_id)
            if gate.get("decision") == "REJECT":
                errors.append(_quality_block_reason(clip_id, gate))
            elif gate.get("decision") == "REVISE" and not accept_quality_review:
                errors.append(_quality_block_reason(clip_id, gate))
            else:
                quality_gates[clip_id] = gate
                to_approve.append(clip_id)
        else:
            errors.extend(_failure_lines(out_dir, clip_id))

    if errors:
        raise WorkflowError(
            "Cannot approve clip(s) that have not passed validation. Fix these first:\n- " + "\n- ".join(errors)
        )

    if acknowledged:
        save_state(out_dir, state)

    if to_approve:
        at = utc_now()
        for clip_id in to_approve:
            entry = state["clips"][clip_id]
            entry["status"] = STATUS_APPROVED
            entry["approval"] = {"by": approved_by, "at": at}
            gate = quality_gates.get(clip_id) or {}
            if gate.get("decision") == "REVISE":
                _record_quality_ack(entry, gate, approved_by=approved_by, at=at)
        save_state(out_dir, state)
    return {
        "out_dir": str(out_dir),
        "approved": to_approve,
        "already_approved": already,
        "already_published": already_published,
        "acknowledged": acknowledged,
    }


def _invalidate_export(out_dir: Path, brief: CampaignBrief, state: dict) -> bool:
    """Remove a stale draft export package and roll exported clips back to approved."""
    export_dir = out_dir / "export"
    zip_path = out_dir / f"{brief.campaign_id}-export.zip"
    had_package = export_dir.exists() or zip_path.is_file()
    if export_dir.exists():
        shutil.rmtree(export_dir, ignore_errors=True)
    if zip_path.is_file():
        try:
            zip_path.unlink()
        except OSError:
            pass
    for entry in state.get("clips", {}).values():
        if entry.get("status") == STATUS_EXPORTED:
            entry["status"] = STATUS_APPROVED
            entry["export"] = None
    return had_package


def _refresh_review_page(settings: Settings, brief: CampaignBrief, out_dir: Path, brief_path: str | Path) -> None:
    try:
        from .review import write_review_page

        write_review_page(settings, brief, out_dir, brief_arg=str(brief_path))
    except Exception:  # noqa: BLE001 - convenience artifact only
        pass


def reject_clips(
    settings: Settings,
    brief: CampaignBrief,
    brief_path: str | Path,
    clip_ids: list[str] | None = None,
    *,
    reason: str = "",
    rejected_by: str = "cli-user",
) -> dict:
    """Reject clips so they are excluded from approval, export and publishing."""
    out_dir = campaign_out_dir(settings, brief.campaign_id)
    state = load_state(out_dir, brief.campaign_id)
    targets = _resolve_targets(state, clip_ids)
    at = utc_now()
    reason_text = " ".join((reason or "").split()) or "No reason given"
    rejected: list[str] = []
    already_rejected: list[str] = []
    skipped_published: list[str] = []
    invalidated_export = False
    for clip_id in targets:
        entry = state["clips"][clip_id]
        status = entry.get("status")
        if status == STATUS_PUBLISHED:
            skipped_published.append(clip_id)
            continue
        if status == STATUS_REJECTED:
            already_rejected.append(clip_id)
            continue
        had_export = status == STATUS_EXPORTED or bool(entry.get("export"))
        entry["approval"] = None
        entry["status"] = STATUS_REJECTED
        entry["rejection"] = {"by": rejected_by, "at": at, "reason": reason_text}
        if had_export:
            entry["export"] = None
            invalidated_export = _invalidate_export(out_dir, brief, state) or invalidated_export
        rejected.append(clip_id)
    if rejected or invalidated_export:
        save_state(out_dir, state)
    if rejected:
        _refresh_review_page(settings, brief, out_dir, brief_path)
    return {
        "out_dir": str(out_dir),
        "rejected": rejected,
        "already_rejected": already_rejected,
        "skipped_published": skipped_published,
        "invalidated_export": invalidated_export,
    }


def restore_clips(
    settings: Settings,
    brief: CampaignBrief,
    brief_path: str | Path,
    clip_ids: list[str] | None = None,
) -> dict:
    """Undo a rejection; the clip returns to validated/draft based on its last validation."""
    out_dir = campaign_out_dir(settings, brief.campaign_id)
    state = load_state(out_dir, brief.campaign_id)
    targets = _resolve_targets(state, clip_ids)
    restored: list[str] = []
    statuses: dict[str, str] = {}
    not_rejected: list[str] = []
    for clip_id in targets:
        entry = state["clips"][clip_id]
        if entry.get("status") != STATUS_REJECTED:
            not_rejected.append(clip_id)
            continue
        valid = bool((entry.get("validation") or {}).get("valid"))
        entry["status"] = STATUS_VALIDATED if valid else STATUS_DRAFT
        entry["rejection"] = None
        restored.append(clip_id)
        statuses[clip_id] = entry["status"]
    if restored:
        save_state(out_dir, state)
        _refresh_review_page(settings, brief, out_dir, brief_path)
    return {"out_dir": str(out_dir), "restored": restored, "statuses": statuses, "not_rejected": not_rejected}


def edit_clip_caption(
    settings: Settings,
    brief: CampaignBrief,
    brief_path: str | Path,
    clip_id: str,
    text: str,
    *,
    exact: bool = False,
    edited_by: str = "cli-user",
) -> dict:
    """Replace a clip's caption, re-render its burned-in subtitles and re-validate.

    By default (``exact=False``) missing mandatory phrases, footage attribution,
    mentions and hashtags are re-applied deterministically, just like generated
    captions.  With ``exact=True`` the text is kept verbatim and validation
    reports anything missing.  Editing clears approval and any stale export.
    """
    from .validate import validate_campaign, write_reports

    brief_path = Path(brief_path).resolve()
    out_dir = campaign_out_dir(settings, brief.campaign_id)
    state = load_state(out_dir, brief.campaign_id)
    clip_id = _resolve_targets(state, [clip_id])[0]
    entry = state["clips"][clip_id]
    if entry.get("status") == STATUS_PUBLISHED:
        raise WorkflowError(f"{clip_id} is already published and can no longer be edited.")

    meta_path = out_dir / "clips" / clip_id / "clip.json"
    if not meta_path.is_file():
        raise WorkflowError(f"{clip_id}: clip.json is missing; re-render the campaign first.")
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise WorkflowError(f"{clip_id}: clip.json is unreadable: {exc}") from exc

    try:
        caption = manual_caption(brief, text, exact=exact, clip_index=int(meta.get("index") or 1))
    except ValueError as exc:
        raise WorkflowError(str(exc)) from exc

    source_info = meta.get("source") or {}
    source_path = Path(str(source_info.get("path") or ""))
    if not source_path.is_file():
        raise WorkflowError(
            f"{clip_id}: source footage is missing ({source_info.get('path')!r}); cannot re-render subtitles."
        )
    render_meta = meta.get("render") or {}
    media_rel = str((meta.get("media") or {}).get("path") or f"clips/{clip_id}/clip.mp4")
    clip_output = (out_dir / media_rel).resolve()
    start = float(source_info.get("start", 0.0))
    duration = float(source_info.get("window_duration") or (float(source_info.get("end", 0.0)) - start))
    if duration <= 0:
        raise WorkflowError(f"{clip_id}: clip window duration is invalid; re-render the campaign.")
    target_w, target_h = brief.resolved_dimensions()
    width = int(render_meta.get("width") or target_w)
    height = int(render_meta.get("height") or target_h)

    cues = []
    subtitle_source = SUBTITLE_SOURCE_NONE
    if brief.subtitles_enabled:
        cues = cues_from_sidecar(source_path, start, duration)
        if cues:
            subtitle_source = "sidecar_srt"
        else:
            cues = build_cues_from_text(caption.body, duration)
            subtitle_source = "caption_text" if cues else SUBTITLE_SOURCE_NONE
    provenance = subtitle_provenance(subtitle_source, len(cues), sidecar=sidecar_srt_path(source_path).name)

    logo_path: Path | None = None
    logo_error: str | None = None
    if brief.logo.required:
        candidates: list[Path] = []
        recorded_logo = render_meta.get("logo_asset")
        if recorded_logo:
            candidates.append(Path(str(recorded_logo)))
        if brief.logo.asset:
            raw_logo = Path(brief.logo.asset)
            candidates.append(raw_logo if raw_logo.is_absolute() else brief_path.parent / raw_logo)
        for candidate in candidates:
            candidate = candidate.resolve()
            if candidate.is_file():
                logo_path = candidate
                break
        if logo_path is None:
            logo_error = f"logo asset not found: {brief.logo.asset or '(logo.asset not set)'}"
    has_audio = bool(source_info.get("has_audio", (meta.get("media") or {}).get("has_audio", True)))
    music_path = brief.resolve_asset(brief.audio.music, brief_path.parent)
    music_error: str | None = None
    if brief.audio.music and (music_path is None or not music_path.is_file()):
        music_error = f"music asset not found: {brief.audio.music}"
        music_path = None

    try:
        render_info = render_clip(
            settings,
            source=source_path,
            output=clip_output,
            start=start,
            duration=duration,
            width=width,
            height=height,
            fps=brief.export.fps,
            crf=brief.export.crf,
            preset=brief.export.preset,
            audio_bitrate=brief.export.audio_bitrate,
            cues=cues,
            logo_path=logo_path,
            logo_position=brief.logo.position,
            logo_width_fraction=brief.logo.width_fraction,
            logo_opacity=brief.logo.opacity,
            has_audio=has_audio,
            music_path=music_path,
            music_volume=brief.audio.music_volume,
            normalize_audio=brief.audio.normalize,
            loop_music=brief.audio.loop_music,
            fade_out=brief.audio.fade_out,
        )
    except RenderError as exc:
        raise WorkflowError(f"Re-rendering {clip_id} failed: {exc}") from exc
    try:
        rendered = probe(settings, clip_output)
    except MediaError as exc:
        raise WorkflowError(f"Re-rendered {clip_id} could not be verified: {exc}") from exc

    now = utc_now()
    old_text = str((meta.get("caption") or {}).get("text") or "").strip()
    history = meta.get("caption_history") if isinstance(meta.get("caption_history"), list) else []
    if old_text and old_text != caption.text.strip():
        history.append({"text": old_text, "replaced_at": now, "replaced_by": edited_by, "exact": exact})
    meta["caption"] = caption.to_dict()
    meta["caption_history"] = history
    meta["edited"] = {"by": edited_by, "at": now, "exact": exact, "rerendered": True}
    render_meta.update(
        {
            "subtitles_applied": bool(render_info["subtitles_applied"]),
            "subtitle_file": render_info["subtitle_file"],
            "subtitle_cues": int(render_info["subtitle_cues"]),
            "subtitle_source": provenance["source"],
            "subtitle_provenance": provenance,
            "subtitle_text": " ".join(cue.text for cue in cues),
            "logo_applied": bool(render_info["logo_applied"]),
            "logo_asset": render_info["logo_asset"],
            "logo_error": logo_error,
            "music_configured": bool(brief.audio.music),
            "music_applied": bool(render_info["music_applied"]),
            "music_asset": render_info["music_asset"],
            "music_error": music_error,
            "music_volume": brief.audio.music_volume,
            "audio_normalized": bool(render_info["normalized"]),
        }
    )
    meta["render"] = render_meta
    meta["media"] = {
        "path": media_rel,
        "duration": rendered.duration,
        "width": rendered.width,
        "height": rendered.height,
        "fps": rendered.fps,
        "video_codec": rendered.video_codec,
        "pix_fmt": rendered.pix_fmt,
        "has_audio": rendered.has_audio,
        "audio_codec": rendered.audio_codec,
        "size_bytes": rendered.size_bytes,
        "bit_rate": rendered.bit_rate,
    }
    clip_dir = meta_path.parent
    warnings = [
        warning for warning in (meta.get("warnings") or []) if "no subtitle text" not in str(warning)
    ]
    if brief.subtitles_enabled and not cues:
        warnings.append("no subtitle text was available; clip rendered without subtitles")
    meta["warnings"] = warnings
    meta_path.write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")
    (clip_dir / "caption.txt").write_text(caption.text + "\n", encoding="utf-8")

    report = validate_campaign(settings, brief, brief_path.parent, out_dir)
    write_reports(out_dir, report)
    fresh = load_state(out_dir, brief.campaign_id)
    had_export = entry.get("status") == STATUS_EXPORTED or bool(entry.get("export"))
    sync_state_with_report(out_dir, fresh, report, brief_path)
    fresh = load_state(out_dir, brief.campaign_id)
    invalidated_export = False
    if had_export:
        invalidated_export = _invalidate_export(out_dir, brief, fresh)
    clip_report = next((clip for clip in report.get("clips", []) if clip.get("clip_id") == clip_id), {})
    valid = bool(clip_report.get("valid"))
    edited_entry = fresh["clips"][clip_id]
    edited_entry["status"] = STATUS_VALIDATED if valid else STATUS_DRAFT
    edited_entry["approval"] = None
    edited_entry["rejection"] = None
    edited_entry["export"] = None
    edited_entry["last_edit"] = {
        "by": edited_by,
        "at": now,
        "exact": exact,
        "valid": valid,
        "rerendered": True,
        "invalidated_export": invalidated_export,
    }
    save_state(out_dir, fresh)
    _refresh_review_page(settings, brief, out_dir, brief_path)
    return {
        "out_dir": str(out_dir),
        "clip_id": clip_id,
        "caption": caption.to_dict(),
        "valid": valid,
        "status": edited_entry["status"],
        "report": report,
        "failures": [chk for chk in clip_report.get("checks", []) if chk.get("status") == "fail"],
        "invalidated_export": invalidated_export,
    }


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
    overwrite: bool = False,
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

    _require_quality_ack(out_path, state, targets)

    export_dir = out_path / "export"
    zip_path = out_path / f"{brief.campaign_id}-export.zip"
    if not overwrite:
        existing = [path for path in (export_dir, zip_path) if path.exists()]
        if existing:
            raise WorkflowError(
                "Export destination already exists: "
                + ", ".join(str(path) for path in existing)
                + ". Move it aside or pass overwrite=True (CLI: --overwrite-export)."
            )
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
    """Fail closed: a corrupt history must never look like a first-time install."""
    path = _publish_log_path(out_dir)
    if not path.is_file():
        return {"published": {}, "exists": False}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise WorkflowError(
            f"Publishing history is unreadable ({path}): {exc}. Refusing to publish. "
            "Inspect and restore or deliberately move the file; it will not be reset automatically."
        ) from exc
    if not isinstance(data, dict) or not isinstance(data.get("published"), dict):
        raise WorkflowError(
            f"Publishing history has an invalid schema ({path}). Refusing to publish. "
            "Restore it from backup or move it aside deliberately before retrying."
        )
    data["exists"] = True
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
        export_dir = out_path / "export"
        zip_path = out_path / f"{brief.campaign_id}-export.zip"
        if export_dir.exists() and zip_path.is_file():
            # Never overwrite an existing draft package: reuse it instead.
            exported = {
                "export_dir": str(export_dir),
                "zip_path": str(zip_path),
                "clips": [
                    clip_id
                    for clip_id, entry in state.get("clips", {}).items()
                    if entry.get("export")
                ],
                "reason": "existing draft export reused",
            }
        else:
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
    _require_quality_ack(out_path, state, targets)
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
        _write_json(_publish_log_path(out_path), {"published": log.get("published") or {}})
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
