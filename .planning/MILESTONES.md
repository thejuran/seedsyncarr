# Project Milestones: SeedSync

## v1.8.1 Configuration and Shutdown Correctness (Shipped: 2026-11-29; tag `v1.8.1`; deployed `1.8.1`)

**Phases completed:** 4 phases (127–130), 13 plans, 32 tasks. Requirements 11/11 (DOC-01..04, ARR-01..03, WEB-01/02, REL-07/08). No milestone audit; every phase verified (`passed`). Timeline 2026-11-18 → 2026-11-29, 160 commits, `src/` 16 files +1,702/−43 (v1.8.0..v1.8.1). PRs #155, #156, #157. NAS production runs `:1.8.1@sha256:0e832764…`.

**Key accomplishments:**

- The README links all six repository guides from a Documentation section, says which protections stay off until configured (API auth, webhook verification, encryption at rest), states that Sonarr/Radarr cannot send the webhook signature, warns that port 8800 is published on all interfaces, and conditions every cleanup promise (DOC-01..04).
- Sonarr/Radarr API keys follow one rule on save, Test Connection and queue checks. A key saved with stray spaces now works for queue checks without resaving, and a missing or invalid key holds the download instead of deciding. Save responses no longer echo any secret setting (ARR-01..03).
- Each web-service shutdown step runs independently, so one failure no longer skips the rest. Steps that do not apply after a partial startup are skipped quietly, and the thread wait is bounded at 5 s inside the Docker stop grace (WEB-01/02).
- 1.8.1 rolled in soupsieve 4.1.3 (4 Dependabot alerts closed), was published to GHCR, GitHub and PyPI, passed 9/9 smoke checks on the exact digest (padded keys on Sonarr v4 and Radarr, a real transfer, clean stop/restart) and was deployed to NAS production by that digest with a successful scan and a probe queue check (REL-07/08).

**Known deferred items at close:** the same 3 open verification artifacts from earlier milestones (Phases 119, 123, 124; see STATE.md Deferred Items). Owner-accepted SA-01 (idle paste worker after an in-app restart with a stuck request); SA-02 parked as backlog 999.10. Dependabot #110 (minimatch) declined by the owner; paste, pytz and some dev-only alerts left open with reasons.

**Operator follow-ups carried:** api_token rotation, 1.7.6 credential rotation confirmation, sandbox `sonarr-v5` key rotation, sandbox test-torrent removal.

---

## v1.8.0 Reliability (Shipped: 2026-10-28; tag `v1.8.0`; deployed `1.8.0`)

**Phases completed:** 6 phases (121–126), 52 plans, 124 tasks. Requirements 13/13 (SEC-02, SAFE-01/02, LOG-01/02, LIFE-01/02, STRM-01/02, LAN-01/02, REL-05/06). No milestone audit; every phase verified, with live sandbox evidence where it applied. Timeline 2026-10-21 → 2026-10-28, 309 commits, `src/` 53 files +5,837/−852. PRs #132, #134, #137, #139, #140, #142, #143. NAS production runs `:1.8.0@sha256:6e8d453f…`.

**Key accomplishments:**

- The app API token is sent only to SeedSyncarr's own `/server/` API, never to outside services. The GitHub update check no longer receives it, which also fixes the update notice for token users. Proven in a real browser in CI (SEC-02).
- The Phase 119 import and auto-delete safeguards were exercised live on the sandbox. Testing found one real defect, a late per-episode webhook notice that was dropped instead of credited, and it was fixed in-phase and rechecked live. Both open incident records were closed with owner-confirmed cleanup. Webhook logs now reach the app log, Arr API keys are never logged, and a pruned hold says "dropped" rather than "cleared" (SAFE-01/02, LOG-01/02).
- If startup fails partway, the components that already started are cleaned up, and one failing cleanup no longer skips the rest. Normal and mid-transfer `docker restart` no longer log the false "Scanner process(es) died unexpectedly" error or lftp's "Could not terminate the child" error, confirmed over 17 live restart cycles (LIFE-01/02).
- A browser tab that falls behind on the live file-list stream now gets one fresh snapshot and catches up to the server's state. Buffering is capped at one queue plus one snapshot (STRM-01/02).
- Test Connection works for LAN, Tailscale and Docker container-name Sonarr/Radarr addresses. Cloud-metadata, link-local and ambiguous URLs stay refused, and a pre-existing backslash-URL bypass found in code review is closed (LAN-01/02).
- 1.8.0 rolled in every open Dependabot fix (0 open alerts at the tag) and was published to GHCR, GitHub and PyPI. It passed 11/11 smoke checks on the exact digest and was deployed to NAS production by that digest, with a successful post-deploy scan and owner confirmation (REL-05/06).

**Known deferred items at close:** 3 open verification artifacts (see STATE.md Deferred Items). Phase 119's is stale, since its human checks passed 2026-10-18. Phases 123 and 124 each have a minor review finding (SIGINT shutdown grace; model-stream resync comment and tests), both parked in the ROADMAP Backlog.

**Operator follow-ups carried:** api_token rotation (1.8.0 release-note disclosure), 1.7.6 credential rotation confirmation, sandbox `sonarr-v5` key rotation, sandbox test-torrent removal.

---

## v1.7.7 Sonarr 5 Compatibility (Closed: 2026-10-20; verified, no release needed; no tag)

**Phases completed:** 1 phase (120), 6 plans, 21 tasks. Requirements 5/5 (SON5-01..05). Verification: passed 5/5 (`phases/120-sonarr-5-compatibility/120-VERIFICATION.md`). No milestone audit (single phase, verified). Tests only: 12 files, +1,191 lines under `src/python/tests/`; no production code changed. No 1.7.7 release cut and no `v1.7.7` git tag (a tag would trigger the release pipeline); NAS production stays on 1.7.6.

**Key accomplishments:**

- SeedSyncarr 1.7.6 is shown to work with Sonarr 5.0.0.2701 (`develop`) on the NAS sandbox: Test Connection reports success and the version (SON5-01).
- A held file stays "Waiting" while its download is incomplete in Sonarr 5's queue and is released only when that same download shows complete; a missing entry, an API error, or an unrelated completed download keep the hold (SON5-02).
- Sonarr 5's webhook Test event marks nothing imported; a real import marks exactly the right file (SON5-03).
- Sanitized live Sonarr 5 captures (system status, queue incomplete/complete, Test and Download webhooks) are committed with version and scenario, guarded by a hygiene test, and exercised in CI without the NAS (SON5-04).
- Owner approved closing as "verified; no release needed" (SON5-05). Results apply to build 5.0.0.2701 only; a later 5.x build needs its own capture.

**Known limitations carried:** Test Connection to a Docker container-name URL is refused by the private-address guard (pre-existing; Reliability item 5). Sonarr v3 API is deprecated in Sonarr 5 (backlog 999.5).

**Known deferred items at close:** 8 (see STATE.md Deferred Items), including 2 logging fixes found in Phase 120 and 3 open audit artifacts from earlier milestones.

---

## v1.7.5 Safety Release (Shipped: 2026-10-15; tags `v1.7.5`, `v1.7.6`; deployed `1.7.6`)

**Phases completed:** 2 phases (119, 119.1 inserted), 18 plans. Requirements 9/9 (XFER-06, DEL-01, IMP-01, IMP-02, IMP-03, REL-02, REL-03, SEC-01, REL-04). Audit: tech_debt, accepted (`milestones/v1.7.5-MILESTONE-AUDIT.md`).

**Key accomplishments:**

- A delayed prompt after an LFTP timeout can no longer read as an empty job list. Status stays unavailable until a sentinel resync confirms the command stream again (XFER-06).
- The auto-delete timer defers while a transfer has been submitted but not yet observed, using a root reservation shared with the queue path (DEL-01).
- Incomplete or unverified copies are never at an importable path. Completion needs Sonarr/Radarr download-queue evidence, not just stable size. Held items show a "Waiting" badge with the reason, and a one-shot manual release asks for confirmation first (IMP-01, IMP-02).
- Import notices for individual episodes are credited and persisted while sibling episodes are still transferring. Whole-folder delete is still gated on full coverage (IMP-03).
- PyPI publishing works again, with a packaging member-path check in CI (REL-02).
- The container no longer prints config secrets to its log at startup or on settings reload. 1.7.6 is released and deployed to NAS production by digest (SEC-01, REL-03, REL-04). The owner was reminded to rotate credentials.

**Known deferred items at close:** 5 (see STATE.md Deferred Items). The two Phase 119 UI checks (held-file badge, release confirm box) have not yet been seen in a browser.

---

## v1.7.4 Safety Patch (Shipped: 2026-10-09, tagged `v1.7.4`)

**Phases completed:** 3 phases (116-118), 16 plans. Patch release protecting users from wrong deletion and wrong transfer-state decisions. Python-only, behavior-narrowing, no on-disk format change, no UI work.

**Key accomplishments:**

- **Import safety (116):** a Sonarr/Radarr webhook import whose basename matches more than one distinct model path (across releases, case-only root differences, root-equals-child-basename, repeated basenames inside one pack) is now rejected — no import record, no coverage credit, no badge, no auto-delete timer, one sanitized warning; unique matches behave exactly as before. Delete-time duplicate-basename guard added as defense in depth.
- **Transfer-state safety (117):** the LFTP `jobs -v` parser never swallows the next job's header; unparseable/timed-out status is reported as *unavailable* (`None`), never `[]`, through every consumer; transfers submitted but not yet observed stay protected (no re-queue, no false DOWNLOADED, manual extract/delete return 409); remote and local stability clocks advance only on successful scans while the UI "last scan" keeps its meaning.
- **Durable state (118):** `Persist.to_file` is atomic (serialize first → 0600 temp in target dir → fsync → `os.replace` → best-effort directory fsync), so a failed save can no longer corrupt `settings.cfg`, the controller persist or the auto-queue persist.
- **Release gate (REL-01):** every targeted regression shown fail-before/pass-after; full suite + whole-tree ruff green; `ghcr.io/thejuran/seedsyncarr:1.7.4` (`sha256:682d129d…`) smoke-tested on the NAS with a real SSH→LFTP transfer, then deployed to production by the same digest (79 s downtime, first post-deploy scan succeeded).

**Known deferred items at close:** 2 pre-existing (debug session `extract-staging-autodel-rearm` awaiting human verify; todo `webob-cgi-upstream-unblock`) — see STATE.md Deferred Items.

**Tech debt carried:** PyPI publish failed for 1.7.4 (fix + Dependabot #93 in 1.7.5); Timer auto-delete lacks an explicit submitted-unobserved guard (backlog 999.3); LFTP command-stream resync after timeout (backlog 999.2); parser sites #1/#6/#8 deferred (D-09). Audit: `milestones/v1.7.4-MILESTONE-AUDIT.md`.

---

## v1.4.1 Scanner Auto-Recovery (Shipped: 2026-06-22, tagged `v1.5.0`)

**Phases completed:** 2 phases (114-115), 3 plans, 6 tasks. Tagged `v1.5.0` — the GSD `v1.4.1` milestone label predates the earlier `v1.4.1`/`v1.4.2` git tags (cut 2026-06-15 for separate spawn-hang/security work); this delta is a new minor release.

**Delivered:** Automatic scanner recovery from transient remote network blips plus a full Dependabot cleanup. The scanner now retries transient name-resolution failures in-scan instead of going dark, the controller auto-restarts after a permanent-class death, and all 8 open Dependabot alerts are cleared (0 open). Milestone audit: tech_debt (6/6 requirements satisfied, 6/6 cross-phase integration WIRED, 0 blockers — open items were GSD bookkeeping only, since back-filled); vibe-check deep-review clean (0 findings).

**Key accomplishments:**

- **Phase 114 (Scanner Auto-Recovery — SCAN-01/02/03, RECOV-01):** transient remote name-resolution failures during a scan (e.g. `Could not resolve hostname`, momentary `Bad hostname`) are now reclassified as in-scan-retryable and retried with bounded jittered backoff (capped attempts, shared by the scan + install SSH ops) instead of terminating the scanner; once retries exhaust, a genuinely wrong host still surfaces unchanged (`server.up=False` + error). A permanent-class controller death now auto-restarts via the existing `ServiceRestart` path, bounded by a consecutive-restart cap with a stayed-up reset at failure time, and keyword-only auto/reset flags so UI restarts never burn the auto-recovery budget.
- **Phase 115 (Dependency & Security Maintenance — DEPS-01/02):** all 7 Dependabot bumps #60-#66 merged (SHA-pinned via `--match-head-commit`, security-first order, each CI-green-gated) plus a clean whole-tree ruff 0.15.17. The final HIGH — piscina alert #37 (prototype-pollution→RCE), transitively pinned to 5.1.4 by `@angular/build` — was closed by follow-on PR #67 adding an npm `overrides` entry forcing `piscina >=5.2.0` (CI build/Karma/E2E confirmed the toolchain tolerates 5.2.0). **0 open Dependabot alerts** (was 8: 3 HIGH + 5 MEDIUM).

**Known deferred items at close:** webob-cgi-upstream-unblock (blocked on upstream webob 2.0) and 3 prior-session Dependabot quick-tasks with missing SUMMARYs (housekeeping). See STATE.md Deferred Items.

---

## v1.4.0 Launch-Hardening for Public Release (Shipped: 2026-06-03)

**Phases completed:** 4 phases (110-113), 11 plans. Single `v1.4.0` tag (first release since v1.3.0).

**Delivered:** Closed the remaining public-facing rough edges and one credential-leak surface. The single breaking change is the `/server/config/set` GET→POST cutover (credentials no longer travel in URLs/logs); on-disk config (incl. Fernet-encrypted) loads unchanged. Plus a cluster of "no longer silent" safety-default warnings, a logged-delete-failure fix, the AppProcess spawn-pickling fix, and a full documentation rebuild. Milestone audit passed (18/18 requirements, 14/14 cross-phase integration); turingmind deep-review clean (0 critical/warning); NAS walkthrough confirmed the config-set backend live and surfaced + fixed a pre-existing dashboard progress glitch.

**Key accomplishments:**

- **Phase 110 (Hostile-Reader Discovery Pass — SCAN-01/02):** bounded "skeptical r/selfhosted reader" audit → triaged `110-FINDINGS.md` (9 findings, each fold/park); tools ran clean (ruff/Semgrep/gitleaks 0). Gated fix scope for 111-113.
- **Phase 111 (Config-Set Endpoint Migration — CFG-01..04):** `/server/config/set` GET→POST hard cutover with JSON body; legacy GET path removed (404); Angular `ConfigService`/`rest.service` + E2E setup/page-objects updated; on-disk config format unchanged. Confirmed live on the NAS build (POST validates, legacy GET 404).
- **Phase 112 (Defensive Guards & Code Hardening — GUARD-01..06):** non-loopback-without-`api_token` and webhook-without-secret startup warnings; logged delete-path failures (replaced `ignore_errors=True`); AppProcess spawn-pickling fix via `__getstate__` thread-stripping (failing test now green under fork+spawn); `.gitignore` for run artifacts; loud legacy `~/.seedsync` fallback warning.
- **Phase 113 (Presentation & Launch Readiness — LAUNCH-01..06):** cynical-reader teardown + codex adversarial content pass → README rewrite (owned-axis one-liner: Sonarr-driven + HMAC-verified safe auto-delete; honest fork note; security posture as a selling point), `SECURITY.md` posture section, `CODE_OF_CONDUCT.md` added, `CONTRIBUTING.md` freshened, `LICENSE.txt`→`LICENSE` rename (GitHub now detects it), `[1.4.0]` CHANGELOG + release notes, repo-metadata draft.
- **Walkthrough fix:** clamped transfer progress at 100% for extracted files (pre-existing `view-file.service.ts` bug surfaced live, fixed + verified). Real dashboard screenshot captured against the NAS build.

**Known deferred items at close:** 2 (webob-cgi-upstream-unblock — blocked on upstream; 260528-khw dependabot quick-task — prior-session housekeeping). See STATE.md Deferred Items.

**Post-tag maintainer follow-ups:** apply `113-REPO-METADATA.md` (GitHub About/topics/homepage) via the web UI; optional deferred runtime install checks (live `pip install` / `docker pull`).

---

## v1.3.0 Test & Quality, Security, Deps & Backend Architecture Refactor (Shipped: 2026-06-02)

**Phases completed:** 13 phases (97-109) across 4 slices. Tag `v1.3.0` (first release since v1.2.5).

**Key accomplishments:**

- Slice 1 (97-100): closed 8 test-coverage gaps; ratcheted CI coverage floors (Python fail_under → 88, Karma global thresholds set).
- Slice 2 (101-103): opt-in webhook fail-closed + rate-limiting, CR/LF log-injection sanitization, config-response normalization, auto-delete Timer shutdown guard, ConfirmModal innerHTML→Renderer2 XSS fix, SSE same-tick subscription leak fix.
- Slice 3 (104-106): removed jQuery 4, Font Awesome 4.7, css-element-queries; migrated all icons to Phosphor; excluded mock fixtures from the production bundle.
- Slice 4 (107-109): MP-logger spawn-safety (INFRA-01), declarative Config secret discovery (ARCH-02), web-handler dispatch dedup (ARCH-03), Controller god-class decomposed 1150→757 lines into three collaborators (ARCH-01) — all behavior-preserving.

Audit passed (4/4 slice-4 reqs, integration intact). Batched pre-release walkthrough passed all 11 flows on the NAS build. Full Python suite green; ruff clean; Angular 611 green.

---

## v1.3.0 Slice 2 — Known Bugs + Security (Completed: 2026-06-01)

**Phases completed:** 3 phases (101-103), 9 plans
**Slice:** v1.3.0-s2 (slice 2 of 4). No git tag — the single `v1.3.0` tag is cut only after slice 4. Stayed on `main` (no merge).

**Delivered:** Closed 7 approved Known-Bugs + Security items (BUG-01/02/03/04, SEC-01/02/03). Webhook hardening + a CWE-117 log-injection sweep, an auto-delete Timer shutdown guard, and two Angular defect fixes (XSS sink elimination + an SSE reconnect race). turingmind deep-review APPROVED; cross-phase integration verified clean.

**Key accomplishments:**

- **Phase 101 (Webhook + Log-Injection Security):** shared `sanitize_log_value()` CWE-117 helper applied across 32 log sites (webhook_manager, controller, lftp, model); opt-in `webhook_require_secret` fail-closed 503 guard (default off — backward-compat preserved) + per-route webhook rate-limiting; config GET response normalized so secret-set vs unset are indistinguishable (BUG-02, SEC-01, SEC-02, SEC-03).
- **Phase 102 (Controller Concurrency):** dedicated `threading.Event` in-flight shutdown guard in `__execute_auto_delete`, with the final guard + `imported_children.pop` + `delete_local` decision serialized under `__auto_delete_lock` and the event set under the same lock in `exit()` — closes the preempt-after-check race (BUG-03).
- **Phase 103 (Angular Defects):** replaced the `ConfirmModalService` `innerHTML` sink with `Renderer2`/`createText` structural DOM construction (escaping is now structural, not string-concatenation), folded in `Number(skipCount)` type-erasure hardening, and removed the dead `escapeHtml` helper (BUG-01); added a `_currentSubscription` unsubscribe at the top of `reconnectDueToTimeout()` so a same-tick SSE timeout+reconnect leaves exactly one subscription (BUG-04). 611/611 Angular tests green; Karma coverage floors held.

**Verification note:** Phase 101 has a VERIFICATION.md (passed); phases 102/103 were verified via turingmind deep-review (APPROVED, `.turingmind/REVIEW.md`) + codex adversarial review + green suites + a clean cross-phase integration check, in place of GSD's `gsd-verifier` step. Milestone audit (`v1.3.0-s2-MILESTONE-AUDIT.md`) status `gaps_found` = missing GSD VERIFICATION.md artifacts only; all requirements functionally satisfied (gaps accepted).

**Deferred at close:** INFRA-01 (MultiprocessingLogger spawn-safe tests — needs a production-module change, out of slice scope; re-filed to a later v1.3.0 slice). Pre-existing: webob upstream block, config-set POST migration. Deployed-build walkthrough deferred to one larger pre-release walkthrough before the slice-4 tag.

---

## v1.3.0 Test Coverage Gaps (Shipped: 2026-05-31)

**Phases completed:** 4 phases, 10 plans, 4 tasks

**Key accomplishments:**

- 1. [Rule 1 - Bug] ESLint max-len violation on it() description
- One-liner:
- Python
- 1. [Rule 3 - Blocking] Provisioned lockfile-pinned Python dev dependencies
- 1. [Rule 3 - Blocking] Verify command path corrected to the worktree
- Ran on host (no lftp/sshd needed):
- Full end-to-end XSS regression guard for ConfirmModalService: 12 new Jasmine tests covering all five metacharacter mappings, six escaped inputs (element-content + class-attribute), skipCount exemption audit, and coercible-object runtime-boundary probe
- One-liner:
- COVLOW-02 regression net: LRU-after-touch eviction pins that touching the oldest item ('a') promotes it past 'b', so 'b' evicts on the next add, not 'a'

---

## v1.2.0 Test & Quality Hardening (Shipped: 2026-04-29)

**Phases completed:** 10 phases, 23 plans
**Git range:** 178 commits, 184 files changed, +25,801/-1,246 lines
**Timeline:** 5 days (2026-04-24 → 2026-04-28)

**Delivered:** Fixed all known test suite defects across Python, Angular, and E2E layers; hardened CI security and Docker test containers; filled 6 test coverage gaps; added rate limiting to all mutable HTTP endpoints; tightened Semgrep rules. Quality-only milestone — no new features.

**Key accomplishments:**

- Fixed 19 Python test defects (2 critical false-coverage, 8 warning, 9 medium) — every test now validates what it claims; consolidated test architecture (conftest→helpers, deduplicated base classes, reclassified integration tests)
- Fixed 7 Angular test issues — subscription leaks in 4 spec files, fakeAsync zone cleanup, double-cast elimination, optional chaining false-pass guards
- Fixed 9 E2E test + 5 infrastructure issues — correct Playwright APIs, CSP violation enforcement, arm64 Unicode sort, Docker healthcheck gating, restart race elimination
- Hardened CI & Docker security — least-privilege workflow permissions, SHA-pinned GitHub Actions, SSH key-only auth (no hardcoded passwords), non-root sshd, ephemeral SSH key pairs
- Filled 6 test coverage gaps — SSE streaming integration harness, Logs + Settings page E2E specs, webhook integration test, DeleteRemoteProcess + ActiveScanner unit tests
- Added reusable rate-limiting decorator to all mutable HTTP endpoints; eliminated 628 Semgrep false positives via tightened rules

**Known deferred items at close:** 2 (webob upstream block, config POST migration — both out of scope)

---

## v1.1.2 Test Suite Audit (Shipped: 2026-04-24)

**Phases completed:** 4 phases, 6 plans, 10 tasks
**Git range:** 65 commits, 177 files changed, +8,381/-27,052 lines
**Timeline:** 2026-04-24

**Delivered:** Audited all three test layers (Python, Angular, E2E) for stale/redundant tests inherited from the original SeedSync repo. Found zero stale tests across all layers — the prior rebrand and redesign milestones had already cleaned them. Migrated deprecated HttpClientTestingModule API, fixed E2E harness autoqueue config, and documented coverage baselines.

**Key accomplishments:**

- Independent staleness audit confirms zero stale Python tests across 72 test files; coverage at 85.05% above 84% fail_under threshold
- Independent staleness audit of 40 Angular spec files confirms zero stale tests; ng test green 599/599; coverage baseline Statements 83.34% / Branches 69.01% / Functions 79.73% / Lines 84.21%
- 6 Angular spec files migrated from deprecated HttpClientTestingModule to provideHttpClient()/provideHttpClientTesting(), eliminating all HttpClientTestingModule deprecation warnings; karma.conf.js angularCli key verified as silently ignored; ng test green 599/599 post-migration
- Independent staleness audit of all 7 Playwright spec files (37 tests) confirms zero stale specs — every spec targets live Angular routes and live UI selectors; zero removals made; CSP canary and dashboard specs preserved per mandate
- Enable autoqueue/enabled/true in E2E harness so autoqueue.page.spec.ts pattern section is visible, and track arm64 Unicode sort failures as pending todo per D-08
- CI pipeline fully green (1262 Python tests, 599 Angular tests, 37 E2E specs on both architectures), coverage baselines documented in ROADMAP.md, v1.1.2 Test Suite Audit milestone shipped

Known deferred items at close: 9 (see STATE.md Deferred Items)

---

## v1.1.1 Post-Redesign Cleanup & Outstanding Work (Shipped: 2026-04-23)

**Phases completed:** 8 phases, 26 plans
**Git range:** 331 commits, 305 files changed, +48,231/-4,342 lines
**Timeline:** 2026-04-19 to 2026-04-23

**Delivered:** Closed all outstanding work from prior milestones — a critical auto-delete data-loss bug, multiselect regression, deferred E2E and UAT, CI noise cleanup, a Dependabot alert, opt-in encryption at rest, and retroactive release notes — without introducing new user-facing features.

**Key accomplishments:**

- Per-child import state tracking prevents pack-wide auto-delete on Sonarr silent-rejects; per-child state persisted across restarts with bounded eviction (GH #19 fix, Phase 75)
- Multiselect bulk-bar union fix — DELETED files now surface Queue/Delete Remote in mixed selections; 5 FIX-01 regression tests across 2 spec files (Phase 76)
- 15 new Playwright E2E specs — 5 selection+bulk-bar, 10 dashboard-filter+URL-roundtrip; CI-gated on amd64+arm64 (37 total specs, Phase 77)
- Storage capacity tiles validated against live seedbox — local disk, remote SSH df, thresholds, graceful fallback; all 6 UAT items passed (Phase 78)
- CI noise elimination — zero pytest-cache/cgi warnings; CSP violation listener fails E2E on policy breaches with permanent canary spec (Phase 79)
- Dependabot alert #3 closed (basic-ftp ^5.3.0), arm64 Docker test build support, WAITING_FOR_IMPORT dead enum removed (Phase 80)
- Optional Fernet encryption at rest for 5 config secrets — keyfile with 0600 permissions, transparent decrypt, backward-compatible plaintext installs (Phase 81)
- Retroactive v1.1.0 release notes + v1.1.1 release — both versions tagged, CHANGELOG entries, Docker+Deb+GitHub Releases published (Phase 82)

Known deferred items at close: 6 (see STATE.md Deferred Items)

---

## v1.1.0 UI Redesign — Triggarr Style (Shipped: 2026-04-19)

**Phases completed:** 12 phases (62-70, 72-74; Phase 71 dropped), 30 plans total

**Delivered:** Port AIDesigner design artifacts into the Angular codebase, bringing all 4 pages to Triggarr-level visual polish with the earthy Deep Moss palette, plus a post-release addendum restoring per-file selection + bulk actions, extending the filter to cover every torrent status, and adding disk-capacity awareness to the storage tiles.

**Key accomplishments:**

- Nav bar with backdrop blur, amber active indicator, live connection badge, and notification bell dropdown replacing the inline Bootstrap alert bar (Phase 62)
- Dashboard 4-card stats strip + transfer table with search, All/Active/Errors segment filters, status badges (Syncing/Queued/Synced/Failed), animated striped progress bars, bandwidth/ETA columns, and client-side pagination (Phase 63)
- Inline terminal log pane at the bottom of the dashboard with colored severity levels (Phase 64)
- Settings CSS Grid two-column masonry with 10 icon-headed cards, pill-shaped toggle switches replacing checkboxes, brand-colored Sonarr/Radarr/AutoDelete cards with webhook copy buttons, and a floating save confirmation bar (Phase 65)
- Full-viewport terminal log viewer with level filter, regex search, auto-scroll, clear, export, and live status bar — 21 unit tests covering all LOGS requirements (Phase 66)
- About page identity card, system info table, link cards grid with hover-to-amber transitions, and license footer — 552/552 tests green, human-verified visual fidelity (Phase 67)
- SCSS palette consolidation to shared aliases, clickable version badges linking to changelog, brand favicon in nav, `version.ts` migration (Phase 68)
- E2E page-object selectors rewritten for the redesigned dashboard/bulk-actions markup (Phase 69)
- Drill-down segment filters replacing flat All/Active/Errors — Active and Errors expand to individual statuses (Syncing/Queued/Extracting and Failed/Deleted) (Phase 70)
- Per-file checkbox selection + 5-action card-internal bulk bar (Queue/Stop/Extract/Delete Local/Delete Remote) using AIDesigner Variant B; shift-range + page-scoped header select-all; FileSelectionService signal-driven `isSelected`; 4 obsolete component sets deleted (file-actions-bar, file-list, file, file-options); 5 Playwright E2E tests rewritten (Phase 72)
- Dashboard filter extended to cover every `ViewFile.Status` — Done parent (DOWNLOADED ∪ EXTRACTED), Pending sub under Active; URL query-param persistence with silent fallback on invalid values; 17 new unit tests + 3 E2E (Phase 73)
- Storage capacity tiles — `StorageStatus` component on `Status` model, `shutil.disk_usage` local + `df -B1 <shlex.quote>` over existing SSH session remote; `>1%` change gate with per-side independence; Bootstrap `warning`/`danger` semantic tokens for 80%/95% thresholds; backend 82/82 + 12 new frontend component tests (Phase 74)

**Stats (addendum 72-74):**

- 58 source files changed (+3,145 / −3,348 LOC)
- 102 commits
- Single-day execution (2026-04-19)
- Git range: `9435aa0` → `e8ccb9f`

**Deferred items (infra-gated, accepted — not gaps):**

- 15 Playwright E2E tests behind `make run-tests-e2e` (docker-compose): 5 for Phase 72 + 10 for Phase 73; CI-gated.
- 6 runtime UAT tests for Phase 74 requiring a live seedbox; SSH `df` unfakeable in E2E harness per locked design spec. Structural coverage via unit tests at 79/80/94/95 boundaries accepted. Gated on next dev release.

**Audit:** `v1.1.0-MILESTONE-AUDIT.md` status `passed` (re-audited 2026-04-19 after verification gap closure).

**Tag:** v1.1.0

**Archive:** `.planning/milestones/v1.1.0-ROADMAP.md`, `.planning/milestones/v1.1.0-REQUIREMENTS.md`, `.planning/milestones/v1.1.0-phases/`.

---

## v2.0.1 Hotfix: Webhook Child File Matching (Shipped: 2026-02-14)

**Delivered:** Fixed webhook import matching to work with child files (episodes inside show directories), not just root-level model names.

**Key accomplishments:**

- BFS traversal of model file tree to build comprehensive name-to-root lookup for webhook matching
- Child file names (e.g., episode files) now correctly map back to their root directory for import tagging and auto-delete
- No-match webhook log upgraded from DEBUG to WARNING for visibility when imports fail to match
- 5 new unit tests covering child file matching at WebhookManager and Controller levels (545 total passing)

**Stats:**

- 4 files changed (+135 lines, -32 lines)
- UAT: 2 passed, 1 skipped (not practical to trigger no-match in production)
- 2 days (debug 2026-02-12, UAT 2026-02-14)

**Git range:** `4a83863` → `066c405`
**Tag:** v2.0.1

---

## v2.0 Dark Mode & Polish (Shipped: 2026-02-12)

**Delivered:** True dark/light theme system with OS preference detection, FOUC prevention, theme toggle UI in Settings, and cosmetic fixes for *arr text references.

**Phases completed:** 29-32 (6 plans total)

**Key accomplishments:**

- Signal-based ThemeService with localStorage persistence, multi-tab sync, and OS prefers-color-scheme detection
- FOUC prevention via inline script in `<head>` applying saved theme before first paint
- Custom CSS variables (`--app-*`) for light/dark themes with Bootstrap 5.3 `data-bs-theme` integration
- All 25 hardcoded SCSS colors migrated to runtime theme-aware CSS variables across 7 components
- Appearance section in Settings with Light/Dark/Auto button group (full ARIA accessibility, responsive layout)
- Updated *arr text to "Sonarr/Radarr" and added WAITING_FOR_IMPORT enum across full serialization pipeline

**Stats:**

- 44 files changed (+4,902 lines, -113 lines)
- 4 phases, 6 plans
- 2 days (2026-02-11 to 2026-02-12)

**Git range:** `ad35d2e` → `db1115c`

**What's next:** Run `/gsd:new-milestone` to start next milestone (Lidarr/Readarr support, or other features).

---

## v1.8 Radarr + Webhooks (Shipped: 2026-02-11)

**Delivered:** Radarr integration alongside Sonarr with shared *arr Settings UI, webhook-based import detection replacing polling, and all pre-existing test failures resolved.

**Phases completed:** 26-28 (5 plans total)

**Key accomplishments:**

- Radarr config (URL, API key, enable toggle, test connection) mirroring Sonarr pattern
- Shared *arr Integration Settings UI with independent Sonarr and Radarr subsections
- Webhook POST endpoints replacing 60s polling for instant import detection
- WebhookManager with thread-safe Queue for cross-thread communication (web → controller)
- SonarrManager polling code removed entirely (webhook-only architecture)
- Webhook URL display in Settings for easy Sonarr/Radarr configuration
- 23 new unit tests (10 WebhookManager + 13 WebhookHandler), 381/381 Angular tests passing

**Stats:**

- 21 code files changed (+874 lines, -493 lines)
- 3 phases, 5 plans
- Same-day completion (2026-02-11)

**Git range:** `c5b71a9` → `6c1d514`

**What's next:** Run `/gsd:new-milestone` to start next milestone (dark mode, Lidarr/Readarr, or other features).

---

## v1.7 Sonarr Integration (Shipped: 2026-02-10)

**Delivered:** Sonarr integration for automated post-download workflow — import detection via queue polling, status badges and toast notifications in UI, and auto-delete of local files with 6-layer safety system.

**Phases completed:** 22-25 (8 plans total)

**Key accomplishments:**

- Sonarr API integration with configurable connection settings and test endpoint in Settings UI
- Queue polling with import detection via queue disappearance and state change signals
- Import status badges ("Imported") in file list with toast notifications via SSE
- Auto-delete of local files after Sonarr import with configurable delay (default 60s)
- 6-layer safety system: local-only deletion, dry-run mode, hot-toggle, missing file handling, clean shutdown, daemon threads
- 38+ new unit tests, 9 UAT tests passed, 12/12 requirements satisfied

**Stats:**

- 32 code files changed (+1,475 lines, -24 lines)
- 4 phases, 8 plans
- Same-day completion (2026-02-10)

**Git range:** `c3d369f` → `b356607`

**What's next:** Run `/gsd:new-milestone` to start next milestone (Radarr integration, dark mode, or other features).

---

## v1.6 CI Cleanup (Shipped: 2026-02-10)

**Delivered:** Consolidated duplicate Docker CI workflows into a single master.yml pipeline and cleaned up test runner warning noise.

**Phases completed:** 20-21 (2 plans total)

**Key accomplishments:**

- Consolidated Docker publishing into single CI workflow (master.yml), gated on e2e test passage
- Eliminated duplicate docker-publish.yml that bypassed test gating
- `:dev` image auto-published on master push (multi-arch: amd64 + arm64)
- Suppressed pytest cache warnings and webob/cgi deprecation warnings in test output

**Stats:**

- 11 files changed (+706 lines, -72 lines)
- 2 phases, 2 plans, 4 tasks
- 1 day (2026-02-09 to 2026-02-10)

**Git range:** `eab6146` → `c3d369f`

**What's next:** Quality project complete. All 7 milestones shipped.

---

## v1.5 Backend Testing (Shipped: 2026-02-08)

**Delivered:** Comprehensive Python backend test coverage — 231 new tests across common modules, web handlers, and controller, with pytest-cov tooling and enforced 84% coverage threshold.

**Phases completed:** 15-19 (8 plans total)

**Key accomplishments:**

- Added pytest-cov tooling with coverage config, shared conftest.py fixtures, and `make coverage-python` target
- Unit tests for all 5 common modules achieving 100% coverage (constants, context, error, localization, types)
- Unit tests for all 7 untested web handlers (AutoQueue, Config, Server, Status, HeartbeatStream, ModelStream, StatusStream)
- Comprehensive controller unit tests: 106 tests covering init, lifecycle, commands, model pipeline, and ControllerJob
- Coverage improved from 77% to 84% (+314 statements covered, +231 tests)
- Enforced `fail_under = 84` threshold preventing future regression

**Stats:**

- 19 files changed (+2,315 lines)
- 14 new test files, 1 conftest.py
- 5 phases, 8 plans
- Same-day completion (2026-02-08)

**Git range:** `56463ad` → `03869bc`

**What's next:** Quality project complete. All UI polish and backend testing milestones shipped.

---

## v1.4 Sass @use Migration (Shipped: 2026-02-08)

**Delivered:** Migrated all application SCSS from deprecated @import to modern @use/@forward module system, proactively preparing for Dart Sass 3.0.

**Phases completed:** 12-14 (3 plans total)

**Key accomplishments:**

- Transformed `_common.scss` to @forward aggregation module with namespaced variable access
- Transformed `_bootstrap-overrides.scss` to @use with `bv.` and `fn.` namespaces
- Updated `styles.scss` to @use for application modules (hybrid architecture with Bootstrap @import)
- Eliminated all application SCSS deprecation warnings (zero from src/app/ paths)
- All 381 unit tests pass, zero visual regressions
- Only 3 SCSS files modified across entire migration — minimal blast radius

**Stats:**

- 3 SCSS files modified
- 44 insertions, 23 deletions
- 3 phases, 3 plans
- 2 days (2026-02-07 to 2026-02-08)

**Git range:** `d17c957` → `1001fdf`

**What's next:** UI Polish project complete. All Sass tech debt resolved.

---

## v1.3 Polish & Clarity (Shipped: 2026-02-04)

**Delivered:** Fixed 62 TypeScript lint errors and added file counts to status dropdown for at-a-glance clarity.

**Phases completed:** 10-11 (5 plans total)

**Key accomplishments:**

- Eliminated all TypeScript lint errors (`npm run lint` exits clean)
- All functions have explicit return types (~152 annotated)
- Zero `any` types in application code (~49 replaced)
- Non-null assertions replaced with optional chaining (~47 fixed)
- Status dropdown shows file counts per status (e.g., "Downloaded (5)")
- On-demand count refresh when dropdown opens

**Stats:**

- 77 files modified
- 3,946 insertions, 320 deletions
- 2 phases, 5 plans
- Same-day completion (2026-02-04)

**Git range:** `1cc4a97` → `921a63b`

**What's next:** Project complete. Future work could include dark mode toggle or Sass @use migration.

---

## v1.2 UI Cleanup (Shipped: 2026-02-04)

**Delivered:** Removed obsolete Details and Pin buttons from file options bar, simplifying UI to only functional controls.

**Phases completed:** 9 (1 plan total)

**Key accomplishments:**

- Removed Details button and all associated showDetails state
- Removed Pin button and all associated pinFilter state
- Simplified file options bar to only functional controls (search, status filter, sort)
- File options bar now always static positioning

**Stats:**

- 18 files modified
- 329 insertions, 344 deletions (net -15 LOC cleanup)
- 1 phase, 1 plan, 2 tasks
- Same-day completion

**Git range:** `a07b2e7` → `9426e66`

**What's next:** UI refinement complete. Run `/gsd:new-milestone` to start next milestone.

---

## v1.1 Dropdown & Form Migration (Shipped: 2026-02-04)

**Delivered:** Complete UI styling unification with Bootstrap-native dropdowns, consistent form inputs with teal focus states, and dark theme across all components.

**Phases completed:** 6-8 (4 plans total)

**Key accomplishments:**

- Migrated file dropdowns to Bootstrap's native component with dark theme styling
- Unified form inputs with teal focus rings across Settings, AutoQueue, and Files pages
- Implemented close-on-scroll behavior preventing orphaned dropdown menus
- Removed 150+ lines of custom SCSS placeholders in favor of CSS variable theming
- Verified 387 unit tests pass with visual QA approval at desktop and tablet widths
- Zero unused SCSS code confirmed via comprehensive audit

**Stats:**

- 24 files created/modified
- ~2,900 lines changed (mostly .planning documentation)
- 3 phases, 4 plans, 11 tasks
- 1 day (same-day completion)

**Git range:** `8d57357` → `03b3315`

**What's next:** Project styling unification complete. Future work could include dark mode toggle or full @use migration.

---

## v1.0 Unify UI Styling (Shipped: 2026-02-03)

**Delivered:** Unified Bootstrap 5 SCSS architecture across SeedSync's Angular frontend with consistent colors, selection highlighting, and button styling.

**Phases completed:** 1-5 (8 plans total)

**Key accomplishments:**

- Established Bootstrap SCSS infrastructure with two-layer customization system
- Consolidated all colors to Bootstrap variables with zero hardcoded hex values
- Unified selection highlighting using teal (secondary) color palette with visual hierarchy
- Standardized all buttons to Bootstrap semantic variants with 40px sizing
- Removed legacy custom %button SCSS placeholder entirely

**Stats:**

- 18 files created/modified
- 282 lines added, 234 deleted
- 5 phases, 8 plans, ~20 tasks
- 1 day from start to ship

**Git range:** `feat(01-01)` → `refactor(05-02)`

**What's next:** v1.1 Dropdown & Form Migration

---

## v3.0 Terminal UI Overhaul (Shipped: 2026-02-17)

**Delivered:** Complete Terminal/Hacker aesthetic redesign — dark-only UI with Fira Code + IBM Plex Sans fonts, matrix-green accents, ASCII progress bars, collapsible icon-rail sidebar, CRT scan-line overlay, and theme system cleanup.

**Phases completed:** 33-38 (12 plans total)

**Key accomplishments:**

- Replaced Bootstrap color system with Terminal/Hacker palette (Fira Code + IBM Plex Sans, #0d1117 dark base, #00ff41/#3fb950 green accents, CRT scan-line overlay)
- Restructured sidebar to 56px collapsible icon-rail expanding to 200px on hover, with `>` prompt indicator on active route and version display
- Redesigned file dashboard with ASCII progress bars (`[████░░░░] 67%`), colored status borders, green glow on downloading rows, and ghost-style action buttons
- Applied terminal aesthetic to all secondary pages: Settings terminal headers, AutoQueue monospace patterns, colored log levels, ASCII art About page
- Removed light/auto theme system entirely — deleted ThemeService, theme types, and all dead code for dark-only simplification
- Fixed CSS variable typo and completed full requirements traceability (21/21 satisfied)

**Stats:**

- 32 files changed (+530 lines, -1,235 lines, net -705 LOC)
- 6 phases, 12 plans, 21 requirements satisfied
- 4 days (2026-02-14 to 2026-02-17)

**Git range:** `v2.0.1` → `HEAD`

**What's next:** Run `/gsd:new-milestone` to start next milestone (Lidarr/Readarr support, or other features).

---

## v3.1 Harden & Fix (Shipped: 2026-02-24)

**Delivered:** Comprehensive security hardening, race condition fixes, crash prevention, and code quality improvements across Python backend and Angular frontend — addressing all 68 findings from deep code review.

**Phases completed:** 39-46 (8 phases, 25 plans)

**Key accomplishments:**

- Closed critical RCE attack chain — removed committed RSA key, hardened SSH host verification (TOFU), replaced pickle with JSON deserialization
- Sealed credential exposure — redacted secrets from config API, scrubbed passwords from SSE log stream, added SSRF protection, HMAC webhook auth, and security headers
- Fixed 4 race conditions — model lock on auto-delete/webhook imports, atomic queue operations in ExtractDispatch with copy-under-lock pattern
- Eliminated 6 crash bugs — exception propagation, None guards, SSE unknown event handling, bounded 30s action timeouts
- Hardened Angular frontend — XSS sanitization, Observable pipe refactors, subscription leak fixes (takeUntil/destroy$), focus trap accessibility
- Python 3.12+ compatibility — replaced distutils, shell injection prevention via pexpect argv, POST/DELETE for mutation endpoints
- Code review follow-up (Phase 46) — 12 additional fixes: webhook_secret redaction, getMessage() log scrubbing, atomic extract(), focus trap full Tab interception, timer cleanup, RestService helper extraction

**Stats:**

- 131 files changed (+11,242 lines, -461 lines)
- 90 commits
- 44 requirements satisfied (10 security, 4 thread safety, 6 crash, 7 frontend, 13 code quality, 4 docs/a11y)
- 2 days (2026-02-23 to 2026-02-24)

**Git range:** `ab15f80` → `ab1759d`

---

## v3.2 Security Hardening II — Partial (Shipped: 2026-02-26, phases 47-49 only)

**Delivered:** Config file permissions, restart POST migration, SSH log redaction, extended config redaction, webhook payload cap, startup security warnings, path traversal guards. Remaining security work (API token auth, DNS rebinding, CSP hardening) completed in M002 after Angular 21 migration.

**Phases completed:** 47-49 (6 plans total)

**Key accomplishments:**

- Config files written with 0600 permissions, existing configs tightened on startup
- Restart endpoint migrated to POST (CSRF prevention)
- SSH topology redacted from log streams (sftp:// and user@host patterns)
- Extended config API redaction (remote_address, remote_username, remote_path)
- Webhook payload size cap (1MB, 413 before body read)
- Startup warnings for missing webhook_secret, missing API token, 0.0.0.0 binding
- Path traversal guards (realpath-based) on delete_local, delete_remote, extract endpoints

**Stats:**

- 3 phases, 6 plans
- 2 days (2026-02-25 to 2026-02-26)

**Note:** Phases 50-51 (API token auth, CSP hardening) completed as M002 after Angular 21 migration.

---

## M001: Angular 21 Migration (Shipped: 2026-03-21, released as v3.2.0)

**Delivered:** Angular 19→20→21 stepwise migration with all security alerts resolved and CI fully green.

**Key accomplishments:**

- Angular 19→20→21 stepwise migration, 394 unit tests passing
- Resolved 3 high/critical Dependabot security alerts (serialize-javascript RCE, 2x webpack SSRF)
- TypeScript upgrade, zone.js and jQuery 3→4 migration
- Removed all dependabot ignore rules
- Full CI green (Python + Angular + Deb + Docker + E2E)

**Slices:** 3

**Tag:** v3.2.0

---

## M002: Finish v3.2 Security (Shipped: 2026-03-22)

**Delivered:** Completed remaining v3.2 security work — API token authentication, DNS rebinding prevention, CSP hardening, and CONF-04 fix.

**Key accomplishments:**

- Bearer token auth on /server/* endpoints with auto-generation via secrets.token_urlsafe(32)
- Angular HTTP interceptor for transparent token injection via meta tag
- Host header validation (DNS rebinding prevention) with configurable allowlist
- Conditional config redaction — authenticated requests get unredacted values (CONF-04)
- Angular autoCsp for hash-based CSP (no unsafe-inline)

**Slices:** 3

---

## M003: UI Redesign — Earthy Palette (Shipped: 2026-03-25)

**Delivered:** Complete visual redesign from terminal/hacker dark theme to clean modern dark UI matching Triggarr's design language.

**Key accomplishments:**

- Earthy palette: Jet Black (#13262f), Deep Walnut (#583e23), Olive Bark (#73683b), Khaki Beige (#b0a084), Lavender (#e9e6ff)
- Sidebar replaced with Triggarr-style top nav bar with text links
- All terminal effects removed (CRT, ASCII art, blinking cursors, prompts, glows)
- System font stack (no Google Fonts), text-only buttons, status dots, percentage progress
- Settings redesigned from accordion to clean card sections
- Clean About/Logs/AutoQueue pages, unused SVG assets + logo.png removed

**Slices:** 6

---

## M004: Polish & Dependency Updates (Shipped: 2026-03-24)

**Delivered:** Deferred polish items and major dependency updates.

**Key accomplishments:**

- API token display in Settings (read-only, copyable)
- Toast notifications restyled to earthy palette
- Immutable.js 4→5, TypeScript 5→6, 21 npm dependency updates from PR #161
- Full CI green

**Slices:** 4

---

## M005: Dashboard Polish & v3.3.0 Release (Shipped: 2026-03-24)

**Delivered:** Dashboard column alignment and typography fixes.

**Key accomplishments:**

- Dashboard column headers aligned with file row data at all responsive breakpoints
- Consistent font sizing hierarchy

**Slices:** 2

---

## M006: Triggarr-Style Layout + Deep Moss Palette (Shipped: 2026-03-25)

**Delivered:** Readability fix with proper contrast ratios and flat-row file list redesign.

**Key accomplishments:**

- Deep Moss + Amber palette with WCAG AA contrast (4.5:1+ for all text)
- File list redesigned to flat single-line rows matching Triggarr
- Code review findings addressed, `:dev` image published, UAT passed

**Slices:** 3

---

## M007: Settings Redesign & Multi-Select Polish (Shipped: 2026-03-26)

**Delivered:** Triggarr-style Settings page and consolidated multi-select bar.

**Key accomplishments:**

- Settings: card sections with labels-above-inputs, no accordion JS
- All 9 settings sections visible without collapse
- Dashboard multi-select bar consolidated to single unified component
- 401+ unit tests passing

**Slices:** 2

---

## M008: AutoQueue Migration, Token UI & Toast Polish (Shipped: 2026-03-27)

**Delivered:** AutoQueue merged into Settings, API token reveal/hide, Triggarr-style toasts.

**Key accomplishments:**

- AutoQueue page deleted — pattern management now in Settings AutoQueue card
- API token visible in Settings Security card with reveal/hide/copy (R017 complete)
- Triggarr-style toasts with type icons and slide-in animation (R040 complete)
- Stale gsd/* branches cleaned up, CI green

**Slices:** 2

---

## M009: Full Codebase Deep Review Fixes (Shipped: 2026-03-28)

**Delivered:** All 55 issues from TuringMind deep review fixed — security, concurrency, frontend, code quality.

**Key accomplishments:**

- Security: LFTP escape() rejects newline/CR/null, shlex.quote for remote_scanner, credential log redaction
- Concurrency: model reads under lock, dedicated __pending_auto_deletes lock, shallow copy parent ref fixes
- Frontend: SSE subscription lifecycle, view-file index updates, pexpect TIMEOUT handling, inner Observable teardown
- Code quality: bare except narrowing, BFS deque, log levels, Optional types, version file sync
- 1,134 Python + 401 Angular tests passing, CI green, UAT passed

**Slices:** 4

---

## M010: Screenshots, Docs & v4.0.0 Release (Shipped: 2026-03-28)

**Delivered:** Fresh screenshots, documentation updates, and v4.0.0 major release.

**Key accomplishments:**

- Screenshots captured via headless Playwright from live instance
- README.md and docs site updated with new screenshots
- Version bumped to 4.0.0 (major: UI redesign + security hardening scope)
- GitHub release v4.0.0 with categorized changelog
- Docker `:latest` + Deb packages published for amd64/arm64

**Tag:** v4.0.0 (subsequently v4.0.1, v4.0.2 for CI/dependency fixes)

---

## v4.0.1 Hotfix (Shipped: ~2026-03-29)

**Delivered:** Override lodash to ^4.18.0 for security alerts #39/#40.

**Tag:** v4.0.1

---

## v4.0.2 Hotfix (Shipped: ~2026-04-01)

**Delivered:** CI lint job (ruff + eslint), `:main` tag restricted to stable releases, vite security override.

**Tag:** v4.0.2

---
