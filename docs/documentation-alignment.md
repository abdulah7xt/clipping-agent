# Documentation alignment

Date: 2026-12-22
Scope: README, AUTOMATION_PLAN.md and the bridge docs aligned with the verified
behavior of the current code. No source code was changed for this task.

## Changed files (SHA-256 before -> after)

| File | Before | After |
| --- | --- | --- |
| `README.md` | `b201f6f8efdb3132d84bf3b3c289e7f37cb57466fbb15449bd73b26986b7f3af` | `396d8442a76ad0a199517e5d4c0b8727fff5415eb4745a1e570e9c57567a73d0` |
| `AUTOMATION_PLAN.md` | `8fb018770f613c5e42f6ad403bc4e74f38675d4393e79cb89352fedd519afa85` | `cf3f1ff7a234320049b23503431f162161c7a27d6a74c700d665b743ce481e36` |
| `bridge/README.md` | `8a8a125eb0965ba101073bb2179bc8df6a53e05ffe767aa529448ecafeee412c` | `e7e7879f936912429dc0ec7f3d3f71b0b7e9b7d44006925d827b65b3987cc09e` |
| `bridge/AUTOPILOT.md` | `5a8aeed3daa4da47bb5ea147130ca81cc857e7375ee03eee038541619dffe0be` | `eaf3d084e1104fe00f8f62848e068a71282bc4719a2f2a3e1cebf9e27a116e8e` |
| `tests/test_documentation_alignment.py` | absent | `5feff2251c7c96cda9db8023eb788a4e9979ef0bf13fe5220a8f42711bff6d73` |

This file's own hash is recorded in the manager journal, not here (a file cannot
contain its own hash).

## Material statements checked against source

| Statement | Source of truth | Status |
| --- | --- | --- |
| `--execute`, `--max-iterations`, `--time-budget-minutes`, `--from-issue` are real manager flags | `manager.build_parser()` | Verified by test |
| `--execute-approved-queue` is a real worker flag | `worker.build_parser()` | Verified by test |
| Journal states pending/running/interrupted/failed/blocked/needs_review/done/adopted | `bridge/manager.py` usage | Verified by test |
| `attempts` resets on requeue but `attempts_before_requeue` and history preserve failures | `requeue_task`, `_print_status` | Verified by test |
| Quality decisions READY_FOR_HUMAN_REVIEW / REVISE / REJECT and `NOT_ASSESSED` | `quality_assessment.decide`, `is_release_ready` | Verified by test |
| `release_ready` is not permission to publish | `is_release_ready` + publishing docs | Verified by test |
| Hybrid routing is plan-only and no routing module exists | `docs/hybrid-routing-plan.md`; no `clipagent/routing.py`; `worker.resolve_model` still prefers local | Verified by test |
| STT is not installed/downloaded | no `models/`; `transcribe.STT_BACKENDS` with no backend available | Verified by test |
| Automation runs in the foreground and stops with the process/PC | `bridge/manager.py`, `bridge/AUTOPILOT.md` | Verified by test (no background/cloud claims) |
| Documented automation paths exist | `bridge/manager.py`, `worker.py`, `coordinator.py`, `AUTOPILOT.md`, workflow draft | Verified by test |

## Intentionally unresolved

- The README's hard-coded test count was removed instead of updated; counts go
  stale on every change. The live count comes from `pytest`.
- Platform limits (hashtags, caption length, safe areas) are stated as project
  caps/approximations, not as current platform policy, because platform numbers
  change and were not re-verified here.
- The Desktop release package was not modified or re-validated by this task; it
  has its own reproducibility record.

## Verification

```powershell
.\.venv\Scripts\python.exe -m pytest tests\test_documentation_alignment.py -q
```

Result: 9 passed.

## Limitations

- The test protects machine-checkable claims (flags, vocabularies, paths,
  forbidden promises); it cannot prove every prose sentence is correct.
- No human has re-read every line of the README; the changed sections were
  independently compared with the implementation.
