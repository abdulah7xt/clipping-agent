"""Local mock social provider adapters. They never open a network connection."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from pathlib import Path

from .base import NOT_CONNECTED, Privacy, UploadRequest, UploadResult


@dataclass
class MockProvider:
    id: str
    max_caption: int
    supported_privacy: frozenset[Privacy]
    connection_status: str = NOT_CONNECTED
    fail_next: bool = False
    calls: list[UploadRequest] = field(default_factory=list)
    posts: dict[str, str] = field(default_factory=dict)

    def validate(self, request: UploadRequest) -> list[str]:
        errors: list[str] = []
        if not request.asset_sha256:
            errors.append("asset_sha256 is required")
        if not Path(request.asset_path).is_file():
            errors.append(f"asset not found: {request.asset_path}")
        if len(request.caption) > self.max_caption:
            errors.append(f"caption {len(request.caption)} > {self.max_caption}")
        if request.privacy not in self.supported_privacy:
            errors.append(
                f"privacy {request.privacy.value!r} not supported (allowed: "
                + ", ".join(sorted(item.value for item in self.supported_privacy))
                + ")"
            )
        return errors

    def _key(self, request: UploadRequest) -> str:
        payload = "|".join(
            [self.id, request.asset_sha256, request.caption, request.privacy.value, request.title]
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def upload(self, request: UploadRequest) -> UploadResult:
        errors = self.validate(request)
        if errors:
            return UploadResult(provider=self.id, status="REJECTED", error="; ".join(errors))
        key = self._key(request)
        if key in self.posts:
            return UploadResult(
                provider=self.id, status="MOCKED", post_id=self.posts[key],
                idempotency_key=key,
            )
        if self.fail_next:
            self.fail_next = False
            return UploadResult(provider=self.id, status="FAILED", error="mock transport failure", idempotency_key=key)
        post_id = f"mock-{self.id}-{len(self.posts) + 1}"
        self.posts[key] = post_id
        self.calls.append(request)
        return UploadResult(provider=self.id, status="MOCKED", post_id=post_id, idempotency_key=key)

    def status(self, post_id: str) -> str:
        return "MOCKED" if post_id in self.posts.values() else "UNKNOWN"


def mock_providers() -> dict[str, MockProvider]:
    """The three campaign-relevant providers, all NOT_CONNECTED."""
    return {
        "youtube": MockProvider(
            "youtube",
            max_caption=5000,
            supported_privacy=frozenset({Privacy.PRIVATE, Privacy.UNLISTED, Privacy.PUBLIC}),
        ),
        "instagram": MockProvider(
            "instagram",
            max_caption=2200,
            supported_privacy=frozenset({Privacy.PUBLIC}),
        ),
        "tiktok": MockProvider(
            "tiktok",
            max_caption=2200,
            supported_privacy=frozenset({Privacy.PUBLIC}),
        ),
    }
