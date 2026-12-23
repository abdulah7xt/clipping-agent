"""Independent checks for the end-to-end reliability evidence."""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
from pathlib import Path

from clipagent.brief import load_brief

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "out" / "e2e-reliability"
BRIEF = ROOT / "campaigns" / "e2e-reliability" / "brief.yaml"
REPORT = ROOT / "docs" / "end-to-end-reliability.md"
CLIP = OUT / "clips" / "clip-01" / "clip.mp4"


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _ffmpeg(name: str) -> str:
    found = shutil.which(name)
    if found:
        return found
    matches = sorted((ROOT / "tools").glob(f"**/bin/{name}.exe"))
    assert matches, f"{name} not available"
    return str(matches[0])


def _report() -> str:
    assert REPORT.is_file(), "docs/end-to-end-reliability.md is missing"
    return REPORT.read_text(encoding="utf-8")


def test_report_records_every_stage():
    text = _report()
    for stage in ("Intake", "Ingest", "Selection", "Captions", "Render", "Media probe", "Decode", "Validation", "Creative QA"):
        assert stage in text


def test_report_hashes_match_actual_artifacts():
    text = _report()
    assert _sha256(BRIEF) in text
    assert _sha256(CLIP) in text
    manifest = json.loads((OUT / "ingest_manifest.json").read_text(encoding="utf-8"))
    assert manifest["assets"][0]["sha256"] in text


def test_manifest_selection_and_validation_are_consistent():
    manifest = json.loads((OUT / "ingest_manifest.json").read_text(encoding="utf-8"))
    assert len(manifest["assets"]) == 1
    assert not manifest.get("errors")
    selection = json.loads((OUT / "selection.json").read_text(encoding="utf-8"))
    window = selection["selections"][0]
    assert window["start"] == 0.0 and window["end"] == 4.0
    report = json.loads((OUT / "validation_report.json").read_text(encoding="utf-8"))
    assert report["valid"] is True
    assert report["summary"] == {"checks": 36, "passed": 36, "failed": 0, "warnings": 0}


def test_clip_metadata_and_creative_limitations():
    meta = json.loads((OUT / "clips" / "clip-01" / "clip.json").read_text(encoding="utf-8"))
    assert (meta["media"]["width"], meta["media"]["height"]) == (1080, 1920)
    assert meta["media"]["video_codec"] == "h264"
    assert meta["media"]["has_audio"] is True
    assert meta["render"]["subtitle_source"] == "caption_text"
    creative = meta["creative"]
    assert len(creative["hook_candidates"]) == 3
    assert creative["beat_sheet"] is None
    assert "No spoken script" in creative["beat_timing_skipped"]
    assert "predict views" in creative["advisory"]
    assert load_brief(BRIEF).transcribe_audio is False


def test_independent_probe_and_full_decode():
    probe = subprocess.run(
        [
            _ffmpeg("ffprobe"), "-v", "error", "-show_entries",
            "format=duration:stream=codec_type,codec_name,width,height,pix_fmt,avg_frame_rate",
            "-of", "json", str(CLIP),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=True,
    )
    data = json.loads(probe.stdout)
    video = [item for item in data["streams"] if item["codec_type"] == "video"][0]
    assert (video["width"], video["height"], video["codec_name"], video["pix_fmt"]) == (1080, 1920, "h264", "yuv420p")
    assert video["avg_frame_rate"] == "30/1"
    assert any(item["codec_type"] == "audio" for item in data["streams"])
    assert abs(float(data["format"]["duration"]) - 4.0) < 0.1
    decode = subprocess.run(
        [_ffmpeg("ffmpeg"), "-hide_banner", "-loglevel", "error", "-i", str(CLIP), "-f", "null", "-"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    assert decode.returncode == 0
    assert not decode.stderr.strip()
