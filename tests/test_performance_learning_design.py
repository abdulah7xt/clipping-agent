"""Validates the future performance-learning design document."""

from __future__ import annotations

import json
import re
from pathlib import Path

DOC = Path(__file__).resolve().parent.parent / "docs" / "performance-learning-design.md"


def _doc() -> str:
    assert DOC.is_file(), "docs/performance-learning-design.md is missing"
    return DOC.read_text(encoding="utf-8")


def _payload() -> dict:
    match = re.search(r"```json\n(.*?)\n```", _doc(), re.DOTALL)
    assert match, "design has no machine-readable JSON block"
    return json.loads(match.group(1))


def test_design_is_not_implemented_and_has_no_metrics():
    payload = _payload()
    assert payload["implemented"] is False
    assert payload["metrics_available"] == []
    assert payload["scraping"] is False
    assert payload["account_integration"] is False
    assert payload["requires_owner_approval"] is True


def test_design_separates_future_metrics_from_facts():
    text = _doc().lower()
    assert "unavailable" in text
    assert "current state (verified)" in text
    assert "correlation" in text and "causation" in text
    assert "holdout" in text


def test_design_requires_approval_and_respects_boundaries():
    text = _doc()
    assert "owner approval" in text.lower()
    assert "ai-gateway" in text
    assert "never scrape" in text.lower()
    assert "## Test plan" in text
    assert "## Limitations" in text
