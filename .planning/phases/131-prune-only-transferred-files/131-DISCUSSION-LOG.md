# Phase 131: Prune Only Transferred Files - Discussion Log

> **Audit trail only.** Do not use as input to planning, research, or execution agents.
> Decisions are captured in 131-CONTEXT.md; this log preserves the alternatives considered.

**Date:** 2026-11-29
**Phase:** 131-prune-only-transferred-files
**Areas discussed:** What counts as transferred, Upgrade notice, Skipped-prune message, Record lifetime

---

## What counts as transferred

| Question | Options presented | Owner's answer |
|---|---|---|
| A partial copy someone else left is completed by SeedSyncarr | Yes, it counts (rec.) / No, only from-scratch | Custom: record ownership durably before starting into a new destination; a resume keeps eligibility only if the record already exists; completing a pre-existing partial copy without a record never makes it prunable. "Option 2's claimed downside is avoidable." |
| Mixed pack (some episodes already local) | Don't prune the pack (rec.) / Prune only SeedSyncarr's files | Don't prune. Provenance must cover everything deleted, even if SeedSyncarr later completes the pack. No per-file pruning this milestone. |
| Transfer in flight at upgrade | Yes, it counts (rec.) / No, treat as pre-upgrade | Treat as pre-upgrade (no trustworthy ownership record). |
| Extracted outputs | Yes, covered (rec.) / No, archives only | Yes, but only for outputs SeedSyncarr records creating from archives it owns; any uncovered file blocks whole-folder pruning, with a log line. |
| Extra file added mid-transfer | Leave folder, log why (rec.) / Ignore extras, prune | Leave the folder; owning the destination doesn't grant ownership of added files. |

## Upgrade notice

| Question | Options presented | Owner's answer |
|---|---|---|
| Frequency | Once, durably marked (rec.) / Every startup until clean | Once, only when existing state is upgraded; no notice on fresh installs. |
| Content | Count + names (rec.) / Count only / Generic explanation | Generic, no folder scan; the owner supplied the exact wording (CONTEXT D-09). |

## Skipped-prune message

| Question | Options presented | Owner's answer |
|---|---|---|
| Level and frequency | WARNING once per item (rec.) / WARNING every time / INFO once per item | INFO once per item per reason; repeats at DEBUG; log again if the reason changes. |
| Pre-upgrade wording | Log them too, distinct reason (rec.) / Same reason for all | Log them, using "no SeedSyncarr ownership record" unless pre-upgrade origin is reliably known; no migration tracking just for wording. |

## Record lifetime

| Question | Options presented | Owner's answer |
|---|---|---|
| Capacity / retirement | Drop records once item is gone (rec.) / Keep same cap, silent | Retire only when the item is confirmed gone (a failed scan or unavailable folder isn't "gone"); log any eviction visibly; eviction fails safe and is never recreated from name/size. |
| Re-grab | Fresh record per transfer (rec.) / Carry old record over | Fresh record per transfer; resuming the same interrupted transfer keeps its record; old import confirmations must not authorize pruning the new transfer. |

## Claude's Discretion
- Storage shape, marker key, capacity numbers; how "empty destination" and extraction outputs are detected; the fate of the existing "Auto-delete refused" WARNING lines; doc wording updates.

## Deferred Ideas
- Per-file pruning of mixed folders.
