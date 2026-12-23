"""Contract tests for the mock social providers."""

from __future__ import annotations

import hashlib
import socket
from pathlib import Path

import pytest

from clipagent.connectors import NOT_CONNECTED, Privacy, UploadRequest, mock_providers


@pytest.fixture
def asset(tmp_path: Path) -> tuple[Path, str]:
    path = tmp_path / "clip.mp4"
    path.write_bytes(b"deterministic mock media payload")
    return path, hashlib.sha256(path.read_bytes()).hexdigest()


def _request(asset, **kwargs) -> UploadRequest:
    path, digest = asset
    payload = dict(asset_path=str(path), asset_sha256=digest, caption="ForgeGUI MCP draft")
    payload.update(kwargs)
    return UploadRequest(**payload)


def test_all_providers_are_not_connected_and_default_private():
    providers = mock_providers()
    assert set(providers) == {"youtube", "instagram", "tiktok"}
    assert all(item.connection_status == NOT_CONNECTED for item in providers.values())
    assert UploadRequest(asset_path="x", asset_sha256="y", caption="z").privacy == Privacy.PRIVATE


def test_youtube_mock_accepts_private_upload(asset):
    provider = mock_providers()["youtube"]
    result = provider.upload(_request(asset))
    assert result.status == "MOCKED"
    assert result.post_id == "mock-youtube-1"
    assert provider.status(result.post_id) == "MOCKED"


def test_instagram_rejects_private_and_accepts_explicit_public(asset):
    provider = mock_providers()["instagram"]
    rejected = provider.upload(_request(asset))
    assert rejected.status == "REJECTED"
    assert "privacy" in rejected.error
    accepted = provider.upload(_request(asset, privacy=Privacy.PUBLIC))
    assert accepted.status == "MOCKED"


def test_upload_is_idempotent(asset):
    provider = mock_providers()["youtube"]
    first = provider.upload(_request(asset))
    second = provider.upload(_request(asset))
    assert first.post_id == second.post_id
    assert len(provider.posts) == 1
    assert len(provider.calls) == 1


def test_validation_rejects_long_caption_and_missing_asset(asset):
    provider = mock_providers()["instagram"]
    long_caption = provider.upload(_request(asset, caption="x" * 3000, privacy=Privacy.PUBLIC))
    assert long_caption.status == "REJECTED"
    missing = provider.upload(
        UploadRequest(asset_path="missing.mp4", asset_sha256="abc", caption="x", privacy=Privacy.PUBLIC)
    )
    assert missing.status == "REJECTED"
    assert "asset not found" in missing.error


def test_transient_failure_then_retry(asset):
    provider = mock_providers()["youtube"]
    provider.fail_next = True
    failed = provider.upload(_request(asset))
    assert failed.status == "FAILED"
    assert provider.posts == {}
    retried = provider.upload(_request(asset))
    assert retried.status == "MOCKED"


def test_mocks_do_not_open_network_connections(asset, monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("network access attempted")

    monkeypatch.setattr(socket, "socket", forbidden)
    providers = mock_providers()
    assert providers["youtube"].upload(_request(asset)).status == "MOCKED"
    assert providers["instagram"].upload(_request(asset, privacy=Privacy.PUBLIC)).status == "MOCKED"
