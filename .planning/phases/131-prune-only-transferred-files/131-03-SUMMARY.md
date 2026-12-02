---
phase: 131-prune-only-transferred-files
plan: 03
subsystem: controller-ownership
tags: [ownership, auto-delete, safety, tdd, logging]
requires:
  - "131-02 TransferOwnership lifecycle (_identity_matches, _stat_identity, _log_changed, _pending_extraction_id, _record_extracted)"
provides:
  - "TransferOwnership.record_reason / content_reason / log_skip / _scan_disk"
  - "Module reason constants and TRANSIENT_REASONS for plan 131-07"
affects:
  - "131-07 (wires content_reason and log_skip into Controller.__execute_auto_delete and the webhook schedule loop)"
  - "131-10 (extraction request stays open until add_extracted has stored or kept the result)"
tech-stack:
  added: []
  patterns:
    - "Read-only on-disk ownership scan: os.walk(followlinks=False), node-limited, identities through _stat_identity"
    - "Fail-closed decision function: whole body under try/except, unexpected error -> retriable REASON_UNREADABLE"
key-files:
  created: []
  modified:
    - src/python/controller/transfer_ownership.py
    - src/python/tests/unittests/test_controller/test_transfer_ownership.py
decisions:
  - "_scan_disk uses the strict _lexists helper from 131-02 (only ENOENT/ENOTDIR counts as missing) instead of os.path.lexists; a permission error becomes 'unreadable', not 'missing'"
  - "The node limit is checked before every stat call, not only after each directory, so one huge directory cannot be fully stat'ed before the limit applies"
  - "_record_extracted stores only reported outputs found on disk with the reported size, mtime_ns and inode; a reported output that is gone is left out"
metrics:
  duration: "~25 min"
  completed: 2026-11-29
  tasks: 2
  files: 2
---

# Phase 131 Plan 03: Prune Eligibility and Skip Log Summary

`TransferOwnership.content_reason` now decides whether an item can be pruned. It walks the local copy on disk and answers "eligible" (None) only when every file found there is one SeedSyncarr transferred or extracted and is still the same file. One untransferred file blocks the whole item, and so does one replaced file, including NAS/OS metadata such as `.DS_Store`, `@eaDir/...` or `Thumbs.db`. The reason names the blocking file. `log_skip` logs each skip at INFO once per item and reason, logs repeats at DEBUG, and logs at INFO again when the reason changes. Nothing calls these yet; plan 131-07 wires them into the delete path, so running behavior is unchanged.

## RED (commit 448ac07a)

Two new classes on the existing base class:
- `TestTransferOwnershipEligibility` (40 tests): every line of the plan's eligibility table, the D-21 fail-closed cases, the five D-23 device/restart tests, the extraction-recording cases and the three completion_race tests (a deterministic two-thread interleaving using `threading.Event`, with no sleeps).
- `TestTransferOwnershipSkipLog` (8 tests): first INFO with exact text, DEBUG on repeat, INFO on change, per-item, cleared by retire and by a FRESH claim, CR/LF sanitized, and eviction from the bounded map after 1001 roots.

Against the skeleton: `48 failed, 86 deselected, 3 warnings in 1.10s`. The output contained `NotImplementedError` 129 times. There were no import or collection errors and no new test passed. The extraction tests that expect 0 for a foreign file failed by assertion, because 131-02's helper still recorded them. The 131-02 classes: `86 passed, 48 deselected, 3 warnings, 80 subtests passed`.

Selector coverage (`--collect-only -k`): extra_file 4, late_disk_file 1, metadata 1, identity_mismatch 3, extracted 27, legacy_upgrade 1, skip_log_dedup 8, identity_fail_closed 4, identity_device_policy 5, unowned_source 8, completion_race 3.

## GREEN (commit ab7cc5d0)

Reason constants, final text:
- `REASON_NO_RECORD = "no SeedSyncarr ownership record"`
- `REASON_INCOMPLETE = "transfer not verified complete"`
- `REASON_LOCAL_MISSING = "local copy not found on disk"`
- `REASON_UNREADABLE = "local folder could not be read"`
- `REASON_TOO_MANY = "too many files to verify ownership"`
- `REASON_REPLACED = "local copy is no longer the transferred item"`
- `REASON_UNOWNED_PREFIX = "unowned content in the folder: "`
- `REASON_CHANGED_PREFIX = "content changed since transfer: "`
- `TRANSIENT_REASONS = frozenset({REASON_INCOMPLETE, REASON_UNREADABLE})`

Methods:
- `record_reason(name)` reads only the persist store; there is no disk access.
- `_scan_disk(name, is_dir)` returns ("ok" | "missing" | "unreadable" | "too_many" | "replaced", entries). Directory roots are walked with `os.walk(followlinks=False, onerror=...)`. Symlinked directories are recorded as None entries, and symlinks and special files get None from `_stat_identity`. Any walk error makes the result "unreadable". A symlinked or non-directory root, or a file root that is not a regular file, makes it "replaced". `_AUTO_DELETE_BFS_NODE_LIMIT` is read at call time.
- `content_reason(name)`:
  1. Reads the kept extraction entry before the record.
  2. Returns no record / incomplete / kept-outputs-for-this-record (REASON_INCOMPLETE) first.
  3. Maps scan statuses to reasons; an unknown status becomes REASON_UNREADABLE.
  4. Reports unowned paths before changed paths, sorted, sanitized and capped at five with "(+N more)".
  5. Uses the shared `_identity_matches` with `self._run_id`.
  6. Returns REASON_UNREADABLE on any exception, after one WARNING with the type name only.
- `log_skip(name, reason)` goes through `_log_changed` topic "skip" with the text "Auto-delete skipped for '{name}': {reason}; local copy left in place".
- `_record_extracted` has one new condition, after the reported-source check: a folder scan must show that every file on disk is a recorded, unchanged file or one of the reported outputs with the reported identity. Otherwise nothing is recorded, and a WARNING names the blocking file.
- The `_identity_matches` docstring now states the D-23 policy and its residual risk.
- `retire` and a FRESH `claim` already dropped every `_last_logged` topic for the name, "skip" included. No change was needed; the tests confirm it.

## REFACTOR

None.

## Gate outputs

- `pytest test_transfer_ownership.py -q`: `134 passed, 3 warnings, 90 subtests passed in 0.98s`
- `-k "metadata or identity_mismatch or skip_log_dedup or extra_file or late_disk_file"`: `17 passed, 117 deselected`
- `-k "identity_fail_closed or identity_device_policy or unowned_source"`: `17 passed, 117 deselected` (at least 11 were required)
- `-k completion_race`: `3 passed, 131 deselected`
- Controller quick suite (excluding test_extract_process and test_scanner_process): `1129 passed, 38 warnings, 121 subtests passed in 39.99s`
- `uvx ruff@0.15.22 check src/python/` (whole tree): `All checks passed!`
- Greps on transfer_ownership.py: `raise NotImplementedError` 0, `followlinks=False` 1, `rmtree|os.remove|os.unlink|os.rmdir` on non-comment lines 0, `DS_Store|eaDir|Thumbs` on non-comment lines 0, `_session_ids` 0, `def _identity_matches` 1, the REASON_NO_RECORD line 1

**New-inode test:** it ran and passed on this machine (macOS APFS temp dir); it was not skipped. The filesystem gave the replacement file a new inode number.

## Deviations from Plan

### Auto-fixed Issues

**1. [Rule 2 - Correctness] Strict existence probe in `_scan_disk`**
- **Found during:** Task 2
- **Issue:** The plan says to detect a missing root with `os.path.lexists`. That function returns False on any OSError, so a permission error would read as "local copy not found on disk", which is a final reason, instead of the retriable "local folder could not be read".
- **Fix:** Used the `_lexists` helper from plan 131-02, which treats only FileNotFoundError and NotADirectoryError as absent. Any other OSError is caught and reported as "unreadable".
- **Cost if wrong:** If a filesystem reports a missing entry with some other errno, the item is retried as unreadable instead of being reported missing. It is still never pruned.
- **Files modified:** src/python/controller/transfer_ownership.py
- **Commit:** ab7cc5d0

**2. [Rule 2 - Correctness] Node limit checked per entry**
- **Found during:** Task 2
- **Issue:** Checking the count only after each directory would stat every file in one very large directory before the limit applied (T-131-20).
- **Fix:** The count is checked before each stat call.
- **Cost if wrong:** None. The limit and the reason are the same; it only applies sooner.
- **Commit:** ab7cc5d0

**3. [Test strength] Skip-log clearing tests use the same reason after the clearing**
- **Found during:** Task 1
- **Issue:** The table says "retire or a FRESH claim, then log_skip(R2) -> INFO again". R2 after R1 logs INFO even without any clearing, so that alone proves nothing.
- **Fix:** Both tests log R1, clear, then log R1 again and expect a second INFO. The retire test also logs R2 afterwards, as the table says.
- **Cost if wrong:** None. The tests are stricter than the table line.

## Threat Flags

None. No new endpoint, auth path or schema change. The added file access is a read-only walk under the configured downloads folder, as T-131-15..22 in the plan describe.

## Requirements

PRUNE-02 and PRUNE-06 are not marked complete in REQUIREMENTS.md. The check and the skip log exist, but nothing calls them until plan 131-07 wires them into the delete path. Users only see the behavior after that.

## Commits

- 448ac07a test(131-03): add failing tests for prune eligibility and skip log
- ab7cc5d0 feat(131-03): implement prune eligibility check and skip log

## TDD Gate Compliance

The RED commit `test(131-03)` comes before the GREEN commit `feat(131-03)`. Both gates are present.

## Self-Check: PASSED

- FOUND: src/python/controller/transfer_ownership.py
- FOUND: src/python/tests/unittests/test_controller/test_transfer_ownership.py
- FOUND: 448ac07a, ab7cc5d0
