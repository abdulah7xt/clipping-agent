"""Tests for configurable subtitle safe-area margins and the platform draft."""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
from pathlib import Path

from clipagent.brief import load_brief
from clipagent.subtitles import Cue, write_ass

ROOT = Path(__file__).resolve().parent.parent
SAFE_BRIEF = ROOT / "campaigns" / "forgegui-showcase-sample-safe" / "brief.yaml"
SAFE_OUT = ROOT / "out" / "forgegui-showcase-sample-safe"
MASTER = ROOT / "out" / "forgegui-showcase-sample" / "clips" / "clip-01" / "clip.mp4"
MASTER_SHA256 = "4b3e3f4ddac12c2a932cb3231e68bf8aeb945273fda494de6807e9cd14aef029"


def _ffprobe() -> str:
    found = shutil.which("ffprobe")
    if found:
        return found
    matches = sorted((ROOT / "tools").glob("**/bin/ffprobe.exe"))
    assert matches, "ffprobe not available"
    return str(matches[0])


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def test_margin_fraction_controls_ass_margin(tmp_path):
    cues = [Cue(0.0, 1.0, "ForgeGUI MCP")]
    default = write_ass(cues, tmp_path / "default.ass", width=1080, height=1920)
    safe = write_ass(cues, tmp_path / "safe.ass", width=1080, height=1920, margin_v_fraction=0.18)
    assert ",65,65,230,1" in default.read_text(encoding="utf-8")  # 12% of 1920
    assert ",65,65,346,1" in safe.read_text(encoding="utf-8")  # 18% of 1920


def test_margin_fraction_is_clamped(tmp_path):
    cues = [Cue(0.0, 1.0, "x")]
    path = write_ass(cues, tmp_path / "clamped.ass", width=1080, height=1920, margin_v_fraction=0.9)
    assert f",{int(1920 * 0.45)},1" in path.read_text(encoding="utf-8")


def test_safe_brief_uses_eighteen_percent_margin():
    brief = load_brief(SAFE_BRIEF)
    assert brief.subtitle_margin_v == 0.18


def test_safe_draft_is_valid_vertical_media_with_safe_margin():
    clip = SAFE_OUT / "clips" / "clip-01" / "clip.mp4"
    assert clip.is_file(), "safe-area draft is missing"
    proc = subprocess.run(
        [
            _ffprobe(), "-v", "error", "-show_entries",
            "format=duration:stream=codec_type,codec_name,width,height", "-of", "json", str(clip),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=True,
    )
    data = json.loads(proc.stdout)
    video = [item for item in data["streams"] if item["codec_type"] == "video"][0]
    assert (video["width"], video["height"]) == (1080, 1920)
    assert video["codec_name"] == "h264"
    assert any(item["codec_type"] == "audio" for item in data["streams"])
    assert 12.0 <= float(data["format"]["duration"]) <= 15.5
    captions = (SAFE_OUT / "clips" / "clip-01" / "captions.ass").read_text(encoding="utf-8")
    assert ",65,65,346,1" in captions


def test_existing_master_is_unchanged():
    assert MASTER.is_file()
    assert _sha256(MASTER) == MASTER_SHA256
