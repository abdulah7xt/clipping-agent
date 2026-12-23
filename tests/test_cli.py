import json
from pathlib import Path

from clipagent.cli import main

PROJECT_ROOT = Path(__file__).resolve().parent.parent
EXAMPLE = str(PROJECT_ROOT / "campaigns" / "example.yaml")


def _isolate(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("CLIPAGENT_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("CLIPAGENT_OUT_DIR", str(tmp_path / "out"))
    monkeypatch.setenv("CLIPAGENT_CAMPAIGNS_DIR", str(tmp_path / "campaigns"))
    monkeypatch.setenv("PUBLISH_ENABLED", "false")
    monkeypatch.setenv("LOG_LEVEL", "INFO")
    for key in ("IG_ACCESS_TOKEN", "IG_USER_ID", "IG_MEDIA_BASE_URL", "LLM_API_KEY"):
        monkeypatch.setenv(key, "")


def test_doctor_and_brief_show(monkeypatch, tmp_path: Path, capsys) -> None:
    _isolate(monkeypatch, tmp_path)
    assert main(["doctor"]) == 0
    out = capsys.readouterr().out
    assert "ffmpeg version" in out and "ffprobe version" in out
    assert "Instagram publishing: DISABLED" in out
    assert "PUBLISH_ENABLED is not true" in out
    assert "IG_ACCESS_TOKEN is not set" in out
    assert "Caption LLM:" in out

    assert main(["brief", "show", EXAMPLE, "--json"]) == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["campaign_id"] == "demo-launch"
    assert summary["resolution"] == "1080x1920"
    assert summary["footage_authorized"] is True

    assert main(["brief", "show", EXAMPLE]) == 0
    human = capsys.readouterr().out
    assert "Campaign: demo-launch - Demo Launch" in human
    assert 'Mandatory phrases: "Built for creators"' in human
    assert "Footage authorized: yes" in human
    assert "Aspect ratio: 9:16 (1080x1920)" in human


def test_brief_errors_return_nonzero(monkeypatch, tmp_path: Path, capsys) -> None:
    _isolate(monkeypatch, tmp_path)
    assert main(["brief", "show", str(tmp_path / "missing.yaml")]) == 1
    err = capsys.readouterr().err
    assert "Error:" in err and "not found" in err

    bad = tmp_path / "bad.yaml"
    bad.write_text("campaign_id: bad\ntitle: Bad\nduration:\n  min: 20\n  max: 5\n", encoding="utf-8")
    assert main(["brief", "show", str(bad)]) == 1
    assert "duration.max" in capsys.readouterr().err


def test_approve_requires_clip_or_all(monkeypatch, tmp_path: Path, capsys) -> None:
    _isolate(monkeypatch, tmp_path)
    assert main(["approve", EXAMPLE]) == 2
    assert "--all" in capsys.readouterr().err


def test_ig_selftest_reports_missing_token(monkeypatch, tmp_path: Path, capsys) -> None:
    _isolate(monkeypatch, tmp_path)
    assert main(["ig-selftest"]) == 1
    assert "IG_ACCESS_TOKEN is not set" in capsys.readouterr().err


def test_end_to_end_cli_workflow(monkeypatch, tmp_path: Path, make_campaign, capsys) -> None:
    _isolate(monkeypatch, tmp_path)
    _brief, brief_path, _campaign_dir = make_campaign(
        "cli-camp", mutate=lambda data: data["selection"].update(clip_count=1)
    )
    out_dir = tmp_path / "out" / "cli-camp"

    assert main(["run", str(brief_path), "--no-llm"]) == 0
    out = capsys.readouterr().out
    assert "Validation: PASS" in out
    assert "clip-01 [PASS]" in out and "caption=template" in out
    assert (out_dir / "clips" / "clip-01" / "clip.mp4").is_file()
    assert (out_dir / "validation_report.md").is_file()

    # Publishing / exporting before approval is refused.
    assert main(["publish", str(brief_path)]) == 1
    captured = capsys.readouterr()
    assert "No approved clips" in captured.err
    assert not (out_dir / "publish_log.json").exists()
    assert main(["export", str(brief_path)]) == 1
    assert "No approved clips" in capsys.readouterr().err

    assert main(["status", str(brief_path)]) == 0
    status_out = capsys.readouterr().out
    assert "clip-01: validated" in status_out
    assert "Validation report: PASS" in status_out

    assert main(["approve", str(brief_path), "--all", "--by", "ci", "--accept-quality-review"]) == 0
    out = capsys.readouterr().out
    assert "Approved: clip-01" in out
    assert "Nothing has been published" in out
    assert main(["approve", str(brief_path), "--all"]) == 0
    assert "Already approved: clip-01" in capsys.readouterr().out

    # Default publish path with no credentials -> export fallback, never HTTP.
    assert main(["publish", str(brief_path)]) == 0
    out = capsys.readouterr().out
    assert "Publishing was NOT executed" in out
    assert "PUBLISH_ENABLED is not true" in out
    assert "Zip archive:" in out
    assert (out_dir / "cli-camp-export.zip").is_file()
    assert (out_dir / "export" / "clip-01" / "clip.mp4").is_file()
    caption = (out_dir / "export" / "clip-01" / "caption.txt").read_text(encoding="utf-8")
    assert "Built for creators" in caption and "#TestTag" in caption and "@test_brand" in caption
    assert not (out_dir / "publish_log.json").exists()

    assert main(["export", str(brief_path), "--overwrite-export"]) == 0
    assert "Exported 1 clip(s): clip-01" in capsys.readouterr().out

    # Re-validation keeps the exported (approved) state.
    assert main(["validate", str(brief_path)]) == 0
    out = capsys.readouterr().out
    assert "Validation: PASS" in out and "Report:" in out
    assert main(["status", str(brief_path), "--json"]) == 0
    state = json.loads(capsys.readouterr().out)["state"]
    assert state["clips"]["clip-01"]["status"] == "exported"
    assert state["clips"]["clip-01"]["approval"]["by"] == "ci"

    assert main(["publish", str(brief_path), "--dry-run"]) == 0
    assert "dry-run requested" in capsys.readouterr().out

def test_cli_new_review_reject_restore_and_caption(monkeypatch, tmp_path: Path, make_campaign, capsys) -> None:
    _isolate(monkeypatch, tmp_path)
    _brief, brief_path, campaign_dir = make_campaign(
        "review-camp", mutate=lambda data: data["selection"].update(clip_count=1)
    )
    out_dir = tmp_path / "out" / "review-camp"
    assert main(["run", str(brief_path), "--no-llm"]) == 0
    capsys.readouterr()
    assert (out_dir / "review.html").is_file()

    assert main(["review", str(brief_path)]) == 0
    out = capsys.readouterr().out
    assert "Review for review-camp" in out
    assert "clip-01 [validated]" in out
    assert "Approve:" in out and "Reject:" in out

    assert main(["review", str(brief_path), "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["campaign_id"] == "review-camp"
    assert payload["clips"][0]["clip_id"] == "clip-01"

    assert main(["reject", str(brief_path), "--clip", "clip-01", "--reason", "Hook is weak"]) == 0
    assert "Rejected: clip-01" in capsys.readouterr().out
    assert main(["approve", str(brief_path), "--clip", "clip-01"]) == 1
    assert "rejected" in capsys.readouterr().err
    assert main(["reject", str(brief_path)]) == 2  # needs --clip or --all

    assert main(["restore", str(brief_path), "--clip", "clip-01"]) == 0
    assert "Restored clip-01 -> validated" in capsys.readouterr().out

    assert main(["caption", str(brief_path), "--clip", "clip-01", "--text", "Manual caption."]) == 0
    out = capsys.readouterr().out
    assert "Updated caption for clip-01" in out
    assert "Validation PASSED" in out
    caption_file = (out_dir / "clips" / "clip-01" / "caption.txt").read_text(encoding="utf-8")
    assert caption_file.strip().startswith("Manual caption.")
    assert "Built for creators" in caption_file and "#TestTag" in caption_file
    assert main(["caption", str(brief_path), "--clip", "clip-01"]) == 2  # --text or --file required

    assert main(["approve", str(brief_path), "--clip", "clip-01", "--by", "qa", "--accept-quality-review"]) == 0
    assert "Approved: clip-01" in capsys.readouterr().out
    assert main(["export", str(brief_path), "--overwrite-export"]) == 0
    assert "Exported 1 clip(s): clip-01" in capsys.readouterr().out

def test_cli_intake_from_local_campaign_file(monkeypatch, tmp_path: Path, capsys) -> None:
    _isolate(monkeypatch, tmp_path)
    source = tmp_path / "campaign.md"
    source.write_text(
        "Title: Intake Campaign\nMust include: ForgeGUI MCP\nBanned phrases: robux\nClips: 2\n",
        encoding="utf-8",
    )
    assert main(["intake", str(source), "--campaign", "intake-camp", "--rights-holder", "Studio Nine", "--no-llm"]) == 0
    out = capsys.readouterr().out
    assert "Brief written" in out
    assert "ForgeGUI MCP" in out and "robux" in out
    assert "Footage authorization: confirmed - Studio Nine" in out
    brief_path = tmp_path / "campaigns" / "intake-camp" / "brief.yaml"
    assert brief_path.is_file()

    assert main(["intake", str(source), "--campaign", "intake-camp2", "--json", "--no-llm"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["brief"]["campaign_id"] == "intake-camp2"
    assert payload["brief"]["mandatory_phrases"] == ["ForgeGUI MCP"]
    assert payload["source"]["kind"] == "text"

    # Existing briefs are protected unless --force is passed.
    assert main(["intake", str(source), "--campaign", "intake-camp"]) == 1
    assert "already exists" in capsys.readouterr().err

def test_cli_intake_process_runs_the_pipeline(monkeypatch, tmp_path: Path, capsys) -> None:
    _isolate(monkeypatch, tmp_path)
    source = tmp_path / "campaign.txt"
    source.write_text("Title: Processed Campaign\nMust include: ForgeGUI MCP\nClips: 1\n", encoding="utf-8")
    calls = {}

    def fake_run(settings, brief, brief_path, **kwargs):
        calls["campaign_id"] = brief.campaign_id
        calls["kwargs"] = kwargs
        return {
            "campaign_id": brief.campaign_id,
            "out_dir": str(tmp_path / "out" / brief.campaign_id),
            "requested_clips": 1,
            "variations": 1,
            "rendered_clips": 1,
            "clips": [],
            "selection_notes": [],
            "warnings": [],
            "report": {"valid": True, "summary": {"passed": 1, "failed": 0, "warnings": 0}, "global_checks": [], "clips": []},
            "report_md": "report.md",
            "report_json": "report.json",
        }

    monkeypatch.setattr("clipagent.cli.run_campaign", fake_run)
    assert main(["intake", str(source), "--campaign", "proc-camp", "--process", "--no-llm"]) == 0
    assert calls["campaign_id"] == "proc-camp"
    assert calls["kwargs"]["use_llm"] is False
    out = capsys.readouterr().out
    assert "Campaign proc-camp: rendered 1 clip(s)" in out
    assert "Validation: PASS" in out
