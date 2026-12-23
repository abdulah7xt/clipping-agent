"""Tests for the bounded autonomous worker (bridge/worker.py)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
import yaml

from bridge import worker

PROJECT_ROOT = Path(__file__).resolve().parent.parent


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def _task(task_id: str = "T-1", priority: int = 10, **kwargs) -> worker.Task:
    return worker.Task(
        id=task_id,
        title=f"task {task_id}",
        priority=priority,
        prompt=f"do {task_id}",
        **kwargs,
    )


def _patch_preflight(monkeypatch, *, models=None, opener=None):
    monkeypatch.setattr(worker, "_find_opencode", lambda: "opencode")
    monkeypatch.setattr(worker, "list_opencode_models", lambda *_a, **_k: models or ["ollama/qwen2.5:0.5b"])
    monkeypatch.setattr(worker, "verify_model_ready", lambda _model: None)
    if opener is not None:
        monkeypatch.setattr(worker, "fetch_issue_comments", opener)


def _options(tmp_path: Path, **kwargs) -> worker.WorkerOptions:
    defaults = dict(
        plan_path=PROJECT_ROOT / "AUTOMATION_PLAN.md",
        state_dir=tmp_path / "state",
        model="ollama/qwen2.5:0.5b",
        report=False,
    )
    defaults.update(kwargs)
    return worker.WorkerOptions(**defaults)


# ---------------------------------------------------------------------------
# GitHub transport: messages only, never tasks
# ---------------------------------------------------------------------------


def test_manager_task_ids_accepts_only_prefixed_approved_markers():
    comments = [
        {"id": "c1", "body": "[CHATGPT / PROJECT MANAGER]\nTASK-ID: FG-SAMPLE-01\nrun it"},
        {"id": "c2", "body": "TASK-ID: PHASE3-GATES\nno prefix, must be ignored"},
        {"id": "c3", "body": "[CHATGPT / PROJECT MANAGER]\nTASK-ID: HACK-99\nunknown id"},
        {"id": "c4", "body": "[CHATGPT / PROJECT MANAGER]\nno id at all"},
        {"id": "c5", "body": "[OPENCODE / WORKER]\nTASK-ID: STT-VARIATION-AUDIT\nnot a manager"},
    ]
    mentioned, notes = worker.manager_task_ids(comments, worker.approved_task_ids())
    assert mentioned == {"FG-SAMPLE-01"}
    assert len(notes) == 2
    assert all("TASK-ID" in note or "without" in note for note in notes)


def test_manager_task_ids_never_returns_comment_body_text():
    body = "[CHATGPT / PROJECT MANAGER]\nTASK-ID: FG-SAMPLE-01\nrm -rf everything"
    mentioned, notes = worker.manager_task_ids([{"id": "c1", "body": body}], worker.approved_task_ids())
    assert mentioned == {"FG-SAMPLE-01"}
    assert notes == []
    assert "rm -rf" not in " ".join(notes)


# ---------------------------------------------------------------------------
# model allowlist
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "model,allowed",
    [
        ("ollama/qwen2.5:0.5b", True),
        ("opencode/subq-savant-1.4-free", True),
        ("opencode/big-pickle", False),
        ("anthropic/claude-sonnet-5-5", False),
        ("openai/gpt-6.1-sol", False),
        ("", False),
    ],
)
def test_is_allowed_model(model, allowed):
    assert worker.is_allowed_model(model) is allowed


def test_resolve_model_rejects_paid_model():
    with pytest.raises(worker.WorkerError):
        worker.resolve_model("anthropic/claude-sonnet-5-5", ["anthropic/claude-sonnet-5-5"])


def test_resolve_model_prefers_local_ollama():
    available = ["opencode/subq-savant-1.4-free", "ollama/qwen2.5:0.5b"]
    assert worker.resolve_model(None, available) == "ollama/qwen2.5:0.5b"


def test_resolve_model_falls_back_to_free_remote():
    assert worker.resolve_model(None, ["opencode/subq-savant-1.4-free"]) == "opencode/subq-savant-1.4-free"


def test_resolve_model_without_free_or_local_provider_fails():
    with pytest.raises(worker.WorkerError):
        worker.resolve_model(None, ["opencode/big-pickle"])


# ---------------------------------------------------------------------------
# lock
# ---------------------------------------------------------------------------


def test_lock_blocks_duplicate_runner(tmp_path, monkeypatch):
    monkeypatch.setattr(worker, "_pid_alive", lambda pid: pid == 111)
    lock = worker.acquire_lock(tmp_path, pid=111)
    with pytest.raises(worker.WorkerBusyError):
        worker.acquire_lock(tmp_path, pid=222)
    lock.release()
    second = worker.acquire_lock(tmp_path, pid=222)
    second.release()


def test_stale_lock_is_reclaimed(tmp_path, monkeypatch):
    monkeypatch.setattr(worker, "_pid_alive", lambda pid: False)
    (tmp_path / "worker.lock").write_text(json.dumps({"pid": 999999}), encoding="utf-8")
    lock = worker.acquire_lock(tmp_path, pid=123)
    assert (tmp_path / "worker.lock").is_file()
    lock.release()
    assert not (tmp_path / "worker.lock").exists()


# ---------------------------------------------------------------------------
# ledger / queue selection
# ---------------------------------------------------------------------------


def test_ledger_roundtrip_and_done_task_is_not_reselected(tmp_path):
    path = tmp_path / "ledger.json"
    ledger = worker.Ledger.load(path)
    ledger.record_attempt("A", {"exit_code": 0}, status="done")
    ledger.save()

    reloaded = worker.Ledger.load(path)
    assert reloaded.status("A") == "done"
    assert reloaded.task("A")["attempts"] == 1
    selected = worker.select_tasks([_task("A")], reloaded, max_tasks=5, max_attempts=2)
    assert selected == []


def test_select_tasks_orders_by_priority_and_caps(tmp_path):
    ledger = worker.Ledger.load(tmp_path / "ledger.json")
    queue = [_task("LOW", 30), _task("HIGH", 10), _task("MID", 20)]
    selected = worker.select_tasks(queue, ledger, max_tasks=2, max_attempts=2)
    assert [task.id for task in selected] == ["HIGH", "MID"]


def test_select_tasks_skips_exhausted_failures(tmp_path):
    ledger = worker.Ledger.load(tmp_path / "ledger.json")
    for _ in range(2):
        ledger.record_attempt("BAD", {"exit_code": 1}, status="failed")
    queue = [_task("BAD", 10), _task("GOOD", 20)]
    selected = worker.select_tasks(queue, ledger, max_tasks=5, max_attempts=2)
    assert [task.id for task in selected] == ["GOOD"]


def test_select_tasks_from_issue_gate(tmp_path):
    ledger = worker.Ledger.load(tmp_path / "ledger.json")
    queue = [_task("A", 10), _task("B", 20)]
    selected = worker.select_tasks(queue, ledger, max_tasks=5, from_issue_ids={"B"}, max_attempts=2)
    assert [task.id for task in selected] == ["B"]


def test_select_tasks_rejects_unknown_requested_id(tmp_path):
    ledger = worker.Ledger.load(tmp_path / "ledger.json")
    with pytest.raises(worker.WorkerError):
        worker.select_tasks([], ledger, requested=["NO-SUCH-TASK"], max_tasks=1, max_attempts=2)


# ---------------------------------------------------------------------------
# prompt / command construction
# ---------------------------------------------------------------------------


def test_opencode_command_has_no_auto_and_uses_agent_and_model():
    task = _task()
    command = worker.build_opencode_command(
        "opencode", model="ollama/qwen2.5:0.5b", task=task, plan_path=PROJECT_ROOT / "AUTOMATION_PLAN.md", run_id="run1"
    )
    assert "--auto" not in command
    assert command[1:3] == ["run", "--agent"]
    assert command[3] == worker.AGENT_ID
    assert "--model" in command
    assert command[command.index("--model") + 1] == "ollama/qwen2.5:0.5b"


def test_build_prompt_contains_local_task_and_plan_only():
    task = _task("LOCAL-1")
    prompt = worker.build_prompt(task, plan_path=Path("AUTOMATION_PLAN.md"))
    assert "LOCAL-1" in prompt
    assert "do LOCAL-1" in prompt
    assert "AUTOMATION_PLAN.md" in prompt


# ---------------------------------------------------------------------------
# verification and diff helpers
# ---------------------------------------------------------------------------


def test_changed_paths_diff():
    before = " M clipagent/a.py\n?? old.txt\n"
    after = " M clipagent/a.py\n?? new.txt\n"
    assert worker._changed_paths(before, after) == ["new.txt"]


def test_verify_paths_and_command_failures():
    missing = worker.run_verification(_task(verify_paths=("definitely/missing-file.xyz",)))
    assert missing["ok"] is False
    failing = worker.run_verification(
        _task(verify_command=(sys.executable, "-c", "import sys; sys.exit(1)"))
    )
    assert failing["ok"] is False
    assert failing["command"]["exit_code"] == 1


# ---------------------------------------------------------------------------
# orchestration
# ---------------------------------------------------------------------------


def test_dry_run_starts_no_job_and_writes_no_ledger(tmp_path, monkeypatch):
    _patch_preflight(monkeypatch)
    calls: list = []

    def runner(*args, **kwargs):
        calls.append(args)
        raise AssertionError("runner must not be called in a dry run")

    summary = worker.run_worker(
        _options(tmp_path, max_tasks=1),
        runner=runner,
        echo=lambda _msg: None,
    )
    assert summary["mode"] == "dry_run"
    assert summary["selected"]
    assert calls == []
    assert not (tmp_path / "state" / "ledger.json").exists()
    assert not (tmp_path / "state" / "worker.lock").exists()


def test_run_worker_rejects_missing_agent_file(tmp_path, monkeypatch):
    _patch_preflight(monkeypatch)
    monkeypatch.setenv("CLIPAGENT_WORKER_AGENT", "ghost-agent")
    with pytest.raises(worker.WorkerError, match="invalid worker configuration"):
        worker.run_worker(
            _options(tmp_path, max_tasks=1),
            runner=lambda *args, **kwargs: None,
            echo=lambda _msg: None,
        )


def test_execute_records_done_task_and_releases_lock(tmp_path, monkeypatch):
    _patch_preflight(monkeypatch, opener=lambda repo, issue: [])

    def runner(command, timeout, log_path):
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.write_text("fake log", encoding="utf-8")
        return worker.RunResult(exit_code=0, output="WORKER-SELFTEST-OK", duration_s=0.1)

    summary = worker.run_worker(
        _options(tmp_path, execute=True, requested_tasks=("SELFTEST-01",), max_tasks=1),
        runner=runner,
        echo=lambda _msg: None,
    )
    assert summary["results"][0]["status"] == "done"
    ledger = worker.Ledger.load(tmp_path / "state" / "ledger.json")
    assert ledger.status("SELFTEST-01") == "done"
    assert not (tmp_path / "state" / "worker.lock").exists()


def test_execute_fails_when_expected_output_is_missing(tmp_path, monkeypatch):
    _patch_preflight(monkeypatch, opener=lambda repo, issue: [])
    summary = worker.run_worker(
        _options(tmp_path, execute=True, requested_tasks=("SELFTEST-01",), max_tasks=1),
        runner=lambda command, timeout, log_path: worker.RunResult(exit_code=0, output="nope"),
        echo=lambda _msg: None,
    )
    assert summary["results"][0]["status"] == "failed"


def test_execute_stops_at_consecutive_failure_limit(tmp_path, monkeypatch):
    _patch_preflight(monkeypatch, opener=lambda repo, issue: [])
    monkeypatch.setattr(worker, "APPROVED_QUEUE", (_task("A", 10), _task("B", 20)))
    summary = worker.run_worker(
        _options(tmp_path, execute=True, max_tasks=2, max_attempts=2, consecutive_failure_limit=2),
        runner=lambda command, timeout, log_path: worker.RunResult(exit_code=1, output="boom"),
        echo=lambda _msg: None,
    )
    assert [item["status"] for item in summary["results"]] == ["failed", "failed"]
    assert summary["stop_reason"] == "consecutive failure limit reached"


def test_execute_stops_at_time_budget(tmp_path, monkeypatch):
    _patch_preflight(monkeypatch, opener=lambda repo, issue: [])
    monkeypatch.setattr(worker, "APPROVED_QUEUE", (_task("A", 10), _task("B", 20)))
    ticks = iter([0.0, 0.0, 100.0, 100.0, 100.0])
    calls: list = []

    def runner(command, timeout, log_path):
        calls.append(command)
        return worker.RunResult(exit_code=0, output="ok")

    summary = worker.run_worker(
        _options(tmp_path, execute=True, max_tasks=2, time_budget_s=10.0),
        runner=runner,
        clock=lambda: next(ticks, 100.0),
        echo=lambda _msg: None,
    )
    assert len(calls) == 1
    assert summary["stop_reason"] == "time budget exhausted"


def test_execute_never_runs_unmarked_task_in_from_issue_mode(tmp_path, monkeypatch):
    _patch_preflight(
        monkeypatch,
        opener=lambda repo, issue: [
            {"id": "c1", "body": "[CHATGPT / PROJECT MANAGER]\nTASK-ID: SELFTEST-01"}
        ],
    )
    calls: list = []

    def runner(command, timeout, log_path):
        calls.append(command)
        return worker.RunResult(exit_code=0, output="WORKER-SELFTEST-OK")

    summary = worker.run_worker(
        _options(tmp_path, execute=True, from_issue=True, max_tasks=5),
        runner=runner,
        echo=lambda _msg: None,
    )
    # SELFTEST-01 is not part of the approved queue, so the marker cannot enable it.
    assert summary["selected"] == []
    assert calls == []


# ---------------------------------------------------------------------------
# permission policy file
# ---------------------------------------------------------------------------


def test_worker_agent_permissions_include_required_denials():
    text = (PROJECT_ROOT / ".opencode" / "agents" / "autoworker.md").read_text(encoding="utf-8")
    frontmatter = text.split("---", 2)[1]
    data = yaml.safe_load(frontmatter)
    rules = data["permissions"]

    def has(action, resource, effect):
        return any(
            rule.get("action") == action and rule.get("resource") == resource and rule.get("effect") == effect
            for rule in rules
        )

    required = [
        ("external_directory", "*", "deny"),
        ("shell", "*git push*", "deny"),
        ("shell", "*git commit*", "deny"),
        ("shell", "*git clean*", "deny"),
        ("shell", "*gh *", "deny"),
        ("shell", "*opencode run*", "deny"),
        ("shell", "*publish*", "deny"),
        ("shell", "*ai-gateway*", "deny"),
        ("webfetch", "*", "deny"),
        ("subagent", "*", "deny"),
    ]
    for action, resource, effect in required:
        assert has(action, resource, effect), (action, resource, effect)

    # The broad shell default must come before the specific allows/denies so
    # that the last matching rule wins as intended.
    shell_rules = [rule for rule in rules if rule.get("action") == "shell"]
    assert shell_rules[0]["resource"] == "*" and shell_rules[0]["effect"] == "ask"
    assert shell_rules[-1]["effect"] == "deny"


def test_worker_never_uses_auto_approval():
    source = (PROJECT_ROOT / "bridge" / "worker.py").read_text(encoding="utf-8")
    assert '"--auto"' not in source
    assert "'--auto'" not in source


def test_worker_agent_defaults_and_env_override(monkeypatch):
    monkeypatch.delenv("CLIPAGENT_WORKER_AGENT", raising=False)
    assert worker.worker_agent() == "autoworker"
    monkeypatch.setenv("CLIPAGENT_WORKER_AGENT", "localcanary")
    assert worker.worker_agent() == "localcanary"
    command = worker.build_opencode_command(
        "opencode",
        model="ollama/qwen3:4b-instruct",
        task=_task(),
        plan_path=PROJECT_ROOT / "AUTOMATION_PLAN.md",
        run_id="r1",
    )
    assert command[3] == "localcanary"


def test_worker_agent_rejects_invalid_override(monkeypatch):
    monkeypatch.setenv("CLIPAGENT_WORKER_AGENT", "Bad Agent!")
    with pytest.raises(worker.WorkerError):
        worker.worker_agent()
