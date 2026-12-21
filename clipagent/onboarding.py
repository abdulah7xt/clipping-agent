"""Beginner-friendly campaign scaffolding (``python -m clipagent new``).

Creates a self-contained campaign folder with copied footage, an optional logo
and a valid ``brief.yaml`` so the next step is simply ``run``.
"""

from __future__ import annotations

import filecmp
import shutil
from pathlib import Path
from typing import Iterable

import yaml

from .brief import BriefError, CampaignBrief, parse_brief_data, slugify
from .config import Settings
from .footage import VIDEO_EXTENSIONS


def resolve_campaign_dir(settings: Settings, target: str | Path) -> Path:
    raw = Path(target).expanduser()
    if raw.is_absolute():
        return raw.resolve()
    if len(raw.parts) == 1:
        return (settings.campaigns_dir / raw).resolve()
    return (Path.cwd() / raw).resolve()


def _unique_destination(dest_dir: Path, name: str) -> Path:
    dest_dir.mkdir(parents=True, exist_ok=True)
    candidate = dest_dir / name
    if not candidate.exists():
        return candidate
    stem, suffix = candidate.stem, candidate.suffix
    for counter in range(2, 1000):
        alternative = dest_dir / f"{stem}-{counter}{suffix}"
        if not alternative.exists():
            return alternative
    raise BriefError(f"Too many files named like {name} in {dest_dir}")


def _copy_file(source: Path, dest_dir: Path, *, skip_if_same_path: bool = True) -> Path:
    source = source.resolve()
    dest_dir = dest_dir.resolve()
    if skip_if_same_path and source.parent == dest_dir:
        return source
    existing = dest_dir / source.name
    if existing.is_file():
        try:
            if filecmp.cmp(source, existing, shallow=False):
                return existing
        except OSError:
            pass
    destination = _unique_destination(dest_dir, source.name)
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, destination)
    return destination


def _collect_footage(paths: Iterable[str | Path]) -> list[Path]:
    files: list[Path] = []
    for raw in paths:
        path = Path(raw).expanduser()
        if path.is_dir():
            videos = sorted(
                p for p in path.iterdir() if p.is_file() and p.suffix.lower() in VIDEO_EXTENSIONS
            )
            if not videos:
                raise BriefError(f"No supported video files found in folder: {path}")
            files.extend(videos)
        elif path.is_file():
            if path.suffix.lower() not in VIDEO_EXTENSIONS:
                raise BriefError(
                    f"Unsupported footage file type {path.suffix or '(none)'}: {path} "
                    f"(supported: {', '.join(sorted(VIDEO_EXTENSIONS))})"
                )
            files.append(path)
        else:
            raise BriefError(f"Footage path not found: {path}")
    if not files:
        raise BriefError("At least one footage file or folder is required.")
    return files


def create_campaign(
    settings: Settings,
    target_dir: str | Path,
    *,
    title: str,
    footage_paths: Iterable[str | Path],
    logo_path: str | Path | None = None,
    description: str = "",
    campaign_id: str | None = None,
    mandatory_phrases: Iterable[str] = (),
    hashtags: Iterable[str] = (),
    mentions: Iterable[str] = (),
    clips: int = 2,
    duration_min: float = 5.0,
    duration_max: float = 12.0,
    aspect_ratio: str = "9:16",
    rights_holder: str = "",
    rights_note: str = "",
    tone: str = "",
    subtitles: bool = True,
    usage_rules: dict | None = None,
    force: bool = False,
) -> dict:
    """Create a campaign folder and brief from simple inputs; returns paths."""
    title = (title or "").strip()
    if not title:
        raise BriefError("A campaign title is required.")
    campaign_dir = resolve_campaign_dir(settings, target_dir)
    brief_path = campaign_dir / "brief.yaml"
    if brief_path.exists() and not force:
        raise BriefError(
            f"A brief already exists at {brief_path}. Choose another campaign name or pass --force."
        )

    source_files = _collect_footage(footage_paths)
    footage_dir = campaign_dir / "footage"
    copied_footage: list[str] = []
    for source in source_files:
        destination = _copy_file(source, footage_dir)
        copied_footage.append(destination.relative_to(campaign_dir).as_posix())

    logo_asset: str | None = None
    if logo_path:
        raw_logo = Path(logo_path).expanduser()
        if not raw_logo.is_file():
            raise BriefError(f"Logo file not found: {raw_logo}")
        destination = _copy_file(raw_logo, campaign_dir / "assets")
        logo_asset = destination.relative_to(campaign_dir).as_posix()

    resolved_id = slugify(campaign_id or title)
    data: dict = {
        "campaign_id": resolved_id,
        "title": title,
        "description": (description or "").strip(),
        "mandatory_phrases": [p.strip() for p in mandatory_phrases if p and p.strip()],
        "hashtags": [h.strip() for h in hashtags if h and h.strip()],
        "mentions": [m.strip() for m in mentions if m and m.strip()],
        "logo": {
            "required": logo_asset is not None,
            **({"asset": logo_asset} if logo_asset else {}),
            "position": "bottom-right",
        },
        "footage": {
            "allowed_dirs": ["footage"],
            "assets": [],
            "authorization": {
                "confirmed": True,
                "rights_holder": (rights_holder or "").strip() or "Campaign owner (self-supplied footage)",
                "note": (rights_note or "").strip() or "Confirmed via clipagent new setup.",
            },
        },
        "audience": {"geographies": [], "demographics": [], "languages": []},
        "aspect_ratio": (aspect_ratio or "9:16").replace(" ", ""),
        "duration": {"min": float(duration_min), "max": float(duration_max)},
        "selection": {"clip_count": int(clips), "scene_threshold": 0.3},
        "subtitles_enabled": bool(subtitles),
        "caption": {"max_length": 2200},
    }
    cleaned_rules = {key: value for key, value in (usage_rules or {}).items() if value not in (None, "", [], 0)}
    if cleaned_rules:
        data["footage"]["usage_rules"] = cleaned_rules
    if (tone or "").strip():
        data["caption"]["tone"] = tone.strip()

    brief = parse_brief_data(data)
    campaign_dir.mkdir(parents=True, exist_ok=True)
    header = (
        "# Campaign brief generated by `python -m clipagent new`.\n"
        "# Edit any value, then run: python -m clipagent run <this file>\n"
    )
    brief_path.write_text(
        header + yaml.safe_dump(data, sort_keys=False, allow_unicode=True),
        encoding="utf-8",
    )
    return {
        "campaign_dir": campaign_dir,
        "brief_path": brief_path,
        "brief": brief,
        "footage_files": copied_footage,
        "logo_asset": logo_asset,
    }
