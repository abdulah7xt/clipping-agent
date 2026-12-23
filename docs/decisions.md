# Decisions

Short records of choices that shape the project.

## D1 - Local-first, free-only processing
All media and language processing runs on the owner's machine with open-source
tools. No paid API, subscription or cloud inference is required. Optional
OpenAI-compatible endpoints are explicit configuration only.

## D2 - Authorized footage and declared rights
Only files under `footage.allowed_dirs` with `authorization.confirmed` are used.
The tool checks declared rules; it does not give legal verification.

## D3 - Technical quality, interest and readiness are separate
Technical checks (resolution, decode, black/freeze, audio) are not an interest
score, and neither is a readiness decision. The quality assessment emits
`READY_FOR_HUMAN_REVIEW` / `REVISE` / `REJECT` with `NOT_ASSESSED` for unknown
dimensions.

## D4 - Human approval is mandatory
Per-clip approval, reject/restore and duplicate-publish guards stay in the loop.
A `REVISE` decision needs explicit acknowledgement; `REJECT` can never be
approved. High interest never overrides a quality failure.

## D5 - Reframing strategy is explicit and honest
`crop` (default), `blur_pad` and a motion-guided static crop (`motion`). The last
one is motion-centroid analysis, not subject tracking; it falls back to center
crop on low confidence.

## D6 - Drafts are not publishing
Platform export produces labelled drafts with manifests. Mock connectors are
`NOT_CONNECTED`; a mock is never called live. Real publishing needs owner
authorization, account identity verification and a public media URL.

## D7 - Never destroy previous outputs
Reruns refuse to overwrite; `--new-run` archives to a unique folder with rollback
on failure. Exports refuse existing destinations unless overridden explicitly.

## D8 - Corrupt history fails closed
A missing publish log means first run; malformed or unreadable history stops
publishing instead of being treated as empty.

## D9 - No model downloads without approval
Only small, already-installed models are used. The local 4B is too weak for
multi-file engineering, so larger work stays owner-gated.

## D10 - Registry allowlist for autonomous work
The manager dispatches only registered task IDs; GitHub comments are transport,
never executable prompts. Attempt history is append-only.
