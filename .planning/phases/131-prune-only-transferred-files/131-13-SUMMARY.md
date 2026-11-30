---
phase: 131-prune-only-transferred-files
plan: 13
subsystem: controller/ownership
tags: [prune, ownership, lftp, gap-closure, WR-01]
requires: ["131-12", "131-15"]
provides:
  - "Completion verified only for roots lftp is no longer transferring"
  - "No completion in a cycle without lftp status"
  - "_cycle test helper default: status available, no jobs (_NO_JOBS sentinel)"
affects: ["131-17"]
tech-stack:
  added: []
  patterns: ["in-flight evidence computed before completion; sentinel default in test helper"]
key-files:
  created: []
  modified:
    - src/python/controller/model_pipeline.py
    - src/python/tests/unittests/test_controller/test_prune_ownership.py
    - src/python/tests/unittests/test_controller/test_prune_ownership_gates.py
decisions:
  - "Completion is skipped for a root listed by lftp or submitted and unobserved, and for every root when lftp status is unavailable; the same in-flight set still feeds reconcile"
requirements: [PRUNE-01, PRUNE-07]
metrics:
  completed: 2026-11-30
  tasks: 2
  files: 3
---

# Phase 131 Plan 13: Completion waits until lftp has let go of the root Summary

`_apply_ownership_observations` now builds the in-flight set (lftp job names plus submitted-unobserved roots) before the completion loop. It skips `mark_complete` for in-flight roots, and for every root when lftp status is unavailable. A stale DOWNLOADED model after a re-queue can therefore no longer seal a fresh claim or log the misleading "Could not verify the transferred files" warning.

## RED (commit 72f487d2)

Five tests were added to `TestOwnershipCompletionAndLifecycle`, each with `completion_in_flight` in its name:

- `test_completion_in_flight_job_listed_not_completed`: lftp lists a job for Pack.
- `test_completion_in_flight_submitted_unobserved_not_completed`: no jobs, but `submitted_unobserved_file_names` returns `["Pack"]`.
- `test_completion_in_flight_status_unavailable_not_completed`: `lftp_statuses=None`.
- `test_completion_in_flight_other_root_job_does_not_block`: a job for "Other" does not block Pack. This passed under RED, as planned.
- `test_completion_in_flight_requeue_stale_model_not_completed`: the review's case. The complete Pack is retired through DELETE_LOCAL and the folder is removed. The test then releases the delete reservation, because the deletion child is mocked. Pack is re-queued with a new record id, the stale DOWNLOADED model still shows e1.mkv, and Pack is submitted but unobserved. The test checks that `mark_complete` is not called, no warning is logged and the record stays incomplete.

The first three also check that the next cycle with `[]` completes the record.

RED run (`pytest ... -k completion_in_flight -rf`, pytest exit 1):

```
E           AssertionError: Expected 'mark_complete' to not have been called. Called 1 times.   (x4)
FAILED tests/unittests/test_controller/test_prune_ownership.py::TestOwnershipCompletionAndLifecycle::test_completion_in_flight_job_listed_not_completed
FAILED tests/unittests/test_controller/test_prune_ownership.py::TestOwnershipCompletionAndLifecycle::test_completion_in_flight_requeue_stale_model_not_completed
FAILED tests/unittests/test_controller/test_prune_ownership.py::TestOwnershipCompletionAndLifecycle::test_completion_in_flight_status_unavailable_not_completed
FAILED tests/unittests/test_controller/test_prune_ownership.py::TestOwnershipCompletionAndLifecycle::test_completion_in_flight_submitted_unobserved_not_completed
4 failed, 1 passed, 107 deselected
```

With the new tests deselected, the ownership modules gave `155 passed`.

## GREEN (commit f967b14f)

- `model_pipeline.py`, `_apply_ownership_observations` only:
  - The in-flight computation moved above the completion loop. Its content is unchanged.
  - The loop does `continue` when `in_flight is None or name in in_flight`, with a plain-language comment.
  - The docstring's first line was updated.
  - The same `in_flight` goes to `reconcile`, and the `persist_now()` condition is unchanged.
- `test_prune_ownership.py`: added the module-level `_NO_JOBS = object()` and made it `_cycle`'s default, replaced with `[]` before the pipeline call. An explicit `None` still means "status unavailable". `_cycle` now has a docstring.
- Existing tests changed because of the new default. All fall under rule (b): each drives `controller.process()` with the lftp mock's `status()` returning None by base-class default. No assertion was changed.
  - `test_prune_ownership.py::TestOwnershipExtractionOutputs::test_extracted_pending_extraction_same_cycle_as_completion`: now sets `self.mock_lftp_manager.status.return_value = []`.
  - `test_prune_ownership_gates.py::TestPruneRequiresOwnership::test_completion_race_timer_defers`: same change.
- No test needed rule (a). `test_controller_unit.py` and `test_auto_extract_retry.py` needed no change and were not touched. `test_unchanged_model_completion_retried` was not changed: under the new default it reaches `mark_complete` again and is refused because a file is missing.

Sealing from a stale listing, in the cycle after the job list first comes back empty, is closed by plan 131-17, not by this plan.

## Gate outputs (observed)

- `pytest test_prune_ownership.py -k completion_in_flight` passed: `5 passed, 107 deselected`.
- The targeted selection over `test_prune_ownership.py`, `test_prune_ownership_gates.py` and `test_transfer_ownership.py` (`leftover_temp or abandoned_claim or owned_pruned or resume or extracted or unchanged_model or real_persistence or real_model_builder`) passed: `132 passed, 187 deselected, 44 subtests passed`.
- `pytest tests/unittests/test_controller tests/unittests/test_web` with the two macOS exclusions passed: `1922 passed, 232 subtests passed`.
- `uvx ruff@0.15.22 check .` (whole tree) passed: `All checks passed!`
- `grep -n` on `model_pipeline.py`: `submitted_unobserved_file_names()` is at line 587, before `mark_complete(` at line 599. `_NO_JOBS` appears 3 times in the test module.
- Not run locally: Linux-only modules (scanner/extract process, sshcp, integration). Linux PR CI is the authority for those.

## Deviations from Plan

The plan was executed as written, with one small addition in a test.

- **[Rule 3 - Blocking] The re-queue test releases the delete reservation.**
  - **Found during:** Task 1.
  - **Issue:** with the file operation manager mocked, the root reservation that DELETE_LOCAL takes is never released, so the re-queue failed with 409.
  - **Fix:** the test releases `delete_local.call_args.kwargs["reservation"]` after removing the folder, as the real deletion child would.
  - **Cost if wrong:** that scenario would no longer match how the real child releases the reservation. The fix touches only that one test.

## Known Stubs

None.

## Commits

- 72f487d2 test(131-13): completion must wait until lftp has let go of the root
- f967b14f fix(131-13): verify completion only after lftp has let go of the root

## Self-Check: PASSED

- Files exist: model_pipeline.py, test_prune_ownership.py, test_prune_ownership_gates.py.
- Commits 72f487d2 and f967b14f are in `git log`.
