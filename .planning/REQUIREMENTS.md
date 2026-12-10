# Requirements: SeedSyncarr

**Defined:** 2026-11-29
**Core Value:** Reliable file sync from seedbox to local with automated media library integration

## v1.8.2 Requirements

Milestone v1.8.2 Pruning and Webhook Trust. Order of work: pruning, then webhook authentication, then startup-failure logging, then release. Each requirement maps to one roadmap phase.

### Pruning Eligibility (backlog 999.9)

- [x] **PRUNE-01**: When SeedSyncarr finishes transferring an item, it keeps a durable record of that transfer, and the record survives restarts.
- [ ] **PRUNE-02**: An item is pruned only when it has that transfer record. A local file whose name and size match a seedbox item, but which was placed by hand or by another tool, is never pruned, even after a legitimate import webhook.
- [x] **PRUNE-03**: Every deletion requires both independent transfer provenance (PRUNE-01) and a matching import. An import webhook alone never authorizes deletion. When webhook authentication is enabled, a forged webhook (one that fails authentication) is rejected before it is processed. When authentication is disabled, the app cannot reliably tell a forged webhook from a real one, so the transfer-record requirement is what protects files.
- [x] **PRUNE-04**: After the upgrade, the legacy name/size "downloaded" list never grants pruning eligibility. Items already in the downloads folder before the upgrade are left untouched.
- [ ] **PRUNE-05**: The upgrade explains the change. The release notes, and an app-log message at first startup after the upgrade, say that pre-upgrade files need a one-time manual cleanup and why.
- [x] **PRUNE-06**: When an imported item is not pruned because it has no transfer record, the app log says so with that reason, so a skipped cleanup is never silent.
- [x] **PRUNE-07**: Items SeedSyncarr transferred after the upgrade are still pruned as before, after import confirmation and the safety delay, with pruning enabled. This is a regression guard.

### Staging-based Transfer Ownership (Phase 131.1, owner decisions D-29/D-30; IDs set at discuss-phase 2026-11-30)

- [ ] **STAGE-01**: Every transfer writes only into its own private staging folder. A release reaches the downloads folder only through one atomic move of the release folder or single file, which never copies, overwrites or merges.
- [ ] **STAGE-02**: A transfer that is stopped, fails or is killed resumes from staging where lftp can resume, and nothing partial is ever published into the downloads folder.
- [ ] **STAGE-03**: Ownership and staging state survive a restart or crash at any point, including mid-publication. A published file's identity is recorded durably as part of publication, so a half-published release is either completed or left unowned, never recorded from unverified files.
- [ ] **STAGE-04**: A same-named item already in the downloads folder, or one that appears mid-transfer, is never replaced or merged into. The release is held and the collision reported. Once the existing item is gone, the held copy is published automatically after re-checks.
- [x] **STAGE-05**: Staged data that cannot be published shows in the UI as one Held state with a plain-language reason and its size, and can be removed with "Delete staged copy", which touches only that staged data.
- [ ] **STAGE-06**: Partial downloads left in the downloads folder from before the upgrade are left untouched and treated as collisions. The release notes and the upgrade log advise finishing active transfers before upgrading and explain how to handle partials left behind.

### Webhook Authentication (backlog 999.8)

- [ ] **HOOK-06**: The user can secure import webhooks with credentials entered in Sonarr's and Radarr's own webhook connection settings, without a body signature.
- [ ] **HOOK-07**: Existing body-HMAC (`X-Webhook-Signature`) verification keeps working unchanged for existing setups. When authentication is required, either supported method on its own satisfies it: a valid HMAC signature, or valid *arr-sendable credentials. Sonarr and Radarr never also need a signature they cannot send.
- [ ] **HOOK-08**: When webhook authentication is required, a webhook that passes neither supported method is rejected. Credentials are compared in constant time. The new credential is treated like the other secrets: it is redacted in config responses, can be encrypted at rest, and is never logged or echoed.
- [ ] **HOOK-09**: A rejected webhook writes a clear, secret-free reason to the app log (missing credentials, wrong credentials, or authentication required but not configured). Sonarr's and Radarr's webhook Test button shows a failure.
- [ ] **HOOK-10**: Settings and the docs (README, SECURITY.md, docs/CONFIGURATION.md) tell the user exactly what to enter in Sonarr and Radarr, and now recommend enabling webhook authentication for the *arrs.

### Startup Failure Visibility (backlog 999.10)

- [ ] **WEB-03**: If the web server cannot start, for example because port 8800 is already in use, the app log records a clear "web server could not start" error naming the port and the likely cause.
- [ ] **WEB-04**: After a web-server startup failure, the app shuts down in an orderly way through its existing shutdown/restart path: the other components stop cleanly, and it does not keep syncing with an unreachable UI.

### Release (1.8.2)

- [ ] **REL-09**: The release gate passes on the sandbox against the exact release image digest, showing all of the following:
  - Hand-placed files survive a legitimate import webhook.
  - Hand-placed files survive a forged import webhook.
  - An item SeedSyncarr transferred is still pruned after import.
  - Webhook authentication works end to end with real Sonarr and real Radarr.
  - A port-in-use startup failure appears in the app log and the app shuts down in an orderly way.
- [ ] **REL-10**: 1.8.2 is published to GHCR, GitHub and PyPI, with release notes that include the upgrade notice, and NAS production is deployed by that digest with a successful post-deploy scan. Before the tag, open Dependabot alerts get the routine release triage with the owner; that triage does not widen this milestone into unrelated fixes. The version stays 1.8.2 unless a fix must break compatibility, in which case it becomes 1.9.0.

## Future Requirements

None committed. These stay in the ROADMAP Backlog or as conditional milestones:

- Cleanup backlog: the SIGINT shutdown grace, model-stream resync comment and tests, the extract-staging items (max-deferrals config key, helper module split, log sanitization, test gaps), and 999.7 (CI Docker build speedup).
- The conditional milestones: Performance and Usability, and Pipeline Visibility.
- 999.5: Sonarr API v5.

## Out of Scope

| Feature | Reason |
|---------|--------|
| Trusting the legacy downloaded list for pruning | Owner ruling 2026-11-29 (strict): the list was built from name/size matching and is not proof of a transfer |
| Automatic cleanup of pre-upgrade files | Follows from the strict rule. The user cleans them up by hand once, guided by the upgrade notice |
| Removing body-HMAC verification | Backward compatibility; existing setups keep working |
| Keeping the app running without a UI after a web-server startup failure | Owner ruling 2026-11-20 (999.10): failures go through the existing shutdown/restart path |
| Cleanup backlog items and conditional milestones | Owner scope decision 2026-11-29: keep this release focused |

## Traceability

| Requirement | Phase | Status |
|-------------|-------|--------|
| PRUNE-01 | Phase 131 | Complete |
| PRUNE-02 | Phase 131 / 131.1 | Open: folder form of SA-01 closed 2026-11-30 (plan 131-18); completion-authority gap (D-29) carried by Phase 131.1 |
| PRUNE-03 | Phase 131 | Complete |
| PRUNE-04 | Phase 131 | Complete |
| PRUNE-05 | Phase 131 | Pending |
| PRUNE-06 | Phase 131 | Complete |
| PRUNE-07 | Phase 131 | Complete |
| STAGE-01 | Phase 131.1 | Pending |
| STAGE-02 | Phase 131.1 | Pending |
| STAGE-03 | Phase 131.1 | Pending |
| STAGE-04 | Phase 131.1 | Pending |
| STAGE-05 | Phase 131.1 | Complete |
| STAGE-06 | Phase 131.1 | Pending |
| HOOK-06 | Phase 132 | Pending |
| HOOK-07 | Phase 132 | Pending |
| HOOK-08 | Phase 132 | Pending |
| HOOK-09 | Phase 132 | Pending |
| HOOK-10 | Phase 132 | Pending |
| WEB-03 | Phase 133 | Pending |
| WEB-04 | Phase 133 | Pending |
| REL-09 | Phase 134 | Pending |
| REL-10 | Phase 134 | Pending |

**Coverage:**
- v1.8.2 requirements: 22 total
- Mapped to phases: 22 (Phase 131: 7, Phase 131.1: 6 plus PRUNE-02 completion, Phase 132: 5, Phase 133: 2, Phase 134: 2)
- Unmapped: 0

---
*Requirements defined: 2026-11-29*
*Last updated: 2026-11-30 after Phase 131.1 discuss-phase (STAGE-01..06 added; PRUNE-02 completion carried by 131.1)*
