"""Validates the public handle-check report."""

from __future__ import annotations

import json
import re
from pathlib import Path

DOC = Path(__file__).resolve().parent.parent / "docs" / "handle-check.md"


def _doc() -> str:
    assert DOC.is_file(), "docs/handle-check.md is missing"
    return DOC.read_text(encoding="utf-8")


def _payload() -> dict:
    match = re.search(r"```json\n(.*?)\n```", _doc(), re.DOTALL)
    assert match, "handle-check report has no machine-readable JSON block"
    return json.loads(match.group(1))


def test_all_four_platforms_are_reported():
    payload = _payload()
    assert payload["handle"] == "aligatr421"
    assert set(payload["platforms"]) == {"instagram", "tiktok", "youtube", "kick"}


def test_availability_claims_match_evidence():
    platforms = _payload()["platforms"]
    assert platforms["instagram"]["availability"] == "unverified"
    assert platforms["tiktok"]["availability"] == "appears_available"
    assert "10221" in platforms["tiktok"]["evidence"]
    for name in ("youtube", "kick"):
        assert platforms[name]["http_status"] == 404
        assert platforms[name]["availability"] == "appears_available"


def test_report_does_not_claim_account_creation_or_reservation():
    text = _doc().lower()
    assert "no account was created" in text
    assert "not a reservation" in text
    for name, item in _payload()["platforms"].items():
        if item["availability"] == "appears_available":
            evidence = item["evidence"].lower()
            assert item["http_status"] == 404 or "not found" in evidence or "10221" in evidence, name
