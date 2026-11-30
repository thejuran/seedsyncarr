---
phase: 131-prune-only-transferred-files
plan: 19
subsystem: docs/security, validation
tags: [prune, ownership, security-doc, gap-closure, gate, D-30]
requires: ["131-18"]
provides:
  - "SECURITY.md posture bullet, section opener, residual 1 and residual 6 in line with the code after the folder fix"
  - "SECURITY.md residual 1 stated as an open issue being fixed before 1.8.2"
  - "131-VALIDATION.md rows for plan 131-18 and this plan's doc check, the gate line of this run, the folder-stop NAS walkthrough item as a 1.8.2 tag gate"
affects: ["131.1 staging-based ownership phase (must rewrite SECURITY.md residual 1 and the section opener when it closes the issue)"]
tech-stack:
  added: []
  patterns: []
key-files:
  created:
    - .planning/phases/131-prune-only-transferred-files/131-19-SUMMARY.md
  modified:
    - SECURITY.md
    - .planning/phases/131-prune-only-transferred-files/131-VALIDATION.md
decisions:
  - "SECURITY.md residual 1 is worded as an open issue being fixed before 1.8.2, not as an accepted risk; the section opener separates it from accepted cases 2 to 6"
  - "The completion-authority gap (owner decision D-29) is recorded as OPEN in SECURITY.md and in 131-VALIDATION.md, carried by the separate staging-based ownership phase that blocks the 1.8.2 tag"
requirements: [PRUNE-02, PRUNE-07]
metrics:
  completed: 2026-11-30
  tasks: 2
  files: 2
---

# Phase 131 Plan 19: SECURITY.md after the folder fix, and the gap-closure gate Summary

SECURITY.md now states the folder rule as built by plan 131-18. Residual 1 is stated as an open issue being fixed before 1.8.2: completion records the same-named files in a claimed place without establishing who wrote them. Residual 6 gains the one new not-pruned case (a folder too large or too deep to check). The gap-closure gate ran green locally, with 2575 passed and 62 skipped, ruff clean and four selectors green.

The folder form found by the re-verification is closed by plan 131-18. The completion-authority gap is open.

## Task 1: SECURITY.md

### Grep counts before and after (no new absolute promise, no fixed time)

| Command | Before | After |
|---------|--------|-------|
| `grep -ciE "never pruned under any\|cannot be pruned\|guarantee" SECURITY.md` | 0 | 0 |
| `grep -ciE 'scan interval\|[0-9]+ (seconds\|minutes)' SECURITY.md` | 0 | 0 |

### Verify and acceptance results (observed)

- Task 1 `<verify>` command: exit 0.
- `git diff --numstat` before commit: `4	4	SECURITY.md`. Only SECURITY.md changed.
- `git diff SECURITY.md` changed lines 44, 53, 55 and 60 only. No line starting `2. `, `3. `, `4. ` or `5. ` changed.
- Case 1 checks:
  - `grep '^1\. ' SECURITY.md | grep -c 'Open issue, not an accepted risk'` printed 1.
  - The same check for `'This is being fixed before 1.8.2 is released'` printed 1.
  - The word "accepted" occurs once in the line, in its opening words.
  - `"carry the names of the release's files"` printed 1.
  - `'It does not establish who wrote them'` printed 1.
  - `grep -c 'records whatever is on disk' SECURITY.md` printed 0.
- Reading the line confirms it names no date, no version other than 1.8.2, and no way the fix works.
- Identifier grep printed 0. Change-time and write-evidence grep printed 0. "does not claim zero data-loss risk" printed 1. There are still six numbered cases, and the file still has 70 lines.

### The four lines, before and after

**Line 44, before:**

> - **Pruning eligibility (always on when Post-Import Pruning is enabled)** — An import webhook never authorizes a deletion by itself. SeedSyncarr deletes a local release only when it holds its own ownership record for it (written before the transfer started into an empty destination; never created from a name or size match, an import webhook, or the pre-1.8.2 downloaded list), the transfer was verified complete, and every file in the folder is one it transferred or extracted and still has the recorded size, modification time and inode (see the residual risks for what this comparison does not catch). Anything else in the folder, including metadata files, leaves the whole folder in place, and the reason is logged. A transfer whose ownership record cannot be saved is not started; nothing is transferred or changed, and it can be retried once the storage problem is fixed. A claim for a transfer that was abandoned before anything was written is dropped, so a copy placed there by hand later is not pruned. An empty temporary file left behind by a stopped transfer counts as nothing written. A single-file transfer is not verified complete while a temporary or status file from that transfer is still next to the file. If such a file is found next to the finished file while nothing is being transferred, SeedSyncarr drops its claim and does not prune that file. Manual Delete Local in the UI is a user action and is not subject to this check.

**Line 44, after:**

> - **Pruning eligibility (always on when Post-Import Pruning is enabled)** — An import webhook never authorizes a deletion by itself. SeedSyncarr deletes a local release only when it holds its own ownership record for it (written before the transfer started into an empty destination; never created from a name or size match, an import webhook, or the pre-1.8.2 downloaded list), the transfer was verified complete, and every file in the folder is one it recorded as transferred or extracted and still has the recorded size, modification time and inode (see residual risk 1 for an open issue in what is recorded as transferred, and 5 for what this comparison does not catch). Anything else in the folder, including metadata files, leaves the whole folder in place, and the reason is logged. A transfer whose ownership record cannot be saved is not started; nothing is transferred or changed, and it can be retried once the storage problem is fixed. A claim for a transfer that was abandoned before anything was written is dropped (after two checks in a row that each find lftp's status available, nothing being transferred or just submitted for that release, the downloads folder readable and nothing written; and at startup), so a copy placed there by hand after the claim was dropped is not pruned. An empty temporary file left behind by a stopped transfer counts as nothing written. So does a release folder that holds no bytes: nothing in it but empty folders and empty temporary or status files. An empty file under any other name counts as content, and the claim on that folder is kept. A single-file transfer is not verified complete while a temporary or status file from that transfer is still next to the file. If such a file is found next to the finished file while nothing is being transferred, SeedSyncarr drops its claim and does not prune that file. Manual Delete Local in the UI is a user action and is not subject to this check.

**Line 53, before:**

> **Residual risks of Post-Import Pruning.** The ownership rule is a safety fix; it narrows what pruning can delete, but it does not claim zero data-loss risk. These cases are accepted and remain:

**Line 53, after:**

> **Residual risks of Post-Import Pruning.** The ownership rule is a safety fix; it narrows what pruning can delete, but it does not claim zero data-loss risk. Case 1 is an open issue that is being fixed before 1.8.2 is released; cases 2 to 6 are accepted and remain:

**Line 55, before:**

> 1. A copy SeedSyncarr did not write, sitting in a folder it claimed, at the moment the transfer is verified complete. SeedSyncarr records what is on disk at that moment as transferred. This can happen in four ways. First, someone copies a file into the release folder under the exact name of a file SeedSyncarr is transferring while that transfer is queued or running. Second, SeedSyncarr wrote part of a file, the transfer was abandoned, and a person or another tool finished the file; for a single-file release SeedSyncarr does not verify the transfer complete while its leftover temporary file is still there, and if it finds a file under the final name together with that leftover while nothing is being transferred it drops the claim and never prunes that file, so this takes someone removing that temporary file and putting a copy under the final name in between two of SeedSyncarr's checks; inside a release folder a leftover temporary file blocks pruning of the folder for as long as it is there. Third, a transfer was abandoned before anything was written and a same-named copy was placed there before SeedSyncarr dropped the claim (it does so after two checks that find nothing being transferred and nothing on disk other than an empty temporary file, and at startup) or while SeedSyncarr was not running. Fourth, a transfer is queued while the downloads share is not mounted: SeedSyncarr then sees an empty folder and records the claim, and if the real share is mounted afterwards while SeedSyncarr keeps running and it already holds a copy under the same name, that copy can be recorded as transferred when the transfer is verified complete and pruned after import; have the share mounted before SeedSyncarr starts. A file changed or replaced after the transfer is verified complete is caught by the identity comparison in most cases, not in all (see 5).

**Line 55, after:**

> 1. Open issue, not an accepted risk: a copy SeedSyncarr did not write can be recorded as transferred and then pruned. When a transfer is verified complete, SeedSyncarr records the files on disk in the place it claimed (the release folder, or the file of a single-file release) that carry the names of the release's files, as they are at that moment, as transferred. It does not establish who wrote them. A copy that a person or another tool put there under the name of one of the release's files before that moment can therefore be recorded as transferred and pruned after import. This is being fixed before 1.8.2 is released. Until it is, keep hand copies out of a release folder whose transfer SeedSyncarr has started and not finished. It can happen in these ways. First, someone copies a file into the release folder under the exact name of a file SeedSyncarr is transferring while that transfer is queued or running. Second, SeedSyncarr wrote part of a release, the transfer was stopped or abandoned, and a person or another tool finished the files or added some. Inside a release folder SeedSyncarr keeps its claim for as long as the folder holds any content (see 6 for one exception), so that a resumed transfer is still its own, and whatever was finished or put there in the meantime under the name of one of the release's files is recorded when the release is verified complete; a file under any other name is not recorded and keeps the folder from being pruned; a leftover temporary file blocks pruning of the folder for as long as it is there. For a single-file release SeedSyncarr does not verify the transfer complete while its leftover temporary file is still there, and if it finds a file under the final name together with that leftover while nothing is being transferred it drops the claim and never prunes that file, so this takes someone removing that temporary file and putting a copy under the final name in between two of SeedSyncarr's checks. Third, a transfer was abandoned before anything was written and a copy was placed there before SeedSyncarr dropped the claim, or while SeedSyncarr was not running. SeedSyncarr drops such a claim after two checks in a row that find nothing being transferred and nothing on disk other than empty folders and empty temporary or status files, and at startup if the place is still empty then; a copy placed after the claim was dropped is not recorded and is not pruned. Fourth, a transfer is queued while the downloads share is not mounted: SeedSyncarr then sees an empty folder and records the claim, and if the real share is mounted afterwards while SeedSyncarr keeps running and it already holds a copy under the same name, that copy can be recorded as transferred when the transfer is verified complete and pruned after import; have the share mounted before SeedSyncarr starts. A file changed or replaced after the transfer is verified complete is caught by the identity comparison in most cases, not in all (see 5).

**Line 60, before:** this is the current case 6 without the inserted sentence. It ends "...the file and the leftover are left for you to clean up. In all of these cases whatever is left stays until you remove it. These are cases where cleanup does not happen, not ones where something is deleted wrongly."

**Line 60, after:** this sentence is inserted directly before "In all of these cases whatever is left stays until you remove it.", and the rest of the line is unchanged:

> If a folder transfer is stopped and leaves a release folder too large or too deep for SeedSyncarr to check to the end, holding nothing but empty folders and empty temporary or status files as far as it looked, SeedSyncarr drops its claim, and a later resume of that transfer is not pruned; a transfer queued into such a folder gets no claim and is not pruned either.

### What each clause relies on

| Clause | Source relied on |
|--------|------------------|
| "recorded as transferred or extracted" | `mark_complete` (transfer_ownership.py:607) records identities only for `rel_paths`; extraction outputs are recorded through `add_extracted` / `_apply_pending_extraction` |
| Abandoned claim dropped "after two checks in a row that each find lftp's status available, nothing being transferred or just submitted..., the downloads folder readable and nothing written" | `reconcile` (transfer_ownership.py:1157): `idle = record is not None and in_flight is not None and name not in in_flight and local_folder_ok`. `in_flight` is `None` when lftp status is unavailable, and it includes `submitted_unobserved_file_names()` (model_pipeline.py `_apply_ownership_observations`). `local_folder_ok = local_scan_ok and self._local_folder_present()`. The claim is voided at `count >= _ABANDONED_STRIKES` (two) |
| "and at startup" | `void_abandoned_at_startup` (transfer_ownership.py:1269) |
| "a release folder that holds no bytes: nothing in it but empty folders and empty temporary or status files"; "An empty file under any other name counts as content, and the claim on that folder is kept" | 131-18-SUMMARY "The 'holds no bytes' rule as built" (lines 142-143); `_is_leftover_name`, `_probe_folder` |
| Case 1: "records the files on disk in the place it claimed ... that carry the names of the release's files" | `_transferred_rel_paths` (model_pipeline.py:635) returns only files with both `remote_size` and `local_size`, and `mark_complete` stats only those paths |
| "a file under any other name is not recorded and keeps the folder from being pruned" | `_transferred_rel_paths` docstring ("a local-only file ... is not transferred content (D-04)"); `content_reason` blocks on any unrecorded file |
| "It does not establish who wrote them" | `mark_complete` stats the files and records their identity, with no check on which program wrote them; 131-18-SUMMARY "Pending or open" (line 236) |
| "keeps its claim for as long as the folder holds any content (see 6 for one exception)" | `_destination_is_empty(..., exhausted_is_empty=True)` returns False on content, so the claim is kept. The exception is the exhausted case (131-18-SUMMARY table, line 131) |
| Third way: "two checks in a row that find nothing being transferred and nothing on disk other than empty folders and empty temporary or status files, and at startup if the place is still empty then" | reconcile step 1 (line 1179-1187); `void_abandoned_at_startup` |
| Case 6 insertion: too large or too deep, claim dropped, resume not pruned; queued into such a folder gets no claim | 131-18-SUMMARY "Exhausted" rule (line 144) and the caller table (claim reads exhausted as not empty and makes no fresh claim, so the result is UNOWNED or RESUMED; voiding reads it as empty); the limits are 1,000 entries and 32 levels (not stated in SECURITY.md) |

**Code finding (startup voiding):** `void_abandoned_at_startup` drops an incomplete claim only when `self._destination_is_empty(name, record["is_dir"], exhausted_is_empty=True)` is True. That is the same probe and the same reading of the exhausted case as reconcile step 1. It returns at once and voids nothing when the downloads folder is not present (`_local_folder_present()`). So "at startup if the place is still empty then" matches the code.

**Code finding (claim on an exhausted folder):** `claim` calls `_destination_is_empty(name, is_dir)` with the default `exhausted_is_empty=False`. A folder that cannot be checked to the end therefore never gets a fresh claim. If a record exists, the result is RESUMED. If none exists, it is UNOWNED. After a void, no record exists, so a resume into such a folder is unowned and not pruned. This matches the case 6 sentence.

No clause differs from what was built.

### The four old ways of residual 1 after plan 131-18

| Way | Narrowed by plan 131-18? | Evidence |
|-----|--------------------------|----------|
| First: same-named copy while queued or running | Unchanged | Nothing in 131-18 touches completion |
| Second: partial transfer finished or added to by someone else | Unchanged. A folder with any content keeps its claim by design so that a resume stays owned. The single-file rules of plan 131-12 are unchanged (`leftover_temp` selector, 32 passed) | 131-18-SUMMARY line 236 |
| Third: abandoned before anything was written | Narrowed. A release folder that holds only empty folders and empty lftp leftovers now loses its claim after two idle checks and at startup, so a copy placed after that is not pruned. The window before the second check, and copies placed while SeedSyncarr was not running, remain | `test_empty_folder_hand_placed_not_pruned`, `test_empty_folder_sub_folders_hand_placed_not_pruned`, `test_empty_folder_empty_leftovers_hand_placed_not_pruned`, `test_abandoned_claim_empty_folder_voided`, `test_abandoned_claim_empty_folder_voided_at_startup` (all in the `empty_folder` selector, 44 passed) |
| Fourth: share not mounted when queued | Unchanged | — |

All four ways remain part of the open issue.

## Task 2: gap-closure gate

All commands were run from `src/python`.

| Check | This run | Previous gate (plan 131-16, commit 9417209e) |
|-------|----------|-----------------------------------------------|
| Full suite with five macOS exclusions | `2575 passed, 62 skipped, 134 warnings, 405 subtests passed in 95.02s` (no failures) | 2532 passed, 62 skipped, 363 subtests |
| `uvx ruff@0.15.22 check .` (whole tree) | `All checks passed!` (exit 0) | clean |
| Controller and web suites (Task 2 `<verify>`) | `1980 passed, 71 warnings, 274 subtests passed` | — |
| `-k "empty_folder"` (three ownership modules) | `44 passed, 333 deselected, 42 subtests passed`, exit 0 | — |
| `-k "leftover_temp"` | `32 passed, 345 deselected, 30 subtests passed`, exit 0 | 33 |
| `-k "abandoned_claim"` | `32 passed, 345 deselected, 4 subtests passed`, exit 0 | 32 |
| PRUNE-07 guard selector | `80 passed, 297 deselected, 10 subtests passed`, exit 0 | 75 (narrower selector) |

**Difference in the pass count (+43):** `git diff 9417209e HEAD -- src/python/tests` adds 44 `def test_` lines and removes one. The removed test, `test_reconcile_leftover_temp_dir_empty_folder_kept`, was renamed to `test_reconcile_empty_folder_dir_claim_voided`. 44 − 1 = 43 = 2575 − 2532. The rename is also why the `leftover_temp` selector dropped from 33 to 32.

Task 2 `<verify>` (with the test part run separately above): ruff exit 0, all VALIDATION greps passed (`verify exit 0`). `git diff --numstat` before the commit showed `5	0` for 131-VALIDATION.md only. The frontmatter is unchanged.

### RED evidence for plan 131-18

- Commits (`git log --oneline --grep 131-18`): `690cc9c0 test(131-18)`, `c3d70620 test(131-18)`, `4bcaba8a fix(131-18)`, in that order.
- RED output is pasted in 131-18-SUMMARY.md:
  - Task 1 block: 11 `FAILED` lines and 9 `SUBFAILED` lines, ending `20 failed, 16 passed`.
  - Task 2 block: 8 `FAILED` lines, ending `8 failed, 9 passed`.
  - Every failure is an `AssertionError`, with one assertion per test listed.
  - In total the file has 22 lines starting with `FAILED` (19 from the RED runs and 3 from the mutation checks) and 9 starting with `SUBFAILED`.
- Mutation check 1 (step 1 condition reverted): **failed as expected**, `1 failed`.
- Mutation check 2 (`O_NOFOLLOW` removed from the descent open): **both tests failed as expected**, `2 failed`.
- Conclusion: RED is evidenced by pasted output, not by commit order alone. Nothing is missing.

### Superseded plans

- `git log --oneline --grep "131-20" --grep "131-21"` returned one commit, `38cab9f0 docs(131): revise gap plans ...`. It is documentation only. There is no `test(`, `feat(` or `fix(` commit for either plan.
- 131-20-SUMMARY.md: "superseded" 4 matches, "not executed" 4 matches. 131-21-SUMMARY.md: the same.
- `grep -c "_has_write_evidence" src/python/controller/transfer_ownership.py` printed 0.

### Added to 131-VALIDATION.md

- Row: `PRUNE-02 / PRUNE-07`, plan 131-18 folder rule, `unit (tmp_path, real model builder)`, `-k "empty_folder"` on the three ownership modules, ✅ green (44 passed, 42 subtests, 2026-11-30).
- Row: `PRUNE-02` doc check, SECURITY.md posture bullet, opener, residual 1 and residual 6. The command is the Task 1 `<verify>` command of 131-19-PLAN.md. ✅ green (exit 0, 2026-11-30).
- Gate line: "**Gap closure gate, 2026-11-30 (plan 131-19, after the folder fix):**". It records:
  - the counts above, with the 33 → 32 note for the 131-12 row
  - plans 131-20 and 131-21 superseded by D-30 and not executed
  - the D-29 gap as OPEN, carried by a separate staging-based ownership phase that blocks the 1.8.2 tag
  - the Linux PR CI items as pending
  - the folder stop before the first byte as untested and covered by the fifth walkthrough item
- Walkthrough item 5 starts with "- GATE FOR THE 1.8.2 TAG (owner decision of 2026-11-30; ROADMAP Phase 134 criterion 5; ...)". It covers a folder transfer stopped before the first byte, with an explicit failure outcome reported against plan 131-18. No item was added for change times or write evidence.

## Proven, pending, open

- **Proven locally (macOS):** the full suite with the five exclusions, ruff on the whole tree, and the four selectors, including 44 folder-rule tests, all passed in this run.
- **Pending Linux PR CI on PR #159:** `test_command_queue_file`, `test_command_queue_directory`, `test_extract_process.py` and `tests/integration/test_lftp` cannot run on macOS and are not claimed here.
- **Pending the NAS walkthrough (both gate the 1.8.2 tag):**
  - what real lftp leaves on disk when a folder transfer is stopped before the first byte (item 5)
  - the segmented single-file stop and resume (item 1)
- **Open:** the completion-authority gap. Completion still records whatever files in a claimed place carry the release's file names, so a copy placed there before the transfer is verified complete can be recorded as transferred and pruned. SECURITY.md residual 1 states this as an open issue. It is carried by the staging-based ownership phase.

## For the orchestrator at phase close

1. Text proposed for STATE.md, to use only if the re-verification passes for the folder gap: "Phase 131: folder form of SA-01 closed by plan 131-18 (owner decision D-28) and re-verified. Owner decision D-29 is OPEN: completion still records whatever files in a claimed folder carry the release's file names when the transfer is verified complete, so a copy placed there before that moment can be recorded as transferred and pruned. Plans 131-20 and 131-21 are superseded by owner decision D-30 and were not executed. A separate staging-based ownership phase delivers the D-29 guarantee; its completion and verification block the 1.8.2 tag. SECURITY.md residual 1 states the open issue." Refresh `last_updated` when you write it.
2. Three blockers of the 1.8.2 tag are carried from this phase:
   - the NAS check of the segmented single-file stop and resume (plan 131-16)
   - the NAS check of the folder stop before the first byte (this plan)
   - the staging-based ownership phase

   The two NAS checks are already in ROADMAP Phase 134 criterion 5. The plan said the staging-based ownership phase was not in ROADMAP.md yet, but it is already there as "Phase 131.1: Staging-based transfer ownership (INSERTED)" (commit `e39bd3c6`), and Phase 134 lists it as a dependency. Nothing is left for the orchestrator to insert.
3. REQUIREMENTS.md still shows PRUNE-02 as reopened. With D-29 open, a hand-placed file can still be pruned in the cases SECURITY.md residual 1 lists. Whether PRUNE-02 can be re-ticked before the staging-based phase is done is for the re-verification and the owner to decide, not this plan.
4. SECURITY.md residual 1 and its section opener say "being fixed before 1.8.2 is released". The staging-based phase must rewrite both when it closes the issue.
5. This plan did not edit STATE.md, ROADMAP.md or REQUIREMENTS.md.
6. For the owner to acknowledge: plan 131-18 accepted two costs. Nothing is deleted in either case; a release SeedSyncarr transferred itself is left for the owner to remove.
   - T-131-133: a stopped folder transfer whose real content lies behind more than 1,000 empty entries or more than 32 empty levels loses its claim, and its resume is not pruned.
   - T-131-126: a release that holds no bytes at all (only empty folders) loses its claim after the transfer and is not pruned.

## Deviations from Plan

### Auto-fixed Issues

**1. [Rule 3 - Blocking] Worktree base corrected before starting**
- **Found during:** startup branch check
- **Issue:** the worktree HEAD was at `f94fc0a8` (main), not the required base `8443f645`.
- **Fix:** ran `git reset --hard 8443f6457922a0e7f872a6e8827a0efe22c0f9c6` as the spawn instructions prescribe, before any work.
- **Cost if wrong:** none; the tree was clean.
- **Commit:** none

The rest of the plan was executed as written. No source file changed.

## Known Stubs

None (documentation only).

## Commits

- `eb2762b1` docs(131-19): SECURITY.md states the folder rule and the open issue in what completion records
- `e0634bf6` docs(131-19): gap-closure gate results and verification-map rows for the folder fix

## Self-Check: PASSED

- FOUND: SECURITY.md, 131-VALIDATION.md, 131-19-SUMMARY.md
- FOUND: commits eb2762b1, e0634bf6 in `git log`
