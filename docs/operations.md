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
--overwrite-export` is the explicit override.

## Quality states

- `READY_FOR_HUMAN_REVIEW` - clean heuristics, human approval still required.
- `REVISE` - warnings (hook, audio, ...). Not release-ready; approval needs
  `--accept-quality-review`.
- `REJECT` - hard failure; blocked. `REJECT` and hard validation failures can
  never be approved.

## Recovery

- Corrupt `publish_log.json`: publishing stops by design. Inspect the file, keep
  a copy, restore from backup or deliberately move it aside - never reset it.
- Interrupted manager run: restart the supervisor; `running` entries become
  `interrupted` and are retried; completed tasks are skipped.
- Archive to roll back a rerun: the archive folder holds the previous
  `clips/`, `export/`, zip and a copy of `state.json`.

## Stop conditions

Publishing, account connections, deployments and paid services are owner-gated.
The supervisor is foreground-only: nothing runs while its process is stopped or
the PC is asleep.
