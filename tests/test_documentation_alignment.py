"""Protects against documentation drifting away from the live code."""

from __future__ import annotations

import re
from pathlib import Path

from bridge import manager, worker
from clipagent import quality_assessment

ROOT = Path(__file__).resolve().parent.parent
README = (ROOT / "README.md").read_text(encoding="utf-8")
BRIDGE_README = (ROOT / "bridge" / "README.md").read_text(encoding="utf-8")
AUTOPILOT = (ROOT / "bridge" / "AUTOPILOT.md").read_text(encoding="utf-8")
PLAN = (ROOT / "AUTOMATION_PLAN.md").read_text(encoding="utf-8")
ALL_DOCS = "\n".join((README, BRIDGE_README, AUTOPILOT, PLAN))


def _flags(parser) -> set[str]:
    found: set[str] = set()

    def walk(current) -> None:
        for action in current._actions:
            found.update(action.option_strings)
            choices = getattr(action, "choices", None)
            if choices:
                for sub in choices.values():
                    walk(sub)

    walk(parser)
    return found


def test_documented_manager_flags_exist_in_the_parser():
    flags = _flags(manager.build_parser())
    for flag in ("--execute", "--max-iterations", "--time-budget-minutes", "--from-issue"):
        assert flag in flags, flag
        assert flag in README + BRIDGE_README, flag


def test_documented_worker_flag_exists_in_the_parser():
    assert "--execute-approved-queue" in _flags(worker.build_parser())
    assert "--execute-approved-queue" in BRIDGE_README


def test_journal_states_documented_match_manager_usage():
    source = (ROOT / "bridge" / "manager.py").read_text(encoding="utf-8")
    for state in ("pending", "running", "interrupted", "failed", "blocked", "needs_review", "done", "adopted"):
        assert f'"{state}"' in source, state
        assert state in ALL_DOCS, state
    assert "attempts_before_requeue" in source
    assert "attempts_before_requeue" in BRIDGE_README


def test_quality_decision_vocabulary_matches_code():
    source = (ROOT / "clipagent" / "quality_assessment.py").read_text(encoding="utf-8")
    for decision in ("READY_FOR_HUMAN_REVIEW", "REVISE", "REJECT"):
        assert decision in source
        assert decision in README
    assert "NOT_ASSESSED" in README
    assert quality_assessment.is_release_ready("REVISE") is False
    assert quality_assessment.is_release_ready("READY_FOR_HUMAN_REVIEW") is True


def test_routing_is_documented_as_plan_only_and_not_implemented():
    assert not (ROOT / "clipagent" / "routing.py").exists()
    assert "PLAN ONLY" in README or "Plan only" in README
    assert "PLAN ONLY" in PLAN or "PLAN ONLY" in AUTOPILOT
    assert worker.resolve_model(None, ["opencode/subq-savant-1.4-free", "ollama/qwen2.5:0.5b"]) == "ollama/qwen2.5:0.5b"


def test_stt_docs_match_the_uninstalled_state():
    assert not (ROOT / "models").exists()
    assert "no bundled speech-to-text" in README.lower()
    assert "no engine or model installed or downloaded" in PLAN.lower()


def test_docs_do_not_promise_background_or_cloud_execution():
    text = ALL_DOCS.lower()
    assert "stops when" in text
    for forbidden in ("runs in the background", "cloud execution is active", "always-on manager is deployed"):
        assert forbidden not in text


def test_readme_has_no_hardcoded_stale_test_count():
    assert not re.search(r"suite \(\d+ tests\)", README)


def test_documented_automation_paths_exist():
    for rel in (
        "bridge/manager.py",
        "bridge/worker.py",
        "bridge/coordinator.py",
        "bridge/AUTOPILOT.md",
        ".github/workflows/manager-coordinator.yml",
    ):
        assert (ROOT / rel).is_file(), rel
    assert "bridge/manager.py" in README
