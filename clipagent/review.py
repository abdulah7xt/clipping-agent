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

from .brief import CampaignBrief
from .config import Settings
from .evaluation import RATING_FIELDS, validate_sheet
from .external_eval import load_external_evaluations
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


def _storyboard_section(out_path: Path, clip_id: str) -> str:
    """Real extracted frames and timestamps; never a semantic description."""
    payload = _load_json(out_path / "storyboards" / clip_id / "frames.json")
    sheet = payload.get("contact_sheet") if isinstance(payload, dict) else None
    if not sheet:
        return ""
    sheet_rel = f"storyboards/{clip_id}/{Path(str(sheet)).name}"
    rows = "".join(
        f"<tr><td>{index}</td><td>{_e(clip_t)}s</td><td>{_e(source_t)}s</td></tr>"
        for index, (clip_t, source_t) in enumerate(
            zip(
                payload.get("clip_relative_timestamps") or [],
                payload.get("source_relative_timestamps") or [],
            ),
            start=1,
        )
    )
    frame_links = " ".join(
        f'<a href="storyboards/{clip_id}/frames/{_e(name)}">{_e(name)}</a>'
        for name in sorted(payload.get("frame_sha256") or {})
    )
    return (
        '<section class="storyboard"><h4>Storyboard (real frames, not semantic understanding)</h4>'
        f'<img class="contact" src="{_e(sheet_rel)}" alt="storyboard contact sheet">'
        "<table><thead><tr><th>#</th><th>Clip t</th><th>Source t</th></tr></thead>"
        f"<tbody>{rows}</tbody></table>"
        f'<p class="muted">Frames: {frame_links}</p></section>'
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
    _ = settings
    out_path = Path(out_dir).resolve()
    state_data = state if isinstance(state, dict) else _load_json(out_path / "state.json")
    report = _load_json(out_path / "validation_report.json")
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
    external_dir = out_path / "external-evaluations"
    current_clips: dict[str, dict] = {}
    if external_dir.is_dir() and any(external_dir.glob("*.json")):
        for clip_json in (out_path / "clips").glob("*/clip.json"):
            media_file = clip_json.parent / "clip.mp4"
            if media_file.is_file():
                meta = _load_json(clip_json)
                current_clips[clip_json.parent.name] = {
                    "sha256": _sha256_file(media_file),
                    "duration": float((meta.get("media") or {}).get("duration") or 0.0),
                }
    external_by_clip = load_external_evaluations(out_path, current_clips)
    known_clip_ids = set(clips_state) | {
        path.parent.name for path in (out_path / "clips").glob("*/clip.json")
    }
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

    clip_ids = list(clips_state.keys())
    for meta_dir in sorted((out_path / "clips").glob("*/clip.json")):
        cid = meta_dir.parent.name
        if cid not in clip_ids:
            clip_ids.append(cid)
    if not clip_ids:
        cards.append("<p>No clips have been rendered yet. Run <code>python -m clipagent run " + _e(brief_cmd) + "</code>.</p>")
    review_forms: list[tuple[str, str]] = []

    for clip_id in clip_ids:
        clip_dir = out_path / "clips" / clip_id
        meta = _load_json(clip_dir / "clip.json")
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
        clip_digest = _sha256_file(clip_dir / "clip.mp4") if (clip_dir / "clip.mp4").is_file() else ""
        if clip_digest:
            review_forms.append((clip_id, clip_digest))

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
      {_external_reports(external_by_clip.get(clip_id) or [])}
      {_storyboard_section(out_path, clip_id)}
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
<p class="muted">Also see <a href="validation_report.md">validation_report.md</a> and <a href="validation_report.json">validation_report.json</a>.</p>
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
