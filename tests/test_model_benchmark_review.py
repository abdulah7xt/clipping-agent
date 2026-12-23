"""Validates the interpretation of the bounded model benchmark."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DOC = ROOT / "docs" / "model-benchmark-review.md"
RESULTS = ROOT / "out" / "model-benchmark" / "results.json"


def _doc() -> str:
    assert DOC.is_file(), "docs/model-benchmark-review.md is missing"
    return DOC.read_text(encoding="utf-8")


def _payload() -> dict:
    match = re.search(r"```json\n(.*?)\n```", _doc(), re.DOTALL)
    assert match, "review has no machine-readable JSON block"
    return json.loads(match.group(1))


def test_source_results_hash_matches_current_artifact():
    digest = hashlib.sha256(RESULTS.read_bytes()).hexdigest()
    assert digest in _doc()
    assert _payload()["source_results_sha256"] == digest


def test_recorded_counts_match_the_benchmark_results():
    runs = json.loads(RESULTS.read_text(encoding="utf-8"))["runs"]
    payload = _payload()
    for label, entry in payload["models"].items():
        subset = [run for run in runs if run["model_label"] == label]
        assert entry["attempts"] == len(subset)
        assert entry["successes"] == sum(1 for run in subset if run["success"])
    assert payload["attempts_per_task"] == 1


def test_review_refuses_universal_or_privacy_overclaims():
    payload = _payload()
    assert payload["default_changed"] is False
    assert "universal ranking" in payload["unsupported_claims"]
    text = _doc().lower()
    assert "does not support" in text
    assert "n=1" in text or "one attempt each" in text
    assert "privacy" in text
    assert "no model default was changed" in text or "none was" in text


def test_review_is_honest_about_the_qa_permission_caveat():
    text = _doc().lower()
    assert "could not execute pytest" in text
    assert "static inspection" in text


def test_review_has_required_sections():
    text = _doc()
    for section in (
        "## What was measured",
        "## What the evidence supports",
        "## What it does NOT support",
        "## Fairness and reproducibility",
        "## Evidence quality",
        "## Recommendation",
    ):
        assert section in text
