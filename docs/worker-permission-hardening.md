# Worker permission hardening

Date: 2026-12-22
Scope: local permission-rule analysis and agent selection. No global default changed.

## Evidence

In `LOCAL-QWEN-CANARY` (Issue #1 report #7946368555) the temporary project config
allowed exactly `cd out/local-canary; python -m unittest -v`, yet the run log
shows `permission requested: shell (python -m unittest -v); auto-rejecting`.

## Root cause

OpenCode merges rule lists: project-config rules first, then the rules from the
agent file. The `autoworker` agent file contains a broad `shell * ask` rule, so
the merged chain for the canary command was effectively:

1. `shell * deny` (project override)
2. `shell cd out/local-canary; python -m unittest -v allow` (project override)
3. `shell * ask` (agent file)  <-- later match
4. specific agent allows/denies

Under last-match-wins (the semantics the existing `tests/test_worker.py` already
asserts for `autoworker.md`), rule 3 overrides rule 2. A non-interactive `ask`
is auto-rejected, so the shell call failed. The model was not at fault and the
worker never had a parser role.

## Fix

1. `bridge/permissions.py` - deterministic, side-effect-free analysis:
   - `parse_rules`, `matching_rules`, `effective_effect` (`last-match-wins`, plus a
     `deny-wins` comparison), and `check_exact_allow`.
   - It exposes the full matching rule chain so an override is visible instead
     of silent.
2. `bridge/worker.py` - `worker_agent()` reads `CLIPAGENT_WORKER_AGENT`
   (validated lowercase id). Default remains `autoworker`; behavior outside the
   override is unchanged.
3. `.opencode/agents/localcanary.md` - a clean minimal canary agent whose own
   rules contain no broad `ask` after the exact allow. With
   `$env:CLIPAGENT_WORKER_AGENT='localcanary'` the canary no longer needs a
   conflicting permission override in the project config.

## Usage

```powershell
$env:CLIPAGENT_WORKER_AGENT = 'localcanary'
.\.venv\Scripts\python.exe bridge\worker.py run --execute-approved-queue --task <ID> --model ollama/qwen3:4b-instruct --max-tasks 1 --no-report
Remove-Item Env:\CLIPAGENT_WORKER_AGENT
```

Before dispatch, inspect the compiled rules with `opencode debug agents` and run
them through `check_exact_allow` for the exact command you expect.

## Prompt-size effect (ESTIMATE, not re-measured)

Measured references: a minimal `plan` probe with read/glob/grep used 1,291 prompt
tokens; a minimal custom canary agent with read/edit/write/shell used 1,612. The
failed `autoworker` canary used 7,293. Using `localcanary` (six tools, no browse
MCP, 136-character system prompt) is therefore estimated at roughly 1.6-2.5k
tokens, below the 6,000 target. This is an estimate; no model was invoked to
re-measure it in this task.

## Limits

- OpenCode's internal rule engine is not reimplemented; the checker models the
  observed last-match-wins behavior and is explicit about that policy.
- The remote/hosted provider list is unchanged; this only affects local agent
  selection.
