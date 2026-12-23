# Testing

## Environment

- Windows, Python 3.12 in the project `.venv`.
- FFmpeg/ffprobe from `tools/ffmpeg/...` (or PATH).
- No network is required; tests never call real AI providers, social APIs or
  the Ollama daemon (fakes/injected transports are used).

## Commands

```powershell
# focused examples
.\.venv\Scripts\python.exe -m pytest tests\test_select.py tests\test_interest_ranking.py -q
.\.venv\Scripts\python.exe -m pytest tests\test_workflow.py tests\test_platform_export_cli.py -q

# full suite
.\.venv\Scripts\python.exe -m pytest -q
```

Latest verified full-suite result is recorded in the sprint report and
`docs/project-completion-checklist.md`; always re-run rather than trusting an
old number.

## What the tests cover

Brief parsing, footage authorization and usage rules, media probing and
synthetic media, scene selection, interest components and redundancy, subtitle
provenance, render/reframe/audio paths, caption backends and grounding,
validation and the quality gate, workflow approval/rejection/export, platform
packages and manifests, publishing mocks, manager task-state machine,
supervisor terminal states, dry-run isolation, permissions, and documentation
drift.

## What they do NOT prove

- Whether a clip is actually interesting or well framed (no human ratings yet).
- Speech transcription quality or word-level alignment (no speech test set).
- Real platform API behavior, account authorization or publishing.
- Performance on long videos beyond the small measured samples.
- Semantic visual understanding - none is implemented.

## Test evidence rules

- Never weaken an assertion to obtain a pass.
- A test that only searches for a heading is not evidence of behavior.
- Evidence artifacts (reports/manifests) must be regenerated or versioned when
  the underlying code changes, not silently ignored.

## Component-to-test coverage map

| Component | Tests | Unverified behavior |
| --- | --- | --- |
| Brief/config | `test_brief.py`, `test_local_ai_config.py` | platform-specific policy values change over time |
| Footage/provenance | `test_intake.py`, `test_extract.py`, `test_cli.py` | legal rights are declared, not verified |
| Selection/interest | `test_select.py`, `test_interest_ranking.py` | no human labels; frame statistics only |
| Reframing/motion | `test_render.py`, `test_motion.py`, `test_subtitle_safe_area.py` | no subject tracking; composition not human-verified |
| Captions/STT | `test_captions.py`, `test_caption_quality.py`, `test_subtitles.py`, `test_transcribe.py`, `test_alignment.py` | no speech-containing fixture; word alignment NOT_ASSESSED |
| Quality gate | `test_validate.py`, `test_quality_assessment.py`, `test_quality_gate_integration.py`, `test_validate_phase3_repair.py` | editorial judgment remains heuristic |
| Workflow/approval | `test_workflow.py`, `test_review.py`, `test_cli.py` | real account identity not exercised |
| Platform export | `test_platforms.py`, `test_platform_export.py`, `test_platform_export_cli.py` | platform requirements are local approximations |
| Publishing/analytics | `test_publishing.py`, `test_connectors.py`, `test_analytics.py` | mocks only; providers NOT_CONNECTED; no real metrics |
| Evaluation | `test_evaluation.py`, `test_ratings.py`, `test_review.py` | no human ratings collected yet |
| Orchestration | `test_manager.py`, `test_supervisor.py`, `test_task_orchestration.py`, `test_worker.py`, `test_coordinator.py`, `test_permissions.py` | hosted coordinator not deployed |
| Release/acceptance | `test_final_acceptance.py`, `test_release_package.py`, `test_repeatable_end_to_end.py`, `test_repeatability_soak.py` | real-campaign export limited by eligible approved clip |
