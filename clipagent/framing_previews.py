"""Non-destructive comparative framing previews for the current clips."""

from __future__ import annotations

import hashlib
import json
import math
import uuid
from pathlib import Path

from .brief import CampaignBrief
from .config import Settings
from .editorial_package import _safe_clip_id
from .media import MediaError
from .render import RenderError, render_clip
from .util import utc_now
from .workflow import campaign_out_dir, load_state

MODES = ("crop", "blur_pad", "motion")
MODE_LABELS = {"crop": "Crop (center)", "blur_pad": "Blur-pad (whole frame over blurred fill)", "motion": "Motion-guided crop"}


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _current_hashes(out_dir: Path, targets: list[str]) -> dict[str, str]:
    hashes: dict[str, str] = {}
    for clip_id in targets:
        clip_path = out_dir / "clips" / clip_id / "clip.mp4"
        if clip_path.is_file():
            hashes[clip_id] = _sha256_file(clip_path)
    return hashes


def _safe_preview_path(package: Path, relative: object) -> Path | None:
    if not isinstance(relative, str) or not relative.strip():
        return None
    try:
        candidate_rel = Path(relative)
        if candidate_rel.is_absolute() or any(part in ("..", "") for part in candidate_rel.parts):
            return None
        root = package.resolve()
        target = (package / candidate_rel).resolve()
        target.relative_to(root)
        if not target.is_file():
            return None
    except (OSError, ValueError):
        return None
    return target


def _inspect_entry(package: Path, out_dir: Path, entry: dict, digest: str) -> dict:
    status = "CURRENT"
    reason = ""
    entry_status = entry.get("status")
    original = entry.get("original_clip_sha256")
    if entry_status in ("MISSING", "INVALID"):
        status = entry_status
        reason = str(entry.get("error") or f"clip preview record is {entry_status}")
    elif not isinstance(original, str) or not original:
        status = "INVALID"
        reason = "manifest entry has no original clip hash"
    elif original.lower() != digest.lower():
        status = "STALE"
        reason = "previews were rendered for a previous clip hash and are not current"
    previews: dict[str, dict] = {}
    raw_previews = entry.get("previews") if isinstance(entry.get("previews"), dict) else {}
    for mode in MODES:
        item = raw_previews.get(mode)
        if not isinstance(item, dict):
            previews[mode] = {"status": "MISSING", "error": "mode was not produced"}
            continue
        mode_status = str(item.get("status") or "INVALID")
        if mode_status != "OK":
            previews[mode] = {
                "status": "FAILED" if mode_status == "FAILED" else "INVALID",
                "error": str(item.get("error") or "mode could not be produced"),
                "reframe": item.get("reframe"),
            }
            continue
        target = _safe_preview_path(package, item.get("path"))
        if target is None:
            previews[mode] = {"status": "INVALID", "error": "unsafe or missing preview path in manifest"}
            continue
        expected_sha = item.get("sha256")
        if not isinstance(expected_sha, str) or _sha256_file(target) != expected_sha.lower():
            previews[mode] = {"status": "INVALID", "error": "preview file hash does not match manifest"}
            continue
        try:
            rel = target.relative_to(out_dir.resolve()).as_posix()
        except ValueError:
            rel = ""
        previews[mode] = {
            "status": "OK",
            "url": rel,
            "sha256": expected_sha.lower(),
            "size_bytes": target.stat().st_size,
            "reframe": item.get("reframe") if isinstance(item.get("reframe"), dict) else {},
        }
    try:
        package_relative = package.resolve().relative_to(out_dir.resolve()).as_posix()
    except ValueError:
        package_relative = ""
    return {
        "status": status,
        "reason": reason,
        "package": package,
        "package_relative": package_relative,
        "original_clip_sha256": original if isinstance(original, str) else "",
        "previews": previews,
        "created_at": entry.get("created_at"),
    }


def current_framing_previews(out_dir: str | Path, clip_id: str, digest: str) -> dict:
    """Return the best inspected preview record for the CURRENT clip hash.

    Stale or invalid manifests are never silently presented as current.
    """
    out_path = Path(out_dir).resolve()
    base = out_path / "framing-previews"
    candidates: list[dict] = []
    if base.is_dir():
        manifests = sorted(base.glob("*/manifest.json"), key=lambda path: path.stat().st_mtime, reverse=True)
        for manifest_path in manifests:
            package = manifest_path.parent
            try:
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if not isinstance(manifest, dict):
                continue
            entries = manifest.get("clips")
            if not isinstance(entries, list):
                continue
            for entry in entries:
                if isinstance(entry, dict) and entry.get("clip_id") == clip_id:
                    inspected = _inspect_entry(package, out_path, entry, digest)
                    inspected["created_at"] = inspected.get("created_at") or manifest.get("created_at")
                    candidates.append(inspected)
                    break
    for candidate in candidates:
        if candidate["status"] == "CURRENT":
            return candidate
    if candidates:
        return candidates[0]
    return {
        "status": "MISSING",
        "reason": "no comparative framing previews have been generated for this clip",
        "previews": {mode: {"status": "MISSING", "error": "not generated"} for mode in MODES},
    }


def _entry_reusable(package: Path, out_dir: Path, entry: object, digest: str) -> bool:
    if not isinstance(entry, dict):
        return False
    recorded = entry.get("original_clip_sha256")
    if not isinstance(recorded, str) or recorded.lower() != digest.lower():
        return False
    inspected = _inspect_entry(package, out_dir, entry, digest)
    return inspected["status"] == "CURRENT" and all(
        inspected["previews"].get(mode, {}).get("status") == "OK" for mode in MODES
    )


def ensure_framing_previews(
    settings: Settings,
    brief: CampaignBrief,
    *,
    clip_ids: list[str] | None = None,
    root: str | Path | None = None,
    force: bool = False,
) -> Path:
    """Reuse a valid current preview package, otherwise render a new unique one."""
    out_dir = campaign_out_dir(settings, brief.campaign_id)
    state = load_state(out_dir, brief.campaign_id)
    inventory = state.get("clips") or {}
    requested = clip_ids if clip_ids is not None else list(inventory)
    targets = [_safe_clip_id(clip_id, inventory) for clip_id in requested]
    if not targets:
        raise ValueError("no clips found; run the pipeline first")
    base = Path(root) if root else out_dir / "framing-previews"
    hashes = _current_hashes(out_dir, targets)
    if not force and len(hashes) == len(targets) and base.is_dir():
        manifests = sorted(base.glob("*/manifest.json"), key=lambda path: path.stat().st_mtime, reverse=True)
        for manifest_path in manifests:
            package = manifest_path.parent
            try:
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            entries = {
                entry.get("clip_id"): entry
                for entry in (manifest.get("clips") or [])
                if isinstance(entry, dict) and isinstance(entry.get("clip_id"), str)
            }
            if all(
                clip_id in entries and _entry_reusable(package, out_dir, entries[clip_id], hashes[clip_id])
                for clip_id in targets
            ):
                return package
    return build_framing_previews(settings, brief, clip_ids=targets, root=root)


def build_framing_previews(
    settings: Settings,
    brief: CampaignBrief,
    *,
    clip_ids: list[str] | None = None,
    root: str | Path | None = None,
) -> Path:
    """Render crop/blur_pad/motion previews from each current clip's source window.

    Previews never replace the original clips and each run gets a unique folder.
    """
    out_dir = campaign_out_dir(settings, brief.campaign_id)
    state = load_state(out_dir, brief.campaign_id)
    inventory = state.get("clips") or {}
    requested = clip_ids if clip_ids is not None else list(inventory)
    targets = [_safe_clip_id(clip_id, inventory) for clip_id in requested]
    base = Path(root) if root else out_dir / "framing-previews"
    base.mkdir(parents=True, exist_ok=True)
    package = base / f"{utc_now().replace(':', '').replace('-', '')}-{uuid.uuid4().hex[:8]}"
    package.mkdir()
    manifest: dict = {
        "campaign_id": brief.campaign_id,
        "created_at": utc_now(),
        "note": "Comparative drafts only - not replacements for the reviewed clips.",
        "clips": [],
    }
    for clip_id in targets:
        clip_path = out_dir / "clips" / clip_id / "clip.mp4"
        if not clip_path.is_file():
            manifest["clips"].append(
                {
                    "clip_id": clip_id,
                    "status": "MISSING",
                    "error": "clip.mp4 is missing",
                    "created_at": utc_now(),
                    "previews": {mode: {"status": "FAILED", "error": "clip.mp4 is missing"} for mode in MODES},
                }
            )
            continue
        original_sha = _sha256_file(clip_path)
        try:
            meta = json.loads((clip_path.parent / "clip.json").read_text(encoding="utf-8"))
            if not isinstance(meta, dict):
                raise ValueError("clip.json is not an object")
            source = meta.get("source")
            media_meta = meta.get("media")
            if not isinstance(source, dict) or not isinstance(media_meta, dict):
                raise ValueError("clip.json is missing source/rendered-media facts")
            source_value = source.get("path")
            if not isinstance(source_value, str) or not source_value.strip():
                raise ValueError("clip.json has no source path")
            source_path = Path(source_value)
            start = float(source.get("start") if source.get("start") is not None else 0.0)
            duration = float(media_meta.get("duration") if media_meta.get("duration") is not None else 0.0)
            if not math.isfinite(start) or start < 0 or not math.isfinite(duration) or duration <= 0:
                raise ValueError("clip.json has invalid source start or rendered duration")
        except (OSError, json.JSONDecodeError, ValueError, TypeError) as exc:
            manifest["clips"].append(
                {
                    "clip_id": clip_id,
                    "status": "INVALID",
                    "error": f"clip metadata is missing or malformed: {exc}",
                    "original_clip_sha256": original_sha,
                    "created_at": utc_now(),
                    "previews": {mode: {"status": "FAILED", "error": "clip.json is missing or malformed"} for mode in MODES},
                }
            )
            continue
        record = {
            "clip_id": clip_id,
            "status": "OK",
            "original_clip_sha256": original_sha,
            "source_relative": source.get("campaign_relative"),
            "source_start": start,
            "source_end": source.get("end"),
            "duration": duration,
            "created_at": utc_now(),
            "previews": {},
        }
        for mode in MODES:
            target = package / clip_id / f"{mode}.mp4"
            target.parent.mkdir(parents=True, exist_ok=True)
            try:
                result = render_clip(
                    settings,
                    source=source_path,
                    output=target,
                    start=start,
                    duration=duration,
                    width=1080,
                    height=1920,
                    fps=30,
                    crf=30,
                    preset="ultrafast",
                    cues=[],
                    has_audio=bool(source.get("has_audio")),
                    reframe=mode,
                )
            except (RenderError, MediaError, OSError) as exc:
                record["previews"][mode] = {"status": "FAILED", "error": str(exc)[:300]}
                continue
            record["previews"][mode] = {
                "status": "OK",
                "mode": mode,
                "path": str(target.relative_to(package)).replace("\\", "/"),
                "sha256": _sha256_file(target),
                "size_bytes": target.stat().st_size,
                "reframe": result.get("reframe"),
            }
        record["stale"] = _sha256_file(clip_path) != original_sha
        manifest["clips"].append(record)
    (package / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return package
