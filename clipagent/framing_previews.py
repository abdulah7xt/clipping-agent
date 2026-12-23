"""Non-destructive comparative framing previews for the current clips."""

from __future__ import annotations

import hashlib
import json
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


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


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
            raise FileNotFoundError(f"{clip_id}: clip.mp4 is missing")
        original_sha = _sha256_file(clip_path)
        meta = json.loads((clip_path.parent / "clip.json").read_text(encoding="utf-8"))
        source = meta.get("source") or {}
        source_path = Path(str(source.get("path") or ""))
        start = float(source.get("start") or 0.0)
        duration = float((meta.get("media") or {}).get("duration") or 0.0)
        record = {
            "clip_id": clip_id,
            "original_clip_sha256": original_sha,
            "source_relative": source.get("campaign_relative"),
            "source_start": start,
            "source_end": source.get("end"),
            "duration": duration,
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
                "path": str(target.relative_to(package)).replace("\\", "/"),
                "sha256": _sha256_file(target),
                "size_bytes": target.stat().st_size,
                "reframe": result.get("reframe"),
            }
        record["stale"] = _sha256_file(clip_path) != original_sha
        manifest["clips"].append(record)
    (package / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return package
