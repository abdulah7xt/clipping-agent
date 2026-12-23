"""Build platform-labelled draft packages from one validated master.

Local files only: no upload, no account access and no network. Identical master
copies are labelled as reused, never as unique per-platform edits.
"""

from __future__ import annotations

import hashlib
import json
import shutil
from dataclasses import dataclass
from pathlib import Path

from .platforms import PROFILES, PlatformDecision, evaluate_all, overall_decision
from .util import utc_now


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


@dataclass
class ExportResult:
    package_dir: Path
    manifest_path: Path
    decisions_path: Path
    decisions: dict[str, PlatformDecision]
    files: dict[str, str]
    overall: str


def _caption_for(platform_id: str, caption: str, title: str, decision: PlatformDecision) -> str:
    if platform_id == "youtube_shorts":
        reasons = "; ".join(decision.reasons) or "platform is not approved by the current campaign configuration"
        return (
            "INTERNAL PREVIEW - NOT CAMPAIGN-APPROVED\n"
            f"Title: {title or caption[:90]}\n"
            f"{reasons}\n"
        )
    return caption


def build_platform_package(
    master: Path,
    out_dir: Path,
    *,
    media: dict,
    caption: str,
    title: str = "",
    hashtags: int = 0,
    margin_fraction: float | None = None,
    campaign_channels: tuple[str, ...] = (),
) -> ExportResult:
    """Create one draft subfolder per platform plus a SHA-256 manifest."""
    master = Path(master)
    out_dir = Path(out_dir)
    if not master.is_file() or master.stat().st_size == 0:
        raise ValueError(f"master is missing or empty: {master}")
    if out_dir.exists():
        raise FileExistsError(f"refusing to overwrite existing package directory: {out_dir}")

    decisions = evaluate_all(
        width=int(media["width"]),
        height=int(media["height"]),
        duration=float(media["duration"]),
        extension=str(media.get("extension") or master.suffix),
        video_codec=str(media.get("video_codec") or "h264"),
        audio_codec=str(media.get("audio_codec") or "aac"),
        has_audio=bool(media.get("has_audio", True)),
        caption=caption,
        title=title,
        hashtags=hashtags,
        margin_fraction=margin_fraction,
        campaign_channels=campaign_channels,
    )
    master_hash = _sha256(master)
    out_dir.mkdir(parents=True)
    files: dict[str, str] = {}
    for platform_id, profile in PROFILES.items():
        decision = decisions[platform_id]
        folder = out_dir / platform_id
        folder.mkdir()
        video_name = f"{platform_id}-draft{master.suffix.lower()}"
        shutil.copyfile(master, folder / video_name)
        (folder / "caption.txt").write_text(
            _caption_for(platform_id, caption, title, decision), encoding="utf-8"
        )
        (folder / "metadata.json").write_text(
            json.dumps(
                {
                    "platform": platform_id,
                    "label": profile.label,
                    "decision": decision.decision,
                    "reasons": decision.reasons,
                    "master_sha256": master_hash,
                    "edit_uniqueness": "SAME MASTER REUSED - not a unique platform edit",
                    "campaign_approved": profile.campaign_approved,
                    "published": False,
                    "generated_at": utc_now(),
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        for path in sorted(folder.iterdir()):
            files[str(path.relative_to(out_dir)).replace("\\", "/")] = _sha256(path)

    decisions_path = out_dir / "decisions.json"
    decisions_path.write_text(
        json.dumps(
            {
                "overall": overall_decision(decisions),
                "master_sha256": master_hash,
                "platforms": {key: item.to_dict() for key, item in decisions.items()},
                "published": False,
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    files["decisions.json"] = _sha256(decisions_path)

    manifest_path = out_dir / "MANIFEST.sha256"
    manifest_path.write_text(
        "\n".join(f"{digest}  {rel}" for rel, digest in sorted(files.items())) + "\n",
        encoding="utf-8",
    )
    return ExportResult(
        package_dir=out_dir,
        manifest_path=manifest_path,
        decisions_path=decisions_path,
        decisions=decisions,
        files=files,
        overall=overall_decision(decisions),
    )
