"""Tests for the integrated Instagram creative skill (clipagent/creative.py)."""

from __future__ import annotations

from pathlib import Path

from clipagent import creative

ROOT = Path(__file__).resolve().parent.parent
SKILL = ROOT / ".opencode" / "skills" / "instagram-creative" / "SKILL.md"


# ---------------------------------------------------------------------------
# hooks
# ---------------------------------------------------------------------------


def test_hook_score_rewards_specific_hook_and_flags_greeting():
    strong = creative.score_hook("I lost $18,000 because of one missing contract clause.")
    weak = creative.score_hook("Hey guys, today I wanted to talk about content strategy.")
    assert strong["score"] > weak["score"]
    assert strong["verdict"] in {"STRONG", "OK"}
    assert weak["verdict"] == "WEAK"
    assert weak["flags"], "greeting must be a dealbreaker"
    assert "does not predict views" in strong["caveat"]


def test_hook_stop_scrolling_is_a_dealbreaker():
    result = creative.score_hook("Stop scrolling if you want to grow on Instagram.")
    assert any("stop scrolling" in flag.lower() for flag in result["flags"])


def test_rank_hooks_is_descending_and_keeps_all():
    ranked = creative.rank_hooks(
        ["Hey guys welcome back", "I lost $18,000 on one contract", "Nobody tells you this"]
    )
    assert len(ranked) == 3
    assert [item["score"] for item in ranked] == sorted((item["score"] for item in ranked), reverse=True)


def test_hook_candidates_are_ranked_and_bounded():
    candidates = creative.hook_candidates("Roblox game development", limit=3)
    assert len(candidates) == 3
    assert all(isinstance(item, str) and item.strip() for item in candidates)


def test_hook_candidates_never_leak_template_placeholders():
    for topic in ("Roblox game development", "ForgeGUI MCP Showcase", "short-form editing"):
        for hook in creative.hook_candidates(topic, limit=5):
            assert "{" not in hook and "}" not in hook


def test_camelcase_brand_names_count_as_concrete():
    with_brand = creative.detect_ai_tells("ForgeGUI MCP made this Roblox game")
    without = creative.detect_ai_tells("Made this game")
    assert with_brand["scores"]["SPECIFICITY"] > without["scores"]["SPECIFICITY"]


def test_hook_variants_come_from_caption_text():
    caption = "me and bro built Titan Slayers, a Roblox game, with ForgeGUI MCP."
    variants = creative.hook_variants_from_caption(caption)
    assert variants
    assert all(variant in caption for variant in variants)


# ---------------------------------------------------------------------------
# captions
# ---------------------------------------------------------------------------


def test_caption_rejects_hashtag_wall_and_first_line_tag():
    wall = creative.caption_checks("Great post! #a #b #c #d #e #f #g")
    assert wall["verdict"] == "FIX"
    assert any(check["check"] == "HASHTAGS" and check["status"] == "FAIL" for check in wall["checks"])
    first_tag = creative.caption_checks("#hook first line\nrest of caption")
    assert any(check["check"] == "FIRST LINE" and check["status"] == "FAIL" for check in first_tag["checks"])


def test_caption_visible_window_and_keywords():
    text = "A" * 200
    result = creative.caption_checks(text, keywords=["missing-term"])
    assert result["truncated"] is True
    assert len(result["visible"]) == creative.FEED_TRUNCATE
    search = [check for check in result["checks"] if check["check"] == "SEARCH TERMS"][0]
    assert search["status"] == "FAIL"


def test_caption_good_text_is_ready_or_review():
    result = creative.caption_checks(
        "We built this Roblox game with ForgeGUI MCP. What would you build?",
        keywords=["ForgeGUI"],
    )
    assert result["verdict"] in {"READY", "REVIEW"}
    assert any(check["check"] == "ONE ASK" and check["status"] == "PASS" for check in result["checks"])


# ---------------------------------------------------------------------------
# beats
# ---------------------------------------------------------------------------


def test_beat_sheet_times_lines_and_flags_long_hook():
    script = (
        "I lost eighteen thousand dollars because of one missing contract clause and nobody warned me about it at all.\n"
        "Here is the exact clause I now put in every single freelance agreement I sign.\n"
        "Payment on delivery, not on approval."
    )
    sheet = creative.beat_sheet(script, target_seconds=30)
    assert len(sheet["beats"]) == 3
    assert sheet["beats"][0]["start"] == 0.0
    assert sheet["beats"][-1]["end"] == sheet["estimated_seconds"]
    assert any("past the 3s mark" in flag for flag in sheet["flags"])
    assert sheet["delta_seconds"] == round(30 - sheet["estimated_seconds"], 2)


def test_beat_sheet_detects_loop_and_no_loop():
    looped = creative.beat_sheet("One contract clause saved me.\nThen I read it twice.\nThat clause saved me again.")
    assert not any(flag.startswith("No loop") for flag in looped["flags"])
    unlooped = creative.beat_sheet("One contract clause saved me.\nThen I read it twice.\nTotally different ending.")
    assert any(flag.startswith("No loop") for flag in unlooped["flags"])


# ---------------------------------------------------------------------------
# humanizer / detector
# ---------------------------------------------------------------------------


def test_humanize_removes_invisible_typography_and_slop():
    raw = "In today\u2019s video\u200b I delve into the seamless \u2014 game-changer."
    result = creative.humanize_text(raw)
    cleaned = result["text"]
    assert "\u200b" not in cleaned
    assert "\u2014" not in cleaned
    assert "\u2019" not in cleaned
    assert "delve into" not in cleaned.lower()
    assert "game-changer" not in cleaned.lower()
    assert result["changes"]


def test_detector_improves_after_humanizing():
    raw = "In today\u2019s video, I delve into the seamless algorithm \u2014 it\u2019s not just content, it\u2019s leverage."
    before = creative.detect_ai_tells(raw)
    after = creative.detect_ai_tells(creative.humanize_text(raw)["text"])
    assert after["overall"] >= before["overall"]
    assert "not-a-detector-api" not in after  # sanity: caveat is prose
    assert "detector" in after["caveat"]


def test_detector_flags_structural_tells():
    result = creative.detect_ai_tells("It's not just a tool, but a platform. Fast, cheap, and reliable.")
    assert "not-just-X-but-Y" in result["tells"]
    assert "rule-of-three triad" in result["tells"]


# ---------------------------------------------------------------------------
# skill packaging and offline guarantee
# ---------------------------------------------------------------------------


def test_skill_file_exists_with_attribution_and_license():
    text = SKILL.read_text(encoding="utf-8")
    assert "Jakeschincariol/instagram-agent-skill" in text
    assert "MIT" in text
    assert "Jake Schincariol" in text
    assert "no posting" in text.lower() or "does not post" in text.lower()


def test_creative_module_has_no_network_imports():
    source = (ROOT / "clipagent" / "creative.py").read_text(encoding="utf-8")
    for forbidden in ("import requests", "import urllib", "import httpx", "import socket", "import subprocess"):
        assert forbidden not in source


def test_hook_provenance_marks_title_only_claims():
    prov = creative.hook_provenance(
        "Everything you know about ForgeGUI MCP Showcase is wrong",
        caption="we built a Roblox game",
        topic="ForgeGUI MCP Showcase",
    )
    assert prov["source"] == "template"
    assert prov["evidence"] == "ForgeGUI MCP Showcase"
    assert prov["verification"] == "unsupported_claim"
    assert "wrong" in prov["unsupported_claims"]
    assert "does not support" in prov["reason"]


def test_hook_provenance_caption_is_not_visual_proof():
    caption = "me and bro built Titan Slayers, a Roblox game, with ForgeGUI MCP."
    hook = creative.hook_variants_from_caption(caption)[0]
    prov = creative.hook_provenance(hook, caption=caption, topic="Titan Slayers")
    assert prov["source"] == "caption"
    assert prov["verification"] == "caption_backed_visual_unverified"
    assert "does not prove a visual event" in prov["reason"]


def test_hook_provenance_flags_invented_number():
    prov = creative.hook_provenance("I lost $18,000", caption="we built a game", topic="game")
    assert any(claim.startswith("numbers:") for claim in prov["unsupported_claims"])
    assert prov["verification"] == "unsupported_claim"


def test_rank_hook_proposals_prefers_supported_and_has_neutral_fallback():
    props = creative.rank_hook_proposals("ForgeGUI MCP Showcase", "we built a Roblox game with ForgeGUI MCP")
    assert props
    assert props[0]["provenance"]["verification"] != "unsupported_claim"
    fallback = creative.rank_hook_proposals("", "")
    assert fallback[0]["source"] == "neutral_fallback"
