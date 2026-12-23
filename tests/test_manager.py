"""Tests for the foreground autopilot manager (bridge/manager.py)."""

from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from bridge import coordinator, manager, worker

PROJECT_ROOT = Path(__file__).resolve().parent.parent


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def _task(task_id: str, priority: int = 10, **kwargs) -> worker.Task:
    kwargs.setdefault("test_only", True)
    return worker.Task(
        id=task_id,
        title=f"task {task_id}",
        priority=priority,
        prompt=f"do {task_id}",
        **kwargs,
    )


def _journal(tmp_path: Path) -> manager.Journal:
    return manager.Journal.load(tmp_path / "journal.json")


def _ledger(tmp_path: Path) -> worker.Ledger:
    return worker.Ledger.load(tmp_path / "ledger.json")


def _options(tmp_path: Path, **kwargs) -> manager.ManagerOptions:
    defaults = dict(
        execute=True,
        plan_path=PROJECT_ROOT / "AUTOMATION_PLAN.md",
        state_dir=tmp_path / "manager",
        executor_state_dir=tmp_path / "executor",
        report=False,
    )
    defaults.update(kwargs)
    return manager.ManagerOptions(**defaults)


class FakeDispatcher:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls: list[list[str]] = []

    def __call__(self, command, timeout_s, log_path):
        self.calls.append(list(command))
        item = self.responses.pop(0) if self.responses else {"output": ""}
        if isinstance(item, Exception):
            raise item
        return worker.RunResult(
            exit_code=int(item.get("exit", 0)),
            output=item.get("output", ""),
            timed_out=bool(item.get("timeout", False)),
            duration_s=0.1,
        )


def _run_loop(tmp_path, queue, *, dispatcher=None, verifier=None, artifact_verifier=None, options=None, clock=None, issue_gate=None):
    journal = _journal(tmp_path)
    return manager.run_manager_loop(
        queue=queue,
        journal=journal,
        ledger=_ledger(tmp_path),
        options=options or _options(tmp_path),
        run_id="run-1",
        command_builder=lambda task: ["fake-opencode", task.id],
        dispatcher=dispatcher or FakeDispatcher([]),
        verifier=verifier or (lambda task: {"ok": True}),
        artifact_verifier=artifact_verifier or (lambda task: {"ok": False}),
        issue_gate=issue_gate,
        clock=clock or (lambda: 0.0),
        echo=lambda _line: None,
    )


# ---------------------------------------------------------------------------
# decision policy
# ---------------------------------------------------------------------------


def test_choose_next_skips_done_and_blocked(tmp_path):
    journal = _journal(tmp_path)
    journal.task("A")["status"] = "done"
    journal.task("B")["status"] = "blocked"
    decision = manager.choose_next(
        [_task("A", 10), _task("B", 20), _task("C", 30)],
        journal,
        None,
        max_attempts=2,
        artifact_verifier=lambda task: {"ok": False},
    )
    assert decision is not None
    assert decision.task.id == "C"
    assert decision.action == "dispatch"


def test_choose_next_adopts_ledger_done(tmp_path):
    journal = _journal(tmp_path)
    ledger = _ledger(tmp_path)
    ledger.task("A")["status"] = "done"
    decision = manager.choose_next(
        [_task("A")], journal, ledger, max_attempts=2, artifact_verifier=lambda task: {"ok": False}
    )
    assert decision is not None
    assert decision.action == "adopt"
    assert decision.task.id == "A"


def test_choose_next_adopts_only_independently_verified_artifact(tmp_path):
    journal = _journal(tmp_path)
    task = _task("A", verify_paths=("out/x.mp4",))
    bad = manager.choose_next(
        [task], journal, None, max_attempts=2, artifact_verifier=lambda t: {"ok": False}
    )
    assert bad is not None and bad.action == "dispatch"

    good = manager.choose_next(
        [task],
        journal,
        None,
        max_attempts=2,
        artifact_verifier=lambda t: {"ok": True, "paths": {"out/x.mp4": {"exists": True}}},
    )
    assert good is not None and good.action == "adopt"
    assert good.evidence["paths"]["out/x.mp4"]["exists"] is True


def test_choose_next_rejects_adoption_when_task_verifier_fails(tmp_path):
    journal = _journal(tmp_path)
    task = _task("A", verify_paths=("out/x.mp4",))
    decision = manager.choose_next(
        [task],
        journal,
        None,
        max_attempts=2,
        artifact_verifier=lambda t: {"ok": True},
        verifier=lambda t: {"ok": False},
    )
    assert decision is not None and decision.action == "dispatch"


def test_choose_next_skips_accepted_task(tmp_path):
    journal = _journal(tmp_path)
    journal.task("A")["status"] = "accepted"
    decision = manager.choose_next(
        [_task("A", 10), _task("B", 20)],
        journal,
        None,
        max_attempts=2,
        artifact_verifier=lambda task: {"ok": False},
    )
    assert decision is not None and decision.task.id == "B"


def test_plan_actions_skips_accepted_task(tmp_path):
    journal = _journal(tmp_path)
    journal.task("A")["status"] = "accepted"
    plan = manager.plan_actions(
        [_task("A", 10), _task("B", 20)],
        journal,
        None,
        max_attempts=2,
        artifact_verifier=lambda task: {"ok": False},
    )
    assert [item["task_id"] for item in plan] == ["B"]


def test_envelope_ack_maps_accepted_to_done(tmp_path):
    journal = _journal(tmp_path)
    journal.task("B")["status"] = "accepted"
    acks = coordinator.parse_acks([{"id": "x", "body": manager.envelope_ack(_gate(), journal)}])
    assert acks[0].status == "done"


def test_validate_task_transition_accepts_legal_and_rejects_illegal():
    manager.validate_task_transition("pending", "running")
    manager.validate_task_transition("blocked", "pending")
    manager.validate_task_transition("needs_review", "accepted")
    for current, target in (
        ("accepted", "running"),
        ("done", "pending"),
        ("adopted", "failed"),
        ("pending", "published"),
    ):
        with pytest.raises(manager.ManagerError):
            manager.validate_task_transition(current, target)


def test_record_attempt_rejects_transition_from_terminal_state(tmp_path):
    journal = _journal(tmp_path)
    journal.task("A")["status"] = "accepted"
    journal.save()
    with pytest.raises(manager.ManagerError):
        journal.record_attempt("A", {"run_id": "x"}, status="running")
    assert journal.status("A") == "accepted"
    assert journal.task("A")["attempts"] == 0


def test_mark_running_rejects_accepted_task(tmp_path):
    journal = _journal(tmp_path)
    journal.task("A")["status"] = "accepted"
    journal.save()
    with pytest.raises(manager.ManagerError):
        journal.mark_running("A", run_id="x", command=["x"], log=tmp_path / "log")
    assert journal.status("A") == "accepted"


def test_requeue_uses_state_machine_and_preserves_attempts(tmp_path):
    journal = _journal(tmp_path)
    entry = journal.task("A")
    entry["status"] = "blocked"
    entry["attempts"] = 2
    journal.save()
    manager.requeue_task(journal, "A")
    reloaded = manager.Journal.load(tmp_path / "journal.json")
    assert reloaded.status("A") == "pending"
    assert reloaded.task("A")["attempts_before_requeue"] == 2
    with pytest.raises(manager.ManagerError):
        manager.requeue_task(reloaded, "A")


def test_timeout_is_classified_and_independent_task_continues(tmp_path):
    calls: list[str] = []

    def dispatcher(command, timeout, log):
        calls.append(command[1])
        if command[1] == "A":
            return worker.RunResult(exit_code=-1, output="timed out", timed_out=True, duration_s=1.0)
        return worker.RunResult(exit_code=0, output="MARK-B", duration_s=1.0)

    queue = [_task("A", 10, expect_output="MARK-A"), _task("B", 20, expect_output="MARK-B")]
    _run_loop(
        tmp_path,
        queue,
        dispatcher=dispatcher,
        options=_options(tmp_path, max_attempts=1, consecutive_failure_limit=5),
    )
    journal = _journal(tmp_path)
    assert calls == ["A", "B"]
    assert journal.status("A") == "blocked"
    assert journal.task("A")["history"][-1]["failure_kind"] == "timeout"
    assert journal.status("B") == "done"


def test_integrity_incident_stops_the_run(tmp_path):
    calls: list[str] = []

    def dispatcher(command, timeout, log):
        calls.append(command[1])
        if command[1] == "A":
            raise manager.IntegrityIncident("secret exposure detected")
        return worker.RunResult(exit_code=0, output="MARK-B")

    summary = _run_loop(
        tmp_path,
        [_task("A", 10, expect_output="MARK-A"), _task("B", 20, expect_output="MARK-B")],
        dispatcher=dispatcher,
        options=_options(tmp_path, consecutive_failure_limit=5),
    )
    assert calls == ["A"]
    assert "integrity incident" in summary["stop_reason"]
    history = _journal(tmp_path).task("A")["history"][-1]
    assert history["failure_kind"] == "integrity_incident"


def test_worker_exception_is_classified(tmp_path):
    def dispatcher(command, timeout, log):
        if command[1] == "A":
            raise RuntimeError("boom")
        return worker.RunResult(exit_code=0, output="MARK-B")

    _run_loop(
        tmp_path,
        [_task("A", 10, expect_output="MARK-A"), _task("B", 20, expect_output="MARK-B")],
        dispatcher=dispatcher,
        options=_options(tmp_path, max_attempts=1, consecutive_failure_limit=5),
    )
    journal = _journal(tmp_path)
    assert journal.task("A")["history"][-1]["failure_kind"] == "worker_error"
    assert journal.status("B") == "done"


def test_verifier_failure_is_classified(tmp_path):
    def verifier(task):
        return {"ok": task.id != "A"}

    dispatcher = FakeDispatcher([{"output": "MARK-A"}, {"output": "MARK-B"}])
    _run_loop(
        tmp_path,
        [_task("A", 10, expect_output="MARK-A"), _task("B", 20, expect_output="MARK-B")],
        dispatcher=dispatcher,
        verifier=verifier,
        options=_options(tmp_path, max_attempts=1, consecutive_failure_limit=5),
    )
    journal = _journal(tmp_path)
    assert journal.task("A")["history"][-1]["failure_kind"] == "verifier_failed"
    assert journal.status("B") == "done"


def test_marker_alone_is_insufficient_for_production_task(tmp_path):
    dispatcher = FakeDispatcher([{"output": "MARK-A"}])
    _run_loop(tmp_path, [_task("A", test_only=False, expect_output="MARK-A")], dispatcher=dispatcher)
    assert _journal(tmp_path).status("A") == "needs_review"


def test_marker_alone_is_enough_for_explicit_test_only_task(tmp_path):
    dispatcher = FakeDispatcher([{"output": "MARK-A"}])
    _run_loop(tmp_path, [_task("A", test_only=True, expect_output="MARK-A")], dispatcher=dispatcher)
    assert _journal(tmp_path).status("A") == "done"


def test_false_success_report_with_missing_marker_fails(tmp_path):
    dispatcher = FakeDispatcher([{"output": "Everything succeeded, all done!"}])
    task = _task("A", expect_output="REAL-MARKER", verify_command=(sys.executable, "-c", "print('ok')"))
    _run_loop(tmp_path, [task], dispatcher=dispatcher, options=_options(tmp_path, max_attempts=1))
    entry = _journal(tmp_path).task("A")
    assert entry["status"] == "blocked"
    assert entry["history"][-1]["failure_kind"] == "marker_missing"


def test_failing_verifier_command_blocks_even_with_exit_zero(tmp_path):
    dispatcher = FakeDispatcher([{"output": "MARK-A"}])
    task = _task("A", expect_output="MARK-A", verify_command=(sys.executable, "-c", "raise SystemExit(1)"))
    _run_loop(
        tmp_path,
        [task],
        dispatcher=dispatcher,
        verifier=worker.run_verification,
        options=_options(tmp_path, max_attempts=1),
    )
    entry = _journal(tmp_path).task("A")
    assert entry["status"] == "blocked"
    assert entry["history"][-1]["failure_kind"] == "verifier_failed"


def test_choose_next_returns_none_when_queue_complete(tmp_path):
    journal = _journal(tmp_path)
    for task_id in ("A", "B"):
        journal.task(task_id)["status"] = "adopted"
    assert (
        manager.choose_next(
            [_task("A"), _task("B")],
            journal,
            None,
            max_attempts=2,
            artifact_verifier=lambda task: {"ok": False},
        )
        is None
    )


# ---------------------------------------------------------------------------
# loop: happy path, retries, recovery, bounds
# ---------------------------------------------------------------------------


def test_loop_dispatches_verifies_and_selects_next(tmp_path):
    queue = [
        _task("A", 10, expect_output="MARK-A"),
        _task("B", 20, expect_output="MARK-B"),
    ]
    dispatcher = FakeDispatcher([{"output": "MARK-A"}, {"output": "MARK-B"}])
    summary = _run_loop(tmp_path, queue, dispatcher=dispatcher)

    assert dispatcher.calls == [["fake-opencode", "A"], ["fake-opencode", "B"]]
    assert summary["stop_reason"] == "approved queue complete"
    journal = _journal(tmp_path)
    assert journal.status("A") == "done"
    assert journal.status("B") == "done"
    assert len(journal.data["decisions"]) == 2
    assert [item["task_id"] for item in summary["results"]] == ["A", "B"]


def test_loop_marks_missing_marker_failure(tmp_path):
    dispatcher = FakeDispatcher([{"output": "wrong"}, {"output": "MARK-A"}])
    summary = _run_loop(
        tmp_path,
        [_task("A", expect_output="MARK-A")],
        dispatcher=dispatcher,
        options=_options(tmp_path, max_attempts=2, consecutive_failure_limit=5),
    )
    assert len(dispatcher.calls) == 2
    assert summary["results"][0]["expected_output_found"] is False
    assert _journal(tmp_path).status("A") == "done"


def test_loop_blocks_after_attempt_cap_and_continues(tmp_path):
    queue = [_task("A", 10, expect_output="MARK-A"), _task("B", 20, expect_output="MARK-B")]
    dispatcher = FakeDispatcher([{"exit": 1}, {"exit": 1}, {"output": "MARK-B"}])
    _run_loop(
        tmp_path,
        queue,
        dispatcher=dispatcher,
        options=_options(tmp_path, max_attempts=2, consecutive_failure_limit=5),
    )
    journal = _journal(tmp_path)
    assert journal.status("A") == "blocked"
    assert journal.task("A")["attempts"] == 2
    assert journal.status("B") == "done"


def test_loop_stops_on_consecutive_failure_limit(tmp_path):
    queue = [_task("A"), _task("B")]
    dispatcher = FakeDispatcher([{"exit": 1}, {"output": ""}])
    summary = _run_loop(
        tmp_path,
        queue,
        dispatcher=dispatcher,
        options=_options(tmp_path, consecutive_failure_limit=1),
    )
    assert summary["stop_reason"] == "consecutive failure limit reached"
    assert dispatcher.calls == [["fake-opencode", "A"]]


def test_loop_recovers_interrupted_task_without_marking_done(tmp_path):
    journal = _journal(tmp_path)
    entry = journal.task("A")
    entry["status"] = "running"
    entry["current"] = {"run_id": "dead-run", "started_at": "2026-01-01T00:00:00Z", "log": "old.log"}
    journal.save()

    dispatcher = FakeDispatcher([{"output": "MARK-A"}])
    summary = _run_loop(
        tmp_path,
        [_task("A", expect_output="MARK-A")],
        dispatcher=dispatcher,
    )
    journal = _journal(tmp_path)
    assert journal.status("A") == "done"
    assert summary["results"][0]["status"] == "done"
    assert any(item.get("action") == "interrupted" for item in journal.task("A")["history"])
    assert len(dispatcher.calls) == 1


def test_loop_honours_stop_file(tmp_path):
    options = _options(tmp_path)
    options.state_dir.mkdir(parents=True)
    (options.state_dir / "STOP").write_text("stop", encoding="utf-8")
    dispatcher = FakeDispatcher([])
    summary = _run_loop(tmp_path, [_task("A")], dispatcher=dispatcher, options=options)
    assert summary["stop_reason"] == "STOP file present"
    assert dispatcher.calls == []


def test_loop_honours_iteration_cap(tmp_path):
    dispatcher = FakeDispatcher([{"output": "MARK-A"}, {"output": "MARK-B"}])
    queue = [_task("A", 10, expect_output="MARK-A"), _task("B", 20, expect_output="MARK-B")]
    summary = _run_loop(
        tmp_path, queue, dispatcher=dispatcher, options=_options(tmp_path, max_iterations=1)
    )
    assert summary["stop_reason"] == "iteration cap reached"
    assert dispatcher.calls == [["fake-opencode", "A"]]


def test_loop_honours_time_budget(tmp_path):
    ticks = iter([0.0, 0.0, 100.0, 100.0, 100.0, 100.0])
    dispatcher = FakeDispatcher([{"output": "MARK-A"}, {"output": "MARK-B"}])
    queue = [_task("A", 10, expect_output="MARK-A"), _task("B", 20, expect_output="MARK-B")]
    summary = _run_loop(
        tmp_path,
        queue,
        dispatcher=dispatcher,
        options=_options(tmp_path, time_budget_s=10),
        clock=lambda: next(ticks),
    )
    assert summary["stop_reason"] == "time budget exhausted"
    assert len(dispatcher.calls) == 1


def test_dry_run_dispatches_nothing_and_creates_no_task_checkpoints(tmp_path):
    dispatcher = FakeDispatcher([])
    summary = _run_loop(
        tmp_path,
        [_task("A")],
        dispatcher=dispatcher,
        options=_options(tmp_path, execute=False),
    )
    assert summary["mode"] == "dry_run"
    assert dispatcher.calls == []
    assert _journal(tmp_path).data["tasks"] == {}


def test_dry_run_is_strictly_read_only(tmp_path):
    journal = _journal(tmp_path)
    entry = journal.task("A")
    entry["status"] = "running"
    entry["current"] = {"run_id": "dead-run"}
    journal.save()
    before = (tmp_path / "journal.json").read_bytes()
    summary = _run_loop(tmp_path, [_task("A")], options=_options(tmp_path, execute=False))
    assert summary["mode"] == "dry_run"
    assert (tmp_path / "journal.json").read_bytes() == before
    reloaded = manager.Journal.load(tmp_path / "journal.json")
    assert reloaded.status("A") == "running"  # no recovery in dry run
    assert reloaded.data["runs"] == []


def test_dry_run_with_multiple_states_selects_only_intended(tmp_path):
    journal = _journal(tmp_path)
    for task_id, status in {"A": "done", "B": "blocked", "C": "pending", "D": "pending"}.items():
        journal.task(task_id)["status"] = status
    journal.save()
    before = (tmp_path / "journal.json").read_bytes()
    queue = [_task("A", 10), _task("B", 20), _task("C", 30), _task("D", 5)]
    _run_loop(tmp_path, queue, options=_options(tmp_path, execute=False))
    assert (tmp_path / "journal.json").read_bytes() == before
    reloaded = manager.Journal.load(tmp_path / "journal.json")
    assert reloaded.status("B") == "blocked"
    assert reloaded.status("C") == "pending"
    decision = manager.choose_next(
        queue, reloaded, None, max_attempts=2, artifact_verifier=lambda task: {"ok": False}
    )
    assert decision is not None and decision.task.id == "D"


def test_loop_marks_needs_review_without_independent_check(tmp_path):
    dispatcher = FakeDispatcher([{"output": "finished"}])
    summary = _run_loop(tmp_path, [_task("A")], dispatcher=dispatcher)
    assert summary["results"][0]["status"] == "needs_review"
    assert _journal(tmp_path).status("A") == "needs_review"


def test_loop_does_not_mark_done_when_artifact_checks_fail(tmp_path):
    task = _task("A", verify_paths=("out/x.mp4",), expect_output="MARK-A")
    dispatcher = FakeDispatcher([{"output": "MARK-A"}, {"output": "MARK-A"}])
    _run_loop(
        tmp_path,
        [task],
        dispatcher=dispatcher,
        artifact_verifier=lambda t: {"ok": False, "paths": {}},
        options=_options(tmp_path, max_attempts=2, consecutive_failure_limit=5),
    )
    assert _journal(tmp_path).status("A") == "blocked"


def test_loop_requires_marker_and_artifact_evidence_for_done(tmp_path):
    task = _task("A", verify_paths=("out/x.mp4",), expect_output="MARK-A")
    dispatcher = FakeDispatcher([{"output": "MARK-A"}])
    checks = {"calls": 0}

    def artifact(task):
        checks["calls"] += 1
        return {"ok": checks["calls"] > 1}  # not adoptable before the run, verified after it

    summary = _run_loop(tmp_path, [task], dispatcher=dispatcher, artifact_verifier=artifact)
    assert summary["results"][0]["status"] == "done"
    assert len(dispatcher.calls) == 1


def _gate(task_id: str = "B", nonce: str = "nonce-1") -> coordinator.Envelope:
    now = datetime.now(timezone.utc)
    return coordinator.Envelope(
        task_id=task_id,
        nonce=nonce,
        run_id="run-gate",
        issued_at=coordinator.format_time(now),
        expires_at=coordinator.format_time(now + timedelta(minutes=30)),
    )


def test_loop_dispatches_only_the_envelope_task(tmp_path):
    dispatcher = FakeDispatcher([{"output": "MARK-B"}])
    _run_loop(
        tmp_path,
        [_task("A", 10, expect_output="MARK-A"), _task("B", 20, expect_output="MARK-B")],
        dispatcher=dispatcher,
        issue_gate=_gate(),
    )
    assert dispatcher.calls == [["fake-opencode", "B"]]
    assert _journal(tmp_path).data["envelopes_processed"][0]["nonce"] == "nonce-1"


def test_loop_rejects_reused_envelope_nonce(tmp_path):
    journal = _journal(tmp_path)
    journal.data["envelopes_processed"] = [{"nonce": "nonce-1", "task_id": "B"}]
    journal.save()
    dispatcher = FakeDispatcher([{"output": "MARK-B"}])
    summary = _run_loop(
        tmp_path, [_task("B", expect_output="MARK-B")], dispatcher=dispatcher, issue_gate=_gate()
    )
    assert summary["stop_reason"] == "envelope nonce already processed"
    assert dispatcher.calls == []


def test_loop_stops_when_envelope_task_not_in_queue(tmp_path):
    dispatcher = FakeDispatcher([])
    summary = _run_loop(
        tmp_path, [_task("A", expect_output="MARK-A")], dispatcher=dispatcher, issue_gate=_gate(task_id="HACK-99")
    )
    assert summary["stop_reason"] == "envelope task is not in the approved queue"
    assert dispatcher.calls == []


def test_envelope_ack_maps_local_status(tmp_path):
    journal = _journal(tmp_path)
    journal.task("B")["status"] = "needs_review"
    body = manager.envelope_ack(_gate(), journal, detail="no independent verifier")
    acks = coordinator.parse_acks([{"id": "x", "body": body}])
    assert len(acks) == 1
    assert (acks[0].task_id, acks[0].nonce, acks[0].status) == ("B", "nonce-1", "needs_review")


def test_requeue_resets_blocked_task_and_keeps_history(tmp_path):
    journal = _journal(tmp_path)
    entry = journal.task("A")
    entry["status"] = "blocked"
    entry["attempts"] = 2
    journal.save()
    result = manager.requeue_task(journal, "A", reason="artifact now exists")
    assert result == {"task_id": "A", "previous_status": "blocked", "status": "pending"}
    reloaded = manager.Journal.load(tmp_path / "journal.json")
    assert reloaded.status("A") == "pending"
    assert reloaded.task("A")["attempts"] == 0
    assert reloaded.task("A")["attempts_before_requeue"] == 2
    assert reloaded.task("A")["history"][-1]["previous_status"] == "blocked"
    assert reloaded.task("A")["history"][-1]["attempts_before_requeue"] == 2


def test_requeue_accumulates_attempt_history(tmp_path):
    journal = _journal(tmp_path)
    entry = journal.task("A")
    entry["status"] = "blocked"
    entry["attempts"] = 2
    journal.save()
    manager.requeue_task(journal, "A")
    entry = journal.task("A")
    entry["status"] = "blocked"
    entry["attempts"] = 1
    manager.requeue_task(journal, "A")
    reloaded = manager.Journal.load(tmp_path / "journal.json")
    assert reloaded.task("A")["attempts"] == 0
    assert reloaded.task("A")["attempts_before_requeue"] == 3


def test_requeue_refuses_task_that_is_not_terminal(tmp_path):
    with pytest.raises(manager.ManagerError):
        manager.requeue_task(_journal(tmp_path), "A")


def test_loop_blocks_when_required_files_do_not_change(tmp_path, monkeypatch):
    monkeypatch.setattr(manager, "path_hashes", lambda paths, **kw: {p: "same" for p in paths})
    dispatcher = FakeDispatcher([{"output": "MARK-A"}, {"output": "MARK-A"}])
    task = _task("A", expect_output="MARK-A", require_changed_paths=("a.py",))
    _run_loop(
        tmp_path,
        [task],
        dispatcher=dispatcher,
        options=_options(tmp_path, max_attempts=2, consecutive_failure_limit=5),
    )
    assert _journal(tmp_path).status("A") == "blocked"


def test_loop_accepts_when_required_files_change(tmp_path, monkeypatch):
    state = {"changed": False}
    monkeypatch.setattr(
        manager,
        "path_hashes",
        lambda paths, **kw: {p: ("new" if state["changed"] else "old") for p in paths},
    )

    def dispatcher(command, timeout, log_path):
        state["changed"] = True
        return worker.RunResult(exit_code=0, output="MARK-A", duration_s=0.1)

    task = _task("A", expect_output="MARK-A", require_changed_paths=("a.py",))
    summary = _run_loop(tmp_path, [task], dispatcher=dispatcher)
    assert summary["results"][0]["status"] == "done"
    entry = _journal(tmp_path).task("A")["history"][-1]
    assert entry["change_detection"]["changed"] == ["a.py"]


def test_choose_next_never_adopts_tasks_that_require_changes(tmp_path):
    journal = _journal(tmp_path)
    task = _task("A", verify_paths=("out/x.mp4",), require_changed_paths=("a.py",))
    decision = manager.choose_next(
        [task], journal, None, max_attempts=2, artifact_verifier=lambda t: {"ok": True}
    )
    assert decision is not None and decision.action == "dispatch"


def test_record_requires_real_changes_and_passing_verifier(tmp_path):
    target = tmp_path / "a.py"
    target.write_text("old", encoding="utf-8")
    before = manager.path_hashes(("a.py",), root=tmp_path)
    task = _task("A", require_changed_paths=("a.py",))
    journal = _journal(tmp_path)
    with pytest.raises(manager.ManagerError):
        manager.record_task(journal, task, before_hashes=before, verifier=lambda t: {"ok": True}, root=tmp_path)
    target.write_text("new", encoding="utf-8")
    with pytest.raises(manager.ManagerError):
        manager.record_task(journal, task, before_hashes=before, verifier=lambda t: {"ok": False}, root=tmp_path)
    result = manager.record_task(
        journal, task, before_hashes=before, verifier=lambda t: {"ok": True}, root=tmp_path
    )
    assert result["change_detection"]["changed"] == ["a.py"]
    assert manager.Journal.load(tmp_path / "journal.json").status("A") == "done"


# ---------------------------------------------------------------------------
# independent artifact verification
# ---------------------------------------------------------------------------


def test_verify_artifact_hashes_existing_file(tmp_path):
    target = tmp_path / "artifact.txt"
    target.write_text("hello", encoding="utf-8")
    task = _task("A", verify_paths=("artifact.txt",))
    result = manager.verify_artifact(task, root=tmp_path)
    assert result["ok"] is True
    assert result["paths"]["artifact.txt"]["exists"] is True
    assert result["paths"]["artifact.txt"]["sha256"]


def test_verify_artifact_rejects_missing_or_empty_file(tmp_path):
    (tmp_path / "empty.txt").write_text("", encoding="utf-8")
    missing = manager.verify_artifact(_task("A", verify_paths=("nope.txt",)), root=tmp_path)
    empty = manager.verify_artifact(_task("B", verify_paths=("empty.txt",)), root=tmp_path)
    assert missing["ok"] is False
    assert empty["ok"] is False


# ---------------------------------------------------------------------------
# duplicate-run protection
# ---------------------------------------------------------------------------


def test_run_manager_refuses_duplicate_instance(tmp_path):
    options = _options(tmp_path, max_iterations=1)
    options.executor_state_dir.mkdir(parents=True)
    # A different live pid stands in for the other manager process: same-process
    # locks are intentionally treated as stale by acquire_lock.
    held = worker.acquire_lock(options.executor_state_dir, pid=os.getppid())
    try:
        with pytest.raises(worker.WorkerBusyError):
            manager.run_manager(options, echo=lambda _line: None)
    finally:
        held.release()


def test_journal_save_is_atomic_and_reloadable(tmp_path):
    journal = _journal(tmp_path)
    journal.task("A")["status"] = "done"
    journal.save()
    assert not (tmp_path / "journal.tmp").exists()
    assert json.loads((tmp_path / "journal.json").read_text(encoding="utf-8"))["tasks"]["A"]["status"] == "done"
    assert manager.Journal.load(tmp_path / "journal.json").status("A") == "done"
