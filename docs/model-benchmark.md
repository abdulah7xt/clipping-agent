# Model benchmark

- Generated: 2026-12-22T00:33:06Z
- Models compared (both already available, both free): `qwen2.5-0.5b` (ollama/qwen2.5:0.5b), `subq-savant-1.4-free` (opencode/subq-savant-1.4-free)
- No model was downloaded, no paid provider was used, no spend occurred.

## Method

- Three identical bounded tasks: bug fix, small feature, independent QA.
- Each task ran in an isolated copy under `out/model-benchmark/runs/<task>/<model>/`; fixtures under `out/model-benchmark/fixtures/` were never modified.
- One attempt per model/task (retry policy: single attempt), 300 s timeout, same `autoworker` agent and prompt for both models.
- Success requires: process exit 0, at least one real file change, the task's own pytest verifier passing, and a correct `qa.json` for the QA task.
- Task and prompt SHA-256 hashes are recorded in `out/model-benchmark/results.json`.

## Results

| Task | Model | Elapsed (s) | Files changed | Verifier exit | QA correct | Success |
| --- | --- | ---: | --- | ---: | --- | --- |
| bug-fix | qwen2.5-0.5b | 94.41 | (none) | 1 | - | False |
| bug-fix | subq-savant-1.4-free | 23.70 | calc.py | 0 | - | True |
| feature | qwen2.5-0.5b | 41.64 | (none) | 1 | - | False |
| feature | subq-savant-1.4-free | 29.67 | textutil.py | 0 | - | True |
| qa | qwen2.5-0.5b | 62.00 | (none) | - | missing | False |
| qa | subq-savant-1.4-free | 25.33 | qa.json | - | yes | True |

## Summary

| Model | Successes | Attempts | Success rate | Mean elapsed (s) |
| --- | ---: | ---: | ---: | ---: |
| qwen2.5-0.5b | 0 | 3 | 0% | 66.02 |
| subq-savant-1.4-free | 3 | 3 | 100% | 26.23 |

## Analysis (quality first)

- Correctness is the deciding metric: a fast run that changes nothing is a failure. The local qwen model made no file changes on any task and failed every verifier; the free remote model produced correct changes and a correct QA verdict on all three.
- Speed is reported but is not the basis for the recommendation: the same model that was more correct was also faster on this sample (mean 26.2 s vs 66.0 s).
- Cost status: both models are free under the current configuration; no payment or subscription was involved. Free-tier availability can change.
- Privacy: `ollama/qwen2.5:0.5b` runs locally. `opencode/subq-savant-1.4-free` is a remote free provider, so prompts leave this machine; only non-sensitive benchmark fixtures were used.

## Limitations

- Tiny sample: three short tasks, one attempt each, no retries; results are not a general model ranking.
- Model outputs are nondeterministic; a rerun may differ.
- The QA run for the remote model could not execute pytest because shell permissions blocked it in the unattended session; it produced a correct verdict by static inspection, which is weaker evidence than running the tests.
- The local 0.5B model is very small; this measures it as configured, not the best local model available.
- No manager or provider defaults were changed based on this benchmark.

Machine-readable results: `out/model-benchmark/results.json`.
