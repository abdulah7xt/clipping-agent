"""Campaign validation engine and JSON/Markdown reports.

Every check returns a pass/fail/warn status plus, on failure, a concrete fix.
Validation is independent of caption generation and rendering: it re-probes
the rendered file and re-hashes the source footage from disk.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .brief import CampaignBrief
from .captions import HASHTAG_RE, MAX_INSTAGRAM_HASHTAGS, contains_phrase
from .config import Settings
from .media import MediaError, MediaInfo, probe
from .quality import (
    BLUR_FAIL,
    BLUR_WARN,
    SILENT_MAX_DB,
    SILENT_MEAN_DB,
    QualityReport,
    analyze_media_quality,
)
from .usage import evaluate_usage_rules
from .util import utc_now

DURATION_TOLERANCE = 0.25
FPS_TOLERANCE = 0.5
MIN_VIDEO_BYTES = 1024
REQUIRED_VIDEO_CODEC = "h264"
REQUIRED_PIX_FMT = "yuv420p"
CAPTION_HARD_LIMIT = 2200

# Audio peak/clipping gate (dBFS).
AUDIO_PEAK_FAIL_DB = -0.1
AUDIO_PEAK_WARN_DB = -1.0

# Subtitle timing gates.
SUBTITLE_COVERAGE_FAIL = 0.5
SUBTITLE_COVERAGE_WARN = 0.8
BRANDING_MIN_SECONDS = 2.0


@dataclass
class Check:
    id: str
    status: str  # "pass" | "fail" | "warn"
    message: str
    fix: str = ""
    details: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict:
        payload: dict[str, Any] = {"id": self.id, "status": self.status, "message": self.message}
        if self.fix:
            payload["fix"] = self.fix
        if self.details:
            payload["details"] = self.details
        return payload


class _Checks:
    def __init__(self) -> None:
        self.items: list[Check] = []

    def add(self, check_id: str, ok: bool, message: str, *, fix: str = "", warn: bool = False, details: dict | None = None) -> None:
        if ok:
            self.items.append(Check(check_id, "pass", message, details=details or {}))
        else:
            self.items.append(Check(check_id, "warn" if warn else "fail", message, fix=fix, details=details or {}))


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _inside_allowed_roots(source: Path, brief: CampaignBrief, campaign_dir: Path) -> bool:
    resolved = source.resolve()
    for raw in brief.footage.allowed_dirs:
        low = raw.strip().lower()
        if low.startswith(("http://", "https://", "ftp://", "rtmp://", "s3://", "gs://")):
            continue
        root = Path(raw)
        root = (root if root.is_absolute() else campaign_dir / root).resolve()
        if resolved == root or root in resolved.parents:
            return True
    return False


def _find_hashtags(text: str) -> list[str]:
    return [tag for tag in HASHTAG_RE.findall(text or "")]


_QUALITY_CACHE: dict[tuple, QualityReport] = {}


def _rendered_quality(settings: Settings, path: Path, info: MediaInfo) -> QualityReport:
    """Analyze a rendered clip once per (path, mtime, size, settings) combination."""
    try:
        stat = path.stat()
        mtime, size = stat.st_mtime_ns, stat.st_size
    except OSError:
        mtime, size = 0, 0
    key = (
        settings.ffmpeg_bin,
        str(path.resolve()),
        mtime,
        size,
        bool(info.has_audio),
        round(float(info.duration), 3),
    )
    cached = _QUALITY_CACHE.get(key)
    if cached is not None:
        return cached
    report = analyze_media_quality(
        settings,
        path,
        has_audio=bool(info.has_audio),
        duration=float(info.duration),
    )
    if len(_QUALITY_CACHE) >= 128:
        _QUALITY_CACHE.clear()
    _QUALITY_CACHE[key] = report
    return report


def _seconds(value: float) -> str:
    return f"{max(0.0, value):.2f}s"


# --- Phase 3 gate helpers (pure, unit-tested) -----------------------------


def classify_audio_peak(peak_db: float | None) -> tuple[str, str]:
    """Classify the measured audio peak as pass/warn/fail."""
    if peak_db is None:
        return "warn", "Audio peak level could not be measured."
    if peak_db >= AUDIO_PEAK_FAIL_DB:
        return "fail", f"Audio is clipping or at full scale (peak {peak_db:g} dBFS)."
    if peak_db >= AUDIO_PEAK_WARN_DB:
        return "warn", f"Audio peak is close to full scale (peak {peak_db:g} dBFS)."
    return "pass", f"No audio clipping (peak {peak_db:g} dBFS)."


_ASS_TIME_RE = re.compile(r"^(\d+):(\d{2}):(\d{2})\.(\d{2})$")


def _ass_seconds(value: str) -> float | None:
    match = _ASS_TIME_RE.match(value.strip())
    if not match:
        return None
    hours, minutes, seconds, centiseconds = (int(part) for part in match.groups())
    return hours * 3600 + minutes * 60 + seconds + centiseconds / 100.0


def parse_ass_cues(text: str) -> list[tuple[float, float, str]]:
    """Extract (start, end, text) from ASS Dialogue lines."""
    cues: list[tuple[float, float, str]] = []
    for line in (text or "").splitlines():
        if not line.startswith("Dialogue:"):
            continue
        parts = line.split(",", 9)
        if len(parts) < 10:
            continue
        start = _ass_seconds(parts[1])
        end = _ass_seconds(parts[2])
        cue_text = parts[9].strip()
        if start is not None and end is not None and end > start and cue_text:
            cues.append((start, end, cue_text))
    return cues


def cue_coverage(cues: list[tuple[float, float, str]], duration: float) -> float:
    """Fraction of the clip covered by at least one subtitle cue."""
    if duration <= 0:
        return 0.0
    intervals = sorted(
        (max(0.0, start), min(duration, end)) for start, end, _text in cues if end > start
    )
    covered = 0.0
    current_start: float | None = None
    current_end = 0.0
    for start, end in intervals:
        if current_start is None or start > current_end:
            if current_start is not None:
                covered += current_end - current_start
            current_start, current_end = start, end
        else:
            current_end = max(current_end, end)
    if current_start is not None:
        covered += current_end - current_start
    return min(1.0, covered / duration)


def phrase_visible_seconds(cues: list[tuple[float, float, str]], phrase: str) -> float:
    return sum(end - start for start, end, text in cues if contains_phrase(text, phrase))


def classify_coverage(ratio: float) -> tuple[str, str]:
    if ratio < SUBTITLE_COVERAGE_FAIL:
        return (
            "fail",
            f"Subtitle cues cover only {ratio:.0%} of the clip (minimum {SUBTITLE_COVERAGE_FAIL:.0%}).",
        )
    if ratio < SUBTITLE_COVERAGE_WARN:
        return (
            "warn",
            f"Subtitle cues cover {ratio:.0%} of the clip (recommended {SUBTITLE_COVERAGE_WARN:.0%}+).",
        )
    return "pass", f"Subtitle cues cover {ratio:.0%} of the clip."


def summarize_branding(
    cues: list[tuple[float, float, str]], phrases: list[str]
) -> tuple[str, str, dict]:
    """Worst-case status for how long each required on-screen phrase is visible."""
    if not phrases:
        return "pass", "No mandatory on-screen text is configured.", {}
    visible = {phrase: round(phrase_visible_seconds(cues, phrase), 2) for phrase in phrases}
    worst = min(visible.values())
    summary = "; ".join(f'"{phrase}" {seconds:g}s' for phrase, seconds in visible.items())
    if worst <= 0:
        return "fail", f"Required on-screen text is never fully visible: {summary}.", visible
    if worst < BRANDING_MIN_SECONDS:
        return (
            "warn",
            f"Required on-screen text is visible for less than {BRANDING_MIN_SECONDS:g}s: {summary}.",
            visible,
        )
    return "pass", f"Required on-screen text is visible: {summary}.", visible


def validate_clip(
    settings: Settings,
    brief: CampaignBrief,
    campaign_dir: Path,
    out_dir: Path,
    meta: dict,
) -> dict:
    c = _Checks()
    clip_id = str(meta.get("clip_id") or "unknown")
    render = meta.get("render") or {}
    source = meta.get("source") or {}
    caption = meta.get("caption") or {}
    target_w, target_h = brief.resolved_dimensions()

    # --- rendered media -------------------------------------------------
    media_rel = str((meta.get("media") or {}).get("path") or f"clips/{clip_id}/clip.mp4")
    media_path = (out_dir / media_rel).resolve()
    file_ok = media_path.is_file() and media_path.stat().st_size > 0
    c.add(
        "media.file",
        file_ok,
        f"Rendered file found ({media_rel})." if file_ok else f"Rendered file is missing or empty: {media_rel}.",
        fix=f"Re-render this clip: python -m clipagent run <brief> (expected output {media_rel}).",
        details={"path": media_rel},
    )

    info: MediaInfo | None = None
    if file_ok:
        try:
            info = probe(settings, media_path)
            c.add("media.probe", True, f"ffprobe read the file ({info.width}x{info.height}, {info.duration:g}s, {info.video_codec}).")
        except MediaError as exc:
            c.add("media.probe", False, f"ffprobe could not read the rendered file: {exc}",
                  fix="Re-render this clip; the current file is unreadable or not a valid video.")
    else:
        c.add("media.probe", False, "Cannot probe a missing rendered file.", fix="Re-render this clip first.")

    if info is not None:
        dims_ok = info.width == target_w and info.height == target_h
        c.add(
            "media.dimensions",
            dims_ok,
            f"Resolution {info.width}x{info.height} matches the campaign target {target_w}x{target_h} ({brief.aspect_ratio})."
            if dims_ok
            else f"Resolution is {info.width}x{info.height}, expected {target_w}x{target_h} ({brief.aspect_ratio}).",
            fix=f"Re-render with export dimensions {target_w}x{target_h} (check aspect_ratio and export.width/height in the brief).",
            details={"actual": f"{info.width}x{info.height}", "expected": f"{target_w}x{target_h}"},
        )

        low, high = brief.duration.min_seconds, brief.duration.max_seconds
        dur_ok = (low - DURATION_TOLERANCE) <= info.duration <= (high + DURATION_TOLERANCE)
        c.add(
            "media.duration",
            dur_ok,
            f"Duration {info.duration:g}s is within {low:g}-{high:g}s." if dur_ok
            else f"Duration {info.duration:g}s is outside the allowed {low:g}-{high:g}s window (tolerance {DURATION_TOLERANCE}s).",
            fix=f"Choose a clip window between {low:g}s and {high:g}s (duration.min/duration.max in the brief) and re-render.",
            details={"duration": info.duration, "min": low, "max": high},
        )

        codec_ok = info.video_codec == REQUIRED_VIDEO_CODEC and info.pix_fmt == REQUIRED_PIX_FMT
        c.add(
            "media.codec",
            codec_ok,
            f"Video codec {info.video_codec}/{info.pix_fmt or 'unknown'} is export-compatible." if codec_ok
            else f"Video codec is {info.video_codec or 'unknown'}/{info.pix_fmt or 'unknown'}, expected {REQUIRED_VIDEO_CODEC}/{REQUIRED_PIX_FMT}.",
            fix="Re-render with the built-in H.264/yuv420p export settings (do not replace clip.mp4 with an arbitrary encode).",
        )

        fps_ok = abs(info.fps - brief.export.fps) <= FPS_TOLERANCE
        c.add(
            "media.fps",
            fps_ok,
            f"Frame rate {info.fps:g} fps matches the target {brief.export.fps} fps." if fps_ok
            else f"Frame rate is {info.fps:g} fps, expected {brief.export.fps} fps.",
            fix=f"Re-render with export.fps={brief.export.fps}; the render step converts the source frame rate.",
        )

        c.add(
            "media.audio_track",
            info.has_audio,
            f"Audio track present ({info.audio_codec or 'aac'})." if info.has_audio
            else "No audio track detected in the rendered clip.",
            fix="Re-render this clip; the render step adds a silent AAC track when the source has no audio.",
            warn=True,
        )

        size_ok = info.size_bytes >= MIN_VIDEO_BYTES
        c.add(
            "media.file_size",
            size_ok,
            f"File size {info.size_bytes} bytes is plausible." if size_ok
            else f"File size {info.size_bytes} bytes looks truncated or empty.",
            fix="Re-render this clip; check the ffmpeg log for errors or disk space.",
        )

        # --- rendered video/audio quality (independent FFmpeg analysis) ---
        quality = _rendered_quality(settings, media_path, info)
        if quality.error:
            c.add(
                "media.quality",
                False,
                f"Visual/audio quality analysis could not run: {quality.error}",
                fix="Re-run validate; if this persists, re-render the clip with the bundled FFmpeg.",
                warn=True,
            )
        else:
            wq = quality.window(0.0, info.duration)
            black_total = sum(item.duration for item in quality.black_intervals)
            if wq.black_ratio >= 0.5:
                c.add(
                    "media.black_frames",
                    False,
                    f"Clip is mostly black ({wq.black_ratio:.0%} of the duration; {_seconds(black_total)} total).",
                    fix="Select a window without black frames or re-render from the intended source range.",
                    details={"black_ratio": wq.black_ratio, "black_seconds": round(black_total, 3)},
                )
            elif wq.black_ratio >= 0.15:
                c.add(
                    "media.black_frames",
                    False,
                    f"Clip contains noticeable black frames ({wq.black_ratio:.0%} of the duration; {_seconds(black_total)} total).",
                    fix="Check the source around this window and choose a cleaner range if the black frames are unintended.",
                    warn=True,
                    details={"black_ratio": wq.black_ratio, "black_seconds": round(black_total, 3)},
                )
            else:
                c.add(
                    "media.black_frames",
                    True,
                    "No significant black frames detected.",
                    details={"black_ratio": wq.black_ratio, "black_seconds": round(black_total, 3)},
                )

            frozen_total = sum(item.duration for item in quality.freeze_intervals)
            if wq.frozen_ratio >= 0.8:
                c.add(
                    "media.frozen",
                    False,
                    f"Clip is almost entirely frozen ({wq.frozen_ratio:.0%} of the duration; {_seconds(frozen_total)} total).",
                    fix="Pick a window with motion, or replace footage that is a still image encoded as video.",
                    details={"frozen_ratio": wq.frozen_ratio, "frozen_seconds": round(frozen_total, 3)},
                )
            elif wq.frozen_ratio >= 0.4:
                c.add(
                    "media.frozen",
                    False,
                    f"Clip has long frozen stretches ({wq.frozen_ratio:.0%} of the duration; {_seconds(frozen_total)} total).",
                    fix="Prefer a source window with continuous motion if the freeze is not intentional.",
                    warn=True,
                    details={"frozen_ratio": wq.frozen_ratio, "frozen_seconds": round(frozen_total, 3)},
                )
            else:
                c.add(
                    "media.frozen",
                    True,
                    "No extended frozen frames detected.",
                    details={"frozen_ratio": wq.frozen_ratio, "frozen_seconds": round(frozen_total, 3)},
                )

            blur_value = wq.sharpness
            if blur_value is None:
                c.add(
                    "media.sharpness",
                    True,
                    "Sharpness metric was not produced by FFmpeg for this clip.",
                )
            elif blur_value > BLUR_FAIL:
                c.add(
                    "media.sharpness",
                    False,
                    f"Clip looks heavily blurred or out of focus (blur metric {blur_value:g}, fail above {BLUR_FAIL:g}).",
                    fix="Use sharper source footage or re-encode from the original camera file instead of a degraded copy.",
                    details={"blur_metric": blur_value, "warn_above": BLUR_WARN, "fail_above": BLUR_FAIL},
                )
            elif blur_value > BLUR_WARN:
                c.add(
                    "media.sharpness",
                    False,
                    f"Clip looks soft (blur metric {blur_value:g}, warning above {BLUR_WARN:g}).",
                    fix="Check that the source is in focus; prefer sharper footage if available.",
                    warn=True,
                    details={"blur_metric": blur_value, "warn_above": BLUR_WARN, "fail_above": BLUR_FAIL},
                )
            else:
                c.add(
                    "media.sharpness",
                    True,
                    f"Sharpness looks normal (blur metric {blur_value:g}, lower is sharper).",
                    details={"blur_metric": blur_value},
                )

            if not info.has_audio:
                c.add("media.audio_level", True, "Audio level check skipped (no audio track).")
            elif quality.audio_error:
                c.add(
                    "media.audio_level",
                    False,
                    f"Audio level analysis could not run: {quality.audio_error}",
                    fix="Re-run validate; if this persists, re-render the clip.",
                    warn=True,
                )
            elif quality.audio_mean_db is None:
                c.add(
                    "media.audio_level",
                    False,
                    "Audio level could not be measured.",
                    fix="Re-render the clip so a standard AAC track is present.",
                    warn=True,
                )
            else:
                peak_db = quality.audio_max_db
                effectively_silent = quality.audio_mean_db <= SILENT_MEAN_DB or (
                    peak_db is not None and peak_db <= SILENT_MAX_DB
                )
                c.add(
                    "media.audio_level",
                    not effectively_silent,
                    f"Audio is audible (mean {quality.audio_mean_db:g} dB"
                    + (f", peak {peak_db:g} dB)." if peak_db is not None else ").")
                    if not effectively_silent
                    else f"Audio track is effectively silent (mean {quality.audio_mean_db:g} dB"
                    + (f", peak {peak_db:g} dB)." if peak_db is not None else ")."),
                    fix="Use footage with audible sound, or lower/disable the audio-level warning if silent clips are intended.",
                    warn=True,
                    details={"mean_db": quality.audio_mean_db, "peak_db": peak_db},
                )

            if not info.has_audio:
                c.add("media.audio_peak", True, "Audio peak check skipped (no audio track).")
            else:
                peak_status, peak_message = classify_audio_peak(
                    quality.audio_max_db if not quality.audio_error else None
                )
                c.add(
                    "media.audio_peak",
                    peak_status == "pass",
                    peak_message,
                    fix=(
                        "Lower the music/footage volume or normalize the mix so the peak stays "
                        f"below {AUDIO_PEAK_WARN_DB:g} dBFS, then re-render."
                    ),
                    warn=peak_status == "warn",
                    details={
                        "peak_db": quality.audio_max_db,
                        "fail_at_or_above": AUDIO_PEAK_FAIL_DB,
                        "warn_at_or_above": AUDIO_PEAK_WARN_DB,
                    },
                )

    # --- footage provenance --------------------------------------------
    auth_ok = brief.footage.authorization.is_authorized()
    c.add(
        "provenance.authorization",
        auth_ok,
        f"Footage authorization confirmed by: {brief.footage.authorization.rights_holder}."
        if auth_ok
        else "Footage authorization is not confirmed in the brief.",
        fix="Set footage.authorization.confirmed: true and footage.authorization.rights_holder in the brief.",
    )

    src_path_raw = str(source.get("path") or "")
    src_path = Path(src_path_raw) if src_path_raw else None
    src_exists = bool(src_path and src_path.is_file())
    if not src_exists:
        c.add(
            "provenance.source_file",
            False,
            f"Source footage is missing: {src_path_raw or '(not recorded)'}.",
            fix="Restore the authorized source footage at its original path, or re-run ingest/run with available footage.",
        )
    else:
        expected_sha = str(source.get("sha256") or "")
        actual_sha = _sha256(src_path)  # type: ignore[arg-type]
        hash_ok = bool(expected_sha) and actual_sha == expected_sha
        in_roots = _inside_allowed_roots(src_path, brief, campaign_dir)  # type: ignore[arg-type]
        source_ok = hash_ok and in_roots
        if source_ok:
            source_message = (
                f"Source {source.get('campaign_relative', src_path.name)} is inside the allowed footage roots "
                "and its SHA-256 matches the ingest record."
            )
        else:
            problems = []
            if not hash_ok:
                problems.append("Source footage changed since ingestion (SHA-256 mismatch).")
            if not in_roots:
                problems.append("Source footage is outside the brief's allowed_dirs.")
            source_message = " ".join(problems)
        c.add(
            "provenance.source_file",
            source_ok,
            source_message,
            fix="Use unmodified footage inside footage.allowed_dirs and re-run run/ingest so provenance is recorded again.",
            details={"sha256_matches": hash_ok, "inside_allowed_dirs": in_roots},
        )
    c.add(
        "provenance.window",
        bool(meta.get("source", {}).get("authorized_by")) and float(source.get("end", 0)) > float(source.get("start", 0)),
        f"Window {float(source.get('start', 0)):g}s-{float(source.get('end', 0)):g}s taken from authorized footage ({source.get('authorized_by', 'unknown')})."
        if meta.get("source", {}).get("authorized_by")
        else "The clip does not record which authorization covers its source window.",
        fix="Re-run the pipeline so the clip records footage.authorization (rights holder and note).",
    )

    # --- footage usage rules ---------------------------------------------
    source_media = None
    if source.get("width") and source.get("height"):
        source_media = {
            "width": source.get("width"),
            "height": source.get("height"),
            "duration": source.get("source_duration", source.get("window_duration")),
        }
    usage = evaluate_usage_rules(brief, src_path_raw or None, source_media)
    if usage["failures"]:
        c.add(
            "provenance.usage_rules",
            False,
            "Footage usage rules failed: " + "; ".join(usage["failures"]),
            fix=(
                "Use footage that satisfies footage.usage_rules (or update the rules in the brief), "
                "then re-run: python -m clipagent run <brief>"
            ),
            details={"failures": list(usage["failures"])},
        )
    elif usage["not_checked"]:
        c.add(
            "provenance.usage_rules",
            False,
            "Footage usage rules could not be fully checked: " + "; ".join(usage["not_checked"]),
            fix="Re-run the pipeline so source resolution/duration are recorded in clip metadata.",
            warn=True,
            details={"not_checked": list(usage["not_checked"])},
        )
    else:
        c.add(
            "provenance.usage_rules",
            True,
            "Footage use satisfies the brief's usage rules (campaign use and source file).",
        )

    # --- logo -----------------------------------------------------------
    if not brief.logo.required:
        c.add("branding.logo", True, "Logo overlay is not required by the brief.")
    else:
        logo_applied = bool(render.get("logo_applied"))
        logo_asset = render.get("logo_asset") or ""
        logo_ok = logo_applied and bool(logo_asset) and Path(logo_asset).is_file()
        logo_error = render.get("logo_error")
        c.add(
            "branding.logo",
            logo_ok,
            f"Logo overlay applied at {render.get('logo_position', brief.logo.position)} from {_display_path(logo_asset, campaign_dir)}."
            if logo_ok
            else f"Brief requires the logo, but it was not applied{f': {logo_error}' if logo_error else '.'}",
            fix=(
                f"Place the logo file at {brief.logo.asset or 'logo.asset (set logo.asset in the brief)'} "
                f"(relative to the campaign folder) and re-render; or set logo.required: false if no logo is needed."
            ),
            details={"asset": logo_asset, "applied": logo_applied},
        )

    # --- separate music track --------------------------------------------
    music_configured = bool(brief.audio.music)
    music_applied = bool(render.get("music_applied"))
    music_error = render.get("music_error")
    if music_configured:
        c.add(
            "media.music",
            music_applied,
            f"Music track applied at volume {render.get('music_volume')}"
            + (", audio normalized" if render.get("audio_normalized") else "")
            + "."
            if music_applied
            else f"The brief specifies a music track but it was not applied{f': {music_error}' if music_error else '.'}",
            fix="Place the music file at audio.music (relative to the campaign folder) and re-render this clip.",
            details={"configured": True, "applied": music_applied, "asset": render.get("music_asset")},
        )
    else:
        c.add("media.music", True, "No separate music track is configured.")

    # --- subtitles ------------------------------------------------------
    if not brief.subtitles_enabled:
        c.add("subtitles.burned", True, "Subtitles are disabled by the brief.")
        if brief.onscreen_phrases:
            c.add(
                "subtitles.required_text",
                False,
                "The brief requires on-screen text, but subtitles are disabled.",
                fix="Set subtitles_enabled: true (the burned subtitle track is the only on-screen text channel), then re-render.",
                details={"required": list(brief.onscreen_phrases)},
            )
        else:
            c.add("subtitles.required_text", True, "No mandatory on-screen text is configured.")
    else:
        sub_applied = bool(render.get("subtitles_applied"))
        cue_count = int(render.get("subtitle_cues") or 0)
        sub_source = str(render.get("subtitle_source") or "caption_text")
        source_label = {
            "sidecar_srt": "author-supplied SRT sidecar",
            "sidecar": "author-supplied SRT sidecar",
            "caption_text": "caption text",
            "caption": "caption text",
            "none": "none",
        }.get(sub_source, sub_source)
        c.add(
            "subtitles.burned",
            sub_applied and cue_count >= 1,
            f"Subtitles burned in ({cue_count} cue(s), source: {source_label})."
            if sub_applied and cue_count >= 1
            else "Brief requires subtitles, but none were burned into the video.",
            fix="Provide non-empty caption text or a sidecar .srt next to the footage and re-render (or set subtitles_enabled: false).",
        )
        if sub_applied and cue_count >= 1:
            provenance_record = render.get("subtitle_provenance") or {}
            verified = bool(provenance_record.get("verified_against_speech"))
            if sub_source in {"sidecar_srt", "sidecar"}:
                provenance_message = (
                    "Subtitle cues come from an author-supplied SRT sidecar; they were not verified "
                    "against speech because no speech-to-text engine was used."
                )
            elif sub_source in {"speech_transcription", "stt"}:
                provenance_message = (
                    "Subtitle cues were transcribed from the clip audio by a local speech-to-text "
                    "engine; they are speech-derived but may contain recognition errors."
                )
            elif sub_source in {"caption_text", "caption"}:
                provenance_message = (
                    "Subtitle cues were timed from the caption text, not transcribed from speech. "
                    "No speech-to-text engine was used, so dialogue is never invented or presented as transcribed."
                )
            else:
                provenance_message = (
                    "Subtitle provenance is unknown; treat any dialogue shown as unverified."
                )
            c.add(
                "subtitles.provenance",
                True,
                provenance_message,
                details={
                    "source": sub_source,
                    "verified_against_speech": verified,
                    "transcript": bool(provenance_record.get("transcript")),
                },
            )

        # Required on-screen text: the only on-screen text channel is the burned
        # subtitle track, so verify the phrases appear there. Pixel-level
        # legibility cannot be verified without OCR and is reported as such.
        if brief.onscreen_phrases:
            subtitle_text = str(render.get("subtitle_text") or "")
            missing_onscreen = [
                phrase for phrase in brief.onscreen_phrases if not contains_phrase(subtitle_text, phrase)
            ]
            if not sub_applied or cue_count < 1:
                c.add(
                    "subtitles.required_text",
                    False,
                    "The brief requires on-screen text, but no subtitles were burned in.",
                    fix="Keep subtitles_enabled: true (or add a sidecar .srt) and re-render so the required text appears on screen.",
                    details={"required": list(brief.onscreen_phrases)},
                )
            elif not subtitle_text:
                c.add(
                    "subtitles.required_text",
                    False,
                    "Burned-in subtitle text was not recorded in the clip metadata, so on-screen presence of the required text cannot be verified.",
                    fix="Re-render with this version of the agent (python -m clipagent run <brief>) so the subtitle text is recorded.",
                    warn=True,
                    details={"required": list(brief.onscreen_phrases)},
                )
            elif missing_onscreen:
                c.add(
                    "subtitles.required_text",
                    False,
                    "Required on-screen text missing from the burned-in subtitles: "
                    + "; ".join(f'"{phrase}"' for phrase in missing_onscreen)
                    + ".",
                    fix=(
                        "Edit the caption so the phrase is included "
                        "(python -m clipagent caption <brief> --clip <clip> --text \"...\"), then re-validate; "
                        "or provide a sidecar .srt containing it."
                    ),
                    details={"missing": missing_onscreen, "required": list(brief.onscreen_phrases)},
                )
            else:
                c.add(
                    "subtitles.required_text",
                    True,
                    "Required on-screen text appears in the burned-in subtitle text. "
                    "Actual legibility is not OCR-verified - watch the clip before approving.",
                    details={"required": list(brief.onscreen_phrases)},
                )
        else:
            c.add("subtitles.required_text", True, "No mandatory on-screen text is configured.")

        # Subtitle timing gates: coverage and branding visibility.
        duration = (
            float(info.duration)
            if info is not None
            else float((meta.get("media") or {}).get("duration") or 0.0)
        )
        ass_path = media_path.parent / "captions.ass"
        cues: list[tuple[float, float, str]] = []
        if ass_path.is_file():
            try:
                cues = parse_ass_cues(ass_path.read_text(encoding="utf-8"))
            except OSError:
                cues = []
        if not cues:
            c.add(
                "subtitles.coverage",
                False,
                "Subtitle cue timings could not be read from captions.ass.",
                fix="Re-render with subtitles enabled so captions.ass is written next to the clip.",
                warn=True,
            )
        else:
            coverage = cue_coverage(cues, duration)
            coverage_status, coverage_message = classify_coverage(coverage)
            c.add(
                "subtitles.coverage",
                coverage_status == "pass",
                coverage_message,
                fix="Extend the caption text or cue timing so subtitles cover more of the clip, then re-render.",
                warn=coverage_status == "warn",
                details={
                    "coverage": round(coverage, 4),
                    "duration": round(duration, 3),
                    "cue_count": len(cues),
                },
            )
        branding_status, branding_message, branding_details = summarize_branding(
            cues, list(brief.onscreen_phrases)
        )
        c.add(
            "subtitles.branding_duration",
            branding_status == "pass",
            branding_message,
            fix=(
                "Keep each required phrase in one cue for at least "
                f"{BRANDING_MIN_SECONDS:g} seconds, then re-render."
            ),
            warn=branding_status == "warn",
            details=branding_details,
        )

    # --- caption --------------------------------------------------------
    cap_text = str(caption.get("text") or "")
    cap_present = bool(cap_text.strip())
    c.add(
        "caption.present",
        cap_present,
        f"Caption present ({len(cap_text)} characters, source: {caption.get('source', 'unknown')})."
        if cap_present
        else "Caption text is missing.",
        fix="Generate a caption (run the pipeline) or add one to the clip metadata and re-run validate.",
    )

    max_len = min(brief.caption.max_length, CAPTION_HARD_LIMIT)
    len_ok = cap_present and len(cap_text) <= max_len
    c.add(
        "caption.length",
        len_ok,
        f"Caption length {len(cap_text)} is within the {max_len}-character limit."
        if len_ok
        else f"Caption length {len(cap_text)} exceeds the {max_len}-character limit.",
        fix=f"Shorten the caption to at most {max_len} characters (body + mentions + hashtags) and re-run validate.",
        details={"length": len(cap_text), "limit": max_len},
    )

    tags = _find_hashtags(cap_text)
    tag_count_ok = len(tags) <= MAX_INSTAGRAM_HASHTAGS
    c.add(
        "caption.hashtag_count",
        tag_count_ok,
        f"Caption uses {len(tags)} hashtag(s) (Instagram allows up to {MAX_INSTAGRAM_HASHTAGS})."
        if tag_count_ok
        else f"Caption uses {len(tags)} hashtags, above Instagram's limit of {MAX_INSTAGRAM_HASHTAGS}.",
        fix=f"Remove {len(tags) - MAX_INSTAGRAM_HASHTAGS} hashtag(s) so at most {MAX_INSTAGRAM_HASHTAGS} remain, then re-run validate.",
    )

    missing_phrases = [p for p in brief.mandatory_phrases if not contains_phrase(cap_text, p)]
    phrases_ok = not missing_phrases
    c.add(
        "caption.mandatory_phrases",
        phrases_ok,
        "All mandatory phrases are present in the caption."
        if phrases_ok
        else "Missing mandatory phrase(s): " + "; ".join(f'"{p}"' for p in missing_phrases) + ".",
        fix=(
            "Add the exact phrase(s) verbatim to the caption: "
            + "; ".join(f'"{p}"' for p in missing_phrases)
            + ". Then re-run: python -m clipagent validate <brief>"
        ),
        details={"missing": missing_phrases, "required": list(brief.mandatory_phrases)},
    )

    found_banned = [phrase for phrase in brief.banned_phrases if contains_phrase(cap_text, phrase)]
    banned_ok = not found_banned
    c.add(
        "caption.banned_phrases",
        banned_ok,
        "No banned phrases are present in the caption."
        if banned_ok
        else "Caption contains banned phrase(s): " + "; ".join(f'"{p}"' for p in found_banned) + ".",
        fix=(
            "Remove or rewrite the banned phrase(s) and re-run validate, or edit the caption: "
            f'python -m clipagent caption <brief> --clip {clip_id} --text "..."'
        ),
        details={"found": found_banned, "banned": list(brief.banned_phrases)},
    )

    cap_folded = cap_text.casefold()
    missing_hashtags = [t for t in brief.hashtags if t.casefold() not in cap_folded]
    tags_ok = not missing_hashtags
    c.add(
        "caption.required_hashtags",
        tags_ok,
        "All required hashtags are present." if tags_ok else "Missing required hashtag(s): " + " ".join(missing_hashtags) + ".",
        fix="Append the missing hashtag(s) to the caption: " + " ".join(missing_hashtags) + ". Then re-run validate.",
        details={"missing": missing_hashtags, "required": list(brief.hashtags)},
    )

    missing_mentions = [m for m in brief.mentions if m.casefold() not in cap_folded]
    mentions_ok = not missing_mentions
    c.add(
        "caption.required_mentions",
        mentions_ok,
        "All required account mentions are present." if mentions_ok else "Missing required mention(s): " + " ".join(missing_mentions) + ".",
        fix="Append the missing mention(s) to the caption: " + " ".join(missing_mentions) + ". Then re-run validate.",
        details={"missing": missing_mentions, "required": list(brief.mentions)},
    )

    attribution = brief.footage.usage_rules.attribution.strip()
    if attribution:
        attr_ok = contains_phrase(cap_text, attribution)
        c.add(
            "caption.footage_attribution",
            attr_ok,
            f"Required footage credit is present: \"{attribution}\"."
            if attr_ok
            else f"Missing required footage credit: \"{attribution}\".",
            fix=f"Add the footage credit verbatim to the caption: \"{attribution}\". Then re-run validate (or edit with: python -m clipagent caption <brief> --clip {clip_id} --text \"...\").",
            details={"required": attribution},
        )
    else:
        c.add("caption.footage_attribution", True, "No footage attribution/credit is required by the brief.")

    failures = [item for item in c.items if item.status == "fail"]
    media_path = Path(out_dir) / media_rel
    return {
        "clip_id": clip_id,
        "valid": not failures,
        "clip_sha256": _sha256(media_path) if media_path.is_file() else None,
        "checks": [item.to_dict() for item in c.items],
    }


def _display_path(path: str, base: Path) -> str:
    if not path:
        return "(none)"
    try:
        return str(Path(path).resolve().relative_to(base.resolve()))
    except ValueError:
        return path


def validate_global(
    brief: CampaignBrief,
    campaign_dir: Path,
    out_dir: Path,
    clip_results: list[dict],
) -> list[Check]:
    checks = _Checks()
    checks.add(
        "campaign.clips",
        bool(clip_results),
        f"{len(clip_results)} clip(s) available for evaluation." if clip_results else "No rendered clips found for this campaign.",
        fix="Run the pipeline first: python -m clipagent run <brief>.",
    )
    manifest_path = out_dir / "ingest_manifest.json"
    manifest_ok = manifest_path.is_file()
    manifest_errors: list[str] = []
    if manifest_ok:
        try:
            data = json.loads(manifest_path.read_text(encoding="utf-8"))
            manifest_errors = list(data.get("errors") or [])
            if not data.get("assets"):
                manifest_errors.append("no authorized assets recorded")
        except (OSError, json.JSONDecodeError) as exc:
            manifest_errors.append(f"unreadable ingest manifest: {exc}")
    checks.add(
        "campaign.ingest_manifest",
        manifest_ok and not manifest_errors,
        "Ingest manifest present with authorized footage." if (manifest_ok and not manifest_errors)
        else (
            "Ingest manifest is missing." if not manifest_ok
            else "Ingest manifest reports problems: " + "; ".join(manifest_errors)
        ),
        fix="Confirm footage.authorization in the brief and run: python -m clipagent ingest <brief>.",
    )

    missing_assets: list[str] = []
    if brief.logo.required:
        if not brief.logo.asset:
            missing_assets.append("logo.asset is not set")
        else:
            logo_raw = Path(brief.logo.asset)
            logo_path = logo_raw if logo_raw.is_absolute() else campaign_dir / logo_raw
            if not logo_path.is_file():
                missing_assets.append(f"logo asset {brief.logo.asset}")
    for raw in brief.footage.assets:
        asset_raw = Path(raw)
        asset_path = asset_raw if asset_raw.is_absolute() else campaign_dir / asset_raw
        if not asset_path.is_file():
            missing_assets.append(f"footage asset {raw}")
    if brief.audio.music:
        music_raw = Path(brief.audio.music)
        music_file = music_raw if music_raw.is_absolute() else campaign_dir / music_raw
        if not music_file.is_file():
            missing_assets.append(f"music asset {brief.audio.music}")
    checks.add(
        "campaign.required_assets",
        not missing_assets,
        "All required campaign assets exist." if not missing_assets
        else "Missing required asset(s): " + "; ".join(missing_assets),
        fix="Add the missing file(s) at the paths referenced by the brief (or update the brief), then re-run.",
        details={"missing": missing_assets},
    )

    usage = evaluate_usage_rules(brief, None)
    checks.add(
        "campaign.footage_usage",
        bool(usage["ok"]),
        "Campaign use satisfies the brief's footage usage rules." if usage["ok"]
        else "Footage usage rules block this campaign: " + "; ".join(usage["failures"]),
        fix="Adjust footage.usage_rules or the intended use in the brief so this campaign use is permitted, then re-run.",
        details={"failures": list(usage["failures"])},
    )
    return checks.items


def validate_campaign(
    settings: Settings,
    brief: CampaignBrief,
    campaign_dir: Path,
    out_dir: Path,
    *,
    clip_metas: list[dict] | None = None,
) -> dict:
    """Validate every clip (or the provided metadata list) and return a report dict."""
    campaign_dir = Path(campaign_dir).resolve()
    out_dir = Path(out_dir).resolve()
    if clip_metas is None:
        clip_metas = load_clip_metas(out_dir)

    clip_results: list[dict] = []
    for meta in clip_metas:
        if "_load_error" in meta:
            clip_results.append(
                {
                    "clip_id": meta.get("clip_id", "unknown"),
                    "valid": False,
                    "checks": [
                        Check(
                            "clip.metadata",
                            "fail",
                            f"Could not read clip metadata: {meta['_load_error']}",
                            fix="Re-render the campaign to regenerate clips/<clip_id>/clip.json.",
                        ).to_dict()
                    ],
                }
            )
        else:
            clip_results.append(validate_clip(settings, brief, campaign_dir, out_dir, meta))

    # Mandatory evidence-based quality gate before a clip is ready for human review.
    from .quality_assessment import assess_clip, assessment_gate_status, write_assessment

    for meta, clip_result in zip(clip_metas, clip_results):
        if "_load_error" in meta:
            continue
        assessment = assess_clip(settings, brief, campaign_dir, out_dir, meta)
        write_assessment(out_dir, assessment)
        decision = assessment["decision"]
        gate_status = assessment_gate_status(decision)
        clip_result["checks"].append(
            {
                "id": "quality.assessment",
                "status": gate_status,
                "message": f"Quality assessment decision: {decision}.",
                "details": {
                    "decision": decision,
                    "release_ready": assessment["release_ready"],
                    "hard_failures": assessment["hard_failures"],
                    "warnings": assessment["warnings"],
                    "not_assessed": assessment["not_assessed"],
                    "report": "quality-assessment.json",
                },
            }
        )
        if gate_status == "fail":
            clip_result["valid"] = False

    globals_ = validate_global(brief, campaign_dir, out_dir, clip_results)
    all_checks: list[dict] = [check.to_dict() for check in globals_]
    for clip in clip_results:
        all_checks.extend(clip["checks"])

    passed = sum(1 for chk in all_checks if chk["status"] == "pass")
    failed = sum(1 for chk in all_checks if chk["status"] == "fail")
    warnings = sum(1 for chk in all_checks if chk["status"] == "warn")
    valid_clips = sum(1 for clip in clip_results if clip["valid"])
    report = {
        "campaign_id": brief.campaign_id,
        "generated_at": utc_now(),
        "valid": bool(clip_results) and failed == 0 and valid_clips == len(clip_results),
        "clip_count": len(clip_results),
        "valid_clips": valid_clips,
        "summary": {"checks": len(all_checks), "passed": passed, "failed": failed, "warnings": warnings},
        "brief": brief.public_summary(),
        "global_checks": [check.to_dict() for check in globals_],
        "clips": clip_results,
    }
    return report


def load_clip_metas(out_dir: str | Path) -> list[dict]:
    clips_dir = Path(out_dir) / "clips"
    if not clips_dir.is_dir():
        return []
    metas: list[dict] = []
    for clip_dir in sorted(p for p in clips_dir.iterdir() if p.is_dir()):
        meta_path = clip_dir / "clip.json"
        if not meta_path.is_file():
            metas.append({"clip_id": clip_dir.name, "_load_error": "clip.json not found"})
            continue
        try:
            metas.append(json.loads(meta_path.read_text(encoding="utf-8")))
        except (OSError, json.JSONDecodeError) as exc:
            metas.append({"clip_id": clip_dir.name, "_load_error": str(exc)})
    return metas


def write_reports(out_dir: str | Path, report: dict) -> tuple[Path, Path]:
    target = Path(out_dir)
    target.mkdir(parents=True, exist_ok=True)
    json_path = target / "validation_report.json"
    md_path = target / "validation_report.md"
    json_path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    md_path.write_text(render_markdown(report), encoding="utf-8")
    return json_path, md_path


def render_markdown(report: dict) -> str:
    brief = report.get("brief", {})
    summary = report.get("summary", {})
    status = "PASS" if report.get("valid") else "FAIL"
    lines: list[str] = [
        f"# Validation report — {report.get('campaign_id', 'campaign')}",
        "",
        f"- **Generated:** {report.get('generated_at', '')}",
        f"- **Overall result:** **{status}** ({report.get('valid_clips', 0)}/{report.get('clip_count', 0)} clips valid)",
        f"- **Checks:** {summary.get('passed', 0)} passed, {summary.get('failed', 0)} failed, {summary.get('warnings', 0)} warnings",
        f"- **Title:** {brief.get('title', '')}",
        f"- **Format:** {brief.get('aspect_ratio', '')} ({brief.get('resolution', '')}), "
        f"duration {brief.get('duration_seconds', {}).get('min', '?')}–{brief.get('duration_seconds', {}).get('max', '?')}s",
    ]
    audience = brief.get("audience") or {}
    if audience.get("geographies") or audience.get("demographics"):
        parts = []
        if audience.get("geographies"):
            parts.append("geographies: " + ", ".join(audience["geographies"]))
        if audience.get("demographics"):
            parts.append("demographics: " + ", ".join(audience["demographics"]))
        lines.append("- **Audience:** " + "; ".join(parts))
    lines.append("")

    global_checks = report.get("global_checks") or []
    if global_checks:
        lines.append("## Campaign checks")
        lines.append("")
        for chk in global_checks:
            icon = _icon(chk["status"])
            lines.append(f"- {icon} `{chk['id']}` — {chk['message']}")
            if chk.get("fix"):
                lines.append(f"  - **Fix:** {chk['fix']}")
        lines.append("")

    for clip in report.get("clips", []):
        clip_status = "PASS" if clip.get("valid") else "FAIL"
        lines.append(f"## {clip.get('clip_id', 'clip')} — {clip_status}")
        lines.append("")
        checks = clip.get("checks", [])
        failures = [chk for chk in checks if chk["status"] == "fail"]
        warnings = [chk for chk in checks if chk["status"] == "warn"]
        passes = [chk for chk in checks if chk["status"] == "pass"]

        if failures:
            lines.append("### Failures and fixes")
            lines.append("")
            for chk in failures:
                lines.append(f"- {_icon('fail')} `{chk['id']}` — {chk['message']}")
                if chk.get("fix"):
                    lines.append(f"  - **Fix:** {chk['fix']}")
            lines.append("")
        if warnings:
            lines.append("### Warnings")
            lines.append("")
            for chk in warnings:
                lines.append(f"- {_icon('warn')} `{chk['id']}` — {chk['message']}")
                if chk.get("fix"):
                    lines.append(f"  - **Fix:** {chk['fix']}")
            lines.append("")
        if not failures and not warnings:
            lines.append("All checks passed — this clip is ready for approval.")
            lines.append("")
        if passes:
            lines.append("### Passed checks")
            lines.append("")
            for chk in passes:
                lines.append(f"- {_icon('pass')} `{chk['id']}` — {chk['message']}")
            lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def _icon(status: str) -> str:
    return {"pass": "[PASS]", "fail": "[FAIL]", "warn": "[WARN]"}.get(status, "[?]")
