# Performance learning design

Date: 2026-12-22
Status: **DESIGN ONLY.** No account is connected, no metric has been collected,
and no score has been calibrated with real performance data.

## Current state (verified)

- This project has no social account integration and no analytics access.
- Every performance metric below is therefore **UNAVAILABLE** today. Nothing is
  estimated or fabricated in its place.
- Hook and quality scores are text/media heuristics only; they do not predict
  views (see `docs/model-benchmark-review.md` and the assessment limitations).

## Future data sources (owner-authorized only)

If the owner later authorizes platform analytics access, only aggregate,
exported metrics should be used:

- retention curve, average watch time, completion rate;
- rewatches, saves, shares, comments;
- follows/profile visits attributed to a post.

Never scrape accounts, store passwords or tokens in the repo, or pull personal
data of viewers. Access requires explicit owner approval and a credential
handling decision; `C:\Users\HP\ai-gateway` must not be touched.

## Calibration ideas (to test, not to trust)

| Signal | Candidate calibration | Guardrail |
| --- | --- | --- |
| 3-second retention | adjust hook-score weights | require a holdout; report uncertainty |
| retention dips | align dips with beat/cue timestamps | correlation only, never causal claims |
| completion | check pacing and branding duration | minimum sample before any change |
| saves/shares | compare caption styles | no p-hacking across many variants |

Scores must stay advisory. A calibration update should be a reviewed, versioned
change with before/after evidence, not an automatic online update.

## Requirements before implementation

1. Owner approval for account/analytics access and for any data storage.
2. A minimum sample size and a pre-registered metric set.
3. Holdout evaluation and confidence intervals; no cherry-picked successes.
4. Aggregate-only storage, redacted logs, and a documented retention period.
5. Explicit statement that correlation is not causation.
6. Rollback to the current heuristic weights.

## Test plan (when approved)

- synthetic data with a known relationship calibrates in the expected direction;
- random data does not produce a confident weight change;
- insufficient sample leaves weights unchanged;
- no PII or token ever appears in logs or state.

## Limitations

- Without real data, any claimed improvement is speculation.
- Platform metrics are defined by each platform and can change.
- Small creators' data is noisy; a single viral post must not rewrite the model.

```json
{
  "implemented": false,
  "metrics_available": [],
  "scraping": false,
  "account_integration": false,
  "requires_owner_approval": true,
  "correlation_is_not_causation": true
}
```
