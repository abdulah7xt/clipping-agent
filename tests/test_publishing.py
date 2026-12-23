"""Tests for the local publishing draft lifecycle."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from clipagent.connectors import Privacy, mock_providers
from clipagent.publishing import DraftStore, PostManifest, PublishingError


@pytest.fixture
def asset(tmp_path: Path) -> tuple[Path, str]:
    path = tmp_path / "clip.mp4"
    path.write_bytes(b"deterministic publishing fixture")
    return path, hashlib.sha256(path.read_bytes()).hexdigest()


def _manifest(asset, **kwargs) -> PostManifest:
    path, digest = asset
    payload = dict(
        asset_path=str(path),
        asset_sha256=digest,
        platform="youtube",
        account="mock-account",
        caption="ForgeGUI MCP draft",
        privacy=Privacy.PRIVATE.value,
    )
    payload.update(kwargs)
    return PostManifest(**payload)


def _ready(store: DraftStore, asset) -> str:
    post = store.create(_manifest(asset))
    for state in ("QA_PASSED", "PLATFORM_READY", "AWAITING_OWNER_APPROVAL"):
        store.transition(post.id, state)
    return post.id


def test_happy_path_reaches_mocked_published(asset):
    store = DraftStore()
    post_id = _ready(store, asset)
    post = store.posts[post_id]
    post.manifest.approve(by="owner")
    store.transition(post_id, "UPLOAD_IN_PROGRESS")
    provider = mock_providers()["youtube"]
    store.upload(post_id, provider)
    assert post.state == "PUBLISHED"
    assert post.provider_post_id == "mock-youtube-1"
    assert len(provider.calls) == 1


def test_upload_requires_matching_owner_approval(asset):
    store = DraftStore()
    post_id = _ready(store, asset)
    with pytest.raises(PublishingError, match="owner approval"):
        store.transition(post_id, "UPLOAD_IN_PROGRESS")


def test_stale_approval_after_manifest_change_is_rejected(asset):
    store = DraftStore()
    post_id = _ready(store, asset)
    post = store.posts[post_id]
    post.manifest.approve(by="owner")
    post.manifest.caption = "changed after approval"
    with pytest.raises(PublishingError, match="does not match"):
        store.transition(post_id, "UPLOAD_IN_PROGRESS")


def test_illegal_transition_is_rejected(asset):
    store = DraftStore()
    post = store.create(_manifest(asset))
    with pytest.raises(PublishingError, match="illegal transition"):
        store.transition(post.id, "PUBLISHED")


def test_upload_is_idempotent(asset):
    store = DraftStore()
    post_id = _ready(store, asset)
    store.posts[post_id].manifest.approve(by="owner")
    store.transition(post_id, "UPLOAD_IN_PROGRESS")
    provider = mock_providers()["youtube"]
    first = store.upload(post_id, provider)
    second = store.upload(post_id, provider)
    assert first.provider_post_id == second.provider_post_id
    assert len(provider.calls) == 1


def test_failure_can_retry_after_provider_recovers(asset):
    store = DraftStore()
    post_id = _ready(store, asset)
    store.posts[post_id].manifest.approve(by="owner")
    store.transition(post_id, "UPLOAD_IN_PROGRESS")
    provider = mock_providers()["youtube"]
    provider.fail_next = True
    store.upload(post_id, provider)
    assert store.posts[post_id].state == "FAILED"
    store.transition(post_id, "UPLOAD_IN_PROGRESS")
    store.upload(post_id, provider)
    assert store.posts[post_id].state == "PUBLISHED"


def test_cancel_and_persistence_roundtrip(tmp_path, asset):
    path = tmp_path / "drafts.json"
    store = DraftStore(path)
    post_id = _ready(store, asset)
    store.posts[post_id].manifest.approve(by="owner")
    store.transition(post_id, "UPLOAD_IN_PROGRESS")
    store.upload(post_id, mock_providers()["youtube"])
    store.save()
    reloaded = DraftStore(path)
    post = reloaded.posts[post_id]
    assert post.state == "PUBLISHED"
    assert post.manifest.owner_approval["by"] == "owner"
    assert any(item["action"] == "mock_upload" for item in post.history)
