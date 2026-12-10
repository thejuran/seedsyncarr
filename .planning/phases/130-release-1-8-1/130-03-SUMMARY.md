---
phase: 130-release-1-8-1
plan: 03
subsystem: release
tags: [release, version-bump, changelog, release-notes, rollback-runbook, regression-gates, smoke-harness, ci-gate, release-pr]
requires:
  - "130-01 (release/1.8.1, soupsieve roll-in)"
  - "130-02 (minimatch declined, bundle identity at 1.8.0)"
provides:
  - "All version sites at 1.8.1; CHANGELOG [1.8.1]; release-notes.md with rollback runbook to 1.8.0"
  - "Smoke harness: 130-teardown.sh, 130-padded-key-post.sh, 130-l0-fingerprint.sh"
  - "Release PR #157 open, CI and CodeQL green on RELEASE_HEAD 37486d57f60ac719341f9d795467d2578aa7ee75"
affects:
  - "130-04 (pre-tag owner checkpoint, merge with --match-head-commit RELEASE_HEAD, tag)"
  - "130-05 (sandbox smoke uses the harness)"
tech-stack:
  added: []
  patterns:
    - "Fail-closed config read (exit 4) before any fingerprint, capture or ok verdict"
    - "Bundle version-only pairing check with a documented, narrowly-scoped CSP loader-hash exception"
key-files:
  created:
    - .planning/phases/130-release-1-8-1/130-teardown.sh
    - .planning/phases/130-release-1-8-1/130-padded-key-post.sh
    - .planning/phases/130-release-1-8-1/130-l0-fingerprint.sh
  modified:
    - package.json
    - package-lock.json
    - src/angular/package.json
    - src/angular/package-lock.json
    - src/python/pyproject.toml
    - CHANGELOG.md
    - release-notes.md
    - .planning/phases/130-release-1-8-1/130-REL-EVIDENCE.md
decisions:
  - "Bundle rule 5 met under a narrow exception (orchestrator technical call): the only extra index.html difference allowed is the CSP sha256 of the inline loader script, which names the renamed main file; recomputed and shown to match, index byte-identical to 1.8.0 after mapping name and derived hash back"
metrics:
  duration: "about 35 min (2026-11-22 20:01Z to 20:35Z, including CI)"
  completed: 2026-11-22
  tasks: 3
  files: 11
---

# Phase 130 Plan 03: Version Bump, Notes, Smoke Harness and Release PR Summary

Every version site now reads 1.8.1. The CHANGELOG and release notes describe the two fixes, with no upgrade tip and a rollback runbook to 1.8.0. The sandbox smoke harness is built and self-tested on this Mac and on the NAS's jq 1.5. The ARR and WEB regression tests pass on the bumped tree, along with the full local release gate. Release PR #157 is open, and all eight CI gate jobs plus CodeQL are green on `RELEASE_HEAD`. Nothing is merged and nothing is tagged.

## Key values

| Item | Value |
|------|-------|
| PR | https://github.com/thejuran/seedsyncarr/pull/157 (OPEN) |
| `RELEASE_HEAD` | 37486d57f60ac719341f9d795467d2578aa7ee75 |
| CI run | https://github.com/thejuran/seedsyncarr/actions/runs/45065188386 (success) |
| CodeQL run | https://github.com/thejuran/seedsyncarr/actions/runs/45065184510 (success) |
| PR checks | 13 pass, 5 skipping (publish jobs), 0 failing, 0 pending |
| Local full suite | 2066 passed, 62 skipped, 0 failed (macOS exclusions) |
| Ruff 0.15.22 whole tree | All checks passed! |
| Angular | 657/657 SUCCESS, lint exit 0 |
| Package | PACKAGE_OK, seedsyncarr-1.8.1 wheel and sdist |
| Bundle | `BUNDLE_VERSION_ONLY same=19 main=main-PNOY3NS3.js:main-IUJV4FYG.js bytes_changed=1` (rule 5 under exception) |
| Dependabot | 5 alerts and 7 PRs, unchanged from the 130-01 snapshot |
| `origin/main` | 9d89848c (unchanged); no v1.8.1 tag locally or remotely |

## Tasks

| Task | Name | Commit | Verify |
|------|------|--------|--------|
| 1 | Version bump, CHANGELOG, release notes | 4afc9bfa | T1_OK |
| 2 | Smoke harness | 96ca0b1a | T2_OK, plus 52/52 extra local self-checks and a fixture-only NAS run |
| 3 | Regression and release gates, push, PR, CI | 44e49189, 37486d57 (pushed head), ef0dfa3f (CI record, local) | T3_OK |

## Deviations from Plan

**1. [Rule 3 - Blocking] 126-teardown.sh hash record was stale**
- **Found during:** Task 2 step 1
- **Issue:** 126-SMOKE-EVIDENCE.md's harness table records `84cae8f1...`, but the plan expects `a7f059da...`. The current file is `a7f059da71e7...c225e`, the version after the three teardown fixes documented in the same evidence file (chain `84cae8f1` -> `f0c0c817` -> `a7f059da`; no commit touched it after 0d74370e).
- **Fix:** Proceeded with the file that matches the planner-verified hash.
- **Cost if wrong:** Low. The diff review covers the whole file.

**2. Bundle rule 5 (index pair) failed as written; met under a narrow exception**
- **Found during:** Task 3 step 3
- **Issue:** `index.html` carries a CSP sha256 of the inline loader script. That script names the main file, and the main file is renamed by the version bump, so the hash changes too.
- **Fix:** Stopped and reported. The orchestrator, which owns technical calls, chose Option A: allow only that derived hash, recomputed from both files and shown to match, with index byte-identical to 1.8.0 after mapping the name and the hash back. The script output and the rationale are in 130-REL-EVIDENCE.md, and the decision is flagged for the owner at Plan 04.
- **Cost if wrong:** Low. Rules 1 to 4 pass as written, and any other difference would still fail.
- **Commit:** 44e49189, 37486d57

**3. CHANGELOG line rewrap** so that `no configuration changes` sits on one line for the acceptance grep.

**4. Packaging used a scratch venv with build and twine,** because the Poetry venv has neither. This is the same as the 126 gate and CI.

REL-07 and REL-08 were not marked complete. No D-06 or D-08 stop was triggered.

## Assumption Drift (advisory)

**1. test_web_app_job.py test count**
- **Found during:** Task 3
- **Planned:** 25 tests in the file
- **Actual:** 27, all passing. All 10 named regression tests are present.
- **Cost if wrong:** None.

**2. Harness shell portability**
- **Planned:** nothing specified beyond jq 1.5
- **Actual:** the fingerprint helper avoids associative arrays so the macOS bash 3.2 self-test works. It runs on bash 3.2 here and on bash 4.4 on the NAS.
- **Cost if wrong:** None.

## Known Stubs

None.

## Self-Check: PASSED

- FOUND: 130-teardown.sh, 130-padded-key-post.sh, 130-l0-fingerprint.sh, 130-REL-EVIDENCE.md (RELEASE_HEAD, BUNDLE_VERSION_ONLY)
- FOUND commits: 4afc9bfa, 96ca0b1a, 44e49189, 37486d57, ef0dfa3f
