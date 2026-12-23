"""Tests for the mandatory quality-assessment gate in campaign validation."""

from __future__ import annotations

import json

from clipagent.validate import validate_campaign


def _gate_check(report: dict) -> dict:
    checks = report["clips"][0]["checks"]
    matches = [check for check in checks if check["id"] == "quality.assessment"]
    assert len(matches) == 1
    return matches[0]


def test_validation_report_includes_quality_gate(render_campaign):
    rendered = render_campaign()
    out_dir = rendered["out_dir"]
    report = validate_campaign(rendered["settings"], rendered["brief"], rendered["campaign_dir"], out_dir)
    gate = _gate_check(report)
    assert gate["status"] in {"pass", "warn", "fail"}
    assert gate["details"]["decision"] in {"READY_FOR_HUMAN_REVIEW", "REVISE", "REJECT"}
    assert (out_dir / "quality-assessment.json").is_file()
    assert (out_dir / "quality-assessment.md").is_file()
    assessment = json.loads((out_dir / "quality-assessment.json").read_text(encoding="utf-8"))
    assert assessment["decision"] == gate["details"]["decision"]


def test_unresolved_placeholder_blocks_readiness(render_campaign):
    rendered = render_campaign()
    out_dir = rendered["out_dir"]
    meta_path = out_dir / "clips" / "clip-01" / "clip.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta["render"]["subtitle_text"] = str(meta["render"].get("subtitle_text") or "") + " {cost}"
    meta_path.write_text(json.dumps(meta, indent=2), encoding="utf-8")

    report = validate_campaign(rendered["settings"], rendered["brief"], rendered["campaign_dir"], out_dir)
    gate = _gate_check(report)
    assert gate["status"] == "fail"
    assert gate["details"]["decision"] == "REJECT"
    assert "placeholders" in gate["details"]["hard_failures"]
    assert report["clips"][0]["valid"] is False
    assert report["valid"] is False
