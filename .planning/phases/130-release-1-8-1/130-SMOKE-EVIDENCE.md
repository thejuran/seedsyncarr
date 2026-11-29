# Phase 130 Release 1.8.1 — Sandbox Smoke Evidence (Plan 130-05)

Only field names, counts, HTTP codes, status words, digests and sha256 SAME/DIFFERENT results are recorded. No credential value appears in this file.

Times are UTC host times from the NAS unless marked otherwise. The sandbox app log
(`/volume1/docker/v5test/seedsyncarr/log/seedsyncarr.log`) is written in NAS local time
(UTC-5 today), offset re-derived this session: host `15:57:30 -05` / `20:57:30Z`, last
log line `15:57:18` (MemoryMonitor, 5-minute cadence), so app-log time = host local time
(offset 0 against local, -5 h against UTC). The "+1 h" offset noted for production does not
apply to the sandbox.

### Harness files (sha256)

Host time 2026-11-22T20:57:37Z. Copied into the capture dir with `ssh nas 'cat > ...'`
(scp is refused by the NAS SFTP subsystem) and re-hashed there; NAS and repo hashes are equal.

| File | sha256 |
|------|--------|
| `130-teardown.sh` | `e3c724413585ddd71be7f686a9b342dc4c2139469287b61e38ff8e8b33ed39b2` |
| `130-padded-key-post.sh` | `6ab1cabff335a6508078b154dcee6f9e26bd996ceb8232538c5df4eb56a23a31` |
| `130-l0-fingerprint.sh` | `ec0be876ea1d97c2f128753de1a2f812596bf421617ea088d176c1c25d5b2270` |
| `126-extract_secrets.py` | `c35768d7effedb6e3be2922b6ac59cb5c818b4448138c7f135ee179cdbbbaef6` (equals the 126-recorded value, begins `c35768d7`) |

### Step 0: preconditions and pre-smoke capture

Host time 2026-11-22T20:57:16Z (read-only):

```
wud: exited
P0 (production): 34470550b27f231b8acd67543e3336aaa4b3a131e2e099aaeb7408370d0dca39 \
  ghcr.io/thejuran/seedsyncarr:1.8.0@sha256:6e8d453f15865d7d9f68f8d8d42e8daccbe49f6fe888f3b1e3c1fe4fe4879aa7 \
  2026-11-20T00:25:51.31866987Z running
sandbox .Config.Image: ghcr.io/thejuran/seedsyncarr:1.8.0@sha256:6e8d453f15865d7d9f68f8d8d42e8daccbe49f6fe888f3b1e3c1fe4fe4879aa7
sandbox image ID:      sha256:12fba7858e2b84e5578753e340d5ebe8fd4703f62873ecb84f35ba5b35e79309
sandbox container Id:  419ac1ea5580... StartedAt 2026-11-20T00:23:14.809649991Z running
sandbox mounts:        /volume1/docker/v5test/seedsyncarr -> /config (rw)
                       /volume1/data/v5test/torrents -> /downloads (rw)
app log file:          /volume1/docker/v5test/seedsyncarr/log/seedsyncarr.log (under the config mount)
compose image line:    line 20, inode 103034916, mode 777 jule1651:users
api_token set:         no   (.general.api_token empty)
encryption at rest:    off  (.encryption.enabled false)
autoqueue:             enabled=true patterns_only=false (patterns not consulted; pattern count n/a)
sonarr_url:            http://sonarr-v5:8989 ; sonarr.enabled true
radarr_url:            empty ; radarr.enabled false
lftp remote_path:      /home/jules1651/v5test (nyx.usbx.me) ; local_path /downloads
status:                up=true err=null scan_failed=false
NAS jq:                jq-1.5
```

Difference from the interfaces block: the api_token field lives under `.general`, not `.web`
(checked there; not set). No command had to change.

CAPTURE_DIR=/volume1/docker/v5test/results/smoke130-20261122T205737Z

(mode 700; harness copied in, sha256 as above.)

Restorability precheck (host 2026-11-22T20:57:45Z), before the capture and before any change:

```
$ env -u L0_TEST_JSON -u L0_TEST_PORT bash 130-l0-fingerprint.sh precheck <D>
sonarr.sonarr_api_key RESTORABLE
radarr.radarr_api_key EMPTY
L0_PRECHECK ok
rc=0
```

No `L0_TEST_HOOK active` line.

Pre-smoke capture (host 2026-11-22T20:57:52Z):

```
$ env -u L0_TEST_JSON -u L0_TEST_PORT bash 130-l0-fingerprint.sh capture <D>
L0_CAPTURE ok fields=6
sonarr.enabled SET
sonarr.sonarr_url SET
sonarr.sonarr_api_key SET
radarr.enabled SET
radarr.radarr_url EMPTY
radarr.radarr_api_key EMPTY
rc=0
```

`state.env` (no secret in it):

```
IMAGE_PIN_L0=ghcr.io/thejuran/seedsyncarr:1.8.0@sha256:6e8d453f15865d7d9f68f8d8d42e8daccbe49f6fe888f3b1e3c1fe4fe4879aa7
SONARR_URL_L0=http://sonarr-v5:8989
SONARR_ENABLED_L0=true
RADARR_URL_L0=
RADARR_ENABLED_L0=false
```

`sonarr_key.l0` (0600, non-empty, one line) and `radarr_key.l0` (0600, 0 content characters)
written by single-field reads, never echoed. `l0.fingerprint` 0600.

EMPTY fields at start: `radarr.radarr_url`, `radarr.radarr_api_key` (Radarr disabled and
unconfigured, the expected state). Sonarr enabled, with URL and key (sonarr-v5 wiring).

### Teardown dry run

Host 2026-11-22T20:57:56Z, against `<D>-dry` (mode 700, teardown copied in, no `state.env`):

```
$ bash <D>-dry/130-teardown.sh <D>-dry
WAIT server/status ok
IMAGE current=ghcr.io/thejuran/seedsyncarr:1.8.0@sha256:6e8d453f15865d7d9f68f8d8d42e8daccbe49f6fe888f3b1e3c1fe4fe4879aa7
RESTORED sonarr_url ok (not set this session)
RESTORED sonarr_enabled ok (not set this session)
RESTORED radarr_url ok (not set this session)
RESTORED radarr_enabled ok (not set this session)
RESTORED sonarr_api_key ok (not set this session)
RESTORED radarr_api_key ok (not set this session)
REMOVED synth roots count=0 refused=0
REMOVED probe containers count=0 refused=0
REMOVED probe dirs count=0 refused=0
SANDBOX_RESTORED ok
rc=0
$ env -u L0_TEST_JSON -u L0_TEST_PORT bash 130-l0-fingerprint.sh verify <D>
sonarr.enabled SAME
sonarr.sonarr_url SAME
sonarr.sonarr_api_key SAME
radarr.enabled SAME
radarr.radarr_url SAME
radarr.radarr_api_key SAME
L0_VERIFY ok
```

No `FAIL`, `REFUSED` or `DISK_CLEAR_REQUIRED` line. `<D>-dry` removed (confirmed absent).

## Build under test

- **Image:** `ghcr.io/thejuran/seedsyncarr:1.8.1@sha256:0e832764d2652704ce32eac042dc614d4a58c7081d1f56db0ccc99b6fda34cba`
- **RELEASE_DIGEST source:** `130-REL-EVIDENCE.md` / `130-04-SUMMARY.md`.
- **Re-resolved** (host 2026-11-22T20:58:00Z) with method B (anonymous GHCR pull token, not
  recorded; `HEAD /v2/thejuran/seedsyncarr/manifests/1.8.1`, OCI index Accept header):
  `docker-content-digest: sha256:0e832764d2652704ce32eac042dc614d4a58c7081d1f56db0ccc99b6fda34cba`.
  Identical to the recorded value; it has not moved.

## Sandbox smoke (Plan 130-05)

### Sandbox upgrade in place (D-09)

Host 2026-11-22T20:58:37Z. Inode-preserving edit of the `seedsyncarr-test` image line in
`/volume1/docker/v5test/docker-compose.yml` (exactly one matching old line required; `sed` to a
temp file in the capture dir, `cat` back; no other line touched, labels untouched):

```
INODE before=103034916 after=103034916
20:    image: ghcr.io/thejuran/seedsyncarr:1.8.1@sha256:0e832764d2652704ce32eac042dc614d4a58c7081d1f56db0ccc99b6fda34cba
mode/owner after: 777 jule1651:users (unchanged)
```

Replaced pin: ghcr.io/thejuran/seedsyncarr:1.8.0@sha256:6e8d453f15865d7d9f68f8d8d42e8daccbe49f6fe888f3b1e3c1fe4fe4879aa7 (IMAGE_PIN_L0)

Host 2026-11-22T20:58:40Z to 20:59:19Z:

```
$ sudo /usr/local/bin/docker compose pull seedsyncarr-test
 seedsyncarr-test Pulled
$ sudo /usr/local/bin/docker compose up -d seedsyncarr-test
 Container seedsyncarr-test  Recreate
 Container seedsyncarr-test  Recreated
 Container seedsyncarr-test  Starting
 Container seedsyncarr-test  Started
```

```
.Config.Image: ghcr.io/thejuran/seedsyncarr:1.8.1@sha256:0e832764d2652704ce32eac042dc614d4a58c7081d1f56db0ccc99b6fda34cba
.Image (id):   sha256:ad6ffe67ad4943826ea94d28de1c5a05b33208039c75434674194d17282b787d
RepoDigests:   ["ghcr.io/thejuran/seedsyncarr@sha256:0e832764d2652704ce32eac042dc614d4a58c7081d1f56db0ccc99b6fda34cba"]
container Id:  e3c4c618a5ab... StartedAt 2026-11-22T20:59:19.36563355Z (epoch 1795381159) running
```

SMOKE_IMAGE_ID=sha256:ad6ffe67ad4943826ea94d28de1c5a05b33208039c75434674194d17282b787d

RepoDigests contain RELEASE_DIGEST exactly. The 1.8.0 container stopped cleanly during the
recreate (app log 15:59:06 to 15:59:10 local: `Caught signal SIGTERM`, `Exiting Seedsyncarr`,
`Exited controller`, `Exited successfully`).

Start on the existing settings (nothing in `settings.cfg` changed for the upgrade):

```
up after 4 polls; {"up":true,"err":null,"scan_failed":false,"scan_time":"1795381170.25472"}
scan_time 1795381170 >= container start epoch 1795381159
docker logs since start: 16 lines; "Starting SeedSyncarr" count=1; Traceback count=0
2026-11-22 15:59:29,592 - INFO - seedsyncarr (MainProcess/MainThread) - Starting SeedSyncarr
```

P1 (production, host 2026-11-22T20:59:43Z):
`34470550b27f231b8acd67543e3336aaa4b3a131e2e099aaeb7408370d0dca39 ghcr.io/thejuran/seedsyncarr:1.8.0@sha256:6e8d453f15865d7d9f68f8d8d42e8daccbe49f6fe888f3b1e3c1fe4fe4879aa7 2026-11-20T00:25:51.31866987Z running`
(equals P0).

Verdict, upgrade and start: **PASS**

### Sonarr v4 padded key (D-10, D-11)

`sonarr-v4` (linuxserver/sonarr:4.0.20, config `/volume1/docker/v4test/sonarr`, same Docker
network `docker_default` as the sandbox). Its `<ApiKey>` extracted straight into
`sonarr_v4.key` (0600, 1 line, 32 characters). Compared with the sandbox pre-smoke key by
sha256: DIFFERENT (the sandbox was wired to sonarr-v5).

`SONARR_KEY_SET=1` and `SONARR_URL_SET=1` appended to `state.env` before any change.
`sonarr.enabled` was already `true` (Step 0), so `SONARR_ENABLED_SET` was not needed.
`radarr.enabled` was already `false` (Step 0), so nothing was changed for Radarr and
`RADARR_ENABLED_SET` was not written at this step.

Host 2026-11-22T21:00:05Z (app-log local 16:00:05):

```
sonarr_url set (http://sonarr-v4:8989): HTTP=200
$ bash 130-padded-key-post.sh <D> sonarr sonarr_api_key <D>/sonarr_v4.key     # "  <key> \t"
HTTP=200
rc=0
$ curl -s .../server/config/sonarr/test-connection
{"success":true,"version":"4.0.20.3014"}
read .sonarr.enabled=true
read .radarr.enabled=false
read .sonarr.sonarr_url=http://sonarr-v4:8989
stored sonarr_api_key vs unpadded sonarr-v4 key (sha256): SAME len=32
```

The key was sent with two leading spaces and a trailing space and tab through
`POST /server/config/set` (the Settings page route), accepted with 200, stored trimmed
(32 characters, sha256 equal to the clean key) and Test Connection succeeds on Sonarr 4.x.
Sonarr is the sole enabled Arr for the next step (both reads recorded before the first root).

Verdict, Sonarr v4 padded key: **PASS**

### Queue check, Sonarr only

`SYNTH_ROOTS=SSA130.Smoke.S01` appended to `state.env` first. Host 2026-11-22T21:00:17Z: on the
seedbox, built in `/home/jules1651/ssa130-stage/` with `head -c` from `/dev/urandom`, then `mv`
into `/home/jules1651/v5test/`:

```
remote sha256 SSA130.Smoke.S01E01.mkv (8388608 bytes): 3e8c80f7c354282dca63ed6124c3a395f6b81782c7f441cd9f733e4457f8f0cb
```

```
2026-11-22 16:02:04,609 - INFO - seedsyncarr.CompletionGate (MainProcess/ControllerJob) - Completion hold for 'SSA130.Smoke.S01': No matching queue entry
```

Failure counts since the Sonarr padded save (app log from 16:00:05 local; container log
stdout+stderr from 21:00:05Z):

| String | app log | container log |
|---|---|---|
| `queue check failed` | 0 | 0 |
| `queue check skipped` | 0 | 0 |
| `unavailable` (case-insensitive) | 0 | 0 |
| `Traceback` | 0 | 0 |
| ` - ERROR - ` | 0 | 0 |

With Radarr disabled, this hold verdict rests on Sonarr v4's queue answer alone, fetched with
the key that was saved padded.

### Radarr padded key (D-10, D-11)

Production Radarr's key read read-only from `/volume1/docker/radarr/config.xml` (host file;
the `radarr` container was not touched) into `radarr.key` (0600, 1 line, 32 characters).
`RADARR_KEY_SET=1`, `RADARR_URL_SET=1`, `RADARR_ENABLED_SET=1` appended to `state.env` first
(`radarr_key.l0` already held the empty pre-smoke value).

Host 2026-11-22T21:02:35Z (app-log local 16:02:35):

```
radarr_url set (http://radarr:7878): HTTP=200
$ bash 130-padded-key-post.sh <D> radarr radarr_api_key <D>/radarr.key        # "  <key> \t"
HTTP=200
rc=0
radarr enabled set (true): HTTP=200
$ curl -s .../server/config/radarr/test-connection
{"success":true,"version":"7.0.3.10918"}
read .sonarr.enabled=true
read .radarr.enabled=true
read .radarr.radarr_url=http://radarr:7878
stored radarr_api_key vs unpadded radarr key (sha256): SAME len=32
```

Only read requests reach production Radarr (Test Connection and queue reads).

Verdict, Radarr padded key: **PASS**

### Queue check, both Arrs

`SYNTH_ROOTS=SSA130.Smoke.S01 SSA130.SmokeMovie.2026` appended first. Host 2026-11-22T21:02:44Z:

```
remote sha256 SSA130.SmokeMovie.2026.mkv (16777216 bytes): 21a841f7946605087b19597bdb44a224e997774d55247eb061cb6545f1d63381
```

```
2026-11-22 16:04:33,979 - INFO - seedsyncarr.CompletionGate (MainProcess/ControllerJob) - Completion hold for 'SSA130.SmokeMovie.2026': No matching queue entry
```

Failure counts since the Radarr padded save (app log from 16:02:35 local; container log from
21:02:35Z), and again for the whole window since the Sonarr save:

| String | since Radarr save: app / container | since Sonarr save: app / container |
|---|---|---|
| `queue check failed` | 0 / 0 | 0 / 0 |
| `queue check skipped` | 0 / 0 | 0 / 0 |
| `unavailable` | 0 / 0 | 0 / 0 |
| `Traceback` | 0 / 0 | 0 / 0 |
| ` - ERROR - ` | 0 / 0 | 0 / 0 |

With both Arrs enabled, `No matching queue entry` is reachable only when both the Sonarr v4
and the Radarr queue fetches succeeded with the keys saved padded.

Verdict, queue check: **PASS**

### Real transfer (D-10)

Host 2026-11-22T21:04:53Z:

```
$ curl -s -X POST "http://127.0.0.1:8801/server/command/queue/SSA130.Smoke.S01?release_unverified=true"
Queued file 'SSA130.Smoke.S01'
```

```
2026-11-22 16:04:54,408 - INFO - seedsyncarr.Controller (MainProcess/ControllerJob) - Received command Action.QUEUE for file SSA130.Smoke.S01
2026-11-22 16:04:54,408 - WARNING - seedsyncarr.Controller.CommandProcessor (MainProcess/ControllerJob) - Manual release of unverified 'SSA130.Smoke.S01' (No matching queue entry); source-completion check bypassed for this transfer only
2026-11-22 16:04:54,532 - INFO - seedsyncarr.CompletionGate (MainProcess/ControllerJob) - Completion hold dropped for 'SSA130.Smoke.S01' (no longer a queue candidate)
2026-11-22 16:04:55,380 - WARNING - ActiveScanner.ActiveScanner (ActiveScanner/ActiveScanner) - Path does not exist: /downloads/SSA130.Smoke.S01
```

(The `ActiveScanner` warning is the active scanner looking for the local copy in the second
before lftp created it; the file was present moments later.)

```
local sha256 /downloads/SSA130.Smoke.S01/SSA130.Smoke.S01E01.mkv: 3e8c80f7c354282dca63ed6124c3a395f6b81782c7f441cd9f733e4457f8f0cb  (= remote)
model (from /server/stream): SSA130.Smoke.S01 state "downloaded" remote_size 8388608 local_size 8388608
                             SSA130.Smoke.S01E01.mkv state "downloaded" remote_size 8388608 local_size 8388608
                             SSA130.SmokeMovie.2026 state "default" local_size null (still held, not transferred)
```

Auto-delete and webhook checks were not re-run (D-10).

Verdict, real transfer: **PASS**

### Production fingerprint P2

Host 2026-11-22T21:05:18Z:
`34470550b27f231b8acd67543e3336aaa4b3a131e2e099aaeb7408370d0dca39 ghcr.io/thejuran/seedsyncarr:1.8.0@sha256:6e8d453f15865d7d9f68f8d8d42e8daccbe49f6fe888f3b1e3c1fe4fe4879aa7 2026-11-20T00:25:51.31866987Z running`
(equals P0). wud: exited.

### Container stop and start (D-10, Phase 129 D-08)

Marker host 2026-11-22T21:06:15Z (app-log local 16:06:15). `sudo /usr/local/bin/docker stop seedsyncarr-test`
issued at about 21:06:16Z:

```
stop duration: about 3.6 s (stop issued ~21:06:16Z after a 1 s sleep past the marker; .State.FinishedAt 21:06:19.588Z;
               SIGTERM logged 16:06:16.992, Exited successfully 16:06:19.392). `bc` is not installed on the NAS, so the
               in-script subtraction printed nothing; the duration is derived from the two timestamps. Under 10 s.
ExitCode=0 OOMKilled=false Status=exited FinishedAt=2026-11-22T21:06:19.588406894Z
```

Shutdown sequence, identical in `docker logs` (stdout+stderr) and the app log file, in order:

```
2026-11-22 16:06:16,992 - INFO - seedsyncarr (MainProcess/MainThread) - Caught signal SIGTERM
2026-11-22 16:06:16,993 - INFO - seedsyncarr (MainProcess/MainThread) - Exiting Seedsyncarr
2026-11-22 16:06:17,916 - INFO - seedsyncarr.Controller (MainProcess/ControllerJob) - Exited controller
2026-11-22 16:06:19,392 - INFO - seedsyncarr (MainProcess/MainThread) - Exited successfully
```

Start (host 21:06:29Z): `StartedAt=2026-11-22T21:06:31.439559531Z` (epoch 1795381591).

```
2026-11-22 16:06:39,718 - INFO - seedsyncarr (MainProcess/MainThread) - Starting SeedSyncarr
up+scan after 4 polls: {"up":true,"err":null,"scan_failed":false,"scan_time":"1795381600.356863"}   (>= 1795381591)
```

Forbidden strings since the marker (app log 13 lines, container log 20 lines):

| String | app log | container log |
|---|---|---|
| `Error stopping web app during web service cleanup` | 0 | 0 |
| `Error stopping web server during web service cleanup` | 0 | 0 |
| `Error joining web server thread during web service cleanup` | 0 | 0 |
| `Web server did not stop within 5.0 seconds; continuing shutdown` | 0 | 0 |
| `Address already in use` | 0 | 0 |
| `Errno 98` | 0 | 0 |
| `Exception in thread` | 0 | 0 |
| `Traceback` | 0 | 0 |

No other WARNING/ERROR line in the window (the two `[SECURITY] No API token` start-up warnings
excluded; the sandbox has no api_token by design).

Verdict, container stop and start: **PASS**

### In-app restart (D-10, Phase 129 port-release path)

`StartedAt` before: `2026-11-22T21:06:31.439559531Z`. Marker host 2026-11-22T21:06:56Z (local
16:06:56). `curl -X POST http://127.0.0.1:8801/server/command/restart` -> `HTTP=200` (restart
epoch 1795381617).

```
2026-11-22 16:06:57,758 - INFO - seedsyncarr.ServerActionHandler (MainProcess/worker 2) - Received a restart action
2026-11-22 16:06:57,849 - INFO - seedsyncarr (MainProcess/MainThread) - Exiting Seedsyncarr
2026-11-22 16:07:02,403 - INFO - seedsyncarr.Controller (MainProcess/ControllerJob) - Exited controller
2026-11-22 16:07:03,069 - INFO - seedsyncarr (MainProcess/MainThread) - Restarting (auto=False, reset=False, consecutive=0/3)...
2026-11-22 16:07:03,074 - INFO - seedsyncarr (MainProcess/MainThread) - Starting SeedSyncarr
```

(The same five lines appear in `docker logs` and in the app log file.)

```
up+scan after 3 polls: {"up":true,"err":null,"scan_failed":false,"scan_time":"1795381623.690024"}   (>= 1795381617)
later scan (host 21:07:41Z): {"up":true,"scan_failed":false,"scan_time":"1795381653.69093"}
StartedAt after: 2026-11-22T21:06:31.439559531Z  -> unchanged; RestartCount=0; Status=running
```

Docker did not restart the container; the process restarted itself and the status endpoint
answered up again on the same port (8801 on the host, 8800 in the container), so the old web
server released its port before the new one bound.

Forbidden strings since the marker (app log 12 lines, container log 15 lines):

| String | app log | container log |
|---|---|---|
| `Error stopping web app during web service cleanup` | 0 | 0 |
| `Error stopping web server during web service cleanup` | 0 | 0 |
| `Error joining web server thread during web service cleanup` | 0 | 0 |
| `Web server did not stop within 5.0 seconds; continuing shutdown` | 0 | 0 |
| `Address already in use` | 0 | 0 |
| `Errno 98` | 0 | 0 |
| `Exception in thread` | 0 | 0 |
| `Traceback` | 0 | 0 |

Verdict, in-app restart: **PASS**

### Stored trimmed (count-only)

Encryption at rest is off on the sandbox. Host 2026-11-22T21:07:26Z, `settings.cfg` last
written 16:07:02 local (by the in-app restart). Each on-disk key value extracted from its own
section into a 0600 temp file, compared with the clean key file, temp files removed:

```
on-disk sonarr key: len=32 expected_len=32 sha256 SAME
on-disk radarr key: len=32 expected_len=32 sha256 SAME
```

Both keys are stored without the padding. After both restarts, Test Connection once each:

```
sonarr test-connection: {"success":true,"version":"4.0.20.3014"}
radarr test-connection: {"success":true,"version":"7.0.3.10918"}
```

### No secrets in a fresh start's log

Host 2026-11-22T21:07:49Z, temp dir (mode 700) inside the capture dir:

```
$ sudo /usr/local/bin/docker run --rm -i --read-only --network none --cap-drop ALL --user 1026:100 \
    -v /volume1/docker/v5test/seedsyncarr:/c:ro --entrypoint python3 -w /app/python \
    ghcr.io/thejuran/seedsyncarr:1.8.1@sha256:0e832764d2652704ce32eac042dc614d4a58c7081d1f56db0ccc99b6fda34cba - \
    < 126-extract_secrets.py > "$T/values" 2> "$T/fields"
extractor rc=0
FIELDS General.webhook_secret Lftp.remote_password Sonarr.sonarr_api_key Radarr.radarr_api_key N=4 LINES=4
values: wc -l=4
$ sudo /usr/local/bin/docker logs seedsyncarr-test --since 2026-11-22T21:06:31Z > "$T/log" 2>&1   # step 1 start
log lines=37 ; "Config ready at" count=1
$ grep -cFf "$T/values" "$T/log"
0   (grep rc=1)
```

Temp dir removed (confirmed). The log covers the container start and the in-app restart.

Verdict, no secrets in log: **PASS**

### Teardown and exact restore (D-11)

**(a) First teardown run** (host 2026-11-22T21:08:07Z):

```
$ bash 130-teardown.sh <D>
WAIT server/status ok
IMAGE current=ghcr.io/thejuran/seedsyncarr:1.8.1@sha256:0e832764d2652704ce32eac042dc614d4a58c7081d1f56db0ccc99b6fda34cba
RESTORED sonarr_url ok
RESTORED sonarr_enabled ok (not set this session)
RESTORED radarr_url DISK_CLEAR_REQUIRED (original was empty; the API cannot clear it)
RESTORED radarr_enabled ok
RESTORED sonarr_api_key ok
RESTORED radarr_api_key DISK_CLEAR_REQUIRED (original was empty; the API cannot clear it)
REMOVED synth roots count=2 refused=0
REMOVED probe containers count=0 refused=0
REMOVED probe dirs count=0 refused=0
SANDBOX_RESTORED PENDING_DISK_CLEAR radarr_url,radarr_api_key
rc=3
```

No `FAIL` or `REFUSED` line. Listing after the run: `sonarr_key.l0`, `radarr_key.l0`,
`sonarr_v4.key`, `radarr.key`, `state.env`, `l0.fingerprint` all present, mode 600.

**(b) On-disk clear** of exactly `radarr_url` and `radarr_api_key` (host 21:08:34Z to 21:08:55Z):
the empty form was taken from the sandbox's own earlier settings files (`radarr_url = ` /
`radarr_api_key = `, configparser's empty value).

```
stopped: exited ExitCode=0                     (seedsyncarr-test only)
backup: settings.cfg.bak.20261122T210839Z 600  (same directory)
before: inode=103178594 mode=600 owner=jule1651:users lines=61
changed lines: 2 (names: radarr_url radarr_api_key)   ([Radarr] section only; awk to temp, cat back)
after:  inode=103178594 mode=600 owner=jule1651:users lines=61
[Radarr]: enabled value_len=6 (" False"), radarr_url value_len=1, radarr_api_key value_len=1 (empty after the separator)
status up after 4 polls ; radarr.enabled=false
```

(The app itself rewrites `settings.cfg` by temp-file-and-rename when it persists, so the inode
differs from the one seen before the first teardown; the on-disk clear itself preserved the
inode.) Forbidden strings across this stop/start window (from 16:08:34 local): all eight 0 in
both logs.

**(c) Second teardown run, fresh `ssh nas` session** (host 2026-11-22T21:09:00Z):

```
WAIT server/status ok
IMAGE current=ghcr.io/thejuran/seedsyncarr:1.8.1@sha256:0e832764d2652704ce32eac042dc614d4a58c7081d1f56db0ccc99b6fda34cba
RESTORED sonarr_url ok (not set this session)
RESTORED sonarr_enabled ok (not set this session)
RESTORED radarr_url ok
RESTORED radarr_enabled ok (not set this session)
RESTORED sonarr_api_key ok (not set this session)
RESTORED radarr_api_key ok
REMOVED synth roots count=2 refused=0
REMOVED probe containers count=0 refused=0
REMOVED probe dirs count=0 refused=0
SANDBOX_RESTORED ok
rc=0
```

Listing (names and modes only), separate fresh session:

```
sonarr_key.l0 present mode=600
radarr_key.l0 present mode=600
sonarr_v4.key present mode=600
radarr.key present mode=600
state.env present mode=600
l0.fingerprint present mode=600
capture dir mode=700
```

**(d) Exact-value proof, another fresh session** (host 2026-11-22T21:09:11Z):

```
$ env -u L0_TEST_JSON -u L0_TEST_PORT bash 130-l0-fingerprint.sh verify <D>
sonarr.enabled SAME
sonarr.sonarr_url SAME
sonarr.sonarr_api_key SAME
radarr.enabled SAME
radarr.radarr_url SAME
radarr.radarr_api_key SAME
L0_VERIFY ok
rc=0
```

No `L0_TEST_HOOK active` line in any fingerprint run of this smoke; no `L0_READ FAIL`.

**(e) Production Radarr key residue:** sandbox Radarr key: EMPTY (as before the smoke). The
Step 0 capture showed `radarr.radarr_api_key EMPTY` and (d) shows it `SAME`, so the sandbox
holds no Radarr key; the on-disk line is empty too.

**(f) After `L0_VERIFY ok` only** (between 21:09:11Z and 21:09:48Z): `settings.cfg.bak.20261122T210839Z`
removed with `shred -u` (confirmed absent; no `settings.cfg.bak*` left in the config dir);
`sonarr_v4.key`, `radarr.key`, `sonarr_key.l0`, `radarr_key.l0` removed with `shred -u`.
Capture dir now holds only the four harness files, `l0.fingerprint` and `state.env` (all 600);
`.key`/`.l0` count 0.

**(g)** Host 2026-11-22T21:09:48Z:

```
seedsyncarr-test: ghcr.io/thejuran/seedsyncarr:1.8.1@sha256:0e832764d2652704ce32eac042dc614d4a58c7081d1f56db0ccc99b6fda34cba sha256:ad6ffe67ad49... running
compose line 20: image: ghcr.io/thejuran/seedsyncarr:1.8.1@sha256:0e832764d2652704ce32eac042dc614d4a58c7081d1f56db0ccc99b6fda34cba
status: {"up":true,"err":null,"scan_failed":false}
local SSA130 entries (/downloads and staging): 0
seedbox SSA130 entries in /home/jules1651/v5test: 0 ; ssa130-stage dir: absent
```

Verdict, teardown and restore: **PASS**

### Production fingerprint P3

Host 2026-11-22T21:09:48Z:
`34470550b27f231b8acd67543e3336aaa4b3a131e2e099aaeb7408370d0dca39 ghcr.io/thejuran/seedsyncarr:1.8.0@sha256:6e8d453f15865d7d9f68f8d8d42e8daccbe49f6fe888f3b1e3c1fe4fe4879aa7 2026-11-20T00:25:51.31866987Z running`

Identical to P0, P1 and P2. wud: exited. Production was only fingerprinted, never written.

## Residual limitations

- The queue checks used synthetic roots that neither Sonarr nor Radarr has in its queue, so they
  prove that both Arr queue requests succeed with the keys saved padded (and stored trimmed); they
  are not a full live import.
- Auto-delete and the webhook paths were not re-run, because 1.8.1 did not change them (D-10).
- Production Radarr was only read (Test Connection and queue reads, plus a host-side read of its
  `config.xml` for the key); the `radarr` container was never stopped, started or exec'd into.
- The container stop duration was derived from two timestamps (the NAS has no `bc`), not timed
  directly; both bound it at about 3.6 s, well under Docker's 10 s grace.

## Smoke verdict summary

| # | Check | Verdict |
|---|-------|---------|
| 1 | Upgrade and start | **PASS** |
| 2 | Sonarr v4 padded key | **PASS** |
| 3 | Radarr padded key | **PASS** |
| 4 | Queue check | **PASS** |
| 5 | Real transfer | **PASS** |
| 6 | Container stop and start | **PASS** |
| 7 | In-app restart | **PASS** |
| 8 | No secrets in log | **PASS** |
| 9 | Teardown and restore | **PASS** |

All nine checks pass on the exact published 1.8.1 digest
(`sha256:0e832764d2652704ce32eac042dc614d4a58c7081d1f56db0ccc99b6fda34cba`,
SMOKE_IMAGE_ID `sha256:ad6ffe67ad4943826ea94d28de1c5a05b33208039c75434674194d17282b787d`).
Sandbox wiring proven back at its exact pre-smoke values (six fields `SAME`), no copy of the
production Radarr key left in the sandbox, sandbox left on 1.8.1. Production unchanged (P0 to P3).

### Production probe readiness (read-only, for checkpoint 2)

Host 2026-11-22T21:10:59Z. Three single-field GET reads of production's own API on the NAS
(`http://localhost:8800/server/config/get`), each `curl --fail --max-time 15` under
`set -o pipefail` with one type-asserting `jq -er` filter; the full response was never printed or
stored.

```
read1 .autoqueue.enabled:                  rc=0 out=true
read2 .autoqueue.patterns_only:            rc=0 out=false
read3 .sonarr.enabled .radarr.enabled:     rc=0 out=true true
production: 34470550b27f... ghcr.io/thejuran/seedsyncarr:1.8.0@sha256:6e8d453f15865d7d9f68f8d8d42e8daccbe49f6fe888f3b1e3c1fe4fe4879aa7 2026-11-20T00:25:51.31866987Z running
```

Sonarr on, Radarr on, automatic queueing on, not limited to patterns.

PROD_PROBE_READY=yes

These reads changed nothing in production and created nothing on the seedbox. Snapshot only:
Plan 06 reads the same settings again immediately before creating the placeholder.

## Owner go-ahead (Plan 130-05 Task 3, 2026-11-29)

Verbatim (2026-11-29): "Deploy now (Recommended)"

How it was given: the owner answered a question dialog (AskUserQuestion) put by the orchestrator in
the owner's own session. The dialog presented the checkpoint packet in plain terms: the nine PASS
smoke results on `1.8.1@sha256:0e832764…`; the known limit (unknown-to-arr test files, not a full
live import); the deploy steps (wud stays paused, stop and back up, pin by digest, start, then
verify scan, Sonarr and Radarr reachable, queue check, nothing stuck, no secrets in the log, wud
last); the production probe placeholder `SSA130.ProdProbe.*`, which is held, not downloaded, then
deleted; a few minutes without syncing; the rollback rule to 1.8.0. Options offered: deploy now
(probe), connection tests only (deviation), later, hold. The owner picked the first.
The executor did not record this itself; the orchestrator, which received the reply directly,
records it here (same handling as 130-04, T-130-17).

Interpretation: deploy 1.8.1 to production now, with the real production queue probe.

DEPLOY_DECISION=deploy
QUEUE_CHECK_METHOD=probe
