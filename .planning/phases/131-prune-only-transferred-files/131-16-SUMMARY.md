---
phase: 131-prune-only-transferred-files
plan: 16
subsystem: docs/security, planning/validation
tags: [prune, ownership, security-docs, gap-closure, gate]
gap_closure: true
requires: ["131-12", "131-13", "131-14", "131-15", "131-17"]
provides:
  - "SECURITY.md residual 1 in four ways (adds the claim made while the downloads share is not mounted) and residual 6 (own transfers that are not pruned: early move, early seedbox removal or a long wait, leftover next to a finished single file)"
  - "Posture bullet states the single-file temporary-file rule"
  - "131-VALIDATION.md: six gap-closure rows, the gate line, and the pre-release NAS walkthrough list with the 1.8.2 tag gate"
affects: ["Phase 134 (Release 1.8.2) via the carry-over section below"]
tech-stack:
  added: []
  patterns: []
key-files:
  created: []
  modified:
    - SECURITY.md
    - .planning/phases/131-prune-only-transferred-files/131-VALIDATION.md
decisions:
  - "Residual 6 also names the early seedbox removal and the long-wait cases disclosed by plan 131-17, so SECURITY.md does not imply that only an early move leaves an own transfer unpruned"
requirements: [PRUNE-02, PRUNE-07]
metrics:
  duration: "~25 min"
  completed: 2026-11-30
  tasks: 2
  files: 2
---

# Phase 131 Plan 16: SECURITY.md residuals and the gap-closure gate Summary

SECURITY.md now discloses the two risks the owner accepted (a claim made while the downloads share is not mounted; an own transfer that is never verified complete) and states the single-file temporary-file rule as built by plan 131-12, without any promise that removing a leftover makes a file prunable. The gap-closure gate ran green locally; the Linux-only proofs stay pending on PR #159 and the segmented stop/resume check is recorded as the gate for the 1.8.2 tag.

## Task 1: SECURITY.md (commit e83c1e66)

### Before and after

**Posture bullet "Pruning eligibility"**, added after "...so a copy placed there by hand later is not pruned.":

> An empty temporary file left behind by a stopped transfer counts as nothing written. A single-file transfer is not verified complete while a temporary or status file from that transfer is still next to the file. If such a file is found next to the finished file while nothing is being transferred, SeedSyncarr drops its claim and does not prune that file.

**Residual 1, before** (list part):

> This can happen in three ways: someone copies a file into the release folder under the exact name of a file SeedSyncarr is transferring while that transfer is queued or running; SeedSyncarr wrote part of a file, the transfer was abandoned, and a person or another tool finished the file; or a transfer was abandoned before anything was written and a same-named copy was placed there before SeedSyncarr dropped the claim (it does so after two checks that find nothing being transferred and nothing on disk, and at startup) or while SeedSyncarr was not running.

**Residual 1, after** (list part; opening two sentences and the closing sentence unchanged):

> This can happen in four ways. First, someone copies a file into the release folder under the exact name of a file SeedSyncarr is transferring while that transfer is queued or running. Second, SeedSyncarr wrote part of a file, the transfer was abandoned, and a person or another tool finished the file; for a single-file release SeedSyncarr does not verify the transfer complete while its leftover temporary file is still there, and if it finds a file under the final name together with that leftover while nothing is being transferred it drops the claim and never prunes that file, so this takes someone removing that temporary file and putting a copy under the final name in between two of SeedSyncarr's checks; inside a release folder a leftover temporary file blocks pruning of the folder for as long as it is there. Third, a transfer was abandoned before anything was written and a same-named copy was placed there before SeedSyncarr dropped the claim (it does so after two checks that find nothing being transferred and nothing on disk other than an empty temporary file, and at startup) or while SeedSyncarr was not running. Fourth, a transfer is queued while the downloads share is not mounted: SeedSyncarr then sees an empty folder and records the claim, and if the real share is mounted afterwards while SeedSyncarr keeps running and it already holds a copy under the same name, that copy can be recorded as transferred when the transfer is verified complete and pruned after import; have the share mounted before SeedSyncarr starts.

**Residual 6 (new):**

> 6. Some releases SeedSyncarr transferred itself are not pruned. If Sonarr or Radarr moves files out of a release folder (rather than copying or hardlinking them) before SeedSyncarr has seen the transfer as finished, SeedSyncarr never verifies that transfer complete; the prune check is retried and then given up with a log message. The same happens if the seedbox copy is removed (by the seedbox itself, or by Sonarr or Radarr removing the finished torrent) before SeedSyncarr has seen the transfer as finished, and the retries can also run out when seeing the transfer as finished takes longer than usual, for example around a daylight-saving clock change. If a temporary or status file from a transfer (a name ending in `.lftp` or `.lftp-pget-status`) is still next to a finished single-file download once nothing is being transferred, SeedSyncarr cannot tell its own file from one put there by hand, so it drops its claim on that file and does not prune it; the log names the leftover file, and the file and the leftover are left for you to clean up. In all of these cases whatever is left stays until you remove it. These are cases where cleanup does not happen, not ones where something is deleted wrongly.

The sentence of case 6 covering the leftover situation is the "If a temporary or status file from a transfer ..." sentence above. SECURITY.md contains no sentence telling the reader to remove a leftover to get an item pruned.

### SUMMARY lines relied on

- Empty leftover counts as nothing written (posture bullet; case 1 third way), 131-12: "`_destination_is_empty`, file root: the final name must be absent, and every leftover must be absent or an empty regular file." and "An empty regular leftover (0-byte temp or status file) counts as nothing written in the claim probe too".
- Not verified complete next to a leftover (posture bullet; case 1 second way), 131-12: "`mark_complete`: for a single-file record, the leftovers are probed before any identity is captured. If one exists, or the probe raises, the method returns False."
- Claim dropped when the final file and a leftover are found together while nothing is transferred (posture bullet; case 1 second way; case 6), 131-12: "Rule: an incomplete single-file claim whose final name and any lftp leftover are on disk together, while lftp has no job for the item, is voided and never seals." and "Evidence: on two consecutive checks ...".
- Left for the owner, no removal advice (case 6), 131-12: "a stale leftover next to a file SeedSyncarr did transfer also voids that claim. That file is then never pruned and is left for the owner. The WARNING names the leftover and says "left for you to clean up". It does not advise removing it."
- Leftover file names (case 6), 131-12: "`_file_leftover_paths(path)`: returns `a.mkv.lftp`, `a.mkv.lftp.lftp-pget-status` and `a.mkv.lftp-pget-status`".
- A partial temp keeps the claim (case 1 second way, "while its leftover temporary file is still there"), 131-12: "a partial temp file is content, the claim is kept for a resume, and completion is what is blocked."
- Not immediate, no fixed time (case 6 "before SeedSyncarr has seen the transfer as finished"), 131-13: "It skips `mark_complete` for in-flight roots, and for every root when lftp status is unavailable."; 131-17: "a record is now sealed after the first remote scan that starts after lftp finishes has been delivered."
- Early move, early seedbox removal, long wait, daylight saving (case 6), 131-17 consequences 1 to 4: "The accepted early-move window gets wider", "With a long remote scan interval, the wait can outlast the 24 prune deferrals", "After a daylight-saving fall-back, sealing can be held for up to an hour", "If the seedbox copy is removed before the first remote scan that starts after lftp lets go ... the record is never sealed and that release is never pruned automatically."
- Directory leftover (case 1 second way): the plan's interface note "a leftover temporary file inside the folder is content SeedSyncarr has no record of and blocks pruning of the folder"; 131-12 states "Nothing changed in `content_reason`", so the existing whole-folder rule applies.

### Checks (observed)

- Task 1 `<verify>` command: exit 0.
- `grep -c "empty temporary file" SECURITY.md`: 2.
- Numbered cases inside the section (`sed -n '/Residual risks of Post-Import Pruning/,/^## /p' SECURITY.md | grep -cE '^[1-6]\. '`): 6.
- `grep -ciE "never pruned under any|cannot be pruned|guarantee" SECURITY.md`: 0 before, 0 after.
- `grep -ciE 'scan interval|[0-9]+ (seconds|minutes)' SECURITY.md`: 0 before, 0 after.
- `git diff --stat` before commit: only SECURITY.md (3 insertions, 2 deletions). `git diff -U0` shows the changed lines are line 44 (posture bullet), line 55 (case 1) and the new line 60 (case 6); cases 2 to 5 unchanged.
- Identifier grep `D-[0-9]{2}|T-131|SA-0[0-9]|WR-0[0-9]|PRUNE-0[0-9]` on SECURITY.md: 0.

## Task 2: gap-closure gate (commit 46111595)

All commands run from `src/python` on macOS.

| Check | Result |
|-------|--------|
| Full suite with the five macOS exclusions (step 1) | `2532 passed, 62 skipped, 134 warnings, 363 subtests passed in 92.83s`, exit 0. No `test_app_process.py` failures appeared, so no extra exclusion was needed |
| Whole-tree `uvx ruff@0.15.22 check .` | `All checks passed!`, exit 0 |
| Selector `leftover_temp` | `33 passed, 301 deselected, 30 subtests passed`, exit 0 |
| Selector `completion_in_flight or completion_fresh_scan` | `20 passed, 155 deselected`, exit 0 |
| Selector `unexpected_worker_error` | `7 passed, 75 deselected`, exit 0 |
| Selector `extract_refused` | `32 passed, 89 deselected`, exit 0 |
| PRUNE-07 guard selector | `75 passed, 259 deselected, 10 subtests passed`, exit 0 |
| Task 2 `<verify>` (controller + web suites, ruff, VALIDATION greps) | `1937 passed, 232 subtests passed`; ruff clean; greps exit 0 |

Acceptance greps on 131-VALIDATION.md: selector names 4 lines; `PR #159` 1; walkthrough heading 1; `lftp-pget-status` 2; `GATE FOR THE 1.8.2 TAG` 1; `daylight.saving` 1; `pruned after import` 3. `git diff --stat HEAD~1` lists only 131-VALIDATION.md (15 insertions).

### RED evidence

Each row was checked by opening that plan's SUMMARY and counting pasted failing lines of its RED run, not from commit order.

| Plan | Commits (test / fix) | Pasted RED output in SUMMARY | FAILED lines found |
|------|----------------------|------------------------------|--------------------|
| 131-12 | 8218d000 test, d4c6e263 fix | Yes: `32 failed, 20 passed, 281 deselected` | 13 `FAILED` + 6 `SUBFAILED` lines |
| 131-13 | 72f487d2 test, f967b14f fix | Yes: `4 failed, 1 passed, 107 deselected` | 4 |
| 131-14 | 22c9c789 test, c98d631b fix | Yes: `7 failed, 75 deselected` | 7 |
| 131-15 | 7cd1dd41 test, cdefd512 fix | Yes: `22 failed, 10 passed, 89 deselected` | 22 |
| 131-17 | dea7c99c test (RED run), 99cc599a fix, ac8a852d test (audit) | Yes: `13 failed, 2 passed, 160 deselected` | 13 |

No plan is "RED not evidenced".

### Rows and list added to 131-VALIDATION.md

- Six rows appended to the Per-Task Verification Map: single-file leftover (PRUNE-02 / PRUNE-07), completion after release and fresh scans (PRUNE-01 / PRUNE-07), unexpected extract-worker error (PRUNE-07), refused automatic extraction (PRUNE-07), the PRUNE-07 guard, and the SECURITY.md doc check. All green, each with its observed count.
- A gate line dated 2026-11-30 with the counts above and the Linux-only tests named as pending on PR #159.
- "Pre-release NAS walkthrough items from gap closure (batched; not run in this phase)": segmented stop/resume (GATE FOR THE 1.8.2 TAG), leftover next to a finished file, timing of "verified complete" with the early import and the disclosed daylight-saving note, refused automatic extraction.

## What is proven locally and what is pending

- **Proven locally (macOS):** the full Python suite with the five macOS exclusions, whole-tree ruff, and each gap's regression selector all pass.
- **Pending Linux PR CI on PR #159:** `test_command_queue_file`, `test_command_queue_directory` and `test_extract_process.py` (plus the other macOS-excluded modules); these are not claimed here, and the gaps are not stated as verified by CI.

## What remains

- **The 1.8.2 tag waits for the segmented stop/resume NAS walkthrough item** (marked GATE FOR THE 1.8.2 TAG in 131-VALIDATION.md): a large segmented single-file transfer, stopped and resumed, must leave no lftp temporary or status file next to the finished file, be verified complete, be pruned after import, and never have its claim dropped.
- The other three walkthrough items (leftover next to a finished file, timing of "verified complete" and the early import, refused automatic extraction) are batched into the pre-release walkthrough.
- Linux PR CI on PR #159, as above.

## Carry into STATE.md and the Phase 134 roadmap entry at phase close

The orchestrator of the `/bm:execute-phase 131` run copies the two texts below when it closes Phase 131, in the same edit in which it updates STATE.md for the end of the phase (refreshing `last_updated`), and commits STATE.md and ROADMAP.md together. This plan edits neither file.

**(1) STATE.md**, one bullet under "Operator Next Steps" and one row under "Deferred Items", with this text:

```
Before the 1.8.2 tag: NAS walkthrough of a large, segmented single-file transfer with stop and resume must pass (no lftp temporary or status file left next to the finished file, the transfer verified complete, the item pruned after import, the claim not dropped). Source: 131-VALIDATION.md, gap-closure walkthrough list.
```

**(2) ROADMAP.md**, Phase 134 "Release 1.8.2", one added line under its success criteria:

```
Before the 1.8.2 tag is made, the NAS walkthrough of a large, segmented single-file transfer with stop and resume has passed: no lftp temporary or status file is left next to the finished file, the transfer is verified complete, the item is pruned after import, and the claim is not dropped. Source: 131-VALIDATION.md, gap-closure walkthrough list.
```

## Deviations from Plan

**1. [Rule 2 - Accuracy] Case 6 also names the early seedbox removal and the long-wait cases**
- **Found during:** Task 1.
- **Issue:** the plan's case 6 named only the early move by Sonarr or Radarr. Plan 131-17's SUMMARY lists further fail-safe consequences of the new completion timing: a seedbox copy removed before the first fresh remote scan leaves the record never verified complete, and a long wait (a long remote scan interval, or a daylight-saving fall-back) can use up the prune retries. Leaving them out would imply that only an early move stops an own transfer from being pruned.
- **Fix:** one added sentence in case 6: "The same happens if the seedbox copy is removed (...) before SeedSyncarr has seen the transfer as finished, and the retries can also run out when seeing the transfer as finished takes longer than usual, for example around a daylight-saving clock change." No time is stated and the phrase "scan interval" is not used, so the no-fixed-time grep stays at 0. These are cleanup-not-happening cases; no new deletion path is described.
- **Cost if wrong:** one extra sentence in a user-facing document; if the owner prefers the narrower text, it can be removed without touching anything else.

**2. [Rule 2 - Accuracy] Posture bullet and case 6 say "temporary or status file"**
- **Found during:** Task 1.
- **Issue:** the plan's posture-bullet sentence spoke of "a temporary file"; 131-12's `mark_complete` refuses on any of the three leftover names, including the segment-status files.
- **Fix:** "a temporary or status file from that transfer". The plan's required phrase "empty temporary file" is kept.
- **Cost if wrong:** none; the wording is broader than the plan's and matches the code.

Otherwise the plan was executed as written.

## Known Stubs

None.

## Threat Flags

None. Documentation and a planning file only; no source file changed.

## Commits

- e83c1e66 docs(131-16): state the accepted pruning risks and the single-file temporary-file rule in SECURITY.md
- 46111595 docs(131-16): gap-closure gate results and verification-map rows

## Self-Check: PASSED

- FOUND: SECURITY.md, 131-VALIDATION.md, 131-16-SUMMARY.md
- FOUND: e83c1e66, 46111595 (this plan) and all 13 RED/GREEN commits named in the RED evidence table
