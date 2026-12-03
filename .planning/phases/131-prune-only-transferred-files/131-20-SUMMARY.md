---
phase: 131-prune-only-transferred-files
plan: 20
subsystem: ownership
status: superseded
tags: [ownership, d-29, superseded]
requires: []
provides:
  - "Nothing — plan not executed (owner decision D-30, 2026-11-30)"
affects: [staging-based ownership phase before the 1.8.2 tag]
tech-stack:
  added: []
key-files:
  created: []
  modified: []
decisions:
  - "Plan 131-20 (transfer-session write-evidence windows (ctime) on ownership records) is SUPERSEDED and was not executed. Codex round 6 and plan-checker iteration 2 showed that inode change time detects metadata changes but cannot establish authorship (hardlinks, chmod and renames move it; idle periods and the window cap could admit hand-placed files). Owner decision D-30: timestamps cannot establish authorship; the D-29 guarantee moves to a separate staging-based ownership phase that blocks the 1.8.2 tag."
metrics:
  completed: 2026-11-30
  tasks: 0
  files: 0
---

# Phase 131 Plan 20: transfer-session write-evidence windows (ctime) on ownership records — SUPERSEDED (not executed)

## Outcome

Not executed, by owner decision D-30 (2026-11-30, 131-CONTEXT.md). No code was changed by this plan. It is **not** implemented; do not count it as delivering D-29.

## Why

- Codex round 6 (131-REVIEWS.md): HIGH — ctime establishes when an inode's metadata last changed, not that SeedSyncarr wrote the file; HIGH — idle status cycles could close a window late; HIGH — the 64-window cap could be bypassed by the next in-flight touch.
- bm-plan-checker iteration 2: BLOCKER — the same cap bypass.

## Where the requirement went

D-29 (keeping a claim must never authorize deleting files added later) remains **unresolved** in Phase 131 and is documented as an open gap in SECURITY.md residual 1. It is carried by a separate staging-based ownership phase (lftp writes to a private staging folder; SeedSyncarr moves finished files into the downloads folder and records identity at that move), with its own design, planning and review, covering interrupted transfers, restarts, destination collisions and ownership persistence during publication. Its completion and verification block the 1.8.2 tag.
