"""Evidence-based clip quality assessment.

Produces a versioned JSON/Markdown report with one component per quality
dimension. Unknown metrics are NOT_ASSESSED, never silently passing. Hard
failures override averages. Scores are not view or virality predictions, and
no frame is sent to a remote model.
"""

from __future__ import annotations

import json
import re
import statistics
from dataclasses import dataclass, field
from pathlib import Path

from .brief import CampaignBrief
from .captions import contains_phrase
from .config import Settings
from .creative import detect_ai_tells, score_hook
from .media import MediaError, probe, run_command
from .quality import analyze_media_quality
from .util import utc_now

PLACEHOLDER_RE = re.compile(r"\{\{?[A-Za-z_][A-Za-z0-9_ -]*\}?\}")
NUMBER_RE = re.compile(r"\d[\d,.]*")

PASS = "PASS"
WARN = "WARN"
FAIL = "FAIL"
NOT_ASSESSED = "NOT_ASSESSED"

SUBJECTIVE = {"hook", "text_quality"}


@dataclass
class Component:
    id: str
    status: str
    message: str
    score: float | None = None
    confidence: str = "medium"
    evidence: dict = field(default_factory=dict)
    limitations: str = ""

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "status": self.status,
            "message": self.message,
            "score": self.score,
            "confidence": self.confidence,
            "evidence": self.evidence,
            "limitations": self.limitations,
        }


def _status_for_score(score: float, *, fail_below: float = 40, warn_below: float = 65) -> str:
    if score < fail_below:
        return FAIL
    if score < warn_below:
        return WARN
    return PASS


def _measure_loudness(settings: Settings, path: Path) -> dict:
    if not settings.ffmpeg_bin:
        return {"error": "ffmpeg not found"}
    try:
        proc = run_command(
            [
                settings.ffmpeg_bin, "-hide_banner", "-nostats", "-i", str(path), "-vn",
                "-af", "loudnorm=print_format=json", "-f", "null", "-",
            ],
            timeout=180,
        )
    except MediaError as exc:
        return {"error": str(exc)}
    text = proc.stderr or proc.stdout or ""
    match = re.search(r"\{[^{}]*\"input_i\"[^{}]*\}", text, re.DOTALL)
    if not match:
        return {"error": "loudnorm did not return JSON"}
    try:
        data = json.loads(match.group(0))
    except json.JSONDecodeError as exc:
        return {"error": f"unreadable loudnorm JSON: {exc}"}
    return {
        "input_i": float(data.get("input_i", 0) or 0),
        "input_tp": float(data.get("input_tp", 0) or 0),
        "input_lra": float(data.get("input_lra", 0) or 0),
    }


def _media_component(settings: Settings, media_path: Path, info) -> Component:
    evidence: dict = {
        "width": info.width,
        "height": info.height,
        "duration": info.duration,
        "fps": info.fps,
        "video_codec": info.video_codec,
        "audio": info.has_audio,
        "size_bytes": info.size_bytes,
    }
    if not settings.ffmpeg_bin:
        return Component("media_integrity", NOT_ASSESSED, "ffmpeg not configured", evidence=evidence)
    try:
        decode = run_command(
            [settings.ffmpeg_bin, "-hide_banner", "-loglevel", "error", "-i", str(media_path), "-f", "null", "-"],
            timeout=600,
        )
    except MediaError as exc:
        return Component("media_integrity", FAIL, f"decode failed: {exc}", evidence=evidence)
    evidence["decode_exit"] = decode.returncode
    if decode.returncode != 0:
        return Component(
            "media_integrity", FAIL, "full media decode failed",
            evidence={**evidence, "decode_stderr": (decode.stderr or "")[-400:]}, confidence="high",
        )
    quality = analyze_media_quality(settings, media_path, has_audio=info.has_audio, duration=info.duration)
    if quality.error:
        return Component(
            "media_integrity", WARN, f"decode ok but quality analysis failed: {quality.error}",
            evidence=evidence, limitations="black/freeze/sharpness not measured",
        )
    window = quality.window(0.0, info.duration)
    evidence.update(
        {
            "black_ratio": window.black_ratio,
            "frozen_ratio": window.frozen_ratio,
            "sharpness": window.sharpness,
            "brightness": window.brightness,
        }
    )
    score = 100.0
    score -= min(100.0, window.black_ratio * 100)
    score -= min(100.0, window.frozen_ratio * 100)
    if window.sharpness is not None and window.sharpness > 12:
        score -= 20
    status = FAIL if window.black_ratio >= 0.5 or window.frozen_ratio >= 0.8 else _status_for_score(score)
    return Component("media_integrity", status, "probe + full decode + visual quality", score=max(0.0, score), evidence=evidence, confidence="high")


def _audio_component(settings: Settings, media_path: Path, info, quality) -> Component:
    if not info.has_audio:
        return Component("audio", NOT_ASSESSED, "no audio track", confidence="high")
    evidence = {"mean_db": quality.audio_mean_db, "peak_db": quality.audio_max_db}
    loudness = _measure_loudness(settings, media_path)
    if "input_i" in loudness:
        evidence["integrated_lufs"] = loudness["input_i"]
        evidence["true_peak_db"] = loudness["input_tp"]
    else:
        evidence["loudness_error"] = loudness.get("error")
    peak = quality.audio_max_db
    mean = quality.audio_mean_db
    status = PASS
    notes = []
    if peak is None or mean is None:
        status = NOT_ASSESSED
        notes.append("peak/mean could not be measured")
    else:
        if peak >= -0.1:
            status = FAIL
            notes.append("peak at full scale (clipping risk)")
        elif peak >= -1.0:
            status = WARN
            notes.append("peak close to full scale")
        if mean <= -50:
            status = FAIL
            notes.append("effectively silent")
    lufs = evidence.get("integrated_lufs")
    if lufs is not None and not (-20.0 <= lufs <= -12.0):
        if status == PASS:
            status = WARN
        notes.append(f"integrated loudness {lufs:g} LUFS outside -20..-12")
    score = 100.0
    if peak is not None:
        score = min(score, max(0.0, min(100.0, (-0.1 - peak) / 0.9 * 100)))
    if lufs is not None:
        score = min(score, max(0.0, 100.0 - abs(lufs + 16.0) * 10))
    return Component("audio", status, "; ".join(notes) or "peak, loudness and silence measured", score=round(score, 1), evidence=evidence, confidence="high" if lufs is not None else "medium", limitations="" if lufs is not None else "integrated loudness unavailable")


def _ass_cues(ass_path: Path) -> list[tuple[float, float, str]]:
    from .validate import parse_ass_cues

    if not ass_path.is_file():
        return []
    try:
        return parse_ass_cues(ass_path.read_text(encoding="utf-8"))
    except OSError:
        return []


def _style_margin(ass_path: Path) -> int | None:
    if not ass_path.is_file():
        return None
    for line in ass_path.read_text(encoding="utf-8").splitlines():
        if line.startswith("Style:"):
            parts = line.split(",")
            if len(parts) > 21:
                try:
                    return int(parts[21])
                except ValueError:
                    return None
    return None


def _subtitles_component(brief: CampaignBrief, meta: dict, out_dir: Path, clip_id: str, duration: float, height: int) -> Component:
    if not brief.subtitles_enabled:
        return Component("subtitles", NOT_ASSESSED, "subtitles disabled by the brief")
    ass_path = out_dir / "clips" / clip_id / "captions.ass"
    cues = _ass_cues(ass_path)
    if not cues:
        return Component("subtitles", FAIL, "no burned-in caption cues could be read", confidence="high")
    from .validate import cue_coverage

    coverage = cue_coverage(cues, duration)
    margin = _style_margin(ass_path)
    margin_fraction = (margin / height) if (margin is not None and height > 0) else None
    phrase_times = {
        phrase: round(sum(end - start for start, end, text in cues if contains_phrase(text, phrase)), 2)
        for phrase in brief.onscreen_phrases
    }
    density = len(cues) / (duration / 60.0) if duration > 0 else 0.0
    max_chars = max(len(text) for _s, _e, text in cues)
    evidence = {
        "cue_count": len(cues),
        "coverage": round(coverage, 4),
        "margin_v_px": margin,
        "margin_fraction": round(margin_fraction, 4) if margin_fraction is not None else None,
        "phrase_visible_seconds": phrase_times,
        "cues_per_minute": round(density, 2),
        "max_cue_chars": max_chars,
    }
    status = PASS
    notes = []
    if margin_fraction is not None and margin_fraction < 0.10:
        status = FAIL
        notes.append("subtitle margin below 10% (unsafe)")
    elif margin_fraction is not None and margin_fraction < 0.18:
        status = WARN
        notes.append("subtitle margin below the 18% platform recommendation")
    if coverage < 0.5:
        status = FAIL
        notes.append("cues cover less than half the clip")
    elif coverage < 0.8 and status != FAIL:
        status = WARN
        notes.append("cue coverage below 80%")
    for phrase, seconds in phrase_times.items():
        if seconds <= 0:
            status = FAIL
            notes.append(f'required phrase "{phrase}" never fully visible')
        elif seconds < 2.0 and status != FAIL:
            status = WARN
            notes.append(f'required phrase "{phrase}" visible only {seconds:g}s')
    if max_chars > 90 and status == PASS:
        status = WARN
        notes.append("very long cue text (readability proxy)")
    score = 100.0 - max(0.0, (0.18 - (margin_fraction or 0)) * 300) - max(0.0, (0.8 - coverage) * 60)
    return Component("subtitles", status, "; ".join(notes) or "coverage, timing, density and safe area in range", score=round(max(0.0, min(100.0, score)), 1), evidence=evidence, limitations="readability is a text/geometry proxy; OCR and human viewing are not performed")


def _compliance_component(brief: CampaignBrief, meta: dict) -> Component:
    caption = str((meta.get("caption") or {}).get("text") or "")
    subtitle = str((meta.get("render") or {}).get("subtitle_text") or "")
    missing = [phrase for phrase in brief.mandatory_phrases if not contains_phrase(caption, phrase)]
    missing_onscreen = [phrase for phrase in brief.onscreen_phrases if not contains_phrase(subtitle, phrase)]
    banned = [phrase for phrase in brief.banned_phrases if contains_phrase(caption, phrase)]
    evidence = {"missing_caption_phrases": missing, "missing_onscreen_phrases": missing_onscreen, "banned_found": banned}
    if missing or missing_onscreen or banned:
        return Component("branding_compliance", FAIL, "campaign text rules failed", evidence=evidence, confidence="high")
    return Component("branding_compliance", PASS, "mandatory phrases present and no banned phrase", score=100.0, evidence=evidence, confidence="high")


def _placeholder_component(meta: dict) -> Component:
    texts = {
        "caption": str((meta.get("caption") or {}).get("text") or ""),
        "subtitle": str((meta.get("render") or {}).get("subtitle_text") or ""),
        "hooks": " ".join(str(item.get("hook") or "") for item in (meta.get("creative") or {}).get("hook_candidates") or []),
    }
    found = {name: sorted(set(PLACEHOLDER_RE.findall(text))) for name, text in texts.items()}
    found = {name: items for name, items in found.items() if items}
    if found:
        return Component("placeholders", FAIL, "unresolved template placeholders", evidence={"found": found}, confidence="high")
    return Component("placeholders", PASS, "no unresolved template placeholders", score=100.0, confidence="high")


def _hook_component(meta: dict) -> Component:
    hooks = (meta.get("creative") or {}).get("hook_candidates") or []
    if not hooks:
        return Component("hook", NOT_ASSESSED, "no hook candidates recorded")
    best = hooks[0]
    provenance = best.get("provenance") if isinstance(best.get("provenance"), dict) else {}
    if provenance.get("verification") == "unsupported_claim":
        return Component(
            "hook",
            FAIL,
            f'top hook makes claims unsupported by local evidence: "{best.get("hook")}"',
            score=float(best.get("score") or 0),
            evidence={
                "hook": best.get("hook"),
                "score": best.get("score"),
                "verification": "unsupported_claim",
                "unsupported_claims": provenance.get("unsupported_claims") or [],
            },
            confidence="high",
            limitations="local provenance check only; it does not assess visual events",
        )
    # A weak hook is a subjective quality warning, not a hard media/compliance
    # failure: the master plan says weak subjective dimensions trigger REVISE.
    status = {"STRONG": PASS, "OK": WARN, "WEAK": WARN}.get(best.get("verdict"), WARN)
    return Component(
        "hook", status, f'best hook: "{best.get("hook")}" ({best.get("verdict")})',
        score=float(best.get("score") or 0), evidence={"hook": best.get("hook"), "score": best.get("score"), "weakest": best.get("weakest")},
        limitations="advisory heuristic; it does not predict views",
    )


def _alignment_component(meta: dict) -> Component:
    hooks = (meta.get("creative") or {}).get("hook_candidates") or []
    caption = str((meta.get("caption") or {}).get("text") or "")
    if not hooks:
        return Component("hook_content_alignment", NOT_ASSESSED, "no hook candidates recorded")
    hook = str(hooks[0].get("hook") or "").lower()
    source = caption.lower()
    hook_words = {word for word in re.findall(r"[a-z]{4,}", hook)}
    source_words = {word for word in re.findall(r"[a-z]{4,}", source)}
    overlap = len(hook_words & source_words) / max(len(hook_words), 1)
    hook_numbers = set(NUMBER_RE.findall(hook))
    source_numbers = set(NUMBER_RE.findall(source))
    invented_numbers = sorted(hook_numbers - source_numbers)
    provenance = hooks[0].get("provenance") if isinstance(hooks[0].get("provenance"), dict) else {}
    evidence = {
        "overlap_ratio": round(overlap, 3),
        "hook_numbers": sorted(hook_numbers),
        "caption_numbers": sorted(source_numbers),
        "invented_numbers": invented_numbers,
        "provenance_verification": provenance.get("verification"),
    }
    if provenance.get("verification") == "unsupported_claim":
        return Component(
            "hook_content_alignment",
            FAIL,
            "top hook is flagged as an unsupported claim by its provenance",
            evidence={**evidence, "unsupported_claims": provenance.get("unsupported_claims") or []},
            confidence="high",
        )
    if invented_numbers:
        return Component("hook_content_alignment", FAIL, "hook contains a number absent from the caption", evidence=evidence, confidence="high")
    status = _status_for_score(overlap * 100, fail_below=20, warn_below=50)
    return Component("hook_content_alignment", status, f"hook/caption word overlap {overlap:.0%}", score=round(overlap * 100, 1), evidence=evidence, limitations="lexical overlap only; no visual understanding")


def _campaign_relevance_component(brief: CampaignBrief, meta: dict) -> Component:
    caption = str((meta.get("caption") or {}).get("text") or "")
    hooks = (meta.get("creative") or {}).get("hook_candidates") or []
    hook_text = " ".join(str(item.get("hook") or "") for item in hooks)
    relevant = [phrase for phrase in brief.mandatory_phrases if contains_phrase(caption, phrase) or contains_phrase(hook_text, phrase)]
    evidence = {"mandatory_phrases": list(brief.mandatory_phrases), "matched": relevant, "title": brief.title}
    if brief.mandatory_phrases and not relevant:
        return Component("campaign_relevance", FAIL, "no campaign phrase appears in caption or hooks", evidence=evidence, confidence="high")
    return Component("campaign_relevance", PASS, "campaign phrase present", score=100.0, evidence=evidence, confidence="high")


def _pacing_component(meta: dict, duration: float, cues: int) -> Component:
    if duration <= 0:
        return Component("pacing", NOT_ASSESSED, "unknown duration")
    selection = meta.get("selection") or {}
    structure = selection.get("structure") if isinstance(selection.get("structure"), dict) else {}
    scenes = None
    cuts_per_second = None
    raw_scenes = structure.get("scene_changes")
    if isinstance(raw_scenes, int) and not isinstance(raw_scenes, bool) and raw_scenes >= 0:
        scenes = raw_scenes
        raw_rate = structure.get("cuts_per_second")
        if isinstance(raw_rate, (int, float)) and not isinstance(raw_rate, bool) and raw_rate >= 0:
            cuts_per_second = round(float(raw_rate), 3)
        else:
            cuts_per_second = scenes / duration
    if scenes is None:
        reason = str(selection.get("reason") or "")
        match = re.search(r"(\d+) scene change", reason)
        scenes = int(match.group(1)) if match else None
        cuts_per_second = scenes / duration if scenes is not None else None
    cues_per_minute = cues / (duration / 60.0) if cues else 0.0
    evidence = {
        "scene_changes": scenes,
        "cuts_per_second": round(cuts_per_second, 3) if cuts_per_second is not None else None,
        "cues_per_minute": round(cues_per_minute, 2),
        "dead_tail": structure.get("dead_tail") if isinstance(structure.get("dead_tail"), bool) else None,
    }
    if cuts_per_second is None:
        return Component("pacing", NOT_ASSESSED, "scene-change count not recorded", evidence=evidence)
    if cuts_per_second > 6:
        return Component("pacing", WARN, f"very fast cutting ({cuts_per_second:.1f}/s)", evidence=evidence)
    if cuts_per_second < 0.1:
        return Component("pacing", WARN, "almost static window", evidence=evidence)
    if structure.get("dead_tail") is True:
        return Component("pacing", WARN, "selected window ends on a low-activity tail", evidence=evidence)
    return Component("pacing", PASS, f"{cuts_per_second:.1f} cuts/s", score=100.0, evidence=evidence, limitations="cut rate is a pacing proxy, not retention data")


def _text_quality_component(meta: dict) -> Component:
    caption = str((meta.get("caption") or {}).get("text") or "")
    if not caption:
        return Component("text_quality", NOT_ASSESSED, "no caption text")
    result = detect_ai_tells(caption)
    scores = dict(result["scores"])
    sentences = [part for part in re.split(r"(?<=[.!?])\s+", caption) if part.strip()]
    if len(sentences) < 3:
        # Burstiness needs several sentences to mean anything.
        scores.pop("BURSTINESS", None)
    values = list(scores.values())
    overall = round(statistics.mean(values) * 0.6 + min(values) * 0.4, 1)
    status = _status_for_score(overall, fail_below=45, warn_below=70)
    return Component(
        "text_quality", status, f"local text panel {overall} ({result['verdict']})",
        score=overall, evidence={"scores": scores, "tells": result["tells"]},
        limitations=result["caveat"],
    )


def decide(components: list[Component]) -> str:
    """Hard failures override averages; unassessed subjective dims need review."""
    by_id = {item.id: item for item in components}
    if any(item.status == FAIL for item in components):
        return "REJECT"
    if any(item.status == WARN for item in components):
        return "REVISE"
    if any(by_id.get(item) is not None and by_id[item].status == NOT_ASSESSED for item in SUBJECTIVE):
        return "REVISE"
    return "READY_FOR_HUMAN_REVIEW"


def assessment_gate_status(decision: str) -> str:
    """Map the assessment decision to the validation check status."""
    if decision == "READY_FOR_HUMAN_REVIEW":
        return "pass"
    if decision == "REVISE":
        return "warn"
    return "fail"


def is_release_ready(decision: str) -> bool:
    """Only a clean assessment is release-ready; REVISE needs human revision."""
    return decision == "READY_FOR_HUMAN_REVIEW"


def assess_clip(
    settings: Settings,
    brief: CampaignBrief,
    campaign_dir: Path,
    out_dir: Path,
    meta: dict,
) -> dict:
    """Assess one rendered clip from files on disk; never calls a remote model."""
    from .validate import _rendered_quality

    clip_id = str(meta.get("clip_id") or "unknown")
    media_rel = str((meta.get("media") or {}).get("path") or f"clips/{clip_id}/clip.mp4")
    media_path = (out_dir / media_rel).resolve()
    components: list[Component] = []
    info = None
    quality = None
    try:
        info = probe(settings, media_path)
    except MediaError as exc:
        components.append(Component("media_integrity", FAIL, f"probe failed: {exc}"))
    if info is not None:
        components.append(_media_component(settings, media_path, info))
        quality = _rendered_quality(settings, media_path, info)
        components.append(_audio_component(settings, media_path, info, quality))
        components.append(_subtitles_component(brief, meta, out_dir, clip_id, info.duration, info.height))
        cues = _ass_cues(out_dir / "clips" / clip_id / "captions.ass")
        components.append(_pacing_component(meta, info.duration, len(cues)))
    else:
        components += [
            Component("audio", NOT_ASSESSED, "media unreadable"),
            Component("subtitles", NOT_ASSESSED, "media unreadable"),
            Component("pacing", NOT_ASSESSED, "media unreadable"),
        ]
    components += [
        _compliance_component(brief, meta),
        _placeholder_component(meta),
        _hook_component(meta),
        _alignment_component(meta),
        _campaign_relevance_component(brief, meta),
        _text_quality_component(meta),
        _visual_semantics_component(),
        _speech_alignment_component(meta),
    ]
    hard_failures = [item.id for item in components if item.status == FAIL]
    warnings = [item.id for item in components if item.status == WARN]
    not_assessed = [item.id for item in components if item.status == NOT_ASSESSED]
    decision = decide(components)
    return {
        "version": 1,
        "clip_id": clip_id,
        "campaign_id": brief.campaign_id,
        "generated_at": utc_now(),
        "media": str(media_path),
        "decision": decision,
        "release_ready": is_release_ready(decision),
        "hard_failures": hard_failures,
        "warnings": warnings,
        "not_assessed": not_assessed,
        "components": {item.id: item.to_dict() for item in components},
        "limitations": [
            "No approved local vision model exists, so visual-semantic quality is NOT_ASSESSED; no frame was sent anywhere.",
            "No real speech transcript exists, so speech alignment is NOT_ASSESSED.",
            "Scores are evidence summaries, not view or virality predictions.",
        ],
    }


def _visual_semantics_component() -> Component:
    return Component(
        "visual_semantics", NOT_ASSESSED,
        "no approved local vision model is installed; remote frame analysis is not permitted",
        limitations="human visual review required",
    )


def _speech_alignment_component(meta: dict) -> Component:
    source = str((meta.get("render") or {}).get("subtitle_source") or "none")
    if source not in {"speech_transcription", "stt"}:
        return Component(
            "speech_alignment", NOT_ASSESSED,
            f"no real speech transcript (subtitle source: {source})",
        )
    return Component(
        "speech_alignment", PASS, "subtitle source is a local speech transcript",
        confidence="medium", limitations="recognition accuracy still needs human review",
    )


def write_assessment(out_dir: Path, assessment: dict) -> tuple[Path, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    json_path = out_dir / "quality-assessment.json"
    md_path = out_dir / "quality-assessment.md"
    json_path.write_text(json.dumps(assessment, indent=2, ensure_ascii=False), encoding="utf-8")
    lines = [
        f"# Clip quality assessment - {assessment.get('clip_id')}",
        "",
        f"- Campaign: {assessment.get('campaign_id')}",
        f"- Generated: {assessment.get('generated_at')}",
        f"- Decision: **{assessment.get('decision')}**",
        f"- Release ready: {assessment.get('release_ready')}",
        f"- Hard failures: {', '.join(assessment.get('hard_failures') or []) or '(none)'}",
        f"- Warnings: {', '.join(assessment.get('warnings') or []) or '(none)'}",
        f"- Not assessed: {', '.join(assessment.get('not_assessed') or []) or '(none)'}",
        "",
        "| Component | Status | Score | Message |",
        "| --- | --- | ---: | --- |",
    ]
    for component in assessment.get("components", {}).values():
        lines.append(
            f"| {component['id']} | {component['status']} | "
            f"{component['score'] if component['score'] is not None else '-'} | {component['message']} |"
        )
    lines += ["", "## Limitations", ""]
    lines += [f"- {item}" for item in assessment.get("limitations") or []]
    md_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return json_path, md_path
