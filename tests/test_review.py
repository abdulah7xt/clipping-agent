import json

from clipagent.review import build_review_html, review_path, write_review_page
from clipagent.workflow import STATUS_REJECTED, approve_clips, load_state, reject_clips


def _ids(part):
    return part["settings"], part["brief"], part["brief_path"], part["out_dir"]


def test_review_page_contains_video_caption_status_and_actions(single_rendered_campaign) -> None:
    settings, brief, brief_path, out_dir = _ids(single_rendered_campaign)
    approve_clips(settings, brief, brief_path, None, accept_quality_review=True)
    reject_clips(
        settings, brief, brief_path, ["clip-01"], reason="Hook is weak <script>alert(1)</script>", rejected_by="rev"
    )

    page = write_review_page(settings, brief, out_dir, brief_arg=str(brief_path))
    assert page == review_path(out_dir)
    assert page.is_file()
    html = page.read_text(encoding="utf-8")

    assert "clips/clip-01/clip.mp4" in html
    assert "clip-01" in html
    assert "rejected" in html
    assert "Hook is weak" in html
    # User-supplied rejection text is escaped, never raw HTML.
    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;" in html
    # Beginner actions are spelled out with copy-paste commands.
    assert "python -m clipagent caption" in html
    assert "python -m clipagent approve" in html
    assert "python -m clipagent reject" in html
    assert "python -m clipagent restore" in html
    assert "Nothing on this page publishes anything" in html


def test_review_page_reports_overall_validation_and_missing_clips(single_rendered_campaign) -> None:
    settings, brief, _brief_path, out_dir = _ids(single_rendered_campaign)
    html = build_review_html(settings, brief, out_dir)
    report = json.loads((out_dir / "validation_report.json").read_text(encoding="utf-8"))
    if report.get("valid"):
        assert "Overall validation: <strong class=\"pass\">PASS</strong>" in html
    else:
        assert "Overall validation: <strong class=\"fail\">FAIL</strong>" in html
    assert "Built for creators" in html

    # A campaign without rendered clips still renders a helpful page.
    empty = out_dir / "not-run"
    empty.mkdir()
    state = load_state(empty, brief.campaign_id)
    html_empty = build_review_html(settings, brief, empty, state=state)
    assert "No clips have been rendered yet" in html_empty
    assert "python -m clipagent run" in html_empty


def _write_sheet(out_dir, campaign_id="sheet-camp", candidates=None) -> dict:
    evaluation = out_dir / "evaluation"
    evaluation.mkdir(parents=True, exist_ok=True)
    sheet = {
        "version": 1,
        "campaign_id": campaign_id,
        "candidates": candidates
        if candidates is not None
        else [{"clip_id": "clip-01", "start": 0.0, "end": 4.0, "total_score": 42.0, "interest_score": 0.7}],
    }
    (evaluation / "rating-sheet.json").write_text(json.dumps(sheet), encoding="utf-8")
    return sheet


def test_review_page_explains_when_no_rating_sheet_exists(single_rendered_campaign) -> None:
    settings, brief, _brief_path, out_dir = _ids(single_rendered_campaign)
    html = build_review_html(settings, brief, out_dir)
    assert "No rating sheet yet" in html
    assert 'id="download-ratings"' not in html
    assert "data-rating-clip" not in html


def test_review_page_rating_controls_export_valid_submission(single_rendered_campaign) -> None:
    import re

    from clipagent.evaluation import validate_submission

    settings, brief, _brief_path, out_dir = _ids(single_rendered_campaign)
    sheet = _write_sheet(out_dir, campaign_id=brief.campaign_id)
    html = build_review_html(settings, brief, out_dir)
    assert 'id="download-ratings"' in html
    assert 'data-rating-clip="clip-01"' in html
    for field in ("interest", "context", "completeness", "redundancy", "comments"):
        assert f'data-field="{field}"' in html
    match = re.search(r'<script type="application/json" id="rating-template">(.*?)</script>', html, re.DOTALL)
    template = json.loads(match.group(1))
    assert template["campaign_id"] == brief.campaign_id
    assert [item["clip_id"] for item in template["candidates"]] == ["clip-01"]
    assert template["candidates"][0]["ratings"]["interest"] is None  # blanks stay blank
    assert validate_submission(sheet, template)["ok"] is True
    # Offline, self-contained page: no external scripts or assets.
    assert "<script src" not in html
    assert "http://" not in html and "https://" not in html


def test_review_page_rejects_invalid_rating_sheet(single_rendered_campaign) -> None:
    settings, brief, _brief_path, out_dir = _ids(single_rendered_campaign)
    evaluation = out_dir / "evaluation"
    evaluation.mkdir(exist_ok=True)
    (evaluation / "rating-sheet.json").write_text('{"version": 1, "campaign_id": "x", "candidates": "bad"}', encoding="utf-8")
    html = build_review_html(settings, brief, out_dir)
    assert "is not usable for this campaign" in html
    assert "candidates must be a list" in html
    assert "python -m clipagent evaluate" in html
    assert 'id="download-ratings"' not in html


def test_review_page_hides_controls_for_other_campaign_versions_and_duplicates(single_rendered_campaign) -> None:
    settings, brief, _brief_path, out_dir = _ids(single_rendered_campaign)
    _write_sheet(out_dir, campaign_id="some-other-campaign")
    html = build_review_html(settings, brief, out_dir)
    assert "campaign id mismatch" in html
    assert 'id="download-ratings"' not in html
    assert "data-rating-clip" not in html


def test_review_page_rejects_boolean_version_and_duplicate_ids(single_rendered_campaign) -> None:
    settings, brief, _brief_path, out_dir = _ids(single_rendered_campaign)
    sheet = _write_sheet(out_dir, campaign_id=brief.campaign_id)
    sheet["version"] = True
    (out_dir / "evaluation" / "rating-sheet.json").write_text(json.dumps(sheet), encoding="utf-8")
    html = build_review_html(settings, brief, out_dir)
    assert "schema version must be the integer 1" in html
    assert 'id="download-ratings"' not in html

    sheet["version"] = 1
    sheet["candidates"] = [{"clip_id": "clip-01"}, {"clip_id": "clip-01"}]
    (out_dir / "evaluation" / "rating-sheet.json").write_text(json.dumps(sheet), encoding="utf-8")
    html = build_review_html(settings, brief, out_dir)
    assert "duplicate clip_id" in html
    assert 'id="download-ratings"' not in html


def test_review_page_handles_empty_and_inconsistent_candidates(single_rendered_campaign) -> None:
    settings, brief, _brief_path, out_dir = _ids(single_rendered_campaign)
    _write_sheet(out_dir, campaign_id=brief.campaign_id, candidates=[])
    html = build_review_html(settings, brief, out_dir)
    assert "no candidates in the rating sheet" in html
    assert 'id="download-ratings"' not in html

    _write_sheet(out_dir, campaign_id=brief.campaign_id, candidates=[{"clip_id": "clip-99"}])
    html = build_review_html(settings, brief, out_dir)
    assert "is not in the current campaign selection" in html
    assert 'id="download-ratings"' not in html


def test_rating_scale_labels_are_explicit(single_rendered_campaign) -> None:
    settings, brief, _brief_path, out_dir = _ids(single_rendered_campaign)
    _write_sheet(out_dir, campaign_id=brief.campaign_id)
    html = build_review_html(settings, brief, out_dir)
    assert "1 - distinct" in html
    assert "5 - highly redundant (worse)" in html
    assert "1 - not interesting" in html
    assert "5 - very interesting" in html
    assert "1 - cut off" in html
    assert "5 - complete moment" in html
    assert "1 - needs prior context" in html
    assert "5 - understandable on its own" in html
    assert "1 - 5" not in html


def test_json_for_html_escapes_script_breaks() -> None:
    from clipagent.review import _json_for_html

    payload = _json_for_html({"campaign_id": "</script><script>alert(1)</script> &"})
    assert "</script>" not in payload
    assert "\\u003c/script" in payload
    assert "\\u0026" in payload


def test_review_page_does_not_change_campaign_artifacts(single_rendered_campaign) -> None:
    settings, brief, _brief_path, out_dir = _ids(single_rendered_campaign)
    _write_sheet(out_dir)
    paths = [out_dir / "state.json", out_dir / "selection.json", out_dir / "evaluation" / "rating-sheet.json"]
    before = {str(path): path.read_bytes() for path in paths}
    write_review_page(settings, brief, out_dir)
    after = {str(path): path.read_bytes() for path in paths}
    assert before == after
    assert not (out_dir / "evaluation" / "submissions").exists()


def test_review_page_shows_third_party_evaluations(single_rendered_campaign) -> None:
    from clipagent.external_eval import save_external_evaluation

    settings, brief, _brief_path, out_dir = _ids(single_rendered_campaign)
    save_external_evaluation(
        out_dir,
        {
            "evaluator": "Retensis",
            "evaluated_at": "2026-12-23",
            "clip_id": "clip-01",
            "clip_sha256": "x",
            "hook_assessment": "hook does not match",
            "story_and_pacing": "slow middle",
            "audio_and_music": "music too loud",
            "framing": "subject cut off",
            "timestamped_findings": [{"timestamp": 1.0, "finding": "opening flash", "severity": "minor"}],
            "suggested_changes": ["shorten the opening"],
            "confidence": "medium",
            "overall_verdict": "REVISE",
        },
    )
    html = build_review_html(settings, brief, out_dir)
    assert "Third-party evaluation (opinion)" in html
    assert "Retensis" in html
    assert "opening flash" in html
    assert "1.0s" in html


def test_stale_external_evaluation_is_kept_but_not_shown_as_current(single_rendered_campaign) -> None:
    from clipagent.external_eval import save_external_evaluation

    settings, brief, _brief_path, out_dir = _ids(single_rendered_campaign)
    path = save_external_evaluation(
        out_dir,
        {
            "evaluator": "Retensis",
            "evaluated_at": "2026-12-23",
            "clip_id": "clip-01",
            "clip_sha256": "0" * 64,
            "hook_assessment": "old hook note",
            "story_and_pacing": "old pacing note",
            "audio_and_music": "old audio note",
            "framing": "old framing note",
            "timestamped_findings": [{"timestamp": 1.0, "finding": "old finding", "severity": "minor"}],
            "suggested_changes": ["old change"],
            "confidence": "low",
            "overall_verdict": "REJECT",
        },
    )
    html = build_review_html(settings, brief, out_dir)
    assert "Historical third-party evaluations" in html
    assert "STALE" in html
    assert "not current feedback" in html
    assert "the clip media changed" in html
    assert path.is_file()  # never deleted automatically


def test_review_page_shows_real_storyboard_when_present(single_rendered_campaign) -> None:
    from clipagent.frames import clip_storyboard

    settings, brief, _brief_path, out_dir = _ids(single_rendered_campaign)
    clip_storyboard(
        settings, out_dir / "clips" / "clip-01" / "clip.mp4", out_dir / "storyboards" / "clip-01", max_frames=4
    )
    html = build_review_html(settings, brief, out_dir)
    assert "Storyboard (real frames" in html
    assert 'src="storyboards/clip-01/' in html
    assert "Clip t" in html and "Source t" in html


def test_review_page_offers_review_session_export(single_rendered_campaign) -> None:
    import hashlib
    import re

    from clipagent.review_session import validate_review_session

    settings, brief, _brief_path, out_dir = _ids(single_rendered_campaign)
    html = build_review_html(settings, brief, out_dir)
    assert 'id="download-review"' in html
    assert 'data-review-clip="clip-01"' in html
    assert "never approves" in html
    match = re.search(r'<script type="application/json" id="review-template">(.*?)</script>', html, re.DOTALL)
    template = json.loads(match.group(1))
    template["reviewer"] = "Owner"
    current = {
        "clip-01": {
            "sha256": hashlib.sha256((out_dir / "clips" / "clip-01" / "clip.mp4").read_bytes()).hexdigest()
        }
    }
    assert validate_review_session(template, campaign_id=brief.campaign_id, current_clips=current) == []
