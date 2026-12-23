"""Regression tests for the PHASE3-GATES-REPAIR validator gates.

Proves the new gates reject invalid inputs and accept valid ones, and that a
real rendered clip passes them.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
import yaml

from clipagent.brief import load_brief
from clipagent.config import PROJECT_ROOT, load_settings
from clipagent.pipeline import run_campaign
from clipagent.validate import (
    BRANDING_MIN_SECONDS,
    SUBTITLE_COVERAGE_FAIL,
    SUBTITLE_COVERAGE_WARN,
    classify_audio_peak,
    classify_coverage,
    cue_coverage,
    parse_ass_cues,
    phrase_visible_seconds,
    summarize_branding,
    validate_clip,
)
from conftest import base_brief_data

ASS_SAMPLE = """\
[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Dialogue: 0,0:00:00.00,0:00:05.00,Default,,0,0,0,,me and bro said we'd make a Roblox game...
Dialogue: 0,0:00:05.00,0:00:14.00,Default,,0,0,0,,now look what we built with ForgeGUI MCP.
Dialogue: 0,0:00:14.00,0:00:15.00,Default,,0,0,0,,ForgeGUI MCP.
Dialogue: 0,bad,time,Default,,0,0,0,,ignored
"""


# ---------------------------------------------------------------------------
# audio peak gate
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "peak,status",
    [
        (-12.0, "pass"),
        (-2.4, "pass"),
        (-1.0, "warn"),
        (-0.5, "warn"),
        (-0.1, "fail"),
        (0.0, "fail"),
        (None, "warn"),
    ],
)
def test_classify_audio_peak(peak, status):
    assert classify_audio_peak(peak)[0] == status


# ---------------------------------------------------------------------------
# subtitle timing gates
# ---------------------------------------------------------------------------


def test_parse_ass_cues_reads_dialogues_and_ignores_bad_lines():
    cues = parse_ass_cues(ASS_SAMPLE)
    assert len(cues) == 3
    assert cues[0][0] == 0.0 and cues[0][1] == 5.0
    assert cues[-1][2] == "ForgeGUI MCP."


def test_cue_coverage_full_partial_and_merged_overlap():
    cues = parse_ass_cues(ASS_SAMPLE)
    assert cue_coverage(cues, 15.0) == 1.0
    assert cue_coverage(cues[:1], 10.0) == 0.5
    # Overlapping cues must be merged, not double-counted.
    overlap = [(0.0, 3.0, "a"), (2.0, 5.0, "b")]
    assert cue_coverage(overlap, 10.0) == 0.5
    assert cue_coverage([], 10.0) == 0.0
    assert cue_coverage(cues, 0.0) == 0.0


@pytest.mark.parametrize(
    "ratio,status",
    [
        (0.0, "fail"),
        (SUBTITLE_COVERAGE_FAIL - 0.01, "fail"),
        (SUBTITLE_COVERAGE_FAIL, "warn"),
        (SUBTITLE_COVERAGE_WARN - 0.01, "warn"),
        (SUBTITLE_COVERAGE_WARN, "pass"),
        (1.0, "pass"),
    ],
)
def test_classify_coverage(ratio, status):
    assert classify_coverage(ratio)[0] == status


def test_phrase_visible_seconds_sums_only_matching_cues():
    cues = parse_ass_cues(ASS_SAMPLE)
    assert phrase_visible_seconds(cues, "ForgeGUI MCP") == 10.0
    assert phrase_visible_seconds(cues, "Roblox game") == 5.0
    assert phrase_visible_seconds(cues, "absent phrase") == 0.0


def test_summarize_branding_rejects_missing_warns_short_accepts_long():
    cues = parse_ass_cues(ASS_SAMPLE)
    missing_status, _, _ = summarize_branding(cues, ["absent phrase"])
    short_status, _, _ = summarize_branding([(0.0, 1.0, "short brand")], ["short brand"])
    long_status, _, details = summarize_branding(cues, ["ForgeGUI MCP"])
    assert missing_status == "fail"
    assert short_status == "warn"
    assert long_status == "pass"
    assert details["ForgeGUI MCP"] >= BRANDING_MIN_SECONDS
    assert summarize_branding(cues, [])[0] == "pass"


# ---------------------------------------------------------------------------
# integration: a real rendered clip passes the new gates
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def rendered_campaign(tmp_path_factory, synthetic_video: Path, demo_logo: Path):
    root = tmp_path_factory.mktemp("phase3-repair")
    settings = load_settings(
        env={"CLIPAGENT_DATA_DIR": str(root / "data"), "CLIPAGENT_OUT_DIR": str(root / "out")},
        project_root=PROJECT_ROOT,
        use_dotenv=False,
    )
    campaign_dir = root / "campaign"
    (campaign_dir / "footage").mkdir(parents=True)
    (campaign_dir / "assets").mkdir()
    shutil.copyfile(synthetic_video, campaign_dir / "footage" / "demo.mp4")
    shutil.copyfile(demo_logo, campaign_dir / "assets" / "logo.png")
    brief_path = campaign_dir / "brief.yaml"
    brief_path.write_text(
        yaml.safe_dump(base_brief_data("phase3-repair"), sort_keys=False), encoding="utf-8"
    )
    brief = load_brief(brief_path)
    run = run_campaign(settings, brief, brief_path, use_llm=False)
    out_dir = Path(run["out_dir"])
    meta = json.loads((out_dir / "clips" / "clip-01" / "clip.json").read_text(encoding="utf-8"))
    return settings, brief, campaign_dir, out_dir, meta


def test_rendered_clip_passes_new_gates(rendered_campaign):
    settings, brief, campaign_dir, out_dir, meta = rendered_campaign
    result = validate_clip(settings, brief, campaign_dir, out_dir, meta)
    checks = {chk["id"]: chk for chk in result["checks"]}
    assert checks["media.audio_peak"]["status"] in {"pass", "warn"}
    assert checks["subtitles.coverage"]["status"] == "pass"
    assert checks["subtitles.branding_duration"]["status"] == "pass"
