---
phase: 131-prune-only-transferred-files
plan: 01
subsystem: controller-persist
tags: [ownership, persist, auto-delete, safety]
requires: []
provides:
  - "ControllerPersist ownership store (ownership_* API, legacy_upgrade flag, caps)"
affects:
  - "131-02 .. 131-07 (TransferOwnership, prune check, extraction outputs)"
tech-stack:
  added: []
  patterns:
    - "Leaf threading.Lock around an OrderedDict; log after release"
    - "One shape validator shared by load (skip) and runtime (raise / refuse)"
key-files:
  created:
    - .planning/phases/131-prune-only-transferred-files/131-01-SUMMARY.md
  modified:
    - src/python/controller/controller_persist.py
    - src/python/tests/unittests/test_controller/test_controller_persist.py
decisions:
  - "ownership_put returns the record-cap eviction name, else the first file-budget eviction name, else None"
  - "A record must carry the absent_since key (None or number) to be valid; unknown extra record keys are tolerated, extra identity keys are not"
  - "ownership_set_absent_since returns False for a non-numeric timestamp instead of raising"
metrics:
  duration: "~15 min"
  completed: 2026-11-29
  tasks: 2
  files: 2
---

# Phase 131 Plan 01: Ownership Store in ControllerPersist Summary

The controller state file now has its own `ownership` section. It stores a validated record for each transfer, holding the identities of its files (size, mtime_ns, ino, dev, run). The store has a record cap, a per-record file cap and a total file budget, and each eviction logs a sanitized WARNING. A `legacy_upgrade` flag is set when an older state file has no ownership section. Nothing outside ControllerPersist reads or writes ownership yet.

## RED (commit 3e7f3252)

Added `TestControllerPersistOwnership` (23 tests) plus `_ident` / `_record` helpers. I ran them before writing the implementation and all 23 failed for the right reasons:
- AttributeError: `ownership_put`, `ownership_roots`, `ownership_mark_complete`, `legacy_upgrade` and the `OWNERSHIP_MAX_*` constants are missing (19 tests)
- KeyError 'ownership' (test_ownership_key_written_when_empty)
- AssertionError "PersistError not raised" (test_ownership_non_dict_raises)
- AssertionError "no logs of level WARNING" (test_ownership_eviction_on_load)
- The error list was non-empty (test_ownership_concurrent_put_and_save)

There were no ImportError, ModuleNotFoundError or collection errors. The 23 tests that already existed still passed.

## GREEN (commit 1bc59e73)

Added to `ControllerPersist`:
- `__KEY_OWNERSHIP = "ownership"`, `OWNERSHIP_MAX_FILES_PER_ROOT = 10_000`, `OWNERSHIP_MAX_TOTAL_FILES = 100_000`
- `ownership` (OrderedDict), `_ownership_lock` (a leaf lock), `_ownership_evictions`, `_ownership_file_count`, `legacy_upgrade`
- Validators: `_valid_ownership_entry`, `_valid_ownership_entries`, `_valid_ownership_record`
- Internals: `_enforce_file_budget(keep_root)` runs under the lock. `_log_ownership_evictions` runs after the lock is released.
- Public methods: `ownership_get`, `ownership_put`, `ownership_mark_complete`, `ownership_add_extracted`, `ownership_set_absent_since`, `ownership_remove`, `ownership_roots`, `ownership_states`, `ownership_id`
- `get_eviction_stats` now also reports `ownership_evictions`, `ownership_root_count` and `ownership_file_count`
- `from_str` sets `legacy_upgrade` when the ownership key is absent. It raises PersistError when ownership is not a dict, skips malformed records, and loads the rest through `ownership_put`, so the caps and their WARNINGs also apply on load.
- `to_str` always writes `ownership`, from a deep-copied snapshot taken under the lock.

The legacy `downloaded` / `imported` / `imported_children` / `absent_since` handling is unchanged. No code path builds an ownership record from those lists.

## REFACTOR

None.

## Gate outputs

- `poetry run pytest tests/unittests/test_controller/test_controller_persist.py -q -p no:cacheprovider`: `46 passed, 3 warnings in 0.23s` (23 before this plan + 23 new)
- Controller suite (with test_extract_process and test_scanner_process left out): `995 passed, 38 warnings, 31 subtests passed in 37.84s`
- `uvx ruff@0.15.22 check src/python/`: `All checks passed!`
- Grep checks: `__KEY_OWNERSHIP = "ownership"` = 1, `def ownership_` = 9, non-comment `legacy_upgrade` = 2

## Deviations from Plan

None - plan executed exactly as written.

Note: `poetry run pytest` resolved to the pipx pytest, so the pytest-timeout options in the config came up as "Unknown config option" warnings. The tests ran and passed anyway. Linux CI is the authority.

## Commits

- 3e7f3252 test(131-01): add failing tests for ownership store
- 1bc59e73 feat(131-01): add ownership store to controller persist

## TDD Gate Compliance

The RED commit `test(131-01)` comes before the GREEN commit `feat(131-01)`. Both gates are present.

## Self-Check: PASSED

- FOUND: src/python/controller/controller_persist.py
- FOUND: src/python/tests/unittests/test_controller/test_controller_persist.py
- FOUND: 3e7f3252, 1bc59e73
