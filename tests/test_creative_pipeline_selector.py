"""Regression: the unrecordable CREATIVE-PIPELINE-WIRING task can never dispatch.

The original wiring dispatch never captured a pre-edit hash, so it cannot be
recorded honestly. Current behavior is covered by CREATIVE-PIPELINE-VERIFY
(done). These tests use the real selector and the real APPROVED_QUEUE.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from bridge import manager, worker

HELD_ID = "CREATIVE-PIPELINE-WIRING"
NEXT_ID = "PIPELINE-CONTRACT-AUDIT"
HELD_FORGEGUI = "FORGEGUI-HOOK-FOLLOWUP"


def _task(task_id: str) -> worker.Task:
    return worker.ALL_TASKS[task_id]


def _plan(journal: manager.Journal) -> list[dict]:
    return manager.plan_actions(
        worker.APPROVED_QUEUE,
        journal,
        None,
        max_attempts=2,
        artifact_verifier=lambda task: {"ok": False},
    )


def _journal_with_prerequisites_done(tmp_path: Path, held_status: str) -> manager.Journal:
    """Real queue, every task before FORGEGUI-HOOK-FOLLOWUP resolved except the held one."""
    journal = manager.Journal.load(tmp_path / "journal.json")
    next_priority = _task(NEXT_ID).priority
    for task in worker.APPROVED_QUEUE:
        if task.id == HELD_ID:
            entry = journal.task(task.id)
            entry["status"] = held_status
            entry["attempts"] = 1 if held_status in {"failed", "interrupted"} else 0
        elif task.priority < next_priority:
            journal.task(task.id)["status"] = "done"
    journal.save()
    return journal


def test_registry_marks_wiring_as_held():
    task = _task(HELD_ID)
    assert task.held_reason
    assert "CREATIVE-PIPELINE-VERIFY" in task.held_reason
    assert _task(HELD_FORGEGUI).held_reason
    assert _task(NEXT_ID).held_reason == ""


@pytest.mark.parametrize(
    "held_status", ["pending", "running", "interrupted", "failed", "needs_review"]
)
def test_selector_never_dispatches_wiring_and_moves_to_the_next_task(tmp_path, held_status):
    journal = _journal_with_prerequisites_done(tmp_path, held_status)

    decision = manager.choose_next(
        worker.APPROVED_QUEUE,
        journal,
        None,
        max_attempts=2,
        artifact_verifier=lambda task: {"ok": False},
    )
    assert decision is not None
    assert decision.task.id == NEXT_ID
    assert decision.action == "dispatch"

    plan = _plan(journal)
    items = {item["task_id"]: item for item in plan}
    assert items[HELD_ID]["action"] == "held"
    assert items[HELD_ID]["reason"] == _task(HELD_ID).held_reason
    dispatch_ids = [item["task_id"] for item in plan if item["action"] == "dispatch"]
    assert HELD_ID not in dispatch_ids
    assert dispatch_ids[0] == NEXT_ID


def test_selector_returns_none_when_only_the_held_task_remains(tmp_path):
    decision = manager.choose_next(
        [_task(HELD_ID)],
        manager.Journal.load(tmp_path / "journal.json"),
        None,
        max_attempts=2,
        artifact_verifier=lambda task: {"ok": False},
    )
    assert decision is None


def test_owner_gated_tasks_stay_gated_and_cannot_dispatch(tmp_path):
    journal = _journal_with_prerequisites_done(tmp_path, "pending")
    plan = _plan(journal)
    items = {item["task_id"]: item for item in plan}
    gated_ids = {task.id for task in worker.APPROVED_QUEUE if task.gated}
    assert gated_ids
    for task_id in gated_ids:
        assert items[task_id]["action"] == "approval_required"
        assert items[task_id]["reason"] == "owner approval gate"
    decision = manager.choose_next(
        worker.APPROVED_QUEUE,
        journal,
        None,
        max_attempts=2,
        artifact_verifier=lambda task: {"ok": False},
    )
    assert decision is not None and decision.task.id not in gated_ids


def test_hold_task_appends_history_and_preserves_the_interrupted_dispatch(tmp_path):
    journal = manager.Journal.load(tmp_path / "journal.json")
    entry = journal.task(HELD_ID)
    entry["status"] = "running"
    entry["current"] = {"run_id": "20261222T041857Z-f63230", "log": "attempt1.log"}
    entry["history"] = [{"run_id": "older", "action": "dispatch"}]
    journal.save()

    result = manager.hold_task(journal, HELD_ID, reason="interrupted by STOP")
    assert result == {"task_id": HELD_ID, "previous_status": "running", "status": "needs_review"}

    reloaded = manager.Journal.load(tmp_path / "journal.json")
    entry = reloaded.task(HELD_ID)
    assert entry["history"][0] == {"run_id": "older", "action": "dispatch"}
    assert entry["history"][-1]["action"] == "hold"
    assert entry["history"][-1]["interrupted_dispatch"]["run_id"] == "20261222T041857Z-f63230"
    assert "current" not in entry
    assert any(
        item.get("action") == "hold" and item.get("task_id") == HELD_ID
        for item in reloaded.data["decisions"]
    )
