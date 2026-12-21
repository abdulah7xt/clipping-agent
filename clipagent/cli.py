"""Command-line interface for clipping-agent (``python -m clipagent``)."""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

from .brief import BriefError, CampaignBrief, load_brief
from .config import Settings, load_settings
from .footage import discover_footage, ingest_manifest, save_manifest
from .instagram import PublishError, selftest
from .logging_setup import setup_logging
from .media import MediaError, generate_demo_logo, generate_synthetic_footage, run_command
from .pipeline import PipelineError, run_campaign
from .render import RenderError
from .select import SelectionError
from .workflow import (
    WorkflowError,
    approve_clips,
    campaign_out_dir,
    export_clips,
    load_state,
    publish_campaign,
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
    print("Hashtags: " + (" ".join(brief.hashtags) or "(none)"))
    print("Mentions: " + (" ".join(brief.mentions) or "(none)"))
    if brief.logo.required:
        print(f"Logo: REQUIRED from {brief.logo.asset or '(logo.asset not set)'} at {brief.logo.position}")
    else:
        print("Logo: not required")
    auth = brief.footage.authorization
    print(f"Footage authorized: {'yes' if summary['footage_authorized'] else 'NO'} - {auth.rights_holder or 'rights holder not set'}")
    print(f"Allowed footage dirs: {', '.join(brief.footage.allowed_dirs) or '(none)'}")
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


def _cmd_run(settings: Settings, brief: CampaignBrief, brief_path: Path, args: argparse.Namespace) -> int:
    logger = _cli_logger(settings)
    result = run_campaign(
        settings,
        brief,
        brief_path,
        clip_count=args.clips,
        use_llm=not args.no_llm,
        logger=logger,
    )
    if args.json:
        print(json.dumps(result, indent=2, ensure_ascii=False, default=str))
    else:
        print(f"Campaign {result['campaign_id']}: rendered {result['rendered_clips']}/{result['requested_clips']} clip(s) -> {result['out_dir']}")
        for clip in result["clips"]:
            print(
                f"  {clip['clip_id']} [{'PASS' if clip['valid'] else 'FAIL'}] "
                f"{clip['start']:g}s-{clip['end']:g}s from {clip['source']} | {clip['resolution']}, {clip['duration']:g}s | "
                f"caption={clip['caption_source']} subtitles={'yes' if clip['subtitles'] else 'no'} "
                f"logo={'yes' if clip['logo'] else 'no'} | status={clip['status']}"
            )
        for note in result["selection_notes"]:
            print(f"  Note: {note}")
        for warning in result["warnings"]:
            print(f"  Warning: {warning}")
        print()
        _print_report(result["report"])
        print(f"Reports: {result['report_md']} | {result['report_json']}")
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
        publish = entry.get("publish") or {}
        if publish.get("media_id"):
            line += f" | media_id {publish['media_id']}"
        if publish.get("error"):
            line += f" | last publish error: {publish['error']}"
        print(line)
    export_info = next((e.get("export") for e in state["clips"].values() if e.get("export")), None)
    if export_info:
        print(f"Last export: {export_info.get('zip')}")
    return 0


def _cmd_approve(settings: Settings, brief: CampaignBrief, brief_path: Path, args: argparse.Namespace) -> int:
    if not args.all and not args.clip:
        print("Specify --clip <clip-id> (repeatable) or --all.", file=sys.stderr)
        return 2
    clip_ids = None if args.all else args.clip
    result = approve_clips(settings, brief, brief_path, clip_ids, approved_by=args.by)
    if result["approved"]:
        print("Approved: " + ", ".join(result["approved"]))
    if result["already_approved"]:
        print("Already approved: " + ", ".join(result["already_approved"]))
    if result["already_published"]:
        print("Already published (skipped): " + ", ".join(result["already_published"]))
    if not result["approved"]:
        print("No new clips were approved.")
    print("Approval is explicit and per clip. Nothing has been published.")
    return 0


def _cmd_export(settings: Settings, brief: CampaignBrief, args: argparse.Namespace) -> int:
    out_dir = campaign_out_dir(settings, brief.campaign_id)
    state = load_state(out_dir, brief.campaign_id)
    clip_ids = args.clip or None
    result = export_clips(settings, brief, out_dir, state, clip_ids=clip_ids)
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
    p_run.add_argument("--json", action="store_true")

    p_validate = sub.add_parser("validate", help="Re-run campaign validation on rendered clips and update state.")
    p_validate.add_argument("brief")
    p_validate.add_argument("--json", action="store_true")

    p_status = sub.add_parser("status", help="Show clip workflow statuses for a campaign.")
    p_status.add_argument("brief")
    p_status.add_argument("--json", action="store_true")

    p_approve = sub.add_parser("approve", help="Explicitly approve validated clip(s).")
    p_approve.add_argument("brief")
    p_approve.add_argument("--clip", action="append", default=[], help="Clip id to approve (repeatable)")
    p_approve.add_argument("--all", action="store_true", help="Approve every validated clip")
    p_approve.add_argument("--by", default="cli-user", help="Name recorded in the approval record")

    p_export = sub.add_parser("export", help="Build the draft export package from approved clip(s).")
    p_export.add_argument("brief")
    p_export.add_argument("--clip", action="append", default=[], help="Approved clip id to export (repeatable; default all)")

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
        if args.command == "approve":
            brief, brief_path = _load(args.brief)
            return _cmd_approve(settings, brief, brief_path, args)
        if args.command == "export":
            brief, _ = _load(args.brief)
            return _cmd_export(settings, brief, args)
        if args.command == "publish":
            brief, _ = _load(args.brief)
            return _cmd_publish(settings, brief, args)
    except (BriefError, PipelineError, WorkflowError, PublishError, MediaError, RenderError, SelectionError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    parser.print_help()
    return 2
