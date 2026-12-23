# ForgeGUI quality follow-up 02

Date: 2026-12-22
Task: `FORGEGUI-QUALITY-FOLLOWUP-02` (registered once in the real `APPROVED_QUEUE`; eligibility confirmed with a read-only `plan_actions` run -> `dispatch`).
Evidence is local only: no frame, image, audio or text was sent to a remote service, and no model was downloaded.

## 1. Recompute before changes (ForgeGUI safe sample)

`clipagent validate campaigns\forgegui-showcase-sample-safe\brief.yaml`

- Decision `REVISE`, no hard failures, `release_ready: false`.
- Warnings: `hook_content_alignment` 25.0, `text_quality` 54.7.
- NOT_ASSESSED: `visual_semantics`, `speech_alignment`.
- Text panel: SPECIFICITY 17.6, SLOP DENSITY 100, FINGERPRINT 100, VOICE 100
  (BURSTINESS 5.9 is excluded by the assessment for one-sentence text).

## 2. Root cause per warning

### hook_content_alignment 25.0

- Real content mismatch: hook candidates were generated from `brief.title`
  ("ForgeGUI MCP Showcase") while alignment compares them with the caption
  ("...make a Roblox game... built with ForgeGUI MCP."). Only "ForgeGUI"
  overlapped.
- Also a metric limitation: lexical overlap cannot see paraphrase.
- Fix (justified by the mismatch, not by the threshold): hooks that already
  exist in the approved caption are generated first and marked
  `source: "caption"`; formula hooks remain as fallbacks. No threshold changed.
- Result on the new draft: alignment **100%** (PASS).

### text_quality 54.7

- Not driven by burstiness: the assessment already drops BURSTINESS for
  one-sentence text. The score is dominated by SPECIFICITY 17.6 while the other
  three measured properties are 100.
- Scorer defect: the proper-name regex `[A-Z][a-z]{2,}` does not match CamelCase
  brands such as `ForgeGUI`, so a real brand name counted as nothing.
- Content limitation: the old caption named only one concrete thing.
- Fixes: CamelCase brand tokens are now counted as concrete; the new draft
  caption names Titan Slayers, Roblox and ForgeGUI. Thresholds were NOT tuned.
- Result on the new draft: text panel **86.2** (PASS).

### Remaining honest warning

The new draft's best hook still scores 45.0 (`WEAK`): it is a caption clause, not
a punchy hook. A weak hook is a subjective warning, so it maps to `WARN`
(REVISE), not a hard failure and not a forced pass.

## 3. New versioned output (nothing overwritten)

- Brief: `campaigns/forgegui-showcase-sample-followup/brief.yaml`
- Output: `out/forgegui-showcase-sample-followup/clips/clip-01/clip.mp4`
- Caption: "me and bro built Titan Slayers, a Roblox game, with ForgeGUI MCP."
- Independent media check: 1080x1920 H.264/yuv420p 30 fps, 15.000 s, AAC 44.1 kHz
  stereo, full decode exit 0, size 23,498,309 bytes.
- Campaign validation: PASS, 1/1 clip valid, 36 passed, 0 failed, 1 warning.
- Assessment: `REVISE`, `release_ready: false`; only `hook` warns; audio,
  subtitles (18% margin), pacing, compliance, placeholders, alignment, campaign
  relevance and text quality all PASS; visual semantics and speech alignment
  stay NOT_ASSESSED.

## 4. Before/after SHA-256

| Path | Before | After |
| --- | --- | --- |
| `clipagent/creative.py` | `e638f7db...b5ef` | `40b6ae8ed179da303c2b86771e9a9410e476c4eec4006f5d7a293573ecae2f76` |
| `clipagent/pipeline.py` | `95c419eb...7935` | `6f6d20ad7df66e530fd691c9fc1a27f38f39f646e2111b12d8e56a5750490132` |
| `tests/test_instagram_skill.py` | `e213e1b9...77db` | `ea4f22c3b20717b8a88ef6afa1543adadeb430f4aa2a9125718152ffee9c276e` |
| `tests/test_creative_pipeline.py` | `78929fc2...1f74` | `b46971b49691d6d3f951137c42e6be491f33db0f1e0c16a30a30ee9d2139235e` |
| `tests/test_creative_sample_validation.py` | `6cc63e06...6410` | `dbccae1798d2952086ea9784cbb2241204f456968752804a60df7a42cd93efbd` |
| `campaigns/forgegui-showcase-sample-followup/brief.yaml` | absent | `399ebe3b23a494fd056f50e452cbcd50628233da032290c336c71a8df8045a2e` |
| `out/forgegui-showcase-sample-followup/clips/clip-01/clip.mp4` | absent | `6d61c145b7525cd0ccabcec6980725bbfc73291cc6c057b5204ebaa97466d775` |
| `out/forgegui-showcase-sample-followup/quality-assessment.json` | absent | `39e9ddd94e471d7063bc2585d49d44ad4b5f7a421e182c651a5fdac851e06dba` |
| `clipagent/quality_assessment.py` | prior hash NOT captured | `47d918b930e6cf19769c0c9be3c5ff8981f8919f93f1667f993e14467f189fd6` |

Process miss, reported honestly: the `quality_assessment.py` hook-severity change
(weak hook -> warn) was made after its last record and its immediate pre-change
hash was not captured. Its current hash is recorded above; no prior hash is
reconstructed.

## 5. Preserved

- Original ForgeGUI master: `4b3e3f4d...ef029` (unchanged).
- 18% safe sample master: `2b5688...bedca7` (unchanged).
- Desktop release package manifest: `2a955666...84e08` (unchanged).
- Historical journals and QA artifacts were not rewritten.

## 6. Tests and limits

- Focused creative/Instagram/QA evidence tests: 28 passed.
- Limits: no human playback or OCR; lexical heuristics cannot judge visual quality; the hook remains weak and the result stays REVISE by design.

```json
{
  "task": "FORGEGUI-QUALITY-FOLLOWUP-02",
  "decision": "REVISE",
  "release_ready": false,
  "warnings": ["hook"],
  "not_assessed": ["visual_semantics", "speech_alignment"],
  "hashes": {
    "clipagent/creative.py": "40b6ae8ed179da303c2b86771e9a9410e476c4eec4006f5d7a293573ecae2f76",
    "clipagent/pipeline.py": "6f6d20ad7df66e530fd691c9fc1a27f38f39f646e2111b12d8e56a5750490132",
    "campaigns/forgegui-showcase-sample-followup/brief.yaml": "399ebe3b23a494fd056f50e452cbcd50628233da032290c336c71a8df8045a2e",
    "out/forgegui-showcase-sample-followup/clips/clip-01/clip.mp4": "6d61c145b7525cd0ccabcec6980725bbfc73291cc6c057b5204ebaa97466d775"
  },
  "masters_preserved": {
    "out/forgegui-showcase-sample/clips/clip-01/clip.mp4": "4b3e3f4ddac12c2a932cb3231e68bf8aeb945273fda494de6807e9cd14aef029",
    "out/forgegui-showcase-sample-safe/clips/clip-01/clip.mp4": "2b568832c55767cdacc879ee1352d6d4364e9d5051d698555c34c8d379bedca7"
  }
}
```
