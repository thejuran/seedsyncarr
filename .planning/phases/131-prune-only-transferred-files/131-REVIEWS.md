---
phase: 131
reviewers: [codex]
reviewed_at: 2026-11-29T21:57:37Z
plans_reviewed: [131-01-PLAN.md, 131-02-PLAN.md, 131-03-PLAN.md, 131-04-PLAN.md, 131-05-PLAN.md, 131-06-PLAN.md, 131-07-PLAN.md, 131-08-PLAN.md]
round: 1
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
