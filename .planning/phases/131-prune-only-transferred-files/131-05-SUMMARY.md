---
phase: 131-prune-only-transferred-files
plan: 05
subsystem: controller-ownership
tags: [ownership, auto-delete, safety, tdd, model-pipeline]
requires:
  - "131-02 TransferOwnership (owned_roots, mark_complete, reconcile, persist_now)"
  - "131-04 Controller._Controller__ownership and BaseOwnershipScenarioTestCase"
provides:
  - "ModelPipeline(ownership=...) marks owned DOWNLOADED/EXTRACTED roots complete with per-file identities and saves at once"
  - "ModelPipeline feeds reconcile() every cycle that brings a scan result (latest-known scan health, non-empty local listing flag, in-flight names)"
  - "build_and_apply_model(latest_remote_scan, latest_local_scan=None, lftp_statuses=None), same signature on Controller._build_and_apply_model"
affects:
  - "131-07 (prune check compares disk against the files captured here)"
tech-stack:
  added: []
  patterns:
    - "Read-only collection under the model lock, disk stat and ownership mutation after it is released"
    - "Latest-known scan health per side, remembered across cycles"
key-files:
  created: []
  modified:
    - src/python/controller/model_pipeline.py
    - src/python/controller/controller.py
    - src/python/tests/unittests/test_controller/test_prune_ownership.py
decisions:
  - "present passed to reconcile holds owned roots only (reconcile only looks up owned names), so no per-cycle map of the whole model is built"
  - "Unchanged-model cycles with no scan result return before taking the model lock or reading owned_roots"
metrics:
  duration: "~25 min"
  completed: 2026-11-29
  tasks: 2
  files: 3
---

# Phase 131 Plan 05: Verified Completion and Record Retirement in the Model Pipeline Summary

When an owned transfer shows up DOWNLOADED or EXTRACTED, the model pipeline now marks its record complete. The record lists the files that exist on both the seedbox and locally, with their disk identity, and is saved right away. On every cycle that brings a scan result, the pipeline also hands the evidence to `reconcile`. That revokes a record when the local copy is gone on a non-empty listing, retires it after 24 h of absence on both sides with both scans succeeding throughout, and voids an abandoned claim. This also runs when the model did not change. Nothing in the pipeline creates a record. Deletion still uses the old rule until plan 131-07.

## RED (commit dae264bf)

I added `TestOwnershipCompletionAndLifecycle` (35 tests) to `test_prune_ownership.py`, with these helpers: `_scan`, `_model_dir`, `_model_file`, `_cycle`, `_job`, `_owned_incomplete`, plus small identity and absence helpers. There is one test per line of the plan's behavior table. I also added `test_abandoned_claim_voided_at_restart_hand_placed_model_pass`. It is the model-pass version of the 131-04 hand-placed-after-restart scenario: a claim voided at startup, a copy placed by hand, then a DOWNLOADED cycle, and no record. This closes the 131-04 handoff.

Result against the code before the change: `35 failed, 29 deselected`. All 35 failed the same way, `TypeError: Controller._build_and_apply_model() got an unexpected keyword argument 'latest_local_scan'`. There were no import or collection errors, and the 29 tests from 131-04 still passed (`29 passed`).

**Guards.** Some tests only check that a record is kept: empty, failed or missing local scan, `failed_scan_*`, the `abandoned_claim_kept_*` variants and `never_creates`. Their assertions would already hold on the old code, because the old pipeline never touched ownership. They were red only because of the `TypeError` above, so they are guards, not red-for-behavior evidence. The behavior-changing tests are completion, local_gone, retire, abandoned_claim voided and hand-placed after void, and unchanged_model revoke and retry. Those fail on assertions once the keyword exists.

Selector coverage (`--collect-only -k "TestOwnershipCompletionAndLifecycle and <word>"`): owned 7, extra_file 1, never_creates 1, local_gone 4, failed_scan 8, retire 3, unchanged_model 3, abandoned_claim 9, grown_release 1.

## GREEN (commit 14855dab)

**model_pipeline.py**
- Imports `collections` and `_AUTO_DELETE_BFS_NODE_LIMIT`. The limit is read as a module global at call time, so the test's patch takes effect.
- `__init__` takes a trailing `ownership=None`. It also sets up `_ownership_limit_warned` and the latest-known scan health: `_remote_scan_ok` and `_local_scan_ok` start as None, and `_local_listing_nonempty` starts as False. The docstring states that this class never creates a record (D-06).
- `update_model` passes `latest_local_scan` and `lftp_statuses` through.
- `build_and_apply_model(latest_remote_scan, latest_local_scan=None, lftp_statuses=None)` works like this:
  - It first calls `_note_scan_health`.
  - On the changed path, the existing block runs unchanged, and `_collect_ownership_observations()` is now the last statement inside the lock.
  - On the unchanged path, it returns when there is no ownership object or no scan result. Otherwise it takes the lock only to collect observations.
  - Both paths then call `_apply_ownership_observations` with no lock held.
- `_collect_ownership_observations` holds the lock and only reads. It builds `present` (each owned root in the model mapped to its local_size) and the candidates: incomplete owned roots that are DOWNLOADED or EXTRACTED.
- `_transferred_rel_paths` returns `[name]` for a file root. For a directory it runs a BFS that collects only non-directory nodes that have both a remote and a local size (D-03, D-04). Past the node limit it returns None and logs one WARNING per root. The warned set is trimmed every cycle to the names that still have a record.
- `_apply_ownership_observations` does three things in order:
  - It calls `mark_complete` for each candidate.
  - It computes `in_flight`: None when lftp status was unavailable, otherwise the job names plus `submitted_unobserved_file_names()`.
  - It calls `reconcile(...)` with `_LIFECYCLE_ABSENCE_THRESHOLD_SECONDS`, then `persist_now()` when anything completed or retired.
  - The comments from the plan on the extraction window and on D-21 are included.
- `detect_and_track_download`, `_commit_downloaded_membership`, `_prune_downloaded_files` and `_notify_lifecycle_reset` are unchanged; the diff has no hunk inside them.

**controller.py**
- `ModelPipeline(..., ownership=self.__ownership)`.
- `_build_and_apply_model(self, latest_remote_scan, latest_local_scan=None, lftp_statuses=None)` passes all three through.

No existing test needed a change.

## Gate outputs

- `pytest test_prune_ownership.py -q`: `64 passed, 3 warnings, 2 subtests passed in 0.40s`
- Controller suite (quick command from 131-VALIDATION.md): `1193 passed, 38 warnings, 123 subtests passed in 38.46s`
- Full unit and integration suite, with the five macOS-local exclusions: `2287 passed, 62 skipped, 102 warnings, 312 subtests passed in 56.98s`
- `uvx ruff@0.15.22 check src/python/` (whole tree): `All checks passed!`
- `-k "unchanged_model or abandoned_claim or grown_release or failed_scan_interval"`: `18 passed`
- `-k 'abandoned_claim or unchanged_model or grown_release'`: `17 passed` (at least 6 required)
- Greps:
  - `build_and_apply_model(latest_remote_scan, latest_local_scan, lftp_statuses)` in model_pipeline.py: 1
  - Non-comment `ownership_put|.claim(` in model_pipeline.py: 0
  - `ownership=self.__ownership` in controller.py: 2

## Deviations from Plan

### Auto-fixed Issues

**1. [Test design] Patching the node limit with `create=True`**
- **Found during:** Task 1
- **Issue:** Before GREEN, `controller.model_pipeline` has no `_AUTO_DELETE_BFS_NODE_LIMIT`. A plain `patch` would raise AttributeError there, and the plan wants the RED tests to fail with an assertion or a TypeError.
- **Fix:** `patch(..., 2, create=True)`. After GREEN the name exists and the patch replaces it.
- **Cost if wrong:** If the name were renamed later, the test would still fail, because the record would be completed. So this does not hide a broken patch.
- **Commit:** dae264bf

**2. [Test design] Where the node-limit WARNING is counted**
- **Found during:** Task 1
- **Issue:** The pipeline logs through `logger.getChild("ModelPipeline")`, which is a separate mock in the harness.
- **Fix:** The test counts the WARNING lines that contain "Pack" across both the child-logger mock and the controller-logger mock, and expects exactly 1.
- **Cost if wrong:** None.

## Assumption Drift (advisory)

None.

## Threat Flags

None. There is no new endpoint, auth path or file write path. The state-file save goes through the existing persist callback.

## Known Stubs

None.

## Requirements

REQUIREMENTS.md is not changed. PRUNE-01 (the record is completed with per-file identity) and PRUNE-07 (the owned flow) are advanced here. Earlier plans of this phase left marking them complete until plan 131-07 switches the delete path to use the record, and this plan does the same.

## Commits

- dae264bf test(131-05): add failing tests for verified completion and record retirement
- 14855dab feat(131-05): verify owned transfers complete and retire records in the model pipeline

## TDD Gate Compliance

The RED commit `test(131-05)` comes before the GREEN commit `feat(131-05)`. There was no refactor commit.

## Self-Check: PASSED

- FOUND: src/python/controller/model_pipeline.py, src/python/controller/controller.py, src/python/tests/unittests/test_controller/test_prune_ownership.py
- FOUND: dae264bf, 14855dab
