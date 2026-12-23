# Pipeline contract audit

Date: 2026-12-22
Method: source inspection of `clipagent/` and `bridge/` imports plus the CLI command table. No module was rewritten.

## Entry path (wired)

`clipagent/cli.py` -> `run_campaign` (`pipeline.py`) -> ingest/probe/usage -> scene selection -> caption -> subtitle cues (STT if available, else sidecar, else caption text) -> render -> validation + quality assessment -> state/review/export. `workflow.py` owns state, review, approval, export and the legacy Instagram publish path.

## Contract table

| Module | Input | Output | Consumer | Status |
| --- | --- | --- | --- | --- |
| `clipagent/intake.py` | campaign URL/file | `brief.yaml` | `cli.py` | WIRED |
| `clipagent/brief.py` | YAML/text | validated `CampaignBrief` | `cli.py`, `pipeline.py` | WIRED |
| `clipagent/footage.py` | brief + local files | ingest manifest | `pipeline.py` | WIRED |
| `clipagent/select.py` | media info + brief | clip windows | `pipeline.py` | WIRED |
| `clipagent/captions.py` | brief + backends | caption | `pipeline.py`, `workflow.py` | WIRED |
| `clipagent/subtitles.py` | cues | ASS/SRT/provenance | `pipeline.py`, `workflow.py` | WIRED |
| `clipagent/transcribe.py` | clip audio | speech cues | `pipeline.py` | WIRED (runtime OPTIONAL: no engine/model installed) |
| `clipagent/render.py` | source + cues | `clip.mp4` | `pipeline.py`, `workflow.py`, `cli.py` | WIRED |
| `clipagent/validate.py` | brief + rendered clips | report + state input | `pipeline.py`, `cli.py` | WIRED |
| `clipagent/quality_assessment.py` | clip + captions | decision report | `validate.py` | WIRED |
| `clipagent/creative.py` | caption/script | hooks, caption checks | `pipeline.py` | WIRED |
| `clipagent/review.py` | state + clips | `review.html` | `cli.py` | WIRED |
| `clipagent/workflow.py` | report + state | statuses, export, publish | `pipeline.py`, `cli.py` | WIRED |
| `clipagent/instagram.py` | approved export | Instagram API publish | `cli.py` | WIRED (real account NOT_CONNECTED) |
| `clipagent/onboarding.py` | footage/logo | new campaign | `cli.py` | WIRED |
| `clipagent/platforms.py` | media facts | profile decisions | `platform_export.py` | LIBRARY_ONLY |
| `clipagent/platform_export.py` | master + caption | platform draft packages | none | NOT_WIRED |
| `clipagent/frames.py` | video | frames + contact sheet | none | NOT_WIRED |
| `clipagent/alignment.py` | cue segments | validated cues | none | NOT_WIRED |
| `clipagent/analytics.py` | metrics | snapshots, holdout guards | none | NOT_WIRED |
| `clipagent/publishing.py` | manifest + mock provider | draft lifecycle | none | NOT_WIRED |
| `clipagent/connectors/base.py` | upload request | provider contract | `publishing.py` | LIBRARY_ONLY |
| `clipagent/connectors/mocks.py` | upload request | mock results | tests only | TEST_ONLY |
| `bridge/worker_config.py` | agent/model/paths | validation issues | `bridge/worker.py` | WIRED |

## Real integration gaps

1. RESOLVED 2026-12-22: platform export (`platforms.py` + `platform_export.py`) is now exposed through `python -m clipagent platform-export`, gated by validation/quality approval.
2. Frame/contact-sheet evidence (`frames.py`) is not shown in `review.html` or any review command.
3. The new provider mocks and publishing draft state machine are not connected to `workflow.py`; the legacy Instagram publisher remains the only publish path.
4. Analytics schemas and holdout guards are standalone; no metrics source is connected (all metrics UNAVAILABLE).
5. RESOLVED 2026-12-22: cue validation (`alignment.py`) is now called by the subtitle pipeline.
6. Speech transcription is optional and currently unavailable (no engine/model). Word-level alignment and semantic visual understanding remain **NOT_ASSESSED** / **NOT_PERFORMED**.
7. Clip variations remain same-scene time shifts with regenerated captions.

## Machine-readable contract

```json
{
  "modules": [
    {"module": "clipagent/intake.py", "consumer": "clipagent/cli.py", "status": "WIRED"},
    {"module": "clipagent/brief.py", "consumer": "clipagent/cli.py", "status": "WIRED"},
    {"module": "clipagent/footage.py", "consumer": "clipagent/pipeline.py", "status": "WIRED"},
    {"module": "clipagent/select.py", "consumer": "clipagent/pipeline.py", "status": "WIRED"},
    {"module": "clipagent/captions.py", "consumer": "clipagent/pipeline.py", "status": "WIRED"},
    {"module": "clipagent/subtitles.py", "consumer": "clipagent/pipeline.py", "status": "WIRED"},
    {"module": "clipagent/transcribe.py", "consumer": "clipagent/pipeline.py", "status": "WIRED"},
    {"module": "clipagent/render.py", "consumer": "clipagent/pipeline.py", "status": "WIRED"},
    {"module": "clipagent/validate.py", "consumer": "clipagent/pipeline.py", "status": "WIRED"},
    {"module": "clipagent/quality_assessment.py", "consumer": "clipagent/validate.py", "status": "WIRED"},
    {"module": "clipagent/creative.py", "consumer": "clipagent/pipeline.py", "status": "WIRED"},
    {"module": "clipagent/motion.py", "consumer": "clipagent/render.py", "status": "WIRED"},
    {"module": "clipagent/evaluation.py", "consumer": "clipagent/cli.py", "status": "WIRED"},
    {"module": "clipagent/review.py", "consumer": "clipagent/cli.py", "status": "WIRED"},
    {"module": "clipagent/workflow.py", "consumer": "clipagent/pipeline.py", "status": "WIRED"},
    {"module": "clipagent/instagram.py", "consumer": "clipagent/cli.py", "status": "WIRED"},
    {"module": "clipagent/onboarding.py", "consumer": "clipagent/cli.py", "status": "WIRED"},
    {"module": "clipagent/platforms.py", "consumer": "clipagent/platform_export.py", "status": "LIBRARY_ONLY"},
    {"module": "clipagent/platform_export.py", "consumer": "clipagent/cli.py", "status": "WIRED"},
    {"module": "clipagent/frames.py", "consumer": "clipagent/cli.py", "status": "WIRED"},
    {"module": "clipagent/alignment.py", "consumer": "clipagent/pipeline.py", "status": "WIRED"},
    {"module": "clipagent/analytics.py", "consumer": null, "status": "NOT_WIRED"},
    {"module": "clipagent/publishing.py", "consumer": null, "status": "NOT_WIRED"},
    {"module": "clipagent/connectors/base.py", "consumer": "clipagent/publishing.py", "status": "LIBRARY_ONLY"},
    {"module": "clipagent/connectors/mocks.py", "consumer": "clipagent/connectors/__init__.py", "status": "TEST_ONLY"},
    {"module": "bridge/worker_config.py", "consumer": "bridge/worker.py", "status": "WIRED"}
  ]
}
```
