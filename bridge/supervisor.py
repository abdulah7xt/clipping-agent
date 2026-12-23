#!/usr/bin/env python
"""Visible foreground supervisor that keeps the manager driving the backlog.

One start/resume command owns the outer loop:

  supervisor start -> [manager chunk -> verify/checkpoint] -> next chunk -> ...
                   -> until queue complete, owner gate, STOP, budget or failure cap

The manager in turn launches SEPARATE non-interactive `opencode run` child
processes, one approved task at a time. The supervisor never leaves an idle
OpenCode GUI waiting for a prompt, and it stops only for a documented reason.

This is not a hosted service: it runs while this PowerShell/Python process is
alive and the PC is awake. No startup task, service or background persistence.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Sequence

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from bridge import manager, worker  # noqa: E402

DEFAULT_STATE_DIR = PROJECT_ROOT / "bridge" / "supervisor_state"
MANAGER_STATE_DIR = PROJECT_ROOT / "bridge" / "manager_state"
WORKER_STATE_DIR = PROJECT_ROOT / "bridge" / "worker_state"
VENV_PYTHON = PROJECT_ROOT / ".venv" / "Scripts" / "python.exe"


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


@dataclass
class SupervisorOptions:
    max_hours: float = 8.0
    max_restarts: int = 5
    backoff_s: float = 30.0
    chunk_minutes: float = 30.0
    chunk_iterations: int = 2
    selftest: bool = False
    model: str | None = None
    state_dir: Path = DEFAULT_STATE_DIR
    manager_state_dir: Path = MANAGER_STATE_DIR
    executor_state_dir: Path = WORKER_STATE_DIR


def build_manager_command(options: SupervisorOptions) -> list[str]:
    command = [
        str(VENV_PYTHON),
        str(PROJECT_ROOT / "bridge" / "manager.py"),
        "run",
        "--execute",
        "--max-iterations",
        str(max(1, options.chunk_iterations)),
        "--time-budget-minutes",
        str(max(1.0, options.chunk_minutes)),
        "--state-dir",
        str(options.manager_state_dir),
        "--executor-state-dir",
        str(options.executor_state_dir),
    ]
    if options.selftest:
        command += ["--selftest", "--model", options.model or "opencode/subq-savant-1.4-free"]
    elif options.model:
        command += ["--model", options.model]
    return command


def remaining_dispatch_ids(options: SupervisorOptions) -> list[str]:
    """Eligible tasks left in the real registry (gated tasks are not eligible)."""
    journal = manager.Journal.load(options.manager_state_dir / "journal.json")
    ledger = worker.Ledger.load(options.executor_state_dir / "ledger.json")
    queue = manager.SELFTEST_TASKS if options.selftest else worker.APPROVED_QUEUE
    plan = manager.plan_actions(
        queue,
        journal,
        ledger,
        max_attempts=2,
        artifact_verifier=manager.verify_artifact,
    )
    return [item["task_id"] for item in plan if item["action"] == "dispatch"]


FINAL_ACCEPTANCE_TASK = "FINAL-E2E-ACCEPTANCE"


def queue_snapshot(options: SupervisorOptions) -> dict:
    """Required tasks that are not finished, so 'no dispatch left' is not 'complete'."""
    journal = manager.Journal.load(options.manager_state_dir / "journal.json")
    queue = manager.SELFTEST_TASKS if options.selftest else worker.APPROVED_QUEUE
    blocked = [task.id for task in queue if journal.status(task.id) == "blocked"]
    held = [task.id for task in queue if journal.status(task.id) == "needs_review"]
    gated = [
        task.id
        for task in queue
        if task.gated and journal.status(task.id) not in {"done", "adopted", "accepted"}
    ]
    return {
        "blocked": blocked,
        "held": held,
        "gated": gated,
        "final_acceptance_done": journal.status(FINAL_ACCEPTANCE_TASK) in {"done", "adopted", "accepted"},
    }


def _load_state(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _save_state(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def _pid_alive(pid: int) -> bool:
    return worker._pid_alive(pid)


def run_supervisor(
    options: SupervisorOptions,
    *,
    manager_runner: Callable[[Sequence[str]], int] | None = None,
    remaining_fn: Callable[[SupervisorOptions], list[str]] = remaining_dispatch_ids,
    snapshot_fn: Callable[[SupervisorOptions], dict] = queue_snapshot,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
    echo: Callable[[str], None] = print,
) -> dict:
    """Outer loop. Returns a summary; never exits silently on eligible work."""
    started = clock()
    lock = worker.acquire_lock(options.state_dir)
    state_path = options.state_dir / "state.json"
    stop_file = options.state_dir / "STOP"
    child_pid_file = options.state_dir / "child.pid"
    state = _load_state(state_path)
    state.update(
        {
            "run_id": datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:6],
            "started_at": utc_now(),
            "pid": os.getpid(),
            "outcome": None,
        }
    )
    _save_state(state_path, state)
    consecutive_failures = 0
    chunks = int(state.get("chunks") or 0)

    def runner(command: Sequence[str]) -> int:
        if manager_runner is not None:
            return int(manager_runner(command))
        proc = subprocess.Popen(list(command), cwd=str(PROJECT_ROOT))
        child_pid_file.write_text(str(proc.pid), encoding="utf-8")
        try:
            return int(proc.wait())
        finally:
            try:
                child_pid_file.unlink()
            except OSError:
                pass

    outcome = ""
    reason = ""
    product_complete = False
    try:
        pending: list[str] | None = None
        while True:
            if stop_file.exists():
                outcome, reason = "stop", "STOP file present"
                break
            elapsed_hours = (clock() - started) / 3600.0
            if elapsed_hours >= options.max_hours:
                outcome, reason = "budget", f"session budget exhausted after {elapsed_hours:.2f}h; resume with the same start command"
                break
            if pending is None:
                pending = remaining_fn(options)
            if not pending:
                snapshot = snapshot_fn(options)
                if snapshot.get("blocked"):
                    outcome = "blocked"
                    reason = "required task(s) blocked: " + ", ".join(snapshot["blocked"])
                elif snapshot.get("held"):
                    outcome = "incomplete"
                    reason = "task(s) need review: " + ", ".join(snapshot["held"])
                elif snapshot.get("gated"):
                    outcome = "approval_required"
                    reason = "owner approval gate(s): " + ", ".join(snapshot["gated"])
                else:
                    outcome = "complete"
                    reason = "no eligible approved task remains"
                    product_complete = bool(
                        snapshot.get("final_acceptance_done") and not options.selftest
                    )
                break
            echo(
                f"[{utc_now()}] chunk {chunks + 1}: {len(pending)} eligible task(s); next {pending[0]}; "
                f"budget {options.max_hours - elapsed_hours:.2f}h left"
            )
            command = build_manager_command(options)
            before = len(pending)
            exit_code = runner(command)
            chunks += 1
            pending = remaining_fn(options)
            after = len(pending)
            progressed = after < before
            state.update(
                {
                    "chunks": chunks,
                    "consecutive_failures": consecutive_failures,
                    "last_manager_exit": exit_code,
                    "last_chunk_at": utc_now(),
                    "remaining": after,
                    "heartbeat": utc_now(),
                }
            )
            _save_state(state_path, state)
            echo(
                f"[{utc_now()}] chunk {chunks} exited {exit_code}; remaining {after}; "
                f"{'progress' if progressed else 'no progress'}"
            )
            if exit_code == 0 or progressed:
                consecutive_failures = 0
                continue
            consecutive_failures += 1
            state["consecutive_failures"] = consecutive_failures
            _save_state(state_path, state)
            if consecutive_failures > options.max_restarts:
                outcome, reason = "blocked", f"{consecutive_failures} consecutive chunks without progress"
                break
            echo(f"[{utc_now()}] backing off {options.backoff_s:g}s before retry {consecutive_failures}/{options.max_restarts}")
            waited = 0.0
            while waited < options.backoff_s and not stop_file.exists():
                step = min(1.0, options.backoff_s - waited)
                sleep(step)
                waited += step
        return {"outcome": outcome, "reason": reason, "chunks": chunks, "product_complete": product_complete}
    finally:
        state.update(
            {
                "outcome": outcome or "interrupted",
                "reason": reason or "Ctrl+C or process exit",
                "product_complete": product_complete,
                "finished_at": utc_now(),
                "chunks": chunks,
            }
        )
        _save_state(state_path, state)
        lock.release()


def supervisor_status(options: SupervisorOptions) -> dict:
    state = _load_state(options.state_dir / "state.json")
    lock = _load_state(options.state_dir / "worker.lock")
    pid = int(lock.get("pid") or 0)
    return {
        "running": bool(pid and _pid_alive(pid)),
        "pid": pid or None,
        "stop_requested": (options.state_dir / "STOP").exists(),
        "state": state,
        "manager_journal": str(options.manager_state_dir / "journal.json"),
    }


def request_stop(options: SupervisorOptions) -> dict:
    options.state_dir.mkdir(parents=True, exist_ok=True)
    (options.state_dir / "STOP").write_text("stop requested\n", encoding="utf-8")
    killed = False
    child_file = options.state_dir / "child.pid"
    if child_file.is_file():
        try:
            pid = int(child_file.read_text(encoding="utf-8").strip())
        except (OSError, ValueError):
            pid = 0
        if pid and _pid_alive(pid):
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], capture_output=True)
            killed = True
    return {"stop_file": str(options.state_dir / "STOP"), "child_terminated": killed}


def _print_status(options: SupervisorOptions) -> int:
    status = supervisor_status(options)
    print(f"running: {status['running']} (pid {status['pid']})")
    print(f"stop requested: {status['stop_requested']}")
    state = status["state"]
    for key in ("run_id", "started_at", "finished_at", "outcome", "reason", "chunks", "consecutive_failures", "last_manager_exit", "heartbeat"):
        if state.get(key) is not None:
            print(f"  {key}: {state[key]}")
    print(f"manager journal: {status['manager_journal']}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Visible foreground self-driving supervisor.")
    parser.add_argument("action", choices=["start", "status", "stop"])
    parser.add_argument("--max-hours", type=float, default=8.0)
    parser.add_argument("--max-restarts", type=int, default=5)
    parser.add_argument("--backoff-seconds", type=float, default=30.0)
    parser.add_argument("--chunk-minutes", type=float, default=30.0)
    parser.add_argument("--chunk-iterations", type=int, default=2)
    parser.add_argument("--selftest", action="store_true")
    parser.add_argument("--model", default=None)
    parser.add_argument("--state-dir", default=str(DEFAULT_STATE_DIR))
    parser.add_argument("--manager-state-dir", default=str(MANAGER_STATE_DIR))
    parser.add_argument("--executor-state-dir", default=str(WORKER_STATE_DIR))
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    state_dir = Path(args.state_dir).resolve()
    manager_dir = Path(args.manager_state_dir).resolve()
    executor_dir = Path(args.executor_state_dir).resolve()
    if args.selftest and state_dir == DEFAULT_STATE_DIR.resolve():
        # Keep harmless selftest runs out of the production journal.
        state_dir = DEFAULT_STATE_DIR.resolve() / "selftest"
        if manager_dir == MANAGER_STATE_DIR.resolve():
            manager_dir = state_dir / "manager"
        if executor_dir == WORKER_STATE_DIR.resolve():
            executor_dir = state_dir / "executor"
    options = SupervisorOptions(
        max_hours=max(0.01, args.max_hours),
        max_restarts=max(0, args.max_restarts),
        backoff_s=max(0.0, args.backoff_seconds),
        chunk_minutes=max(1.0, args.chunk_minutes),
        chunk_iterations=max(1, args.chunk_iterations),
        selftest=bool(args.selftest),
        model=args.model,
        state_dir=state_dir,
        manager_state_dir=manager_dir,
        executor_state_dir=executor_dir,
    )
    if args.action == "status":
        return _print_status(options)
    if args.action == "stop":
        result = request_stop(options)
        print(json.dumps(result, indent=2))
        return 0
    try:
        summary = run_supervisor(options)
    except worker.WorkerBusyError as exc:
        print(f"BLOCKED: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(summary, indent=2))
    return 0 if summary.get("outcome") in {"complete", "stop"} else 1


if __name__ == "__main__":
    raise SystemExit(main())
