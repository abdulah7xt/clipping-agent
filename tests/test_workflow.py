import copy
import json
import zipfile
from pathlib import Path

import pytest

from clipagent.config import load_settings
from clipagent.workflow import (
    STATUS_APPROVED,
    STATUS_DRAFT,
    STATUS_EXPORTED,
    STATUS_PUBLISH_FAILED,
    STATUS_PUBLISHED,
    STATUS_REJECTED,
    STATUS_VALIDATED,
    WorkflowError,
    approve_clips,
    edit_clip_caption,
    export_clips,
    load_state,
    publish_campaign,
    reject_clips,
    restore_clips,
    sync_state_with_report,
)

READY_ENV = {
    "PUBLISH_ENABLED": "true",
    "IG_ACCESS_TOKEN": "IGQVJ-SECRET-WORKFLOW-TOKEN-abcdef123456",
    "IG_USER_ID": "17841400000000000",
    "IG_EXPECTED_USERNAME": "alligatr421",
    "IG_MEDIA_BASE_URL": "https://cdn.example.com/clips",
    "IG_POLL_TIMEOUT": "5",
    "IG_POLL_INTERVAL": "0",
}


def ready_settings(tmp_path: Path, **overrides):
    env = dict(READY_ENV)
    env.update(overrides)
    return load_settings(env=env, project_root=tmp_path, use_dotenv=False)


class FakeResponse:
    def __init__(self, status_code: int = 200, payload=None):
        self.status_code = status_code
        self._payload = payload
        self.text = json.dumps(payload) if payload is not None else ""

    def json(self):
        return self._payload


class FakeSession:
    def __init__(self, post=None, get=None):
        self.post_responses = list(post or [])
        self.get_responses = list(get or [])
        self.requests = []

    def post(self, url, headers=None, data=None, timeout=None):
        self.requests.append(("POST", url, dict(headers or {}), dict(data or {})))
        if not self.post_responses:
            raise AssertionError("unexpected POST")
        item = self.post_responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    def get(self, url, headers=None, params=None, timeout=None):
        self.requests.append(("GET", url, dict(headers or {}), dict(params or {})))
        if not self.get_responses:
            raise AssertionError("unexpected GET")
        item = self.get_responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


class BoomSession:
    def __init__(self):
        self.calls = 0

    def post(self, *args, **kwargs):
        self.calls += 1
        raise AssertionError("HTTP POST must not be called")

    def get(self, *args, **kwargs):
        self.calls += 1
        raise AssertionError("HTTP GET must not be called")


def _ids(part):
    return part["settings"], part["brief"], part["brief_path"], part["out_dir"]


def test_approve_flow_and_unknown_clips(single_rendered_campaign) -> None:
    settings, brief, brief_path, out_dir = _ids(single_rendered_campaign)
    state = load_state(out_dir)
    assert state["clips"]["clip-01"]["status"] == STATUS_VALIDATED
    assert state["clips"]["clip-01"]["approval"] is None

    result = approve_clips(settings, brief, brief_path, ["clip-01"], approved_by="tester", accept_quality_review=True)
    assert result["approved"] == ["clip-01"]
    assert result["already_approved"] == []
    reloaded = load_state(out_dir)
    entry = reloaded["clips"]["clip-01"]
    assert entry["status"] == STATUS_APPROVED
    assert entry["approval"]["by"] == "tester"
    assert entry["approval"]["at"]

    again = approve_clips(settings, brief, brief_path, None, accept_quality_review=True)
    assert again["approved"] == [] and again["already_approved"] == ["clip-01"]

    with pytest.raises(WorkflowError, match="Unknown clip"):
        approve_clips(settings, brief, brief_path, ["clip-99"], accept_quality_review=True)


def test_invalid_clip_cannot_be_approved_and_revalidation_controls_state(render_campaign) -> None:
    def use_missing_logo(data: dict) -> None:
        data["selection"]["clip_count"] = 1
        data["logo"]["asset"] = "assets/missing-logo.png"

    camp = render_campaign(mutate=use_missing_logo)
    settings, brief, brief_path, out_dir = _ids(camp)
    result = camp["result"]
    assert result["report"]["valid"] is False
    assert result["clips"][0]["valid"] is False
    assert any(chk["id"] == "branding.logo" for chk in result["clips"][0]["failures"])
    state = load_state(out_dir)
    assert state["clips"]["clip-01"]["status"] == STATUS_DRAFT

    with pytest.raises(WorkflowError) as excinfo:
        approve_clips(settings, brief, brief_path, None, accept_quality_review=True)
    message = str(excinfo.value)
    assert "Cannot approve" in message
    assert "branding.logo" in message and "Fix:" in message and "assets/missing-logo.png" in message
    assert load_state(out_dir)["clips"]["clip-01"]["status"] == STATUS_DRAFT

    report = json.loads((out_dir / "validation_report.json").read_text(encoding="utf-8"))
    assert report["valid"] is False
    md = (out_dir / "validation_report.md").read_text(encoding="utf-8")
    assert "branding.logo" in md and "assets/missing-logo.png" in md

    # A passing re-validation makes the clip approvable...
    valid_report = copy.deepcopy(report)
    valid_report["valid"] = True
    clip = valid_report["clips"][0]
    clip["valid"] = True
    for chk in clip["checks"]:
        if chk["status"] == "fail":
            chk["status"] = "pass"
            chk.pop("fix", None)
    state = sync_state_with_report(out_dir, load_state(out_dir), valid_report, brief_path)
    assert state["clips"]["clip-01"]["status"] == STATUS_VALIDATED
    assert approve_clips(settings, brief, brief_path, None, accept_quality_review=True)["approved"] == ["clip-01"]
    assert load_state(out_dir)["clips"]["clip-01"]["status"] == STATUS_APPROVED

    # ...and a failing re-validation downgrades an approved clip.
    state = sync_state_with_report(out_dir, load_state(out_dir), report, brief_path)
    assert state["clips"]["clip-01"]["status"] == STATUS_DRAFT
    assert state["clips"]["clip-01"]["approval"] is None
    with pytest.raises(WorkflowError, match="branding.logo"):
        approve_clips(settings, brief, brief_path, None, accept_quality_review=True)


def test_export_requires_approval_and_builds_package(single_rendered_campaign) -> None:
    settings, brief, brief_path, out_dir = _ids(single_rendered_campaign)
    with pytest.raises(WorkflowError, match="No approved clips"):
        export_clips(settings, brief, out_dir, load_state(out_dir))
    with pytest.raises(WorkflowError, match="must be approved"):
        export_clips(settings, brief, out_dir, load_state(out_dir), clip_ids=["clip-01"])
    assert not (out_dir / "export").exists()

    approve_clips(settings, brief, brief_path, None, approved_by="exporter", accept_quality_review=True)
    result = export_clips(settings, brief, out_dir, load_state(out_dir))
    assert result["clips"] == ["clip-01"]
    export_dir = Path(result["export_dir"])
    zip_path = Path(result["zip_path"])
    assert export_dir == out_dir / "export"
    assert zip_path == out_dir / "test-camp-export.zip"
    assert zip_path.is_file()

    clip_dir = export_dir / "clip-01"
    assert (clip_dir / "clip.mp4").stat().st_size > 1000
    caption = (clip_dir / "caption.txt").read_text(encoding="utf-8")
    assert "Built for creators" in caption and "#TestTag" in caption and "@test_brand" in caption
    metadata = json.loads((clip_dir / "metadata.json").read_text(encoding="utf-8"))
    assert metadata["clip_id"] == "clip-01"
    assert metadata["approval"]["by"] == "exporter"
    assert metadata["validation"]["valid"] is True
    assert metadata["clip"]["caption"]["text"] == caption.strip()
    assert (export_dir / "validation_report.md").is_file()
    assert (export_dir / "validation_report.json").is_file()
    readme = (export_dir / "README.txt").read_text(encoding="utf-8")
    assert "NOTHING IN THIS PACKAGE HAS BEEN PUBLISHED" in readme
    assert "clip-01/caption.txt" in readme

    with zipfile.ZipFile(zip_path) as archive:
        names = set(archive.namelist())
        assert names == {
            "test-camp-export/README.txt",
            "test-camp-export/validation_report.md",
            "test-camp-export/validation_report.json",
            "test-camp-export/clip-01/clip.mp4",
            "test-camp-export/clip-01/caption.txt",
            "test-camp-export/clip-01/metadata.json",
        }
        assert archive.testzip() is None

    state = load_state(out_dir)
    assert state["clips"]["clip-01"]["status"] == STATUS_EXPORTED
    assert state["clips"]["clip-01"]["export"]["zip"] == str(zip_path)
    assert state["clips"]["clip-01"]["export"]["exported_at"]

    # Re-exporting requires an explicit overwrite; it never replaces silently.
    again = export_clips(settings, brief, out_dir, state, clip_ids=["clip-01"], overwrite=True)
    assert again["clips"] == ["clip-01"]
    with zipfile.ZipFile(zip_path) as archive:
        assert archive.testzip() is None


def test_publish_refused_without_approval_and_falls_back_without_config(single_rendered_campaign, tmp_path: Path) -> None:
    settings, brief, brief_path, out_dir = _ids(single_rendered_campaign)
    ready = ready_settings(tmp_path)

    boom = BoomSession()
    with pytest.raises(WorkflowError, match="must be approved"):
        publish_campaign(ready, brief, out_dir, load_state(out_dir), http=boom)
    assert boom.calls == 0
    with pytest.raises(WorkflowError, match="No approved clips"):
        publish_campaign(settings, brief, out_dir, load_state(out_dir), http=boom)
    assert boom.calls == 0
    assert not (out_dir / "publish_log.json").exists()

    approve_clips(settings, brief, brief_path, None, accept_quality_review=True)
    result = publish_campaign(settings, brief, out_dir, load_state(out_dir), http=boom)
    assert result["mode"] == "export_fallback"
    assert boom.calls == 0
    reasons = result["reasons"]
    assert "PUBLISH_ENABLED is not true" in reasons
    assert "IG_ACCESS_TOKEN is not set" in reasons
    assert "IG_USER_ID is not set" in reasons
    assert any("https://" in r for r in reasons)
    assert result["published"] == [] and result["skipped"] == [] and result["failed"] == []
    assert Path(result["export"]["zip_path"]).is_file()
    assert load_state(out_dir)["clips"]["clip-01"]["status"] == STATUS_EXPORTED
    assert not (out_dir / "publish_log.json").exists()

    # Even with full credentials, --dry-run never touches the network.
    approve_clips(settings, brief, brief_path, ["clip-01"], accept_quality_review=True)
    import shutil

    shutil.rmtree(out_dir / "export")
    (out_dir / "test-camp-export.zip").unlink()
    dry = publish_campaign(ready, brief, out_dir, load_state(out_dir), dry_run=True, http=boom)
    assert dry["mode"] == "export_fallback"
    assert dry["reasons"] == ["dry-run requested"]
    assert boom.calls == 0
    assert not (out_dir / "publish_log.json").exists()


def test_publish_success_duplicate_guard_and_token_not_persisted(single_rendered_campaign, tmp_path: Path) -> None:
    settings, brief, brief_path, out_dir = _ids(single_rendered_campaign)
    approve_clips(settings, brief, brief_path, None, accept_quality_review=True)
    ready = ready_settings(tmp_path)
    token = ready.ig_access_token
    session = FakeSession(
        post=[FakeResponse(payload={"id": "container-1"}), FakeResponse(payload={"id": "media-1"})],
        get=[FakeResponse(payload={"status_code": "IN_PROGRESS"}), FakeResponse(payload={"status_code": "FINISHED"})],
    )
    result = publish_campaign(ready, brief, out_dir, load_state(out_dir), http=session, sleep_fn=lambda _s: None)
    assert result["mode"] == "published"
    assert result["failed"] == [] and result["skipped"] == []
    published = result["published"][0]
    assert published["clip_id"] == "clip-01"
    assert published["media_id"] == "media-1"
    assert published["container_id"] == "container-1"
    assert published["video_url"] == "https://cdn.example.com/clips/clip-01.mp4"
    assert [r[0] for r in session.requests] == ["POST", "GET", "GET", "POST"]
    create = session.requests[0]
    assert create[1] == "https://graph.instagram.com/v27.0/17841400000000000/media"
    assert create[3]["media_type"] == "REELS"
    assert create[3]["video_url"] == "https://cdn.example.com/clips/clip-01.mp4"
    assert "Built for creators" in create[3]["caption"] and "#TestTag" in create[3]["caption"]
    for _method, url, headers, data in session.requests:
        assert headers["Authorization"] == f"Bearer {token}"
        assert token not in url and token not in json.dumps(data)

    state_text = (out_dir / "state.json").read_text(encoding="utf-8")
    log_text = (out_dir / "publish_log.json").read_text(encoding="utf-8")
    assert token not in state_text and token not in log_text
    state = json.loads(state_text)
    assert state["clips"]["clip-01"]["status"] == STATUS_PUBLISHED
    assert state["clips"]["clip-01"]["publish"]["media_id"] == "media-1"
    log = json.loads(log_text)
    assert log["published"]["clip-01"]["media_id"] == "media-1"

    boom = BoomSession()
    second = publish_campaign(ready, brief, out_dir, load_state(out_dir), http=boom, sleep_fn=lambda _s: None)
    assert second["mode"] == "published"
    assert second["published"] == [] and second["failed"] == []
    assert second["skipped"] == [{"clip_id": "clip-01", "reason": "already published", "media_id": "media-1"}]
    assert boom.calls == 0


def test_publish_failure_records_scrubbed_error_and_allows_retry(single_rendered_campaign, tmp_path: Path) -> None:
    settings, brief, brief_path, out_dir = _ids(single_rendered_campaign)
    approve_clips(settings, brief, brief_path, None, accept_quality_review=True)
    ready = ready_settings(tmp_path)
    token = ready.ig_access_token
    error_payload = {"error": {"message": "bad request", "error_user_msg": f"Invalid token {token}"}}
    failing = FakeSession(post=[FakeResponse(status_code=400, payload=error_payload)])
    result = publish_campaign(ready, brief, out_dir, load_state(out_dir), http=failing, sleep_fn=lambda _s: None)
    assert result["mode"] == "published"
    assert result["published"] == [] and len(result["failed"]) == 1
    error = result["failed"][0]["error"]
    assert "HTTP 400" in error and "***" in error and token not in error

    state_text = (out_dir / "state.json").read_text(encoding="utf-8")
    assert token not in state_text
    state = json.loads(state_text)
    entry = state["clips"]["clip-01"]
    assert entry["status"] == STATUS_PUBLISH_FAILED
    assert entry["approval"] is not None  # approval is kept for retry
    assert entry["publish"]["error"] == error
    assert not (out_dir / "publish_log.json").exists()

    # Publishing a failed clip still requires approval and can be exported as a fallback.
    exported = publish_campaign(settings, brief, out_dir, load_state(out_dir), http=BoomSession())
    assert exported["mode"] == "export_fallback"
    assert Path(exported["export"]["zip_path"]).is_file()
    assert load_state(out_dir)["clips"]["clip-01"]["status"] == STATUS_PUBLISH_FAILED

    retry = FakeSession(
        post=[FakeResponse(payload={"id": "container-2"}), FakeResponse(payload={"id": "media-2"})],
        get=[FakeResponse(payload={"status_code": "FINISHED"})],
    )
    second = publish_campaign(ready, brief, out_dir, load_state(out_dir), http=retry, sleep_fn=lambda _s: None)
    assert second["failed"] == []
    assert second["published"][0]["media_id"] == "media-2"
    assert load_state(out_dir)["clips"]["clip-01"]["status"] == STATUS_PUBLISHED


def test_sync_state_preserves_approval_when_valid_and_published_is_sticky(single_rendered_campaign) -> None:
    settings, brief, brief_path, out_dir = _ids(single_rendered_campaign)
    approve_clips(settings, brief, brief_path, None, accept_quality_review=True)
    report = json.loads((out_dir / "validation_report.json").read_text(encoding="utf-8"))

    synced = sync_state_with_report(out_dir, load_state(out_dir), report, brief_path)
    assert synced["clips"]["clip-01"]["status"] == STATUS_APPROVED
    assert synced["clips"]["clip-01"]["approval"] is not None

    bad_report = copy.deepcopy(report)
    bad_report["valid"] = False
    bad_report["clips"][0]["valid"] = False
    bad_report["clips"][0]["checks"].append({"id": "caption.x", "status": "fail", "message": "boom", "fix": "do it"})
    downgraded = sync_state_with_report(out_dir, load_state(out_dir), bad_report, brief_path)
    assert downgraded["clips"]["clip-01"]["status"] == STATUS_DRAFT
    assert downgraded["clips"]["clip-01"]["approval"] is None

    recovered = sync_state_with_report(out_dir, load_state(out_dir), report, brief_path)
    assert recovered["clips"]["clip-01"]["status"] == STATUS_VALIDATED  # re-approval required

    published_state = load_state(out_dir)
    published_state["clips"]["clip-01"]["status"] = STATUS_PUBLISHED
    published_state["clips"]["clip-01"]["publish"] = {"media_id": "media-9"}
    sticky = sync_state_with_report(out_dir, published_state, bad_report, brief_path)
    assert sticky["clips"]["clip-01"]["status"] == STATUS_PUBLISHED
    assert sticky["clips"]["clip-01"]["publish"] == {"media_id": "media-9"}
    assert sticky["clips"]["clip-01"]["validation"]["valid"] is False

def test_reject_blocks_approval_and_export_until_restored(single_rendered_campaign) -> None:
    settings, brief, brief_path, out_dir = _ids(single_rendered_campaign)
    result = reject_clips(
        settings, brief, brief_path, ["clip-01"], reason="Off-brand hook", rejected_by="reviewer"
    )
    assert result["rejected"] == ["clip-01"]
    entry = load_state(out_dir)["clips"]["clip-01"]
    assert entry["status"] == STATUS_REJECTED
    assert entry["rejection"]["by"] == "reviewer"
    assert entry["rejection"]["reason"] == "Off-brand hook"
    assert entry["approval"] is None

    with pytest.raises(WorkflowError, match="rejected"):
        approve_clips(settings, brief, brief_path, ["clip-01"], accept_quality_review=True)
    with pytest.raises(WorkflowError, match="No approved clips"):
        export_clips(settings, brief, out_dir, load_state(out_dir))

    again = reject_clips(settings, brief, brief_path, None, reason="duplicate")
    assert again["rejected"] == [] and again["already_rejected"] == ["clip-01"]

    restored = restore_clips(settings, brief, brief_path, ["clip-01"])
    assert restored["restored"] == ["clip-01"]
    assert restored["statuses"]["clip-01"] == STATUS_VALIDATED
    entry = load_state(out_dir)["clips"]["clip-01"]
    assert entry["status"] == STATUS_VALIDATED and entry["rejection"] is None

    # Restoration must not silently restore an obsolete approval.
    assert approve_clips(settings, brief, brief_path, ["clip-01"], accept_quality_review=True)["approved"] == ["clip-01"]


def test_rejecting_an_exported_clip_invalidates_the_export_package(single_rendered_campaign) -> None:
    settings, brief, brief_path, out_dir = _ids(single_rendered_campaign)
    approve_clips(settings, brief, brief_path, None, accept_quality_review=True)
    exported = export_clips(settings, brief, out_dir, load_state(out_dir))
    assert Path(exported["zip_path"]).is_file()

    result = reject_clips(settings, brief, brief_path, ["clip-01"], reason="Needs rework")
    assert result["invalidated_export"] is True
    assert not Path(exported["zip_path"]).exists()
    assert not (out_dir / "export").exists()
    entry = load_state(out_dir)["clips"]["clip-01"]
    assert entry["status"] == STATUS_REJECTED
    assert entry["approval"] is None and entry["export"] is None


def test_caption_edit_rerenders_revalidates_and_clears_approval(single_rendered_campaign) -> None:
    settings, brief, brief_path, out_dir = _ids(single_rendered_campaign)
    approve_clips(settings, brief, brief_path, None, accept_quality_review=True)
    before = json.loads((out_dir / "clips" / "clip-01" / "clip.json").read_text(encoding="utf-8"))

    result = edit_clip_caption(
        settings, brief, brief_path, "clip-01", "Our new spring drop is here.", edited_by="editor"
    )
    assert result["clip_id"] == "clip-01"
    assert result["valid"] is True
    assert result["status"] == STATUS_VALIDATED
    assert "Built for creators" in result["caption"]["body"]
    assert "#TestTag" in result["caption"]["text"] and "@test_brand" in result["caption"]["text"]

    meta = json.loads((out_dir / "clips" / "clip-01" / "clip.json").read_text(encoding="utf-8"))
    assert meta["caption"]["text"] == result["caption"]["text"]
    assert meta["edited"]["by"] == "editor" and meta["edited"]["rerendered"] is True
    assert meta["caption_history"][-1]["text"] == before["caption"]["text"]
    assert (out_dir / "clips" / "clip-01" / "caption.txt").read_text(encoding="utf-8").strip() == result["caption"]["text"]

    entry = load_state(out_dir)["clips"]["clip-01"]
    assert entry["status"] == STATUS_VALIDATED
    assert entry["approval"] is None


def test_exact_caption_edit_keeps_text_and_reports_missing_elements(single_rendered_campaign) -> None:
    settings, brief, brief_path, _out_dir = _ids(single_rendered_campaign)
    result = edit_clip_caption(
        settings, brief, brief_path, "clip-01", "Totally custom text.", exact=True
    )
    assert result["caption"]["text"] == "Totally custom text."
    failure_ids = {chk["id"] for chk in result["failures"]}
    assert "caption.mandatory_phrases" in failure_ids
    assert "caption.required_hashtags" in failure_ids
    assert result["valid"] is False
    assert result["status"] == STATUS_DRAFT


# ---------------------------------------------------------------------------
# quality-review acknowledgement safeguard
# ---------------------------------------------------------------------------


def _set_quality(
    out_dir: Path,
    *,
    decision: str,
    warnings: list[str],
    status: str,
    hard: list[str] | None = None,
) -> None:
    path = out_dir / "validation_report.json"
    report = json.loads(path.read_text(encoding="utf-8"))
    clip = next(item for item in report["clips"] if item["clip_id"] == "clip-01")
    check = next(item for item in clip["checks"] if item["id"] == "quality.assessment")
    check["status"] = status
    check["details"].update(
        {
            "decision": decision,
            "warnings": warnings,
            "hard_failures": hard or [],
            "release_ready": decision == "READY_FOR_HUMAN_REVIEW",
        }
    )
    path.write_text(json.dumps(report, indent=2), encoding="utf-8")


def test_ready_clip_approves_without_acknowledgement(single_rendered_campaign) -> None:
    settings, brief, brief_path, out_dir = _ids(single_rendered_campaign)
    _set_quality(out_dir, decision="READY_FOR_HUMAN_REVIEW", warnings=[], status="pass")
    result = approve_clips(settings, brief, brief_path, ["clip-01"])
    assert result["approved"] == ["clip-01"]


def test_revise_clip_requires_explicit_acknowledgement(single_rendered_campaign) -> None:
    settings, brief, brief_path, out_dir = _ids(single_rendered_campaign)
    _set_quality(out_dir, decision="REVISE", warnings=["hook", "audio"], status="warn")
    with pytest.raises(WorkflowError) as excinfo:
        approve_clips(settings, brief, brief_path, ["clip-01"])
    message = str(excinfo.value)
    assert "REVISE" in message
    assert "hook" in message and "audio" in message
    assert "--accept-quality-review" in message


def test_revise_clip_approves_with_acknowledgement_and_records_it(single_rendered_campaign) -> None:
    settings, brief, brief_path, out_dir = _ids(single_rendered_campaign)
    _set_quality(out_dir, decision="REVISE", warnings=["hook", "audio"], status="warn")
    result = approve_clips(settings, brief, brief_path, ["clip-01"], accept_quality_review=True)
    assert result["approved"] == ["clip-01"]
    entry = load_state(out_dir)["clips"]["clip-01"]
    acknowledgement = entry["approval"]["quality_acknowledgement"]
    assert acknowledgement["decision"] == "REVISE"
    assert acknowledgement["warnings"] == ["hook", "audio"]
    assert acknowledgement["accepted_by"] == "cli-user"


def test_reject_quality_decision_cannot_be_overridden(single_rendered_campaign) -> None:
    settings, brief, brief_path, out_dir = _ids(single_rendered_campaign)
    _set_quality(out_dir, decision="REJECT", warnings=[], status="fail", hard=["placeholders"])
    with pytest.raises(WorkflowError, match="REJECT"):
        approve_clips(settings, brief, brief_path, ["clip-01"], accept_quality_review=True)


def test_hard_validation_failure_remains_blocking(single_rendered_campaign) -> None:
    settings, brief, brief_path, out_dir = _ids(single_rendered_campaign)
    state = load_state(out_dir)
    state["clips"]["clip-01"]["validation"]["valid"] = False
    from clipagent.workflow import save_state

    save_state(out_dir, state)
    with pytest.raises(WorkflowError):
        approve_clips(settings, brief, brief_path, ["clip-01"], accept_quality_review=True)


def test_direct_export_cannot_bypass_acknowledgement(single_rendered_campaign) -> None:
    settings, brief, brief_path, out_dir = _ids(single_rendered_campaign)
    _set_quality(out_dir, decision="REVISE", warnings=["hook"], status="warn")
    state = load_state(out_dir)
    state["clips"]["clip-01"]["status"] = STATUS_APPROVED
    state["clips"]["clip-01"]["approval"] = {"by": "legacy", "at": "2026-01-01T00:00:00Z"}
    from clipagent.workflow import save_state

    save_state(out_dir, state)
    with pytest.raises(WorkflowError, match="REVISE"):
        export_clips(settings, brief, out_dir, state, clip_ids=["clip-01"])


def test_export_requires_recorded_quality_assessment(single_rendered_campaign) -> None:
    settings, brief, brief_path, out_dir = _ids(single_rendered_campaign)
    approve_clips(settings, brief, brief_path, None, accept_quality_review=True)
    report_path = out_dir / "validation_report.json"
    report = json.loads(report_path.read_text(encoding="utf-8"))
    clip = next(item for item in report["clips"] if item["clip_id"] == "clip-01")
    clip["checks"] = [check for check in clip["checks"] if check["id"] != "quality.assessment"]
    report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    state = load_state(out_dir)
    with pytest.raises(WorkflowError, match="no valid quality assessment"):
        export_clips(settings, brief, out_dir, state)


def test_publish_log_missing_and_empty_are_distinct(tmp_path) -> None:
    from clipagent.workflow import _load_publish_log, _publish_log_path

    assert _load_publish_log(tmp_path)["exists"] is False
    _publish_log_path(tmp_path).write_text('{"published": {}}', encoding="utf-8")
    data = _load_publish_log(tmp_path)
    assert data["exists"] is True and data["published"] == {}


@pytest.mark.parametrize("content", ["{bad", "[]", '{"published": []}'])
def test_publish_log_corrupt_fails_closed(tmp_path, content) -> None:
    from clipagent.workflow import _load_publish_log, _publish_log_path

    _publish_log_path(tmp_path).write_text(content, encoding="utf-8")
    with pytest.raises(WorkflowError, match="Publishing history"):
        _load_publish_log(tmp_path)


def test_publish_log_unreadable_bytes_fails_closed(tmp_path) -> None:
    from clipagent.workflow import _load_publish_log, _publish_log_path

    _publish_log_path(tmp_path).write_bytes(b"\xff\xfe\x00")
    with pytest.raises(WorkflowError, match="Publishing history"):
        _load_publish_log(tmp_path)


def test_export_refuses_existing_destination(single_rendered_campaign) -> None:
    settings, brief, brief_path, out_dir = _ids(single_rendered_campaign)
    approve_clips(settings, brief, brief_path, None, accept_quality_review=True)
    export_clips(settings, brief, out_dir, load_state(out_dir))
    with pytest.raises(WorkflowError, match="already exists"):
        export_clips(settings, brief, out_dir, load_state(out_dir))
    result = export_clips(settings, brief, out_dir, load_state(out_dir), overwrite=True)
    assert result["clips"]


def test_publish_refuses_corrupt_history(single_rendered_campaign, tmp_path) -> None:
    settings, brief, brief_path, out_dir = _ids(single_rendered_campaign)
    approve_clips(settings, brief, brief_path, None, accept_quality_review=True)
    (out_dir / "publish_log.json").write_text("{bad", encoding="utf-8")
    with pytest.raises(WorkflowError, match="Publishing history"):
        publish_campaign(ready_settings(tmp_path), brief, out_dir, load_state(out_dir))


def test_publish_log_populated_history_is_loaded(tmp_path) -> None:
    from clipagent.workflow import _load_publish_log, _publish_log_path

    _publish_log_path(tmp_path).write_text(
        '{"published": {"clip-01": {"media_id": "m1"}}}', encoding="utf-8"
    )
    data = _load_publish_log(tmp_path)
    assert data["exists"] is True
    assert data["published"]["clip-01"]["media_id"] == "m1"


def test_publish_log_unreadable_file_fails_closed(tmp_path, monkeypatch) -> None:
    from clipagent.workflow import _load_publish_log, _publish_log_path

    path = _publish_log_path(tmp_path)
    path.write_text('{"published": {}}', encoding="utf-8")

    def broken_read(self, *args, **kwargs):
        raise OSError("access denied")

    monkeypatch.setattr(type(path), "read_text", broken_read)
    with pytest.raises(WorkflowError, match="Publishing history"):
        _load_publish_log(tmp_path)
