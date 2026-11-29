---
phase: 130-release-1-8-1
verified: 2026-11-29T20:27:00Z
status: passed
score: 12/12 must-haves verified (after owner resolution of human items, 2026-11-29)
has_blocking_gaps: false
overrides_applied: 0
human_verification:
  - test: "Owner states in their own words whether production on 1.8.1 is accepted as confirmed (a one-line reply is enough), or accepts the delegated check as the confirmation by adding the override below."
    expected: "An owner reply that confirms the deployed state, recorded verbatim in 130-DEPLOY-EVIDENCE.md; or an override entry accepted by the owner."
    why_human: "Success criterion 4 and plan 130-06 (D-20) require the owner to confirm in their own reply. The recorded reply is \"check this yourself\", which delegates the check but does not confirm the result. The orchestrator then wrote OWNER_CONFIRMATION=confirmed itself. Only the owner can say whether the delegation was meant as acceptance."
  - test: "Owner decides whether to correct the published 1.8.1 release body and CHANGELOG (code review WR-01): the notes omit two Phase 128 changes (saving a secret no longer echoes its value; Save now refuses malformed Sonarr/Radarr keys), so the rollback sentence \"brings back only the two issues\" is incomplete."
    expected: "Either an edit to the GitHub release body (no rebuild, no new tag) plus a CHANGELOG line, or a recorded decision to leave it for 1.8.2 or leave it as is."
    why_human: "Wording of public release notes is a product decision. The owner chose \"approve as drafted\" without being told that leaving the secret-save line out also makes the rollback sentence inaccurate."
---

# Phase 130: Release 1.8.1 Verification Report

**Phase Goal:** 1.8.1 passes its release gates and is running on NAS production, pinned to the released digest
**Verified:** 2026-11-29T20:27:00Z
**Status:** human_needed
**Re-verification:** No (initial verification)

## Verdict in plain terms

The release is real and it is running. I checked this against GitHub, the registry, PyPI and the NAS directly, not against the summaries:

- Tag `v1.8.1` is an annotated tag on the merge commit of PR #157, and every CI job on the release commit and on the tag passed.
- The published image digest is `sha256:0e832764d2652704ce32eac042dc614d4a58c7081d1f56db0ccc99b6fda34cba`. Two independent lookups agree.
- NAS production runs exactly that pinned image, with the same image ID the sandbox smoke used. It is up, has not restarted, and its last remote scan succeeded 29 seconds before I looked.

Two items need the owner. Neither is a defect in the deployed software.

1. **Owner confirmation is not met as written.** The owner's reply was "check this yourself". That hands the check over; it does not confirm the result. The orchestrator ran a sound independent check and then recorded `OWNER_CONFIRMATION=confirmed` on the owner's behalf. In substance the purpose is met: the deployed state was checked independently of the agent that deployed it, and I re-checked it again here with the same result. In letter it is not: success criterion 4 and plan 130-06 both ask for the owner's own confirmation, and plan 130-06 says no agent message stands in for it. The evidence label overstates what the owner said. A one-line owner reply, or an override, closes this.
2. **WR-01 is a minor documentation follow-up, not a gap against the phase goal.** Details are under "Code review warning WR-01" below.

## Goal Achievement

### Observable Truths

| # | Truth | Status | Evidence |
|---|-------|--------|----------|
| 1 | SC1: fail-before/pass-after regressions exist for the ARR and WEB fixes | VERIFIED | Reproduced here. Scratch copy of the `v1.8.1` tree with the three fixed files (`web/web_app_job.py`, `controller/arr_queue.py`, `web/handler/config.py`) replaced by their `v1.8.0` versions: 5 named regressions fail (`test_app_stop_failure_still_stops_server_and_joins`, `test_server_stop_failure_still_joins_thread`, `test_padded_in_memory_key_is_sent_normalized`, `test_set_arr_key_sonarr_padded_is_trimmed`, `test_set_arr_key_radarr_padded_is_trimmed`). On the release tree the six regression files pass: 303 passed, 151 subtests passed. No source file outside `.planning/` differs between the release commit and local HEAD. |
| 2 | SC1: full test suite, whole-tree `ruff check src/python/` and release CI green on the release commit | VERIFIED | PR #157 CI run 45065188386 on head `37486d57`: Python unit tests, Angular unit tests, Lint (Python), Lint (Angular), Verify Python package, release-metadata jobs, Docker build and e2e all `success`; CodeQL pass. Tag CI run 45068049498 on merge commit `f94fc0a8`: 14 jobs `success` including e2e on amd64 and arm64 and all publish jobs; only `Publish Docker Image (:dev)` skipped, as expected for a tag. Local whole-tree ruff: `All checks passed!` (local ruff is 0.15.9; CI's lint job is the authority). The full Python suite was not re-run locally because of the known macOS exclusions; CI covers it. |
| 3 | SC2: dependency work limited to triage and justified fixes; alerts and PRs surfaced to the owner in plain terms before the tag | VERIFIED | The only dependency change between `v1.8.0` and `v1.8.1` is soupsieve 2.9.1 to 4.1.3 in `poetry.lock`, plus the Poetry-only Python floor; both `package-lock.json` diffs are version fields only. Alerts #108, #109, #111, #112 show `fixed` at 2026-11-22T20:42Z. One alert is open: #110 minimatch, development scope, declined by the owner. The plain-terms dependency list is in 130-REL-EVIDENCE.md. The owner decision commit (`15a112e7`, 15:41:14 -05) precedes the tag (15:43:30 -05). No alert was dismissed by hand. Paste #146 and pytz #145 were left out with reasons I re-checked: runtime code imports only `paste.httpserver` and `paste.translogger`, never `paste.session`, and no runtime module imports pytz. |
| 4 | SC3: release image smoke-tested by exact digest: setup, queue check with a whitespace-padded key, stop/restart | VERIFIED (documentary, corroborated) | 130-SMOKE-EVIDENCE.md records raw command output for the in-place upgrade to `1.8.1@sha256:0e832764…`, padded-key saves for Sonarr v4 and Radarr through `POST /server/config/set` (HTTP 200, stored trimmed, Test Connection success), `No matching queue entry` holds with Sonarr alone and with both, a container stop/start and an in-app restart with all forbidden strings at 0. I cannot re-run the smoke without changing the NAS. What I could corroborate holds: the sandbox still runs the pinned digest, its image ID `sha256:ad6ffe67…` equals the recorded `SMOKE_IMAGE_ID`, and the digest equals what the registry serves for `:1.8.1`. |
| 5 | SC4: NAS production deployed using the exact smoke-tested digest, pinned `:1.8.1@sha256:…` | VERIFIED | Live `docker inspect seedsyncarr`: image `ghcr.io/thejuran/seedsyncarr:1.8.1@sha256:0e832764d2652704ce32eac042dc614d4a58c7081d1f56db0ccc99b6fda34cba`, image ID `sha256:ad6ffe67ad4943826ea94d28de1c5a05b33208039c75434674194d17282b787d` (equal to the sandbox's), RepoDigests contain the release digest, `running`, started 2026-11-29T19:36:06Z, `restarts=0`. Not `:dev`, not `:latest`. The compose file itself was not re-read (outside the allowed read-only checks); the container's configured image comes from it. |
| 6 | SC4: a successful scan follows the deploy | VERIFIED | Live `/server/status` at 2026-11-29T20:25:01Z: `server.up=true`, `error_msg=null`, `latest_remote_scan_failed=false`, last remote scan 2026-11-29T20:24:32Z, 49 minutes after the container start. |
| 7 | SC4: a production queue check succeeds (real probe, not Test Connection alone) | VERIFIED (documentary) | 130-DEPLOY-EVIDENCE.md records the precheck (`PRECHECK ok targets=sonarr,radarr`), the log line `Completion hold for 'SSA130.ProdProbe.20261129193747': No matching queue entry`, eight failure signatures at 0, and cleanup. Re-running the probe would write to the seedbox, so it was not repeated. The precheck script and its self-test exist and compile. |
| 8 | SC4: owner confirmation | UNCERTAIN (`insufficient_spec`) | Verbatim reply: "check this yourself". This is a delegation, not a confirmation. The roadmap does not say whether a delegated check counts; plan 130-06 says the owner confirms "in their own reply" and that no agent message stands in. The orchestrator's check is sound and I reproduced its result, but `OWNER_CONFIRMATION=confirmed` was written by the orchestrator, not said by the owner. Human decision requested. |
| 9 | Tag `v1.8.1` is annotated, points at the PR #157 merge commit, and the release is published (GHCR, GitHub release, PyPI) | VERIFIED | `git cat-file -t v1.8.1` prints `tag`; remote tag peels to `f94fc0a8`, a two-parent merge whose second parent is `37486d57` (the PR head CI ran on). `docker buildx imagetools inspect` and an anonymous GHCR manifest HEAD both return `sha256:0e832764…`, with linux/amd64 and linux/arm64 present. GitHub release `v1.8.1` exists, not draft, not prerelease. PyPI latest is 1.8.1. |
| 10 | wud restored last; production unchanged by it | VERIFIED | Live: wud `running` since 2026-11-29T19:43:17Z, after the production start at 19:36:06Z. Production container start time and image are unchanged since, `restarts=0`. |
| 11 | Every version site reads 1.8.1; release metadata check passes | VERIFIED | `node scripts/verify-release-metadata.mjs 1.8.1` passes all 6 checks. CHANGELOG has `## [1.8.1] - 2026-11-22`. |
| 12 | No key, password or secret value in the evidence files | VERIFIED (pattern scan) | Count-only scan of the three evidence files: 0 bare 32-hex strings, 0 key/password/token assignments with a value. |

**Score:** 11/12 truths verified

### Owner-accepted deviations (not gaps)

| Deviation | Why it is not a gap |
|-----------|---------------------|
| minimatch alert #110 left open; `src/angular/package-lock.json` does not contain `@isaacs/nonrecursive-glob-match` | Plan 130-02 defines the decline path. The owner declined the unprovenanced helper package. Confirmed: 0 occurrences in the lockfile, alert #110 open, development scope. |
| Bundle rule 5 passed under the CSP loader-hash exception | Shown to the owner in the pre-tag packet before publish. Not re-derived here. |
| soupsieve resolved to 4.1.3 rather than 4.0.0 | The plan truth requires `>= 4.0.0`. Confirmed in `poetry.lock`. |
| Orchestrator ran 130-04 Tasks 2 and 3 and recorded the owner replies for 130-05 and 130-06 | The owner answered the dialogs directly; the executor's refusal of relayed approvals was correct. The 130-04 and 130-05 replies ("Approve as drafted", "Deploy now (Recommended)") are unambiguous approvals. Only the 130-06 reply is not (truth 8). |

### Required Artifacts

| Artifact | Expected | Status | Details |
|----------|----------|--------|---------|
| `CHANGELOG.md` | `## [1.8.1]` entry | VERIFIED | Present, dated 2026-11-22, two Fixed lines and one Changed line |
| `release-notes.md` | 1.8.1 body with rollback to 1.8.0 | VERIFIED (with WR-01 caveat) | Published as the GitHub release body; `{{VERSION}}` filled in by CI |
| `src/python/pyproject.toml` | Poetry floor `>=3.11.5,<3.13`; `requires-python` unchanged | VERIFIED | Lines 10 and 53 |
| `src/python/poetry.lock` | soupsieve >= 4.0.0 | VERIFIED | 4.1.3 |
| `130-teardown.sh`, `130-padded-key-post.sh`, `130-l0-fingerprint.sh` | Smoke harness | VERIFIED | Present; `bash -n` clean |
| `130-prod-queue-precheck.py` and self-test | Read-only production precheck | VERIFIED | Present; compile clean. The self-test runs inside a container, so it was not re-run. |
| `130-REL-EVIDENCE.md`, `130-SMOKE-EVIDENCE.md`, `130-DEPLOY-EVIDENCE.md` | Gate, smoke and deploy records | VERIFIED | Sections present; key values match live state |
| `.planning/STATE.md` | Truthful end-of-phase status | VERIFIED | States released and deployed by digest, verification pending |

### Key Link Verification

| From | To | Via | Status | Details |
|------|----|-----|--------|---------|
| PR #156 head `d23f4bdc` | `origin/main` | merge commit | WIRED | Merged 2026-11-20, merge commit `9d89848c` |
| PR #157 head `37486d57` | tag `v1.8.1` | merge commit `f94fc0a8` | WIRED | Tag peels to the PR's recorded merge commit |
| `ghcr.io/thejuran/seedsyncarr:1.8.1` | release digest | two lookup methods | WIRED | Both return `sha256:0e832764…` |
| Sandbox image | release digest | compose pin | WIRED | Live inspect |
| Production image | sandbox smoke image | image ID equality | WIRED | Both `sha256:ad6ffe67…` |

### Behavioral Spot-Checks

| Behavior | Command | Result | Status |
|----------|---------|--------|--------|
| Regressions pass on the release tree | pytest on the six ARR/WEB test files | 303 passed, 151 subtests passed | PASS |
| Regressions fail on 1.8.0 code | same named tests against a scratch copy with 1.8.0 source files | 5 failed, 1 passed | PASS (red confirmed) |
| Whole-tree ruff | `poetry run ruff check .` in `src/python` | All checks passed! | PASS |
| Release metadata | `node scripts/verify-release-metadata.mjs 1.8.1` | 6 checks pass | PASS |
| Production serving and scanning | `curl -s http://localhost:8800/server/status` on the NAS | up, last scan not failed | PASS |

One of the six tests in the red run, `test_cleanup_without_setup_does_not_raise`, also passes on 1.8.0 code. It guards a behavior rather than reproducing the bug. The other named regressions do fail before the fix.

### Probe Execution

No `scripts/*/tests/probe-*.sh` files exist and no plan declares one. The production queue probe is a one-off runtime action, covered under truth 7.

### Requirements Coverage

| Requirement | Source Plan | Description | Status | Evidence |
|-------------|------------|-------------|--------|----------|
| REL-07 | 130-01, 130-02, 130-03, 130-04 | Release gates and dependency triage | SATISFIED | Truths 1, 2, 3, 9, 11 |
| REL-08 | 130-03, 130-04, 130-05, 130-06 | Smoke by digest, production deploy by the same digest, scan, queue check, owner confirmation | SATISFIED except the owner-confirmation clause, which NEEDS HUMAN | Truths 4 to 7 and 10 verified; truth 8 uncertain |

Both IDs in the plan frontmatter appear in REQUIREMENTS.md, and REQUIREMENTS.md maps no other ID to Phase 130. No orphaned requirements. Both are ticked `[x]`. Plan 130-06 allows ticking REL-08 only when `OWNER_CONFIRMATION=confirmed` is recorded, so that tick rests on the same open question as truth 8.

### Code review warning WR-01

**Classification: minor documentation follow-up. Not a gap against the phase goal.**

The claim is correct. Between `v1.8.0` and `v1.8.1`, `web/handler/config.py` changed the Save reply for secret settings from `"<section>.<key> set to <value>"` to `"<section>.<key> updated"` and added a refusal for Arr keys with invalid characters. Neither change is in the CHANGELOG or the release body, and line 31 of `release-notes.md` says rolling back "brings back only the two issues fixed in 1.8.1".

Why it does not block the goal:

- The phase goal and its four success criteria are about gates, the smoke test and the production deploy. None of them covers release-note completeness.
- Plan 130-04 required only that the owner decide whether to mention the secret-save change. The owner did, choosing "approve as drafted".
- User impact is low. Someone who rolls back to 1.8.0 gets back a Save reply that repeats a secret to their own browser, and Save accepts malformed keys again. No data is at risk, and production is not being rolled back.

Why the owner should still see it: the owner made that choice without being told it also makes the rollback sentence inaccurate. The fix is a text edit to the GitHub release body, which rebuilds nothing, plus a CHANGELOG line now or in 1.8.2. Info item IN-01 can go with it: the CHANGELOG says "test and lint tooling" updates, but only test tooling (soupsieve) changed, because the lint-side minimatch fix was declined.

### Anti-Patterns Found

| File | Line | Pattern | Severity | Impact |
|------|------|---------|----------|--------|
| `release-notes.md` | 31 | Rollback sentence incomplete (WR-01) | Warning | Public notes understate what a rollback restores |
| `CHANGELOG.md` | 24-26 | "lint tooling" update that did not happen (IN-01) | Info | Wording only |
| `130-DEPLOY-EVIDENCE.md` | 559 | `OWNER_CONFIRMATION=confirmed` recorded from a delegation | Warning | Label says more than the owner said (truth 8) |
| `.planning/ROADMAP.md` | 47, 157 | Phase 130 and plan 130-06 still unticked | Info | Tracking to be closed by the orchestrator after verification |

No `TBD`, `FIXME` or `XXX` markers in the files this phase modified.

### Human Verification Required

### 1. Owner confirmation of the deployed state

**Test:** The owner replies in their own words whether production on 1.8.1 is accepted as confirmed.
**Expected:** A confirming reply recorded verbatim in 130-DEPLOY-EVIDENCE.md, or the override below.
**Why human:** The recorded reply delegates the check. Whether that was meant as acceptance is the owner's to say.

Current facts for that decision, re-checked at 2026-11-29T20:25Z: production runs the pinned 1.8.1 digest, the same image the sandbox smoke passed on; it has been up 49 minutes with no restarts; the last scan succeeded; wud is running and has not touched it.

To accept the delegated check as the confirmation, add to this file's frontmatter:

```yaml
overrides:
  - must_have: "SC4: owner confirmation"
    reason: "Owner delegated the confirmation check (\"check this yourself\"); the orchestrator's independent production check and the verifier's re-check both passed"
    accepted_by: "{owner}"
    accepted_at: "{ISO timestamp}"
```

### 2. Release notes correction (WR-01)

**Test:** The owner decides whether to edit the published 1.8.1 release body and CHANGELOG to mention the secret-echo removal and malformed-key refusal, and to correct the rollback sentence.
**Expected:** An edit (no rebuild, no new tag), or a recorded decision to defer to 1.8.2 or leave as is.
**Why human:** Public release wording is a product decision, and the earlier "approve as drafted" was made without this implication.

### Gaps Summary

No blocking gaps. The software goal is achieved and independently confirmed: 1.8.1 passed its gates, is published, and runs on NAS production pinned to the released, smoke-tested digest.

The phase cannot be marked fully passed on evidence alone because one clause of success criterion 4, owner confirmation, rests on an agent's reading of a reply that did not confirm anything. That needs one line from the owner. WR-01 is a documentation follow-up for the owner to rule on; it suits the backlog or a release-body edit, not a follow-up phase.

Limits of this verification: the sandbox smoke and the production queue probe are verified from recorded command output plus live corroboration, because repeating either would change the NAS or the seedbox. The NAS compose file was not read directly. The full Python suite was not re-run locally; CI on the release commit is the authority.

---

_Verified: 2026-11-29T20:27:00Z_
_Verifier: Claude (bm-verifier)_


## Human verification resolution (2026-11-29)

1. **Owner confirmation.** The owner was asked directly and replied verbatim "Confirmed". It is
   recorded in `130-DEPLOY-EVIDENCE.md` under `## Owner confirmation, correction`, which also
   withdraws the earlier overstated line. REL-08's owner-confirmation clause is now met.
2. **WR-01 release notes.** The owner chose "Fix now (Recommended)".
   - The published GitHub release body is corrected: it adds the secret-echo removal and the
     malformed-key rejection, and the rollback sentence no longer says "only the two issues".
   - `release-notes.md` and `CHANGELOG.md` on `main` now match.
   - Nothing was rebuilt and the tag is unchanged.

Status is updated to `passed`.
