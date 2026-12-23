# Architecture

Local-first short-form clipping system. One Python package (`clipagent`) plus a
local orchestration layer (`bridge`). No hosted dependency is required.

## Components and responsibilities

| Component | Responsibility |
| --- | --- |
| `clipagent/cli.py` | Command surface (`doctor`, `intake`, `brief`, `ingest`, `run`, `validate`, `status`, `review`, `caption`, `reject`, `restore`, `approve`, `export`, `platform-export`, `evaluate`, `publish`, `ig-selftest`) |
| `clipagent/brief.py` | Campaign brief schema and validation |
| `clipagent/intake.py` | Campaign source (URL/file/PDF/Google Doc/BloxClips) -> brief |
| `clipagent/footage.py`, `media.py`, `usage.py` | Authorized footage discovery, FFprobe, hashing, usage rules |
| `clipagent/select.py`, `motion.py` | Candidate windows, interest/redundancy ranking, motion-centroid crop |
| `clipagent/captions.py`, `subtitles.py`, `transcribe.py`, `alignment.py` | Caption backends, cue generation/validation, optional local STT |
| `clipagent/render.py` | FFmpeg render: trim, reframe, subtitles, logo, music, normalization |
| `clipagent/validate.py`, `quality_assessment.py` | Technical checks and the READY/REVISE/REJECT quality gate |
| `clipagent/workflow.py`, `review.py` | Per-clip state machine, review page, approve/reject/restore, export, legacy publish |
| `clipagent/platforms.py`, `platform_export.py` | Platform profiles/decisions and labelled draft packages |
| `clipagent/connectors/`, `publishing.py`, `analytics.py` | Mock provider contracts, draft publishing lifecycle, metrics schemas |
| `clipagent/evaluation.py` | Human rating sheet for candidate selection |
| `bridge/worker.py`, `manager.py`, `supervisor.py`, `coordinator.py` | Local task registry, bounded orchestration, supervisor loop, GitHub envelope contract |

## Data flow

```
brief.yaml + authorized footage
  -> ingest manifest (hashes, usage rules)
  -> selection.json (windows, interest components, reasons)
  -> per clip: clip.mp4 + captions.ass + caption.txt + clip.json
  -> validation_report.json/md + quality-assessment.json/md
  -> state.json (draft -> validated -> approved -> exported -> published)
  -> review.html / approve / reject / restore
  -> export/ + zip  or  platform-drafts/<clip>/{tiktok,instagram_reels,youtube_shorts} + MANIFEST.sha256
  -> (owner-gated) real publishing
```

## Artifact locations

- Campaign artifacts: `out/<campaign_id>/` (git-ignored).
- Runs that must not overwrite history: `out/<campaign_id>/archive/<timestamp>/` (only with `--new-run`).
- Platform drafts: `out/<campaign_id>/platform-drafts/<clip_id>/`.
- Human rating sheet: `out/<campaign_id>/evaluation/`.
- Manager state: `bridge/manager_state/` (git-ignored); worker state: `bridge/worker_state/`.

## Key invariants

- Source footage is read-only; outputs always go to new or campaign-owned paths.
- A rerun refuses to overwrite existing outputs; archiving requires an explicit flag.
- Exports refuse an existing destination unless overwrite is explicit.
- Technical quality, interest and editorial readiness are separate records.
- No clip is approved or published automatically.

## Known integration status

See `docs/pipeline-contract-audit.md` for the per-module WIRED / LIBRARY_ONLY /
NOT_WIRED table and `docs/project-completion-checklist.md` for capability status.
Real social providers are `NOT_CONNECTED`.

## Architecture-to-implementation index

| Concept | Implementation |
| --- | --- |
| CLI surface | `clipagent/cli.py`, `clipagent/__main__.py` |
| Brief/config | `clipagent/brief.py`, `clipagent/config.py` |
| Intake/onboarding | `clipagent/intake.py`, `clipagent/onboarding.py` |
| Media/provenance | `clipagent/media.py`, `clipagent/footage.py`, `clipagent/usage.py` |
| Selection/interest | `clipagent/select.py`, `clipagent/motion.py` |
| Captions/STT | `clipagent/captions.py`, `clipagent/subtitles.py`, `clipagent/transcribe.py`, `clipagent/alignment.py` |
| Render/audio/reframe | `clipagent/render.py` |
| Quality gate | `clipagent/validate.py`, `clipagent/quality.py`, `clipagent/quality_assessment.py` |
| Review/workflow | `clipagent/workflow.py`, `clipagent/review.py` |
| Platform drafts | `clipagent/platforms.py`, `clipagent/platform_export.py` |
| Publishing (mock/legacy) | `clipagent/connectors/`, `clipagent/publishing.py`, `clipagent/instagram.py` |
| Analytics | `clipagent/analytics.py` |
| Human evaluation | `clipagent/evaluation.py` |
| Orchestration | `bridge/worker.py`, `bridge/manager.py`, `bridge/supervisor.py`, `bridge/coordinator.py` |
| Agent permissions | `.opencode/agents/*.md`, `bridge/permissions.py` |
