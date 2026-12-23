"""Common provider interface for social connectors.

Only local mock implementations exist. Real OAuth/account access is an owner
approval gate and is never implemented here.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Protocol

NOT_CONNECTED = "NOT_CONNECTED"


class Privacy(str, Enum):
    PRIVATE = "private"
    UNLISTED = "unlisted"
    PUBLIC = "public"


@dataclass(frozen=True)
class UploadRequest:
    asset_path: str
    asset_sha256: str
    caption: str
    privacy: Privacy = Privacy.PRIVATE
    title: str = ""
    disclosures: tuple[str, ...] = ()


@dataclass
class UploadResult:
    provider: str
    status: str  # MOCKED | FAILED | REJECTED
    post_id: str | None = None
    error: str = ""
    idempotency_key: str = ""


class ProviderError(RuntimeError):
    """Base provider error."""


class ProviderNotConnected(ProviderError):
    """Raised when a real provider action is attempted without authorization."""


class SocialProvider(Protocol):
    id: str
    connection_status: str

    def validate(self, request: UploadRequest) -> list[str]: ...

    def upload(self, request: UploadRequest) -> UploadResult: ...

    def status(self, post_id: str) -> str: ...
