---
phase: 130-release-1-8-1
plan: 04
status: complete
subsystem: release
tags: [release, owner-approval, wud-pause, merge, tag, ghcr, pypi, github-release, release-digest]
requires:
  - "130-03 (release PR #157 green on RELEASE_HEAD 37486d57)"
provides:
  - "1.8.1 published: GHCR 1.8.1 + latest, GitHub release v1.8.1, PyPI 1.8.1"
  - "RELEASE_DIGEST=sha256:0e832764d2652704ce32eac042dc614d4a58c7081d1f56db0ccc99b6fda34cba for the smoke (130-05) and production deploy (130-06)"
  - "wud paused (exited) until production is verified on 1.8.1"
affects:
  - "130-05 (sandbox smoke by RELEASE_DIGEST)"
  - "130-06 (production deploy by the same digest; restore wud last)"
decisions:
  - "Owner reply verbatim: \"Approve as drafted\" (OWNER_DECISION=approve); secret-save CHANGELOG line left out"
  - "Tasks 2-3 run by the orchestrator, which received the owner's answer directly; the executor correctly refused a relayed approval (T-130-17)"
  - "Published-image bundle check passed rules 1-4 as written and rule 5 under the same narrow CSP loader-hash exception shown to the owner"
metrics:
  duration: "about 25 min after approval (2026-11-22 20:38Z to 21:03Z, including tag CI)"
  completed: 2026-11-22
  tasks: 3
---

# Plan 130-04 Summary: owner approval, merge, tag and publish verification

## Owner decision

Verbatim: **"Approve as drafted"**. The owner answered it in a question dialog in their own
session, after seeing the full Task 1 packet. The 130-04 executor presented the packet, then
refused to act on the approval when the orchestrator relayed it. That is correct under the plan's
rule against acting on another agent's message (T-130-17). The orchestrator had received the
answer directly, so it ran Tasks 2 and 3 itself.

## What was done

- **Pre-merge checks.** Dependabot was rechecked at 20:40Z: the same 5 alerts and 7 PRs, nothing
  new. wud was stopped (`exited`), and the production fingerprint was recorded read-only.
- **Merge.** Immediately beforehand, PR #157 read `OPEN MERGEABLE CLEAN` on `37486d57`, with 13
  checks passed, 5 skipped and 0 failing or pending. The merge was bound with
  `--match-head-commit`. **MERGE_SHA `f94fc0a85ca61bd7d2d406db286ed8bcace1aeb8`** has two
  parents, and the second is RELEASE_HEAD.
- **Branch transition.** The 5 local-only commits touch `.planning/` only. They were replayed onto
  local `main`, and the trees of `main` and `release/1.8.1` were equal at the transition.
- **Post-merge Dependabot.** All four soupsieve alerts (#108, #109, #111, #112) were closed by the
  second poll (20:43Z). Only #110 (minimatch, dev-only, declined by the owner) is still open.
  Dependabot closed PR #151 itself.
- **Tag.** Annotated `v1.8.1` on MERGE_SHA (`git cat-file -t` prints `tag`), pushed. wud was
  `exited` and production unchanged at tag time.
- **Tag CI.** Run [45068049498](https://github.com/thejuran/seedsyncarr/actions/runs/45068049498):
  every job succeeded, including release metadata, e2e on amd64 and arm64, and the Docker, PyPI
  and GitHub release publish jobs.
- **RELEASE_DIGEST.** `sha256:0e832764d2652704ce32eac042dc614d4a58c7081d1f56db0ccc99b6fda34cba`
  (two methods agree; amd64 and arm64). `:latest` has a different top-level digest, but its amd64
  and arm64 images are the same.
- **GitHub release.** Not a draft and not a prerelease. It links `blob/v1.8.1/CHANGELOG.md` and
  contains no `{{VERSION}}` placeholder.
- **PyPI.** A clean-venv install gave `INSTALL_EXIT=0` and `Version: 1.8.1`.
- **Image contents.** soupsieve is absent, Paste is 3.10.1 and pytz is 2026.5, matching what the
  owner was told.
- **Bundle check against the published 1.8.0 image.**
  `BUNDLE_VERSION_ONLY same=19 main=main-PNOY3NS3.js:main-IUJV4FYG.js bytes_changed=1`, with rule
  5 met under the documented exception. The main file name and loader hash are identical to the
  Plan 03 local build.
- **REL-07** marked complete after `T3_OK`. REL-08 stays unchecked.

## Deviations

- **The orchestrator ran Tasks 2 and 3 instead of the executor.** The reason is in the owner
  decision above.
- **The Task 2 automated verify needed one adjustment.** Its soupsieve count uses
  `gh api --paginate --jq`, which prints one count per page (`0` and `0`), so the literal
  `= 0` test fails. The pages were summed and the check re-run: `T2_OK`. This is a script quirk,
  not an unmet condition.
- **Rule 5 of the bundle check** passed under the narrow exception (CSP loader hash) that was
  accepted in Plan 03 and shown to the owner.

## State at end of plan

- PR #157 merged; `v1.8.1` published.
- **Local only:** `main` is ahead of `origin/main` by planning commits, which are not pushed, so
  no extra `:dev` is published.
- **NAS:** wud `exited`. Production and the sandbox are both unchanged on the 1.8.0 digest.

## Self-Check: PASSED
