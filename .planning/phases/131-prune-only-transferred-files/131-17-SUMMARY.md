---
phase: 131-prune-only-transferred-files
plan: 17
subsystem: controller/ownership
tags: [prune, ownership, lftp, scanner, gap-closure, WR-01]
requires: ["131-12", "131-13", "131-15"]
provides:
  - "A transfer record is sealed only from remote and local scans that started strictly after lftp's release of the root (while the host clock does not step backward)"
  - "Per-root release mark (highest wall-clock value seen), per-side scan start times, per-root active-scan start times"
  - "CommandProcessor.set_transfer_submitted_listener, wired to ModelPipeline.note_transfer_submitted"
  - "Test harness clock (_CLOCK_START, _t, _tick, _set_clock, _scan(started=), _scan_now, _settle)"
affects: ["131-16"]
tech-stack:
  added: []
  patterns: ["evidence ordered by scan start time against a per-root mark; listener from command processor to pipeline"]
key-files:
  created: []
  modified:
    - src/python/controller/model_pipeline.py
    - src/python/controller/command_processor.py
    - src/python/controller/controller.py
    - src/python/tests/unittests/test_controller/test_prune_ownership.py
    - src/python/tests/unittests/test_controller/test_prune_ownership_gates.py
decisions:
  - "Completion requires both the remote and the root's local evidence (local scan, or an active-scan result that overwrote the root since) to have started strictly after the root's release mark"
  - "The release mark is the highest wall-clock value seen in this process run, so a seen backward step delays sealing instead of sealing early"
  - "Only an actual lftp submission drops the mark; a QUEUE that succeeds without submitting does not"
requirements: [PRUNE-01, PRUNE-07]
metrics:
  completed: 2026-11-30
  tasks: 3
  files: 5
---

# Phase 131 Plan 17: Seal a record only from scans that started after lftp let go Summary

`ModelPipeline` now keeps a release mark per incomplete owned root (set when the root is first seen with lftp status available and no job, at the highest wall-clock value seen in this run). It also keeps the start time (`ScannerResult.timestamp`) of the latest good remote, local and per-root active scan. `mark_complete` is attempted only when both the remote and the root's local evidence started strictly after the mark. A real submission to lftp drops the mark through a new command-processor listener. A QUEUE that submits nothing leaves the mark alone.

The ordering holds while the host clock does not step backward.

## RED (commit dea7c99c)

**Scaffold, two signatures with no behaviour:**
- `ModelPipeline.build_and_apply_model(..., latest_active_scan=None)` accepts the parameter but does not read it.
- `Controller._build_and_apply_model(..., latest_active_scan=None)` passes it on.

**Harness changes** (test_prune_ownership.py):
- New module constant `_CLOCK_START` and helper `_t(n)`.
- In `BaseOwnershipScenarioTestCase.setUp`, `ModelPipeline._wall_clock_now` is patched with `create=True` and a MagicMock that reads `self._clock`.
- New helpers `_tick`, `_set_clock` and `_scan_now`.
- `_scan` is still a `@staticmethod`. It takes an optional `started=` and otherwise stamps `_CLOCK_START`.
- `_cycle` takes an optional `active_scan=`.
- `_settle(files=None)` is on `TestOwnershipCompletionAndLifecycle`. An alias was added in `TestOwnershipExtractionOutputs` and in `GateScenarioBase`. The two `staticmethod(... ._scan)` borrow lines are unchanged.

**Tests added:**
- 13 in `TestOwnershipCompletionAndLifecycle`: stale listing, queued and in-progress results, boundary, remote only, failed results, seen in flight again, actual re-submission, no-op queue, status unavailable then back, active scan older than the release, active scan after the release, clock stepped backward, single-file root.
- 2 in `TestPruneRequiresOwnership`: `test_owned_pruned_completion_fresh_scan` and `test_owned_resume_completion_fresh_scan_pruned`.

RED run: `pytest ... -k completion_fresh_scan -rf` exited 1. It found 0 TypeError, AttributeError or ERROR lines. Every failure line was:

```
E           AssertionError: Expected 'mark_complete' to not have been called. Called 1 times.   (x13)
```

The stale-scan failure showed the defect itself: `Calls: [call('Pack', ['e1.mkv'])]`, a seal with e1.mkv only.

```
FAILED tests/unittests/test_controller/test_prune_ownership.py::TestOwnershipCompletionAndLifecycle::test_completion_fresh_scan_active_scan_after_release_seals
FAILED tests/unittests/test_controller/test_prune_ownership.py::TestOwnershipCompletionAndLifecycle::test_completion_fresh_scan_active_scan_older_than_release_not_sealed
FAILED tests/unittests/test_controller/test_prune_ownership.py::TestOwnershipCompletionAndLifecycle::test_completion_fresh_scan_actual_resubmission_restarts_wait
FAILED tests/unittests/test_controller/test_prune_ownership.py::TestOwnershipCompletionAndLifecycle::test_completion_fresh_scan_boundary_strictly_later
FAILED tests/unittests/test_controller/test_prune_ownership.py::TestOwnershipCompletionAndLifecycle::test_completion_fresh_scan_clock_stepped_backward_delays
FAILED tests/unittests/test_controller/test_prune_ownership.py::TestOwnershipCompletionAndLifecycle::test_completion_fresh_scan_failed_results_not_sealed
FAILED tests/unittests/test_controller/test_prune_ownership.py::TestOwnershipCompletionAndLifecycle::test_completion_fresh_scan_noop_queue_keeps_evidence
FAILED tests/unittests/test_controller/test_prune_ownership.py::TestOwnershipCompletionAndLifecycle::test_completion_fresh_scan_queued_and_in_progress_results_not_sealed
FAILED tests/unittests/test_controller/test_prune_ownership.py::TestOwnershipCompletionAndLifecycle::test_completion_fresh_scan_remote_only_not_sealed
FAILED tests/unittests/test_controller/test_prune_ownership.py::TestOwnershipCompletionAndLifecycle::test_completion_fresh_scan_seen_in_flight_again_restarts_wait
FAILED tests/unittests/test_controller/test_prune_ownership.py::TestOwnershipCompletionAndLifecycle::test_completion_fresh_scan_single_file_root
FAILED tests/unittests/test_controller/test_prune_ownership.py::TestOwnershipCompletionAndLifecycle::test_completion_fresh_scan_stale_listing_not_sealed
FAILED tests/unittests/test_controller/test_prune_ownership.py::TestOwnershipCompletionAndLifecycle::test_completion_fresh_scan_status_unavailable_then_back
13 failed, 2 passed, 160 deselected
```

The 2 tests that passed under RED are the PRUNE-07 guards. With the RED tests deselected, the controller and web suites gave `1922 passed`, and whole-tree ruff was clean.

## GREEN (commit 99cc599a)

**model_pipeline.py:**
- `_wall_clock_now()` (static) returns `datetime.now()`.
- New in-memory fields: `_clock_high`, `_remote_scan_started`, `_local_scan_started`, `_active_scan_started` (root to time) and `_release_marks`.
- `_note_scan_health(remote, local, active)`:
  - Raises `_clock_high` to its own clock reading.
  - Records start times in feed order: remote; then local, which also clears the active map; then active, one entry per listed root.
  - A timestamp that is not a datetime is stored as None.
  - Each datetime timestamp also raises `_clock_high`.
  - The health flags are unchanged.
- `_update_release_marks(in_flight)` runs after the in-flight set is computed. It reads `owned_roots()` once and drops the marks of roots that are not incomplete owned roots.
  - When status is available, it drops the marks of in-flight names and sets missing marks to `_clock_high`.
  - When status is unavailable, it leaves the marks as they are.
- `_evidence_after_release(name)` checks that the root has a mark, the remote start is strictly after it, and the local start is too. The local start is the root's active-scan start when the root is in the active map (also when that value is None), otherwise the latest local scan start.
- The completion loop skips a candidate that fails this check (one DEBUG line) and drops the mark after a successful seal. The comment carries the clock qualification and the daylight-saving cost.
- `note_transfer_submitted(name)` drops the root's mark.
- `update_model` now passes `latest_active_scan` on.
- `_collect_ownership_observations`, `_transferred_rel_paths`, the `reconcile` arguments, `feed_model_builder` and `TransferOwnership` are unchanged.

**command_processor.py:**
- `self.__on_transfer_submitted = None` and `set_transfer_submitted_listener(listener)`.
- The listener is called after `self.__lftp_manager.queue(...)` returned and after `completion_gate.invalidate(...)` (line 280; the queue call is at 259; `if not is_auto:` follows at 281).

**controller.py:** after the ModelPipeline is built, `set_transfer_submitted_listener(self.__model_pipeline.note_transfer_submitted)`, with a one-line comment.

**Changed in test_prune_ownership.py.** Each change adds evidence; no assertion was removed or weakened.
- Helpers:
  - `_complete_pack` now uses `_settle([...])`.
  - `_cycle_counting_completions` stamps its scans with `_scan_now()`.
  - New helper `_complete_pack_without_local_scan` (see Deviations).
  - `TestOwnershipExtractionOutputs._owned_pack` uses `_settle`.
  - `_ExtractionScenarioMixin._build` calls `_settle()` after `_refresh()`. The mixin gained `_scan` and `_settle` aliases.
- Completion tests that now use `_settle([...])` instead of `_cycle([...])`:
  - `test_owned_dir_downloaded_marked_complete_with_identities`
  - `test_owned_dir_extracted_marked_complete`
  - `test_owned_extra_file_local_only_not_recorded`
  - `test_owned_file_root_marked_complete`
- completion_in_flight tests:
  - `test_completion_in_flight_job_listed_not_completed`, `..._submitted_unobserved_not_completed` and `..._status_unavailable_not_completed`: the follow-up step is now `_settle(files)`.
  - `test_completion_in_flight_other_root_job_does_not_block`: one release cycle with job "Other" and a `_tick()` come before the counting cycle.
- Tests that now use `_complete_pack_without_local_scan`: `test_failed_scan_no_local_scan_seen_keeps_complete_record` and `test_unchanged_model_local_gone_revoked_on_later_scan`.
- `test_unchanged_model_completion_retried`: `_tick()` comes before the final cycle, and that cycle now carries remote and local scans stamped at the harness clock.
- Extraction tests:
  - `test_extracted_pending_extraction_same_cycle_as_completion`: a release cycle and a `_tick()` come before delivery, and the delivered cycle's scans are stamped at the harness clock.
  - `test_extracted_pending_extraction_applied_two_calls_later` and `test_extracted_wrong_or_missing_record_id`: `_settle([...])`.

**Changed in test_prune_ownership_gates.py:**
- `_owned_complete` calls `_settle()` after `_show`.
- `_complete_new_transfer` calls `_settle()`.
- `test_extra_file_subtitle_during_transfer_not_pruned`, `test_owned_resume_after_restart_pruned`, `test_leftover_temp_partial_resumed_pruned` and `test_leftover_temp_empty_requeued_pruned` each call `_settle()` before their completion assertion.
- `test_completion_race_timer_defers`: before the threaded cycle, `_tick()` and scans stamped at the harness clock.
- `TestPruneOwnershipRealModel`:
  - `_feed` stamps `self._clock` instead of `datetime.now()`.
  - `test_real_model_builder` adds `_tick()` and one more `_feed` after the transfer finishes.
- The unused `datetime` import was removed.

**Left untouched:** `test_controller_unit.py` and `test_auto_extract_retry.py` needed no change. None of the seven direct `_build_and_apply_model` calls in `test_controller_unit.py` expects a completion. `test_auto_extract_retry.py` still passes with its borrowed `_cycle`.

## Audit of negative completion assertions (commit ac8a852d)

Counts of `assertFalse(...["complete"])` were the same before and after the edit: test_prune_ownership.py 17 → 17, test_prune_ownership_gates.py 8 → 8.

**Changed** (the original assertion is kept in each):

| Test | Reason the record stays incomplete | Proof added |
|------|------------------------------------|-------------|
| test_unchanged_model_completion_retried | file missing on disk | `_settle()` first; the log line "Could not verify the transferred files of 'Pack'" appears exactly once |
| test_transient_reason_defers_unverified (gates) | refusal (mark_complete patched to False) | `_settle()` inside the patch; `mark_complete.assert_called_once_with("a.mkv", ["a.mkv"])` |
| test_completion_race_timer_defers (gates) | refusal (mark_complete patched to False) | `_settle()` inside the patch; `assert_called_once_with("Pack", ANY)` |
| test_owned_still_downloading_stays_incomplete | not a candidate (DOWNLOADING) | `_settle(...)` supplies the evidence; spy shows mark_complete was not called |
| test_owned_node_limit_left_unverified_one_warning | not a candidate (node limit) | `_settle()` inside the patch supplies the evidence; spy shows mark_complete was not called; the existing one-warning assertion is kept |
| test_leftover_temp_partial_hand_placed_kept_while_job_or_no_status (gates) | gate: a job is listed | spy shows mark_complete was not called during the job-listed cycles |

**Left unchanged**, with the reason:
- `test_auto_queue_dir_claims_and_saves_before_queue`, `test_regrab_old_import_cleared_by_fresh_claim`, `test_abandoned_claim_failed_withdrawal_voided_at_restart` and `test_claim_save_success_record_on_disk`: each asserts that a fresh claim starts incomplete. No completion attempt is involved.
- The helpers `_owned_incomplete` (both modules) and `_queued_single_file`: they only check a precondition right after the claim.
- The five completion_in_flight assertions and `_assert_held` (completion_fresh_scan): they are about the gates and already assert that mark_complete was not called.
- `test_extracted_pending_extraction_same_cycle_as_completion`, first assertion: a precondition after the claim. Its second assertion, the release step added in GREEN, is about the gate.
- `test_extracted_pending_extraction_applied_two_calls_later`: no ownership pass runs in that cycle (no model change and no scan result), so neither the gate nor a refusal is involved.
- `test_leftover_temp_empty_hand_placed_at_once_not_pruned`, `test_leftover_temp_partial_hand_placed_not_pruned` and `test_leftover_temp_stale_status_beside_transferred_file_not_pruned` (plan 131-12): the claim is voided by `reconcile` on the next cycle, and the record's absence is the proof. Supplying evidence would add cycles that void the claim earlier. **Disclosure:** their intermediate "not complete" step is now held by the fresh-scan gate rather than by the leftover refusal in `mark_complete`.

**By-hand checks.** For each, the evidence step was removed temporarily, the test was run, and the file was restored:
- Spy proof, `test_transient_reason_defers_unverified` without `_settle()`: failed with `E           AssertionError: Expected 'mark_complete' to be called once. Called 0 times.`
- Log-line proof, `test_unchanged_model_completion_retried` without `_settle()`: failed with `E       AssertionError: 1 != 0`.

## Timing, consequences, qualification

- **Timing:** a record is now sealed after the first remote scan that starts after lftp finishes has been delivered. That is typically within one to two remote scan intervals (about a minute with default settings).
- **Consequences** (none deletes anything):
  1. The accepted early-move window gets wider (Sonarr or Radarr moving files out before SeedSyncarr has seen the transfer as finished).
  2. With a long remote scan interval, the wait can outlast the 24 prune deferrals, and that release is then not pruned.
  3. After a daylight-saving fall-back, sealing can be held for up to an hour. The retry budget of about 24 minutes can run out, and that release is then not pruned automatically.
  4. If the seedbox copy is removed before the first remote scan that starts after lftp lets go (seedbox auto-remove, or Sonarr or Radarr removing the completed torrent right after import), the record is never sealed and that release is never pruned automatically.
- **Qualification:** the ordering holds while the host clock does not step backward. A scan stamped before a backward step and received after the mark was set can carry a time later than the mark. This remainder is accepted (T-131-118) and is not covered by the backward-clock test.

## Gate outputs (observed)

- `-k completion_fresh_scan`: `15 passed, 160 deselected`. `-k completion_in_flight`: `5 passed, 120 deselected`.
- The targeted selection (`leftover_temp or abandoned_claim or owned_pruned or resume or extracted or unchanged_model or real_persistence or real_model_builder or hand_placed or extract_refused`) over the four modules: `153 passed, 193 deselected, 44 subtests passed`.
- Controller and web unit suites with the two macOS exclusions: `1937 passed, 232 subtests passed`, after GREEN and again after the audit.
- `uvx ruff@0.15.22 check .` (whole tree): `All checks passed!` after each task.
- grep counts:
  - In model_pipeline.py: `_release_marks` 12; `def note_transfer_submitted` 1; `def _wall_clock_now` 1; `_COMPLETION_FRESH_SCANS|_scans_ok` 0.
  - `set_transfer_submitted_listener`: 1 in command_processor.py and 1 in controller.py; `note_transfer_submitted` in controller.py: 1.
  - `def test_.*completion_fresh_scan`: 13 in test_prune_ownership.py and 2 in the gates module.
- Not run locally: the Linux-only modules (scanner and extract process tests, sshcp, integration). This includes `test_command_queue_file` and `test_command_queue_directory`, the only check of real scan start times against the controller clock. Linux PR CI is the authority for those.

## Deviations from Plan

**1. [Rule 3 - Blocking] `_scan` alias added to `_ExtractionScenarioMixin`**
- **Found during:** Task 2.
- **Issue:** `_settle` → `_scan_now` → `self._scan`, which the mixin did not borrow, so it raised AttributeError.
- **Fix:** added `_scan = staticmethod(TestOwnershipCompletionAndLifecycle._scan)`, the same borrow pattern as the other classes.
- **Cost if wrong:** none outside tests.

**2. [Rule 3 - Blocking] `_complete_pack_without_local_scan` for two D-21 tests**
- **Found during:** Task 2.
- **Issue:** `test_failed_scan_no_local_scan_seen_keeps_complete_record` and `test_unchanged_model_local_gone_revoked_on_later_scan` both need "no local scan seen in this run" after completion. A `_settle` would supply a local scan and break that premise.
- **Fix:** the helper seals Pack from a remote scan plus an active-scan result for Pack, both started after the release.
- **Cost if wrong:** these two tests would cover a narrower path to completion than before. Their assertions are unchanged.

**3. [Rule 1 - Test harness] Real-model `_feed` stamps the harness clock**
- **Found during:** Task 2.
- **Issue:** `datetime.now()` stamps are far later than the fixed harness clock, which would mix real time with harness time.
- **Fix:** `_feed` now stamps `self._clock`, and the test ticks the clock before the extra feed.
- **Cost if wrong:** only this test's timestamps change.

**4. RED output location.** It was saved under the session scratchpad rather than `/tmp/131-17-red.txt`, because `/tmp` is not used in this environment. The content is pasted above.

## Assumption Drift (advisory)

- **Found during:** Task 1.
- **Planned:** each RED scenario fails on its own case (for example, queued results at T8 and T9).
- **Actual:** under the old code every scenario's first release cycle already seals, so most RED failures occur at that first negative step. Only the stale-scan test fails on the exact defect (`call('Pack', ['e1.mkv'])`).
- **Why:** before the fix, sealing happens on the first status-available cycle.
- **What proves each case:** the per-case distinctions (queued and in progress, boundary, remote only, active scanner, backward clock) are proven by the GREEN run passing with these step-by-step assertions.
- **Cost if wrong:** a scenario could pass GREEN for a reason other than its stated case. Each scenario asserts "not called" at every intermediate step, which limits that risk.

## Known Stubs

None.

## Threat Flags

None. No new network, auth, file-access or schema surface. The listener is in-process and is called only after a successful lftp submission.

## Commits

- dea7c99c test(131-17): completion needs scans that started after lftp's release of the root
- 99cc599a fix(131-17): seal a transfer record only on scans that started after lftp's release
- ac8a852d test(131-17): negative completion assertions prove the attempt was reached

## Self-Check: PASSED

- Files exist: model_pipeline.py, command_processor.py, controller.py, test_prune_ownership.py, test_prune_ownership_gates.py, and this SUMMARY.
- Commits dea7c99c, 99cc599a and ac8a852d are in `git log`.
