# Operations

Day-to-day operation of the local clipping product. Autopilot/manager specifics
live in `docs/autopilot-runbook.md`; this document covers the product workflow.

## Start a campaign

```powershell
.\.venv\Scripts\python.exe -m clipagent doctor
.\.venv\Scripts\python.exe -m clipagent intake "https://campaign.example" --campaign my-campaign
# or create one from local footage:
.\.venv\Scripts\python.exe -m clipagent new my-campaign --title "My Campaign" --footage C:\videos\shoot.mp4
```

Put only authorized footage under `campaigns/<name>/footage/` and set
`footage.authorization.confirmed: true` with the rights holder.

## Render and review

```powershell
.\.venv\Scripts\python.exe -m clipagent run campaigns\my-campaign\brief.yaml --no-llm
.\.venv\Scripts\python.exe -m clipagent review campaigns\my-campaign\brief.yaml
```

A campaign rerun **refuses** to overwrite existing `clips/`/`export/`. Use
`run ... --new-run` to archive the previous run under
`out/<campaign>/archive/<timestamp>-<id>/` first (nothing is deleted).

Selection prefers windows that start/end on held-shot boundaries, penalizes
micro-cut bursts and low-activity tails, and records structured boundary
metadata in `selection.json`/`clip.json`. Hooks quote exact caption clauses;
unsupported template claims are excluded and rejected by the quality gate.

## Editorial review workstation

`review.html` is self-contained and offline - open it directly in a browser.
The CLI refreshes it after review-workflow changes.

```powershell
# refresh review.html; --framing-previews renders comparative crop/blur_pad/motion drafts
.\.venv\Scripts\python.exe -m clipagent review campaigns\my-campaign\brief.yaml --framing-previews
# or render/reuse comparative previews separately (--force always renders a new package)
.\.venv\Scripts\python.exe -m clipagent framing-previews campaigns\my-campaign\brief.yaml
# prepare a local evaluator package (media copies, timelines, storyboards, prompts/templates)
.\.venv\Scripts\python.exe -m clipagent prepare-evaluation campaigns\my-campaign\brief.yaml
# import an external evaluator report (must match the current clip hash)
.\.venv\Scripts\python.exe -m clipagent import-evaluation campaigns\my-campaign\brief.yaml --file report.json
# compare two reports of the same current clip (refuses stale reports and duplicate evaluator identity)
.\.venv\Scripts\python.exe -m clipagent compare-evaluations campaigns\my-campaign\brief.yaml --first a.json --second b.json
# import a completed extended editorial-rating collection (editorial-rating-collection/v1)
.\.venv\Scripts\python.exe -m clipagent record-editorial-ratings campaigns\my-campaign\brief.yaml --file ratings.json
# import a review-session.json downloaded from review.html
.\.venv\Scripts\python.exe -m clipagent record-review campaigns\my-campaign\brief.yaml --file review-session.json
```

- `framing-previews/`, `editorial-evaluations/`, `external-evaluations/`,
  `editorial-ratings/` and `review-sessions/` are unique, append-only folders;
  nothing is overwritten and existing clips are never replaced.
- Stale ratings, sessions, evaluator reports, timelines and previews (clip
  hash no longer matching current media) are marked STALE/INVALID and are never
  presented as current evidence.
- Extended editorial ratings are stored separately from the legacy
  `evaluate` / `record-ratings` selection-rating sheet and are not
  reinterpreted as that older sheet. Importing ratings, reviews or evaluations
  never approves or publishes clips.
- Lexical overlap between evaluator reports is advisory only; disagreements and
  conflicts are shown for human inspection and are never averaged into a score.
- Cached previews and reports are not a substitute for watching the clips;
  approval remains a separate explicit `approve` action.

## Approve and export

```powershell
# after actually watching the clips:
.\.venv\Scripts\python.exe -m clipagent approve campaigns\my-campaign\brief.yaml --clip clip-01
# add --accept-quality-review only after reading a REVISE decision's warnings
.\.venv\Scripts\python.exe -m clipagent export campaigns\my-campaign\brief.yaml
.\.venv\Scripts\python.exe -m clipagent platform-export campaigns\my-campaign\brief.yaml
.\.venv\Scripts\python.exe -m clipagent evaluate campaigns\my-campaign\brief.yaml
```

`export` and `platform-export` refuse an existing destination. `export
--overwrite-export` is the explicit override. `platform-export` also requires
the validation report's `clip_sha256` to match the current `clip.mp4`; missing
media, missing hash binding, stale report hashes and tampered media are refused
before any draft is written. Re-run `validate` and re-approve after media
changes.

## Quality states

- `READY_FOR_HUMAN_REVIEW` - clean heuristics, human approval still required.
- `REVISE` - warnings (hook, audio, ...). Not release-ready; approval needs
  `--accept-quality-review`. A grounded `OK` hook remains advisory `WARN`.
- `REJECT` - hard failure; blocked. `REJECT` and hard validation failures can
  never be approved. A top hook flagged as an `unsupported_claim` fails hook
  and hook/content alignment and yields `REJECT`.

## Recovery

- Corrupt `publish_log.json`: publishing stops by design. Inspect the file, keep
  a copy, restore from backup or deliberately move it aside - never reset it.
- Interrupted manager run: restart the supervisor; `running` entries become
  `interrupted` and are retried; completed tasks are skipped.
- Archive to roll back a rerun: the archive folder holds the previous
  `clips/`, `export/`, zip and a copy of `state.json`.

## Music

- Explicit track: `audio.music: ../music/track.mp3` (relative to the brief folder).
- Automatic local music: `audio.auto_music: true` plus `audio.music_library: <folder>`.
  The folder must contain `LICENSES.json` in this schema:

  ```json
  {"version": 1, "tracks": {"track.mp3": {"status": "permitted", "rights": "CC0 - owner"}}}
  ```

- Only entries with `status: "permitted"` and a non-empty `rights` string are
  eligible. The file must exist inside the library with a supported audio
  extension (`.mp3`, `.wav`, `.m4a`, `.aac`, `.ogg`, `.flac`). Prohibited or
  unknown rights, malformed entries, `../` or absolute paths, `LICENSES.json`
  itself and non-audio files are rejected with a recorded reason.
- Migration from the old flat map: the previous
  `{"track.mp3": "rights text"}` form is now rejected. Wrap each entry as
  `{"status": "permitted", "rights": "<same text>"}` and add `"version": 1` and
  `"tracks"`.
- Selection is deterministic per campaign ID among eligible tracks. If none are
  eligible, rendering continues without music and the reason is recorded in
  `clip.json` (`render.music_selection.fallback_reason`).
- The software validates the declaration's shape, **not its truth**: the owner
  is responsible for the stated rights.
- `audio.music_volume` keeps music subordinate (default 0.25) and the mix passes
  through `alimiter=limit=0.95` to prevent clipping.
- Speech-aware ducking is **not applied**: reliable speech intervals are not
  available locally, and this is recorded honestly rather than claimed.

## Stop conditions

Publishing, account connections, deployments and paid services are owner-gated.
The supervisor is foreground-only: nothing runs while its process is stopped or
the PC is asleep.
