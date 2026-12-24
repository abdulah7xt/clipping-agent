"""Tests for the platform-export CLI integration."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import pytest

from clipagent.cli import _cmd_platform_export, build_parser
from clipagent.workflow import WorkflowError, approve_clips, load_state, save_state


def _args(clip: list[str] | None = None) -> argparse.Namespace:
    return argparse.Namespace(clip=clip or [])


def _approved(rendered) -> None:
    approve_clips(
        rendered["settings"],
        rendered["brief"],
        rendered["brief_path"],
        None,
        accept_quality_review=True,
    )


def test_platform_export_is_registered_in_the_cli():
    parser = build_parser()
    parsed = parser.parse_args(["platform-export", "campaigns/example.yaml", "--clip", "clip-01"])
    assert parsed.command == "platform-export"
    assert parsed.clip == ["clip-01"]


def test_platform_export_requires_approved_clips(render_campaign):
    rendered = render_campaign()
    with pytest.raises(WorkflowError, match="No approved clips"):
        _cmd_platform_export(rendered["settings"], rendered["brief"], rendered["brief_path"], _args())


def test_platform_export_generates_labelled_packages(render_campaign):
    rendered = render_campaign()
    _approved(rendered)
    code = _cmd_platform_export(rendered["settings"], rendered["brief"], rendered["brief_path"], _args())
    assert code == 0
    out_dir = rendered["out_dir"]
    package = out_dir / "platform-drafts" / "clip-01"
    assert {path.name for path in package.iterdir()} == {"tiktok", "instagram_reels", "youtube_shorts", "MANIFEST.sha256", "decisions.json"}
    manifest = {}
    for line in (package / "MANIFEST.sha256").read_text(encoding="utf-8").splitlines():
        digest, rel = line.split("  ", 1)
        manifest[rel] = digest
    import hashlib

    for rel, digest in manifest.items():
        assert hashlib.sha256((package / rel).read_bytes()).hexdigest() == digest
    summary = json.loads((out_dir / "platform-export.json").read_text(encoding="utf-8"))
    assert summary["published"] is False
    assert summary["clips"]["clip-01"]["platforms"]["youtube_shorts"] in {"NEEDS_OWNER_REVIEW", "BLOCKED"}
    youtube_caption = (package / "youtube_shorts" / "caption.txt").read_text(encoding="utf-8")
    assert "INTERNAL PREVIEW" in youtube_caption
    state = load_state(out_dir, rendered["brief"].campaign_id)
    assert state["clips"]["clip-01"]["platform_export"]["published"] is False


def test_platform_export_refuses_to_overwrite(render_campaign):
    rendered = render_campaign()
    _approved(rendered)
    _cmd_platform_export(rendered["settings"], rendered["brief"], rendered["brief_path"], _args())
    with pytest.raises(WorkflowError, match="refusing to overwrite"):
        _cmd_platform_export(rendered["settings"], rendered["brief"], rendered["brief_path"], _args())


def test_platform_export_blocks_revise_without_acknowledgement(render_campaign):
    rendered = render_campaign()
    _approved(rendered)
    out_dir = rendered["out_dir"]
    state = load_state(out_dir, rendered["brief"].campaign_id)
    state["clips"]["clip-01"]["approval"].pop("quality_acknowledgement", None)
    save_state(out_dir, state)
    with pytest.raises(WorkflowError, match="REVISE"):
        _cmd_platform_export(rendered["settings"], rendered["brief"], rendered["brief_path"], _args())


def test_platform_export_blocks_hard_validation_failure(render_campaign):
    rendered = render_campaign()
    _approved(rendered)
    out_dir = rendered["out_dir"]
    report_path = out_dir / "validation_report.json"
    report = json.loads(report_path.read_text(encoding="utf-8"))
    clip = next(item for item in report["clips"] if item["clip_id"] == "clip-01")
    check = next(item for item in clip["checks"] if item["id"] == "quality.assessment")
    check["status"] = "fail"
    check["details"]["decision"] = "REJECT"
    clip["valid"] = False
    report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    with pytest.raises(WorkflowError, match="blocked by validation|REJECT"):
        _cmd_platform_export(rendered["settings"], rendered["brief"], rendered["brief_path"], _args())


def test_platform_export_rejects_unapproved_explicit_clip(render_campaign):
    rendered = render_campaign()
    with pytest.raises(WorkflowError, match="must be approved or exported"):
        _cmd_platform_export(
            rendered["settings"], rendered["brief"], rendered["brief_path"], _args(["clip-01"])
        )


def _mutate_quality(rendered, **details) -> None:
    report_path = rendered["out_dir"] / "validation_report.json"
    report = json.loads(report_path.read_text(encoding="utf-8"))
    clip = next(item for item in report["clips"] if item["clip_id"] == "clip-01")
    check = next(item for item in clip["checks"] if item["id"] == "quality.assessment")
    check["details"].update(details)
    report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")


def test_platform_export_blocks_missing_quality_assessment(render_campaign):
    rendered = render_campaign()
    _approved(rendered)
    report_path = rendered["out_dir"] / "validation_report.json"
    report = json.loads(report_path.read_text(encoding="utf-8"))
    clip = next(item for item in report["clips"] if item["clip_id"] == "clip-01")
    clip["checks"] = [check for check in clip["checks"] if check["id"] != "quality.assessment"]
    report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    with pytest.raises(WorkflowError, match="no valid quality assessment"):
        _cmd_platform_export(rendered["settings"], rendered["brief"], rendered["brief_path"], _args())


def test_platform_export_blocks_invalid_quality_decision(render_campaign):
    rendered = render_campaign()
    _approved(rendered)
    _mutate_quality(rendered, decision="UNKNOWN")
    with pytest.raises(WorkflowError, match="no valid quality assessment"):
        _cmd_platform_export(rendered["settings"], rendered["brief"], rendered["brief_path"], _args())


def test_platform_export_allows_a_ready_assessment(render_campaign):
    rendered = render_campaign()
    _approved(rendered)
    _mutate_quality(rendered, decision="READY_FOR_HUMAN_REVIEW", warnings=[], hard_failures=[])
    code = _cmd_platform_export(rendered["settings"], rendered["brief"], rendered["brief_path"], _args())
    assert code == 0


def test_platform_export_blocks_media_tampered_after_validation(render_campaign):
    rendered = render_campaign()
    _approved(rendered)
    clip_path = rendered["out_dir"] / "clips" / "clip-01" / "clip.mp4"
    original = clip_path.read_bytes()
    clip_path.write_bytes(original + b"tampered-after-validation")
    try:
        with pytest.raises(WorkflowError, match="changed since validation|sha256 mismatch"):
            _cmd_platform_export(rendered["settings"], rendered["brief"], rendered["brief_path"], _args())
        assert not (rendered["out_dir"] / "platform-drafts").exists()
    finally:
        clip_path.write_bytes(original)
    # Exact original bytes make the validation binding current again.
    assert _cmd_platform_export(rendered["settings"], rendered["brief"], rendered["brief_path"], _args()) == 0


def test_platform_export_blocks_validation_report_without_media_hash(render_campaign):
    rendered = render_campaign()
    _approved(rendered)
    report_path = rendered["out_dir"] / "validation_report.json"
    report = json.loads(report_path.read_text(encoding="utf-8"))
    clip = next(item for item in report["clips"] if item["clip_id"] == "clip-01")
    clip.pop("clip_sha256", None)
    report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    with pytest.raises(WorkflowError, match="not bound to current media"):
        _cmd_platform_export(rendered["settings"], rendered["brief"], rendered["brief_path"], _args())
