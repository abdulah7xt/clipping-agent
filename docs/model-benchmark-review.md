# Model benchmark review

Date: 2026-12-22
Sources: `docs/model-benchmark.md`, `docs/model-decision-brief.md`,
`out/model-benchmark/results.json` (SHA-256
`beaf703bbf6aa4b199016af31c3251f50b44d6719d607a8d13a47afec810096e`).

## What was measured

Three identical bounded tasks (bug fix, small feature, independent QA) run once
per model with the same `autoworker` agent, prompts and 300 s timeout in isolated
hashed fixtures:

| Model | Successes | Mean elapsed | Where it runs |
| --- | ---: | ---: | --- |
| `ollama/qwen2.5:0.5b` | 0/3 | 66.02 s | local |
| `opencode/subq-savant-1.4-free` | 3/3 | 26.23 s | remote free provider |

## What the evidence supports

- On these three tasks, in this configuration, the free remote model produced
  correct file changes and a correct QA verdict; the small local model produced
  no file changes and failed every verifier.
- The remote model was also faster here, but speed is not the reason to prefer
  it - correctness is.
- Both models were free: no cost claim beyond "no spend occurred".

## What it does NOT support

- A universal model ranking. This is 3 tasks, one attempt each (n=1 per
  model/task), on a 0.5B local model versus a much larger remote one.
- Any cost or privacy equivalence: the local model keeps prompts on this
  machine; the remote provider receives them.
- Long-horizon coding, real campaign editing, or creative judgement.
- Any statement that a model default was changed - none was.

## Fairness and reproducibility

- Fair: same prompts, agent, timeout and fixture copies; both models were
  already available.
- Not a like-for-like model-size comparison: it measures each model *as
  configured*, not a provider or architecture.
- Fixtures and prompt hashes are recorded in `results.json`; outputs are
  nondeterministic, so a rerun may differ.
- QA caveat: the remote model's QA run could not execute pytest because shell
  permissions blocked it; it reached the correct verdict by static inspection,
  which is weaker evidence than running the tests.

## Evidence quality

Low-medium: consistent direction across three task types, but a tiny sample,
single attempt, no retries and no human review.

## Recommendation

Keep the current default until the owner decides. If a change is approved,
the evidence favors the free remote model for **non-sensitive** coding/QA, and
the local model remains the only option for text that must not leave the
machine. This is a recommendation, not a configuration change.

```json
{
  "source_results_sha256": "beaf703bbf6aa4b199016af31c3251f50b44d6719d607a8d13a47afec810096e",
  "models": {
    "qwen2.5-0.5b": {"successes": 0, "attempts": 3},
    "subq-savant-1.4-free": {"successes": 3, "attempts": 3}
  },
  "attempts_per_task": 1,
  "default_changed": false,
  "evidence_quality": "low-medium",
  "unsupported_claims": ["universal ranking", "cost superiority", "privacy equivalence", "long-horizon coding"]
}
```
