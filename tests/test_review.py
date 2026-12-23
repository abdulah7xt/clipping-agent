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
