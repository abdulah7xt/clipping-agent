"""Verifies the accepted closure of CREATIVE-PIPELINE-WIRING."""

from __future__ import annotations

import json
from pathlib import Path

from bridge import manager, worker

ROOT = Path(__file__).resolve().parent.parent
JOURNAL = ROOT / "bridge" / "manager_state" / "journal.json"
ADDENDUM = ROOT / "docs" / "creative-pipeline-verification-addendum-20261222.md"


def _journal() -> manager.Journal:
    return manager.Journal.load(JOURNAL)


def test_creative_wiring_is_accepted_with_preserved_history():
    entry = _journal().task("CREATIVE-PIPELINE-WIRING")
    assert entry["status"] == "accepted"
    assert entry["attempts"] == 0
    actions = [item.get("action") for item in entry["history"]]
    assert "hold" in actions
    assert actions[-1] == "accept"
    assert entry["history"][-1]["previous_status"] == "needs_review"


def test_accepted_task_is_not_selectable():
    journal = _journal()
    task = next(item for item in worker.APPROVED_QUEUE if item.id == "CREATIVE-PIPELINE-WIRING")
    assert (
        manager.choose_next(
            [task], journal, None, max_attempts=2, artifact_verifier=lambda item: {"ok": False}
        )
        is None
    )
    plan = manager.plan_actions(
        [task], journal, None, max_attempts=2, artifact_verifier=lambda item: {"ok": False}
    )
    assert all(item["action"] != "dispatch" for item in plan)


def test_addendum_refreshes_hashes_without_rewriting_history():
    assert ADDENDUM.is_file()
    text = ADDENDUM.read_text(encoding="utf-8")
    assert "does not edit or replace the historical record" in text
    current = {
        "clipagent/pipeline.py": "6f6d20ad7df66e530fd691c9fc1a27f38f39f646e2111b12d8e56a5750490132",
        "clipagent/creative.py": "40b6ae8ed179da303c2b86771e9a9410e476c4eec4006f5d7a293573ecae2f76",
        "tests/test_creative_pipeline.py": "b46971b49691d6d3f951137c42e6be491f33db0f1e0c16a30a30ee9d2139235e",
        "out/creative-qa/forgegui-sample-qa.json": "b5de0572e19ce08d65df07db01930f1281f52d399032b5aee43bd9fd27930344",
    }
    for artifact, digest in current.items():
        assert digest in text, artifact


def test_original_verification_record_is_untouched():
    original = ROOT / "docs" / "creative-pipeline-verification.md"
    assert original.is_file()
    text = original.read_text(encoding="utf-8")
    assert "95c419eb44e3efa053ce4a940d4e996519ab1243bde00485cf73606ac22e7935" in text
