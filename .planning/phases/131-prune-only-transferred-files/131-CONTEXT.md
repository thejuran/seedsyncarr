# Phase 131: Prune Only Transferred Files - Context

**Gathered:** 2026-11-29
**Status:** Ready for planning

<domain>
## Phase Boundary

Automatic pruning (auto-delete after import) removes a local item only when SeedSyncarr holds its own durable ownership record for everything it would delete. An import webhook, the legacy name/size "downloaded" list, or a name/size match never authorizes deletion on its own. Covers PRUNE-01..07 plus the stale safety-delay comment at `src/python/controller/controller.py:31-32` (comment-only fix: it says 300 s; the actual default is 60 s).

Not in this phase: webhook authentication (Phase 132), startup-failure logging (Phase 133), publishing the release notes (Phase 134; this phase drafts the upgrade notice), per-file pruning (deferred). Manual "Delete local" from the UI is a user action and is not gated by ownership.

</domain>

<decisions>
## Implementation Decisions

### What counts as transferred (ownership)
- **D-01:** Ownership is recorded durably **before** SeedSyncarr starts a transfer into a new, empty destination. Ownership follows from that pre-start record, not from seeing a transfer complete.
- **D-02:** A resumed transfer keeps pruning eligibility only if its ownership record already exists, so SeedSyncarr's own transfers interrupted by a restart or stop/resume stay eligible. If SeedSyncarr completes a partial copy that was already present without a record (placed by hand, by another tool, or by an older version), the item never becomes prunable.
- **D-03:** Ownership is per file. It covers the files SeedSyncarr transferred under a valid ownership record, plus extraction outputs SeedSyncarr records itself creating from archives that have valid transfer ownership. It never covers pre-existing files or files extracted by another tool.
- **D-04:** Whole-folder pruning needs provenance covering **every** file it would delete. If any file in the folder lacks transfer or extraction provenance, the whole folder is left alone and the reason is logged. This applies to mixed packs (some episodes already present locally), even if SeedSyncarr later completes the pack, and to files added mid-transfer by another tool or by hand (for example Bazarr subtitles). Owning the destination folder does not grant ownership of files added to it.
- **D-05:** A transfer that started under the old version and finishes after the upgrade counts as pre-upgrade: no trustworthy ownership record, not eligible, manual cleanup. Only transfers started under the new version are eligible.
- **D-06:** Ownership is a new, separate durable record. The legacy `downloaded` list keeps its existing jobs (preventing re-downloads, the UI's DOWNLOADED state, the absence/re-grab lifecycle) but never grants pruning eligibility (PRUNE-04). Name/size matching, import evidence, and manual-delete membership must never create or recreate an ownership record.
- **D-07:** Every deletion still needs both ownership and a matching import (PRUNE-03). Existing safeguards stay in place: the completion gate, the coverage check, the re-arm and defer logic, the state guard, and the safety delay.

### Upgrade notice (PRUNE-05)
- **D-08:** The notice is logged once, on the first startup that upgrades **existing** state. A marker is then persisted so restarts don't repeat it. Fresh installs get no legacy-cleanup notice. The release notes are the lasting reference.
- **D-09:** The notice is generic and needs no folder scan. Use this wording (the owner's text; minor edits allowed for log formatting only):
  > "Pruning safety upgrade: existing files without a SeedSyncarr ownership record will no longer be automatically deleted, including partial downloads started before this upgrade. Review and clean up these files manually when appropriate. New transfers recorded by SeedSyncarr remain eligible for pruning after import."
- **D-10:** The draft 1.8.2 release notes (CHANGELOG) carry the same notice. Publication happens in Phase 134.

### Skipped-prune message (PRUNE-06)
- **D-11:** When an imported item isn't pruned for lack of ownership, log at **INFO**, once per item per reason, naming the item and the specific reason (for example no SeedSyncarr ownership record, or unowned content in the folder). Repeated checks with the same reason go to DEBUG. Log again at INFO if the reason changes.
- **D-12:** Pre-upgrade items are logged the same way. Use "no SeedSyncarr ownership record" unless the item is reliably known to have started before the upgrade. Don't add migration tracking just to change the wording.
- **D-13:** Log values that come from webhooks or the remote scanner are sanitized (CWE-117, `sanitize_log_value`), as with existing log lines.

### Record lifetime
- **D-14:** An ownership record is retired when its item is **confirmed** gone: pruned, deleted, or absent from both the seedbox and the local folder under the existing absence rules. A failed scan or a temporarily unavailable folder doesn't count as gone.
- **D-15:** If a record is evicted at the capacity limit, log it visibly (not just at DEBUG). Eviction fails safe: the item becomes unprunable, and nothing (including name/size matching) recreates its record.
- **D-16:** Each transfer gets a fresh record. After confirmed deletion the old record is retired. A re-grab writes new ownership before transferring into an empty destination, and becomes eligible only after verified completion. Resuming the same interrupted transfer keeps its existing record. Import confirmations from before the re-grab must not authorize pruning the new transfer.
- **D-17 (owner decision 2026-11-29, post-research):** D-04 stays strict with no metadata exceptions. NAS/OS metadata files (`@eaDir`, `.DS_Store`, `Thumbs.db`, etc.) inside a release folder count as untransferred content: they block pruning, the folder is left intact, and the INFO skip log names the specific untransferred file that blocked it (sanitized per D-13). No deletion allowlist.
- **D-18 (owner decision 2026-11-29, post-research, extends D-14):** Once SeedSyncarr observes that a completed owned item's local copy is gone, it revokes that record's permission to delete local files, even if the seedbox copy remains. Transfer history may be kept separately if needed, but it must never authorize deletion. A later same-named file must not inherit the old record.
- **D-19 (owner decision 2026-11-29, closes the D-18 between-scans gap):** Observing a disappearance only helps when the scan sees it; a file deleted and replaced between scans could still inherit stale permission. Before pruning, each file on disk must match the **recorded identity** of the file SeedSyncarr transferred, not just its name. At minimum that means size plus modification time captured at transfer completion; inode/device too where available. A full content hash is not required. Any mismatch counts as unowned content (D-04 skip, logged with the reason). Name match alone never authorizes deletion.
- **D-20 (follows from PRUNE-02/D-06, orchestrator ruling 2026-11-29 after plan check):** An incomplete ownership record whose transfer is abandoned (stopped before writing, lftp job failed after acceptance, queue lost on restart) must not later authorize pruning a same-named copy placed by hand or another tool. The record must be voided once no transfer is in flight and nothing it wrote is on disk, so that a later hand-placed copy is never marked complete. A later queue into the empty destination makes a fresh claim (D-16). Regression test: queue → stop at 0 bytes → hand-place → import → not pruned (red before fix).
- **D-21 (owner decision 2026-11-29, empty-folder limit of D-18):** A successful but empty local scan does not revoke records immediately, because an empty listing can't be told apart from an unmounted share. Accepted and documented, with two conditions. (a) D-19 must fail closed: a missing, unreadable or mismatched file identity always blocks deletion. (b) Docs describe the limit precisely: stale records stay until the existing absence rule clears them, and that rule only fires once the item is gone from both the seedbox and local. So **no 24-hour maximum is promised** while the seedbox copy remains. "The folder is usually non-empty" is context, not a safety guarantee; the identity check is what makes this acceptable.
- **D-22 (owner decision 2026-11-29, grown releases):** Fail safe. Original identity records are captured once and never extended. Any file added by a follow-up transfer after verified completion has no recorded identity and blocks pruning of the whole folder, with the reason logged. Named regression test plus a docs sentence: a follow-up transfer can leave a folder that needs manual cleanup. Do not expand the deletion-authority logic to re-verify.
- **D-23 (owner decision 2026-11-29, device-identity policy for D-19):** Within one process run, compare device, inode, size and modification time. After a restart, require inode, size and modification time to match; the device number is not compared across runs, because btrfs and bind mounts can renumber devices. Missing or unreadable identity fields always block pruning (fail closed). Enforce the run boundary with a fresh run identifier generated on every process start. Docs must not claim this always catches replacement files: inode reuse or a different mounted filesystem can produce matching metadata. It is a practical guard against accidental replacement, not proof of identical content.
- **D-24 (owner decision 2026-11-29, claim save failure):** Refuse the transfer. Persisting ownership is a prerequisite (D-01), so a failed save prevents the transfer from starting. The item stays available for retry, a clear persistence error is shown (generic to the user, details in the server log), and source and destination files are untouched. Once storage is fixed, a retry must save the record successfully before transferring.
- **D-25 (owner decision 2026-11-29, plan-review round 3; amends D-07's "re-arm and defer logic stays in place"):** Pause pruning only for extractions whose possible write destinations overlap release folders. Uncertain or unresolved overlap stays blocking (fail closed). Deferred pruning work blocked by an extraction is preserved, not abandoned, and rescheduled when the blocking extraction ends, whether that extraction is the release's own or another release's (including a release shown as EXTRACTING). On reschedule, ownership, identity (D-19/D-23), import eligibility, epoch, state and the safety delay are re-checked. The bounded give-up stays for all non-extraction deferral reasons. Regression: an extraction outlasting the retry limit eventually permits cleanup without another import webhook.
- **D-26 (owner decision 2026-11-29, residual T-131-84):** Mitigate and accept the remainder. Device+inode equality of the two configured roots treats identical directories, including the same host directory bind-mounted twice, as the same folder. Device+inode equality does **not** prove that different directories can't overlap through nested bind mounts, so any overlap that can't be resolved blocks pruning (D-25 rescheduling applies). Resolved-destination containment within the configured extraction folder is checked before extraction **and again before publishing**, covering staging paths. Escaping destinations are refused. SECURITY.md documents the remaining symlink-swap / check-to-delete race with its prerequisites and possible deletion impact. Never describe a blanket pruning pause as closing this fully: pausing pruning doesn't stop an extraction writing outside its intended destination.
- **D-27 (owner decision 2026-11-30, gap closure SA-01; refines D-20):** A single-file claim is voided when an lftp leftover (temp or pget-status file) and the final file coexist on disk while lftp has no job for the item, confirmed on two consecutive checks. An empty leftover temp counts as nothing written (claim voided). The file is left for the user to clean up; no log or doc advises removing the leftover. Accepted cost: if lftp ever leaves a stray status file after a successful download, SeedSyncarr stops managing that file (never deleted wrongly, just never pruned); the segmented stop/resume NAS walkthrough gates the 1.8.2 tag. SA-02 and SA-03 accepted as documented residual risks (owner 2026-11-29).
- **D-28 (owner decision 2026-11-30, re-verification gap: folder form of SA-01; extends D-27 to directory claims):** Fix it, do not accept as a residual. An incomplete directory claim whose release folder holds no bytes is voided by the same abandoned-claim rule (lftp status available, no job for the item and not submitted-and-unobserved, two consecutive checks, and at startup), so files later copied into that folder by hand are never pruned. "Holds no bytes": empty sub-folders count as empty (at any depth), and empty lftp leftover files count as nothing written (the D-27 rule). Any non-empty file, a symlink, a non-regular file, or any probe error means not empty (fail safe: the claim stays, nothing new becomes deletable). SECURITY.md residual 1 must then describe this accurately. **Clarified by owner 2026-11-30 (plan review):** a 0-byte file under an ordinary (non-lftp-leftover) name is content — a zero-byte file is still a file and its name does not establish who created it — so the folder is not empty and no fresh claim is made over it. Tag gate: the NAS check that a folder transfer stopped before writing anything leaves only empty folders and empty lftp temp/status files blocks the 1.8.2 tag (Phase 134 criterion 5).
- **D-29 (owner decision 2026-11-30, plan review of the D-28 gap; corrects residual 1, tightens D-19):** Keeping a claim must never authorize deleting files added later. D-19 requires each pruned file to match the recorded identity of the file SeedSyncarr transferred; recording the identity of whatever is on disk at completion (including a hand-placed copy) contradicts that rule and must be corrected, not documented as a residual. Completion may record a file only when there is evidence SeedSyncarr wrote it. Orchestrator technical approach: a file is recorded at completion only if its inode change time (ctime) lies inside the transfer window (at or after the claim was written, and no later than lftp releasing the item plus a small slack); any file outside the window, or whose ctime cannot be read, is not recorded and so blocks pruning (fail closed: content stays, never wrongly deleted). Accepted cost: storage whose ctime comes from a different clock (e.g. some network mounts) can make a genuine download unprunable; logged. SECURITY.md residual 1 is rewritten to say what remains after this, no more.
- **D-30 (owner decision 2026-11-30, after Codex round 6 and plan-checker iteration 2; supersedes the technical approach in D-29, keeps its requirement):** Timestamps can detect changes but cannot establish authorship. Phase 131 executes the folder fix (131-18) and the docs/gate plan (131-19) only. Plans 131-20 and 131-21 (ctime write-evidence windows) are explicitly SUPERSEDED, not implemented. D-29's guarantee (keeping a claim never authorizes deleting files added later) is delivered by a separate staging-based ownership phase with its own design, planning and review, covering interrupted transfers, restarts, destination collisions and ownership persistence during publication (lftp writes to a private staging folder; SeedSyncarr moves finished files into the downloads folder and records identity at that move). Its completion and verification block the 1.8.2 tag. Until then the gap stays documented as UNRESOLVED (SECURITY.md residual 1), never described as closed. Justified scope: it establishes the ownership guarantee deletion depends on.

### Claude's Discretion
- Storage shape and location of the ownership records (for example a new key in the controller persist file, written through the atomic `Persist.to_file`), the marker key, and the capacity numbers, within D-14 and D-15.
- How "transfer started into an empty destination" is detected at queue time, covering both auto-queue and manual queue.
- How extraction outputs are recorded and how the prune-time "every file covered" check is performed.
- Whether the existing "Auto-delete refused ... not downloaded by SeedSyncarr" WARNING lines are kept, reworded, or folded into the new INFO skip reasons, as long as D-11's no-repeat rule holds for ownership skips.
- Wording updates to README / docs/CONFIGURATION.md / SECURITY.md wherever they describe pruning eligibility, so they match the new behavior exactly. They already promise "only releases SeedSyncarr itself downloaded", which this phase makes true.

</decisions>

<specifics>
## Specific Ideas

- Owner principle: "Option 2's claimed downside is avoidable: durable ownership records let SeedSyncarr resume its own interrupted transfers without losing pruning eligibility." Safety comes first, and correctness for SeedSyncarr's own resumes is kept by recording ownership before the transfer starts.
- Regression tests must cover, at minimum, each of these, and fail before the fix and pass after:
  - a hand-placed name/size match with a legitimate webhook, and with a forged one
  - a mixed pack
  - an extra file added mid-transfer
  - an in-flight transfer at upgrade
  - a resume of an owned transfer, still pruned (PRUNE-07)
  - an extracted release, still pruned
  - a re-grab with an old import confirmation
  - eviction at the cap
  - a failed scan not retiring a record
  - the upgrade notice logged once on upgraded state and never on a fresh install
- The strict rule is a safety fix. It does not claim zero data-loss risk overall (ROADMAP owner rulings).

</specifics>

<canonical_refs>
## Canonical References

**Downstream agents MUST read these before planning or implementing.**

### Requirements and scope
- `.planning/REQUIREMENTS.md` — PRUNE-01..07 (Pruning Eligibility), Out of Scope table (strict upgrade, no automatic cleanup of pre-upgrade files)
- `.planning/ROADMAP.md` — v1.8.2 owner rulings, CI gate, Phase 131 goal and success criteria and the scope note; Backlog 999.9 (provenance for this work, with the code locations from review WR-02 / SA-01 / SA-02)

### User-facing promises this phase makes true
- `README.md` — How It Works (~line 86, "applies only to releases SeedSyncarr itself downloaded"), Security section (~lines 218-226, forged-import sentence)
- `docs/CONFIGURATION.md` §[AutoDelete] (~line 169) — eligibility promise, `delay_seconds` default 60
- `SECURITY.md` — security posture text about pruning and forged imports
- `CHANGELOG.md` — draft 1.8.2 entry carries the D-09 upgrade notice

### Codebase maps
- `.planning/codebase/ARCHITECTURE.md`, `.planning/codebase/CONCERNS.md`, `.planning/codebase/TESTING.md`

</canonical_refs>

<code_context>
## Existing Code Insights

### Reusable Assets
- `ControllerPersist` (`src/python/controller/controller_persist.py`): JSON keys `downloaded`, `extracted`, `stopped`, `imported`, `imported_children`, `absent_since`; `BoundedOrderedSet` with per-collection eviction counters. This is the natural home for an ownership key and the upgrade marker. It loads in `from_str` and is written by the atomic `Persist.to_file` (Phase 118).
- `sanitize_log_value` (`common`) for CWE-117-safe log values.
- The absence/lifecycle tracking in `ModelPipeline` (`_LIFECYCLE_ABSENCE_THRESHOLD_SECONDS`, `absent_since`, `_on_root_lifecycle_reset`) already detects re-grabs and "confirmed gone", which D-14 and D-16 can hook into.

### Established Patterns (and why `downloaded` can't be ownership)
- `downloaded_file_names` has several writers with different meanings:
  - `ModelPipeline.detect_and_track_download` / `_commit_downloaded_membership`: any model DOWNLOADED/EXTRACTED state, which comes from `ModelBuilder._check_downloaded_state` (local_size ≥ remote_size, the name/size match that admits hand-placed files)
  - the import-evidence commit in `Controller.__check_webhook_imports` (~line 970)
  - `CommandProcessor` DELETE_LOCAL (~line 300, "completed and intentionally removed")
  - the `imported` + remote-copy commit
- Pruning reads it at two gates: the webhook evidence gate (`controller.py` ~line 839) and the Timer-fire evidence gate (`controller.py` ~line 1413, "Auto-delete refused ... not downloaded by SeedSyncarr"). Both must move to ownership plus coverage of every file.
- `AutoDeleteManager.run_bfs_and_coverage` (`auto_delete_manager.py`) already walks on-disk children for the per-child import coverage check. The "every file owned" check (D-04) can reuse that walk.
- Early child credits (`__credit_early_child`, pending notices, the post-transfer grace window) write `imported_children` only and never arm deletion on their own. They stay as they are; final deletion additionally needs ownership.

### Integration Points
- Transfer start: auto-queue (`controller/auto_queue.py`) and manual queue commands (`controller/command_processor.py`) feeding `LftpManager`. Ownership is written before the transfer starts (D-01), together with the "destination empty" check.
- Extraction completion: `ModelPipeline` extracted results (`extracted_file_names`) and `controller/extract/` record outputs from owned archives (D-03).
- Auto-delete Timer fire path in `controller.py` (~lines 1395-1500) and webhook acceptance (~lines 820-1040).
- Startup: persist load in `Controller.__init__` (~line 197), where the D-08 upgrade detection and marker go.

</code_context>

<deferred>
## Deferred Ideas

- Per-file pruning: deleting only the SeedSyncarr-owned files from a mixed folder and leaving the rest. The owner kept it out of this milestone; backlog candidate.

</deferred>

---

*Phase: 131-prune-only-transferred-files*
*Context gathered: 2026-11-29*
