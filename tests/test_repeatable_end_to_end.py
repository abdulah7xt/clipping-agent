"""Verifies the repeatable end-to-end evidence and the quality-gate readiness rules."""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EVIDENCE = ROOT / "out" / "repeatable-e2e" / "evidence.json"
DOC = ROOT / "docs" / "repeatable-end-to-end.md"


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _evidence() -> dict:
    assert EVIDENCE.is_file(), "out/repeatable-e2e/evidence.json is missing"
    return json.loads(EVIDENCE.read_text(encoding="utf-8"))


def _ffmpeg(name: str) -> str:
    found = shutil.which(name)
    if found:
        return found
    matches = sorted((ROOT / "tools").glob(f"**/bin/{name}.exe"))
    assert matches
    return str(matches[0])


def test_two_isolated_runs_are_byte_identical():
    data = _evidence()
    assert len(data["runs"]) == 2
    assert data["clip_bytes_identical"] is True
    assert data["captions_identical"] is True
    for run in data["runs"]:
        assert _sha256(ROOT / run["clip_path"]) == run["clip_sha256"]


def test_each_run_is_decodable_and_validated():
    for run in _evidence()["runs"]:
        clip = ROOT / run["clip_path"]
        video = [item for item in run["probe"]["streams"] if item["codec_type"] == "video"][0]
        assert (video["width"], video["height"], video["codec_name"]) == (1080, 1920, "h264")
        assert any(item["codec_type"] == "audio" for item in run["probe"]["streams"])
        decode = subprocess.run(
            [_ffmpeg("ffmpeg"), "-hide_banner", "-loglevel", "error", "-i", str(clip), "-f", "null", "-"],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
        )
        assert decode.returncode == 0
        assert not decode.stderr.strip()
        assert run["validation"]["valid"] is True
        assert run["validation"]["summary"]["failed"] == 0


def test_revise_is_never_release_ready():
    data = _evidence()
    for run in data["runs"]:
        assert run["assessment"]["decision"] == "REVISE"
        assert run["assessment"]["release_ready"] is False
        assert run["gate"] == {"status": "warn", "decision": "REVISE", "release_ready": False}
        assert run["assessment"]["hard_failures"] == []
        assert set(run["assessment"]["not_assessed"]) >= {"visual_semantics", "speech_alignment"}


def test_creative_checks_and_manifest_are_present():
    run = _evidence()["runs"][0]
    assert run["creative"]["hook_scores"] == sorted(run["creative"]["hook_scores"], reverse=True)
    assert "instagram" in run["creative"]["platforms"]
    assert run["creative"]["beat_sheet"] is None
    assert "No spoken script" in run["creative"]["beat_skipped"]
    out_dir = ROOT / run["out_dir"]
    current = {
        str(path.relative_to(out_dir)).replace("\\", "/"): _sha256(path)
        for path in sorted(out_dir.rglob("*"))
        if path.is_file()
    }
    assert current == run["manifest"]


def test_report_documents_gate_semantics_and_limits():
    text = DOC.read_text(encoding="utf-8")
    for phrase in ("Hard failure", "Warning", "NOT_ASSESSED", "## Limits", "not release-ready"):
        assert phrase in text
    assert "Intake-to-brief was already verified" in text
