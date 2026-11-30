---
phase: 131-prune-only-transferred-files
reviewed: 2026-11-29T00:00:00Z
depth: standard
files_reviewed: 33
files_reviewed_list:
  - src/python/controller/transfer_ownership.py
  - src/python/controller/controller_persist.py
  - src/python/controller/controller.py
  - src/python/controller/command_processor.py
  - src/python/controller/model_pipeline.py
  - src/python/controller/file_operation_manager.py
  - src/python/controller/root_reservation.py
  - src/python/controller/webhook_manager.py
  - src/python/controller/extract/dispatch.py
  - src/python/controller/extract/extract_process.py
  - CHANGELOG.md
  - README.md
  - SECURITY.md
  - docs/CONFIGURATION.md
  - src/python/tests/integration/test_controller/test_controller.py
  - src/python/tests/unittests/test_controller/base.py
  - src/python/tests/unittests/test_controller/ownership_support.py
  - src/python/tests/unittests/test_controller/test_ownership_support.py
  - src/python/tests/unittests/test_controller/test_transfer_ownership.py
  - src/python/tests/unittests/test_controller/test_prune_ownership.py
  - src/python/tests/unittests/test_controller/test_prune_ownership_gates.py
  - src/python/tests/unittests/test_controller/test_controller_persist.py
  - src/python/tests/unittests/test_controller/test_controller.py
  - src/python/tests/unittests/test_controller/test_auto_delete.py
  - src/python/tests/unittests/test_controller/test_auto_delete_rearm.py
  - src/python/tests/unittests/test_controller/test_import_credit.py
  - src/python/tests/unittests/test_controller/test_import_ambiguity.py
  - src/python/tests/unittests/test_controller/test_file_operation_manager.py
  - src/python/tests/unittests/test_controller/test_root_reservation.py
  - src/python/tests/unittests/test_controller/test_webhook_manager.py
  - src/python/tests/unittests/test_controller/test_extract/test_dispatch.py
  - src/python/tests/unittests/test_controller/test_extract/test_dispatch_staging.py
  - src/python/tests/unittests/test_controller/test_extract/test_extract_process.py
findings:
  critical: 0
  warning: 3
  info: 4
  total: 7
status: issues_found
---

# Phase 131: Code Review Report

**Reviewed:** 2026-11-29
**Depth:** standard
**Files Reviewed:** 33
**Status:** issues_found

## Summary

I reviewed the phase diff (`050af3b1..HEAD`) for the ten production modules, the four docs and the listed tests, and checked it against the locked decisions D-01..D-26. The main focus was any path that could delete data that should not be deleted.

I found **no path that deletes unowned content**. Every way into deletion goes through the same checks: the auto-delete Timer, the webhook arm, arm-on-commit, and the parked-waiter resume. Each one needs a record (`record_reason`), and the content check (`content_reason`) runs under the root reservation and the model lock right before the commit. The content check fails closed on every error, on any missing or mistyped identity field, on symlinks and special files, and on walk errors. Only the claim at transfer start creates records. They are never rebuilt from name/size matches, imports or the legacy list. What gets deleted is still `local_path/root` via `delete_local`, never a path built from a record. Cross-root extraction races are covered: an open "outside" extraction makes every Timer defer, and a parked extraction is registered before any Timer can look. I traced the restart, re-grab (`not_before`, cleared import marks, epoch bump), save-failure and eviction paths, and all of them fail safe.

The three warnings are fail-safe defects in robustness and availability, not deletion bugs. One lets a record be marked complete while lftp is still writing, which leaves a SeedSyncarr transfer permanently unprunable. One lets a crashed extract worker stall all pruning until restart. One is a regression where an auto-extract can be dropped for good. 327 tests in the four core ownership/persist test modules pass locally (`poetry run pytest`).

## Narrative Findings (AI reviewer)

## Warnings

### WR-01: Completion can be recorded while lftp is still transferring the root (no in-flight exclusion)

**File:** `src/python/controller/model_pipeline.py:500-560`, `src/python/controller/model_pipeline.py:564-590`
**Issue:** `_collect_ownership_observations` picks any incomplete owned root whose model state is DOWNLOADED/EXTRACTED. `_apply_ownership_observations` then calls `mark_complete` (line 581) **before** it computes `in_flight` (line 588), and it never checks lftp's job list or `submitted_unobserved_file_names()`. This codebase already documents (XFER-02, the DEL-01 guard in `controller.py:1652-1662`) that the model can keep showing a stale DOWNLOADED state after a QUEUE until lftp status catches up.

Here is the concrete case. The user runs Delete Local (or a prune finishes) and the item is re-queued in a following cycle. `claim()` sees an empty disk and returns FRESH. The stale local scan still lists the old children as DOWNLOADED, so the same cycle's `mark_complete` stats the old `rel_paths`:
- Usually it fails and logs a misleading WARNING ("Could not verify the transferred files…").
- If every file in the stale listing is already back at its final name while lftp is still mirroring files the stale listing lacks (for example a release that grew on the seedbox), the record is marked complete with a subset of the files.

A complete record is never re-verified (D-22). The rest of lftp's files are then "unowned content" and become a **terminal** skip, so SeedSyncarr's own transfer stays unprunable for good (a PRUNE-07/D-16 regression). This is fail-safe: nothing is wrongly deleted.
**Fix:** Compute the in-flight set first and skip completion for anything lftp is still working on. Skip all completions when status is unavailable:
```python
if lftp_statuses is None:
    in_flight = None
else:
    in_flight = {status.name for status in lftp_statuses}
    in_flight.update(self._lftp_manager.submitted_unobserved_file_names())
completed = False
for name, rel_paths in candidates:
    if in_flight is None or name in in_flight:
        continue  # completion is only verified once lftp has let go of the root
    if self._ownership.mark_complete(name, rel_paths):
        completed = True
```
Add a regression test: FRESH claim, then a stale DOWNLOADED model with the root submitted-unobserved, then `mark_complete` is not called.

### WR-02: A crashed extract worker leaves its request open forever, and pruning stalls everywhere until restart

**File:** `src/python/controller/extract/dispatch.py:259-292`, `src/python/controller/extract/extract.py:49-61`, `src/python/controller/file_operation_manager.py:395-410`
**Issue:** The worker loop catches only `ExtractError`. `Extract.extract_archive` turns only `FileNotFoundError` and `PatoolError` into `ExtractError`. Any other `OSError` (for example `PermissionError` from `os.makedirs(out_dir_path)` on a NAS volume with wrong ownership) escapes `__worker`. The `finally` pops the task, but no listener is told, so neither `extract_completed` nor `extract_request_closed` is sent. The request number stays in `FileOperationManager.__extract_open` forever. If that request was an "outside" one (a single-file archive in SAME scope, or any extraction in OVERLAP/unknown scope), `is_extraction_pending()` returns True for **every** root. Every auto-delete then defers, uses its 24 re-arms, and is parked in `__auto_delete_extraction_waiters` with no end until the process restarts. The only log is the one-time "paused … rescheduled when the extraction ends" INFO, and the extraction never ends.

The worker dying is a pre-existing weakness. What this phase adds is that one crash now silently stops all pruning. This is fail-safe (nothing is deleted), but the feature stops working with no actionable signal.
**Fix:** In the worker, treat any unexpected exception as a failed task so the request is always closed:
```python
except ExtractError:
    self.logger.exception("Caught an extraction error")
    completed = False
except Exception:
    self.logger.exception("Unexpected error during extraction")
    completed = False
```
As a backstop, consider logging a WARNING when a parked waiter has been blocked for longer than some bound, naming the open extraction.

### WR-03: EXTRACT now returns 409/503 for auto-extract too, and auto-extract is edge-triggered, so the extraction is lost

**File:** `src/python/controller/command_processor.py:327-339`, `src/python/controller/auto_queue.py:375-421`
**Issue:** Before this phase `_handle_extract` had no reservation and no table limit. It now refuses with 409 when the root's reservation is held and with 503 when 1000 requests are open, whatever the command's origin. The class docstring says a held root is "skipped quietly for an AUTO one". But `AutoQueue` creates EXTRACT commands with no origin (`auto_queue.py:420`), and it creates them only on the transition into DOWNLOADED (`auto_queue.py:383-387`). A refused auto-extract is never retried. The release stays unextracted, so Sonarr/Radarr cannot import a rar-only release until the user extracts it by hand. The collision is rare (it needs the same root's reservation to be held at that moment, or a backlog of 1000), but when it happens it is permanent and only shows as a generic "Command failed" warning.
**Fix:** Either retry refused auto-extracts (keep them in AutoQueue's candidate list until a command succeeds), or have FileOperationManager park a request whose reservation is busy instead of refusing it, the same way it parks "outside" extractions. At minimum, mark auto-extract commands `origin=AUTO` and log a WARNING that says the release will not be extracted automatically.

## Info

### IN-01: Unused ownership query API

**File:** `src/python/controller/transfer_ownership.py:370-376`, `src/python/controller/controller_persist.py:385-388`
**Issue:** `TransferOwnership.has_record`, `TransferOwnership.is_complete` and `ControllerPersist.ownership_roots` have no production callers. Dead public API on a safety boundary invites a future caller to use the wrong check (for example `has_record` where `content_reason` is needed).
**Fix:** Remove them, or mark them test-only.

### IN-02: Ownership validation rules are duplicated across two modules, plus a duplicated docstring

**File:** `src/python/controller/transfer_ownership.py:86-88,145-149,388-418`, `src/python/controller/controller_persist.py:145-185`
**Issue:** `_is_int` and the relative-path rule (`_clean_rel` vs `_valid_ownership_entry`) are written twice. The store's rule and the class's rule must stay identical, otherwise an entry the class accepts could be dropped on reload, or the other way round. The `_identity_matches` docstring also says the D-23 policy twice in two paragraphs.
**Fix:** Have `TransferOwnership` call `ControllerPersist._valid_ownership_entry` / `_is_int` (or move both into a shared helper). Remove the second docstring paragraph.

### IN-03: Dry-run verdict skips the lifecycle and extraction guards, so it can disagree with a real run

**File:** `src/python/controller/controller.py:1627-1636`
**Issue:** Dry-run returns before the state guard, the submitted-unobserved guard and the extraction guard. During an extraction it can log a terminal "unowned content" skip for outputs that are not on the record yet (a real run would defer). For a complete root that a follow-up transfer is still writing, it can log "DRY-RUN: Would delete" (a real run would defer, then refuse). This is intended ("never defers"), but users rely on dry-run to preview real behaviour.
**Fix:** Run the same guards first. When one would defer, log "DRY-RUN: would wait: <reason>" instead of a content verdict.

### IN-04: Abandoned-claim voiding treats an empty (possibly unmounted) downloads folder as evidence

**File:** `src/python/controller/transfer_ownership.py:946-955,1012-1037`
**Issue:** D-21 says an empty listing cannot be told apart from an unmounted share, yet `void_abandoned_at_startup` and reconcile step 1 void every incomplete record whose destination is empty. That includes the case where the share is not mounted yet at container start, because `_local_folder_present` only checks `isdir` of the mount point. This is fail-safe, but SeedSyncarr's own interrupted transfers lose eligibility (PRUNE-07) after a restart with a late mount. Only an INFO "retired" line is logged.
**Fix:** Skip voiding when the downloads folder is completely empty (match the `local_listing_nonempty` condition used for D-18), or say so in the docs.

## Set aside (needs ruling)

### SA-01: A stopped single-file transfer that leaves a `.lftp` temp keeps its claim, so a hand-placed copy becomes prunable

**Where:** `src/python/controller/transfer_ownership.py:181-211,946-955`; `content_reason` for file roots at `transfer_ownership.py:764-768`
**Why excluded:** `_destination_is_empty` deliberately counts a leftover `name.lftp` / pget-status file as content, and that is pinned by `test_abandoned_claim_kept_with_lftp_temp_file`. SECURITY.md residual 1 covers "SeedSyncarr wrote part of a file … and a person or another tool finished the file". It does not clearly cover a 0-byte temp next to a separately hand-placed final file. For a file root, the prune check stats only the root path and ignores the leftover temp.
**Effect if left as is:** Queue a single file, stop it right away (a 0-byte `.lftp` is left), copy the file in by hand, an import arrives, and SeedSyncarr prunes the hand-placed copy. This is the D-20 regression scenario with a temp file left behind. Directory roots are protected, because the leftover temp inside the folder is unowned content.
**Needs:** Owner ruling: should a 0-byte temp count as "nothing it wrote is on disk" for D-20, or is this an accepted residual to state in SECURITY.md?

### SA-02: Completion depends only on the model reaching DOWNLOADED/EXTRACTED

**Where:** `src/python/controller/model_pipeline.py:500-530`
**Why excluded:** Whether the importer in this setup can move (not hardlink/copy) a child out before SeedSyncarr sees the root as DOWNLOADED depends on the deployment. The legacy list has an import-evidence commit for this race (incident 2026-10-09). Ownership completion has nothing equivalent.
**Effect if left as is:** If it happens, the record stays incomplete, the Timer defers on "transfer not verified complete" 24 times and gives up. Leftovers in the folder stay for good (fail-safe, eligibility loss).
**Needs:** Ruling: accept and document, or defer.

### SA-03: A claim made while the share is unmounted

**Where:** `src/python/controller/transfer_ownership.py:181-211`
**Why excluded:** This needs the share to change between unmounted and mounted while the app is running.
**Effect if left as is:** A FRESH claim against an empty mount point. If the real share is mounted later with a same-named pre-existing copy and the transfer is not voided first, completion records the foreign copy as owned.
**Needs:** Ruling: accept as a residual (add it to SECURITY.md residual 1) or defer.

### SA-04: Convention tool output

**Where:** `src/python/controller/controller.py:1`
**Why excluded:** `gsd-tools verify conventions` reported "file name casing is camel (controller)". That is a false positive: `controller.py` is already snake case, and this rule pack targets JS/TS. Not counted.
**Effect if left as is:** None.
**Needs:** None (tooling noise).

---

_Reviewed: 2026-11-29_
_Reviewer: Claude (bm-code-reviewer)_
_Depth: standard_
