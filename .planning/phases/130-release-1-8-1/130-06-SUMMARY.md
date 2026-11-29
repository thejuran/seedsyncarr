---
phase: 130-release-1-8-1
plan: 06
status: complete
subsystem: release
tags: [release, production-deploy, digest-pin, queue-probe, wud-restore, owner-confirmation]
requires:
  - "130-05 (nine PASS smoke verdicts; DEPLOY_DECISION=deploy, QUEUE_CHECK_METHOD=probe)"
provides:
  - "NAS production on ghcr.io/thejuran/seedsyncarr:1.8.1@sha256:0e832764d2652704ce32eac042dc614d4a58c7081d1f56db0ccc99b6fda34cba"
  - "Production queue check proven by probe (QUEUE_CHECK_RESULT=probe-pass)"
  - "wud running again; backups .pre-1.8.1-20261129-1432; rollback runbook to 1.8.0 in 130-DEPLOY-EVIDENCE.md"
  - "REL-08 complete"
decisions:
  - "Owner reply verbatim: \"check this yourself\" — owner handed the confirmation check to the orchestrator; the independent production check passed; recorded OWNER_CONFIRMATION=confirmed"
metrics:
  duration: "about 18 min deploy and verification (2026-11-29), plus the confirmation check"
  completed: 2026-11-29
  tasks: 3
---

# Plan 130-06 Summary: production deploy of 1.8.1

## What was done (Task 1, executor)

- **Fresh re-read before acting.** The NAS rebooted on 2026-11-27, but production was still on the
  1.8.0 digest. Production Sonarr is now 5.0.0; that change was made on 2026-11-21, before the
  smoke test.
- **Backups.** Settings, state files and compose were backed up as `.pre-1.8.1-20261129-1432`.
  Both 1.8.0 and 1.8.1 load them correctly.
- **Pin and recreate.** The compose file is pinned to `1.8.1@sha256:0e832764…` (no `:dev`) and
  production was recreated. Downtime was about 3 minutes. The image ID matches the smoked
  `SMOKE_IMAGE_ID`.
- **Recovery.** The first scan succeeded 26 s after start, with no warm-up error, and every later
  scan succeeded. `downloaded_files=120` carried over. Sonarr 5.0.0 and Radarr 7.0.3 both connect.
  A steady window of more than 5 minutes had 0 errors, 0 "unavailable" lines, 0 restarts and no
  stuck holds.
- **Production queue probe.** `SSA130.ProdProbe.20261129193747` was looked up in both Sonarr and
  Radarr, held rather than downloaded, then removed. Nothing reached downloads and no setting
  changed. `QUEUE_CHECK_RESULT=probe-pass`.
- **Secrets.** None of the 3 stored secrets appear in the startup log or the log files.
- **wud.** It was restarted last, only after every check above passed. It changed nothing in the
  next 3.5 minutes.

## Owner confirmation (Task 2)

Verbatim: **"check this yourself"**, given 2026-11-29 in a question dialog in the owner's session.
The owner handed the confirmation check to the orchestrator, which checked production
independently at 20:19Z:

- the image is pinned by digest, the container is running and `restarts=0`
- the served bundle shows version `1.8.1`
- `/server/status` is up, with no scan failure and the last scan 25 s earlier
- the file model is identical to the post-deploy snapshot: 975 entries (863 default, 100 deleted,
  12 downloaded) and 0 holds
- the recent log has 0 error lines
- wud is running

`OWNER_CONFIRMATION=confirmed`.

## Close-out (Task 3)

- **Final Dependabot.** 1 open alert: #110 minimatch, dev-only, declined by the owner. Six
  Dependabot PRs are open, each with its recorded reason, and none was rolled in. #158
  (mkdocs-material, opened after the tag) superseded #149.
- **STATE.md** records the merged PRs (#156 `9d89848c`, #157 `f94fc0a8`), the published digest,
  production and the sandbox both on `1.8.1@sha256:0e832764…`, wud running, and the rollback
  target.
- **REL-08** is marked complete. Its conditions held: `QUEUE_CHECK_RESULT=probe-pass` and
  `OWNER_CONFIRMATION=confirmed`.
- **Not pushed.** The post-tag planning commits are local on `main`; the owner decides when to
  push them, since pushing publishes `:dev`.

## Deviations

- **Confirmation by delegation.** The owner gave the confirmation as a delegation ("check this
  yourself") rather than the literal word "confirmed". The orchestrator's independent production
  check is recorded in the evidence alongside the verbatim reply.

## Self-Check: PASSED
