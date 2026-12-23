"""Human evaluation artifact for candidate rankings.

Reads existing campaign artifacts only. It never re-renders, never invents
ratings and never touches approval records.
"""

from __future__ import annotations

import json
from pathlib import Path

from .brief import CampaignBrief
from .util import utc_now

RATING_FIELDS = ("interest", "context", "completeness", "redundancy")
METHOD_NOTE = (
    "Scores are relative heuristics, not probabilities. Ratings are for humans; "
    "leaving them empty is expected until someone reviews the clips."
)


def _blank_ratings() -> dict:
    return {**{field: None for field in RATING_FIELDS}, "comments": ""}


def _quality_by_clip(report: dict) -> dict[str, dict]:
    result: dict[str, dict] = {}
    for clip in report.get("clips", []):
        check = next((item for item in clip.get("checks", []) if item.get("id") == "quality.assessment"), {})
        details = check.get("details") or {}
        result[clip.get("clip_id")] = {
            "valid": bool(clip.get("valid")),
            "assessment_decision": details.get("decision"),
            "release_ready": details.get("release_ready"),
            "warnings": list(details.get("warnings") or []),
            "hard_failures": list(details.get("hard_failures") or []),
        }
    return result


def _candidate(clip_id: str, window: dict, quality: dict, meta: dict | None) -> dict:
    selection = (meta or {}).get("selection") or {}
    interest = selection.get("interest") or window.get("interest") or {}
    return {
        "clip_id": clip_id,
        "source": window.get("source"),
        "start": window.get("start"),
        "end": window.get("end"),
        "duration": round(float(window.get("end") or 0) - float(window.get("start") or 0), 3),
        "rank_methods": ["total_score", "interest_score"],
        "total_score": window.get("score"),
        "interest_score": interest.get("score"),
        "interest_components": interest.get("components") or {},
        "interest_notes": interest.get("notes") or [],
        "technical_quality": quality,
        "explanation": window.get("reason") or "",
        "ratings": _blank_ratings(),
    }


def _balanced_shortlist(candidates: list[dict], top_n: int) -> list[dict]:
    """Alternate the total-score order and the interest order, de-duplicated."""
    by_total = sorted(candidates, key=lambda item: (-(item.get("total_score") or 0), item.get("start") or 0))
    by_interest = sorted(
        candidates, key=lambda item: (-(item.get("interest_score") or 0), item.get("start") or 0)
    )
    seen: set[str] = set()
    ordered: list[dict] = []
    for index in range(max(len(by_total), len(by_interest))):
        for pool in (by_total, by_interest):
            if index < len(pool):
                item = pool[index]
                if item["clip_id"] not in seen:
                    seen.add(item["clip_id"])
                    ordered.append(item)
        if len(ordered) >= top_n:
            break
    return ordered[:top_n]


def build_evaluation(out_dir: str | Path, brief: CampaignBrief, *, top_n: int = 6) -> dict:
    """Build an evidence-linked rating sheet from existing artifacts."""
    out = Path(out_dir)
    selection = json.loads((out / "selection.json").read_text(encoding="utf-8"))
    report_path = out / "validation_report.json"
    report = json.loads(report_path.read_text(encoding="utf-8")) if report_path.is_file() else {}
    quality = _quality_by_clip(report)
    metas: dict[str, dict] = {}
    for clip_json in sorted((out / "clips").glob("*/clip.json")):
        data = json.loads(clip_json.read_text(encoding="utf-8"))
        metas[str(data.get("clip_id"))] = data
    candidates = [
        _candidate(
            window.get("clip_id") or f"clip-{index:02d}",
            window,
            quality.get(window.get("clip_id") or f"clip-{index:02d}") or {"valid": None},
            metas.get(window.get("clip_id") or f"clip-{index:02d}"),
        )
        for index, window in enumerate(selection.get("selections") or [], start=1)
    ]
    candidates = _balanced_shortlist(candidates, top_n)
    return {
        "version": 1,
        "campaign_id": brief.campaign_id,
        "generated_at": utc_now(),
        "source": (selection.get("selections") or [{}])[0].get("source"),
        "method": "balanced shortlist alternating total-score and interest-score order",
        "note": METHOD_NOTE,
        "rating_fields": list(RATING_FIELDS),
        "candidates": candidates,
        "candidate_count": len(candidates),
    }


def write_evaluation(out_dir: str | Path, artifact: dict) -> tuple[Path, Path]:
    """Write rating-sheet.json/md into a NEW evaluation folder (never overwrite)."""
    target = Path(out_dir) / "evaluation"
    json_path = target / "rating-sheet.json"
    if json_path.exists():
        raise FileExistsError(f"refusing to overwrite existing evaluation: {json_path}")
    target.mkdir(parents=True, exist_ok=True)
    json_path.write_text(json.dumps(artifact, indent=2), encoding="utf-8")
    lines = [
        f"# Candidate rating sheet - {artifact['campaign_id']}",
        "",
        f"- Generated: {artifact['generated_at']}",
        f"- Source: {artifact.get('source')}",
        f"- Method: {artifact['method']}",
        f"- Note: {artifact['note']}",
        "",
        "Rate each candidate from 1 (poor) to 5 (excellent); leave blank until reviewed.",
        "",
        "| # | Clip | Window | Duration | Total | Interest | Technical | Interest rating | Context | Completeness | Redundancy | Comments |",
        "| ---: | --- | --- | ---: | ---: | ---: | --- | --- | --- | --- | --- | --- |",
    ]
    for index, item in enumerate(artifact["candidates"], start=1):
        technical = item.get("technical_quality") or {}
        lines.append(
            f"| {index} | {item['clip_id']} | {item['start']}-{item['end']} | {item['duration']}s | "
            f"{item.get('total_score')} | {item.get('interest_score')} | "
            f"{technical.get('assessment_decision') or technical.get('valid')} | "
            "| | | | |"
        )
    lines += ["", "## Explanations", ""]
    for item in artifact["candidates"]:
        lines.append(f"- **{item['clip_id']}** ({item['start']}-{item['end']}): {item['explanation']}")
        if item.get("interest_components"):
            lines.append(f"  - interest components: {item['interest_components']} {item.get('interest_notes') or ''}")
    md_path = target / "rating-sheet.md"
    md_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return json_path, md_path


RATING_GUIDE = {
    "interest": "1 = not interesting, 5 = very interesting",
    "context": "1 = needs prior context, 5 = understandable on its own",
    "completeness": "1 = cut off, 5 = complete moment",
    "redundancy": "1 = distinct, 5 = highly redundant with another candidate (HIGH IS WORSE)",
}
COMMENT_LIMIT = 500
MIN_AGREEMENT_SAMPLE = 5


def validate_submission(sheet: dict, submission: dict) -> dict:
    """Validate a human-completed sheet against the generated rating sheet."""
    errors: list[str] = []
    if not isinstance(submission, dict):
        return {"ok": False, "errors": ["submission must be a JSON object"], "validated": {}, "missing": [], "rated": 0}
    if submission.get("version") != sheet.get("version") or isinstance(submission.get("version"), bool):
        errors.append(f"schema version mismatch: expected the integer {sheet.get('version')!r}")
    if not isinstance(submission.get("campaign_id"), str) or submission.get("campaign_id") != sheet.get("campaign_id"):
        errors.append(f"campaign id mismatch: expected {sheet.get('campaign_id')!r}")
    known = {item["clip_id"]: item for item in sheet.get("candidates") or []}
    validated: dict[str, dict] = {}
    candidates = submission.get("candidates")
    if not isinstance(candidates, list):
        return {"ok": False, "errors": errors + ["candidates must be a list"], "validated": {}, "missing": list(known), "rated": 0}
    for index, item in enumerate(candidates):
        if not isinstance(item, dict):
            errors.append(f"candidate {index}: must be an object")
            continue
        clip_id = item.get("clip_id")
        if not isinstance(clip_id, str) or clip_id not in known:
            errors.append(f"candidate {index}: unknown clip_id {clip_id!r}")
            continue
        if clip_id in validated:
            errors.append(f"candidate {clip_id}: duplicate clip_id")
            continue
        ratings = item.get("ratings")
        if not isinstance(ratings, dict):
            errors.append(f"candidate {clip_id}: ratings must be an object")
            continue
        clean: dict = {}
        for field_name in RATING_FIELDS:
            value = ratings.get(field_name)
            if value is None:
                clean[field_name] = None
                continue
            if isinstance(value, bool) or not isinstance(value, int):
                errors.append(f"candidate {clip_id}: {field_name} must be an integer 1-5 (booleans/strings rejected)")
                continue
            if not 1 <= value <= 5:
                errors.append(f"candidate {clip_id}: {field_name}={value} is outside 1-5")
                continue
            clean[field_name] = value
        comments = ratings.get("comments", "")
        unknown = sorted(set(ratings) - set(RATING_FIELDS) - {"comments"})
        if unknown:
            errors.append(f"candidate {clip_id}: unknown rating field(s): {', '.join(unknown)}")
        if not isinstance(comments, str):
            errors.append(f"candidate {clip_id}: comments must be a string")
        elif len(comments) > COMMENT_LIMIT:
            errors.append(f"candidate {clip_id}: comments exceed {COMMENT_LIMIT} characters")
        else:
            clean["comments"] = comments
        validated[clip_id] = clean
    missing = [clip_id for clip_id in known if clip_id not in validated]
    rated = sum(
        1 for values in validated.values() if any(values.get(name) is not None for name in RATING_FIELDS)
    )
    return {"ok": not errors, "errors": errors, "validated": validated, "missing": missing, "rated": rated}


def _ranks(values: list[float]) -> list[float]:
    """Competition-free average ranks, so tied values share their mean rank."""
    order = sorted(range(len(values)), key=lambda index: values[index])
    ranks = [0.0] * len(values)
    position = 0
    while position < len(order):
        end = position
        while end + 1 < len(order) and values[order[end + 1]] == values[order[position]]:
            end += 1
        average = (position + end + 2) / 2.0  # 1-based positions position+1 .. end+1
        for slot in range(position, end + 1):
            ranks[order[slot]] = average
        position = end + 1
    return ranks


def _spearman(first: list[float], second: list[float]) -> float | None:
    if len(first) != len(second) or len(first) < 2:
        return None
    a, b = _ranks(first), _ranks(second)
    mean_a, mean_b = sum(a) / len(a), sum(b) / len(b)
    cov = sum((x - mean_a) * (y - mean_b) for x, y in zip(a, b))
    var_a = sum((x - mean_a) ** 2 for x in a)
    var_b = sum((y - mean_b) ** 2 for y in b)
    if var_a == 0 or var_b == 0:
        return None
    return round(cov / ((var_a * var_b) ** 0.5), 4)


def build_ratings_report(sheet: dict, validated: dict) -> dict:
    candidates = []
    for item in sheet.get("candidates") or []:
        clip_id = item["clip_id"]
        ratings = validated.get(clip_id) or {}
        rated = any(ratings.get(name) is not None for name in RATING_FIELDS)
        candidates.append(
            {
                "clip_id": clip_id,
                "start": item.get("start"),
                "end": item.get("end"),
                "total_score": item.get("total_score"),
                "interest_score": item.get("interest_score"),
                "ratings": ratings,
                "rated": rated,
                "missing": [name for name in RATING_FIELDS if ratings.get(name) is None],
            }
        )
    rated_items = [item for item in candidates if item["rated"]]
    sample = len(rated_items)
    agreement: dict = {
        "status": "INSUFFICIENT_SAMPLE",
        "sample": sample,
        "note": f"{sample} rated candidate(s) is below the {MIN_AGREEMENT_SAMPLE} needed for agreement analysis; no weight change is recommended.",
    }
    if sample >= MIN_AGREEMENT_SAMPLE:
        composite = []
        for item in rated_items:
            values = [item["ratings"].get(name) for name in ("interest", "context", "completeness")]
            redundancy = item["ratings"].get("redundancy")
            measured = [value for value in values if value is not None]
            if redundancy is not None:
                measured.append(6 - redundancy)
            composite.append(sum(measured) / len(measured))
        scores = [float(item["total_score"] or 0) for item in rated_items]
        agreement = {
            "status": "COMPUTED",
            "sample": sample,
            "spearman_total_vs_human": _spearman(scores, composite),
            "note": "Rank correlation only; small samples are unstable and this is not proof of quality.",
        }
    return {
        "campaign_id": sheet.get("campaign_id"),
        "generated_at": utc_now(),
        "rating_guide": RATING_GUIDE,
        "sample_size": sample,
        "candidate_count": len(candidates),
        "completion": f"{sample}/{len(candidates)} candidates rated",
        "agreement": agreement,
        "candidates": candidates,
        "weights_changed": False,
    }


def write_rating_submission(out_dir: str | Path, report: dict) -> tuple[Path, Path]:
    """Write a NEW submission artifact; never overwrites a previous one."""
    import uuid

    folder = Path(out_dir) / "evaluation" / "submissions"
    folder.mkdir(parents=True, exist_ok=True)
    stem = report["generated_at"].replace(":", "").replace("-", "") + "-" + uuid.uuid4().hex[:6]
    json_path = folder / f"{stem}.json"
    md_path = folder / f"{stem}.md"
    if json_path.exists() or md_path.exists():
        raise FileExistsError(f"refusing to overwrite {json_path}")
    json_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    lines = [
        f"# Human rating submission - {report['campaign_id']}",
        "",
        f"- Sample size: **{report['sample_size']}** of {report['candidate_count']} candidates ({report['completion']})",
        f"- Agreement: {report['agreement']['status']} - {report['agreement']['note']}",
        "- Selection weights were NOT changed.",
        "",
        "## Rating meanings",
        "",
    ]
    lines += [f"- `{name}`: {meaning}" for name, meaning in RATING_GUIDE.items()]
    lines += ["", "| Clip | Interval | Total | Interest | Ratings | Missing |", "| --- | --- | ---: | ---: | --- | --- |"]
    for item in report["candidates"]:
        ratings = ", ".join(
            f"{name}={item['ratings'].get(name)}" for name in RATING_FIELDS if item["ratings"].get(name) is not None
        ) or "(none)"
        lines.append(
            f"| {item['clip_id']} | {item['start']}-{item['end']} | {item['total_score']} | "
            f"{item['interest_score']} | {ratings} | {', '.join(item['missing']) or '-'} |"
        )
    md_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return json_path, md_path


SHEET_VERSION = 1


def validate_sheet(sheet: dict, *, campaign_id: str, known_clip_ids: set[str]) -> list[str]:
    """Validate a rating sheet before the review page renders rating controls."""
    errors: list[str] = []
    if not isinstance(sheet, dict):
        return ["rating sheet must be a JSON object"]
    version = sheet.get("version")
    if isinstance(version, bool) or not isinstance(version, int) or version != SHEET_VERSION:
        errors.append(f"schema version must be the integer {SHEET_VERSION}")
    if not isinstance(sheet.get("campaign_id"), str) or sheet.get("campaign_id") != campaign_id:
        errors.append(
            f"campaign id mismatch: sheet {sheet.get('campaign_id')!r} is not the active campaign {campaign_id!r}"
        )
    candidates = sheet.get("candidates")
    if not isinstance(candidates, list):
        errors.append("candidates must be a list")
        return errors
    if not candidates:
        errors.append("no candidates in the rating sheet")
        return errors
    seen: set[str] = set()
    for index, item in enumerate(candidates):
        if not isinstance(item, dict):
            errors.append(f"candidate {index}: must be an object")
            continue
        clip_id = item.get("clip_id")
        if not isinstance(clip_id, str) or not clip_id.strip():
            errors.append(f"candidate {index}: clip_id must be a non-empty string")
            continue
        if clip_id in seen:
            errors.append(f"candidate {index}: duplicate clip_id {clip_id!r}")
        seen.add(clip_id)
        if clip_id not in known_clip_ids:
            errors.append(f"candidate {index}: clip_id {clip_id!r} is not in the current campaign selection")
        for field_name in ("start", "end"):
            value = item.get(field_name)
            if value is not None and (isinstance(value, bool) or not isinstance(value, (int, float))):
                errors.append(f"candidate {clip_id}: {field_name} must be numeric")
    return errors
