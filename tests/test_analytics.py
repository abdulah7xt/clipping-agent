"""Tests for analytics schemas, provenance and holdout guards."""

from __future__ import annotations

import json

import pytest

from clipagent.analytics import (
    MEASURED,
    UNAVAILABLE,
    KNOWN_METRICS,
    Metric,
    MetricsSnapshot,
    check_snapshot,
    decide_weight_update,
    deduplicate_snapshots,
    empty_snapshot,
    record_metric,
    rollback_weights,
)


def test_empty_snapshot_is_unavailable_not_zero():
    snapshot = empty_snapshot("youtube", post_id="p1")
    assert set(snapshot.metrics) == set(KNOWN_METRICS)
    assert snapshot.measured() == {}
    for metric in snapshot.metrics.values():
        assert metric.value is None
        assert metric.status == UNAVAILABLE


def test_recorded_metric_requires_provenance():
    snapshot = empty_snapshot("instagram")
    with pytest.raises(ValueError, match="provenance|source"):
        record_metric(snapshot, "views", 10, source="", captured_at="", definition="")
    metric = record_metric(
        snapshot, "views", 10, source="owner export", captured_at="2026-12-22T00:00:00Z",
        definition="aggregate views as reported by the platform",
    )
    assert metric.status == MEASURED
    assert snapshot.get("views").value == 10.0
    assert snapshot.get("unknown_metric").status == UNAVAILABLE


def test_negative_values_are_rejected():
    with pytest.raises(ValueError):
        record_metric(
            empty_snapshot("tiktok"), "views", -1, source="s", captured_at="t", definition="d"
        )


def test_snapshot_serializes_with_status():
    snapshot = empty_snapshot("youtube")
    payload = json.loads(json.dumps(snapshot.to_dict()))
    assert payload["metrics"]["views"]["status"] == UNAVAILABLE


def test_insufficient_sample_keeps_previous_weights():
    decision = decide_weight_update(
        previous={"hook": 1.0}, proposed={"hook": 2.0},
        holdout_baseline=[1, 2, 3], holdout_proposed=[2, 3, 4], min_sample=10,
    )
    assert decision["accepted"] is False
    assert decision["weights"] == {"hook": 1.0}
    assert "insufficient" in decision["reason"]


def test_clear_holdout_improvement_is_accepted():
    baseline = [0.5] * 20
    proposed = [0.8 + (i % 3) * 0.01 for i in range(20)]
    decision = decide_weight_update(
        previous={"hook": 1.0}, proposed={"hook": 1.2},
        holdout_baseline=baseline, holdout_proposed=proposed,
    )
    assert decision["accepted"] is True
    assert decision["weights"] == {"hook": 1.2}
    assert decision["ci95"][0] > 0


def test_noisy_or_negative_holdout_keeps_previous_weights():
    baseline = [0.5] * 20
    proposed = [0.5 + ((i % 5) - 2) * 0.05 for i in range(20)]
    decision = decide_weight_update(
        previous={"hook": 1.0}, proposed={"hook": 1.2},
        holdout_baseline=baseline, holdout_proposed=proposed,
    )
    assert decision["accepted"] is False
    assert rollback_weights({"hook": 1.0}, decision) == {"hook": 1.0}


def test_check_snapshot_flags_provenance_unknown_and_units():
    snapshot = empty_snapshot("youtube")
    snapshot.metrics["views"] = Metric("views", 10, unit="count")
    snapshot.metrics["mystery"] = Metric("mystery", 1, unit="x", source="s", captured_at="t", definition="d")
    snapshot.metrics["completion_rate"] = Metric(
        "completion_rate", 0.5, unit="count", source="s",
        captured_at="2026-12-22T00:00:00Z", definition="d",
    )
    labels = {(item["metric"], item["issue"]) for item in check_snapshot(snapshot)["issues"]}
    assert ("views", "missing_source") in labels
    assert ("mystery", "unknown_metric") in labels
    assert ("completion_rate", "unit_mismatch") in labels


def test_check_snapshot_reports_stale_capture():
    snapshot = empty_snapshot("youtube")
    record_metric(
        snapshot, "views", 5, source="owner export",
        captured_at="2026-01-01T00:00:00Z", definition="aggregate views",
    )
    result = check_snapshot(snapshot, now="2026-12-22T00:00:00Z", max_age_days=30)
    assert any(item["issue"] == "stale_capture" for item in result["issues"])


def test_duplicate_snapshots_are_deduplicated():
    first = empty_snapshot("youtube", "p1")
    first.captured_at = "2026-12-22T00:00:00Z"
    duplicate = empty_snapshot("youtube", "p1")
    duplicate.captured_at = "2026-12-22T00:00:00Z"
    newer = empty_snapshot("youtube", "p1")
    newer.captured_at = "2026-12-23T00:00:00Z"
    kept, dropped = deduplicate_snapshots([first, duplicate, newer])
    assert len(kept) == 2
    assert dropped[0]["reason"] == "duplicate capture"
