---
phase: 131-prune-only-transferred-files
plan: 08
subsystem: docs
tags: [docs, changelog, security, pruning]
requires: []
provides:
  - "Draft 1.8.2 [Unreleased] CHANGELOG section with the D-09 upgrade notice verbatim"
  - "README / CONFIGURATION / SECURITY wording matching ownership-based pruning"
  - "SECURITY.md residual-risk register for Post-Import Pruning (five cases)"
affects: [phase-134-release]
tech-stack:
  added: []
  patterns: []
key-files:
  created: []
  modified:
    - CHANGELOG.md
    - README.md
    - docs/CONFIGURATION.md
    - SECURITY.md
decisions:
  - "Two extra README sentences outside the plan's named lines were corrected so no README text contradicts the ownership rule or D-25"
metrics:
  duration: "~15 min"
  completed: 2026-11-29
requirements: [PRUNE-05]
---

# Phase 131 Plan 08: Pruning docs and draft 1.8.2 upgrade notice Summary

Draft 1.8.2 `[Unreleased]` CHANGELOG section carrying the owner's upgrade notice word for word, plus README, CONFIGURATION and SECURITY text rewritten to describe ownership-record pruning and its five accepted residual risks without claiming zero data-loss risk.

## Tasks

| Task | Name | Commit | Files |
| ---- | ---- | ------ | ----- |
| 1 | Draft 1.8.2 release notes with the upgrade notice | d2821b10 | CHANGELOG.md |
| 2 | Align README, CONFIGURATION, SECURITY with the ownership rule; residual risks | e28f45c7 | README.md, docs/CONFIGURATION.md, SECURITY.md |

## Sentences replaced

**README.md, How It Works (line 86)**
- Before: "When enabled, it applies only to releases SeedSyncarr itself downloaded: after a confirmed import and a safety delay (default 60 seconds), SeedSyncarr attempts to delete the local copy, subject to completion and import safeguards."
- After: the plan's text verbatim ("When enabled, it applies only to releases SeedSyncarr itself transferred: SeedSyncarr writes its own ownership record before it starts a transfer into an empty destination, ... listed under residual risks in SECURITY.md.").
- Also (deviation 1): "Deletion is deferred, and can eventually be given up, while a release is still extracting or ..." became "Deletion is deferred while a release is still extracting or a pack is only partly downloaded or imported; a delete waiting for an extraction is taken up again when it ends, and one deferred for any other reason can eventually be given up (...)".

**README.md, "Automatically clean up after import" (deviation 2)**
- Before: "... attempts to delete the local copy from the downloads directory, subject to its completion and import safeguards."
- After: "... subject to its ownership, completion and import safeguards: only releases SeedSyncarr itself transferred, with every file in the folder accounted for, are deleted (see How It Works)."

**README.md, Security section**
- Before: "A forged import can only lead to a deletion when pruning is enabled and the name matches a release SeedSyncarr downloaded, and even then only the local copy is affected."
- After: "An import webhook alone never deletes anything: pruning also needs SeedSyncarr's own ownership record for that release, with every file in its folder accounted for and unchanged. A forged import can therefore at most bring forward the pruning of the local copy of a release SeedSyncarr itself transferred. An import does not make a file placed by hand or by another tool prunable; the narrow cases in which SeedSyncarr cannot tell such a file from its own are described under residual risks in SECURITY.md." Re-wrapped at the paragraph's ~90-column width; webhook-verification sentences untouched.

**docs/CONFIGURATION.md, [AutoDelete]**
- `enabled`: "Only releases SeedSyncarr itself downloaded are ever eligible; the remote copy is never touched." replaced with the plan's ownership-record / every-file / metadata / pre-1.8.2 / follow-up-transfer description.
- `dry_run`: appended "The ownership check always runs in dry-run mode: releases that would be skipped for lack of ownership are logged as skipped with the reason, not as would-be deletions."
- `delay_seconds`: "..., up to 24 times, after which it is abandoned with a warning until the next import webhook." replaced with the D-25 wording (waiting-for-extraction deletes are paused and rescheduled when the extraction ends; others abandoned after 24 retries until the next import webhook). Table still three single-line rows, default `60`.

**SECURITY.md**
- Intro sentence: always-on list now includes "pruning eligibility checks".
- New posture bullet "**Pruning eligibility (always on when Post-Import Pruning is enabled)**" after the webhook-verification bullet (plan text verbatim).
- New "**Residual risks of Post-Import Pruning.**" section after the network-isolation paragraph: a "does not claim zero data-loss risk" lead-in and five numbered cases, each on one unwrapped line, in the plan's words. Case 2 adds "and is treated like overlapping folders" after "the relation counts as unknown" so the unknown-relation rule required by the acceptance criteria is stated outright.

## New CHANGELOG section (as written)

```
## [Unreleased]

Draft notes for 1.8.2. This release makes Post-Import Pruning delete only what
SeedSyncarr itself transferred. Read the upgrade notice before upgrading if you
use pruning.

### Upgrade notice

> Pruning safety upgrade: existing files without a SeedSyncarr ownership record will no longer be automatically deleted, including partial downloads started before this upgrade. Review and clean up these files manually when appropriate. New transfers recorded by SeedSyncarr remain eligible for pruning after import.

Before this release, a file in the downloads folder could be pruned when its
name and size matched a seedbox item and an import webhook arrived, even if
SeedSyncarr never transferred it. Pruning now needs SeedSyncarr's own record of
the transfer. No such record exists for anything downloaded before the upgrade,
so those files stay until you remove them. The same message is written once to
the app log at the first start after the upgrade. (PRUNE-04, PRUNE-05)

- Downgrading to 1.8.1 or earlier discards the new ownership records. ...

### Security
- Post-Import Pruning now deletes a local release only when ... (PRUNE-01, PRUNE-02, PRUNE-03, PRUNE-04)
- A release folder is pruned only when every file in it ... (PRUNE-02)

### Changed
- When an imported release is not pruned ... (PRUNE-06)
- Releases SeedSyncarr transfers after the upgrade ... (PRUNE-07)
- A transfer is not started when its ownership record cannot be written ... retried once the storage problem is fixed. (PRUNE-01)
- A release folder that receives more files from a follow-up transfer ... (PRUNE-02)
```

(Bullets abbreviated here; the full text is in CHANGELOG.md, wrapped near 80 columns.)

## Verification (observed)

- Task 1 `<verify>`: printed `VERIFY_PASS`. Notice grep = 1, `[Unreleased]` above `[1.8.1]`, `## [1.8.2]` count = 0. `git diff --numstat` before commit: `48 0 CHANGELOG.md` (additions only). "retried once the storage problem is fixed" in section = 1. PRUNE-01..07 counts in section: 2, 3, 1, 2, 1, 1, 1.
- Task 2 `<verify>`: the first run failed because "An import webhook alone never deletes anything" was split across a line wrap in README; after rewrapping, the full chain printed `VERIFY_PASS`, and the README subset printed `README_PASS` again after the two extra README edits.
- Acceptance counts in SECURITY.md: "does not claim zero" 1, "finished the file" 1, "before SeedSyncarr dropped the claim" 1, "taken up again" 1, "resolved path" 1, "nested mounts" 1, "retried once the storage problem is fixed" 1, "practical guard against accidental replacement" 1, "different filesystem mounted at the same path" 1.
- README: "An import webhook alone never deletes anything" 1; "residual risks" 2 (How It Works, Security). CONFIGURATION: "ownership record" 1, AutoDelete rows 3.
- No hours/minutes limit in the three docs (only match is SECURITY.md's 48-hour vulnerability-report acknowledgment, which is unrelated). No `D-NN` / `T-131` identifiers.
- Plan probes: notice grep in CHANGELOG 1; "the name matches a release SeedSyncarr downloaded" 0; "Residual risk" ≥1; "it cannot cause the deletion of files placed by hand" 0; "follow-up transfer" in CONFIGURATION ≥1; "rescheduled when that extraction ends" 1; "does not prevent an extraction from writing outside its intended folder" 1.
- Not verified: how the docs render on GitHub (no rendering check run).

## Deviations from Plan

### Auto-fixed Issues

**1. [Rule 1 - Bug] README deferral sentence contradicted D-25**
- **Found during:** Task 2 (the plan's step to check all four files for remaining stale sentences)
- **Issue:** The How It Works sentence the plan said to keep ("Deletion is deferred, and can eventually be given up, while a release is still extracting ...") says an extraction-waiting delete can be given up, which is no longer true after D-25.
- **Fix:** Reworded so extraction-waiting deletes are taken up again when the extraction ends and only other deferrals can be given up.
- **Cost if wrong:** One README sentence to revert; no behavior impact.
- **Files modified:** README.md
- **Commit:** e28f45c7

**2. [Rule 2 - Missing correctness] README setup paragraph implied an import alone triggers deletion**
- **Found during:** Task 2 (same check)
- **Issue:** "Automatically clean up after import" said that after an import SeedSyncarr deletes the local copy "subject to its completion and import safeguards" and did not mention ownership.
- **Fix:** Added the ownership condition and a link to How It Works.
- **Cost if wrong:** One README sentence to revert.
- **Files modified:** README.md
- **Commit:** e28f45c7

**3. [Rule 3 - Blocking] README Security paragraph rewrapped**
- **Found during:** Task 2 verify
- **Issue:** Wrapping at the paragraph's width split the phrase the verify command checks for.
- **Fix:** Rewrapped the paragraph so the phrase sits on one line. Wording unchanged.
- **Cost if wrong:** None.
- **Commit:** e28f45c7

Process note: the worktree started at f94fc0a8, not the expected base 050af3b1, so it was reset to 050af3b1 before any work, as the worktree branch check instructs.

## Known Stubs

None. The `[Unreleased]` heading is a deliberate draft for Phase 134.

## Note for Phase 134

- Turn `## [Unreleased]` into `## [1.8.2] - <date>` and publish the notes; keep the blockquote notice on its single line so it still matches `_PRUNING_UPGRADE_NOTICE` exactly.
- Decide whether to keep the downgrade bullet in the published notes.
- README and docs mention "before upgrading to 1.8.2" / "pre-1.8.2": confirm the version number still holds at release.

## Self-Check: PASSED

- FOUND: CHANGELOG.md, README.md, docs/CONFIGURATION.md, SECURITY.md (modified)
- FOUND: d2821b10, e28f45c7
