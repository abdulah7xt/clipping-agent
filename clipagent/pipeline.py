"""End-to-end run: authorized footage -> selection -> render -> captions -> validation."""

from __future__ import annotations

import hashlib
import json
import logging
import shutil
import uuid
from pathlib import Path

from .brief import CampaignBrief
from .captions import Transport, generate_caption
from .config import Settings
from .creative import beat_sheet, caption_checks, hook_candidates, hook_variants_from_caption, rank_hooks
from .alignment import ensure_phrase_duration, validate_cues
from .footage import discover_footage, ingest_manifest, save_manifest
from .media import MediaError, probe
from .quality import analyze_media_quality
from .render import RenderError, render_clip
from .select import SelectionError, detect_scene_cuts, select_clips
from .subtitles import (
    SUBTITLE_SOURCE_NONE,
    SUBTITLE_SOURCE_STT,
    build_cues_from_text,
    cues_from_sidecar,
    sidecar_srt_path,
    subtitle_provenance,
)
from .transcribe import TranscriptionUnavailable, transcribe_cues
from .usage import evaluate_usage_rules
from .util import utc_now
from .validate import validate_campaign, write_reports
from .workflow import campaign_out_dir, save_state, state_from_report

MUSIC_MANIFEST_VERSION = 1
SUPPORTED_AUDIO_SUFFIXES = {".mp3", ".wav", ".m4a", ".aac", ".ogg", ".flac"}


class PipelineError(RuntimeError):
    """Raised when the pipeline cannot produce clips (with an actionable message)."""


# Local approximations of platform display limits. They go stale: recheck them.
CREATIVE_PLATFORM_LIMITS: dict[str, dict[str, int]] = {
    "instagram": {"truncate": 125, "hashtag_limit": 5},
    "tiktok": {"truncate": 100, "hashtag_limit": 5},
    "youtube": {"truncate": 100, "hashtag_limit": 3},
    "generic": {"truncate": 125, "hashtag_limit": 5},
}


def _creative_review(brief: CampaignBrief, caption, cues, subtitle_source: str) -> dict:
    """Advisory creative metadata: ranked hooks, caption checks and beat timing.

    Hooks are template candidates filled from the campaign title - no visual
    event is inferred from footage. Beat timing runs only when the subtitle
    source is an actual speech transcript.
    """
    topic = (brief.title or "").strip()
    if not topic and brief.mandatory_phrases:
        topic = brief.mandatory_phrases[0]
    # Content-grounded hooks come first: they quote the approved clip text.
    # Formula hooks are generic fallbacks and are used only after them.
    content_hooks = [
        {**item, "source": "caption"} for item in rank_hooks(hook_variants_from_caption(caption.text))
    ]
    formula_hooks = [
        {**item, "source": "formula"} for item in rank_hooks(hook_candidates(topic, limit=3))
    ]
    ranked_hooks = (content_hooks + formula_hooks)[:3]

    platform_checks: dict[str, dict] = {}
    for channel in brief.footage.usage_rules.allowed_channels or ["generic"]:
        limits = CREATIVE_PLATFORM_LIMITS.get(channel.casefold(), CREATIVE_PLATFORM_LIMITS["generic"])
        platform_checks[channel] = caption_checks(
            caption.text,
            keywords=tuple(brief.mandatory_phrases),
            truncate=limits["truncate"],
            hashtag_limit=limits["hashtag_limit"],
        )

    spoken = subtitle_source in {"speech_transcription", "stt"}
    beat_record = None
    skipped_reason = None
    if spoken and cues:
        script = "\n".join(cue.text for cue in cues)
        target = round(cues[-1].end, 2) or 30.0
        beat_record = beat_sheet(script, target_seconds=target)
    else:
        skipped_reason = (
            "No spoken script/transcript available "
            f"(subtitle source: {subtitle_source}); beat timing was not applied."
        )
    return {
        "topic": topic,
        "hook_candidates": ranked_hooks,
        "caption_checks": platform_checks,
        "caption_checks_note": "Local approximations of platform limits; recheck them before posting.",
        "beat_sheet": beat_record,
        "beat_timing_skipped": skipped_reason,
        "advisory": "Hook scores are advisory heuristics and do not predict views.",
    }


def _review_page(settings: Settings, brief: CampaignBrief, out_dir: Path, brief_path: str | Path) -> None:
    """Best-effort visual review page; never fails the pipeline."""
    try:
        from .review import write_review_page

        write_review_page(settings, brief, out_dir, brief_arg=str(brief_path))
    except Exception:  # noqa: BLE001 - the review page is a convenience artifact
        pass


def _archive_outputs(out_dir: Path, paths: list[Path]) -> Path:
    """Move previous outputs into a unique archive, rolling back on failure.

    Nothing is ever deleted or overwritten: the archive name is unique, an
    existing archive is never reused, and a failed move restores what was moved.
    """
    stamp = utc_now().replace(":", "").replace("-", "")
    archive = out_dir / "archive" / f"{stamp}-{uuid.uuid4().hex[:8]}"
    archive.parent.mkdir(parents=True, exist_ok=True)
    if archive.exists():
        raise PipelineError(f"archive destination already exists: {archive}")
    archive.mkdir()
    state_file = out_dir / "state.json"
    if state_file.is_file():
        shutil.copy2(state_file, archive / "state.json")
    moved: list[tuple[Path, Path]] = []
    try:
        for source in paths:
            destination = archive / source.name
            if destination.exists():
                raise PipelineError(f"archive already contains {destination.name}")
            shutil.move(str(source), str(destination))
            moved.append((source, destination))
    except Exception:
        for source, destination in reversed(moved):
            try:
                shutil.move(str(destination), str(source))
            except OSError:
                pass
        raise
    return archive


def _resolve_music(brief: CampaignBrief, campaign_dir: Path) -> tuple[Path | None, str | None, dict]:
    """Choose explicit or auto-selected music, recording every fallback reason."""
    selection: dict = {
        "mode": "disabled",
        "track": None,
        "rights": None,
        "fallback_reason": None,
        "ducking": "not_applied_no_reliable_speech_intervals",
    }
    if brief.audio.music:
        path = brief.resolve_asset(brief.audio.music, campaign_dir)
        selection.update({"mode": "explicit", "track": brief.audio.music})
        if path is None or not path.is_file():
            selection["fallback_reason"] = f"explicit music asset not found: {brief.audio.music}"
            return None, selection["fallback_reason"], selection
        return path, None, selection
    if not brief.audio.auto_music:
        return None, None, selection
    selection["mode"] = "auto"
    library = brief.resolve_asset(brief.audio.music_library, campaign_dir) if brief.audio.music_library else None
    if library is None or not library.is_dir():
        selection["fallback_reason"] = "auto music requested but music_library is not configured or missing"
        return None, selection["fallback_reason"], selection
    try:
        manifest = json.loads((library / "LICENSES.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        selection["fallback_reason"] = f"music license manifest unreadable: {exc}"
        return None, selection["fallback_reason"], selection
    version = manifest.get("version") if isinstance(manifest, dict) else None
    if (
        not isinstance(manifest, dict)
        or not isinstance(version, int)
        or isinstance(version, bool)
        or version != MUSIC_MANIFEST_VERSION
        or not isinstance(manifest.get("tracks"), dict)
    ):
        selection["fallback_reason"] = (
            f'music license manifest must be {{"version": {MUSIC_MANIFEST_VERSION}, "tracks": {{...}}}}; '
            "see docs/operations.md for migration"
        )
        return None, selection["fallback_reason"], selection
    root = library.resolve()
    eligible: list[tuple[str, Path, dict]] = []
    rejected: dict[str, str] = {}
    for name, entry in sorted(manifest["tracks"].items()):
        reason = None
        if (
            not isinstance(name, str)
            or not name
            or "/" in name
            or "\\" in name
            or Path(name).name != name
            or name in {".", "..", "LICENSES.json"}
        ):
            reason = "invalid track name"
        elif not isinstance(entry, dict):
            reason = "entry must be an object"
        elif entry.get("status") != "permitted":
            reason = f"status {entry.get('status')!r} is not 'permitted'"
        elif not isinstance(entry.get("rights"), str) or not entry["rights"].strip():
            reason = "missing rights declaration"
        else:
            path = (library / name).resolve()
            if path != root and root not in path.parents:
                reason = "path escapes the music library"
            elif not path.is_file():
                reason = "file is missing"
            elif path.suffix.lower() not in SUPPORTED_AUDIO_SUFFIXES:
                reason = f"unsupported file type {path.suffix!r}"
            else:
                eligible.append((name, path, entry))
        if reason:
            rejected[name] = reason
    selection["rejected"] = rejected
    if not eligible:
        selection["fallback_reason"] = "no eligible licensed track in the music library"
        return None, selection["fallback_reason"], selection
    index = int(hashlib.sha256(brief.campaign_id.encode("utf-8")).hexdigest(), 16) % len(eligible)
    name, path, entry = eligible[index]
    selection.update({"track": name, "rights": entry["rights"], "manifest_version": MUSIC_MANIFEST_VERSION})
    return path, None, selection


def run_campaign(
    settings: Settings,
    brief: CampaignBrief,
    brief_path: str | Path,
    *,
    clip_count: int | None = None,
    use_llm: bool = True,
    transport: Transport | None = None,
    logger: logging.Logger | None = None,
    new_run: bool = False,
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

    # 2. Probe sources and apply probe-based usage rules -------------------
    candidates = []
    probe_info: dict[str, object] = {}
    usage_rejections: list[dict] = []
    run_warnings: list[str] = []
    for asset in ingest.assets:
        try:
            info = probe(settings, asset.path)
        except MediaError as exc:
            run_warnings.append(f"{asset.campaign_relative}: unreadable source ({exc})")
            continue
        usage = evaluate_usage_rules(brief, asset.path, info)
        if not usage["ok"]:
            reason = "footage usage rules: " + "; ".join(usage["failures"])
            usage_rejections.append({"path": asset.path, "reason": reason})
            run_warnings.append(f"{asset.campaign_relative}: {reason}")
            continue
        probe_info[asset.path] = info
        candidates.append((asset, info))
    manifest = ingest_manifest(brief, ingest)
    manifest["rejected"] = list(manifest.get("rejected") or []) + usage_rejections
    for entry in manifest.get("assets", []):
        info = probe_info.get(entry.get("path", ""))
        if info is not None:
            entry["usage_checks"] = evaluate_usage_rules(brief, entry["path"], info)["checks"]
            entry["media"] = {
                "width": info.width,
                "height": info.height,
                "duration": info.duration,
                "has_audio": info.has_audio,
            }
    save_manifest(out_dir / "ingest_manifest.json", manifest)
    if not candidates:
        raise PipelineError("No authorized, rule-compliant, readable video files. " + " | ".join(run_warnings))

    # 3. Select windows across the available footage ----------------------
    selections: list[tuple] = []
    selection_notes: list[str] = []
    quality_by_asset: dict[str, object] = {}
    remaining = requested
    for asset, info in candidates:
        if remaining <= 0:
            break
        try:
            cuts = detect_scene_cuts(settings, asset.path, brief.selection.scene_threshold)
        except MediaError as exc:
            cuts = []
            run_warnings.append(f"{asset.campaign_relative}: scene detection failed ({exc}); using uniform windows")
        quality = analyze_media_quality(
            settings, asset.path, has_audio=info.has_audio, duration=info.duration
        )
        if quality.error:
            run_warnings.append(
                f"{asset.campaign_relative}: quality analysis failed ({quality.error}); selecting by scene cuts only"
            )
            quality_for_select = None
        else:
            quality_for_select = quality
            quality_by_asset[asset.path] = quality
        sub_brief = brief.model_copy(deep=True)
        sub_brief.selection.clip_count = remaining
        try:
            sel = select_clips(info, sub_brief, cuts, quality_for_select)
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
                "variations": brief.selection.variations,
                "planned_clips": len(selections) * brief.selection.variations,
                "resolution": f"{target_w}x{target_h}",
                "selections": [
                    {
                        "clip_id": f"clip-{i:02d}",
                        "source": asset.campaign_relative,
                        "start": w.start,
                        "end": w.end,
                        "score": w.score,
                        "reason": w.reason,
                        "quality": w.quality,
                        "interest": w.interest,
                        "scene_cuts_in_source": cuts,
                    }
                    for i, (asset, _, w, cuts) in enumerate(selections, start=1)
                ],
                "source_quality": {
                    rel: {
                        "duration": getattr(q, "duration", 0.0),
                        "audio_mean_db": getattr(q, "audio_mean_db", None),
                        "audio_max_db": getattr(q, "audio_max_db", None),
                        "black_intervals": [b.to_dict() for b in getattr(q, "black_intervals", [])],
                        "freeze_intervals": [f.to_dict() for f in getattr(q, "freeze_intervals", [])],
                        "silence_intervals": [s.to_dict() for s in getattr(q, "silence_intervals", [])],
                    }
                    for rel, q in (
                        (asset.campaign_relative, quality_by_asset.get(asset.path))
                        for asset, _ in candidates
                    )
                    if q is not None
                },
                "notes": selection_notes,
                "warnings": run_warnings,
            },
            indent=2,
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    log.info("clip windows selected", extra={"campaign_id": brief.campaign_id, "windows": len(selections)})

    # 4. Preserve previous outputs - never delete them automatically ----
    stale = [path for path in (out_dir / "clips", out_dir / "export") if path.exists()]
    stale_zip = out_dir / f"{brief.campaign_id}-export.zip"
    if stale_zip.exists():
        stale.append(stale_zip)
    if stale:
        if not new_run:
            raise PipelineError(
                "Existing outputs at "
                + ", ".join(str(path) for path in stale)
                + ". Refusing to overwrite. Re-run with --new-run to archive them first "
                "(the archive is kept; nothing is deleted)."
            )
        _archive_outputs(out_dir, stale)

    # 5. Render, caption, record ------------------------------------------
    variations = max(1, int(brief.selection.variations))
    music_path, music_error, music_selection = _resolve_music(brief, campaign_dir)
    jobs: list[tuple] = []
    for window_index, (asset, info, window, cuts) in enumerate(selections, start=1):
        for variation in range(1, variations + 1):
            max_shift = max(0.0, info.duration - window.end)
            shift = min((variation - 1) * 0.4, max_shift)
            jobs.append(
                (asset, info, window, cuts, window_index, variation, round(window.start + shift, 3))
            )

    metas: list[dict] = []
    used_captions: list[str] = []
    for index, (asset, info, window, _cuts, window_index, variation, clip_start) in enumerate(jobs, start=1):
        clip_id = f"clip-{index:02d}"
        clip_dir = out_dir / "clips" / clip_id
        clip_dir.mkdir(parents=True, exist_ok=True)
        clip_warnings: list[str] = []
        clip_end = round(clip_start + window.duration, 3)

        caption = generate_caption(
            brief,
            settings,
            clip_index=index,
            clip_total=len(jobs),
            use_llm=use_llm,
            transport=transport,
            logger=log,
            used_captions=used_captions,
        )
        used_captions.append(caption.text)
        (clip_dir / "caption.txt").write_text(caption.text + "\n", encoding="utf-8")

        cues = []
        cue_report = None
        branding_report = None
        subtitle_source = SUBTITLE_SOURCE_NONE
        if brief.subtitles_enabled:
            if brief.transcribe_audio:
                try:
                    cues, _stt_backend = transcribe_cues(
                        settings, asset.path, clip_start, window.duration, workdir=clip_dir
                    )
                    subtitle_source = SUBTITLE_SOURCE_STT
                except TranscriptionUnavailable as exc:
                    clip_warnings.append(f"speech transcription unavailable: {exc}")
            if not cues:
                cues = cues_from_sidecar(asset.path, clip_start, window.duration)
                if cues:
                    subtitle_source = "sidecar_srt"
                else:
                    cues = build_cues_from_text(caption.body, window.duration)
                    subtitle_source = "caption_text" if cues else SUBTITLE_SOURCE_NONE
            if cues:
                cue_report = validate_cues(cues, window.duration)
                if cue_report.errors or cue_report.warnings:
                    clip_warnings.append(
                        "subtitle validation: " + "; ".join(cue_report.errors + cue_report.warnings)
                    )
                cues = cue_report.cues
            if cues and brief.onscreen_phrases:
                cues, branding_report = ensure_phrase_duration(
                    cues, list(brief.onscreen_phrases), window.duration
                )
                if branding_report["adjustments"] or branding_report["warnings"]:
                    clip_warnings.append(
                        "branding duration: "
                        + "; ".join(branding_report["adjustments"] + branding_report["warnings"])
                    )
            if not cues:
                clip_warnings.append("no subtitle text was available; clip rendered without subtitles")
        subtitle_record = subtitle_provenance(
            subtitle_source,
            len(cues),
            sidecar=sidecar_srt_path(asset.path).name,
        )
        creative_record = _creative_review(brief, caption, cues, subtitle_source)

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
                start=clip_start,
                duration=window.duration,
                width=target_w,
                height=target_h,
                fps=brief.export.fps,
                crf=brief.export.crf,
                preset=brief.export.preset,
                audio_bitrate=brief.export.audio_bitrate,
                cues=cues,
                logo_path=logo_path,
                subtitle_margin_v=brief.subtitle_margin_v,
                reframe=brief.export.reframe,
                logo_position=brief.logo.position,
                logo_width_fraction=brief.logo.width_fraction,
                logo_opacity=brief.logo.opacity,
                has_audio=info.has_audio,
                music_path=music_path,
                music_volume=brief.audio.music_volume,
                music_ducking=music_selection["ducking"],
                normalize_audio=(
                    brief.audio.normalize if brief.audio.normalize is not None else info.has_audio
                ),
                loop_music=brief.audio.loop_music,
                fade_out=brief.audio.fade_out,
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
                "start": clip_start,
                "end": clip_end,
                "window_duration": window.duration,
                "width": info.width,
                "height": info.height,
                "source_duration": info.duration,
                "has_audio": info.has_audio,
            },
            "selection": {
                "score": window.score,
                "reason": window.reason,
                "quality": window.quality,
                "interest": window.interest,
                "window_index": window_index,
                "variation": variation,
                "variations": variations,
            },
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
                "subtitle_source": subtitle_record["source"],
                "subtitle_provenance": subtitle_record,
                "subtitle_text": " ".join(cue.text for cue in cues),
                "subtitle_validation": cue_report.to_dict() if cue_report else None,
                "branding_duration": branding_report,
                "logo_required": brief.logo.required,
                "logo_applied": bool(render_info["logo_applied"]),
                "logo_asset": render_info["logo_asset"],
                "logo_error": logo_error,
                "logo_position": brief.logo.position,
                "music_configured": bool(brief.audio.music),
                "music_applied": bool(render_info["music_applied"]),
                "music_asset": render_info["music_asset"],
                "music_error": music_error,
                "music_selection": music_selection,
                "music_volume": brief.audio.music_volume,
                "audio_normalized": bool(render_info["normalized"]),
                "reframe": render_info.get("reframe"),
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
            "creative": creative_record,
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
        "variations": variations,
        "rendered_clips": len(metas),
        "resolution": f"{target_w}x{target_h}",
        "use_llm": use_llm,
        "selection_notes": selection_notes,
        "warnings": run_warnings,
    }
    save_state(out_dir, state)
    _review_page(settings, brief, out_dir, brief_path)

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
                "caption_quality": (meta["caption"].get("quality") or {}).get("final_score"),
                "subtitles": meta["render"]["subtitles_applied"],
                "subtitle_source": meta["render"]["subtitle_source"],
                "subtitle_note": (meta["render"].get("subtitle_provenance") or {}).get("note", ""),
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
        "variations": variations,
        "rendered_clips": len(metas),
        "report": report,
        "report_json": str(out_dir / "validation_report.json"),
        "report_md": str(out_dir / "validation_report.md"),
        "clips": clip_summaries,
        "selection_notes": selection_notes,
        "warnings": run_warnings,
        "state": {cid: entry["status"] for cid, entry in state["clips"].items()},
    }
