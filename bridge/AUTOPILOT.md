# Autopilot architecture (local supervisor + hosted coordinator contract)

Status: **local prototype proven; hosted coordinator is a DRAFT and is not deployed.**

The autopilot is split into two halves so the risky part stays small:

```
GitHub issue #1 (task state + structured envelopes)
        |                                   ^
        | COORDINATOR-TASK envelope         | COORDINATOR-ACK result
        v                                   |
Hosted coordinator (DRAFT GitHub Actions workflow, not enabled)
        |
        |  (no shell, no prompts, no secrets, no external model)
        v
Local executor: bridge/manager.py  ----------------->  opencode run (autoworker agent)
   validates envelope against local policy              free/local model only
   locks, dispatches, verifies, checkpoints
        |
        v
C:\Users\HP\clipping-agent  (uncommitted worktree, 15 GB official footage, outputs)
```

## What runs where

| Part | Runtime | Needs the PC awake? | Why |
| --- | --- | --- | --- |
| Hosted coordinator (`bridge/coordinator.py` in the draft workflow) | GitHub Actions `ubuntu-latest` | No | It only reads issue comments and announces one allowlisted TASK-ID. It never touches the repository contents or media. |
| Local executor (`bridge/manager.py`) | This PC, foreground | **Yes** | It dispatches `opencode run`, which needs the local worktree, the local model provider and the local files. |
| Media rendering / tests | This PC | **Yes** | The 15 GB of official footage and the uncommitted code live here; a cloud issue planner cannot render from them. |
| Model inference | Local Ollama or a configured free OpenCode model | **Yes** for Ollama | The manager refuses paid providers; if the provider is unreachable it stops. |

Consequences:

- If the laptop is off or asleep, the coordinator may still post envelopes, but nothing executes. Envelopes expire (default 60 minutes) and are re-issued later.
- This is not "wake the PC" automation and does not install any background service or startup persistence.
- To run hands-off while away, the owner must leave the PC awake with the manager process and model provider running.

## The hosted/local contract

The hosted coordinator announces only a structured task id. It never sends
arguments, prompts or shell text.

Envelope (one line in a manager comment):

```
COORDINATOR-TASK: {"contract":"clipping-agent/coordinator-task/v1","task_id":"FG-SAMPLE-02","nonce":"...","run_id":"...","issued_at":"...","expires_at":"..."}
```

Result (one line in a worker comment):

```
COORDINATOR-ACK: {"contract":"clipping-agent/coordinator-task/v1","task_id":"FG-SAMPLE-02","nonce":"...","status":"done","at":"..."}
```

Local validation rules (`bridge/coordinator.py`, enforced again by
`bridge/manager.py --from-issue`):

1. `task_id` must be in the local approved queue; there are no other arguments.
2. `issued_at`/`expires_at` must be sane and the envelope must be unexpired
   (clock skew allowance 5 minutes).
3. A `nonce` runs at most once; consumed nonces are recorded in
   `bridge/manager_state/journal.json`.
4. At most one unexpired envelope may be active; two or more block the local
   executor as ambiguous.
5. Comment bodies are never used as prompts or commands. The local task prompt
   is fixed local policy.

Limitation: without a stored secret (not approved) envelopes cannot be
signed. Authenticity is therefore bounded by GitHub issue write access plus the
allowlist: a forged envelope could reorder approved tasks, but cannot inject a
command or prompt. Do not treat this as a cryptographic trust boundary.

## Commands

Local executor (from `C:\Users\HP\clipping-agent`):

```powershell
# Dry run: shows ADOPT/DISPATCH plan
.\.venv\Scripts\python.exe bridge\manager.py run

# Bounded unattended local run
.\.venv\Scripts\python.exe bridge\manager.py run --execute --max-iterations 12 --time-budget-minutes 480

# Only run the task named by a valid coordinator envelope
.\.venv\Scripts\python.exe bridge\manager.py run --execute --from-issue

# Status / stop
.\.venv\Scripts\python.exe bridge\manager.py status
New-Item -ItemType File bridge\manager_state\STOP
```

Coordinator (read-only locally; `post` is the deployed path):

```powershell
.\.venv\Scripts\python.exe bridge\coordinator.py plan
.\.venv\Scripts\python.exe bridge\coordinator.py post          # prints, does not post
.\.venv\Scripts\python.exe bridge\coordinator.py post --post   # would post; deployment not approved
```

## Current implementation status (2026-12-22)

- Local manager (`bridge/manager.py`): implemented and tested - priority selection from the real registry, one-task-at-a-time dispatch, independent verification, change detection, adoption only after verification, retry/block caps, restart recovery and `STOP`.
- Journal states: `pending`, `running`, `interrupted`, `failed`, `blocked`, `needs_review`, `done`, `adopted`. `attempts` is per cycle; `attempts_before_requeue` and the append-only history keep earlier failures auditable after a manual requeue.
- Quality gate: per-clip assessment with `READY_FOR_HUMAN_REVIEW` / `REVISE` / `REJECT` and `NOT_ASSESSED` for unknown metrics. `REJECT` invalidates the clip; `REVISE` is not release-ready; `release_ready` is not permission to publish.
- Plan-only or unavailable: hybrid routing (plan only, no default change), hosted coordinator (not deployed), performance metrics (unavailable), STT (not installed), Instagram handle (unverified), accounts/OAuth/publishing (not connected).
- Foreground only: it stops when the process ends or the PC sleeps/shuts down.

## Remaining approval gate

The workflow draft `.github/workflows/manager-coordinator.yml` cannot run until
it is committed and pushed to the default branch. That requires the owner to:

1. approve a commit/push of the workflow (and `bridge/coordinator.py`), and
2. acknowledge that GitHub Actions usage/cost for this private repository has
   not been verified (`gh api user` returned no plan information).

First-proof cadence is every 6 hours with a 3-minute timeout: worst case
4 runs/day x 3 min = 12 min/day, about 360 minutes per 30-day month, plus any
manual dispatches. Typical runs take seconds. Third-party actions are pinned to
a verified commit SHA.

No cloud resource, secret, permission broadening or deployment has been made.
