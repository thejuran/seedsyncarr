---
status: resolved
trigger: "test_command_redownload_after_deleting_extracted_file times out on Linux CI for PR #160 (runs 46802217214, 46802243432); passes on PR #159 at 15bda916"
created: 2026-12-02
updated: 2026-12-02
---

# Debug: redownload-extract-ci-timeout

## Symptoms

- **Expected:** `tests/integration/test_controller/test_controller.py::TestController::test_command_redownload_after_deleting_extracted_file` passes in the Linux CI "Python unit tests" job (as it does on PR #159 at commit 15bda916).
- **Actual:** Test hits the pytest-timeout limit (60s, method=signal) on PR #160 branch `gsd/phase-131.1-staging-based-transfer-ownership`. All other 3479 tests pass.
- **Error:** `+++ Timeout +++` — dumped thread stacks show only idle `QueueFeederThread`s (multiprocessing/queues.py `_feed` → `nwait()`) and `MPLoggerListener` sleeping in `src/common/multiprocessing_logger.py:134`. No exception — the test is waiting for a condition that never arrives (likely a model/status transition after redownload).
- **Timeline:** Fails deterministically in 2 of 2 runs: 46802217214 (head 246e77b7) and 46802243432 (head 5ee017fa). Passes on PR #159 at 15bda916. Diff 15bda916..HEAD touches 71 files under src/python (~19k insertions, 75 commits) — phase 131.1 "staging-based transfer ownership" (prune ownership, extract dispatch staging, etc.).
- **Reproduction:** CI Python unit tests job (dockerized, Linux). Locally on macOS this integration module is in the known-excluded set (spawn, no sshd/lftp) — see memory `project_macos_local_test_exclusions`; reproduction likely requires the CI Docker test image (`seedsyncarr_test_python`) or reasoning from code + logs.
- **Logs:** `gh run view 46802217214 --log-failed` (timeout dump around log line 673-761).

## Current Focus

hypothesis: CONFIRMED - the first publish attempt after lftp lets go always fails the "seedbox scan newer than the release moment" check (staged_publish.py:797-798), and that failure arms the 10s re-check wait (_RECHECK_SECONDS), so every finished transfer is moved into the downloads folder up to 10s later than the evidence allows. The test does two downloads (2 x ~10.3s) and exceeds its @pytest.mark.timeout(20).
test: done (see Evidence)
expecting: n/a
next_action: none - resolved. Confirmed fixed by PR #160 CI run 47001500035 (head 84efb584): all jobs green.

reasoning_checkpoint:
  hypothesis: "The remote_ok=false early return in _publish_reserved calls _unsuccessful(), which stamps _last_unsuccessful; the fresh seedbox scan arrives ~0.5s later but try_publish step 5 blocks every attempt for 10s. Each download costs ~10s extra; the test has two downloads and a 20s budget."
  confirming_evidence:
    - "Linux Docker run with temporary instrumentation: first unsuccessful check comes from the remote_ok branch 0.2s after queueing; evidence fully ready 0.47s later; publication happens 10.06s after the failed check."
    - "Linux Docker: test fails at 20s as-is, passes in 24.67s with the timeout plugin disabled (final state DOWNLOADED, assertions hold)."
    - "Linux Docker experiment (reverted): not stamping the time on the remote_ok branch -> failing test passes in 6.13s, queue_file 13.98s -> 4.11s, all 200 staged_publish unit tests pass."
    - "CI timestamps: every download test 4s on PR #159 vs 13.5-14s on PR #160."
  falsification_test: "If the experiment had left the test at ~24s, or the instrumented log had shown the first failure coming from a disk-walk branch, the hypothesis would be wrong. Neither happened."
  fix_rationale: "The 10s spacing exists so a release is not walked on disk every cycle (plan 12 must-have). The remote_ok branch walks nothing, so spacing it only delays publication."
  blind_spots: "Not run under real rar/amd64 (arm64 container with a placeholder rar shim; tests that extract .rar cannot be judged locally). Full suite not run with the experiment. Production-scale effect (30s seedbox scan interval) is inferred from code, not measured."

## Evidence

- timestamp: 2026-12-02
  checked: CI log timestamps for run 46802217214 (failing) vs 46803611309 (PR #159 @ 15bda916, passing)
  found: The failing test was killed ~21s after it started, not 60s. It carries @pytest.mark.timeout(20). The symptom line "60s" was the global default; the per-test marker is 20s.
  implication: The thread dump shows an idle main loop being interrupted, not necessarily a deadlock.

- timestamp: 2026-12-02
  checked: Per-test durations in both CI runs
  found: Every test that queues a remote download and waits for DOWNLOADED takes ~13.5-14s on PR #160 vs ~4s on PR #159 (queue_file 4.0s -> 13.6s; extract_after_downloading_* 4.1s -> 14.1s). Tests with no download are unchanged (~3s). The failing test took 4.6s on #159 and performs TWO downloads.
  implication: A ~10s per-download delay was introduced in 131.1. Two downloads = >20s = timeout. The other download tests pass only because 13.5s < 20s.

- timestamp: 2026-12-02
  checked: git diff 15bda916..HEAD on the test module
  found: The failing test body is unchanged apart from using __new_controller() (adds persist_callback + strict_persist_callback). Its wait conditions are identical.
  implication: The slowdown is in production code paths (staging transfer -> publish into local folder), not in a changed test wait.

- timestamp: 2026-12-02
  checked: Linux Docker repro (seedsyncarr/test/python image, arm64, source bind-mounted, placeholder rar shim mounted at /usr/local/bin/rar because the module is skipped without rar on arm64) of test_command_queue_file
  found: 13.98s. Log shows a 10.06s silent gap between the queue command and "Transfer of 'rc' verified complete".
  implication: Reproduces the CI slowdown locally on Linux.

- timestamp: 2026-12-02
  checked: Same run with temporary logging in StagedPublisher (reverted afterwards)
  found: First unsuccessful full check comes from `if not evidence.remote_ok` (staged_publish.py:797-798) 0.2s after queueing. 0.47s later the evidence is fully ready but the retry spacing (try_publish step 5, _RECHECK_SECONDS = 10.0) returns WAITING until 10s have passed.
  implication: The wait is the retry spacing armed by a check that did no disk work. It is spec-compliant: 131.1-12-PLAN.md says "Steps 7 to 13 returning WAITING or HELD record the time for step 5" and step 8 is the remote_ok check.

- timestamp: 2026-12-02
  checked: Failing test in Linux Docker, as-is and with -p no:timeout
  found: As-is: fails at 21.5s (timeout 20). No timeout: PASSES in 24.67s; two publish waits of 10.3s and 10.2s.
  implication: No hang and no wrong final state. Purely a time budget overrun caused by the per-download delay.

- timestamp: 2026-12-02
  checked: Experiment (reverted): remote_ok=false returns WAITING without stamping the time; ran failing test + queue_file + queue_directory + test_staged_publish.py in Linux Docker
  found: failing test passes in 6.13s; queue_file 4.11s; queue_directory 3.59s; 200 unit tests pass. One failure, test_command_extract_after_downloading_remote_file, is an artifact of the placeholder rar shim (fails identically on unmodified code locally; passes in CI with real rar).
  implication: Option A removes the delay and breaks no existing publisher unit test.

- timestamp: 2026-12-02
  checked: RED - new unit test test_remote_not_ok_does_not_arm_retry_spacing against unmodified staged_publish.py, Linux Docker
  found: 1 failed ('published' != 'waiting'), 197 passed
  implication: The test reproduces the bug at unit level.

- timestamp: 2026-12-02
  checked: GREEN - after the fix (be1a919c), test_staged_publish.py + whole tests/integration/test_controller/test_controller.py in Linux Docker (arm64, placeholder rar)
  found: 238 passed, 1 skipped, 3 failed. Target test passes in 5.64s. The 3 failures (extract_after_downloading_remote_file, extract_local_directory, reextract_after_extracting_remote_file) all extract a .rar; a baseline run on unmodified production code fails the same 3 at the same lines (1371, 1527 timeout, 1600) plus the target test (20.70s timeout).
  implication: Fix removes the timeout; the 3 rar tests cannot be judged locally and are UNVERIFIED (CI with real rar is the authority).

- timestamp: 2026-12-02
  checked: ruff check over src/python (ruff 0.15.9, macOS host)
  found: All checks passed
  implication: Lint gate clean locally.

- timestamp: 2026-12-02
  checked: Full Python suite in Linux Docker (arm64, placeholder rar) with the fix
  found: 3457 passed, 1 skipped, 7 failed, 18 errors. 3 failures + 18 errors need real rar (test_controller rar extracts; test_extract setUpClass `rar a` exits 2 under the placeholder). 4 failures in test_docker_image were my run omitting the compose bind mount of docker-image; rerun with that mount passes.
  implication: No failure attributable to the fix. rar-dependent tests remain UNVERIFIED locally.

- timestamp: 2026-12-02
  checked: PR #160 CI run 47001500035 (head 84efb584), read with gh run view
  found: conclusion success. Python unit tests, Lint (Python) and End-to-end tests on Docker Image (amd64) all succeeded.
  implication: Fix confirmed on amd64 with real rar; the locally unverified rar tests pass in CI.

## Eliminated

- hypothesis: The test deadlocks or waits for a state that never arrives after redownload
  evidence: Passes in 24.67s with the timeout plugin disabled; final state is DOWNLOADED
  timestamp: 2026-12-02

- hypothesis: The test's wait conditions were changed in 131.1
  evidence: git diff shows only the controller constructor helper changed in this test
  timestamp: 2026-12-02

## Resolution

root_cause: StagedPublisher._publish_reserved stamps the 10s re-check wait when the only thing missing is a seedbox scan newer than the moment lftp released the transfer (staged_publish.py:797-798). That is true on essentially every first attempt, so every finished transfer is published up to 10s late. test_command_redownload_after_deleting_extracted_file does two downloads under a 20s timeout marker and now needs ~24.7s.
fix: In StagedPublisher._publish_reserved the `if not evidence.remote_ok` branch returns WAITING without calling _unsuccessful (no re-check time noted). All other branches unchanged. New unit test test_remote_not_ok_does_not_arm_retry_spacing. Deviation note 4 in 131.1-12-SUMMARY.md. Commits be1a919c (fix + test), 84efb584 (docs). Not pushed.
verification: Linux Docker (arm64): unit test red before / green after; target integration test 20.70s timeout -> 5.64s pass; ruff clean. Confirmed by PR #160 CI run 47001500035 (head 84efb584, amd64, real rar): all jobs green. Still inferred only: production-scale timing with a 30s seedbox scan interval.
files_changed: [src/python/controller/staged_publish.py, src/python/tests/unittests/test_controller/test_staged_publish.py, .planning/phases/131.1-staging-based-transfer-ownership/131.1-12-SUMMARY.md]
