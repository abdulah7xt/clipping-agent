# Creative pipeline verification - addendum 2026-12-22

This addendum refreshes the evidence for accepting `CREATIVE-PIPELINE-WIRING`.
It does not edit or replace the historical record in
`docs/creative-pipeline-verification.md`.

## Why an addendum

The original current-state record lists hashes from before later approved work
(hook-variant sourcing, CamelCase concreteness, placeholder guard, subtitle
margin plumbing). Those hashes are now stale, so the evidence is refreshed here
instead of rewriting history.

## Current artifact hashes

| Artifact | SHA-256 |
| --- | --- |
| `clipagent/pipeline.py` | `6f6d20ad7df66e530fd691c9fc1a27f38f39f646e2111b12d8e56a5750490132` |
| `clipagent/creative.py` | `40b6ae8ed179da303c2b86771e9a9410e476c4eec4006f5d7a293573ecae2f76` |
| `tests/test_creative_pipeline.py` | `b46971b49691d6d3f951137c42e6be491f33db0f1e0c16a30a30ee9d2139235e` |
| `out/creative-qa/forgegui-sample-qa.json` | `b5de0572e19ce08d65df07db01930f1281f52d399032b5aee43bd9fd27930344` |

## Fresh independent verification

```powershell
.\.venv\Scripts\python.exe -m pytest tests\test_creative_pipeline.py tests\test_creative_sample_validation.py -q
```

Result: **11 passed**, exit 0.

The task's own verifier also passes:

```powershell
.\.venv\Scripts\python.exe -m pytest tests\test_creative_pipeline.py tests\test_cli.py -q
```

Result: **13 passed**, exit 0.

## Acceptance evidence

- Hooks are content-grounded (caption-derived first), ranked, and labelled advisory with no view prediction.
- Per-platform caption checks run for Instagram and TikTok.
- Beat timing applies only to a genuine speech transcript and is skipped with a reason otherwise.
- The pipeline records the `creative` block in each clip's metadata.
- No publishing capability was added.

## Limits

- Current-state verification only; it is not evidence about the historical
  before/after change.
- No human playback or platform upload was involved.
