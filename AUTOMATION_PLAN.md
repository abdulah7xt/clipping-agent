# Automation plan - full automated clipping business system

This plan describes the target product. It is implemented in phases; each phase
must be tested before the next one starts. Instagram publishing stays disabled
unless it is deliberately configured and approved.

## The nine features

1. **Universal campaign URL intake** - accept campaign instructions from
   websites, Google Docs, PDFs and campaign platforms, not just a hand-written
   brief file.
2. **Automatic authorized asset collection** - footage, music, logos and other
   official assets, with resumable downloads and size verification.
3. **Universal video production** - highlights, hooks, captions, subtitles,
   branding, music mixing and variations.
4. **Campaign compliance engine** - automatically convert the campaign rules
   into validation checks (required text, banned claims, channels, usage
   limits, expiry, attribution, on-screen text).
5. **Automated quality control** - FFmpeg verification, quality scoring,
   duplicate detection and approval gates.
6. **Official social integrations** - Instagram and TikTok APIs, OAuth,
   scheduling and publishing where permitted.
7. **Campaign dashboard** - campaigns, assets, videos, publication status,
   performance and earnings.
8. **End-to-end automation** - one campaign URL in, notifications and
   automated processing.
9. **Security and reliability** - credentials, logs, duplicate prevention,
   safeguards and tests.

## Current automation status (2026-12-22)

Verified behavior; see `README.md` and `bridge/AUTOPILOT.md` for details.

### Local manager (implemented)
- `bridge/worker.py` holds the executable registry (`APPROVED_QUEUE`). `bridge/manager.py` selects the next eligible task by priority, dispatches ONE task at a time through `opencode run`, verifies it independently, records the result in `bridge/manager_state/journal.json`, and continues.
- Dry run is the default; `--execute` is required for real dispatch. Runs are bounded by iteration, time, attempt and consecutive-failure limits. A lock prevents duplicate managers and a `STOP` file stops at the next iteration.
- Journal states: `pending`, `running`, `interrupted`, `failed`, `blocked`, `needs_review`, `done`, `adopted`. `attempts` is per cycle; `attempts_before_requeue` plus history preserve earlier failures.
- NOT hosted: everything stops when the process ends or the PC sleeps/shuts down.

### Quality gate (implemented)
- Each clip gets `quality-assessment.json/.md` with a `READY_FOR_HUMAN_REVIEW` / `REVISE` / `REJECT` decision and `NOT_ASSESSED` for unknown metrics. `REJECT` invalidates the clip; `REVISE` and `NOT_ASSESSED` subjective dimensions are not release-ready. `release_ready` is not permission to publish.

### Planning-only or unavailable
- Hybrid model routing: PLAN ONLY; no automatic routing and no model-default change.
- Hosted coordinator: draft workflow only, not deployed.
- Performance/engagement metrics: unavailable (no account or analytics integration).
- Speech-to-text: no engine or model installed or downloaded.
- Instagram handle: unverified.
- Publishing, accounts and OAuth: not connected.

## Status

### Phase 1 - DONE
Universal intake (`clipagent/intake.py`, `intake` command): web pages, Google
Docs export links, PDFs (pypdf), plain files and BloxClips campaign manifests.
Authorized asset collection with folder mapping, finished-video exclusion,
resume via HTTP Range, size verification and a pre-download size confirmation.
Verified against the real ForgeGUI campaign (202 official assets, 15.78 GB
listed, nothing re-downloaded).

### Phase 2 - DONE (with listed limitations)
- AI requirement extraction (`clipagent/extract.py`): LLM JSON extraction from
  unstructured text, grounded sanitization (hashtags/mentions/phrases/aspect
  ratios must appear in the source), deterministic fallback.
- Extracted requirements are merged into a brief that is re-validated with the
  normal pydantic schema before anything is written.
- `intake --process` chains intake into ingest + clip generation.
- Separate music track mixing, volume control, loudness normalization and fade
  out in the renderer (`audio` brief section; `media.music` check).
- Optional speech-to-text subtitles (`clipagent/transcribe.py`,
  `transcribe_audio`): pluggable local backends, never downloads models,
  explicit provenance when unavailable.
- Clip variations (`selection.variations`): N clips per selected window with
  independently generated captions and a small window shift; every variation
  inherits the campaign's branding, restrictions and caption rules.
- Review/reject/restore/approve/export workflows unchanged and still fully
  tested.

### Phase 2 limitations
- No STT engine or model is installed in this environment: the transcription
  path is implemented and tested with injected segments, but real recognition
  is unverified.
- AI extraction runs on `qwen2.5:0.5b` (the gateway is down) and is best-effort:
  it is additive to the deterministic parser and every claim-like field is
  grounded; human review of the brief is still required.
- Variations differ by caption and a small time shift within the same scene
  window, not by selecting different scenes.
- Music files live under `music/` and are mixed by the renderer; they are not
  ingested as footage.
- No TikTok/Instagram publishing, dashboard or notifications yet (features
  6-8).

### Phase 3 - compliance/quality gates - PARTIALLY DONE
- Implemented: audio peak/clipping gate, subtitle coverage and branding-duration gates, and the evidence-based quality-assessment gate (`READY_FOR_HUMAN_REVIEW` / `REVISE` / `REJECT`, with `NOT_ASSESSED` for unknown metrics).
- Not implemented: visual-semantic assessment (no approved local vision model) and speech alignment (no real transcript). Account/post metrics cannot be measured from media files.

## Ground rules

- Only explicitly authorized footage and assets are used.
- No paid API calls, no large model downloads, no credentials in logs or files.
- Nothing is published, committed or pushed without the user's approval.
