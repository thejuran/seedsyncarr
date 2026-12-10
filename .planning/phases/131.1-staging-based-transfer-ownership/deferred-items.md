# Deferred items: Phase 131.1

## Found during 131.1-15

- **`ModelBuilder.set_extracted_files` never invalidates the cache after the first call** (`src/python/controller/model_builder.py:113`). The controller passes the same `persist.extracted_file_names` set object every time. The builder stores the reference and compares the new value with the old one, which is that same object, so the comparison is always equal and the cached model is not rebuilt. A release added to the extracted list therefore stays DOWNLOADED in the model until some other input changes. This predates the phase and is unrelated to staging. It was seen in a controller-level test, where a published release stayed DOWNLOADED after its extraction result was applied. Pruning was not affected. Suggested fix: compare against a copy, or always invalidate when called from the extraction path.

## Backlog candidates from gap-closure planning (owner ruling D-56, 2026-12-01)

- **Contain lftp pathname writes when the staging root disappears mid-transfer (limit (d), accepted under D-56; deeper fix deferred).** lftp writes by path name. If the share holding the downloads folder goes away while an lftp job is running, or between SeedSyncarr's last check of the record folder and lftp's first write, lftp can itself create `.seedsyncarr-transferring` and the record folder in the empty folder standing in for the share. SeedSyncarr creates nothing there (plans 131.1-29 and 131.1-30), but once a staging root exists in the stand-in, a record whose own folder is absent can be ended at the next restart or on a non-empty downloads listing. What is lost is records and resume points, not files. The owner accepted this as a known limit (it requires the share to drop in the middle of a transfer). A deeper fix would have to keep lftp from creating the staging path by name, or make SeedSyncarr tell a staging root it made from one lftp made. Not scoped, not scheduled; candidate for the backlog.

## Backlog from the gap-closure review (owner ruling, 2026-12-01)

The owner ruled at `/bm:plan-phase 131.1 --gaps` that only WR-01 is fixed before the 1.8.2 tag (plan 131.1-31). These two warnings from `131.1-REVIEW.md` go to the backlog:

- **WR-02: errors in the staged scan that are not OS errors still stop the service.** `staged_scanner.py` catches only `SystemScannerError` and `OSError` for each record folder. A `ValueError`/`OverflowError` from an out-of-range mtime, or a `UnicodeDecodeError` from a damaged `.lftp-pget-status`, escapes `scan()` and stops the service until a restart. This is unlikely, and the downloads-folder scanner has had the same exposure since before this phase. Fix: make the per-folder boundary total, because the data is only used for display. Correct the "never stops the service" docstring at the same time.
- **WR-03: on a second outage in the same run, the per-record "staging folder missing" lines are DEBUG only.** The `log_once` keys `staging-root-missing` and `staging_unavailable` are never cleared when the root comes back. Fix: clear those keys once `staging_root_missing()` is False again, as `ensure_staging_root` already does for its own key.
