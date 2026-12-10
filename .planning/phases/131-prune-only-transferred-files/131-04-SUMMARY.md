---
phase: 131-prune-only-transferred-files
plan: 04
subsystem: controller-ownership
tags: [ownership, auto-delete, safety, tdd, queue]
requires:
  - "131-02 TransferOwnership (claim, rollback_claim, persist_now, pop_fresh_claims, retire, void_abandoned_at_startup)"
  - "131-01 ControllerPersist.legacy_upgrade and ownership_* API"
provides:
  - "Ownership claimed and saved inside the root reservation before every lftp.queue"
  - "Controller._Controller__ownership (single TransferOwnership instance) and _Controller__fresh_claim_at (root -> monotonic claim time)"
  - "BaseOwnershipScenarioTestCase with real-state-file helpers (_use_real_state_file, _on_disk, fail_saves, save_order) for 131-07 / 131-09"
affects:
  - "131-05 / 131-07 (pipeline completion and delete path receive the same TransferOwnership instance; webhook pass reads __fresh_claim_at)"
tech-stack:
  added: []
  patterns:
    - "Record first, then transfer: claim + persist_now inside the reservation; lftp.queue only after a successful save"
    - "Fail closed on save failure: rollback, restore import marks, generic user-facing error, details in the server log"
key-files:
  created:
    - src/python/tests/unittests/test_controller/test_prune_ownership.py
  modified:
    - src/python/controller/command_processor.py
    - src/python/controller/controller.py
    - src/python/tests/unittests/test_controller/test_controller.py
    - src/python/tests/unittests/test_controller/test_file_operation_manager.py
decisions:
  - "A failed claim save returns 500 for both USER and AUTO with one generic sentence; the exception detail is logged only by persist_now()"
  - "Any exception from lftp.queue (not just LftpError) withdraws a fresh claim and saves the withdrawal, then propagates unchanged"
  - "The D-09 notice constant is split so the probe phrase stays on one source line; the joined text is identical"
metrics:
  duration: "~30 min"
  completed: 2026-11-29
  tasks: 2
  files: 5
---

# Phase 131 Plan 04: Ownership Claim at Queue and Upgrade Notice Summary

Every transfer start now goes through one ownership claim made inside the root reservation. When the destination is empty, the record is written to the state file before lftp is asked to queue. When that save fails, the transfer is refused: the claim is withdrawn, the import marks are put back and the user gets one generic sentence. A fresh claim clears the earlier import confirmations, pending notices and the auto-delete timer. Delete Local retires the record. Abandoned claims are voided at startup. A state file from before this version logs the owner's upgrade notice once. Deletion itself still uses the old rule until plan 131-07.

## RED (commit 3cd9a3da)

`test_prune_ownership.py` has a `BaseOwnershipScenarioTestCase` (a real Controller, a real WebhookManager and a real temporary downloads folder) plus five classes: `TestOwnershipClaimAtQueue` (13), `TestOwnershipClaimDurability` (7), `TestOwnershipStartupVoiding` (3), `TestOwnershipDeleteLocal` (2) and `TestPruningUpgradeNotice` (4). That is 29 tests. The real-state-file helpers are on the base class.

Against the code before the change: `31 failed, 3 warnings in 0.98s`. That count is 29 tests plus 2 subtest failures. There were no import or collection errors. The failure lines were:
- `AttributeError: ... no attribute '_Controller__ownership'` (6) and `'_Controller__fresh_claim_at'` (4)
- `Lists differ: ['persist', 'queue'] != ['queue']` (the call-order tests)
- `Expected 'queue' to not have been called. Called 1 times.` (claim_save: lftp was called although the save raised)
- `'Pack' unexpectedly found in BoundedOrderedSet` (regrab_old_import)
- `TypeError: 'NoneType' object is not subscriptable` and `'NoneType' object has no attribute 'ownership_get'` (no record or no state file written)
- `1 != 0` (the upgrade notice was not logged)

**Guard tests and why they were red anyway.** Some tests check something the old code already did right: hand_placed and inflight_at_upgrade (no record), submitted-unobserved, the completion-gate hold, never_creates and the fresh-install notice test. Each one also asserts something the old code got wrong, namely that `_Controller__ownership` or `_Controller__fresh_claim_at` exists (`has_record`, `assertNotIn(..., __fresh_claim_at)`, `assertIsNotNone(self._own())`), so each was red with an AttributeError. No test was already green.

Selector coverage (`--collect-only -k`): restart 4, resume 3, hand_placed 1, inflight_at_upgrade 1, regrab_old_import 1, retire 1, never_creates 1, upgrade_notice 4, claim_save 6, claim_save_retry_after_fix 1, claim_save_generic_error 1, abandoned_claim 4, fresh_claim_time 2.

## GREEN (commit 63fc9ecf)

**command_processor.py**
- New required `ownership` constructor argument, stored as `self.__ownership`, and documented in the docstrings. Imports `ClaimResult`.
- `_handle_queue`: the claim runs inside `with reservation:` and inside the not-submitted-unobserved branch. For a FRESH claim, in order:
  1. Remember and clear `imported_file_names` / `imported_children` for the item.
  2. Call `persist_now()`.
  3. If the save fails: `rollback_claim`, restore the import state, log a WARNING "Transfer of '...' not started: its ownership record could not be saved", and return `(False, "Could not save the ownership record for '<name>'; transfer not started", 500)`. Nothing is asked of lftp.
  4. Only after a successful save is `lftp.queue` called.
- If `lftp.queue` raises after a FRESH claim, the claim is withdrawn (`rollback_claim`), the withdrawal is saved (`persist_now()`), and the exception is re-raised. `LftpError` still maps to the 500 response.
- The USER-only clearing block is unchanged. AUTO still never clears the stopped or downloaded lists.
- `_handle_delete` DELETE_LOCAL: calls `retire(file.name, "deleted locally")` after `delete_local`. A comment line says the downloaded list is a re-download guard only.

**controller.py**
- Corrected the comment: "At the default 60 s delay this waits ~24 min". `_AUTO_DELETE_MAX_REARMS = 24` is unchanged.
- Added `_PRUNING_UPGRADE_NOTICE` with the exact D-09 text.
- `__init__`, right after `set_base_logger`: when `legacy_upgrade` is set, log the notice at WARNING, clear the flag, and call the persist callback. If that call fails, it logs "Saving the pruning-upgrade marker failed: <TypeName>" and the constructor does not raise.
- `TransferOwnership` is constructed once, before `RootReservations`, with the same persist callback, and injected into `CommandProcessor`. Directly after construction, `void_abandoned_at_startup()` runs, followed by `persist_now()` when anything was voided.
- Added `self.__fresh_claim_at: Dict[str, float]`.
- `__process_commands`: after `handle()` returns, `pop_fresh_claims()` is merged into `__fresh_claim_at`. There is no clock read there. On success, a non-USER QUEUE with a fresh claim calls `_discard_pending_notices` and `_cancel_auto_delete` with cause "new transfer claimed". The USER branch is unchanged.

## Existing tests adapted

- `test_file_operation_manager.py`, the direct `CommandProcessor(...)` in the launch-window test: added `ownership=MagicMock(claim.return_value=ClaimResult.UNOWNED)` and the `ClaimResult` import. This is required by the new constructor argument.
- `test_controller.py`, `TestProcessCommandsSanitization._make_controller`: added `_Controller__ownership` (a MagicMock with `pop_fresh_claims.return_value = {}`) and `_Controller__fresh_claim_at = {}`. No assertion changed. The other `Controller.__new__` helpers in that file do not call `__process_commands`, so they were left alone.

No other existing test needed a change. No assertion was weakened.

## Gate outputs

- `pytest test_prune_ownership.py -q`: `29 passed, 3 warnings, 2 subtests passed in 0.34s`
- `-k "claim_save_retry_after_fix or claim_save_generic_error or fresh_claim_time"`: `4 passed, 25 deselected`
- `test_controller.py -k TestProcessCommandsSanitization`: `2 passed, 40 deselected`
- Controller suite (excluding test_extract_process and test_scanner_process): `1158 passed, 38 warnings, 123 subtests passed in 39.02s`
- Full unit and integration suite, with the five macOS-local exclusions: `2252 passed, 62 skipped, 102 warnings, 312 subtests passed in 60.40s`
- `uvx ruff@0.15.22 check src/python/` (whole tree): `All checks passed!`
- Greps:
  - command_processor.py: `self.__ownership.claim(` 1, `rollback_claim` 2, `persist_now()` 3, `retire(file.name, "deleted locally")` 1
  - controller.py: `void_abandoned_at_startup` 1, `__fresh_claim_at` 2, `time.monotonic()` in `__process_commands` (non-comment lines) 0, `_PRUNING_UPGRADE_NOTICE` 2, `default 300 s` 0, `At the default 60 s delay this waits ~24 min` 1, the D-09 probe phrase 1, `new transfer claimed` 2

## Deviations from Plan

### Auto-fixed Issues

**1. [Rule 3 - Blocking] D-09 constant split to satisfy the single-line probe**
- **Found during:** Task 2
- **Issue:** The must_haves probe greps for the first sentence of the notice up to "automatically deleted" on one line. The first split of the string literal broke that phrase across two lines, so the grep printed 0.
- **Fix:** Split the adjacent string literals at sentence boundaries instead. The joined text is unchanged; the test compares it with the D-09 text exactly.
- **Cost if wrong:** None at runtime.
- **Commit:** 63fc9ecf

**2. [Test design] Where the "not started" WARNING is asserted**
- **Found during:** Task 1
- **Issue:** The plan asks for one WARNING saying the transfer was not started. The CommandProcessor logs through `logger.getChild(...)`, and in the harness that is a separate mock. Separately, the controller's own "Command failed. ..." line also contains "not started".
- **Fix:** The claim_save test counts the warnings that contain "not started" on the child-logger mock (`_child_messages`), and expects exactly one per item. The generic-error test checks the controller logger for exactly one WARNING containing both "OSError" and "disk full", which is the `persist_now()` line.
- **Cost if wrong:** None. Both lines are asserted where they are actually logged.

**3. [Test design] Durability state file inside the temp downloads folder**
- The plan puts the state file inside the temp dir. It is named `controller-state.json`, so it never matches an item name in the `os.listdir` check, which only looks at entries that start with the item's name.

## Assumption Drift (advisory)

- **Found during:** Task 1, abandoned_claim test
- **Planned:** After the rebuild, run a DOWNLOADED model pass for a hand-placed copy if the harness can.
- **Actual:** The model pipeline does not call `mark_complete` until plan 131-05. The test therefore asserts `_own().mark_complete(name, [name])` returns False and that no record exists, which is the fallback the plan names.
- **Cost if wrong:** Plan 131-05 should add the model-pass variant once the pipeline marks completion.

## Threat Flags

None. No new endpoint or auth path. The state-file write on the queue path goes through the existing persist callback, which is covered by T-131-25 and T-131-79.

## Requirements

REQUIREMENTS.md is not changed. PRUNE-01 (record before transfer) and PRUNE-05 (upgrade notice) are implemented here. PRUNE-02 also depends on the delete path, which plan 131-07 switches over. As in 131-02 and 131-03, marking them complete is left for when the delete path uses the record.

## Commits

- 3cd9a3da test(131-04): add failing tests for ownership claim at queue and upgrade notice
- 63fc9ecf feat(131-04): claim ownership before transfer start and log upgrade notice

## TDD Gate Compliance

The RED commit `test(131-04)` comes before the GREEN commit `feat(131-04)`. There was no refactor commit.

## Self-Check: PASSED

- FOUND: src/python/tests/unittests/test_controller/test_prune_ownership.py
- FOUND: src/python/controller/command_processor.py, src/python/controller/controller.py
- FOUND: 3cd9a3da, 63fc9ecf
