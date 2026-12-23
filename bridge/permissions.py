"""Deterministic analysis of OpenCode permission rules.

OpenCode merges rule lists (project-config rules first, then the agent file's
rules). In the LOCAL-QWEN-CANARY run an earlier exact `allow` was silently
overridden by a later broader `ask`, and the shell call was auto-rejected.

This module makes such a conflict detectable BEFORE dispatch. It deliberately
does not reimplement OpenCode's engine; it exposes the matching rule chain for
an explicit policy (`last-match-wins` by default, which reproduces the observed
failure).
"""

from __future__ import annotations

import fnmatch
from dataclasses import dataclass

EFFECTS = ("allow", "ask", "deny")


class PermissionError(ValueError):
    """Raised for malformed permission rules."""


@dataclass(frozen=True)
class Rule:
    action: str
    resource: str
    effect: str

    def matches(self, action: str, resource: str) -> bool:
        return self.action in ("*", action) and fnmatch.fnmatchcase(resource, self.resource)


def parse_rules(items: list[dict]) -> list[Rule]:
    rules: list[Rule] = []
    for index, item in enumerate(items or []):
        try:
            rule = Rule(str(item["action"]), str(item["resource"]), str(item["effect"]))
        except KeyError as exc:
            raise PermissionError(f"rule {index}: missing {exc}") from exc
        if rule.effect not in EFFECTS:
            raise PermissionError(f"rule {index}: invalid effect {rule.effect!r}")
        rules.append(rule)
    return rules


def matching_rules(rules: list[Rule], *, action: str, resource: str) -> list[tuple[int, Rule]]:
    return [(index, rule) for index, rule in enumerate(rules) if rule.matches(action, resource)]


def effective_effect(
    rules: list[Rule],
    *,
    action: str,
    resource: str,
    policy: str = "last-match-wins",
) -> dict:
    """Resolve the effective effect for one action/resource pair.

    `last-match-wins` reproduces the observed canary ordering. `deny-wins` is
    offered for comparison; OpenCode's exact internal policy is not assumed.
    """
    matches = matching_rules(rules, action=action, resource=resource)
    if not matches:
        return {"effect": "ask", "rule_index": None, "matches": [], "policy": policy}
    if policy == "last-match-wins":
        index, rule = matches[-1]
    elif policy == "deny-wins":
        rank = {"deny": 2, "ask": 1, "allow": 0}
        index, rule = max(matches, key=lambda pair: rank[pair[1].effect])
    else:
        raise PermissionError(f"unknown policy {policy!r}")
    return {
        "effect": rule.effect,
        "rule_index": index,
        "matches": [
            {"index": i, "action": item.action, "resource": item.resource, "effect": item.effect}
            for i, item in matches
        ],
        "policy": policy,
    }


def check_exact_allow(
    rules: list[Rule],
    *,
    action: str,
    resource: str,
    policy: str = "last-match-wins",
) -> dict:
    """True only when the intended exact command is the effective decision."""
    result = effective_effect(rules, action=action, resource=resource, policy=policy)
    ok = result["effect"] == "allow"
    if ok:
        reason = "the exact command resolves to allow"
    else:
        reason = (
            f"the exact command resolves to {result['effect']!r} "
            f"(rule {result['rule_index']}); a later/broader rule overrides the intended allow"
        )
    return {"ok": ok, "reason": reason, **result}
