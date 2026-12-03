---
phase: 131-prune-only-transferred-files
plan: 09
subsystem: controller-autodelete-tests
tags: [tests, integration, ownership, phase-gate, validation]
requires:
  - "131-07 ownership-gated pruning (record gate, content gate, retire on prune)"
  - "131-11 ownership seeding of the existing auto-delete tests"
  - "131-03 completion pass: mark_complete then persist_now in model_pipeline"
provides:
  - "Ownership assertions after real lftp transfers (file and directory) in tests/integration/test_controller/test_controller.py"
  - "Migration audit of the phase's test changes (results a to e below)"
  - "131-VALIDATION.md filled in and signed off (nyquist_compliant: true, status: complete)"
affects:
  - "Phase 131 verification: PR CI must run the two integration tests green before PRUNE-01 / PRUNE-07 are marked complete"
tech-stack:
  added: []
  patterns:
    - "Integration tests that need ownership pass a real persist callback writing ControllerPersist to a file in the test's work directory"
key-files:
  created:
    - .planning/phases/131-prune-only-transferred-files/131-09-SUMMARY.md
  modified:
    - src/python/tests/integration/test_controller/test_controller.py
    - src/python/tests/unittests/test_controller/test_auto_delete.py
    - .planning/phases/131-prune-only-transferred-files/131-VALIDATION.md
decisions:
  - "PRUNE-01 and PRUNE-07 stay unchecked in REQUIREMENTS.md until PR CI runs the two real-transfer tests green; locally they skip"
  - "PRUNE-05 stays unchecked: its release-notes half is Phase 134"
  - "The one remaining 'not downloaded by SeedSyncarr' hit is a historical quote in a test module docstring; left as is"
metrics:
  duration: "~45 min"
  completed: 2026-11-29
  tasks: 2
  files: 3
---

# Phase 131 Plan 09: Real-transfer ownership proof, migration audit and phase gate Summary

The two integration tests that run a real lftp transfer now check the ownership record afterwards. They wait for the record to be complete, then check four things: its file list, each file's on-disk identity, that `content_reason` is None, and that the record reloads unchanged from a real state file. These tests skip on macOS, so PR CI (Linux, amd64) is their authority. The audit of the phase's test changes found one gap, now fixed: an ownership-negative test that did not assert the ownership skip line. The local phase gate passes: full suite green, coverage 91.45 percent, whole-tree ruff clean, and every selector in the validation map selects at least one passing test.

## Task 1: Integration assertions (commit 6a0a16ec)

Two tests changed: `test_command_queue_file` ("rc") and `test_command_queue_directory` ("ra"). Each now builds its Controller with `persist_callback=lambda: self.controller_persist.to_file(persist_path)`, where `persist_path` is `work_dir/controller.persist`. After the existing Verify block, each test:

1. Calls `process()` until `ownership_get(name)` returns a record with `complete` set to True. The completion pass calls `mark_complete` and then `persist_now`, both inside the same `process()` call. The existing 20 s timeout bounds this loop. No sleep was added.
2. Checks that the `files` keys are exactly `{"rc"}` or `{"raa", "rab/raba", "rab/rabb"}`. For each file, the stored size, mtime_ns, ino and dev must equal `os.lstat` of the local file, and `run` must equal `ownership._run_id`.
3. Checks that `content_reason(name)` is None. This automates the old manual check "lftp leaves no stray artifacts": a leftover `.lftp` temp file or pget status file would be reported as unowned content.
4. Checks that the state file exists, and that `ControllerPersist.from_str(<file>).ownership_get(name)` equals the in-memory record.

The diff adds lines only inside these two tests, plus the changed `Controller(...)` call in each. Every other test in the module still builds the Controller without a callback.

**Local verification (observed):**
- `py_compile`: exit 0.
- `grep -c 'content_reason('`: 2. `grep -c 'persist_callback='`: 2.
- `uvx ruff@0.15.22 check src/python/`: "All checks passed!"
- `pytest ... -k "test_command_queue_file or test_command_queue_directory"`: "2 skipped". The skip reason is the class-level `skipIf` on the missing `rar` binary. sshd, the test account and lftp are also absent on this Mac.

**Not verified locally:** these two tests have never run. The CI Python test image (`src/docker/test/python/Dockerfile`, which installs rar on amd64, sshd and lftp) runs `pytest` over the whole tree. That PR CI run is the authority. The phase is not verified until it is green.

## Migration audit (Task 2)

`BASE` = 050af3b1 (`docs(state): begin phase 131 execution`), the parent of 3e7f3252, the first `(131-01)` commit.

| Check | Command | Result |
|-------|---------|--------|
| a. No test function removed | `git diff 050af3b1..HEAD -- src/python/tests \| grep -c '^-    def test_'` | **0** |
| b. Test helpers not reachable from production | `grep -rn 'seed_owned\|install_disk_mirror\|ownership_support' src/python --include='*.py' \| grep -v '/tests/' \| wc -l` | **0** |
| c. Old refusal gone | `grep -rn "not downloaded by SeedSyncarr" src/python \| wc -l` | **1**, see below |
| d. Removed assertions accounted for | removed lines in the six pre-existing modules | clean, see below |
| e. Classification by gate | see below | 1 finding, fixed |

**c. One hit, and it is not the old refusal.** The hit is the module docstring of `test_import_credit.py`, line 6. It quotes the 2026-10-09 Days of Hope incident log line "not downloaded by SeedSyncarr (no transfer evidence)". Plan 131-07 already reported this hit. Two other checks confirm the old refusal is gone:
- The removed Timer refusal: `grep -rn "Auto-delete refused" src/python --include='*.py'` finds only the prefix list in `_assert_no_gate_stopped`, which looks for its absence. Production code has 0 hits.
- The webhook-acceptance message that production still logs, which D-06/D-07 keep, is split over two source lines in `controller.py` (1033 to 1034), so this grep does not match it.

Rewording the quote of a historical incident would make it inaccurate, so the docstring was left unchanged. The plan expected 0.

**d. Removed lines in the six modules** (test_auto_delete, test_auto_delete_rearm, test_import_credit, test_import_ambiguity, test_controller_unit, unit test_controller), over the whole phase:
- `test_import_credit.py::test_credit_alone_never_deletes`: the WARNING assertion `"not downloaded by SeedSyncarr"`. This is the refusal-wording assertion that 131-07 named. It was replaced by an assertion on the ownership skip line.
- `test_import_credit.py`, the same test's docstring (2 lines): reworded to say the root has no ownership record.
- `test_auto_delete_rearm.py::test_no_download_evidence`: a comment on `self._fire("foreign.mkv")` was extended to read "…, no ownership record". The statement itself is unchanged. 131-07 added the skip-line assertion.
- `test_import_ambiguity.py::_add_root`: a docstring line was reflowed so a sentence about the ownership record could be added.
- test_auto_delete, test_controller_unit and test_controller: no removed lines.

Only one assertion was removed, and it is the refusal-wording assertion. The second refusal "assertion" that the plan expected never existed: 131-11 and 131-07 found that `test_no_download_evidence` did not assert the text, and an assertion was added there instead.

**e. Gate order.** It was confirmed by reading `__execute_auto_delete` (controller.py from line 1520):
1. stale epoch
2. shutdown at entry
3. feature switch
4. root reservation
5. item gone from the model (`get_file`)
6. **record gate** (`record_reason`)
7. dry-run, with its content check
8. state guard
9. submitted-unobserved guard
10. extraction-pending guard
11. pack and coverage guard
12. **content gate** (`content_reason`)
13. final-commit shutdown and stale re-check

Every test that asserts no deletion in the six modules was listed with an AST scan. Each one was checked as follows.

- **Ownership-negative tests (no record):**
  - `test_auto_delete_rearm::test_no_download_evidence`: asserts the "no SeedSyncarr ownership record" skip line.
  - `test_import_credit::test_credit_alone_never_deletes`: asserts the skip line.
  - `test_auto_delete::TestAutoDeleteDownloadedGate::test_execute_refuses_when_not_downloaded` (**finding**): it asserted only that `delete_local` was not called. It is the right test to be unowned, since its subject is an item without evidence, but it never showed that the ownership gate refused it. **Fix:** added an assertion on "Auto-delete skipped for 'iplayer': no SeedSyncarr ownership record; local copy left in place". The test passes (1 passed). No record was added. Commit 950448f5.
- **Owned, downstream safeguard, and holds its evidence:**
  - Dry-run tests: the "DRY-RUN: Would delete" line.
  - State guard tests: `_assert_deferred` "file is in state", or the rearm deferred lines.
  - Pack guard tests: `_assert_deferred("Pack.S01", …)`.
  - Coverage tests: the "partial import" line (including `test_pending_notice_discarded…` and `test_arm_on_commit…`).
  - Duplicate basename tests: `_assert_duplicate_skip_logged`.
  - bfs_limit: `imported_children` popped.
  - give-up tests: the given-up WARNING.
  - Submitted-unobserved tests: deferred lines, a later success, or given-up.
  - The two final-commit and mid-callback shutdown tests: `_assert_no_gate_stopped`.
  - `test_reservation_released_on_every_non_delete_timer_path` (class 2): its subject is the release of the reservation on each path, and it ends with a successful deletion on the same root.
- **Owned, upstream gate, exempt:**
  - `test_execute_disabled_skips_deletion`, `test_disabled_flip_during_timer_window_skips_delete`, `test_feature_disabled` and `test_webhook_import_no_schedule_when_disabled`: feature switch.
  - `test_execute_handles_model_error`, `test_execute_removes_from_pending_dict_even_on_error` and `test_file_gone_from_model`: item gone from the model.
  - `test_auto_delete_defers_while_queue_submission_holds_root`: held reservation. It already asserts the "root operation in progress" deferred line.
  - `test_a_entry_guard_no_delete_when_shutdown_set_before_invoke` and `test_fire_after_exit_is_noop`: shutdown at entry. The first already asserts that `imported_children` is not popped.
  - `test_timer_already_running_from_cancelled_lifecycle_neither_deletes_nor_rearms`: stale epoch. It already asserts no re-arm.
  - None of these tests has a `record_reason` spy. The plan accepts that for the silent gates, and none was added.
- **Matched by the scan but not no-deletion tests:** `test_queue_refused_while_auto_delete_holds_root`, `test_queue_stays_refused_…` and `test_manual_delete_local_keeps_root_reserved_…` assert that `lftp.queue` was not called while a deletion runs. Each of them does delete. `test_controller_unit::test_delete_local_rejected_while_submitted_unobserved` is a command path with auto-delete disabled (class 4).

No record was taken away from any test to make it pass.

## Phase gate outputs (observed, local macOS)

| Gate | Result |
|------|--------|
| 1. Quick command (controller unit tests, two exclusions) | `1346 passed, 63 warnings, 144 subtests passed in 68.25s` |
| 2. `tests/unittests/test_web/test_webhook_handler.py` (PRUNE-03, 401 before enqueue) | `33 passed` |
| 3. Full suite with the five exclusions plus `--cov --cov-report=term` | `2440 passed, 62 skipped, 333 subtests passed in 94.30s`; `TOTAL 8354 638 2528 186 91%`; "Required test coverage of 88.0% reached. Total coverage: 91.45%"; exit 0 |
| 3b. The plan's verify command (the same suite without `--cov`) | 1st run: `5 failed, 2435 passed`. The failing test names were not captured, because the output was tailed. 5 failures matches the known `test_app_process.py` multiprocessing flake. Re-run as instructed, not "fixed": `2440 passed, 62 skipped, 333 subtests passed in 90.88s` |
| 4. `uvx ruff@0.15.22 check src/python/` (whole tree, repo root) | `All checks passed!` (run after each commit) |
| 5. Selector check | every selector selects ≥ 1 test and exits 0 (below) |

**Selector check.** Every word in the plan's list was run, plus the extra words in the map rows (identity_mismatch_after_empty_listing, claim_save_generic_error, extract_reservation, extract_result_applied, and the seven `extract_blocked_resume_*` variants). Each was run against `test_prune_ownership.py test_prune_ownership_gates.py test_transfer_ownership.py` with `-k <word>`, and each selected at least one passing test. The files each word selects in are below (P = prune_ownership, G = gates, T = transfer_ownership):

| Word | Result | Files |
|------|--------|-------|
| restart | 10 passed | P6 G1 T3 |
| hand_placed | 12 passed | P, G, T |
| forged | 1 passed | G |
| no_import | 1 passed | G |
| legacy_upgrade | 2 passed | G, T |
| inflight_at_upgrade | 4 passed | P, G, T |
| upgrade_notice | 4 passed | P |
| skip_log_dedup | 9 passed | G, T |
| owned_pruned | 4 passed | G |
| resume | 25 passed | P, G, T |
| extracted | 42 passed | P, G, T |
| mixed_pack | 3 passed | G, T |
| extra_file | 9 passed | P, G, T |
| late_disk_file | 2 passed | G, T |
| metadata | 2 passed | G, T |
| retire | 33 passed | P, G, T |
| failed_scan | 14 passed | P, T |
| failed_scan_interval | 4 passed | P, T |
| local_gone | 9 passed | P, T |
| identity_mismatch | 5 passed | G, T |
| identity_device_policy | 5 passed | T |
| identity_run | 6 passed | T |
| eviction | 1 passed | G |
| regrab_old_import | 2 passed | P, G |
| never_creates | 7 passed | P, G, T |
| abandoned_claim | 24 passed | P, G, T |
| grown_release | 3 passed | P, G, T |
| identity_fail_closed | 4 passed | T |
| claim_save | 6 passed | P |
| claim_save_retry_after_fix | 1 passed | P |
| fresh_claim_time | 3 passed | P, T |
| stale_queued_import | 1 passed | G |
| import_during_submission | 1 passed | G |
| unowned_source | 12 passed | P, T |
| unowned_source_multipart | 3 passed | P, T |
| pending_extraction | 10 passed | P, T |
| pending_extraction_bounded | 3 passed | T |
| extract_race | 7 passed | P |
| extract_race_cross_root | 3 passed | P |
| extract_result_delay | 1 passed | G |
| extract_blocked_resume | 18 passed | P, G |
| extract_blocked_resume_model_extracting | 1 passed | P |
| extract_blocked_resume_mixed_reasons | 2 passed | P |
| completion_race | 4 passed | G, T |
| unchanged_model | 3 passed | P |
| real_persistence | 2 passed | G |
| real_model_builder | 1 passed | G |

Other modules:

| Module | Selector | Result |
|--------|----------|--------|
| `test_file_operation_manager.py` | status_before_result | 2 passed |
| | cross_root | 5 passed |
| | parked | 3 passed |
| | disjoint_folders | 2 passed |
| | uncertain_blocks | 1 passed |
| | samefile_alias | 1 passed |
| | samefile_ancestor | 2 passed |
| | extraction_pending | 26 passed |
| `test_extract/test_dispatch_staging.py` | request_outcome | 4 passed |
| | companion_volumes | 2 passed |
| | destination_escape | 5 passed |
| `test_root_reservation.py` | any_held | 4 passed |
| `test_controller_persist.py` | "rejects_invalid or malformed" | 3 passed |
| | "rejects_invalid or reject_invalid" | 2 passed |
| `test_transfer_ownership.py` | persist_now | 3 passed |
| | "completion_race or pending_extraction_kept_until_applied" | 5 passed |
| | whole module | 134 passed |
| `test_webhook_manager.py` | not_before | 7 passed |
| `test_ownership_support.py` | whole module | 8 passed |

Doc-check rows:
- CHANGELOG: `grep -cF` of the D-09 sentence prints 1.
- SECURITY.md and CONFIGURATION.md counts: 1, 1, 1, 0, 1, 0, as the row requires.

**131-VALIDATION.md** (commit 7c3624b1):
- Every map row has its full command and real file(s), and its status is ✅ green.
- Exception: the integration row is `⬜ pending (PR CI)`, because it has not run anywhere yet.
- The Wave 0 and sign-off lists are ticked.
- Frontmatter: `status: complete`, `nyquist_compliant: true`, `wave_0_complete: true`.
- The manual lftp-artifacts row now says it is automated in PR CI. The NAS mtime/inode stability row was added. The approval line names PR CI as the authority.
- `grep -c "nyquist_compliant: true"` prints 1. `grep -c "⬜ pending"` prints **2**, not "at most 1": the legend line plus the honest pending status of the integration row (see Deviations).

## What PR CI still has to confirm

- `tests/integration/test_controller/test_controller.py::test_command_queue_file` and `::test_command_queue_directory`, with the new ownership assertions (PRUNE-01 and PRUNE-07 against real lftp). They have never run.
- The five modules excluded locally:
  - `test_extract/test_extract_process.py`, which holds the real-process request-outcome tests of plan 131-06
  - `test_scan/test_scanner_process.py`
  - `test_ssh/test_sshcp.py`
  - `test_system/test_scanner.py`
  - `tests/integration/test_lftp`
- Coverage on Linux. Locally it is 91.45 percent with the exclusions.

## Requirements

REQUIREMENTS.md was not changed by this plan.
- **PRUNE-01 and PRUNE-07** stay unchecked. They are unit-proven (restart, real_persistence, real_model_builder, owned_pruned, resume, extracted), but this plan's proof of them is the real-transfer integration assertions, and those have only been compiled and skipped here. Mark both complete once PR CI runs the two tests green.
- **PRUNE-03** is already checked (131-07). The webhook handler 401 tests were re-run here: 33 passed.
- **PRUNE-05** stays unchecked. The app-log notice shipped in 131-04 and the CHANGELOG draft carries the D-09 text, but publishing the release notes is Phase 134.

## Deviations from Plan

### Auto-fixed Issues

**1. [Rule 2 - Test correctness] Ownership-negative test without the ownership skip-line assertion**
- **Found during:** Task 2, audit e
- **Issue:** `test_execute_refuses_when_not_downloaded` was unowned on purpose but asserted only "not deleted". It could pass at any gate.
- **Fix:** added an assertion on the INFO skip line that names the missing ownership record. No record was added.
- **Cost if wrong:** one assertion. If the skip-line wording changes, the test needs the new text.
- **Files modified:** src/python/tests/unittests/test_controller/test_auto_delete.py
- **Commit:** 950448f5

**2. [Rule 3 - Blocking, environment] pytest-cov missing from the local virtualenv**
- **Found during:** Task 2, gate 3
- **Issue:** `--cov` was "unrecognized". `pytest-cov` and `coverage` are declared dev dependencies (pyproject `[tool.poetry.group.dev.dependencies]`, poetry.lock), but they were not installed in the Poetry venv.
- **Fix:** checked first with `poetry install --with dev --no-root --dry-run` (0 updates, 0 removals), then ran `poetry install --with dev --no-root`. This installed only the lockfile-pinned packages. No package name was invented and pyproject/lock are unchanged. Phase 124 had the same environment fix.
- **Cost if wrong:** none for the repo. The venv now also has the locked dev tools.

**3. [Acceptance count] `⬜ pending` appears twice in 131-VALIDATION.md**
- The plan expects at most 1 (the legend). The integration row is honestly pending, because it has not run anywhere yet, and marking it green would claim a result nobody observed. Flip it to ✅ once PR CI is green.

**4. [Acceptance count] Audit c prints 1, not 0**
- The hit is a historical quote in a docstring, explained above. It is not code and not an assertion.

**5. Second test commit in this plan**
- The audit fix was committed as its own `test(131-09)` commit, so the expected order (`test(131-09)` … `docs(131-09)`) still holds.

## Assumption Drift (advisory)

- **Found during:** Task 1
- **Planned:** the integration module is skipped unless sshd, the `seedsyncarrtest` account, `testgroup` and lftp are present.
- **Actual:** the class-level `skipIf` checks only for the `rar` binary. setUp would fail on the missing `testgroup` group before sshd matters.
- **Why:** that is how the module was written earlier. CI installs rar on amd64 only, so on an ARM64 CI runner these tests would also skip.
- **Cost if wrong:** if PR CI ran on arm64, the new assertions would never execute. The `unittests-python` job runs on `ubuntu-latest` (amd64), so rar should be installed there. Check that the PR CI log shows these two tests as passed, not skipped.

## Known Stubs

None.

## Threat Flags

None. These are test and planning-document changes only.

## Commits

- 6a0a16ec test(131-09): assert ownership and prune eligibility after real transfers
- 950448f5 test(131-09): pin the ownership skip line in the unowned-root refusal test
- 7c3624b1 docs(131-09): record phase gate results in validation strategy

## Self-Check: PASSED

- FOUND: src/python/tests/integration/test_controller/test_controller.py (modified)
- FOUND: src/python/tests/unittests/test_controller/test_auto_delete.py (modified)
- FOUND: .planning/phases/131-prune-only-transferred-files/131-VALIDATION.md (modified)
- FOUND: commits 6a0a16ec, 950448f5, 7c3624b1 (`git log --oneline -4`)
- STATE.md, ROADMAP.md and REQUIREMENTS.md not modified
