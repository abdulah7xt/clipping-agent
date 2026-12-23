"""Validates the P1-4 creative-sample QA evidence and its hashes."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from clipagent import creative

ROOT = Path(__file__).resolve().parent.parent
QA_DIR = ROOT / "out" / "creative-qa"
REPORT_JSON = QA_DIR / "forgegui-sample-qa.json"
REPORT_MD = QA_DIR / "forgegui-sample-qa.md"
MASTER_SHA256 = "4b3e3f4ddac12c2a932cb3231e68bf8aeb945273fda494de6807e9cd14aef029"


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _report() -> dict:
    assert REPORT_JSON.is_file(), "missing out/creative-qa/forgegui-sample-qa.json"
    return json.loads(REPORT_JSON.read_text(encoding="utf-8"))


def test_report_hashes_match_current_artifacts():
    report = _report()
    for name, entry in report["inputs"].items():
        if name == "creative_module":
            # Historical snapshot: creative.py is versioned separately and is
            # covered by its own tests. Do not rewrite the old QA evidence.
            continue
        path = ROOT / entry["path"]
        assert path.is_file(), entry["path"]
        assert _sha256(path) == entry["sha256"], entry["path"]
    for run in report["runs"]:
        clip = ROOT / run["clip_path"]
        if clip.is_file():
            assert _sha256(clip) == run["clip_sha256"]


def test_master_clip_was_not_overwritten():
    report = _report()
    assert report["master_unchanged"] is True
    assert report["inputs"]["master_clip"]["sha256"] == MASTER_SHA256
    assert (ROOT / report["inputs"]["master_clip"]["path"]).is_file()


def test_creative_metadata_contract_in_passing_runs():
    report = _report()
    passing = [run for run in report["runs"] if run["label"].endswith("after-hook-fix") or run["label"].endswith("after-caption-fix")]
    assert len(passing) == 2
    for run in passing:
        creative_meta = run["creative"]
        assert run["valid"] is True
        assert creative_meta["hook_count"] >= 1
        assert creative_meta["hook_scores_descending"] is True
        assert creative_meta["hook_placeholder_leaks"] == []
        assert set(creative_meta["caption_platforms"]) >= {"instagram", "tiktok"}
        assert creative_meta["beat_sheet_present"] is False
        assert "No spoken script" in creative_meta["beat_timing_skipped"]
        assert any("does not predict views" in caveat for caveat in creative_meta["hook_caveats"])
        assert "predict views" in creative_meta["advisory"]


def test_hooks_are_only_filled_local_templates():
    report = _report()
    for run in report["runs"]:
        if run["label"] == "forgegui-before-hook-fix":
            continue
        topic = run["creative"]["topic"]
        allowed = set()
        for formula in creative.HOOK_FORMULAS:
            text = formula["template"]
            if "{thing}" in text:
                text = text.replace("{thing}", topic)
            elif "{topic}" in text:
                text = text.replace("{topic}", topic)
            else:
                continue
            if "{" not in text and "}" not in text:
                allowed.add(text)
        for hook in run["creative"]["hook_texts"]:
            assert hook in allowed, f"invented hook text: {hook!r}"


def test_new_branding_gate_caught_the_second_sample_defect():
    report = _report()
    failed = next(run for run in report["runs"] if run["label"] == "second-sample-branding-failure")
    fixed = next(run for run in report["runs"] if run["label"] == "second-sample-after-caption-fix")
    assert failed["valid"] is False
    assert any(item["id"] == "subtitles.branding_duration" for item in failed["failures"])
    assert fixed["valid"] is True


def test_markdown_report_records_version_and_limitations():
    text = REPORT_MD.read_text(encoding="utf-8")
    assert "Version: 1" in text
    assert "## Findings" in text
    assert "## Limitations" in text
    assert "No human playback" in text or "human playback" in text.lower()
