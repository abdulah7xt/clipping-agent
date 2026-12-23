# GitHub issue inbox bridge

Local one-way-in / one-way-out bridge between this machine and the private
GitHub issue used as an inbox (`abdulah7xt/clipping-agent` issue #1).

- No token is stored: every request uses your existing `gh` login.
- No webhook, no open port, no scheduled task: polling runs only while the
  `poll` process is running (Ctrl+C stops it).
- Issue text is treated as messages to read - it is **never executed**.
- The last processed comment id is kept in `.state.json` (git-ignored).

## Commands

```powershell
cd C:\Users\HP\clipping-agent
.\.venv\Scripts\python.exe bridge\github_inbox.py show
.\.venv\Scripts\python.exe bridge\github_inbox.py check
.\.venv\Scripts\python.exe bridge\github_inbox.py check --mark-read
.\.venv\Scripts\python.exe bridge\github_inbox.py reply --message "Status: render finished"
.\.venv\Scripts\python.exe bridge\github_inbox.py poll --interval 120
```

`reply` asks for confirmation unless `--yes` is passed (and refuses entirely in
a non-interactive session without it).

## Optional: feed messages to OpenCode

`opencode run` is supported by the installed version. To have OpenCode act on a
message you can pipe one comment into it yourself, e.g.:

```powershell
.\.venv\Scripts\python.exe bridge\github_inbox.py check --json
opencode run "Read the latest comment in GitHub issue #1 of abdulah7xt/clipping-agent and answer it"
```

This is not wired automatically on purpose: every `opencode run` consumes model
usage and may edit files, so it should stay an explicit decision.

## Bounded autonomous worker

`bridge/worker.py` is the opt-in automation layer. It runs in the foreground,
executes the fixed owner-approved queue from `AUTOMATION_PLAN.md` one task at a
time through `opencode run`, verifies each result, checkpoints it in
`bridge/worker_state/ledger.json` (git-ignored) and stops at its budget.

```powershell
cd C:\Users\HP\clipping-agent

# Dry run (default): shows model, tasks and verification, starts nothing.
.\.venv\Scripts\python.exe bridge\worker.py run

# The single start command for an unattended run:
.\.venv\Scripts\python.exe bridge\worker.py run --execute-approved-queue

# Options
--max-tasks 2                  tasks per run (default 2)
--time-budget-minutes 90       wall-clock cap (default 90)
--task-timeout-minutes 30      per-task cap (default 30)
--max-attempts 2               attempts per task across runs
--task SELFTEST-01             run one specific approved task id
--from-issue                   only run tasks explicitly marked TASK-ID by a
                               [CHATGPT / PROJECT MANAGER] comment
--model ollama/qwen2.5:0.5b     override the model (free/local allowlist only)
--no-report                    do not post the summary to issue #1

# Status / queue
.\.venv\Scripts\python.exe bridge\worker.py status
.\.venv\Scripts\python.exe bridge\worker.py tasks
```

To stop it, press `Ctrl+C` in that terminal or close the window; nothing keeps
running afterwards. Keep the terminal open, the PC awake and the model provider
available (Ollama for the local default). There is no service, scheduled task,
webhook or startup persistence.

Safety properties:

- GitHub comments are transport only. The model prompt is built from the local
  queue, never from issue text. A manager comment can only gate a task that is
  already approved, by containing `[CHATGPT / PROJECT MANAGER]` and
  `TASK-ID: <approved-id>`; everything else is ignored.
- Only `ollama/*` or `opencode/*-free` models are accepted; the worker refuses
  to switch to a paid provider.
- A lock file blocks duplicate runners, the ledger makes runs resumable, and
  attempt/consecutive-failure caps stop loops.
- `opencode run` is invoked with the project `autoworker` agent
  (`.opencode/agents/autoworker.md`), which denies git pushes/commits, external
  directories, web access, subagents, publishing and credential/destructive
  commands. `--auto` is never used.

## Foreground manager (autopilot supervisor)

`bridge/manager.py` sits on top of the same registry. It picks the next
eligible task by priority, dispatches one at a time, verifies the result
independently, checkpoints it and continues. It shares the worker's executor
lock, so a worker and a manager can never run against this repository at once.

```powershell
.\.venv\Scripts\python.exe bridge\manager.py run                 # dry run
.\.venv\Scripts\python.exe bridge\manager.py run --execute --max-iterations 12 --time-budget-minutes 480
.\.venv\Scripts\python.exe bridge\manager.py status
.\.venv\Scripts\python.exe bridge\manager.py requeue --task <ID> --reason "..."
.\.venv\Scripts\python.exe bridge\manager.py record --task <ID> --before-hashes <file.json> --note "..."
New-Item -ItemType File bridge\manager_state\STOP
```

Journal/status semantics (`bridge/manager_state/journal.json`):

- States: `pending`, `running`, `interrupted`, `failed`, `blocked`,
  `needs_review`, `done`, `adopted`.
- `attempts` is the current cycle counter. A manual `requeue` resets it but
  stores the prior total in `attempts_before_requeue` and appends a history
  entry; earlier failures remain auditable and are never rewritten.
- `adopted` means an existing artifact passed independent verification (path,
  hash and, for media, FFprobe plus full decode). It does not mean a worker ran.
- A task whose registry entry has a `held_reason` is never dispatched: the
  dry-run plan shows it as `held` with that reason, and it stays in manual
  review even if it is later requeued.
- `decisions` and per-task `history` are append-only. There is no command that
  rewrites a past decision.
- `record` refuses to mark a task done unless the required files' hashes
  changed and the task verifier passes.

Everything runs in the foreground: it stops when the process ends or the PC
sleeps/shuts down. No service, scheduled task, startup entry, webhook or open
port is installed. A GitHub-hosted coordinator is drafted in `.github/workflows/`
but is NOT deployed.

