# Hybrid model routing plan

Date: 2026-12-22
Status: **PLAN ONLY - nothing is implemented and no model default was changed.**
Implementation or any default change requires explicit owner approval.

## Goal

Route each task to a suitable model while keeping sensitive material on this
machine. The default stays `ollama/qwen2.5:0.5b` (local) until the owner decides
otherwise.

## Non-goals

- No routing code, no new provider, no model download, no default change.
- No remote shell, no remote file access, no access to `C:\Users\HP\ai-gateway`.
- No sensitive prompt, footage, frame or credential may be sent to a remote model.

## Sensitivity labels

| Label | Examples | Allowed destination |
| --- | --- | --- |
| `public` | open-source docs, public repo text | local or approved remote free model |
| `internal` | this project's non-sensitive code, tests, plans | local or approved remote free model |
| `confidential` | client briefs, unreleased media, personal data | local only |
| `restricted` | credentials, tokens, `C:\Users\HP\ai-gateway` content | never routed; do not read or send |

## Routing rules

1. Classify before choosing a model. Missing or uncertain classification is
   treated as `confidential` (fail closed).
2. `confidential`/`restricted` -> local model only.
3. `public`/`internal` -> the configured model (local by default; a remote free
   model only if the owner has approved that use).
4. If the chosen model is unavailable, **stop and ask**. Never silently fall
   back from local to remote.
5. Every decision records: label, reason, model, and whether the prompt left the
   machine. Logs never include prompt contents or secrets.
6. Remote output is untrusted text: it is reviewed and verified like any worker
   output, and it never gains tool permissions on its own.

## Failure modes

| Failure | Behavior |
| --- | --- |
| Classifier unavailable | treat as `confidential`, use local |
| Local model down | stop; do not fall back to remote |
| Remote provider error | stop; do not retry with a different provider |
| Unknown task type | fail closed to local |
| Sensitive content detected in a would-be remote prompt | block the dispatch and report |

## Test plan (for the implementation approval, not now)

- unknown/missing label routes local;
- `confidential`/`restricted` never reach the remote dispatcher;
- local-unavailable does not fall back to remote;
- default resolution is unchanged when routing is disabled;
- decision record contains label/model/left-machine flag and no prompt text;
- rollback: routing disabled returns exactly today's `resolve_model` behavior.

## Rollback

The feature is a single opt-in layer in front of `bridge/worker.resolve_model`.
If disabled (default), behavior is byte-for-byte today's behavior. Reverting the
layer restores the current state with no data migration.

## Approval gate

The owner must explicitly approve (a) implementing the routing layer and
(b) any default model change. Until then this document is the only deliverable.

```json
{
  "implemented": false,
  "default_changed": false,
  "default_model": "ollama/qwen2.5:0.5b",
  "fail_closed_for_unknown": true,
  "sensitive_remote_fallback": false,
  "requires_owner_approval": ["implementation", "default change"]
}
```
