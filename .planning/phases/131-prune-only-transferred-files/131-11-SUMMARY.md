---
phase: 131-prune-only-transferred-files
plan: 11
subsystem: controller-autodelete-tests
tags: [tests, ownership, auto-delete, fixtures, tdd]
requires:
  - "131-01..03 ControllerPersist.ownership_put/get/remove and TransferOwnership.record_reason/content_reason/_scan_disk"
  - "131-10 is_extraction_pending default on the base mock file-operation manager"
provides:
  - "tests/unittests/test_controller/ownership_support.py: fake_identity(seed), seed_owned(persist, name, is_dir, files), install_disk_mirror(testcase)"
  - "BaseAutoDeleteTestCase: disk mirror + ownership records for its ten canonical names; helpers _logged, _assert_deferred, _assert_no_gate_stopped"
  - "Classification by gate of every downloaded_file_names hit in the six modules (below), for plan 131-07"
affects:
  - "131-07 (the rule switch: these modules now carry ownership records so its switch commit can end green)"
tech-stack:
  added: []
  patterns:
    - "Model-only controller tests get ownership through seed_owned plus a _scan_disk mirror; ownership-subject tests keep real files"
    - "No-deletion tests of downstream safeguards assert the safeguard's own log line, so an earlier gate cannot satisfy them"
key-files:
  created:
    - src/python/tests/unittests/test_controller/ownership_support.py
    - src/python/tests/unittests/test_controller/test_ownership_support.py
  modified:
    - src/python/tests/unittests/test_controller/test_auto_delete.py
    - src/python/tests/unittests/test_controller/test_auto_delete_rearm.py
    - src/python/tests/unittests/test_controller/test_import_credit.py
    - src/python/tests/unittests/test_controller/test_import_ambiguity.py
    - src/python/tests/unittests/test_controller/test_controller.py
decisions:
  - "A shutdown detected at the final-commit re-check (or inside the deferral step) is downstream of the ownership gate, so those two tests are class 1 with an added 'no gate stopped it' assertion, not exempt"
  - "test_import_with_complete_local_copy_commits_and_records gets a record: it asserts a Timer is armed, which after 131-07 needs a record; the import commit itself never creates one"
  - "The is_dir of INCIDENT_ROOT's record follows the model file per class: True in the rearm base setUp, re-seeded False in the submitted-unobserved and root-reservation setUps"
metrics:
  duration: "~35 min"
  completed: 2026-11-29
  tasks: 3
  files: 7
---

# Phase 131 Plan 11: Ownership Seeding for Existing Auto-delete Tests Summary

The existing auto-delete tests now carry ownership records for the items they expect to reach the deletion decision. The switch in plan 131-07 can therefore move deletion to the ownership rule without leaving these tests red, and without letting a safeguard test pass at the ownership gate before it reaches the safeguard it is about. All changes are in tests. Deletion still follows the downloaded list, and the whole suite is green.

## Helpers and their tests

`ownership_support.py` lives under the tests directory, and its docstring says it is for model-only tests whose subject is not ownership. It provides three helpers:

- `fake_identity(seed=1)`: returns a fixed, valid identity. Its run is `"seed" * 8`, so it is compared without the device number.
- `seed_owned(persist, name, is_dir=False, files=None)`: stores a complete record through `ownership_put` and returns its id. A file root gets `{name: fake_identity()}`; a directory root gets `{}`.
- `install_disk_mirror(testcase)`: applies an autospec patch of `TransferOwnership._scan_disk`. A root with a record scans as `("ok", files + extracted)`; a root without one scans as `("missing", {})`. The patch is stopped through `addCleanup`.

`test_ownership_support.py` (`TestOwnershipSupport`) has 8 tests, built on a real ControllerPersist and a real TransferOwnership over an empty temporary downloads folder:
- the fake identity is deterministic per seed
- a seeded file root under the mirror passes both `record_reason` and `content_reason`
- a seeded directory root passes, both empty and with files
- an unseeded item gets "no SeedSyncarr ownership record" from both checks
- the record survives `from_str(to_str())` unchanged
- remove, then re-seed, gives the no-record reason and then eligibility again
- without the mirror, a seeded model-only item is not eligible

RED commit 5a29f8d9 failed at collection with `ImportError` (the helper module did not exist yet). GREEN commit 49cba281: 8 passed.

## Classification of every `downloaded_file_names` hit

Line numbers are as of base commit 51372436, before this plan.

**Classes:**
- **1 (downstream):** the item is seeded with an ownership record.
- **1-up:** seeded, but the test's subject is a gate upstream of the ownership gate, so it is exempt from the evidence requirement.
- **2:** the test withdraws its evidence and then restores it.
- **3 (ownership-negative):** deliberately left without a record.
- **4:** the hit is not deletion evidence.

### test_auto_delete.py

| Line | Hit | Class | Notes, and the evidence assertion for no-deletion tests |
|------|-----|-------|---------------------------------------------------------|
| 33 | `BaseAutoDeleteTestCase.setUp`: ten names | 1 | Adds `install_disk_mirror(self)` and `seed_owned(..., is_dir=(name == "Pack.S01"))` for the same ten names, and extends the comment. The per-test breakdown follows this table. |
| 1043 | docstring | 4 | |
| 1056 | `test_execute_refuses_when_not_downloaded` ("iplayer") | 3 | Subject: an item with no deletion evidence is refused. No record. It asserts only that nothing was deleted (no refusal text). |
| 1065 | `test_execute_proceeds_when_downloaded` | 1 | `seed_owned` added on the next line. It expects a deletion. |
| 1074 | docstring | 4 | |
| 1119 | `test_import_recorded_when_already_downloaded` | 1 | `seed_owned` added. It asserts a Timer is armed, and after 131-07 the schedule loop requires a record. |
| 1137 | `assertIn` in `test_import_with_complete_local_copy_commits_and_records` | 4 (assertion) | The test itself was seeded (`seed_owned` before `process()`), because it asserts a Timer is armed. See Deviations. |

**Tests inherited from the base class that expect no deletion:**

- **Dry-run:**
  - `test_execute_dry_run_does_not_delete` (dry-run): **ADDED** `assertIn("DRY-RUN: Would delete local file 'test_file.mkv'", info)`.
  - `test_dry_run_flip_during_timer_window_skips_delete` (dry-run): already asserts "DRY-RUN: Would delete".
- **State guard:**
  - `_run_skip_on_root_state_test`, which backs the downloading, queued, extracting and deleted tests: **ADDED** `_assert_deferred("test_file.mkv", "file is in state <state>")`.
- **Pack guard:**
  - `test_execute_skips_dir_when_direct_child_is_downloading`, `..._direct_child_is_extracting` and `..._nested_child_is_queued`: **ADDED** `_assert_deferred("Pack.S01", "")`.
- **Coverage:**
  - `test_execute_skips_dir_when_one_video_child_missing`: already asserts the "partial import" and "ep02.mkv" lines.
  - `test_imported_children_partial_coverage_survives_restart`: **ADDED** an assertion on the "partial import" line naming ep02.mkv.
- **Duplicate basename:**
  - `test_duplicate_video_basenames_block_delete_despite_legacy_full_coverage`, `..._without_imported_children_entry` and `..._case_insensitive`: **ADDED** `_assert_duplicate_skip_logged()`. It checks for the WARNING "Auto-delete skipped for 'Pack.S01'" with "appear at more than one path".
  - The legacy test swaps `_Controller__persist`. The controller's TransferOwnership keeps the original persist, which holds the record.
- **Final-commit shutdown re-check:**
  - `test_b_final_commit_guard_no_delete_when_shutdown_set_mid_callback` (downstream; see Decisions): **ADDED** `_assert_no_gate_stopped("midcallback_test.mkv")`. It asserts that no refused, skipped, deferred or given-up line was logged.

**Upstream of the ownership gate (seeded through the base class, exempt from the evidence assertion):**

| Test | Gate |
|------|------|
| `test_execute_disabled_skips_deletion` | feature switch |
| `test_disabled_flip_during_timer_window_skips_delete` | feature switch; its existing "feature was disabled" assertion is kept |
| `test_execute_handles_model_error` | item gone from the model |
| `test_execute_removes_from_pending_dict_even_on_error` | item gone from the model |
| `test_a_entry_guard_no_delete_when_shutdown_set_before_invoke` | shutdown at entry |
| `test_webhook_import_no_schedule_when_disabled` | feature switch |

### test_auto_delete_rearm.py

| Line | Hit | Class | Notes, and the evidence assertion |
|------|-----|-------|-----------------------------------|
| 25 | `BaseAutoDeleteRearmTestCase.setUp`: INCIDENT_ROOT | 1 | `seed_owned(..., INCIDENT_ROOT, is_dir=True)`. The mirror comes from the inherited setUp. `TestAutoDeleteSubmittedUnobserved.setUp` and `TestAutoDeleteRootReservation.setUp` re-seed with `is_dir=False`, matching their model file. The per-test breakdown follows this table. |
| 271 | `test_no_download_evidence` ("foreign.mkv") | 3 | No record. Subject: refusal of an item without evidence. |
| 613 / 616 | `test_reservation_released_on_every_non_delete_timer_path` | 2 | `self.persist.ownership_remove(INCIDENT_ROOT)` beside the discard, and `seed_owned(..., is_dir=False)` beside the re-add. |

**Per-test evidence for the INCIDENT_ROOT and base-seeded tests:**

Tests that already held their evidence:

| Test | Safeguard | Evidence it already asserts |
|------|-----------|-----------------------------|
| incident replay | state guard | deferred line, then a later deletion |
| unsafe child | pack guard | deferred line, then success |
| partial coverage | coverage | deferred line, then success |
| bfs_limit | coverage, terminal | `imported_children` popped, a pop the ownership skip never makes |
| gives_up | state guard | given-up WARNING |
| deferrals_accumulate | state guard | deferred lines plus given-up |
| duplicate terminal | duplicate basename | duplicate WARNING |
| exit_cancels_rearmed | state guard | rearms == 1 |
| timer integration | state guard | later success |
| submitted-unobserved (3 tests) | submitted-unobserved guard | deferred line, success, or given-up |
| reservation tests | deletion path or held reservation | deletion, or the "root operation in progress" deferred line |
| `_arm_deferred` (lifecycle reset) | state guard | rearms == 1 |

Tests where this plan added the assertion:
- `test_dry_run` (dry-run): **ADDED** an assertion on the "DRY-RUN: Would delete local file 'test_file.mkv'" INFO.
- `test_no_rearm_when_shutdown_begins_mid_callback`: shutdown is caught inside the deferral step, after the state guard, so this is downstream. **ADDED** `_assert_no_gate_stopped("test_file.mkv")`.

Upstream of the ownership gate (exempt):

| Test | Gate |
|------|------|
| `test_feature_disabled` | feature switch |
| `test_file_gone_from_model` | item gone from the model |
| `test_fire_after_exit_is_noop` | shutdown at entry |
| `test_timer_already_running_from_cancelled_lifecycle_neither_deletes_nor_rearms` | stale epoch |
| `test_auto_delete_defers_while_queue_submission_holds_root` | held reservation; its existing deferred-line assertion is kept |

### test_import_credit.py

| Line | Hit | Class | Notes |
|------|-----|-------|-------|
| 104 | helper docstring | 4 | |
| 189 | `_commit_root` helper | 1 | `seed_owned(self.persist, ROOT, is_dir=True)`. Covers every test that commits the root: arm-and-delete, arm-on-commit, the requeue lifecycle, and the post-transfer window tests at old lines 601, 661 and 734. Their pending-Timer assertions need a record after 131-07. `test_pending_notice_discarded_on_user_requeue_cannot_credit_new_attempt` expects no deletion because of coverage. **ADDED** an assertion on the "partial import" "3 of 4" INFO. `test_arm_on_commit_without_further_webhook` already asserts the same line. |
| 230 | `assertNotIn` | 4 | |
| 312 | `test_restart_with_persisted_credit_arms_on_commit` | 1 | `seed_owned(seeded, ROOT, is_dir=True)` before the round trip, so the restored persist carries the record. |
| 339 / 344 | `test_credit_alone_never_deletes` | 3 | No record. It asserts the old WARNING text "not downloaded by SeedSyncarr". Left unchanged for 131-07. |
| 631 | `assertNotIn` | 4 | |

### test_import_ambiguity.py

| Line | Hit | Class | Notes |
|------|-----|-------|-------|
| 67 | `_add_root` helper | 1 | `seed_owned(self.persist, root.name, is_dir=root.is_dir)`. The mirror is inherited. The preservation tests assert armed Timers, which need the record after 131-07. The rejection tests already hold their evidence: exactly one ambiguity WARNING with the rejection phrase. The seed runs before `before = persist.to_str()`, so their unchanged-state assertion still compares like with like. |

### test_controller_unit.py: all class 4

`BaseControllerTestCase` sets `autodelete.enabled = False` (base.py line 64), and no test in this module enables it or touches the Timer. Every hit is the downloaded list's own job: tracking, lifecycle reset, commit membership, queue origin, or the delete-records-downloaded path. Lines: 23, 126, 678 (doc), 693, 704, 709 (doc), 724, 742, 768, 776, 785, 802, 815, 822, 828, 835, 838, 848, 854, 858, 867 (comment), 883, 892, 910, 1011, 1109, 1112, 1384 (doc), 1401, 1408, 1417, 1426, 1432, 1441, 1451, 1462, 1466, 1485, 1585, 1588, 1601, 1607, 1626, 1633, 1672. Nothing changed.

### test_controller.py

| Line | Hit | Class | Notes |
|------|-----|-------|-------|
| 190 to 197 | `TestCheckWebhookImportsSanitization._make_controller` mock persist | 4 | `autodelete.enabled = False`. It exercises the import acceptance gate, which stays on the downloaded list, and the scheduling block never runs. Unchanged. |
| 226 / 256 | the two sanitization tests | 4 | Acceptance-gate seeding only. |

## Hand-made mock persist cases

- `TestAutoDeleteLogSanitization._make_controller_for_auto_delete` in test_controller.py is a `Controller.__new__` controller with `MagicMock()` persist. The delete path is **incidental** there: a direct `__schedule_auto_delete`, the feature-disabled skip, and exit cancellation. The mock was configured with `ownership_states.return_value = {}`, `ownership_id.return_value = None`, `ownership_get.return_value = None` and `legacy_upgrade = False`, so any ownership read gets "no record" instead of a truthy MagicMock. It was not replaced with a real persist, because no test there is about the delete decision. `is_extraction_pending.return_value = False` was already there from 131-10.
- `TestCheckWebhookImportsSanitization` does not reach the delete path (auto-delete is disabled), so it is unchanged.
- No other hand-made file-operation-manager mock in the six modules reaches the Timer. All others use the base `mock_file_op_manager`, which has the 131-10 default.

## Refusal-text assertions left for plan 131-07

- `test_import_credit.py::TestEarlyChildCredit::test_credit_alone_never_deletes` (old line 343 to 344): `assertTrue([w for w in warnings if "not downloaded by SeedSyncarr" in w])`.
- `test_auto_delete_rearm.py::TestAutoDeleteTerminalSkipsDoNotRearm::test_no_download_evidence`: this test does **not** assert the refusal text. It asserts only `_assert_terminal("foreign.mkv")`, meaning no delete, no Timer, no counter and no deferral line. It will stay green after the switch as it stands. If plan 131-07 wants the new skip line pinned here, it must add that assertion, not edit one (see Assumption Drift).

## Gate outputs

| Gate | Result |
|------|--------|
| `pytest tests/unittests/test_controller/test_ownership_support.py` | 8 passed |
| Three Task 2 modules | 190 passed |
| Controller quick command (131-VALIDATION.md) after Task 2 | 1298 passed, 144 subtests passed |
| Controller quick command after Task 3 | 1298 passed, 63 warnings, 144 subtests passed in 68.10s |
| Full unit and integration suite, with the five macOS exclusions | 2392 passed, 62 skipped, 333 subtests passed in 87.86s |
| `uvx ruff@0.15.22 check src/python/` | All checks passed! |

Grep checks:
- Removed test functions or assertion lines across the plan (`git diff 51372436 -- src/python/tests`, grep `^-    def test_` / `^- *self.assert` / `^- *assert `): 0.
- `seed_owned` / `install_disk_mirror` / `ownership_support` outside `/tests/`: 0.
- `def seed_owned|def install_disk_mirror|def fake_identity` in ownership_support.py: 3.
- Production files changed: none. `git diff --stat` lists only files under `src/python/tests`.

## Commits

- 5a29f8d9 `test(131-11): add failing tests for ownership test-support helpers` (RED)
- 49cba281 `test(131-11): add ownership test-support helpers`
- 79ff2622 `test(131-11): seed ownership in auto-delete, re-arm and import-credit tests`
- 0c27c1ee `test(131-11): seed ownership in the remaining controller tests`

## Deviations from Plan

### Auto-fixed Issues

**1. [Rule 2 - Correctness] Two shutdown tests classified downstream, with an evidence assertion**
- **Found during:** Task 2
- **Issue:** The plan exempts "shutdown" as an upstream gate. `test_b_final_commit_guard...` (test_auto_delete.py) and `test_no_rearm_when_shutdown_begins_mid_callback` (rearm) are different: shutdown there is detected at the final-commit re-check, or inside the deferral step, which runs after the record gate that 131-07 adds. Without evidence, both would pass at the ownership gate.
- **Fix:** Seeded through the base classes, plus `_assert_no_gate_stopped(name)`. No refused, skipped, deferred or given-up line may appear, which holds both before and after 131-07.
- **Cost if wrong:** one extra assertion per test; at worst 131-07 finds it redundant.
- **Commit:** 79ff2622

**2. [Rule 2 - Correctness] A record for a test that is not a `downloaded_file_names` hit**
- **Found during:** Task 2
- **Issue:** `test_import_with_complete_local_copy_commits_and_records` asserts a Timer is armed. The plan's interface says that after 131-07 the schedule loop arms only roots with a record, so this test would go red at the switch.
- **Fix:** `seed_owned` before `process()`, with a comment that the import commit itself never creates a record.
- **Cost if wrong:** if 131-07 meant this test to show "no Timer without a record", it now needs its own test for that. Its regression list (hand-placed, legacy_upgrade) already covers the case.
- **Commit:** 79ff2622

**3. [Process] Four commits instead of three**
- The orchestrator's TDD instruction called for a RED commit before the helper. Task 1 was therefore split into a RED commit and a helper commit.

## Assumption Drift (advisory)

- **Found during:** Task 2
- **Planned:** both `test_no_download_evidence` and the test_import_credit refusal test assert the old "not downloaded by SeedSyncarr" text, and 131-07 edits both.
- **Actual:** only `test_credit_alone_never_deletes` asserts the text. `test_no_download_evidence` asserts only that the skip is terminal.
- **Why:** that is how the test was written in an earlier phase.
- **Cost if wrong:** low. 131-07's grep for the old text finds one assertion, not two. Its acceptance line about "two assertions edited" needs reading as "one edited, one optionally strengthened".

## Known Stubs

None.

## Threat Flags

None. These are test-only changes. The helpers live under `tests/`, and no production module imports them (T-131-49).

## What was not verified locally

- Linux PR CI remains the authority for the five excluded modules. None of them were touched.
- Plan 131-07 itself has not run against this seeding. Whether its switch commit ends green is a claim this plan supports, not one it proves.

## Self-Check: PASSED

- FOUND: src/python/tests/unittests/test_controller/ownership_support.py
- FOUND: src/python/tests/unittests/test_controller/test_ownership_support.py
- FOUND: commits 5a29f8d9, 49cba281, 79ff2622, 0c27c1ee
- PRUNE-07 is not marked complete in REQUIREMENTS.md. Deletion still follows the downloaded list until plan 131-07.
