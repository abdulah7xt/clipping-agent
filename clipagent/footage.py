"""Authorized-footage gate.

Only local files inside the brief's allowed directories are accepted, and only
when the brief explicitly confirms authorization (confirmed=true plus a named
rights holder). Remote URLs and path traversal are rejected.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path

from .brief import CampaignBrief
from .usage import evaluate_usage_rules

VIDEO_EXTENSIONS = {".mp4", ".mov", ".m4v", ".mkv", ".webm", ".avi"}


@dataclass(frozen=True)
class FootageAsset:
    path: str
    campaign_relative: str
    authorized_by: str
    sha256: str
    size_bytes: int

    @property
    def name(self) -> str:
        return Path(self.path).name


@dataclass
class IngestResult:
    assets: list[FootageAsset] = field(default_factory=list)
    rejected: list[dict] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return bool(self.assets) and not self.errors


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _is_within(child: Path, parent: Path) -> bool:
    try:
        child.relative_to(parent)
        return True
    except ValueError:
        return False


def _is_remote(value: str) -> bool:
    lowered = value.strip().lower()
    return lowered.startswith(("http://", "https://", "ftp://", "rtmp://", "s3://", "gs://"))


def discover_footage(brief: CampaignBrief, campaign_dir: str | Path) -> IngestResult:
    """Resolve and authorize footage for a campaign brief."""
    result = IngestResult()
    base = Path(campaign_dir).resolve()
    spec = brief.footage

    if not spec.authorization.is_authorized():
        result.errors.append(
            "Footage authorization is not confirmed. Set footage.authorization.confirmed: true "
            "and footage.authorization.rights_holder to the owner/license reference in the brief."
        )
        return result

    campaign_rules = evaluate_usage_rules(brief, None)
    if not campaign_rules["ok"]:
        result.errors.append(
            "Footage usage rules block this campaign: " + "; ".join(campaign_rules["failures"])
        )
        return result

    if not spec.allowed_dirs:
        result.errors.append("No footage.allowed_dirs configured in the brief.")
        return result

    roots: list[Path] = []
    for raw_dir in spec.allowed_dirs:
        if _is_remote(raw_dir):
            result.rejected.append({"path": raw_dir, "reason": "remote locations are not allowed; use local authorized footage"})
            continue
        candidate = (base / raw_dir).resolve() if not Path(raw_dir).is_absolute() else Path(raw_dir).resolve()
        if not candidate.is_dir():
            result.errors.append(f"Allowed footage directory does not exist: {raw_dir} (resolved to {candidate})")
            continue
        roots.append(candidate)

    if not roots:
        if not result.errors:
            result.errors.append("No usable footage directories remain after validation.")
        return result

    authorized_by = f"{spec.authorization.rights_holder.strip()}"
    if spec.authorization.note.strip():
        authorized_by += f" — {spec.authorization.note.strip()}"

    def root_for(path: Path) -> Path | None:
        for root in roots:
            if _is_within(path, root):
                return root
        return None

    candidates: list[tuple[Path, bool]] = []
    if spec.assets:
        for raw_asset in spec.assets:
            if _is_remote(raw_asset):
                result.rejected.append({"path": raw_asset, "reason": "remote URLs are not downloaded; provide locally owned footage"})
                continue
            asset_path = Path(raw_asset)
            resolved = (asset_path if asset_path.is_absolute() else base / asset_path).resolve()
            candidates.append((resolved, True))
    else:
        for root in roots:
            for file_path in sorted(p for p in root.rglob("*") if p.is_file()):
                candidates.append((file_path.resolve(), False))

    seen: set[str] = set()
    for resolved, explicit in candidates:
        key = str(resolved).lower()
        if key in seen:
            continue
        seen.add(key)
        root = root_for(resolved)
        if root is None:
            result.rejected.append({"path": str(resolved), "reason": "outside the allowed footage directories"})
            continue
        if not resolved.is_file():
            result.rejected.append({"path": str(resolved), "reason": "file not found"})
            continue
        if resolved.suffix.lower() not in VIDEO_EXTENSIONS:
            if explicit:
                result.rejected.append({"path": str(resolved), "reason": f"unsupported video extension {resolved.suffix or '(none)'}"})
            continue
        usage = evaluate_usage_rules(brief, resolved)
        if not usage["ok"]:
            result.rejected.append(
                {
                    "path": str(resolved),
                    "reason": "footage usage rules: " + "; ".join(usage["failures"]),
                }
            )
            continue
        try:
            rel = str(resolved.relative_to(base))
        except ValueError:
            rel = str(resolved.relative_to(root))
        result.assets.append(
            FootageAsset(
                path=str(resolved),
                campaign_relative=rel,
                authorized_by=authorized_by,
                sha256=_sha256(resolved),
                size_bytes=resolved.stat().st_size,
            )
        )

    if not result.assets and not result.errors:
        result.errors.append(
            "No authorized video files found. Place owned footage in an allowed directory "
            f"({', '.join(spec.allowed_dirs)}) and confirm authorization in the brief."
        )
    return result


def ingest_manifest(brief: CampaignBrief, result: IngestResult) -> dict:
    return {
        "campaign_id": brief.campaign_id,
        "authorization": brief.footage.authorization.model_dump(),
        "usage_rules": brief.footage.usage_rules.model_dump(),
        "allowed_dirs": list(brief.footage.allowed_dirs),
        "assets": [
            {
                "path": a.path,
                "campaign_relative": a.campaign_relative,
                "authorized_by": a.authorized_by,
                "sha256": a.sha256,
                "size_bytes": a.size_bytes,
                "usage_checks": evaluate_usage_rules(brief, a.path)["checks"],
            }
            for a in result.assets
        ],
        "rejected": result.rejected,
        "errors": result.errors,
    }


def save_manifest(path: str | Path, manifest: dict) -> Path:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")
    return target
