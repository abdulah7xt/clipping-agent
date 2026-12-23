"""Drift protection for the pipeline contract audit.

Fails if the audit's wiring claims stop matching actual imports.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DOC = (ROOT / "docs" / "pipeline-contract-audit.md").read_text(encoding="utf-8")


def _entries() -> list[dict]:
    match = re.search(r"```json\n(.*?)\n```", DOC, re.DOTALL)
    assert match, "audit has no machine-readable contract block"
    return json.loads(match.group(1))["modules"]


def _dotted(module: str) -> str:
    parts = Path(module).with_suffix("").parts
    if parts[0] == "clipagent":
        return "." + ".".join(parts[1:])
    return ".".join(parts)


def _source_files() -> list[Path]:
    return sorted(
        list((ROOT / "clipagent").rglob("*.py")) + list((ROOT / "bridge").glob("*.py"))
    )


def _imports(source: str, dotted: str) -> bool:
    if dotted.startswith("."):
        tail = "." + dotted.rsplit(".", 1)[-1]
        return any(f"from {prefix} import" in source for prefix in (dotted, tail))
    short = dotted.split(".")[-1]
    return f"from {dotted} import" in source or f"from {short} import" in source


def test_declared_consumers_match_actual_imports():
    for entry in _entries():
        module, consumer = entry["module"], entry["consumer"]
        dotted = _dotted(module)
        if consumer:
            source = (ROOT / consumer).read_text(encoding="utf-8")
            assert _imports(source, dotted), f"{module} is not imported by its declared consumer {consumer}"
        else:
            for path in _source_files():
                if path.resolve() == (ROOT / module).resolve():
                    continue
                assert not _imports(path.read_text(encoding="utf-8"), dotted), (
                    f"{module} is declared {entry['status']} but imported by {path}"
                )


def test_status_values_are_known():
    for entry in _entries():
        assert entry["status"] in {"WIRED", "LIBRARY_ONLY", "NOT_WIRED", "TEST_ONLY"}


def test_gaps_and_unassessed_claims_are_explicit():
    for phrase in ("## Real integration gaps", "NOT_ASSESSED", "NOT_PERFORMED", "UNAVAILABLE"):
        assert phrase in DOC
