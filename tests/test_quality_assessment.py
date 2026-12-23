"""Tests for the evidence-based clip quality assessment."""

from __future__ import annotations

import json
from pathlib import Path

from clipagent.quality_assessment import (
    FAIL,
    NOT_ASSESSED,
    PASS,
    WARN,
    Component,
    assess_clip,
    assessment_gate_status,
    decide,
    is_release_ready,
    write_assessment,
)


def test_only_a_ready_assessment_is_release_ready():
    assert is_release_ready("READY_FOR_HUMAN_REVIEW") is True
    assert is_release_ready("REVISE") is False
    assert is_release_ready("REJECT") is False


def _component(component_id: str, status: str) -> Component:
    return Component(component_id, status, f"{component_id} {status}")


def test_hard_failure_overrides_averages():
    assert decide([_component("hook", PASS), _component("placeholders", FAIL)]) == "REJECT"


def test_warning_triggers_revise():
    assert decide([_component("hook", WARN), _component("placeholders", PASS)]) == "REVISE"


def test_unassessed_subjective_dimension_triggers_revise():
    assert (
        decide([_component("hook", PASS), _component("text_quality", NOT_ASSESSED)])
        == "REVISE"
    )


def test_ready_requires_no_failure_or_warning_but_allows_objective_na():
    components = [
        _component("hook", PASS),
        _component("text_quality", PASS),
        _component("visual_semantics", NOT_ASSESSED),
        _component("speech_alignment", NOT_ASSESSED),
    ]
    assert decide(components) == "READY_FOR_HUMAN_REVIEW"


def test_gate_status_mapping():
    assert assessment_gate_status("READY_FOR_HUMAN_REVIEW") == "pass"
    assert assessment_gate_status("REVISE") == "warn"
    assert assessment_gate_status("REJECT") == "fail"


def test_placeholder_component_detects_leaked_template():
    from clipagent.quality_assessment import _placeholder_component

    leaked = _placeholder_component(
        {"caption": {"text": "costs you {cost}"}, "render": {"subtitle_text": ""}, "creative": {}}
    )
    clean = _placeholder_component(
        {"caption": {"text": "costs you real money"}, "render": {"subtitle_text": "ForgeGUI MCP"}, "creative": {}}
    )
    assert leaked.status == FAIL
    assert clean.status == PASS


def test_compliance_component_rejects_missing_or_banned(make_campaign):
    from clipagent.quality_assessment import _compliance_component

    brief, _path, _campaign = make_campaign(mutate=lambda data: data.update({"banned_phrases": ["player"]}))
    good = _compliance_component(
        brief,
        {"caption": {"text": brief.mandatory_phrases[0]}, "render": {"subtitle_text": brief.onscreen_phrases[0] if brief.onscreen_phrases else ""}},
    )
    banned = _compliance_component(
        brief,
        {"caption": {"text": brief.mandatory_phrases[0] + " player"}, "render": {"subtitle_text": ""}},
    )
    assert good.status == PASS
    assert banned.status == FAIL


def test_assess_rendered_clip_is_evidence_based(render_campaign):
    rendered = render_campaign()
    out_dir = rendered["out_dir"]
    meta = json.loads((out_dir / "clips" / "clip-01" / "clip.json").read_text(encoding="utf-8"))
    assessment = assess_clip(rendered["settings"], rendered["brief"], rendered["campaign_dir"], out_dir, meta)
    assert assessment["decision"] in {"REJECT", "REVISE", "READY_FOR_HUMAN_REVIEW"}
    components = assessment["components"]
    assert components["media_integrity"]["status"] in {PASS, WARN}
    assert components["subtitles"]["status"] in {PASS, WARN, FAIL}
    assert components["visual_semantics"]["status"] == NOT_ASSESSED
    assert components["speech_alignment"]["status"] == NOT_ASSESSED
    assert "not view or virality predictions" in " ".join(assessment["limitations"])


def test_assessment_module_never_calls_a_remote_model():
    source = (Path(__file__).resolve().parent.parent / "clipagent" / "quality_assessment.py").read_text(encoding="utf-8")
    for forbidden in ("import requests", "import urllib", "import httpx", "import socket", "subprocess.run([\"curl"):
        assert forbidden not in source


def test_write_assessment_creates_json_and_markdown(tmp_path):
    assessment = {
        "clip_id": "clip-01",
        "campaign_id": "demo",
        "generated_at": "2026-12-22T00:00:00Z",
        "decision": "REVISE",
        "hard_failures": [],
        "warnings": ["hook"],
        "not_assessed": ["visual_semantics"],
        "components": {"hook": {"id": "hook", "status": "WARN", "score": 55.0, "message": "ok"}},
        "limitations": ["human review required"],
    }
    json_path, md_path = write_assessment(tmp_path, assessment)
    assert json.loads(json_path.read_text(encoding="utf-8"))["decision"] == "REVISE"
    assert "REVISE" in md_path.read_text(encoding="utf-8")
