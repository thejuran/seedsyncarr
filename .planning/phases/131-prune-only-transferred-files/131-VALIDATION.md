---
phase: 131
slug: prune-only-transferred-files
status: draft
nyquist_compliant: false
wave_0_complete: false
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

---

## Sampling Rate

- **After every task commit:** Run quick run command
- **After every plan wave:** Run full suite command + whole-tree ruff
- **Before `/bm:verify-work`:** Full suite green, ruff clean, coverage ≥ 88, PR CI green
- **Max feedback latency:** 120 seconds

---

## Per-Task Verification Map

Filled in by the planner and executor per task. Requirement → test map (from RESEARCH.md §Validation Architecture):

| Req / Decision | Behavior | Test Type | Automated Command | File Exists | Status |
|----------------|----------|-----------|-------------------|-------------|--------|
| PRUNE-01 | Claim on empty destination persisted before `lftp.queue`; record round-trips | unit | `pytest tests/unittests/test_controller/test_transfer_ownership.py -x` | ❌ W0 | ⬜ pending |
| PRUNE-01 | Record survives restart; resumed AUTO queue keeps record | unit | `pytest .../test_prune_ownership.py -k restart -x` | ❌ W0 | ⬜ pending |
| PRUNE-02 | Hand-placed name/size match + legit webhook → not pruned, INFO reason | unit | `-k hand_placed` | ❌ W0 | ⬜ pending |
| PRUNE-03 | Forged webhook (auth disabled) → not pruned; HMAC-enabled forged → 401 before enqueue | unit | `-k forged`; `pytest tests/unittests/test_web/test_webhook_handler.py -x` | ❌ / ✅ | ⬜ pending |
| PRUNE-03 | Owned root without import → never scheduled | unit | `-k no_import` | ❌ W0 | ⬜ pending |
| PRUNE-04 | Legacy persist + webhooks → nothing pruned; in-flight at upgrade never eligible | unit | `-k "legacy_upgrade or inflight_at_upgrade"` | ❌ W0 | ⬜ pending |
| PRUNE-05 | Notice once on legacy state, never on fresh install, not repeated | unit | `-k upgrade_notice` | ❌ W0 | ⬜ pending |
| PRUNE-05 | CHANGELOG draft 1.8.2 carries D-09 notice | doc check | `grep -F` on D-09 text in `CHANGELOG.md` | ❌ | ⬜ pending |
| PRUNE-06 | Skip reason INFO once, DEBUG repeat, INFO on change | unit | `-k skip_log_dedup` | ❌ W0 | ⬜ pending |
| PRUNE-07 | Owned transfer → import → delay → pruned; resume and extracted still pruned | unit | `-k "owned_pruned or resume or extracted"` | ❌ W0 | ⬜ pending |
| D-04 / D-17 | Mixed pack, mid-transfer extra file, late disk file, metadata file (`.DS_Store`/`@eaDir`) → not pruned; log names blocking file | unit | `-k "mixed_pack or extra_file or late_disk_file or metadata"` | ❌ W0 | ⬜ pending |
| D-14 / D-18 | Failed scan doesn't retire; absence retires; local copy gone (seedbox remains) retires; same-named later file not prunable | unit | `-k "retire or failed_scan or local_gone"` | ❌ W0 | ⬜ pending |
| D-19 | File replaced between scans (same name, different size/mtime/inode) → not pruned | unit (tmp_path) | `-k identity_mismatch` | ❌ W0 | ⬜ pending |
| D-15 | Eviction at cap logs WARNING; evicted root unprunable | unit | `-k eviction` | ❌ W0 | ⬜ pending |
| D-16 | Re-grab with old import → not armed until new import | unit | `-k regrab_old_import` | ❌ W0 | ⬜ pending |
| D-06 | Commit pass / import evidence / Delete Local never create ownership | unit | `-k never_creates` | ❌ W0 | ⬜ pending |
| D-20 | Abandoned claim (stop at 0 bytes, failed job, lost queue, unsaved withdrawal) is voided; queue → stop → hand-place → import → not pruned | unit (tmp_path) | `-k abandoned_claim` | ❌ W0 | ⬜ pending |
| D-21 | Empty local listing keeps the record; identity check fails closed (missing / unreadable / mismatched identity blocks deletion) | unit (tmp_path) | `-k "identity_fail_closed or identity_mismatch_after_empty_listing"` | ❌ W0 | ⬜ pending |
| D-22 | Release grown by a follow-up transfer after completion is not extended and not pruned | unit (tmp_path) | `-k grown_release` | ❌ W0 | ⬜ pending |
| D-01 | Claim save failure → transfer not started, no in-memory claim; real state file with injected write failures | unit (real file) | `-k claim_save` | ❌ W0 | ⬜ pending |
| D-16 | Import event queued before the re-grab command, drained after → not credited | unit | `-k stale_queued_import`; `pytest tests/unittests/test_controller/test_webhook_manager.py -k not_before` | ❌ W0 | ⬜ pending |
| D-03 | Extraction outputs bound to record id and owned, unchanged source archives; early results kept and applied at completion | unit (tmp_path) | `-k "unowned_source or pending_extraction"` | ❌ W0 | ⬜ pending |
| D-04 | Extraction and pruning of the same item are mutually exclusive (EXTRACT under the reservation, pending guard in the Timer) | unit | `-k "extract_race or extract_reservation"`; `pytest tests/unittests/test_controller/test_file_operation_manager.py -k extraction_pending` | ❌ W0 | ⬜ pending |
| D-14 | Completion retry and absence counting run on scan results when the model is unchanged; no retirement without a successful local scan | unit | `-k "unchanged_model or failed_scan"` | ❌ W0 | ⬜ pending |
| PRUNE-01 / PRUNE-07 | Whole path on a real state file (save, reload, prune) and with the real model builder | unit (real file) | `-k "real_persistence or real_model_builder"` | ❌ W0 | ⬜ pending |
| PRUNE-07 | Real lftp transfer (file and directory): record complete, persisted, `content_reason` is None | integration (PR CI only; not runnable on macOS) | `pytest tests/integration/test_controller/test_controller.py -k "test_command_queue_file or test_command_queue_directory"` | ✅ (assertions added by 131-09) | ⬜ pending |

*Status: ⬜ pending · ✅ green · ❌ red · ⚠️ flaky*

---

## Wave 0 Requirements

- [ ] `tests/unittests/test_controller/test_transfer_ownership.py` — collaborator unit tests
- [ ] `tests/unittests/test_controller/test_prune_ownership.py` — CONTEXT.md regression list through `Controller.process()` with a real `WebhookManager`
- [ ] Shared helper to seed an owned+complete record for migrated auto-delete tests
- [ ] Migration of `BaseAutoDeleteTestCase` and ~5 other modules that rely on `downloaded` as deletion evidence
- [ ] `test_controller_persist.py` additions: ownership round-trip, legacy detection, malformed tolerance, cap eviction WARNING

---

## Manual-Only Verifications

| Behavior | Requirement | Why Manual | Test Instructions |
|----------|-------------|------------|-------------------|
| lftp leaves no stray artifacts in a completed destination (else owned items never prune) | PRUNE-07 | Needs real lftp + seedbox; macOS can't run lftp tests | Sandbox: transfer a file and a folder, confirm the destination holds only the transferred files, then confirm the item prunes after import |
| Upgrade notice appears once in the real app log on existing state | PRUNE-05 | Real persist file + container restart | Sandbox: deploy over 1.8.x state, check app log once, restart, confirm no repeat |

---

## Validation Sign-Off

- [ ] All tasks have `<automated>` verify or Wave 0 dependencies
- [ ] Sampling continuity: no 3 consecutive tasks without automated verify
- [ ] Wave 0 covers all MISSING references
- [ ] No watch-mode flags
- [ ] Feedback latency < 120s
- [ ] `nyquist_compliant: true` set in frontmatter

**Approval:** pending
