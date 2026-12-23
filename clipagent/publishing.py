"""Local publishing draft lifecycle with per-post manifests.

Mock providers only: this module has no network code and cannot publish to a
real account. Owner approval is bound to the exact manifest (asset hash,
platform, account, caption, privacy, disclosures, timing).
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .connectors.base import Privacy, SocialProvider, UploadRequest
from .util import utc_now

STATES = (
    "CREATED",
    "QA_PASSED",
    "PLATFORM_READY",
    "AWAITING_OWNER_APPROVAL",
    "UPLOAD_IN_PROGRESS",
    "PUBLISHED",
    "FAILED",
    "CANCELLED",
)
TRANSITIONS: dict[str, set[str]] = {
    "CREATED": {"QA_PASSED", "CANCELLED"},
    "QA_PASSED": {"PLATFORM_READY", "CANCELLED"},
    "PLATFORM_READY": {"AWAITING_OWNER_APPROVAL", "CANCELLED"},
    "AWAITING_OWNER_APPROVAL": {"UPLOAD_IN_PROGRESS", "CANCELLED"},
    "UPLOAD_IN_PROGRESS": {"PUBLISHED", "FAILED"},
    "FAILED": {"UPLOAD_IN_PROGRESS", "CANCELLED"},
    "PUBLISHED": set(),
    "CANCELLED": set(),
}


class PublishingError(RuntimeError):
    """Raised for an illegal transition or a stale/missing approval."""


@dataclass
class PostManifest:
    asset_path: str
    asset_sha256: str
    platform: str
    account: str
    caption: str
    privacy: str = Privacy.PRIVATE.value
    disclosures: tuple[str, ...] = ()
    scheduled_at: str | None = None
    owner_approval: dict | None = None

    def fingerprint(self) -> str:
        payload = {
            "asset_sha256": self.asset_sha256,
            "platform": self.platform,
            "account": self.account,
            "caption": self.caption,
            "privacy": self.privacy,
            "disclosures": list(self.disclosures),
            "scheduled_at": self.scheduled_at,
        }
        return hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()

    def approve(self, *, by: str, at: str | None = None) -> dict:
        record = {"by": by, "at": at or utc_now(), "fingerprint": self.fingerprint()}
        self.owner_approval = record
        return record

    def approval_is_valid(self) -> bool:
        return bool(self.owner_approval) and self.owner_approval.get("fingerprint") == self.fingerprint()


@dataclass
class DraftPost:
    id: str
    manifest: PostManifest
    state: str = "CREATED"
    history: list[dict] = field(default_factory=list)
    provider_post_id: str | None = None
    idempotency_key: str | None = None

    def to_dict(self) -> dict:
        return asdict(self)


class DraftStore:
    """In-memory draft posts, optionally persisted as JSON."""

    def __init__(self, path: Path | None = None):
        self.path = path
        self.posts: dict[str, DraftPost] = {}
        if path and path.is_file():
            data = json.loads(path.read_text(encoding="utf-8"))
            for post_id, item in (data.get("posts") or {}).items():
                manifest = PostManifest(**{**item["manifest"], "disclosures": tuple(item["manifest"].get("disclosures") or ())})
                self.posts[post_id] = DraftPost(
                    id=item["id"],
                    manifest=manifest,
                    state=item["state"],
                    history=list(item.get("history") or []),
                    provider_post_id=item.get("provider_post_id"),
                    idempotency_key=item.get("idempotency_key"),
                )

    def save(self) -> None:
        if not self.path:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(
            json.dumps({"posts": {key: post.to_dict() for key, post in self.posts.items()}}, indent=2),
            encoding="utf-8",
        )

    def _post(self, post_id: str) -> DraftPost:
        if post_id not in self.posts:
            raise PublishingError(f"unknown draft post {post_id!r}")
        return self.posts[post_id]

    def _log(self, post: DraftPost, action: str, **extra) -> None:
        post.history.append({"at": utc_now(), "action": action, "state": post.state, **extra})

    def create(self, manifest: PostManifest, post_id: str | None = None) -> DraftPost:
        post_id = post_id or f"post-{len(self.posts) + 1:04d}"
        if post_id in self.posts:
            raise PublishingError(f"draft post {post_id!r} already exists")
        post = DraftPost(id=post_id, manifest=manifest)
        self._log(post, "created")
        self.posts[post_id] = post
        self.save()
        return post

    def transition(self, post_id: str, target: str, *, note: str = "") -> DraftPost:
        post = self._post(post_id)
        if target not in TRANSITIONS.get(post.state, set()):
            raise PublishingError(f"illegal transition {post.state} -> {target}")
        if target == "UPLOAD_IN_PROGRESS" and not post.manifest.approval_is_valid():
            raise PublishingError("owner approval is missing or does not match the exact manifest")
        post.state = target
        self._log(post, "transition", target=target, note=note)
        self.save()
        return post

    def upload(self, post_id: str, provider: SocialProvider) -> DraftPost:
        post = self._post(post_id)
        if post.provider_post_id:
            return post  # idempotent: never upload twice
        if post.state != "UPLOAD_IN_PROGRESS":
            raise PublishingError(f"upload requires UPLOAD_IN_PROGRESS, state is {post.state}")
        if not post.manifest.approval_is_valid():
            raise PublishingError("owner approval is missing or stale")
        request = UploadRequest(
            asset_path=post.manifest.asset_path,
            asset_sha256=post.manifest.asset_sha256,
            caption=post.manifest.caption,
            privacy=Privacy(post.manifest.privacy),
            disclosures=post.manifest.disclosures,
        )
        result = provider.upload(request)
        post.idempotency_key = result.idempotency_key
        if result.status == "MOCKED":
            post.provider_post_id = result.post_id
            post.state = "PUBLISHED"
            self._log(post, "mock_upload", post_id=result.post_id)
        else:
            post.state = "FAILED"
            self._log(post, "mock_upload_failed", error=result.error)
        self.save()
        return post
