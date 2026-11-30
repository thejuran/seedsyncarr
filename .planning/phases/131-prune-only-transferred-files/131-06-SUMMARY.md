---
phase: 131-prune-only-transferred-files
plan: 06
subsystem: controller-extract
tags: [ownership, extraction, auto-delete, safety, tdd, containment]
requires:
  - "131-02 TransferOwnership.add_extracted / mark_complete (pending extraction results)"
  - "131-05 ModelPipeline(ownership=...) and the scenario harness"
provides:
  - "ExtractDispatch.extract(model_file, ownership_id=None, seq=0) -> bool"
  - "ExtractListener.extract_completed(name, is_dir, outputs=, sources=, ownership_id=, seq=, sources_complete=) and non-abstract extract_request_closed(seq)"
  - "ExtractCompletedResult.outputs / sources / ownership_id / seq / sources_complete (pickled across the process queue)"
  - "ExtractProcess.extract(file, ownership_id=None, seq=0) and ExtractProcess.pop_closed() -> List[int]"
  - "Destination containment (D-26): staging and output directory must resolve inside the extraction folder before extraction and again before publishing"
  - "ModelPipeline.feed_model_builder forwards every completed result to TransferOwnership.add_extracted"
affects:
  - "131-10 (wires ownership_id and seq into the EXTRACT command; consumes pop_closed for the pending mark)"
  - "131-08 (SECURITY.md entry for T-131-84 remainder)"
tech-stack:
  added: []
  patterns:
    - "Folder listing taken immediately before each archive read as the statement of everything an extraction could have read"
    - "Every numbered request ends in exactly one outcome: a completion or a closure on a queue of its own"
    - "Containment by realpath + commonpath against the resolved extraction folder, re-resolved at every check"
key-files:
  created: []
  modified:
    - src/python/controller/extract/dispatch.py
    - src/python/controller/extract/extract_process.py
    - src/python/controller/model_pipeline.py
    - src/python/tests/unittests/test_controller/test_extract/test_dispatch.py
    - src/python/tests/unittests/test_controller/test_extract/test_dispatch_staging.py
    - src/python/tests/unittests/test_controller/test_extract/test_extract_process.py
    - src/python/tests/unittests/test_controller/test_prune_ownership.py
decisions:
  - "A file listed as a source keeps one entry per identity: an unchanged file is listed once per task, a rewritten one once per identity"
  - "The containment refusal raises ExtractError with a message that names only the kind of directory, so the resolved target never reaches the exception log"
  - "Cleanup tests containment only for paths that exist, so a refusal before anything was written logs exactly one refusal warning"
metrics:
  duration: "~55 min"
  completed: 2026-11-30
  tasks: 2
  files: 7
---

# Phase 131 Plan 06: Recorded Extraction Outputs Summary

The extractor now reports what it published into an item's folder and what was in that folder right before each archive was read. Both lists carry file identities, the ownership record id and the request number. The result carries them across the process boundary, and the pipeline hands them to `TransferOwnership.add_extracted`, which decides whether they become owned. Every numbered request now ends in exactly one outcome: a completion, or a closure. A closure covers a rejected request, a duplicate, or a failure. The extractor also refuses any task whose staging or output directory resolves outside the extraction folder (D-26).

Nothing passes a record id to the extractor yet. Plan 131-10 wires the EXTRACT command. Until then, real results carry `ownership_id=None` and record nothing. The scenario tests build results with an id directly. For that reason PRUNE-07 is not marked complete in REQUIREMENTS.md by this plan: the end-to-end path needs 131-10.

## RED (commit 3a639af9)

**test_dispatch_staging.py** gained three classes on a shared `_OutputsDispatchCase` base. The base runs a real dispatch through staging with `Extract.extract_archive` patched and a MagicMock listener, and stops the dispatch in `addCleanup`.
- `TestExtractDispatchPublishedOutputs` (16 tests, all named `test_outputs_*`; two `outputs_sources_include_companion_volumes*`).
- `TestExtractDispatchRequestOutcome` (4, `request_outcome`).
- `TestExtractDispatchDestinationContainment` (5, `destination_escape`), with separate out and local directories and a third OUTSIDE directory.

Result on the code before GREEN: `24 failed, 1 passed, 12 deselected`. No import or collection errors.
- The outputs and request-outcome tests failed with `TypeError` (`extract()` takes no `ownership_id`/`seq`) or on assertions about the missing kwargs or closure.
- The four refusal tests failed on filesystem assertions. This is the red-first evidence for D-26, from `test_destination_escape_output_dir_before_extraction`: the archive was extracted and published through the link into OUTSIDE.
  ```
  AssertionError: Lists differ: [] != ['v.mkv']
  ```
  The staging-before-extraction and staging-before-publish tests failed on `assertTrue(os.path.isfile(keep))`: the old cleanup or publish removed or moved keep.txt out of OUTSIDE.
- `test_destination_escape_configured_symlink_allowed` passed before and after. It is a guard.

**test_prune_ownership.py** gained `TestOwnershipExtractionOutputs` (13 tests, all named `test_extracted_*`). It reuses the 131-05 helpers by reference (`_cycle`, `_owned_incomplete`, `_model_dir`, `_scan`). RED result: `5 failed, 8 passed`.
- Failed on assertion (behavior-changing):
  - `valid_result_recorded`
  - `pending_extraction_same_cycle_as_completion`
  - `pending_extraction_applied_two_calls_later`
  - `unowned_source_foreign_archive` and `unowned_source_multipart_volume_removed_before_processing`. These two assert exactly one WARNING naming the foreign file, and on the old code nothing was forwarded, so no warning was logged.
- Guards (nothing recorded either way): `empty_outputs_leave_file_unowned`, `never_creates_record`, `unowned_source_rewritten_archive`, `unowned_source_incomplete_report`, `wrong_or_missing_record_id`, `empty_sources`, `output_outside_item_folder`, `magicmock_result_ignored`.
- The multipart scenario's red-first evidence is also the plan 131-02 unit test of the same name and the extractor test `test_outputs_sources_include_companion_volumes_removed_during_extraction` here.

**test_extract_process.py** gained:
- `TestExtractCompletedResult`, with `test_defaults` and `test_fields_survive_pickle`. These are plain unit tests with no child process.
- Two real-process tests in the module's style: `test_rejected_request_closed_under_its_number` (request 5 leads to `pop_closed() == [5]`) and `test_completed_request_carries_its_number_and_is_not_closed` (request 6 completes with `seq == 6` and never appears in `pop_closed()`).

Pre-existing tests in both runnable modules: `76 passed`. `py_compile` of test_extract_process.py passed. ruff was clean.

## GREEN (commit 8980ef04)

**dispatch.py**
- `_SOURCES_LIMIT = 10_000`, a module global read at call time.
- `ExtractListener.extract_completed` takes five optional arguments. A new non-abstract `extract_request_closed(seq)` is added.
- `_Task` holds `outputs`, `sources`, `sources_complete`, `source_seen`, `ownership_id` and `seq`, with the comments the plan specifies.
- `extract(model_file, ownership_id=None, seq=0) -> bool` wraps the old body (now `__queue_task`). It returns True when queued and False for a duplicate. Both a duplicate and an `ExtractDispatchError` call `__notify_request_closed(seq)`, which snapshots the listeners under their lock. The notification is sent after the task-queue mutex is released.
- Per archive, the worker does three steps:
  - `__require_contained(staging)` and `__require_contained(output)`, the first checkpoint.
  - `__snapshot_inputs(task, archive)`.
  - `Extract.extract_archive`.
- `__snapshot_inputs` works as follows:
  - **Candidates.** For a directory task: every file from `os.walk(root, followlinks=False, onerror=...)` plus symlinked directory entries. For a single-file task: the archive alone.
  - **Identity.** Read with `os.lstat`. A regular file gets the four fields. A symlink, special file or failed lstat is listed with its path alone.
  - **De-duplication.** An entry already listed with the same identity is skipped.
  - **Incomplete listing.** A walk error, reaching the limit, or the archive missing from the candidates sets `sources_complete = False`.
  - **Errors.** Everything is wrapped in `try/except Exception`, which logs one WARNING with the exception type name and never fails the extraction. The Codex round 2 HIGH 1 comment is included.
- `__publish_staged_output` and `__move_tree` thread the `outputs` list through. `__record_published(dst, outputs)` runs right after `os.replace` and after `os.rename`. The merge branch records nothing itself.
- `__record_published` walks a real directory without following links, or records the path itself. `__record_published_file` reads `os.lstat` and keeps only `S_ISREG`. An OSError logs one WARNING with the path sanitized and never raises.
- Containment (D-26):
  - `__is_contained(path)` compares `realpath` + `commonpath` against `realpath(out_dir)` on every call and returns False on any error.
  - `__require_contained(path, what)` logs `Refusing extraction: the {what} '{sanitized path}' resolves outside the extraction folder` and raises `ExtractError` naming only `what`.
  - The second checkpoint in `__publish_staged_output` sits after the isdir early return and outside the `except OSError`, so `__warn_unpublished_output` never lists an escaping path.
  - `__discard_staged_output` and `__remove_task_staging` (both the task tree and the staging root) test containment first. On failure they log `Leaving '{sanitized}' in place: it resolves outside the extraction folder` and remove nothing.
  - The T-131-84 accepted-remainder comment is at `__require_contained`.
- Notification: a completed task calls `extract_completed(..., outputs=task.outputs, sources=task.sources, ownership_id=task.ownership_id, seq=task.seq, sources_complete=task.sources_complete)`. A failed task calls `extract_failed` and then `extract_request_closed(task.seq)`.

**extract_process.py**
- `ExtractCompletedResult` gains `outputs`, `sources`, `ownership_id`, `seq` and `sources_complete` (stored as `is True`).
- A new `__closed_result_queue` is passed to the private listener. The listener's `extract_request_closed` puts the number on it.
- The command queue carries `(seq, file, ownership_id)`, and `run_loop` unpacks it into `dispatch.extract(file, ownership_id=..., seq=...)`.
- `pop_closed()` is added, with the comment on why the closure has a queue of its own. The INFO log line is unchanged and has no paths.

**model_pipeline.py** `feed_model_builder`: for each result, when `self._ownership` is not None, it calls `add_extracted(result.name, getattr(outputs), sources=..., record_id=getattr(ownership_id), sources_complete=getattr(...) is True)`. It sums the integer returns and calls `persist_now()` once when the sum is above zero. The plan's comment is included. No record is created here (`ownership_put|.claim(` count is 0).

## Existing assertions adapted

- `test_dispatch.py` line 3: imports `ANY`.
- `test_dispatch.py` lines 152, 256, 338, 405, 470, 541, 672, 687, 699, 735, 868: each `extract_completed.assert_called_once_with(name, is_dir)` / `assert_called_with(name, is_dir)` gained `outputs=ANY, sources=ANY, ownership_id=None, seq=0, sources_complete=ANY`.
- `test_dispatch.py` line 19: `DummyExtractListener.extract_completed` takes the five optional parameters.
- `test_dispatch.py` lines 198 and 853 (see Deviations): side-effect helpers `_completed` and `_on_complete` take `**_kwargs`.
- `test_dispatch_staging.py` `RecordingExtractListener.extract_completed`: takes the five optional parameters.
- `test_extract_process.py` `test_forwards_extract_commands`: the mock dispatch side effect `_extract(file)` takes `ownership_id=None, seq=0`, because `run_loop` now passes them as keywords.

## Not run locally

`test_extract_process.py` hangs on macOS (spawn start method), so **Linux PR CI is its authority**. That covers the two real-process tests and the adapted `test_forwards_extract_commands`. Locally it was only checked for compiling and collecting:
- `python -m py_compile` exited 0.
- `pytest --collect-only` under `timeout 60` reported `10 tests collected`.

The two `TestExtractCompletedResult` tests need no child process, but they live in that module, so they are also verified only by CI here.

## Gate outputs

- Controller suite (plan verify command): `1231 passed, 63 warnings, 123 subtests passed in 64.63s`.
- Full unit and integration suite, with the five macOS exclusions: `2325 passed, 62 skipped, 127 warnings, 312 subtests passed in 82.75s`.
- `-k "request_outcome or companion_volumes"` (staging): `6 passed`. `-k destination_escape`: `5 passed`.
- `-k extracted` (test_prune_ownership.py): `14 passed`. That is 13 new tests plus the pre-existing `test_owned_dir_extracted_marked_complete`. `-k "unowned_source or pending_extraction"`: `6 passed`, including `unowned_source_multipart`.
- `uvx ruff@0.15.22 check src/python/`: `All checks passed!`
- Acceptance greps:
  - `outputs=task.outputs, sources=task.sources, ownership_id=task.ownership_id`: 1
  - `extract_request_closed` in dispatch.py: 4
  - `def pop_closed`: 1
  - `sources_complete=task.sources_complete`: 1
  - `last_command_seq`: 0
  - `__require_contained(`: 5
  - `__is_contained(`: 5
  - `resolves outside the extraction folder`: 2 lines, both through `sanitize_log_value`
  - `self.outputs`: 1
  - `add_extracted(` in model_pipeline.py: 1

## Deviations from Plan

### Auto-fixed Issues

**1. [Rule 3 - Blocking] Two listener side-effect helpers in test_dispatch.py accept the new keywords**
- **Found during:** Task 2
- **Issue:** `test_extract_calls_listeners_in_correct_sequence` (`_completed(name, is_dir)`) and `test_listener_notification_allows_concurrent_add` (`_on_complete(name, is_dir)`) raised `TypeError` in the worker thread once the dispatcher passed keywords. The worker died and the first test spun forever, because the local run has no pytest timeout.
- **Fix:** Both helpers take `**_kwargs`. Their assertions are unchanged.
- **Cost if wrong:** None to production. If CI expects stricter signatures, only these two test helpers change.
- **Files modified:** src/python/tests/unittests/test_controller/test_extract/test_dispatch.py
- **Commit:** 8980ef04

**2. [Rule 2 - Correctness] The feed stage sums only integer returns from add_extracted**
- **Found during:** Task 2
- **Issue:** Pipelines built directly in tests may carry a MagicMock ownership object. Its return value is not an int, and `recorded > 0` would raise.
- **Fix:** `if isinstance(count, int): recorded += count`.
- **Cost if wrong:** None. The real `add_extracted` always returns an int.
- **Files modified:** src/python/controller/model_pipeline.py
- **Commit:** 8980ef04

**3. [Rule 1 - Wording] The ExtractError message of a refused task reads "is not inside the extraction folder"**
- **Found during:** Task 2
- **Issue:** The acceptance rule requires every line containing "resolves outside the extraction folder" to pass a path through `sanitize_log_value`. The exception message carries no path by design.
- **Fix:** The exception message uses different wording. Both log lines keep the exact phrase.
- **Cost if wrong:** Cosmetic only.
- **Commit:** 8980ef04

## Assumption Drift (advisory)

- **Found during:** Task 1
- **Planned:** The two `unowned_source` foreign-file scenarios are guards on the pre-GREEN code.
- **Actual:** They are red there, because they also assert exactly one WARNING naming the foreign file, which needs the result to be forwarded.
- **Why:** The plan's behavior table asks for "one WARNING naming local.rar / a.r00".
- **Cost if wrong:** None. The scenarios are stricter than a guard.

## Known Stubs

None. `ownership_id` is None in real results until plan 131-10 passes it. This is documented in the plan objective and is not a stub in this plan's files.

## Self-Check: PASSED

- FOUND: src/python/controller/extract/dispatch.py, extract_process.py, model_pipeline.py (modified)
- FOUND: commit 3a639af9 (test), commit 8980ef04 (feat), in that order
