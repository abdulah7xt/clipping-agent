"""Validates the STT options decision document."""

from __future__ import annotations

import json
import re
from pathlib import Path

DOC = Path(__file__).resolve().parent.parent / "docs" / "stt-options-decision.md"


def _doc() -> str:
    assert DOC.is_file(), "docs/stt-options-decision.md is missing"
    return DOC.read_text(encoding="utf-8")


def _payload() -> dict:
    match = re.search(r"```json\n(.*?)\n```", _doc(), re.DOTALL)
    assert match, "decision document has no machine-readable JSON block"
    return json.loads(match.group(1))


def test_decision_covers_all_options_with_licenses():
    payload = _payload()
    names = {option["name"] for option in payload["options"]}
    assert names == {"faster-whisper", "openai-whisper", "whisper.cpp", "Vosk", "Windows built-in speech"}
    assert all(option["license"] for option in payload["options"])
    assert all(option["offline_after_model"] is True for option in payload["options"])


def test_nothing_is_installed_or_downloaded():
    payload = _payload()
    assert payload["stt_active"] is False
    assert payload["installed"] == []
    assert payload["downloaded"] == []
    text = _doc().lower()
    assert "no stt engine or model is installed or active" in text
    assert "approval" in text


def test_document_does_not_claim_stt_is_active_or_install_anything():
    text = _doc().lower()
    assert "pip install" not in text
    assert '"stt_active": false' in _doc()
    assert "no stt engine or model is installed" in text
    assert "approval" in text
