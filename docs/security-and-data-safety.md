# Security and data safety

## Path containment
- Footage must resolve inside `footage.allowed_dirs` (`footage.py`, `validate._inside_allowed_roots`); symlink escapes are resolved before comparison.
- Agents run with `external_directory` denied; work is confined to `C:\Users\HP\clipping-agent`. `C:\Users\HP\ai-gateway` is never read or executed.
- Outputs live under the campaign's own `out/<campaign_id>/` tree.

## Overwrite and deletion protection
- A campaign rerun **refuses** to run when `clips/`, `export/` or the export zip already exists. `--new-run` moves them (and a copy of `state.json`) to `out/<campaign>/archive/<timestamp>/`; nothing is deleted.
- `export` refuses an existing destination unless `--overwrite-export` is passed.
- `platform-export` refuses an existing `platform-drafts/<clip>/`.
- `_invalidate_export` removes only a stale generated draft inside the campaign it belongs to, after a reject/edit makes it invalid.
- No broad cleanup commands are used anywhere.

## Local-only processing
- Default caption endpoint `LLM_BASE_URL` is **empty**; no request is sent anywhere unless explicitly configured. Local Ollama (`127.0.0.1:11434`) is the only default model endpoint.
- No paid API, subscription or usage-based service is used.
- The agent host runs no hidden service; the supervisor is foreground.

## Secrets
- `.env*` is git-ignored (`.env.example` is the only allowed template); runtime state and auth are ignored.
- Instagram tokens are sent only in the `Authorization` header, are redacted from errors/logs (`_scrub`, `redact`), and are never written to state, reports or exports.
- OpenCode `service.json` lives outside the repository and is never printed.

## Publishing safeguards
- `PUBLISH_ENABLED` must be exactly `true`; credentials and a public HTTPS media URL are required, otherwise `publish` falls back to a draft export.
- Explicit per-clip approval is mandatory; rejected clips, hard validation failures and `REJECT` quality decisions cannot be published; `REVISE` requires a recorded human acknowledgement.
- `publish_log.json` is the duplicate-post guard. A **missing** log is a first run; a **corrupt or schema-invalid** log now stops publishing (`WorkflowError`) instead of being treated as empty.
- Recovery for a corrupt log: keep the original file, inspect it, restore from backup, or deliberately move it aside and record why - it is never silently reset.
- Account identity is verified only by the explicit `ig-selftest` command; a token being present is not an identity check. Real publishing is disabled by default (`PUBLISH_ENABLED` must be exactly `true`), and when enabled the only gate is token presence plus a public HTTPS media URL - identity is **not** automatically re-verified before each post. This limitation is documented, not solved: run `ig-selftest` yourself and review the account before enabling publishing.
- Mock connectors are `NOT_CONNECTED`, make no network calls, and enforce private/unlisted defaults.

## Git hygiene
`footage/`, `music/`, `assets/`, `out/`, `data/`, `tools/`, `.venv/`, bridge runtime state and logs are ignored. A secret scan of the staged release set found no credentials.

## Remaining risks
- Shell tools have the host user's authority inside the repository; agents rely on permission rules.
- Platform policy risk (e.g. TikTok branding/internal-use rules) is unresolved.
- Real account authorization, publishing and analytics remain owner-gated and `NOT_CONNECTED`.
