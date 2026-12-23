"""Validates the read-only Git readiness audit."""

from __future__ import annotations

import json
import re
from pathlib import Path

DOC = Path(__file__).resolve().parent.parent / "docs" / "git-readiness-audit.md"
SECRET_PATTERNS = (
    re.compile(r"gh[pousr]_[A-Za-z0-9]{20,}"),
    re.compile(r"sk-[A-Za-z0-9]{20,}"),
    re.compile(r"AKIA[0-9A-Z]{16}"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
)


def _doc() -> str:
    assert DOC.is_file(), "docs/git-readiness-audit.md is missing"
    return DOC.read_text(encoding="utf-8")


def _payload() -> dict:
    match = re.search(r"```json\n(.*?)\n```", _doc(), re.DOTALL)
    assert match, "audit has no machine-readable JSON block"
    return json.loads(match.group(1))


def test_audit_is_read_only_and_has_no_secret_findings():
    payload = _payload()
    assert payload["staged"] is False
    assert payload["secret_findings"] == []
    assert payload["env_files_present"] == []


def test_generated_paths_and_approval_gates_are_classified():
    payload = _payload()
    generated = " ".join(payload["generated_ignored"])
    for expected in (".env", "out/", "tools/", "footage", "music", "manager_state"):
        assert expected in generated
    assert ".github/workflows/manager-coordinator.yml" in payload["approval_gated"]
    assert "ersHPclipping-agent" in payload["recommend_delete_not_stage"]


def test_doc_has_required_sections_and_no_secret_values():
    text = _doc()
    for section in ("## Summary", "## Source versus generated boundary", "## Recommended safe staging plan", "## Method and limits"):
        assert section in text
    for pattern in SECRET_PATTERNS:
        assert not pattern.search(text), "the audit leaked a secret value"


def test_plan_preserves_boundaries():
    text = _doc().lower()
    assert "commit/push itself requires" in text
    assert "do not stage" in text
    assert "delete, do not stage" in text
