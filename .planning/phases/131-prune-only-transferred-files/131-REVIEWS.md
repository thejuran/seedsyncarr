---
phase: 131
reviewers: [codex]
reviewed_at: 2026-11-29T21:57:37Z
plans_reviewed: [131-01-PLAN.md, 131-02-PLAN.md, 131-03-PLAN.md, 131-04-PLAN.md, 131-05-PLAN.md, 131-06-PLAN.md, 131-07-PLAN.md, 131-08-PLAN.md, 131-12-PLAN.md, 131-13-PLAN.md, 131-14-PLAN.md, 131-15-PLAN.md, 131-16-PLAN.md, 131-17-PLAN.md, 131-18-PLAN.md, 131-19-PLAN.md, 131-20-PLAN.md, 131-21-PLAN.md]
round: 10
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


---

## Codex Review — Round 3 (after revision 2)

## Round-2 resolution table

These statuses assess the plans, not an implemented fix.

| Round-2 concern | Status | Assessment |
|---|---|---|
| HIGH: Multipart extraction sources incompletely proven | **RESOLVED** | Plans 02/06 require a complete pre-read folder inventory, validate every reported source, and test a foreign companion removed before result processing. |
| HIGH: Reservations miss publication into another root | **RESOLVED** | Plan 10 registers cross-root requests before checking reservations and blocks all prune attempts until their outcomes are applied. The two-sided ordering closes the identified race. |
| HIGH: Terminal status precedes delivery of ownership outputs | **PARTIAL** | Request outcomes replace status-based clearance, fixing the original queue-ordering gap. Clearance still precedes application of outputs retained pending transfer completion; see concern 2. |
| MEDIUM: Fresh-claim timestamp recorded too late | **RESOLVED** | The claim captures its cutoff before persistence and submission; plans 04/07 test an import arriving inside `lftp.queue()`. |
| MEDIUM: Failed-scan intervals count toward absence | **RESOLVED** | Failed scans clear the interval, and a new process cannot honor an earlier interval. Recovery and restart tests cover both. |
| MEDIUM: Device policy lacks an owner decision | **RESOLVED** | D-23 explicitly authorizes the policy. Persisted run identifiers replace evictable session bookkeeping, and documentation names the residual risks. |
| MEDIUM: Pending bounds, mutation validation, and fixtures contradict their contracts | **RESOLVED** | Pending payloads now have per-root and aggregate entry caps; insert/completion/extraction mutations validate; ordinary fixtures supply a persistence callback. |

The previously resolved durability and integration-evidence concerns remain addressed. Linux CI evidence is still required before implementation can be declared verified.

## Summary

**Make a focused revision before execution.** Most round-2 concerns are resolved convincingly.

The principal new regression is that conservative cross-root extraction exclusion can exhaust unrelated releases’ prune timers during healthy, ordinary extraction work. A smaller concurrency gap remains when pending extraction outputs are applied during transfer completion.

## Concerns

### HIGH — NEW: Healthy cross-root extraction can permanently strand unrelated imported releases  
**Plans 131-10, 131-07**

Plan 10 makes every root extraction-pending while any cross-root request is open—including parked requests. Each affected timer consumes the existing bounded re-arm budget.

A normal extraction or extraction backlog lasting longer than approximately 24 minutes at the default delay can therefore cause **every imported release whose timer expires during that period** to give up. When extraction finishes, the plans close the request but do not reschedule those releases.

This follows directly from the existing behavior:

- [`__defer_auto_delete`](/Users/julianamacbook/seedsyncarr/src/python/controller/controller.py:1270) stops retrying after budget exhaustion.
- The [arm-on-commit loop](/Users/julianamacbook/seedsyncarr/src/python/controller/controller.py:1006) skips roots already marked imported.

This is broader than the accepted dead-extractor residual: the extractor can be healthy and making progress throughout. Separate extraction destinations make this blocking global for every extraction.

**Required change:** retain a bounded, lifecycle-aware record of prune attempts exhausted specifically by extraction exclusion, and reconsider them when the blocking requests close. Preserve import, epoch, ownership, and safety checks. Alternatively, introduce another explicit recovery mechanism without removing the existing bounded retry policy.

**Test:** hold a healthy cross-root request open through budget exhaustion, close it, and verify an unrelated owned/imported release becomes scheduled and prunes without another webhook.

### MEDIUM — REMAINING: Pending outputs are exposed between completion publication and output application  
**Plans 131-02, 131-05, 131-10**

Plan 10 closes a completed extraction request after `add_extracted()` has either recorded **or retained** its outputs. For an incomplete transfer record, retaining them is sufficient to clear extraction-pending.

Later, plan 02’s `mark_complete()`:

1. Calls `ownership_mark_complete()`, making the record complete.
2. Applies `_pending_extractions` through a separate operation.

Plan 05 runs this outside the model lock. A timer can run between these steps, observe a complete record with unrecorded extracted files, and terminally skip the release. Applying the outputs afterward does not re-arm deletion.

The incomplete-record deferral protects the period **before** step 1, but not this intermediate state.

**Required change:** make completion and pending-output application indivisible from the prune decision, or retain an explicit application-pending guard until both finish. Handing results to a pending queue must not be treated as finished application.

**Test:** pause completion immediately after `ownership_mark_complete()`, fire the timer from another thread, then release completion. Assert no terminal ownership skip and eventual pruning.

### MEDIUM — NEW: Test migration classifies eligibility by expected deletion outcome  
**Plans 131-11, 131-09**

The blanket instruction that a test whose point is “must not be deleted” must never receive ownership is too broad.

An owned item can correctly remain undeleted because of incomplete import coverage, lifecycle state, stale epochs, shutdown, or another existing safeguard. Such tests need ownership to reach the safeguard they test. Without it, the new early ownership gate can make their no-deletion assertions pass while bypassing their original subject.

The migration audit repeats this problematic rule.

**Required change:** classify tests by **which gate they exercise**, not whether they expect deletion:

- Ownership-negative tests remain unowned.
- Tests of downstream safeguards receive valid ownership.
- Those tests retain evidence that their intended safeguard ran, such as its deferral reason, coverage result, or subsequent successful retry.

## Suggestions

Keep the next revision narrow:

1. Add extraction-completion recovery for timers exhausted by global exclusion.
2. Close the completion/pending-output application window with a deterministic concurrency test.
3. Correct the test-migration classification rule.

The per-request extraction lifecycle is a substantial improvement; these changes can build on it without another broad redesign.

## Risk Assessment

**HIGH**, specifically because healthy cross-root extraction can systematically leave otherwise eligible imported releases unpruned after the retry budget expires.

I found no new unowned-file deletion path beyond the explicitly accepted residuals. The remaining application race is narrower and rated MEDIUM.


### Round 3 concerns carried forward
- HIGH: global cross-root extraction exclusion can exhaust unrelated releases' re-arm budgets with no recovery (10, 07)
- MEDIUM: window between ownership_mark_complete and pending-output application (02, 05, 10)
- MEDIUM: test-migration classification must be by gate exercised, not by expected outcome (11, 09)


---

## Codex Review — Round 4 (scoped, after owner-authorized revision 4)

**Focused revision still needed.** This assesses the plans, not an implemented fix.

| Round-3 concern | Status | Assessment |
|---|---|---|
| Extraction exclusion strands pruning | **PARTIAL** | Disjoint destinations and recovery for unrelated releases are addressed, but the earlier state guard bypasses recovery for an actively extracting release. |
| Completion published before pending outputs applied | **RESOLVED** | Keeping the pending entry through application, reading it before the record, and adding deterministic controller-level interleaving tests closes the identified window. |
| Test migration classified by expected outcome | **RESOLVED** | Plans 07/09/11 consistently classify by the exercised gate and require evidence that the intended safeguard ran. |

**HIGH — Remaining recovery gap: EXTRACTING state masks extraction exclusion.**  
[Plan 10:363](/Users/julianamacbook/seedsyncarr/.planning/phases/131-prune-only-transferred-files/131-10-PLAN.md:363) puts the extraction guard after the existing state guard. An imported release shown as `EXTRACTING` therefore defers with `"file is in state …"`. After 25 fires, it follows the ordinary give-up branch because [parking requires the exact extraction reason](/Users/julianamacbook/seedsyncarr/.planning/phases/131-prune-only-transferred-files/131-10-PLAN.md:368). Completion never reschedules it.

This is a remaining ordinary-use non-pruning case, not a new deletion vulnerability. Preserve the state safeguard, but recognize an open blocking extraction when deciding whether exhausted work must be parked. Add a regression with the model actually showing `EXTRACTING` throughout exhaustion, then completion and pruning without another webhook. The current recovery tests keep the blocked release `DOWNLOADED`, so they miss this.

**LOW — New verification sequencing error.**  
[Plan 10 Task 2’s command](/Users/julianamacbook/seedsyncarr/.planning/phases/131-prune-only-transferred-files/131-10-PLAN.md:331) excludes only `TestExtractionExclusion`. It also needs to exclude `TestExtractionBlockedResume`, whose controller implementation arrives in Task 3. Otherwise the required intermediate green gate cannot pass.

**T-131-84:** Accepting this is reasonable as an explicit owner-approved residual involving externally placed symlinks, but inexpensive defense is available. The existing [publication code](/Users/julianamacbook/seedsyncarr/src/python/controller/extract/dispatch.py:303) already avoids following destination-entry symlinks during merges; the remaining concern includes symlinked output-directory or staging-directory ancestors. Before extraction and publication, reject paths whose resolved destinations escape the configured extraction tree, including staging paths. This reduces exposure without scanning the entire tree, although it does not eliminate concurrent symlink replacement races. Documentation should qualify claims that SeedSyncarr’s own writes are *always* excluded.

**Risk assessment: HIGH**, limited to the remaining systematic non-pruning case above. The completion-race and test-migration revisions are satisfactory; implementation and Linux CI evidence remain outstanding.



---

## Codex Review — Round 5 (scoped fix-up)

**Focused revision still needed.** The round-4 systematic recovery gap is addressed; two narrower issues remain.

| Round-4 concern | Status | Assessment |
|---|---|---|
| HIGH: EXTRACTING masks recovery | **RESOLVED** | Parking now checks extraction requests independently of the state-guard reason. Regressions cover EXTRACTING throughout exhaustion, mixed reasons, and delayed model updates. |
| LOW: Task 2 verification sequencing | **RESOLVED** | The intermediate command now excludes both controller classes implemented in Task 3. |
| T-131-84 mitigation suggestion | **PARTIAL** | D-26’s directory-identity checks, containment checkpoints, cleanup protection and regression cases are planned. Residual-risk wording misses one remaining timing window below. |

New issues from this diff:

- **MEDIUM — Request closure between the two pending checks can still strand pruning.** [Plan 10:391–394](/Users/julianamacbook/seedsyncarr/.planning/phases/131-prune-only-transferred-files/131-10-PLAN.md:391) re-reads pending status in `__defer_auto_delete`. On the exhausted firing, a DOWNLOADED release can encounter the extraction guard, then the blocking request closes before that re-read. `extraction_open=False` and `extracting=False`, so it gives up despite this firing having been blocked by extraction. Preserve the extraction observation from the guard as an explicit boolean alongside the current-request check. Add a deterministic regression that closes the request between those reads and verifies rescheduling without another webhook.

- **LOW — Residual documentation excludes swaps during unpacking.** [Plan 08:194](/Users/julianamacbook/seedsyncarr/.planning/phases/131-prune-only-transferred-files/131-08-PLAN.md:194) describes the remaining symlink race only after the second check or during publication. A staging ancestor swapped **after the first check, while unpacking**, can already redirect writes outside the tree; rejection at the second check cannot undo those writes. Plan 06 explicitly acknowledges leaving such writes in place. Include this window in SECURITY.md’s prescribed wording, with the same prerequisites and deletion impact.

**Risk assessment: MEDIUM.** No new HIGH finding under your criteria. This is plan verification only; implementation and Linux CI evidence remain outstanding.



---

## Codex Review — Round 6 (final, diff-only)

| Round-5 issue | Resolution |
|---|---|
| MEDIUM — Request closes between pending checks | **RESOLVED.** Explicit `extraction_seen` preserves the guard’s observation. The deterministic regression verifies recovery without another webhook; fresh-budget clearing preserves bounded give-up. |
| LOW — Unpacking swap window omitted | **RESOLVED.** Prescribed wording now includes swaps during unpacking, irreversible outside writes, prerequisites, cleanup limits, and deletion impact. |

**New issues:** None found in this diff.

**Risk: LOW.** Plan verification only; implementation and Linux CI evidence remain outstanding.


## Final Status

Codex: no new issues, risk LOW. bm-plan-checker: VERIFICATION PASSED (0 blockers, 0 warnings, 3 info). Owner decisions D-17..D-26 recorded in 131-CONTEXT.md.


---

# Gap-Closure Plan Review (plans 131-12..131-16)

Reviewer: Codex (codex-cli 0.153.4, `codex exec --skip-git-repo-check --sandbox read-only`), run in parallel with bm-plan-checker per CLAUDE.local.md. Reviewed 2026-11-30.

## Gap Codex Review — Round 1

## Summary

**Revise before execution.** The plans address all owner-routed gaps, and I found no concrete new path that authorizes pruning unowned content. However, WR-01’s stale-scan failure remains possible, WR-03 still produces indefinite log spam, and the real-lftp resume proof is insufficient.

This is a source-and-plan review; proposed RED/GREEN tests have not been executed.

## Strengths

- **131-12 addresses both reproduced SA-01 sequences.** Voiding empty leftovers alone would miss immediate hand-placement and partial leftovers. Blocking single-file completion while a leftover exists covers both.
- **131-13’s in-flight guard is necessary and fail-safe.** It includes submitted-but-unobserved transfers and treats unavailable status conservatively.
- **131-14 closes the reported worker exception path** without recording failed extraction outputs as owned.
- **131-15 preserves the extraction/pruning exclusion.** Retried commands still acquire reservations and register requests through the existing processor. Accepted parked requests return success, so they should not be retried.
- **131-16 follows the owner’s scope:** document SA-02 and SA-03 rather than introducing new ownership authority. Its distinction between local verification and pending Linux CI is appropriate.

## Concerns

- **HIGH — 131-13: “No job now” does not establish that the completion candidate came from a sufficiently recent scan.**  
  [131-13-PLAN.md:151](/Users/julianamacbook/seedsyncarr/.planning/phases/131-prune-only-transferred-files/131-13-PLAN.md:151) only moves the in-flight guard; line 154 explicitly preserves candidate collection. Production collects scanner results **before** polling lftp (`model_pipeline.py:118`), permits completion using retained model data (`model_pipeline.py:474`), and includes only children currently represented on both sides (`model_pipeline.py:558`). A stale DOWNLOADED model containing only `e1` can therefore survive until lftp finishes writing `e1` and `e2`; the next empty job list permits permanently recording only `e1`. Later `e2` blocks pruning under D-22. The planned tests cover active jobs and an empty disk, but not this post-job stale-scan sequence. WR-01’s PRUNE-07 failure is narrowed, not fully closed.

- **MEDIUM — 131-15: Retry logging remains unbounded outside AutoQueue.**  
  [131-15-PLAN.md:160](/Users/julianamacbook/seedsyncarr/.planning/phases/131-prune-only-transferred-files/131-15-PLAN.md:160) prohibits controller/manager changes and leaves origin unset; lines 164–167 deduplicate only AutoQueue messages. Every retry still emits “Received command” at INFO and “Command failed” at WARNING (`controller.py:1796`, `:1802`). A full request table adds another WARNING (`file_operation_manager.py:313`). With no attempt limit and five-second spacing, persistent refusal produces indefinite noise, multiplied by pending releases. The AutoQueue-only logging test cannot detect this.

- **MEDIUM — 131-12 / 131-16: The cited integration test does not prove segmented stop/resume behavior.**  
  [131-12-PLAN.md:48](/Users/julianamacbook/seedsyncarr/.planning/phases/131-prune-only-transferred-files/131-12-PLAN.md:48) relies on `test_command_queue_file`, but that test transfers only **10 KiB** (`tests/integration/test_controller/test_controller.py:802`) and performs no stop/resume. Upstream lftp defaults to a 1 MiB minimum chunk size. Its source constructs the status filename from the local destination plus `.lftp-pget-status`; the destination is changed to the temporary name during initialization. This supports **`name.lftp.lftp-pget-status`** for the ordinary temporary-file path. The exact deployed version still needs verification. [lftp pget source](https://github.com/lavv17/lftp/blob/master/src/pgetJob.cc), [destination initialization](https://github.com/lavv17/lftp/blob/master/src/FileCopy.cc).  
  The simulated guards remove the temp and write the final file themselves, so they assume the crucial cleanup behavior. Also, an unrelated or stale extra sidecar can block a genuinely completed transfer indefinitely under the proposed check; “probing one name too many” is deletion-safe but not availability-neutral.

- **MEDIUM — 131-14: The manager test does not reproduce the global pruning stall.**  
  [131-14-PLAN.md:104](/Users/julianamacbook/seedsyncarr/.planning/phases/131-prune-only-transferred-files/131-14-PLAN.md:104) uses `manager.extract(dir_item)`. The referenced harness defaults to SAME scope (`test_file_operation_manager.py:769`), where directory extraction sets `outside=False` (`file_operation_manager.py:305`). Consequently, `is_extraction_pending("Other")` is already false before the failure. Its final false assertion proves nothing about restoring pruning elsewhere. The worker fix looks correct for the reported exception, but this test misses its principal phase-wide consequence.

- **LOW — 131-12 / 131-14 / 131-16: Several verification instructions overstate or contradict their evidence.**  
  [131-12-PLAN.md:152](/Users/julianamacbook/seedsyncarr/.planning/phases/131-prune-only-transferred-files/131-12-PLAN.md:152) says the PRUNE-07 guards already pass, but the empty-temp requeue guard at line 114 requires voiding that current code cannot perform. The RED shell wrappers return **0** when pytest returns the expected 1, contrary to their acceptance wording. In 131-14, four three-second subtests can exceed the enclosing five-second timeout (`131-14-PLAN.md:128`), causing precisely the timeout failure it forbids. Finally, commit ordering alone does not prove tests failed before the fix (`131-16-PLAN.md:143`).

## Suggestions

1. Add a WR-01 regression where the transfer finishes **before a fresh scan arrives**, with an additional transferred child absent from the retained model. Require fresh, generation-appropriate scan evidence before sealing the record; do not expand an already completed record.
2. Exercise WR-03 through the real command-processing path, covering repeated 409/503, eventual acceptance, and accepted-but-parked extraction. Deduplicate expected retry logs across all emitting components while retaining retries.
3. Add a Linux segmented-transfer test that observes the actual sidecar, stops, resumes, confirms sidecar cleanup, verifies durable ownership, and reaches pruning after import.
4. For WR-02, use a single-file archive in SAME scope or an overlapping extraction destination. Assert another root is blocked **before** failure and that its parked prune resumes afterward.
5. Parameterize worker exception cases individually and retain actual RED failure output.

The scanner-name uncertainty is resolved locally: `system/scanner.py:142–145` strips `.lftp`, and `controller/scan/local_scanner.py:20–21` enables that behavior. However, size is not always the temp file’s `stat` size: lines 136–139 substitute parsed pget progress when a sidecar exists. Include that case in the scanner-backed regression.

## Risk Assessment

**MEDIUM overall.** The changes predominantly remove deletion permission and preserve existing exclusion checks. The main remaining risks are incomplete gap closure, lost pruning eligibility, and retry noise. Resolve the HIGH stale-scan concern and obtain segmented-transfer evidence before claiming PRUNE-07 is protected.


### Gap round 1 concerns carried into revision

- HIGH 131-13: stale-scan completion after lftp finishes (record sealed with a subset of children).
- MEDIUM 131-15: retry log noise from controller/file-operation-manager lines, unbounded.
- MEDIUM 131-12/131-16: integration test does not prove segmented sidecar cleanup; sidecar name is name.lftp.lftp-pget-status per lftp source; stale sidecar availability cost.
- MEDIUM 131-14: manager test uses SAME-scope directory extraction so it does not reproduce the global stall.
- LOW: RED wrapper exit wording, 131-14 subtest timeout budget, commit order is not RED proof.

Plan-checker round 1: 0 blockers, 3 warnings (131-12 directory reconcile change; 131-12 probe overclaim; 131-15 controller WARNING per retry), 1 info (131-12 _log_changed subTest dedup).


## Gap Codex Review — Round 2 (after revision 1, commit 33ab1853)

## Round-1 resolution table

These statuses assess the revised plans against production code. Proposed RED/GREEN tests have not been executed.

| Round-1 concern | Status | Reason |
|---|---|---|
| **HIGH — 131-13:** completion from stale scans after lftp finishes | **PARTIAL** | Freshness gating is added, but two collected results do not necessarily prove either scan started after lftp released the root. |
| **MEDIUM — 131-15:** indefinite retry logging | **PARTIAL** | `quiet` addresses controller logging and backoff limits frequency; the real manager still emits a WARNING on every 503 retry, which the mocked-manager tests omit. |
| **MEDIUM — 131-12/16:** segmented stop/resume evidence and sidecar uncertainty | **PARTIAL** | The expected filename and stale-sidecar cost are explicit; real segmented cleanup is correctly identified as pending NAS verification. |
| **MEDIUM — 131-14:** manager test misses the global pruning stall | **RESOLVED** | The revised test uses a single-file archive and asserts another root is blocked before failure and unblocked afterward. |
| **LOW — verification instructions:** incorrect RED expectations, wrapper exits, timeout budget, commit-order proof | **RESOLVED** | The revisions distinguish already-green guards, correct exit wording, separate exception tests, and require actual failing output. |

The scanner-name issue is resolved: `.lftp` stripping and status-derived sizes are now represented in the planned scanner-backed tests.

## New Concerns

- **HIGH — 131-13: The two-result freshness proof is invalid for independently running scanners.**  
  [131-13-PLAN.md:252](/Users/julianamacbook/seedsyncarr/.planning/phases/131-prune-only-transferred-files/131-13-PLAN.md:252) assumes the second scan began after the first result was delivered. The producer does not wait for delivery: it enqueues a result and starts its next scan independently ([scanner_process.py:103](/Users/julianamacbook/seedsyncarr/src/python/controller/scan/scanner_process.py:103)). Meanwhile, the controller collects scans before polling lftp ([model_pipeline.py:118](/Users/julianamacbook/seedsyncarr/src/python/controller/model_pipeline.py:118)).

  A concrete remaining sequence:
  1. The controller collects scans, then blocks polling lftp.
  2. Local scan A finishes and queues its stale listing; scan B starts and reads `Pack` before its final child arrives.
  3. lftp finishes; the controller records the release mark.
  4. The next cycle collects A while B is still scanning other directories.
  5. A later cycle collects B. Both count as “fresh,” although both captured `Pack` before completion.

  With the remote counter satisfied, the record can still seal with only `e1`, permanently excluding transferred `e2`. **Use evidence of scan start after the release boundary**, rather than receipt count alone. `ScannerResult.timestamp` already records scan start ([scanner_process.py:86](/Users/julianamacbook/seedsyncarr/src/python/controller/scan/scanner_process.py:86)); use a consistent clock or explicit generation protocol. Add the queued-result/in-progress-result sequence as a regression.

- **MEDIUM — 131-13: “QUEUE succeeded” is not equivalent to “transfer submitted”; the new resume test can exercise a no-op.**  
  [131-13-PLAN.md:260](/Users/julianamacbook/seedsyncarr/.planning/phases/131-prune-only-transferred-files/131-13-PLAN.md:260) resets freshness after every successful QUEUE. However, AUTO commands return success without submitting when stopped/downloaded guards, reservations, or the completion gate prevent submission ([command_processor.py:155](/Users/julianamacbook/seedsyncarr/src/python/controller/command_processor.py:155), [command_processor.py:174](/Users/julianamacbook/seedsyncarr/src/python/controller/command_processor.py:174), [command_processor.py:194](/Users/julianamacbook/seedsyncarr/src/python/controller/command_processor.py:194)).

  The prescribed AUTO resume test starts from a DOWNLOADED model and sends `_queue("Pack", AUTO)` ([131-13-PLAN.md:248](/Users/julianamacbook/seedsyncarr/.planning/phases/131-prune-only-transferred-files/131-13-PLAN.md:248)). That model normally populates downloaded tracking, so the command can be skipped while the test still passes. Repeated successful no-ops also unnecessarily restart the completion wait.

  Notify on **actual submission**, and assert that the resume regression calls `lftp_manager.queue`, preserves the ownership ID, and eventually prunes. Add a successful-no-op case that preserves freshness progress.

- **MEDIUM — 131-15: The new “all components” logging test cannot establish its claimed result.**  
  [131-15-PLAN.md:151](/Users/julianamacbook/seedsyncarr/.planning/phases/131-prune-only-transferred-files/131-15-PLAN.md:151) simulates 503 by returning `False` from a mocked manager and expects no further INFO/WARNING growth. The real manager emits a WARNING before returning `False` ([file_operation_manager.py:313](/Users/julianamacbook/seedsyncarr/src/python/controller/file_operation_manager.py:313)).

  Backoff makes this rate-limited, but it remains indefinite and scales with the number of waiting releases. The plan explicitly accepts that remainder; the test and threat-register claim should reflect it. Exercise a real full request table and either deduplicate its warning or assert the intended bounded frequency separately from controller/AutoQueue silence. The `quiet` flag itself preserves callbacks and does not weaken extraction/pruning exclusion.

- **LOW — 131-13: The status-recovery test expects completion on a path production skips.**  
  [131-13-PLAN.md:146](/Users/julianamacbook/seedsyncarr/.planning/phases/131-prune-only-transferred-files/131-13-PLAN.md:146) expects completion when status becomes available with no new scan. With an unchanged model, production returns before ownership processing ([model_pipeline.py:474](/Users/julianamacbook/seedsyncarr/src/python/controller/model_pipeline.py:474)). The helper defaults to `changed=True`, potentially hiding this discrepancy.

  Set `changed=False` explicitly. Either expect completion on the next scan-bearing cycle or deliberately support status-only completion. This is additional delay, not indefinite starvation while successful scans continue.

## Risk Assessment

**MEDIUM overall — revise before execution.**

I found no concrete new authorization path for deleting unowned content. The principal unresolved risk is PRUNE-07: the revised freshness mechanism can still permanently seal an incomplete file list. WR-02’s revised test is materially stronger, and WR-03 retains the existing exclusion mechanisms, but its logging evidence remains incomplete. Segmented lftp stop/resume cleanup is still a pending release check.


Plan-checker round 2: 0 blockers, 3 warnings (131-13 negative completion assertions can pass vacuously under fresh-scan gate; 131-12/16 leftover-removal guidance can hand a hand-placed copy to pruning; 131-13 later sealing widens SA-02 window, undisclosed), 3 info.

Orchestrator ruling on checker W2: adopt the stronger rule (void a single-file claim when an lftp leftover and the final name coexist with no job, confirmed on fresh scans), consistent with the owner SA-01 ruling that a hand-placed single file is never pruned; cost is that a stale sidecar after a genuine success leaves that file unpruned (fail-safe, same class as accepted SA-02).


## Gap Codex Review — Round 3 (after revision 2, commit 9df93456)

## Round-2 resolution table

These are plan-review conclusions; proposed RED/GREEN tests have not been executed.

| Round-2 concern | Status | Reason |
|---|---|---|
| **HIGH — 131-13:** two received results do not prove freshness | **RESOLVED** for ordinary clock operation | Scan-start timestamps replace receipt counts; active-scan overwrites are tracked per root. The queued/in-progress sequence is explicitly tested. |
| **MEDIUM — 131-13:** successful QUEUE can be a no-op | **RESOLVED** | The listener runs inside the actual-submission branch, after `lftp_manager.queue` succeeds. Tests assert submission counts and unchanged ownership IDs, and separately cover successful no-ops. |
| **MEDIUM — 131-15:** mocked manager conceals repeated warnings | **PARTIAL** | Real-manager tests and dedupe are added, but capacity overflow restores indefinite warnings; see below. |
| **LOW — 131-13:** status-only recovery expectation contradicts production | **RESOLVED** | The scenario explicitly uses `changed=False`, expects no ownership work without scans, and completes on the next scan-bearing cycle. |
| Carried: segmented-transfer cleanup and deployed sidecar name | **PARTIAL** | Evidence remains pending, but 131-16 now makes the NAS stop/resume walkthrough a tag gate rather than claiming the 10 KiB integration test proves it. |
| Checker: negative completion assertions can pass vacuously | **RESOLVED** | The migration audit requires evidence that `mark_complete` was reached for non-freshness failures. |
| Checker: removing leftovers can make a hand copy prunable | **RESOLVED within the stated scope** | Step 1b retires the claim after repeated coexistence observations; removal guidance is eliminated. Between-check replacement remains explicitly residual. |
| Checker: later sealing widens SA-02 | **RESOLVED** | The delay, earlier-import window and possible retry-budget exhaustion are disclosed. |

## New Concerns

- **MEDIUM — 131-15: Clearing the dedupe set at capacity recreates indefinite warning spam.**  
  [131-15-PLAN.md:162](/Users/julianamacbook/seedsyncarr/.planning/phases/131-prune-only-transferred-files/131-15-PLAN.md:162) explicitly expects a repeated warning after overflow. With capacity 2 and persistent refused items A, B and C, cycling through those names repeatedly clears the set; every attempt can remain a WARNING indefinitely. The same happens with more than `_MAX_OPEN_EXTRACTIONS` waiting names in production. This contradicts the once-per-item claim and leaves the round-2 concern open under sustained overload.

  Keep bounded memory without resetting suppression for the whole backlog—for example, retain tracked names and suppress additional per-item warnings during an overflow episode, with one aggregate notice. Add a real-manager test cycling through more than the capacity for several rounds and asserting warning counts stop growing.

- **LOW — 131-13: The active-scanner regression cannot produce a meaningful RED result as prescribed.**  
  [131-13-PLAN.md:286](/Users/julianamacbook/seedsyncarr/.planning/phases/131-prune-only-transferred-files/131-13-PLAN.md:286) forwards the new fourth argument during the tests-only step, while support for it is introduced only in GREEN at [line 307](/Users/julianamacbook/seedsyncarr/.planning/phases/131-prune-only-transferred-files/131-13-PLAN.md:307). The active-result scenario therefore encounters an unsupported-argument `TypeError`, rather than demonstrating premature sealing. The primary stale-scan RED tests remain meaningful, but this additional regression needs a compatible forwarding scaffold before its RED run, or a separate test sequence that isolates the behavioral failure.

## Risk Assessment

**MEDIUM overall.** No concrete new deletion-authority path was found in these revisions. The remaining actionable issue is overload logging; the principal release uncertainty is real segmented-transfer behavior.

The focused designs otherwise look sound:

- **Clock:** taking the maximum observed time when creating a release mark is conservative for observed backward steps. It does **not** establish universal ordering: a pre-step scan timestamp received after the mark can exceed it, and raising `_clock_high` does not raise existing marks. The plan explicitly accepts this narrow remainder. Its backward-clock test covers the conservative-delay case, not that remainder; completion claims should retain this qualification.
- **Active scans:** per-root timestamps, overwritten in builder application order and cleared by a successful full local result, correctly match the model’s actual evidence.
- **Submission listener:** its specified placement avoids both no-op resets and fresh-claim rollback on listener execution.
- **Step 1b:** direct disk probes avoid stale scanner-name evidence; listed and submitted-unobserved jobs prevent retirement during a known resume. Safety around lftp’s final rename still depends on cleanup occurring before the job disappears. The new NAS gate appropriately treats this as unproven.
- **WR-03 exclusion:** retries still pass through the existing reservation and extraction-registration path. Accepted parked requests are not retried, and failed extraction outputs gain no ownership.


Plan-checker round 3 (final iteration): 0 blockers, 4 warnings (131-16 SECURITY.md count criteria unsatisfiable; 131-13 Task 3 oversized; 131-13 daylight-saving fall-back cost undisclosed; 1.8.2 tag gate only in phase-local files), 3 info (owner should confirm the stronger void rule; 131-12 docstring wording; walkthrough auto-extract item should check pruning).


## Gap Codex Review — Round 4 (scoped, owner-authorized fix-up, commit f04c3b34)

## Round-3 resolution table

Plan-level conclusions; proposed tests were not executed.

| Concern | Status | Resolution |
|---|---|---|
| 131-15: overflow restores warning spam | RESOLVED | Retains suppression at capacity; aggregate warning and repeated-overflow tests bound warning growth. |
| 131-13: active-scanner RED fails on unsupported argument | RESOLVED | 131-17 adds forwarding scaffolding before RED and requires behavioral failures. |
| Checker: SECURITY.md count criteria unsatisfiable | RESOLVED | Numbered-case count is restricted to the relevant section. |
| Checker: 131-13 Task 3 oversized | RESOLVED | Split into 131-17 with separate RED, implementation and assertion-audit tasks; dependencies updated. |
| Checker: daylight-saving fallback cost undisclosed | RESOLVED | Sealing delay and prune-retry exhaustion are explicitly disclosed. |
| Checker: tag gate confined to phase-local files | RESOLVED | Mandatory phase-close handoff specifies STATE.md and Phase 134 roadmap updates. |
| Info: stronger void rule needs owner confirmation | RESOLVED | Owner confirmation and accepted cleanup cost are recorded. |
| Info: 131-12 docstring suggests removing leftovers | RESOLVED | Revised wording explains permanent claim retirement without removal advice. |
| Info: auto-extract walkthrough omits pruning | RESOLVED | Walkthrough now requires extraction and pruning after import. |
| Clock-ordering qualification | RESOLVED | 131-17 explicitly retains the accepted backward-clock remainder and limits the test’s claim. |
| Carried: deployed segmented-transfer cleanup evidence | PARTIAL | NAS evidence remains pending behind the explicit tag gate. |

## New issues in this diff

None.

## Risk

**MEDIUM** — no new deletion-authority path found; implementation verification and the gated NAS segmented stop/resume check remain outstanding.


Plan-checker round 4 (scoped): 0 blockers, 3 warnings (131-16 daylight-saving grep vs prescribed wording; 131-17 _scan staticmethod borrow aliases; 131-17 undisclosed seedbox-removed-before-fresh-remote-scan consequence), 3 info. All three are text fixes, applied by the planner without a further review round per the checker recommendation.

## Gap Final Status

Codex: no new issues in the fix-up diff, risk MEDIUM (pending implementation and the NAS segmented stop/resume tag gate). bm-plan-checker: 0 blockers. Owner decision D-27 recorded in 131-CONTEXT.md.

## Gap Codex Review — Round 5 (re-verification gap, plans 131-18/131-19, commit 7cc48f19)

Reviewer: Codex (`codex exec --skip-git-repo-check --sandbox read-only`), run in parallel with bm-plan-checker per CLAUDE.local.md. Scope: owner decision D-28 (folder form of SA-01).

### Summary

**131-18 closes the reproduced empty-folder case, but its walk limits leave a blocking variant of the same deletion risk.** Keeping an incomplete claim when the walk exceeds its limit does not prevent that claim from later authorizing deletion.

131-19 improves the documentation and evidence requirements, but should follow a revision addressing that limit case. This was a read-only, static review; no files were modified or tests run.

### Strengths

- The size-zero change targets the actual scanner behavior: directory sizes sum their children (`src/python/system/scanner.py:118`).
- The existing abandonment guards remain intact: incomplete record, available status, no in-flight item, successful local scan, and consecutive strikes (`src/python/controller/transfer_ownership.py:1025`, `:1045`, `:1125`).
- Ordinary zero-byte files remain content. This conservatively prevents fresh claims over existing files merely because their size is zero.
- Real scanner/model-builder regressions, explicit RED output, and a mutation check provide substantially better evidence than tests using manually assigned model sizes alone.
- 131-19 correctly separates local test evidence, pending Linux integration evidence, and the NAS walkthrough.

### Concerns

- **HIGH — 131-18: walk-limit exhaustion preserves the original wrong-deletion scenario.**  
  Concrete scenario: queue `Pack`, abandon it leaving an empty directory chain 33 levels deep, and run repeated idle checks. The proposed depth limit keeps the incomplete claim indefinitely. Later, copy the matching `Pack/e1.mkv` by hand. Completion records its identity, and pruning can delete it because empty directories are not unowned file entries.

  Evidence: `131-18-PLAN.md:229` and `:231` prescribe limits of 1,000 entries/32 levels and return False on exhaustion; `:157` explicitly tests that the claim stays. Completion captures current disk identities (`src/python/controller/transfer_ownership.py:525`), while pruning inventories files and symlinks, not ordinary empty directories (`:840`, `:854`). Its traversal limit is **10,000**, with no corresponding depth-32 restriction (`src/python/controller/auto_delete_manager.py:27`). Therefore the pruning checks do not contain this case. The same issue applies to 1,001 empty sibling directories.

  This contradicts D-28’s “at any depth” requirement. Refusing a **fresh** claim on uncertainty is safe; retaining an incomplete claim that can later seal is not equivalent.

- **MEDIUM — 131-18: the recursive probe’s “never follows a link” claim exceeds the specified algorithm.**  
  Concrete scenario: the walk identifies a real subdirectory and pushes its pathname; another process replaces it with a symlink before the stack entry is visited. `os.scandir(path)` then follows that link. An empty target can make the probe report empty despite the symlink, allowing a fresh claim or incorrectly voiding a resumed claim.

  Evidence: `131-18-PLAN.md:231` specifies a stack of pathnames and checks `DirEntry` before pushing; `:249` treats occurrences of `follow_symlinks=False` as proof. The existing root check likewise separates `lstat` from traversal (`src/python/controller/transfer_ownership.py:232`). Fresh ownership is granted directly from this probe (`:310`).

  This is a concrete probe-contract violation, not by itself proof of eventual wrong deletion. Add a deterministic replacement test and use directory traversal that refuses symlink substitution, or explicitly qualify the concurrency guarantee.

- **MEDIUM — 131-18: resumed-transfer tests do not exercise the transition through production in-flight states.**  
  Concrete scenario: a resume is submitted between abandonment observations. The proposed tests independently cover “always submitted,” “always listed,” and a mocked resumed transfer, but can miss a sequencing regression across submission, observation, disappearance, and fresh scans.

  Evidence: `131-18-PLAN.md:191` reuses a harness whose submitted-unobserved list defaults to empty (`src/python/tests/unittests/test_controller/test_prune_ownership.py:112`) and whose real-model fixture always returns empty status (`test_prune_ownership_gates.py:1045`). Production clears submitted-unobserved state on a successful status response (`src/python/controller/lftp_manager.py:200`) and performs completion **before** reconciliation (`src/python/controller/model_pipeline.py:722`, `:732`).

  The existing guard logic looks appropriate; the missing evidence is a test of those transitions together.

### Suggestions

- Distinguish “empty,” “content,” and “inspection incomplete.” A limit-exhausted abandoned claim must not silently retain unrestricted future completion authority.
- Add end-to-end hand-copy/import/prune regressions for depth 33 and 1,001 empty directories.
- Add one resume lifecycle test covering submitted-unobserved → listed job → released → scans started after release.
- In 131-19, describe **two consecutive qualifying checks**, including available status and a successful local scan. Reconcile the limit behavior before documenting it as safe.

### Risk Assessment

**Overall: HIGH.** The ordinary empty-folder fix is well targeted, but bounded traversal currently leaves an explicitly required empty-folder case capable of sealing and deleting hand-placed content.

## Gap Codex Review — Round 6 (after revision 1: plans 131-18 revised, 131-20/131-21 new for D-29, 131-19 rewritten; commit 38cab9f0)

### Summary

**Revise 131-20 and 131-21 before execution.** Revised 131-18 addresses the round-5 findings, but the proposed write-evidence mechanism still permits hand-placed files to become owned. Several window transitions also admit time when no transfer was running.

This was a read-only static review. No files were modified or tests executed.

| Round-5 concern | Status | Assessment |
|---|---|---|
| **HIGH:** walk-limit exhaustion preserves deletion authority | **Resolved at plan level** | Exhaustion now voids abandoned claims but refuses fresh claims. Depth-33 and 1,001-sibling end-to-end regressions are specified. |
| **MEDIUM:** pathname traversal follows a substituted symlink | **Resolved at plan level** | Descriptor-relative, directory-only, no-follow opens replace pathname descent; substitution tests and a mutation check are required. |
| **MEDIUM:** resume tests omit production state transitions | **Resolved at plan level** | The revised lifecycle test covers submitted-unobserved → listed → released → fresh scans, asserting the same ownership ID and eventual pruning. |

These resolutions still require implementation evidence.

### Strengths

- **131-18 targets the actual gap:** scanner directory sizes sum their children (`src/python/system/scanner.py:118`), and reconciliation will now probe directory claims at size zero.
- The bounded walk distinguishes uncertainty from verified emptiness. Budget exhaustion cannot grant a fresh claim; ordinary zero-byte files, links, special files and probe errors remain content.
- Startup closure at the **last persisted window end**, rather than restart time, is conservative. A crash can lose recent transfer evidence without inherently expanding ownership.
- Extraction outputs retain a separate provenance check. `_record_extracted` validates source ownership and identities, then checks current folder contents (`src/python/controller/transfer_ownership.py:727`, `:748`). Excluding a foreign archive from `files` should prevent its outputs gaining ownership through that route.
- Linux temp-file rename is compatible with the proposed timestamp check: lftp calls `rename()` before marking its local copy done, and ext4 updates the renamed inode’s ctime. Preserving the remote mtime therefore does not preserve an old ctime. This supports the normal-transfer case, not writer attribution. [lftp source](https://raw.githubusercontent.com/lavv17/lftp/master/src/FileCopy.cc), [Linux ext4 source](https://raw.githubusercontent.com/torvalds/linux/master/fs/ext4/namei.c)
- Real model/scanner fixtures, behavioral RED requirements and mutation checks materially strengthen the verification plan.

### Concerns

- **HIGH — 131-21 / 131-19: ctime establishes a metadata-change time, not that SeedSyncarr wrote the file.**

  Concrete scenario: a folder claim survives because it contains partial data. Someone copies `e2.mkv` into it while stopped. During a later session transferring another member, an importer hardlinks `e2.mkv`, or a permissions operation changes its mode. Its ctime now falls inside a transfer window although SeedSyncarr never wrote its contents. Completion records it; subsequent identity checks accept that newly recorded identity.

  The proposal explicitly admits any in-window ctime (`131-21-PLAN.md:205`, `:207`, `:211`). Existing completion captures current identities (`src/python/controller/transfer_ownership.py:525`), which the proposal filters but does not otherwise establish provenance for. Linux ctime changes for link-count, ownership and permission changes as well as writes. [Linux inode documentation](https://www.man7.org/linux/man-pages/man7/inode.7.html)

  More directly, `131-21` explicitly accepts concurrent hand copies as T-131-145. That conflicts with the absolute invariant in this review request. D-29’s suggested timestamp approach does not make that attribution valid. The proposed SECURITY.md assertion that copies placed outside transfer periods are protected (`131-19-PLAN.md:118`) also misses subsequent metadata changes.

- **HIGH — 131-20: idle observations can leave a window open until a later scan, swallowing an abandoned interval.**

  Concrete scenario: stop a partial folder transfer; subsequent controller cycles receive successful empty lftp statuses but no new scans and no model changes. Copy a matching file into the folder during that idle interval. On the next scan-bearing cycle, `note_released` closes the window at the current time, placing the hand copy inside it.

  Evidence: `src/python/controller/model_pipeline.py:512` returns before `_apply_ownership_observations`; release marks are updated only inside that later method (`:692`). The plan moves **in-flight touches** before the return (`131-20-PLAN.md:249`) but leaves **release closure** at `_update_release_marks` (`:250`).

  Requeueing before that scan is worse: `ownership_window_open` is a no-op while already open (`131-20-PLAN.md:237`), so separate sessions become one continuous interval. The proposed no-scan test covers extending an active window, not closing an idle one.

- **HIGH — 131-20: the 64-window cap is bypassed by the next in-flight observation.**

  Concrete scenario: an incomplete record has 64 closed sessions. A hand copy arrives during the following idle interval. Submission 65 correctly refuses a new window and warns that later files will not be recorded. The next listed-job observation calls `ownership_window_touch`, which extends and reopens window 64. The hand copy now falls within that expanded window.

  Evidence: `131-20-PLAN.md:237` makes `touch` reopen any nonempty window list, even when closed; `:241` handles cap refusal only in `note_submitted`; `:242` subsequently touches every incomplete in-flight record. Production supplies listed names and submitted-unobserved names (`src/python/controller/model_pipeline.py:690`).

  This contradicts both the cap’s fail-closed promise and the per-session isolation requirement. Testing the refusal and warning without the following status cycle misses the failure.

- **MEDIUM — 131-19 / 131-21: the prescribed documentation omits authorization intervals the implementation deliberately admits.**

  `_in_window` accepts **five seconds before the start**, not just after the end (`131-21-PLAN.md:207`). Thus a hand copy placed shortly before a resume can qualify without being touched during that resume. Similarly, startup closure does not prevent a downtime copy within five seconds of the saved endpoint from qualifying.

  Yet `131-19-PLAN.md:118` promises protection for copies placed before transfer or during downtime and describes slack only after transfer. Its clock description also omits the forward-then-backward case explicitly accepted in `131-20-PLAN.md:292`: retaining the maximum endpoint can leave a future authorization interval after release.

  These are D-29 window/documentation issues, separate from the excluded scan-clock monotonic question. The existing SECURITY.md is necessarily pre-change; its prescribed replacement does not accurately describe the proposed behavior.

- **MEDIUM — 131-21: the tests prove timestamp classification more strongly than production provenance and persistence.**

  The negative controller cases assign artificial ctimes an hour away (`131-21-PLAN.md:135`), and the hardlink case changes the timestamp seam rather than creating a hardlink (`:142`). Restart cases rebuild against the same in-memory store (`:140`, `:171`), not a saved snapshot with unsaved updates discarded.

  Existing fixtures feed scan results directly (`src/python/tests/unittests/test_controller/test_prune_ownership_gates.py:1047`); the lifecycle helper defaults to `changed=True` (`test_prune_ownership.py:674`). Those choices can conceal the idle-without-scans failure above.

  The sighting mechanism reasonably preserves a genuine download through a later hardlink operation, while losing that sighting on restart fails conservatively. However, the specified tests do not establish actual hardlink behavior, crash persistence boundaries, or rejection of a foreign file whose ctime changes during a resume.

### Suggestions

1. **Resolve writer attribution first.** Under the absolute invariant, ctime can corroborate transfer evidence but cannot be its sole source. Consider per-file evidence tied to SeedSyncarr-created temporary files and their completion, or isolated transfer staging. Do not silently convert concurrent foreign writes into an accepted residual.
2. Process successful idle status observations before the no-scan early return. Preserve separate sessions even when scans are delayed.
3. Make cap exhaustion persistent and fail closed. A subsequent touch must not reopen the previous session or bridge idle time.
4. Add production-sequence regressions for:
   - Idle status cycles with no scans, followed by hand copy and resume.
   - Session 65 followed by submitted/listed/released observations.
   - A real hardlink or chmod on a foreign file during another member’s transfer.
   - Crash recovery from serialized state that excludes the latest in-memory updates.
   - Rejected foreign extraction sources, including pending extraction applied after completion.
5. Rewrite SECURITY.md from the final behavior, including both slack boundaries and the D-29 clock-step consequences. Keep Linux/NAS evidence explicitly pending.

### Risk Assessment

**Overall: HIGH.**

131-18 is substantially improved and closes the reviewed bounded-walk variants. The remaining blockers are in ownership authorization: ctime alone admits foreign files, and the proposed window lifecycle can classify idle periods as transfer time. Those issues must be resolved before the plans can support the stated fail-safe invariant.

## Gap Codex Review — Round 7 (after D-30: plans 131-18/131-19 only, commit 3ded535d)

### Summary

**All three round-5 concerns are resolved at plan level.** No HIGH or MEDIUM blocker found in 131-18/19 within the requested scope.

131-18 specifies asymmetric exhaustion handling, descriptor-relative no-follow traversal, and the missing resume lifecycle regression. 131-19 explicitly preserves D-29 as unresolved and carries the staging phase as a 1.8.2 tag blocker, consistent with D-30. One documentation precision issue remains.

Read-only static review; no files modified or tests executed.

### Round-5 resolution table

| Concern | Status | Evidence |
|---|---|---|
| **HIGH:** exhaustion retains deletion authority | **Resolved at plan level** | 131-18 refuses fresh claims on exhaustion but voids abandoned claims; depth-33 and 1,001-sibling regressions cover later hand-copy/prune attempts (`131-18-PLAN.md:141`, `:142`, `:298`–`:300`). |
| **MEDIUM:** pathname traversal follows substituted links | **Resolved at plan level** | Root and child opens require directory-only/no-follow flags; child opens are descriptor-relative. Deterministic substitution tests, descriptor cleanup tests, and a mutation check are prescribed (`131-18-PLAN.md:177`, `:187`, `:196`, `:297`, `:303`). |
| **MEDIUM:** resume tests omit production state transitions | **Resolved at plan level** | The lifecycle test covers submitted-unobserved → listed job → released → fresh scans, preserving the post-requeue record ID and proving eventual pruning (`131-18-PLAN.md:147`–`:154`). This exercises the evidence supplied by `src/python/controller/model_pipeline.py:686` and completion-before-reconciliation ordering at `:722`, `:732`. |

These are implementation-plan resolutions, not verified implementation results.

### Concerns

**LOW — 131-19: the prescribed completion description remains broader than the code.**

- **Failure scenario:** Another tool adds a local-only `notes.txt` beside the release files. The proposed opening says SeedSyncarr “records whatever is on disk” as transferred, although that local-only file is excluded from completion and instead blocks folder pruning.
- **Plan evidence:** `131-19-PLAN.md:131` prescribes that wording. The conditional correction at `:124` qualifies the subsequent hand-copy sentence but leaves the blanket opening intact; `:142` also requires the blanket phrase in its verification command.
- **Code evidence:** `src/python/controller/model_pipeline.py:635`–`:663` selects files represented both remotely and locally. `src/python/controller/transfer_ownership.py:525`–`:537` records only the supplied paths.
- **Correction:** Say that completion records the current identities of files matching the release’s remote paths, without establishing who wrote them. Update the text-check command accordingly. D-29 must remain explicitly open.

No new authorship blocker is raised: its deferral and tag gate are accurately stated at `131-19-PLAN.md:185` and `:189`–`:192`.

### Suggestions

- Qualify “keeps its claim for as long as the folder holds any content” (`131-19-PLAN.md:133`) with the bounded-inspection exception. Content beyond the walk budget can remain unseen and the claim can be voided; residual 6 already describes that exception.
- Preserve the required RED output, both mutation results, and real-scanner/model-builder regressions as execution evidence.
- At phase close, follow the explicit handoff to insert the staging phase into ROADMAP.md; the plan correctly identifies that insertion as outstanding (`131-19-PLAN.md:190`).

### Risk Assessment

**MEDIUM** — the scoped plans address the reviewed folder defect without an identified new deletion path, but implementation verification and NAS evidence remain pending. The separately deferred D-29 gap remains unresolved and blocks the 1.8.2 tag.

## Gap Codex Review — Round 8 (scoped: text fix-up diff 5f026a3c..1b064449 of 131-18/131-19)

### Summary

Reviewed only the requested diff, with the cited code and decisions as context. The revised SECURITY.md completion wording is accurate. One new LOW clarification issue; no HIGH or MEDIUM concerns. No files modified or tests run.

### Round-7 resolution

- **LOW resolved:** Residual 1 now limits completion records to matching release paths, consistent with `_transferred_rel_paths` and `mark_complete`, without implying authorship.
- **Suggestion addressed:** “See 6 for one exception” qualifies claim retention with the walk-budget exception.
- Verification greps match the prescribed text and contain no `.*`.
- No edit describes D-29 as closed or contradicts D-30. Its staging-phase requirement and 1.8.2 tag blocker remain explicit. The test clarification preserves D-28’s disk-probe authority.

### New concerns

**LOW — [131-18-PLAN.md:297](/Users/julianamacbook/seedsyncarr/.planning/phases/131-prune-only-transferred-files/131-18-PLAN.md:297): contradictory entry-budget boundary.**

The existing instruction declares exhaustion when the count **exceeds** the limit; the added sentence prohibits reading another entry once the count is **used up**. With a limit of three, distinguishing exactly three entries from four requires attempting another iterator read. Stopping at three could incorrectly reject the explicitly required three-entry FRESH case.

Clarify that an overflow-detection read is allowed, but the over-budget entry is not inspected and traversal then stops. Continuing after depth exhaustion while entry budget remains is otherwise consistent.

### Risk Assessment

**LOW for this diff; MEDIUM overall remains unchanged.** The documentation correction resolves round 7’s precision issue. Implementation and NAS verification remain pending, and the separately deferred D-29 authorship gap still blocks the release tag.

**Orchestrator resolution:** the LOW entry-budget boundary was fixed inline in 131-18 Task 3 (an overflow-detection read is allowed; the over-budget entry is not inspected; a folder with exactly the limit of entries is fully inspected).
