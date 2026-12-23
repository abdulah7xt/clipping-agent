"""Verifies the Clipper-Release package and its SHA-256 manifest."""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RELEASE = Path(r"C:\Users\HP\OneDrive\Desktop\Clipper-Release")
SAFE_MASTER = ROOT / "out" / "forgegui-showcase-sample-safe" / "clips" / "clip-01" / "clip.mp4"
PROJECT_EVIDENCE = ROOT / "out" / "release" / "clipper-release-evidence.json"

EXPECTED = {
    "README.md",
    "VALIDATION-REPORT.md",
    "PUBLISHING-STATUS.md",
    "captions/tiktok.txt",
    "captions/instagram-reels.txt",
    "captions/youtube-shorts-internal-preview.txt",
    "drafts/forgegui-sample-tiktok-draft.mp4",
    "drafts/forgegui-sample-instagram-reels-draft.mp4",
    "drafts/forgegui-sample-youtube-shorts-INTERNAL-PREVIEW.mp4",
    "evidence/source-clip.json",
    "evidence/burned-in-captions.ass",
    "evidence/campaign-validation-report.md",
    "evidence/contact-sheet.png",
    "evidence/test-evidence.txt",
}


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _manifest() -> dict[str, str]:
    path = RELEASE / "MANIFEST.sha256"
    assert path.is_file(), "MANIFEST.sha256 is missing"
    entries = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        digest, rel = line.split("  ", 1)
        entries[rel.strip()] = digest.strip().lower()
    return entries


def _ffprobe() -> str:
    found = shutil.which("ffprobe")
    if found:
        return found
    matches = sorted((ROOT / "tools").glob("**/bin/ffprobe.exe"))
    assert matches
    return str(matches[0])


def test_release_folder_has_all_expected_files():
    assert RELEASE.is_dir(), "release folder is missing"
    present = {
        str(path.relative_to(RELEASE)).replace("\\", "/")
        for path in RELEASE.rglob("*")
        if path.is_file()
    }
    assert EXPECTED <= present


def test_manifest_is_complete_and_hashes_match():
    entries = _manifest()
    actual_files = {
        str(path.relative_to(RELEASE)).replace("\\", "/")
        for path in RELEASE.rglob("*")
        if path.is_file() and path.name != "MANIFEST.sha256"
    }
    assert set(entries) == actual_files
    for rel, digest in entries.items():
        assert _sha256(RELEASE / rel) == digest, rel


def test_all_drafts_are_the_same_valid_vertical_master():
    drafts = sorted((RELEASE / "drafts").glob("*.mp4"))
    assert len(drafts) == 3
    master_hash = _sha256(SAFE_MASTER)
    for draft in drafts:
        assert _sha256(draft) == master_hash, draft.name
        probe = subprocess.run(
            [
                _ffprobe(), "-v", "error", "-show_entries",
                "format=duration:stream=codec_type,codec_name,width,height", "-of", "json", str(draft),
            ],
            capture_output=True, text=True, encoding="utf-8", errors="replace", check=True,
        )
        data = json.loads(probe.stdout)
        video = [item for item in data["streams"] if item["codec_type"] == "video"][0]
        assert (video["width"], video["height"], video["codec_name"]) == (1080, 1920, "h264")
        assert any(item["codec_type"] == "audio" for item in data["streams"])
        assert abs(float(data["format"]["duration"]) - 15.0) < 0.1


def test_captions_and_campaign_requirements():
    tiktok = (RELEASE / "captions" / "tiktok.txt").read_text(encoding="utf-8")
    instagram = (RELEASE / "captions" / "instagram-reels.txt").read_text(encoding="utf-8")
    youtube = (RELEASE / "captions" / "youtube-shorts-internal-preview.txt").read_text(encoding="utf-8")
    for text in (tiktok, instagram):
        assert "ForgeGUI MCP" in text
    assert "INTERNAL PREVIEW" in youtube
    assert "NOT CAMPAIGN-APPROVED" in youtube


def test_publishing_status_is_unambiguous():
    text = (RELEASE / "PUBLISHING-STATUS.md").read_text(encoding="utf-8").lower()
    assert "draft only" in text
    assert "not published" in text
    assert "no platform has approved" in text
    assert "not campaign-approved" in text


def test_project_evidence_matches_manifest():
    assert PROJECT_EVIDENCE.is_file(), "out/release/clipper-release-evidence.json is missing"
    data = json.loads(PROJECT_EVIDENCE.read_text(encoding="utf-8"))
    assert Path(data["release_folder"]) == RELEASE
    assert data["manifest_sha256"] == _sha256(RELEASE / "MANIFEST.sha256")
    assert data["packaged_files"] == _manifest()
