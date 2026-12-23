"""Tests for the visible foreground supervisor (bridge/supervisor.py)."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from bridge import manager, supervisor, worker

ROOT = Path(__file__).resolve().parent.parent


def _options(tmp_path: Path, **kwargs) -> supervisor.SupervisorOptions:
    defaults = dict(
        state_dir=tmp_path / "sup",
        manager_state_dir=tmp_path / "mgr",
        executor_state_dir=tmp_path / "exec",
        backoff_s=0.0,
        max_hours=1.0,
    )
    defaults.update(kwargs)
    return supervisor.SupervisorOptions(**defaults)


def _remaining(sequence):
    items = list(sequence)

    def fn(options):
        return items.pop(0) if items else []

    return fn


def test_manager_command_is_noninteractive_and_never_auto_approves(tmp_path):
    command = supervisor.build_manager_command(_options(tmp_path, selftest=True))
    text = " ".join(command)
    assert "manager.py" in text
    assert " run " in f" {text} "
    assert "--execute" in command
    assert "--auto" not in command
    assert "--selftest" in command
    assert "--model" in command
    assert "opencode/subq-savant-1.4-free" in command


def test_manager_command_parses_with_the_real_parser(tmp_path):
    command = supervisor.build_manager_command(_options(tmp_path, selftest=True))
    index = command.index(str(ROOT / "bridge" / "manager.py"))
    parsed = manager.build_parser().parse_args(command[index + 1 :])
    assert parsed.execute is True
    assert parsed.selftest is True


def test_supervisor_runs_chunks_sequentially_until_complete(tmp_path):
    calls: list[list[str]] = []

    def runner(command):
        calls.append(list(command))
        return 0

    summary = supervisor.run_supervisor(
        _options(tmp_path, selftest=True),
        manager_runner=runner,
        remaining_fn=_remaining([["A", "B"], ["B"], []]),
        clock=lambda: 0.0,
        sleep=lambda _s: None,
        echo=lambda _line: None,
    )
    assert summary["outcome"] == "complete"
    assert summary["product_complete"] is False
    assert summary["chunks"] == 2
    assert len(calls) == 2


def test_supervisor_recovers_from_transient_failure(tmp_path):
    calls = {"n": 0}

    def runner(command):
        calls["n"] += 1
        return 1 if calls["n"] < 3 else 0

    summary = supervisor.run_supervisor(
        _options(tmp_path, max_restarts=5, selftest=True),
        manager_runner=runner,
        remaining_fn=_remaining([["A"], ["A"], ["A"], []]),
        clock=lambda: 0.0,
        sleep=lambda _s: None,
        echo=lambda _line: None,
    )
    assert summary["outcome"] == "complete"
    assert calls["n"] == 3


def test_supervisor_stops_after_bounded_restarts(tmp_path):
    summary = supervisor.run_supervisor(
        _options(tmp_path, max_restarts=1),
        manager_runner=lambda command: 1,
        remaining_fn=lambda options: ["A"],
        clock=lambda: 0.0,
        sleep=lambda _s: None,
        echo=lambda _line: None,
    )
    assert summary["outcome"] == "blocked"
    assert summary["chunks"] == 2


def test_supervisor_honours_stop_file_before_dispatch(tmp_path):
    options = _options(tmp_path)
    options.state_dir.mkdir(parents=True)
    (options.state_dir / "STOP").write_text("stop", encoding="utf-8")

    def forbidden(options):
        raise AssertionError("remaining_fn must not run after STOP")

    summary = supervisor.run_supervisor(
        options,
        manager_runner=lambda command: 0,
        remaining_fn=forbidden,
        clock=lambda: 0.0,
        sleep=lambda _s: None,
        echo=lambda _line: None,
    )
    assert summary["outcome"] == "stop"


def test_supervisor_honours_session_budget(tmp_path):
    ticks = iter([0.0, 0.0, 10.0, 10.0, 10.0])
    summary = supervisor.run_supervisor(
        _options(tmp_path, max_hours=0.001),
        manager_runner=lambda command: 0,
        remaining_fn=lambda options: ["A"],
        clock=lambda: next(ticks),
        sleep=lambda _s: None,
        echo=lambda _line: None,
    )
    assert summary["outcome"] == "budget"
    assert summary["chunks"] == 1


def test_supervisor_lock_prevents_duplicate_instances(tmp_path):
    options = _options(tmp_path)
    options.state_dir.mkdir(parents=True)
    held = worker.acquire_lock(options.state_dir, pid=os.getppid())
    try:
        with pytest.raises(worker.WorkerBusyError):
            supervisor.run_supervisor(
                options,
                manager_runner=lambda command: 0,
                remaining_fn=lambda options: [],
                clock=lambda: 0.0,
                sleep=lambda _s: None,
                echo=lambda _line: None,
            )
    finally:
        held.release()


def test_status_reads_lock_and_state(tmp_path):
    options = _options(tmp_path)
    options.state_dir.mkdir(parents=True)
    (options.state_dir / "state.json").write_text(json.dumps({"chunks": 3, "outcome": None}), encoding="utf-8")
    held = worker.acquire_lock(options.state_dir, pid=os.getppid())
    try:
        status = supervisor.supervisor_status(options)
        assert status["running"] is True
        assert status["state"]["chunks"] == 3
    finally:
        held.release()


def test_stop_command_writes_stop_file(tmp_path):
    options = _options(tmp_path)
    result = supervisor.request_stop(options)
    assert Path(result["stop_file"]).is_file()
    assert supervisor.supervisor_status(options)["stop_requested"] is True


def test_gated_tasks_are_never_dispatched(tmp_path):
    gated = worker.ALL_TASKS["HOSTED-DEPLOYMENT"]
    assert gated.gated is True
    plan = manager.plan_actions(
        [gated],
        manager.Journal.load(tmp_path / "journal.json"),
        None,
        max_attempts=2,
        artifact_verifier=lambda task: {"ok": False},
    )
    assert plan[0]["action"] == "approval_required"


def test_powershell_wrapper_has_one_entry_point_and_no_hidden_persistence():
    script = (ROOT / "bridge" / "supervisor.ps1").read_text(encoding="utf-8")
    assert "supervisor.py" in script
    for action in ("start", "status", "stop"):
        assert action in script
    lowered = script.lower()
    for forbidden in ("schtasks", "register-scheduledtask", "new-service", "start-job", "start-process"):
        assert forbidden not in lowered


def test_supervisor_source_has_no_hidden_persistence():
    source = (ROOT / "bridge" / "supervisor.py").read_text(encoding="utf-8").lower()
    for forbidden in ("register-scheduledtask", "new-service", "schtasks"):
        assert forbidden not in source


# ---------------------------------------------------------------------------
# terminal-state semantics: no false product completion
# ---------------------------------------------------------------------------


def _seed_journal(tmp_path: Path, statuses: dict[str, str]) -> None:
    manager_dir = tmp_path / "mgr"
    manager_dir.mkdir(parents=True, exist_ok=True)
    journal = manager.Journal.load(manager_dir / "journal.json")
    for task_id, status in statuses.items():
        journal.task(task_id)["status"] = status
    journal.save()


def _never_runner(command):
    raise AssertionError("manager must not run when nothing is dispatchable")


def _run_terminal(tmp_path, options=None):
    return supervisor.run_supervisor(
        options or _options(tmp_path),
        manager_runner=_never_runner,
        remaining_fn=lambda _options: [],
        clock=lambda: 0.0,
        sleep=lambda _s: None,
        echo=lambda _line: None,
    )


def test_blocked_required_task_is_never_complete(tmp_path):
    _seed_journal(tmp_path, {"FORGEGUI-HOOK-FOLLOWUP": "blocked"})
    summary = _run_terminal(tmp_path)
    assert summary["outcome"] == "blocked"
    assert "FORGEGUI-HOOK-FOLLOWUP" in summary["reason"]
    assert summary["product_complete"] is False


def test_needs_review_task_is_incomplete(tmp_path):
    _seed_journal(tmp_path, {"PLATFORM-EXPORT-PROFILES": "needs_review"})
    summary = _run_terminal(tmp_path)
    assert summary["outcome"] == "incomplete"
    assert "PLATFORM-EXPORT-PROFILES" in summary["reason"]
    assert summary["product_complete"] is False


def test_gated_only_queue_reports_approval_required(tmp_path):
    _seed_journal(tmp_path, {task.id: "done" for task in worker.APPROVED_QUEUE if not task.gated})
    summary = _run_terminal(tmp_path)
    assert summary["outcome"] == "approval_required"
    assert "REAL-PROVIDER-AUTH" in summary["reason"]
    assert summary["product_complete"] is False


def test_product_complete_requires_final_acceptance_and_no_gates(tmp_path):
    _seed_journal(tmp_path, {task.id: "done" for task in worker.APPROVED_QUEUE})
    summary = _run_terminal(tmp_path)
    assert summary["outcome"] == "complete"
    assert summary["product_complete"] is True


def test_accepted_gated_task_is_not_an_owner_gate(tmp_path):
    _seed_journal(tmp_path, {task.id: "done" for task in worker.APPROVED_QUEUE if not task.gated})
    journal = manager.Journal.load(tmp_path / "mgr" / "journal.json")
    for task in worker.APPROVED_QUEUE:
        if task.gated:
            journal.task(task.id)["status"] = "accepted"
    journal.task("FINAL-E2E-ACCEPTANCE")["status"] = "accepted"
    journal.save()
    summary = _run_terminal(tmp_path)
    assert summary["outcome"] == "complete"
    assert summary["product_complete"] is True


def test_selftest_completion_is_never_product_complete(tmp_path):
    summary = supervisor.run_supervisor(
        _options(tmp_path, selftest=True),
        manager_runner=lambda command: 0,
        remaining_fn=lambda _options: [],
        clock=lambda: 0.0,
        sleep=lambda _s: None,
        echo=lambda _line: None,
    )
    assert summary["outcome"] == "complete"
    assert summary["product_complete"] is False
