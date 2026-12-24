"""Beginner-friendly local review page (review.html) for a campaign.

The page is a single self-contained HTML file that points at the rendered
``clips/<clip_id>/clip.mp4`` files with relative links, so it works offline
from disk and never needs a server or any external asset.
"""

from __future__ import annotations

import hashlib
import html
import json
from pathlib import Path

from itertools import combinations
import math
import re

from .brief import CampaignBrief
from .config import Settings
from .editorial_package import (
    compare_evaluations,
    timeline_for_clip,
    validate_timeline,
)
from .editorial_ratings import load_editorial_ratings, stored_editorial_rating_status
from .evaluation import RATING_FIELDS, validate_sheet
from .external_eval import load_external_evaluations
from .framing_previews import MODE_LABELS, MODES, current_framing_previews
from .media import MediaError, probe
from .review_session import load_review_sessions, validate_review_session
from .util import utc_now

_STATUS_HELP = {
    "draft": "Needs fixing before approval (see failures below).",
    "validated": "Ready for review: approve it or reject it.",
    "approved": "Approved. Export it or publish (publishing is gated).",
    "exported": "Included in a draft export package. Still not published.",
    "published": "Published to Instagram. No more edits.",
    "publish_failed": "Publishing failed; approval was kept so you can retry or export.",
    "rejected": "Rejected by a reviewer. Edit the caption or restore it to reconsider.",
}


def review_path(out_dir: str | Path) -> Path:
    return Path(out_dir) / "review.html"


def _load_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _e(value: object) -> str:
    return html.escape(str(value if value is not None else ""), quote=True)


def _badge(status: str) -> str:
    css = "".join(ch if ch.isalnum() else "-" for ch in status.lower()) or "unknown"
    return f'<span class="badge status-{css}">{_e(status)}</span>'


def _check_list(checks: list[dict], statuses: tuple[str, ...]) -> str:
    items = [chk for chk in checks if chk.get("status") in statuses]
    if not items:
        return '<p class="muted">None.</p>'
    rows: list[str] = []
    for chk in items:
        line = f"<strong>{_e(chk.get('id'))}</strong>: {_e(chk.get('message'))}"
        if chk.get("fix"):
            line += f'<br><span class="fix">Fix: {_e(chk["fix"])}</span>'
        rows.append(f"<li>{line}</li>")
    return "<ul>" + "".join(rows) + "</ul>"


def _caption_quality(caption: dict) -> str:
    quality = caption.get("quality")
    if not isinstance(quality, dict):
        return ""
    score = quality.get("final_score", quality.get("score"))
    if score is None:
        return ""
    method = quality.get("method") or "heuristic"
    return f"Quality score {score}/100 ({_e(method)})."


RATING_CONTROLS = (
    (
        "interest",
        "Interest",
        {1: "not interesting", 2: "slightly interesting", 3: "moderately interesting", 4: "interesting", 5: "very interesting"},
    ),
    (
        "context",
        "Context",
        {1: "needs prior context", 2: "mostly needs context", 3: "some context needed", 4: "mostly self-contained", 5: "understandable on its own"},
    ),
    (
        "completeness",
        "Completeness",
        {1: "cut off", 2: "mostly cut off", 3: "partially complete", 4: "mostly complete", 5: "complete moment"},
    ),
    (
        "redundancy",
        "Redundancy",
        {1: "distinct", 2: "mostly distinct", 3: "some overlap", 4: "mostly redundant", 5: "highly redundant (worse)"},
    ),
)
RATING_COMMENT_LIMIT = 500


def _json_for_html(data: object) -> str:
    """JSON safe to embed inside a <script> element."""
    return (
        json.dumps(data, ensure_ascii=False)
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("&", "\\u0026")
    )


def _rating_form(clip_id: str, candidate: dict, clip_report: dict) -> str:
    quality = next(
        (check for check in (clip_report.get("checks") or []) if check.get("id") == "quality.assessment"),
        {},
    )
    details = quality.get("details") or {}
    decision = details.get("decision") or "not recorded"
    warnings = ", ".join(str(item) for item in details.get("warnings") or []) or "none"
    rows: list[str] = []
    for name, label, scale in RATING_CONTROLS:
        options = "".join(
            f'<option value="{value}">{value} - {_e(description)}</option>'
            for value, description in scale.items()
        )
        rows.append(
            f'<label class="rating-row"><span>{_e(label)}</span>'
            f'<select data-field="{name}"><option value="">-</option>{options}</select>'
            f'<small>{_e(scale[1])} ... {_e(scale[5])}</small></label>'
        )
    return f"""
<fieldset class="rating" data-rating-clip="{_e(clip_id)}">
  <legend>Human rating - {_e(clip_id)}</legend>
  <p class="muted">Quality decision: <strong>{_e(decision)}</strong> &middot; warnings: {_e(warnings)}</p>
  {''.join(rows)}
  <label class="rating-row"><span>Comments</span>
    <textarea data-field="comments" maxlength="{RATING_COMMENT_LIMIT}" rows="2"
      placeholder="Optional, max {RATING_COMMENT_LIMIT} characters"></textarea></label>
</fieldset>
"""


def _rating_export_section(sheet: dict) -> str:
    template = {
        "version": 1,
        "campaign_id": sheet["campaign_id"],
        "candidates": [
            {
                "clip_id": item["clip_id"],
                "ratings": {**{name: None for name in RATING_FIELDS}, "comments": ""},
            }
            for item in sheet["candidates"]
        ],
    }
    return f"""
<section class="rating-export">
  <h2>Submit your ratings</h2>
  <p>Rate only the clips you watched. Blank ratings stay blank (they are never treated as zero).
     Redundancy is inverted: <strong>5 means highly redundant and is worse</strong>.</p>
  <p><button id="download-ratings" type="button">Download rating submission (JSON)</button>
     <span id="rating-status" class="muted"></span></p>
  <p class="muted">Then import it:
     <code>python -m clipagent record-ratings &lt;brief&gt; --file rating-submission.json</code></p>
</section>
<script type="application/json" id="rating-template">{_json_for_html(template)}</script>
<script>
(function () {{
  var templateElement = document.getElementById('rating-template');
  var button = document.getElementById('download-ratings');
  if (!templateElement || !button) {{ return; }}
  button.addEventListener('click', function () {{
    var payload = JSON.parse(templateElement.textContent);
    var forms = {{}};
    Array.prototype.forEach.call(document.querySelectorAll('[data-rating-clip]'), function (node) {{
      forms[node.getAttribute('data-rating-clip')] = node;
    }});
    payload.candidates.forEach(function (candidate) {{
      var root = forms[candidate.clip_id];
      if (!root) {{ return; }}
      ['interest', 'context', 'completeness', 'redundancy'].forEach(function (field) {{
        var select = root.querySelector('select[data-field="' + field + '"]');
        var raw = select ? select.value : '';
        candidate.ratings[field] = raw === '' ? null : parseInt(raw, 10);
      }});
      var comments = root.querySelector('textarea[data-field="comments"]');
      candidate.ratings.comments = comments ? comments.value.slice(0, {RATING_COMMENT_LIMIT}) : '';
    }});
    var blob = new Blob([JSON.stringify(payload, null, 2)], {{ type: 'application/json' }});
    var url = URL.createObjectURL(blob);
    var link = document.createElement('a');
    link.href = url;
    link.download = 'rating-submission.json';
    document.body.appendChild(link);
    link.click();
    document.body.removeChild(link);
    URL.revokeObjectURL(url);
    var status = document.getElementById('rating-status');
    if (status) {{ status.textContent = 'Downloaded rating-submission.json.'; }}
  }});
}})();
</script>
"""


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _external_reports(reports: list[dict]) -> str:
    """Third-party AI opinions; stale or invalid reports are never shown as current."""
    if not reports:
        return ""
    current = [report for report in reports if report.get("_status") == "current"]
    historical = [report for report in reports if report.get("_status") != "current"]

    def block(report: dict) -> str:
        findings = "".join(
            f"<li>{_e(item.get('timestamp'))}s - {_e(item.get('finding'))} "
            f"({_e(item.get('severity') or 'info')})</li>"
            for item in report.get("timestamped_findings") or []
            if isinstance(item, dict)
        )
        status = report.get("_status")
        status_line = (
            f'<p class="fail">Status: {_e(status).upper()} - {_e(report.get("_status_reason"))}</p>'
            if status != "current"
            else ""
        )
        return (
            f'<section class="external"><h4>Third-party evaluation (opinion) - {_e(report.get("evaluator"))}</h4>'
            f"{status_line}"
            f'<p>Verdict: <strong>{_e(report.get("overall_verdict"))}</strong> '
            f"&middot; confidence {_e(report.get('confidence'))}</p>"
            f'<p><strong>Hook:</strong> {_e(report.get("hook_assessment"))}</p>'
            f'<p><strong>Story/pacing:</strong> {_e(report.get("story_and_pacing"))}</p>'
            f'<p><strong>Audio/music:</strong> {_e(report.get("audio_and_music"))}</p>'
            f'<p><strong>Framing:</strong> {_e(report.get("framing"))}</p>'
            f"<ul>{findings}</ul></section>"
        )

    html_blocks = "".join(block(report) for report in current)
    if historical:
        html_blocks += (
            '<details class="external-stale"><summary>Historical third-party evaluations '
            "(STALE/INVALID - not current feedback)</summary>"
            + "".join(block(report) for report in historical)
            + "</details>"
        )
    return html_blocks


def _is_safe_clip_id(clip_id: object) -> bool:
    if not isinstance(clip_id, str) or not clip_id or clip_id in {".", ".."}:
        return False
    if "/" in clip_id or "\\" in clip_id or Path(clip_id).is_absolute() or Path(clip_id).name != clip_id:
        return False
    return True


def _is_safe_filename(name: object) -> bool:
    return (
        isinstance(name, str)
        and bool(name)
        and name not in {".", ".."}
        and "/" not in name
        and "\\" not in name
        and Path(name).name == name
    )


def _finite_number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    if not math.isfinite(number):
        return None
    return number


def _clip_fact(settings: Settings, out_path: Path, clip_id: str, meta: dict) -> dict:
    clip_dir = out_path / "clips" / clip_id
    media_path = clip_dir / "clip.mp4"
    exists = media_path.is_file()
    digest = _sha256_file(media_path) if exists else ""
    size_bytes = media_path.stat().st_size if exists else 0
    probe_info: dict | None = None
    probe_error = ""
    if exists:
        try:
            info = probe(settings, media_path)
            probe_info = {
                "width": info.width,
                "height": info.height,
                "duration": info.duration,
                "fps": info.fps,
                "video_codec": info.video_codec,
                "pix_fmt": info.pix_fmt,
                "has_audio": info.has_audio,
                "size_bytes": info.size_bytes,
                "audio_codec": info.audio_codec,
            }
        except (MediaError, OSError, ValueError) as exc:
            probe_error = str(exc)[:300]
    declared = meta.get("media") if isinstance(meta.get("media"), dict) else {}
    issues: list[str] = []
    if not meta:
        issues.append("clip metadata (clip.json) is missing or malformed")
    if not exists:
        issues.append("rendered clip.mp4 is missing")
    if probe_info:
        for key in ("width", "height"):
            declared_value = declared.get(key)
            if isinstance(declared_value, (int, float)) and not isinstance(declared_value, bool):
                if int(declared_value) != int(probe_info[key]):
                    issues.append(f"metadata {key}={declared_value} does not match probed media {probe_info[key]}")
        declared_duration = _finite_number(declared.get("duration"))
        if declared_duration is not None and abs(declared_duration - float(probe_info["duration"])) > 0.15:
            issues.append(
                f"metadata duration={declared_duration:g}s does not match probed media {probe_info['duration']:g}s"
            )
        declared_codec = declared.get("video_codec")
        if isinstance(declared_codec, str) and declared_codec and declared_codec != probe_info["video_codec"]:
            issues.append(f"metadata video_codec={declared_codec} does not match probed media {probe_info['video_codec']}")
        if isinstance(declared.get("has_audio"), bool) and declared["has_audio"] != probe_info["has_audio"]:
            issues.append("metadata has_audio does not match probed media")
        declared_size = _finite_number(declared.get("size_bytes"))
        if declared_size is not None and int(declared_size) != size_bytes:
            issues.append(f"metadata size_bytes={int(declared_size)} does not match actual file size {size_bytes}")
    declared_duration = _finite_number(declared.get("duration"))
    duration = (
        float(probe_info["duration"])
        if probe_info
        else (declared_duration if declared_duration is not None else 0.0)
    )
    if duration <= 0:
        issues.append("current clip duration is unavailable or invalid")
    if exists and not probe_info:
        issues.append("media probe failed: " + (probe_error or "unknown error"))
    return {
        "clip_id": clip_id,
        "clip_dir": clip_dir,
        "media_path": media_path,
        "exists": exists,
        "digest": digest,
        "size_bytes": size_bytes,
        "mtime": media_path.stat().st_mtime if exists else 0.0,
        "meta": meta,
        "declared": declared,
        "probe": probe_info,
        "probe_error": probe_error,
        "duration": duration,
        "issues": issues,
    }


def _validation_evidence(
    fact: dict,
    clip_report: dict,
    report_path: Path,
    report_data: dict,
    *,
    campaign_id: str,
) -> dict:
    result = {"fresh": "MISSING", "report_valid": None, "binding": "", "detail": ""}
    if not report_path.is_file() or not report_data:
        result["detail"] = "validation_report.json is missing"
        return result
    if report_data.get("campaign_id") != campaign_id:
        result.update(fresh="STALE", detail="validation report belongs to a different campaign")
        return result
    if not clip_report:
        result["detail"] = "this clip has no entry in validation_report.json"
        return result
    result["report_valid"] = clip_report.get("valid")
    if not fact["exists"] or not fact["digest"]:
        result.update(fresh="MISSING", detail="current rendered media is missing")
        return result
    media_path = fact["media_path"]
    report_hash = clip_report.get("clip_sha256")
    if isinstance(report_hash, str) and report_hash.strip():
        if report_hash.strip().lower() != fact["digest"].lower():
            result.update(fresh="STALE", detail="validation report clip_sha256 does not match current media")
            return result
        result.update(fresh="CURRENT", binding="validation report embeds clip_sha256 matching current media")
        return result
    # Legacy validation reports did not embed a hash: verify available bindings.
    if fact["mtime"] > report_path.stat().st_mtime + 2:
        result.update(
            fresh="STALE",
            detail="clip.mp4 is newer than validation_report.json; validation may describe previous media",
        )
        return result
    for check in clip_report.get("checks") or []:
        if not isinstance(check, dict):
            continue
        message = str(check.get("message") or "")
        if check.get("id") == "media.file_size":
            match = re.search(r"File size (\d+) bytes", message)
            if match and int(match.group(1)) != fact["size_bytes"]:
                result.update(fresh="STALE", detail="validation report file size does not match current clip.mp4")
                return result
        if check.get("id") == "media.probe":
            match = re.search(r"\((\d+)x(\d+), ([0-9.]+)s, ([^)]+)\)", message)
            if match:
                width, height, duration_s, codec = match.groups()
                if fact["probe"] is not None:
                    if (
                        int(width) != int(fact["probe"]["width"])
                        or int(height) != int(fact["probe"]["height"])
                        or abs(float(duration_s) - float(fact["probe"]["duration"])) > 0.2
                        or codec != fact["probe"]["video_codec"]
                    ):
                        result.update(
                            fresh="STALE",
                            detail="validation report media probe describes different media than current clip.mp4",
                        )
                        return result
    result.update(
        fresh="CURRENT",
        binding="legacy report without a clip hash: verified by file mtime, size and probe consistency",
    )
    return result


def _safe_package_path(out_path: Path, package_path: Path, relative: object) -> tuple[Path | None, str]:
    if not isinstance(relative, str) or not relative.strip():
        return None, ""
    try:
        rel_path = Path(relative)
        if rel_path.is_absolute() or any(part in ("..", "") for part in rel_path.parts):
            return None, ""
        package_root = package_path.resolve()
        target = (package_path / rel_path).resolve()
        target.relative_to(package_root)
        url = target.relative_to(out_path.resolve()).as_posix()
        if not target.is_file():
            return None, ""
    except (OSError, ValueError):
        return None, ""
    return target, url


def _latest_evaluation_package(out_path: Path) -> dict | None:
    base = out_path / "editorial-evaluations"
    candidates: list[tuple[float, str, dict]] = []
    if base.is_dir():
        for manifest_path in sorted(base.glob("*/manifest.json")):
            data = _load_json(manifest_path)
            if not isinstance(data.get("clips"), list):
                continue
            candidates.append((manifest_path.stat().st_mtime, manifest_path.parent.name, data, manifest_path.parent))
    if not candidates:
        return None
    candidates.sort(key=lambda item: (item[0], item[1]), reverse=True)
    _, _name, manifest, package_path = candidates[0]
    try:
        relative = package_path.resolve().relative_to(out_path.resolve()).as_posix()
    except ValueError:
        return None
    return {"package": package_path, "relative": relative, "manifest": manifest}


def _package_clip_status(pkg: dict | None, clip_id: str, fact: dict) -> dict:
    if pkg is None:
        return {"status": "MISSING", "reason": "no local evaluation package has been generated yet", "links": {}}
    out_path = pkg["package"].parent.parent
    entry = next(
        (
            item
            for item in pkg["manifest"].get("clips") or []
            if isinstance(item, dict) and item.get("clip_id") == clip_id
        ),
        None,
    )
    result = {"status": "INVALID", "reason": "", "links": {}, "package_relative": pkg["relative"]}
    if entry is None:
        result.update(status="MISSING", reason="latest evaluation package does not include this clip")
        return result
    if not fact["exists"] or not fact["digest"]:
        result.update(status="MISSING", reason="current rendered clip.mp4 is missing")
        return result
    entry_sha = entry.get("sha256")
    if not isinstance(entry_sha, str) or not entry_sha.strip():
        result.update(status="INVALID", reason="package manifest entry has no valid clip hash")
        return result
    if entry_sha.lower() != fact["digest"].lower():
        result.update(status="STALE", reason="package was built for a previous clip hash and is not current")
        return result
    meta = fact["meta"]
    source = meta.get("source") if isinstance(meta.get("source"), dict) else {}
    source_start = _finite_number(source.get("start"))
    source_end = _finite_number(source.get("end"))
    timeline_path, timeline_url = _safe_package_path(out_path, pkg["package"], entry.get("timeline"))
    if timeline_path is None:
        result.update(status="INVALID", reason="timeline file is missing or unsafe in the package")
        return result
    timeline = _load_json(timeline_path)
    if not timeline:
        result.update(status="INVALID", reason="package timeline is unreadable JSON")
        return result
    errors = validate_timeline(
        timeline,
        clip_id=clip_id,
        clip_sha256=fact["digest"],
        duration=fact["duration"],
        source_start=source_start if source_start is not None else 0.0,
        source_end=source_end if source_end is not None else 0.0,
    )
    if errors:
        stale_timeline = any("stale timeline" in error or "does not match the current clip" in error for error in errors)
        result.update(status="STALE" if stale_timeline else "INVALID", reason="; ".join(errors[:4]))
        return result
    links: dict[str, str] = {"timeline": timeline_url}
    readme_path, readme_url = _safe_package_path(out_path, pkg["package"], "README.md")
    if readme_path is not None:
        links["readme"] = readme_url
    rating_path, rating_url = _safe_package_path(out_path, pkg["package"], "rating-template.json")
    if rating_path is not None:
        links["rating_template"] = rating_url
    media_path, media_url = _safe_package_path(out_path, pkg["package"], f"media/{clip_id}.mp4")
    if media_path is not None and _sha256_file(media_path).lower() == fact["digest"].lower():
        links["package_media"] = media_url
    storyboard_json, storyboard_url = _safe_package_path(out_path, pkg["package"], entry.get("storyboard"))
    if storyboard_json is not None:
        storyboard_data = _load_json(storyboard_json)
        story_sha = storyboard_data.get("source_sha256")
        if isinstance(story_sha, str) and story_sha.lower() == fact["digest"].lower():
            links["storyboard_manifest"] = storyboard_url
            sheet_name = Path(str(storyboard_data.get("contact_sheet") or "")).name
            if _is_safe_filename(sheet_name):
                contact, contact_url = _safe_package_path(
                    out_path, pkg["package"], f"storyboards/{clip_id}/{sheet_name}"
                )
                if contact is not None:
                    links["storyboard_contact"] = contact_url
    templates: list[tuple[str, str]] = []
    eval_root = pkg["package"] / "evaluations"
    if eval_root.is_dir():
        for template in sorted(eval_root.glob(f"*/{clip_id}-template.json")):
            try:
                rel = template.resolve().relative_to(pkg["package"].resolve()).as_posix()
            except ValueError:
                continue
            if rel:
                templates.append((template.parent.name, f"{pkg['relative']}/{rel}"))
    result.update(status="CURRENT", reason="package/timeline match current media hash and timestamps", links=links, templates=templates)
    return result


def _storyboard_section(out_path: Path, clip_id: str, digest: str) -> str:
    """Real extracted frames and timestamps; never a semantic description."""
    payload = _load_json(out_path / "storyboards" / clip_id / "frames.json")
    sheet = payload.get("contact_sheet") if isinstance(payload, dict) else None
    if not sheet:
        return ""
    story_sha = payload.get("source_sha256")
    if not isinstance(story_sha, str) or not digest or story_sha.lower() != digest.lower():
        return (
            '<section class="storyboard"><h4>Storyboard</h4>'
            '<p class="fail">STALE or unverified storyboard: its recorded media hash does not match the current clip. '
            "It is not shown as current evidence.</p></section>"
        )
    sheet_name = Path(str(sheet)).name
    if not _is_safe_filename(sheet_name):
        return '<section class="storyboard"><p class="fail">Storyboard contact sheet path is unsafe.</p></section>'
    sheet_rel = f"storyboards/{clip_id}/{sheet_name}"
    clip_times = payload.get("clip_relative_timestamps")
    source_times = payload.get("source_relative_timestamps")
    clip_times = clip_times if isinstance(clip_times, list) else []
    source_times = source_times if isinstance(source_times, list) else []
    frame_hashes = payload.get("frame_sha256")
    frame_hashes = frame_hashes if isinstance(frame_hashes, dict) else {}
    rows = "".join(
        f'<tr><td>{index}</td><td><button type="button" class="seek" data-seek-target="{_e(clip_id)}" '
        f'data-seek-time="{_e(clip_t)}">{_e(clip_t)}s</button></td><td>{_e(source_t)}s</td></tr>'
        for index, (clip_t, source_t) in enumerate(zip(clip_times, source_times), start=1)
    )
    frame_links = " ".join(
        f'<a href="storyboards/{clip_id}/frames/{_e(name)}">{_e(name)}</a>'
        for name in sorted(frame_hashes)
        if _is_safe_filename(name)
    )
    return (
        '<section class="storyboard"><h4>Storyboard (real frames, not semantic understanding)</h4>'
        f'<p class="muted">Storyboard media hash matches current clip.</p>'
        f'<img class="contact" src="{_e(sheet_rel)}" alt="storyboard contact sheet">'
        "<table><thead><tr><th>#</th><th>Clip t</th><th>Source t</th></tr></thead>"
        f"<tbody>{rows}</tbody></table>"
        f'<p class="muted">Frames: {frame_links}</p></section>'
    )


def _media_validation_section(fact: dict, validation: dict, clip_report: dict, report_data: dict) -> str:
    media_status = "MISSING" if not fact["exists"] else ("MISMATCH" if fact["issues"] else "CURRENT")
    css = "ok" if media_status == "CURRENT" else "fail"
    probe_info = fact.get("probe") or {}
    probe_text = (
        f"{probe_info.get('width')}x{probe_info.get('height')}, {float(probe_info.get('duration') or 0):g}s, "
        f"{_e(probe_info.get('video_codec'))}/{_e(probe_info.get('pix_fmt'))}, "
        f"{float(probe_info.get('fps') or 0):g} fps, audio: {'yes' if probe_info.get('has_audio') else 'no'}"
        if probe_info
        else "unavailable"
    )
    issues = "".join(f"<li>{_e(issue)}</li>" for issue in fact["issues"])
    issues_html = f'<ul class="fail">{issues}</ul>' if issues else ""
    fresh = validation.get("fresh")
    fresh_css = "ok" if fresh == "CURRENT" else "fail"
    fresh_label = fresh
    if fresh == "CURRENT":
        fresh_label = f"CURRENT - {validation.get('binding')}"
    else:
        fresh_label = f"{fresh} - {validation.get('detail')}"
    report_valid = validation.get("report_valid")
    report_valid_text = "PASS" if report_valid else ("FAIL" if report_valid is False else "unknown")
    return f"""
<section class="media-evidence">
  <h3>Current media and validation evidence</h3>
  <p><strong>Current media check:</strong> <span class="{css}">{media_status}</span> &middot;
     SHA-256 <code>{_e(fact["digest"] or "missing")}</code> &middot; {fact["size_bytes"]} bytes</p>
  <p class="muted">Re-probed current file: {probe_text}. Declared in clip.json:
     {_e(fact["declared"].get("width", "?"))}x{_e(fact["declared"].get("height", "?"))},
     {_e(fact["declared"].get("duration", "?"))}s, {_e(fact["declared"].get("video_codec", "?"))}</p>
  {issues_html}
  <p><strong>Validation report binding:</strong> <span class="{fresh_css}">{_e(fresh_label)}</span>
     &middot; report result: <strong>{report_valid_text}</strong>
     &middot; generated {_e(report_data.get("generated_at") or "unknown")}</p>
</section>
"""


def _audio_framing_section(meta: dict) -> str:
    render = meta.get("render") if isinstance(meta.get("render"), dict) else {}
    media = meta.get("media") if isinstance(meta.get("media"), dict) else {}
    source = meta.get("source") if isinstance(meta.get("source"), dict) else {}
    if not render and not media:
        return '<section class="audio-framing"><h3>Audio and framing</h3><p class="fail">Audio/framing metadata is missing from clip.json.</p></section>'
    music = render.get("music_selection") if isinstance(render.get("music_selection"), dict) else {}
    reframe = render.get("reframe") if isinstance(render.get("reframe"), dict) else {}
    motion = reframe.get("motion") if isinstance(reframe.get("motion"), dict) else {}
    fallback = bool(reframe.get("fallback"))
    reason = str(reframe.get("reason") or "")
    return f"""
<section class="audio-framing">
  <h3>Audio and framing</h3>
  <p><strong>Audio:</strong> source audio {'present' if source.get('has_audio') else 'absent'} ({_e(media.get('audio_codec') or 'none')});
     normalized: {'yes' if render.get('audio_normalized') else 'no'};
     music configured/applied: {'yes' if render.get('music_applied') else 'no'}
     {('(' + _e(music.get('mode')) + ', ' + _e(music.get('track')) + ', volume ' + _e(render.get('music_volume')) + ')') if music else ''};
     ducking: {_e(render.get('music_ducking') or 'none')}</p>
  <p><strong>Framing metadata:</strong> requested {_e(reframe.get('requested') or 'unknown')};
     effective {_e(reframe.get('effective') or 'unknown')};
     motion used: {'yes' if reframe.get('motion_used') else 'no'};
     fallback: {'YES - ' + _e(reason) if fallback else 'no'};
     crop fraction: {_e(reframe.get('crop_fraction', '?'))}
     {('; motion method ' + _e(motion.get('method')) + ' confidence ' + _e(motion.get('confidence')) + ' (' + _e(motion.get('reason')) + ')') if motion else ''}</p>
  <p class="muted">Limitation: a static motion-guided crop is not subject tracking. The original rendered clip is unchanged.</p>
</section>
"""


def _hooks_section(meta: dict) -> str:
    creative = meta.get("creative") if isinstance(meta.get("creative"), dict) else {}
    hooks = [item for item in (creative.get("hook_candidates") or []) if isinstance(item, dict)]
    if not hooks:
        return ""
    rows = []
    for hook in hooks:
        provenance = hook.get("provenance") if isinstance(hook.get("provenance"), dict) else {}
        source_note = ""
        if provenance:
            source_note = " &middot; provenance: " + _e(json.dumps(provenance, ensure_ascii=False)[:300])
        rows.append(
            "<li><strong>" + _e(hook.get("hook")) + "</strong> "
            f"&middot; score {_e(hook.get('score'))} &middot; verdict {_e(hook.get('verdict') or 'n/a')} "
            f"&middot; source {_e(hook.get('source') or 'unknown')}{source_note}"
            + (f"<br><span class=\"muted\">{_e(hook.get('caveat'))}</span>" if hook.get("caveat") else "")
            + "</li>"
        )
    return (
        '<section class="hooks"><h3>Hook candidates and supporting evidence</h3>'
        f'<ul>{"".join(rows)}</ul>'
        '<p class="muted">Hook scores are advisory heuristics about text, not proof of what happens in the footage or of '
        "future performance. Verify against the clip, storyboard and measured timeline.</p></section>"
    )


def _timeline_section(
    clip_id: str,
    meta: dict,
    selection: dict,
    digest: str,
    fact: dict,
    package_status: dict,
) -> str:
    if not meta or not digest:
        return (
            '<section class="timeline"><h4>Measured timeline (current clip)</h4>'
            '<p class="fail">Timeline evidence UNAVAILABLE: clip metadata or current media is missing.</p></section>'
        )
    source = meta.get("source") if isinstance(meta.get("source"), dict) else {}
    src_start = _finite_number(source.get("start"))
    src_end = _finite_number(source.get("end"))
    try:
        timeline = timeline_for_clip(clip_id, meta, selection, digest)
        errors = validate_timeline(
            timeline,
            clip_id=clip_id,
            clip_sha256=digest,
            duration=fact["duration"],
            source_start=src_start if src_start is not None else 0.0,
            source_end=src_end if src_end is not None else 0.0,
        )
    except (TypeError, ValueError, KeyError) as exc:
        timeline = {}
        errors = [f"could not build timeline from current metadata/selection: {exc}"]
    if errors:
        errors_html = (
            '<div class="fail"><strong>Timeline evidence INVALID:</strong><ul>'
            + "".join(f"<li>{_e(error)}</li>" for error in errors)
            + "</ul></div>"
        )
    elif src_start is None or src_end is None:
        errors_html = (
            '<div class="fail"><strong>Timeline evidence INVALID:</strong> '
            "source start/end are unavailable in clip metadata.</div>"
        )
    else:
        errors_html = (
            f'<p class="ok">Timeline validated against current clip hash ({_e(digest[:12])}...), '
            f"clip 0-{fact['duration']:g}s and source {src_start:g}-{src_end:g}s.</p>"
        )
    entries = timeline.get("entries") if isinstance(timeline.get("entries"), list) else []
    rows = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        t_value = entry.get("t")
        if _finite_number(t_value) is not None:
            time_cell = (
                f'<button type="button" class="seek" data-seek-target="{_e(clip_id)}" '
                f'data-seek-time="{_e(t_value)}">{_e(t_value)}s</button>'
            )
        else:
            time_cell = _e(t_value)
        rows.append(
            "<tr>"
            f"<td>{time_cell}</td>"
            f"<td>{_e(entry.get('source_t'))}s</td>"
            f"<td>{_e(entry.get('kind'))}</td>"
            f"<td>{_e(entry.get('source'))}</td>"
            f"<td>{_e(entry.get('evidence'))}</td>"
            "</tr>"
        )
    unavailable = timeline.get("unavailable") if isinstance(timeline.get("unavailable"), list) else []
    unavailable_html = (
        '<ul class="muted">' + "".join(f"<li>{_e(item)}</li>" for item in unavailable) + "</ul>"
        if unavailable
        else ""
    )
    pkg_status = package_status.get("status")
    pkg_css = "ok" if pkg_status == "CURRENT" else "fail"
    pkg_reason = package_status.get("reason") or ""
    pkg_link = ""
    timeline_link = (package_status.get("links") or {}).get("timeline")
    if pkg_status == "CURRENT" and timeline_link:
        pkg_link = f' &middot; <a href="{_e(timeline_link)}">package timeline JSON</a>'
    return f"""
<section class="timeline">
  <h4>Measured timeline (current clip)</h4>
  {errors_html}
  <p><strong>Latest package timeline:</strong> <span class="{pkg_css}">{_e(pkg_status)}</span>
     {('&middot; ' + _e(pkg_reason)) if pkg_reason else ''}{pkg_link}</p>
  <details open>
    <summary>Timestamped measured entries ({len(entries)}) - click a clip time to seek</summary>
    <div class="table-scroll">
    <table><thead><tr><th>Clip t (seek)</th><th>Source t</th><th>Kind</th><th>Source</th><th>Evidence</th></tr></thead>
    <tbody>{''.join(rows)}</tbody></table>
    </div>
  </details>
  {unavailable_html}
</section>
"""


def _framing_previews_section(out_path: Path, clip_id: str, digest: str, brief_cmd: str) -> str:
    if not digest:
        return (
            '<section class="framing-previews"><h4>Comparative framing previews</h4>'
            '<p class="fail">Framing previews unavailable: current clip.mp4 is missing.</p></section>'
        )
    state = current_framing_previews(out_path, clip_id, digest)
    status = state.get("status")
    command = (
        f'python -m clipagent framing-previews {_e(brief_cmd)} --clip {_e(clip_id)} '
        "then refresh with python -m clipagent review &lt;brief&gt;"
    )
    if status == "STALE":
        return (
            '<section class="framing-previews"><h4>Comparative framing previews</h4>'
            f'<p class="fail">STALE framing previews: {_e(state.get("reason"))}. They are not shown as current; '
            f"regenerate with <code>{command}</code>.</p></section>"
        )
    if status in ("INVALID", "MISSING"):
        css = "fail" if status == "INVALID" else "muted"
        return (
            '<section class="framing-previews"><h4>Comparative framing previews</h4>'
            f'<p class="{css}">{status}: {_e(state.get("reason"))}. '
            f"Generate with <code>{command}</code>.</p></section>"
        )
    previews = state.get("previews") or {}
    cards: list[str] = []
    for mode in MODES:
        item = previews.get(mode) if isinstance(previews.get(mode), dict) else {}
        mode_status = item.get("status")
        label = MODE_LABELS.get(mode, mode)
        reframe = item.get("reframe") if isinstance(item.get("reframe"), dict) else {}
        details = ""
        if reframe:
            effective = reframe.get("effective") or mode
            fallback = reframe.get("fallback")
            reason = reframe.get("reason") or ""
            motion = reframe.get("motion") if isinstance(reframe.get("motion"), dict) else {}
            details = (
                f'<p class="muted">mode <code>{_e(mode)}</code> &middot; effective <code>{_e(effective)}</code>'
                + (" &middot; FALLBACK: " + _e(reason) if fallback else "")
                + (f" &middot; motion method {_e(motion.get('method'))}, confidence {_e(motion.get('confidence'))}" if motion else "")
                + "</p>"
            )
        if mode_status == "OK":
            url = str(item.get("url") or "")
            if not url.startswith("framing-previews/"):
                body = '<p class="fail">Preview path is outside the campaign workspace; not embedded.</p>'
            else:
                body = (
                    f'<video controls preload="metadata" playsinline data-preview-clip="{_e(clip_id)}" '
                    f'data-preview-mode="{_e(mode)}" src="{_e(url)}"></video>'
                    f'<p class="muted">SHA-256 <code>{_e(item.get("sha256"))}</code> &middot; '
                    f'{_e(item.get("size_bytes"))} bytes</p>'
                )
            details = f'<p><strong>Actual mode: <code>{_e(mode)}</code></strong> - {_e(label)}</p>' + details + body
        elif mode_status == "FAILED":
            details = (
                f'<p><strong>Mode <code>{_e(mode)}</code></strong> - {_e(label)}</p>'
                f'<p class="fail">FAILED to render: {_e(item.get("error") or "unknown error")}</p>'
            )
        elif mode_status == "MISSING":
            details = (
                f'<p><strong>Mode <code>{_e(mode)}</code></strong> - {_e(label)}</p>'
                '<p class="muted">NOT PRODUCED.</p>'
            )
        else:
            details = (
                f'<p><strong>Mode <code>{_e(mode)}</code></strong> - {_e(label)}</p>'
                f'<p class="fail">INVALID preview: {_e(item.get("error") or "manifest/hash mismatch")}</p>'
            )
        cards.append(f'<div class="preview-card">{details}</div>')
    return f"""
<section class="framing-previews">
  <h4>Comparative framing previews (drafts only)</h4>
  <p class="muted">Rendered from the current source window for visual comparison only. They do not replace the reviewed
     clip (original SHA-256 <code>{_e(digest)}</code> unchanged). Package: <code>{_e(state.get("package_relative"))}</code>.</p>
  <p class="muted">Missing media, failed modes and stale previews are shown explicitly. A failed or missing mode is not
     substituted with another mode.</p>
  <div class="preview-grid">{''.join(cards)}</div>
</section>
"""


def _evaluation_section(
    clip_id: str,
    reports: list[dict],
    package_status: dict,
    current_clips: dict[str, dict],
    brief_cmd: str,
) -> str:
    pkg_status = package_status.get("status")
    links = package_status.get("links") or {}
    pkg_css = "ok" if pkg_status == "CURRENT" else "fail"
    pkg_line = (
        f'<p><strong>Local evaluation package:</strong> <span class="{pkg_css}">{_e(pkg_status)}</span>'
        + (f' &middot; {_e(package_status.get("reason") or "")}' if package_status.get("reason") else "")
        + (f' &middot; <code>{_e(package_status.get("package_relative"))}</code>' if package_status.get("package_relative") else "")
        + (f' &middot; <a href="{_e(links["readme"])}">package README</a>' if links.get("readme") else "")
        + (f' &middot; <a href="{_e(links["rating_template"])}">extended rating template</a>' if links.get("rating_template") else "")
        + (f' &middot; <a href="{_e(links["timeline"])}">package timeline</a>' if links.get("timeline") else "")
        + (f' &middot; <a href="{_e(links["package_media"])}">package media copy</a>' if links.get("package_media") else "")
        + (f' &middot; <a href="{_e(links["storyboard_contact"])}">package storyboard</a>' if links.get("storyboard_contact") else "")
        + (f' &middot; <a href="{_e(links["storyboard_manifest"])}">package storyboard timestamps</a>' if links.get("storyboard_manifest") else "")
        + "</p>"
    )
    if pkg_status != "CURRENT":
        pkg_line += (
            '<p class="muted">Generate a current package: '
            f'<code>python -m clipagent prepare-evaluation {_e(brief_cmd)} --clip {_e(clip_id)}</code></p>'
        )
    templates = package_status.get("templates") or []
    template_links = " ".join(
        f'<a href="{_e(url)}">{_e(name)} template</a>' for name, url in templates
    )
    reports = [report for report in reports if isinstance(report, dict)]
    status_items = "".join(
        f"<li>Evaluator <strong>{_e(report.get('evaluator') or 'unknown')}</strong> - "
        f"<span class=\"{'ok' if report.get('_status') == 'current' else 'fail'}\">{_e(str(report.get('_status') or 'unknown').upper())}</span>"
        + (f" ({_e(report.get('_status_reason'))})" if report.get("_status_reason") else "")
        + "</li>"
        for report in reports
    )
    inventory_html = (
        f'<p><strong>Imported report identities:</strong></p><ul class="report-status">{status_items}</ul>'
        if reports
        else '<p class="muted">No imported independent reports yet for this clip. Missing reports are not treated as agreement.</p>'
    )
    current_reports = [report for report in reports if report.get("_status") == "current"]
    comparison_blocks: list[str] = []
    if len(current_reports) < 2:
        comparison_blocks.append(
            f'<p class="muted">Only {len(current_reports)} current report(s) for this clip. Two independent '
            "evaluator reports tied to the same current media hash are required before comparison.</p>"
        )
    else:
        for first, second in combinations(current_reports, 2):
            try:
                result = compare_evaluations(first, second, current_clips=current_clips)
            except ValueError as exc:
                comparison_blocks.append(
                    f'<p class="fail">Cannot compare <strong>{_e(first.get("evaluator"))}</strong> with '
                    f'<strong>{_e(second.get("evaluator"))}</strong>: {_e(str(exc))}</p>'
                )
                continue
            field_rows = []
            for field_name, value in (result.get("fields") or {}).items():
                field_rows.append(
                    "<tr>"
                    f"<td><code>{_e(field_name)}</code></td>"
                    f"<td>{_e(value.get('first'))}</td>"
                    f"<td>{_e(value.get('second'))}</td>"
                    f"<td>{_e(value.get('lexical_overlap_advisory'))}"
                    + (f" (overlap {_e(value.get('lexical_overlap'))})" if value.get("lexical_overlap") is not None else "")
                    + "</td></tr>"
                )
            finding_lists = []
            for side in ("first", "second"):
                items = []
                for finding in (result.get("timestamped_findings") or {}).get(side) or []:
                    if isinstance(finding, dict):
                        items.append(
                            f"<li>{_e(finding.get('timestamp'))}s - {_e(finding.get('finding'))} "
                            f"({_e(finding.get('severity') or 'info')})</li>"
                        )
                evaluator_name = (result.get("evaluators") or ["?", "?"])[0 if side == "first" else 1]
                finding_lists.append(
                    f"<div><strong>{_e(evaluator_name)} findings:</strong><ul>{''.join(items) or '<li>none</li>'}</ul></div>"
                )
            inspect = ", ".join(result.get("human_inspection_needed") or []) or "none"
            comparison_blocks.append(
                '<section class="comparison">'
                f'<h5>Comparison: {_e((result.get("evaluators") or ["?", "?"])[0])} vs '
                f'{_e((result.get("evaluators") or ["?", "?"])[1])}</h5>'
                f'<p>Verdicts: <strong>{_e((result.get("verdicts") or {}).get("first"))}</strong> vs '
                f'<strong>{_e((result.get("verdicts") or {}).get("second"))}</strong> &middot; '
                f'agreement: {_e(result.get("verdict_agreement"))} &middot; conflict: {_e(result.get("verdict_conflict"))}</p>'
                "<p class=\"muted\">Verdict agreement is not proof of correctness. Lexical overlap is advisory only, "
                "never proof of semantic agreement or hook accuracy. Fields to inspect manually: "
                f"{_e(inspect)}.</p>"
                "<div class=\"table-scroll\"><table><thead><tr><th>Field</th><th>First report</th><th>Second report</th>"
                "<th>Lexical overlap (advisory)</th></tr></thead>"
                f"<tbody>{''.join(field_rows)}</tbody></table></div>"
                f"<div class=\"findings\">{''.join(finding_lists)}</div>"
                f'<p class="muted">{_e(result.get("note"))}</p></section>'
            )
    return f"""
<section class="evaluation-workflow">
  <h4>Independent evaluation workflow (local, manual)</h4>
  {pkg_line}
  {f'<p class="muted">Per-evaluator templates for this clip: {template_links}</p>' if template_links else ''}
  <p class="muted">Manual report import: <code>python -m clipagent import-evaluation {_e(brief_cmd)} --file &lt;report.json&gt;</code>
     and compare: <code>python -m clipagent compare-evaluations {_e(brief_cmd)} --first &lt;a.json&gt; --second &lt;b.json&gt;</code>.
     Nothing is uploaded automatically and this tool performs no external AI evaluation.</p>
  <p class="muted">Extended human-rating import (separate from approval): <code>python -m clipagent record-editorial-ratings {_e(brief_cmd)} --file rating-template.json</code></p>
  {inventory_html}
  {''.join(comparison_blocks)}
  {_external_reports(reports)}
</section>
"""


def _saved_reviews_section(
    out_path: Path, campaign_id: str, current_clips: dict[str, dict], brief_cmd: str
) -> str:
    sessions = load_review_sessions(out_path)
    if not sessions:
        return (
            '<section id="saved-reviews" class="saved-records"><h2>Saved review sessions</h2>'
            '<p class="muted">No review sessions recorded yet. Download a session above, then run '
            f'<code>python -m clipagent record-review {_e(brief_cmd)} --file review-session.json</code>.</p></section>'
        )
    blocks: list[str] = []
    for session in sessions:
        if "_load_error" in session:
            errors = [f"unreadable stored review session: {session['_load_error']}"]
        else:
            errors = validate_review_session(
                {key: value for key, value in session.items() if key not in ("recorded_at", "authority", "_file")},
                campaign_id=campaign_id,
                current_clips=current_clips,
            )
        # A stored session for this campaign may contain blank decisions; validate_review_session allows that.
        digest_mismatch = any("media hash does not match" in error for error in errors)
        status = "CURRENT" if not errors else ("STALE" if digest_mismatch else "INVALID")
        css = "ok" if status == "CURRENT" else "fail"
        rows: list[str] = []
        for item in session.get("clips") or []:
            if not isinstance(item, dict):
                continue
            clip_id = item.get("clip_id")
            current = current_clips.get(str(clip_id)) if isinstance(clip_id, str) else None
            digest = str(item.get("clip_sha256") or "")
            clip_status = (
                "CURRENT"
                if current and digest.lower() == str(current.get("sha256") or "").lower()
                else "STALE - media changed or clip missing"
            )
            rows.append(
                "<tr>"
                f"<td>{_e(clip_id)}</td>"
                f"<td>{_e(item.get('decision') or '(no decision)')}</td>"
                f"<td>{_e(item.get('notes') or '')}</td>"
                f"<td><code>{_e(digest[:12])}...</code> - {_e(clip_status)}</td>"
                "</tr>"
            )
        blocks.append(
            f'<div class="saved-record"><p><strong>{_e(session.get("_file"))}</strong> &middot; reviewer '
            f'{_e(session.get("reviewer") or "unknown")} &middot; recorded {_e(session.get("recorded_at") or "unknown")} '
            f'&middot; <span class="{css}">{_e(status)}</span></p>'
            + (f'<ul class="fail">{"".join(f"<li>{_e(error)}</li>" for error in errors)}</ul>' if errors else "")
            + "<table><thead><tr><th>Clip</th><th>Decision</th><th>Notes</th><th>Media identity</th></tr></thead>"
            f"<tbody>{''.join(rows)}</tbody></table>"
            f'<p class="muted">{_e(session.get("authority") or "Review record only.")}</p></div>'
        )
    return (
        '<section id="saved-reviews" class="saved-records"><h2>Saved review sessions</h2>'
        '<p class="muted">Reloaded from <code>review-sessions/</code>. Decisions are review records only - '
        "they never approve, reject, export or publish.</p>"
        + "".join(blocks)
        + "</section>"
    )


def _saved_editorial_ratings_section(
    out_path: Path,
    campaign_id: str,
    current_clips: dict[str, dict],
    brief_cmd: str,
) -> str:
    records = load_editorial_ratings(out_path)
    instruction = (
        "No extended editorial human-rating artifacts imported yet. Complete the package "
        "<code>rating-template.json</code> manually and import it with "
        f"<code>python -m clipagent record-editorial-ratings {_e(brief_cmd)} --file rating-template.json</code>. "
        "This is separate from approval and from the older selection rating sheet."
    )
    if not records:
        return (
            '<section id="saved-editorial-ratings" class="saved-records"><h2>Saved extended editorial ratings</h2>'
            f'<p class="muted">{instruction}</p></section>'
        )
    blocks: list[str] = []
    for record in records:
        status, errors = stored_editorial_rating_status(
            record, campaign_id=campaign_id, current_clips=current_clips
        )
        css = "ok" if status == "CURRENT" else "fail"
        clip_blocks: list[str] = []
        for item in record.get("clips") or []:
            if not isinstance(item, dict):
                continue
            clip = current_clips.get(str(item.get("clip_id"))) if isinstance(item.get("clip_id"), str) else None
            digest = str(item.get("clip_sha256") or "")
            clip_status = (
                "CURRENT"
                if clip and digest.lower() == str(clip.get("sha256") or "").lower()
                else "STALE - media changed or clip missing"
            )
            ratings = item.get("ratings") if isinstance(item.get("ratings"), dict) else {}
            rating_text = ", ".join(f"{_e(name)}={_e(value)}" for name, value in ratings.items())
            observations = [
                obs for obs in (item.get("timestamped_observations") or [])
                if isinstance(obs, dict) and obs.get("timestamp") is not None
            ]
            obs_html = "".join(
                f"<li>{_e(obs.get('timestamp'))}s - {_e(obs.get('observation'))}</li>" for obs in observations
            )
            clip_blocks.append(
                f'<div class="saved-rating-clip"><p><strong>{_e(item.get("clip_id"))}</strong> '
                f'&middot; reviewer {_e(item.get("reviewer") or "unknown")} &middot; reviewed {_e(item.get("reviewed_at") or "unknown")} '
                f'&middot; decision <strong>{_e(item.get("overall_decision") or "none")}</strong> '
                f'&middot; media {_e(clip_status)}</p>'
                f'<p class="muted">Ratings (1-5): {rating_text}</p>'
                + (f"<ul>{obs_html}</ul>" if obs_html else "")
                + (
                    f'<p class="muted">Revision instructions: {_e(item.get("revision_instructions"))}</p>'
                    if item.get("revision_instructions")
                    else ""
                )
                + "</div>"
            )
        blocks.append(
            f'<div class="saved-record"><p><strong>{_e(record.get("_file"))}</strong> &middot; '
            f'<span class="{css}">{_e(status)}</span></p>'
            + (f'<ul class="fail">{"".join(f"<li>{_e(error)}</li>" for error in errors)}</ul>' if errors else "")
            + "".join(clip_blocks)
            + f'<p class="muted">{_e(record.get("authority") or "Human ratings only.")}</p></div>'
        )
    return (
        '<section id="saved-editorial-ratings" class="saved-records"><h2>Saved extended editorial ratings</h2>'
        '<p class="muted">Reloaded from <code>editorial-ratings/</code>. These are human ratings only and never '
        "authorize approval or publishing.</p>"
        + "".join(blocks)
        + "</section>"
    )


REVIEW_DECISIONS = ("KEEP", "REJECT", "NEEDS_REVISION")


def _review_form(clip_id: str, digest: str) -> str:
    options = "".join(f'<option value="{value}">{value}</option>' for value in REVIEW_DECISIONS)
    return f"""
<fieldset class="rating" data-review-clip="{_e(clip_id)}">
  <legend>Human review decision - {_e(clip_id)}</legend>
  <p class="muted">Current clip SHA-256: <code>{_e(digest)}</code></p>
  <label class="rating-row"><span>Decision</span>
    <select data-field="decision"><option value="">-</option>{options}</select>
    <small>This is a review record only: it never approves, rejects, exports or publishes.</small></label>
  <label class="rating-row"><span>Notes</span>
    <textarea data-field="notes" maxlength="2000" rows="2" placeholder="What should change?"></textarea></label>
</fieldset>
"""


def _review_export_section(campaign_id: str, clips: list[tuple[str, str]]) -> str:
    template = {
        "schema_version": 1,
        "campaign_id": campaign_id,
        "reviewer": "",
        "clips": [
            {"clip_id": clip_id, "clip_sha256": digest, "decision": None, "notes": ""}
            for clip_id, digest in clips
        ],
    }
    return f"""
<section class="rating-export">
  <h2>Save your review session</h2>
  <p>Decisions are optional and are stored separately from approval state.</p>
  <p><label>Reviewer <input id="reviewer-name" type="text" maxlength="80" placeholder="Your name"></label></p>
  <p><button id="download-review" type="button">Download review session (JSON)</button>
     <span id="review-status" class="muted"></span></p>
  <p class="muted">Import it:
     <code>python -m clipagent record-review &lt;brief&gt; --file review-session.json</code></p>
</section>
<script type="application/json" id="review-template">{_json_for_html(template)}</script>
<script>
(function () {{
  var templateElement = document.getElementById('review-template');
  var button = document.getElementById('download-review');
  if (!templateElement || !button) {{ return; }}
  button.addEventListener('click', function () {{
    var payload = JSON.parse(templateElement.textContent);
    var reviewer = document.getElementById('reviewer-name');
    payload.reviewer = reviewer ? reviewer.value.trim() : '';
    var forms = {{}};
    Array.prototype.forEach.call(document.querySelectorAll('[data-review-clip]'), function (node) {{
      forms[node.getAttribute('data-review-clip')] = node;
    }});
    payload.clips.forEach(function (item) {{
      var root = forms[item.clip_id];
      if (!root) {{ return; }}
      var decision = root.querySelector('select[data-field="decision"]');
      item.decision = decision && decision.value !== '' ? decision.value : null;
      var notes = root.querySelector('textarea[data-field="notes"]');
      item.notes = notes ? notes.value.slice(0, 2000) : '';
    }});
    var blob = new Blob([JSON.stringify(payload, null, 2)], {{ type: 'application/json' }});
    var url = URL.createObjectURL(blob);
    var link = document.createElement('a');
    link.href = url;
    link.download = 'review-session.json';
    document.body.appendChild(link);
    link.click();
    document.body.removeChild(link);
    URL.revokeObjectURL(url);
    var status = document.getElementById('review-status');
    if (status) {{ status.textContent = 'Downloaded review-session.json.'; }}
  }});
}})();
</script>
"""


def build_review_html(
    settings: Settings,
    brief: CampaignBrief,
    out_dir: str | Path,
    *,
    state: dict | None = None,
    brief_arg: str = "<brief>",
) -> str:
    """Return the review page HTML for a campaign output folder."""
    out_path = Path(out_dir).resolve()
    state_data = state if isinstance(state, dict) else _load_json(out_path / "state.json")
    report_path = out_path / "validation_report.json"
    report = _load_json(report_path)
    clips_state = state_data.get("clips") if isinstance(state_data.get("clips"), dict) else {}
    report_clips = {
        clip.get("clip_id"): clip
        for clip in report.get("clips", [])
        if isinstance(clip, dict) and clip.get("clip_id")
    }

    summary = report.get("summary") or {}
    overall = "PASS" if report.get("valid") else "FAIL"
    overall_css = "pass" if report.get("valid") else "fail"
    brief_cmd = f'"{brief_arg}"'
    cards: list[str] = []

    sheet_path = out_path / "evaluation" / "rating-sheet.json"
    sheet = _load_json(sheet_path)
    selection_data = _load_json(out_path / "selection.json")
    selection_by_clip = {
        item.get("clip_id"): item
        for item in selection_data.get("selections") or []
        if isinstance(item, dict) and isinstance(item.get("clip_id"), str)
    }
    unsafe_clip_ids = [str(cid) for cid in clips_state if not _is_safe_clip_id(cid)]
    clip_ids = [cid for cid in clips_state if _is_safe_clip_id(cid)]
    for meta_dir in sorted((out_path / "clips").glob("*/clip.json")):
        cid = meta_dir.parent.name
        if _is_safe_clip_id(cid) and cid not in clip_ids:
            clip_ids.append(cid)
    known_clip_ids = set(clip_ids)
    facts: dict[str, dict] = {}
    for clip_id in clip_ids:
        meta = _load_json(out_path / "clips" / clip_id / "clip.json")
        facts[clip_id] = _clip_fact(settings, out_path, clip_id, meta)
    current_clips: dict[str, dict] = {
        clip_id: {"sha256": fact["digest"], "duration": fact["duration"]}
        for clip_id, fact in facts.items()
    }
    external_by_clip = load_external_evaluations(out_path, current_clips)
    package = _latest_evaluation_package(out_path)
    sheet_errors = (
        validate_sheet(sheet, campaign_id=brief.campaign_id, known_clip_ids=known_clip_ids)
        if sheet_path.is_file()
        else ["no rating sheet"]
    )
    sheet_valid = sheet_path.is_file() and not sheet_errors
    sheet_by_clip = {item["clip_id"]: item for item in sheet.get("candidates") or []} if sheet_valid else {}
    if sheet_valid:
        sheet_notice = (
            f'<p class="note">Rating sheet loaded for campaign <code>{_e(sheet["campaign_id"])}</code> '
            f'({len(sheet["candidates"])} candidate(s)). Rate below, then download the submission.</p>'
        )
    elif sheet_path.is_file():
        sheet_notice = (
            '<p class="fail">evaluation/rating-sheet.json is not usable for this campaign; '
            "rating controls are hidden.</p><ul>"
            + "".join(f"<li>{_e(error)}</li>" for error in sheet_errors)
            + '</ul><p>Regenerate it: <code>python -m clipagent evaluate &lt;brief&gt;</code></p>'
        )
    else:
        sheet_notice = (
            '<p class="muted">No rating sheet yet. Create one with '
            "<code>python -m clipagent evaluate &lt;brief&gt;</code>, then refresh this page "
            "(<code>python -m clipagent review &lt;brief&gt;</code>).</p>"
        )
    unparseable = external_by_clip.get("_unparseable") or []
    if unparseable:
        sheet_notice += (
            '<p class="fail">Unparseable external evaluation file(s), not attached to any clip: '
            + _e(", ".join(str(item.get("file")) for item in unparseable))
            + "</p>"
        )
    if unsafe_clip_ids:
        sheet_notice += (
            '<p class="fail">Ignored unsafe clip id(s) from state.json (path separators/traversal are rejected): '
            + _e(", ".join(unsafe_clip_ids))
            + "</p>"
        )
    orphan_reports = [
        report
        for key, items in external_by_clip.items()
        if key not in known_clip_ids and key != "_unparseable"
        for report in (items or [])
        if isinstance(report, dict)
    ]
    if orphan_reports:
        sheet_notice += (
            '<div class="fail"><strong>Imported reports for clips that are not in the current campaign:</strong><ul>'
            + "".join(
                f"<li>{_e(report.get('evaluator') or 'unknown')} for clip <code>{_e(report.get('clip_id'))}</code> "
                f"- {_e(str(report.get('_status') or 'unknown').upper())}"
                + (f" ({_e(report.get('_status_reason'))})" if report.get("_status_reason") else "")
                + "</li>"
                for report in orphan_reports
            )
            + "</ul></div>"
        )

    if not clip_ids:
        cards.append("<p>No clips have been rendered yet. Run <code>python -m clipagent run " + _e(brief_cmd) + "</code>.</p>")
    review_forms: list[tuple[str, str]] = []

    for clip_id in clip_ids:
        clip_dir = out_path / "clips" / clip_id
        fact = facts[clip_id]
        meta = fact["meta"]
        entry = clips_state.get(clip_id) or {}
        status = str(entry.get("status") or "unknown")
        clip_report = report_clips.get(clip_id) or {}
        checks = clip_report.get("checks") if isinstance(clip_report.get("checks"), list) else []
        caption = meta.get("caption") or {}
        caption_text = str(caption.get("text") or "")
        source = meta.get("source") or {}
        render = meta.get("render") or {}
        media = meta.get("media") or {}
        provenance = render.get("subtitle_provenance") or {}
        source_label = str(source.get("campaign_relative") or Path(str(source.get("path") or "")).name or "unknown")
        video_src = f"clips/{clip_id}/clip.mp4"
        clip_digest = fact["digest"]
        if clip_digest:
            review_forms.append((clip_id, clip_digest))
        package_status = _package_clip_status(package, clip_id, fact)
        validation_status = _validation_evidence(
            fact, clip_report, report_path, report, campaign_id=brief.campaign_id
        )

        failing = sum(1 for chk in checks if chk.get("status") == "fail")
        warning_count = sum(1 for chk in checks if chk.get("status") == "warn")
        video_html = (
            f'<video controls preload="metadata" playsinline src="{_e(video_src)}"></video>'
            if (clip_dir / "clip.mp4").is_file()
            else '<p class="fail">Rendered clip.mp4 is missing.</p>'
        )
        rejection = entry.get("rejection") or {}
        rejection_html = ""
        if status == "rejected" and rejection:
            rejection_html = (
                f'<p class="rejection">Rejected by {_e(rejection.get("by", "?"))} at '
                f"{_e(rejection.get('at', ''))}: {_e(rejection.get('reason', ''))}</p>"
            )
        restore_html = (
            f'<p><strong>Restore this clip:</strong> <code>python -m clipagent restore {_e(brief_cmd)} --clip {_e(clip_id)}</code></p>'
            if status == "rejected"
            else ""
        )
        caption_source = caption.get("source", "unknown")
        warnings = meta.get("caption", {}).get("warnings") or []
        caption_warnings = (
            "<p class=\"muted\">Caption notes: " + _e("; ".join(str(w) for w in warnings)) + "</p>"
            if warnings
            else ""
        )
        details_open = " open" if failing or warning_count else ""
        cards.append(
            f"""
<article class="clip" id="{_e(clip_id)}">
  <header>
    <h2>{_e(clip_id)} {_badge(status)}</h2>
    <p class="muted">{_e(_STATUS_HELP.get(status, ""))}</p>
  </header>
  {rejection_html}
  <div class="layout">
    <div class="video">{video_html}</div>
    <div class="details">
      <p><strong>Source:</strong> {_e(source_label)} &middot; {float(source.get("start", 0)):g}s&ndash;{float(source.get("end", 0)):g}s</p>
      <p><strong>File:</strong> {_e(media.get("width", "?"))}x{_e(media.get("height", "?"))}, {float(media.get("duration", 0) or 0):g}s,
         {_e((media.get("video_codec") or "?") + "/" + (media.get("pix_fmt") or "?"))}, {float(media.get("fps", 0) or 0):g} fps,
         audio: {'yes' if media.get('has_audio') else 'no'}</p>
      <p><strong>Logo:</strong> {'applied' if render.get('logo_applied') else ('required but missing' if render.get('logo_required') else 'not required')}
         &middot; <strong>Subtitles:</strong> {_e(render.get("subtitle_source") or "none")}</p>
      {f'<p class="note">{_e(provenance.get("note", ""))}</p>' if provenance.get("note") else ""}
      <h3>Caption</h3>
      <pre class="caption">{_e(caption_text)}</pre>
      <p class="muted">Caption source: {_e(caption_source)}. {_caption_quality(caption)}</p>
      {caption_warnings}
      <p class="muted">Failures: {failing} &middot; Warnings: {warning_count}
         &middot; Validation: {'PASS' if clip_report.get('valid') else 'FAIL'}</p>
      <details{details_open}>
        <summary>Validation details</summary>
        <h4>Failures and fixes</h4>
        {_check_list(checks, ("fail",))}
        <h4>Warnings</h4>
        {_check_list(checks, ("warn",))}
        <h4>Passed checks</h4>
        {_check_list(checks, ("pass",))}
      </details>
      <div class="actions">
        <p><strong>Fix / edit the caption:</strong> <code>python -m clipagent caption {_e(brief_cmd)} --clip {_e(clip_id)} --text "New caption text"</code></p>
        <p><strong>Approve this clip:</strong> <code>python -m clipagent approve {_e(brief_cmd)} --clip {_e(clip_id)} --by "Your Name"</code></p>
        <p><strong>Reject this clip:</strong> <code>python -m clipagent reject {_e(brief_cmd)} --clip {_e(clip_id)} --reason "What to change"</code></p>
        {restore_html}
      </div>
      {_rating_form(clip_id, sheet_by_clip[clip_id], clip_report) if clip_id in sheet_by_clip else ""}
      {_media_validation_section(fact, validation_status, clip_report, report)}
      {_audio_framing_section(meta)}
      {_hooks_section(meta)}
      {_timeline_section(clip_id, meta, selection_by_clip.get(clip_id) or {}, clip_digest, fact, package_status)}
      {_framing_previews_section(out_path, clip_id, clip_digest, brief_cmd)}
      {_evaluation_section(clip_id, external_by_clip.get(clip_id) or [], package_status, current_clips, brief_cmd)}
      {_storyboard_section(out_path, clip_id, clip_digest)}
      {_review_form(clip_id, clip_digest) if clip_digest else ""}
    </div>
  </div>
</article>"""
        )

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Clip review - {_e(brief.title)}</title>
<style>
  :root {{ color-scheme: light dark; --border: #8884; --muted: #777; --ok: #1b7f3b; --bad: #b3261e; --warn: #8a5a00; }}
  body {{ font-family: system-ui, -apple-system, "Segoe UI", sans-serif; margin: 0; padding: 24px; line-height: 1.45; }}
  h1 {{ margin: 0 0 4px; }} h2 {{ margin: 0; font-size: 1.25rem; }}
  .muted {{ color: var(--muted); font-size: 0.92rem; }}
  .note {{ border-left: 3px solid var(--border); padding-left: 10px; font-size: 0.92rem; }}
  .clip {{ border: 1px solid var(--border); border-radius: 12px; padding: 16px; margin: 18px 0; }}
  .layout {{ display: grid; grid-template-columns: minmax(220px, 320px) 1fr; gap: 20px; align-items: start; }}
  video {{ width: 100%; max-height: 560px; border-radius: 10px; background: #000; }}
  pre.caption {{ white-space: pre-wrap; word-break: break-word; background: #8881; padding: 12px; border-radius: 8px; margin: 6px 0; }}
  code {{ background: #8881; padding: 1px 5px; border-radius: 4px; font-size: 0.9em; }}
  .badge {{ display: inline-block; padding: 2px 9px; border-radius: 999px; font-size: 0.78rem; font-weight: 600; background: #8883; vertical-align: middle; }}
  .status-validated, .status-approved {{ background: #1b7f3b33; color: var(--ok); }}
  .status-draft, .status-rejected, .status-publish-failed {{ background: #b3261e33; color: var(--bad); }}
  .status-exported, .status-published {{ background: #1f5fa833; color: #1f5fa8; }}
  .rejection {{ color: var(--bad); }}
  .fix {{ color: var(--warn); }}
  .actions p {{ margin: 6px 0; font-size: 0.92rem; }}
  .rating {{ border: 1px solid var(--border); border-radius: 10px; padding: 10px 12px; margin-top: 12px; }}
  .rating-row {{ display: grid; grid-template-columns: 110px 90px 1fr; gap: 8px; align-items: center; margin: 5px 0; }}
  .rating-row small {{ color: var(--muted); }}
  .rating-row textarea {{ grid-column: 2 / span 2; width: 100%; font: inherit; }}
  .rating-row select {{ padding: 3px; }}
  .rating-export {{ border-top: 1px solid var(--border); margin-top: 24px; padding-top: 12px; }}
  .storyboard img.contact {{ max-width: 100%; border-radius: 8px; }}
  .ok {{ color: var(--ok); }} .fail {{ color: var(--bad); }} .warn {{ color: var(--warn); }}
  .media-evidence, .audio-framing, .hooks, .timeline, .framing-previews, .evaluation-workflow, .saved-records, .saved-record {{
    border-top: 1px solid var(--border); margin-top: 14px; padding-top: 8px;
  }}
  h3, h4, h5 {{ margin: 10px 0 4px; }}
  .preview-grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(200px, 1fr)); gap: 10px; }}
  .preview-card {{ border: 1px solid var(--border); border-radius: 10px; padding: 8px; }}
  .preview-card video {{ max-height: 360px; }}
  .table-scroll {{ overflow-x: auto; }}
  table {{ border-collapse: collapse; width: 100%; margin: 6px 0; font-size: 0.9rem; }}
  th, td {{ border: 1px solid var(--border); padding: 4px 6px; text-align: left; vertical-align: top; }}
  .findings {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 10px; }}
  button {{ font: inherit; padding: 6px 12px; border-radius: 8px; border: 1px solid var(--border); cursor: pointer; }}
  @media (max-width: 760px) {{ .layout {{ grid-template-columns: 1fr; }} }}
</style>
</head>
<body>
<h1>Clip review &mdash; {_e(brief.title)}</h1>
<p class="muted">Campaign <code>{_e(brief.campaign_id)}</code> &middot; {_e(brief.aspect_ratio)} &middot; clips requested: {brief.selection.clip_count} &middot; generated {_e(utc_now())}</p>
<p>Overall validation: <strong class="{overall_css}">{overall}</strong>
   ({summary.get("passed", 0)} passed, {summary.get("failed", 0)} failed, {summary.get("warnings", 0)} warnings)
   &middot; captions: deterministic quality checks; subtitles are never presented as verified speech transcripts.</p>
<p class="muted">Open the video on each card, read the caption, then approve or reject each clip individually. Nothing on this page publishes anything.</p>
{sheet_notice}
{''.join(cards)}
{_rating_export_section(sheet) if sheet_valid else ''}
{_review_export_section(brief.campaign_id, review_forms) if review_forms else ''}
{_saved_reviews_section(out_path, brief.campaign_id, current_clips, brief_cmd)}
{_saved_editorial_ratings_section(out_path, brief.campaign_id, current_clips, brief_cmd)}
<p class="muted">Also see <a href="validation_report.md">validation_report.md</a> and <a href="validation_report.json">validation_report.json</a>.</p>
<script>
(function () {{
  document.addEventListener('click', function (event) {{
    var button = event.target && event.target.closest ? event.target.closest('button.seek') : null;
    if (!button) {{ return; }}
    var target = button.getAttribute('data-seek-target') || '';
    var time = parseFloat(button.getAttribute('data-seek-time'));
    if (!target || !isFinite(time)) {{ return; }}
    var articles = document.querySelectorAll('article.clip');
    var article = null;
    Array.prototype.forEach.call(articles, function (node) {{
      if (node.getAttribute('id') === target) {{ article = node; }}
    }});
    if (!article) {{ return; }}
    var video = article.querySelector('.video video');
    if (!video) {{ return; }}
    if (isFinite(video.duration) && video.duration > 0) {{
      time = Math.max(0, Math.min(time, video.duration));
    }}
    video.currentTime = time;
  }});
}})();
</script>
</body>
</html>
"""


def write_review_page(
    settings: Settings,
    brief: CampaignBrief,
    out_dir: str | Path,
    *,
    state: dict | None = None,
    brief_arg: str = "<brief>",
) -> Path:
    """Write ``review.html`` into the campaign output folder and return its path."""
    out_path = Path(out_dir).resolve()
    out_path.mkdir(parents=True, exist_ok=True)
    path = review_path(out_path)
    path.write_text(
        build_review_html(settings, brief, out_path, state=state, brief_arg=brief_arg),
        encoding="utf-8",
    )
    return path
