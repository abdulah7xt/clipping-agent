"""Command-line interface for clipping-agent (``python -m clipagent``)."""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import re
import sys
from pathlib import Path

from .brief import BriefError, CampaignBrief, load_brief
from .config import Settings, load_settings
from .evaluation import (
    build_evaluation,
    build_ratings_report,
    validate_submission,
    write_evaluation,
    write_rating_submission,
)
from .editorial_package import compare_evaluations, prepare_evaluation_package
from .editorial_ratings import (
    load_editorial_ratings,
    save_editorial_ratings,
    validate_editorial_ratings,
)
from .external_eval import (
    ExternalEvaluationError,
    load_external_evaluations,
    save_external_evaluation,
    validate_external_evaluation,
)
from .footage import discover_footage, ingest_manifest, save_manifest
from .framing_previews import build_framing_previews, ensure_framing_previews
from .frames import clip_storyboard
from .instagram import PublishError, selftest
from .intake import IntakeError, intake_campaign
from .logging_setup import setup_logging
from .media import MediaError, generate_demo_logo, generate_synthetic_footage, probe, run_command
from .onboarding import create_campaign
from .pipeline import PipelineError, run_campaign
from .platform_export import build_platform_package
from .render import RenderError
from .review import review_path, write_review_page
from .review_session import save_review_session, validate_review_session
from .select import SelectionError
from .util import utc_now
from .workflow import (
    STATUS_APPROVED,
    STATUS_EXPORTED,
    WorkflowError,
    approve_clips,
    campaign_out_dir,
    edit_clip_caption,
    export_clips,
    load_state,
    publish_campaign,
    reject_clips,
    restore_clips,
    save_state,
    sync_state_with_report,
)
from .validate import validate_campaign, write_reports


def _load(path: str) -> tuple[CampaignBrief, Path]:
    brief_path = Path(path).resolve()
    return load_brief(brief_path), brief_path


def _cli_logger(settings: Settings) -> logging.Logger:
    logger = setup_logging(settings)
    # Keep stdout clean for humans: only warnings/errors go to stderr; the
    # structured JSON log file still receives INFO and above.
    for handler in logger.handlers:
        if type(handler) is logging.StreamHandler:
            handler.setLevel(logging.ERROR)
    return logger


def _print_report(report: dict, *, include_passes: bool = False) -> None:
    status = "PASS" if report.get("valid") else "FAIL"
    summary = report.get("summary", {})
    print(
        f"Validation: {status} - {report.get('valid_clips', 0)}/{report.get('clip_count', 0)} clip(s) valid "
        f"({summary.get('passed', 0)} passed, {summary.get('failed', 0)} failed, {summary.get('warnings', 0)} warnings)"
    )
    for chk in report.get("global_checks", []):
        if chk["status"] == "pass" and not include_passes:
            continue
        print(f"  [{chk['status'].upper()}] {chk['id']}: {chk['message']}")
        if chk.get("fix"):
            print(f"      Fix: {chk['fix']}")
    for clip in report.get("clips", []):
        print(f"  {clip['clip_id']}: {'PASS' if clip.get('valid') else 'FAIL'}")
        for chk in clip.get("checks", []):
            if chk["status"] == "pass" and not include_passes:
                continue
            print(f"    [{chk['status'].upper()}] {chk['id']}: {chk['message']}")
            if chk.get("fix"):
                print(f"        Fix: {chk['fix']}")


def _cmd_doctor(settings: Settings, args: argparse.Namespace) -> int:
    print("clipping-agent configuration (secrets are never displayed):")
    for key, value in settings.public_summary().items():
        print(f"  {key}: {value}")
    print("FFmpeg:")
    if settings.ffmpeg_available():
        for label, binary in (("ffmpeg", settings.ffmpeg_bin), ("ffprobe", settings.ffprobe_bin)):
            try:
                proc = run_command([binary, "-version"], timeout=30)
                first = (proc.stdout or proc.stderr or "").splitlines()
                print(f"  {label}: {first[0] if first else 'unknown version'} [{binary}]")
            except MediaError as exc:
                print(f"  {label}: error running version check ({exc}) [{binary}]")
    else:
        print("  NOT FOUND - install FFmpeg or set FFMPEG_BIN / FFPROBE_BIN (or place it under tools/ffmpeg).")
    ready, missing = settings.instagram_ready()
    print("Instagram publishing: " + ("READY (still requires explicit per-clip approval)" if ready else "DISABLED - draft/export only"))
    for item in missing:
        print(f"  - {item}")
    print(
        "Caption LLM: gateway="
        + (settings.llm_base_url or "(off)")
        + f" model={settings.llm_model}; ollama={settings.ollama_base_url or '(off)'} model={settings.ollama_model}"
        + " (deterministic templates are used automatically if both are unavailable)"
    )
    print(
        "Subtitles: no speech-to-text engine is used; cues come from an author-supplied "
        ".srt sidecar or from the caption text (dialogue is never invented)."
    )
    return 0


def _cmd_brief_show(brief: CampaignBrief, args: argparse.Namespace) -> int:
    if args.json:
        print(json.dumps(brief.public_summary(), indent=2, ensure_ascii=False))
        return 0
    summary = brief.public_summary()
    print(f"Campaign: {brief.campaign_id} - {brief.title}")
    if brief.description:
        print(f"Description: {brief.description}")
    print(f"Aspect ratio: {brief.aspect_ratio} ({summary['resolution']})")
    print(f"Duration: {brief.duration.min_seconds:g}-{brief.duration.max_seconds:g}s; clips requested: {brief.selection.clip_count}")
    print("Mandatory phrases: " + ("; ".join(f'"{p}"' for p in brief.mandatory_phrases) or "(none)"))
    if brief.banned_phrases:
        print("Banned phrases: " + ", ".join(brief.banned_phrases))
    if brief.onscreen_phrases:
        print("Required on-screen text: " + ", ".join(brief.onscreen_phrases))
    print("Hashtags: " + (" ".join(brief.hashtags) or "(none)"))
    print("Mentions: " + (" ".join(brief.mentions) or "(none)"))
    if brief.logo.required:
        print(f"Logo: REQUIRED from {brief.logo.asset or '(logo.asset not set)'} at {brief.logo.position}")
    else:
        print("Logo: not required")
    auth = brief.footage.authorization
    print(f"Footage authorized: {'yes' if summary['footage_authorized'] else 'NO'} - {auth.rights_holder or 'rights holder not set'}")
    print(f"Allowed footage dirs: {', '.join(brief.footage.allowed_dirs) or '(none)'}")
    rules = brief.footage.usage_rules
    print(f"Footage use: {rules.intended_use}; allowed channels: {', '.join(rules.allowed_channels) or '(any)'}")
    if rules.prohibited_uses:
        print(f"Prohibited uses: {', '.join(rules.prohibited_uses)}")
    if rules.attribution:
        print(f"Required footage credit: {rules.attribution}")
    if rules.rights_valid_until:
        print(f"Footage rights valid until: {rules.rights_valid_until}")
    audience = brief.audience
    print(f"Audience geographies: {', '.join(audience.geographies) or '(not set)'}")
    print(f"Audience demographics: {', '.join(audience.demographics) or '(not set)'}")
    print(f"Audience languages: {', '.join(audience.languages) or '(not set)'}")
    print(f"Subtitles: {'on' if brief.subtitles_enabled else 'off'} | FPS: {brief.export.fps} | CRF: {brief.export.crf} | preset: {brief.export.preset}")
    return 0


def _cmd_make_demo_footage(settings: Settings, brief: CampaignBrief, brief_path: Path, args: argparse.Namespace) -> int:
    campaign_dir = brief_path.parent
    raw_dir = brief.footage.allowed_dirs[0] if brief.footage.allowed_dirs else "footage"
    footage_dir = Path(raw_dir)
    if not footage_dir.is_absolute():
        footage_dir = campaign_dir / footage_dir
    footage_dir = footage_dir.resolve()
    video_path = footage_dir / "synthetic-demo.mp4"
    if video_path.is_file() and not args.force:
        print(f"Footage already exists (use --force to regenerate): {video_path}")
    else:
        generate_synthetic_footage(settings, video_path, total_seconds=args.seconds, segment_seconds=6.0)
        print(f"Generated synthetic footage: {video_path}")

    logo_rel = brief.logo.asset or "assets/logo.png"
    logo_path = Path(logo_rel)
    if not logo_path.is_absolute():
        logo_path = campaign_dir / logo_path
    logo_path = logo_path.resolve()
    if logo_path.is_file() and not args.force:
        print(f"Logo already exists (use --force to regenerate): {logo_path}")
    else:
        generate_demo_logo(settings, logo_path)
        print(f"Generated synthetic logo: {logo_path}")
    print("Synthetic media is generated locally with FFmpeg (no third-party footage).")
    return 0


def _cmd_ingest(settings: Settings, brief: CampaignBrief, brief_path: Path) -> int:
    result = discover_footage(brief, brief_path.parent)
    out_dir = campaign_out_dir(settings, brief.campaign_id)
    manifest_path = save_manifest(out_dir / "ingest_manifest.json", ingest_manifest(brief, result))
    print(f"Ingest manifest: {manifest_path}")
    for asset in result.assets:
        print(f"  [ACCEPTED] {asset.campaign_relative} ({asset.size_bytes} bytes, sha256 {asset.sha256[:12]}...) - {asset.authorized_by}")
    for rejected in result.rejected:
        print(f"  [REJECTED] {rejected['path']}: {rejected['reason']}")
    for error in result.errors:
        print(f"  [ERROR] {error}")
    print(f"Accepted {len(result.assets)} asset(s); rejected {len(result.rejected)}; errors {len(result.errors)}.")
    return 0 if result.ok else 1


def _prompt(label: str, default: str = "") -> str:
    suffix = f" [{default}]" if default else ""
    try:
        raw = input(f"{label}{suffix}: ").strip()
    except EOFError:
        raw = ""
    return raw or default


def _split_phrases(raw: str) -> list[str]:
    return [item.strip() for item in raw.split(";") if item.strip()]


def _split_tags(raw: str) -> list[str]:
    return [item.strip() for item in re.split(r"[\s,]+", raw) if item.strip()]


def _cmd_intake(settings: Settings, args: argparse.Namespace) -> int:
    result = intake_campaign(
        settings,
        args.source,
        campaign=args.campaign,
        title=args.title,
        rights_holder=args.rights_holder,
        phrases=args.phrase,
        banned=args.banned,
        onscreen=args.onscreen,
        hashtags=args.hashtag,
        mentions=args.mention,
        allowed_channels=args.allowed_channel,
        prohibited_uses=args.prohibited_use,
        intended_use=args.intended_use,
        clips=args.clips,
        duration_min=args.duration_min,
        duration_max=args.duration_max,
        aspect_ratio=args.aspect,
        download=args.download_assets,
        yes=args.yes,
        max_assets_bytes=None if args.max_assets_gb is None else int(args.max_assets_gb * 1e9),
        force=args.force,
        use_llm=not args.no_llm,
    )
    brief: CampaignBrief = result["brief"]
    assets = result["assets"]
    extraction = result.get("extraction") or {}
    run_result = None
    if args.process:
        run_result = run_campaign(settings, brief, result["brief_path"], use_llm=not args.no_llm)
    if args.json:
        print(
            json.dumps(
                {
                    "campaign_dir": result["campaign_dir"],
                    "brief_path": result["brief_path"],
                    "brief": brief.public_summary(),
                    "source": result["source"],
                    "extraction": extraction,
                    "assets": {
                        "available": assets.get("available", 0),
                        "total_bytes": assets.get("total_bytes", 0),
                        "pending_bytes": assets.get("pending_bytes", 0),
                        "downloaded": assets.get("downloaded", []),
                        "skipped": assets.get("skipped", []),
                        "failed": assets.get("failed", []),
                    },
                    "run": (
                        {
                            "out_dir": run_result["out_dir"],
                            "rendered_clips": run_result["rendered_clips"],
                            "valid": bool(run_result["report"].get("valid")),
                            "summary": run_result["report"].get("summary"),
                        }
                        if run_result
                        else None
                    ),
                },
                indent=2,
                ensure_ascii=False,
            )
        )
        return 0 if not assets.get("failed") else 1

    source = result["source"]
    print(f"Campaign source: {source['origin']} ({source['kind']})")
    print(f"Campaign folder: {result['campaign_dir']}")
    print(f"Brief written:   {result['brief_path']}")
    if extraction.get("applied"):
        print(f"AI extraction ({extraction.get('source')}): {', '.join(extraction['applied'])}")
    elif extraction.get("warnings") and not args.no_llm:
        print(f"AI extraction: not applied ({extraction['warnings'][-1]})")
    for item in extraction.get("dropped", [])[:5]:
        print(f"  ignored extracted value: {item}")
    print(f"Campaign: {brief.campaign_id} - {brief.title}")
    print(f"Mandatory phrases: {', '.join(brief.mandatory_phrases) or '(none)'}")
    if brief.banned_phrases:
        print(f"Banned phrases: {', '.join(brief.banned_phrases)}")
    if brief.onscreen_phrases:
        print(f"Required on-screen text: {', '.join(brief.onscreen_phrases)}")
    print(f"Hashtags: {', '.join(brief.hashtags) or '(none)'} | Mentions: {', '.join(brief.mentions) or '(none)'}")
    auth = brief.footage.authorization
    print(f"Footage authorization: {'confirmed - ' + auth.rights_holder if auth.is_authorized() else 'NOT confirmed'}")
    if assets.get("available"):
        total = assets.get("total_bytes") or 0
        print(f"Assets found: {assets['available']} file(s), {total / 1e9:.2f} GB total")
        for item in assets.get("downloaded", [])[:10]:
            print(f"  downloaded: {item['path']} ({item['size']} bytes{' resumed' if item.get('resumed') else ''})")
        if len(assets.get("downloaded", [])) > 10:
            print(f"  ... and {len(assets['downloaded']) - 10} more downloaded file(s)")
        print(f"Already present (skipped): {len(assets.get('skipped', []))}")
        for item in assets.get("failed", []):
            print(f"  FAILED: {item['path']}: {item['error']}", file=sys.stderr)
        if not args.download_assets:
            print("Nothing downloaded yet. Re-run with --download-assets --rights-holder \"Your Name\" to collect them.")
    else:
        print("No downloadable assets were found at this source.")
    print("Next: review the brief, then run:")
    print(f'  python -m clipagent run "{result["brief_path"]}"')
    if run_result is not None:
        print()
        _print_run_result(run_result)
        return 0 if run_result["report"]["valid"] else 1
    return 0 if not assets.get("failed") else 1


def _cmd_new(settings: Settings, args: argparse.Namespace) -> int:
    title = (args.title or "").strip()
    footage = list(args.footage or [])
    description = args.description or ""
    phrases = list(args.phrase or [])
    hashtags = list(args.hashtag or [])
    mentions = list(args.mention or [])
    logo = args.logo
    clips = args.clips
    duration_min = args.duration_min
    duration_max = args.duration_max
    aspect = args.aspect
    rights_holder = args.rights_holder or ""
    rights_note = args.rights_note or ""
    tone = args.tone or ""

    if not title:
        if not sys.stdin.isatty():
            raise BriefError(
                'A title is required: pass --title "My Campaign" (and --footage <file-or-folder>).'
            )
        print("New clipping campaign: answer a few questions (Enter accepts the [default]).")
        while not title:
            title = _prompt("Campaign title (required)")
        if not footage:
            while not footage:
                footage = [p.strip().strip('"') for p in _prompt("Footage file or folder", "footage").split(";") if p.strip()]
        if not description:
            description = _prompt("One-line description (optional)")
        if not phrases:
            phrases = _split_phrases(_prompt("Must-appear phrase(s), separated by ';' (optional)"))
        if not hashtags:
            hashtags = _split_tags(_prompt("Required hashtags, e.g. #Launch #Sale (optional)"))
        if not mentions:
            mentions = _split_tags(_prompt("Required @mentions (optional)"))
        if not logo:
            logo = _prompt("Logo PNG/JPG path (optional, press Enter to skip)") or None
        clips = int(_prompt("How many clips", str(clips)) or clips)
        dur = _prompt("Clip length range in seconds, e.g. 5-12", f"{duration_min:g}-{duration_max:g}")
        bounds = re.findall(r"\d+(?:\.\d+)?", dur)
        if len(bounds) >= 2:
            duration_min, duration_max = float(bounds[0]), float(bounds[1])
        aspect = _prompt("Aspect ratio (9:16, 1:1, 4:5 or 16:9)", aspect) or aspect
        rights_holder = _prompt("Who owns / licensed the footage (rights holder)", rights_holder or "Campaign owner (self-supplied footage)")
    if not footage:
        raise BriefError("At least one --footage file or folder is required.")

    rules: dict = {}
    if args.intended_use:
        rules["intended_use"] = args.intended_use
    if args.allowed_channel:
        rules["allowed_channels"] = list(args.allowed_channel)
    if args.prohibited_use:
        rules["prohibited_uses"] = list(args.prohibited_use)
    if args.allowed_extension:
        rules["allowed_extensions"] = list(args.allowed_extension)
    if args.min_resolution:
        match = re.match(r"^\s*(\d+)\s*[xX:]\s*(\d+)\s*$", args.min_resolution)
        if not match:
            raise BriefError("--min-resolution must look like 1080x1920")
        rules["min_width"] = int(match.group(1))
        rules["min_height"] = int(match.group(2))
    if args.min_source_duration:
        rules["min_source_seconds"] = float(args.min_source_duration)
    if args.max_source_duration:
        rules["max_source_seconds"] = float(args.max_source_duration)
    if args.rights_valid_until:
        rules["rights_valid_until"] = args.rights_valid_until
    if args.credit:
        rules["attribution"] = args.credit

    created = create_campaign(
        settings,
        args.campaign,
        title=title,
        footage_paths=footage,
        logo_path=logo,
        description=description,
        campaign_id=args.campaign_id,
        mandatory_phrases=phrases,
        hashtags=hashtags,
        mentions=mentions,
        clips=clips,
        duration_min=duration_min,
        duration_max=duration_max,
        aspect_ratio=aspect,
        rights_holder=rights_holder,
        rights_note=rights_note,
        tone=tone,
        subtitles=not args.no_subtitles,
        usage_rules=rules or None,
        force=args.force,
    )
    brief_path = created["brief_path"]
    print(f"Created campaign folder: {created['campaign_dir']}")
    print(f"Brief written: {brief_path}")
    print(f"Footage ready: {len(created['footage_files'])} file(s) in footage/")
    if created["logo_asset"]:
        print(f"Logo ready: {created['logo_asset']}")
    else:
        print("Logo: not required (add --logo <file> later or set logo in the brief).")
    print("Next steps:")
    print("  1. python -m clipagent doctor")
    print(f'  2. python -m clipagent run "{brief_path}"')
    print(f'  3. python -m clipagent review "{brief_path}"')
    return 0


def _print_run_result(result: dict) -> None:
    variations = int(result.get("variations") or 1)
    print(
        f"Campaign {result['campaign_id']}: rendered {result['rendered_clips']} clip(s) "
        f"from {result['requested_clips']} selected window(s)"
        + (f" x {variations} variation(s)" if variations > 1 else "")
        + f" -> {result['out_dir']}"
    )
    for clip in result["clips"]:
        print(
            f"  {clip['clip_id']} [{'PASS' if clip['valid'] else 'FAIL'}] "
            f"{clip['start']:g}s-{clip['end']:g}s from {clip['source']} | {clip['resolution']}, {clip['duration']:g}s | "
            f"caption={clip['caption_source']} subtitles={'yes' if clip['subtitles'] else 'no'}"
            f" ({clip.get('subtitle_source', 'none')}) "
            f"logo={'yes' if clip['logo'] else 'no'} | status={clip['status']}"
        )
    for note in result["selection_notes"]:
        print(f"  Note: {note}")
    for warning in result["warnings"]:
        print(f"  Warning: {warning}")
    print()
    _print_report(result["report"])
    print(f"Reports: {result['report_md']} | {result['report_json']}")
    print(f"Review page: {Path(result['out_dir']) / 'review.html'}")


def _cmd_run(settings: Settings, brief: CampaignBrief, brief_path: Path, args: argparse.Namespace) -> int:
    logger = _cli_logger(settings)
    result = run_campaign(
        settings,
        brief,
        brief_path,
        clip_count=args.clips,
        use_llm=not args.no_llm,
        logger=logger,
        new_run=bool(getattr(args, "new_run", False)),
    )
    if args.json:
        print(json.dumps(result, indent=2, ensure_ascii=False, default=str))
    else:
        _print_run_result(result)
    return 0 if result["report"]["valid"] else 1


def _cmd_validate(settings: Settings, brief: CampaignBrief, brief_path: Path, args: argparse.Namespace) -> int:
    out_dir = campaign_out_dir(settings, brief.campaign_id)
    report = validate_campaign(settings, brief, brief_path.parent, out_dir)
    write_reports(out_dir, report)
    state = load_state(out_dir, brief.campaign_id)
    sync_state_with_report(out_dir, state, report, brief_path)
    if args.json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    else:
        _print_report(report)
        try:
            md_rel = (out_dir / "validation_report.md").relative_to(Path.cwd())
        except ValueError:
            md_rel = out_dir / "validation_report.md"
        print(f"Report: {md_rel}")
    return 0 if report["valid"] else 1


def _cmd_status(settings: Settings, brief: CampaignBrief, args: argparse.Namespace) -> int:
    out_dir = campaign_out_dir(settings, brief.campaign_id)
    state = load_state(out_dir, brief.campaign_id)
    report = None
    report_path = out_dir / "validation_report.json"
    if report_path.is_file():
        try:
            report = json.loads(report_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            report = None
    if args.json:
        print(
            json.dumps(
                {
                    "campaign_id": brief.campaign_id,
                    "out_dir": str(out_dir),
                    "state": state,
                    "validation": {
                        "valid": report.get("valid"),
                        "valid_clips": report.get("valid_clips"),
                        "clip_count": report.get("clip_count"),
                        "summary": report.get("summary"),
                    }
                    if report
                    else None,
                },
                indent=2,
                ensure_ascii=False,
            )
        )
        return 0
    print(f"Campaign: {brief.campaign_id} - {brief.title}")
    print(f"Output: {out_dir}")
    if report:
        print(f"Validation report: {'PASS' if report.get('valid') else 'FAIL'} ({report.get('valid_clips', 0)}/{report.get('clip_count', 0)} clips valid)")
    else:
        print("Validation report: not generated yet")
    if not state.get("clips"):
        print("No clips yet. Run: python -m clipagent run <brief>")
        return 0
    for clip_id, entry in state["clips"].items():
        validation = entry.get("validation") or {}
        line = f"  {clip_id}: {entry.get('status', 'unknown')} (validation: {'pass' if validation.get('valid') else 'fail'}, failures {validation.get('failures', '?')})"
        approval = entry.get("approval") or {}
        if approval:
            line += f" | approved by {approval.get('by')} at {approval.get('at')}"
        rejection = entry.get("rejection") or {}
        if rejection and entry.get("status") == "rejected":
            line += f" | rejected by {rejection.get('by')} at {rejection.get('at')}: {rejection.get('reason')}"
        last_edit = entry.get("last_edit") or {}
        if last_edit:
            line += f" | caption edited by {last_edit.get('by')} at {last_edit.get('at')}"
        publish = entry.get("publish") or {}
        if publish.get("media_id"):
            line += f" | media_id {publish['media_id']}"
        if publish.get("error"):
            line += f" | last publish error: {publish['error']}"
        print(line)
    export_info = next((e.get("export") for e in state["clips"].values() if e.get("export")), None)
    if export_info:
        print(f"Last export: {export_info.get('zip')}")
    if review_path(out_dir).is_file():
        print(f"Review page: {review_path(out_dir)}")
    return 0


def _load_report(out_dir: Path) -> dict:
    path = out_dir / "validation_report.json"
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _refresh_review_page(settings: Settings, brief: CampaignBrief, brief_path: Path, out_dir: Path) -> Path:
    """Regenerate review.html so newly stored records are visible without a separate command."""
    try:
        return write_review_page(settings, brief, out_dir, brief_arg=str(brief_path))
    except OSError as exc:
        raise WorkflowError(f"Saved locally, but could not refresh review.html: {exc}") from exc


def _cmd_review(settings: Settings, brief: CampaignBrief, brief_path: Path, args: argparse.Namespace) -> int:
    out_dir = campaign_out_dir(settings, brief.campaign_id)
    state = load_state(out_dir, brief.campaign_id)
    if getattr(args, "framing_previews", False) or getattr(args, "force_previews", False):
        try:
            package = ensure_framing_previews(
                settings, brief, force=bool(getattr(args, "force_previews", False))
            )
        except (OSError, ValueError, MediaError, RenderError) as exc:
            raise WorkflowError(f"Framing previews failed: {exc}") from exc
        print(f"Framing previews: {package}")
    page = write_review_page(settings, brief, out_dir, state=state, brief_arg=str(brief_path))
    report = _load_report(out_dir)
    clips_payload: list[dict] = []
    for clip_id, entry in state.get("clips", {}).items():
        meta_path = out_dir / "clips" / clip_id / "clip.json"
        meta: dict = {}
        if meta_path.is_file():
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                meta = {}
        clip_report = next((c for c in report.get("clips", []) if c.get("clip_id") == clip_id), {})
        checks = clip_report.get("checks", []) if isinstance(clip_report, dict) else []
        clips_payload.append(
            {
                "clip_id": clip_id,
                "status": entry.get("status"),
                "rejection": entry.get("rejection"),
                "caption": (meta.get("caption") or {}).get("text", ""),
                "caption_source": (meta.get("caption") or {}).get("source"),
                "caption_quality": (meta.get("caption") or {}).get("quality", {}),
                "source": meta.get("source") or {},
                "render": meta.get("render") or {},
                "checks": checks,
                "valid": bool(clip_report.get("valid")) if clip_report else None,
            }
        )
    if args.json:
        print(
            json.dumps(
                {
                    "campaign_id": brief.campaign_id,
                    "out_dir": str(out_dir),
                    "review_page": str(page),
                    "clips": clips_payload,
                },
                indent=2,
                ensure_ascii=False,
            )
        )
        return 0

    print(f"Review for {brief.campaign_id} - {brief.title}")
    print(f"Review page (open in a browser): {page}")
    if not clips_payload:
        print("No clips yet. Run: python -m clipagent run <brief>")
        return 0
    summary = report.get("summary") or {}
    print(
        f"Validation: {'PASS' if report.get('valid') else 'FAIL'} - "
        f"{summary.get('passed', 0)} passed, {summary.get('failed', 0)} failed, {summary.get('warnings', 0)} warnings"
    )
    for item in clips_payload:
        clip_id = item["clip_id"]
        source = item["source"]
        caption = item["caption"]
        render = item["render"]
        print(
            f"\n{clip_id} [{item['status']}] {float(source.get('start', 0)):g}s-{float(source.get('end', 0)):g}s "
            f"from {source.get('campaign_relative', '?')}"
        )
        print(f"  Video: {out_dir / 'clips' / clip_id / 'clip.mp4'}")
        print(f"  Caption source: {item['caption_source']}")
        for line in str(caption).splitlines():
            print(f"    {line}")
        provenance = render.get("subtitle_provenance") or {}
        if provenance.get("note"):
            print(f"  Subtitles: {provenance['note']}")
        if item.get("rejection") and item["status"] == "rejected":
            rejection = item["rejection"]
            print(f"  Rejected by {rejection.get('by')} at {rejection.get('at')}: {rejection.get('reason')}")
        failures = [chk for chk in item["checks"] if chk.get("status") == "fail"]
        warnings = [chk for chk in item["checks"] if chk.get("status") == "warn"]
        for chk in failures:
            print(f"  [FAIL] {chk.get('id')}: {chk.get('message')}")
            if chk.get("fix"):
                print(f"         Fix: {chk['fix']}")
        for chk in warnings:
            print(f"  [WARN] {chk.get('id')}: {chk.get('message')}")
        if item["status"] == "rejected":
            print(f'  Restore: python -m clipagent restore "{brief_path}" --clip {clip_id}')
        print(f'  Edit caption: python -m clipagent caption "{brief_path}" --clip {clip_id} --text "..."')
        print(f'  Approve: python -m clipagent approve "{brief_path}" --clip {clip_id} --by "Your Name"')
        print(f'  Reject: python -m clipagent reject "{brief_path}" --clip {clip_id} --reason "What to change"')
    print("\nReviewing never publishes anything. Approve or reject each clip explicitly, then export.")
    return 0


def _cmd_caption(settings: Settings, brief: CampaignBrief, brief_path: Path, args: argparse.Namespace) -> int:
    from .brief import BriefError as _BriefError

    if (args.text is None) == (args.file is None):
        print("Specify exactly one of --text or --file.", file=sys.stderr)
        return 2
    if args.text is not None:
        raw_text = args.text
    else:
        path = Path(args.file)
        if not path.is_file():
            raise _BriefError(f"Caption file not found: {path}")
        raw_text = path.read_text(encoding="utf-8-sig")
    result = edit_clip_caption(
        settings,
        brief,
        brief_path,
        args.clip,
        raw_text,
        exact=args.exact,
        edited_by=args.by,
    )
    print(f"Updated caption for {result['clip_id']} (status: {result['status']}). Clip re-rendered and re-validated.")
    print("Caption:")
    for line in result["caption"]["text"].splitlines():
        print("  " + line)
    for warning in result["caption"].get("warnings") or []:
        print(f"  Note: {warning}")
    if result.get("invalidated_export"):
        print("Previous draft export package was removed because it contained this clip.")
    if not result["valid"]:
        print("Validation FAILED for this clip. Fix these before approving:")
        for chk in result["failures"]:
            print(f"  [FAIL] {chk.get('id')}: {chk.get('message')}")
            if chk.get("fix"):
                print(f"         Fix: {chk['fix']}")
        return 1
    print("Validation PASSED for this clip. It is ready for approval.")
    print("Nothing has been published.")
    return 0


def _cmd_reject(settings: Settings, brief: CampaignBrief, brief_path: Path, args: argparse.Namespace) -> int:
    if not args.all and not args.clip:
        print("Specify --clip <clip-id> (repeatable) or --all.", file=sys.stderr)
        return 2
    result = reject_clips(
        settings,
        brief,
        brief_path,
        None if args.all else args.clip,
        reason=args.reason,
        rejected_by=args.by,
    )
    if result["rejected"]:
        print("Rejected: " + ", ".join(result["rejected"]))
    if result["already_rejected"]:
        print("Already rejected: " + ", ".join(result["already_rejected"]))
    if result["skipped_published"]:
        print("Skipped (already published, cannot reject): " + ", ".join(result["skipped_published"]))
    if result["invalidated_export"]:
        print("Previous draft export package was removed; other exported clips are back to 'approved'.")
    if not result["rejected"] and not result["already_rejected"] and not result["skipped_published"]:
        print("Nothing was rejected.")
    print("Rejected clips are excluded from approval, export and publishing until restored.")
    return 0


def _cmd_restore(settings: Settings, brief: CampaignBrief, brief_path: Path, args: argparse.Namespace) -> int:
    if not args.all and not args.clip:
        print("Specify --clip <clip-id> (repeatable) or --all.", file=sys.stderr)
        return 2
    result = restore_clips(settings, brief, brief_path, None if args.all else args.clip)
    for clip_id in result["restored"]:
        print(f"Restored {clip_id} -> {result['statuses'].get(clip_id)}")
    if result["not_rejected"]:
        print("Not rejected (skipped): " + ", ".join(result["not_rejected"]))
    if not result["restored"]:
        print("No rejected clips were restored.")
    print("Restored clips must pass validation before they can be approved.")
    return 0


def _cmd_approve(settings: Settings, brief: CampaignBrief, brief_path: Path, args: argparse.Namespace) -> int:
    if not args.all and not args.clip:
        print("Specify --clip <clip-id> (repeatable) or --all.", file=sys.stderr)
        return 2
    clip_ids = None if args.all else args.clip
    result = approve_clips(
        settings,
        brief,
        brief_path,
        clip_ids,
        approved_by=args.by,
        accept_quality_review=args.accept_quality_review,
    )
    if result["approved"]:
        print("Approved: " + ", ".join(result["approved"]))
    if result.get("acknowledged"):
        print("Quality REVISE acknowledged for: " + ", ".join(result["acknowledged"]))
    if result["already_approved"]:
        print("Already approved: " + ", ".join(result["already_approved"]))
    if result["already_published"]:
        print("Already published (skipped): " + ", ".join(result["already_published"]))
    if not result["approved"]:
        print("No new clips were approved.")
    print("Approval is explicit and per clip. Nothing has been published.")
    return 0


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _platform_targets(state: dict, clip_ids: list[str]) -> list[str]:
    if clip_ids:
        targets = list(dict.fromkeys(clip_ids))
        unknown = [clip_id for clip_id in targets if clip_id not in state.get("clips", {})]
        if unknown:
            raise WorkflowError("Unknown clip id(s): " + ", ".join(unknown))
    else:
        targets = [
            clip_id
            for clip_id, entry in state.get("clips", {}).items()
            if entry.get("status") in {STATUS_APPROVED, STATUS_EXPORTED}
        ]
        if not targets:
            raise WorkflowError(
                "No approved clips to package. Approve validated clips first: "
                "python -m clipagent approve <brief> --all"
            )
    for clip_id in targets:
        status = state["clips"][clip_id].get("status")
        if status not in {STATUS_APPROVED, STATUS_EXPORTED}:
            raise WorkflowError(
                f"{clip_id}: status is {status!r} but must be approved or exported before platform export."
            )
    return targets


def _require_platform_readiness(out_dir: Path, state: dict, clip_id: str) -> None:
    report_path = out_dir / "validation_report.json"
    if not report_path.is_file():
        raise WorkflowError(f"{clip_id}: no validation report; run: python -m clipagent validate <brief>")
    report = json.loads(report_path.read_text(encoding="utf-8"))
    clip = next((item for item in report.get("clips", []) if item.get("clip_id") == clip_id), None)
    if clip is None:
        raise WorkflowError(f"{clip_id}: not present in validation_report.json")
    media_path = out_dir / "clips" / clip_id / "clip.mp4"
    if not media_path.is_file():
        raise WorkflowError(f"{clip_id}: rendered clip is missing ({media_path})")
    report_hash = clip.get("clip_sha256")
    if not isinstance(report_hash, str) or not report_hash.strip():
        raise WorkflowError(
            f"{clip_id}: validation report is not bound to current media (missing clip_sha256); "
            "re-run: python -m clipagent validate <brief>"
        )
    current_hash = _sha256_file(media_path)
    if current_hash.lower() != report_hash.strip().lower():
        raise WorkflowError(
            f"{clip_id}: rendered clip changed since validation (media sha256 mismatch: "
            f"report {report_hash.strip()[:12]}... vs current {current_hash[:12]}...). "
            "Refusing platform export; re-run validate and review/re-approve."
        )
    failures = [check.get("id") for check in clip.get("checks", []) if check.get("status") == "fail"]
    if failures or not clip.get("valid"):
        raise WorkflowError(f"{clip_id}: blocked by validation ({', '.join(failures) or 'invalid'})")
    quality = next((check for check in clip.get("checks", []) if check.get("id") == "quality.assessment"), {})
    decision = (quality.get("details") or {}).get("decision")
    if not quality or decision not in {"READY_FOR_HUMAN_REVIEW", "REVISE", "REJECT"}:
        raise WorkflowError(
            f"{clip_id}: no valid quality assessment is recorded ({decision!r}). "
            "Run: python -m clipagent validate <brief> (technical validation alone is not enough)."
        )
    if decision == "REJECT":
        raise WorkflowError(f"{clip_id}: quality assessment is REJECT; platform export is blocked")
    if decision == "REVISE":
        approval = state["clips"][clip_id].get("approval") or {}
        acknowledgement = approval.get("quality_acknowledgement") or {}
        if not acknowledgement.get("decision"):
            raise WorkflowError(
                f"{clip_id}: quality assessment is REVISE and was not acknowledged. "
                f"Re-approve explicitly: python -m clipagent approve <brief> --clip {clip_id} --accept-quality-review"
            )


def _cmd_platform_export(
    settings: Settings, brief: CampaignBrief, brief_path: Path, args: argparse.Namespace
) -> int:
    out_dir = campaign_out_dir(settings, brief.campaign_id)
    state = load_state(out_dir, brief.campaign_id)
    targets = _platform_targets(state, args.clip)
    records: dict[str, dict] = {}
    for clip_id in targets:
        _require_platform_readiness(out_dir, state, clip_id)
        clip_dir = out_dir / "clips" / clip_id
        clip_path = clip_dir / "clip.mp4"
        if not clip_path.is_file():
            raise WorkflowError(f"{clip_id}: rendered clip is missing ({clip_path})")
        meta = json.loads((clip_dir / "clip.json").read_text(encoding="utf-8"))
        info = probe(settings, clip_path)
        package_dir = out_dir / "platform-drafts" / clip_id
        if package_dir.exists():
            raise WorkflowError(
                f"{package_dir} already exists; refusing to overwrite existing platform drafts"
            )
        result = build_platform_package(
            clip_path,
            package_dir,
            media={
                "width": info.width,
                "height": info.height,
                "duration": info.duration,
                "extension": clip_path.suffix,
                "video_codec": info.video_codec,
                "audio_codec": info.audio_codec or "aac",
                "has_audio": info.has_audio,
            },
            caption=str((meta.get("caption") or {}).get("text") or ""),
            title=brief.title,
            hashtags=len(brief.hashtags),
            margin_fraction=brief.subtitle_margin_v,
            campaign_channels=tuple(brief.footage.usage_rules.allowed_channels),
        )
        record = {
            "package_dir": str(result.package_dir),
            "manifest": str(result.manifest_path),
            "manifest_sha256": _sha256_file(result.manifest_path),
            "master_sha256": _sha256_file(clip_path),
            "overall": result.overall,
            "platforms": {key: item.decision for key, item in result.decisions.items()},
            "approval": state["clips"][clip_id].get("approval") or {},
            "published": False,
        }
        records[clip_id] = record
        state["clips"][clip_id]["platform_export"] = record
        print(f"{clip_id}: {result.overall} -> {record['package_dir']}")
    summary = {
        "campaign_id": brief.campaign_id,
        "brief": str(brief_path),
        "generated_at": utc_now(),
        "clips": records,
        "published": False,
        "note": "Draft platform packages only. Nothing was uploaded or published.",
    }
    (out_dir / "platform-export.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    save_state(out_dir, state)
    print(f"Platform drafts: {out_dir / 'platform-drafts'}")
    print(f"Summary: {out_dir / 'platform-export.json'}")
    print("Nothing has been uploaded or published.")
    return 0


def _cmd_evaluate(settings: Settings, brief: CampaignBrief, args: argparse.Namespace) -> int:
    out_dir = campaign_out_dir(settings, brief.campaign_id)
    if not (out_dir / "selection.json").is_file():
        raise WorkflowError("No selection.json found. Run the pipeline first: python -m clipagent run <brief>")
    artifact = build_evaluation(out_dir, brief, top_n=max(1, int(args.top)))
    try:
        json_path, md_path = write_evaluation(out_dir, artifact)
    except FileExistsError as exc:
        raise WorkflowError(str(exc)) from exc
    print(f"Rating sheet: {md_path}")
    print(f"Machine-readable: {json_path}")
    print(f"{artifact['candidate_count']} candidate(s) shortlisted. No ratings were invented and no approval record was changed.")
    return 0


def _cmd_import_evaluation(
    settings: Settings, brief: CampaignBrief, brief_path: Path, args: argparse.Namespace
) -> int:
    out_dir = campaign_out_dir(settings, brief.campaign_id)
    known = _current_media_inventory(settings, out_dir)
    if not known:
        raise WorkflowError("No rendered clips found; run the pipeline first.")
    try:
        payload = json.loads(Path(args.file).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise WorkflowError(f"Could not read evaluation report: {exc}") from exc
    errors = validate_external_evaluation(payload, known_clips=known)
    if errors:
        raise WorkflowError("Invalid external evaluation:\n- " + "\n- ".join(errors))
    try:
        path = save_external_evaluation(out_dir, payload)
    except OSError as exc:
        raise WorkflowError(f"Could not save evaluation report: {exc}") from exc
    page = _refresh_review_page(settings, brief, brief_path, out_dir)
    print(f"Imported third-party evaluation: {path}")
    print(f"Review page refreshed: {page}")
    print("This is an opinion, not ground truth. It did not change approval, quality or publishing state.")
    return 0


def _cmd_prepare_evaluation(
    settings: Settings, brief: CampaignBrief, brief_path: Path, args: argparse.Namespace
) -> int:
    try:
        package = prepare_evaluation_package(
            settings, brief, clip_ids=args.clip or None, root=args.out_root
        )
    except (OSError, ValueError) as exc:
        raise WorkflowError(str(exc)) from exc
    out_dir = campaign_out_dir(settings, brief.campaign_id)
    page = _refresh_review_page(settings, brief, brief_path, out_dir)
    print(f"Evaluation package: {package}")
    print(f"Review page refreshed: {page}")
    print("Nothing was uploaded or evaluated. Open README.md inside the package for the manual workflow.")
    return 0


def _cmd_compare_evaluations(
    settings: Settings, brief: CampaignBrief, brief_path: Path, args: argparse.Namespace
) -> int:
    try:
        first = json.loads(Path(args.first).read_text(encoding="utf-8"))
        second = json.loads(Path(args.second).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise WorkflowError(f"Could not read evaluation reports: {exc}") from exc
    out_dir = campaign_out_dir(settings, brief.campaign_id)
    current = _current_media_inventory(settings, out_dir)
    try:
        result = compare_evaluations(first, second, current_clips=current)
    except ValueError as exc:
        raise WorkflowError(f"Cannot compare evaluations: {exc}") from exc
    folder = out_dir / "external-evaluations" / "comparisons"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{result['clip_id']}-{utc_now().replace(':', '').replace('-', '')}-comparison.json"
    if path.exists():
        raise WorkflowError(f"refusing to overwrite existing comparison: {path}")
    try:
        path.write_text(json.dumps(result, indent=2), encoding="utf-8")
    except OSError as exc:
        raise WorkflowError(f"Could not save comparison: {exc}") from exc
    page = _refresh_review_page(settings, brief, brief_path, out_dir)
    print(f"Comparison saved: {path}")
    print(f"Review page refreshed: {page}")
    print(f"Verdicts: {result['verdicts']} | agreement: {result['verdict_agreement']} | conflict: {result['verdict_conflict']}")
    print("This is a comparison of opinions only; it does not change approval or publishing state.")
    return 0


def _cmd_storyboard(settings: Settings, brief: CampaignBrief, args: argparse.Namespace) -> int:
    out_dir = campaign_out_dir(settings, brief.campaign_id)
    state = load_state(out_dir, brief.campaign_id)
    selection_path = out_dir / "selection.json"
    selection = json.loads(selection_path.read_text(encoding="utf-8")) if selection_path.is_file() else {}
    cuts_by_clip = {
        item.get("clip_id"): item.get("scene_cuts_in_source") or []
        for item in selection.get("selections") or []
    }
    targets = args.clip or list(state.get("clips") or {})
    if not targets:
        raise WorkflowError("No clips found. Run the pipeline first: python -m clipagent run <brief>")
    built = 0
    for clip_id in targets:
        clip_dir = out_dir / "clips" / clip_id
        clip_path = clip_dir / "clip.mp4"
        if not clip_path.is_file():
            print(f"{clip_id}: skipped (missing clip.mp4)")
            continue
        target = out_dir / "storyboards" / clip_id
        if target.exists():
            print(f"{clip_id}: storyboard already exists, not overwritten: {target}")
            continue
        meta_path = clip_dir / "clip.json"
        meta = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.is_file() else {}
        source_start = float((meta.get("source") or {}).get("start") or 0.0)
        try:
            payload = clip_storyboard(
                settings,
                clip_path,
                target,
                source_start=source_start,
                max_frames=12,
                scene_cuts=cuts_by_clip.get(clip_id),
            )
        except (MediaError, ValueError, FileExistsError) as exc:
            print(f"{clip_id}: storyboard failed: {exc}")
            continue
        built += 1
        print(f"{clip_id}: {len(payload['clip_relative_timestamps'])} frames -> {target}")
    print("Storyboards are extracted visual evidence, not semantic understanding.")
    return 0 if built else 1


def _cmd_framing_previews(
    settings: Settings, brief: CampaignBrief, brief_path: Path, args: argparse.Namespace
) -> int:
    try:
        if args.force:
            package = build_framing_previews(
                settings, brief, clip_ids=args.clip or None, root=args.out_root
            )
        else:
            package = ensure_framing_previews(
                settings, brief, clip_ids=args.clip or None, root=args.out_root
            )
    except (OSError, ValueError, MediaError, RenderError) as exc:
        raise WorkflowError(str(exc)) from exc
    out_dir = campaign_out_dir(settings, brief.campaign_id)
    page = _refresh_review_page(settings, brief, brief_path, out_dir)
    print(f"Framing previews: {package}")
    print(f"Review page refreshed: {page}")
    print("Comparative drafts only - the reviewed clips were not replaced.")
    return 0


def _hash_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _current_media_inventory(settings: Settings, out_dir: Path) -> dict[str, dict]:
    current: dict[str, dict] = {}
    for clip_json in sorted((out_dir / "clips").glob("*/clip.json")):
        media_path = clip_json.parent / "clip.mp4"
        if not media_path.is_file():
            continue
        try:
            meta = json.loads(clip_json.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            meta = {}
        if not isinstance(meta, dict):
            meta = {}
        media_meta = meta.get("media") if isinstance(meta.get("media"), dict) else {}
        try:
            duration = float(media_meta.get("duration") or 0.0)
        except (TypeError, ValueError):
            duration = 0.0
        if duration < 0 or duration == float("inf") or duration != duration:
            duration = 0.0
        try:
            probed = probe(settings, media_path).duration
            if probed > 0:
                duration = float(probed)
        except (MediaError, OSError, ValueError):
            pass
        current[clip_json.parent.name] = {
            "sha256": _hash_file(media_path),
            "duration": duration,
        }
    return current


def _cmd_record_editorial_ratings(
    settings: Settings, brief: CampaignBrief, brief_path: Path, args: argparse.Namespace
) -> int:
    out_dir = campaign_out_dir(settings, brief.campaign_id)
    current = _current_media_inventory(settings, out_dir)
    if not current:
        raise WorkflowError("No rendered clips found; run the pipeline first.")
    try:
        payload = json.loads(Path(args.file).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise WorkflowError(f"Could not read editorial rating artifact: {exc}") from exc
    errors = validate_editorial_ratings(payload, campaign_id=brief.campaign_id, current_clips=current)
    if errors:
        raise WorkflowError("Invalid editorial ratings:\n- " + "\n- ".join(errors))
    try:
        path = save_editorial_ratings(out_dir, payload)
    except OSError as exc:
        raise WorkflowError(f"Could not save editorial ratings: {exc}") from exc
    page = _refresh_review_page(settings, brief, brief_path, out_dir)
    print(f"Editorial ratings saved: {path}")
    print(f"Review page refreshed: {page}")
    print("Human ratings only; approval, selection weights and publishing state were not changed.")
    return 0


def _cmd_record_review(settings: Settings, brief: CampaignBrief, brief_path: Path, args: argparse.Namespace) -> int:
    out_dir = campaign_out_dir(settings, brief.campaign_id)
    current: dict[str, dict] = {}
    for clip_json in sorted((out_dir / "clips").glob("*/clip.json")):
        media_path = clip_json.parent / "clip.mp4"
        if media_path.is_file():
            current[clip_json.parent.name] = {"sha256": _hash_file(media_path)}
    if not current:
        raise WorkflowError("No rendered clips found; run the pipeline first.")
    try:
        payload = json.loads(Path(args.file).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise WorkflowError(f"Could not read review session: {exc}") from exc
    errors = validate_review_session(payload, campaign_id=brief.campaign_id, current_clips=current)
    if errors:
        raise WorkflowError("Invalid review session:\n- " + "\n- ".join(errors))
    try:
        path = save_review_session(out_dir, payload)
    except OSError as exc:
        raise WorkflowError(f"Could not save review session: {exc}") from exc
    page = _refresh_review_page(settings, brief, brief_path, out_dir)
    print(f"Review session saved: {path}")
    print(f"Review page refreshed: {page}")
    print("This is a review record only; approval and publishing state were not changed.")
    return 0


def _cmd_record_ratings(settings: Settings, brief: CampaignBrief, args: argparse.Namespace) -> int:
    out_dir = campaign_out_dir(settings, brief.campaign_id)
    sheet_path = out_dir / "evaluation" / "rating-sheet.json"
    if not sheet_path.is_file():
        raise WorkflowError(
            f"No rating sheet found at {sheet_path}. Run: python -m clipagent evaluate <brief>"
        )
    try:
        sheet = json.loads(sheet_path.read_text(encoding="utf-8"))
        submission = json.loads(Path(args.file).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise WorkflowError(f"Could not read rating files: {exc}") from exc
    result = validate_submission(sheet, submission)
    if not result["ok"]:
        raise WorkflowError("Invalid rating submission:\n- " + "\n- ".join(result["errors"]))
    report = build_ratings_report(sheet, result["validated"])
    json_path, md_path = write_rating_submission(out_dir, report)
    print(f"Recorded ratings for {report['sample_size']}/{report['candidate_count']} candidate(s).")
    print(f"Submission: {json_path}")
    print(f"Report: {md_path}")
    print("Selection weights were not changed.")
    return 0


def _cmd_export(settings: Settings, brief: CampaignBrief, args: argparse.Namespace) -> int:
    out_dir = campaign_out_dir(settings, brief.campaign_id)
    state = load_state(out_dir, brief.campaign_id)
    clip_ids = args.clip or None
    result = export_clips(settings, brief, out_dir, state, clip_ids=clip_ids, overwrite=args.overwrite_export)
    print(f"Exported {len(result['clips'])} clip(s): {', '.join(result['clips'])}")
    print(f"Package folder: {result['export_dir']}")
    print(f"Zip archive:    {result['zip_path']}")
    print("Nothing has been published. See README.txt inside the package for manual posting steps.")
    return 0


def _cmd_publish(settings: Settings, brief: CampaignBrief, args: argparse.Namespace) -> int:
    logger = _cli_logger(settings)
    out_dir = campaign_out_dir(settings, brief.campaign_id)
    state = load_state(out_dir, brief.campaign_id)
    clip_ids = args.clip or None
    result = publish_campaign(
        settings, brief, out_dir, state, clip_ids=clip_ids, dry_run=args.dry_run, logger=logger
    )
    if result["mode"] == "export_fallback":
        print("Publishing was NOT executed. A draft export package was created instead.")
        print("Reason: " + result["reason_text"])
        exported = result["export"]
        print(f"Exported clip(s): {', '.join(exported['clips'])}")
        print(f"Package folder: {exported['export_dir']}")
        print(f"Zip archive:    {exported['zip_path']}")
        return 0
    for item in result["published"]:
        print(f"Published {item['clip_id']} -> media_id {item['media_id']} ({item['video_url']})")
    for item in result["skipped"]:
        print(f"Skipped {item['clip_id']}: {item['reason']} (media_id {item.get('media_id')})")
    for item in result["failed"]:
        print(f"FAILED {item['clip_id']}: {item['error']}", file=sys.stderr)
    if not result["published"] and not result["skipped"] and not result["failed"]:
        print("Nothing to publish.")
    return 0 if not result["failed"] else 1


def _cmd_ig_selftest(settings: Settings, args: argparse.Namespace) -> int:
    try:
        result = selftest(settings)
    except PublishError as exc:
        print(f"Instagram selftest FAILED: {exc}", file=sys.stderr)
        return 1
    print(("PASS: " if result["ok"] else "FAIL: ") + result["message"])
    ready, missing = settings.instagram_ready()
    if not ready:
        print("Publishing prerequisites still missing:")
        for item in missing:
            print(f"  - {item}")
    return 0 if result["ok"] else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m clipagent",
        description="Campaign-driven short-form video clipping agent with safe Instagram draft export.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("doctor", help="Show resolved configuration, FFmpeg status and publishing readiness.")

    p_new = sub.add_parser(
        "new",
        help="Beginner flow: create a campaign folder, copy footage/logo and write brief.yaml.",
    )
    p_new.add_argument("campaign", help="Campaign folder: a name (created under campaigns/) or a path")
    p_new.add_argument("--title", default="", help="Campaign title (prompted interactively if omitted)")
    p_new.add_argument("--footage", action="append", default=[], help="Footage file or folder (repeatable)")
    p_new.add_argument("--logo", default=None, help="Optional logo image file")
    p_new.add_argument("--description", default="", help="One-line campaign description")
    p_new.add_argument("--campaign-id", default=None, help="Override the campaign id (default: slug of title)")
    p_new.add_argument("--phrase", action="append", default=[], help="Mandatory phrase for captions (repeatable)")
    p_new.add_argument("--hashtag", action="append", default=[], help="Required hashtag (repeatable)")
    p_new.add_argument("--mention", action="append", default=[], help="Required @mention (repeatable)")
    p_new.add_argument("--clips", type=int, default=2, help="How many clips to produce")
    p_new.add_argument("--duration-min", type=float, default=5.0, help="Minimum clip duration in seconds")
    p_new.add_argument("--duration-max", type=float, default=12.0, help="Maximum clip duration in seconds")
    p_new.add_argument("--aspect", default="9:16", help="Aspect ratio: 9:16, 1:1, 4:5 or 16:9")
    p_new.add_argument("--rights-holder", default="", help="Who owns/licensed the footage")
    p_new.add_argument("--rights-note", default="", help="Authorization note recorded in the brief")
    p_new.add_argument("--tone", default="", help="Caption tone, e.g. 'warm and concise'")
    p_new.add_argument("--no-subtitles", action="store_true", help="Render without burned-in subtitles")
    p_new.add_argument("--intended-use", default="", help="Footage intended use, e.g. instagram-reels")
    p_new.add_argument("--allowed-channel", action="append", default=[], help="Allowed channel (repeatable)")
    p_new.add_argument("--prohibited-use", action="append", default=[], help="Prohibited use term (repeatable)")
    p_new.add_argument("--allowed-extension", action="append", default=[], help="Allowed source file type, e.g. .mp4")
    p_new.add_argument("--min-resolution", default="", help="Minimum source resolution, e.g. 1080x1920")
    p_new.add_argument("--min-source-duration", type=float, default=0.0, help="Minimum source duration in seconds")
    p_new.add_argument("--max-source-duration", type=float, default=None, help="Maximum source duration in seconds")
    p_new.add_argument("--rights-valid-until", default="", help="Rights expiry date (YYYY-MM-DD)")
    p_new.add_argument("--credit", default="", help="Footage credit that must appear in captions")
    p_new.add_argument("--force", action="store_true", help="Overwrite an existing brief.yaml")

    p_intake = sub.add_parser(
        "intake",
        help="Beginner flow: read a campaign URL/file (web, Google Docs, PDF, BloxClips) into a brief and optionally collect its official assets.",
    )
    p_intake.add_argument("source", help="Campaign URL or local file (.txt/.md/.yaml/.json/.html/.pdf)")
    p_intake.add_argument("--campaign", default=None, help="Campaign folder name (default: slug of the title)")
    p_intake.add_argument("--title", default=None, help="Campaign title (default: first heading or URL name)")
    p_intake.add_argument("--rights-holder", default="", help="Who owns/licensed the footage (confirms authorization)")
    p_intake.add_argument("--phrase", action="append", default=[], help="Extra mandatory phrase (repeatable)")
    p_intake.add_argument("--banned", action="append", default=[], help="Extra banned phrase (repeatable)")
    p_intake.add_argument("--onscreen", action="append", default=[], help="Extra required on-screen text (repeatable)")
    p_intake.add_argument("--hashtag", action="append", default=[], help="Extra required hashtag (repeatable)")
    p_intake.add_argument("--mention", action="append", default=[], help="Extra required mention (repeatable)")
    p_intake.add_argument("--allowed-channel", action="append", default=[], help="Allowed channel (repeatable)")
    p_intake.add_argument("--prohibited-use", action="append", default=[], help="Prohibited use (repeatable)")
    p_intake.add_argument("--intended-use", default=None, help="Intended use, e.g. instagram-reels")
    p_intake.add_argument("--clips", type=int, default=None, help="How many clips to produce")
    p_intake.add_argument("--duration-min", type=float, default=None, help="Minimum clip duration in seconds")
    p_intake.add_argument("--duration-max", type=float, default=None, help="Maximum clip duration in seconds")
    p_intake.add_argument("--aspect", default=None, help="Aspect ratio: 9:16, 1:1, 4:5 or 16:9")
    p_intake.add_argument("--download-assets", action="store_true", help="Download the official assets the source lists")
    p_intake.add_argument("--yes", action="store_true", help="Confirm downloads above the size limit")
    p_intake.add_argument("--max-assets-gb", type=float, default=2.0, help="Ask before downloading more than this (default 2)")
    p_intake.add_argument("--force", action="store_true", help="Overwrite an existing brief.yaml")
    p_intake.add_argument("--no-llm", action="store_true", help="Skip AI extraction and caption generation")
    p_intake.add_argument(
        "--process",
        action="store_true",
        help="Immediately ingest the footage and render/validate clips after intake",
    )
    p_intake.add_argument("--json", action="store_true")

    p_brief = sub.add_parser("brief", help="Inspect campaign briefs.")
    brief_sub = p_brief.add_subparsers(dest="brief_command", required=True)
    p_show = brief_sub.add_parser("show", help="Parse and display a YAML/JSON brief.")
    p_show.add_argument("brief")
    p_show.add_argument("--json", action="store_true")

    p_demo = sub.add_parser("make-demo-footage", help="Generate synthetic test footage and logo for a brief.")
    p_demo.add_argument("brief")
    p_demo.add_argument("--seconds", type=float, default=36.0)
    p_demo.add_argument("--force", action="store_true")

    p_ingest = sub.add_parser("ingest", help="Authorize and register local footage listed in the brief.")
    p_ingest.add_argument("brief")

    p_run = sub.add_parser("run", help="Select, render, caption and validate clips (never publishes).")
    p_run.add_argument("brief")
    p_run.add_argument("--clips", type=int, default=None, help="Override selection.clip_count for this run")
    p_run.add_argument("--no-llm", action="store_true", help="Skip LLM caption backends; use deterministic templates")
    p_run.add_argument(
        "--new-run",
        action="store_true",
        help="Archive existing clips/export into out/<campaign>/archive/ before rendering (never deletes them)",
    )
    p_run.add_argument("--json", action="store_true")

    p_validate = sub.add_parser("validate", help="Re-run campaign validation on rendered clips and update state.")
    p_validate.add_argument("brief")
    p_validate.add_argument("--json", action="store_true")

    p_status = sub.add_parser("status", help="Show clip workflow statuses for a campaign.")
    p_status.add_argument("brief")
    p_status.add_argument("--json", action="store_true")

    p_review = sub.add_parser("review", help="Show clips and captions, and refresh the local review.html page.")
    p_review.add_argument("brief")
    p_review.add_argument("--json", action="store_true")
    p_review.add_argument(
        "--framing-previews",
        action="store_true",
        help="Reuse or generate non-destructive crop/blur-pad/motion previews before refreshing the page",
    )
    p_review.add_argument(
        "--force-previews", action="store_true", help="Force fresh framing previews even if current ones exist"
    )

    p_caption = sub.add_parser(
        "caption",
        aliases=["edit-caption"],
        help="Correct a clip caption (re-renders subtitles, re-validates, clears approval).",
    )
    p_caption.add_argument("brief")
    p_caption.add_argument("--clip", required=True, help="Clip id to edit, e.g. clip-01")
    p_caption.add_argument("--text", default=None, help="New caption text")
    p_caption.add_argument("--file", default=None, help="Read new caption text from a UTF-8 file")
    p_caption.add_argument(
        "--exact",
        action="store_true",
        help="Keep text verbatim (default: re-append missing required phrases/mentions/hashtags)",
    )
    p_caption.add_argument("--by", default="cli-user", help="Name recorded in the caption edit history")

    p_reject = sub.add_parser("reject", help="Reject clip(s) so they are excluded from approval/export/publish.")
    p_reject.add_argument("brief")
    p_reject.add_argument("--clip", action="append", default=[], help="Clip id to reject (repeatable)")
    p_reject.add_argument("--all", action="store_true", help="Reject every non-published clip")
    p_reject.add_argument("--reason", default="", help="Why the clip is rejected (shown in review/status)")
    p_reject.add_argument("--by", default="cli-user", help="Name recorded in the rejection")

    p_restore = sub.add_parser("restore", help="Undo rejection of clip(s).")
    p_restore.add_argument("brief")
    p_restore.add_argument("--clip", action="append", default=[], help="Rejected clip id to restore (repeatable)")
    p_restore.add_argument("--all", action="store_true", help="Restore every rejected clip")

    p_approve = sub.add_parser("approve", help="Explicitly approve validated clip(s).")
    p_approve.add_argument("brief")
    p_approve.add_argument("--clip", action="append", default=[], help="Clip id to approve (repeatable)")
    p_approve.add_argument("--all", action="store_true", help="Approve every validated clip")
    p_approve.add_argument("--by", default="cli-user", help="Name recorded in the approval record")
    p_approve.add_argument(
        "--accept-quality-review",
        action="store_true",
        help="Explicitly accept a REVISE quality decision (warnings are shown and recorded)",
    )

    p_export = sub.add_parser("export", help="Build the draft export package from approved clip(s).")
    p_export.add_argument("brief")
    p_export.add_argument("--clip", action="append", default=[], help="Approved clip id to export (repeatable; default all)")
    p_export.add_argument(
        "--overwrite-export",
        action="store_true",
        help="Replace an existing export package (default refuses to overwrite)",
    )

    p_platform = sub.add_parser(
        "platform-export", help="Build platform-labelled draft packages (TikTok/Reels/Shorts) from approved clips."
    )
    p_platform.add_argument("brief")
    p_platform.add_argument(
        "--clip", action="append", default=[], help="Approved clip id (repeatable; default all approved)"
    )

    p_eval = sub.add_parser("evaluate", help="Build a human rating sheet for candidate selection.")
    p_eval.add_argument("brief")
    p_eval.add_argument("--top", type=int, default=6, help="Maximum candidates in the shortlist")

    p_ratings = sub.add_parser("record-ratings", help="Import a completed human rating sheet.")
    p_ratings.add_argument("brief")
    p_ratings.add_argument("--file", required=True, help="Completed rating-sheet JSON")

    p_review_record = sub.add_parser("record-review", help="Import a downloaded human review session (JSON).")
    p_review_record.add_argument("brief")
    p_review_record.add_argument("--file", required=True, help="Review session JSON downloaded from review.html")

    p_editorial_ratings = sub.add_parser(
        "record-editorial-ratings", help="Import a completed extended editorial human-rating artifact (JSON)."
    )
    p_editorial_ratings.add_argument("brief")
    p_editorial_ratings.add_argument("--file", required=True, help="Completed rating-template.json artifact")

    p_framing = sub.add_parser(
        "framing-previews", help="Render crop/blur-pad/motion previews of current clips side by side."
    )
    p_framing.add_argument("brief")
    p_framing.add_argument("--clip", action="append", default=[], help="Clip id (repeatable; default all)")
    p_framing.add_argument("--out-root", default=None, help="Parent folder (default: <campaign>/framing-previews)")
    p_framing.add_argument("--force", action="store_true", help="Render a new package even if a current one exists")

    p_external = sub.add_parser("import-evaluation", help="Import a third-party AI evaluation report (JSON).")
    p_external.add_argument("brief")
    p_external.add_argument("--file", required=True, help="External evaluation JSON")

    p_storyboard = sub.add_parser("storyboard", help="Extract storyboard frames and a contact sheet for rendered clips.")
    p_storyboard.add_argument("brief")
    p_storyboard.add_argument("--clip", action="append", default=[], help="Clip id (repeatable; default all)")

    p_prepare = sub.add_parser("prepare-evaluation", help="Build a local evaluation package for manual external review.")
    p_prepare.add_argument("brief")
    p_prepare.add_argument("--clip", action="append", default=[], help="Clip id (repeatable; default all)")
    p_prepare.add_argument("--out-root", default=None, help="Parent folder (default: <campaign>/editorial-evaluations)")

    p_compare = sub.add_parser("compare-evaluations", help="Compare two imported evaluations of the same current clip.")
    p_compare.add_argument("brief")
    p_compare.add_argument("--first", required=True, help="First imported evaluation JSON")
    p_compare.add_argument("--second", required=True, help="Second independent evaluation JSON")

    p_publish = sub.add_parser("publish", help="Publish approved clips via the Instagram API, or export if not configured.")
    p_publish.add_argument("brief")
    p_publish.add_argument("--clip", action="append", default=[], help="Approved clip id to publish (repeatable; default all)")
    p_publish.add_argument("--dry-run", action="store_true", help="Force the export fallback even when publishing is configured")

    sub.add_parser("ig-selftest", help="Check that IG_ACCESS_TOKEN belongs to IG_EXPECTED_USERNAME / IG_USER_ID.")
    return parser


def main(argv: list[str] | None = None) -> int:
    # Windows PowerShell 5.1 consoles use legacy code pages; never crash on
    # characters the console cannot encode (e.g. non-ASCII campaign titles).
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass
    parser = build_parser()
    args = parser.parse_args(argv)
    settings = load_settings()
    try:
        if args.command == "doctor":
            return _cmd_doctor(settings, args)
        if args.command == "ig-selftest":
            return _cmd_ig_selftest(settings, args)
        if args.command == "new":
            return _cmd_new(settings, args)
        if args.command == "intake":
            return _cmd_intake(settings, args)
        if args.command == "brief":
            brief, _ = _load(args.brief)
            return _cmd_brief_show(brief, args)
        if args.command == "make-demo-footage":
            brief, brief_path = _load(args.brief)
            return _cmd_make_demo_footage(settings, brief, brief_path, args)
        if args.command == "ingest":
            brief, brief_path = _load(args.brief)
            return _cmd_ingest(settings, brief, brief_path)
        if args.command == "run":
            brief, brief_path = _load(args.brief)
            return _cmd_run(settings, brief, brief_path, args)
        if args.command == "validate":
            brief, brief_path = _load(args.brief)
            return _cmd_validate(settings, brief, brief_path, args)
        if args.command == "status":
            brief, _ = _load(args.brief)
            return _cmd_status(settings, brief, args)
        if args.command == "review":
            brief, brief_path = _load(args.brief)
            return _cmd_review(settings, brief, brief_path, args)
        if args.command in {"caption", "edit-caption"}:
            brief, brief_path = _load(args.brief)
            return _cmd_caption(settings, brief, brief_path, args)
        if args.command == "reject":
            brief, brief_path = _load(args.brief)
            return _cmd_reject(settings, brief, brief_path, args)
        if args.command == "restore":
            brief, brief_path = _load(args.brief)
            return _cmd_restore(settings, brief, brief_path, args)
        if args.command == "approve":
            brief, brief_path = _load(args.brief)
            return _cmd_approve(settings, brief, brief_path, args)
        if args.command == "export":
            brief, _ = _load(args.brief)
            return _cmd_export(settings, brief, args)
        if args.command == "platform-export":
            brief, brief_path = _load(args.brief)
            return _cmd_platform_export(settings, brief, brief_path, args)
        if args.command == "evaluate":
            brief, _ = _load(args.brief)
            return _cmd_evaluate(settings, brief, args)
        if args.command == "record-ratings":
            brief, _ = _load(args.brief)
            return _cmd_record_ratings(settings, brief, args)
        if args.command == "record-review":
            brief, brief_path = _load(args.brief)
            return _cmd_record_review(settings, brief, brief_path, args)
        if args.command == "record-editorial-ratings":
            brief, brief_path = _load(args.brief)
            return _cmd_record_editorial_ratings(settings, brief, brief_path, args)
        if args.command == "framing-previews":
            brief, brief_path = _load(args.brief)
            return _cmd_framing_previews(settings, brief, brief_path, args)
        if args.command == "import-evaluation":
            brief, brief_path = _load(args.brief)
            return _cmd_import_evaluation(settings, brief, brief_path, args)
        if args.command == "storyboard":
            brief, _ = _load(args.brief)
            return _cmd_storyboard(settings, brief, args)
        if args.command == "prepare-evaluation":
            brief, brief_path = _load(args.brief)
            return _cmd_prepare_evaluation(settings, brief, brief_path, args)
        if args.command == "compare-evaluations":
            brief, brief_path = _load(args.brief)
            return _cmd_compare_evaluations(settings, brief, brief_path, args)
        if args.command == "publish":
            brief, _ = _load(args.brief)
            return _cmd_publish(settings, brief, args)
    except (BriefError, PipelineError, WorkflowError, PublishError, MediaError, RenderError, SelectionError, IntakeError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    parser.print_help()
    return 2
