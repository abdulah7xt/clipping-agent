"""Real-browser proof of the offline review workstation using local Chrome CDP.

Skipped honestly when no Chrome/Edge executable is installed. No paid service,
external upload or third-party automation package is used.
"""

from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path

import pytest

from clipagent.cli import main
from clipagent.editorial_package import EDITORIAL_FIELDS, prepare_evaluation_package
from clipagent.editorial_ratings import save_editorial_ratings
from clipagent.external_eval import save_external_evaluation
from clipagent.framing_previews import MODES, ensure_framing_previews
from clipagent.review import review_path, write_review_page

from browser_cdp import BrowserError, ChromeBrowser, find_browser

pytestmark = pytest.mark.skipif(find_browser() is None, reason="no local Chrome/Edge executable for real browser proof")


def _ids(part):
    return part["settings"], part["brief"], part["brief_path"], part["out_dir"]


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _report(clip_id: str, digest: str, evaluator: str, verdict: str) -> dict:
    return {
        "evaluator": evaluator,
        "evaluated_at": "2026-12-23",
        "clip_id": clip_id,
        "clip_sha256": digest,
        "hook_assessment": "hook describes the opening accurately",
        "story_and_pacing": "opening lands, middle slows slightly",
        "audio_and_music": "game audio and effects are audible",
        "framing": "main subject stays inside the vertical crop",
        "timestamped_findings": [{"timestamp": 0.5, "finding": "opening frame", "severity": "info"}],
        "suggested_changes": ["tighten the middle"],
        "confidence": "medium",
        "overall_verdict": verdict,
    }


def _isolate(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("CLIPAGENT_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("CLIPAGENT_OUT_DIR", str(tmp_path / "out"))
    monkeypatch.setenv("CLIPAGENT_CAMPAIGNS_DIR", str(tmp_path / "campaigns"))
    monkeypatch.setenv("PUBLISH_ENABLED", "false")
    monkeypatch.setenv("LOG_LEVEL", "INFO")
    for key in ("IG_ACCESS_TOKEN", "IG_USER_ID", "IG_MEDIA_BASE_URL", "LLM_API_KEY"):
        monkeypatch.setenv(key, "")


def test_real_browser_review_play_seek_download_import_and_reload(
    monkeypatch, tmp_path, single_rendered_campaign
) -> None:
    _isolate(monkeypatch, tmp_path)
    settings, brief, brief_path, out_dir = _ids(single_rendered_campaign)
    digest = _sha256(out_dir / "clips" / "clip-01" / "clip.mp4")
    state_before = (out_dir / "state.json").read_bytes()

    package = prepare_evaluation_package(settings, brief, clip_ids=["clip-01"])
    previews = ensure_framing_previews(settings, brief, clip_ids=["clip-01"])
    save_external_evaluation(out_dir, _report("clip-01", digest, "Retensis", "KEEP"))
    save_external_evaluation(out_dir, _report("clip-01", digest, "Kabo", "REVISE"))
    template = json.loads((package / "rating-template.json").read_text(encoding="utf-8"))
    for clip in template["clips"]:
        clip["reviewer"] = "Browser Test Rating Fixture (not a human owner rating)"
        clip["reviewed_at"] = "2026-12-23"
        clip["ratings"] = {name: 3 for name in EDITORIAL_FIELDS}
        clip["overall_decision"] = "REVISE"
        clip["timestamped_observations"] = [{"timestamp": 0.5, "observation": "fixture observation"}]
    save_editorial_ratings(out_dir, template)
    page_path = write_review_page(settings, brief, out_dir, brief_arg=str(brief_path))
    assert page_path == review_path(out_dir)

    download_dir = tmp_path / "chrome-downloads"
    with ChromeBrowser(download_dir=download_dir) as browser:
        browser.navigate(page_path.as_uri())
        assert browser.evaluate("location.protocol") == "file:"
        assert browser.evaluate("document.querySelectorAll('script[src], link[href]').length") == 0
        assert browser.evaluate("document.querySelectorAll('article.clip').length") == 1
        assert browser.evaluate("!!document.querySelector('.framing-previews .preview-grid')")
        assert browser.evaluate("!!document.querySelector('.timeline table')")
        assert browser.evaluate("!!document.querySelector('.evaluation-workflow .comparison')")
        assert browser.evaluate("document.querySelector('#saved-editorial-ratings').textContent.includes('HUMAN RATINGS ONLY')")

        # Real browser media decode: metadata, play, pause, seek.
        browser.wait_until(
            "document.querySelector('article#clip-01 .video video').readyState >= 2", timeout=30
        )
        meta = browser.evaluate(
            "(() => { const v = document.querySelector('article#clip-01 .video video');"
            " return {duration: v.duration, w: v.videoWidth, h: v.videoHeight, err: v.error && v.error.code,"
            " src: v.currentSrc}; })()"
        )
        assert meta["duration"] > 0 and meta["err"] is None
        assert (meta["w"], meta["h"]) == (270, 480)
        assert meta["src"].startswith("file://")

        play_state = browser.evaluate(
            "(async () => {"
            " const v = document.querySelector('article#clip-01 .video video');"
            " v.muted = true; v.currentTime = 0;"
            " await v.play();"
            " await new Promise(r => setTimeout(r, 700));"
            " return {paused: v.paused, ct: v.currentTime, rs: v.readyState};"
            "})()"
        )
        assert play_state["paused"] is False and play_state["ct"] > 0.2, play_state
        paused = browser.evaluate(
            "(() => { const v = document.querySelector('article#clip-01 .video video');"
            " v.pause(); return {paused: v.paused, ct: v.currentTime}; })()"
        )
        time.sleep(0.25)
        paused_after = browser.evaluate(
            "document.querySelector('article#clip-01 .video video').currentTime"
        )
        assert paused["paused"] is True
        assert abs(paused_after - paused["ct"]) < 0.15

        # Click a real timeline timestamp button via browser mouse input and verify seeking.
        target_time = browser.evaluate(
            "(() => {"
            " const v = document.querySelector('article#clip-01 .video video');"
            " const buttons = Array.from(document.querySelectorAll('button.seek[data-seek-target=\"clip-01\"]'));"
            " const found = buttons.map(b => ({b, t: parseFloat(b.getAttribute('data-seek-time'))}))"
            "   .filter(x => isFinite(x.t) && x.t > 0.2 && x.t <= v.duration + 0.01)"
            "   .sort((a,b) => a.t - b.t)[0];"
            " if (!found) return null;"
            " found.b.id = 'browser-seek-target'; return found.t;"
            "})()"
        )
        assert target_time is not None and target_time > 0.2
        browser.click_element("#browser-seek-target")
        time.sleep(0.3)
        seeked = browser.evaluate(
            "(() => { const v = document.querySelector('article#clip-01 .video video');"
            " return {ct: v.currentTime, duration: v.duration}; })()"
        )
        assert abs(seeked["ct"] - min(target_time, seeked["duration"])) < 0.5, seeked

        # Comparative framing previews are real playable videos in the browser.
        rendered_modes = browser.evaluate(
            "Array.from(document.querySelectorAll('video[data-preview-mode]'))"
            ".map(v => v.getAttribute('data-preview-mode'))"
        )
        assert sorted(rendered_modes) == sorted(MODES), rendered_modes
        browser.wait_until(
            "Array.from(document.querySelectorAll('video[data-preview-mode]'))"
            ".every(v => v.readyState >= 1)",
            timeout=30,
        )
        preview_meta = browser.evaluate(
            "Array.from(document.querySelectorAll('video[data-preview-mode]')).map(v => ({"
            " mode: v.getAttribute('data-preview-mode'), duration: v.duration,"
            " w: v.videoWidth, h: v.videoHeight, err: v.error && v.error.code, src: v.currentSrc}))"
        )
        for item in preview_meta:
            assert item["duration"] and item["duration"] > 0 and item["err"] is None, item
            assert (item["w"], item["h"]) == (1080, 1920), item
            assert item["src"].startswith("file://")
        preview_play = browser.evaluate(
            "(async () => {"
            " const v = document.querySelector('video[data-preview-mode=\"crop\"]');"
            " v.muted = true; await v.play();"
            " await new Promise(r => setTimeout(r, 600));"
            " const ct = v.currentTime; const paused = v.paused; v.pause();"
            " return {ct, paused, rs: v.readyState};"
            "})()"
        )
        assert preview_play["paused"] is False and preview_play["ct"] > 0.15, preview_play
        assert previews.is_dir()

        # Use real DOM controls to compose a review session, then click download via mouse input.
        browser.evaluate(
            "(() => {"
            " const name = document.getElementById('reviewer-name');"
            " name.value = 'Browser Acceptance Reviewer';"
            " name.dispatchEvent(new Event('input', {bubbles: true}));"
            " const root = document.querySelector('[data-review-clip=\"clip-01\"]');"
            " const decision = root.querySelector('select[data-field=\"decision\"]');"
            " decision.value = 'NEEDS_REVISION';"
            " decision.dispatchEvent(new Event('change', {bubbles: true}));"
            " const notes = root.querySelector('textarea[data-field=\"notes\"]');"
            " notes.value = 'Browser-selected note: keep the hook, tighten pacing.';"
            " notes.dispatchEvent(new Event('input', {bubbles: true}));"
            "})()"
        )
        browser.click_element("#download-review")
        downloaded = browser.wait_for_download("review-session.json", timeout=20)
        session = json.loads(downloaded.read_text(encoding="utf-8"))
        assert session["campaign_id"] == brief.campaign_id
        assert session["reviewer"] == "Browser Acceptance Reviewer"
        assert session["clips"] == [
            {
                "clip_id": "clip-01",
                "clip_sha256": digest,
                "decision": "NEEDS_REVISION",
                "notes": "Browser-selected note: keep the hook, tighten pacing.",
            }
        ]
        assert browser.evaluate("document.getElementById('review-status').textContent") == (
            "Downloaded review-session.json."
        )

        # Import the exact downloaded artifact and reload the review page in the browser.
        assert main(["record-review", str(brief_path), "--file", str(downloaded)]) == 0
        assert (out_dir / "state.json").read_bytes() == state_before
        browser.reload()
        saved_text = browser.wait_until(
            "(() => { const el = document.querySelector('#saved-reviews');"
            " return el && el.textContent.includes('Browser Acceptance Reviewer') ? el.textContent : ''; })()",
            timeout=20,
        )
        assert "Browser-selected note: keep the hook, tighten pacing." in saved_text
        assert "NEEDS_REVISION" in saved_text
        assert "CURRENT" in saved_text
        assert digest[:12] in saved_text
        assert browser.evaluate(
            "Array.from(document.querySelectorAll('#saved-reviews .saved-record span')).some(s => s.textContent === 'CURRENT')"
        )
        # The imported review never changed production approval status.
        state = json.loads((out_dir / "state.json").read_text(encoding="utf-8"))
        assert state["clips"]["clip-01"].get("approval") is None
        assert state["clips"]["clip-01"]["status"] == "validated"
