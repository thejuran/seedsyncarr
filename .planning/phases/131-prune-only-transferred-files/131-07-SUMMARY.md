---
phase: 131-prune-only-transferred-files
plan: 07
subsystem: controller-autodelete
tags: [ownership, auto-delete, webhook, tdd, regression]
requires:
  - "131-02/03 TransferOwnership.record_reason / content_reason / log_skip / retire, TRANSIENT_REASONS"
  - "131-04 Controller.__fresh_claim_at (claim-creation time per root)"
  - "131-10 extraction-pending guard and parked-root reschedule"
  - "131-11 ownership records and disk mirror seeded in the existing auto-delete tests"
provides:
  - "Automatic deletion requires the ownership record (schedule loop and Timer) plus an owned, unchanged folder (Timer content gate)"
  - "Dry-run judged after the record gate, always running the content check"
  - "Record retired when a deletion is dispatched (D-14)"
  - "WebhookManager.process(name_to_paths, not_before=None): events stamped on arrival; events not newer than the root's fresh claim are ignored with one INFO"
  - "tests/unittests/test_controller/test_prune_ownership_gates.py: the owner's regression list (40 scenarios + 1 real-ModelBuilder scenario)"
affects:
  - "131-09 (integration assertions and phase gate run against this rule)"
  - "131-08 (SECURITY.md residuals T-131-22 / T-131-69 described by this plan's comments)"
tech-stack:
  added: []
  patterns:
    - "Terminal ownership skips go through TransferOwnership.log_skip and clear the re-arm counter, never _AUTO_DELETE_TERMINAL_SKIPS, and never pop imported_children"
    - "Transient ownership reasons reuse the existing bounded deferral (defer_reason = 'ownership not verifiable yet: <reason>')"
key-files:
  created:
    - src/python/tests/unittests/test_controller/test_prune_ownership_gates.py
  modified:
    - src/python/controller/controller.py
    - src/python/controller/webhook_manager.py
    - src/python/tests/unittests/test_controller/test_webhook_manager.py
    - src/python/tests/unittests/test_controller/test_auto_delete.py
    - src/python/tests/unittests/test_controller/test_auto_delete_rearm.py
    - src/python/tests/unittests/test_controller/test_import_credit.py
    - src/python/tests/unittests/test_controller/test_controller.py
    - .planning/REQUIREMENTS.md
decisions:
  - "A re-grab in the scenarios is a USER queue: CommandProcessor skips an AUTO queue for a root still in the downloaded list, so an AUTO re-queue never claims afresh"
  - "An import event received at exactly the claim time is treated as older (<=), so ties never credit the new transfer"
  - "PRUNE-07 left unchecked until plan 131-09's integration proof; PRUNE-01 and PRUNE-05 not touched by this plan"
metrics:
  duration: "~1h"
  completed: 2026-11-29
  tasks: 2
  files: 8
---

# Phase 131 Plan 07: Ownership-gated pruning Summary

Automatic deletion now requires SeedSyncarr's own ownership record and a folder whose every file is owned and unchanged. An import webhook plus membership in the downloaded list (built partly from name/size matching) no longer deletes anything. Import events that were waiting when a re-grab was claimed are ignored.

## RED (Task 1, commit a4b01752)

New module `test_prune_ownership_gates.py`. It has `GateScenarioBase(BaseOwnershipScenarioTestCase)` with the helpers `_show`, `_owned_incomplete`, `_owned_complete`, `_hand_placed`, `_import`, `_pending` and `_fire`. It also has `TestPruneRequiresOwnership` (40 tests) and `TestPruneOwnershipRealModel` (1 test). `test_webhook_manager.py` gained 7 `not_before` tests. `test_prune_ownership.py` was not edited: its helpers are borrowed through the module object so its tests are not collected twice. On the code before the fix: 33 of 41 scenarios failed, all 7 `not_before` tests failed, and `test_prune_ownership.py` passed (106).

**The hand-placed failure line, verbatim (fail-before evidence):**
`AssertionError: 'a.mkv' unexpectedly found in {'a.mkv': <Timer(Thread-94, started daemon 6138572800)>}` (test_hand_placed_after_import_not_pruned: a timer was armed for the hand-placed copy).

The other red tests and what failed in each, all assertion failures (no import or collection error):
- `delete_local` was called: abandoned_claim_hand_placed, inflight_at_upgrade, mixed_pack, extra_file_subtitle, extra_file_at_fire, metadata, late_disk_file, identity_mismatch_same_size, identity_mismatch_after_empty_listing, grown_release_after_complete_not_pruned, ownership_skip_keeps_import_credits, hand_placed_import_evidence_never_creates_record, skip_log_crlf_name_sanitized, extract_blocked_resume_ownership_rechecked_retired, extract_blocked_resume_ownership_rechecked_replaced, real_model_builder (2 deletions instead of 1).
- A timer was armed: hand_placed_after_import, forged_import_auth_off, legacy_upgrade, eviction_record_not_pruned, real_persistence_hand_placed.
- The record was not retired: owned_pruned_and_record_retired, extract_blocked_resume_owned_pruned (last assertion only).
- No skip line was logged: skip_log_dedup_info_then_debug.
- "DRY-RUN: Would delete" was logged where a skip was expected: dry_run_unowned, dry_run_owned_extra_file, dry_run_unverified_record, dry_run_extracting_extra_file.
- No deferral (0 instead of 1; the item was deleted at once): transient_reason_defers_unreadable, transient_reason_defers_unverified, completion_race_timer_defers (deleted at the first fire).
- No "received before the current transfer" line: stale_queued_import_ignored.
- test_webhook_manager `not_before` (7): AttributeError on `controller.webhook_manager.time` (no `time` import yet) or TypeError on the unknown argument.

**Guards, green before and after** (their red-first evidence is held by the plan named):
- owned_no_import_never_scheduled, owned_resume_after_restart_pruned, owned_extracted_pruned, owned_extracting_at_fire_deferred, dry_run_owned_would_delete, real_persistence_owned_pruned, regrab_old_import_does_not_arm (131-04: a fresh claim clears the earlier import marks).
- import_during_submission_accepted (131-04 fresh_claim_time_before_submission).
- extract_result_delay_owned_pruned (131-10 extraction_pending_status_before_result).
- extract_blocked_resume_owned_pruned up to its final retired-record assertion (131-10 extract_blocked_resume_after_budget).
- The race underneath completion_race_timer_defers (131-03 completion_race_pending_outputs).

All 31 selector words in the plan select at least one test (`--collect-only -k`). Each of the 13 required red selectors reported failures with no errors.

## GREEN (Task 2, commit f8a44584)

**controller.py**
- `__check_webhook_imports`. The first lock window drops `__fresh_claim_at` entries for roots that have left the model. The webhook pass is called as `process(name_to_paths, not_before=dict(self.__fresh_claim_at))`. In the schedule loop, a root without a record gets `log_skip(root, "no SeedSyncarr ownership record")` and no timer. The acceptance evidence gate and the import-evidence commit are unchanged (D-06, D-07).
- `__execute_auto_delete`:
  - The dry-run block before the reservation is gone.
  - Under the model lock: the record gate replaces the downloaded-list gate. It is terminal, logs through `log_skip` and clears the re-arms.
  - The moved dry-run branch comes next. It always runs `content_reason` and logs the skip line or "DRY-RUN: Would delete", then returns.
  - The state, submitted-unobserved, extraction and pack/coverage guards are untouched.
  - The new content gate runs before the final commit. A reason in `TRANSIENT_REASONS` sets `defer_reason = "ownership not verifiable yet: <reason>"`. Any other reason gets `log_skip`, cleared re-arms and a return, without popping `imported_children`.
  - After `delete_local`, `self.__ownership.retire(file_name, "pruned")` runs.
  - The docstring's skip semantics are updated, and so is the parked-root reschedule docstring (it now lists the ownership gates).
- `TRANSIENT_REASONS` is imported from `.transfer_ownership`.

**webhook_manager.py**
- `enqueue_import` puts `(source, file_name, provenance, time.monotonic())`.
- `process(..., not_before=None)`: in the one-match branch, an event with `enqueued_at <= not_before.get(root, -inf)` is logged at INFO and skipped. The log reads "{source} webhook import '{file}' ignored: it was received before the current transfer of '{root}' started ({provenance})", with every value sanitized. Without the argument the method behaves as before.

**Real-model scenario: what it needed.** Nothing beyond the harness. `ModelBuilder()` takes no constructor arguments. The setUp stops the base class's ModelBuilder patch, starts a pass-through patch so the base tearDown's `stop()` succeeds, and rebuilds the controller. Scans are real `ScannerResult` objects of `SystemFile(name, size, False)`, fed through the mocked scan manager's `pop_latest_results`. lftp status is `[]`.

## Existing tests changed in Task 2

- `test_import_credit.py::TestEarlyChildCredit::test_credit_alone_never_deletes`: the "not downloaded by SeedSyncarr" WARNING assertion now expects the INFO "Auto-delete skipped for '<ROOT>': no SeedSyncarr ownership record; local copy left in place". The docstring now says the root has no record.
- `test_auto_delete_rearm.py::TestAutoDeleteTerminalSkipsDoNotRearm::test_no_download_evidence`: **added** an assertion for the same skip line for 'foreign.mkv'. It had no refusal-text assertion to edit (131-11 handoff), and `_assert_terminal` is unchanged.
- `test_auto_delete.py::test_execute_dry_run_does_not_delete` (inherited by 5 classes; missed by 131-11). It fired with the item absent from the model, which only worked while dry-run returned before the model lookup. It now gets a model file through `_make_safe_mock_file()` and a patched `get_file`, the same pattern as its neighbours. Its intent is unchanged: it logs "DRY-RUN: Would delete" and deletes nothing. It is class 1 (dry-run sits downstream of the record gate), and its seeded record plus the disk mirror make the content check pass.
- `test_controller.py::TestCheckWebhookImportsSanitization._make_controller` (a `Controller.__new__` helper): adds `_Controller__fresh_claim_at = {}`, the new attribute the webhook pass reads. Auto-delete is disabled there, so no ownership collaborator is needed.
- `test_auto_delete_rearm.py::test_dry_run` and `test_auto_delete.py::test_dry_run_flip_during_timer_window_skips_delete` pass unchanged.
- No test function was removed: `git diff` shows 0 lines starting with `-    def test_`.

## Gate outputs (observed)

- Quick command (`tests/unittests/test_controller`, excluding the extract and scanner process modules) at the feat commit: `1346 passed, 63 warnings, 144 subtests passed in 66.81s`.
- `test_prune_ownership_gates.py + test_prune_ownership.py + test_webhook_manager.py`: `176 passed, 2 subtests passed`.
- Probes: the 7-selector set `8 passed`; `completion_race or extract_blocked_resume` `4 passed`.
- `tests/unittests/test_web/test_webhook_handler.py`: `33 passed`.
- Full unit and integration suite, with the 5 macOS exclusions: `2440 passed, 62 skipped, 333 subtests passed`.
- `uvx ruff@0.15.22 check src/python/`: `All checks passed!` (whole tree).
- Grep gates on controller.py:
  - `downloaded_file_names` in `__execute_auto_delete` (non-comment lines): 0
  - `self.__ownership.record_reason(`: 2
  - `self.__ownership.content_reason(`: 2 (the dry-run call is not inside any `file.state` condition)
  - `TRANSIENT_REASONS`: 2
  - `not_before=`: 1
  - `retire(file_name, "pruned")`: 1
  - `Auto-delete refused for`: 0
  - No changed line touches the guards, `run_bfs_and_coverage`, `__defer_auto_delete`, `_AUTO_DELETE_MAX_REARMS` or `_AUTO_DELETE_TERMINAL_SKIPS` (the one diff hit is the reflowed docstring sentence that names them).
- `grep -rn "not downloaded by SeedSyncarr" src/python/tests` finds 1 hit, not 0. It is the module docstring of test_import_credit.py (line 6), which quotes the 2026-10-09 incident and the webhook-acceptance message "not downloaded by SeedSyncarr (no transfer evidence)". That message is still logged by production code, and the plan says it stays. No test asserts the removed Timer WARNING.

## Requirements

Marked complete in REQUIREMENTS.md, because this switch makes them true and the tests above prove them:
- **PRUNE-02**: the hand_placed, abandoned_claim and real_model_builder scenarios.
- **PRUNE-03**: forged_import_auth_off, owned_no_import_never_scheduled, and the 401 tests in test_webhook_handler.
- **PRUNE-04**: legacy_upgrade, inflight_at_upgrade, and the grep gate.
- **PRUNE-06**: the skip-line assertions, skip_log_dedup and skip_log_crlf.

Left unchecked:
- **PRUNE-07**: unit-proven here (owned_pruned, resume, extracted, real_persistence_owned_pruned, real_model_builder), but its integration proof and the phase gate are plan 131-09.
- **PRUNE-01**: not in this plan's requirements. The record's durability was built by earlier plans; this plan only makes it the deletion evidence. It is left to the 131-09 gate.
- **PRUNE-05**: the release-notes half is Phase 134.

## Deviations from Plan

### Auto-fixed Issues

**1. [Rule 3 - Blocking] Scenario helpers are not on the base class**
- **Found during:** Task 1
- **Issue:** the plan's interface block lists `_scan`, `_cycle`, `_model_dir`, `_model_file`, `_job` and `_owned_incomplete` as base-class helpers. They live on `TestOwnershipCompletionAndLifecycle`, and the extraction helpers (`_ident`, `_result`, `_deliver`) on `TestOwnershipExtractionOutputs`. Importing those classes by name, or binding them to module names (even `_Lifecycle`), makes pytest's unittest plugin collect their tests again in the new module: 56 extra "passed" on the first run.
- **Fix:** the helpers are borrowed in the class body through the module object (`_scenarios.TestOwnershipCompletionAndLifecycle._cycle`), with no module-level class binding.
- **Cost if wrong:** none for behavior. At worst, duplicate test runs if someone later binds those classes to a module name.
- **Files modified:** test_prune_ownership_gates.py
- **Commit:** a4b01752

**2. [Rule 1 - Test bug] A re-grab must be a USER queue**
- **Found during:** Task 1
- **Issue:** the plan's re-grab and stale_queued_import steps imply that `_queue` claims afresh. `CommandProcessor` quietly skips an AUTO queue for a root still in the downloaded list, so no claim was made.
- **Fix:** both scenarios re-queue with USER origin. This is the real re-grab path: it clears the downloaded, imported and per-child tracking.
- **Cost if wrong:** low. A fresh AUTO claim after a revoke would need the downloaded list cleared first, and the D-16 cutoff applies to either origin.
- **Files modified:** test_prune_ownership_gates.py
- **Commit:** a4b01752

**3. [Rule 3 - Blocking] Two existing tests that plan 131-11 missed**
- **Found during:** Task 2
- **Issue and fix:** `test_execute_dry_run_does_not_delete` (5 classes) and the `__new__` helper in test_controller.py; see "Existing tests changed in Task 2".
- **Cost if wrong:** one helper line and one model-file setup. No assertion was weakened.
- **Commit:** f8a44584

## Assumption Drift (advisory)

- **Found during:** Task 2
- **Planned:** "two tests assert the old refusal text" (both edited).
- **Actual:** one asserted it (test_import_credit). test_no_download_evidence received an added assertion instead, as the 131-11 handoff said.
- **Why:** test_no_download_evidence never asserted the text.
- **Cost if wrong:** none.

## Known Stubs

None.

## Threat Flags

None. No new network, auth, file-access or schema surface. The deletion path is still `local_path/root` through `delete_local`.

## Commits

- a4b01752 test(131-07): add failing regression scenarios for ownership-gated pruning
- f8a44584 feat(131-07): require ownership for automatic deletion

## Self-Check: PASSED

- FOUND: src/python/tests/unittests/test_controller/test_prune_ownership_gates.py
- FOUND: src/python/controller/controller.py and src/python/controller/webhook_manager.py (modified)
- FOUND: commit a4b01752
- FOUND: commit f8a44584
- STATE.md and ROADMAP.md not modified
