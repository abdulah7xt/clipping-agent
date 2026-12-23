# Model decision brief

Date: 2026-12-22
Evidence: `docs/model-benchmark.md` and `out/model-benchmark/results.json`.

## Recorded benchmark

| Model | Successes | Mean latency | Cost | Where it runs |
| --- | ---: | ---: | --- | --- |
| `ollama/qwen2.5:0.5b` | 0/3 | 66.02 s | Free | Locally (no prompt leaves the PC) |
| `opencode/subq-savant-1.4-free` | 3/3 | 26.23 s | Free | Remote free provider (prompts leave the PC) |

Tasks: one bug fix, one small feature, one independent QA review, identical
bounded prompts in isolated fixtures.

## Assessment

- **Correctness:** the free remote model produced correct file changes and a
  correct QA verdict on all three tasks. The local 0.5B model changed no files
  and failed every verifier.
- **Reliability:** 0/3 versus 3/3 is a large difference for this sample, though
  the sample is small and single-attempt.
- **Speed:** the more correct model was also faster here (about 2.5x lower mean
  latency), but speed alone would not justify a switch.
- **Privacy:** the local model keeps all text on this machine. The remote free
  provider receives prompts. Benchmark inputs were non-sensitive; real campaign
  briefs, client data or unreleased media should not be sent to a remote
  provider without owner approval and a data-handling check.

## Recommendation

Keep the current configuration unchanged until the owner decides. For
non-sensitive coding and QA work, `opencode/subq-savant-1.4-free` is the
evidence-backed choice (correctness first). For sensitive text where nothing may
leave the machine, `ollama/qwen2.5:0.5b` is private but currently unreliable for
multi-step coding; a stronger local model would be needed, which requires an
approved download.

No model, provider or default was changed. This brief waits for the owner's
explicit approval before any configuration change.
