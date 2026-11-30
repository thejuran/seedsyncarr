---
phase: 131-prune-only-transferred-files
verified: 2026-11-30T18:56:58Z
status: human_needed
score: 16/18 must-haves verified (0 failed, 1 deferred to Phase 131.1, 1 uncertain pending Linux CI)
has_blocking_gaps: false
overrides_applied: 0
re_verification:
  previous_status: gaps_found
  previous_score: 12/14 (1 failed, 1 uncertain)
  gaps_closed:
    - "Folder form of SA-01 (success criterion 2 / PRUNE-02, owner decision D-28): files copied by hand into the empty folder left by an abandoned folder transfer are no longer recorded as transferred and no longer pruned. Closed by plan 131-18; re-run by the verifier with the earlier reproduction, now delete_local is not called."
    - "SECURITY.md residual 1 no longer overstates when a folder claim is dropped; it now matches the code, and states the remaining completion issue as open (plan 131-19)."
  gaps_remaining: []
  regressions: []
deferred:
  - truth: "SC2 / PRUNE-02 as worded: a file placed in the downloads folder by hand or by another tool, whose name and size match a seedbox item, is NEVER pruned"
    addressed_in: "Phase 131.1 (Staging-based transfer ownership, inserted; blocks the 1.8.2 tag)"
    evidence: "Phase 131.1 goal: 'Completion records only files SeedSyncarr itself wrote ... so keeping a claim never authorizes deleting files added later (owner decisions D-29, D-30)'. Phase 131.1 success criterion 1: 'A file placed by hand or by another tool in the downloads folder, at any time (before, during or after a transfer, while SeedSyncarr is stopped, or into a release folder SeedSyncarr has claimed), is never recorded as transferred and never pruned'. Phase 131.1 Requirements: 'PRUNE-02 (completes the never-pruned guarantee left open by Phase 131 under D-30)'. Phase 134 depends on 131.1. Still reproducible at HEAD (verifier probes P3, P4, P5): a hand copy placed inside a place SeedSyncarr currently holds a live claim on is recorded at completion and delete_local is called once after import."
human_verification:
  - test: "Push the branch and let Linux PR CI run on draft PR #159 at the current HEAD (6d470d6a). Confirm these pass, not skip: tests/integration/test_controller/test_controller.py::TestController::test_command_queue_file and ::test_command_queue_directory, all tests in tests/unittests/test_controller/test_extract/test_extract_process.py, tests/unittests/test_controller/test_scan/test_scanner_process.py, tests/unittests/test_ssh/test_sshcp.py, tests/unittests/test_system/test_scanner.py, tests/integration/test_lftp, the full Python suite and the ruff gate."
    expected: "All green. On green, tick PRUNE-01 and PRUNE-07 in REQUIREMENTS.md and the integration row in 131-VALIDATION.md."
    why_human: "These tests cannot run on macOS. The PR head is still 57dcbf75, 68 commits behind local HEAD (18 of them touch src or SECURITY.md). The green run there predates the completion-timing change (plans 131-13, 131-17) and the folder walk (plan 131-18). The folder walk uses descriptor-relative opens (os.open with dir_fd, os.scandir on a descriptor); it passes on macOS but has not run on Linux, which is what production uses."
  - test: "Owner routing for review warning WR-01 from 131-REVIEW.md (carried from the previous run; no ruling found in CONTEXT, STATE or ROADMAP): fix now, document, or backlog."
    expected: "A decision. Recommended minimum before the tag: one sentence in docs/CONFIGURATION.md under delay_seconds and interval_ms_remote_scan."
    why_human: "Priority call. With default settings nothing changes. A long seedbox scan interval together with a short pruning delay makes pruning give up on most releases, with only a per-release warning in the log. Nothing is deleted wrongly. docs/CONFIGURATION.md still does not mention the coupling."
  - test: "Owner ruling on the wall-clock set-aside (carried from the previous run): keep wall-clock scan stamps (daylight-saving delay already listed in SECURITY.md residual 6) or switch to a monotonic clock."
    expected: "A ruling; 'keep as accepted' needs no work."
    why_human: "Accepted-risk decision; the reviewer asked for explicit confirmation and none is recorded."
---

# Phase 131: Prune Only Transferred Files Verification Report

**Phase Goal:** A local item is pruned only when SeedSyncarr holds its own durable record of having transferred it; an import webhook, the legacy downloaded list or a name/size match never authorizes deletion on its own.
**Verified:** 2026-11-30T18:56:58Z
**Status:** human_needed
**Re-verification:** Yes, after gap-closure plans 131-18 and 131-19 (git range 9417209e..6d470d6a). Plans 131-20 and 131-21 are superseded by owner decision D-30 and are not counted as missing work.

## Verdict in plain terms

**The blocking gap from the last run is closed.** A folder transfer that is abandoned before anything is written now loses its claim after two idle checks, and at startup. Files copied into that folder afterwards are not recorded as SeedSyncarr's transfer and are not deleted after import. I re-ran the earlier reproduction myself and it no longer deletes. The tests that guard it fail when the fix is switched off.

**Nothing that passed before has regressed.** Full local suite: 2575 passed, 62 skipped. Whole-tree ruff clean.

**The phase goal is not fully delivered, by owner decision, and this report does not call it delivered.** Success criterion 2 says a hand-placed file is "never pruned". That is still not true in one situation: while SeedSyncarr holds a live claim on a release (a transfer it started and has not yet seen finish), a file that a person or another tool puts there under the name of one of the release's files is recorded as transferred when the release is verified complete, and is then pruned after import. I reproduced this three ways at HEAD (see "What remains open"). The owner ruled on this in D-29 and D-30: it is not accepted as a risk, it is not fixed in this phase, and it is carried by inserted Phase 131.1, which blocks the 1.8.2 tag. SECURITY.md states it as an open issue. Because a later phase in this milestone explicitly covers it, it is listed here as deferred, not as a gap to plan against Phase 131.

What the two clauses of the goal look like today:

- "An import webhook, the legacy downloaded list or a name/size match never authorizes deletion on its own": holds. Without a claim record written before a transfer started, nothing is pruned, whatever webhooks arrive.
- "Pruned only when SeedSyncarr holds its own durable record of having transferred it": holds outside a live claim. Inside a live claim, the record can describe a file SeedSyncarr did not write. That is the open part.

**Still needed before this phase can be called verified:** Linux CI on the current code (the PR head has not moved), and two carried owner decisions that delete nothing either way.

## Goal Achievement

### Observable Truths

| # | Truth | Status | Evidence |
|---|-------|--------|----------|
| 1 | SC1: a finished transfer gets a record that survives a restart, and is still pruned after import and the safety delay | UNCERTAIN (unverifiable_runtime) | Unit level holds at HEAD: `test_real_persistence_owned_pruned`, `test_real_model_builder`, and the new folder guards `test_empty_folder_normal_transfer_pruned`, `_stopped_resumed_pruned`, `_stopped_at_zero_requeued_pruned`, `_requeued_between_checks_lifecycle_pruned` pass. Real lftp transfers (`test_command_queue_file`, `test_command_queue_directory`) last ran green in PR CI at 57dcbf75, before plans 13, 17 and 18. Needs CI at HEAD. |
| 2 | SC2: a hand-placed name/size match is never pruned after a legitimate or forged webhook; every deletion needs record + import; failed-auth webhook rejected before processing | PARTIAL: previous blocking gap closed (row 15); remainder DEFERRED to Phase 131.1 | Closed: verifier probes P1 (earlier sequence, 5 idle cycles then hand copy) and P2 (restart, then hand copy) both end with no record and `delete_local` not called. Unchanged and passing: record gates at `controller.py:1148` and `:1623`, content gate at `:1639` / `:1741`, `test_hand_placed_after_import_not_pruned`, `test_forged_import_auth_off_not_pruned`. Still open (D-29/D-30): probes P3, P4, P5 each end with the record complete and `delete_local` called once on a hand copy placed inside a live claim. See "What remains open". |
| 3 | SC3: strict upgrade; legacy list never grants eligibility | VERIFIED | `test_legacy_upgrade_nothing_pruned`, `test_inflight_at_upgrade_never_eligible` pass. Plan 18 widens a fresh claim only to a folder walked to the end that holds nothing but empty folders and empty lftp leftover files; anything with bytes, a link, a special file, an ordinary-named empty file or an unfinished walk gets no claim (`transfer_ownership.py:290-301`, `:359-363`, `:440`). |
| 4 | SC4: first startup after upgrade logs the one-time notice; draft 1.8.2 notes carry the notice | VERIFIED | `_PRUNING_UPGRADE_NOTICE` at `controller.py:51`, logged at `:216`; CHANGELOG.md `### Upgrade notice` (line 13). Publication is Phase 134. |
| 5 | SC5: a prune skipped for lack of a record is logged with that reason | VERIFIED | `REASON_NO_RECORD` (`transfer_ownership.py:49`), `log_skip` (`:1070`). The new folder tests assert the exact line "Auto-delete skipped for 'Pack': no SeedSyncarr ownership record; local copy left in place". |
| 6 | Scope note: stale safety-delay comment corrected | VERIFIED | `controller.py:33`: "At the default 60 s delay this waits ~24 min". |
| 7 | Gap SA-01 single-file form (plan 12) | VERIFIED (regression) | Selector `leftover_temp or abandoned_claim or owned_pruned or resume or hand_placed or real_model_builder`: 108 passed. Plan 18 left the single-file branch of `_destination_is_empty` and reconcile step 1b untouched (`:364-369`, `:1199-1212`). |
| 8 | Gap WR-01 part 1 (plan 13): no completion while lftp has a job, a submitted-unobserved transfer, or no status | VERIFIED (regression) | In the full run. `test_empty_folder_requeued_between_checks_lifecycle_pruned` walks submitted-unobserved, listed job, release, fresh scans and asserts "not complete" until the last step. |
| 9 | Gap WR-01 part 2 (plan 17): sealed only from scans that started after lftp let go | VERIFIED (regression) | Same test, steps 5 and 6; full run green. |
| 10 | Gap WR-02 (plan 14): any worker exception closes the request as failed | VERIFIED (regression) | Full run green; no change to `extract/dispatch.py` in this range. Process-boundary proof is in the CI item. |
| 11 | Gap WR-03 (plan 15): refused auto-extract retried with backoff | VERIFIED (regression) | Full run green; no change to `auto_queue.py` in this range. |
| 12 | Gap SA-02/SA-03 (plan 16): accepted risks in SECURITY.md, no internal IDs, no zero-risk claim | VERIFIED | Residual 1 fourth case and residual 6 still present. Internal-identifier grep prints 0; "does not claim zero data-loss risk" count 1. |
| 13 | Plan 16: walkthrough items and the tag gate carried outside the phase files | VERIFIED | 131-VALIDATION.md lines 109 and 113 both start "GATE FOR THE 1.8.2 TAG" (count 2); ROADMAP Phase 134 criterion 5 carries both. |
| 14 | Plans 01-11 must-haves | VERIFIED (regression) | Full local run at HEAD: 2575 passed, 62 skipped, 405 subtests passed. |
| 15 | Plan 18 gap truth (D-28): files copied by hand into the folder left by an abandoned folder transfer that holds no bytes are never pruned; claim voided after two consecutive idle checks and at startup | VERIFIED | `reconcile` step 1 now looks at the disk for file and directory records alike when the model shows no local copy or size 0 (`:1179-1186`), with `exhausted_is_empty=True`. Startup: `void_abandoned_at_startup` (`:1269-1297`), called at `controller.py:370` before any command. End to end on the real model builder and the real local scanner: 5 `*_hand_placed_not_pruned` tests pass. Mutation check 1 (step 1 put back to single-file only, in a scratch copy): 12 tests fail, including all five hand-placed tests. Verifier probes P1 and P2 confirm independently. |
| 16 | Plan 18 rule details: "holds no bytes" definition; ordinary-named 0-byte file is content; walk limits read in the safe direction per caller; walk never follows a link; descriptors closed on every path; disk is the authority, not the model; PRUNE-07 folder guards | VERIFIED | `_probe_folder` (`:248-328`): symlink, special file, file with bytes and ordinary-named empty file are content (`:290-301`); limits 1000 entries / 32 levels (`:92-93`); every folder opened with `O_RDONLY | O_DIRECTORY | O_NOFOLLOW` relative to its parent descriptor (`:303`, `:314`); descriptors closed on normal and error paths (`:304-309`, `:315-320`). `claim` uses the default (unfinished walk means no claim, `:440`); reconcile and startup pass `True` (`:1180`, `:1293`). Selector `empty_folder`: 44 passed. Mutation check 2 (no-follow flag removed from the descent open): exactly the two `symlink_swap` tests fail. Depth-33 and 1,001-sibling end-to-end tests pass with production limits. Probe P6: a metadata file left in the folder keeps the claim, and the folder is then not pruned because that file is unrecorded. |
| 17 | Plan 19: SECURITY.md says what the code does after plan 18 and no more; residual 1 stated as an open issue, not an accepted risk; opener says case 1 is open and 2 to 6 accepted; VALIDATION rows and tag gates recorded | VERIFIED | All seven SECURITY.md / VALIDATION greps from the plan print the expected values (1, 1, 0, 0, 0, 1, 2). Text read against the code: posture bullet (two checks with lftp status, nothing in flight or just submitted, folder readable; and at startup; ordinary-named empty file is content) matches `:1157-1186`; residual 1 third case matches; residual 6 "too large or too deep" matches the two readings of an unfinished walk. Residual 1 opens "Open issue, not an accepted risk" and says it is being fixed before 1.8.2. The three ways I reproduced the open issue (P3, P4, P5) are each described there. |
| 18 | Plans 131-20 and 131-21 left no code and nothing they would have built is described | VERIFIED | Only three commits touch `src` in this range, all 131-18. No `ctime` or write-evidence code in `controller/`; SECURITY.md change-time grep prints 0. Both SUMMARYs say superseded, not executed. |

**Score:** 16/18 verified. 0 failed. 1 deferred to Phase 131.1 (row 2, the remainder of SC2). 1 uncertain pending Linux CI (row 1).

### What remains open (not closed by this phase)

Stated plainly, per D-30: **the completion-authority gap is open.** When a transfer is verified complete, SeedSyncarr records the files in the claimed place that carry the release's file names as they are at that moment. It does not establish who wrote them. Reproduced at HEAD with the real Controller, real ModelBuilder, real local scanner and real ownership code (lftp mocked), in a scratch copy of the tree:

| Probe | Sequence | Result |
|-------|----------|--------|
| P3 | Folder release queued; a person copies `Pack/e1.mkv` in before the two idle checks have run; no transfer ever writes anything | Record sealed complete on the hand copy; `delete_local` called once after import |
| P4 | Transfer stopped leaving a partial `Pack/e1.mkv.lftp` (claim correctly kept for a resume); a person removes it and puts `Pack/e1.mkv` there | Record sealed complete; `delete_local` called once |
| P5 | Folder left holding a 0-byte `Pack/e1.mkv` under its ordinary name (claim kept by the owner's D-28 clarification); a person overwrites it with a real copy | Record sealed complete; `delete_local` called once |

All three are the case SECURITY.md residual 1 describes. Plan 18 narrowed this to claims that are still live (within the two checks, or on a folder that holds content); it did not close it and nothing in the phase says it did. Phase 131.1 carries it and blocks the tag. Until 131.1 is verified, PRUNE-02 is not complete.

### Deferred Items

| # | Item | Addressed In | Evidence |
|---|------|-------------|----------|
| 1 | SC2 / PRUNE-02 remainder: a hand copy placed inside a live claim is recorded at completion and pruned (completion-authority gap, D-29/D-30) | Phase 131.1 | Phase 131.1 goal and success criterion 1; Requirements line names PRUNE-02; Phase 134 depends on 131.1 |
| 2 | Publishing the 1.8.2 release notes with the upgrade notice (PRUNE-05, publish half) | Phase 134 | Phase 134 criterion 4 |
| 3 | Real-deployment proof (hand-placed survives; transferred item still pruned) | Phase 134 | Phase 134 criterion 2 / REL-09 |
| 4 | NAS check: large segmented single-file stop/resume leaves no temp or status file | Phase 134 | Phase 134 criterion 5 (D-27) |
| 5 | NAS check: a folder transfer stopped before the first byte leaves only empty folders and empty lftp temp or status files, and the claim is then dropped. Not checkable locally (no lftp on this Mac). If real lftp leaves anything else, the plan 18 rule does not fire and that folder falls under the open issue above | Phase 134 | Phase 134 criterion 5 (D-28); 131-VALIDATION.md line 113 |

### Required Artifacts

| Artifact | Expected | Status | Details |
|----------|----------|--------|---------|
| `src/python/controller/transfer_ownership.py` | `_probe_folder`; `exhausted_is_empty` switch; reconcile step 1 reachable for directory records at size 0 | VERIFIED | 1297 lines. Present, substantive, called from `claim`, `reconcile` and `void_abandoned_at_startup`; those are called from the controller and model pipeline. |
| `tests/unittests/test_controller/test_prune_ownership_gates.py` | Verifier's sequence, depth-33 and 1,001-sibling variants, re-queue lifecycle, PRUNE-07 folder guards, on the real model builder | VERIFIED | 10 `empty_folder` tests; uses the real `SystemScanner` for the local listing |
| `tests/unittests/test_controller/test_transfer_ownership.py` | Unit cases for claim, reconcile and startup voiding | VERIFIED | 27 `empty_folder` tests incl. symlink swap, descriptor closing, limits both ways |
| `tests/unittests/test_controller/test_prune_ownership.py` | Pipeline-level cases | VERIFIED | 7 `empty_folder` tests |
| `SECURITY.md` | Posture bullet, opener, residuals 1 and 6 in line with the code; residual 1 as an open issue | VERIFIED | Previous PARTIAL resolved |
| `131-VALIDATION.md` | Rows for plans 18 and 19, gate line, second tag-gate walkthrough item | VERIFIED | Lines 98, 99, 105, 113 |
| Earlier artifacts (`model_pipeline.py`, `command_processor.py`, `controller.py`, `extract/dispatch.py`, `auto_queue.py`, `file_operation_manager.py`) | As in the previous report | VERIFIED (regression) | Not changed in this range; full suite green |

### Key Link Verification

| From | To | Via | Status | Details |
|------|----|-----|--------|---------|
| reconcile step 1 | `_destination_is_empty` | model shows None or 0 for file and directory records; `exhausted_is_empty=True`; disk decides | WIRED | `:1179-1180` (previously PARTIAL) |
| `_destination_is_empty` (directory) | `_probe_folder` | after the root is confirmed a real directory; OSError/ValueError means not empty | WIRED | `:351-363`, handler `:370-374` |
| `claim` | `_destination_is_empty` | default `exhausted_is_empty=False` | WIRED | `:440` |
| `void_abandoned_at_startup` | `_destination_is_empty` | `exhausted_is_empty=True` | WIRED | `:1293`; called at `controller.py:370` |
| `mark_complete` | `_file_leftover_paths` | single-file records only | WIRED (regression) | `:638-654` |
| reconcile step 1b | `retire(_CAUSE_LEFTOVER)` | two consecutive idle checks | WIRED (regression) | `:1199-1212` |
| SECURITY.md residual 1 | `mark_complete` / `_probe_folder` | wording checked against code | WIRED | Read side by side |
| 131-VALIDATION.md folder-stop item | ROADMAP Phase 134 criterion 5 | "GATE FOR THE 1.8.2 TAG" | WIRED | |

### Data-Flow Trace (Level 4)

Not applicable: no component renders dynamic data.

### Behavioral Spot-Checks

| Behavior | Command | Result | Status |
|----------|---------|--------|--------|
| Full local suite at HEAD | `poetry run pytest tests/unittests tests/integration -q -p no:cacheprovider` with the five macOS exclusions (run once) | 2575 passed, 62 skipped, 405 subtests passed, exit 0 | PASS |
| Lint gate | `uvx ruff@0.15.22 check .` in `src/python` | All checks passed | PASS |
| Plan 18 probe 1 | `-k empty_folder` on the three ownership modules | 44 passed | PASS |
| Plan 18 probe 2 | `-k 'leftover_temp or abandoned_claim or owned_pruned or resume or hand_placed or real_model_builder'` | 108 passed | PASS |
| Mutation check 1 (verifier's own run, scratch copy) | Reconcile step 1 put back to "size 0 for single-file records only" | 12 failed, 34 passed; all five hand-placed folder tests fail | PASS |
| Mutation check 2 (verifier's own run, scratch copy) | `O_NOFOLLOW` removed from the descent open | 2 failed (`test_claim_empty_folder_symlink_swap_unowned`, `test_reconcile_empty_folder_symlink_swap_kept`), 42 passed | PASS |
| Earlier reproduction of the folder gap (P1) | Scratch test on `TestPruneOwnershipRealModel` | No record; `delete_local` not called | PASS |
| Restart variant (P2) | Same harness, controller rebuilt over an empty leftover folder | Record gone after restart; `delete_local` not called | PASS |
| Metadata file left in the folder (P6) | Same harness | Claim kept, record complete, `delete_local` not called (unrecorded file blocks) | PASS |
| Open issue (P3, P4, P5) | Same harness | `delete_local` called once in each | Open by decision D-30; deferred, not a regression |
| SC regression set | 5 named gate tests (legacy upgrade, in-flight at upgrade, hand-placed after import, forged import, real persistence) | 5 passed | PASS |
| Real-transfer, extract-process, scanner and ssh tests at HEAD | Linux only | Not run; PR head is 57dcbf75 | SKIP (human item 1) |

The mutation runs and probes were made in a copy of `src/python` in the session scratchpad. The repository working tree is unchanged apart from this report (`git status` shows only the two pre-existing untracked `.planning/reconcile-*.json` files).

### Probe Execution

Step 7c: no `probe-*.sh` scripts exist or are declared. The command-style probes in the frontmatter of plans 131-18 and 131-19 were run and are listed above (plan 19's seven greps print 1, 1, 0, 0, 0, 1, 2).

### Requirements Coverage

All seven IDs appear in plan frontmatter; none is orphaned.

| Requirement | Source Plans | Description | Status | Evidence |
|-------------|-------------|-------------|--------|----------|
| PRUNE-01 | 01, 02, 04, 05, 09, 13, 17 | Durable transfer record that survives restarts | NEEDS HUMAN (CI at HEAD) | Row 1. Unchecked in REQUIREMENTS.md is correct. |
| PRUNE-02 | 02, 03, 04, 07, 10, 12, 16, 18, 19 | Pruned only with a transfer record; hand-placed match never pruned | NOT COMPLETE: folder gap closed here; remainder carried by Phase 131.1 | Rows 2 and 15. Keep it unchecked. The traceability note "Reopened ... folder form of SA-01" is now out of date: the folder form is closed, and what keeps PRUNE-02 open is the completion-authority gap (D-29/D-30, Phase 131.1). |
| PRUNE-03 | 07, 09 | Deletion needs provenance and import; failed-auth webhook rejected | SATISFIED | Gates and 401 path unchanged; tests pass |
| PRUNE-04 | 01, 07 | Legacy list never grants eligibility | SATISFIED | Row 3 |
| PRUNE-05 | 01, 04, 08 | Upgrade explained in app log and release notes | SATISFIED for this phase's half | Row 4; publish half is Phase 134 |
| PRUNE-06 | 03, 07 | Skipped prune logged with reason | SATISFIED | Row 5 |
| PRUNE-07 | 05, 06, 07, 09, 10, 11, 12-19 | Transferred items still pruned as before | NEEDS HUMAN (CI at HEAD) | Unit-proven for plain, resumed, re-queued, stopped-at-zero and extracted releases, single file and folder. Review WR-01 (human item 2) is a configuration under which it would not hold. |

### Anti-Patterns Found

No `TBD`, `FIXME`, `XXX`, `TODO`, `HACK` or `PLACEHOLDER` in any non-planning file changed in 9417209e..HEAD.

| File | Line | Pattern | Severity | Impact |
|------|------|---------|----------|--------|
| `src/python/controller/model_pipeline.py` / `controller.py` | carried | Earlier review WR-01: completion waits for a fresh seedbox scan while the prune retry budget is fixed | Warning | Long scan interval plus short delay: pruning gives up on most releases. Nothing wrongly deleted. Not in CONFIGURATION.md. Human item 2. |
| `src/python/controller/transfer_ownership.py` | 267-268 | 131-18 review IN-01: docstring says content in a folder's own listing is always seen; the entry budget can stop inside a listing | Info | Wording only; the outcome is in the safe direction (claim given up) |
| `src/python/controller/transfer_ownership.py` | 324-327, 479-484 | 131-18 review IN-02: a claim refused because the folder was too large to check is logged as "continues content"; the real cause only at DEBUG | Info | A release that will never be pruned, with no clear reason in the NAS log |
| `src/python/controller/transfer_ownership.py` | 370-374 | 131-18 review IN-03: probe-error warning not deduplicated; folder records can now produce it every cycle | Info | Log noise if a sub-folder is unreadable |

Bookkeeping seen while verifying (the orchestrator owns these files; nothing here changes the verdict):

- ROADMAP.md shows Phase 131 ticked and "21/21 Complete" in the progress table, while this verification is not yet passed and PRUNE-02 is open. The header line (line 3) and the Phase 131 "Plans" line still say plans 18 and 19 are "to execute".
- STATE.md still reads "Plan: 18 of 21", `stopped_at: Phase 131 context gathered`.
- 131-HUMAN-UAT.md is from the first verification run and does not list the two carried owner decisions.

### Human Verification Required

### 1. Linux PR CI at the current HEAD

**Test:** Push the branch (local is 68 commits ahead of the PR head 57dcbf75) and confirm draft PR #159 CI is green, with `test_command_queue_file`, `test_command_queue_directory`, the `test_extract_process.py` tests, the scanner and ssh modules and `tests/integration/test_lftp` passing, not skipped.
**Expected:** All green; then tick PRUNE-01 and PRUNE-07.
**Why human:** Cannot run on macOS. The earlier green run is on code from before the completion-timing change and before the folder walk.

### 2. Routing for review warning WR-01 (retry budget vs seedbox scan interval)

**Test:** Choose fix now, document only, or backlog.
**Expected:** A decision.
**Why human:** Priority call; default settings are unaffected and nothing is deleted wrongly.

### 3. Ruling on the wall-clock set-aside

**Test:** Confirm the daylight-saving delay stays an accepted residual, or ask for monotonic scan stamps.
**Expected:** A ruling.
**Why human:** Accepted-risk decision.

### Gaps Summary

No gap is routed back to Phase 131.

The one blocking gap from the previous run, the folder form of SA-01, is closed and well guarded: the fix is small, sits in the fail-safe direction (it only removes delete permission, and makes a fresh claim only over a folder it walked to the end and found to hold nothing), and its tests fail when the fix is removed.

Success criterion 2 is still not true as worded. A hand copy placed inside a live claim can be recorded at completion and pruned. This is the completion-authority gap the owner ruled on in D-29 and D-30: open, not accepted, carried by Phase 131.1, which blocks the 1.8.2 tag. It is listed above as deferred because Phase 131.1's goal and first success criterion cover it exactly. PRUNE-02 stays open until Phase 131.1 is verified.

What stands between this report and a verified phase is Linux CI at HEAD (human item 1) and two carried owner decisions that affect cleanup, not deletion.

---

_Verified: 2026-11-30T18:56:58Z_
_Verifier: Claude (bm-verifier)_
