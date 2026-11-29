# Phase 131: Prune Only Transferred Files - Research

**Researched:** 2026-11-29
**Domain:** Python controller internals: durable transfer ownership, auto-delete eligibility gating, persist schema migration, upgrade logging
**Confidence:** HIGH (all findings come from reading this repo's code; no external libraries involved)

<user_constraints>
## User Constraints (from CONTEXT.md)

### Locked Decisions

#### What counts as transferred (ownership)
- **D-01:** Ownership is recorded durably **before** SeedSyncarr starts a transfer into a new, empty destination. Ownership follows from that pre-start record, not from seeing a transfer complete.
- **D-02:** A resumed transfer keeps pruning eligibility only if its ownership record already exists, so SeedSyncarr's own transfers interrupted by a restart or stop/resume stay eligible. If SeedSyncarr completes a partial copy that was already present without a record (placed by hand, by another tool, or by an older version), the item never becomes prunable.
- **D-03:** Ownership is per file. It covers the files SeedSyncarr transferred under a valid ownership record, plus extraction outputs SeedSyncarr records itself creating from archives that have valid transfer ownership. It never covers pre-existing files or files extracted by another tool.
- **D-04:** Whole-folder pruning needs provenance covering **every** file it would delete. If any file in the folder lacks transfer or extraction provenance, the whole folder is left alone and the reason is logged. This applies to mixed packs (some episodes already present locally), even if SeedSyncarr later completes the pack, and to files added mid-transfer by another tool or by hand (for example Bazarr subtitles). Owning the destination folder does not grant ownership of files added to it.
- **D-05:** A transfer that started under the old version and finishes after the upgrade counts as pre-upgrade: no trustworthy ownership record, not eligible, manual cleanup. Only transfers started under the new version are eligible.
- **D-06:** Ownership is a new, separate durable record. The legacy `downloaded` list keeps its existing jobs (preventing re-downloads, the UI's DOWNLOADED state, the absence/re-grab lifecycle) but never grants pruning eligibility (PRUNE-04). Name/size matching, import evidence, and manual-delete membership must never create or recreate an ownership record.
- **D-07:** Every deletion still needs both ownership and a matching import (PRUNE-03). Existing safeguards stay in place: the completion gate, the coverage check, the re-arm and defer logic, the state guard, and the safety delay.

#### Upgrade notice (PRUNE-05)
- **D-08:** The notice is logged once, on the first startup that upgrades **existing** state. A marker is then persisted so restarts don't repeat it. Fresh installs get no legacy-cleanup notice. The release notes are the lasting reference.
- **D-09:** The notice is generic and needs no folder scan. Use this wording (the owner's text; minor edits allowed for log formatting only):
  > "Pruning safety upgrade: existing files without a SeedSyncarr ownership record will no longer be automatically deleted, including partial downloads started before this upgrade. Review and clean up these files manually when appropriate. New transfers recorded by SeedSyncarr remain eligible for pruning after import."
- **D-10:** The draft 1.8.2 release notes (CHANGELOG) carry the same notice. Publication happens in Phase 134.

#### Skipped-prune message (PRUNE-06)
- **D-11:** When an imported item isn't pruned for lack of ownership, log at **INFO**, once per item per reason, naming the item and the specific reason (for example no SeedSyncarr ownership record, or unowned content in the folder). Repeated checks with the same reason go to DEBUG. Log again at INFO if the reason changes.
- **D-12:** Pre-upgrade items are logged the same way. Use "no SeedSyncarr ownership record" unless the item is reliably known to have started before the upgrade. Don't add migration tracking just to change the wording.
- **D-13:** Log values that come from webhooks or the remote scanner are sanitized (CWE-117, `sanitize_log_value`), as with existing log lines.

#### Record lifetime
- **D-14:** An ownership record is retired when its item is **confirmed** gone: pruned, deleted, or absent from both the seedbox and the local folder under the existing absence rules. A failed scan or a temporarily unavailable folder doesn't count as gone.
- **D-15:** If a record is evicted at the capacity limit, log it visibly (not just at DEBUG). Eviction fails safe: the item becomes unprunable, and nothing (including name/size matching) recreates its record.
- **D-16:** Each transfer gets a fresh record. After confirmed deletion the old record is retired. A re-grab writes new ownership before transferring into an empty destination, and becomes eligible only after verified completion. Resuming the same interrupted transfer keeps its existing record. Import confirmations from before the re-grab must not authorize pruning the new transfer.
- **D-17 (owner decision 2026-11-29, post-research):** D-04 stays strict with no metadata exceptions. NAS/OS metadata files (`@eaDir`, `.DS_Store`, `Thumbs.db`, etc.) count as untransferred content: they block pruning and the INFO skip log names the blocking file. No deletion allowlist.
- **D-18 (owner decision 2026-11-29, extends D-14):** Once SeedSyncarr observes that a completed owned item's local copy is gone, it revokes that record's permission to delete, even if the seedbox copy remains. A later same-named file must not inherit the old record.
- **D-19 (owner decision 2026-11-29):** Before pruning, each file on disk must match the recorded identity of the file SeedSyncarr transferred: at minimum size plus modification time captured at transfer completion; inode/device too where available. Any mismatch counts as unowned content. Name match alone never authorizes deletion.
- **D-20 (orchestrator ruling 2026-11-29, follows from PRUNE-02/D-06):** An incomplete ownership record whose transfer is abandoned (stopped before writing, lftp job failed after acceptance, queue lost on restart) must be voided once no transfer is in flight and nothing it wrote is on disk, so a later hand-placed copy is never marked complete. Regression test: queue, stop at 0 bytes, hand-place, import, not pruned (red before fix).
- **D-21 (owner decision 2026-11-29, empty-folder limit of D-18):** A successful but empty local scan does not revoke records immediately. Accepted with two conditions: (a) D-19 fails closed (a missing, unreadable or mismatched identity always blocks deletion); (b) docs describe the limit precisely and promise no 24-hour maximum while the seedbox copy remains.
- **D-22 (owner decision 2026-11-29, grown releases):** Fail safe. Identity records are captured once and never extended; a file added by a follow-up transfer after verified completion blocks pruning of the whole folder, with the reason logged. Named regression test plus a docs sentence. No re-verification.

D-17 to D-22 were locked after this research was written. Where a pattern below differs from them, the decision wins; the affected patterns carry a note. CONTEXT.md holds the full text.

### Claude's Discretion
- Storage shape and location of the ownership records (for example a new key in the controller persist file, written through the atomic `Persist.to_file`), the marker key, and the capacity numbers, within D-14 and D-15.
- How "transfer started into an empty destination" is detected at queue time, covering both auto-queue and manual queue.
- How extraction outputs are recorded and how the prune-time "every file covered" check is performed.
- Whether the existing "Auto-delete refused ... not downloaded by SeedSyncarr" WARNING lines are kept, reworded, or folded into the new INFO skip reasons, as long as D-11's no-repeat rule holds for ownership skips.
- Wording updates to README / docs/CONFIGURATION.md / SECURITY.md wherever they describe pruning eligibility, so they match the new behavior exactly. They already promise "only releases SeedSyncarr itself downloaded", which this phase makes true.

### Deferred Ideas (OUT OF SCOPE)
- Per-file pruning: deleting only the SeedSyncarr-owned files from a mixed folder and leaving the rest. The owner kept it out of this milestone; backlog candidate.

Also out of this phase (CONTEXT.md Phase Boundary): webhook authentication (Phase 132), startup-failure logging (Phase 133), publishing the release notes (Phase 134), per-file pruning. Manual "Delete local" from the UI is a user action and is not gated by ownership.
</user_constraints>

<phase_requirements>
## Phase Requirements

| ID | Description | Research Support |
|----|-------------|------------------|
| PRUNE-01 | Durable transfer record that survives restarts | New `ownership` key in `ControllerPersist` (atomic `Persist.to_file`); claimed in `CommandProcessor._handle_queue` before `lftp.queue`, written immediately via the existing `persist_callback`; marked complete by the ModelPipeline commit pass (Patterns 1-3) |
| PRUNE-02 | Hand-placed name/size match never pruned, even after a legit webhook | Claim only when the destination is empty on disk (Pattern 2); a hand-placed copy is DOWNLOADED, gets committed to `downloaded` and is never auto-queued, so it is never claimed; the Timer gate checks ownership, not `downloaded` (Pattern 4) |
| PRUNE-03 | Every deletion needs ownership AND a matching import; forged webhook never enough | The Timer remains armed only from the webhook/arm-on-commit path (import), and now also requires ownership + complete + manifest coverage. HMAC rejection before enqueue already exists in `web/handler/webhook.py:122-124` |
| PRUNE-04 | Legacy `downloaded` list never grants eligibility | Both evidence gates (`controller.py:839` acceptance stays for import recording only; `controller.py:1413` Timer gate) switch to ownership; legacy state has no ownership records |
| PRUNE-05 | Upgrade notice in log (first startup) + draft release notes | Detect missing `ownership` key in `ControllerPersist.from_str`; log D-09 text once in `Controller.__init__`; the key's presence on the next save is the marker (Pattern 6); `## [Unreleased]` CHANGELOG precedent |
| PRUNE-06 | Skipped prune for lack of record is logged with reason | Dedup helper: INFO first time per (root, reason), DEBUG repeats, INFO on reason change (Pattern 5) |
| PRUNE-07 | Owned transfers still pruned after import + delay (regression guard) | Resume keeps the record (D-02); completion marked in the same model-lock window that makes the root DOWNLOADED; existing coverage/defer/state guards unchanged |
</phase_requirements>

## Project Constraints (from CLAUDE.md)

No `./CLAUDE.md` in the repo. Directives that apply come from the user's global CLAUDE.md, `CLAUDE.local.md` and project memory:

- **Security (absolute):** never log sensitive data; never expose internal error details to end users. Sanitize webhook/scanner-derived values in logs (`sanitize_log_value`, CWE-117).
- **Correctness:** guard nullable returns; release resources on every path (`try/finally`, which the reservation code already does); never swallow exceptions silently, log at minimum.
- **Follow existing codebase conventions** before introducing patterns: collaborator classes are constructed in `Controller.__init__` and injected (the "D-05" pattern, so `mock.patch('controller.controller.X')` binds); collaborators use single-underscore attributes, never `self.__x` (the "Pitfall 3" rule documented in `AutoDeleteManager`/`ModelPipeline`).
- **CI gate:** full Python suite green AND whole-tree `ruff check src/python/` clean (CI pins `ruff==0.15.22`; the local host has 0.15.9). Coverage `fail_under = 88`. Every targeted regression must be shown to fail before its fix and pass after.
- **TDD mode is ON**: write the failing regression test first.
- **macOS local exclusions:** `test_extract/test_extract_process.py`, `test_scan/test_scanner_process.py`, `test_ssh/test_sshcp.py`, `test_system/test_scanner.py`, `tests/integration/test_lftp/`. PR CI on Linux is the authority.
- **One PR per phase.** Codex plan review runs alongside the plan checker (CLAUDE.local.md). That is an orchestrator concern, noted here for completeness.
- **Planning format:** STATE.md `last_updated` must be refreshed on edit (PLANNING-FORMAT.md).

## Summary

Today the only thing standing between a webhook and `shutil.rmtree` is membership in `downloaded_file_names`, and that list has four writers. Two of them admit files SeedSyncarr never transferred: the commit pass, which commits any root whose model state is DOWNLOADED, meaning local_size ≥ remote_size, i.e. the name/size match, and the "commit on import evidence" branch in `__check_webhook_imports`. A hand-placed copy with a matching name and size therefore becomes DOWNLOADED, gets committed and gets imported, and the Timer deletes it [VERIFIED: codebase `model_pipeline.py:_commit_downloaded_membership`, `controller.py:839-970`, `controller.py:1413`]. The fix is a new, independent ownership record that only one writer can create: the queue path, at the moment before `lftp.queue`, and only when the destination is empty on disk.

Every transfer, auto or manual, goes through one chokepoint: `CommandProcessor._handle_queue` → `LftpManager.queue` (auto-queue sends `Controller.Command(QUEUE, origin=AUTO)` through the same command queue) [VERIFIED: `auto_queue.py:408-412`, `command_processor.py:_handle_queue`]. That method already runs under the per-root reservation, which excludes concurrent deletion, so it is the right place to do the empty-destination check and write the ownership claim. Completion is then verified in the ModelPipeline commit pass, the same model-lock window where the root becomes DOWNLOADED/EXTRACTED. At that point the record snapshots a **manifest** of the remote-backed files it transferred. Extraction outputs are added when an `ExtractCompletedResult` arrives for an owned, complete root, which needs a small extension of the extract listener so it reports which paths it published. At Timer fire, eligibility = record exists AND complete AND every on-disk file under the root is in manifest ∪ extracted outputs. Otherwise it is a terminal skip, logged once at INFO per (root, reason).

The upgrade notice falls out of the persist schema: an existing persist file without the new `ownership` key is legacy state, so log the D-09 notice once. The key is written on the next save, so it doubles as the D-08 marker. A missing file (fresh install) or a corrupt one (reset to blank) gives no notice.

**Primary recommendation:** Add a `TransferOwnership` collaborator, constructed in `Controller.__init__` and injected into `CommandProcessor`, `ModelPipeline` and `AutoDeleteManager`, backed by a lock-protected `ownership` dict in `ControllerPersist`. Claim at queue time inside the reservation only for an empty destination, verify completion plus the manifest in the commit pass, and replace both `downloaded_file_names` deletion gates with `ownership.eligibility(root_file)`.

## Architectural Responsibility Map

Tiers here are the app's internal layers (single-process Python service, no browser or API changes).

| Capability | Primary Tier | Secondary Tier | Rationale |
|------------|-------------|----------------|-----------|
| Ownership claim (pre-start, empty destination) | Controller / CommandProcessor (controller thread, inside root reservation) | Persist (immediate atomic write) | The only code path that submits transfers; the reservation already excludes deletion for that root |
| Completion verification + manifest | ModelPipeline commit pass (under model lock) | — | Same lock window where root state becomes DOWNLOADED/EXTRACTED; sees the full child tree |
| Extraction-output provenance | Extract subprocess (`ExtractDispatch.__move_tree` knows published paths) | ModelPipeline feed stage records them | Only the extractor knows which files it created; the controller decides if the root is owned |
| Prune eligibility decision | Controller Timer path + AutoDeleteManager (under model lock) | Webhook accept path (pre-check at schedule time) | Defense in depth: no Timer for an unowned root; the fire-time gate is authoritative |
| Record retirement | ModelPipeline absence tracking; Controller delete dispatch | CommandProcessor (Delete Local) | Mirrors where `absent_since` and deletion already live |
| Upgrade detection + notice | ControllerPersist.from_str (detect) | Controller.__init__ (log) | Persist knows the schema; the controller owns the app logger hierarchy |
| Durable storage | `ControllerPersist` JSON via `Persist.to_file` (atomic, fsync) | — | Existing atomic writer (Phase 118) |

## Standard Stack

No new dependencies. Everything uses the standard library and existing project modules.

### Core (existing, reuse)
| Module | Location | Purpose | Why |
|--------|----------|---------|-----|
| `ControllerPersist` / `Persist.to_file` | `controller/controller_persist.py`, `common/persist.py` | Durable JSON state, atomic temp+fsync+`os.replace` | Already the home of all per-root tracking; atomic writer is proven [VERIFIED: codebase] |
| `persist_callback` (`Seedsyncarr._persist_controller_now`) | `seedsyncarr.py:279-287` | Immediate controller-persist write under `__persist_lock` | Exists for exactly this "durable now" need (early import credit) [VERIFIED: codebase] |
| `RootReservations` | `controller/root_reservation.py` | Per-root mutual exclusion of queue vs delete | Claim must sit inside it [VERIFIED: codebase] |
| `AutoDeleteManager.run_bfs_and_coverage` | `controller/auto_delete_manager.py` | BFS over model tree under model lock, node-limited | Extend for manifest coverage; already has `_AUTO_DELETE_BFS_NODE_LIMIT` [VERIFIED: codebase] |
| `sanitize_log_value` | `common` | CWE-117 log sanitization | D-13 [VERIFIED: codebase] |
| `uuid` / `time` (stdlib) | — | Record id + timestamps | No dependency |

### Alternatives Considered
| Instead of | Could Use | Tradeoff |
|------------|-----------|----------|
| New `ownership` key in controller.persist | Separate `ownership.persist` file | Second file = second atomic write, second load/backup path, cross-file consistency issues. Rejected. |
| Disk `os.path` check for an empty destination | Model `file.local_size is None` | Model lags by up to one local-scan interval (default 10 s) and ignores `.lftp` temp naming nuances; disk check is authoritative and cheap. Use disk. |
| Manifest snapshot at completion | "child has remote_size" at fire time | Fails PRUNE-07 when the seedbox removes the torrent before the Timer fires (all children become local-only). Snapshot is stable. |
| Ownership marked on lftp-observed DOWNLOADING | Commit-pass completion only | Small files can finish between status polls and are never seen DOWNLOADING, which would regress PRUNE-07. Rejected. |

**Installation:** none.

## Package Legitimacy Audit

Not applicable. This phase installs no external packages (stdlib and existing modules only). slopcheck not run.

## Architecture Patterns

### System Architecture Diagram

```
                    AutoQueue (AUTO)        Web UI / API (USER)
                           \                    /
                            v                  v
                     Controller.__process_commands (controller thread)
                                    |
                                    v
                 CommandProcessor._handle_queue  [root reservation held]
                     |  completion-gate verdict (unchanged)
                     v
          TransferOwnership.claim(name, is_dir)
             | dest empty on disk? ---- no ---> record exists? -- yes --> keep (resume, D-02)
             |                                        \-- no ---> no record (unowned forever)
             yes
             v
      fresh record {id, claimed_at, complete=False, files=[], extracted=[]}
      clear stale imported/imported_children for root; persist_callback() (durable)
             |
             v
        lftp.queue(...)  --LftpError--> roll back fresh record
             |
             v
   ModelPipeline.build_and_apply_model [model lock]
     commit pass: root DOWNLOADED/EXTRACTED & record incomplete
         -> mark complete, snapshot manifest (remote-backed local files, rel paths)
     absence pass: owned root absent > threshold on successful remote scan -> retire
   ModelPipeline.feed_model_builder: ExtractCompletedResult(outputs) for owned+complete root
         -> record.extracted += outputs under root
             |
             v
   Controller.__check_webhook_imports  (import recorded as today; downloaded unchanged)
     accepted_roots -> pre-check: ownership record exists?
         no  -> log skip (INFO once / DEBUG repeat), do NOT arm Timer
         yes -> __schedule_auto_delete (safety delay)
             |
             v
   Timer -> __execute_auto_delete [reservation -> model lock]
     enabled? -> ownership.eligibility(root_file):
         no record | not complete | unowned content  -> terminal skip + dedup log
     state guard / submitted guard / pack+coverage guard (unchanged, defer/rearm)
     dry-run? -> log "would delete"
     delete_local(...) ; ownership.retire(root, "pruned")
```

### Recommended Project Structure
```
src/python/controller/
├── transfer_ownership.py     # NEW: TransferOwnership collaborator (claim/complete/outputs/eligibility/retire/skip-log dedup)
├── controller_persist.py     # + ownership dict, lock, (de)serialization, legacy-upgrade flag, eviction WARNING
├── command_processor.py      # claim inside _handle_queue; retire on DELETE_LOCAL dispatch
├── model_pipeline.py         # mark complete + manifest in commit pass; record extract outputs; absence retirement
├── auto_delete_manager.py    # manifest coverage check (or delegate to TransferOwnership)
├── controller.py             # wire collaborator; schedule-time pre-check; replace Timer gate; notice; comment fix L31-32
└── extract/dispatch.py, extract/extract_process.py  # report published output paths
src/python/tests/unittests/test_controller/
├── test_transfer_ownership.py       # NEW: unit tests for the collaborator
└── test_prune_ownership.py          # NEW: the CONTEXT.md regression list, driven through Controller.process()
```

### Pattern 1: Ownership store in ControllerPersist (lock-protected)
**What:** `ownership: OrderedDict[str, dict]`, keyed by root name. Record shape:
`{"id": "<uuid4 hex>", "claimed_at": <epoch float>, "complete": bool, "files": [rel paths], "extracted": [rel paths], "absent_since": <epoch float|null>}`. Mutate it only through methods that take a dedicated leaf `threading.Lock`. `to_str` snapshots under the same lock.
**Why a lock:** writers run on the controller thread (claim in CommandProcessor without the model lock; extract outputs in the feed stage without the model lock), readers run on the Timer thread, and `Seedsyncarr.persist()` calls `to_str` on the main thread. Iterating a dict while another thread inserts raises `RuntimeError: dictionary changed size during iteration` [ASSUMED: CPython behavior, well known]. The existing `imported_children` dict already carries this latent race. Don't copy it.
**Capacity:** cap at `max_tracked_files` (default 10000). Evict the oldest (`popitem(last=False)`) with a **WARNING** naming the evicted root (D-15). Apply the same cap and WARNING in `from_str`. Count evictions for `get_eviction_stats`.
**Validation on load:** the type-check style already used for `imported_children`/`absent_since`: a non-dict `ownership` raises `PersistError`; malformed entries are skipped (tolerant), and a skipped entry means unowned, which fails safe.
**Example (serialization shape, following existing from_str style):**
```python
# Source: pattern of controller_persist.py from_str imported_children/absent_since blocks
ownership_dct = dct.get(ControllerPersist.__KEY_OWNERSHIP, None)
persist.legacy_upgrade = ownership_dct is None          # D-08 detection
for root, rec in (ownership_dct or {}).items():
    if not isinstance(root, str) or not isinstance(rec, dict):
        continue                                          # tolerant; unowned = fail-safe
    persist._load_ownership_record(root, rec)             # validates field types, applies cap
```

### Pattern 2: Claim at queue time (D-01, D-02, D-16)
**Where:** `CommandProcessor._handle_queue`, inside `with reservation:`, after the completion-gate verdict and before `self.__lftp_manager.queue(...)`. Skip when `_is_submitted_unobserved` (already submitted means the claim already happened).
**Empty-destination rule (disk, authoritative):**
- File root: empty iff none of `local/name`, `local/name + ".lftp"` (`Constants.LFTP_TEMP_FILE_SUFFIX`), `local/name + ".lftp-pget-status"` exist (`os.path.lexists`, so a dangling symlink counts as non-empty).
- Dir root: empty iff `local/name` does not exist, or is a real directory (not a symlink) whose `os.scandir` yields nothing.
- Any `OSError` during the check means treat it as **non-empty** (fail safe), and log it.

**Decision table:**
| Destination | Existing record | Action |
|---|---|---|
| empty | none or any | **fresh record** (replaces any stale one, D-16); clear `imported_file_names`/`imported_children` for root; signal controller to discard pending notices + cancel auto-delete; persist now |
| non-empty | exists | keep (resume, D-02), no persist write needed |
| non-empty | none | no record; log INFO once "transfer into existing content; not eligible for pruning" |

**Durability:** call `persist_callback` after writing the fresh record and **before** `lftp.queue`. On a write failure, log a WARNING and proceed. The record is still in memory and the periodic save retries. If the record is lost in a crash, the item becomes unprunable, which is the safe direction.
**Rollback:** if `lftp.queue` raises `LftpError` for a fresh claim, retire the fresh record (otherwise a record for an empty destination survives, and a later hand-placed copy could ride it).
**Injection:** `CommandProcessor.__init__` gains `ownership` (and needs `local_path`, held by `TransferOwnership` from `context.config.lftp.local_path`). Controller-thread side effects on a fresh claim (`_discard_pending_notices`, `_cancel_auto_delete`) happen in `Controller.__process_commands`, extending the existing USER-QUEUE block, driven by a return flag or `ownership.pop_fresh_claims()`. Lock order stays valid: reservation → (model lock) → auto_delete_lock.

### Pattern 3: Verified completion + manifest (D-03, D-16)
> **Superseded in part by D-18/D-19 (and D-22).** The manifest is no longer a list of names: at verified completion the identity (size, mtime_ns, inode, device) of every transferred file is captured from disk, once, outside the model lock (plans 131-02, 131-05). It is never refreshed or extended (D-22). The "where" and the BFS rule below still describe how the transferred paths are collected.
**Where:** `ModelPipeline.build_and_apply_model`, inside the model lock, right after `_commit_downloaded_membership()`.
**Rule:** for each owned root with `complete == False` in the model whose state is DOWNLOADED or EXTRACTED: BFS the frozen child tree (node limit `_AUTO_DELETE_BFS_NODE_LIMIT`). Collect the `/`-joined relative paths of every non-dir node with `remote_size is not None and local_size is not None`. For a file root, the manifest is `[name]`. Set `files = manifest`, `complete = True`, INFO log "Transfer of '{}' verified complete; eligible for pruning after import". Over the node limit: leave incomplete with a WARNING (unprunable).
**Why here:** the webhook pass runs after `update_model()` in `process()` [VERIFIED: `controller.py:391-405`], so by the time an import is accepted the completion flag reflects the same cycle's model.

### Pattern 4: Fire-time eligibility (replaces `controller.py:1409-1420`)
> **Superseded by D-18/D-19.** The model-based membership test in step 3 and the single `ineligibility_reason(file)` call are replaced by a record gate (`record_reason`) and a disk-based content gate (`content_reason`) that compares every on-disk file with its recorded identity (plans 131-03, 131-07). The disk walk described as "recommended hardening" in step 4 is the check, not an addition to it. Dry-run always runs the content check.
```python
# In __execute_auto_delete, under __model_lock, replacing the downloaded_file_names check
reason = self.__ownership.ineligibility_reason(file)   # None == eligible
if reason is not None:
    self.__ownership.log_skip(file_name, reason)        # INFO once per (root, reason), DEBUG repeats
    self.__clear_auto_delete_rearms(file_name)
    return                                              # terminal: no re-arm
```
`ineligibility_reason(root_file)`:
1. no record → `"no SeedSyncarr ownership record"`
2. `complete is False` → `"transfer not verified complete"`
3. dir root: BFS the model; any non-dir node with `local_size is not None` whose rel path is not in `files ∪ extracted` → `"unowned content in the folder: <first 5 sanitized paths>(+N more)"`. Over the node limit → `"too many files to verify ownership"`.
4. Recommended hardening (include it): after the model check, walk the root on disk (`os.walk(local/root, followlinks=False)`, node-limited) and apply the same membership test to real paths. This catches files that landed within the last local-scan interval. A path in the model that can't be found on disk is fine; the check is "nothing on disk outside the owned set". Symlinks on disk count as unowned. Tests using MagicMock files pass unchanged because `os.walk` of a non-existent path yields nothing. Expose the walk as an overridable method so unit tests can inject listings.

Keep the dry-run check **after** this gate, so dry-run reports what would really be deleted. Today dry-run returns before every evidence gate (`controller.py:1365-1370`).

### Pattern 5: Skip-log dedup (D-11)
`TransferOwnership._skip_logged: Dict[str, str]` (root → last reason), guarded by the ownership lock, bounded (e.g. 1000, oldest evicted). `log_skip(root, reason)`: if `_skip_logged.get(root) != reason` → INFO `"Auto-delete skipped for '{root}': {reason}; local copy left in place"` and store; else DEBUG. Clear the entry on retire/fresh claim/lifecycle reset. Used at **both** schedule time (webhook accept / arm-on-commit) and fire time. In-memory only, so a restart re-logs once, which is acceptable.

### Pattern 6: Upgrade notice (D-08, D-09)
- `ControllerPersist.legacy_upgrade: bool = False`, set True in `from_str` when the `ownership` key is absent.
- `Controller.__init__`, after `set_base_logger`: `if persist.legacy_upgrade: logger.warning(<D-09 text>)`, then set `legacy_upgrade = False`. The next `to_str` writes `ownership: {}`, which is the persisted marker. Calling `persist_callback` right away is optional. If the process dies before any save, the notice repeats once, which is harmless.
- Missing file → `ControllerPersist()` → `legacy_upgrade False` → no notice (fresh install). Corrupt file → backed up and replaced with blank → no notice (see Open Question 2).
- Level: WARNING recommended (operator action item). D-09 doesn't specify a level; INFO is also compliant.

### Pattern 7: Extraction outputs (D-03)
- `ExtractDispatch.__move_tree` already visits every published entry. Accumulate the destination paths of published **files** (walk moved directories) relative to `out_dir_path` on the `_Task`. Pass them via `listener.extract_completed(name, is_dir, outputs=...)` (keyword, default `None`) and add an `outputs: List[str] = ()` field to `ExtractCompletedResult` (pickled across the process queue, fine).
- In `ModelPipeline.feed_model_builder`, for each result: record outputs only when `use_local_path_as_extract_path` is on, or `realpath(extract_path) == realpath(local_path)`. Otherwise outputs live outside the pruned tree, so ignore them. The root must have a **complete** ownership record. Keep only outputs under `<root>/` and store them root-relative. A partially failed publish never emits `extract_completed`, so leftovers stay unowned (safe).
- For a single-file archive root (`x.rar`), outputs land as separate top-level roots, which prune never touches, so there is nothing to record.

### Pattern 8: Retirement (D-14)
> **Superseded in part by D-18, D-20 and D-21.** In addition to the table: a completed record is revoked as soon as a successful, non-empty local scan shows its local copy gone, even while the seedbox copy remains (D-18); a successful but empty local listing does not revoke at once (D-21); an incomplete record whose transfer was abandoned with nothing on disk is voided (D-20). The both-sides absence rule needs the local scan to be succeeding as well as the remote one. The rules live in `TransferOwnership.reconcile` (plan 131-02), fed by the pipeline (plan 131-05), not in a `_prune_downloaded_files` sibling pass.
| Event | Where | Action |
|---|---|---|
| Auto-delete dispatched | `__execute_auto_delete` after `delete_local` hand-off | retire "pruned" |
| Manual Delete Local dispatched | `CommandProcessor._handle_delete` (after `delete_local`) | retire "deleted locally" |
| Absent from model (both sides) on successful remote-scan cycles for > `_LIFECYCLE_ABSENCE_THRESHOLD_SECONDS` | `ModelPipeline._prune_downloaded_files` sibling pass using `record.absent_since` | retire "gone from seedbox and local folder" |
| Re-appears within threshold | same pass | clear `absent_since`, keep |
| Capacity eviction | `ControllerPersist` | WARNING, gone (D-15) |

Do **not** retire on `_on_root_lifecycle_reset(..., "root removed from model")`. A successful-but-empty local scan (unmounted bind mount) plus a remote removal produces that, and D-14 excludes a temporarily unavailable folder. Retiring on dispatch rather than on observed deletion success is the fail-safe direction: a failed delete leaves the files unowned.

### Anti-Patterns to Avoid
- **Writing ownership anywhere except the queue claim.** Not in `detect_and_track_download`, `_commit_downloaded_membership`, the import-evidence commit (`controller.py:970`) or `_handle_delete` (D-06). Add a test asserting that none of those create a record.
- **Using persisted manifest paths to build delete paths.** Deletion stays `local_path/root` via `DeleteLocalProcess`. Manifest strings are only compared, never joined into filesystem operations (a tampered persist must not steer `rmtree`).
- **Leaving the legacy `downloaded` gate in place alongside ownership "for safety".** It's harmless as an extra AND, but tests and docs must not describe it as an eligibility source. Recommend removing it from the Timer gate entirely so there's exactly one eligibility rule.
- **Popping `imported_children` on ownership skips.** Existing terminal skips (`bfs_limit`, `duplicate_basename`) pop it. Ownership skips should not; there's no need to mutate import state.
- **Allowlisting `.DS_Store` / `@eaDir` / `Thumbs.db` silently.** D-04 is strict. See Open Question 1.

## Don't Hand-Roll

| Problem | Don't Build | Use Instead | Why |
|---------|-------------|-------------|-----|
| Atomic durable write | Custom temp-file/rename | `Persist.to_file` via `persist_callback` | Already fsyncs file + directory, 0600, cleans temp on failure |
| Per-root queue/delete exclusion | New lock | Existing `RootReservations` | Claim must be atomic with submission against deletion |
| Model tree walking | New recursive walker | BFS + node-limit idiom of `run_bfs_and_coverage` | Bounded, matches existing semantics (is_dir leaf rule) |
| Log sanitization | Ad-hoc escaping | `sanitize_log_value` | CWE-117 standard in this codebase |
| Absence/"confirmed gone" detection | New scan-health tracking | Same rule as `_prune_downloaded_files` (successful remote scan, model absence, 24 h threshold) | D-14 says "existing absence rules" |

**Key insight:** every safety primitive this phase needs already exists. The work is wiring a new single-writer record through them and deleting the multi-writer `downloaded` list from the deletion decision.

## Runtime State Inventory

This phase migrates persisted state semantics, so the inventory applies.

| Category | Items Found | Action Required |
|----------|-------------|------------------|
| Stored data | `/config/controller.persist` on the NAS (`/volume1/docker/seedsync/controller.persist`): legacy `downloaded`, `imported`, `imported_children`, `absent_since`. No `ownership` key exists today. | No data migration; by design legacy entries grant nothing (PRUNE-04). New key added on first save. Code edit only. |
| Live service config | None. Sonarr/Radarr webhook config is unchanged in this phase (Phase 132). | None |
| OS-registered state | None. Container runs under compose; no scheduler entries reference pruning. | None |
| Secrets/env vars | None touched. | None |
| Build artifacts | Docker image rebuilt by CI as usual. | None beyond normal release (Phase 134) |
| On-disk downloads | NAS `/volume1/data/torrents` currently holds 6 release roots plus `luminarr-uploads`, `slskd`, `slskd-incomplete`. None of `@eaDir`, `.DS_Store`, `*.lftp`, `*.lftp-pget-status` found at depth ≤ 3 [VERIFIED: read-only `ssh nas find`, 2026-11-29] | After upgrade all are unowned, so they need the one-time manual cleanup the D-09 notice describes |

**Downgrade note:** 1.8.1's `to_str` writes only known keys, so downgrading drops `ownership`. Re-upgrading shows the notice again and every item becomes unowned (fail-safe). The 1.8.1 legacy gate would prune again while downgraded. Mention in release notes is optional; flag for Phase 134.

## Common Pitfalls

### Pitfall 1: Existing tests seed `downloaded_file_names` to pass the evidence gate
**What goes wrong:** ~6 test modules (`test_auto_delete.py` BaseAutoDeleteTestCase seeds 10 names; `test_auto_delete_rearm.py`, `test_import_credit.py`, `test_transfer_state_safety.py`, `test_controller_unit.py`, `test_controller.py`) rely on `downloaded` for deletion. After the gate switch they fail.
**How to avoid:** add a test helper (e.g. `persist.ownership_for_tests(name, files=[...], complete=True)` or a `TransferOwnership.grant_for_test`). Update `BaseAutoDeleteTestCase.setUp` to seed ownership **in addition to** downloaded. For MagicMock dir files, the manifest must list their children, or the "unowned content" check fires. Budget a dedicated task for this test migration.
**Warning signs:** a large number of auto-delete tests failing with "no SeedSyncarr ownership record".

### Pitfall 2: Model lag vs disk
**What goes wrong:** the model reflects the last local scan (default 10 s). A file dropped seconds before the Timer fires is invisible to a model-only check, and `rmtree` deletes it.
**How to avoid:** the disk walk in Pattern 4, step 4.

### Pitfall 3: `.lftp` temp naming for file roots
**What goes wrong:** a single-file partial lives at `name.lftp` (plus `name.lftp-pget-status`), not `name`. Checking only `name` treats a pre-upgrade partial as an empty destination, and D-05 breaks: the old in-flight transfer would get a fresh record.
**How to avoid:** check all three paths (Pattern 2). Regression test: "in-flight transfer at upgrade" with only `name.lftp` present.

### Pitfall 4: Stale imports authorizing a new lifecycle (D-16)
**What goes wrong:** an AUTO fresh claim keeps `imported_file_names` and `imported_children` from the previous lifecycle (today only USER queue clears them). The arm-on-commit pass then arms the Timer immediately at completion, with no new import.
**How to avoid:** a fresh claim clears both for the root, plus pending notices, plus the auto-delete Timer and epoch. Regression test: "re-grab with an old import confirmation".

### Pitfall 5: Persist dict iteration races
**What goes wrong:** the main-thread `persist()` → `to_str` iterates `ownership` while the controller thread claims, causing an intermittent RuntimeError on save.
**How to avoid:** the leaf lock in Pattern 1. Never call `persist_callback` while holding the ownership lock (the callback takes `__persist_lock` and calls `to_str`, which takes the ownership lock, so holding it would deadlock).

### Pitfall 6: Dry-run lies
**What goes wrong:** dry-run currently returns before every gate, so it would log "Would delete" for roots the real path would refuse.
**How to avoid:** move the dry-run check after the ownership gate (Pattern 4). Existing `test_execute_dry_run_does_not_delete` still passes.

### Pitfall 7: Extract listener signature changes break tests
**What goes wrong:** `test_dispatch.py` / `test_dispatch_staging.py` assert `extract_completed` call args.
**How to avoid:** pass `outputs` as a keyword argument and update those assertions deliberately. `test_extract_process.py` hangs on macOS, so rely on PR CI for it.

### Pitfall 8: Whole-tree ruff + unused imports
CI pins ruff 0.15.22 and the local host has 0.15.9. Run `ruff check src/python/` on the whole tree. Prefer `pip install ruff==0.15.22` in a venv, or `uvx ruff@0.15.22 check src/python/`, to match CI.

## Code Examples

### Empty-destination probe (fail-safe)
```python
# Source: derived from lftp_manager.py temp-file config + system/scanner.py suffixes
def destination_is_empty(local_path: str, name: str, is_dir: bool) -> bool:
    path = os.path.join(local_path, name)
    try:
        if is_dir:
            if not os.path.lexists(path):
                return True
            if os.path.islink(path) or not os.path.isdir(path):
                return False
            with os.scandir(path) as it:
                return next(it, None) is None
        return not any(os.path.lexists(p) for p in (
            path, path + Constants.LFTP_TEMP_FILE_SUFFIX, path + ".lftp-pget-status"))
    except OSError:
        return False   # cannot prove empty -> no ownership (fail safe)
```
Note: `name` is a remote-scanner value. `LftpManager.queue` already rejects `\n\r\0`. Also refuse names containing `/` or equal to `..` here (treat as non-empty) so the probe can never look outside `local_path`.

### Schedule-time pre-check (webhook path)
```python
# controller.py, replacing the loop at the end of __check_webhook_imports
if accepted_roots and self.__context.config.autodelete.enabled:
    for root_name in accepted_roots:
        if not self.__ownership.has_record(root_name):
            self.__ownership.log_skip(root_name, "no SeedSyncarr ownership record")
            continue
        self.__schedule_auto_delete(root_name)
```

## State of the Art

| Old Approach | Current Approach | When Changed | Impact |
|--------------|------------------|--------------|--------|
| Deletion eligibility = `downloaded_file_names` membership (4 writers incl. name/size) | Eligibility = single-writer ownership record + verified completion + per-file manifest | This phase (1.8.2) | Pre-upgrade files never auto-pruned; one-time manual cleanup |
| Comment says 300 s default delay (`controller.py:31-32`) | Default is 60 s | Comment fix this phase | Comment only |

## Assumptions Log

| # | Claim | Section | Risk if Wrong |
|---|-------|---------|---------------|
| A1 | Concurrent dict mutation during iteration raises RuntimeError in CPython | Pattern 1 / Pitfall 5 | Low: the lock is cheap insurance either way |
| A2 | lftp `pget -c` removes `.lftp-pget-status` and renames `.lftp` on completion, so a completed owned single-file root has neither | Pattern 2 / 4 | If leftovers persist, the disk walk flags them as unowned and owned items are never pruned (PRUNE-07 regression). The existing scanner already treats them as transient. Verify in the sandbox walkthrough. |
| A3 | `mirror -c` into an empty destination writes only remote-named files (plus transient temps) | Pattern 3 manifest | If lftp leaves other artifacts, same PRUNE-07 effect as A2 |
| A4 | Sonarr/Radarr import within the 24 h absence threshold and before the seedbox drops the torrent in most cases | Pattern 8 | Only affects retirement timing; the manifest makes eligibility independent of remote presence |

## Open Questions (RESOLVED)

All four questions are resolved; none is open for planning or execution.

1. **OS/NAS metadata files inside an owned release folder (`@eaDir`, `.DS_Store`, `Thumbs.db`)**
   - What we know: D-04 says any file without provenance blocks the whole folder. The local scanner models these files (no exclusion). The owner's NAS downloads folder has none today [VERIFIED: ssh read-only].
   - What's unclear: whether the owner wants these ignored for coverage.
   - Recommendation: stay strict (D-04 as written). The skip is logged, so it's never silent. Revisit only if a walkthrough shows them.
   - **RESOLVED (D-17):** strict, no metadata exceptions, no allowlist; the skip log names the blocking file.
2. **Corrupt persist on upgrade**
   - What we know: a corrupt file is backed up and replaced with blank state, so no notice is shown.
   - Recommendation: no notice (D-08 talks about upgrading existing state; that state is gone). Planner may log the notice in that branch too if it wants; low stakes.
   - **RESOLVED (plan 131-04 decision):** no notice on a state file reset after corruption; the existing corruption log and backup announce that case.
3. **Local copy removed outside the app while the remote remains (record not retired by D-14)**
   - What we know: D-14 retires only when gone from **both** sides. If a user deletes an owned copy by hand and later hand-places a same-named file, the stale record (and manifest) could authorize pruning it.
   - Recommendation: accept as a documented residual for this phase (it requires two manual actions plus an import). Optionally retire on a successful local scan showing an owned **complete** root's local copy gone. That's fail-safe, but it goes beyond D-14, so it needs an owner nod before planning includes it.
   - **RESOLVED (D-18, D-19, D-21):** the record is revoked when a successful non-empty local scan shows the local copy gone (D-18); every file must match its recorded identity at prune time (D-19); the empty-listing case is an accepted, documented limit with the identity check failing closed (D-21).
4. **Residual: claim succeeded, transfer never wrote anything, same-name file hand-placed.** The window is narrow, and verified completion can't distinguish this. Document it in SECURITY.md wording as "does not claim zero risk" (consistent with the owner ruling).
   - **RESOLVED (D-20):** not accepted as a residual. An incomplete record is voided once no transfer is in flight and nothing is on disk (and at startup when the destination is empty), so a later hand-placed copy is never marked complete. What remains and is documented: a copy placed before the void is observed, and a partial SeedSyncarr wrote that another tool finished.

## Environment Availability

| Dependency | Required By | Available | Version | Fallback |
|------------|------------|-----------|---------|----------|
| Python + poetry env | tests | ✓ | project venv (pytest 9.x, pytest-timeout, pytest-cov) | — |
| ruff | CI lint gate | ✓ (host) | 0.15.9 (CI pins 0.15.22) | `uvx ruff@0.15.22` / pip pin |
| sshd/lftp locally | integration lftp tests | ✗ on macOS | — | PR CI (Linux) is the authority |
| NAS ssh (read-only checks) | runtime inventory | ✓ | — | — |

## Validation Architecture

### Test Framework
| Property | Value |
|----------|-------|
| Framework | pytest 9.x + unittest.TestCase classes, pytest-timeout (60 s), pytest-cov |
| Config file | `src/python/pyproject.toml` (`[tool.pytest.ini_options]`, coverage `fail_under = 88`) |
| Quick run command | `cd src/python && poetry run pytest tests/unittests/test_controller -q -p no:cacheprovider --ignore=tests/unittests/test_controller/test_extract/test_extract_process.py --ignore=tests/unittests/test_controller/test_scan/test_scanner_process.py` |
| Full suite command | `cd src/python && poetry run pytest tests/unittests tests/integration -q -p no:cacheprovider --ignore=tests/unittests/test_controller/test_extract/test_extract_process.py --ignore=tests/unittests/test_controller/test_scan/test_scanner_process.py --ignore=tests/unittests/test_ssh/test_sshcp.py --ignore=tests/unittests/test_system/test_scanner.py --ignore=tests/integration/test_lftp` then `ruff check src/python/` (whole tree) |

Baseline: `test_auto_delete.py` + `test_controller_persist.py` = 154 passed in 0.7 s [VERIFIED: local run 2026-11-29].

### Phase Requirements → Test Map
| Req ID | Behavior | Test Type | Automated Command | File Exists? |
|--------|----------|-----------|-------------------|-------------|
| PRUNE-01 | Claim on empty destination persisted before `lftp.queue` (call-order assert on persist_callback then queue); record round-trips `to_str`/`from_str` | unit | `pytest tests/unittests/test_controller/test_transfer_ownership.py -x` | ❌ Wave 0 |
| PRUNE-01 | Record survives restart: persist → reload → resumed AUTO queue keeps record | unit | `pytest tests/unittests/test_controller/test_prune_ownership.py -k restart -x` | ❌ Wave 0 |
| PRUNE-02 | Hand-placed name/size match + legit webhook → not pruned, INFO reason | unit (Controller.process + real WebhookManager) | `pytest .../test_prune_ownership.py -k hand_placed -x` | ❌ Wave 0 |
| PRUNE-03 | Forged (unauthenticated, auth disabled) webhook on hand-placed file → not pruned; HMAC-enabled forged → 401 before enqueue | unit + existing handler test | `pytest .../test_prune_ownership.py -k forged -x`; `pytest tests/unittests/test_web/test_webhook_handler.py -x` | ❌ / ✅ |
| PRUNE-03 | Owned root without import → never scheduled | unit | `-k no_import` | ❌ Wave 0 |
| PRUNE-04 | Legacy persist (downloaded list, no ownership key) + webhooks → nothing pruned | unit | `-k legacy_upgrade` | ❌ Wave 0 |
| PRUNE-04 | In-flight at upgrade (`name.lftp` present / partial dir) → resumed, never eligible | unit | `-k inflight_at_upgrade` | ❌ Wave 0 |
| PRUNE-05 | Notice logged once on legacy state, never on fresh install, not repeated after save/reload | unit | `-k upgrade_notice` | ❌ Wave 0 |
| PRUNE-05 | CHANGELOG `[Unreleased]` contains D-09 text | doc check | `grep -F "Pruning safety upgrade" CHANGELOG.md` | ❌ |
| PRUNE-06 | Skip reason INFO once, DEBUG repeat, INFO on change | unit | `-k skip_log_dedup` | ❌ Wave 0 |
| PRUNE-07 | Owned transfer → complete → import → delay → `delete_local` called; owned resume still pruned; extracted release still pruned | unit | `-k "owned_pruned or resume or extracted"` | ❌ Wave 0 |
| D-04 | Mixed pack (non-empty dest at claim) not pruned; extra file mid-transfer not pruned; disk-only late file not pruned | unit (+ tmp_path for disk walk) | `-k "mixed_pack or extra_file or late_disk_file"` | ❌ Wave 0 |
| D-15 | Eviction at cap logs WARNING; evicted root unprunable; name/size never recreates | unit | `-k eviction` | ❌ Wave 0 |
| D-14 | Failed remote scan doesn't retire; absence > threshold retires; Delete Local retires | unit | `-k "retire or failed_scan"` | ❌ Wave 0 |
| D-16 | Re-grab with old import confirmation → new transfer not armed until a new import | unit | `-k regrab_old_import` | ❌ Wave 0 |
| D-06 | Commit pass / import-evidence commit / Delete Local never create ownership | unit | `-k never_creates` | ❌ Wave 0 |

Every regression in the CONTEXT.md list must be committed failing first (TDD), then pass after the fix.

### Sampling Rate
- **Per task commit:** quick run command (controller unit tests, ~seconds)
- **Per wave merge:** full suite command + whole-tree ruff
- **Phase gate:** full suite green + ruff clean + coverage ≥ 88 locally; PR CI (Linux) green before `/bm:verify-work`

### Wave 0 Gaps
- [ ] `tests/unittests/test_controller/test_transfer_ownership.py`: collaborator unit tests (claim table, empty probe incl. `.lftp`, rollback, completion/manifest, outputs, eligibility, dedup, retire)
- [ ] `tests/unittests/test_controller/test_prune_ownership.py`: CONTEXT.md regression list through `Controller.process()` with a real `WebhookManager` (pattern: `test_import_credit.py`)
- [ ] Shared helper to seed an owned+complete record (used by migrated auto-delete tests)
- [ ] Migration of `BaseAutoDeleteTestCase` and the other ~5 modules that rely on `downloaded` as deletion evidence
- [ ] `test_controller_persist.py` additions: ownership round-trip, legacy detection, malformed tolerance, cap eviction WARNING

## Security Domain

### Applicable ASVS Categories
| ASVS Category | Applies | Standard Control |
|---------------|---------|-----------------|
| V2 Authentication | no (Phase 132) | Existing HMAC check before enqueue |
| V3 Session Management | no | — |
| V4 Access Control | **yes**: deletion authorization | Ownership record (single writer) + import + coverage; fail-closed on every uncertainty |
| V5 Input Validation | yes | Persist load type-checks (`PersistError` / tolerant skip); root-name probe refuses `/`, `..`; webhook names only matched, never used as paths |
| V7 Error Handling & Logging | yes | `sanitize_log_value` on root/child/paths in every new log line; no secrets involved |
| V12 Files & Resources | yes | Deletion path stays `local_path/root` (never built from persisted manifest); `os.walk(followlinks=False)`; symlinks count as unowned |
| V6 Cryptography | no | `uuid4` id is an identifier, not a secret |

### Known Threat Patterns
| Pattern | STRIDE | Standard Mitigation |
|---------|--------|---------------------|
| Forged import webhook (auth disabled) targets a hand-placed file | Tampering / Elevation | No ownership → no Timer, terminal skip at fire time |
| Name/size spoof of a seedbox release | Spoofing | Ownership created only on empty destination at queue time |
| Foreign file injected into an owned folder | Tampering | Manifest coverage (model + disk walk) → whole folder skipped (D-04) |
| Tampered controller.persist steering deletion | Tampering | Manifest used only for comparison; delete path independent; malformed entries → unowned |
| Log injection via file names | Repudiation | `sanitize_log_value` (CWE-117) |
| Persist race corrupting saved state | DoS/Integrity | Ownership leaf lock; atomic `to_file` |

## Sources

### Primary (HIGH confidence, codebase read this session)
- `src/python/controller/controller.py`: init (154-338), process order (391-405), webhook imports (718-1037), lifecycle/auto-delete (1165-1513), commands (1515-1569)
- `src/python/controller/command_processor.py`: single queue chokepoint, reservation, USER/AUTO semantics, Delete Local writes to `downloaded`
- `src/python/controller/model_pipeline.py`: commit pass, absence/lifecycle tracking, extract result feed
- `src/python/controller/controller_persist.py`, `src/python/common/persist.py`: schema, atomic write
- `src/python/controller/auto_delete_manager.py`: BFS/coverage/node limit
- `src/python/controller/extract/dispatch.py`, `extract_process.py`: staging publish, listener API
- `src/python/controller/lftp_manager.py`, `src/python/lftp/lftp.py`: `pget -c`/`mirror -c`, `.lftp` temp suffix
- `src/python/system/scanner.py`, `controller/scan/local_scanner.py`: exclusions, `.lftp-pget-status`
- `src/python/seedsyncarr.py`: persist load/backup, `_persist_controller_now`
- `src/python/web/handler/webhook.py`: HMAC verified before enqueue
- `tests/unittests/test_controller/base.py`, `test_auto_delete.py`, `test_import_credit.py`: harness patterns
- NAS read-only survey of `/volume1/data/torrents` (ssh, 2026-11-29)

### Secondary / Tertiary
- None. No external sources needed.

## Metadata

**Confidence breakdown:**
- Standard stack: HIGH. No new dependencies; all reuse verified in code.
- Architecture: HIGH. Single queue chokepoint and gate locations verified. The design choices (manifest, disk walk) are recommendations within Claude's discretion.
- Pitfalls: HIGH for test migration, lock races and temp naming; MEDIUM for lftp leftover-artifact behavior (A2/A3, verify in sandbox).

**Research date:** 2026-11-29
**Valid until:** 2026-12-29 (internal code; invalidated by any change to controller.py / command_processor.py before planning)
