# Creative pipeline - current-state verification

Date: 2026-12-22
Type: **new current-state record**. This does not rewrite, backdate or replace the
original `CREATIVE-PIPELINE-WIRING` task record, which remains unrecorded because
its pre-edit hash was missed.

## Current artifact hashes

| Artifact | SHA-256 |
| --- | --- |
| `clipagent/pipeline.py` | `95c419eb44e3efa053ce4a940d4e996519ab1243bde00485cf73606ac22e7935` |
| `clipagent/creative.py` | `e638f7dbec8331cbcefe90d9a055313cca8da58b61a2ab89ff57557052bd5bef` |
| `tests/test_creative_pipeline.py` | `78929fc2900861ad78ddd5cf7ad16af4d0a42c8b00d4d300aa5a5aa3f7271f74` |
| `out/creative-qa/forgegui-sample-qa.json` | `b5de0572e19ce08d65df07db01930f1281f52d399032b5aee43bd9fd27930344` |

## What is verified now

- The pipeline writes a `creative` block per clip with ranked hook candidates
  (scores descending), per-platform caption checks, beat timing only for a real
  speech transcript, and the explicit no-view-prediction advisory.
- The sample-validation evidence contains two passing runs and proves that
  generated hook text is only filled local templates (no invented visual
  events) and that the master clip hash is unchanged.
- No model or provider default was changed.

## Independent verifier

```powershell
.\.venv\Scripts\python.exe -m pytest tests\test_creative_pipeline.py tests\test_creative_sample_validation.py -q
```

Result: **11 passed**, exit 0.

## Limits

- This confirms current behavior only. It is not evidence about the historical
  before/after change of the original task.
- No human playback or platform upload was involved.
- Hook scores remain advisory heuristics and do not predict views.
