# GSD Debug Knowledge Base

Resolved debug sessions. Used by `bm-debugger` to surface known-pattern hypotheses at the start of new investigations.

---

## redownload-extract-ci-timeout — every staged download published ~10s late; two-download integration test exceeded its 20s timeout
- **Date:** 2026-12-02
- **Error patterns:** Timeout, pytest-timeout, 20s marker, test_command_redownload_after_deleting_extracted_file, QueueFeederThread idle, MPLoggerListener sleeping, no exception, download tests 4s to 14s, 10s silent gap, staged publish, retry spacing, _RECHECK_SECONDS, remote_ok, WAITING, Linux CI only
- **Root cause:** StagedPublisher._publish_reserved noted the time of an unsuccessful check (arming the 10s re-check spacing) when the only thing missing was a seedbox scan newer than the moment lftp released the transfer (evidence.remote_ok false). That is true on nearly every first attempt, so every finished transfer was moved into the downloads folder up to 10s late. No hang: the test passed in 24.7s with the timeout disabled.
- **Fix:** The remote_ok-false branch returns WAITING without noting the time (it walks nothing on disk). All other branches keep the spacing. Unit test test_remote_not_ok_does_not_arm_retry_spacing; deviation note 4 in 131.1-12-SUMMARY.md. Commits be1a919c, 84efb584. Confirmed by PR #160 CI run 47001500035.
- **Files changed:** src/python/controller/staged_publish.py, src/python/tests/unittests/test_controller/test_staged_publish.py, .planning/phases/131.1-staging-based-transfer-ownership/131.1-12-SUMMARY.md
- **Diagnostic tip:** A pytest-timeout dump with only idle threads is a time-budget overrun until proven otherwise; compare per-test durations between the passing and failing CI runs, and rerun with `-p no:timeout`.
---

