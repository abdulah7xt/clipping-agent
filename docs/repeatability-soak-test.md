# Repeatability soak test

Date: 2026-12-22
Fixtures: synthetic local footage (`out/soak/footage/demo.mp4`, no downloads).
Fixture SHA-256: `5cfc8a6aaf4d36ce36394e6d20147d3c717df82803ed57a32898d7c0eb49c47a`

## Pipeline executions

| Run | Campaign | Brief SHA-256 | Output | Clip SHA-256 | Size | Decode | Validation | MarginV |
| --- | --- | --- | --- | --- | ---: | ---: | --- | ---: |
| a | soak-a | `bbc983945db7` | `out\soak\outputs\a\soak-a` | `cd25ccae66a1092099cd1e425c1164c536139d6ba83597d42a19369011041425` | 2873181 | 0 | PASS (36/36) | 230 |
| | | | probe | 1080x1920 h264 30/1 fps, 4 s, audio yes | | | | |
| b | soak-b | `e2697c3f2fb8` | `out\soak\outputs\b\soak-b` | `38ff87ac75a0b2ce25c8e4310232498bfbfede22f6862f1d29e5eb090330fad3` | 3555304 | 0 | PASS (36/36) | 346 |
| | | | probe | 1080x1920 h264 30/1 fps, 5 s, audio yes | | | | |
| c | soak-c | `c0d616a97a88` | `out\soak\outputs\c\soak-c` | `82407821eee8f065f01e466acd4615ed8bdbd20599b871079079074d8c8a7cc4` | 2875322 | 0 | PASS (36/36) | 230 |
| | | | probe | 1080x1920 h264 30/1 fps, 4 s, audio yes | | | | |

All three runs: pipeline exit 0, `clipagent validate` exit 0, full decode exit 0, creative metadata present with ranked hooks and Instagram caption checks, and beat timing skipped with an explicit reason (no spoken transcript).

Reproduce one run:

```powershell
$env:CLIPAGENT_OUT_DIR='out\soak\outputs\a'
.\.venv\Scripts\python.exe -m clipagent run out\soak\run-a\brief.yaml --no-llm
.\.venv\Scripts\python.exe -m clipagent validate out\soak\run-a\brief.yaml
Remove-Item Env:\CLIPAGENT_OUT_DIR
```

## Failure matrix (isolated tests, real manager journal untouched)

| Scenario | Isolated test | Result |
| --- | --- | --- |
| Verifier failure is not success | `test_loop_does_not_mark_done_when_artifact_checks_fail` | PASS |
| Bounded retry then blocked | `test_loop_blocks_after_attempt_cap_and_continues` | PASS |
| Independent work continues after an unrelated block | `test_loop_blocks_after_attempt_cap_and_continues` | PASS |
| Restart/resume of an interrupted task | `test_loop_recovers_interrupted_task_without_marking_done` | PASS |
| STOP handling | `test_loop_honours_stop_file` | PASS |
| Exit 0 alone cannot complete | `test_loop_marks_needs_review_without_independent_check` | PASS |
| Pre-existing output cannot be adopted without the verifier | `test_choose_next_rejects_adoption_when_task_verifier_fails` | PASS |
| Adoption requires independently verified artifact | `test_choose_next_adopts_only_independently_verified_artifact` | PASS |
| Required files must actually change | `test_loop_blocks_when_required_files_do_not_change` | PASS |

Command: `pytest tests/test_manager.py -q -k "<the names above>"` -> 8 passed.

## Completion guarantees inspected

- Exit code 0 alone: a task without a verifier path/command/marker ends `needs_review`, never `done`.
- Marker alone: when verify paths are declared, the artifact verifier (hash, FFprobe, decode) must also pass.
- Pre-existing output: adoption requires the artifact verifier AND the task verifier; tasks with `require_changed_paths` are never adopted.
- Errors are written to the journal with exit code, log, verification and change detection; the loop then continues with the next independent task.

## Limitations

- Three short synthetic runs from the same source footage; not a long-duration stability proof.
- The failure scenarios are exercised with injected dispatchers/verifiers in tests, not by deliberately breaking a live model run.
- No human playback was performed.
- The soak does not cover the hosted coordinator (not deployed) or model routing (pending owner approval).

Existing masters, release files, historical journal records and uncommitted work were not modified by the soak; the three runs wrote only under `out/soak/`.
