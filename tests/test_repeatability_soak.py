"""Verifies the repeatability soak evidence and the manager failure matrix."""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
from pathlib import Path

import yaml

from bridge import worker

ROOT = Path(__file__).resolve().parent.parent
EVIDENCE = ROOT / "out" / "soak" / "evidence.json"
DOC = ROOT / "docs" / "repeatability-soak-test.md"
MASTER_SHA256 = "4b3e3f4ddac12c2a932cb3231e68bf8aeb945273fda494de6807e9cd14aef029"
SAFE_MASTER_SHA256 = "2b568832c55767cdacc879ee1352d6d4364e9d5051d698555c34c8d379bedca7"


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _evidence() -> dict:
    assert EVIDENCE.is_file(), "out/soak/evidence.json is missing"
    return json.loads(EVIDENCE.read_text(encoding="utf-8"))


def _ffmpeg(name: str) -> str:
    found = shutil.which(name)
    if found:
        return found
    matches = sorted((ROOT / "tools").glob(f"**/bin/{name}.exe"))
    assert matches
    return str(matches[0])


def test_three_runs_are_recorded_with_hashes():
    data = _evidence()
    assert len(data["runs"]) == 3
    for run in data["runs"]:
        brief = ROOT / run["brief_path"]
        clip = ROOT / run["clip_path"]
        assert _sha256(brief) == run["brief_sha256"], run["key"]
        assert _sha256(clip) == run["clip_sha256"], run["key"]
        assert run["run_exit"] == 0 and run["validate_exit"] == 0


def test_each_output_is_validated_and_decodable():
    for run in _evidence()["runs"]:
        clip = ROOT / run["clip_path"]
        report = json.loads((ROOT / run["out_dir"] / "validation_report.json").read_text(encoding="utf-8"))
        assert report["valid"] is True, run["key"]
        assert report["summary"]["failed"] == 0
        decode = subprocess.run(
            [_ffmpeg("ffmpeg"), "-hide_banner", "-loglevel", "error", "-i", str(clip), "-f", "null", "-"],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
        )
        assert decode.returncode == 0, run["key"]
        assert not decode.stderr.strip()
        video = [s for s in run["probe"]["streams"] if s["codec_type"] == "video"][0]
        assert (video["width"], video["height"], video["codec_name"]) == (1080, 1920, "h264")
        assert any(s["codec_type"] == "audio" for s in run["probe"]["streams"])


def test_creative_metadata_and_margin_are_present():
    for run in _evidence()["runs"]:
        brief = yaml.safe_load((ROOT / run["brief_path"]).read_text(encoding="utf-8"))
        expected_margin = round(1920 * float(brief["subtitle_margin_v"]))
        ass = (ROOT / run["out_dir"] / "clips" / "clip-01" / "captions.ass").read_text(encoding="utf-8")
        style = [line for line in ass.splitlines() if line.startswith("Style:")][0]
        assert int(style.split(",")[21]) == expected_margin == run["margin_v_px"]
        creative = run["creative"]
        assert creative["hook_count"] >= 1
        assert creative["hook_scores"] == sorted(creative["hook_scores"], reverse=True)
        assert "instagram" in creative["platforms"]
        assert creative["beat_sheet"] is None
        assert "No spoken script" in creative["beat_skipped"]
        assert "predict views" in creative["advisory"]


def test_failure_matrix_is_documented():
    text = DOC.read_text(encoding="utf-8")
    for name in (
        "Verifier failure is not success",
        "Bounded retry then blocked",
        "Independent work continues after an unrelated block",
        "Restart/resume of an interrupted task",
        "STOP handling",
        "Exit 0 alone cannot complete",
        "Pre-existing output cannot be adopted without the verifier",
        "Required files must actually change",
    ):
        assert name in text
    assert "## Limitations" in text


def test_soak_task_is_registered():
    assert any(task.id == "REPEATABILITY-SOAK-TEST" for task in worker.APPROVED_QUEUE)


def test_existing_masters_are_unchanged():
    assert _sha256(ROOT / "out" / "forgegui-showcase-sample" / "clips" / "clip-01" / "clip.mp4") == MASTER_SHA256
    assert _sha256(ROOT / "out" / "forgegui-showcase-sample-safe" / "clips" / "clip-01" / "clip.mp4") == SAFE_MASTER_SHA256
