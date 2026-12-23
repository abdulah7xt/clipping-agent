"""Validates the recorded model benchmark and its report."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RESULTS = ROOT / "out" / "model-benchmark" / "results.json"
DOC = ROOT / "docs" / "model-benchmark.md"
ALLOWED_MODELS = {"ollama/qwen2.5:0.5b", "opencode/subq-savant-1.4-free"}


def _results() -> dict:
    assert RESULTS.is_file(), "out/model-benchmark/results.json is missing"
    return json.loads(RESULTS.read_text(encoding="utf-8"))


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def test_all_tasks_and_models_were_run():
    data = _results()
    pairs = {(run["task"], run["model_label"]) for run in data["runs"]}
    assert pairs == {
        (task, model)
        for task in ("bug-fix", "feature", "qa")
        for model in ("qwen2.5-0.5b", "subq-savant-1.4-free")
    }
    assert {run["model_id"] for run in data["runs"]} <= ALLOWED_MODELS


def test_fixture_hashes_match_recorded_manifest():
    data = _results()
    for task_id, manifest in data["fixtures"].items():
        task_dir = ROOT / "out" / "model-benchmark" / "fixtures" / task_id
        current = {
            str(path.relative_to(task_dir)).replace("\\", "/"): _sha256(path)
            for path in sorted(task_dir.rglob("*"))
            if path.is_file()
        }
        assert current == manifest["files"], task_id


def test_every_run_has_real_evidence():
    data = _results()
    for run in data["runs"]:
        assert run["elapsed_s"] > 0
        assert len(run["prompt_sha256"]) == 64
        assert (ROOT / run["log"]).is_file()
        if run["success"]:
            assert run["changed_files"], run
            assert run["exit_code"] == 0
            if run["verifier"]["exit_code"] is not None:
                assert run["verifier"]["exit_code"] == 0
            if run["qa"] is not None:
                assert run["qa"]["correct"] is True


def test_success_rates_are_reported_consistently():
    data = _results()
    doc = DOC.read_text(encoding="utf-8")
    for label in ("qwen2.5-0.5b", "subq-savant-1.4-free"):
        runs = [run for run in data["runs"] if run["model_label"] == label]
        successes = sum(1 for run in runs if run["success"])
        rate = f"{successes / len(runs):.0%}"
        assert f"| {label} | {successes} | {len(runs)} | {rate} |" in doc


def test_report_covers_quality_cost_privacy_and_limits():
    doc = DOC.read_text(encoding="utf-8")
    for phrase in (
        "quality first",
        "not the basis",
        "Cost status",
        "Privacy",
        "## Limitations",
        "no manager or provider defaults were changed",
    ):
        assert phrase.lower() in doc.lower()
