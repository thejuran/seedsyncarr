---
status: partial
phase: 131-prune-only-transferred-files
source: [131-VERIFICATION.md, 131-REVIEW.md]
started: 2026-11-30T03:51:35Z
updated: 2026-11-30T03:51:35Z
---

## Current Test

[awaiting human testing]

## Tests

### 1. Linux PR CI green for the phase branch
expected: PR CI passes on gsd/phase-131-prune-only-transferred-files, and its log shows `test_command_queue_file` and `test_command_queue_directory` (tests/integration/test_controller/test_controller.py) PASSED, not skipped, plus all 10 tests in tests/unittests/test_controller/test_extract/test_extract_process.py and the other macOS-excluded modules passing. On green, tick PRUNE-01 and PRUNE-07 in REQUIREMENTS.md and the integration row in 131-VALIDATION.md.
result: [pending]

### 2. Owner ruling on code-review SA-01 (empty lftp temp file keeps a single-file claim)
expected: Owner decides either (a) fix: an empty leftover `.lftp` temp file counts as "nothing written", so the claim is voided and a hand-placed copy is never pruned (blocking gap on success criterion 2 / PRUNE-02 → `/bm:plan-phase 131 --gaps`), or (b) accept and list it as a residual risk in SECURITY.md. Reproduced by the verifier: single-file queue → stop → hand copy → import → delete_local called once (0-byte and partial temp both). Directory releases unaffected.
result: [pending]

### 3. Owner routing for review warnings WR-01..03 and set-asides SA-02/SA-03
expected: Owner decides fix-now (gap plan) vs backlog for: WR-01 completion recorded while lftp still writing after a re-queue (release becomes unprunable); WR-02 unexpected extract-worker error leaves a request open and pauses pruning until restart; WR-03 refused auto-extract (409/503) never retried; SA-02 record never completes if Sonarr moves files before fully downloaded; SA-03 claim made while share unmounted. None deletes anything wrongly.
result: [pending]

## Summary

total: 3
passed: 0
issues: 0
pending: 3
skipped: 0
blocked: 0

## Gaps
