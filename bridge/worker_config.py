"""Early validation of worker configuration with actionable, secret-free errors."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

AGENT_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,40}$")


@dataclass(frozen=True)
class WorkerConfigIssue:
    field: str
    message: str


def validate_worker_config(
    agent_name: str, model: str, required_paths: list[str]
) -> list[WorkerConfigIssue]:
    """Return configuration problems; an empty list means the configuration is valid.

    Messages never contain file contents or credentials.
    """
    issues: list[WorkerConfigIssue] = []
    if not AGENT_RE.fullmatch(agent_name or ""):
        issues.append(
            WorkerConfigIssue(
                "agent",
                f"invalid agent name {agent_name!r}: use lowercase letters, digits and '-' (2-41 chars)",
            )
        )
    if not model or "/" not in model:
        issues.append(WorkerConfigIssue("model", "model must be in provider/model form"))
    for raw in required_paths:
        if not raw or not Path(raw).is_file():
            issues.append(WorkerConfigIssue(str(raw), f"missing required file: {raw}"))
    return issues
