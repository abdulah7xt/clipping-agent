#!/usr/bin/env python
"""Hosted-coordinator contract for the clipping-agent autopilot.

The hosted side (a GitHub Actions workflow, if the owner ever approves deploying
it) only announces a STRUCTURED, ALLOWLISTED task id. The local executor
validates that envelope against local policy before doing anything. GitHub
comment text is never used as a prompt or shell command.

Contract
  Envelope comment line:
    COORDINATOR-TASK: {"contract": "...", "task_id": "FG-SAMPLE-02",
                       "nonce": "...", "run_id": "...",
                       "issued_at": "...", "expires_at": "..."}
  Result comment line:
    COORDINATOR-ACK: {"contract": "...", "task_id": "...", "nonce": "...",
                      "status": "done|adopted|needs_review|blocked|failed",
                      "at": "..."}

Safety properties
  * fixed allowlist: an envelope can only name a task that already exists in
    the local approved queue;
  * no arguments beyond the task id are accepted, so there is no injection path;
  * envelopes expire (stale-task expiry) and each nonce runs once
    (idempotency);
  * at most one unexpired envelope may be active; two is treated as ambiguous
    and blocks the local executor;
  * no signature is possible without a stored secret, which has not been
    approved: authenticity is bounded by GitHub issue write access plus the
    local allowlist. A forged envelope could reorder approved tasks but can
    never inject a command or prompt.

Commands
  plan                 read the issue and print the next coordinator decision
  post                 same, but post the announcement (requires --post)
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterable, Sequence

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

CONTRACT = "clipping-agent/coordinator-task/v1"
ENVELOPE_PREFIX = "COORDINATOR-TASK: "
ACK_PREFIX = "COORDINATOR-ACK: "
DEFAULT_TTL_MINUTES = 60
MAX_CLOCK_SKEW_SECONDS = 300
TERMINAL_ACK_STATUSES = {"done", "adopted", "needs_review", "blocked"}
MAX_FAILED_ATTEMPTS = 2
MAX_ANNOUNCEMENTS = 2

DEFAULT_APPROVED_TASKS: tuple[str, ...] = (
    "FG-SAMPLE-01",
    "FG-SAMPLE-02",
    "PHASE3-GATES",
    "STT-VARIATION-AUDIT",
)


class ContractError(ValueError):
    """Raised for a malformed envelope/ack."""


def parse_time(value: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError as exc:
        raise ContractError(f"invalid timestamp {value!r}") from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def format_time(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


@dataclass(frozen=True)
class Envelope:
    task_id: str
    nonce: str
    run_id: str
    issued_at: str
    expires_at: str
    comment_id: str = ""

    def to_payload(self) -> dict:
        return {
            "contract": CONTRACT,
            "task_id": self.task_id,
            "nonce": self.nonce,
            "run_id": self.run_id,
            "issued_at": self.issued_at,
            "expires_at": self.expires_at,
        }

    def to_line(self) -> str:
        return ENVELOPE_PREFIX + json.dumps(self.to_payload(), ensure_ascii=False, sort_keys=True)


@dataclass(frozen=True)
class Ack:
    task_id: str
    nonce: str
    status: str
    at: str
    comment_id: str = ""


@dataclass(frozen=True)
class EnvelopeSelection:
    envelope: Envelope | None
    reason: str
    ambiguous: bool = False


def _payload_from_body(body: str, prefix: str) -> dict | None:
    for line in str(body or "").splitlines():
        line = line.strip()
        if not line.startswith(prefix):
            continue
        raw = line[len(prefix):].strip()
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if isinstance(payload, dict):
            return payload
    return None


def parse_envelopes(comments: Iterable[dict]) -> list[Envelope]:
    envelopes: list[Envelope] = []
    for comment in comments:
        payload = _payload_from_body(comment.get("body") or "", ENVELOPE_PREFIX)
        if not payload or payload.get("contract") != CONTRACT:
            continue
        try:
            envelopes.append(
                Envelope(
                    task_id=str(payload["task_id"]),
                    nonce=str(payload["nonce"]),
                    run_id=str(payload["run_id"]),
                    issued_at=str(payload["issued_at"]),
                    expires_at=str(payload["expires_at"]),
                    comment_id=str(comment.get("id") or ""),
                )
            )
        except KeyError:
            continue
    return envelopes


def parse_acks(comments: Iterable[dict]) -> list[Ack]:
    acks: list[Ack] = []
    for comment in comments:
        payload = _payload_from_body(comment.get("body") or "", ACK_PREFIX)
        if not payload or payload.get("contract") != CONTRACT:
            continue
        try:
            acks.append(
                Ack(
                    task_id=str(payload["task_id"]),
                    nonce=str(payload["nonce"]),
                    status=str(payload["status"]),
                    at=str(payload.get("at") or ""),
                    comment_id=str(comment.get("id") or ""),
                )
            )
        except KeyError:
            continue
    return acks


def validate_envelope(
    envelope: Envelope,
    *,
    approved_ids: set[str],
    now: datetime,
    processed_nonces: set[str] | None = None,
) -> tuple[bool, str]:
    if envelope.task_id not in approved_ids:
        return False, f"task {envelope.task_id!r} is not in the local approved queue"
    if not envelope.nonce:
        return False, "missing nonce"
    if processed_nonces and envelope.nonce in processed_nonces:
        return False, "nonce was already processed (duplicate)"
    try:
        issued = parse_time(envelope.issued_at)
        expires = parse_time(envelope.expires_at)
    except ContractError as exc:
        return False, str(exc)
    if expires <= issued:
        return False, "expires_at must be after issued_at"
    if issued > now + timedelta(seconds=MAX_CLOCK_SKEW_SECONDS):
        return False, "issued_at is in the future beyond the allowed clock skew"
    if now > expires:
        return False, "envelope expired"
    return True, "valid"


def select_envelope(
    comments: Iterable[dict],
    *,
    approved_ids: set[str],
    now: datetime,
    processed_nonces: set[str] | None = None,
) -> EnvelopeSelection:
    valid: list[Envelope] = []
    reasons: list[str] = []
    for envelope in parse_envelopes(comments):
        ok, reason = validate_envelope(
            envelope, approved_ids=approved_ids, now=now, processed_nonces=processed_nonces
        )
        if ok:
            valid.append(envelope)
        else:
            reasons.append(f"{envelope.task_id}: {reason}")
    if not valid:
        return EnvelopeSelection(None, "; ".join(reasons) or "no coordinator envelope found")
    unique_nonces = {item.nonce for item in valid}
    if len(unique_nonces) > 1:
        return EnvelopeSelection(None, f"{len(unique_nonces)} unexpired envelopes active (ambiguous)", True)
    return EnvelopeSelection(valid[0], "valid")


def plan_next(
    comments: Iterable[dict],
    *,
    now: datetime,
    approved_order: Sequence[str] = DEFAULT_APPROVED_TASKS,
    processed_nonces: set[str] | None = None,
    ttl_minutes: int = DEFAULT_TTL_MINUTES,
) -> dict:
    """Return the next coordinator action from issue comments alone."""
    comments = list(comments)
    approved_ids = set(approved_order)
    acks = parse_acks(comments)
    acked_nonces = {ack.nonce for ack in acks}
    active = select_envelope(
        comments, approved_ids=approved_ids, now=now, processed_nonces=processed_nonces
    )
    if active.envelope is not None and active.envelope.nonce not in acked_nonces:
        return {"action": "wait", "reason": "an unexpired envelope is awaiting a local result", "envelope": active.envelope}
    if active.ambiguous:
        return {"action": "blocked", "reason": active.reason}

    terminal = {ack.task_id for ack in acks if ack.status in TERMINAL_ACK_STATUSES}
    failed_counts: dict[str, int] = {}
    for ack in acks:
        if ack.status == "failed":
            failed_counts[ack.task_id] = failed_counts.get(ack.task_id, 0) + 1
    blocked = {task_id for task_id, count in failed_counts.items() if count >= MAX_FAILED_ATTEMPTS}
    announced_counts: dict[str, int] = {}
    for envelope in parse_envelopes(comments):
        announced_counts[envelope.task_id] = announced_counts.get(envelope.task_id, 0) + 1
    exhausted = {
        task_id for task_id, count in announced_counts.items() if count >= MAX_ANNOUNCEMENTS
    }
    for task_id in approved_order:
        if task_id in terminal or task_id in blocked or task_id in exhausted:
            continue
        issued = now
        envelope = Envelope(
            task_id=task_id,
            nonce=uuid.uuid4().hex,
            run_id=now.strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:6],
            issued_at=format_time(issued),
            expires_at=format_time(issued + timedelta(minutes=ttl_minutes)),
        )
        return {"action": "announce", "reason": "next allowlisted task", "envelope": envelope}
    return {"action": "complete", "reason": "no runnable allowlisted task remains"}


def build_announcement(envelope: Envelope) -> str:
    return "\n".join(
        [
            "[ONLINE MANAGER] Coordinator task announcement",
            "",
            f"TASK-ID: {envelope.task_id}",
            envelope.to_line(),
            "",
            "This announces an allowlisted task id only. The local executor validates",
            "the envelope against local policy; this comment is never executed as a",
            "prompt or shell command.",
        ]
    )


def build_ack(
    *, task_id: str, nonce: str, status: str, at: datetime | None = None, detail: str = ""
) -> str:
    payload = {
        "contract": CONTRACT,
        "task_id": task_id,
        "nonce": nonce,
        "status": status,
        "at": format_time(at or datetime.now(timezone.utc)),
        "detail": detail,
    }
    return (
        "[OPENCODE / WORKER] Coordinator result\n"
        + ACK_PREFIX
        + json.dumps(payload, ensure_ascii=False, sort_keys=True)
    )


# ---------------------------------------------------------------------------
# Transports (read/post issue comments)
# ---------------------------------------------------------------------------


def _gh(*args: str) -> str:
    proc = subprocess.run(
        ["gh", *args],
        cwd=str(PROJECT_ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"gh failed: {(proc.stderr or proc.stdout).strip()[:400]}")
    return proc.stdout


class GhTransport:
    def list_comments(self, repo: str, issue: int) -> list[dict]:
        raw = _gh("api", f"repos/{repo}/issues/{issue}/comments", "--paginate")
        return json.loads(raw or "[]")

    def post_comment(self, repo: str, issue: int, body: str) -> str:
        proc = subprocess.run(
            ["gh", "issue", "comment", str(issue), "--repo", repo, "--body-file", "-"],
            cwd=str(PROJECT_ROOT),
            input=body,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=120,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"gh comment failed: {(proc.stderr or proc.stdout).strip()[:400]}")
        return (proc.stdout or "").strip()


class TokenTransport:
    """Minimal REST transport for the GitHub-hosted workflow (uses github.token)."""

    def __init__(self, token: str, api_url: str = "https://api.github.com"):
        if not token:
            raise RuntimeError("GITHUB_TOKEN is not set")
        self.token = token
        self.api_url = api_url.rstrip("/")

    def _request(self, method: str, url: str, payload: dict | None = None) -> object:
        import urllib.request

        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        request = urllib.request.Request(url, data=data, method=method)
        request.add_header("Accept", "application/vnd.github+json")
        request.add_header("Authorization", f"Bearer {self.token}")
        request.add_header("X-GitHub-Api-Version", "2022-11-28")
        if data is not None:
            request.add_header("Content-Type", "application/json")
        with urllib.request.urlopen(request, timeout=60) as response:
            return json.loads(response.read().decode("utf-8") or "null")

    def list_comments(self, repo: str, issue: int) -> list[dict]:
        return list(self._request("GET", f"{self.api_url}/repos/{repo}/issues/{issue}/comments?per_page=100") or [])

    def post_comment(self, repo: str, issue: int, body: str) -> str:
        data = self._request("POST", f"{self.api_url}/repos/{repo}/issues/{issue}/comments", {"body": body})
        return str((data or {}).get("html_url") or "")


def make_transport(kind: str):
    if kind == "gh":
        return GhTransport()
    if kind == "token":
        return TokenTransport(os.environ.get("GITHUB_TOKEN", ""))
    if os.environ.get("GITHUB_TOKEN"):
        return TokenTransport(os.environ["GITHUB_TOKEN"])
    return GhTransport()


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Hosted-coordinator contract (draft; nothing is deployed).")
    parser.add_argument("command", choices=["plan", "post"])
    parser.add_argument("--repo", default="abdulah7xt/clipping-agent")
    parser.add_argument("--issue", type=int, default=1)
    parser.add_argument("--transport", choices=["auto", "gh", "token"], default="auto")
    parser.add_argument("--post", action="store_true", help="actually post the announcement")
    parser.add_argument("--ttl-minutes", type=int, default=DEFAULT_TTL_MINUTES)
    args = parser.parse_args(argv)

    transport = make_transport(args.transport)
    comments = transport.list_comments(args.repo, args.issue)
    decision = plan_next(comments, now=datetime.now(timezone.utc), ttl_minutes=args.ttl_minutes)
    envelope = decision.get("envelope")
    print(f"action: {decision['action']} ({decision['reason']})")
    if envelope is None:
        return 0
    body = build_announcement(envelope)
    print(body)
    if args.command == "post" and args.post:
        url = transport.post_comment(args.repo, args.issue, body)
        print(f"posted: {url}")
    elif args.command == "post":
        print("not posted: pass --post (deployment is not approved)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
