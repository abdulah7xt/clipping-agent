"""Tests for the hosted-coordinator contract and its local workflow draft."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import yaml

from bridge import coordinator

PROJECT_ROOT = Path(__file__).resolve().parent.parent
WORKFLOW = PROJECT_ROOT / ".github" / "workflows" / "manager-coordinator.yml"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _envelope_comment(task_id: str = "FG-SAMPLE-02", nonce: str = "n1", *, issued=None, expires=None) -> dict:
    now = _now()
    payload = {
        "contract": coordinator.CONTRACT,
        "task_id": task_id,
        "nonce": nonce,
        "run_id": "run-1",
        "issued_at": coordinator.format_time(issued or now),
        "expires_at": coordinator.format_time(expires or now + timedelta(minutes=30)),
    }
    return {"id": f"c-{nonce}", "body": "manager\n" + coordinator.ENVELOPE_PREFIX + json.dumps(payload)}


def _ack_comment(task_id: str = "FG-SAMPLE-02", nonce: str = "n1", status: str = "done") -> dict:
    payload = {
        "contract": coordinator.CONTRACT,
        "task_id": task_id,
        "nonce": nonce,
        "status": status,
        "at": coordinator.format_time(_now()),
    }
    return {"id": f"a-{nonce}", "body": "worker\n" + coordinator.ACK_PREFIX + json.dumps(payload)}


def _approved() -> set[str]:
    return {"FG-SAMPLE-01", "FG-SAMPLE-02", "PHASE3-GATES", "STT-VARIATION-AUDIT"}


# ---------------------------------------------------------------------------
# envelope parsing and validation
# ---------------------------------------------------------------------------


def test_parse_and_validate_envelope():
    envelopes = coordinator.parse_envelopes([_envelope_comment()])
    assert len(envelopes) == 1
    ok, reason = coordinator.validate_envelope(
        envelopes[0], approved_ids=_approved(), now=_now(), processed_nonces=set()
    )
    assert ok, reason


def test_validate_rejects_unknown_task():
    envelope = coordinator.parse_envelopes([_envelope_comment(task_id="HACK-99")])[0]
    ok, reason = coordinator.validate_envelope(envelope, approved_ids=_approved(), now=_now())
    assert not ok
    assert "not in the local approved queue" in reason


def test_validate_rejects_expired_and_future_envelopes():
    now = _now()
    expired = coordinator.parse_envelopes(
        [_envelope_comment(issued=now - timedelta(hours=2), expires=now - timedelta(hours=1))]
    )[0]
    future = coordinator.parse_envelopes(
        [_envelope_comment(issued=now + timedelta(hours=1), expires=now + timedelta(hours=2))]
    )[0]
    assert coordinator.validate_envelope(expired, approved_ids=_approved(), now=now)[0] is False
    assert coordinator.validate_envelope(future, approved_ids=_approved(), now=now)[0] is False


def test_validate_rejects_reused_nonce():
    envelope = coordinator.parse_envelopes([_envelope_comment(nonce="n1")])[0]
    ok, reason = coordinator.validate_envelope(
        envelope, approved_ids=_approved(), now=_now(), processed_nonces={"n1"}
    )
    assert not ok
    assert "already processed" in reason


def test_select_treats_two_active_envelopes_as_ambiguous():
    comments = [_envelope_comment(nonce="n1"), _envelope_comment(nonce="n2")]
    selection = coordinator.select_envelope(comments, approved_ids=_approved(), now=_now())
    assert selection.envelope is None
    assert selection.ambiguous is True


def test_select_ignores_invalid_and_returns_valid_one():
    now = _now()
    comments = [
        _envelope_comment(task_id="HACK-99", nonce="bad"),
        _envelope_comment(nonce="good"),
    ]
    selection = coordinator.select_envelope(comments, approved_ids=_approved(), now=now)
    assert selection.envelope is not None
    assert selection.envelope.nonce == "good"


# ---------------------------------------------------------------------------
# coordinator planning: idempotency and next-task selection
# ---------------------------------------------------------------------------


def test_plan_announces_highest_priority_task_when_idle():
    decision = coordinator.plan_next([], now=_now())
    assert decision["action"] == "announce"
    assert decision["envelope"].task_id == "FG-SAMPLE-01"


def test_plan_waits_while_an_envelope_is_unacknowledged():
    decision = coordinator.plan_next([_envelope_comment(nonce="active")], now=_now())
    assert decision["action"] == "wait"


def test_plan_moves_on_after_acknowledged_task():
    comments = [_envelope_comment(task_id="FG-SAMPLE-01", nonce="n1"), _ack_comment("FG-SAMPLE-01", "n1", "done")]
    decision = coordinator.plan_next(comments, now=_now())
    assert decision["action"] == "announce"
    assert decision["envelope"].task_id == "FG-SAMPLE-02"


def test_plan_completes_when_all_tasks_terminal():
    comments = [
        _ack_comment(task_id, f"n-{task_id}", "done")
        for task_id in ("FG-SAMPLE-01", "FG-SAMPLE-02", "PHASE3-GATES", "STT-VARIATION-AUDIT")
    ]
    decision = coordinator.plan_next(comments, now=_now())
    assert decision["action"] == "complete"


def test_plan_skips_task_after_repeated_failures():
    comments = [
        _ack_comment("FG-SAMPLE-01", "n1", "failed"),
        _ack_comment("FG-SAMPLE-01", "n2", "failed"),
    ]
    decision = coordinator.plan_next(comments, now=_now())
    assert decision["envelope"].task_id == "FG-SAMPLE-02"


def test_plan_skips_task_after_repeated_unacknowledged_announcements():
    now = _now()
    comments = [
        _envelope_comment(task_id="FG-SAMPLE-01", nonce="e1", issued=now - timedelta(hours=3), expires=now - timedelta(hours=2)),
        _envelope_comment(task_id="FG-SAMPLE-01", nonce="e2", issued=now - timedelta(hours=2), expires=now - timedelta(hours=1)),
    ]
    decision = coordinator.plan_next(comments, now=now)
    assert decision["action"] == "announce"
    assert decision["envelope"].task_id == "FG-SAMPLE-02"


def test_announcement_round_trips_into_local_validation():
    decision = coordinator.plan_next([], now=_now())
    body = coordinator.build_announcement(decision["envelope"])
    selection = coordinator.select_envelope(
        [{"id": "posted", "body": body}], approved_ids=_approved(), now=_now()
    )
    assert selection.envelope is not None
    assert selection.envelope.task_id == decision["envelope"].task_id


def test_envelope_payload_carries_no_prompt_or_arguments():
    envelope = coordinator.plan_next([], now=_now())["envelope"]
    payload = envelope.to_payload()
    assert set(payload) == {"contract", "task_id", "nonce", "run_id", "issued_at", "expires_at"}


def test_full_contract_round_trip_with_manager(tmp_path):
    """Coordinator announces -> manager validates/runs -> ACK -> coordinator moves on."""
    from bridge import manager, worker

    now = _now()
    decision = coordinator.plan_next([], now=now)
    envelope = decision["envelope"]
    announcement = {"id": "announce-1", "body": coordinator.build_announcement(envelope)}
    selection = coordinator.select_envelope([announcement], approved_ids=_approved(), now=now)
    assert selection.envelope is not None

    task = next(item for item in worker.APPROVED_QUEUE if item.id == selection.envelope.task_id)
    journal = manager.Journal.load(tmp_path / "journal.json")
    manager.run_manager_loop(
        queue=[task],
        journal=journal,
        ledger=None,
        options=manager.ManagerOptions(
            execute=True,
            state_dir=tmp_path,
            plan_path=PROJECT_ROOT / "AUTOMATION_PLAN.md",
        ),
        run_id="contract-run",
        command_builder=lambda item: ["fake-opencode", item.id],
        dispatcher=lambda command, timeout, log: worker.RunResult(exit_code=0, output="ran", duration_s=0.1),
        verifier=lambda item: {"ok": True},
        artifact_verifier=lambda item: {"ok": True},
        issue_gate=selection.envelope,
        clock=lambda: 0.0,
        echo=lambda _line: None,
    )
    ack = {"id": "ack-1", "body": manager.envelope_ack(selection.envelope, journal, detail="done")}
    follow_up = coordinator.plan_next(
        [announcement, ack], now=now + timedelta(minutes=1)
    )
    assert follow_up["action"] == "announce"
    assert follow_up["envelope"].task_id == "FG-SAMPLE-02"


# ---------------------------------------------------------------------------
# workflow draft: static safety checks (not deployed)
# ---------------------------------------------------------------------------


def _workflow() -> tuple[str, dict]:
    raw = WORKFLOW.read_text(encoding="utf-8")
    return raw, yaml.safe_load(raw)


def test_workflow_draft_exists_and_is_not_triggered_by_comments():
    raw, doc = _workflow()
    triggers = doc.get("on") or doc.get(True)
    assert set(triggers) == {"workflow_dispatch", "schedule"}
    assert "issue_comment" not in raw
    assert "pull_request_target" not in raw


def test_workflow_draft_has_minimum_permissions_and_no_secrets():
    raw, doc = _workflow()
    assert doc["permissions"] == {"contents": "read", "issues": "write"}
    assert "secrets." not in raw
    assert "github.event" not in raw


def test_workflow_draft_is_bounded_and_serialized():
    _, doc = _workflow()
    job = doc["jobs"]["coordinate"]
    assert job["timeout-minutes"] <= 10
    assert doc["concurrency"]["group"]
    assert doc["concurrency"]["cancel-in-progress"] is False
    commands = " ".join(step.get("run", "") for step in job["steps"])
    assert "bridge/coordinator.py" in commands


def test_workflow_draft_uses_conservative_cadence_and_sha_pins():
    _, doc = _workflow()
    triggers = doc.get("on") or doc.get(True)
    assert triggers["schedule"][0]["cron"] == "0 */6 * * *"
    for step in doc["jobs"]["coordinate"]["steps"]:
        if "uses" in step:
            ref = step["uses"].split("@", 1)[1]
            assert len(ref) == 40
            assert all(char in "0123456789abcdef" for char in ref)
