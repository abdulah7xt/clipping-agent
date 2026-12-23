"""Tests for the project-local localdev agent profile."""

from __future__ import annotations

from pathlib import Path

import yaml

from bridge.permissions import check_exact_allow, parse_rules

ROOT = Path(__file__).resolve().parent.parent
AGENT = ROOT / ".opencode" / "agents" / "localdev.md"
PYTEST = r"C:\Users\HP\clipping-agent\.venv\Scripts\python.exe -m pytest tests/test_worker.py -q"


def _frontmatter() -> dict:
    text = AGENT.read_text(encoding="utf-8")
    assert text.startswith("---\n")
    block = text.split("---", 2)[1]
    return yaml.safe_load(block)


def test_profile_exists_and_is_narrow():
    data = _frontmatter()
    assert data["mode"] == "primary"
    assert data["steps"] == 80
    rules = parse_rules(data["permissions"])
    assert check_exact_allow(rules, action="shell", resource=PYTEST)["ok"] is True
    assert check_exact_allow(rules, action="shell", resource="git push origin master")["ok"] is False
    assert check_exact_allow(rules, action="shell", resource="python -m unittest -v")["ok"] is False


def test_no_later_broad_rule_overrides_the_pytest_allow():
    rules = parse_rules(_frontmatter()["permissions"])
    result = check_exact_allow(rules, action="shell", resource=PYTEST)
    matching = result["matches"]
    allow_index = next(item["index"] for item in matching if item["effect"] == "allow")
    assert all(item["effect"] != "ask" for item in matching if item["index"] > allow_index)


def test_sensitive_paths_are_denied_for_edits():
    rules = parse_rules(_frontmatter()["permissions"])
    for path in (
        "bridge/manager_state/journal.json",
        "bridge/worker_state/ledger.json",
        "bridge/supervisor_state/state.json",
        ".env",
        "campaigns/forgegui-showcase/footage/clip.mp4",
    ):
        assert check_exact_allow(rules, action="edit", resource=path)["ok"] is False, path
    assert check_exact_allow(rules, action="external_directory", resource="C:/Users/HP/ai-gateway")["ok"] is False


def test_existing_agents_are_preserved():
    for name in ("autoworker", "localcanary", "localdev"):
        assert (ROOT / ".opencode" / "agents" / f"{name}.md").is_file(), name
