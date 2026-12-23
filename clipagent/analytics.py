"""Truthful analytics schemas and holdout/rollback guards.

No platform account is connected: every metric defaults to UNAVAILABLE and a
measured value can only be recorded with explicit provenance. Nothing here
scrapes or calls a platform.
"""

from __future__ import annotations

import math
import statistics
from dataclasses import asdict, dataclass, field

UNAVAILABLE = "UNAVAILABLE"
MEASURED = "MEASURED"

KNOWN_METRICS: dict[str, str] = {
    "views": "count",
    "watch_time_seconds": "seconds",
    "average_watch_seconds": "seconds",
    "completion_rate": "ratio",
    "likes": "count",
    "comments": "count",
    "shares": "count",
    "saves": "count",
    "follows": "count",
}


@dataclass(frozen=True)
class Metric:
    name: str
    value: float | None = None
    unit: str = ""
    source: str = ""
    captured_at: str | None = None
    definition: str = ""

    @property
    def status(self) -> str:
        return MEASURED if self.value is not None else UNAVAILABLE

    def to_dict(self) -> dict:
        return {**asdict(self), "status": self.status}


@dataclass
class MetricsSnapshot:
    platform: str
    post_id: str | None = None
    captured_at: str | None = None
    metrics: dict[str, Metric] = field(default_factory=dict)

    def get(self, name: str) -> Metric:
        return self.metrics.get(name) or Metric(name)

    def measured(self) -> dict[str, Metric]:
        return {name: item for name, item in self.metrics.items() if item.status == MEASURED}

    def to_dict(self) -> dict:
        return {
            "platform": self.platform,
            "post_id": self.post_id,
            "captured_at": self.captured_at,
            "metrics": {name: item.to_dict() for name, item in self.metrics.items()},
        }


def empty_snapshot(platform: str, post_id: str | None = None) -> MetricsSnapshot:
    """Every known metric is explicitly UNAVAILABLE - never a fabricated zero."""
    return MetricsSnapshot(
        platform=platform,
        post_id=post_id,
        metrics={name: Metric(name, None, unit=unit) for name, unit in KNOWN_METRICS.items()},
    )


def record_metric(
    snapshot: MetricsSnapshot,
    name: str,
    value: float,
    *,
    source: str,
    captured_at: str,
    definition: str,
    unit: str | None = None,
) -> Metric:
    """Record a real aggregate value; provenance is mandatory."""
    if not source.strip() or not captured_at.strip() or not definition.strip():
        raise ValueError("a measured metric requires source, captured_at and definition")
    if value < 0:
        raise ValueError("aggregate metrics cannot be negative")
    metric = Metric(
        name=name,
        value=float(value),
        unit=unit if unit is not None else KNOWN_METRICS.get(name, ""),
        source=source,
        captured_at=captured_at,
        definition=definition,
    )
    snapshot.metrics[name] = metric
    return metric


def decide_weight_update(
    *,
    previous: dict[str, float],
    proposed: dict[str, float],
    holdout_baseline: list[float],
    holdout_proposed: list[float],
    min_sample: int = 10,
) -> dict:
    """Accept a scoring change only with enough paired holdout evidence.

    Returns the weights to keep: the proposal only when the paired improvement
    is positive and its 95% interval excludes zero.
    """
    n = min(len(holdout_baseline), len(holdout_proposed))
    if n < min_sample or n < 2:
        return {
            "accepted": False,
            "weights": dict(previous),
            "delta": None,
            "ci95": None,
            "reason": f"insufficient holdout sample ({n} < {min_sample})",
        }
    paired = [p - b for b, p in zip(holdout_baseline[:n], holdout_proposed[:n])]
    mean = statistics.mean(paired)
    stdev = statistics.stdev(paired)
    se = stdev / math.sqrt(n)
    lower, upper = mean - 1.96 * se, mean + 1.96 * se
    accepted = mean > 0 and lower > 0
    return {
        "accepted": accepted,
        "weights": dict(proposed) if accepted else dict(previous),
        "delta": round(mean, 4),
        "ci95": [round(lower, 4), round(upper, 4)],
        "sample": n,
        "reason": (
            "holdout improvement is positive and the 95% interval excludes zero"
            if accepted
            else "holdout does not show a reliable improvement; keep previous weights"
        ),
    }


def rollback_weights(previous: dict[str, float], decision: dict) -> dict[str, float]:
    """Explicit rollback helper: always returns a safe weight set."""
    return dict(decision.get("weights") or previous)


def check_snapshot(
    snapshot: MetricsSnapshot,
    *,
    now: str | None = None,
    max_age_days: int = 30,
) -> dict:
    """Local data-quality checks for one metrics snapshot."""
    issues: list[dict] = []
    for name, metric in snapshot.metrics.items():
        if name not in KNOWN_METRICS:
            issues.append({"metric": name, "issue": "unknown_metric", "severity": "warning"})
        if metric.status != MEASURED:
            continue
        if not metric.source:
            issues.append({"metric": name, "issue": "missing_source", "severity": "error"})
        if not metric.captured_at:
            issues.append({"metric": name, "issue": "missing_captured_at", "severity": "error"})
        if not metric.definition:
            issues.append({"metric": name, "issue": "missing_definition", "severity": "error"})
        if metric.value is not None and metric.value < 0:
            issues.append({"metric": name, "issue": "negative_value", "severity": "error"})
        expected_unit = KNOWN_METRICS.get(name)
        if expected_unit and metric.unit != expected_unit:
            issues.append(
                {
                    "metric": name,
                    "issue": "unit_mismatch",
                    "severity": "warning",
                    "expected": expected_unit,
                    "actual": metric.unit,
                }
            )
        if now and metric.captured_at and max_age_days > 0:
            from datetime import datetime, timezone

            try:
                captured = datetime.fromisoformat(metric.captured_at.replace("Z", "+00:00"))
                current = datetime.fromisoformat(now.replace("Z", "+00:00"))
            except ValueError:
                issues.append({"metric": name, "issue": "unparseable_captured_at", "severity": "warning"})
            else:
                if captured.tzinfo is None:
                    captured = captured.replace(tzinfo=timezone.utc)
                if current.tzinfo is None:
                    current = current.replace(tzinfo=timezone.utc)
                age_days = (current - captured).total_seconds() / 86400.0
                if age_days > max_age_days:
                    issues.append(
                        {"metric": name, "issue": "stale_capture", "severity": "warning", "age_days": round(age_days, 1)}
                    )
    return {"ok": not any(item["severity"] == "error" for item in issues), "issues": issues}


def deduplicate_snapshots(snapshots: list[MetricsSnapshot]) -> tuple[list[MetricsSnapshot], list[dict]]:
    """Drop duplicate captures identified by platform + post + capture time."""
    kept: list[MetricsSnapshot] = []
    dropped: list[dict] = []
    seen: set[tuple] = set()
    for snapshot in snapshots:
        key = (snapshot.platform, snapshot.post_id, snapshot.captured_at)
        if key in seen:
            dropped.append({"key": list(key), "reason": "duplicate capture"})
            continue
        seen.add(key)
        kept.append(snapshot)
    return kept, dropped
