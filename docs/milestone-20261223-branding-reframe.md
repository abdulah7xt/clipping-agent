# Milestone 2026-12-23 - branding duration + reframing comparison

Sanitized record. Rendered media, contact sheets, temporary briefs and logs stay
outside Git.

## 1. Branding duration (measured)

- Before: the fresh acceptance clips (5 s) showed "ForgeGUI MCP" for **1.43 s**, below the 2 s minimum (`subtitles.branding_duration` warning).
- Cause: the caption text was split into three cues and the required phrase landed in the last cue only, which was too short. The validator was correct; the threshold was NOT changed.
- Fix: `alignment.ensure_phrase_duration()` extends the cue containing a required phrase - forward into free time first, then backward by trimming the previous cue while keeping it >= 0.3 s. It never creates overlaps, never extends unrelated captions, and reports a shortfall instead of forcing success when the window is too short.
- After (fresh campaign `acceptance-fresh-2`, rendered timing metadata): phrase visible **2.00 s**, adjustment recorded ("extended backward by 0.57s"), cue validation PASS, no new warnings.
- Regression tests: forward extension, backward extension at the clip end, no-overlap invariant, unreachable minimum reported, absent/already-long phrases untouched (`tests/test_alignment.py`).

## 2. Reframing comparison (same intervals, same settings)

Source: authorized ForgeGUI Titan Slayers footage (SHA-256 `900c0b3e...5221`).
Intervals 0-5 s and 9.7-14.7 s; 1080x1920; 30 fps; identical caption cues and
18% margin; only the reframe strategy differs.

| Interval | Mode | Effective | Motion confidence | Fallback | Elapsed |
| --- | --- | --- | ---: | --- | ---: |
| 0-5 s | crop | crop | - | no | 11.08 s |
| 0-5 s | blur_pad | blur_pad | - | no | 12.66 s |
| 0-5 s | motion | motion | 0.6803 | no | 18.61 s |
| 9.7-14.7 s | crop | crop | - | no | 11.62 s |
| 9.7-14.7 s | blur_pad | blur_pad | - | no | 14.19 s |
| 9.7-14.7 s | motion | motion | 0.7122 | no | 20.50 s |

Measured geometry: the center/motion crop keeps ~31.6% of the scaled frame
width; blur-pad keeps the whole frame in a foreground band covering ~31.6% of
the output area with blurred fill around it. Motion analysis adds ~4-7 s per
clip on this CPU.

This is a geometric/technical comparison. **No strategy is declared
editorially superior** - that needs human viewing.

## 3. Fresh regression campaign

`acceptance-fresh-2`, new isolated output directory, authorized footage,
`--no-llm`, 2 clips, motion reframing, 18% margin:

- Validation: PASS, **68 checks passed / 0 failed / 2 warnings** (previously 66/0/4).
- Both remaining warnings are the single `quality.assessment` REVISE per clip; the branding warnings are gone.
- Both clips: motion reframe effective (confidence 0.6803 / 0.7122), audio normalized, cue validation PASS, word-level alignment `NOT_ASSESSED`.
- Hook and pacing warnings remain inside the REVISE decision and were not suppressed.

## 4. Human decisions required

1. Watch the clips and approve/reject; acknowledge REVISE explicitly if approving.
2. Choose the reframing strategy per content type after viewing the comparison.
3. Decide whether the weak hook needs a separately justified correction.

## 5. Limitations

- No speech in the source; captions are caption-text-derived and word alignment is not assessed.
- Motion reframing is a static motion-guided crop, not subject tracking.
- The comparison is from one game/one source clip.
