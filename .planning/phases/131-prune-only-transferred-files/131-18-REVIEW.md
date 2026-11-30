---
phase: 131-prune-only-transferred-files
plan: 131-18
reviewed: 2026-11-30T00:00:00Z
depth: standard
diff_base: adcbd5682be718405e7de7c3a224b5886bbc880b
files_reviewed: 4
files_reviewed_list:
  - src/python/controller/transfer_ownership.py
  - src/python/tests/unittests/test_controller/test_transfer_ownership.py
  - src/python/tests/unittests/test_controller/test_prune_ownership.py
  - src/python/tests/unittests/test_controller/test_prune_ownership_gates.py
findings:
  critical: 0
  warning: 0
  info: 3
  total: 3
status: issues_found
---

# Phase 131 (plan 131-18): Code Review Report

**Reviewed:** 2026-11-30
**Depth:** standard
**Files Reviewed:** 4
**Status:** issues_found

## Summary

This review covers the gap-closure diff `adcbd568..HEAD -- src/`: the bounded folder walk `_probe_folder`, which never follows links and opens each folder relative to its parent's descriptor; the `exhausted_is_empty` switch on `_destination_is_empty`; reconcile step 1 now running for directory records the model shows at size 0; and the unit, scenario and real-builder tests. The three test modules pass locally (377 passed, 164 subtests) and `ruff check` is clean.

I checked these areas directly and found no defect:

- **Descriptor lifetime.** `os.scandir(fd)` duplicates the descriptor and closes the duplicate when its `with` block exits, including on the early `return stop` and `return _PROBE_CONTENT`. Each `sub_fd` is closed on the normal path and through `_close_after_error` on any `BaseException`. `root_fd` is handled the same way. The listing is closed before the walk goes deeper, so it holds at most one descriptor per level plus one short-lived duplicate. If `os.open` of a sub-folder fails, the caller's frame closes the parent's descriptor.
- **Symlinks and TOCTOU.** If the root is swapped for a link between the `lstat` and the open, `O_NOFOLLOW` refuses it. A sub-folder swapped for a link fails its `dir_fd` and `O_NOFOLLOW` open with ELOOP or ENOTDIR, and the OSError means "not empty" for both callers. If an entry disappears between the listing and `entry.stat`, the resulting FileNotFoundError also means "not empty". No path below the release folder is built from strings.
- **Who reads "exhausted" which way.** `claim` uses the default `exhausted_is_empty=False`, so it returns RESUMED or UNOWNED and never FRESH on a folder it could not walk to the end. Reconcile step 1 and `void_abandoned_at_startup` pass `True`, which voids the claim; voiding only removes delete permission. A probe error returns False for every caller.
- **Fail-safe invariant.** The one place this diff makes the code more permissive is a FRESH claim over a folder holding only empty sub-folders and empty lftp leftover files. Empty folders were never entries in `_scan_disk` before this change either. An empty leftover that is still on disk shows up as an unowned file in `content_reason` and blocks the prune. I found no new path that deletes unowned content. The completion-authority gap (D-30) is excluded by instruction.
- **Reconcile widening.** Moving from `local_size == 0 and not is_dir` to `local_size == 0` only adds disk probes for directory records. The disk answer still decides, and `idle` still requires lftp status, no in-flight entry, a successful local scan and the downloads folder present.

What remains is accuracy of the docstring and the logs, plus one gap in test coverage.

## Narrative Findings (AI reviewer)

## Info

### IN-01: The docstring promises that content in a folder's own listing is always seen, but the entry budget can stop the walk mid-listing

**File:** `src/python/controller/transfer_ownership.py:267-268` (code at `:286-289`); test `src/python/tests/unittests/test_controller/test_transfer_ownership.py` (`test_reconcile_empty_folder_over_limit_content_seen_kept`)
**Issue:** The docstring says "Each folder's whole listing is judged before the walk goes deeper, so content in a folder's own listing is always seen." That holds for the depth limit only. The entry budget is checked per entry inside the listing loop. A folder whose first 1,000 entries are empty sub-folders or empty leftovers, followed by a file with bytes in the same listing, returns `stop` before that file is read, and the answer is `_PROBE_EXHAUSTED`. At startup (`void_abandoned_at_startup`), which has no model-size gate, that claim is voided. The direction is safe and matches the plan's accepted cost. The docstring is still wrong, and the test that carries the same promise (`..._over_limit_content_seen_kept`) covers only the depth limit, so a reader may trust a guarantee the code does not give.
**Fix:** Limit the sentence to depth: "content in a folder's own listing is always seen before the depth limit applies; the entry budget can stop inside a listing." Optionally add a unit case with `_entry_limit(3)`, three empty sub-folders and then a file with bytes, asserting EXHAUSTED: voided by reconcile and startup, UNOWNED for claim. Listing order is filesystem-dependent, so assert on a folder where every entry before the file is empty, or skip the ordering assertion.

### IN-02: A fresh claim refused because the walk ran out of budget is logged to the user as "continues content", and the real cause appears only at DEBUG

**File:** `src/python/controller/transfer_ownership.py:324-327` and `:479-484`
**Issue:** When `claim` gets `_PROBE_EXHAUSTED` on a folder that holds only empty folders or empty leftovers, the only INFO line is "Transfer of 'X' continues content that has no SeedSyncarr ownership record; it will not be pruned automatically". The reason (the walk hit the entry or depth limit) is logged at DEBUG, and the message says "content" about a folder in which nothing with bytes was seen. The release will never be pruned, and the NAS logs give the owner no way to see why. Also, `limit_hit = limit_hit or ...` keeps only the first limit reached, so when the depth limit was hit earlier and the entry budget is what actually stopped the walk, the DEBUG line names "depth".
**Fix:** In `_destination_is_empty`, when the answer is `_PROBE_EXHAUSTED` and `exhausted_is_empty` is False, log once through `_log_changed(name, "claim", ...)` at INFO, for example: "Local folder 'X' is too large or too deep to check that it holds nothing; it will not be pruned automatically". When the entry budget stops the walk, record that limit instead of the first one hit, so the DEBUG line names the limit that ended the walk.

### IN-03: Probe-error WARNINGs from the idle check are not deduplicated, and directory records can now produce them

**File:** `src/python/controller/transfer_ownership.py:370-374` (now reachable from `:1179-1180`)
**Issue:** Reconcile step 1 now probes directory records the model shows at size 0, and the probe now goes deeper than the first listing, so a sub-folder that cannot be opened (EACCES, for example a folder created by another container user) raises an error where the old code answered "not empty" without opening anything. `_destination_is_empty` logs straight to `self.logger.warning` rather than through `_log_changed`, so every reconcile cycle in which the claim is idle produces another identical "Could not inspect the local destination ... treating it as not empty" WARNING. In practice the local scanner would usually fail on the same folder and set `local_scan_ok=False`, which stops the probe. That limits how often this happens but does not rule it out. Single-file records already behaved this way.
**Fix:** Route the warning through `self._log_changed(name, "probe", text, level="warning")` so repeats drop to DEBUG, the same way the claim messages are deduplicated.

## Set aside (needs ruling)

None. The plan accepts the cost that a stopped folder transfer whose first 1,000 entries, or first 32 levels, are all empty loses its claim. The completion-authority gap (D-30) is excluded by instruction. Neither is reported here.

---

_Reviewed: 2026-11-30_
_Reviewer: Claude (bm-code-reviewer)_
_Depth: standard_
