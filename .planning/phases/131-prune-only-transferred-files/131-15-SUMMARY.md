---
phase: 131-prune-only-transferred-files
plan: 15
subsystem: controller
tags: [auto-extract, retry, logging, gap-closure, WR-03]
requires: ["131-09"]
provides:
  - "Refused automatic extraction (409/503) retried with growing spacing until accepted or no longer a candidate"
  - "Controller.Command.quiet: receipt and refusal of a quiet command logged at DEBUG"
  - "FileOperationManager full-table refusal written at WARNING once per item, bounded remembered set, one aggregate WARNING per overflow episode"
affects: [auto_queue, controller command processing, file_operation_manager extract]
tech-stack:
  added: []
  patterns: ["callback on automatic commands reporting outcome back to AutoQueue", "per-item exponential retry spacing with cap", "warn-once-per-item log de-duplication with bounded memory"]
key-files:
  created:
    - src/python/tests/unittests/test_controller/test_auto_extract_retry.py
  modified:
    - src/python/controller/auto_queue.py
    - src/python/controller/controller.py
    - src/python/controller/file_operation_manager.py
    - src/python/tests/unittests/test_controller/test_auto_queue.py
key-decisions:
  - "A refused automatic extraction is retried by AutoQueue (re-sending the same EXTRACT through the same checks), not parked by FileOperationManager, so the extraction/pruning exclusion code is untouched"
  - "Retry wait 5 s doubling to a 300 s cap, no attempt limit; only codes 409 and 503 are retried"
  - "The controller reads the quiet flag with getattr(..., False) is True, so a command object without the attribute (or a MagicMock in tests) keeps the old log levels"
requirements-completed: [PRUNE-07]
metrics:
  duration: ~35 min
  completed: 2026-11-30
---

# Phase 131 Plan 15: Retry a refused automatic extraction, quietly — Summary

AutoQueue now attaches a callback to every automatic EXTRACT and re-sends one refused with 409 (busy) or 503 (too many pending) on a later cycle, waiting 5 s and doubling to a 300 s cap, until it is accepted or the item stops being an automatic-extraction candidate. Repeats are quiet: AutoQueue, the controller and the file operation manager log them at DEBUG.

## Design choice

The retry lives in AutoQueue, which has no part in deciding deletions, and the re-sent command goes through exactly the checks the first one did (root reservation, request table, ownership record id). Parking a busy request in FileOperationManager was rejected because it would change the extraction/pruning exclusion code from plan 131-10, where a mistake can cost files; a mistake in the retry can only cost a delayed extraction.

## RED (commit 7cd1dd41)

32 tests whose names contain `extract_refused`: 20 in `test_auto_queue.py` (mocked controller) and 12 in the new `test_auto_extract_retry.py` (6 on the real Controller/CommandProcessor/AutoQueue path, 6 on a real FileOperationManager with `_MAX_OPEN_EXTRACTIONS` patched to 2). RED run against the unchanged code (`-k extract_refused -rf`), exit 1:

```
FAILED test_auto_queue.py::TestAutoQueue::test_extract_refused_409_is_retried
FAILED test_auto_queue.py::TestAutoQueue::test_extract_refused_503_is_retried
FAILED test_auto_queue.py::TestAutoQueue::test_extract_refused_acceptance_resets_the_wait
FAILED test_auto_queue.py::TestAutoQueue::test_extract_refused_first_command_carries_callback
FAILED test_auto_queue.py::TestAutoQueue::test_extract_refused_log_line_has_no_raw_crlf
FAILED test_auto_queue.py::TestAutoQueue::test_extract_refused_logs_once_at_start_and_once_on_acceptance
FAILED test_auto_queue.py::TestAutoQueue::test_extract_refused_only_repeats_are_quiet
FAILED test_auto_queue.py::TestAutoQueue::test_extract_refused_repeatedly_is_never_given_up
FAILED test_auto_queue.py::TestAutoQueue::test_extract_refused_retry_accepted_stops_retries
FAILED test_auto_queue.py::TestAutoQueue::test_extract_refused_retry_waits_the_interval
FAILED test_auto_queue.py::TestAutoQueue::test_extract_refused_wait_grows
FAILED test_auto_queue.py::TestAutoQueue::test_extract_refused_wait_is_capped
FAILED test_auto_extract_retry.py::TestAutoExtractRetryOnControllerPath::test_extract_refused_409_end_to_end_retried_without_log_growth
FAILED test_auto_extract_retry.py::TestAutoExtractRetryOnControllerPath::test_extract_refused_503_end_to_end_retried_without_log_growth
FAILED test_auto_extract_retry.py::TestAutoExtractRetryOnControllerPath::test_extract_refused_quiet_command_accepted_logs_receipt_at_debug
FAILED test_auto_extract_retry.py::TestAutoExtractRetryOnControllerPath::test_extract_refused_quiet_command_logs_at_debug
FAILED test_auto_extract_retry.py::TestExtractRefusalLogOnRealManager::test_extract_refused_log_lines_have_no_raw_crlf
FAILED test_auto_extract_retry.py::TestExtractRefusalLogOnRealManager::test_extract_refused_manager_remembers_at_most_cap_items
FAILED test_auto_extract_retry.py::TestExtractRefusalLogOnRealManager::test_extract_refused_other_item_warns_on_its_own
FAILED test_auto_extract_retry.py::TestExtractRefusalLogOnRealManager::test_extract_refused_overflow_episode_ends_when_there_is_room
FAILED test_auto_extract_retry.py::TestExtractRefusalLogOnRealManager::test_extract_refused_same_item_warns_once
FAILED test_auto_extract_retry.py::TestExtractRefusalLogOnRealManager::test_extract_refused_warns_again_after_acceptance
22 failed, 10 passed, 89 deselected, 3 warnings in 1.56s
```

Every failure was an `AssertionError` on a count, flag or log assertion (for example `2 != 1` for callback/command counts, `1 not greater than or equal to 6` for end-to-end attempts, `Lists differ: [] != ['Received command Action.EXTRACT for file Pack']` for the quiet flag, `'further items' not found in "Extraction of 'Charlie' refused: 2 extractions are already pending"`). None failed on AttributeError, TypeError or collection. The 10 that passed are guards for unchanged behaviour (other codes not retried, removed item/pattern/EXTRACTING not retried, disabled auto-extract, plain command logs as before, held-back request accepted once). `test_auto_queue.py -k "not extract_refused"`: 89 passed.

## GREEN (commit cdefd512)

- **auto_queue.py:** `import time`; `EXTRACT_RETRY_INTERVAL_SECONDS = 5`, `EXTRACT_RETRY_MAX_INTERVAL_SECONDS = 300`, `_EXTRACT_RETRY_CODES = (409, 503)`; three per-name collections (retry set, last-attempt time, refusal count); a `_AutoExtractCallback` (`Controller.Command.ICallback`) on every automatic EXTRACT. A 409/503 adds the name to the retry set and logs one INFO "... was refused (code N); it will be retried" on the first refusal, DEBUG afterwards; any other code forgets the name. Acceptance logs one INFO "... accepted after N refused attempt(s)" if there were refusals and forgets the name. `process()` re-checks each retry against the model with the same accept predicate as first attempts (one local function used for both) and through `__filter_candidates`; names that are gone or no longer pass are forgotten. The wait is `min(5 * 2 ** min(refusals-1, 16), 300)`. Repeats are built with `quiet=True` and log "Retrying automatic extraction of ..." at DEBUG. Class docstring extended.
- **controller.py:** `Controller.Command.__init__` gains `quiet: bool = False` (stored as `self.quiet`); in `__process_commands`, "Received command" and "Command failed" go to DEBUG for a quiet command, INFO/WARNING otherwise. Callbacks, codes and command handling are unchanged.
- **file_operation_manager.py:** see next section. The `full` condition, registration, held-back list and every other log line are unchanged; the `typing` import gained `Set`.

## File operation manager: one WARNING per item, bounded

Under `__extract_lock`, a full-table refusal has one of three outcomes. (1) The item is already in `__extract_refusal_logged`: a repeat, logged at DEBUG. (2) It is not there and the set has room (fewer than `_MAX_OPEN_EXTRACTIONS` names): it is added and the existing line is written at WARNING. (3) The set is full: nothing is added or removed; the first such refusal sets `__extract_refusal_overflow` and writes one aggregate WARNING that names no item ("Extractions refused for further items: N extractions are already pending. ..."), and later ones are DEBUG. An accepted request discards its name and ends the overflow episode once the set has room. The set is never emptied on overflow, only on `stop()`. Proven on a real manager: `test_extract_refused_same_item_warns_once` (5 refusals, 1 WARNING, 4 DEBUG), `test_extract_refused_warns_again_after_acceptance`, `test_extract_refused_manager_remembers_at_most_cap_items` (Alpha/Bravo named, Charlie triggers the aggregate, then four rounds of Alpha–Delta with the WARNING count asserted to stay at 3 after every round, a DEBUG record for each of the 16 calls, remembered set at most 2), and `test_extract_refused_overflow_episode_ends_when_there_is_room` (after Alpha is accepted, Charlie gets its own WARNING, Delta starts a new aggregate episode, then no growth over three more rounds).

## Gate outputs (all run locally on macOS)

- `pytest test_auto_queue.py test_auto_extract_retry.py -k extract_refused`: 32 passed
- `pytest test_auto_queue.py test_auto_extract_retry.py`: 121 passed
- `pytest test_auto_extract_retry.py -k "extract_refused and (remembers or episode)"`: 2 passed
- `pytest test_file_operation_manager.py`: 54 passed, 21 subtests passed
- `pytest tests/unittests/test_controller tests/unittests/test_web` (excluding `test_extract_process.py` and `test_scanner_process.py`): 1877 passed, 202 subtests passed, exit 0
- `uvx ruff@0.15.22 check .` (whole tree from src/python): All checks passed
- Grep probe `EXTRACT_RETRY` in command_processor/file_operation_manager/root_reservation: 0
- `EXTRACT_RETRY_INTERVAL_SECONDS` in auto_queue.py: 2; `EXTRACT_RETRY_MAX_INTERVAL_SECONDS`: 2; "will be retried": 1; `__extract_refusal_logged`: 7; `__extract_refusal_overflow`: 5; "further items": 1; no `.clear()` or reassignment of the set inside `extract`
- `git diff HEAD~1 --stat` on the GREEN commit: only auto_queue.py, controller.py, file_operation_manager.py

Linux PR CI remains the authority for the 5 macOS-excluded modules.

## Commits

- 7cd1dd41 test(131-15): a refused automatic extraction must be retried without flooding the log
- cdefd512 fix(131-15): retry a refused automatic extraction with growing spacing and quiet repeats

## Deviations from Plan

**1. [Rule 2 - Robustness] The controller's quiet check is `getattr(command, "quiet", False) is True`, not `command.quiet`**
- **Found during:** Task 2
- **Issue:** Some tests queue MagicMock-like commands; a MagicMock's `quiet` attribute is truthy and would silently move their log lines to DEBUG.
- **Fix:** Only a real boolean True makes a command quiet (the constructor stores `bool(quiet)`), which matches the existing defensive `getattr(command, "origin", None)` in the same method.
- **Cost if wrong:** None functionally; at worst a hand-built command object with a truthy non-bool `quiet` logs at INFO/WARNING as before.
- **Files modified:** src/python/controller/controller.py
- **Commit:** cdefd512

**2. [Minor] Log capture uses a small collecting `logging.Handler` instead of `assertLogs`**
- **Found during:** Task 1
- **Issue:** `assertLogs` fails when a block emits nothing, which made the "no further INFO/WARNING" assertions awkward; the handler counts records by level the same way.
- **Cost if wrong:** None; same records, same level checks.
- **Commit:** 7cd1dd41

**3. [Minor] `test_extract_refused_other_item_warns_on_its_own` refuses Pack twice before Other**
- So it is RED too (it also checks Pack's repeat does not warn again); the plan expected that case to pass already.
- **Cost if wrong:** None.

## Known Stubs

None.

## Notes

- The pre-existing first-attempt INFO line "Auto extracting '{}'" still writes the file name unsanitized; the plan keeps that line as it is, and every new line uses `sanitize_log_value`. Logged here rather than changed (out of scope).

## Self-Check: PASSED

- FOUND: src/python/tests/unittests/test_controller/test_auto_extract_retry.py
- FOUND: commit 7cd1dd41
- FOUND: commit cdefd512
