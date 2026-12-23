"""Tests for platform-labelled draft export packages."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from clipagent.platform_export import build_platform_package
from clipagent.platforms import BLOCKED, NEEDS_OWNER_REVIEW, PASS, PROFILES

MEDIA = dict(
    width=1080,
    height=1920,
    duration=15.0,
    extension=".mp4",
    video_codec="h264",
    audio_codec="aac",
    has_audio=True,
)
CAPTION = "me and bro built Titan Slayers, a Roblox game, with ForgeGUI MCP."


def _master(tmp_path: Path) -> Path:
    path = tmp_path / "master.mp4"
    path.write_bytes(b"not a real video but a deterministic payload")
    return path


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_package_has_three_labelled_drafts_and_manifest(tmp_path):
    master = _master(tmp_path)
    result = build_platform_package(
        master, tmp_path / "pkg", media=MEDIA, caption=CAPTION,
        title="ForgeGUI MCP made this Roblox game", campaign_channels=("instagram", "tiktok"),
        margin_fraction=0.18,
    )
    assert result.package_dir.is_dir()
    manifest = {}
    for line in result.manifest_path.read_text(encoding="utf-8").splitlines():
        digest, rel = line.split("  ", 1)
        manifest[rel] = digest
    assert manifest == result.files
    for rel, digest in manifest.items():
        assert _sha256(result.package_dir / rel) == digest
    assert len([rel for rel in manifest if rel.endswith(".mp4")]) == 3


def test_decisions_are_explicit_and_youtube_is_preview(tmp_path):
    result = build_platform_package(
        _master(tmp_path), tmp_path / "pkg", media=MEDIA, caption=CAPTION,
        title="ForgeGUI MCP made this Roblox game", campaign_channels=("instagram", "tiktok"),
        margin_fraction=0.18,
    )
    assert result.decisions["instagram_reels"].decision == PASS
    assert result.decisions["tiktok"].decision == NEEDS_OWNER_REVIEW
    assert result.decisions["youtube_shorts"].decision == NEEDS_OWNER_REVIEW
    youtube = (result.package_dir / "youtube_shorts" / "caption.txt").read_text(encoding="utf-8")
    assert "INTERNAL PREVIEW" in youtube and "NOT CAMPAIGN-APPROVED" in youtube


def test_identical_copies_are_labelled_as_reused(tmp_path):
    master = _master(tmp_path)
    result = build_platform_package(
        master, tmp_path / "pkg", media=MEDIA, caption=CAPTION, title="t",
        campaign_channels=("instagram", "tiktok"), margin_fraction=0.18,
    )
    for platform_id in PROFILES:
        metadata = json.loads((result.package_dir / platform_id / "metadata.json").read_text(encoding="utf-8"))
        assert metadata["edit_uniqueness"].startswith("SAME MASTER REUSED")
        assert metadata["published"] is False
        draft = result.package_dir / platform_id / f"{platform_id}-draft.mp4"
        assert _sha256(draft) == _sha256(master)


def test_bad_media_blocks_and_existing_package_is_not_overwritten(tmp_path):
    master = _master(tmp_path)
    result = build_platform_package(
        master, tmp_path / "pkg", media={**MEDIA, "width": 720}, caption=CAPTION,
        campaign_channels=("instagram", "tiktok"), margin_fraction=0.18,
    )
    assert result.overall == BLOCKED
    assert result.decisions["instagram_reels"].decision == BLOCKED
    with pytest.raises(FileExistsError):
        build_platform_package(
            master, tmp_path / "pkg", media=MEDIA, caption=CAPTION,
            campaign_channels=("instagram", "tiktok"),
        )


def test_missing_master_is_rejected(tmp_path):
    with pytest.raises(ValueError):
        build_platform_package(tmp_path / "nope.mp4", tmp_path / "pkg", media=MEDIA, caption=CAPTION)


def _manifest(package_dir: Path) -> dict[str, str]:
    return dict(
        (rel, digest)
        for digest, rel in (
            line.split("  ", 1)
            for line in (package_dir / "MANIFEST.sha256").read_text(encoding="utf-8").splitlines()
            if line.strip()
        )
    )


def test_manifest_covers_the_complete_file_set(tmp_path):
    result = build_platform_package(
        _master(tmp_path), tmp_path / "pkg", media=MEDIA, caption=CAPTION,
        title="ForgeGUI MCP made this Roblox game", campaign_channels=("instagram", "tiktok"),
        margin_fraction=0.18,
    )
    manifest = _manifest(result.package_dir)
    actual = {
        str(path.relative_to(result.package_dir)).replace("\\", "/")
        for path in result.package_dir.rglob("*")
        if path.is_file() and path.name != "MANIFEST.sha256"
    }
    assert set(manifest) == actual
    assert "decisions.json" in manifest


def test_manifest_detects_tampered_file(tmp_path):
    result = build_platform_package(
        _master(tmp_path), tmp_path / "pkg", media=MEDIA, caption=CAPTION,
        campaign_channels=("instagram", "tiktok"),
    )
    manifest = _manifest(result.package_dir)
    target = result.package_dir / "tiktok" / "caption.txt"
    target.write_text(target.read_text(encoding="utf-8") + "tampered", encoding="utf-8")
    assert _sha256(target) != manifest["tiktok/caption.txt"]


def test_youtube_caption_is_campaign_neutral(tmp_path):
    result = build_platform_package(
        _master(tmp_path), tmp_path / "pkg", media=MEDIA, caption=CAPTION,
        title="Spring Launch", campaign_channels=("instagram",),
    )
    youtube = (result.package_dir / "youtube_shorts" / "caption.txt").read_text(encoding="utf-8")
    assert "INTERNAL PREVIEW - NOT CAMPAIGN-APPROVED" in youtube
    assert "ForgeGUI" not in youtube
    assert "not approved" in youtube.lower() or "not in campaign" in youtube.lower()
