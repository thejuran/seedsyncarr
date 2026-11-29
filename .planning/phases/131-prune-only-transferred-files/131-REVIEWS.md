---
phase: 131
reviewers: [codex]
reviewed_at: 2026-11-29T21:57:37Z
plans_reviewed: [131-01-PLAN.md, 131-02-PLAN.md, 131-03-PLAN.md, 131-04-PLAN.md, 131-05-PLAN.md, 131-06-PLAN.md, 131-07-PLAN.md, 131-08-PLAN.md]
round: 2
---

# Cross-AI Plan Review — Phase 131

Reviewer: Codex (codex-cli 0.153.4, `codex exec --skip-git-repo-check --sandbox read-only`), run in parallel with bm-plan-checker per CLAUDE.local.md.

## Codex Review

## Summary

The plans are well organized and substantially improve the current name/size-based deletion rule, but **I recommend revision before execution**. The main blockers are durable-claim failure handling, stale webhook events crossing transfer lifecycles, incomplete extraction provenance, and extraction results arriving before ownership completion. Several tests also bypass the production sequencing that would expose these problems. The dependency order is sensible; the concerns are primarily correctness gaps within the proposed contracts.

## Strengths

- Ownership is separated from the legacy downloaded list, with a strict upgrade policy and clear user notice.
- Both scheduling and deletion receive ownership checks, while the final disk walk catches content absent from the model.
- Identity snapshots, strict metadata handling, sanitized reasons, and deduplicated logs closely follow the owner’s decisions.
- The queue chokepoint and existing atomic persistence implementation are appropriate integration points.
- The plans explicitly preserve import coverage, state guards, safety delay, and manual Delete Local behavior.
- Test migration is budgeted explicitly, with instructions to preserve existing assertions rather than simply make the suite green.
- Documentation and release-note work are included without expanding into Phase 132 authentication changes.

## Concerns

- **HIGH — 131-02 / 131-04: Failed persistence does not satisfy the durable-before-transfer contract.**  
  `persist_now()` suppresses errors, and the queue path proceeds with a record that can authorize pruning entirely in memory. This directly conflicts with D-01. There is also a more dangerous rollback case: the initial claim saves successfully, `lftp.queue()` fails, and saving the withdrawal fails. After restart, the persisted incomplete claim remains; a subsequently hand-placed matching file can be completed and treated as owned. The existing [persistence callback](/Users/julianamacbook/seedsyncarr/src/python/seedsyncarr.py:279) exposes write failures, so suppressing them is a new policy choice, not an infrastructure limitation. Call-order mocks do not test durability or crash recovery.

- **HIGH — 131-04 / 131-07: Fresh claims do not invalidate already-enqueued webhook events.**  
  Clearing `imported`, `imported_children`, controller pending notices, and timers misses the raw `WebhookManager` queue. Its [events contain only source, name, and provenance](/Users/julianamacbook/seedsyncarr/src/python/controller/webhook_manager.py:36), without an arrival timestamp or lifecycle identifier. Furthermore, [commands run before webhook processing](/Users/julianamacbook/seedsyncarr/src/python/controller/controller.py:391). An old import already queued before a fresh claim can therefore be processed afterward against the new transfer. The proposed re-grab tests cover previously committed credits, but not this queue boundary. That leaves D-16 incomplete.

- **HIGH — 131-02 / 131-06: Extraction ownership is granted without proving ownership of the source archives.**  
  `add_extracted()` requires only a complete directory record and an output path inside the root. The current [extractor selects all local archives](/Users/julianamacbook/seedsyncarr/src/python/controller/extract/dispatch.py:128), including local-only archives. Neither the extraction task nor its result identifies the ownership generation or verifies source archive identities. Consequently, outputs from an unowned or replaced archive can enter the owned set; if that archive is subsequently removed, those outputs may pass pruning checks. This violates D-03’s requirement that extraction provenance originate from validly owned archives.

- **HIGH — 131-05 / 131-06: Valid extraction outputs can be discarded permanently because of pipeline ordering.**  
  The existing pipeline [feeds extraction results before building the new model](/Users/julianamacbook/seedsyncarr/src/python/controller/model_pipeline.py:86). Plan 06 forwards outputs during that feed, but `add_extracted()` rejects incomplete records. If extraction completes before the pipeline has marked the transfer complete—for example, while scanner state catches up—the outputs are dropped. Plan 05 can then complete the ownership record later in that same cycle, but nothing replays the outputs. A genuinely transferred and extracted release remains unprunable. The proposed extraction scenarios pre-complete ownership, hiding this PRUNE-07 failure.

- **HIGH — 131-03 / 131-07 / 131-08: The reservation does not exclude all SeedSyncarr writers as claimed.**  
  The current [EXTRACT command](/Users/julianamacbook/seedsyncarr/src/python/controller/command_processor.py:235) takes no root reservation, and extraction publishing runs asynchronously. The plans add none. A stale model can therefore allow extraction to be submitted while the pruning check/deletion proceeds. The documented residual is broader than an outside writer landing a file in a “sub-second” gap: SeedSyncarr’s own extractor is not excluded, and subprocess scheduling supplies no upper bound on the gap. This undermines the stated justification for the final check’s placement.

- **MEDIUM — 131-02 / 131-05: Scan-health and reconciliation contracts contradict their implementation instructions.**  
  The plans promise that failed, missing, or empty local scans retire nothing, but the both-sides absence branch checks only `remote_scan_ok`; the 25-hour scenario explicitly retires with no local scan. Conversely, retaining `build_and_apply_model()`’s early return means reconciliation does not run on unchanged model cycles. The [builder invalidates its cache only when inputs change](/Users/julianamacbook/seedsyncarr/src/python/controller/model_builder.py:50), so successful repeated scans need not advance retirement checks or retry failed completion capture. Tests forcing `has_changes=True` miss this behavior.

- **MEDIUM — 131-01 / 131-02 / 131-06: Runtime bounds and serialization bounds differ.**  
  Loading rejects records exceeding the combined transferred/extracted file cap, but `ownership_add_extracted()` has no specified equivalent runtime check. A record can therefore work in memory and disappear after restart. The nominal limits also permit up to 100 million file identities across 10,000 roots. Repeated deep copies in ownership getters, model observation collection, and full-state immediate saves could become expensive. `_session_ids` and `_ownership_limit_warned` also lack explicit lifetime bounds.

- **MEDIUM — 131-03 / 131-07 / 131-08: Identity and dry-run promises exceed the specified checks.**  
  Plan 03 deliberately ignores device identity after restart, although D-19 requests inode/device where available. That weakens detection across filesystem or mount replacement and needs an explicit policy decision. Separately, Plan 07 skips the content check for non-deletable states in dry-run mode, so it can report “Would delete” for an incomplete record or a folder with foreign content. That contradicts the new dry-run documentation.

- **MEDIUM — 131-07 / 131-08: Validation and documentation overstate what has been demonstrated.**  
  The disk-mirror helper is reasonable for isolated timer tests, but it makes disk contents equal ownership by construction. It cannot establish the integrated safety guarantee. The new scenarios also largely use mocked model construction, immediate callback invocation, and mock persistence. Finally, README’s proposed unconditional “cannot cause the deletion of files placed by hand” conflicts with the same plans’ accepted claim-to-completion and check-to-delete risks. Shape validation likewise cannot establish that a deliberately edited, structurally valid ownership record represents a genuine transfer.

## Suggestions

- **Make persistence success part of the claim contract.** Return a result or propagate failure. Do not submit an owned transfer until its claim is saved. Specify crash-safe handling for failed submission and failed withdrawal; add real-file save/reload tests with injected failures at each boundary.

- **Bind imports to transfer lifecycles.** At minimum, timestamp events when enqueued and reject events predating the fresh claim. Test an old webhook queued before the re-grab command but drained afterward. Distinguish this fix from detecting externally replayed events, which may require stronger webhook identifiers.

- **Carry extraction provenance explicitly.** Include the ownership record ID and the verified source archive identities in extraction tasks/results. Reject results for a different generation or unowned source. Retain valid early results until completion can be verified, with bounded storage and explicit failure behavior.

- **Resolve extraction/delete concurrency.** Extend reservations to extraction submission and its active lifetime, or introduce another explicit exclusion mechanism. Test an extraction command racing the final pruning check. Correct the residual-risk wording to match the actual guarantee.

- **Separate reconciliation from model rebuilding.** Run lifecycle evaluation on relevant scan results even when the model is unchanged. Specify exactly what constitutes reliable local absence, then make the algorithm, tests, and D-14/D-18 claims agree.

- **Enforce limits on every mutation.** Define fail-safe behavior when extraction outputs exceed the cap, clean up per-generation bookkeeping, and add a realistic aggregate storage budget. Use lightweight ownership summaries where only existence/completion is needed.

- **Add sequencing-focused regressions.** Cover same-cycle extraction completion, unchanged scans, raw queued old imports, failed claim saves, failed withdrawal saves, restart recovery, and concurrent extraction. Keep at least one integration path using real persistence and real model construction.

- **Align dry-run and documentation with the final behavior.** Always evaluate ownership content before claiming a would-be deletion. Qualify the absolute safety statements and explain metadata identity as a practical replacement check rather than proof of content authenticity.

## Risk Assessment

**HIGH.** The architecture is promising, but the current plans leave lifecycle and provenance gaps in a destructive operation. They can also strand legitimate owned transfers through ordinary asynchronous ordering. Resolve the high-severity items and add the corresponding production-sequence tests before treating the phase as implementation-ready.

---

## Consensus Summary

Single external reviewer this round. Codex HIGH and MEDIUM concerns feed the same revision loop as the bm-plan-checker issues.

### Concerns carried into revision
- HIGH: claim persistence failure / failed withdrawal save (131-02, 131-04)
- HIGH: already-enqueued webhook events crossing a fresh claim (131-04, 131-07)
- HIGH: extraction provenance not bound to owned source archives (131-02, 131-06)
- HIGH: extraction results arriving before ownership completion are dropped (131-05, 131-06)
- HIGH: EXTRACT command not excluded by the root reservation (131-03, 131-07, 131-08)
- MEDIUM: scan-health / reconciliation on unchanged models (131-02, 131-05)
- MEDIUM: runtime vs load caps, aggregate size, bookkeeping lifetime (131-01, 131-02, 131-06)
- MEDIUM: device-identity policy and dry-run "would delete" for non-deletable states (131-03, 131-07, 131-08)
- MEDIUM: validation realism and README absolute-safety wording (131-07, 131-08)


---

## Codex Review — Round 2 (after revision 1)

## Round-1 resolution table

Statuses assess the revised plans, not an implemented fix.

| Round-1 concern | Status | Assessment |
|---|---|---|
| HIGH: Failed claim persistence and withdrawal recovery | **RESOLVED** | Transfers now require a successful claim save; real-file failure tests and startup voiding cover recovery, subject to the explicitly documented downtime residual. |
| HIGH: Queued imports crossing transfer lifecycles | **PARTIAL** | Arrival timestamps close the original stale-event case, but the cutoff is recorded after submission and can reject a valid new import. |
| HIGH: Extraction without owned source archives | **PARTIAL** | Generation IDs and source identities help, but coalesced multipart volumes remain unreported; checking the folder afterward cannot establish their provenance. |
| HIGH: Extraction results arriving before completion | **RESOLVED** | Bounded pending results and same-cycle/later-cycle tests address the original ordering problem. A separate result-delivery race remains below. |
| HIGH: Extraction/delete mutual exclusion | **PARTIAL** | Plan 10 covers operations sharing a root name; extraction can publish into another root whose reservation it does not hold. |
| MEDIUM: Scan health and unchanged-model reconciliation | **PARTIAL** | Unchanged scans now trigger reconciliation, but elapsed failed-scan time still counts toward the claimed “sustained successful absence” threshold. |
| MEDIUM: Runtime/storage bounds and bookkeeping | **PARTIAL** | Aggregate identity limits and lightweight snapshots improve matters; pending extraction payloads remain unbounded within each root, and `ownership_put` bypasses validation. |
| MEDIUM: Identity/device policy and dry-run | **PARTIAL** | Dry-run now checks content consistently. Ignoring available device identity after restart remains a relaxation of the locked decision, without an explicit owner ruling. |
| MEDIUM: Integration evidence and overstated documentation | **RESOLVED** | Real persistence, real ModelBuilder scenarios, Linux transfer assertions, and qualified residual-risk wording address the original concern. Actual CI results remain required. |

## Summary

**Revise before execution.** This is a substantial improvement: the original durability blocker is addressed, the dependency order is coherent, and the validation strategy is much stronger.

The remaining blockers concern extraction provenance and the scope of extraction/delete exclusion. There is also a new asynchronous delivery gap that can leave an owned, successfully extracted release permanently unpruned after an otherwise valid import.

## Strengths

- Claim persistence is now an explicit prerequisite for starting an owned transfer.
- Tests cover real save/reload behavior and injected persistence failures.
- Generation IDs connect extraction submission to ownership records.
- Reconciliation no longer depends entirely on rebuilding the model.
- Plan 10 correctly recognizes that submission acknowledgement is necessary; a model-state check alone is insufficient.
- Documentation now describes the accepted external-writer window without inventing a time bound.
- The revised order—06 → 10 → 07 → 09—makes sense and introduces no dependency cycle.

## Concerns

### HIGH — Remaining: Multipart extraction sources are still not fully proven  
**Plans 131-02, 131-03, 131-06**

Plan 06 records identities only for `task.archive_paths` after coalescing. The actual [coalescing code](/Users/julianamacbook/seedsyncarr/src/python/controller/extract/dispatch.py:413) removes `.rNN` volumes from that list, although the archive extractor consumes them.

The subsequent whole-folder check is insufficient. For example:

1. An owned `.rar` has an unowned companion `.r00`.
2. Extraction reads both, but reports only the `.rar`.
3. The companion disappears before the controller processes the result.
4. The remaining folder contains owned files and reported outputs, so the outputs can become owned.

This is the original source-provenance problem in a narrower form. It occurs before the final pruning check and is not covered by the accepted check-to-delete residual.

**Required change:** capture and validate every input volume before extraction, or refuse ownership attribution when the complete input set cannot be established.

### HIGH — New: Reservations do not cover extraction into another release root  
**Plans 131-06, 131-10, 131-08**

Plan 10 reserves and tracks the extraction **source root**, but the extractor can publish elsewhere.

The existing [single-file extraction path](/Users/julianamacbook/seedsyncarr/src/python/controller/extract/dispatch.py:157) publishes directly into the configured extraction directory. An archive `bundle.rar` can therefore publish `Pack/video.mkv` while pruning holds the reservation for `Pack`. Its pending flag belongs to `bundle.rar`, so the timer for `Pack` sees no extraction pending.

Ignoring single-file archive outputs for ownership does not prevent this write. Configured extraction destinations can create similar overlaps.

**Required change:** exclusion must cover actual publication destinations. A conservative broader exclusion while such extractions run is acceptable; alternatively, coordinate publication with destination reservations. Add a cross-root race test.

Until then, the documentation cannot claim that all SeedSyncarr extraction writes are excluded during pruning.

### HIGH — New: “Extraction finished” can precede delivery of ownership outputs  
**Plans 131-06, 131-07, 131-10**

Plan 10 clears pending state once an acknowledged status no longer lists the task. However, the existing [worker](/Users/julianamacbook/seedsyncarr/src/python/controller/extract/dispatch.py:223) removes the task before notifying completion listeners. Status and completion results also travel through separate multiprocessing queues.

Consequently, the controller can receive a terminal status before receiving the outputs:

1. Pending extraction clears and the model becomes deletable.
2. An already-armed timer fires.
3. The disk contains extracted outputs that have not yet been recorded.
4. The content gate treats them as terminal unowned content.
5. The completion result arrives later and records them, but nothing re-arms deletion.

The existing [arm-on-commit loop](/Users/julianamacbook/seedsyncarr/src/python/controller/controller.py:1006) skips roots already marked imported, so it does not reliably recover this case.

**Required change:** retain a “completion result awaiting application” state until the controller processes the matching success/failure result. Test delayed completion delivery independently of status delivery.

### MEDIUM — New: Fresh-claim timestamps are recorded too late  
**Plans 131-04, 131-07**

The cutoff is assigned after `CommandProcessor.handle()` returns, following persistence and `lftp.queue()`.

A small transfer can complete and produce a legitimate import while queue submission is returning. That event is newer than the claim but older than the recorded cutoff, so it is discarded as belonging to the previous transfer. Without another webhook, pruning never starts.

**Required change:** capture the monotonic cutoff when the fresh claim is created, before submission, and return that exact timestamp to the controller. Test an import enqueued inside the queue mock’s side effect.

### MEDIUM — Remaining: Failed-scan intervals still count toward absence  
**Plans 131-02, 131-05**

`reconcile()` retains `absent_since` when either scan fails, then compares wall-clock elapsed time on the next successful observation.

A successful absence observation, 25 hours of failed scans, and one successful absence observation therefore retire the record immediately. This contradicts the revised promise that the threshold is counted only while both scans succeed.

**Required change:** reset or suspend the absence interval across scan failure, or explicitly revise the contract. Test success → prolonged failure → recovery, rather than only “failure on every call.”

### MEDIUM — Remaining: Device identity policy still needs a decision  
**Plans 131-02, 131-03, 131-08**

The revision documents the tradeoff but still deliberately ignores an available persisted device number after restart. Calling that an interpretation of “where available” does not resolve the conflict with D-19.

Also, evicting an ID from `_session_ids` silently weakens checking even within the same process.

**Required change:** preserve fail-closed comparison unless the owner explicitly accepts the weaker policy. If accepted, document filesystem replacement as a concrete residual; it need not involve deliberate metadata forgery.

### MEDIUM — Remaining/new: Bounds and test instructions contain executable contradictions  
**Plans 131-01, 131-02, 131-03**

Three corrections are needed before these plans can execute as written:

- `_pending_extractions` limits root count but not entries or bytes per root. Repeated results for one incomplete root can grow indefinitely.
- Plan 01 promises matching runtime/load limits, but explicitly says `ownership_put` does not validate. Its public contract therefore permits records that disappear on reload.
- Plan 02’s shared fixture constructs `TransferOwnership` without a persistence callback, while its ordinary claim tests expect `FRESH`. The revised implementation requires `UNOWNED`. Plan 03 inherits this fixture.

**Required change:** cap pending payloads before retaining them, enforce or narrow the mutation contract, and give ordinary fixtures a successful callback. Keep no-writer tests separate.

## Suggestions

Prioritize these focused additions:

1. Multipart-source provenance test with a consumed companion removed before result processing.
2. Cross-root extraction versus pruning race.
3. Terminal extraction status delivered before its completion result.
4. Valid import arriving during queue submission.
5. Successful absence interrupted by prolonged scan failure.
6. Pending extraction payload-cap and corrected fixture tests.

Avoid adding more independent flags unless necessary. A per-request extraction lifecycle carrying sequence number, ownership generation, destination scope, and result-application status would make the exclusion contract easier to reason about.

## Risk Assessment

**HIGH.** Most round-1 issues are meaningfully addressed, but the plans still permit incomplete extraction provenance and an internal writer outside the claimed deletion exclusion. The new status/result ordering gap also threatens PRUNE-07 through ordinary asynchronous behavior. These should be resolved before implementation begins.


### Round 2 concerns carried into revision 2
- HIGH: multipart .rNN companion volumes not in reported source identities (02, 03, 06)
- HIGH: extraction can publish into a different root than the reserved source root (06, 10, 08)
- HIGH: terminal extract status can precede completion-result delivery (06, 07, 10)
- MEDIUM: fresh-claim cutoff timestamp recorded after submission (04, 07)
- MEDIUM: failed-scan intervals still count toward absence (02, 05)
- MEDIUM: device identity after restart (owner decision)
- MEDIUM: pending extraction payload bounds, ownership_put validation, fixture persist callback (01, 02, 03)
