# Roadmap

Ordered remaining work. Dependencies are listed; owner-gated items are marked.

## 0. Fresh acceptance run (done 2026-12-23)
Two validated clips with motion reframing, normalized audio and cue validation
were produced from authorized footage. Both are `REVISE` and await human review.
See `docs/acceptance-20261223-fresh-campaign.md`.

Follow-up (done 2026-12-23): required on-screen phrase duration is now enforced
(1.43 s -> 2.00 s), a three-strategy reframing comparison was generated, and a
fresh campaign re-validated at 68 checks with only the REVISE warnings left.
See `docs/milestone-20261223-branding-reframe.md`.

## 1. Evidence for selection quality (next)
Collect human ratings with `python -m clipagent evaluate <brief>` on real
candidates, then tune interest weights **only** against those ratings.
Depends on: nothing. Owner action: rate the shortlist.

## 2. Speech-based moments and captions
Validate the installed faster-whisper tiny model on a short speech clip the
owner owns, then use the transcript for moment selection and accurate captions.
Depends on: a speech-containing authorized clip. Owner-gated: no new models.

## 3. Reframing decision
Decide the per-content strategy (crop vs blur-pad vs motion-guided) after human
inspection of the comparison artifacts. Subject tracking remains unimplemented.

## 4. Automatic media correction
Extend deterministic corrections (re-encode, audio normalization, caption
margin) within the manager retry/journal model. Depends on: quality-gate
diagnostics.

## 5. Provider connections
Real OAuth/app registration/account linking for YouTube/Instagram/TikTok.
**Owner approval required**; platform eligibility (e.g. TikTok internal-use
policy) must be resolved first. Mock contracts already exist.

## 6. Live publishing and scheduling
Per-post owner approval of asset hash, account, caption, privacy and timing.
**Owner approval required.** Depends on: provider connections.

## 13. Analytics and learning
Ingest genuine aggregate metrics, evaluate with holdout/uncertainty and roll back
degrading changes. **Owner approval required** for API scopes and data access.

## 8. Documentation and CI
Fill remaining documentation gaps (this batch adds operations/testing/decisions/
roadmap), keep the checklist authoritative, and decide whether to enable the
draft GitHub Actions workflow. **Owner approval required** for any hosted CI cost.

## 9. Release packaging
Produce a reproducible Desktop release package for platform drafts after the
above quality steps.
