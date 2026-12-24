"""Focused tests for grounded hooks, unsupported-claim exclusion and gates."""

from __future__ import annotations

from clipagent import creative
from clipagent.quality_assessment import (
    FAIL,
    PASS,
    WARN,
    _alignment_component,
    _hook_component,
    _pacing_component,
)


CAPTION = "me and bro built Titan Slayers, a Roblox game, with ForgeGUI MCP."
TOPIC = "Fresh Acceptance - Titan Slayers"


def test_hook_variants_split_caption_commas_into_truthful_clauses():
    variants = creative.hook_variants_from_caption(CAPTION, limit=4)
    assert "me and bro built Titan Slayers" in variants
    assert "a Roblox game" in variants
    assert len(variants) <= 4
    assert all(variant in CAPTION for variant in variants)
    assert all(variant == variant.strip(" .,;") for variant in variants)


def test_rank_hook_proposals_excludes_unsupported_claims_and_prefers_concise_grounded():
    proposals = creative.rank_hook_proposals(TOPIC, CAPTION, limit=3)
    assert proposals
    assert proposals[0]["source"] == "caption"
    assert proposals[0]["hook"] == "me and bro built Titan Slayers"
    assert proposals[0]["verdict"] == "OK"
    assert proposals[0]["checks"]["FRONTLOAD"]["score"] >= 70
    assert "payload" in proposals[0]["checks"]["FRONTLOAD"]["detail"]
    assert all(item["provenance"]["verification"] != "unsupported_claim" for item in proposals)
    assert all(item["provenance"]["verification"] == "caption_backed_visual_unverified" for item in proposals)
    assert all("nobody" not in item["hook"].lower() for item in proposals)
    assert all("wrong" not in item["hook"].lower() for item in proposals)


def test_rank_hook_proposals_uses_neutral_fallback_when_no_supported_hook():
    proposals = creative.rank_hook_proposals("ForgeGUI MCP Showcase", "", limit=3)
    assert len(proposals) == 1
    assert proposals[0]["source"] == "neutral_fallback"
    assert proposals[0]["provenance"]["verification"] == "neutral"
    assert proposals[0]["hook"] == "ForgeGUI MCP Showcase"


def test_claim_detection_uses_word_boundaries_and_keeps_topic_only():
    wrong = creative.hook_provenance(
        "Everything you know about X is wrong",
        caption="wrongdoing is not evidence",
        topic="X",
    )
    assert wrong["source"] == "template"
    assert wrong["verification"] == "unsupported_claim"
    assert {"everything", "wrong"} <= set(wrong["unsupported_claims"])

    topic_only = creative.hook_provenance(
        "Nobody tells you ForgeGUI MCP Showcase",
        caption="nobody warned us but we built a game",
        topic="ForgeGUI MCP Showcase",
    )
    assert topic_only["source"] == "template"
    assert topic_only["verification"] == "topic_only"
    assert "does not establish" in topic_only["reason"]


def test_quality_gate_rejects_unsupported_top_hook():
    meta = {
        "caption": {"text": "we built a game"},
        "creative": {
            "hook_candidates": [
                {
                    "hook": "Nobody tells you ForgeGUI MCP",
                    "score": 84.4,
                    "verdict": "STRONG",
                    "weakest": "STAKES",
                    "provenance": {"verification": "unsupported_claim", "unsupported_claims": ["nobody"]},
                }
            ]
        },
    }
    hook = _hook_component(meta)
    alignment = _alignment_component(meta)
    assert hook.status == FAIL
    assert "unsupported" in hook.message
    assert alignment.status == FAIL
    assert "unsupported claim" in alignment.message


def test_quality_gate_accepts_grounded_caption_hook():
    proposals = creative.rank_hook_proposals(TOPIC, CAPTION, limit=3)
    meta = {"caption": {"text": CAPTION}, "creative": {"hook_candidates": proposals}}
    hook = _hook_component(meta)
    alignment = _alignment_component(meta)
    assert hook.status == WARN  # OK is advisory, not release-ready
    assert hook.evidence["hook"] == "me and bro built Titan Slayers"
    assert alignment.status == PASS
    assert alignment.evidence["overlap_ratio"] == 1.0


def test_pacing_prefers_structured_selection_evidence_and_flags_dead_tail():
    structured = {
        "selection": {
            "reason": "ignored legacy text",
            "structure": {"scene_changes": 10, "cuts_per_second": 2.0, "dead_tail": False},
        }
    }
    paced = _pacing_component(structured, 5.0, 3)
    assert paced.status == PASS
    assert paced.evidence["scene_changes"] == 10
    assert paced.evidence["cuts_per_second"] == 2.0

    dead = {
        "selection": {
            "reason": "ignored legacy text",
            "structure": {"scene_changes": 10, "cuts_per_second": 2.0, "dead_tail": True},
        }
    }
    dead_component = _pacing_component(dead, 5.0, 3)
    assert dead_component.status == WARN
    assert "low-activity tail" in dead_component.message
