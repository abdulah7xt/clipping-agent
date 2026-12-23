#!/usr/bin/env python
"""Foreground autopilot manager for the clipping-agent worktree.

This is the local-supervisor half of the autopilot design: after the owner
starts it once, it selects the next approved task from evidence, dispatches it
to OpenCode, verifies the result independently, checkpoints it, recovers from
interruptions, and continues without per-task prompting.

Honest scope
  * This prototype is LOCAL and FOREGROUND. It stops when the process stops,
    when the PC sleeps/shuts down, or when the model provider is unreachable.
  * It is not an online manager. A genuinely always-on manager needs a hosted
    runtime (for example a GitHub Actions workflow), which requires a
    commit/push or new cloud resource that the owner has not approved yet.

Safety model
  * Dry run is the default; real dispatch needs --execute.
  * The queue is fixed local policy (bridge/worker.py). GitHub issue text is
    never executed and never enters a model prompt.
  * It shares the worker's executor lock, so a manager and a worker cannot run
    against the repository at the same time.
  * Only free/local models are accepted (delegated to bridge/worker.py).
  * Every run is bounded by iteration, task, time, attempt and consecutive
    failure limits; a STOP file stops it at the next iteration.
  * Existing artifacts are adopted only after independent verification
    (existence, size, SHA-256; FFprobe metadata and full decode for media).

Commands
  run [--execute] [--selftest] [options]
  status
  tasks
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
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

from bridge import coordinator, worker  # noqa: E402

DEFAULT_STATE_DIR = PROJECT_ROOT / "bridge" / "manager_state"
MANAGER_PREFIX = "[OPENCODE / MANAGER]"
MEDIA_SUFFIXES = {".mp4", ".mov", ".m4v"}
MAX_LOG_TAIL = 4000

# The journal is an append-only audit record; these are the only legal moves.
TASK_STATES = (
    "pending",
    "running",
    "interrupted",
    "failed",
    "blocked",
    "needs_review",
    "done",
    "adopted",
    "accepted",
)
ALLOWED_TRANSITIONS: dict[str, set[str]] = {
    "pending": {"running", "done", "adopted", "accepted", "blocked", "needs_review"},
    "running": {"done", "failed", "blocked", "needs_review", "interrupted"},
    "interrupted": {"running", "failed", "blocked", "pending", "adopted"},
    "failed": {"running", "blocked", "pending", "adopted"},
    "blocked": {"pending"},
    "needs_review": {"pending", "accepted", "done"},
    "done": set(),
    "adopted": set(),
    "accepted": set(),
}


def validate_task_transition(current: str, target: str) -> None:
    """Raise ManagerError for an illegal journal state change."""
    current = current or "pending"
    if current not in TASK_STATES:
        raise ManagerError(f"unknown current task state {current!r}")
    if target not in TASK_STATES:
        raise ManagerError(f"unknown target task state {target!r}")
    if target not in ALLOWED_TRANSITIONS[current]:
        raise ManagerError(f"illegal task transition {current!r} -> {target!r}")


def classify_failure(run: worker.RunResult, verify: dict, marker_ok: bool, changes: dict) -> str:
    """Machine-readable reason for a non-success outcome."""
    if run.timed_out:
        return "timeout"
    if run.exit_code != 0:
        return "worker_error"
    if not changes.get("ok", True):
        return "unchanged_required_paths"
    if not verify.get("ok"):
        return "verifier_failed"
    if not marker_ok:
        return "marker_missing"
    return "unknown"


class ManagerError(RuntimeError):
    """Fatal manager error with an actionable message."""


class IntegrityIncident(RuntimeError):
    """A safety/integrity problem that must halt the whole run, not just one task."""


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _tail(text: str, limit: int = MAX_LOG_TAIL) -> str:
    text = text or ""
    return text if len(text) <= limit else "..." + text[-limit:]


# ---------------------------------------------------------------------------
# Harmless selftest queue (real OpenCode dispatch, no repository edits)
# ---------------------------------------------------------------------------

SELFTEST_TASKS: tuple[worker.Task, ...] = (
    worker.Task(
        id="MGR-SELFTEST-01",
        title="Manager selftest step 1",
        priority=10,
        prompt=(
            "This is a harmless manager selftest. Do not use any tools and do not change any files. "
            "Reply with exactly: MANAGER-STEP-1-OK"
        ),
        acceptance="The response contains MANAGER-STEP-1-OK.",
        expect_output="MANAGER-STEP-1-OK",
        test_only=True,
    ),
    worker.Task(
        id="MGR-SELFTEST-02",
        title="Manager selftest step 2",
        priority=20,
        prompt=(
            "This is a harmless manager selftest. Do not use any tools and do not change any files. "
            "Reply with exactly: MANAGER-STEP-2-OK"
        ),
        acceptance="The response contains MANAGER-STEP-2-OK.",
        expect_output="MANAGER-STEP-2-OK",
        test_only=True,
    ),
)


# ---------------------------------------------------------------------------
# Durable journal (checkpoints, decisions, evidence)
# ---------------------------------------------------------------------------


class Journal:
    """Atomic manager journal: task checkpoints plus a decision log."""

    VERSION = 1

    def __init__(self, path: Path, data: dict):
        self.path = path
        self.data = data

    @classmethod
    def load(cls, path: Path) -> "Journal":
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            data = {}
        if not isinstance(data, dict) or not data:
            data = {
                "version": cls.VERSION,
                "created_at": utc_now(),
                "tasks": {},
                "decisions": [],
                "runs": [],
            }
        data.setdefault("version", cls.VERSION)
        data.setdefault("tasks", {})
        data.setdefault("decisions", [])
        data.setdefault("runs", [])
        return cls(path, data)

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, self.path)

    def task(self, task_id: str) -> dict:
        return self.data["tasks"].setdefault(
            task_id, {"status": "pending", "attempts": 0, "history": []}
        )

    def peek(self, task_id: str) -> dict:
        """Read a task entry without creating it (safe for dry runs)."""
        entry = (self.data.get("tasks") or {}).get(task_id)
        return entry if isinstance(entry, dict) else {"status": "pending", "attempts": 0}

    def status(self, task_id: str) -> str:
        return str(self.task(task_id).get("status") or "pending")

    def mark_running(self, task_id: str, *, run_id: str, command: Sequence[str], log: Path) -> None:
        entry = self.task(task_id)
        validate_task_transition(str(entry.get("status") or "pending"), "running")
        entry["status"] = "running"
        entry["updated_at"] = utc_now()
        entry["current"] = {
            "run_id": run_id,
            "started_at": entry["updated_at"],
            "command": list(command),
            "log": str(log),
        }
        self.save()

    def record_attempt(self, task_id: str, record: dict, *, status: str) -> None:
        entry = self.task(task_id)
        validate_task_transition(str(entry.get("status") or "pending"), status)
        entry["attempts"] = int(entry.get("attempts") or 0) + 1
        entry["status"] = status
        entry["updated_at"] = utc_now()
        entry.pop("current", None)
        entry.setdefault("history", []).append(record)
        self.save()

    def adopt(self, task_id: str, *, run_id: str, reason: str, evidence: dict | None) -> None:
        entry = self.task(task_id)
        validate_task_transition(str(entry.get("status") or "pending"), "adopted")
        entry["status"] = "adopted"
        entry["updated_at"] = utc_now()
        entry.pop("current", None)
        entry.setdefault("history", []).append(
            {
                "run_id": run_id,
                "finished_at": entry["updated_at"],
                "action": "adopt",
                "reason": reason,
                "evidence": evidence or {},
            }
        )
        self.save()

    def recover_interrupted(self) -> list[str]:
        """A process died with tasks marked running: retry them, never mark them done."""
        recovered: list[str] = []
        for task_id, entry in (self.data.get("tasks") or {}).items():
            if entry.get("status") != "running":
                continue
            current = entry.pop("current", {})
            entry["status"] = "interrupted"
            entry["updated_at"] = utc_now()
            entry.setdefault("history", []).append(
                {
                    "run_id": current.get("run_id"),
                    "finished_at": entry["updated_at"],
                    "action": "interrupted",
                    "log": current.get("log"),
                }
            )
            recovered.append(task_id)
        if recovered:
            self.save()
        return recovered

    def decide(self, run_id: str, *, action: str, task_id: str, reason: str) -> None:
        self.data.setdefault("decisions", []).append(
            {"at": utc_now(), "run_id": run_id, "action": action, "task_id": task_id, "reason": reason}
        )

    def begin_run(self, run_id: str, *, mode: str) -> None:
        self.data.setdefault("runs", []).append(
            {"run_id": run_id, "started_at": utc_now(), "finished_at": None, "mode": mode}
        )
        self.save()

    def finish_run(self, run_id: str, summary: dict) -> None:
        for run in reversed(self.data.get("runs") or []):
            if run.get("run_id") == run_id:
                run.update(summary)
                run["finished_at"] = utc_now()
                break
        self.save()


# ---------------------------------------------------------------------------
# Independent artifact verification (adoption evidence)
# ---------------------------------------------------------------------------


def _find_tool(name: str) -> str | None:
    found = shutil.which(name)
    if found:
        return found
    tools = PROJECT_ROOT / "tools"
    if tools.is_dir():
        matches = sorted(tools.glob(f"**/bin/{name}.exe"))
        if matches:
            return str(matches[0])
    return None


def _probe_media(ffprobe: str, path: Path, timeout_s: float = 120) -> dict:
    proc = subprocess.run(
        [
            ffprobe,
            "-v",
            "error",
            "-show_entries",
            "format=duration,size:stream=index,codec_type,codec_name,width,height,"
            "r_frame_rate,avg_frame_rate,sample_rate,channels",
            "-of",
            "json",
            str(path),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout_s,
    )
    if proc.returncode != 0:
        return {"error": (proc.stderr or proc.stdout).strip()[:400]}
    try:
        data = json.loads(proc.stdout or "{}")
    except json.JSONDecodeError as exc:
        return {"error": f"unreadable ffprobe JSON: {exc}"}
    streams = data.get("streams") or []
    video = [s for s in streams if s.get("codec_type") == "video"]
    audio = [s for s in streams if s.get("codec_type") == "audio"]
    return {
        "duration": float((data.get("format") or {}).get("duration") or 0.0),
        "size_bytes": int((data.get("format") or {}).get("size") or 0),
        "video_streams": len(video),
        "audio_streams": len(audio),
        "video": {
            "codec": video[0].get("codec_name"),
            "width": video[0].get("width"),
            "height": video[0].get("height"),
            "fps": video[0].get("avg_frame_rate") or video[0].get("r_frame_rate"),
        }
        if video
        else None,
        "audio": {"codec": audio[0].get("codec_name"), "sample_rate": audio[0].get("sample_rate")}
        if audio
        else None,
    }


def verify_artifact(task: worker.Task, *, root: Path = PROJECT_ROOT, timeout_s: float = 300) -> dict:
    """Verify existing artifacts without trusting prior self-reports.

    Paths must exist and be non-empty; their SHA-256 is recorded. Media files are
    additionally probed with FFprobe and fully decoded with FFmpeg.
    """
    result: dict = {"ok": True, "checked_at": utc_now(), "paths": {}, "media": {}, "decode": {}}
    ffprobe = _find_tool("ffprobe")
    ffmpeg = _find_tool("ffmpeg")
    for rel in task.verify_paths:
        path = root / rel
        exists = path.is_file()
        size = path.stat().st_size if exists else 0
        entry = {"exists": exists, "size_bytes": size}
        if exists and size > 0:
            entry["sha256"] = worker._sha256(path)
        result["paths"][rel] = entry
        if not exists or size <= 0:
            result["ok"] = False
            continue
        if path.suffix.lower() not in MEDIA_SUFFIXES:
            continue
        if not ffprobe or not ffmpeg:
            result["media"][rel] = {"error": "ffprobe/ffmpeg not available"}
            result["ok"] = False
            continue
        try:
            probe = _probe_media(ffprobe, path, timeout_s=timeout_s)
        except (OSError, subprocess.TimeoutExpired) as exc:
            probe = {"error": f"{type(exc).__name__}: {exc}"}
        result["media"][rel] = probe
        if probe.get("error") or not probe.get("video_streams") or float(probe.get("duration") or 0) <= 0:
            result["ok"] = False
        try:
            proc = subprocess.run(
                [ffmpeg, "-hide_banner", "-loglevel", "error", "-i", str(path), "-f", "null", "-"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout_s,
            )
            result["decode"][rel] = {
                "ok": proc.returncode == 0,
                "exit_code": proc.returncode,
                "stderr_tail": _tail(proc.stderr or "", 800),
            }
            if proc.returncode != 0:
                result["ok"] = False
        except (OSError, subprocess.TimeoutExpired) as exc:
            result["decode"][rel] = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
            result["ok"] = False
    return result


# ---------------------------------------------------------------------------
# Decision policy
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Decision:
    action: str  # "adopt" | "dispatch"
    task: worker.Task
    reason: str
    evidence: dict | None = None


def has_independent_check(task: worker.Task) -> bool:
    """Independent evidence means a verifier path/command, never a model claim.

    A marker alone is accepted only for explicitly test-only tasks (selftests).
    """
    if task.verify_paths or task.verify_command:
        return True
    return bool(task.test_only and task.expect_output)


def path_hashes(paths: Sequence[str], *, root: Path = PROJECT_ROOT) -> dict[str, str]:
    """SHA-256 of each path, or "" when missing (independent of Git state)."""
    hashes: dict[str, str] = {}
    for rel in paths:
        path = root / rel
        hashes[rel] = worker._sha256(path) if path.is_file() else ""
    return hashes


def change_summary(before: dict[str, str], after: dict[str, str], required: Sequence[str]) -> dict:
    """Every required path must have a different hash after execution."""
    changed = [rel for rel in required if before.get(rel) != after.get(rel)]
    unchanged = [rel for rel in required if before.get(rel) == after.get(rel)]
    return {
        "ok": not required or not unchanged,
        "required": list(required),
        "changed": changed,
        "unchanged": unchanged,
        "before": dict(before),
        "after": dict(after),
    }


def choose_next(
    queue: Sequence[worker.Task],
    journal: Journal,
    ledger: worker.Ledger | None,
    *,
    max_attempts: int,
    artifact_verifier: Callable[[worker.Task], dict],
    verifier: Callable[[worker.Task], dict] | None = None,
) -> Decision | None:
    """Pick one bounded action from actual state, highest priority first."""
    for task in sorted(queue, key=lambda item: item.priority):
        if task.gated or task.held_reason:
            continue
        entry = journal.task(task.id)
        status = str(entry.get("status") or "pending")
        if status in {"done", "adopted", "accepted", "blocked", "needs_review"}:
            continue
        if int(entry.get("attempts") or 0) >= max_attempts and status in {"failed", "interrupted"}:
            continue
        if ledger is not None and ledger.status(task.id) == "done":
            return Decision(
                "adopt",
                task,
                "worker ledger already records this task as done",
                {"ledger_status": "done"},
            )
        if task.verify_paths and not task.require_changed_paths:
            evidence = artifact_verifier(task)
            if evidence.get("ok"):
                task_check = verifier(task) if verifier is not None else {"ok": True}
                if task_check.get("ok"):
                    combined = dict(evidence)
                    combined["task_verification"] = task_check
                    return Decision(
                        "adopt",
                        task,
                        "existing artifact passed independent verification",
                        combined,
                    )
        return Decision("dispatch", task, "highest-priority incomplete task")
    return None


def plan_actions(
    queue: Sequence[worker.Task],
    journal: Journal,
    ledger: worker.Ledger | None,
    *,
    max_attempts: int,
    artifact_verifier: Callable[[worker.Task], dict],
    verifier: Callable[[worker.Task], dict] | None = None,
) -> list[dict]:
    """Dry-run snapshot of what the manager would do, without mutating state."""
    planned: list[dict] = []
    done_ids: set[str] = set()
    for task in sorted(queue, key=lambda item: item.priority):
        entry = journal.peek(task.id)
        status = str(entry.get("status") or "pending")
        if task.gated:
            planned.append(
                {"task_id": task.id, "action": "approval_required", "reason": "owner approval gate"}
            )
            continue
        if task.held_reason:
            planned.append(
                {"task_id": task.id, "action": "held", "reason": task.held_reason}
            )
            continue
        if status in {"done", "adopted", "accepted", "blocked", "needs_review"} or task.id in done_ids:
            continue
        if int(entry.get("attempts") or 0) >= max_attempts and status in {"failed", "interrupted"}:
            planned.append({"task_id": task.id, "action": "blocked", "reason": "attempt cap reached"})
            continue
        if ledger is not None and ledger.status(task.id) == "done":
            planned.append(
                {"task_id": task.id, "action": "adopt", "reason": "worker ledger records it done"}
            )
            done_ids.add(task.id)
            continue
        if task.verify_paths and not task.require_changed_paths:
            evidence = artifact_verifier(task)
            if evidence.get("ok") and (verifier is None or verifier(task).get("ok")):
                planned.append(
                    {
                        "task_id": task.id,
                        "action": "adopt",
                        "reason": "existing artifact passed independent verification",
                    }
                )
                done_ids.add(task.id)
                continue
        reason = "next approved task"
        if task.require_changed_paths:
            reason += " (must change: " + ", ".join(task.require_changed_paths) + ")"
        elif not has_independent_check(task):
            reason += " (will end needs_review: no independent verifier)"
        planned.append({"task_id": task.id, "action": "dispatch", "reason": reason})
    return planned

def envelope_ack(gate: coordinator.Envelope, journal: Journal, *, detail: str = "") -> str:
    """Map the local checkpoint status to the ACK the hosted coordinator understands."""
    status = journal.status(gate.task_id)
    if status == "accepted":
        mapped = "done"
    else:
        mapped = status if status in {"done", "adopted", "needs_review", "blocked", "failed"} else "failed"
    return coordinator.build_ack(
        task_id=gate.task_id, nonce=gate.nonce, status=mapped, detail=detail or status
    )

def requeue_task(
    journal: Journal,
    task_id: str,
    *,
    run_id: str = "manual-requeue",
    reason: str = "",
) -> dict:
    """Reset a terminal task so the manager can re-evaluate it after a fix.

    History is preserved and the reset is recorded as a decision; verification
    is never weakened by this.
    """
    entry = journal.task(task_id)
    previous = str(entry.get("status") or "pending")
    if previous not in {"blocked", "failed", "needs_review", "interrupted"}:
        raise ManagerError(
            f"task {task_id} is {previous}; only blocked/failed/needs_review/interrupted tasks can be requeued"
        )
    previous_attempts = int(entry.get("attempts") or 0)
    validate_task_transition(previous, "pending")
    entry["status"] = "pending"
    entry["attempts"] = 0
    # The counter resets for the new cycle, but the audit trail must stay visible.
    entry["attempts_before_requeue"] = int(entry.get("attempts_before_requeue") or 0) + previous_attempts
    entry["updated_at"] = utc_now()
    entry.setdefault("history", []).append(
        {
            "run_id": run_id,
            "action": "requeue",
            "previous_status": previous,
            "attempts_before_requeue": previous_attempts,
            "reason": reason,
            "at": entry["updated_at"],
        }
    )
    journal.decide(run_id, action="requeue", task_id=task_id, reason=reason or f"was {previous}")
    journal.save()
    return {"task_id": task_id, "previous_status": previous, "status": "pending"}


def hold_task(
    journal: Journal,
    task_id: str,
    *,
    run_id: str = "manual-hold",
    reason: str = "",
) -> dict:
    """Park a task for manual review and preserve its interrupted dispatch.

    The journal history is append-only: earlier entries are never rewritten and
    the task is never marked done. A registry ``held_reason`` keeps it out of
    automatic dispatch even if it is later requeued.
    """
    entry = journal.task(task_id)
    previous = str(entry.get("status") or "pending")
    current = entry.pop("current", None)
    entry["status"] = "needs_review"
    entry["updated_at"] = utc_now()
    record = {
        "run_id": run_id,
        "finished_at": entry["updated_at"],
        "action": "hold",
        "previous_status": previous,
        "reason": reason,
    }
    if current:
        record["interrupted_dispatch"] = current
    entry.setdefault("history", []).append(record)
    journal.decide(run_id, action="hold", task_id=task_id, reason=reason)
    journal.save()
    return {"task_id": task_id, "previous_status": previous, "status": entry["status"]}

def record_task(
    journal: Journal,
    task: worker.Task,
    *,
    before_hashes: dict[str, str],
    verifier: Callable[[worker.Task], dict] = worker.run_verification,
    run_id: str = "manual-record",
    note: str = "",
    root: Path = PROJECT_ROOT,
) -> dict:
    """Record externally executed work only with real change + verifier evidence."""
    if not task.require_changed_paths:
        raise ManagerError("record requires a task with require_changed_paths")
    after = path_hashes(task.require_changed_paths, root=root)
    changes = change_summary(before_hashes, after, task.require_changed_paths)
    if not changes["ok"]:
        raise ManagerError("required files did not change: " + ", ".join(changes["unchanged"]))
    verify = verifier(task)
    if not verify.get("ok"):
        raise ManagerError("task verifier failed; refusing to record completion")
    entry = journal.task(task.id)
    entry["status"] = "done"
    entry["attempts"] = int(entry.get("attempts") or 0) + 1
    entry["updated_at"] = utc_now()
    entry.setdefault("history", []).append(
        {
            "run_id": run_id,
            "action": "record",
            "finished_at": entry["updated_at"],
            "note": note,
            "verification": verify,
            "change_detection": changes,
        }
    )
    journal.decide(
        run_id,
        action="record",
        task_id=task.id,
        reason=note or "externally executed work recorded with hash evidence",
    )
    journal.save()
    return {"task_id": task.id, "status": "done", "change_detection": changes, "verification": verify}


# ---------------------------------------------------------------------------
# Manager loop
# ---------------------------------------------------------------------------


@dataclass
class ManagerOptions:
    execute: bool = False
    selftest: bool = False
    model: str | None = None
    max_iterations: int = 8
    max_attempts: int = 2
    time_budget_s: float = 90 * 60
    task_timeout_s: float = 30 * 60
    consecutive_failure_limit: int = 2
    report: bool = False
    from_issue: bool = False
    plan_path: Path = worker.DEFAULT_PLAN
    state_dir: Path = DEFAULT_STATE_DIR
    executor_state_dir: Path = worker.DEFAULT_STATE_DIR
    repo: str = worker.DEFAULT_REPO
    issue: int = worker.DEFAULT_ISSUE


def run_manager_loop(
    *,
    queue: Sequence[worker.Task],
    journal: Journal,
    ledger: worker.Ledger | None,
    options: ManagerOptions,
    run_id: str,
    command_builder: Callable[[worker.Task], Sequence[str]],
    dispatcher: Callable[[Sequence[str], float, Path], worker.RunResult] = worker.run_opencode,
    verifier: Callable[[worker.Task], dict] = worker.run_verification,
    artifact_verifier: Callable[[worker.Task], dict] = verify_artifact,
    issue_gate: coordinator.Envelope | None = None,
    clock: Callable[[], float] = time.monotonic,
    echo: Callable[[str], None] = print,
) -> dict:
    """One bounded manager run: decide, dispatch, verify, checkpoint, repeat."""
    started = clock()
    results: list[dict] = []
    consecutive_failures = 0
    stop_reason = ""

    if issue_gate is not None:
        already = {str(item.get("nonce")) for item in journal.data.get("envelopes_processed") or []}
        if issue_gate.nonce in already:
            summary = {
                "run_id": run_id,
                "mode": "execute" if options.execute else "dry_run",
                "results": [],
                "stop_reason": "envelope nonce already processed",
            }
            journal.finish_run(run_id, summary)
            return summary
        queue = [task for task in queue if task.id == issue_gate.task_id]
        if not queue:
            summary = {
                "run_id": run_id,
                "mode": "execute" if options.execute else "dry_run",
                "results": [],
                "stop_reason": "envelope task is not in the approved queue",
            }
            journal.finish_run(run_id, summary)
            return summary

    if not options.execute:
        # A dry run must be strictly read-only: no recovery, no run record,
        # no task mutation of any kind.
        echo("  planned actions (dry run, nothing is dispatched or checkpointed):")
        for item in plan_actions(
            queue,
            journal,
            ledger,
            max_attempts=options.max_attempts,
            artifact_verifier=artifact_verifier,
            verifier=verifier,
        ):
            echo(f"    {item['task_id']}: {item['action'].upper()} - {item['reason']}")
        return {"run_id": run_id, "mode": "dry_run", "results": [], "stop_reason": "dry run"}

    recovered = journal.recover_interrupted()
    for task_id in recovered:
        echo(f"  recovered interrupted task {task_id} (will be retried, never marked done)")

    journal.begin_run(run_id, mode="execute")
    journal.data["runs"][-1]["recovered"] = recovered
    journal.save()

    for iteration in range(1, max(1, options.max_iterations) + 1):
        if (options.state_dir / "STOP").exists():
            stop_reason = "STOP file present"
            break
        if clock() - started > options.time_budget_s:
            stop_reason = "time budget exhausted"
            break
        decision = choose_next(
            queue,
            journal,
            ledger,
            max_attempts=options.max_attempts,
            artifact_verifier=artifact_verifier,
            verifier=verifier,
        )
        if decision is None:
            gated = [
                task.id
                for task in queue
                if task.gated
                and journal.status(task.id) not in {"done", "adopted", "accepted"}
            ]
            stop_reason = (
                "owner approval required: " + ", ".join(gated) if gated else "approved queue complete"
            )
            break

        journal.decide(run_id, action=decision.action, task_id=decision.task.id, reason=decision.reason)
        if decision.action == "adopt":
            journal.adopt(
                decision.task.id,
                run_id=run_id,
                reason=decision.reason,
                evidence=decision.evidence,
            )
            results.append(
                {
                    "task_id": decision.task.id,
                    "status": "adopted",
                    "reason": decision.reason,
                }
            )
            echo(f"  adopted {decision.task.id}: {decision.reason}")
            continue

        task = decision.task
        if issue_gate is not None:
            journal.data.setdefault("envelopes_processed", []).append(
                {
                    "nonce": issue_gate.nonce,
                    "task_id": issue_gate.task_id,
                    "run_id": run_id,
                    "at": utc_now(),
                }
            )
            journal.save()
            echo(f"  envelope consumed: {issue_gate.nonce[:8]}... for {task.id}")
        entry = journal.task(task.id)
        attempt = int(entry.get("attempts") or 0) + 1
        log_path = options.state_dir / "logs" / run_id / f"{task.id}-attempt{attempt}.log"
        command = list(command_builder(task))
        before = worker._git_status()
        before_hashes = path_hashes(task.require_changed_paths) if task.require_changed_paths else {}
        journal.mark_running(task.id, run_id=run_id, command=command, log=log_path)
        echo(f"  running {task.id}: {task.title} ...")
        integrity_error = ""
        try:
            run = dispatcher(command, options.task_timeout_s, log_path)
        except IntegrityIncident as exc:
            integrity_error = str(exc)
            run = worker.RunResult(exit_code=-1, output=f"IntegrityIncident: {exc}")
        except Exception as exc:  # noqa: BLE001 - recorded and bounded by caps
            run = worker.RunResult(exit_code=-1, output=f"{type(exc).__name__}: {exc}")
        after = worker._git_status()
        after_hashes = path_hashes(task.require_changed_paths) if task.require_changed_paths else {}
        changes = change_summary(before_hashes, after_hashes, task.require_changed_paths)
        verify = dict(verifier(task))
        artifact = artifact_verifier(task) if task.verify_paths else {"ok": True}
        marker_ok = not task.expect_output or task.expect_output in (run.output or "")
        verify["expected_output"] = task.expect_output or None
        verify["expected_output_found"] = marker_ok
        verify["artifact_verification_ok"] = bool(artifact.get("ok"))
        checks_ok = bool(verify.get("ok")) and bool(artifact.get("ok")) and marker_ok
        if run.exit_code != 0 or run.timed_out:
            status = "blocked" if attempt >= options.max_attempts else "failed"
        elif not changes["ok"]:
            status = "blocked" if attempt >= options.max_attempts else "failed"
        elif not has_independent_check(task):
            status = "needs_review"
        elif checks_ok:
            status = "done"
        else:
            status = "blocked" if attempt >= options.max_attempts else "failed"
        ok = status == "done"
        if ok:
            failure_kind = ""
        elif status == "needs_review":
            failure_kind = "needs_review"
        elif integrity_error:
            failure_kind = "integrity_incident"
        else:
            failure_kind = classify_failure(run, verify, marker_ok, changes)
        record = {
            "run_id": run_id,
            "finished_at": utc_now(),
            "model": options.model,
            "exit_code": run.exit_code,
            "timed_out": run.timed_out,
            "duration_s": run.duration_s,
            "log": str(log_path),
            "output_tail": _tail(run.output),
            "files_changed": worker._changed_paths(before, after),
            "verification": verify,
            "artifact_verification": artifact,
            "change_detection": changes,
            "failure_kind": failure_kind or None,
        }
        journal.record_attempt(task.id, record, status=status)
        results.append(
            {
                "task_id": task.id,
                "status": status,
                "failure_kind": failure_kind or None,
                "exit_code": run.exit_code,
                "verification_ok": bool(verify.get("ok")),
                "expected_output_found": marker_ok,
                "changes_ok": changes["ok"],
                "files_changed": record["files_changed"],
                "log": str(log_path),
            }
        )
        echo(
            f"    -> {status.upper()} (exit {run.exit_code}, verify "
            f"{'ok' if verify.get('ok') else 'failed'}, marker {'ok' if marker_ok else 'missing'}, "
            f"required files {'changed' if changes['ok'] else 'unchanged'}"
            + (f", failure {failure_kind}" if failure_kind else "")
            + ")"
        )
        if integrity_error:
            stop_reason = f"integrity incident: {integrity_error}"
            break
        if ok:
            consecutive_failures = 0
        else:
            consecutive_failures += 1
            if consecutive_failures >= options.consecutive_failure_limit:
                stop_reason = "consecutive failure limit reached"
                break
    else:
        stop_reason = "iteration cap reached"

    summary = {
        "run_id": run_id,
        "mode": "execute",
        "results": results,
        "stop_reason": stop_reason,
    }
    journal.finish_run(run_id, summary)
    return summary


def run_manager(
    options: ManagerOptions,
    *,
    clock: Callable[[], float] = time.monotonic,
    dispatcher: Callable[[Sequence[str], float, Path], worker.RunResult] = worker.run_opencode,
    verifier: Callable[[worker.Task], dict] = worker.run_verification,
    artifact_verifier: Callable[[worker.Task], dict] = verify_artifact,
    echo: Callable[[str], None] = print,
    reporter: Callable[[str, int, str], str] = worker.post_issue_report,
) -> dict:
    """Set up the bounded run (lock, preflight, journal) and execute the loop."""
    lock_dir = options.state_dir if options.selftest else options.executor_state_dir
    lock = worker.acquire_lock(lock_dir)
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:6]
    journal = Journal.load(options.state_dir / "journal.json")
    ledger = worker.Ledger.load(options.executor_state_dir / "ledger.json")
    try:
        if not options.plan_path.is_file():
            raise ManagerError(f"plan file not found: {options.plan_path}")
        plan_hash = worker._sha256(options.plan_path)
        journal.data["plan"] = {"path": str(options.plan_path), "sha256": plan_hash}

        opencode_bin = worker._find_opencode()
        available = worker.list_opencode_models(opencode_bin)
        model = worker.resolve_model(options.model, available)
        worker.verify_model_ready(model)
        options.model = model

        queue = SELFTEST_TASKS if options.selftest else worker.APPROVED_QUEUE
        gate: coordinator.Envelope | None = None
        if options.from_issue:
            comments = worker.fetch_issue_comments(options.repo, options.issue)
            processed = {
                str(item.get("nonce")) for item in journal.data.get("envelopes_processed") or []
            }
            selection = coordinator.select_envelope(
                comments,
                approved_ids={task.id for task in queue},
                now=datetime.now(timezone.utc),
                processed_nonces=processed,
            )
            if selection.envelope is None:
                raise ManagerError(f"no valid coordinator envelope: {selection.reason}")
            gate = selection.envelope
            echo(f"  envelope: {gate.task_id} nonce {gate.nonce[:8]}... (valid)")
        echo(f"manager run {run_id}")
        echo(f"  plan:    {options.plan_path} (sha256 {plan_hash[:12]}...)")
        echo(f"  model:   {model}")
        echo(f"  agent:   {worker.AGENT_ID}")
        echo(f"  journal: {options.state_dir / 'journal.json'}")
        echo(f"  queue:   {', '.join(task.id for task in queue)}")
        echo(f"  mode:    {'EXECUTE' if options.execute else 'DRY RUN'}")

        summary = run_manager_loop(
            queue=queue,
            journal=journal,
            ledger=ledger,
            options=options,
            run_id=run_id,
            command_builder=lambda task: worker.build_opencode_command(
                opencode_bin, model=model, task=task, plan_path=options.plan_path, run_id=run_id
            ),
            dispatcher=dispatcher,
            verifier=verifier,
            artifact_verifier=artifact_verifier,
            issue_gate=gate,
            clock=clock,
            echo=echo,
        )
        echo(f"  stop: {summary.get('stop_reason') or '(none)'}")

        if options.report:
            lines = [
                f"{MANAGER_PREFIX} autopilot run `{run_id}` finished.",
                "",
                f"- model: `{model}`",
                f"- stop reason: {summary.get('stop_reason') or 'queue complete'}",
            ]
            for item in summary.get("results") or []:
                lines.append(f"- `{item['task_id']}`: **{item['status']}**")
            if gate is not None:
                lines += ["", envelope_ack(gate, journal, detail=summary.get("stop_reason") or "")]
            lines += [
                "",
                f"Journal: `{options.state_dir / 'journal.json'}`",
                "Nothing was published, committed or pushed.",
            ]
            try:
                url = reporter(options.repo, options.issue, "\n".join(lines))
                echo(f"  report: {url}")
            except worker.WorkerError as exc:
                echo(f"  report failed: {exc}")
        return summary
    finally:
        lock.release()


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _print_status(state_dir: Path) -> int:
    journal = Journal.load(state_dir / "journal.json")
    tasks = journal.data.get("tasks") or {}
    print(f"Journal: {state_dir / 'journal.json'}")
    plan = journal.data.get("plan") or {}
    if plan:
        print(f"Plan: {plan.get('path')} (sha256 {str(plan.get('sha256'))[:12]}...)")
    if not tasks:
        print("No task checkpoints yet.")
    for task_id, entry in sorted(tasks.items()):
        requeued = int(entry.get("attempts_before_requeue") or 0)
        print(
            f"  {task_id}: {entry.get('status')} | attempts {entry.get('attempts', 0)}"
            + (f" ({requeued} before requeue)" if requeued else "")
        )
    decisions = journal.data.get("decisions") or []
    if decisions:
        print(f"Decisions: {len(decisions)} (last: {decisions[-1].get('action')} {decisions[-1].get('task_id')})")
    runs = journal.data.get("runs") or []
    if runs:
        last = runs[-1]
        print(f"Last run: {last.get('run_id')} | {last.get('mode')} | stop {last.get('stop_reason')}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Foreground autopilot manager (dry run by default).",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--repo", default=worker.DEFAULT_REPO)
    parser.add_argument("--issue", type=int, default=worker.DEFAULT_ISSUE)
    sub = parser.add_subparsers(dest="command", required=True)

    p_run = sub.add_parser("run", help="run or dry-run the manager loop")
    p_run.add_argument("--plan", default=str(worker.DEFAULT_PLAN))
    p_run.add_argument("--state-dir", default=None, help="ignored journal/lock folder")
    p_run.add_argument("--executor-state-dir", default=str(worker.DEFAULT_STATE_DIR))
    p_run.add_argument("--model", default=os.environ.get("CLIPAGENT_WORKER_MODEL") or None)
    p_run.add_argument("--max-iterations", type=int, default=8)
    p_run.add_argument("--max-attempts", type=int, default=2)
    p_run.add_argument("--time-budget-minutes", type=float, default=90.0)
    p_run.add_argument("--task-timeout-minutes", type=float, default=30.0)
    p_run.add_argument("--consecutive-failure-limit", type=int, default=2)
    p_run.add_argument("--execute", action="store_true", help="actually dispatch OpenCode jobs")
    p_run.add_argument("--selftest", action="store_true", help="use the harmless two-step selftest queue")
    p_run.add_argument(
        "--from-issue",
        action="store_true",
        help="only dispatch the task named by one valid COORDINATOR-TASK envelope",
    )
    p_run.add_argument("--report", action="store_true", help="post the run summary to the issue")
    p_run.set_defaults(func=_cmd_run)

    p_status = sub.add_parser("status", help="show the manager journal")
    p_status.add_argument("--state-dir", default=str(DEFAULT_STATE_DIR))
    p_status.set_defaults(func=_cmd_status)

    p_requeue = sub.add_parser("requeue", help="reset a blocked/failed/needs_review task to pending")
    p_requeue.add_argument("--task", required=True)
    p_requeue.add_argument("--state-dir", default=str(DEFAULT_STATE_DIR))
    p_requeue.add_argument("--reason", default="")
    p_requeue.set_defaults(func=_cmd_requeue)

    p_record = sub.add_parser("record", help="record externally executed work with change + verifier evidence")
    p_record.add_argument("--task", required=True)
    p_record.add_argument("--before-hashes", required=True, help="JSON file mapping path -> sha256 before execution")
    p_record.add_argument("--state-dir", default=str(DEFAULT_STATE_DIR))
    p_record.add_argument("--note", default="")
    p_record.set_defaults(func=_cmd_record)

    p_tasks = sub.add_parser("tasks", help="list approved queue task ids")
    p_tasks.set_defaults(func=_cmd_tasks)
    return parser


def _cmd_run(args: argparse.Namespace) -> int:
    state_dir = Path(args.state_dir).resolve() if args.state_dir else (
        DEFAULT_STATE_DIR / "selftest" if args.selftest else DEFAULT_STATE_DIR
    )
    options = ManagerOptions(
        execute=bool(args.execute),
        selftest=bool(args.selftest),
        model=args.model,
        max_iterations=max(1, int(args.max_iterations)),
        max_attempts=max(1, int(args.max_attempts)),
        time_budget_s=max(60.0, float(args.time_budget_minutes) * 60.0),
        task_timeout_s=max(60.0, float(args.task_timeout_minutes) * 60.0),
        consecutive_failure_limit=max(1, int(args.consecutive_failure_limit)),
        report=bool(args.report),
        from_issue=bool(args.from_issue),
        plan_path=Path(args.plan).resolve(),
        state_dir=state_dir,
        executor_state_dir=Path(args.executor_state_dir).resolve(),
        repo=args.repo,
        issue=args.issue,
    )
    try:
        summary = run_manager(options)
    except worker.WorkerBusyError as exc:
        print(f"BLOCKED: {exc}", file=sys.stderr)
        return 2
    except (worker.WorkerError, ManagerError) as exc:
        print(f"BLOCKED: {exc}", file=sys.stderr)
        return 1
    results = summary.get("results") or []
    if summary.get("mode") == "dry_run":
        return 0
    return 0 if all(item.get("status") in {"done", "adopted"} for item in results) else 1


def _cmd_status(args: argparse.Namespace) -> int:
    return _print_status(Path(args.state_dir).resolve())


def _cmd_requeue(args: argparse.Namespace) -> int:
    journal = Journal.load(Path(args.state_dir).resolve() / "journal.json")
    try:
        result = requeue_task(journal, args.task, reason=args.reason)
    except ManagerError as exc:
        print(f"BLOCKED: {exc}", file=sys.stderr)
        return 1
    print(f"{result['task_id']}: {result['previous_status']} -> {result['status']}")
    return 0


def _cmd_record(args: argparse.Namespace) -> int:
    task = worker.ALL_TASKS.get(args.task)
    if task is None:
        print(f"BLOCKED: unknown task id {args.task}", file=sys.stderr)
        return 1
    try:
        before = json.loads(Path(args.before_hashes).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"BLOCKED: unreadable before-hashes file: {exc}", file=sys.stderr)
        return 1
    journal = Journal.load(Path(args.state_dir).resolve() / "journal.json")
    try:
        result = record_task(journal, task, before_hashes=before, note=args.note)
    except ManagerError as exc:
        print(f"BLOCKED: {exc}", file=sys.stderr)
        return 1
    print(f"{result['task_id']}: recorded done")
    for rel in result["change_detection"]["changed"]:
        print(f"  changed: {rel}")
    return 0


def _cmd_tasks(_args: argparse.Namespace) -> int:
    for task in worker.APPROVED_QUEUE:
        print(f"{task.id}: {task.title}")
    for task in SELFTEST_TASKS:
        print(f"{task.id}: {task.title} (selftest)")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
