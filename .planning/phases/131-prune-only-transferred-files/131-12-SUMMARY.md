---
phase: 131-prune-only-transferred-files
plan: 12
subsystem: controller/ownership
tags: [prune, ownership, lftp, gap-closure, SA-01, tdd]
gap_closure: true
requires: ["131-09"]
provides:
  - "Empty lftp leftover files count as nothing written in the destination-empty probe (claim, reconcile step 1, startup voiding)"
  - "mark_complete refuses a single-file record while any lftp leftover is next to it or cannot be probed"
  - "reconcile step 1b: voids an incomplete single-file claim whose final file and a leftover are on disk together on two consecutive checks with lftp status and no job (_CAUSE_LEFTOVER)"
affects: ["131-13", "131-16 (SECURITY.md residual wording, NAS walkthrough gate)"]
tech-stack:
  added: []
  patterns: ["shared strike counter for two-check voiding rules", "record's own is_dir flag gates single-file-only allowances"]
key-files:
  created: []
  modified:
    - src/python/controller/transfer_ownership.py
    - src/python/tests/unittests/test_controller/test_transfer_ownership.py
    - src/python/tests/unittests/test_controller/test_prune_ownership.py
    - src/python/tests/unittests/test_controller/test_prune_ownership_gates.py
decisions:
  - "Owner decision 2026-11-30 implemented as reconcile step 1b: a single-file claim whose final name and an lftp leftover are on disk together while lftp has no job for it is voided and never seals"
  - "An empty regular leftover (0-byte temp or status file) counts as nothing written in the claim probe too, so a re-queue after a stop at 0 bytes is a fresh, prunable claim (PRUNE-07)"
metrics:
  duration: "~35 min"
  completed: 2026-11-30
  tasks: 2
  files: 4
---

# Phase 131 Plan 12: Leftover lftp files never let a hand-placed single file be pruned (SA-01) Summary

An empty lftp leftover now counts as nothing written, so the abandoned-claim rule voids the claim. A single-file record is never sealed while a leftover sits next to the final file. A final file and a leftover found together on two consecutive checks with no lftp job void the claim. This closes the verifier's reproduction, where a hand copy was deleted after a stopped transfer.

## RED (commit 8218d000)

Tests added. Every new test name contains `leftover_temp`, except the renamed pinned test.

- **Controller level** (`test_prune_ownership_gates.py`, `TestPruneRequiresOwnership`, 7 tests):
  - empty temp file, then the hand copy after a void
  - empty temp file with the hand copy placed at once
  - partial temp file with a hand copy (voided, one WARNING, a later AUTO queue makes no record)
  - partial temp file with a hand copy kept while a job is listed or lftp status is unavailable
  - PRUNE-07 resume guard
  - PRUNE-07 re-queue after an empty stop
  - stale status file next to a file SeedSyncarr transferred (the accepted cost)
- **Pipeline level** (`test_prune_ownership.py`): `test_abandoned_claim_leftover_temp_empty_voided`, plus the renamed pinned test.
- **Unit level** (`test_transfer_ownership.py`):
  - 4 claim tests: empty leftover is FRESH; partial leftover is UNOWNED; a symlink (dangling or to an empty file), a directory or a FIFO is UNOWNED; empty leftover plus the final name is UNOWNED. The name and kind matrices use subTests.
  - 4 abandoned and startup tests, including the directory size-0 case that stays kept.
  - 9 step 1b tests: voided over 3 names x empty/partial; kept while in flight, with no status, with a failed local scan, on non-consecutive checks, when the leftover is gone at the second check, on a probe error, for a complete record, for a directory record.
  - 4 scanner-backed tests.
  - 4 `mark_complete` tests: refused over 3 names x 2 sizes with INFO then DEBUG on repeat; completes once the leftover is removed; refused on a probe error; directory record unchanged.

Already green before the fix (guards): the in-flight / no-status guard, the PRUNE-07 resume guard, partial kept, directory empty-folder kept, scanner "status says nothing done" kept, scanner partial-with-status kept, and the in-flight / no-status / scan-failed / consecutive / complete / dir cases of step 1b.

RED run: `pytest ... -k leftover_temp -rf` exited 1, with `32 failed, 20 passed, 281 deselected, 11 subtests passed`. The `-k "not leftover_temp"` run on the same files passed: 281 passed.

Pasted "FAILED" lines of the RED run:

```
FAILED test_prune_ownership_gates.py::TestPruneRequiresOwnership::test_leftover_temp_empty_hand_placed_after_void_not_pruned
FAILED test_prune_ownership_gates.py::TestPruneRequiresOwnership::test_leftover_temp_empty_hand_placed_at_once_not_pruned
FAILED test_prune_ownership_gates.py::TestPruneRequiresOwnership::test_leftover_temp_empty_requeued_pruned
FAILED test_prune_ownership_gates.py::TestPruneRequiresOwnership::test_leftover_temp_partial_hand_placed_not_pruned
FAILED test_prune_ownership_gates.py::TestPruneRequiresOwnership::test_leftover_temp_stale_status_beside_transferred_file_not_pruned
FAILED test_prune_ownership.py::TestOwnershipCompletionAndLifecycle::test_abandoned_claim_leftover_temp_empty_voided
SUBFAILED(suffix='.lftp') test_transfer_ownership.py::TestTransferOwnershipClaim::test_claim_leftover_temp_empty_only_fresh
SUBFAILED(suffix='.lftp-pget-status') test_transfer_ownership.py::TestTransferOwnershipClaim::test_claim_leftover_temp_empty_only_fresh
SUBFAILED(suffix='.lftp.lftp-pget-status', kind='dangling'|'to_empty'|'directory'|'fifo') test_transfer_ownership.py::TestTransferOwnershipClaim::test_claim_leftover_temp_not_regular_unowned   (4 lines)
SUBFAILED(suffix='.lftp.lftp-pget-status') test_transfer_ownership.py::TestTransferOwnershipClaim::test_claim_leftover_temp_partial_unowned
FAILED test_transfer_ownership.py::TestTransferOwnershipCompletion::test_mark_complete_leftover_temp_probe_error_refused
SUBFAILED(all 6 suffix x size cases) test_transfer_ownership.py::TestTransferOwnershipCompletion::test_mark_complete_leftover_temp_refused
FAILED test_transfer_ownership.py::TestTransferOwnershipCompletion::test_mark_complete_leftover_temp_removed_completes
FAILED test_transfer_ownership.py::TestTransferOwnershipRetirement::test_reconcile_leftover_temp_beside_final_probe_error_kept
SUBFAILED(all 6 suffix x size cases) test_transfer_ownership.py::TestTransferOwnershipRetirement::test_reconcile_leftover_temp_beside_final_voided
FAILED test_transfer_ownership.py::TestTransferOwnershipRetirement::test_reconcile_leftover_temp_empty_voided
FAILED test_transfer_ownership.py::TestTransferOwnershipRetirement::test_reconcile_leftover_temp_scanner_empty_temp_and_status_voided
FAILED test_transfer_ownership.py::TestTransferOwnershipRetirement::test_reconcile_leftover_temp_scanner_empty_temp_voided
FAILED test_transfer_ownership.py::TestTransferOwnershipRetirement::test_void_at_startup_leftover_temp_empty_only
```

Assertion lines (from `--tb=line`, counted):

- `{'id': ..., 'complete': False, ...} is not None` (3): the controller tests where the claim was not voided after two idle checks
- `True is not false` (12): the hand copy marked complete; `mark_complete` accepted the copy next to a leftover
- `Lists differ: [('aN.mkv', 'leftover lftp file next to the finished file')] != []` (6): step 1b absent
- `Lists differ: [('a.mkv', 'transfer abandoned before writing anything')] != []` (3): empty temp file not voided
- `Lists differ: ['e.mkv'] != []` (1): startup voiding
- `ClaimResult.FRESH != UNOWNED` (2) and `UNOWNED != FRESH` (5): claim probe

Every controller-level failure is an assertion on the record that comes before `delete_local.assert_not_called()`, not a harness error.

## GREEN (commit d4c6e263)

All changes are in `src/python/controller/transfer_ownership.py`:

- **`_file_leftover_paths(path)`**: returns `a.mkv.lftp`, `a.mkv.lftp.lftp-pget-status` and `a.mkv.lftp-pget-status`, in that order.
- **`_is_empty_regular_file(path)`**: true only for a regular file of 0 bytes.
- **`_destination_is_empty`, file root**: the final name must be absent, and every leftover must be absent or an empty regular file. A symlink, a special file, any bytes or any probe error still means not empty.
- **`mark_complete`**: for a single-file record, the leftovers are probed before any identity is captured. If one exists, or the probe raises, the method returns False. The INFO line reads `Transfer of '{}' not verified complete: leftover lftp file '{}' is next to it` and gives no advice. Repeats log at DEBUG through `_log_changed`. `mark_complete` never voids.
- **`reconcile` step 1**: the record is now fetched once, before the precondition. The model precondition accepts `local_size == 0`, but only when the record itself is a single-file record. A directory record on an existing empty folder is kept as before.
- **`reconcile` step 1b and `_CAUSE_LEFTOVER`**: see the next section. The probe goes through `_leftover_beside_final`; a probe error is logged at DEBUG and counts no strike.
- **`void_abandoned_at_startup`**: docstring only.

Nothing changed in `content_reason`, `_scan_disk`, `record_reason` or `retire`.

## The step 1b voiding rule (owner decision, confirmed by the owner 2026-11-30)

- **Rule**: an incomplete single-file claim whose final name and any lftp leftover are on disk together, while lftp has no job for the item, is voided and never seals.
- **Evidence**: on two consecutive checks (the strike counter shared with step 1), lftp status is available, the item is neither listed nor submitted-and-unobserved, the local folder is readable, and a direct disk probe finds both files.
- **Accepted cost**: a stale leftover next to a file SeedSyncarr did transfer also voids that claim. That file is then never pruned and is left for the owner. The WARNING names the leftover and says "left for you to clean up". It does not advise removing it.

## Fate of the pinned test

`test_abandoned_claim_kept_with_lftp_temp_file` was renamed to `test_abandoned_claim_kept_with_partial_lftp_temp_file`. It keeps its 10-byte temp file. The model it cycles is now `a.mkv` DEFAULT with `local_size=10`, which is what the scanner reports, instead of the `_abandoned()` list showing no local copy. A docstring now states that a partial temp file is content, the claim is kept for a resume, and completion is what is blocked. It was not deleted. Its empty-temp sibling is `test_abandoned_claim_leftover_temp_empty_voided`.

## Gate outputs (observed)

- **`-k leftover_temp` probe** (three modules): `33 passed, 281 deselected, 30 subtests passed`; exit 0. That is at least 20 tests, none skipped.
- **`-k "abandoned_claim or owned_pruned or resume or hand_placed or inflight_at_upgrade"`**: `70 passed`; exit 0.
- **Three ownership modules in full**: `314 passed, 122 subtests passed`.
- **Controller and web unit suites** (macOS exclusions `test_extract_process.py` and `test_scanner_process.py`): `1878 passed, 232 subtests passed`; exit 0.
- **`uvx ruff@0.15.22 check .`** (whole tree, from `src/python`): `All checks passed!`
- **Acceptance greps**:
  - `def _file_leftover_paths`: 1
  - `_file_leftover_paths(`: 4
  - `_CAUSE_LEFTOVER`: 3
  - `left for you to clean up`: 1
  - removal-advice grep on the added non-comment lines: 0
  - `git diff --stat HEAD~1` lists only `transfer_ownership.py`

**Scanner-backed cases on macOS:** they ran and passed on macOS with a real `SystemScanner` (no Linux-only skip was needed). They are part of the 33 passed.

## Commits

- `8218d000` test(131-12): leftover lftp temp file must not let a hand-placed single file be pruned
- `d4c6e263` fix(131-12): void single-file claims left with only empty lftp leftovers or with a leftover next to the final file

## Deviations from Plan

None in behaviour. Implementation details within the plan's latitude:

- **Probe placement**: the step 1b disk probe is in a small private helper, `_leftover_beside_final`, instead of inline in `reconcile`. The helper does the same work: it checks the final name, then the leftovers, and treats a probe error as DEBUG with no strike. This is why the 4th `_file_leftover_paths(` call site is that helper.
  - **Cost if wrong:** cosmetic only; the grep count and the behaviour are unchanged.
- **In-flight guard test**: the controller test for "in flight or no status" shows the model as DOWNLOADING while a job is listed. That is what a resume in flight looks like, and it makes the guard pass before the fix, as the plan required. The "no status" part shows DOWNLOADED and asserts only that the record is kept with the same id.
  - **Cost if wrong:** the no-status half does not also assert "incomplete". The unit tests cover that through `mark_complete` refusing the leftover.
- **REQUIREMENTS.md not changed**: PRUNE-02 is already checked. PRUNE-07 stays pending because the Linux CI and NAS walkthrough confirmations below are still open. There are no requirement checkbox changes to commit.
  - **Cost if wrong:** the orchestrator or verifier marks PRUNE-07 once the phase closes.

## Known Stubs

None.

## Threat Flags

None. No new surface: the change reads only files next to the item in the configured downloads folder, and it only removes delete permission.

## Pending

- Real-lftp confirmation in Linux PR CI: `test_command_queue_file` and `test_command_queue_directory` show that a small, unsegmented transfer leaves no temp file and completes.
- The segmented stop/resume check is part of the pre-release NAS walkthrough: the deployed lftp removes the `.lftp.lftp-pget-status` file and renames the temp file inside the job (the tag gate set by plan 131-16).

## Self-Check: PASSED

- FOUND: src/python/controller/transfer_ownership.py
- FOUND: src/python/tests/unittests/test_controller/test_transfer_ownership.py
- FOUND: src/python/tests/unittests/test_controller/test_prune_ownership.py
- FOUND: src/python/tests/unittests/test_controller/test_prune_ownership_gates.py
- FOUND: 8218d000
- FOUND: d4c6e263
