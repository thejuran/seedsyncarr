---
phase: 131-prune-only-transferred-files
reviewed: 2026-11-30T00:00:00Z
depth: standard
files_reviewed: 12
files_reviewed_list:
  - src/python/controller/transfer_ownership.py
  - src/python/controller/model_pipeline.py
  - src/python/controller/controller.py
  - src/python/controller/command_processor.py
  - src/python/controller/extract/dispatch.py
  - src/python/controller/auto_queue.py
  - src/python/controller/file_operation_manager.py
  - src/python/controller/controller_persist.py
  - src/python/controller/extract/extract_process.py
  - src/python/controller/root_reservation.py
  - src/python/controller/webhook_manager.py
  - docs/CONFIGURATION.md
findings:
  critical: 0
  warning: 1
  info: 5
  total: 6
status: issues_found
---

# Phase 131: Code Review Report (gap-closure re-review)

**Reviewed:** 2026-11-30
**Depth:** standard
**Files Reviewed:** 12 production/doc files. The listed tests were read where needed to confirm behaviour.
**Status:** issues_found

## Summary

This review replaces the 2026-11-29 report. It focuses on the gap-closure diff `0116d54a..HEAD -- src/` (plans 131-12, 13, 14, 15 and 17): completion evidence in `model_pipeline.py`, the D-27 leftover rule in `transfer_ownership.py`, the worker catch-all in `extract/dispatch.py`, auto-extract retry in `auto_queue.py`, and refusal-log throttling in `file_operation_manager.py` / `controller.py`.

**Absolute invariant (no deletion of content SeedSyncarr does not own):** I found **no path that can cause a wrong deletion**. Only one gap change widens what SeedSyncarr may claim: `_destination_is_empty` now treats an empty regular leftover file as empty, so `claim()` returns FRESH in more cases. Everything written after such a claim is written by lftp. A leftover with bytes, a symlink or a special file still counts as content (`lstat`-based). Every other gap change only withholds completion, retires a claim, or retries an extraction, and all of these fail safe. Delete Local and the Timer paths are unchanged.

**Controller-loop crashes:** none found. The new code in the controller thread (`_note_scan_health`, `_update_release_marks`, AutoQueue callbacks, the `quiet` log switch) has no failure paths that are not handled. Extract worker exceptions are now contained. The extract *process* intake (`ExtractProcess.run_loop`) still lets non-`ExtractDispatchError` exceptions escape, but that brings the whole app down through `propagate_exception`. The app restarts and nothing gets stuck.

**Stuck prune/extract:** WR-02 and WR-03 are closed. The WR-01 fix brings in one new availability problem (WR-01 below). Pruning can be given up for good on every release when the remote scan interval is long compared with `delay_seconds × 24`.

Checks: 537 tests plus 143 subtests pass in the seven gap-relevant unit modules (`poetry run pytest`). `ruff check .` on `src/python` is clean. The convention checker (`gsd-tools verify conventions --check`) reported no findings.

### Status of prior findings

| Prior | Status | Evidence |
|-------|--------|----------|
| **WR-01** (completion recorded while lftp still transferring) | **Closed** | `model_pipeline.py:686-726`: `in_flight` is now computed **before** any `mark_complete`. Completion is skipped when status is unavailable or the root is in flight. On top of that, a per-root release mark (`_update_release_marks`, l.584) is set at `_clock_high`, which is at or after this cycle's lftp status poll. Completion then needs a remote scan and a local listing that both *started* after that mark (`_evidence_after_release`, l.569). The local evidence follows the model builder's semantics exactly: `set_local_files` replaces the listing, and `set_active_files` overwrites the entries for its roots (`model_builder.py:42-52`). That is mirrored by `_active_scan_started` being cleared on a local result and set per root on an active result. `note_transfer_submitted` (wired at `controller.py:417`, called only after a real `lftp_manager.queue`, `command_processor.py:279-280`) drops the mark, so a job that starts and ends between polls cannot be sealed from a pre-submission listing. Commands run before `update_model` on the same thread (`controller.py:485-486`), so there is no ordering race. Side effect: see the new WR-01. |
| **WR-02** (crashed extract worker leaves request open forever) | **Closed** | `dispatch.py:301-303` catches `Exception` and marks the task failed. The listener block after `finally` then always sends `extract_failed` + `extract_request_closed` for a failed task. The inner `except Exception` (l.282) discards staging output before re-raising. `__discard_staged_output` checks containment before `rmtree`, and anything it raises (for example from `__list_staged_output`) is caught by the outer handler. `__remove_task_staging` swallows `OSError`. The "stale waiter" backstop the prior review suggested was not implemented. It is no longer needed for the worker-thread case. |
| **WR-03** (refused auto-extract lost forever) | **Closed** | `auto_queue.py:427-489, 498-540`: each auto EXTRACT carries `_AutoExtractCallback`. A 409/503 refusal puts the name in `__extract_retry`, and it is re-sent with exponential backoff (5 s up to 300 s) while the item still passes `extract_accept` and the patterns. Any other refusal, acceptance, or the item leaving the model or the DOWNLOADED state forgets it. Callbacks run in `Controller.__process_commands`, which runs on the same thread as `AutoQueue.process` (`controller_job.py:36-37`), so the claim that no lock is needed holds. `__filter_candidates` de-duplicates by name. Repeat refusals are logged at DEBUG through `Command.quiet` (`controller.py:1807-1812`). |
| **SA-01** (stopped single-file transfer with `.lftp` temp + hand-placed final becomes prunable) | **Closed per D-27** | `mark_complete` refuses a single-file record while any leftover (`X.lftp`, `X.lftp.lftp-pget-status`, `X.lftp-pget-status`) exists, whatever its size (`transfer_ownership.py:503-524`). Reconcile step 1b (l.1065-1078) retires the claim after two consecutive checks that show final + leftover with lftp status available and no job. The strikes dict is rebuilt on every reconcile, so a cycle without status breaks the run. Step 1 (l.1045) now also voids an empty-temp-only destination (scanner `local_size == 0`, file records only, judged by the record's own `is_dir`). `mark_complete` runs before `reconcile` in each cycle but cannot seal while the leftover is present, so the retire always wins. The remaining window (someone deletes the leftover and places a copy between two checks) is documented in SECURITY.md residual 1. The stray-status-file cost is residual 6, and the owner accepted it in D-27. |
| SA-02, SA-03 | Accepted by owner (D-27 note) | Documented as SECURITY.md residual 6 and residual 1 (fourth case). Not re-raised. |
| IN-01..IN-04 | Still open | Not in gap scope. Carried forward below as IN-02..IN-05. |

## Narrative Findings (AI reviewer)

## Warnings

### WR-01: The completion-evidence wait now depends on the remote scan interval, but the prune retry budget is a fixed 24 × `delay_seconds`, so some configurations give up pruning on most releases

**File:** `src/python/controller/model_pipeline.py:569-582,718-722`; `src/python/controller/controller.py:1426-1446` (`_AUTO_DELETE_MAX_REARMS = 24`, `controller.py:38`); `docs/CONFIGURATION.md:111,171`
**Issue:** Before this gap closure, a record was sealed in the first cycle the model showed DOWNLOADED, which took roughly one local scan interval (10 s by default). Now it also needs a **remote** scan that *started* after the release mark. That takes up to `interval_ms_remote_scan` + the remote scan's duration, plus the cycle in which the mark is set (a scan arriving in that cycle never counts, because the mark is raised to "now" first). While the record is incomplete, the Timer path gets `REASON_INCOMPLETE` (a transient reason) and spends one of its 24 re-arms each `delay_seconds` (`controller.py:1741-1746` → `__defer_auto_delete`). When they run out, the root gets the "Auto-delete given up" warning. Only a new import webhook re-arms it, and for an imported release none comes. The extraction-waiter parking does not apply to this reason.

The budget therefore runs out whenever `interval_ms_remote_scan / 1000 + remote scan duration` is larger than about `24 × delay_seconds`, counted from the import webhook. Sonarr/Radarr often import as soon as the final file names appear, before or right at lftp release. With defaults (30 s vs 24 min) this is fine. With an ordinary user choice it is not. For example, `interval_ms_remote_scan = 300000` (5-minute seedbox scans to reduce load) with `delay_seconds = 10` gives a 4-minute budget against a wait of 5 minutes or more. Pruning is then given up for nearly every release and the local copies pile up. Nothing is deleted wrongly, but the feature stops working and only per-release warnings show it. SECURITY.md residual 6 mentions that retries "can also run out when seeing the transfer as finished takes longer than usual". This case is not unusual: it is systematic and set by configuration, and neither `delay_seconds` nor `interval_ms_remote_scan` in CONFIGURATION.md says anything about the coupling.
**Fix:** Recommended: do not spend the budget while completion is only waiting for fresh scan evidence. Park the root the same way extraction waiters are parked, and resume it when the record is sealed. `_apply_ownership_observations` already knows the moment (`completed = True`). Have it notify the controller, which reschedules parked roots, just as `__resume_extraction_blocked_auto_deletes` does:
```python
# model_pipeline._apply_ownership_observations
if self._ownership.mark_complete(name, rel_paths):
    completed = True
    self._release_marks.pop(name, None)
    sealed.append(name)
...
if sealed and self._on_records_sealed is not None:
    self._on_records_sealed(sealed)   # Controller re-arms roots parked on REASON_INCOMPLETE
```
In `__defer_auto_delete`, park instead of giving up when the last reason is `"ownership not verifiable yet: " + REASON_INCOMPLETE` and the record is incomplete (bounded by the same `_AUTO_DELETE_MAX_EXTRACTION_WAITERS` cap). At minimum, document in CONFIGURATION.md (`delay_seconds` and `interval_ms_remote_scan`) that `24 × delay_seconds` must be well above the remote scan interval, and add "transfer not yet verified complete" to the listed deferral reasons. Also log a WARNING (not DEBUG, `model_pipeline.py:719`) the first time a root's completion has waited longer than one remote interval.

## Info

### IN-01: The refusal-log memo in FileOperationManager never forgets items that leave without being accepted

**File:** `src/python/controller/file_operation_manager.py:126-131,318-336`
**Issue:** `__extract_refusal_logged` shrinks only when the same name is later accepted (l.332), or on `stop()`. A name refused while the table was full that then leaves the model (deleted or pruned before it was ever accepted) stays in the set for the life of the process. After enough such names (1000, across several table-full episodes over a long uptime), `__extract_refusal_overflow` can no longer reset (l.333). The first refusal of every new item is then logged only at DEBUG, and the one aggregate WARNING may be months old. Logging only; AutoQueue still writes its own INFO line.
**Fix:** Discard the name when it leaves the model (for example from the same lifecycle-reset hook the pipeline already calls), or clear the set whenever the open table drops below the cap.

### IN-02 (carried, prior IN-01): Unused ownership query API

**File:** `src/python/controller/transfer_ownership.py:408-415`, `src/python/controller/controller_persist.py:385`
**Issue:** `has_record`, `is_complete` and `ownership_roots` still have no production callers. Dead public API on a safety boundary invites the wrong check later.
**Fix:** Remove them, or mark them test-only.

### IN-03 (carried, prior IN-02): Ownership validation rules duplicated across modules

**File:** `src/python/controller/transfer_ownership.py:87,146`, `src/python/controller/controller_persist.py:151-185`
**Issue:** `_is_int` and the relative-path rule (`_clean_rel` vs `_valid_ownership_entry`) are still written twice. If they drift, an accepted entry can be dropped on reload.
**Fix:** Share one helper.

### IN-04 (carried, prior IN-03): Dry-run verdict skips the lifecycle and extraction guards

**File:** `src/python/controller/controller.py:1638-1647`
**Issue:** This is unchanged, but the gap closure makes it more visible. Because completion now waits for fresh remote evidence, a dry-run firing shortly after import usually logs a terminal-looking skip for "transfer not verified complete", where a real run would defer. Users previewing pruning in dry-run see "would not delete" for releases that a real run would prune.
**Fix:** When `content_reason` returns a reason in `TRANSIENT_REASONS`, log "DRY-RUN: would wait: <reason>" and defer, instead of `log_skip` + clear.

### IN-05 (carried, prior IN-04): Abandoned-claim voiding treats an empty (possibly unmounted) downloads folder as evidence

**File:** `src/python/controller/transfer_ownership.py:962-965,1045-1055,1135-1160`
**Issue:** `_local_folder_present` only checks `isdir` of the mount point. With a late-mounting share at startup, interrupted transfers of SeedSyncarr's own are voided and lose eligibility. Fail-safe. Step 1's new `local_size == 0` allowance does not change this.
**Fix:** Require `local_listing_nonempty` (as D-18 does) before voiding, or document it.

## Set aside (needs ruling)

### SA-01: Wall-clock evidence makes any backward clock step stall all completions for the size of the step

**Where:** `src/python/controller/model_pipeline.py:103-110,540,557-567`; scanner stamps at `src/python/controller/scan/scanner_process.py:86`
**Why excluded:** SECURITY.md residual 6 already accepts that retries can run out "around a daylight-saving clock change", and the code comment accepts clock steps. Under the review instructions this is an accepted risk, not a finding.
**Effect if left as is:** `_clock_high` only ever rises. After a fall-back or an NTP backward correction of D, every completion waits about D, silently (the wait is logged at DEBUG), and releases imported during that time are given up (see WR-01). The cause is naive local `datetime.now()` on both sides. `time.monotonic()` uses CLOCK_MONOTONIC on Linux, which all processes on the host share. Stamping scans with it (or using UTC epoch values) would remove the DST case completely at low cost.
**Needs:** Owner ruling: keep it as an accepted residual, or take the small change to monotonic stamps and drop the DST sentence from residual 6.

---

_Reviewed: 2026-11-30_
_Reviewer: Claude (bm-code-reviewer)_
_Depth: standard_
