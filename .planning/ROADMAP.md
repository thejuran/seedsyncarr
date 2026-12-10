# Roadmap: SeedSyncarr

Updated 2026-11-30. Milestone v1.8.2 Pruning and Webhook Trust is active (Phases 131–134, started 2026-11-29; Phase 131 on branch gsd/phase-131-prune-only-transferred-files: plans 01–17 executed, gap-closure plans 18 and 19 executed, plans 20 and 21 superseded and not executed, re-verification human_needed (Linux PR CI and two owner rulings); Phases 132–134 not started). Milestone v1.8.1 Configuration and Shutdown Correctness shipped 2026-11-29 (Phases 127–130; 1.8.1 published and running on NAS production by digest). Existing implementation must be checked before planning any carried-forward fix.

## Milestones

- ✅ v1.7.4 Safety Patch -- Phases 116–118 (shipped 2026-10-09)
- ✅ v1.7.5 Safety Release -- Phases 119 and 119.1; includes release 1.7.6 (shipped 2026-10-15)
- ✅ v1.7.7 Sonarr 5 Compatibility -- Phase 120 (closed 2026-10-20; verified, no release needed)
- ✅ v1.8.0 Reliability -- Phases 121–126 (shipped 2026-10-28)
- ✅ v1.8.1 Configuration and Shutdown Correctness -- Phases 127–130 (shipped 2026-11-29)
- 🔨 v1.8.2 Pruning and Webhook Trust -- Phases 131–134 (in progress)

Future milestone names and scope are below; their versions remain unassigned. Earlier release history remains in STATE.md and milestone archives.

<details>
<summary>✅ v1.7.7 Sonarr 5 Compatibility (Phase 120) — CLOSED 2026-10-20, verified; no release needed</summary>

- [x] Phase 120: Sonarr 5 Compatibility (6/6 plans) — completed 2026-10-20. [Archived roadmap](milestones/v1.7.7-ROADMAP.md)

</details>

<details>
<summary>✅ v1.8.0 Reliability (Phases 121–126) — SHIPPED 2026-10-28</summary>

- [x] Phase 121: Credential Forwarding (3/3 plans) — completed 2026-10-21
- [x] Phase 122: Safety Acceptance and Logging Fixes (17/17 plans) — completed 2026-10-25
- [x] Phase 123: Startup and Shutdown Lifecycle (17/17 plans) — completed 2026-10-27
- [x] Phase 124: Model-Stream Overflow Recovery (3/3 plans) — completed 2026-10-27
- [x] Phase 125: LAN Connection Tests (6/6 plans) — completed 2026-10-28
- [x] Phase 126: Release 1.8.0 (6/6 plans) — completed 2026-10-28

[Archived roadmap](milestones/v1.8.0-ROADMAP.md) · [Requirements](milestones/v1.8.0-REQUIREMENTS.md)

</details>

<details>
<summary>✅ v1.8.1 Configuration and Shutdown Correctness (Phases 127–130) — SHIPPED 2026-11-29</summary>

- [x] Phase 127: README Accuracy (1/1 plans) — completed 2026-11-18
- [x] Phase 128: Arr Key Normalization (4/4 plans) — completed 2026-11-19
- [x] Phase 129: Web-Service Cleanup Isolation (2/2 plans) — completed 2026-11-20
- [x] Phase 130: Release 1.8.1 (6/6 plans) — completed 2026-11-29

[Archived roadmap](milestones/v1.8.1-ROADMAP.md) · [Requirements](milestones/v1.8.1-REQUIREMENTS.md)

</details>

### 🔨 v1.8.2 Pruning and Webhook Trust (Phases 131–134, in progress)

**Goal:** Make deletion depend on proof that SeedSyncarr itself transferred the file, give Sonarr/Radarr a webhook authentication method they can actually send, and make web-server startup failures visible in the app log; release and deploy 1.8.2 (1.9.0 only if a fix cannot stay backward compatible).

**Requirements:** `REQUIREMENTS.md` (16: PRUNE-01..07, HOOK-06..10, WEB-03..04, REL-09..10). Scope agreed 2026-11-29 from backlog 999.9, 999.8 and 999.10; research skipped by the owner, so each phase gets focused research during plan-phase. Order is the owner's: pruning, then webhook authentication, then startup-failure logging, then the release. Boundaries: cleanup backlog items, the conditional Performance/Pipeline Visibility milestones and Sonarr API v5 (999.5) stay out; existing completion/import/deletion safeguards stay intact.

**Owner rulings carried into every phase:** strict upgrade (the legacy name/size "downloaded" list never grants pruning eligibility; files already in the downloads folder before the upgrade are left untouched; the release notes and a first-startup app-log message explain the one-time manual cleanup). "Forged" means a webhook that fails authentication when authentication is enabled; with authentication disabled the app cannot tell forged from real, so the transfer record is the protection. Either authentication method alone (body HMAC, or credentials Sonarr/Radarr can send) satisfies required authentication. A web-server startup failure goes through the existing orderly shutdown/restart path. The strict rule is a safety fix; it does not claim zero data-loss risk overall.

**CI gate (every phase):** full Python suite green AND whole-tree `ruff check src/python/` clean (CI runs ruff as a separate gate from pytest, so build-verify must run it on the whole tree, not just touched files); Python `fail_under` ≥ 88 holds; every targeted regression shown to fail before its fix and pass after.

- [ ] **Phase 131: Prune Only Transferred Files** - Pruning needs SeedSyncarr's own durable transfer record; a webhook, the legacy downloaded list or a name/size match never authorizes deletion (19/21 plans executed, 2 superseded; plans 01–11 executed 2026-11-29; gap-closure plans 12–17 executed 2026-11-30; gap-closure plans 18 and 19 executed 2026-11-30 (folder form of SA-01 closed, owner decision D-28); plans 20 and 21 SUPERSEDED by owner decision D-30 and not executed, so the guarantee of owner decision D-29 stays open and is carried by Phase 131.1, which blocks the 1.8.2 tag; re-verification 2026-11-30 human_needed: Linux PR CI at HEAD and two carried owner rulings pending)
- [ ] **Phase 131.1: Staging-based transfer ownership** (INSERTED) - Completion records only files SeedSyncarr wrote: transfers land in a private staging folder and SeedSyncarr publishes them into the downloads folder, recording identity at the move (owner decisions D-29, D-30); blocks the 1.8.2 tag (not complete: 53/53 plans executed; plans 01–24 executed 2026-12-01; verification 2026-12-01 gaps_found: an empty-but-present downloads folder retired staged records (criterion 3); gap-closure plans 25–30 executed 2026-12-01 (owner decisions D-55, D-56; gate 131.1-28 green locally, native amd64 Linux and e2e pending PR CI); re-verification 2026-12-01 human_needed: 9/9 criteria, CR-01 closed; owner ruled WR-01 fix, WR-02/WR-03 backlog; gap-closure plans 31–34 executed 2026-12-01/02 (WR-01, owner decision D-57, residual on backlog 999.11); re-verification 2026-12-02 human_needed: 33/33 must-haves, no gaps; owner rulings D-58 to D-62 on the first review (2026-12-02); gap-closure plans 35–39 planned 2026-12-02 and revised in four plan-review rounds plus one owner-approved bounded pass, with owner rulings D-63 to D-69; executed 2026-12-06 (gate 131.1-39: mutations M48–M85 all caught, full local suite green); re-verification 2026-12-06 gaps_found: 76/77 must-haves, one minor gap (review WR-01: a staged release that is itself a link stops the model build while an lftp job is listed and the seedbox copy is gone); gap-closure plans 40–41 executed 2026-12-06 (gate 131.1-41: mutations M86–M92 all caught; full local suite failed only in the load-sensitive multiprocess module); PR CI 47712071488 passed and NAS checks (UAT 4-7) passed 2026-12-06; owner rulings 2026-12-07 on UAT 11-13 and the walkthrough observations; gap-closure plans 42–47 executed 2026-12-07 (owner rulings D-70, D-71); re-verification 2026-12-07 human_needed 132/132; owner rulings D-72 (review WR-01 fix before the tag) and D-73, SA-01 accepted; gap-closure plans 48–49 executed 2026-12-07 (gate 131.1-49: mutations M115–M121 all caught; full local suite green; re-review 131.1-49: WR-01 closed, info only); re-verification 2026-12-07 human_needed 144/144, no gaps: Linux PR CI at the new head (UAT 14), dashboard look (UAT 15) and release-step version (UAT 16) pending; gap-closure plans 50–53 executed 2026-12-09/10 (owner decisions D-74, D-75, D-76 as amended; gate 131.1-53: mutations M133–M137 all caught; full local suite green; re-review 131.1-52: info only); re-verification 2026-12-10 human_needed 167/167, no gaps: Linux PR CI at the new head (UAT 19), red-notice look (UAT 20) and release-step version (UAT 16) pending)
- [ ] **Phase 132: Arr-Compatible Webhook Authentication** - Sonarr/Radarr can authenticate import webhooks with credentials they can send, alongside the existing body HMAC, with clear setup and rejection messages
- [ ] **Phase 133: Startup Failure Visibility** - A web server that cannot start (for example port 8800 in use) says so in the app log and the app shuts down in an orderly way
- [ ] **Phase 134: Release 1.8.2** - Release gate on the exact image digest, publication with the upgrade notice, and NAS production deploy pinned to that digest

#### Phase Details

### Phase 131: Prune Only Transferred Files

**Goal**: A local item is pruned only when SeedSyncarr holds its own durable record of having transferred it; an import webhook, the legacy downloaded list or a name/size match never authorizes deletion on its own
**Depends on**: Nothing (first phase of the milestone; follows Phase 130)
**Requirements**: PRUNE-01, PRUNE-02, PRUNE-03, PRUNE-04, PRUNE-05, PRUNE-06, PRUNE-07
**Success Criteria** (what must be TRUE):

  1. An item SeedSyncarr finishes transferring gets a transfer record that survives a restart, and that item is still pruned as before: after import confirmation and the safety delay, with pruning enabled (regression guard)
  2. A file placed in the downloads folder by hand or by another tool, whose name and size match a seedbox item, is never pruned: not after a legitimate import webhook, and not after a forged one. Every deletion needs both the transfer record and a matching import. With webhook authentication enabled, a webhook that fails authentication is rejected before it is processed; with it disabled, the transfer-record requirement is what protects the file (regression test fails before the fix, passes after)
  3. Strict upgrade: starting the new version on existing state that contains the legacy name/size "downloaded" list prunes nothing that was in the downloads folder before the upgrade, whatever import webhooks arrive; the legacy list never grants pruning eligibility
  4. The first startup after the upgrade writes an app-log message saying that pre-upgrade files need a one-time manual cleanup and why, and the draft 1.8.2 release notes carry the same upgrade notice (published in Phase 134)
  5. When an imported item is not pruned because it has no transfer record, the app log says so with that reason; a skipped cleanup is never silent

**Scope note:** backlog 999.9 also names a stale comment at `controller.py:31-32` (says a 300 s default safety delay; actual 60 s). Correct it here as a comment-only change; it is not a requirement.
**Plans**: 21 plans (16 waves; 131-12 to 131-21 are gap closure; 19 executed, 2 superseded and not executed (131-20 and 131-21, owner decision D-30))

Plans:
**Wave 1**

- [x] 131-01-PLAN.md — Durable ownership store in the controller state file: record shape with per-file identity and run identifier, validated load and validated writes, caps enforced on load and at runtime with a warning, legacy-upgrade flag
- [x] 131-08-PLAN.md — Draft 1.8.2 upgrade notice in the CHANGELOG; README, configuration reference and SECURITY.md wording and residual risks

**Wave 2** *(blocked on Wave 1 completion)*

- [x] 131-02-PLAN.md — TransferOwnership lifecycle: claim only into an empty destination with its claim time, save result reported, verified completion with identity capture, extraction outputs bound to a complete report of owned input files, retirement (failed-scan time never counts), revocation and voiding of abandoned claims

**Wave 3** *(blocked on Wave 2 completion)*

- [x] 131-03-PLAN.md — Prune eligibility check (every on-disk file owned and unchanged; device compared within a run only) and the deduplicated skipped-prune log

**Wave 4** *(blocked on Wave 3 completion)*

- [x] 131-04-PLAN.md — Claim and save ownership before every transfer start (no save, no transfer; generic error, retryable), abandoned claims voided at startup, re-grab reset, Delete Local retirement, one-time upgrade notice, stale comment fix

**Wave 5** *(blocked on Wave 4 completion)*

- [x] 131-05-PLAN.md — Model pipeline marks owned transfers complete and retires, revokes or voids records (local copy gone, sustained absence, abandoned claim), also when the model is unchanged

**Wave 6** *(blocked on Wave 5 completion)*

- [x] 131-06-PLAN.md — Extractor reports published files and every input file (companion volumes included) under the ownership record id and a request number; one outcome per request

**Wave 7** *(blocked on Wave 6 completion)*

- [x] 131-10-PLAN.md — Extraction and pruning made mutually exclusive for every folder an extraction can write to, until its outputs are recorded; EXTRACT passes the ownership record id

**Wave 8** *(blocked on Wave 7 completion)*

- [x] 131-11-PLAN.md — Existing auto-delete tests given ownership records before the rule changes (test-support helpers with their own tests), so every wave ends green

**Wave 9** *(blocked on Wave 8 completion)*

- [x] 131-07-PLAN.md — Switch both auto-delete gates to ownership, the owner's regression list in its own test module, import events older than the current claim rejected; controller suite green at the switch

**Wave 10** *(blocked on Wave 9 completion)*

- [x] 131-09-PLAN.md — Ownership assertions after real transfers (PR CI), audit of the test migration, phase gate and validation sign-off

**Wave 11** *(gap closure; blocked on Wave 10 completion)*

- [x] 131-12-PLAN.md — A leftover lftp temp file never lets a hand-placed single file be pruned: an empty leftover counts as nothing written (claim voided), and a single-file transfer is not verified complete while a leftover is on disk (review SA-01, blocking)
- [x] 131-14-PLAN.md — Extract worker closes the request as failed on any error, so one unexpected error cannot pause pruning until restart (review WR-02)
- [x] 131-15-PLAN.md — A refused automatic extraction (busy or too many pending) is retried on later cycles with growing spacing and quiet repeats instead of being lost (review WR-03)

**Wave 12** *(gap closure; blocked on Wave 11 completion)*

- [x] 131-13-PLAN.md — Completion is verified only after lftp has let go of the release; nothing is completed in a cycle without lftp status (review WR-01, first part)

**Wave 13** *(gap closure; blocked on Wave 12 completion)*

- [x] 131-17-PLAN.md — A transfer record is sealed only from scans that started after lftp let go of the release; older tests that expect "not complete" prove the check was reached (review WR-01, second part)

**Wave 14** *(gap closure; blocked on Wave 13 completion)*

- [x] 131-16-PLAN.md — SECURITY.md: the two accepted risks (share not mounted at claim time; transfer never verified complete after an early move) and the single-file temp-file rule; gap-closure gate

**Wave 15** *(gap closure; blocked on Wave 14 completion)*

- [x] 131-18-PLAN.md — An abandoned folder transfer that left a folder holding no bytes (empty, only empty sub-folders, or only empty lftp temp or status files) loses its claim after two idle checks and at startup, also when the folder is too deep or too wide to check to the end, so files copied into it by hand are never pruned; a fresh claim needs a folder checked to the end; the check refuses symbolic links (owner decision D-28, re-verification gap)

**Wave 16** *(gap closure; blocked on Wave 15 completion)*

- [x] 131-19-PLAN.md — SECURITY.md states the folder rule and, as an open issue being fixed before 1.8.2 is released, that a copy placed in a claimed folder before the transfer is verified complete can be recorded as transferred and pruned; verification-map rows, gap-closure gate, the folder-stop NAS check recorded as a gate for the 1.8.2 tag

**Superseded** *(owner decision D-30, 2026-11-30; not executed and not to be executed; no wave)*

- [x] 131-20-PLAN.md — SUPERSEDED (D-30, not executed): periods in which SeedSyncarr was transferring a release, stored on ownership records as write evidence. Timestamps cannot establish who wrote a file
- [x] 131-21-PLAN.md — SUPERSEDED (D-30, not executed): completion records a file only with change-time evidence. The guarantee it aimed at (owner decision D-29: keeping a claim never authorizes deleting files added later) is not delivered in this phase

### Phase 131.1: Staging-based transfer ownership (INSERTED)

**Goal**: Completion records only files SeedSyncarr itself wrote: lftp transfers into a private staging folder and SeedSyncarr moves finished files into the downloads folder, recording each file's identity at that move, so keeping a claim never authorizes deleting files added later (owner decisions D-29, D-30)
**Depends on**: Phase 131 (ownership records, folder-claim voiding, completion after lftp release)
**Requirements**: PRUNE-02 (completes the "never pruned" guarantee left open by Phase 131 under D-30), PRUNE-07 (regression guard), STAGE-01, STAGE-02, STAGE-03, STAGE-04, STAGE-05, STAGE-06 (set at discuss-phase 2026-11-30; decisions D-31..D-54 in 131.1-CONTEXT.md)
**Success Criteria** (owner-scoped 2026-11-30; refined at /bm:discuss-phase 131.1, criteria 8–9 added):

  1. A file placed by hand or by another tool in the downloads folder, at any time (before, during or after a transfer, while SeedSyncarr is stopped, or into a release folder SeedSyncarr has claimed), is never recorded as transferred and never pruned
  2. Interrupted transfers: a transfer stopped, failed or killed mid-way resumes from staging (no re-download of finished data where lftp can resume) and nothing partial is published into the downloads folder
  3. Restarts: ownership and staging state survive a restart or crash at any point, including mid-publication; a half-published release is either completed or left unowned, never recorded from unverified files
  4. Destination collisions: when a file already exists at the destination name, SeedSyncarr never overwrites it and never records it; the collision is logged and the release is left for the owner
  5. Ownership persistence during publication: a file's ownership is recorded durably as part of moving it into place, so no window exists in which a published file is unrecorded-but-claimed or recorded-but-not-SeedSyncarr's
  6. Regression guard (PRUNE-07): normal, resumed and extracted releases are still pruned after import and the safety delay; Sonarr/Radarr still import from the downloads folder
  7. SECURITY.md residual 1 open issue is closed and the text says what the code does, no more
  8. Held items (STAGE-05): staged data that cannot be published shows as one Held state with a plain-language reason and its size; "Delete staged copy" removes only that staged data and never touches an existing item in the downloads folder
  9. Upgrade (STAGE-06): partial downloads left in the downloads folder from before the upgrade are never adopted, resumed or deleted and show as collisions; the draft release notes and the upgrade log advise finishing transfers before upgrading

**Plans:** 53/53 plans executed

Plans:
**Wave 1**

- [x] 131.1-01-PLAN.md — A move that cannot replace anything and its support check; staging folders trusted only as app-owned 0700 directories reached by descriptor from the downloads folder; a link-refusing reading of a staged release's files in which any unexpected file is a refusal; the staging folder name
- [x] 131.1-02-PLAN.md — Ownership records carry the staging phase, the identities captured before the move and a held reason, validated on load and write; records with staged data are never evicted; the state file can be saved with a required folder sync
- [x] 131.1-03-PLAN.md — Held state with its reason and staged size in the model and its serialization, plus whether a staged partial was stopped by the user and whether a staged copy exists at all; safe-publication flag on the server status; the two new command action names
- [x] 131.1-04-PLAN.md — Each lftp job gets its own target folder (required), with the same escaping as the remote name; every existing test call moved to the new form
- [x] 131.1-06-PLAN.md — Web UI: Held status, eligibility flags (from whether a staged copy exists, not from its measured size), every new string (owner's wording verbatim) and the Held row with its reason shown inline; a restart-interrupted partial shows Pending, a user-stopped one Failed

**Wave 2** *(blocked on Wave 1 completion)*

- [x] 131.1-05-PLAN.md — Staging folder hidden from the downloads scan; staged sizes reported through their own scanner; running transfers followed inside staging
- [x] 131.1-07-PLAN.md — Ownership staging vocabulary: per-transfer staging folder (0700, verified by descriptor) derived from the record id, destination-collision test, publication record transitions with confirm and reopen, held and unverified states, three-valued safe-publication status, a strict save for publication
- [x] 131.1-08-PLAN.md — Model builder takes staged data as its own input: Held rows, progress from staging, never Downloaded from staged bytes; an unverified copy is Held at every size; a staging record never borrows a downloads copy
- [x] 131.1-09-PLAN.md — Deleting a staged copy by record id only, under a root reservation; a same-named item in the downloads folder is out of reach
- [x] 131.1-10-PLAN.md — Web UI: "Delete staged copy" and "Dismiss notice" in the bulk bar, confirmation dialog, Held sub-filter, collision and paused-transfer toasts
- [x] 131.1-11-PLAN.md — Web UI: header notice when safe moves are unavailable; Held label and new actions at the e2e label sites

**Wave 3** *(blocked on Wave 2 completion)*

- [x] 131.1-12-PLAN.md — Publication: verify the staging folders, validate the staged release against the seedbox, save its file identities durably, move it with one no-replace move, sync both folders, re-read it, mark complete; "published" only after the synced move and the durable completing save; every failure keeps the staged data or leaves the copy unowned
- [x] 131.1-13-PLAN.md — "Delete staged copy" (only with a fresh idle answer from lftp) and "Dismiss notice" commands with server-side guards decided from the ownership record; Delete Local and Extract refused for staged-only data and for unverified copies; new transfers refused while safe moves are unavailable

**Wave 4** *(blocked on Wave 3 completion)*

- [x] 131.1-14-PLAN.md — Crash recovery at startup and during a run for every combination of a lost state file and a lost move (a half-published release is completed only on an exact identity match and a durable save, a release still in staging is moved again, anything else is left unowned with a notice); records with staged data survive idle checks; a just-published record is not retired before a downloads scan lists it; nothing staged is deleted at startup

**Wave 5** *(blocked on Wave 4 completion)*

- [x] 131.1-15-PLAN.md — Model pipeline feeds staged data by ownership record and publishes; stale snapshots expire; an import notice never counts a staged item as downloaded; controller runs the support check and recovery before any command and never assumes support; the durable save wired from the application; staging advice line in the upgrade log

**Wave 6** *(blocked on Wave 5 completion)*

- [x] 131.1-16-PLAN.md — The switch: every transfer starts in its own private staging folder, only after a passed safe-move check; an existing item at the destination refuses the transfer; pre-upgrade partials are collisions and stay untouched; the old downloads-folder completion and startup voiding removed in the same step

**Wave 7** *(blocked on Wave 6 completion)*

- [x] 131.1-17-PLAN.md — Shared test fixtures and every other test module that builds a controller or queues migrated to staging (inventory of every site); nothing parked
- [x] 131.1-22-PLAN.md — SECURITY.md residual 1 rewritten to what the code does and the owner-accepted remainder (D-53); the app-user trust boundary as its own note (D-54); residual 2 kept separate; README, configuration reference and draft 1.8.2 release notes (finish transfers before upgrading; behaviour changes)

**Wave 8** *(blocked on Wave 7 completion)*

- [x] 131.1-18-PLAN.md — Remaining downloads-folder-era ownership tests parked under a ledger with a baseline of every test id and one row per parked test; full suite green again

**Wave 9** *(blocked on Wave 8 completion)*

- [x] 131.1-19-PLAN.md — Ownership unit tests restated for staging (no skips left; every ledger row of the module closed)
- [x] 131.1-20-PLAN.md — Controller-level ownership scenarios restated for staging (no skips left); the owner's named regression tests: hand-placed files before, during, after a transfer and while stopped are never recorded or pruned

**Wave 10** *(blocked on Wave 9 completion)*

- [x] 131.1-21-PLAN.md — Auto-delete gate scenarios restated for staging (no skips left); normal, resumed and extracted releases still pruned, with the real model builder

**Wave 11** *(blocked on Wave 10 completion)*

- [x] 131.1-23-PLAN.md — Leftover downloads-folder helper code removed; full suite green on the merged result; skip ledger closed row by row and checked against the baseline of test ids

**Wave 12** *(blocked on Wave 11 completion)*

- [x] 131.1-24-PLAN.md — Phase gate: no skipped tests, all suites, lint and coverage, checks that each safety test fails without its fix, real-lftp tests on Linux, validation map and decision coverage (D-31 to D-54)

**Wave 13** *(gap closure; blocked on Wave 12 completion)*

- [x] 131.1-25-PLAN.md — A missing staging folder means "unknown, keep everything": staged, Held and publishing records survive an empty-but-present downloads folder at startup, across idle checks and through publication attempts; the empty-listing rule (D-21) reaches the idle rule (verification gap, criterion 3, blocking; first part)
- [x] 131.1-26-PLAN.md — Staged scanner: a staging folder that vanishes or cannot be read is skipped and reported instead of stopping the service (review WR-03)
- [x] 131.1-27-PLAN.md — A refused queue says why: the "move or delete it" message only for a real collision, "try again in a moment" for a release that is being published or is busy, and its own message when the staging folder is unavailable (review WR-05; UI side of owner decision D-55)

**Wave 14** *(gap closure; blocked on Wave 13 completion)*

- [x] 131.1-29-PLAN.md — No transfers while the staging folder is missing and transfers are recorded in it (owner decision D-55): manual queue refused, the safe-move check postponed, and no code path creates the staging folder while transfers are recorded in it, also when the share goes away between two steps; a new staging folder is synced to disk before the first record is saved (verification gap, criterion 3, blocking; second part)

**Wave 15** *(gap closure; blocked on Wave 14 completion)*

- [x] 131.1-30-PLAN.md — The automatic queue pauses with one log line while the staging folder is unavailable and resumes by itself within its normal retry wait (owner decision D-55); controller-level proof with a real auto-queue, the real Delete staged copy command and an interrupted safe-move check (verification gap, criterion 3, blocking; third part)

**Wave 16** *(gap closure; blocked on Wave 15 completion)*

- [x] 131.1-28-PLAN.md — Gap-closure gate: all suites on the merged result, checks that each fix is needed by its tests, SECURITY.md residuals 4 and 6 and the user documentation read again against the fixed code, the remaining limits written outside the accepted cases, validation map

**Wave 17** *(gap closure; blocked on Wave 16 completion)*

- [x] 131.1-31-PLAN.md — Review warning WR-01 (owner ruling 2026-12-01): the automatic queue waits for a fresh staged scan before it queues a transfer recorded in staging, a missing staging folder is a failed staged scan and a staging folder that cannot be read is reported as unread, so a finished release waiting to be moved is not queued again after an outage, a restart or the end of its job

**Wave 18** *(gap closure; blocked on Wave 17 completion)*

- [x] 131.1-32-PLAN.md — Gate for plan 131.1-31: mutation checks M26 to M38 that show each test of the WR-01 fix is needed, the full local suite and ruff on its result, the validation record, and UAT items 2 and 3

**Wave 19** *(gap closure; blocked on Wave 18 completion)*

- [x] 131.1-33-PLAN.md — Review warning WR-01, the path found at re-verification 2026-12-01: a staging folder that is gone or replaced when the scanner checks it during a staged scan is a failed scan, not a list of deleted folders, so a finished release waiting to be moved stays Syncing and is not queued again when the share is back. Not closed, accepted by the owner for 1.8.2 (D-57; full closure is backlog 999.11): a folder that is away and back as the same directory while one release is listed

**Wave 20** *(gap closure; blocked on Wave 19 completion)*

- [x] 131.1-34-PLAN.md — Gate for plan 131.1-33: mutation checks M39 to M47 that show each test of the fix is needed, the full local suite and ruff on its result, the validation record, and the note on UAT item 3 (what is closed, and the limit that is still open)

**Wave 21** *(gap closure, owner decisions D-58 to D-62; blocked on Wave 20 completion)*

- [x] 131.1-35-PLAN.md — D-58, first part: an ownership record can keep a passed post-transfer check (a fixed-size fingerprint of the staged files, saved with the record, read back after a restart, dropped when the record is published or ends); nothing uses it yet
- [x] 131.1-37-PLAN.md — D-59 (first review SA-02): the staged scan and the scan of running transfers in staging never follow symbolic links, also for sizes; the shared scanner's default, the downloads-folder scan and the seedbox scan are unchanged

**Wave 22** *(gap closure; blocked on Wave 21 completion)*

- [x] 131.1-36-PLAN.md — D-58, second part (first review SA-01): a release that matched a fresh seedbox listing is still moved when its seedbox copy is gone, only while its staged files are exactly the checked ones and with the same durable save and no-replace move; a release that was never checked is held as before; a later listing that shows less keeps the check, one that shows more (or has more entries than can be verified) removes it for good, and the release then goes back to waiting and is resumed, a Held reason that no longer applies being cleared (D-63, D-67); the check is saved durably with retry, and a removal that could not be saved at all followed by a restart is accepted as documented behaviour (D-68)

**Wave 23** *(gap closure; blocked on Wave 22 completion)*

- [x] 131.1-38-PLAN.md — D-61 and D-60: a plain-language warning when the staging folder changes identity during a scan; deployment note on stable file identities (CIFS with noserverino, some FUSE filesystems); SECURITY.md, configuration notes and draft release notes brought in line with D-58 and D-59, with D-63, D-64, D-67 and the behaviour accepted under D-68; the Held label reworded (D-65); SA-04 recorded as accepted

**Wave 24** *(gap closure; blocked on Wave 23 completion)*

- [x] 131.1-39-PLAN.md — Gate for plans 131.1-35 to 131.1-38: mutation checks M48 to M85, the full local suite and ruff on their result, the validation record, UAT items 8 and 9 and a new item for the gap-fix CI run (D-62)

**Wave 25** *(gap closure, review WR-01 of 2026-12-06; blocked on Wave 24 completion)*

- [x] 131.1-40-PLAN.md — Review WR-01: a staged release whose root is a link, or a file where a folder is expected, no longer stops the model build while an lftp job is listed and the seedbox does not list it; the staged entry is compared with the seedbox listing, else the lftp job type, else the record's own type; no Held reason and no publisher code changed

**Wave 26** *(gap closure; blocked on Wave 25 completion)*

- [x] 131.1-41-PLAN.md — Gate for plan 131.1-40: mutation checks M86 to M91, the full local suite and ruff on its result, the validation record, and UAT item 10 naming the head the Linux PR CI run must cover

**Wave 27** *(gap closure, owner rulings of 2026-12-07; blocked on Wave 26 completion)*

- [x] 131.1-42-PLAN.md — UAT item 11 (review WR-02, IN-02): a checked release whose staged copy changed or holds a link, and whose seedbox copy is gone, is Held as "Staged copy didn't match the seedbox"; "Removed from seedbox before it could be checked" stays for releases with no valid check on record; SECURITY.md, configuration notes and release notes updated

**Wave 28** *(gap closure; blocked on Wave 27 completion)*

- [x] 131.1-43-PLAN.md — A manual Queue refused while the Sonarr or Radarr queue is still being read (for example right after a start) says so and to try again, not "Sonarr unavailable", and carries a fixed code for the dashboard (D-70); a real outage keeps its wording and carries none

**Wave 29** *(gap closure; blocked on Wave 28 completion)*

- [x] 131.1-44-PLAN.md — Pause hint: the status stream reports when new transfers are paused for a missing staging folder (D-55) and the dashboard shows a notice at the top of the page while it lasts

**Wave 30** *(gap closure; blocked on Wave 29 completion)*

- [x] 131.1-45-PLAN.md — Size rounding: sizes and speeds in dashboard rows and the speed card use three significant digits (13.3 GB, not 10 GB; D-71); storage cards and the size formatter unchanged; e2e expected sizes updated

**Wave 31** *(gap closure; blocked on Wave 30 completion)*

- [x] 131.1-46-PLAN.md — Dashboard: the "Release unverified transfer" question says when the Sonarr or Radarr queue is still being read and to try again, and still offers Release (D-70); an outage keeps today's question

**Wave 32** *(gap closure; blocked on Wave 31 completion)*

- [x] 131.1-47-PLAN.md — Gate for plans 131.1-42 to 131.1-46: mutation checks M93 to M114, the suites on their result, the validation record, and UAT items for the Linux PR CI run at the new head, a look at the dashboard changes, and the header version at the release step (no code change)

**Wave 33** *(gap closure; blocked on Wave 32 completion)*

- [x] 131.1-48-PLAN.md — A checked release held by the two-scan gone path as "Staged copy didn't match the seedbox" leaves Held when the seedbox lists it again (D-72, UAT 17, review WR-01); a mismatch hold keeps its reason (D-69)

**Wave 34** *(gap closure; blocked on Wave 33 completion)*

- [x] 131.1-49-PLAN.md — Gate for plan 131.1-48: mutation checks M115 to M121, the suites on the result, the validation record, and the fix note on UAT item 17

**Wave 35** *(gap closure; blocked on Wave 34 completion)*

- [x] 131.1-50-PLAN.md — A safe-move check postponed while the staging folder was missing runs again by itself once the folder is back, so the red "can't safely move" notice clears without a Queue (D-75, UAT 15); the 30-second spacing, D-50 and D-55 are kept

**Wave 36** *(gap closure; blocked on Wave 35 completion)*

- [x] 131.1-51-PLAN.md — Gate for plan 131.1-50: mutation checks M122 to M132, the suites on the result, the validation record; the configuration notes, release notes and UI contract say the pause notice is in the Notifications menu (D-74); UAT items for the Linux PR CI run at the new head and a look at the red notice

**Wave 37** *(gap closure; blocked on Wave 36 completion)*

- [x] 131.1-52-PLAN.md — The startup log line for a downloads folder that is missing or not a folder says the safe-move check was not run and when one is run, in place of "postponed until the folder is available" (D-76 as amended, review SA-01: the cycle fix is withdrawn, no behaviour change); a test that pins the line and that nothing is owed; a test for an owed check with a downloads folder that cannot be opened (review IN-01, existing behaviour of plan 131.1-50)

**Wave 38** *(gap closure; blocked on Wave 37 completion)*

- [x] 131.1-53-PLAN.md — Gate for plan 131.1-52: mutation checks M133 to M137, the suites on the result, the validation record with the withdrawal of the cycle fix, the D-76 ruling as amended in the UAT file, and UAT item 19 extended to the head with plans 131.1-50 to 131.1-53

### Phase 132: Arr-Compatible Webhook Authentication

**Goal**: The user can secure import webhooks with credentials entered in Sonarr's and Radarr's own webhook connection settings, while existing body-HMAC setups keep working unchanged
**Depends on**: Phase 131 (owner-mandated order: pruning first; no known code dependency)
**Requirements**: HOOK-06, HOOK-07, HOOK-08, HOOK-09, HOOK-10
**Success Criteria** (what must be TRUE):

  1. With credentials entered in Sonarr's and Radarr's own webhook connection settings and no body signature, an import webhook is accepted and processed
  2. Existing `X-Webhook-Signature` body-HMAC setups work unchanged. When authentication is required, either supported method on its own satisfies it (a valid HMAC signature, or valid credentials Sonarr/Radarr can send); Sonarr and Radarr never also need a signature they cannot send
  3. When authentication is required, a webhook that passes neither method is rejected. Credentials are compared in constant time, and the new credential is handled like the other secrets: redacted in config responses, encryptable at rest, never logged or echoed
  4. A rejected webhook writes a clear, secret-free reason to the app log (missing credentials, wrong credentials, or authentication required but not configured), and Sonarr's and Radarr's webhook Test button shows a failure
  5. Settings and the docs (README, SECURITY.md, `docs/CONFIGURATION.md`) tell the user exactly what to enter in Sonarr and Radarr, and now recommend enabling webhook authentication for them

**Plans**: TBD
**UI hint**: yes

### Phase 133: Startup Failure Visibility

**Goal**: A web server that cannot start is reported in the app log with an actionable message, and the app stops in an orderly way instead of syncing with nothing to explain the missing UI
**Depends on**: Phase 132 (owner-mandated order; no known code dependency on Phases 131–132)
**Requirements**: WEB-03, WEB-04
**Success Criteria** (what must be TRUE):

  1. With the web port already taken (for example 8800 in use), the app log itself, not only container stderr, records a clear "web server could not start" error naming the port and the likely cause (test with a pre-bound port fails before the fix, passes after)
  2. After that failure the app shuts down through its existing shutdown/restart path, with no new mechanism: the other components stop cleanly and it does not keep syncing with an unreachable UI
  3. A normal start, stop and in-app restart behave as before: no startup-failure error is logged when the server starts successfully (regression guard)

**Plans**: TBD

### Phase 134: Release 1.8.2

**Goal**: 1.8.2 passes its release gate on the exact release image digest and is running on NAS production, pinned to that digest
**Depends on**: Phases 131, 131.1, 132, 133 (all milestone work complete; Phase 131.1 staging-based ownership is a 1.8.2 release blocker, owner decision D-30)
**Requirements**: REL-09, REL-10
**Success Criteria** (what must be TRUE):

  1. Before the tag, open Dependabot alerts and PRs get the routine release triage with the owner in plain terms, and that triage does not widen the milestone into unrelated fixes. The version stays 1.8.2 unless a fix must break compatibility, in which case it becomes 1.9.0
  2. On the sandbox, against the exact release image digest: hand-placed files survive a legitimate import webhook and a forged one (rejected when authentication is enabled; not pruned when it is disabled), and an item SeedSyncarr transferred is still pruned after import
  3. On the same digest: webhook authentication works end to end with real Sonarr and real Radarr, and a port-in-use startup failure appears in the app log and the app shuts down in an orderly way
  4. 1.8.2 is published to GHCR, GitHub and PyPI, with release notes that include the upgrade notice (pre-upgrade files need a one-time manual cleanup, and why)
  5. (Release gate carried from Phase 131 gap closure, owner decision D-27) On the NAS sandbox, against the release image: a large single-file transfer that lftp splits into segments is stopped, resumed and completed; afterwards no `name.lftp` or `name.lftp.lftp-pget-status` file remains next to it, the item is logged as verified complete, and it is pruned after import. If lftp leaves a status file, large single-file downloads would never be auto-pruned, so this blocks the 1.8.2 tag. Also (owner 2026-11-30, D-28): a folder transfer stopped before lftp writes anything leaves only empty folders and empty `.lftp` / `.lftp-pget-status` files, and the claim is then dropped (logged), so a file copied into that folder afterwards is not pruned; this too blocks the 1.8.2 tag
  6. NAS production is deployed using the **exact smoke-tested image digest** (pinned `:1.8.2@sha256:…`), followed by a successful post-deploy scan and owner confirmation

**Plans**: TBD

#### Progress

| Phase | Plans Complete | Status | Completed |
|-------|----------------|--------|-----------|
| 131. Prune Only Transferred Files | 19/21 | Verifying (human_needed) | - |
| 132. Arr-Compatible Webhook Authentication | 0/TBD | Not started | - |
| 133. Startup Failure Visibility | 0/TBD | Not started | - |
| 134. Release 1.8.2 | 0/TBD | Not started | - |

**Done when:** all four success-criteria sets are verified, targeted regressions and required repository gates pass, the release gate passes on the exact image digest (hand-placed files survive legitimate and forged import webhooks, a transferred item is still pruned, authentication works with real Sonarr and Radarr, a startup failure appears in the app log), and 1.8.2 is deployed to NAS production. Boundaries: no automatic cleanup of pre-upgrade files, no removal of body-HMAC verification, no running without a UI after a web-server startup failure, no cleanup-backlog or conditional-milestone work.

## Backlog

Items marked Narrow fed the v1.8.1 milestone (promoted into phases 127–129, shipped in 1.8.1); 999.9, 999.8 and 999.10 feed the active v1.8.2 milestone (promoted into Phases 131, 132 and 133); Deferred items remain conditional candidates, not promised fixes or additional phases. Promote a fix only for a demonstrated gap, recording the evidence, smallest scope and finish line. A reproduced data-loss risk or measured resource problem may change the priority order.

### Deferred: Scanner buffering (first investigation candidate)

the result queue is unbounded and the consumer drains to the latest result. Use a representative scan workload with a deliberately stalled consumer to measure queue/resource growth and recovery. Stop when the need for a bound is established or unsupported. Any fix must retain successful-scan evidence, completion/deletion safety and clean shutdown; do not blindly discard observations.

### Deferred: Residual import/restart recovery

compare current behavior and regression evidence with a specific unmatched-event or restart failure scenario. Early episode credit, pending-notice revalidation and restart arm-on-commit already shipped in Phase 119. Stop with a reproducible remaining gap or a documented no-fix conclusion; do not rebuild delivered safeguards.

### Deferred: Memory diagnostics

add only the measurements needed to resolve the buffering investigation, distinguishing current, child-process and peak usage where relevant. Stop once the resource question is answered. No standalone monitoring or diagnostics project.

### Deferred: UI and webhook efficiency

measure realistic update/idle workloads before proposing optimization. Initial model delivery already uses one snapshot; examine remaining per-update serialization and repeated lookup construction. Stop with a baseline and worthwhile target, or defer. Preserve pending-notice revalidation and correctness; no speculative caching or rendering rewrite.

### Deferred: Extract-staging max-deferrals config key

Add an `autodelete.max_deferrals` config key (default 24; 0 restores the pre-1.7.3 one-shot behavior) so the auto-delete re-arm cap is configurable instead of a fixed constant. Source: `.planning/debug/extract-staging-autodel-rearm.md` item D.

### Deferred: Extract-staging helper module split

Move the five staging helpers out of `dispatch.py` into a dedicated `controller/extract/staging.py`, and move `_AUTO_DELETE_DEFER_REASONS` next to the reason codes in `auto_delete_manager.py`. Cohesion only, no behavior change. Source: `.planning/debug/extract-staging-autodel-rearm.md` item E.

### Deferred: Extract-staging log sanitization

Apply `sanitize_log_value` to archive-derived paths in the new dispatch log lines (publish, discard, warn-unpublished). Security LOW, CWE-117. Source: `.planning/debug/extract-staging-autodel-rearm.md` item F.

### Deferred: Extract-staging test gaps

Add tests for the three cleanup OSError handlers, a lock-order recorder across a re-arm cycle, and the dispatch loop stop path. Source: `.planning/debug/extract-staging-autodel-rearm.md` item G.

### Narrow: Arr API key normalization (Phase 122 review WR-04)

**Disposition (2026-11-18):** Selected for the corrective milestone; promoted into Phase 128 (v1.8.1) on 2026-11-18 at roadmap creation. Retained here for provenance only; plan and track implementation in Phase 128, not as a separate backlog phase.

Test Connection strips and validates the Arr API key before testing (122-14), but the saved key is never normalized and `controller/arr_queue.py` sends it as stored. A key pasted with a stray space or newline passes Test Connection while every real queue check fails, so completions stay held as "Sonarr unavailable" (fail-safe; no wrong deletes, but a false all-clear from the diagnostic). Fix: normalize on save and in `arr_queue.py` so already-saved keys keep working. Owner chose backlog 2026-10-25. Source: `.planning/phases/122-safety-acceptance-and-logging-fixes/122-REVIEW.md` WR-04.

### Deferred: Post-transfer notice window edge cases (Phase 122 review IN-04, IN-05)

Fail-safe edge cases of the 120 s post-transfer grace window (122-13): a STOP handled in the same cycle that records "last seen transferring" can let a brand-new notice be credited for up to 120 s (credit only, never deletes by itself) (IN-04); a root the local scanner hasn't seen yet is logged as "local copy gone", and a local scan slower than 120 s loses the notice even when the transfer finished normally (no credit, no deletion; brings back the missed-import symptom 122-10 fixed) (IN-05). Owner chose backlog 2026-10-25. Source: `.planning/phases/122-safety-acceptance-and-logging-fixes/122-REVIEW.md` IN-04, IN-05.

### Deferred: Modern RAR volume coalescing (found in Phase 122-07)

`ExtractDispatch.__coalesce_extractions` (`src/python/controller/extract/dispatch.py`) only filters legacy `.rNN` continuation volumes, so a RAR 5+ archive named `.partN.rar` runs one redundant extraction-and-publish pass per volume. Output is still complete and correct (staging-then-publish holds), so this is efficiency, not safety. Source: `.planning/phases/122-safety-acceptance-and-logging-fixes/deferred-items.md` second section. Still deferred. Promote only if `.partN.rar` archives recur in the actual workload; measure redundant passes and validate one complete extraction per archive set. Not a lifecycle issue.

### 999.5: Move Sonarr integration to API v5

**Scope:** Sonarr 5 lists the v3 API as deprecated (still served as of 5.0.0.2701). Move SeedSyncarr's two Sonarr API calls (`system/status` connection test, `queue/details` completion evidence; the webhook payload is version-independent) to `/api/v5` when Sonarr 4 support can be dropped, or with version detection that keeps v3 for Sonarr 4. Note the v5 queue model differences: one tracked item can cover multiple episodes (`episodeIds`/`episodes` lists), `timeLeft` casing, and `includeSubresources`. Activate when Sonarr announces v3 removal, Sonarr 5 goes stable and prod upgrades, or v1.7.7 finds a v3 gap. Radarr unaffected. Not a Reliability gate.

### Narrow: WebAppJob cleanup per-step isolation (Phase 123 PR #137 review)

**Disposition (2026-11-18):** Selected for the corrective milestone; promoted into Phase 129 (v1.8.1) on 2026-11-18 at roadmap creation. Retained here for provenance only; plan and track implementation in Phase 129, not as a separate backlog phase.

`WebAppJob.cleanup()` (`src/python/web/web_app_job.py`) does not get the per-step stop isolation Phase 123 added elsewhere: if `self.__app.stop()` raises, `self.__server.stop()` and `self.__server_thread.join()` are skipped, and `MyWSGIRefServer.stop()` can raise AttributeError while its inner server is still None (123-REVIEW IN-01 is the related thread-never-started guard). Fix: wrap each stop step in its own try/except + `logger.exception`, mirroring ScanManager/FileOperationManager/Controller. Owner chose backlog 2026-10-26. Source: `.planning/phases/123-startup-and-shutdown-lifecycle/deferred-items.md` item 7.

### Deferred: Controller runtime failures and RECOV-01 auto-restart (Phase 123 PR #137 review)

Only `ControllerJob.setup()` failures are wrapped into `ControllerError` for the RECOV-01 bounded auto-restart; a non-AppError raised later from `Controller.process()` (`ControllerJob.execute()`) still reaches the main loop as a non-AppError and ends the process. Deliberate setup-only scope (Phase 123 D-04/D-05); extending it is a product decision. Owner chose backlog 2026-10-26. Source: `deferred-items.md` item 8.

### Deferred: SIGINT-killed scanners outside the shutdown grace (Phase 123 review WR-01)

The D-01 shutdown-grace window in `ScanManager._check_process_health()` (`src/python/controller/scan_manager.py` ~line 312) recognizes only `-signal.SIGTERM` scanner deaths, although `seedsyncarr.py` handles SIGINT identically. A Ctrl-C on a foreground run or `docker run -it` can still log the false "Scanner process(es) died unexpectedly" ERROR and trigger an auto-restart. Not on this project's docker stop/restart path (always SIGTERM; clean across 17 live cycles). Fix: accept `{-SIGTERM, -SIGINT}` plus a matching test. Verifier classified minor/non-blocking and auto-parked 2026-10-27. Source: `123-REVIEW.md` WR-01, `123-VERIFICATION.md`.

### Deferred: Model-stream resync comment accuracy and test tightening (Phase 124 review WR-01/WR-02)

In `ModelStreamHandler.get_value()` (`src/python/web/handler/stream_model.py` ~lines 81-107), the dropped-count check and `get_next_event()` are two separate unlocked reads. An overflow landing between them can let one post-gap incremental event through before the *next* call resyncs. Convergence still holds, but the comment's "the first value after a drop is never a stale backlog event" overstates it. Fix: either re-check the dropped count after dequeuing and resync instead of emitting, or correct the comment (WR-01). Also: `test_resync_pending_state_is_bounded` asserts `initial_model_files` rather than resync state (WR-02, real property covered by `test_multiple_drops_coalesce_into_one_resync`), and the `_drain` loops in `test_stream_model_overflow.py` have no iteration cap, so a resync-forever regression would hang instead of fail (IN-02). Verifier classified minor/non-blocking and auto-parked 2026-10-27. Source: `124-REVIEW.md`, `124-VERIFICATION.md`.

### Phase 999.6: README documentation discoverability and accurate security defaults (BACKLOG)

**Captured:** 2026-10-26. Selected for the corrective milestone on 2026-11-18; promoted into Phase 127 (v1.8.1) on 2026-11-18 at roadmap creation. Retained here for provenance only; plan and track implementation in Phase 127, not as a separate backlog phase.
**Goal:** Make existing guides easy to find and make README security and cleanup claims match actual defaults and limitations.
**Scope:** README.md only; no application behavior changes. This is the documentation item in the corrective milestone.
**Requirements:** DOC-01, DOC-02, DOC-03, DOC-04 (Phase 127)
**Plans:** 0 plans

Acceptance criteria:

- Add a prominent Documentation section linking directly to `docs/GETTING-STARTED.md`, `docs/CONFIGURATION.md`, `SECURITY.md`, `docs/ARCHITECTURE.md`, `docs/DEVELOPMENT.md`, and `docs/TESTING.md`. Replace the installation section's website-only documentation link with repository guide links.
- Replace "Security by default" with accurate security-control wording. State that API authentication is off when `api_token` is empty, webhook verification is off when `webhook_secret` is empty, `webhook_require_secret` defaults to `False`, and encryption at rest defaults to off (stored secrets are plaintext).
- Qualify HMAC verification claims throughout the README. Replace absolute "never deletes" promises with an explanation of import confirmation, optional pruning, and the safety delay; note that pruning defaults to off.
- Explain near Quick Start that the Docker examples publish port 8800 on all host interfaces and that untrusted access needs an authenticating reverse proxy and restricted network access. Clarify that the API token does not protect the UI, which includes that token.
- Verify relative links, recheck defaults against current code and SECURITY.md at implementation time, and review the entire README for remaining unconditional claims. Documentation review only; no new application tests needed for this prose change.

**Context:** A community comment described SeedSyncArr as having "no documentation" and raised concerns after Huntarr. Existing guides are present, but discoverability and inconsistent security messaging warrant this bounded correction. The comment is motivation, not evidence of equivalent vulnerabilities.

Plans:

- [x] Defined: Phase 127 (v1.8.1), 2026-11-18. No phase or version assigned before this roadmap; see Phase 127 above for plans.

### 999.7: Speed up the CI Docker image build

**Scope:** Two small changes first: (1) build the Angular stage once on the build platform (`FROM --platform=$BUILDPLATFORM node:22-slim AS seedsyncarr_build_angular_env` in `src/docker/build/docker-image/Dockerfile`) instead of running `npm install` + the Angular build under QEMU for arm64 (its output is architecture-independent JS); (2) let the `build-docker-image` job in `.github/workflows/ci.yml` start in parallel with the unit-test/lint jobs instead of `needs:`-ing all seven, keeping the end-to-end and publish jobs gated on tests passing. Evidence (last 30 CI runs, 2026-10-27): build job 0–5 min when the registry cache hits, outliers 16/23/27 min on cache misses; Python unit tests (~5–6 min) sit on the critical path before the build starts. Further options only if needed: amd64-only PR images (NAS is x86_64; arm64 E2E already skipped on PRs; main/tags still build both), or native arm64 builds on `ubuntu-24.04-arm` plus a manifest merge. Not a Reliability gate.

### 999.8: Webhook authentication Sonarr/Radarr can send

**Disposition (2026-11-29):** Selected for v1.8.2 Pruning and Webhook Trust; promoted into Phase 132 (v1.8.2) on 2026-11-29 at roadmap creation. Retained here for provenance only; plan and track implementation in Phase 132, not as a separate backlog phase.

**Captured:** 2026-11-18 (Phase 127 research). SeedSyncarr verifies inbound import webhooks only via an HMAC-SHA256 of the request body in `X-Webhook-Signature` (`src/python/web/handler/webhook.py`). Sonarr (confirmed in `WebhookProxy.cs`, PR #7371) and Radarr (assumed same) send only fixed custom headers or basic auth and never compute a signature, so setting `webhook_secret` or `webhook_require_secret = true` rejects every import webhook (401/503) and pruning silently stops (fail-safe, nothing deleted). **Scope:** accept an authentication method the *arrs can send (e.g. a fixed shared-secret header or basic-auth credentials, constant-time compared) alongside or instead of body HMAC, then update README/SECURITY.md advice. Owner chose backlog 2026-11-18. Not in v1.8.1.

### 999.9: Prune only files SeedSyncarr transferred

**Disposition (2026-11-29):** Selected for v1.8.2 Pruning and Webhook Trust; promoted into Phase 131 (v1.8.2) on 2026-11-29 at roadmap creation. Retained here for provenance only; plan and track implementation in Phase 131, not as a separate backlog phase.

**Captured:** 2026-11-18 (Phase 127 code review WR-02 / SA-01). The README (How It Works, the Security section's forged-import sentence) and `docs/CONFIGURATION.md:169` say pruning applies only to releases SeedSyncarr itself downloaded. The code does not check that: an item is treated as downloaded when a local entry has the same name as a seedbox entry and is at least as large (`src/python/controller/model_builder.py:510-525`, `model_pipeline.py:205-227`, `controller.py:828-970`), so a copy placed in the downloads folder by hand or by another tool can be pruned after a real or forged import webhook. **Owner ruling 2026-11-18:** keep the docs' promise and make the code true (record which files SeedSyncarr transferred and prune only those), rather than weakening the wording. The README ships with this claim ahead of the code until the fix lands. Also fix the stale comment at `controller.py:31-32` (says 300 s default safety delay; actual 60 s, review SA-02). Milestone placement is the owner's call.

### 999.10: Surface web-server startup failure (port in use) to the app log

**Disposition (2026-11-29):** Selected for v1.8.2 Pruning and Webhook Trust; promoted into Phase 133 (v1.8.2) on 2026-11-29 at roadmap creation. Retained here for provenance only; plan and track implementation in Phase 133, not as a separate backlog phase.

**Captured:** 2026-11-20 (Phase 129 code review SA-02). If the web server cannot bind its port at startup (e.g. port 8800 taken by another NAS service, or the old server still holding it during a fast in-app restart), `httpserver.serve()` raises on the daemon server thread in `MyWSGIRefServer.run()` (`src/python/web/web_app_job.py`). The traceback goes to container stderr via `threading.excepthook`, not the app log, and `WebAppJob` keeps running: syncing continues but the UI is unreachable with nothing in the app log to explain it. Pre-existing (not introduced by Phase 129). **Scope:** record the startup exception in `run()` and have `WebAppJob.execute()` raise it so `Job.run` logs a clear "web server could not start" error to the app log and the existing shutdown/restart path handles it; add a test with a pre-bound port. **Owner ruling 2026-11-20:** fix as its own backlog item, not inside Phase 129; not in v1.8.1 unless the owner promotes it.

### 999.11: Read the staging folder through directory handles (close the WR-01 away-and-back race)

**Captured:** 2026-12-01 (Phase 131.1 gap planning, Codex review WR-01 tail rounds 1-2; owner decision D-57 in `131.1-CONTEXT.md`). After plans 131.1-33/34 the staged scanner detects a staging root that is gone or replaced when it checks, but a root that goes away and comes back as the same directory while one record folder is being listed is not seen: `SystemScanner` skips entries that vanish and returns a short or empty listing as good, so a finished, unpublished release can be submitted to lftp again (no data lost, record kept). **Scope:** a staged-scan traversal that opens the staging root once and walks record folders, file metadata and lftp status files relative to directory handles (`os.scandir`/`dir_fd`), treating ambiguous read failures as a failed scan; downloads-folder scanning unchanged; tests for recursive paths and status-file reads; validate on the NAS share (DSM/SMB behaviour). "Two consecutive good scans" in the auto-queue was considered and rejected as not a closure. **Owner ruling 2026-12-01:** backlog, not in 1.8.2; accepted limit for 1.8.2 is T-131.1-33-03.

### 999.12: Hold a name clash as a Held row instead of stopping the controller

**Captured:** 2026-12-07 (Phase 131.1 plan 40 review SA-01/SA-02, `131.1-40-REVIEW.md`; UAT item 13). Two rare clashes stop the controller every cycle (the app restarts itself and running transfers are interrupted) until the clash clears: (a) a seedbox listing and an lftp job that disagree on whether a release is a folder or a file, until lftp lets go of the job; (b) a same-named item of the other type in the downloads folder, until it is removed. No files are at risk; both predate the Phase 131.1 gap plans. **Scope:** mark the clashing release Held with a clear reason and keep the rest of the controller running; tests for both cases. **Owner ruling 2026-12-07:** backlog, not in 1.8.2.

### 999.13: Keep the controller running when the downloads folder is missing at start

**Captured:** 2026-12-09 (Phase 131.1 gap planning, plan check of plans 131.1-52/53; owner decision D-76 as amended in `131.1-CONTEXT.md`; review SA-01 of `131.1-50-REVIEW.md`). When SeedSyncarr starts and the downloads folder path is missing or is not a folder (for example a start before the downloads share is mounted), the first downloads-folder scan raises a non-recoverable scan error (`system/scanner.py`, `controller/scan/local_scanner.py`, `controller/scan/scanner_process.py`), `Controller.process()` passes it on and the controller stops. It is restarted automatically at most `RESTART_CAP` (3) times in a row (`seedsyncarr.py`) and then stays down with an error on the dashboard, also after the share is mounted: the user has to restart SeedSyncarr. No files are at risk; the behaviour predates Phase 131.1. **Scope:** keep the controller running while the downloads folder is missing or not a folder (treat the scan as failed for now, start no transfer, show a clear reason) and carry on by itself once the folder is there, including the safe-move check that was not run at start (the cycle fix withdrawn under D-76 belongs here); tests for a start before the folder exists and for a folder that goes away while running. **Owner ruling 2026-12-09:** backlog, not in 1.8.2; for 1.8.2 only the startup log line is corrected (plan 131.1-52).

## Following milestone: Performance and Usability (conditional)

**Activation:** Complete the corrective milestone, then demonstrate meaningful resource pressure, repeated redundant work or recurring user friction. Cancel or defer if representative evidence shows no worthwhile opportunity.

**Goal:** Remove demonstrated unnecessary work without changing transfer architecture.

1. [ ] **Bounded scanner investigation.** Measure queue growth, parent/child memory and recovery under a representative scan workload with a deliberately stalled consumer. Stop with a demonstrated need for a safe bound or a documented no-fix conclusion; preserve successful-scan and deletion evidence.
2. [ ] **Measured efficiency improvements.** Select UI/webhook changes only from realistic baseline measurements. Consider modern multipart RAR coalescing only if those archives recur in the user's workload. Agree before/after targets before implementation.

**Done when:** selected improvements meet their agreed targets and preserve correctness under relevant integration checks. Setup documentation belongs to the preceding corrective milestone. No standalone diagnostics project or speculative caching/rendering rewrite.

## Future milestone: Pipeline Visibility (conditional)

**Activation:** After the corrective milestone, validate recurring confusion about why a completed transfer awaits import or cleanup. Set its order relative to performance work from that evidence; neither follow-up is promised.

**Goal:** Help users understand import and cleanup state with a narrowly scoped dashboard improvement.

1. [ ] **Explain import and cleanup progress.** Start with existing status, import_status and hold_reason data. Confirm deletion/restart semantics before adding a minimal field if needed. Done when a walkthrough can explain a held transfer, a completed transfer awaiting import and an imported file awaiting cleanup without guessing from logs.

**Boundaries:** The UI already displays Waiting and a hold reason. Do not rebuild that safeguard. Settings restructuring, phone/iPhone Duo layouts, onboarding, release-name parsing and global visual changes stay deferred. The [original UI Redesign brief](backlog/UI-REDESIGN.md) preserves those ideas, not an approved delivery scope.

## Review evidence and reconciled items

The 2026-11-18 prioritization used current local code and the recorded October 28 release acceptance. GitHub access failed; present-day remote issues, advisory status and production health were not reverified. No full test suite was run for this planning review.

- Extraction symlink filtering already exists in `ExtractDispatch.__strip_symlinks`, called before publication, with a regression test. Remove this stale proposed fix from active consideration.
- Phase 126 records braces/karma item 999.4 as **no fix needed** (`braces@3.0.3`). This is historical release evidence, not a claim about today's advisory database.
- Original entries, evidence and reopening conditions are retained in [the reconciliation archive](backlog/archive/2026-11-18/README.md).

## Operator follow-ups (not development milestones)

- [ ] Rotate the production `api_token` (optional, per the 1.8.0 release-note disclosure; Phase 121 pending item).
- [ ] Confirm credential rotation from the 1.7.6 checklist is complete.
- [x] Confirm one-time Done-group cleanup is complete. Owner confirmed 2026-10-23 (Phase 122-09, verbatim "All confirmed"); `done-group-no-auto-delete.md` and `extract-staging-autodel-rearm.md` both resolved and moved to `.planning/debug/resolved/`.
- [ ] Rotate the sandbox `sonarr-v5` Sonarr API key (exposed once in a Phase 122 research-session tool transcript, never written to a repo file; test Sonarr only, not production). Owner declined rotation during 122-08, verbatim "I'll replace it myself later" (`owner-later`).

## Completed releases

- **1.8.1:** Configuration and Shutdown Correctness, Phases 127–130; deployed to NAS production 2026-11-29 by digest. [Archived roadmap](milestones/v1.8.1-ROADMAP.md).
- **1.8.0:** Reliability, Phases 121–126; deployed to NAS production 2026-10-28 by digest. [Archived roadmap](milestones/v1.8.0-ROADMAP.md).
- **1.7.4:** safety patch, Phases 116–118. [Archived roadmap](milestones/v1.7.4-ROADMAP.md).
- **v1.7.7 (no release):** Sonarr 5.0.0.2701 compatibility verified on the sandbox and pinned in CI, Phase 120. [Archived roadmap](milestones/v1.7.7-ROADMAP.md).
- **1.7.5 / 1.7.6:** safety release and startup-secret fix, Phases 119/119.1. Records show 1.7.6 deployed to the NAS on 2026-10-15. [Archived audit](milestones/v1.7.5-MILESTONE-AUDIT.md). The browser checks passed 2026-10-18; the extraction/import checks are Phase 122 (SAFE-01).

## Planning boundaries

Retain LFTP and the existing architecture. Keep changes small and supported by demonstrated behavior. No blanket phase-directory cleanup. Routine dependency/test cleanup is tracked in [maintenance](backlog/MAINTENANCE.md), not as its own milestone.

[Earlier roadmap and closed decisions](backlog/archive/2026-10-18/README.md) are preserved outside this active work list.
