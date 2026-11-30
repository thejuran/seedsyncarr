---
phase: 131-prune-only-transferred-files
plan: 10
subsystem: controller-extract-autodelete
tags: [extraction, auto-delete, root-reservation, ownership, safety, tdd]
requires:
  - "131-06 ExtractProcess.extract(file, ownership_id=, seq=) and pop_closed(); ExtractCompletedResult.seq"
  - "131-04 RootReservations shared by CommandProcessor and the auto-delete Timer; TransferOwnership.record_id"
provides:
  - "FileOperationManager.extract(file, ownership_id=None, others_busy=None) -> bool"
  - "FileOperationManager.is_extraction_pending(name) / mark_extraction_results_applied(results) / submit_parked_extractions(others_busy) -> int"
  - "FileOperationManager._extraction_scope(config) -> (scope, unknown) with _SCOPE_SAME / _SCOPE_DISJOINT / _SCOPE_OVERLAP"
  - "RootReservations.any_held(exclude=None)"
  - "Controller extraction guard in __execute_auto_delete; parked-root table __auto_delete_extraction_waiters; __resume_extraction_blocked_auto_deletes"
affects:
  - "131-07 (deletion evidence switches to ownership; the extraction guard and parking stay in front of it)"
  - "131-08 (SECURITY.md must describe T-131-84 remainder with the qualification used here)"
tech-stack:
  added: []
  patterns:
    - "Set-then-check on both sides: the command registers its request before probing reservations; the Timer takes its reservation before reading the request table"
    - "A request closes only through its own outcome (completion applied, or closed number), never through the status listing"
    - "Per-budget seen set emptied wherever the re-arm counter is, so parking cannot repeat without a new extraction"
key-files:
  created: []
  modified:
    - src/python/controller/file_operation_manager.py
    - src/python/controller/root_reservation.py
    - src/python/controller/command_processor.py
    - src/python/controller/controller.py
    - src/python/controller/model_pipeline.py
    - src/python/tests/unittests/test_controller/base.py
    - src/python/tests/unittests/test_controller/test_file_operation_manager.py
    - src/python/tests/unittests/test_controller/test_root_reservation.py
    - src/python/tests/unittests/test_controller/test_prune_ownership.py
    - src/python/tests/unittests/test_controller/test_controller.py
decisions:
  - "_extraction_scope returns (scope, unknown) so the start-up WARNING is logged only for an unestablished relation, not for a path-nesting OVERLAP"
  - "The success path of __execute_auto_delete also discards the root from the per-budget seen set, beside its re-arm counter pop, to keep the seen set a subset of the counter table"
  - "The resume method keeps a root parked unless is_extraction_pending returns exactly False (fail closed on a non-bool answer)"
metrics:
  duration: "~50 min"
  completed: 2026-11-29
  tasks: 3
  files: 10
---

# Phase 131 Plan 10: Extraction and Pruning Exclusion Summary

SeedSyncarr's extractor and its auto-delete no longer act on the same folders at the same time. Each EXTRACT command now opens a numbered request in a table inside the controller process. The request is opened inside the item's root reservation and closed only by that request's own outcome. The auto-delete Timer defers while a request marks its root. Which roots a request marks depends on the extraction scope, worked out once at start-up from the two configured folders (SAME, DISJOINT, or OVERLAP; device and inode are compared, and an unestablished relation counts as OVERLAP). A root whose re-arm budget runs out while an extraction holds it back is parked, not given up, and is rescheduled once the extraction ends. EXTRACT now passes the item's ownership record id, so an owned item's extraction outputs can be recorded.

## RED (commit ba568615)

**base.py:** added `self.mock_file_op_manager.is_extraction_pending.return_value = False`, with a comment explaining it.

**test_root_reservation.py:** four `any_held` tests. All failed with `AttributeError`.

**test_file_operation_manager.py:** new class `TestExtractionPending`, 26 tests, all named `extraction_pending_*`.
- Request table: registration and numbering; `status_before_result` (two tests); completion applied before any status; closed number; two requests for the same item; malformed results; malformed closed list; extract raises; the limit; `stop()`.
- Scope:
  - `cross_root`: single-file archive, extraction folder inside the downloads folder, downloads folder inside the extraction folder, and two `samefile_ancestor` tests.
  - `disjoint_folders`: two tests, using the real `os.path.samefile`.
  - Same directory, given as the same path and through a symlink.
  - `samefile_alias`.
  - `uncertain_blocks`: one test with 10 subtests.
- Held back (`parked`): held back while others are busy; submitted once free; a directory item is not held back; a send that raises.

On the code before GREEN, 22 tests failed outright with AttributeError, TypeError, KeyError or an assertion. Four more parent tests reported PASSED, but every one of their subtests failed (SUBFAILED): malformed_results, malformed_closed, same_directory and uncertain_blocks.

**test_prune_ownership.py:** a shared mixin `_ExtractionScenarioMixin`, plus two classes:
- `TestExtractionExclusion`: 15 tests.
- `TestExtractionBlockedResume`: 15 tests, all named `extract_blocked_resume_*`.

Red-first evidence, quoted from the failing runs:
- **extract_race** (`test_extract_race_extraction_first`, `test_extract_race_pending_at_fire_defers`, `test_extract_race_cross_root_timer_defers`): `AssertionError: Expected 'delete_local' to not have been called. Called 1 times.` The Timer deleted "Pack" although an extraction had been accepted. `test_extract_race_deletion_first` failed with `AssertionError: Expected 'on_success' to not have been called. Called 1 times.`: EXTRACT was accepted while the deletion held the reservation.
- **extract_blocked_resume_after_budget** (round 3): failed at `self.assertEqual(1, len(self._paused("Other")))` with `AssertionError: 1 != 0`. No "paused" line was logged, and the release was not kept for rescheduling. On the old code the first fire deleted the release despite the open extraction, and the next 24 fires deferred on the reservation the deletion kept.
- **extract_blocked_resume_model_extracting** (round 4): `AssertionError: Lists differ: [] != ["Auto-delete given up for 'Other' after 24 deferrals; last reason: file is in state State.EXTRACTING. Local copy left in place"]`. A release shown as EXTRACTING was given up after 24 deferrals.
- `closed_between_checks` and `mixed_reasons_parked_after_extraction` failed on assertions. The others failed with AttributeError on `__auto_delete_extraction_waiters`, `__auto_delete_extraction_seen`, `_AUTO_DELETE_MAX_EXTRACTION_WAITERS` (patched without `create=True`) or `__resume_extraction_blocked_auto_deletes`, with KeyError on `ownership_id` or `others_busy`, or on assertions (no 409, no 503, no per-cycle call, no "applied" call).

**Guards that were already green before GREEN:**
- `test_extract_race_not_pending_at_fire_deletes`
- `test_extract_reservation_free_after_success`

Gate result for the RED task:
- The rest of the controller suite: `1231 passed, 59 deselected, 123 subtests passed`.
- ruff: clean.
- There were no import or collection errors.

## GREEN part 1 (commit 4d6bde17): request table

**root_reservation.py:** added `any_held(exclude=None)` under the registry lock, and one paragraph in the module docstring.

**file_operation_manager.py:**
- **Module constants:** `_MAX_OPEN_EXTRACTIONS = 1000`, plus `_SCOPE_SAME`, `_SCOPE_DISJOINT` and `_SCOPE_OVERLAP`.
- **State in `__init__`:** a leaf `__extract_lock`, `__extract_seq`, `__extract_open` (number -> (name, outside)), `__extract_parked`, and `__extract_scope`. When the relation between the two folders cannot be established, one WARNING with no paths is logged at start-up.
- **`_extraction_scope(config)`** never raises and checks in this order:
  1. The flag `is True` gives SAME. A flag that is not a bool gives OVERLAP.
  2. A path that is not a str, or is empty, gives OVERLAP.
  3. Equal `realpath` gives SAME.
  4. A path that is not a directory gives OVERLAP.
  5. `os.path.samefile` gives SAME.
  6. `commonpath` equal to one of the two gives OVERLAP (by path).
  7. Walking the parent directories with `samefile` in both directions gives OVERLAP when one matches.
  8. Otherwise DISJOINT.
  Any exception gives OVERLAP. `os.path.*` is resolved at call time, so the tests' patches take effect. The docstring states the T-131-84 remainder and does not claim more than that.
- **`extract(file, ownership_id=None, others_busy=None) -> bool`:**
  1. Register the request. A full table logs a WARNING and returns False.
  2. Hold the request back when it can reach other folders and the probe is True.
  3. Send it. If sending raises, the request is removed and the exception propagates.
- **`submit_parked_extractions(others_busy) -> int`:** a failed send closes that request and logs one WARNING with the exception type name.
- **`mark_extraction_results_applied(results)`:** accepts only int, non-bool `seq` values from a list.
- **`update_active_extracting_files`:** keeps its existing listing replacement, then closes the numbers from `pop_closed()`. A value that is not a list is ignored.
- **`is_extraction_pending(name)`:** the status listing does not decide it (grep count 0).
- **`stop()`:** clears the table and the held-back list after the join.

**Existing assertion adapted:** test_file_operation_manager.py line 145 (`test_extract_delegates_to_extract_process`): `assert_called_once_with(mock_file)` became `assert_called_once_with(mock_file, ownership_id=None, seq=1)`.

## GREEN part 2 (commit 90d1fc22): wiring

**command_processor.py `_handle_extract`:**
- The three existing checks are unchanged. Then it calls `acquire(file.name, "extract")`. A held root gets 409 naming the holder.
- Inside `with reservation:` it calls `extract(file, ownership_id=self.__ownership.record_id(file.name), others_busy=lambda: any_held(exclude=file.name))`.
- `accepted is False` returns 503 with "Too many extractions are pending; retry shortly".
- The class docstring now says that EXTRACT takes the reservation.

**controller.py:**
- **Constants:** `_AUTO_DELETE_MAX_EXTRACTION_WAITERS = 1000` and `_AUTO_DELETE_REASON_EXTRACTION = "extraction submitted or in progress"`. `Set` was added to the typing import.
- **New state in `__init__`:** `__auto_delete_extraction_waiters` (root -> epoch) and `__auto_delete_extraction_seen` (a set).
- **`process()`:**
  - `submit_parked_extractions(self.__root_reservations.any_held)` runs right after `cleanup_completed_processes()`.
  - `__resume_extraction_blocked_auto_deletes()` runs right after `__update_model()`.
- **`__execute_auto_delete`:**
  - The guard order is unchanged: state guard, then submitted-unobserved, then the new extraction guard, then pack and coverage.
  - New `extraction_seen` local. The state guard sets it to `file.state == EXTRACTING and is_extraction_pending(file_name) is True`. The extraction guard sets it to True.
  - The deferral call passes `extraction_seen=extraction_seen`. The guard's comment names T-131-84 and makes no absolute claim.
- **`__defer_auto_delete(..., extraction_seen=False)`:**
  - Reads `extraction_open` from the request table before taking the lock.
  - Adds the root to the seen set after the early returns.
  - When the budget is exhausted, it parks the root if `extraction_open or seen` and there is room in the bound, and logs the INFO "Auto-delete of '{}' paused after {} deferrals: {}; it will be rescheduled when the extraction ends". Otherwise it logs the WARNING, whose text is unchanged.
  - The reason text is not compared with anything (grep count 0 in the method range). The docstring was rewritten to match.
- **`__resume_extraction_blocked_auto_deletes`:**
  1. Copies the table under `__auto_delete_lock`.
  2. Skips roots that are still pending.
  3. Reads `imported_file_names` under `__model_lock`.
  4. Under `__auto_delete_lock` it checks shutdown, the entry's epoch, the current epoch, the import and any newer Timer. It then either re-arms with a fresh budget (INFO "rescheduled") or drops the entry (DEBUG).
  The two locks are never nested.
- **Places where a root's re-arm counter is removed, and what now happens to the waiters table and seen set there** (found with `grep -n "__auto_delete_rearms"`):
  - `exit()` (line 509): both are cleared.
  - `_cancel_auto_delete` (1279): the waiter entry is popped and the seen entry discarded.
  - `__schedule_auto_delete` (1335): the waiter entry is popped and the seen entry discarded.
  - The exhausted branch of `__defer_auto_delete` (1399): the seen entry is read and discarded.
  - `__clear_auto_delete_rearms` (1444): the seen entry is discarded.
  - The resume method (1488): the seen entry is discarded.
  - The success path of `__execute_auto_delete` (1700): the seen entry is discarded (see Deviations).

**model_pipeline.py `feed_model_builder`:** `mark_extraction_results_applied(extracted_results)` runs after the `add_extracted` loop and its `persist_now()`, whether or not ownership is set.

## Test helpers given the `is_extraction_pending` default

- `tests/unittests/test_controller/base.py`: `BaseControllerTestCase.setUp`.
- `tests/unittests/test_controller/test_controller.py` `TestAutoDeleteLogSanitization._make_controller_for_auto_delete`: the `Controller.__new__` helper. It also gets `__auto_delete_extraction_waiters = {}` and `__auto_delete_extraction_seen = set()`.
- Other `Controller.__new__` helpers were checked and none reach the auto-delete paths:
  - test_controller.py lines 49, 178, 272 and 488: capacity, webhook imports with auto-delete disabled, command processing, status.
  - test_scan_clock_safety.py line 48: status.
- `test_transfer_state_safety.py` builds a Controller around its own patched FileOperationManager, but it runs with auto-delete disabled and never reaches the Timer, so it needed no default. The new `process()` calls are harmless there: the parked table is empty, and `submit_parked_extractions` is a MagicMock.

## Gate outputs

- Controller unit suite (Task 3 verify command): `1290 passed, 63 warnings, 144 subtests passed in 65.17s`.
- Full unit and integration suite, with the five macOS exclusions: `2384 passed, 62 skipped, 127 warnings, 333 subtests passed in 88.47s`.
- Probes:
  - `-k 'extract_race or extract_reservation or extract_carries or extract_result_applied or extract_parked or extract_blocked_resume'`: 29 passed.
  - `-k extraction_pending`: 26 selected.
  - `-k 'status_before_result or cross_root'`: 7.
  - `-k 'status_before_result or cross_root or parked'`: 10.
  - `-k 'disjoint_folders or uncertain_blocks'`: 3.
  - `-k 'samefile_alias or samefile_ancestor'`: 3.
  - `-k extract_blocked_resume`: 15 passed.
  - The seven-name D-25 selection: 7 passed.
  - `-k extract_blocked_resume_mixed_reasons_parked`: 2.
  - The test_file_operation_manager selection of all scope names: `14 passed, 10 subtests passed`.
- `test_auto_delete_rearm.py`: `30 passed`, unchanged.
- `uvx ruff@0.15.22 check src/python/`: `All checks passed!`
- Acceptance greps:

  | Grep | Count |
  |------|-------|
  | `is_extraction_pending(` in non-comment lines of controller.py | 4 |
  | `_AUTO_DELETE_REASON_EXTRACTION` inside `__defer_auto_delete` | 0 |
  | `resume_extraction_blocked_auto_deletes(` | 2 |
  | `can never be writing` | 0 |
  | `compares against it, so it is written once` | 0 |
  | `acquire(file.name, "extract")` | 1 |
  | the `ownership_id=` line | 1 |
  | `submit_parked_extractions(` | 1 |
  | `T-131-84` | 1 |
  | `extraction_seen=extraction_seen` | 1 |
  | `extracting=state_extracting` | 0 |
  | `_AUTO_DELETE_MAX_EXTRACTION_WAITERS` | 2 |
  | `_AUTO_DELETE_REASON_EXTRACTION` | 2 |
  | `__auto_delete_extraction_seen` | 10 |
  | `mark_extraction_results_applied(` in model_pipeline.py | 1 |
  | scope constants | 18 |
  | `os.path.samefile` | 2 |
  | `last reason is an open extraction` | 0 |

## What PR CI still has to confirm

- `test_extract_process.py` cannot run on macOS; Linux PR CI is its authority. This plan did not change the extract process, but the request numbers it reports now come from real EXTRACT commands.
- No real extraction was run end to end against a real ExtractProcess here. The wiring was verified with the scenario harness, which uses a mocked file-operation manager, and with the manager unit tests, which use a mocked ExtractProcess.

## Deviations from Plan

### Auto-fixed Issues

**1. [Rule 2 - Correctness] The success path also clears the per-budget seen mark**
- **Found during:** Task 3
- **Issue:** The plan lists five places that clear the seen set. It also asks for every place that removes a root's re-arm counter to be found, and requires the seen set to always be a subset of the counter table. The success path in `__execute_auto_delete` removes the counter as well. Without a discard there, a stale mark would stay behind after a successful deletion. The acceptance line "the only additions there are the extraction guard and the extraction_seen local" did not account for this.
- **Fix:** one `self.__auto_delete_extraction_seen.discard(file_name)` beside the existing `__auto_delete_rearms.pop` in the final commit block.
- **Cost if wrong:** none for behavior. The worst case is one extra line in the `__execute_auto_delete` diff.
- **Files modified:** src/python/controller/controller.py
- **Commit:** 90d1fc22

**2. [Rule 2 - Correctness] Scope helper returns whether the relation was unknown**
- **Found during:** Task 2
- **Issue:** The plan requires a start-up WARNING only for OVERLAP reached by a rule other than path nesting. A helper that returns only the scope cannot tell the two apart.
- **Fix:** `_extraction_scope(config)` returns `(scope, unknown)`.
- **Cost if wrong:** a private static signature; no caller outside the class.
- **Commit:** 4d6bde17

## Known Stubs

None.

## Threat Flags

None. No new network endpoint, auth path or persisted schema. The request table and the parked table are in memory and bounded.

## Self-Check: PASSED

- All ten modified files exist.
- Commits ba568615, 4d6bde17 and 90d1fc22 are present in `git log`.
- PRUNE-02 and PRUNE-07 are not marked complete in REQUIREMENTS.md. Deletion evidence still follows the downloaded list until plan 131-07, so neither requirement is complete end to end yet.
