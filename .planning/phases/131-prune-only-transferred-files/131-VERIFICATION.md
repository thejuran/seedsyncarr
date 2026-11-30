---
phase: 131-prune-only-transferred-files
verified: 2026-11-30T16:54:32Z
status: gaps_found
score: 12/14 must-haves verified (1 failed, 1 uncertain)
has_blocking_gaps: true
overrides_applied: 0
re_verification:
  previous_status: human_needed
  previous_score: 14/18 (4 uncertain, 0 failed)
  gaps_closed:
    - "SA-01: a hand-placed single file is never pruned when a stopped single-file transfer left an lftp temp or status file (empty or partial)"
    - "WR-01 (prior review): an owned release completes only after lftp has let go of it, and only from scans that started after that"
    - "WR-02: an unexpected extract-worker error closes the request as failed, so pruning is not paused until restart"
    - "WR-03: a refused automatic extract (409/503) is retried with growing spacing and quiet repeats"
    - "SA-02 and SA-03 are listed as accepted residual risks in SECURITY.md"
  gaps_remaining:
    - "Linux PR CI has not run on the gap-closure code (PR #159 head is 57dcbf75, 42 commits behind local HEAD 9417209e)"
  regressions: []
gaps:
  - truth: "SC2 / PRUNE-02: a file placed in the downloads folder by hand or by another tool, whose name and size match a seedbox item, is never pruned"
    status: failed
    severity: blocking
    reason: "Directory form of SA-01, found in this re-verification. A claim on a directory release whose transfer was abandoned and left an EMPTY FOLDER on disk is never voided while the app keeps running (only at restart). Files copied into that folder by hand are then recorded as transferred and deleted after import. Reproduced with the real Controller, real ModelBuilder and real TransferOwnership (lftp mocked): claim kept after 5 idle cycles, record sealed on the hand-placed file, delete_local called once. Not introduced by the gap closure: plan 131-12 deliberately left directory claims 'exactly as before'. The owner ruled the single-file form of this a blocking gap; no owner ruling covers the folder form."
    artifacts:
      - path: "src/python/controller/transfer_ownership.py"
        issue: "reconcile step 1 (line 1045) only examines a claim when the model shows no local copy, or a 0-byte local copy for a single-file record. The scanner reports an empty folder as a local copy of size 0 (system/scanner.py:118), so a directory claim on an empty folder never reaches the disk probe `_destination_is_empty`, which would have returned True."
      - path: "SECURITY.md"
        issue: "Residual 1, third case, says the claim is dropped 'after two checks that find nothing being transferred and nothing on disk other than an empty temporary file'. For an empty leftover folder that is not what the code does: the claim is kept until restart, so the exposure is not limited to two checks."
    missing:
      - "Void an incomplete directory claim whose folder is provably empty on disk (the existing `_destination_is_empty` probe) on two consecutive idle checks with lftp status available, the same evidence the single-file rule uses. Product question for the owner inside this fix: should a folder that holds only empty sub-folders or only empty temp files count as empty too."
      - "Regression test: queue a directory release, leave an empty folder, idle cycles, hand-place the files, import, Timer fire: delete_local not called (red before the fix)."
      - "Bring SECURITY.md residual 1 in line with whatever rule is chosen."
      - "Not checked locally (no lftp on this Mac): that real lftp leaves an empty folder when a directory transfer is stopped or fails before the first byte. lftp's mirror creates the target folder before it lists or transfers anything, so this is expected; confirm on the NAS walkthrough or in a Linux integration test."
human_verification:
  - test: "Push the branch and let Linux PR CI run on PR #159 at the gap-closure HEAD. Confirm these pass, not skip: tests/integration/test_controller/test_controller.py::TestController::test_command_queue_file and ::test_command_queue_directory, all tests in tests/unittests/test_controller/test_extract/test_extract_process.py, tests/integration/test_lftp, the full Python suite and the ruff gate."
    expected: "All green. On green, tick PRUNE-01 and PRUNE-07 in REQUIREMENTS.md and the integration row in 131-VALIDATION.md."
    why_human: "These tests cannot run on macOS. PR CI was green at 57dcbf75 (both real-transfer tests and the extract-process tests PASSED there), but that commit is before the gap closure. Plans 131-13 and 131-17 changed when a transfer is recorded complete (it now waits for a seedbox scan that started after lftp finished), which is exactly what the two real-transfer tests wait on, so the earlier green run does not carry over."
  - test: "Owner routing for the new code-review warning WR-01 (131-REVIEW.md): fix now, document, or backlog."
    expected: "A decision. Recommended minimum before the tag: one sentence in docs/CONFIGURATION.md under delay_seconds and interval_ms_remote_scan."
    why_human: "Priority call. With default settings nothing changes. If someone sets a long seedbox scan interval (for example 5 minutes) together with a short pruning delay (for example 10 seconds), pruning gives up on most releases after about 4 minutes of waiting and local copies pile up, with only a per-release warning in the log. Nothing is deleted wrongly. docs/CONFIGURATION.md does not mention the coupling."
  - test: "Owner ruling on review set-aside SA-01 (new numbering in 131-REVIEW.md): keep wall-clock scan stamps (accepted daylight-saving residual, already in SECURITY.md residual 6) or switch to a monotonic clock."
    expected: "A ruling; 'keep as accepted' needs no work."
    why_human: "Accepted-risk decision already half made in D-27 and SECURITY.md; the reviewer asks for explicit confirmation."
---

# Phase 131: Prune Only Transferred Files Verification Report

**Phase Goal:** A local item is pruned only when SeedSyncarr holds its own durable record of having transferred it; an import webhook, the legacy downloaded list or a name/size match never authorizes deletion on its own.
**Verified:** 2026-11-30T16:54:32Z
**Status:** gaps_found
**Re-verification:** Yes, after gap closure (plans 131-12 to 131-17, git range 0116d54a..HEAD)

## Verdict in plain terms

The gap closure did what it set out to do. All five gaps recorded in 131-HUMAN-UAT.md are closed in the code, the new regression tests fail when the single-file fix is switched off, the full local suite and the lint gate are green, and SECURITY.md carries the two accepted risks.

One new problem was found, and it is the same kind of problem the owner ruled "fix now" for single files:

**A hand-placed copy of a multi-file (folder) release can still be deleted.** If SeedSyncarr starts transferring a folder release and that transfer is abandoned after the empty folder was created but before anything was written into it, SeedSyncarr keeps its claim on that folder for as long as the app keeps running. If a person or another tool later copies the release into that folder, SeedSyncarr records those files as its own transfer and deletes them after the import. The single-file fix does not cover folders; the plan left folder claims "exactly as before" and no owner decision covers this case. This breaks success criterion 2 as written, so the phase is not passed.

Two smaller things remain open and neither deletes anything wrongly: Linux CI has not run on the gap-closure code, and one new review warning (pruning can give up under an unusual pairing of settings) needs a routing decision.

## Goal Achievement

### Observable Truths

| # | Truth | Status | Evidence |
|---|-------|--------|----------|
| 1 | SC1: a finished transfer gets a record that survives a restart, and is still pruned after import and the safety delay | ? UNCERTAIN (unverifiable_runtime) | Unit level holds at HEAD: `test_real_persistence_owned_pruned`, `test_real_model_builder`, `test_leftover_temp_partial_resumed_pruned`, `test_leftover_temp_empty_requeued_pruned` pass. Real lftp: `test_command_queue_file` and `test_command_queue_directory` PASSED in PR CI run 46350672123, but at 57dcbf75, before the gap closure. Completion timing changed since (plans 13, 17). Needs CI at HEAD. |
| 2 | SC2: a hand-placed name/size match is never pruned after a legitimate or forged webhook; every deletion needs record + import; failed-auth webhook rejected before processing | ✗ FAILED (BLOCKER) | Single-file form now closed (row 7). Folder form reproduced by the verifier: queue `Pack/`, empty folder left on disk, 5 idle cycles with lftp status available and no job → claim still present (model `local_size` 0); hand-place `Pack/e1.mkv` → record sealed complete; import + Timer → `delete_local` called once. Control run with no folder left: claim voided after two checks, `delete_local` not called. Cause: `transfer_ownership.py:1045` skips the disk probe for a directory record whose model size is 0. The other parts of SC2 still hold: record gates at `controller.py:1148` and `:1623`, content gate at `:1639`/`:1741`, `test_hand_placed_after_import_not_pruned`, `test_forged_import_auth_off_not_pruned` pass; 401 before queueing unchanged. |
| 3 | SC3: strict upgrade; legacy list never grants eligibility | ✓ VERIFIED | Regression check: `test_legacy_upgrade_nothing_pruned`, `test_inflight_at_upgrade_never_eligible` pass in the full run. The only gap change that widens a claim (`_destination_is_empty` accepting an empty regular leftover file) still refuses any leftover with bytes, a symlink or a special file (`transfer_ownership.py:239-244`), so a pre-upgrade partial is still unowned. |
| 4 | SC4: first startup after upgrade logs the one-time notice; draft 1.8.2 notes carry the notice | ✓ VERIFIED | `_PRUNING_UPGRADE_NOTICE` at `controller.py:51-56`, logged at `:216`; CHANGELOG.md `### Upgrade notice` (line 13). Publication is Phase 134. |
| 5 | SC5: a prune skipped for lack of a record is logged with that reason | ✓ VERIFIED | `log_skip` (`transfer_ownership.py:940`); the leftover tests assert the exact line "Auto-delete skipped for 'a.mkv': no SeedSyncarr ownership record; local copy left in place". A claim dropped for a leftover also logs a WARNING naming the file (`:1070-1074`). |
| 6 | Scope note: stale safety-delay comment corrected | ✓ VERIFIED | `controller.py:31-37`: "At the default 60 s delay this waits ~24 min". |
| 7 | Gap SA-01 (plan 12): hand-placed single file never pruned with an empty or partial leftover; empty leftover counts as nothing written; no completion while a leftover exists; claim voided when final name + leftover coexist with no job | ✓ VERIFIED | `_file_leftover_paths` (`:183`), `mark_complete` refusal (`:508-524`), reconcile step 1 size-0 allowance (`:1045`), step 1b (`:1065-1078`), `_CAUSE_LEFTOVER` (`:81`). Selector `leftover_temp`: 33 passed. Mutation check: with `_file_leftover_paths` forced to return nothing, 4 of the 7 gate tests fail (hand-placed at once, partial hand-placed, partial resumed, stale status). No log line advises removing a leftover. |
| 8 | Gap WR-01 part 1 (plan 13): no completion while lftp has a job, a submitted-unobserved transfer, or no status | ✓ VERIFIED | `model_pipeline.py:686-703`: in-flight set built before the completion loop, includes `submitted_unobserved_file_names()`. Selector `completion_in_flight` passes. |
| 9 | Gap WR-01 part 2 (plan 17): a record is sealed only from remote and local scans that started after lftp let go; a real submission drops the mark | ✓ VERIFIED | `_release_marks`, `_evidence_after_release` (`:569-582`), `_update_release_marks` (`:584-602`); listener wired at `controller.py:417` to `note_transfer_submitted` (`model_pipeline.py:112`). Selectors `completion_fresh_scan or completion_in_flight`: 20 passed. Side effect recorded as review WARNING WR-01 (human item 2). |
| 10 | Gap WR-02 (plan 14): any worker exception closes the request as failed; worker survives | ✓ VERIFIED | `extract/dispatch.py:301-303` catches `Exception`, logs with traceback, sets `completed = False`; the existing notification block closes the request. Selector `unexpected_worker_error`: 7 passed. Process-boundary proof is in the CI item. |
| 11 | Gap WR-03 (plan 15): refused auto-extract (409/503) retried with backoff, forgotten when no longer a candidate, quiet repeats | ✓ VERIFIED | `auto_queue.py:213-218, 427-541`; `Command.quiet` at `controller.py:160-173, 1807-1814`. Selector `extract_refused`: 32 passed. `EXTRACT_RETRY` appears in none of command_processor / file_operation_manager / root_reservation (count 0). |
| 12 | Gap SA-02/SA-03 (plan 16): both accepted risks and the single-file cleanup cost are in SECURITY.md, with no internal IDs and no zero-risk claim | ✓ VERIFIED | SECURITY.md residual 1 (fourth case: share not mounted) and residual 6 (early move; leftover next to a finished single file). Probes: heading count 1, internal-ID count 0, "does not claim zero data-loss risk" count 1. One sentence in residual 1 is inaccurate for folders; see the gap. |
| 13 | Plan 16: what cannot be proven locally is written down as walkthrough items; the 1.8.2 tag gate is carried outside the phase files | ✓ VERIFIED | 131-VALIDATION.md lines 101-105; ROADMAP.md Phase 134 criterion 5 carries the segmented stop/resume gate. |
| 14 | Plans 01–11 must-haves (previously verified) | ✓ VERIFIED (regression) | Full local run at HEAD: 2532 passed, 62 skipped, 363 subtests passed. No file from those plans regressed. |

**Score:** 12/14 truths verified, 1 failed (blocking), 1 uncertain (pending Linux CI).

### Deferred Items

| # | Item | Addressed In | Evidence |
|---|------|-------------|----------|
| 1 | Publishing the 1.8.2 release notes with the upgrade notice (PRUNE-05, publish half) | Phase 134 | Phase 134 SC4 |
| 2 | Real-deployment proof (hand-placed survives; transferred item still pruned) | Phase 134 | Phase 134 SC2 / REL-09 |
| 3 | NAS walkthrough: large segmented single-file stop/resume leaves no temp or status file, is verified complete and pruned. Gate for the 1.8.2 tag, not a Phase 131 item | Phase 134 | Phase 134 criterion 5 (carried from D-27) |

### Required Artifacts

| Artifact | Expected | Status | Details |
|----------|----------|--------|---------|
| `src/python/controller/transfer_ownership.py` | Leftover rule, step 1 allowance, step 1b, `_CAUSE_LEFTOVER` | ⚠ PARTIAL | Single-file rules present, substantive and wired. Directory claim on an empty folder not voided at runtime (gap). |
| `src/python/controller/model_pipeline.py` | In-flight gate, release marks, scan-start evidence | ✓ VERIFIED | 745 lines; called every scan-bearing cycle |
| `src/python/controller/command_processor.py`, `controller.py` | Submission listener; `Command.quiet` | ✓ VERIFIED | Wired at `controller.py:417` |
| `src/python/controller/extract/dispatch.py` | Worker catch-all | ✓ VERIFIED | |
| `src/python/controller/auto_queue.py`, `file_operation_manager.py` | Retry set, backoff, refusal-log throttle | ✓ VERIFIED | |
| Gap regression tests (`test_prune_ownership_gates.py`, `test_prune_ownership.py`, `test_transfer_ownership.py`, `test_dispatch.py`, `test_file_operation_manager.py`, `test_auto_queue.py`, `test_auto_extract_retry.py`) | Named selectors | ✓ VERIFIED | 33 / 20 / 7 / 32 pass; SA-01 tests mutation-sensitive |
| `SECURITY.md` | Residuals 1 and 6 | ⚠ PARTIAL | Accurate for single files; residual 1 third case overstates when a folder claim is dropped |
| `131-VALIDATION.md` | Gap rows and walkthrough list | ✓ VERIFIED | |

### Key Link Verification

| From | To | Via | Status | Details |
|------|----|-----|--------|---------|
| `mark_complete` | `_file_leftover_paths` | probe before identity capture, file records only | WIRED | `:508-524` |
| reconcile step 1 | `_destination_is_empty` | model precondition, then disk probe | PARTIAL | Reached for file records at size 0; never reached for a directory record on an empty folder (gap) |
| reconcile step 1b | `retire(_CAUSE_LEFTOVER)` | two consecutive idle checks | WIRED | `:1065-1078` |
| `_apply_ownership_observations` | `mark_complete` | only when not in flight and evidence started after the release mark | WIRED | `:702-722` |
| `CommandProcessor` queue | `ModelPipeline.note_transfer_submitted` | listener | WIRED | `controller.py:417` |
| Extract worker | `extract_request_closed` | `completed = False` on any exception | WIRED | |
| AutoQueue EXTRACT | retry set | callback on 409/503 | WIRED | |

### Data-Flow Trace (Level 4)

Not applicable: no component renders dynamic data.

### Behavioral Spot-Checks

| Behavior | Command | Result | Status |
|----------|---------|--------|--------|
| Full local suite at HEAD | `poetry run pytest tests/unittests tests/integration` with the five macOS exclusions | 2532 passed, 62 skipped, 363 subtests passed | ✓ PASS |
| Lint gate | `uvx ruff@0.15.22 check .` in `src/python` | All checks passed | ✓ PASS |
| SA-01 selector | `-k leftover_temp` (three modules) | 33 passed | ✓ PASS |
| WR-01 selectors | `-k 'completion_fresh_scan or completion_in_flight'` | 20 passed | ✓ PASS |
| WR-02 selector | `-k unexpected_worker_error` | 7 passed | ✓ PASS |
| WR-03 selector | `-k extract_refused` | 32 passed | ✓ PASS |
| SA-01 tests depend on the fix | Same gate tests with the leftover rule disabled by a scratch plugin | 4 failed, 3 passed | ✓ PASS |
| Folder form of SA-01 | Scratch probe on `TestPruneOwnershipRealModel` (real ModelBuilder) | Empty folder left: claim kept, hand-placed file sealed, `delete_local` called once. Nothing left: claim voided, not deleted | ✗ FAIL |
| Real-transfer and extract-process tests at HEAD | Linux only | Not run (PR head predates the gap closure) | ? SKIP |

The mutation plugin and the folder probe live in the session scratchpad, outside the repository. The working tree is unchanged apart from this report.

### Probe Execution

Step 7c: no `probe-*.sh` scripts exist or are declared. The command-style probes in the frontmatter of plans 12 to 17 were run and are listed under spot-checks.

### Requirements Coverage

All seven IDs appear in plan frontmatter; none is orphaned.

| Requirement | Source Plans | Description | Status | Evidence |
|-------------|-------------|-------------|--------|----------|
| PRUNE-01 | 01, 02, 04, 05, 09, 13, 17 | Durable transfer record that survives restarts | ? NEEDS HUMAN (CI at HEAD) | Row 1. Unchecked in REQUIREMENTS.md is correct. |
| PRUNE-02 | 02, 03, 04, 07, 10, 12, 16 | Pruned only with a transfer record; hand-placed match never pruned | ✗ BLOCKED | Row 2. REQUIREMENTS.md currently shows it checked and "Complete"; that should be reverted until the folder form is closed or accepted. |
| PRUNE-03 | 07, 09 | Deletion needs provenance and import; failed-auth webhook rejected | ✓ SATISFIED | Gates and 401 path unchanged; tests pass |
| PRUNE-04 | 01, 07 | Legacy list never grants eligibility | ✓ SATISFIED | Row 3 |
| PRUNE-05 | 01, 04, 08 | Upgrade explained in app log and release notes | ✓ SATISFIED for this phase's half | Row 4; publish half is Phase 134, so the unchecked box is correct |
| PRUNE-06 | 03, 07 | Skipped prune logged with reason | ✓ SATISFIED | Row 5 |
| PRUNE-07 | 05, 06, 07, 09, 10, 11, 12–17 | Transferred items still pruned as before | ? NEEDS HUMAN (CI at HEAD) | Unit-proven for plain, resumed, re-queued and extracted releases. Review WR-01 is a configuration under which it would not hold. |

### Anti-Patterns Found

No `TBD`, `FIXME`, `XXX`, `TODO` or `HACK` in any file changed in 0116d54a..HEAD.

| File | Line | Pattern | Severity | Impact |
|------|------|---------|----------|--------|
| `src/python/controller/transfer_ownership.py` | 1045 | Directory claim on an empty folder never reaches the abandoned-claim probe | 🛑 Blocker | Hand-placed files in that folder are deleted after import (gap) |
| `src/python/controller/model_pipeline.py` / `controller.py` | 569-582 / 38 | Review WR-01: completion waits for a fresh seedbox scan while the prune retry budget is fixed at 24 × `delay_seconds` | ⚠ Warning | Long scan interval plus short delay: pruning gives up on most releases. Nothing wrongly deleted. Not documented in CONFIGURATION.md. |
| `src/python/controller/file_operation_manager.py` | 126-131 | Review IN-01: refusal-log memo never forgets items that leave unaccepted | ℹ Info | Logging only |
| `src/python/controller/transfer_ownership.py` | 408-415 | IN-02: unused public query methods | ℹ Info | |
| `src/python/controller/controller.py` | 1638-1647 | IN-04: dry-run reports a terminal skip where a real run would wait | ℹ Info | More visible now that completion waits for a fresh scan |
| `src/python/controller/transfer_ownership.py` | 962-965 | IN-05: startup voiding with a late-mounted share | ℹ Info | Fail-safe |

### Human Verification Required

### 1. Linux PR CI at the gap-closure HEAD

**Test:** Push the branch (local is 42 commits ahead of the PR head) and confirm PR #159 CI is green, with `test_command_queue_file`, `test_command_queue_directory`, the `test_extract_process.py` tests and `tests/integration/test_lftp` passing, not skipped.
**Expected:** All green; then tick PRUNE-01 and PRUNE-07.
**Why human:** Cannot run on macOS. The earlier green run is on code from before the completion-timing change.

### 2. Routing for review warning WR-01 (retry budget vs seedbox scan interval)

**Test:** Choose fix now, document only, or backlog.
**Expected:** A decision.
**Why human:** Priority call; default settings are unaffected and nothing is deleted wrongly.

### 3. Ruling on the wall-clock set-aside

**Test:** Confirm the daylight-saving delay stays an accepted residual, or ask for monotonic scan stamps.
**Expected:** A ruling.
**Why human:** Accepted-risk decision.

### Gaps Summary

One blocking gap, on success criterion 2 / PRUNE-02.

The single-file hole the owner ruled on is closed and well tested. The same hole exists for folder releases in one specific shape: the transfer is abandoned after lftp has created the release folder and before it has written anything into it. An empty folder shows up in the model as a local copy of size 0, and the rule that drops abandoned claims only looks at the disk when the model shows no local copy at all (or, since this gap closure, a 0-byte copy of a single file). So the claim stays until the next restart, and any files copied into that folder in the meantime are treated as SeedSyncarr's own transfer and pruned after import. SECURITY.md says such a claim is dropped after two checks, which is not what happens for a folder.

What is and is not established: the deletion is reproduced end to end in the phase's own test harness with the real model builder and the real ownership code. That real lftp leaves an empty folder when a folder transfer is stopped or fails early was not run here (no lftp on this machine); lftp creates the target folder before it lists or transfers anything, so it is expected. A folder that still holds a leftover temp file is not affected, because that file blocks pruning of the whole folder.

The fix is small and in the fail-safe direction (it only removes delete permission): apply the existing "destination is provably empty" disk check to folder claims as well. A product question goes with it: whether a folder holding only empty sub-folders or only empty temp files should count as empty.

**This may be intentional.** If the owner considers the folder form covered by accepted residual 1, correct the SECURITY.md sentence so it says the claim on an empty leftover folder is kept until restart, and add to this file's frontmatter:

```yaml
overrides:
  - must_have: "A file placed in the downloads folder by hand or by another tool, whose name and size match a seedbox item, is never pruned"
    reason: "Hand-placed files inside an empty folder left by an abandoned folder transfer are an accepted residual (SECURITY.md residual 1)"
    accepted_by: "{name}"
    accepted_at: "{ISO timestamp}"
```

Bookkeeping: REQUIREMENTS.md marks PRUNE-02 complete; that should not stand while this gap is open. PRUNE-01 and PRUNE-07 stay unchecked until CI is green at HEAD.

---

_Verified: 2026-11-30T16:54:32Z_
_Verifier: Claude (bm-verifier)_
