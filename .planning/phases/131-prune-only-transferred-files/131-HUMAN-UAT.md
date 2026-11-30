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
result: issue — owner ruled FIX NOW (2026-11-29). Blocking gap on success criterion 2 / PRUNE-02.

### 3. Owner routing for review warnings WR-01..03 and set-asides SA-02/SA-03
expected: Owner decides fix-now (gap plan) vs backlog for: WR-01 completion recorded while lftp still writing after a re-queue (release becomes unprunable); WR-02 unexpected extract-worker error leaves a request open and pauses pruning until restart; WR-03 refused auto-extract (409/503) never retried; SA-02 record never completes if Sonarr moves files before fully downloaded; SA-03 claim made while share unmounted. None deletes anything wrongly.
result: issue — owner ruled: fix WR-01, WR-02, WR-03 in the same gap-closure plan as SA-01; accept SA-02 and SA-03 as documented residual risks in SECURITY.md (2026-11-29).

## Summary

total: 3
passed: 0
issues: 2
pending: 1
skipped: 0
blocked: 0

## Gaps

- truth: "A hand-placed single file is never pruned (success criterion 2 / PRUNE-02)"
  status: failed
  severity: blocking
  source: 131-REVIEW.md SA-01, reproduced in 131-VERIFICATION.md
  evidence: "Single-file queue stopped at 0 bytes leaves an empty name.lftp; the claim survives idle cycles; a hand-copied file is marked complete and delete_local is called once after import (0-byte and partial temp both)."
  fix: "An empty leftover lftp temp file counts as nothing written → claim voided."
- truth: "An owned release completes only after lftp has finished writing it"
  status: failed
  severity: minor
  source: 131-REVIEW.md WR-01 (model_pipeline.py:581 before :588)
  fix: "Skip mark_complete while lftp still has the item in progress."
- truth: "An unexpected extract-worker error never leaves pruning paused until restart"
  status: failed
  severity: minor
  source: 131-REVIEW.md WR-02 (extract/dispatch.py:259-292 catches only ExtractError)
  fix: "Close the request as failed on any exception; keep logging."
- truth: "A refused automatic extract (409 busy / 503 full) is retried, not lost"
  status: failed
  severity: minor
  source: 131-REVIEW.md WR-03 (command_processor.py:327-339, auto_queue.py:383-421) — regression introduced in this phase
  fix: "Retry refused auto-extracts on a later cycle."
- truth: "SA-02 (record never completes if Sonarr moves files before fully downloaded) and SA-03 (claim made while share unmounted) are listed as accepted residual risks"
  status: failed
  severity: minor
  source: 131-REVIEW.md SA-02, SA-03 — owner accepted as risks
  fix: "Add both to SECURITY.md 'Residual risks of Post-Import Pruning'."
