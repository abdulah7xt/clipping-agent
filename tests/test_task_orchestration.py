"""Proves the manager loop is wired to the real task registry, not just docs."""

from __future__ import annotations

import dataclasses
from pathlib import Path

from bridge import manager, worker


def _options(tmp_path: Path, **kwargs) -> manager.ManagerOptions:
    defaults = dict(
        execute=True,
        plan_path=worker.DEFAULT_PLAN,
        state_dir=tmp_path / "manager",
        executor_state_dir=tmp_path / "executor",
        report=False,
    )
    defaults.update(kwargs)
    return manager.ManagerOptions(**defaults)


def _bounded(task: worker.Task, marker: str, priority: int | None = None) -> worker.Task:
    return dataclasses.replace(
        task,
        priority=priority if priority is not None else task.priority,
        verify_paths=(),
        verify_command=None,
        require_changed_paths=(),
        expect_output=marker,
        test_only=True,
    )


class Dispatcher:
    def __init__(self, outputs):
        self.outputs = list(outputs)
        self.calls: list[str] = []

    def __call__(self, command, timeout_s, log_path):
        task_id = command[1]
        self.calls.append(task_id)
        output = self.outputs.pop(0) if self.outputs else ""
        exit_code = 0 if output else 1
        return worker.RunResult(exit_code=exit_code, output=output, duration_s=0.01)


def _loop(tmp_path, queue, dispatcher, *, journal=None, options=None):
    journal = journal or manager.Journal.load(tmp_path / "journal.json")
    return manager.run_manager_loop(
        queue=queue,
        journal=journal,
        ledger=None,
        options=options or _options(tmp_path),
        run_id="orchestration-run",
        command_builder=lambda task: ["fake-opencode", task.id],
        dispatcher=dispatcher,
        verifier=lambda task: {"ok": True},
        artifact_verifier=lambda task: {"ok": False},
        clock=lambda: 0.0,
        echo=lambda _line: None,
    )


def test_real_registry_ids_and_priorities_are_unique():
    queue = worker.APPROVED_QUEUE
    assert len(queue) >= 10
    assert len({task.id for task in queue}) == len(queue)
    assert len({task.priority for task in queue}) == len(queue)
    for expected in ("REPEATABILITY-SOAK-TEST", "CLIP-QUALITY-ASSESSMENT", "QUALITY-GATE-INTEGRATION"):
        assert expected in {task.id for task in queue}


def test_next_eligible_task_comes_from_the_real_registry(tmp_path):
    ordered = sorted(worker.APPROVED_QUEUE, key=lambda task: task.priority)
    journal = manager.Journal.load(tmp_path / "journal.json")
    for task in ordered[:2]:
        journal.task(task.id)["status"] = "done"
    decision = manager.choose_next(
        worker.APPROVED_QUEUE,
        journal,
        None,
        max_attempts=2,
        artifact_verifier=lambda task: {"ok": False},
    )
    assert decision is not None
    assert decision.task.id == ordered[2].id
    assert decision.action == "dispatch"


def test_dry_run_plan_uses_the_real_registry(tmp_path):
    plan = manager.plan_actions(
        worker.APPROVED_QUEUE,
        manager.Journal.load(tmp_path / "journal.json"),
        None,
        max_attempts=2,
        artifact_verifier=lambda task: {"ok": False},
    )
    ids = [item["task_id"] for item in plan]
    assert ids[0] == sorted(worker.APPROVED_QUEUE, key=lambda task: task.priority)[0].id
    assert len(ids) == len(worker.APPROVED_QUEUE)


def test_loop_dispatches_one_registry_task_at_a_time_then_advances(tmp_path):
    first, second = sorted(worker.APPROVED_QUEUE, key=lambda task: task.priority)[:2]
    queue = [_bounded(first, "MARK-FIRST"), _bounded(second, "MARK-SECOND")]
    dispatcher = Dispatcher(["MARK-FIRST", "MARK-SECOND"])
    summary = _loop(tmp_path, queue, dispatcher)
    assert dispatcher.calls == [first.id, second.id]
    assert summary["stop_reason"] == "approved queue complete"
    journal = manager.Journal.load(tmp_path / "journal.json")
    assert journal.status(first.id) == "done"
    assert journal.status(second.id) == "done"


def test_failure_is_recorded_and_independent_registry_task_continues(tmp_path):
    first, second = sorted(worker.APPROVED_QUEUE, key=lambda task: task.priority)[:2]
    queue = [_bounded(first, "MARK-FIRST"), _bounded(second, "MARK-SECOND")]
    dispatcher = Dispatcher(["", "", "MARK-SECOND"])
    _loop(
        tmp_path,
        queue,
        dispatcher,
        options=_options(tmp_path, max_attempts=2, consecutive_failure_limit=5),
    )
    journal = manager.Journal.load(tmp_path / "journal.json")
    assert journal.status(first.id) == "blocked"
    assert journal.task(first.id)["attempts"] == 2
    assert journal.status(second.id) == "done"


def test_restart_resumes_interrupted_registry_task(tmp_path):
    first = sorted(worker.APPROVED_QUEUE, key=lambda task: task.priority)[0]
    journal = manager.Journal.load(tmp_path / "journal.json")
    entry = journal.task(first.id)
    entry["status"] = "running"
    entry["current"] = {"run_id": "dead", "log": "old.log"}
    journal.save()
    dispatcher = Dispatcher(["MARK-FIRST"])
    _loop(tmp_path, [_bounded(first, "MARK-FIRST")], dispatcher, journal=journal)
    assert dispatcher.calls == [first.id]
    assert manager.Journal.load(tmp_path / "journal.json").status(first.id) == "done"


def test_stop_file_prevents_registry_dispatch(tmp_path):
    options = _options(tmp_path)
    options.state_dir.mkdir(parents=True)
    (options.state_dir / "STOP").write_text("stop", encoding="utf-8")
    first = sorted(worker.APPROVED_QUEUE, key=lambda task: task.priority)[0]
    dispatcher = Dispatcher(["MARK-FIRST"])
    summary = _loop(tmp_path, [_bounded(first, "MARK-FIRST")], dispatcher, options=options)
    assert summary["stop_reason"] == "STOP file present"
    assert dispatcher.calls == []
