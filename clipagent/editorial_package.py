"""Editorial evaluation packages and same-clip evaluator comparison.

Everything is local: packages are plain folders, nothing is uploaded, and no
evaluation or human rating is ever created automatically.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import shutil
import uuid
from pathlib import Path

from .brief import CampaignBrief
from .config import Settings
from .external_eval import _structure_errors
from .frames import clip_storyboard
from .media import probe
from .util import utc_now
from .workflow import campaign_out_dir, load_state

EDITORIAL_FIELDS = {
    "hook_accuracy": "1 = hook misrepresents the clip, 5 = fully accurate",
    "opening_strength": "1 = no reason to keep watching, 5 = immediate reason",
    "interest": "1 = not interesting, 5 = very interesting",
    "story_coherence": "1 = incoherent, 5 = clear beginning/payoff",
    "pacing": "1 = dead time dominates, 5 = tight pacing",
    "music_suitability": "1 = music fights the scene, 5 = fits well",
    "original_audio_balance": "1 = original audio inaudible, 5 = well balanced",
    "framing": "1 = important content cut off, 2 = poor, 5 = appropriate",
}
EDITORIAL_VERDICTS = ("KEEP", "REVISE", "REJECT")
EDITORIAL_SCHEMA_VERSION = "editorial-rating/v1"

PROMPT_A = """\
You are Evaluator A, a strict short-form story editor.

1. Does the opening hook accurately describe what actually occurs in the clip?
2. What happens in the first three seconds?
3. Is there an immediate reason to keep watching?
4. Is the story coherent from beginning to payoff?
5. Is the moment interesting, and where does it lose momentum?
6. Is there dead time or unnecessary repetition?

Rules: evaluate the supplied video itself, not its title. Provide timestamps for
every specific criticism. Separate observed facts from interpretation, and say
"cannot verify" whenever the footage does not support a claim. Never predict
views or promise virality. Return JSON matching the provided template with one
KEEP, REVISE or REJECT verdict.
"""

PROMPT_B = """\
You are Evaluator B, a strict audio, pacing and framing editor.

1. Does the music fit the footage?
2. Is the original game/speech audio audible and balanced against the music?
3. Is the opening strong, and does the ending land?
4. Is the framing appropriate - is important content cut off or too small?
5. Is there distracting or unnecessary movement?
6. Where does pacing drag or rush?

Rules: evaluate the supplied video itself. Provide timestamps for every specific
criticism. Distinguish what you observed from what you infer, and state
uncertainty explicitly. Never predict views or guarantee virality. Return JSON
matching the provided template with one KEEP, REVISE or REJECT verdict.
"""


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _json_template(clip_id: str, digest: str, focus: str) -> dict:
    return {
        "evaluator": f"<evaluator name - {focus}>",
        "evaluated_at": "<YYYY-MM-DD>",
        "clip_id": clip_id,
        "clip_sha256": digest,
        "hook_assessment": "<fill: does the hook match what actually happens?>",
        "story_and_pacing": "<fill with timestamps>",
        "audio_and_music": "<fill with timestamps>",
        "framing": "<fill with timestamps>",
        "timestamped_findings": [{"timestamp": 0.0, "finding": "<fill>", "severity": "info"}],
        "suggested_changes": ["<fill>"],
        "confidence": "medium",
        "overall_verdict": "REVISE",
    }


def _human_template(clip_id: str, digest: str, duration: float) -> dict:
    return {
        "schema_version": EDITORIAL_SCHEMA_VERSION,
        "clip_id": clip_id,
        "clip_sha256": digest,
        "clip_duration": duration,
        "reviewer": "",
        "reviewed_at": "",
        "ratings": {name: None for name in EDITORIAL_FIELDS},
        "overall_decision": None,
        "timestamped_observations": [{"timestamp": None, "observation": ""}],
        "revision_instructions": "",
        "rating_scale": EDITORIAL_FIELDS,
        "allowed_decisions": list(EDITORIAL_VERDICTS),
        "note": "Blank fields stay blank. Ratings are never filled automatically.",
    }


def _timeline(clip_id: str, meta: dict, selection: dict, digest: str) -> dict:
    source = meta.get("source") or {}
    start = float(source.get("start") or 0.0)
    end = float(source.get("end") or 0.0)
    render = meta.get("render") or {}
    media = meta.get("media") or {}
    cues = ((render.get("subtitle_validation") or {}).get("cues")) or []
    cuts = [float(cut) for cut in selection.get("scene_cuts_in_source") or []]
    entries: list[dict] = [
        {"t": 0.0, "source_t": round(start, 3), "kind": "clip_start", "source": "clip.json", "evidence": "measured"},
        {"t": round(end - start, 3), "source_t": round(end, 3), "kind": "clip_end", "source": "clip.json", "evidence": "measured"},
    ]
    for cut in cuts:
        if start <= cut <= end:
            entries.append({"t": round(cut - start, 3), "source_t": round(cut, 3), "kind": "scene_cut", "source": "selection.json", "evidence": "measured"})
    for cue in cues:
        entries.append({"t": cue.get("start"), "source_t": round(start + float(cue.get("start") or 0), 3), "kind": "subtitle_cue_start", "source": "clip.json", "evidence": "measured"})
        entries.append({"t": cue.get("end"), "source_t": round(start + float(cue.get("end") or 0), 3), "kind": "subtitle_cue_end", "source": "clip.json", "evidence": "measured"})
    entries.sort(key=lambda item: (float(item.get("t") or 0), str(item.get("kind"))))
    duration = float(media.get("duration") or 0.0)
    unavailable = []
    if not render.get("music_selection"):
        unavailable.append("music selection: UNAVAILABLE (no music configured)")
    if (render.get("subtitle_validation") or {}).get("word_level_alignment") != "ASSESSED":
        unavailable.append("word-level alignment: NOT_ASSESSED (no verified transcript)")
    unavailable.append("semantic events / retention: NOT_ASSESSED (no visual-semantic model)")
    return {
        "clip_id": clip_id,
        "clip_sha256": digest,
        "duration": duration,
        "source": {"relative": source.get("campaign_relative"), "start": start, "end": end},
        "entries": entries,
        "unavailable": unavailable,
        "evidence_classes": {
            "technical_measurement": "entries with evidence=measured",
            "automated_heuristic": "interest components in clip.json",
            "external_ai_opinion": "none imported for this package",
            "human_observation": "none recorded",
        },
        "caveats": [
            "A scene cut is not an interesting event.",
            "Motion is not meaningful action.",
            "A caption is not proof of a visual event.",
            "A static motion-guided crop is not subject tracking.",
        ],
    }


def _sanitized_metadata(clip_id: str, meta: dict, digest: str) -> dict:
    source = meta.get("source") or {}
    render = meta.get("render") or {}
    music = render.get("music_selection") or {}
    reframe = render.get("reframe") or {}
    hooks = (meta.get("creative") or {}).get("hook_candidates") or []
    return {
        "clip_id": clip_id,
        "clip_sha256": digest,
        "source": {
            "relative": source.get("campaign_relative"),
            "start": source.get("start"),
            "end": source.get("end"),
            "has_audio": source.get("has_audio"),
        },
        "media": {
            key: (meta.get("media") or {}).get(key)
            for key in ("width", "height", "duration", "fps", "video_codec", "audio_codec", "has_audio")
        },
        "caption": (meta.get("caption") or {}).get("text"),
        "subtitle": {
            "source": render.get("subtitle_source"),
            "validation": render.get("subtitle_validation"),
        },
        "audio": {
            "normalized": render.get("audio_normalized"),
            "music_mode": music.get("mode"),
            "music_track": music.get("track"),
            "music_volume": render.get("music_volume"),
            "ducking": render.get("music_ducking"),
        },
        "framing": {
            "requested": reframe.get("requested"),
            "effective": reframe.get("effective"),
            "fallback": reframe.get("fallback"),
            "reason": reframe.get("reason"),
            "limitation": "Static motion-guided crop is not subject tracking.",
        },
        "hooks": [
            {
                "hook": hook.get("hook"),
                "score": hook.get("score"),
                "provenance": hook.get("provenance") or {},
            }
            for hook in hooks
        ],
    }


def _safe_clip_id(clip_id: str, inventory: dict) -> str:
    """Reject unknown IDs and anything that is not a plain filename component."""
    if not isinstance(clip_id, str) or not clip_id or clip_id in {".", ".."}:
        raise ValueError(f"invalid clip id {clip_id!r}")
    if "/" in clip_id or "\\" in clip_id or Path(clip_id).is_absolute() or Path(clip_id).name != clip_id:
        raise ValueError(f"unsafe clip id {clip_id!r}: path separators and traversal are rejected")
    if clip_id not in inventory:
        raise ValueError(f"unknown clip id {clip_id!r}: not in the current campaign")
    return clip_id


def prepare_evaluation_package(
    settings: Settings,
    brief: CampaignBrief,
    *,
    clip_ids: list[str] | None = None,
    root: str | Path | None = None,
) -> Path:
    """Create one unique, non-overwriting evaluation package and return its path."""
    out_dir = campaign_out_dir(settings, brief.campaign_id)
    state = load_state(out_dir, brief.campaign_id)
    inventory = state.get("clips") or {}
    requested = clip_ids if clip_ids is not None else list(inventory)
    targets = [_safe_clip_id(clip_id, inventory) for clip_id in requested]
    if not targets:
        raise ValueError("no clips found; run the pipeline first")
    clips = []
    for clip_id in targets:
        clip_path = out_dir / "clips" / clip_id / "clip.mp4"
        if not clip_path.is_file():
            raise FileNotFoundError(f"{clip_id}: clip.mp4 is missing")
        clips.append((clip_id, clip_path))
    base = Path(root) if root else out_dir / "editorial-evaluations"
    required = int(sum(path.stat().st_size for _, path in clips) * 1.2) + 50 * 1024 * 1024
    base.mkdir(parents=True, exist_ok=True)
    free = shutil.disk_usage(base).free
    if free < required:
        raise OSError(f"insufficient disk space: need ~{required} bytes, {free} available")
    package = base / f"{utc_now().replace(':', '').replace('-', '')}-{uuid.uuid4().hex[:8]}"
    if package.exists():
        raise FileExistsError(f"refusing to overwrite {package}")
    package.mkdir(parents=True)

    selection_data = json.loads((out_dir / "selection.json").read_text(encoding="utf-8"))
    selection_by_clip = {item.get("clip_id"): item for item in selection_data.get("selections") or []}
    report_path = out_dir / "validation_report.json"
    report = json.loads(report_path.read_text(encoding="utf-8")) if report_path.is_file() else {"clips": []}
    report_by_clip = {item.get("clip_id"): item for item in report.get("clips") or []}

    manifest = {"campaign_id": brief.campaign_id, "created_at": utc_now(), "clips": [], "published": False}
    for clip_id, clip_path in clips:
        digest = _sha256_file(clip_path)
        info = probe(settings, clip_path)
        meta = json.loads((clip_path.parent / "clip.json").read_text(encoding="utf-8"))
        selection = selection_by_clip.get(clip_id) or {}
        media_target = package / "media" / f"{clip_id}.mp4"
        media_target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(clip_path, media_target)
        if _sha256_file(media_target) != digest:
            raise OSError(f"{clip_id}: copied media hash mismatch")
        storyboard = clip_storyboard(
            settings,
            clip_path,
            package / "storyboards" / clip_id,
            source_start=float((meta.get("source") or {}).get("start") or 0.0),
            max_frames=12,
            scene_cuts=selection.get("scene_cuts_in_source"),
        )
        timeline = _timeline(clip_id, meta, selection, digest)
        (package / "timelines").mkdir(exist_ok=True)
        (package / "timelines" / f"{clip_id}.json").write_text(json.dumps(timeline, indent=2), encoding="utf-8")
        (package / "metadata").mkdir(exist_ok=True)
        (package / "metadata" / f"{clip_id}.json").write_text(
            json.dumps(_sanitized_metadata(clip_id, meta, digest), indent=2), encoding="utf-8"
        )
        clip_report = report_by_clip.get(clip_id) or {}
        manifest["clips"].append(
            {
                "clip_id": clip_id,
                "sha256": digest,
                "duration": info.duration,
                "resolution": f"{info.width}x{info.height}",
                "source_start": (meta.get("source") or {}).get("start"),
                "source_end": (meta.get("source") or {}).get("end"),
                "storyboard": str((package / "storyboards" / clip_id / "frames.json").relative_to(package)).replace("\\", "/"),
                "storyboard_frames": storyboard.get("frame_count"),
                "timeline": f"timelines/{clip_id}.json",
                "metadata": f"metadata/{clip_id}.json",
                "validation": {
                    "valid": clip_report.get("valid"),
                    "failures": [c.get("id") for c in clip_report.get("checks") or [] if c.get("status") == "fail"],
                    "warnings": [c.get("id") for c in clip_report.get("checks") or [] if c.get("status") == "warn"],
                },
            }
        )
    (package / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    for name, prompt, focus in (
        ("retensis", PROMPT_A, "story and hooks"),
        ("second-opinion", PROMPT_B, "audio, pacing and framing"),
    ):
        folder = package / "evaluations" / name
        folder.mkdir(parents=True)
        (folder / "prompt.md").write_text(prompt, encoding="utf-8")
        for item in manifest["clips"]:
            (folder / f"{item['clip_id']}-template.json").write_text(
                json.dumps(_json_template(item["clip_id"], item["sha256"], focus), indent=2),
                encoding="utf-8",
            )
    rating = {
        "schema_version": "editorial-rating-collection/v1",
        "campaign_id": brief.campaign_id,
        "instructions": "Fill in only what you actually reviewed; blanks stay null.",
        "clips": [
            _human_template(item["clip_id"], item["sha256"], item["duration"]) for item in manifest["clips"]
        ],
    }
    (package / "rating-template.json").write_text(json.dumps(rating, indent=2), encoding="utf-8")
    (package / "EVALUATION_PROMPT.md").write_text(
        "# Evaluation prompt\n\n" + PROMPT_A + "\n\n--- second opinion ---\n\n" + PROMPT_B, encoding="utf-8"
    )
    (package / "README.md").write_text(
        "\n".join(
            [
                f"# Evaluation package - {brief.campaign_id}",
                "",
                "Local folder only. Nothing was uploaded or evaluated.",
                "",
                "1. Open `media/<clip>.mp4` and `storyboards/<clip>/contact-sheet.png`.",
                "2. Read `timelines/<clip>.json` for timestamped measured evidence.",
                "3. Upload the clip MANUALLY to the external evaluator you choose.",
                "4. Paste the matching `evaluations/<name>/prompt.md` and save the returned JSON.",
                "5. Import it: `python -m clipagent import-evaluation <brief> --file <report.json>`.",
                "6. Two independent evaluators should not see each other's answers.",
                "7. Fill `rating-template.json` only with your own observations.",
                "",
                "Unverified: external AI evaluation and human ratings have NOT been done.",
            ]
        ),
        encoding="utf-8",
    )
    return package


def _tokens(text: str) -> set[str]:
    return {word for word in re.findall(r"[a-z]{4,}", str(text or "").lower())}


def _valid_duration(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    if not math.isfinite(number) or number <= 0:
        return None
    return number


def compare_evaluations(first: dict, second: dict, *, current_clips: dict[str, dict] | None = None) -> dict:
    """Compare two imported opinions of the SAME current clip hash.

    Current-media validation is mandatory: a comparison without the current
    clip inventory is refused rather than accepted unverified.
    """
    if current_clips is None:
        raise ValueError("current clip inventory is required; refusing to compare without current-media validation")
    for label, report in (("first", first), ("second", second)):
        errors = _structure_errors(report or {})
        if errors:
            raise ValueError(f"{label} report is malformed: {', '.join(errors)}")
    if first.get("clip_id") != second.get("clip_id"):
        raise ValueError("reports refer to different clip ids")
    if str(first.get("clip_sha256", "")).lower() != str(second.get("clip_sha256", "")).lower():
        raise ValueError("reports refer to different media hashes; compare only evaluations of the same current clip")
    if str(first.get("evaluator", "")).strip().lower() == str(second.get("evaluator", "")).strip().lower():
        raise ValueError("the two reports have the same evaluator identity; a second independent opinion is required")
    clip_id = first.get("clip_id")
    current = current_clips.get(clip_id)
    if not isinstance(current, dict):
        raise ValueError(f"no current clip {clip_id!r}; these reports are historical")
    current_hash = current.get("sha256")
    if not isinstance(current_hash, str) or not current_hash.strip():
        raise ValueError(f"campaign metadata for {clip_id!r} has no valid media hash; cannot validate reports")
    if str(first.get("clip_sha256", "")).lower() != current_hash.lower():
        raise ValueError("reports describe a previous media version (stale); they are historical, not current")
    duration = _valid_duration(current.get("duration"))
    if duration is None:
        raise ValueError("current clip duration is unavailable; timestamps cannot be validated")
    for label, report in (("first", first), ("second", second)):
        for item in report.get("timestamped_findings") or []:
            stamp = (item or {}).get("timestamp")
            if isinstance(stamp, bool) or not isinstance(stamp, (int, float)):
                raise ValueError(f"{label} report has a non-numeric timestamp {stamp!r}")
            if not math.isfinite(float(stamp)) or not 0 <= float(stamp) <= duration:
                raise ValueError(f"{label} report timestamp {stamp!r} is outside 0-{duration:g}s")

    fields = ("hook_assessment", "story_and_pacing", "audio_and_music", "framing")
    comparison: dict = {}
    for field_name in fields:
        left, right = _tokens(first.get(field_name)), _tokens(second.get(field_name))
        if not left or not right:
            advisory = "UNKNOWN"
            overlap = None
        else:
            overlap = round(len(left & right) / len(left | right), 4)
            advisory = "ADVISORY_OVERLAP" if overlap >= 0.3 else "ADVISORY_DIVERGENCE"
        comparison[field_name] = {
            "first": first.get(field_name),
            "second": second.get(field_name),
            "lexical_overlap": overlap,
            "lexical_overlap_advisory": advisory,
            "agreement_is_advisory": True,
        }
    verdicts = {"first": first.get("overall_verdict"), "second": second.get("overall_verdict")}
    return {
        "clip_id": first.get("clip_id"),
        "clip_sha256": first.get("clip_sha256"),
        "evaluators": [first.get("evaluator"), second.get("evaluator")],
        "verdicts": verdicts,
        "verdict_agreement": verdicts["first"] == verdicts["second"],
        "verdict_conflict": {verdicts["first"], verdicts["second"]} == {"KEEP", "REJECT"},
        "confidence": {"first": first.get("confidence"), "second": second.get("confidence")},
        "fields": comparison,
        "timestamped_findings": {
            "first": first.get("timestamped_findings") or [],
            "second": second.get("timestamped_findings") or [],
        },
        "suggested_changes": {
            "first": first.get("suggested_changes") or [],
            "second": second.get("suggested_changes") or [],
        },
        "human_inspection_needed": [
            field_name
            for field_name, value in comparison.items()
            if value["lexical_overlap_advisory"] != "ADVISORY_OVERLAP"
        ],
        "note": "Opinions only - lexical overlap is advisory, not verified semantic agreement; no averaged score and no effect on approval or publishing.",
    }
