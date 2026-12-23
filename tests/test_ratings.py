"""Tests for human rating import, validation and reporting."""

from __future__ import annotations

import json
from pathlib import Path

from clipagent.evaluation import (
    COMMENT_LIMIT,
    MIN_AGREEMENT_SAMPLE,
    build_ratings_report,
    validate_submission,
    write_rating_submission,
)


def _sheet(count: int = 2) -> dict:
    return {
        "version": 1,
        "campaign_id": "camp",
        "candidates": [
            {
                "clip_id": f"clip-{index:02d}",
                "start": (index - 1) * 5.0,
                "end": index * 5.0,
                "total_score": 10.0 * index,
                "interest_score": 0.5 + index / 100,
            }
            for index in range(1, count + 1)
        ],
    }


def _submission(candidates, **overrides) -> dict:
    payload = {"version": 1, "campaign_id": "camp", "candidates": candidates}
    payload.update(overrides)
    return payload


def _ratings(**overrides) -> dict:
    payload = {"interest": 4, "context": 3, "completeness": 5, "redundancy": 2, "comments": "good"}
    payload.update(overrides)
    return payload


def test_valid_fully_rated_sheet():
    result = validate_submission(
        _sheet(),
        _submission([{"clip_id": "clip-01", "ratings": _ratings()}, {"clip_id": "clip-02", "ratings": _ratings()}]),
    )
    assert result["ok"] is True
    assert result["rated"] == 2
    assert result["missing"] == []


def test_valid_partially_rated_sheet_keeps_blanks_as_none():
    result = validate_submission(
        _sheet(),
        _submission([{"clip_id": "clip-01", "ratings": {"interest": 4, "comments": ""}}]),
    )
    assert result["ok"] is True
    assert result["rated"] == 1
    assert result["missing"] == ["clip-02"]
    assert result["validated"]["clip-01"]["context"] is None  # never interpreted as zero


def test_wrong_schema_version_and_campaign_id():
    result = validate_submission(_sheet(), _submission([], version=2, campaign_id="other"))
    assert result["ok"] is False
    joined = " ".join(result["errors"])
    assert "version" in joined and "campaign" in joined


def test_unknown_duplicate_and_inconsistent_ids():
    result = validate_submission(
        _sheet(),
        _submission(
            [
                {"clip_id": "clip-99", "ratings": _ratings()},
                {"clip_id": "clip-01", "ratings": _ratings()},
                {"clip_id": "clip-01", "ratings": _ratings()},
            ]
        ),
    )
    assert result["ok"] is False
    assert any("unknown clip_id" in error for error in result["errors"])
    assert any("duplicate" in error for error in result["errors"])


def test_boolean_non_integer_and_out_of_range_ratings_are_rejected():
    result = validate_submission(
        _sheet(),
        _submission(
            [
                {"clip_id": "clip-01", "ratings": _ratings(interest=True)},
                {"clip_id": "clip-02", "ratings": _ratings(context="3")},
            ]
        ),
    )
    assert result["ok"] is False
    assert any("interest" in error for error in result["errors"])
    assert any("context" in error for error in result["errors"])

    out_of_range = validate_submission(
        _sheet(), _submission([{"clip_id": "clip-01", "ratings": _ratings(completeness=6)}])
    )
    assert out_of_range["ok"] is False
    assert any("outside 1-5" in error for error in out_of_range["errors"])


def test_invalid_comments_are_rejected():
    non_string = validate_submission(
        _sheet(), _submission([{"clip_id": "clip-01", "ratings": _ratings(comments=5)}])
    )
    too_long = validate_submission(
        _sheet(),
        _submission([{"clip_id": "clip-01", "ratings": _ratings(comments="x" * (COMMENT_LIMIT + 1))}]),
    )
    assert non_string["ok"] is False
    assert too_long["ok"] is False


def test_small_sample_never_claims_agreement():
    result = validate_submission(
        _sheet(), _submission([{"clip_id": "clip-01", "ratings": _ratings()}])
    )
    report = build_ratings_report(_sheet(), result["validated"])
    assert report["sample_size"] == 1 < MIN_AGREEMENT_SAMPLE
    assert report["agreement"]["status"] == "INSUFFICIENT_SAMPLE"
    assert "no weight change is recommended" in report["agreement"]["note"]
    assert report["weights_changed"] is False


def test_agreement_is_computed_only_with_enough_ratings():
    sheet = _sheet(6)
    validated = {
        item["clip_id"]: {**_ratings(interest=index), "comments": ""}
        for index, item in enumerate(sheet["candidates"], start=1)
    }
    report = build_ratings_report(sheet, validated)
    assert report["sample_size"] == 6
    assert report["agreement"]["status"] == "COMPUTED"
    assert report["agreement"]["spearman_total_vs_human"] is not None


def test_submissions_are_unique_and_prior_ones_preserved(tmp_path: Path):
    report = {"campaign_id": "camp", "generated_at": "2026-12-23T00:00:00Z", "sample_size": 2,
              "candidate_count": 2, "completion": "2/2", "agreement": {"status": "INSUFFICIENT_SAMPLE", "note": "x"},
              "rating_guide": {}, "candidates": [], "weights_changed": False}
    first_json, first_md = write_rating_submission(tmp_path, report)
    first_bytes = first_json.read_bytes()
    second_json, _second_md = write_rating_submission(tmp_path, report)
    assert first_json != second_json
    assert first_json.read_bytes() == first_bytes
    assert json.loads(first_json.read_text(encoding="utf-8"))["campaign_id"] == "camp"


def test_recording_ratings_does_not_touch_state_or_selection(tmp_path: Path):
    state = tmp_path / "state.json"
    selection = tmp_path / "selection.json"
    state.write_text('{"clips": {}}', encoding="utf-8")
    selection.write_text('{"selections": []}', encoding="utf-8")
    before = (state.read_bytes(), selection.read_bytes())
    result = validate_submission(_sheet(), _submission([{"clip_id": "clip-01", "ratings": _ratings()}]))
    write_rating_submission(tmp_path, build_ratings_report(_sheet(), result["validated"]))
    assert (state.read_bytes(), selection.read_bytes()) == before


def test_record_ratings_is_registered_in_the_cli():
    from clipagent.cli import build_parser

    parsed = build_parser().parse_args(["record-ratings", "campaigns/example.yaml", "--file", "sheet.json"])
    assert parsed.command == "record-ratings"
    assert parsed.file == "sheet.json"


def test_average_ranks_for_tied_values():
    from clipagent.evaluation import _ranks

    assert _ranks([10.0, 20.0, 20.0, 30.0]) == [1.0, 2.5, 2.5, 4.0]
    assert _ranks([5.0, 5.0, 5.0]) == [2.0, 2.0, 2.0]


def test_spearman_with_ties_and_constant_lists():
    from clipagent.evaluation import _spearman

    assert _spearman([1, 2, 2, 3], [1, 2, 2, 3]) == 1.0
    assert _spearman([1, 1, 1], [2, 3, 4]) is None
    assert _spearman([1], [1]) is None


def test_unknown_rating_fields_are_rejected_explicitly():
    result = validate_submission(
        _sheet(), _submission([{"clip_id": "clip-01", "ratings": _ratings(vibes=5)}])
    )
    assert result["ok"] is False
    assert any("unknown rating field" in error for error in result["errors"])


def test_boolean_schema_version_is_rejected():
    result = validate_submission(_sheet(), _submission([], version=True))
    assert result["ok"] is False
    assert any("version" in error for error in result["errors"])


def test_malformed_candidate_collection_fails_clearly():
    result = validate_submission(_sheet(), _submission("not-a-list"))
    assert result["ok"] is False
    assert any("candidates must be a list" in error for error in result["errors"])


def test_validate_sheet_requires_matching_campaign_and_known_ids():
    from clipagent.evaluation import validate_sheet

    good = _sheet()
    assert validate_sheet(good, campaign_id="camp", known_clip_ids={"clip-01", "clip-02"}) == []
    assert validate_sheet(good, campaign_id="other", known_clip_ids={"clip-01", "clip-02"})
    assert validate_sheet(good, campaign_id="camp", known_clip_ids={"clip-01"})
    assert validate_sheet({**good, "version": True}, campaign_id="camp", known_clip_ids={"clip-01", "clip-02"})
    assert validate_sheet({**good, "candidates": []}, campaign_id="camp", known_clip_ids={"clip-01"})
