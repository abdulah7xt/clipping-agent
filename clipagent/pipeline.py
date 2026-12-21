"""End-to-end run: authorized footage -> selection -> render -> captions -> validation."""

from __future__ import annotations

import json
import logging
import shutil
from pathlib import Path

from .brief import CampaignBrief
from .captions import Transport, generate_caption
from .config import Settings
from .footage import discover_footage, ingest_manifest, save_manifest
from .media import MediaError, probe
from .render import RenderError, render_clip
from .select import SelectionError, detect_scene_cuts, select_clips
from .subtitles import build_cues_from_text, cues_from_sidecar
from .util import utc_now
from .validate import validate_campaign, write_reports
from .workflow import campaign_out_dir, save_state, state_from_report


class PipelineError(RuntimeError):
    """Raised when the pipeline cannot produce clips (with an actionable message)."""


def run_campaign(
    settings: Settings,
    brief: CampaignBrief,
    brief_path: str | Path,
    *,
    clip_count: int | None = None,
    use_llm: bool = True,
    transport: Transport | None = None,
    logger: logging.Logger | None = None,
) -> dict:
    log = logger or logging.getLogger("clipagent")
    brief_file = Path(brief_path).resolve()
    campaign_dir = brief_file.parent
    out_dir = campaign_out_dir(settings, brief.campaign_id)
    out_dir.mkdir(parents=True, exist_ok=True)
    requested = int(clip_count or brief.selection.clip_count)
    target_w, target_h = brief.resolved_dimensions()

    # 1. Authorized footage gate -----------------------------------------
    ingest = discover_footage(brief, campaign_dir)
    save_manifest(out_dir / "ingest_manifest.json", ingest_manifest(brief, ingest))
    if not ingest.ok:
        problems = list(ingest.errors) + [f"{r['path']}: {r['reason']}" for r in ingest.rejected]
        raise PipelineError("Footage ingestion failed: " + " | ".join(problems))
    log.info("authorized footage accepted", extra={"campaign_id": brief.campaign_id, "assets": len(ingest.assets)})

    # 2. Probe sources ----------------------------------------------------
    candidates = []
    run_warnings: list[str] = []
    for asset in ingest.assets:
        try:
            info = probe(settings, asset.path)
        except MediaError as exc:
            run_warnings.append(f"{asset.campaign_relative}: unreadable source ({exc})")
            continue
        candidates.append((asset, info))
    if not candidates:
        raise PipelineError("No readable authorized video files. " + " | ".join(run_warnings))

    # 3. Select windows across the available footage ----------------------
    selections: list[tuple] = []
    selection_notes: list[str] = []
    remaining = requested
    for asset, info in candidates:
        if remaining <= 0:
            break
        try:
            cuts = detect_scene_cuts(settings, asset.path, brief.selection.scene_threshold)
        except MediaError as exc:
            cuts = []
            run_warnings.append(f"{asset.campaign_relative}: scene detection failed ({exc}); using uniform windows")
        sub_brief = brief.model_copy(deep=True)
        sub_brief.selection.clip_count = remaining
        try:
            sel = select_clips(info, sub_brief, cuts)
        except SelectionError as exc:
            run_warnings.append(f"{asset.campaign_relative}: {exc}")
            continue
        for note in sel.notes:
            selection_notes.append(f"{asset.campaign_relative}: {note}")
        for window in sel.windows:
            selections.append((asset, info, window, cuts))
        remaining -= len(sel.windows)
    if not selections:
        raise PipelineError("No clip windows could be selected. " + " | ".join(run_warnings))
    if len(selections) < requested:
        selection_notes.append(f"Requested {requested} clips but selected {len(selections)}.")
    if len(selections) > requested:
        selections = selections[:requested]

    (out_dir / "selection.json").write_text(
        json.dumps(
            {
                "campaign_id": brief.campaign_id,
                "created_at": utc_now(),
                "requested_clips": requested,
                "resolution": f"{target_w}x{target_h}",
                "selections": [
                    {
                        "clip_id": f"clip-{i:02d}",
                        "source": asset.campaign_relative,
                        "start": w.start,
                        "end": w.end,
                        "score": w.score,
                        "reason": w.reason,
                        "scene_cuts_in_source": cuts,
                    }
                    for i, (asset, _, w, cuts) in enumerate(selections, start=1)
                ],
                "notes": selection_notes,
                "warnings": run_warnings,
            },
            indent=2,
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    log.info("clip windows selected", extra={"campaign_id": brief.campaign_id, "windows": len(selections)})

    # 4. Clear generated outputs from any previous run --------------------
    for stale in (out_dir / "clips", out_dir / "export"):
        if stale.exists():
            shutil.rmtree(stale)
    stale_zip = out_dir / f"{brief.campaign_id}-export.zip"
    if stale_zip.exists():
        stale_zip.unlink()

    # 5. Render, caption, record ------------------------------------------
    metas: list[dict] = []
    for index, (asset, info, window, _cuts) in enumerate(selections, start=1):
        clip_id = f"clip-{index:02d}"
        clip_dir = out_dir / "clips" / clip_id
        clip_dir.mkdir(parents=True, exist_ok=True)
        clip_warnings: list[str] = []

        caption = generate_caption(
            brief, settings, clip_index=index, use_llm=use_llm, transport=transport, logger=log
        )
        (clip_dir / "caption.txt").write_text(caption.text + "\n", encoding="utf-8")

        cues = []
        subtitle_source = "none"
        if brief.subtitles_enabled:
            cues = cues_from_sidecar(asset.path, window.start, window.duration)
            if cues:
                subtitle_source = "sidecar"
            else:
                cues = build_cues_from_text(caption.body, window.duration)
                subtitle_source = "caption" if cues else "none"
            if not cues:
                clip_warnings.append("no subtitle text was available; clip rendered without subtitles")

        logo_path: Path | None = None
        logo_error: str | None = None
        if brief.logo.required:
            if not brief.logo.asset:
                logo_error = "logo.required is true but logo.asset is not set in the brief"
            else:
                raw_logo = Path(brief.logo.asset)
                candidate = raw_logo if raw_logo.is_absolute() else (campaign_dir / raw_logo)
                candidate = candidate.resolve()
                if candidate.is_file():
                    logo_path = candidate
                else:
                    logo_error = f"logo asset not found: {brief.logo.asset} (looked at {candidate})"
            if logo_error:
                clip_warnings.append(logo_error)

        try:
            render_info = render_clip(
                settings,
                source=asset.path,
                output=clip_dir / "clip.mp4",
                start=window.start,
                duration=window.duration,
                width=target_w,
                height=target_h,
                fps=brief.export.fps,
                crf=brief.export.crf,
                preset=brief.export.preset,
                audio_bitrate=brief.export.audio_bitrate,
                cues=cues,
                logo_path=logo_path,
                logo_position=brief.logo.position,
                logo_width_fraction=brief.logo.width_fraction,
                logo_opacity=brief.logo.opacity,
                has_audio=info.has_audio,
            )
        except RenderError as exc:
            raise PipelineError(f"Rendering {clip_id} failed: {exc}") from exc

        try:
            rendered = probe(settings, render_info["path"])
        except MediaError as exc:
            raise PipelineError(f"Rendered {clip_id} could not be verified: {exc}") from exc

        rel_media = f"clips/{clip_id}/clip.mp4"
        meta = {
            "clip_id": clip_id,
            "campaign_id": brief.campaign_id,
            "index": index,
            "created_at": utc_now(),
            "source": {
                "path": asset.path,
                "campaign_relative": asset.campaign_relative,
                "sha256": asset.sha256,
                "authorized_by": asset.authorized_by,
                "start": window.start,
                "end": window.end,
                "window_duration": window.duration,
            },
            "selection": {"score": window.score, "reason": window.reason},
            "render": {
                "aspect_ratio": brief.aspect_ratio,
                "width": target_w,
                "height": target_h,
                "fps": brief.export.fps,
                "crf": brief.export.crf,
                "preset": brief.export.preset,
                "subtitles_enabled": brief.subtitles_enabled,
                "subtitles_applied": bool(render_info["subtitles_applied"]),
                "subtitle_file": render_info["subtitle_file"],
                "subtitle_cues": int(render_info["subtitle_cues"]),
                "subtitle_source": subtitle_source,
                "logo_required": brief.logo.required,
                "logo_applied": bool(render_info["logo_applied"]),
                "logo_asset": render_info["logo_asset"],
                "logo_error": logo_error,
                "logo_position": brief.logo.position,
            },
            "media": {
                "path": rel_media,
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
            },
            "caption": caption.to_dict(),
            "warnings": clip_warnings,
        }
        (clip_dir / "clip.json").write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")
        metas.append(meta)
        log.info(
            "clip rendered",
            extra={
                "campaign_id": brief.campaign_id,
                "clip_id": clip_id,
                "source": asset.campaign_relative,
                "start": window.start,
                "end": window.end,
                "caption_source": caption.source,
            },
        )

    # 6. Validate and persist state ---------------------------------------
    report = validate_campaign(settings, brief, campaign_dir, out_dir, clip_metas=metas)
    write_reports(out_dir, report)
    state = state_from_report(brief.campaign_id, brief_file, report)
    state["run"] = {
        "at": utc_now(),
        "requested_clips": requested,
        "rendered_clips": len(metas),
        "resolution": f"{target_w}x{target_h}",
        "use_llm": use_llm,
        "selection_notes": selection_notes,
        "warnings": run_warnings,
    }
    save_state(out_dir, state)

    by_id = {clip["clip_id"]: clip for clip in report["clips"]}
    clip_summaries = []
    for meta in metas:
        clip_report = by_id.get(meta["clip_id"], {})
        checks = clip_report.get("checks", [])
        clip_summaries.append(
            {
                "clip_id": meta["clip_id"],
                "source": meta["source"]["campaign_relative"],
                "start": meta["source"]["start"],
                "end": meta["source"]["end"],
                "duration": meta["media"]["duration"],
                "resolution": f"{meta['media']['width']}x{meta['media']['height']}",
                "caption_source": meta["caption"]["source"],
                "subtitles": meta["render"]["subtitles_applied"],
                "logo": meta["render"]["logo_applied"],
                "valid": bool(clip_report.get("valid")),
                "failures": [c for c in checks if c.get("status") == "fail"],
                "warnings": [c for c in checks if c.get("status") == "warn"],
                "status": state["clips"][meta["clip_id"]]["status"],
            }
        )

    return {
        "campaign_id": brief.campaign_id,
        "out_dir": str(out_dir),
        "requested_clips": requested,
        "rendered_clips": len(metas),
        "report": report,
        "report_json": str(out_dir / "validation_report.json"),
        "report_md": str(out_dir / "validation_report.md"),
        "clips": clip_summaries,
        "selection_notes": selection_notes,
        "warnings": run_warnings,
        "state": {cid: entry["status"] for cid, entry in state["clips"].items()},
    }
