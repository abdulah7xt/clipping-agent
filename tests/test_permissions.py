"""Tests for deterministic permission-rule analysis (no shell execution)."""

from __future__ import annotations

import pytest

from bridge.permissions import Rule, check_exact_allow, effective_effect, parse_rules


def _rules(*items: tuple[str, str, str]) -> list[Rule]:
    return [Rule(action, resource, effect) for action, resource, effect in items]


def test_wildcard_matching_is_case_sensitive_and_bounded():
    rules = _rules(("*", "*", "ask"), ("shell", "git status *", "allow"))
    assert effective_effect(rules, action="shell", resource="git status --short")["effect"] == "allow"
    assert effective_effect(rules, action="shell", resource="git push")["effect"] == "ask"
    assert effective_effect(rules, action="read", resource="README.md")["effect"] == "ask"


def test_parse_rules_rejects_invalid_effect():
    with pytest.raises(ValueError):
        parse_rules([{"action": "shell", "resource": "*", "effect": "maybe"}])


def test_exact_allow_is_ok_when_it_is_the_last_match():
    rules = _rules(
        ("*", "*", "deny"),
        ("shell", "*", "deny"),
        ("shell", "cd out/local-canary; python -m unittest -v", "allow"),
    )
    result = check_exact_allow(
        rules, action="shell", resource="cd out/local-canary; python -m unittest -v"
    )
    assert result["ok"] is True
    assert result["effect"] == "allow"


def test_canary_regression_later_broader_ask_overrides_exact_allow():
    # The observed merge order: project-config exact allow first, then the
    # agent file's broader `shell * ask`.
    rules = _rules(
        ("shell", "*", "deny"),
        ("shell", "cd out/local-canary; python -m unittest -v", "allow"),
        ("shell", "*", "ask"),
    )
    result = check_exact_allow(
        rules, action="shell", resource="cd out/local-canary; python -m unittest -v"
    )
    assert result["ok"] is False
    assert result["effect"] == "ask"
    assert any(item["effect"] == "allow" for item in result["matches"])


def test_later_deny_also_blocks():
    rules = _rules(("shell", "python -m unittest -v", "allow"), ("shell", "*", "deny"))
    assert check_exact_allow(rules, action="shell", resource="python -m unittest -v")["ok"] is False


def test_clean_localcanary_rules_resolve_to_allow():
    rules = _rules(
        ("*", "*", "deny"),
        ("read", "*", "allow"),
        ("edit", "*", "allow"),
        ("write", "*", "allow"),
        ("shell", "*", "deny"),
        ("shell", "cd out/local-canary; python -m unittest -v", "allow"),
    )
    assert check_exact_allow(
        rules, action="shell", resource="cd out/local-canary; python -m unittest -v"
    )["ok"] is True
    assert check_exact_allow(rules, action="shell", resource="python -m unittest -v")["ok"] is False


def test_deny_wins_policy_is_available_for_comparison():
    rules = _rules(("shell", "*", "deny"), ("shell", "python -m unittest -v", "allow"))
    assert effective_effect(
        rules, action="shell", resource="python -m unittest -v", policy="last-match-wins"
    )["effect"] == "allow"
    assert effective_effect(
        rules, action="shell", resource="python -m unittest -v", policy="deny-wins"
    )["effect"] == "deny"
