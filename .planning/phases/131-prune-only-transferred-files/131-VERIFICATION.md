---
phase: 131-prune-only-transferred-files
verified: 2026-11-30T03:49:15Z
status: human_needed
score: 14/18 must-haves verified (4 uncertain, 0 failed)
has_blocking_gaps: false
overrides_applied: 0
deferred:
  - truth: "1.8.2 release notes with the upgrade notice are published (PRUNE-05, publication half)"
    addressed_in: "Phase 134"
    evidence: "Phase 134 success criterion 4: '1.8.2 is published to GHCR, GitHub and PyPI, with release notes that include the upgrade notice'. Phase 131 SC4 only requires the draft, which exists in CHANGELOG.md [Unreleased]."
  - truth: "Hand-placed files survive and a transferred item is still pruned, shown on a real deployment against the release image"
    addressed_in: "Phase 134"
    evidence: "Phase 134 success criterion 2 (REL-09): 'On the sandbox, against the exact release image digest: hand-placed files survive a legitimate import webhook and a forged one ... and an item SeedSyncarr transferred is still pruned after import'."
human_verification:
  - test: "Open the phase PR and let Linux PR CI run. Confirm these pass (not skip): tests/integration/test_controller/test_controller.py::TestController::test_command_queue_file and ::test_command_queue_directory, all 10 tests in tests/unittests/test_controller/test_extract/test_extract_process.py, the full Python suite, and the ruff gate."
    expected: "All green. The two integration tests prove, with real lftp, real scanners, the real model builder and a real state file, that a finished transfer has a complete ownership record listing exactly the transferred files, that the record reads back from disk, and that the prune check finds nothing unowned in the destination (so lftp leaves no stray files that would block pruning)."
    why_human: "No PR exists yet for this branch (gh pr list returns none), so Linux CI has not run. These tests skip or cannot run on macOS (no rar/sshd/lftp; spawn start-up). They are the only proof of PRUNE-01 and PRUNE-07 against a real transfer; everything local uses a mocked lftp."
  - test: "Owner ruling on review item SA-01. Scenario: SeedSyncarr queues a single-file item, the transfer is stopped and leaves its temporary file (name.lftp) behind, a person then copies the finished file in by hand under the same name, and Sonarr/Radarr imports it. Decide: (a) accept as a documented residual and tighten the SECURITY.md wording to cover a leftover temp of any size including empty, or (b) require a fix before release (for example: a single-file record cannot be marked complete while its temp file is still on disk)."
    expected: "A written ruling. If (b), this becomes a blocking gap on success criterion 2 / PRUNE-02 and needs a gap-closure plan."
    why_human: "This is a product decision about what counts as 'SeedSyncarr transferred it'. The verifier reproduced the behaviour: in this sequence the hand-placed copy IS deleted after import (both with an empty temp and with a partial temp). The code follows decision D-20 as written ('void the claim once ... nothing it wrote is on disk'; the temp file is something it wrote), and SECURITY.md residual 1 already describes the partial-file form. Neither D-20 nor the docs say whether an empty leftover temp counts, and D-20's own named scenario is 'stop at 0 bytes'. Directory releases are not affected (a leftover temp inside the folder blocks pruning)."
  - test: "Decide routing for the three code-review warnings WR-01, WR-02, WR-03 (all confirmed present by the verifier): fix in this phase before the PR merges, or park to backlog."
    expected: "A routing decision for each. None of them deletes anything it should not; each one makes pruning or extraction silently stop working in a specific case."
    why_human: "Priority call. WR-01: a re-queued release can be recorded complete too early and then never be pruned. WR-02: one unexpected extractor error can pause all pruning until restart, with no clear log line. WR-03: an automatic extraction that collides with another operation on the same release is refused once and never retried, so a rar-only release may not be imported until extracted by hand."
---

# Phase 131: Prune Only Transferred Files Verification Report

**Phase Goal:** A local item is pruned only when SeedSyncarr holds its own durable record of having transferred it; an import webhook, the legacy downloaded list or a name/size match never authorizes deletion on its own.
**Verified:** 2026-11-30T03:49:15Z
**Status:** human_needed
**Re-verification:** No — initial verification

## Verdict in plain terms

The core safety change is real and enforced in the code, not just claimed. Both places that used to decide a deletion from the legacy "downloaded" list now require SeedSyncarr's own ownership record, and a second check confirms every file on disk is one it transferred or extracted, unchanged. The verifier disabled those two checks temporarily (in a scratch copy of the test run, not in the repo) and 9 of the 10 selected regression tests failed, which shows the tests genuinely depend on the fix.

Nothing was found that fails outright. Three things stop this from being a clean pass:

1. **Linux CI has not run.** The only tests that exercise a real transfer cannot run on this Mac. PRUNE-01 and PRUNE-07 are unproven against real lftp until the PR's CI is green.
2. **One reproduced deletion path needs an owner ruling (SA-01).** A hand-placed single file is deleted after import if SeedSyncarr had earlier started and stopped its own transfer of that same item and left its temp file behind. See human verification item 2.
3. **Three confirmed robustness warnings** where pruning or extraction can silently stop working. None deletes the wrong thing.

## Goal Achievement

### Observable Truths

Roadmap success criteria (the contract) first, then plan-level must-haves grouped by plan. Plan frontmatter carries roughly 110 individual truths; they are grouped here and every group was checked against code and by running the tests that encode it.

| # | Truth | Status | Evidence |
|---|-------|--------|----------|
| 1 | SC1: a finished transfer gets a record that survives a restart, and is still pruned after import and the safety delay | ? UNCERTAIN (unverifiable_runtime) | Unit level is solid: `test_real_persistence_owned_pruned` saves a real state file, rebuilds the controller from it and prunes; `test_real_model_builder` runs queue, claim, completion and prune through the real ModelBuilder; `test_owned_pruned_and_record_retired` passes. Claim is saved before lftp is called (`command_processor.py:221-252`). Not proven with real lftp: the two integration tests skip locally and CI has not run. |
| 2 | SC2: a hand-placed name/size match is never pruned after a legitimate or forged webhook; every deletion needs record + import; failed-auth webhook rejected before processing; regression test red before, green after | ✓ VERIFIED (SA-01 escalated separately, row 7) | Webhook arm gate `controller.py:1135-1141` and Timer gate `controller.py:1612-1616` call `record_reason`; `downloaded_file_names` is no longer read for deletion eligibility. `test_hand_placed_after_import_not_pruned`, `test_forged_import_auth_off_not_pruned`, `test_real_persistence_hand_placed`, `test_owned_no_import_never_scheduled` pass. 401 before queueing: `web/handler/webhook.py:97,102`, `test_full_request_with_invalid_signature_returns_401` passes. Mutation check: with both gates forced open, the hand-placed, forged, legacy, in-flight, mixed-pack, abandoned and real-model tests all fail. |
| 3 | SC3: strict upgrade; legacy list never grants eligibility; nothing pre-upgrade is pruned | ✓ VERIFIED | `ControllerPersist.from_str` builds ownership only from the `ownership` key (`controller_persist.py:534-535`); records are created only in `TransferOwnership.claim` into a provably empty destination (`transfer_ownership.py:261-317`). `test_legacy_upgrade_nothing_pruned`, `test_inflight_at_upgrade_never_eligible`, `test_hand_placed_import_evidence_never_creates_record` pass. |
| 4 | SC4: first startup after upgrade logs the one-time notice; draft 1.8.2 notes carry the same notice | ✓ VERIFIED | `_PRUNING_UPGRADE_NOTICE` (`controller.py:51-56`) is the owner's D-09 text; logged when `legacy_upgrade` is set, then cleared and saved (`controller.py:209-216`). Four tests pass: logged once on legacy state, not repeated after restart, not on fresh install, logged again only if the marker save failed. CHANGELOG.md `[Unreleased]` carries the identical sentence plus the reason. Publication is Phase 134. |
| 5 | SC5: a prune skipped for lack of a record is logged with that reason | ✓ VERIFIED | `log_skip` (`transfer_ownership.py:877-885`): "Auto-delete skipped for '<name>': no SeedSyncarr ownership record; local copy left in place", INFO first time, DEBUG on repeat, names sanitized. Called at both gates. `test_skip_log_dedup_info_then_debug`, `test_skip_log_crlf_name_sanitized` pass. |
| 6 | Scope note: stale safety-delay comment corrected, comment only | ✓ VERIFIED | `controller.py:31-37` now says "At the default 60 s delay this waits ~24 min". |
| 7 | D-20 (plan 02/05/07): an abandoned claim must not later authorize pruning a same-named hand-placed copy | ? UNCERTAIN (insufficient_spec) | The named case (nothing on disk) is voided after two checks and at startup; `test_abandoned_claim_hand_placed` passes. But when the stopped single-file transfer leaves `name.lftp` behind, the claim is kept by design (`_destination_is_empty`, `transfer_ownership.py:203-206`), the hand-placed file is then marked complete and pruned. Verifier probe through the real controller harness: record kept after 4 idle cycles, record complete after hand-placement, timer armed, `delete_local` called once, for both a 0-byte and a 4-byte temp. D-20 does not define whether an empty leftover temp is "something it wrote". Owner ruling requested. |
| 8 | Plan 01: durable ownership section, validated load and writes, caps with WARNING, legacy flag, thread-safe save | ✓ VERIFIED | `controller_persist.py` ownership API and caps (`OWNERSHIP_MAX_FILES_PER_ROOT`, `OWNERSHIP_MAX_TOTAL_FILES`), eviction WARNING naming the item; `test_controller_persist.py` passes in full. |
| 9 | Plan 02: claim only into an empty destination, resume keeps record, identity captured once, revocation, retirement, fail-safe disk probes | ✓ VERIFIED | Read `claim`, `mark_complete`, `_identity_matches`, `reconcile`, `void_abandoned_at_startup`; all error paths return "not empty" / "not verified". `test_transfer_ownership.py` passes. |
| 10 | Plan 03: prune eligibility needs every on-disk file owned and unchanged; metadata files block; fail closed | ✓ VERIFIED | `content_reason` (`transfer_ownership.py:813-875`) returns None only after every entry is positively matched; any exception returns "local folder could not be read". Mixed-pack, subtitle, `.DS_Store`, identity-mismatch tests pass. |
| 11 | Plan 04: claim and save before every transfer start; refused transfer on save failure; startup voiding; Delete Local retires the record | ✓ VERIFIED | `command_processor.py:214-267` (claim inside reservation, `persist_now`, rollback, generic user message), `:376` retire on Delete Local; `controller.py:364-366`. Tests pass. |
| 12 | Plan 05: pipeline marks completion, revokes and retires records each scan cycle | ✓ VERIFIED (WR-01 noted) | `model_pipeline.py:500-610` wired to the same `TransferOwnership` instance. Warning WR-01 confirmed: `mark_complete` runs at line 581 before the in-flight set is computed at 588. Fail-safe. |
| 13 | Plan 06: extractor reports outputs and inputs under the record id; one outcome per request; containment checks | ? UNCERTAIN (unverifiable_runtime) | `dispatch.py` containment and snapshot code present; `test_dispatch.py` and `test_dispatch_staging.py` pass locally. The request-outcome tests against the real extract process (`test_extract_process.py`, 10 tests collected) cannot run on macOS. Pending CI. |
| 14 | Plan 07: both gates switched; regression list; stale import rejected after re-grab; dry-run truthful | ✓ VERIFIED | All 41 tests in `test_prune_ownership_gates.py` pass; `webhook_manager.py:122-123` rejects events enqueued before the claim time. |
| 15 | Plan 08: docs match the code; residual risks stated; no zero-risk claim | ✓ VERIFIED | SECURITY.md lines 44-56 read in full: five residuals, "does not claim zero data-loss risk"; README lines 86, 184, 226 and CONFIGURATION.md lines 169-171 match the enforced rule. No internal `D-NN`/`T-131` identifiers and no "24 hours" promise in the three user docs. |
| 16 | Plan 09: real-transfer ownership assertions and phase gate | ? UNCERTAIN (unverifiable_runtime) | Assertions exist in the integration test diff and are substantive (exact file set, per-file identity vs `os.lstat`, reload from disk, `content_reason` is None). They have never executed. Local gate re-run by the verifier: controller + web unit suites 1845 passed; whole-tree ruff clean. |
| 17 | Plan 10: extraction and pruning mutually exclusive per folder; blocked prunes parked and resumed; bounded request table | ✓ VERIFIED (WR-02, WR-03 noted) | Extraction guard at `controller.py:1657-1675`; parked-waiter tests (`extract_blocked_resume_*`, `extraction_pending_*`) pass. Warnings WR-02 and WR-03 confirmed in code. |
| 18 | Plan 11: existing auto-delete tests seeded with ownership; helpers unreachable from production | ✓ VERIFIED | No file outside `tests/` references `ownership_support`; `test_ownership_support.py` passes. |

**Score:** 14/18 truths verified, 4 uncertain (3 pending Linux CI, 1 needing an owner ruling), 0 failed.

### Deferred Items

| # | Item | Addressed In | Evidence |
|---|------|-------------|----------|
| 1 | Publishing the 1.8.2 release notes with the upgrade notice | Phase 134 | Phase 134 SC4 |
| 2 | Real-deployment proof (hand-placed survives; transferred item still pruned) | Phase 134 | Phase 134 SC2 / REL-09 |

### Required Artifacts

| Artifact | Expected | Status | Details |
|----------|----------|--------|---------|
| `src/python/controller/transfer_ownership.py` | Single writer of ownership records; claim, completion, eligibility, retirement | ✓ VERIFIED | 1037 lines, substantive; constructed once in `Controller.__init__` and injected into CommandProcessor, ModelPipeline and the auto-delete path |
| `src/python/controller/controller_persist.py` | Durable `ownership` section, caps, legacy flag | ✓ VERIFIED | Loaded in `from_str`, written in `to_str` |
| `src/python/controller/controller.py` | Record gate, content gate, notice, comment fix | ✓ VERIFIED | Gates at 1135-1141, 1612-1616, 1728-1737 |
| `src/python/controller/command_processor.py` | Claim before queue, save-or-refuse | ✓ VERIFIED | 214-267 |
| `src/python/controller/model_pipeline.py` | Completion and reconcile passes | ✓ VERIFIED | Wired; WR-01 ordering defect |
| `src/python/controller/extract/dispatch.py`, `extract_process.py`, `file_operation_manager.py` | Extraction outputs bound to record; request table | ⚠ PARTIAL | Present and wired; process-level tests pending CI; WR-02 |
| `src/python/tests/unittests/test_controller/test_prune_ownership_gates.py` | Owner's regression list | ✓ VERIFIED | 41 tests, mutation-sensitive |
| `src/python/tests/integration/test_controller/test_controller.py` | Real-transfer ownership proof | ? NOT YET RUN | Skips locally |
| `CHANGELOG.md`, `README.md`, `SECURITY.md`, `docs/CONFIGURATION.md` | Draft notice and accurate eligibility wording | ✓ VERIFIED | |

### Key Link Verification

| From | To | Via | Status | Details |
|------|----|----|--------|---------|
| QUEUE command (auto and manual) | ownership record on disk | `claim` then `persist_now` before `lftp_manager.queue` | WIRED | Refuses the transfer when the save fails |
| Import webhook accept | auto-delete Timer | `record_reason` gate before `__schedule_auto_delete` | WIRED | Import alone never arms |
| Timer fire | `delete_local` | record gate, lifecycle guards, extraction guard, `content_reason` | WIRED | Deletes `local_path/root`, never a path taken from the record |
| Scan cycle | record completion / revocation | `_apply_ownership_observations` to `mark_complete` and `reconcile` | WIRED | WR-01 ordering |
| Extract result | record's extraction outputs | `add_extracted` with record id | WIRED | Process-level proof pending CI |
| Legacy state file | upgrade notice | `legacy_upgrade` flag to `logger.warning` | WIRED | Once only |
| Failed-auth webhook | rejection before queueing | `web/handler/webhook.py` 401 | WIRED | Unchanged from before the phase |

### Data-Flow Trace (Level 4)

Not applicable: the phase adds no component that renders dynamic data. The equivalent check, that the record deciding a deletion comes from the real state file and not from test seeding, is covered by `test_real_persistence_owned_pruned` and `test_real_model_builder`.

### Behavioral Spot-Checks

| Behavior | Command | Result | Status |
|----------|---------|--------|--------|
| Controller and web unit suites | `poetry run pytest tests/unittests/test_controller tests/unittests/test_web -q` (macOS exclusions) | 1845 passed, 202 subtests passed | ✓ PASS |
| Lint gate | `uvx ruff@0.15.22 check .` in `src/python` | All checks passed | ✓ PASS |
| Regression tests detect removal of the fix | Same tests with `record_reason` and `content_reason` forced to "eligible" via a scratch plugin | 9 failed, 1 passed (the owned-item test, as expected) | ✓ PASS |
| SA-01 scenario | Scratch probe subclassing the phase's own harness | Hand-placed copy deleted (0-byte and partial temp) | ⚠ CONFIRMED, see row 7 |
| Real-transfer integration tests | `test_command_queue_file`, `test_command_queue_directory` | Skip on macOS | ? SKIP, pending CI |
| Extract process tests | `test_extract_process.py` | 10 collected, cannot run on macOS | ? SKIP, pending CI |

The mutation plugin and the SA-01 probe live outside the repository, in the session scratchpad; the working tree is unchanged.

### Probe Execution

Step 7c: SKIPPED. The phase declares no `probe-*.sh` scripts.

### Requirements Coverage

All seven IDs appear in plan frontmatter; none is orphaned.

| Requirement | Source Plans | Description | Status | Evidence |
|-------------|-------------|-------------|--------|----------|
| PRUNE-01 | 01, 02, 04, 05, 09 | Durable transfer record that survives restarts | ? NEEDS HUMAN (CI) | Implemented and unit-proven with a real state file; real-lftp proof pending. Leaving it unchecked in REQUIREMENTS.md is correct. |
| PRUNE-02 | 02, 03, 04, 07, 10 | Pruned only with a transfer record; hand-placed match never pruned | ✓ SATISFIED, with SA-01 ruling outstanding | Rows 2, 10, 14. If the owner rules SA-01 must be closed, this reverts to blocked. |
| PRUNE-03 | 07, 09 | Deletion needs provenance and import; failed-auth webhook rejected | ✓ SATISFIED | Row 2 |
| PRUNE-04 | 01, 07 | Legacy list never grants eligibility | ✓ SATISFIED | Row 3 |
| PRUNE-05 | 01, 04, 08 | Upgrade explained in app log and release notes | ✓ SATISFIED for this phase's half | Log notice and draft notes verified (row 4). Publication is Phase 134, so the unchecked box in REQUIREMENTS.md is correct until then. |
| PRUNE-06 | 03, 07 | Skipped prune logged with reason | ✓ SATISFIED | Row 5 |
| PRUNE-07 | 05, 06, 07, 09, 10, 11 | Transferred items still pruned as before | ? NEEDS HUMAN (CI) | Unit-proven for plain, resumed and extracted releases; real-transfer and extract-process proof pending. WR-01 and WR-02 are narrow cases where it would not hold. |

### Anti-Patterns Found

No `TBD`, `FIXME`, `XXX`, `TODO` or `HACK` markers in any file changed by the phase. No stubs or placeholder returns in the production modules.

| File | Line | Pattern | Severity | Impact |
|------|------|---------|----------|--------|
| `src/python/controller/model_pipeline.py` | 580-589 | WR-01: completion recorded before checking whether lftp still holds the item | ⚠ Warning | A re-queued release can be recorded complete with a partial file list and then never be pruned. Nothing wrongly deleted. |
| `src/python/controller/extract/dispatch.py` | 259-292 | WR-02: worker catches only `ExtractError`; any other error leaves the request open | ⚠ Warning | With overlapping or same-folder extraction, all pruning pauses until restart, with only a one-time INFO line. Nothing wrongly deleted. |
| `src/python/controller/command_processor.py` / `auto_queue.py` | 327-339 / 383-421 | WR-03: auto-extract is refused with 409/503 and never retried | ⚠ Warning | Rare; a rar-only release may stay unextracted and so not import until extracted by hand. A behaviour regression outside the phase goal. |
| `src/python/controller/transfer_ownership.py` | 203-206, 764-768 | SA-01: leftover temp keeps a single-file claim alive | ⚠ Warning, owner ruling | Reproduced deletion of a hand-placed copy in one specific sequence. |
| `src/python/controller/transfer_ownership.py` | 370-376 | IN-01: unused public query methods | ℹ Info | Dead API on a safety boundary |
| `src/python/controller/controller.py` | 1627-1636 | IN-03: dry-run skips lifecycle guards | ℹ Info | Dry-run can disagree with a real run in transient states |
| `src/python/controller/transfer_ownership.py` | 1012-1037 | IN-04: startup voiding with an empty (possibly late-mounted) downloads folder | ℹ Info | An interrupted own transfer can lose eligibility after a restart with a late mount. Fail-safe. |

The pre-existing `test_app_process.py` failures on macOS reproduce on the base commit 050af3b1 and are not counted.

### Human Verification Required

### 1. Linux PR CI

**Test:** Open the phase PR and confirm CI is green, specifically `test_command_queue_file`, `test_command_queue_directory`, the 10 tests in `test_extract_process.py`, the full suite and ruff.
**Expected:** All pass, none skipped on Linux.
**Why human:** No PR exists yet; these tests cannot run on macOS. They are the only proof of PRUNE-01 and PRUNE-07 against a real transfer. After they pass, check PRUNE-01 and PRUNE-07 in REQUIREMENTS.md.

### 2. Owner ruling on SA-01

**Test:** Decide whether the following is acceptable: SeedSyncarr starts transferring a single-file item, the transfer is stopped and leaves its temp file, a person copies the finished file in by hand, the import arrives, and SeedSyncarr deletes the hand-placed copy.
**Expected:** Either "accept and document" (tighten SECURITY.md residual 1 so it plainly covers a leftover temp of any size) or "fix before release" (which makes this a blocking gap on SC2 / PRUNE-02).
**Why human:** Product decision. The behaviour is reproduced and deterministic at the controller level. Whether real lftp leaves a temp file when stopped before the first byte could not be checked locally; a stop mid-transfer leaving a partial temp is the ordinary case. The record in this path is a genuine SeedSyncarr claim for a transfer of that item, so the letter of "every deletion needs the transfer record and a matching import" holds; the question is whether that is what the owner means by "transferred it". Only single-file items are affected.

### 3. Routing for WR-01, WR-02, WR-03

**Test:** Choose fix-now or backlog for each.
**Expected:** A decision per warning.
**Why human:** Priority and release-risk call. All three are fail-safe for deletion. WR-02 and WR-03 are the ones a user would notice (pruning silently paused; a release not extracted), and each fix is small.

### Gaps Summary

No blocking gaps. No must-have failed.

The phase goal is achieved in the code as far as it can be shown on this machine: a deletion now requires SeedSyncarr's own durable record plus a matching import, the legacy list and name/size matching no longer authorize anything, the upgrade notice is logged once and drafted in the release notes, and skipped prunes are logged with their reason. The regression tests fail when the fix is removed.

The status is `human_needed` rather than `passed` for three reasons: the real-transfer and extract-process proofs wait on Linux CI; SA-01 is a reproduced path in which a hand-placed single file is deleted and it needs an owner decision; and three confirmed fail-safe warnings need routing. If the owner rules that SA-01 must be closed, treat it as a blocking gap on success criterion 2 and route it through gap planning.

---

_Verified: 2026-11-30T03:49:15Z_
_Verifier: Claude (bm-verifier)_
