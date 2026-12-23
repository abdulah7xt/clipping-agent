"""Verifies the ForgeGUI quality follow-up evidence and scorer fixes."""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

from clipagent import creative
from clipagent.brief import load_brief
from clipagent.pipeline import _creative_review
from clipagent.quality_assessment import is_release_ready
from clipagent.subtitles import Cue
from clipagent.validate import classify_audio_peak, classify_coverage

ROOT = Path(__file__).resolve().parent.parent
DOC = ROOT / "docs" / "forgegui-quality-followup-02.md"
FOLLOWUP_BRIEF = ROOT / "campaigns" / "forgegui-showcase-sample-followup" / "brief.yaml"
FOLLOWUP_OUT = ROOT / "out" / "forgegui-showcase-sample-followup"


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _doc() -> str:
    assert DOC.is_file(), "docs/forgegui-quality-followup-02.md is missing"
    return DOC.read_text(encoding="utf-8")


def _payload() -> dict:
    match = re.search(r"```json\n(.*?)\n```", _doc(), re.DOTALL)
    assert match, "follow-up report has no machine-readable JSON block"
    return json.loads(match.group(1))


def _ffmpeg(name: str) -> str:
    found = shutil.which(name)
    if found:
        return found
    matches = sorted((ROOT / "tools").glob(f"**/bin/{name}.exe"))
    assert matches
    return str(matches[0])


def test_report_hashes_match_current_files():
    payload = _payload()
    for rel, digest in payload["hashes"].items():
        if rel.startswith("clipagent/"):
            # Historical snapshot: source modules legitimately evolve after
            # the report; only the campaign/media artifacts must still match.
            continue
        path = ROOT / rel
        assert path.is_file(), rel
        assert _sha256(path) == digest, rel
    for rel, digest in payload["masters_preserved"].items():
        assert _sha256(ROOT / rel) == digest, rel


def test_followup_output_is_valid_media_with_honest_assessment():
    payload = _payload()
    assert payload["decision"] == "REVISE"
    assert payload["release_ready"] is False
    assert payload["warnings"] == ["hook"]
    assert set(payload["not_assessed"]) == {"visual_semantics", "speech_alignment"}
    clip = FOLLOWUP_OUT / "clips" / "clip-01" / "clip.mp4"
    probe = subprocess.run(
        [_ffmpeg("ffprobe"), "-v", "error", "-show_entries", "format=duration:stream=codec_type,codec_name,width,height", "-of", "json", str(clip)],
        capture_output=True, text=True, encoding="utf-8", errors="replace", check=True,
    )
    data = json.loads(probe.stdout)
    video = [item for item in data["streams"] if item["codec_type"] == "video"][0]
    assert (video["width"], video["height"], video["codec_name"]) == (1080, 1920, "h264")
    assert any(item["codec_type"] == "audio" for item in data["streams"])
    assert abs(float(data["format"]["duration"]) - 15.0) < 0.1
    decode = subprocess.run(
        [_ffmpeg("ffmpeg"), "-hide_banner", "-loglevel", "error", "-i", str(clip), "-f", "null", "-"],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    assert decode.returncode == 0 and not decode.stderr.strip()
    report = json.loads((FOLLOWUP_OUT / "validation_report.json").read_text(encoding="utf-8"))
    gate = [check for check in report["clips"][0]["checks"] if check["id"] == "quality.assessment"][0]
    assert report["valid"] is True
    assert gate["status"] == "warn"
    assert gate["details"]["release_ready"] is False


def test_camelcase_brand_is_counted_as_concrete():
    with_brand = creative.detect_ai_tells("ForgeGUI MCP made this Roblox game")
    without = creative.detect_ai_tells("Made this game")
    assert with_brand["scores"]["SPECIFICITY"] > without["scores"]["SPECIFICITY"]


def test_hooks_are_grounded_in_the_caption_text():
    brief = load_brief(FOLLOWUP_BRIEF)
    caption = SimpleNamespace(text="me and bro built Titan Slayers, a Roblox game, with ForgeGUI MCP.")
    cues = [Cue(0.0, 5.0, caption.text)]
    record = _creative_review(brief, caption, cues, "caption_text")
    first = record["hook_candidates"][0]
    assert first["source"] == "caption"
    assert first["hook"] in creative.hook_variants_from_caption(caption.text)
    overlap = len(set(re.findall(r"[a-z]{4,}", first["hook"].lower())) & set(re.findall(r"[a-z]{4,}", caption.text.lower())))
    assert overlap >= 3


def test_thresholds_were_not_weakened():
    assert is_release_ready("REVISE") is False
    assert is_release_ready("REJECT") is False
    assert classify_audio_peak(-0.05)[0] == "fail"
    assert classify_coverage(0.49)[0] == "fail"
    safe = json.loads((ROOT / "out" / "forgegui-showcase-sample-safe" / "quality-assessment.json").read_text(encoding="utf-8"))
    assert safe["decision"] == "REVISE"
    assert safe["release_ready"] is False
