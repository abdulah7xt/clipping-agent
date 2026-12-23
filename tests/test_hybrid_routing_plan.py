"""Validates the hybrid-routing PLAN and that nothing was implemented."""

from __future__ import annotations

import json
import re
from pathlib import Path

from bridge import worker

ROOT = Path(__file__).resolve().parent.parent
DOC = ROOT / "docs" / "hybrid-routing-plan.md"


def _doc() -> str:
    assert DOC.is_file(), "docs/hybrid-routing-plan.md is missing"
    return DOC.read_text(encoding="utf-8")


def _payload() -> dict:
    match = re.search(r"```json\n(.*?)\n```", _doc(), re.DOTALL)
    assert match, "plan has no machine-readable JSON block"
    return json.loads(match.group(1))


def test_plan_is_not_implemented_and_default_unchanged():
    payload = _payload()
    assert payload["implemented"] is False
    assert payload["default_changed"] is False
    assert payload["default_model"] == "ollama/qwen2.5:0.5b"
    # The real resolver still prefers the local Ollama model.
    assert (
        worker.resolve_model(None, ["opencode/subq-savant-1.4-free", "ollama/qwen2.5:0.5b"])
        == "ollama/qwen2.5:0.5b"
    )


def test_plan_fails_closed_for_unknown_sensitivity():
    payload = _payload()
    assert payload["fail_closed_for_unknown"] is True
    assert payload["sensitive_remote_fallback"] is False
    text = _doc().lower()
    assert "treated as `confidential`" in text
    assert "never silently fall" in text


def test_plan_has_labels_rules_tests_and_rollback():
    text = _doc()
    for section in ("## Sensitivity labels", "## Routing rules", "## Failure modes", "## Test plan", "## Rollback", "## Approval gate"):
        assert section in text
    for label in ("public", "internal", "confidential", "restricted"):
        assert f"`{label}`" in text


def test_plan_is_plan_only_and_keeps_gates():
    text = _doc().lower()
    assert "plan only" in text
    assert "requires explicit owner approval" in text
    assert "no model default was changed" in text
    assert "ai-gateway" in text
    assert "implementation" in _payload()["requires_owner_approval"]
