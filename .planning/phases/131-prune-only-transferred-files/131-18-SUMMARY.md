---
phase: 131-prune-only-transferred-files
plan: 18
subsystem: controller/ownership
tags: [prune, ownership, lftp, gap-closure, tdd, D-28]
requires: ["131-12", "131-16", "131-17"]
provides:
  - "Reconcile step 1 looks at the disk for a folder record the model shows as size 0 (or no local copy)"
  - "TransferOwnership._probe_folder: bounded, descriptor-relative, no-follow walk with three answers (empty, content, exhausted)"
  - "TransferOwnership._is_leftover_name; _destination_is_empty(exhausted_is_empty=...)"
  - "Module limits _EMPTY_PROBE_MAX_ENTRIES = 1000, _EMPTY_PROBE_MAX_DEPTH = 32"
affects: ["131-19"]
tech-stack:
  added: []
  patterns: ["openat-style walk: os.open(name, O_RDONLY|O_DIRECTORY|O_NOFOLLOW, dir_fd=parent) and os.scandir(fd)", "budget exhaustion read in each caller's safe direction"]
key-files:
  created: []
  modified:
    - src/python/controller/transfer_ownership.py
    - src/python/tests/unittests/test_controller/test_transfer_ownership.py
    - src/python/tests/unittests/test_controller/test_prune_ownership.py
    - src/python/tests/unittests/test_controller/test_prune_ownership_gates.py
decisions:
  - "A folder holding only empty sub-folders (any depth) and empty files under an lftp leftover name holds no bytes; the same rule decides voiding and fresh claims"
  - "When the bounded walk runs out of budget having seen only empty things, voiding reads it as empty and claiming reads it as not empty"
  - "The walk opens every folder relative to its parent descriptor with O_NOFOLLOW; a link swapped in during the walk is a probe error (not empty in both directions)"
requirements: [PRUNE-02, PRUNE-07]
metrics:
  completed: 2026-11-30
  tasks: 3
  files: 4
---

# Phase 131 Plan 18: Void abandoned folder claims whose folder holds no bytes Summary

Hand copies placed in the empty folder left by an abandoned folder transfer are no longer pruned. Reconcile step 1 now checks the disk for folder records the model shows as size 0. A bounded, descriptor-relative, no-follow walk decides whether the folder "holds no bytes". If the walk runs out of budget, it voids the claim but never makes one.

## RED

### Task 1: unit level (`test_transfer_ownership.py`, 27 tests, commit `690cc9c0`)

Command: `poetry run pytest tests/unittests/test_controller/test_transfer_ownership.py -q -p no:cacheprovider -rf -k "empty_folder"`. pytest exited 1, so the wrapped verify exited 0. Pasted summary lines:

```
FAILED tests/unittests/test_controller/test_transfer_ownership.py::TestTransferOwnershipClaim::test_claim_empty_folder_depth_limit
SUBFAILED(leftover='e1.mkv.lftp', where='top') tests/unittests/test_controller/test_transfer_ownership.py::TestTransferOwnershipClaim::test_claim_empty_folder_empty_leftovers_fresh
SUBFAILED(leftover='e1.mkv.lftp', where='sub') tests/unittests/test_controller/test_transfer_ownership.py::TestTransferOwnershipClaim::test_claim_empty_folder_empty_leftovers_fresh
SUBFAILED(leftover='e1.mkv.lftp.lftp-pget-status', where='top') tests/unittests/test_controller/test_transfer_ownership.py::TestTransferOwnershipClaim::test_claim_empty_folder_empty_leftovers_fresh
SUBFAILED(leftover='e1.mkv.lftp.lftp-pget-status', where='sub') tests/unittests/test_controller/test_transfer_ownership.py::TestTransferOwnershipClaim::test_claim_empty_folder_empty_leftovers_fresh
SUBFAILED(leftover='e1.mkv.lftp-pget-status', where='top') tests/unittests/test_controller/test_transfer_ownership.py::TestTransferOwnershipClaim::test_claim_empty_folder_empty_leftovers_fresh
SUBFAILED(leftover='e1.mkv.lftp-pget-status', where='sub') tests/unittests/test_controller/test_transfer_ownership.py::TestTransferOwnershipClaim::test_claim_empty_folder_empty_leftovers_fresh
FAILED tests/unittests/test_controller/test_transfer_ownership.py::TestTransferOwnershipClaim::test_claim_empty_folder_entry_limit
FAILED tests/unittests/test_controller/test_transfer_ownership.py::TestTransferOwnershipClaim::test_claim_empty_folder_probe_error_unowned
FAILED tests/unittests/test_controller/test_transfer_ownership.py::TestTransferOwnershipClaim::test_claim_empty_folder_sub_folders_fresh
FAILED tests/unittests/test_controller/test_transfer_ownership.py::TestTransferOwnershipClaim::test_claim_empty_folder_symlink_swap_unowned
SUBFAILED(case='empty_tree') tests/unittests/test_controller/test_transfer_ownership.py::TestTransferOwnershipRetirement::test_empty_folder_probe_closes_descriptors
FAILED tests/unittests/test_controller/test_transfer_ownership.py::TestTransferOwnershipRetirement::test_reconcile_empty_folder_checks_must_be_consecutive
FAILED tests/unittests/test_controller/test_transfer_ownership.py::TestTransferOwnershipRetirement::test_reconcile_empty_folder_dir_claim_voided
FAILED tests/unittests/test_controller/test_transfer_ownership.py::TestTransferOwnershipRetirement::test_reconcile_empty_folder_model_shows_no_local_copy_voided
SUBFAILED(limit='entries') tests/unittests/test_controller/test_transfer_ownership.py::TestTransferOwnershipRetirement::test_reconcile_empty_folder_over_limits_voided
SUBFAILED(limit='depth') tests/unittests/test_controller/test_transfer_ownership.py::TestTransferOwnershipRetirement::test_reconcile_empty_folder_over_limits_voided
FAILED tests/unittests/test_controller/test_transfer_ownership.py::TestTransferOwnershipRetirement::test_reconcile_empty_folder_sub_folders_and_leftovers_voided
FAILED tests/unittests/test_controller/test_transfer_ownership.py::TestTransferOwnershipRetirement::test_void_at_startup_empty_folder
FAILED tests/unittests/test_controller/test_transfer_ownership.py::TestTransferOwnershipRetirement::test_void_at_startup_empty_folder_over_limit_voided
20 failed, 16 passed, 158 deselected, 3 warnings, 33 subtests passed in 0.62s
```

One assertion line per failing test. Every failure is an `AssertionError`; none is a harness error:

| Test | Assertion |
|------|-----------|
| test_claim_empty_folder_sub_folders_fresh | `AssertionError: <ClaimResult.FRESH: 'fresh'> != <ClaimResult.UNOWNED: 'unowned'>` |
| test_claim_empty_folder_empty_leftovers_fresh (6 subtests) | `AssertionError: <ClaimResult.FRESH: 'fresh'> != <ClaimResult.UNOWNED: 'unowned'>` |
| test_claim_empty_folder_entry_limit (three sub-folders case) | `AssertionError: <ClaimResult.FRESH: 'fresh'> != <ClaimResult.UNOWNED: 'unowned'>` |
| test_claim_empty_folder_depth_limit (Pack/a/b case) | `AssertionError: <ClaimResult.FRESH: 'fresh'> != <ClaimResult.UNOWNED: 'unowned'>` |
| test_claim_empty_folder_probe_error_unowned (WARNING only) | `AssertionError: 1 != 0` |
| test_claim_empty_folder_symlink_swap_unowned (WARNING only) | `AssertionError: 1 != 0` |
| test_empty_folder_probe_closes_descriptors (empty_tree) | `AssertionError: 0 not greater than or equal to 2` |
| test_reconcile_empty_folder_dir_claim_voided | `AssertionError: Lists differ: [('Pack', 'transfer abandoned before writing anything')] != []` |
| test_reconcile_empty_folder_sub_folders_and_leftovers_voided | `AssertionError: Lists differ: [('Pack', 'transfer abandoned before writing anything')] != []` |
| test_reconcile_empty_folder_model_shows_no_local_copy_voided | `AssertionError: Lists differ: [('Pack', 'transfer abandoned before writing anything')] != []` |
| test_reconcile_empty_folder_over_limits_voided (entries / depth) | `AssertionError: Lists differ: [('Wide', ...)] != []` / `[('Deep', ...)] != []` |
| test_reconcile_empty_folder_checks_must_be_consecutive (last step) | `AssertionError: Lists differ: [('Pack', 'transfer abandoned before writing anything')] != []` |
| test_void_at_startup_empty_folder | `AssertionError: Lists differ: ['Empty'] != []` |
| test_void_at_startup_empty_folder_over_limit_voided | `AssertionError: Lists differ: ['Pack'] != []` |

Already green, as the plan expected: all `*_kept` cases (including `test_reconcile_empty_folder_symlink_swap_kept`), `test_reconcile_empty_folder_complete_record_untouched`, and the `*_unowned` cases other than the two WARNING ones (`bytes`, `ordinary_empty_file`, `not_regular`). The other descriptor-test subtests also passed, because the old probe opened no descriptor. `-k "not empty_folder"` on the module gave 158 passed.

### Task 2: pipeline and controller level (`test_prune_ownership_gates.py` 10 tests, `test_prune_ownership.py` 7 tests, commit `c3d70620`)

Command: `poetry run pytest tests/unittests/test_controller/test_prune_ownership_gates.py tests/unittests/test_controller/test_prune_ownership.py -q -p no:cacheprovider -rf -k "empty_folder"`. pytest exited 1. Pasted summary lines:

```
FAILED tests/unittests/test_controller/test_prune_ownership_gates.py::TestPruneOwnershipRealModel::test_empty_folder_1001_siblings_hand_placed_not_pruned
FAILED tests/unittests/test_controller/test_prune_ownership_gates.py::TestPruneOwnershipRealModel::test_empty_folder_depth_33_hand_placed_not_pruned
FAILED tests/unittests/test_controller/test_prune_ownership_gates.py::TestPruneOwnershipRealModel::test_empty_folder_empty_leftovers_hand_placed_not_pruned
FAILED tests/unittests/test_controller/test_prune_ownership_gates.py::TestPruneOwnershipRealModel::test_empty_folder_hand_placed_not_pruned
FAILED tests/unittests/test_controller/test_prune_ownership_gates.py::TestPruneOwnershipRealModel::test_empty_folder_stopped_at_zero_requeued_pruned
FAILED tests/unittests/test_controller/test_prune_ownership_gates.py::TestPruneOwnershipRealModel::test_empty_folder_sub_folders_hand_placed_not_pruned
FAILED tests/unittests/test_controller/test_prune_ownership.py::TestOwnershipStartupVoiding::test_abandoned_claim_empty_folder_voided_at_startup
FAILED tests/unittests/test_controller/test_prune_ownership.py::TestOwnershipCompletionAndLifecycle::test_abandoned_claim_empty_folder_voided
8 failed, 9 passed, 175 deselected, 3 warnings in 0.57s
```

All eight fail on the same assertion: the record is still there when the test expects it gone. The five hand-placed tests fail after the second idle feed, `test_empty_folder_stopped_at_zero_requeued_pruned` fails after its second idle feed, and the two pipeline tests fail after their second cycle or the rebuild. Example line (from `test_empty_folder_hand_placed_not_pruned`):

```
E   AssertionError: {'id': '062983d46fb3484c8230db4638b8e60a', 'claimed_at': 1796063589.950745, 'is_dir': True, 'complete': False, 'files': {}, 'extracted': {}, 'absent_since': None} is not None
```

There were no AttributeError, TypeError, OSError or scanner errors in the tracebacks. Already green: `partial_inside_claim_kept`, `normal_transfer_pruned`, `stopped_resumed_pruned`, `requeued_between_checks_lifecycle_pruned` and the five pipeline `*_kept*` tests. `-k "not empty_folder"` on the two modules gave 175 passed.

## GREEN (commit `4bcaba8a`, only `src/python/controller/transfer_ownership.py`)

- New module limits: `_EMPTY_PROBE_MAX_ENTRIES = 1000` (directory entries read below the release folder) and `_EMPTY_PROBE_MAX_DEPTH = 32` (the release folder is depth 0). New answers: `_PROBE_EMPTY`, `_PROBE_CONTENT`, `_PROBE_EXHAUSTED`.
- `_is_leftover_name(name)` returns True when the name ends in `.lftp` or `.lftp-pget-status` and is longer than that suffix.
- `_probe_folder(path)`:
  - Opens the root, and each sub-folder relative to its parent's descriptor (`dir_fd=`), with `os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW`, and lists through `os.scandir(fd)`.
  - Judges each folder's whole listing before descending, so content in a listing is always seen.
  - Reads the limits at call time.
  - Content returns at once. An entry-budget overflow stops reading. A depth overflow is noted, the over-deep folder is skipped, and the walk continues.
  - Closes every descriptor on every path. On an error path, `_close_after_error` logs a failed close at DEBUG so it cannot hide the original error.
  - Writes one DEBUG line when a limit is hit.
  - Catches no errors itself.
- `_destination_is_empty(name, is_dir, exhausted_is_empty=False)`: the directory branch keeps the root `lstat`, the absent-means-empty rule and the symlink/non-directory-means-content rule, then calls `_probe_folder`. The existing `except (OSError, ValueError)` handler still logs the WARNING and returns False.
- How each caller reads the three answers:

| Caller | empty | content | exhausted |
|--------|-------|---------|-----------|
| `claim` (default keyword) | fresh claim | no claim | no claim |
| `reconcile` step 1 (`exhausted_is_empty=True`) | strike, voided at the second | kept | strike, voided at the second |
| `void_abandoned_at_startup` (`exhausted_is_empty=True`) | voided | kept | voided |

- Reconcile step 1's condition is now `if idle and (local_size is None or local_size == 0):` (a single line). Step 1b, `content_reason`, `_scan_disk`, `record_reason`, `retire`, `mark_complete` and `_leftover_beside_final` are unchanged; the hunks of `git diff -U0` touch only the constants, the helpers, `_destination_is_empty`, the claim comment, step 1 and its comment, and the reconcile and startup docstrings and calls.

### Fate of the pinned test

`test_reconcile_leftover_temp_dir_empty_folder_kept` (plan 131-12) was renamed to `test_reconcile_empty_folder_dir_claim_voided`. It now asserts `[]` on the first call, `[("Pack", CAUSE_ABANDONED)]` on the second, and that the record is gone, where it used to assert the claim was kept for three calls. Its docstring records the owner decision of 2026-11-30. It was not deleted.

### The "holds no bytes" rule as built

- **Counts as nothing:** a missing folder; real sub-folders at any depth that themselves hold nothing; empty regular files whose name is longer than and ends in `.lftp` or `.lftp-pget-status`.
- **Content (claim kept, no fresh claim):** a file with any bytes; an empty regular file under an ordinary name, including names that are exactly `.lftp` or `.lftp-pget-status` (owner ruling: a zero-byte file is still a file and its name does not say who created it); a symbolic link to anything, dangling ones included; a FIFO or other non-regular file; a symlink or non-directory at the root; any probe error, including a link swapped in during the walk.
- **Exhausted (more than 1,000 entries, or a folder deeper than 32 levels, with only empty things seen):** voiding treats it as empty and gives up the claim, which only removes delete permission. Claiming treats it as not empty and makes no fresh claim. Content seen before the budget ran out wins in both directions.

### Lifecycle test: record id at the second queue

The record id changed. The second queue in `test_empty_folder_requeued_between_checks_lifecycle_pruned` makes a FRESH claim over the folder of empty sub-folders, so R is a new id. This was observed with a one-off run after the fix: `first 9308742915854c88a544c40b8e114417 requeued 9aaa956292364e7fb08496beb6698f9f changed True`. R then held through all six steps. The record stayed incomplete after step 5 and was complete after step 6; no extra feed was needed. No "abandoned" INFO line for Pack was logged after the second queue.

### Where the skip line is logged

`_skip_line("Pack", "no SeedSyncarr ownership record")` is logged at the Timer fire (`_fire("Pack")`), the same place as the single-file tests, and the hand-placed tests assert it there.

## Mutation checks (after the fix commit, each on a clean tree)

**Check 1.** Reverted reconcile step 1's condition to the parent form, `if idle and (local_size is None or (local_size == 0 and not record["is_dir"])):`, then ran `-k "test_empty_folder_hand_placed_not_pruned"`. Result: **failed as expected**, on the record assertion:

```
E   AssertionError: {'id': 'a14a928325a147d0b3549ec30b11366a', 'claimed_at': 1796063872.616425, 'is_dir': True, 'complete': False, 'files': {}, 'extracted': {}, 'absent_since': None} is not None
FAILED tests/unittests/test_controller/test_prune_ownership_gates.py::TestPruneOwnershipRealModel::test_empty_folder_hand_placed_not_pruned
1 failed, 59 deselected, 3 warnings in 0.13s
```

Restored with `git checkout -- src/python/controller/transfer_ownership.py`. `git status --porcelain src/python` then printed nothing.

**Check 2.** Removed `os.O_NOFOLLOW` from the descent open only (`sub_fd = os.open(sub_name, os.O_RDONLY | os.O_DIRECTORY, dir_fd=fd)`), then ran `-k "symlink_swap"`. Result: **both tests failed as expected**:

```
E           AssertionError: <ClaimResult.UNOWNED: 'unowned'> != <ClaimResult.FRESH: 'fresh'>
E               AssertionError: Lists differ: [] != [('Pack', 'transfer abandoned before writing anything')]
FAILED tests/unittests/test_controller/test_transfer_ownership.py::TestTransferOwnershipClaim::test_claim_empty_folder_symlink_swap_unowned
FAILED tests/unittests/test_controller/test_transfer_ownership.py::TestTransferOwnershipRetirement::test_reconcile_empty_folder_symlink_swap_kept
2 failed, 183 deselected, 3 warnings in 0.16s
```

Restored with `git checkout -- src/python/controller/transfer_ownership.py`. `git status --porcelain src/python` then printed nothing. `git log --oneline -1` still showed `4bcaba8a fix(131-18): void abandoned folder claims whose folder holds no bytes`. Neither mutation was committed.

## Gate outputs (observed)

- Three ownership modules, `-k "empty_folder"`: `44 passed, 333 deselected, 3 warnings, 42 subtests passed`, none skipped.
- Three ownership modules, `-k "leftover_temp or abandoned_claim or owned_pruned or resume or hand_placed or inflight_at_upgrade or real_model_builder"`: `112 passed, 265 deselected, 34 subtests passed`.
- `-k "test_claim_probe_error_unowned or test_claim_fresh_dir_empty or test_claim_fresh_dir_missing"`: `3 passed`.
- Three ownership modules, full: `377 passed, 164 subtests passed`.
- Controller and web unit suites, with the macOS exclusions from the plan's `<verify>`: `1980 passed, 71 warnings, 274 subtests passed in 77.29s`.
- `uvx ruff@0.15.22 check .` (whole tree from `src/python`): `All checks passed!`.
- Grep counts:
  - `def _probe_folder(`: 1
  - `def _is_leftover_name(`: 1
  - `_EMPTY_PROBE_MAX_ENTRIES`: 2
  - `_EMPTY_PROBE_MAX_DEPTH`: 2
  - Old step 1 condition: 0
  - New step 1 condition: 1
  - `O_NOFOLLOW`: 2
  - `dir_fd=`: 1
  - `exhausted_is_empty=True`: 3
- `git show --stat --format= HEAD` for the fix lists only `src/python/controller/transfer_ownership.py`.

## Commits

- `690cc9c0` test(131-18): unit cases for abandoned folder claims on folders that hold no bytes
- `c3d70620` test(131-18): an abandoned folder claim on a folder that holds no bytes must not let hand-placed files be pruned
- `4bcaba8a` fix(131-18): void abandoned folder claims whose folder holds no bytes

## Deviations from Plan

### Auto-fixed Issues

**1. [Rule 3 - Blocking] Worktree base corrected before starting**
- **Found during:** startup branch check
- **Issue:** the worktree HEAD was at `f94fc0a8` (main), not the required base `adcbd568`
- **Fix:** `git reset --hard adcbd568` as the spawn instructions prescribe, before any work
- **Cost if wrong:** none; the tree was clean and the plan's files exist only at the required base
- **Commit:** none

**2. [Rule 3 - Blocking] The descent open spells out its flags instead of using a shared variable**
- **Found during:** Task 3 acceptance greps
- **Issue:** a single shared `flags` variable gave an `O_NOFOLLOW` count of 1, and mutation check 2 must remove the flag from the descent open only
- **Fix:** each `os.open` call writes `os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW` inline; behavior is unchanged
- **Cost if wrong:** none; the code is identical apart from spelling
- **Commit:** `4bcaba8a`

Otherwise the plan was executed as written.

## Known Stubs

None.

## Accepted cost (safe direction, nothing deleted)

A stopped folder transfer whose real content lies behind more than 1,000 empty entries, or deeper than 32 levels of empty folders, loses its claim. Its resume then has no record and is not pruned (T-131-133). A release whose seedbox copy holds only empty folders loses its claim after the transfer and is not pruned (T-131-126).

## Pending or open

- **Pending (Linux PR CI):** `tests/integration/test_controller/test_controller.py::TestController::test_command_queue_directory` must still pass, showing that a real lftp folder transfer still reaches a complete record. It cannot run on macOS.
- **Pending (NAS check, gates the 1.8.2 tag, ROADMAP Phase 134 criterion 5):** what real lftp leaves on disk when a folder transfer is stopped before the first byte. No test covers this.
- **Open:** completion still records whatever files in a claimed folder carry the release's file names, so a kept claim can still be completed over a file added by hand. This is open (not accepted) and is carried by the staging-based ownership phase that blocks the 1.8.2 tag (owner decision D-30). This plan narrows the case to claims on folders that hold content; it does not close it.

## Self-Check: PASSED

- FOUND: src/python/controller/transfer_ownership.py (`_probe_folder`, `_is_leftover_name`)
- FOUND: commits 690cc9c0, c3d70620, 4bcaba8a in `git log`
- FOUND: .planning/phases/131-prune-only-transferred-files/131-18-SUMMARY.md
