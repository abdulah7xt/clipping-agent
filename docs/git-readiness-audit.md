# Git readiness audit

Date: 2026-12-22
Scope: read-only review of the uncommitted worktree. Nothing was staged,
committed, pushed or deleted.

## Summary

- 16 modified tracked files and 42 untracked entries at scan time (the count
  moves as work continues).
- 638,619 bytes of uncommitted content in total; no large asset appears in the
  uncommitted set because generated media is ignored.
- Secret scan of every uncommitted text file under 2 MB: **0 findings** for
  GitHub tokens, `sk-` API keys, AWS keys, private-key blocks or secret
  assignments. No `.env` file is present.
- No file was staged (`staged: false`).

## Source versus generated boundary

| Path | Classification | Git state |
| --- | --- | --- |
| `clipagent/`, `tests/`, `bridge/*.py`, `docs/` | Source | tracked or untracked source |
| `bridge/README.md`, `bridge/AUTOPILOT.md`, `bridge/.gitignore` | Source docs | untracked |
| `campaigns/*/brief.yaml`, `campaigns/forgegui-showcase/NOTES.md` | Source (campaign text) | untracked |
| `AUTOMATION_PLAN.md`, `.opencode/agents/`, `.opencode/skills/` | Source | untracked |
| `.github/workflows/manager-coordinator.yml` | Deployment artifact | untracked - **owner approval required before staging** |
| `campaigns/*/footage/`, `campaigns/*/music/` | Generated/downloaded assets | ignored (15.5 GB+) |
| `out/`, `data/`, `tools/`, `.venv/` | Generated/runtime | ignored |
| `bridge/worker_state/`, `bridge/manager_state/` | Runtime state | ignored |
| `.env` | Secrets | ignored and absent |
| `ersHPclipping-agent` | Accidental Git-warning log at repo root | untracked - **delete, do not stage** |

## Recommended safe staging plan

1. Review the diffs of the 16 modified tracked files (`git diff`).
2. Stage source only: `clipagent/`, `tests/`, `bridge/*.py` + bridge docs and
   `.gitignore`, `docs/`, campaign briefs/NOTES, `AUTOMATION_PLAN.md`,
   `.opencode/agents/`, `.opencode/skills/`.
3. Do NOT stage `.github/workflows/manager-coordinator.yml` until the owner
   approves deploying it.
4. Never stage ignored/generated paths: `.venv/`, `tools/`, `out/`, `data/`,
   campaign footage/music, bridge runtime state, `.env`.
5. Remove the accidental `ersHPclipping-agent` log file instead of staging it.
6. Run the full test suite before any commit. Commit/push itself requires
   explicit owner approval.

## Method and limits

- `git status --porcelain=v1 -uall`, `git check-ignore -v`, file sizes and a
  redacted regex scan (path + pattern label only; secret values were never
  printed).
- A regex scan is heuristic and cannot prove the absence of every secret.
  Review the diff before committing.
- No staging, commit, push, deletion or history change was performed.

```json
{
  "scanned_at": "2026-12-22",
  "staged": false,
  "counts_at_scan": {"modified": 16, "untracked": 42},
  "secret_findings": [],
  "env_files_present": [],
  "generated_ignored": [
    "campaigns/*/footage/",
    "campaigns/*/music/",
    "tools/",
    "out/",
    "data/",
    ".venv/",
    "bridge/worker_state/",
    "bridge/manager_state/",
    ".env"
  ],
  "recommend_delete_not_stage": ["ersHPclipping-agent"],
  "approval_gated": [".github/workflows/manager-coordinator.yml"]
}
```
