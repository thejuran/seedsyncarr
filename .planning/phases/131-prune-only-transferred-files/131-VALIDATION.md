---
phase: 131
slug: prune-only-transferred-files
status: complete
nyquist_compliant: true
wave_0_complete: true
created: 2026-11-29
---

# Phase 131 — Validation Strategy

> Per-phase validation contract for feedback sampling during execution.

---

## Test Infrastructure

| Property | Value |
|----------|-------|
| **Framework** | pytest 9.x + unittest.TestCase classes, pytest-timeout (60 s), pytest-cov |
| **Config file** | `src/python/pyproject.toml` (`[tool.pytest.ini_options]`, coverage `fail_under = 88`) |
| **Quick run command** | `cd src/python && poetry run pytest tests/unittests/test_controller -q -p no:cacheprovider --ignore=tests/unittests/test_controller/test_extract/test_extract_process.py --ignore=tests/unittests/test_controller/test_scan/test_scanner_process.py` |
| **Full suite command** | `cd src/python && poetry run pytest tests/unittests tests/integration -q -p no:cacheprovider --ignore=tests/unittests/test_controller/test_extract/test_extract_process.py --ignore=tests/unittests/test_controller/test_scan/test_scanner_process.py --ignore=tests/unittests/test_ssh/test_sshcp.py --ignore=tests/unittests/test_system/test_scanner.py --ignore=tests/integration/test_lftp` then `ruff check src/python/` (whole tree) |
| **Estimated runtime** | ~5 s quick, ~120 s full |

macOS exclusions above are local-only (spawn / no sshd / no lftp); PR CI (Linux) is the authority.

Selectors written as `-k ...` alone run against `tests/unittests/test_controller/test_prune_ownership.py tests/unittests/test_controller/test_prune_ownership_gates.py tests/unittests/test_controller/test_transfer_ownership.py` (the regression list of plan 131-07 lives in the `_gates` module; the earlier scenarios and the harness in `test_prune_ownership.py`). The request-outcome tests against the real extract process are in `test_extract_process.py`, which runs in PR CI only.

---

## Sampling Rate

- **After every task commit:** Run quick run command
- **After every plan wave:** Run full suite command + whole-tree ruff
- **Before `/bm:verify-work`:** Full suite green, ruff clean, coverage ≥ 88, PR CI green
- **Max feedback latency:** 120 seconds

---

## Per-Task Verification Map

Requirement → test map (from RESEARCH.md §Validation Architecture), filled in by plan 131-09.

Commands run from `src/python` as `poetry run pytest <files> -q -p no:cacheprovider [-k ...]`. Every selector below was run against the files named on 2026-11-29 and selected at least one passing test (counts in 131-09-SUMMARY.md).

| Req / Decision | Behavior | Test Type | Automated Command | File Exists | Status |
|----------------|----------|-----------|-------------------|-------------|--------|
| PRUNE-01 | Claim on empty destination persisted before `lftp.queue`; record round-trips | unit | `pytest tests/unittests/test_controller/test_transfer_ownership.py` | `test_transfer_ownership.py` | ✅ green |
| PRUNE-01 | Record survives restart; resumed AUTO queue keeps record | unit | `pytest tests/unittests/test_controller/test_prune_ownership.py tests/unittests/test_controller/test_prune_ownership_gates.py tests/unittests/test_controller/test_transfer_ownership.py -k "restart"` | `test_prune_ownership.py`, `test_prune_ownership_gates.py`, `test_transfer_ownership.py` | ✅ green |
| PRUNE-02 | Hand-placed name/size match + legit webhook → not pruned, INFO reason | unit | `pytest tests/unittests/test_controller/test_prune_ownership.py tests/unittests/test_controller/test_prune_ownership_gates.py tests/unittests/test_controller/test_transfer_ownership.py -k "hand_placed"` | `test_prune_ownership.py`, `test_prune_ownership_gates.py`, `test_transfer_ownership.py` | ✅ green |
| PRUNE-03 | Forged webhook (auth disabled) → not pruned; HMAC-enabled forged → 401 before enqueue | unit | `pytest tests/unittests/test_controller/test_prune_ownership_gates.py -k "forged"`; `pytest tests/unittests/test_web/test_webhook_handler.py` | `test_prune_ownership_gates.py`, `tests/unittests/test_web/test_webhook_handler.py` | ✅ green |
| PRUNE-03 | Owned root without import → never scheduled | unit | `pytest tests/unittests/test_controller/test_prune_ownership_gates.py -k "no_import"` | `test_prune_ownership_gates.py` | ✅ green |
| PRUNE-04 | Legacy persist + webhooks → nothing pruned; in-flight at upgrade never eligible | unit | `pytest tests/unittests/test_controller/test_prune_ownership.py tests/unittests/test_controller/test_prune_ownership_gates.py tests/unittests/test_controller/test_transfer_ownership.py -k "legacy_upgrade or inflight_at_upgrade"` | `test_prune_ownership.py`, `test_prune_ownership_gates.py`, `test_transfer_ownership.py` | ✅ green |
| PRUNE-05 | Notice once on legacy state, never on fresh install, not repeated | unit | `pytest tests/unittests/test_controller/test_prune_ownership.py -k "upgrade_notice"` | `test_prune_ownership.py` | ✅ green |
| PRUNE-05 | CHANGELOG draft 1.8.2 carries D-09 notice | doc check | `grep -cF` of the D-09 sentence in `CHANGELOG.md` prints 1 | `CHANGELOG.md` | ✅ green |
| PRUNE-06 | Skip reason INFO once, DEBUG repeat, INFO on change | unit | `pytest tests/unittests/test_controller/test_prune_ownership_gates.py tests/unittests/test_controller/test_transfer_ownership.py -k "skip_log_dedup"` | `test_prune_ownership_gates.py`, `test_transfer_ownership.py` | ✅ green |
| PRUNE-07 | Owned transfer → import → delay → pruned; resume and extracted still pruned | unit | `pytest tests/unittests/test_controller/test_prune_ownership.py tests/unittests/test_controller/test_prune_ownership_gates.py tests/unittests/test_controller/test_transfer_ownership.py -k "owned_pruned or resume or extracted"` | `test_prune_ownership.py`, `test_prune_ownership_gates.py`, `test_transfer_ownership.py` | ✅ green |
| D-04 / D-17 | Mixed pack, mid-transfer extra file, late disk file, metadata file (`.DS_Store`/`@eaDir`) → not pruned; log names blocking file | unit | `pytest tests/unittests/test_controller/test_prune_ownership.py tests/unittests/test_controller/test_prune_ownership_gates.py tests/unittests/test_controller/test_transfer_ownership.py -k "mixed_pack or extra_file or late_disk_file or metadata"` | `test_prune_ownership.py`, `test_prune_ownership_gates.py`, `test_transfer_ownership.py` | ✅ green |
| D-14 / D-18 | Failed scan doesn't retire; absence retires; local copy gone (seedbox remains) retires; same-named later file not prunable | unit | `pytest tests/unittests/test_controller/test_prune_ownership.py tests/unittests/test_controller/test_prune_ownership_gates.py tests/unittests/test_controller/test_transfer_ownership.py -k "retire or failed_scan or local_gone"` | `test_prune_ownership.py`, `test_prune_ownership_gates.py`, `test_transfer_ownership.py` | ✅ green |
| D-19 | File replaced between scans (same name, different size/mtime/inode) → not pruned | unit (tmp_path) | `pytest tests/unittests/test_controller/test_prune_ownership_gates.py tests/unittests/test_controller/test_transfer_ownership.py -k "identity_mismatch"` | `test_prune_ownership_gates.py`, `test_transfer_ownership.py` | ✅ green |
| D-23 | Device compared within a process run, not after a restart; run boundary is the run identifier stored with each identity (no eviction can weaken it); missing, zero-inode or mistyped identity fields never match; an untouched transfer stays prunable across a restart | unit (tmp_path) | `pytest tests/unittests/test_controller/test_transfer_ownership.py -k "identity_device_policy or identity_run or identity_fail_closed"`; `pytest tests/unittests/test_controller/test_controller_persist.py -k "rejects_invalid or malformed"` | `test_transfer_ownership.py`, `test_controller_persist.py` | ✅ green |
| D-15 | Eviction at cap logs WARNING; evicted root unprunable | unit | `pytest tests/unittests/test_controller/test_prune_ownership_gates.py -k "eviction"` | `test_prune_ownership_gates.py` | ✅ green |
| D-16 | Re-grab with old import → not armed until new import | unit | `pytest tests/unittests/test_controller/test_prune_ownership.py tests/unittests/test_controller/test_prune_ownership_gates.py -k "regrab_old_import"` | `test_prune_ownership.py`, `test_prune_ownership_gates.py` | ✅ green |
| D-06 | Commit pass / import evidence / Delete Local never create ownership | unit | `pytest tests/unittests/test_controller/test_prune_ownership.py tests/unittests/test_controller/test_prune_ownership_gates.py tests/unittests/test_controller/test_transfer_ownership.py -k "never_creates"` | `test_prune_ownership.py`, `test_prune_ownership_gates.py`, `test_transfer_ownership.py` | ✅ green |
| D-20 | Abandoned claim (stop at 0 bytes, failed job, lost queue, unsaved withdrawal) is voided; queue → stop → hand-place → import → not pruned | unit (tmp_path) | `pytest tests/unittests/test_controller/test_prune_ownership.py tests/unittests/test_controller/test_prune_ownership_gates.py tests/unittests/test_controller/test_transfer_ownership.py -k "abandoned_claim"` | `test_prune_ownership.py`, `test_prune_ownership_gates.py`, `test_transfer_ownership.py` | ✅ green |
| D-21 | Empty local listing keeps the record; identity check fails closed (missing / unreadable / mismatched identity blocks deletion) | unit (tmp_path) | `pytest tests/unittests/test_controller/test_prune_ownership_gates.py tests/unittests/test_controller/test_transfer_ownership.py -k "identity_fail_closed or identity_mismatch_after_empty_listing"` | `test_prune_ownership_gates.py`, `test_transfer_ownership.py` | ✅ green |
| D-22 | Release grown by a follow-up transfer after completion is not extended and not pruned | unit (tmp_path) | `pytest tests/unittests/test_controller/test_prune_ownership.py tests/unittests/test_controller/test_prune_ownership_gates.py tests/unittests/test_controller/test_transfer_ownership.py -k "grown_release"` | `test_prune_ownership.py`, `test_prune_ownership_gates.py`, `test_transfer_ownership.py` | ✅ green |
| D-01 | Claim save failure → transfer not started, no in-memory claim; real state file with injected write failures | unit (real file) | `pytest tests/unittests/test_controller/test_prune_ownership.py -k "claim_save"` | `test_prune_ownership.py` | ✅ green |
| D-24 | Refused transfer: generic error to the user, details in the server log, nothing touched, item retryable; retry after the storage fix saves the record before lftp is asked to transfer | unit (real file) | `pytest tests/unittests/test_controller/test_prune_ownership.py -k "claim_save_retry_after_fix or claim_save_generic_error"`; `pytest tests/unittests/test_controller/test_transfer_ownership.py -k "persist_now"` | `test_prune_ownership.py`, `test_transfer_ownership.py` | ✅ green |
| D-16 | Import event queued before the re-grab command, drained after → not credited | unit | `pytest tests/unittests/test_controller/test_prune_ownership_gates.py -k "stale_queued_import"`; `pytest tests/unittests/test_controller/test_webhook_manager.py -k "not_before"` | `test_prune_ownership_gates.py`, `test_webhook_manager.py` | ✅ green |
| D-16 | Claim time is read when the claim is created, before save and submission; an import enqueued inside the lftp.queue mock's side effect is accepted | unit | `pytest tests/unittests/test_controller/test_prune_ownership.py tests/unittests/test_controller/test_prune_ownership_gates.py tests/unittests/test_controller/test_transfer_ownership.py -k "fresh_claim_time or import_during_submission"` | `test_prune_ownership.py`, `test_prune_ownership_gates.py`, `test_transfer_ownership.py` | ✅ green |
| D-03 | Extraction outputs bound to record id and owned, unchanged source archives; early results kept and applied at completion | unit (tmp_path) | `pytest tests/unittests/test_controller/test_prune_ownership.py tests/unittests/test_controller/test_transfer_ownership.py -k "unowned_source or pending_extraction"` | `test_prune_ownership.py`, `test_transfer_ownership.py` | ✅ green |
| D-03 | Multipart provenance: the extractor reports every file in the folder before each archive is read (companion `.rNN` volumes included) with a completeness flag; owned `.rar` + unowned `.r00` consumed, `.r00` removed before the result is processed → outputs not owned | unit (tmp_path) | `pytest tests/unittests/test_controller/test_prune_ownership.py tests/unittests/test_controller/test_transfer_ownership.py -k "unowned_source_multipart"`; `pytest tests/unittests/test_controller/test_extract/test_dispatch_staging.py -k "companion_volumes or request_outcome"` | `test_prune_ownership.py`, `test_transfer_ownership.py`, `test_extract/test_dispatch_staging.py` | ✅ green |
| D-03 / T-131-56 | Pending extraction results bounded per root (entries) and in total, not only by root count | unit | `pytest tests/unittests/test_controller/test_transfer_ownership.py -k "pending_extraction_bounded"` | `test_transfer_ownership.py` | ✅ green |
| D-04 | Extraction and pruning of the same item are mutually exclusive (EXTRACT under the reservation, pending guard in the Timer) | unit | `pytest tests/unittests/test_controller/test_prune_ownership.py -k "extract_race or extract_reservation"`; `pytest tests/unittests/test_controller/test_file_operation_manager.py -k "extraction_pending"` | `test_prune_ownership.py`, `test_file_operation_manager.py` | ✅ green |
| D-04 | Cross-root publication: an extraction that can write into other release folders (a single-file archive into the downloads folder; an extraction folder overlapping the downloads folder) blocks every Timer while open and is held back while any other reservation is held | unit | `pytest tests/unittests/test_controller/test_prune_ownership.py -k "extract_race_cross_root"`; `pytest tests/unittests/test_controller/test_file_operation_manager.py -k "cross_root or parked"`; `pytest tests/unittests/test_controller/test_root_reservation.py -k "any_held"` | `test_prune_ownership.py`, `test_file_operation_manager.py`, `test_root_reservation.py` | ✅ green |
| D-04 / PRUNE-07 | Extraction scope: a separate extraction folder tree does not pause unrelated roots (only the extracted item is pending); a destination that cannot be established still blocks every root (fail closed) | unit (tmp_path) | `pytest tests/unittests/test_controller/test_file_operation_manager.py -k "disjoint_folders or uncertain_blocks"` | `test_file_operation_manager.py` | ✅ green |
| PRUNE-07 / D-25 / T-131-83 | An extraction lasting beyond the re-arm limit (24) does not strand an unrelated owned and imported release: it is parked, rescheduled when the extraction ends, and pruned without another import webhook; lifecycle, import and ownership/identity are re-checked; other deferral reasons still give up after 24; the parked set is bounded and cleared on shutdown | unit | `pytest tests/unittests/test_controller/test_prune_ownership.py tests/unittests/test_controller/test_prune_ownership_gates.py -k "extract_blocked_resume"` (red-first selector `extract_blocked_resume_after_budget` in `test_prune_ownership.py`, plan 131-10; ownership re-check in `test_prune_ownership_gates.py`, plan 131-07) | `test_prune_ownership.py`, `test_prune_ownership_gates.py` | ✅ green |
| D-25 / PRUNE-07 | Parking does not depend on the reason of the last deferral (Codex round 4, HIGH): a release the model shows EXTRACTING through the whole budget is parked while its own extraction request is open and pruned after it ends without another webhook; a budget used up on mixed reasons is parked when an extraction is open at the end or held the root back earlier in that budget; a request closed just before the last fire, or between the Timer's guard and the re-read, is parked and pruned on the next cycle; a root no extraction held back at any deferral of its budget still gives up after 24 | unit | `pytest tests/unittests/test_controller/test_prune_ownership.py -k "extract_blocked_resume_model_extracting or extract_blocked_resume_mixed_reasons or extract_blocked_resume_closed_before_model or extract_blocked_resume_closed_between_checks or extract_blocked_resume_state_alone or extract_blocked_resume_other_reasons_unchanged or extract_blocked_resume_fresh_budget_forgets"` | `test_prune_ownership.py` | ✅ green |
| D-26 / T-131-84 | Extraction scope compares the two folders by device and inode as well as by resolved path: the same directory under two paths is SAME; an alias of a parent directory is OVERLAP; a missing folder, a non-directory or a failing comparison is OVERLAP | unit (tmp_path) | `pytest tests/unittests/test_controller/test_file_operation_manager.py -k "samefile_alias or samefile_ancestor or uncertain_blocks"` | `test_file_operation_manager.py` | ✅ green |
| D-26 / T-131-86 | Destination containment in the extractor: a staging or output directory that resolves outside the extraction folder is refused before extraction and again before publishing; nothing is written, published or cleaned up outside; the request ends failed and closed; a configured extraction folder that is itself a symlink is accepted | unit (tmp_path, symlinks) | `pytest tests/unittests/test_controller/test_extract/test_dispatch_staging.py -k "destination_escape"` | `test_extract/test_dispatch_staging.py` | ✅ green |
| D-25 / D-26 | Docs: `delay_seconds` row says a delete waiting for an extraction is rescheduled when it ends and other reasons still give up after 24 retries; SECURITY.md residual risk 2 states both mitigations and the remaining cases | doc check | `grep -c "cannot undo what was already written" SECURITY.md` = 1; `grep -c "Three cases remain" SECURITY.md` = 1; `grep -c "rescheduled when that extraction ends" docs/CONFIGURATION.md` = 1; `grep -c "up to 24 times, after which it is abandoned" docs/CONFIGURATION.md` = 0; `grep -c "does not prevent an extraction from writing outside its intended folder" SECURITY.md` = 1; `grep -c "does not look for symbolic links" SECURITY.md` = 0 | `SECURITY.md`, `docs/CONFIGURATION.md` | ✅ green |
| PRUNE-07 / T-131-85 | Completion race: Timer fired right after `ownership_mark_complete` and before kept extraction outputs are applied gets the transient reason, no terminal skip, and the release is pruned afterwards (deterministic two-thread interleaving) | unit (tmp_path, threads) | `pytest tests/unittests/test_controller/test_prune_ownership_gates.py tests/unittests/test_controller/test_transfer_ownership.py -k "completion_race"`; `pytest tests/unittests/test_controller/test_transfer_ownership.py -k "completion_race or pending_extraction_kept_until_applied"` | `test_prune_ownership_gates.py`, `test_transfer_ownership.py` | ✅ green |
| PRUNE-07 | Terminal extract status delivered before the completion result: item stays pending until the result is applied; owned extracted release deferred, then pruned | unit | `pytest tests/unittests/test_controller/test_file_operation_manager.py -k "status_before_result"`; `pytest tests/unittests/test_controller/test_prune_ownership.py tests/unittests/test_controller/test_prune_ownership_gates.py -k "extract_result_applied or extract_result_delay"` | `test_file_operation_manager.py`, `test_prune_ownership.py`, `test_prune_ownership_gates.py` | ✅ green |
| D-14 | Completion retry and absence counting run on scan results when the model is unchanged; no retirement without a successful local scan | unit | `pytest tests/unittests/test_controller/test_prune_ownership.py tests/unittests/test_controller/test_transfer_ownership.py -k "unchanged_model or failed_scan"` | `test_prune_ownership.py`, `test_transfer_ownership.py` | ✅ green |
| D-14 | Failed-scan time and downtime never count toward absence: success → 25 h of failures → success keeps the record; a count from before a restart is not honoured | unit | `pytest tests/unittests/test_controller/test_prune_ownership.py tests/unittests/test_controller/test_transfer_ownership.py -k "failed_scan_interval"` | `test_prune_ownership.py`, `test_transfer_ownership.py` | ✅ green |
| D-15 | `ownership_put` and both mutators validate with the loader's rules (runtime contract == load contract) | unit | `pytest tests/unittests/test_controller/test_controller_persist.py -k "rejects_invalid or reject_invalid"` | `test_controller_persist.py` | ✅ green |
| D-07 | Existing auto-delete tests seeded with ownership before the rule changes, classified by the gate they exercise (only ownership-negative tests unowned; downstream-safeguard tests owned and asserting that their safeguard ran; upstream-gate tests exempt); helpers proven against the real check; every wave ends green; migration audit in 131-09-SUMMARY.md | unit | `pytest tests/unittests/test_controller/test_ownership_support.py`; quick run command | `test_ownership_support.py`, the six pre-existing auto-delete modules | ✅ green |
| PRUNE-01 / PRUNE-07 | Whole path on a real state file (save, reload, prune) and with the real model builder | unit (real file) | `pytest tests/unittests/test_controller/test_prune_ownership_gates.py -k "real_persistence or real_model_builder"` | `test_prune_ownership_gates.py` | ✅ green |
| PRUNE-07 | Real lftp transfer (file and directory): record complete, lists exactly the transferred files with their on-disk identities, persisted to and reloaded from a real state file, `content_reason` is None | integration (PR CI only; skipped on macOS, no rar/sshd/lftp) | `pytest tests/integration/test_controller/test_controller.py -k "test_command_queue_file or test_command_queue_directory"` | `tests/integration/test_controller/test_controller.py` (assertions added by 131-09) | ⬜ pending (PR CI) |

*Status: ⬜ pending · ✅ green · ❌ red · ⚠️ flaky*

---

## Wave 0 Requirements

- [x] `tests/unittests/test_controller/test_transfer_ownership.py` — collaborator unit tests
- [x] `tests/unittests/test_controller/test_prune_ownership.py` — scenario harness (`BaseOwnershipScenarioTestCase`) and the claim, completion, extraction and exclusion scenarios through `Controller.process()` with a real `WebhookManager`
- [x] `tests/unittests/test_controller/test_prune_ownership_gates.py` — CONTEXT.md regression list for ownership-gated pruning (plan 131-07), importing the scenario harness
- [x] `tests/unittests/test_controller/ownership_support.py` + `test_ownership_support.py` — shared helper to seed an owned+complete record for existing auto-delete tests, with its own tests (plan 131-11)
- [x] Additive seeding of `BaseAutoDeleteTestCase` and ~5 other modules that rely on `downloaded` as deletion evidence, done before the rule changes (plan 131-11)
- [x] `test_controller_persist.py` additions: ownership round-trip, legacy detection, malformed tolerance, cap eviction WARNING

---

## Manual-Only Verifications

| Behavior | Requirement | Why Manual | Test Instructions |
|----------|-------------|------------|-------------------|
| lftp leaves no stray artifacts in a completed destination (else owned items never prune) | PRUNE-07 | Automated in PR CI: `tests/integration/test_controller/test_controller.py` (file and directory transfer) asserts `content_reason` is None after a real lftp transfer. The sandbox check remains only as a confirmation on the NAS filesystem | Sandbox: transfer a file and a folder, confirm the destination holds only the transferred files, then confirm the item prunes after import |
| Modification time and inode of transferred files are stable between completion and pruning on the NAS filesystem (else owned items are skipped with 'content changed since transfer') | PRUNE-07 | Needs the NAS filesystem | Sandbox: transfer a release, import it, confirm it prunes and that no 'content changed since transfer' line appears |
| Upgrade notice appears once in the real app log on existing state | PRUNE-05 | Real persist file + container restart | Sandbox: deploy over 1.8.x state, check app log once, restart, confirm no repeat |

---

## Validation Sign-Off

- [x] All tasks have `<automated>` verify or Wave 0 dependencies
- [x] Sampling continuity: no 3 consecutive tasks without automated verify
- [x] Wave 0 covers all MISSING references
- [x] No watch-mode flags
- [x] Feedback latency < 120s
- [x] `nyquist_compliant` set to true in frontmatter

**Approval:** phase gate run 2026-11-29, results in 131-09-SUMMARY.md. Local run on macOS with the five exclusions above; PR CI (Linux) remains the authority for `test_extract_process.py`, `test_scanner_process.py`, `test_sshcp.py`, `test_system/test_scanner.py`, `tests/integration/test_lftp` and the two real-transfer ownership tests in `tests/integration/test_controller/test_controller.py`; the phase is not verified until that CI run is green.
