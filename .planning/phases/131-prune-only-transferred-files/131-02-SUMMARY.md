---
phase: 131-prune-only-transferred-files
plan: 02
subsystem: controller-ownership
tags: [ownership, auto-delete, safety, tdd]
requires:
  - "131-01 ControllerPersist ownership store (ownership_* API)"
provides:
  - "TransferOwnership collaborator: claim, rollback, persist_now, completion with identity capture, extraction outputs, retirement, reconcile, startup voiding"
  - "TransferOwnership._identity_matches: the single identity comparison for 131-03"
affects:
  - "131-03 .. 131-07 (prune check, queue path, pipeline wiring, extraction reporting)"
tech-stack:
  added: []
  patterns:
    - "Leaf threading.Lock around small bounded in-memory maps; persist, disk and log calls made with it released"
    - "Per-(item, topic) log dedup: first text at its level, repeats at DEBUG"
key-files:
  created:
    - src/python/controller/transfer_ownership.py
    - src/python/tests/unittests/test_controller/test_transfer_ownership.py
  modified: []
decisions:
  - "The empty-destination probe treats only FileNotFoundError / NotADirectoryError as absent; any other OSError (permission denied, I/O) counts as not empty"
  - "Per-root pending-extraction bound is a module constant _PENDING_EXTRACTION_MAX_PER_ROOT (= OWNERSHIP_MAX_FILES_PER_ROOT) so tests can patch it"
  - "Abandoned-claim voiding in reconcile also requires the downloads folder to exist as a directory, the same guard void_abandoned_at_startup uses"
metrics:
  duration: "~35 min"
  completed: 2026-11-29
  tasks: 2
  files: 2
---

# Phase 131 Plan 02: TransferOwnership Record Lifecycle Summary

`TransferOwnership` now exists as the only code that writes ownership records. A record is created only by a claim on a destination that is empty on disk. Completion captures each file's identity once (size, mtime_ns, inode, device and the run identifier). Extraction outputs are recorded only for the same record generation, and only when every input the extractor reported is an owned, unchanged file. Records are revoked when the local copy is seen gone, voided when the transfer was abandoned before writing anything, and retired after an unbroken run of absence on both sides. The class is not wired into the app yet (plans 131-04 to 131-07 do that), so running behavior is unchanged.

## RED (commit 106b9315)

Five test classes, 86 tests plus subtests: `TestTransferOwnershipClaim` (24), `TestTransferOwnershipCompletion` (8), `TestTransferOwnershipIdentity` (6), `TestTransferOwnershipExtracted` (22), `TestTransferOwnershipRetirement` (26). Every line of the plan's behavior table is covered, and every selector word required by the plan selects at least one test.

Against the skeleton: `126 failed, 3 warnings in 2.06s`. Each failure was `NotImplementedError` (for example `controller/transfer_ownership.py: raise NotImplementedError`). No test passed, and there were no import or collection errors. The 19 stubs each raise `NotImplementedError`.

## GREEN (commit ae4e2f63)

Public surface, matching the interfaces block:
- `class ClaimResult(enum.Enum)`: `FRESH`, `RESUMED`, `UNOWNED`
- `TransferOwnership(context, persist, logger, persist_callback=None)`; sets `self._run_id = uuid.uuid4().hex`; touches no file
- `claim(name: str, is_dir: bool) -> ClaimResult`
- `rollback_claim(name: str) -> bool`
- `pop_fresh_claims() -> Dict[str, float]`
- `persist_now() -> bool`
- `has_record(name) -> bool`, `is_complete(name) -> bool`, `owned_roots() -> Dict[str, bool]`, `record_id(name) -> Optional[str]`
- `mark_complete(name: str, rel_paths: List[str]) -> bool`
- `add_extracted(name, outputs, sources=None, record_id=None, sources_complete=False) -> int`
- `retire(name: str, cause: str) -> bool`
- `reconcile(present, remote_scan_ok, local_scan_ok, local_listing_nonempty, in_flight, now, absence_threshold) -> List[Tuple[str, str]]`
- `void_abandoned_at_startup() -> List[str]`
- Private seams: `_destination_is_empty(name, is_dir)`, `_stat_identity(path)`, `_log_changed(name, topic, text, level="info")`, `_pending_extraction_id(name)`, `_record_extracted(name, record, outputs, sources)`, static `_identity_matches(recorded, actual, current_run)`

In-memory state is guarded by one leaf lock, and each structure has a bound:
- `_fresh_claims`: emptied by every pop.
- `_pending_extractions`: at most 100 roots, a per-root output/source cap, and 20,000 entries in total. Each drop logs a WARNING.
- `_void_strikes`: rebuilt on every reconcile.
- `_absence_run`: intersected with the live record ids on every reconcile.
- `_last_logged`: capped at 1000.

A kept extraction result is removed in a `finally` block only after its application has returned. That way `_pending_extraction_id` still names the record while the outputs are being written.

## REFACTOR

None.

## Gate outputs

- `pytest test_transfer_ownership.py test_controller_persist.py -q`: `132 passed, 3 warnings, 80 subtests passed in 0.39s`
- Selector set 1 (`abandoned_claim or grown_release or unowned_source or pending_extraction or persist_now`): `28 passed, 58 deselected`
- Selector set 2 (`identity_run or fresh_claim_time or failed_scan_interval or unowned_source_multipart or pending_extraction_bounded`): `15 passed, 71 deselected`
- Controller quick suite (excluding test_extract_process and test_scanner_process): `1081 passed, 38 warnings, 111 subtests passed in 38.42s`
- `uvx ruff@0.15.22 check src/python/`: `All checks passed!`
- Grep checks on non-comment lines of transfer_ownership.py: NotImplementedError 0, `_session_ids` 0, `_run_id = uuid.uuid4().hex` 1, legacy list names 0, `rmtree|os.remove|os.unlink` 0, `ownership_put(` 1

## Deviations from Plan

### Auto-fixed Issues

**1. [Rule 2 - Correctness] Empty-destination probe uses a strict lstat instead of os.path.lexists**
- **Found during:** Task 2
- **Issue:** `os.path.lexists` returns False on any OSError, including permission denied. A destination that could not be read would then count as empty, and SeedSyncarr would claim ownership of it (fail open).
- **Fix:** A private `_lexists` helper calls `os.lstat` and treats only FileNotFoundError and NotADirectoryError as absent. Any other error goes to the probe's fail-safe branch (WARNING, "not empty"). Dangling symlinks still count as existing.
- **Cost if wrong:** If a filesystem reports a missing entry with some other errno, a destination that really is empty would be UNOWNED, so it would not be pruned automatically. That is the safe direction.
- **Files modified:** src/python/controller/transfer_ownership.py
- **Commit:** ae4e2f63

**2. [Rule 3 - Blocking] RED gate adjustments to the test file and skeleton**
- **Found during:** Task 1
- **Issue:** The first RED run reported 6 passed. Tests whose only failing calls ran inside `subTest` showed the parent test as PASSED under pytest's subtest reporting. Separately, two `patch("controller.transfer_ownership.os/time...")` targets failed to resolve, because the skeleton did not import `os` or `time`, and the traceback text contained "ImportError".
- **Fix:** Added a top-level baseline assertion to those six tests (`owned_roots() == {}`, or a known-true `_identity_matches`). Flattened the probe-error test so it no longer uses subtests. The skeleton imported `os` and `time` with `noqa: F401`; the implementation removed the noqa.
- **Cost if wrong:** None at runtime. The changes are test-structure only.
- **Files modified:** both files
- **Commit:** 106b9315

**3. [Rule 1 - Bug] The no-writer claim branch lost its log dedup**
- **Found during:** Task 2
- **Issue:** Before logging its WARNING, the no-writer branch cleared the item's `_last_logged` entries, so a repeated claim logged at WARNING again instead of DEBUG.
- **Fix:** `_forget_locked(..., keep_logs=True)` in that branch.
- **Files modified:** src/python/controller/transfer_ownership.py
- **Commit:** ae4e2f63

## Assumption Drift (advisory)

- **Found during:** Task 2, reconcile step 1
- **Planned:** An abandoned claim is voided when lftp reports no job, the item is not submitted-unobserved, the local scan succeeded, there is no local copy in the model, and the destination is empty on disk.
- **Actual:** The same conditions, plus the configured downloads folder must exist as a directory. This is the guard `void_abandoned_at_startup` already uses.
- **Why:** If the share is unmounted, every directory destination looks missing, and so "empty".
- **Cost if wrong:** Nothing is voided while the downloads folder is missing, so an abandoned claim stays until the folder returns. Only the timing changes, and a stale incomplete record is still never marked complete by itself.

## Requirements

PRUNE-01 and PRUNE-02 are not marked complete in REQUIREMENTS.md. This plan delivers the collaborator, but nothing calls it yet. The requirements hold for users only after plans 131-04 to 131-07 wire it in.

## Commits

- 106b9315 test(131-02): add failing tests for transfer ownership lifecycle
- ae4e2f63 feat(131-02): implement transfer ownership lifecycle

## TDD Gate Compliance

The RED commit `test(131-02)` comes before the GREEN commit `feat(131-02)`. Both gates are present.

## Self-Check: PASSED

- FOUND: src/python/controller/transfer_ownership.py
- FOUND: src/python/tests/unittests/test_controller/test_transfer_ownership.py
- FOUND: 106b9315, ae4e2f63
