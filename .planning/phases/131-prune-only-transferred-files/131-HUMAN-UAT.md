---
status: complete
phase: 131-prune-only-transferred-files
source: [131-VERIFICATION.md, 131-REVIEW.md, 131-18-REVIEW.md]
started: 2026-11-30T03:51:35Z
updated: 2026-12-06T22:12:50Z
---

## Current Test

[testing complete]

## Tests

### 1. Linux PR CI green for the phase branch (re-run needed at current HEAD)
expected: Push the branch so draft PR #159 runs at the current HEAD (its head is still 57dcbf75, behind plans 131-13, 131-17 and 131-18; the new folder walk has only run on macOS). PR CI passes on gsd/phase-131-prune-only-transferred-files, and its log shows `test_command_queue_file` and `test_command_queue_directory` (tests/integration/test_controller/test_controller.py) PASSED, not skipped, plus all 10 tests in tests/unittests/test_controller/test_extract/test_extract_process.py and the other macOS-excluded modules passing. On green, tick PRUNE-01 and PRUNE-07 in REQUIREMENTS.md and the integration row in 131-VALIDATION.md.
result: pass
evidence: "Branch pushed 2026-12-02 (57dcbf75 → 15bda916, 90 commits). PR #159 CI run 46803611309 green on all jobs incl. e2e amd64; Python suite 2720 passed, 2 skipped; test_command_queue_file and test_command_queue_directory PASSED; 10/10 test_extract_process.py PASSED. PRUNE-01, PRUNE-07 and the VALIDATION integration row ticked. Note: test_command_redownload_after_deleting_extracted_file PASSED here but times out on PR #160 (Phase 131.1) in two consecutive runs (46802217214, 46802243432) — a Phase 131.1 regression, not a Phase 131 gap."

### 2. Owner ruling on code-review SA-01 (empty lftp temp file keeps a single-file claim)
expected: Owner decides either (a) fix: an empty leftover `.lftp` temp file counts as "nothing written", so the claim is voided and a hand-placed copy is never pruned (blocking gap on success criterion 2 / PRUNE-02 → `/bm:plan-phase 131 --gaps`), or (b) accept and list it as a residual risk in SECURITY.md. Reproduced by the verifier: single-file queue → stop → hand copy → import → delete_local called once (0-byte and partial temp both). Directory releases unaffected.
result: issue — owner ruled FIX NOW (2026-11-29). Blocking gap on success criterion 2 / PRUNE-02.

### 3. Owner routing for review warnings WR-01..03 and set-asides SA-02/SA-03
expected: Owner decides fix-now (gap plan) vs backlog for: WR-01 completion recorded while lftp still writing after a re-queue (release becomes unprunable); WR-02 unexpected extract-worker error leaves a request open and pauses pruning until restart; WR-03 refused auto-extract (409/503) never retried; SA-02 record never completes if Sonarr moves files before fully downloaded; SA-03 claim made while share unmounted. None deletes anything wrongly.
result: issue — owner ruled: fix WR-01, WR-02, WR-03 in the same gap-closure plan as SA-01; accept SA-02 and SA-03 as documented residual risks in SECURITY.md (2026-11-29).

### 4. Owner routing for review warning WR-01 (scan interval vs prune delay), carried from re-verification
expected: Owner decides fix now, document, or backlog. With default settings nothing changes; a long seedbox scan interval together with a short pruning delay makes pruning give up on most releases, with only a per-release log warning. Nothing is deleted wrongly. Recommended minimum before the tag: one sentence in docs/CONFIGURATION.md under delay_seconds and interval_ms_remote_scan.
result: pass
resolution: "Owner ruled (a) document, 2026-12-02. docs/CONFIGURATION.md rows for interval_ms_remote_scan and delay_seconds now state the coupling: keep 24 × delay_seconds well above the seedbox scan interval; otherwise most deletes are abandoned, nothing deleted wrongly. No code change."

### 5. Owner ruling on the wall-clock scan-stamp set-aside, carried from re-verification
expected: Owner keeps wall-clock scan stamps (daylight-saving delay already listed in SECURITY.md residual 6) or asks for a monotonic clock. "Keep as accepted" needs no work.
result: pass
resolution: "Owner ruled (a) keep wall-clock scan stamps as accepted, 2026-12-02. Daylight-saving delay stays SECURITY.md residual 6. No work."

## Summary

total: 5
passed: 3
issues: 2
pending: 0
skipped: 0
blocked: 0

## Gaps

- truth: "A hand-placed single file is never pruned (success criterion 2 / PRUNE-02)"
  status: resolved
  severity: blocking
  source: 131-REVIEW.md SA-01, reproduced in 131-VERIFICATION.md
  evidence: "Single-file queue stopped at 0 bytes leaves an empty name.lftp; the claim survives idle cycles; a hand-copied file is marked complete and delete_local is called once after import (0-byte and partial temp both)."
  fix: "An empty leftover lftp temp file counts as nothing written → claim voided."
- truth: "An owned release completes only after lftp has finished writing it"
  status: resolved
  severity: minor
  source: 131-REVIEW.md WR-01 (model_pipeline.py:581 before :588)
  fix: "Skip mark_complete while lftp still has the item in progress."
- truth: "An unexpected extract-worker error never leaves pruning paused until restart"
  status: resolved
  severity: minor
  source: 131-REVIEW.md WR-02 (extract/dispatch.py:259-292 catches only ExtractError)
  fix: "Close the request as failed on any exception; keep logging."
- truth: "A refused automatic extract (409 busy / 503 full) is retried, not lost"
  status: resolved
  severity: minor
  source: 131-REVIEW.md WR-03 (command_processor.py:327-339, auto_queue.py:383-421) — regression introduced in this phase
  fix: "Retry refused auto-extracts on a later cycle."
- truth: "SA-02 (record never completes if Sonarr moves files before fully downloaded) and SA-03 (claim made while share unmounted) are listed as accepted residual risks"
  status: resolved
  severity: minor
  source: 131-REVIEW.md SA-02, SA-03 — owner accepted as risks
  fix: "Add both to SECURITY.md 'Residual risks of Post-Import Pruning'."

## Resolution notes (2026-11-30)

- SA-01 single-file form: closed by plan 131-12. Folder form (re-verification): closed by plan 131-18 (owner decision D-28), re-verified 2026-11-30.
- WR-01..03 (first review): addressed by plans 131-13, 131-17, 131-14, 131-15; SA-02/SA-03 documented by plan 131-16.
- Completion-authority gap (owner decision D-29): open by owner decision D-30, carried by Phase 131.1 (blocks the 1.8.2 tag). Not a Phase 131 gap.
