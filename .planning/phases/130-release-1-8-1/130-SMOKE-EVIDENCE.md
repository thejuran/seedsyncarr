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
