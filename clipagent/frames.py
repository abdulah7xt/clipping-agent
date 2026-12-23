"""Deterministic frame evidence extraction with FFmpeg.

This produces frames, timestamps and provenance only. It performs NO semantic
visual understanding; that remains NOT_PERFORMED unless an approved local
vision model exists.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass
from pathlib import Path

from .config import Settings
from .media import MediaError, probe, run_command
from .util import utc_now

NOT_PERFORMED = "NOT_PERFORMED"


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


@dataclass
class FrameEvidence:
    source: str
    source_sha256: str
    duration: float
    fps: float
    frame_count: int
    timestamps: list[float]
    frames_dir: str
    contact_sheet: str
    provenance: str
    semantic_understanding: str = NOT_PERFORMED

    def to_dict(self) -> dict:
        return asdict(self)


def extract_frame_evidence(
    settings: Settings,
    source: str | Path,
    out_dir: str | Path,
    *,
    fps: float = 1.0,
    columns: int = 5,
    thumb_width: int = 270,
) -> FrameEvidence:
    """Extract sampled frames and a contact sheet into a NEW folder."""
    if not settings.ffmpeg_bin:
        raise MediaError("ffmpeg not found; cannot extract frames")
    if fps <= 0:
        raise ValueError("fps must be positive")
    out = Path(out_dir)
    if out.exists():
        raise FileExistsError(f"refusing to overwrite existing evidence folder: {out}")
    info = probe(settings, source)
    frames_dir = out / "frames"
    frames_dir.mkdir(parents=True)

    frames_cmd = [
        settings.ffmpeg_bin, "-y", "-hide_banner", "-loglevel", "error", "-nostats",
        "-i", str(source), "-vf", f"fps={fps:g},scale={int(thumb_width)}:-2",
        str(frames_dir / "frame-%04d.png"),
    ]
    proc = run_command(frames_cmd)
    if proc.returncode != 0:
        raise MediaError(f"frame extraction failed: {(proc.stderr or proc.stdout).strip()[-500:]}")

    frame_files = sorted(frames_dir.glob("frame-*.png"))
    timestamps = [round(index / fps, 3) for index in range(len(frame_files))]
    rows = max(1, (len(frame_files) + columns - 1) // columns)
    contact = out / "contact-sheet.png"
    tile_cmd = [
        settings.ffmpeg_bin, "-y", "-hide_banner", "-loglevel", "error", "-nostats",
        "-i", str(frames_dir / "frame-%04d.png"),
        "-vf", f"tile={columns}x{rows}", "-frames:v", "1", str(contact),
    ]
    proc = run_command(tile_cmd)
    if proc.returncode != 0 or not contact.is_file():
        raise MediaError(f"contact sheet failed: {(proc.stderr or proc.stdout).strip()[-500:]}")

    provenance = out / "frames.json"
    evidence = FrameEvidence(
        source=str(Path(source).resolve()),
        source_sha256=_sha256(Path(source)),
        duration=info.duration,
        fps=fps,
        frame_count=len(frame_files),
        timestamps=timestamps,
        frames_dir=str(frames_dir),
        contact_sheet=str(contact),
        provenance=str(provenance),
    )
    provenance.write_text(
        json.dumps(
            {
                **evidence.to_dict(),
                "generated_at": utc_now(),
                "sampling": {"fps": fps, "thumb_width": thumb_width, "columns": columns},
                "commands": {"frames": [str(part) for part in frames_cmd], "contact_sheet": [str(part) for part in tile_cmd]},
                "frame_sha256": {path.name: _sha256(path) for path in frame_files},
                "note": "Frame extraction only - no semantic visual understanding was performed.",
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    return evidence
