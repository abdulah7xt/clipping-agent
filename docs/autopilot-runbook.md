# Autopilot runbook

Date: 2026-12-22
Scope: the local manager, worker and supervisor. Everything here is foreground
only: work stops when the process ends or the PC sleeps/shuts down. No hosted
execution is deployed.

## One start, one status, one stop

```powershell
# Start / resume the visible supervisor (keep this window open, PC awake)
.\bridge\supervisor.ps1 start

# Status
.\bridge\supervisor.ps1 status

# Safe stop (writes STOP and terminates the active child; restart resumes)
.\bridge\supervisor.ps1 stop
```

Optional: `-MaxHours 8` bounds the session; `-Selftest` runs the harmless
two-step selftest in an isolated state directory.

## Direct manager and worker

```powershell
# Manager dry run (default): shows ADOPT/DISPATCH/APPROVAL_REQUIRED
.\.venv\Scripts\python.exe bridge\manager.py run

# One bounded unattended manager session
.\.venv\Scripts\python.exe bridge\manager.py run --execute --max-iterations 2 --time-budget-minutes 30

# Direct worker for one exact task (one attempt per invocation)
.\.venv\Scripts\python.exe bridge\worker.py run --execute-approved-queue --task <TASK-ID> --max-tasks 1 --no-report

# Status of both records
.\.venv\Scripts\python.exe bridge\manager.py status
.\.venv\Scripts\python.exe bridge\worker.py status
```

The manager and worker share one executor lock: never run them concurrently.
The supervisor also holds that lock through its manager chunks.

## Local model selection

- Available local models: `ollama list`.
- OpenCode model IDs: `opencode models`.
- Choose a model per invocation only: `--model ollama/<model>` (manager/worker) or
  `-Model` (not exposed by the supervisor wrapper).
- Defaults still prefer `ollama/qwen2.5:0.5b`. Do not change global defaults or
  hybrid routing without owner approval.
- Remote free models may receive project text; never send sensitive material.

## Reduced-context recipe (verified)

For a small read-only or canary task:

1. Create a temporary project `.opencode/opencode.json` that
   - points `providers.ollama.settings.baseURL` at a temporary Ollama server,
   - repeats the global MCP server object with `"disabled": true`,
   - restricts the chosen agent's permissions to the needed tools.
2. Start a temporary Ollama server with process-scoped
   `OLLAMA_HOST`, `OLLAMA_GO_TEMPLATE=0` and `OLLAMA_CONTEXT_LENGTH=8192` (or
   32768 for larger prompts); restore the shell environment immediately.
3. Verify with `opencode debug config`, `opencode debug agents`,
   `opencode mcp list` and `opencode models` BEFORE inference.
4. Run exactly one bounded invocation.
5. Stop the temporary server and delete the temporary config.

Measured result: the reduced `plan` probe used ~1,291 prompt tokens and
successfully called `read` once.

## Verification and recovery

- A task is complete only with real changed paths, a passing independent
  verifier and recorded hashes. Exit code 0 or a marker alone is not enough.
- Journal states: `pending`, `running`, `interrupted`, `failed`, `blocked`,
  `needs_review`, `done`, `adopted`, `accepted`.
- After a crash, restart the supervisor (or manager); `running` entries become
  `interrupted` and are retried. Completed tasks are skipped.
- `attempts` is per cycle; `attempts_before_requeue` and the append-only history
  preserve earlier failures.
- `requeue` is explicit and preserves history; never hand-edit the ledger.
- `STOP` stops at the next boundary; Ctrl+C stops the foreground process.
- Bounded retries: per task up to the attempt cap, then `blocked`; the manager
  continues with independent tasks and stops after the consecutive-failure cap.

## Authorization boundaries

Owner approval is required for: spending or financial transactions, paid or
uncertain-cost services, model downloads or default changes, active hybrid
routing, OAuth/accounts/credentials, publishing/scheduling/social interaction,
hosted deployment, commits/pushes/merges/releases, destructive changes,
permission changes and any access to `C:\Users\HP\ai-gateway`.

Never treat silence as approval.
