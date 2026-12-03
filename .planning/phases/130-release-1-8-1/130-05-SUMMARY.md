---
phase: 130-release-1-8-1
plan: 05
status: complete
subsystem: release
tags: [release, sandbox-smoke, padded-key, sonarr-v4, radarr, queue-check, clean-shutdown, owner-go-ahead]
requires:
  - "130-04 (RELEASE_DIGEST sha256:0e832764…, wud paused)"
provides:
  - "Nine PASS smoke verdicts on ghcr.io/thejuran/seedsyncarr:1.8.1@sha256:0e832764d2652704ce32eac042dc614d4a58c7081d1f56db0ccc99b6fda34cba"
  - "Sandbox restored exactly (SANDBOX_RESTORED ok, L0_VERIFY ok); copied production Radarr key removed"
  - "Owner go-ahead: DEPLOY_DECISION=deploy, QUEUE_CHECK_METHOD=probe"
affects:
  - "130-06 (production deploy by the smoked digest, with the real queue probe)"
decisions:
  - "Owner reply verbatim: \"Deploy now (Recommended)\" -> DEPLOY_DECISION=deploy, QUEUE_CHECK_METHOD=probe"
  - "Go-ahead recorded by the orchestrator, which received it directly from the owner (same handling as 130-04)"
metrics:
  duration: "about 15 min of smoke work (2026-11-22), plus the wait for the owner (reply 2026-11-29)"
  completed: 2026-11-29
  tasks: 3
---

# Plan 130-05 Summary: sandbox smoke of the published 1.8.1 image

## Result

The standing sandbox `seedsyncarr-test` was upgraded in place from 1.8.0 to the exact published
image, `1.8.1@sha256:0e832764…`. All nine checks passed:

| # | Check | Result |
|---|---|---|
| 1 | Upgrade and start on the existing 1.8.0 settings | PASS |
| 2 | Sonarr v4 (4.0.20) key saved with padding: stored trimmed, test and queue work | PASS |
| 3 | Radarr key saved with padding (production key copied in temporarily) | PASS |
| 4 | Queue check: Sonarr alone, then Sonarr + Radarr, no errors | PASS |
| 5 | One real transfer from the seedbox, byte-identical | PASS |
| 6 | Container stop/start: clean, about 3.6 s, no shutdown errors | PASS |
| 7 | In-app restart: clean, back on the same port | PASS |
| 8 | No secrets in the startup log | PASS |
| 9 | Teardown and exact restore (`SANDBOX_RESTORED ok`, `L0_VERIFY ok`; production Radarr key removed) | PASS |

SMOKE_IMAGE_ID=sha256:ad6ffe67ad4943826ea94d28de1c5a05b33208039c75434674194d17282b787d

NAS capture dir: `/volume1/docker/v5test/results/smoke130-20261122T205737Z`. It now holds only
the four harness files, `state.env` and `l0.fingerprint`.

## Known limits

- The queue checks used test files that Sonarr and Radarr do not know about. That proves the queue
  requests work, but it is not a full live import.
- Auto-delete and webhooks were not re-tested, because 1.8.1 did not change them.
- The container stop time was derived from two timestamps rather than timed directly.

## Owner go-ahead (D-16 checkpoint 2)

Verbatim: **"Deploy now (Recommended)"**, given 2026-11-29 in a question dialog in the owner's
session, after the plain-terms packet.

- DEPLOY_DECISION=deploy
- QUEUE_CHECK_METHOD=probe

## State at end of plan

- **Production:** untouched on 1.8.0, with the same container ID and start time throughout.
- **wud:** `exited`.
- **Commits:** all on local `main`, not pushed.
- **REL-08:** not marked complete.

## Self-Check: PASSED
