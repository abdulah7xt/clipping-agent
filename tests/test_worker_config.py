"""Tests for early worker-configuration validation."""

from __future__ import annotations

from bridge.worker_config import validate_worker_config


def test_valid_configuration_returns_no_issues(tmp_path):
    required = tmp_path / "brief.yaml"
    required.write_text("campaign_id: demo\n", encoding="utf-8")
    assert validate_worker_config("localdev", "ollama/qwen3:4b-instruct", [str(required)]) == []


def test_invalid_agent_name_is_reported():
    issues = validate_worker_config("Bad Agent!", "ollama/qwen3:4b-instruct", [])
    assert [issue.field for issue in issues] == ["agent"]
    assert "invalid agent name" in issues[0].message


def test_invalid_model_is_reported():
    issues = validate_worker_config("localdev", "qwen3:4b-instruct", [])
    assert [issue.field for issue in issues] == ["model"]
    assert "provider/model" in issues[0].message


def test_missing_required_path_is_reported(tmp_path):
    missing = tmp_path / "nope.yaml"
    issues = validate_worker_config("localdev", "ollama/qwen3:4b-instruct", ["", str(missing)])
    assert [issue.field for issue in issues] == ["", str(missing)]
    assert all("missing required file" in issue.message for issue in issues)


def test_messages_never_include_file_contents(tmp_path):
    secret_file = tmp_path / "secret.txt"
    secret_file.write_text("super-secret-value", encoding="utf-8")
    missing = tmp_path / "missing.txt"
    messages = " ".join(
        issue.message
        for issue in validate_worker_config("localdev", "ollama/qwen3:4b-instruct", [str(missing)])
    )
    assert "super-secret-value" not in messages
