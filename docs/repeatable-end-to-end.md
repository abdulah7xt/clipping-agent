# Repeatable end-to-end

Date: 2026-12-22
Scope: two identical, isolated complete pipeline runs on the same safe local
fixture, plus the quality-gate readiness rules.

## Method

- One brief (`out/repeatable-e2e/brief.yaml`, SHA-256 in
  `out/repeatable-e2e/evidence.json`) was run twice with different
  `CLIPAGENT_OUT_DIR` values (`run-1`, `run-2`), so neither run could see the
  other's state.
- Each run performed ingest, selection, captioning, render, full validation and
  the quality assessment, and wrote a per-run manifest of every output file.
- Intake-to-brief was already verified in `docs/end-to-end-reliability.md`; it is
  not duplicated here.

## Results

| Property | run-1 | run-2 |
| --- | --- | --- |
| Rendered clip | 1080x1920 H.264/yuv420p 30 fps + AAC | identical |
| Clip SHA-256 | `f2f8efd32854fe3207e8991bbcd317fc0a779674cf915762ca09c5f191c5f16f` | identical |
| Burned-in captions SHA-256 | identical | identical |
| Full decode | exit 0 | exit 0 |
| Campaign validation | PASS, 36 checks, 0 failed | PASS, 36 checks, 0 failed |
| Quality gate | WARN | WARN |
| Assessment decision | REVISE | REVISE |
| Release ready | false | false |
| NOT_ASSESSED | visual_semantics, speech_alignment | same |

The two renders are byte-identical, so the deterministic part of the pipeline is
repeatable. Metadata files (`clip.json`, validation/assessment reports) contain
timestamps and therefore differ by design; the manifests record that.

## Quality-gate semantics

- **Hard failure** (`REJECT`): the gate check fails and the clip is invalid.
  Example tested: an unresolved `{cost}` placeholder in the subtitle text.
- **Warning** (`REVISE`): the gate check warns, `release_ready` is false, and
  the clip is explicitly not release-ready even though it stays available for
  human review. The real fixture lands here (audio loudness, near-static
  pacing, hook/caption overlap and a 12% subtitle margin below the platform
  recommendation).
- **NOT_ASSESSED** dimensions are listed, never treated as passing:
  `visual_semantics` (no approved local vision model) and `speech_alignment`
  (no real speech transcript).

Scores remain evidence summaries, not view or virality predictions.

## Limits

- Two runs of one short synthetic fixture, not a long-duration stress test.
- No human playback or OCR legibility check.
- Platform metrics remain unmeasurable from files.
