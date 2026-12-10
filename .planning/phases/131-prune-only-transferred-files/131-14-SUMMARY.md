---
phase: 131-prune-only-transferred-files
plan: 14
subsystem: controller/extract
tags: [extract, pruning, gap-closure, WR-02, tdd]
requires: ["131-09"]
provides: ["extract worker closes the request as failed on any exception"]
affects: [FileOperationManager.is_extraction_pending, auto-delete resume]
tech-stack:
  added: []
  patterns: ["broad except Exception after the specific ExtractError handler, logged with logger.exception"]
key-files:
  created: []
  modified:
    - src/python/controller/extract/dispatch.py
    - src/python/tests/unittests/test_controller/test_extract/test_dispatch.py
    - src/python/tests/unittests/test_controller/test_file_operation_manager.py
decisions:
  - "An unexpected (non-ExtractError) exception while extracting a task ends it as failed through the existing notification path; no outputs reported, request closed"
requirements: [PRUNE-07]
metrics:
  completed: 2026-11-30
  tasks: 2
  files: 3
---

# Phase 131 Plan 14: Close the extract request on any worker error (WR-02) Summary

The extract worker now turns any exception raised while extracting a task into a failed, closed request (logged as "Unexpected error during extraction" with traceback), so a PermissionError or similar can no longer kill the worker thread and leave pruning paused until restart.

## RED (commit 22c9c789)

Tests added (all names contain `unexpected_worker_error`):

- `test_dispatch.py::TestExtractDispatch` (each `@pytest.mark.timeout(5)`, 3-second `time.monotonic()` deadline, shared helper `_assert_unexpected_worker_error_closes_request`):
  - `test_unexpected_worker_error_permission_error_closes_request`
  - `test_unexpected_worker_error_os_error_closes_request`
  - `test_unexpected_worker_error_runtime_error_closes_request`
  - `test_unexpected_worker_error_value_error_closes_request`
  - `test_unexpected_worker_error_worker_survives_for_next_task`
  - `test_unexpected_worker_error_logged_with_traceback`
- `test_file_operation_manager.py::TestExtractionPending::test_extraction_pending_cleared_after_unexpected_worker_error` (`@pytest.mark.timeout(10)`, real `ExtractDispatch`, `Extract` patched, process boundary replaced by a list).

RED run (`-k unexpected_worker_error -rf`), exit 1, 21.6 s:

```
FAILED tests/unittests/test_controller/test_extract/test_dispatch.py::TestExtractDispatch::test_unexpected_worker_error_logged_with_traceback
FAILED tests/unittests/test_controller/test_extract/test_dispatch.py::TestExtractDispatch::test_unexpected_worker_error_os_error_closes_request
FAILED tests/unittests/test_controller/test_extract/test_dispatch.py::TestExtractDispatch::test_unexpected_worker_error_permission_error_closes_request
FAILED tests/unittests/test_controller/test_extract/test_dispatch.py::TestExtractDispatch::test_unexpected_worker_error_runtime_error_closes_request
FAILED tests/unittests/test_controller/test_extract/test_dispatch.py::TestExtractDispatch::test_unexpected_worker_error_value_error_closes_request
FAILED tests/unittests/test_controller/test_extract/test_dispatch.py::TestExtractDispatch::test_unexpected_worker_error_worker_survives_for_next_task
FAILED tests/unittests/test_controller/test_file_operation_manager.py::TestExtractionPending::test_extraction_pending_cleared_after_unexpected_worker_error
7 failed, 75 deselected, 33 warnings in 21.61s
```

Assertion lines (none failed by timeout):

```
logged_with_traceback:   AssertionError: False is not true : logger.exception calls: []
4 exception-type tests:  AssertionError: Expected 'mock' to be called once. Called 0 times.   (extract_failed, helper line 200)
worker_survives:         AssertionError: Expected 'mock' to be called once. Called 0 times.   (extract_completed for "bbb")
manager test:            AssertionError: True is not false   (line 909, AFTER: is_extraction_pending("bundle.rar"))
```

In the manager test the two BEFORE assertions (pending True for "bundle.rar" and "Other") passed in the red run; the failure is on the first AFTER assertion. pytest also reported `PytestUnhandledThreadExceptionWarning: Exception in thread ExtractWorker ... PermissionError: denied`, confirming the worker thread died.

`-k "not unexpected_worker_error"` on the two files: 75 passed. Grep counts: 6 in test_dispatch.py, 1 in test_file_operation_manager.py. Diff stat: only the two test files.

## GREEN (commit c98d631b)

`ExtractDispatch.__worker` in `src/python/controller/extract/dispatch.py`:

1. Inner handler around `Extract.extract_archive(...)`: `except ExtractError:` became `except Exception:`, so staged output is discarded for any archive-tool failure before re-raising (comment extended to say it covers unwrapped errors such as a permission error creating the staging folder).
2. Outer handler: kept `except ExtractError:` with "Caught an extraction error"; added `except Exception:` with `self.logger.exception("Unexpected error during extraction")` and `completed = False`, with a comment explaining that an unclosed request keeps pruning paused until restart. No `BaseException`. `finally`, notification block and helper methods unchanged; a failed task still reports no outputs.

## The three links of the proof

| Link | Covered by |
|------|-----------|
| (1) Worker closes the request on any error | the 6 `test_dispatch.py` `unexpected_worker_error` tests |
| (2) A closed request frees every other item | `test_extraction_pending_cleared_after_unexpected_worker_error` (single-file archive, same-folder scope: "Other" blocked before, free after) |
| (3) A parked auto-delete resumes when the block ends | existing `extract_blocked_resume` tests in `test_prune_ownership.py` (plan 131-10), run as a gate, not edited |

## Gate outputs (observed)

- `-k unexpected_worker_error` on test_dispatch.py + test_file_operation_manager.py: `7 passed, 75 deselected`
- `test_prune_ownership.py -k extract_blocked_resume`: `15 passed, 91 deselected`
- test_dispatch.py + test_dispatch_staging.py + test_file_operation_manager.py: `119 passed, 21 subtests passed`
- `tests/unittests/test_controller tests/unittests/test_web` (macOS exclusions test_extract_process.py, test_scanner_process.py): `1852 passed, 202 subtests passed`, exit 0
- `uvx ruff@0.15.22 check .` (whole tree from src/python): `All checks passed!`
- grep: "Unexpected error during extraction" = 1, "Caught an extraction error" = 1, non-comment `except BaseException` = 0; `git diff HEAD~1 --stat` = dispatch.py only

Process-boundary tests (`test_extract_process.py`, 10 tests) are not runnable on macOS and are pending Linux PR CI.

## Commits

- 22c9c789 test(131-14): an unexpected extract-worker error must close the request
- c98d631b fix(131-14): close the extract request on any worker error

## Deviations from Plan

None - plan executed exactly as written.

## TDD Gate Compliance

RED `test(131-14)` commit 22c9c789 precedes GREEN `fix(131-14)` commit c98d631b (the plan names the GREEN commit `fix`, not `feat`). No refactor commit was needed.

## Threat Flags

None. The new handler logs to the server log only; listener calls carry no error text.

## Self-Check: PASSED

- FOUND: src/python/controller/extract/dispatch.py, test_dispatch.py, test_file_operation_manager.py
- FOUND: 22c9c789, c98d631b
