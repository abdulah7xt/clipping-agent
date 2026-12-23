"""Final local product acceptance: media, exports, mock publishing, analytics."""

from __future__ import annotations

import hashlib
import json
import socket
from pathlib import Path

from clipagent.analytics import decide_weight_update, empty_snapshot, record_metric
from clipagent.connectors import Privacy, mock_providers
from clipagent.platform_export import build_platform_package
from clipagent.platforms import NEEDS_OWNER_REVIEW, PASS
from clipagent.publishing import DraftStore, PostManifest

ROOT = Path(__file__).resolve().parent.parent
DOC = ROOT / "docs" / "final-e2e-acceptance.md"
SAFE_REPORT = ROOT / "out" / "forgegui-showcase-sample-safe" / "validation_report.json"


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_local_product_end_to_end(tmp_path, monkeypatch):
    # 1. Validated media facts from the real safe-area campaign.
    report = json.loads(SAFE_REPORT.read_text(encoding="utf-8"))
    assert report["valid"] is True
    assert report["summary"]["failed"] == 0
    media = {
        "width": 1080,
        "height": 1920,
        "duration": 15.0,
        "extension": ".mp4",
        "video_codec": "h264",
        "audio_codec": "aac",
        "has_audio": True,
    }

    # 2. Platform exports from one master.
    master = tmp_path / "master.mp4"
    master.write_bytes(b"final acceptance master payload")
    package = build_platform_package(
        master,
        tmp_path / "pkg",
        media=media,
        caption="me and bro built Titan Slayers, a Roblox game, with ForgeGUI MCP.",
        title="ForgeGUI MCP made this Roblox game",
        campaign_channels=("instagram", "tiktok"),
        margin_fraction=0.18,
    )
    assert package.decisions["instagram_reels"].decision == PASS
    assert package.decisions["tiktok"].decision == NEEDS_OWNER_REVIEW
    assert package.decisions["youtube_shorts"].decision == NEEDS_OWNER_REVIEW
    manifest = {}
    for line in package.manifest_path.read_text(encoding="utf-8").splitlines():
        digest, rel = line.split("  ", 1)
        manifest[rel] = digest
    assert manifest == package.files
    assert all(_sha256(package.package_dir / rel) == digest for rel, digest in manifest.items())

    # 3. Mock publishing lifecycle - no network allowed.
    def forbidden(*args, **kwargs):
        raise AssertionError("network access attempted")

    monkeypatch.setattr(socket, "socket", forbidden)
    store = DraftStore(tmp_path / "drafts.json")
    post_manifest = PostManifest(
        asset_path=str(master),
        asset_sha256=_sha256(master),
        platform="youtube",
        account="mock-account",
        caption="ForgeGUI MCP draft",
        privacy=Privacy.PRIVATE.value,
    )
    post = store.create(post_manifest)
    for state in ("QA_PASSED", "PLATFORM_READY", "AWAITING_OWNER_APPROVAL"):
        store.transition(post.id, state)
    post.manifest.approve(by="owner")
    store.transition(post.id, "UPLOAD_IN_PROGRESS")
    store.upload(post.id, mock_providers()["youtube"])
    assert post.state == "PUBLISHED"
    assert post.provider_post_id.startswith("mock-youtube-")

    # 4. Analytics remains UNAVAILABLE unless a real metric is recorded.
    snapshot = empty_snapshot("youtube", post_id=post.provider_post_id)
    assert snapshot.measured() == {}
    record_metric(
        snapshot,
        "views",
        123,
        source="owner export",
        captured_at="2026-12-22T00:00:00Z",
        definition="aggregate views as reported by the platform",
    )
    assert snapshot.get("views").value == 123
    decision = decide_weight_update(
        previous={"hook": 1.0},
        proposed={"hook": 1.2},
        holdout_baseline=[0.5, 0.5, 0.5],
        holdout_proposed=[0.8, 0.8, 0.8],
        min_sample=10,
    )
    assert decision["accepted"] is False
    assert decision["weights"] == {"hook": 1.0}


def test_acceptance_report_separates_statuses():
    text = DOC.read_text(encoding="utf-8")
    for section in (
        "LOCAL_PRODUCT_COMPLETE",
        "NOT_CONNECTED",
        "OWNER_APPROVAL_REQUIRED",
        "NOT_ASSESSED",
        "BLOCKED",
    ):
        assert section in text, section
    lowered = text.lower()
    assert "mock" in lowered
    assert "not a live connection" in lowered
    assert "not published" in lowered
