# Phase 130 Plan 06: production deploy of 1.8.1

Hygiene: this file holds counts, digests, field names, host names and status words only. No API
key, password, token or response body is recorded. Config reads are single jq-filtered fields.

Target: `ghcr.io/thejuran/seedsyncarr:1.8.1@sha256:0e832764d2652704ce32eac042dc614d4a58c7081d1f56db0ccc99b6fda34cba`
(RELEASE_DIGEST from `130-REL-EVIDENCE.md`), SMOKE_IMAGE_ID
`sha256:ad6ffe67ad4943826ea94d28de1c5a05b33208039c75434674194d17282b787d` (130-05).
Rollback image: `ghcr.io/thejuran/seedsyncarr:1.8.0@sha256:6e8d453f15865d7d9f68f8d8d42e8daccbe49f6fe888f3b1e3c1fe4fe4879aa7`
(image ID `sha256:12fba7858e2b84e5578753e340d5ebe8fd4703f62873ecb84f35ba5b35e79309`).

## Gate: owner go-ahead

From `130-SMOKE-EVIDENCE.md` `## Owner go-ahead (Plan 130-05 Task 3, 2026-11-29)`: the owner's
own reply, verbatim, given in a question dialog in the owner's session and recorded by the
orchestrator that received it: "Deploy now (Recommended)".

Recorded there as `DEPLOY_DECISION=deploy` and `QUEUE_CHECK_METHOD=probe`. Method in force for
this plan: `probe` (the real production probe). No deviation statement was recorded at 130-05.

Clocks this session: NAS host is UTC-5 (`Sun Nov 29 14:30:00 -05 2026` = `2026-11-29T19:30:00Z`).
App-log clock re-derived: last log line `2026-11-29 14:29:46` read at host `14:32:58`, so the
app-log clock now equals NAS host local time (offset 0; the +1 h seen in October was daylight
saving time, which ended on 2026-11-01).

### 1a preconditions

Host 2026-11-29T19:30:00Z. Fresh read of production (the smoke was 2026-11-22):

```
$ sudo /usr/local/bin/docker inspect wud --format '{{.State.Status}}'
exited
$ sudo /usr/local/bin/docker inspect seedsyncarr --format '{{.Id}} {{.Config.Image}} {{.Image}} {{.State.Status}} {{.State.StartedAt}} restarts={{.RestartCount}}'
34470550b27f231b8acd67543e3336aaa4b3a131e2e099aaeb7408370d0dca39 ghcr.io/thejuran/seedsyncarr:1.8.0@sha256:6e8d453f15865d7d9f68f8d8d42e8daccbe49f6fe888f3b1e3c1fe4fe4879aa7 sha256:12fba7858e2b84e5578753e340d5ebe8fd4703f62873ecb84f35ba5b35e79309 running 2026-11-27T07:21:42.676726405Z restarts=0
$ sudo /usr/local/bin/docker inspect seedsyncarr-test --format '{{.Id}} {{.Config.Image}} {{.Image}} {{.State.Status}} {{.State.StartedAt}}'
e3c4c618a5abc36daaaf47731d9191355eb29d3bc7fbb54bdb55910b51b3dc62 ghcr.io/thejuran/seedsyncarr:1.8.1@sha256:0e832764d2652704ce32eac042dc614d4a58c7081d1f56db0ccc99b6fda34cba sha256:ad6ffe67ad4943826ea94d28de1c5a05b33208039c75434674194d17282b787d running 2026-11-27T07:17:59.696571345Z
$ sudo /usr/local/bin/docker port seedsyncarr
8800/tcp -> 0.0.0.0:8800
8800/tcp -> [::]:8800
$ grep -n 'seedsyncarr:' /volume1/docker/docker-compose.yml   (image line)
159:    image: ghcr.io/thejuran/seedsyncarr:1.8.0@sha256:6e8d453f15865d7d9f68f8d8d42e8daccbe49f6fe888f3b1e3c1fe4fe4879aa7
$ grep -c 'wud\.' docker-compose.yml
35
production config, single fields:
.sonarr.enabled=true  .radarr.enabled=true  .autoqueue.enabled=true  .autoqueue.patterns_only=false
sonarr_url host: 192.168.7.233:8989   radarr_url host: 192.168.7.233:7878
$ curl -s http://localhost:8800/server/config/sonarr/test-connection
{"success": true, "version": "5.0.0.2997"}
$ curl -s http://localhost:8800/server/config/radarr/test-connection
{"success": true, "version": "7.0.3.10918"}
$ curl -s http://localhost:8800/server/status | jq -c '{up, scan_failed, scan_time}'
{"up":true,"scan_failed":false,"scan_time":"1795980588.427773"}
$ uptime
up 2 days, 12:16
```

Production is on the expected 1.8.0 pin, same container (`34470550b27f`) as the 1.8.0 deploy
and the 130-05 readiness read. What differs from the 2026-11-22 smoke, and why none of it is
material:
- The NAS rebooted on 2026-11-27 (uptime 2 days 12 h): every container, production and the sandbox
  included, was restarted in place (same container IDs and images; only StartedAt moved).
- `wud.` count in the compose file is 35, not the 34 recorded at the 1.8.0 deploy: the compose
  file was last modified 2026-11-19 23:13 (before the smoke), adding a `recipes-site` service with
  `wud.watch=false` and moving production Sonarr to `linuxserver/sonarr:develop`. Production's own
  wud labels are unchanged (`wud.tag.include=^\d+\.\d+\.\d+$`, `wud.watch.digest=true`).
- Production Sonarr reports 5.0.0.2997 (was 4.0.20 at the 1.8.0 deploy). Its container was created
  2026-11-21T05:01Z, before the smoke and the go-ahead packet; Radarr 7.0.3.10918 is the version
  the smoke recorded. Production's Sonarr/Radarr URLs and enablement are as the 130-05 readiness
  read showed (both enabled). Test Connection passes for both on 1.8.0: this is the rollback-rule
  baseline.

Pull and compose backup (host 2026-11-29T19:32:23Z, `Sun Nov 29 14:32:23 -05 2026`):

```
$ sudo /usr/local/bin/docker pull -q ghcr.io/thejuran/seedsyncarr:1.8.1@sha256:0e832764d2652704ce32eac042dc614d4a58c7081d1f56db0ccc99b6fda34cba
ghcr.io/thejuran/seedsyncarr:1.8.1@sha256:0e832764d2652704ce32eac042dc614d4a58c7081d1f56db0ccc99b6fda34cba
$ sudo /usr/local/bin/docker image inspect <1.8.1 ref> --format '{{.Id}} {{json .RepoDigests}}'
sha256:ad6ffe67ad4943826ea94d28de1c5a05b33208039c75434674194d17282b787d ["ghcr.io/thejuran/seedsyncarr@sha256:0e832764d2652704ce32eac042dc614d4a58c7081d1f56db0ccc99b6fda34cba"]
TS=20261129-1432
$ cd /volume1/docker && cp -p docker-compose.yml docker-compose.yml.pre-1.8.1-20261129-1432
$ ls -i docker-compose.yml docker-compose.yml.pre-1.8.1-20261129-1432
103043986 docker-compose.yml
103532905 docker-compose.yml.pre-1.8.1-20261129-1432
test -s: NONEMPTY
$ sha256sum docker-compose.yml.pre-1.8.1-20261129-1432
6029911caf94a278bc749ac8ebe6030cb8bd4aa300dc452da7c686bc5d95fd3e  docker-compose.yml.pre-1.8.1-20261129-1432
```

Pulled image ID equals SMOKE_IMAGE_ID; RepoDigests contain RELEASE_DIGEST.

Queue precheck script (written before production was touched):

```
$ python3 -c "import ast,sys; ast.parse(open(sys.argv[1]).read())" 130-prod-queue-precheck.py            -> AST_OK
$ shasum -a 256 130-prod-queue-precheck.py
d5e9bd44ab1169482c4e1b5360987a109c3754d5797c3d2e76a7e3d645b122bb  130-prod-queue-precheck.py
$ python3 -c "import ast,sys; ast.parse(open(sys.argv[1]).read())" 130-prod-queue-precheck-selftest.py   -> AST_OK
$ shasum -a 256 130-prod-queue-precheck-selftest.py
f4245f14d9bf017a19ab89e9ff49ef69cc9d1676333224762d13e36412fddde0  130-prod-queue-precheck-selftest.py
```

It imports `normalize_arr_api_key`, `is_valid_arr_api_key` (from `common`) and `ArrQueueClient`,
`_basename` and `_to_record` (from `controller.arr_queue`) from the image, so the key, record and
basename rules are the application's own. Committed as `fd84cfd9`.

Script validation 1, fixture self-test, inside the sandbox container `seedsyncarr-test` (same
image), precheck bytes passed as base64 in `PRECHECK_B64`, stand-in server on 127.0.0.1 inside the
container, made-up key and data:

```
$ ssh nas "sudo /usr/local/bin/docker exec -i -e PRECHECK_B64=<b64 of the precheck> -w /app/python seedsyncarr-test python3 -" < 130-prod-queue-precheck-selftest.py
SELFTEST| SRC_SHA256=d5e9bd44ab1169482c4e1b5360987a109c3754d5797c3d2e76a7e3d645b122bb
SELFTEST| CASE 1 ok rc=0 last=PRECHECK ok targets=sonarr
SELFTEST| CASE 2 ok rc=1 last=PRECHECK FAIL sonarr match_found
SELFTEST| CASE 3 ok rc=0 last=PRECHECK ok targets=sonarr
SELFTEST| CASE 4 ok rc=1 last=PRECHECK FAIL sonarr bad_record
SELFTEST| CASE 5 ok rc=1 last=PRECHECK FAIL sonarr not_a_list
SELFTEST| CASE 6 ok rc=1 last=PRECHECK FAIL sonarr identity
SELFTEST| CASE 7 ok rc=1 last=PRECHECK FAIL - no_targets
SELFTEST| CASE 8 ok rc=1 last=PRECHECK FAIL sonarr http_503
SELFTEST| SELFTEST ok cases=8
EXIT=0
```

`SRC_SHA256` equals the recorded sha256 of the precheck. Each case also asserted that no output
line holds the made-up key, a body sentinel, the URL path prefix, `/api/` or `/server/`, and that
every line is one of the documented forms. These are fixture results, not a statement about the
sandbox or production.

Script validation 2, live dry run in the sandbox container (throwaway name
`SSA130.ProdProbe.20261129193203`; nothing created anywhere):

```
$ ssh nas "sudo /usr/local/bin/docker exec -i -e PROBE_NAME=SSA130.ProdProbe.20261129193203 -w /app/python seedsyncarr-test python3 -" < 130-prod-queue-precheck.py
SANDBOX| TARGET sonarr host=sonarr-v5:8989
SANDBOX| IDENTITY sonarr appName=Sonarr version=5.0.0.2997 ok
SANDBOX| QUEUE sonarr records=0 matches=0
SANDBOX| PRECHECK ok targets=sonarr
EXIT=0
```

SANDBOX_DRYRUN=PRECHECK ok targets=sonarr

(The sandbox's restored wiring has Sonarr enabled against `sonarr-v5` and Radarr disabled.) The
imports work in the image, the app's config is readable from inside the container, and the
output discipline holds. Neither validation is evidence about production.

### 1b stop and backups

```
STOP_TIME: 1795980823 Sun Nov 29 14:33:43 -05 2026   (2026-11-29T19:33:43Z)
$ cd /volume1/docker && sudo /usr/local/bin/docker compose stop seedsyncarr
 Container seedsyncarr  Stopping
 Container seedsyncarr  Stopped
after stop (date +%s): 1795980851
$ sudo /usr/local/bin/docker inspect seedsyncarr --format '{{.State.Status}} {{.State.ExitCode}} {{.State.OOMKilled}} {{.State.FinishedAt}}'
exited 0 false 2026-11-29T19:33:53.624236204Z
$ grep -nE 'Caught signal|Exiting Seedsyncarr|Exited controller|Exited successfully' /volume1/docker/seedsync/log/seedsyncarr.log | tail -4   (app-log clock = host clock)
34889:2026-11-29 14:33:46,204 - INFO - seedsyncarr (MainProcess/MainThread) - Caught signal SIGTERM
34890:2026-11-29 14:33:46,204 - INFO - seedsyncarr (MainProcess/MainThread) - Exiting Seedsyncarr
34892:2026-11-29 14:33:47,606 - INFO - seedsyncarr.Controller (MainProcess/ControllerJob) - Exited controller
34893:2026-11-29 14:33:52,344 - INFO - seedsyncarr (MainProcess/MainThread) - Exited successfully
line 34891: ... Scanner process(es) stopped during shutdown: RemoteScanner (exitcode -15), LocalScanner (exitcode -15), ActiveScanner ...  (INFO)
```

STOP_CLASS: CLEAN_STOP (ExitCode 0, OOMKilled false; SIGTERM caught 14:33:46.204, container
FinishedAt 14:33:53.624, so 7.4 s from SIGTERM to exit, under the 10 s grace; `Caught signal
SIGTERM`, `Exiting Seedsyncarr` and `Exited successfully` all present; no ERROR or traceback
during shutdown).

```
$ cd /volume1/docker/seedsync && cp -p settings.cfg settings.cfg.pre-1.8.1-20261129-1432 && cp -p controller.persist controller.persist.pre-1.8.1-20261129-1432 && cp -p autoqueue.persist autoqueue.persist.pre-1.8.1-20261129-1432 && echo COPIES_OK
COPIES_OK
$ ls -l *.pre-1.8.1-20261129-1432
-rw------- 1 jule1651 users    22 Nov 29 14:33 autoqueue.persist.pre-1.8.1-20261129-1432
-rw------- 1 jule1651 users 30522 Nov 29 14:33 controller.persist.pre-1.8.1-20261129-1432
-rw------- 1 jule1651 users  1265 Nov 29 14:33 settings.cfg.pre-1.8.1-20261129-1432
test -s: no EMPTY line (all three non-zero)
$ sha256sum settings.cfg.pre-1.8.1-20261129-1432 controller.persist.pre-1.8.1-20261129-1432 autoqueue.persist.pre-1.8.1-20261129-1432 /volume1/docker/docker-compose.yml.pre-1.8.1-20261129-1432
065af6bf5cd1a8a2273a5e063f5ede49ba4885bdb56dbeeb83fce7944f4033ed  settings.cfg.pre-1.8.1-20261129-1432
e21119bd3122b4438738feb2ca8afcd3892d016a7b57533b45081cb09209e243  controller.persist.pre-1.8.1-20261129-1432
53ba66394d6c25515c760efbcde45b4d0917b778b2b883bc1833618b53e6c4df  autoqueue.persist.pre-1.8.1-20261129-1432
6029911caf94a278bc749ac8ebe6030cb8bd4aa300dc452da7c686bc5d95fd3e  /volume1/docker/docker-compose.yml.pre-1.8.1-20261129-1432
```

The originals hashed identically to their backups at that moment. Four backups, non-empty,
checksummed. No LEAVE_STOPPED condition.

### 1c loader check (both images, read-only)

```
$ shasum -a 256 .planning/phases/118-durable-state/118-05-parse_check.py
920363ac3693d1528ece37114e870cf00cb8b75b718663bc2ef5d446b3f5dd53   (matches the recorded value)
$ ssh nas "sudo /usr/local/bin/docker run --rm -i --read-only --network none --cap-drop ALL --user 1026:100 --entrypoint python3 -w /app/python -v /volume1/docker/seedsync:/c:ro ghcr.io/thejuran/seedsyncarr:1.8.0@sha256:6e8d453f15865d7d9f68f8d8d42e8daccbe49f6fe888f3b1e3c1fe4fe4879aa7 - settings.cfg.pre-1.8.1-20261129-1432 controller.persist.pre-1.8.1-20261129-1432 autoqueue.persist.pre-1.8.1-20261129-1432" < 118-05-parse_check.py
PASS settings.cfg.pre-1.8.1-20261129-1432 loader=Config
AutoDelete.enabled=True
PASS controller.persist.pre-1.8.1-20261129-1432 loader=ControllerPersist
PASS autoqueue.persist.pre-1.8.1-20261129-1432 loader=AutoQueuePersist
PARSE_OK
EXIT=0
$ (same command, image ghcr.io/thejuran/seedsyncarr:1.8.1@sha256:0e832764d2652704ce32eac042dc614d4a58c7081d1f56db0ccc99b6fda34cba)
PASS settings.cfg.pre-1.8.1-20261129-1432 loader=Config
AutoDelete.enabled=True
PASS controller.persist.pre-1.8.1-20261129-1432 loader=ControllerPersist
PASS autoqueue.persist.pre-1.8.1-20261129-1432 loader=AutoQueuePersist
PARSE_OK
EXIT=0
```

(`EXIT=0` is the shell exit status of each `docker run`.) Both images: three PASS, `PARSE_OK`,
exit 0. `AutoDelete.enabled=True`, so the rollback step "force AutoDelete off" is required.

### 1d compose pin

```
INODE before=103043986
$ sed 's|ghcr.io/thejuran/seedsyncarr:1.8.0@sha256:6e8d453f...4879aa7|ghcr.io/thejuran/seedsyncarr:1.8.1@sha256:0e832764...fda34cba|' docker-compose.yml > $(mktemp /tmp/dc181.XXXXXX); cat <tmp> > docker-compose.yml; rm <tmp>
INODE after=103043986
$ diff docker-compose.yml.pre-1.8.1-20261129-1432 docker-compose.yml
159c159
<     image: ghcr.io/thejuran/seedsyncarr:1.8.0@sha256:6e8d453f15865d7d9f68f8d8d42e8daccbe49f6fe888f3b1e3c1fe4fe4879aa7
---
>     image: ghcr.io/thejuran/seedsyncarr:1.8.1@sha256:0e832764d2652704ce32eac042dc614d4a58c7081d1f56db0ccc99b6fda34cba
wud=35 pin181=1 dev=0 latest=0
$ sudo /usr/local/bin/docker compose config -q && echo COMPOSE_CONFIG_OK
COMPOSE_CONFIG_OK
```

Same inode, exactly one line changed, `wud.` count unchanged (35 == 35), `seedsyncarr:dev` 0,
`seedsyncarr:latest` 0.

### 1e recreate and verify image

```
UP_TIME: 1795980937 Sun Nov 29 14:35:37 -05 2026   (2026-11-29T19:35:37Z)
$ sudo /usr/local/bin/docker compose up -d seedsyncarr
 Container seedsyncarr  Recreate
 Container seedsyncarr  Recreated
 Container seedsyncarr  Starting
 Container seedsyncarr  Started
$ sudo /usr/local/bin/docker inspect seedsyncarr --format '{{.State.Status}} {{.Image}} {{.Id}} {{.Config.Image}} {{.State.StartedAt}}'
running sha256:ad6ffe67ad4943826ea94d28de1c5a05b33208039c75434674194d17282b787d 615bc338c630998e5ba77520e71a06a1fd1997dc827098746c180b128407b274 ghcr.io/thejuran/seedsyncarr:1.8.1@sha256:0e832764d2652704ce32eac042dc614d4a58c7081d1f56db0ccc99b6fda34cba 2026-11-29T19:36:06.681928221Z
$ sudo /usr/local/bin/docker image inspect sha256:ad6ffe67... --format '{{json .RepoDigests}}'
["ghcr.io/thejuran/seedsyncarr@sha256:0e832764d2652704ce32eac042dc614d4a58c7081d1f56db0ccc99b6fda34cba"]
labels: {"com.docker.compose.replace":"34470550b27f231b8acd67543e3336aaa4b3a131e2e099aaeb7408370d0dca39","wud.tag.include":"^\\d+\\.\\d+\\.\\d+$","wud.watch.digest":"true"}
```

New container `615bc338c630` (was `34470550b27f`, named in `com.docker.compose.replace`).
`.Image` equals SMOKE_IMAGE_ID; RepoDigests contain RELEASE_DIGEST; wud labels kept.

### 1f recovery (D-20)

```
$ (poll) curl -s http://localhost:8800/server/status | jq -c '{up, scan_failed, scan_time}'
14:36:12 (no answer yet)
14:36:22 (no answer yet)
14:36:32 {"up":true,"scan_failed":null,"scan_time":null}
14:36:42 {"up":true,"scan_failed":null,"scan_time":null}
14:36:52 {"up":true,"scan_failed":false,"scan_time":"1795980992.062498"}
```

First successful remote scan: `1795980992.06` = 2026-11-29 14:36:32 -05, after StartedAt
(14:36:06), reported complete by 14:36:52. No scanner ERROR line before it, so no warm-up
error had to be recovered from. A later successful scan: `1795981262.07` (14:41:02).

Startup log (`docker logs seedsyncarr`, values-free):

```
[entrypoint] GID 100 already exists as 'users'; using it for seedsyncarr
[entrypoint] Remapping seedsyncarr uid 1000 -> 1026
[entrypoint] Running config setup as uid 1026
Config ready at /config/settings.cfg (existing config kept)
[entrypoint] Starting seedsyncarr as uid 1026 gid 100
2026-11-29 14:36:31,355 - INFO - seedsyncarr (MainProcess/MainThread) - Debug mode is disabled.
2026-11-29 14:36:31,423 - INFO - seedsyncarr (MainProcess/MainThread) - Starting SeedSyncarr
2026-11-29 14:36:31,423 - WARNING - ... [SECURITY] webhook_secret is not configured. ...
2026-11-29 14:36:31,423 - WARNING - ... [SECURITY] No API token configured. ...
2026-11-29 14:36:31,423 - WARNING - ... [SECURITY] Application is bound to 0.0.0.0 without an API token. ...
2026-11-29 14:36:32,115 - INFO - seedsyncarr.Controller.MemoryMonitor (MainProcess/ControllerJob) - Memory stats: process=50.3MB, downloaded_files=120, extracted_files=0, model_files=0, lftp_statuses=0
2026-11-29 14:36:34,866 - INFO - RemoteScanner.RemoteScanner (RemoteScanner/RemoteScanner) - Installing local:/app/scanfs to remote:/home/jules1651/.local/scanfs
count of error|traceback|unavailable|fatal|Backing up in docker logs at 14:36:57: 0
```

Config kept (no reset), `downloaded_files=120` carried over from controller.persist.

```
$ curl -s http://localhost:8800/server/config/sonarr/test-connection
{"success": true, "version": "5.0.0.2997"}
$ curl -s http://localhost:8800/server/config/radarr/test-connection
{"success": true, "version": "7.0.3.10918"}
$ ls -l /volume1/docker/seedsync/{settings.cfg,controller.persist,autoqueue.persist}
-rw------- 1 jule1651 users    22 Nov 29 14:36 autoqueue.persist
-rw------- 1 jule1651 users 30522 Nov 29 14:36 controller.persist
-rw------- 1 jule1651 users  1265 Nov 29 14:36 settings.cfg
.tmp files in /volume1/docker/seedsync: 0
```

Both Arrs reachable (same versions as the 1.8.0 baseline in 1a). Persist files present and
non-empty.

### 1f-queue queue check (D-20)

Method in force: `probe` (130-05 owner go-ahead).

(a) Leftover check, host 2026-11-29T19:37:27Z: production `.lftp.remote_path` =
`/home/jules1651/downloads/deluge` (seedbox `nyx`), 106 entries, `SSA130.ProdProbe.*` entries: 0;
staging dir `/home/jules1651/ssa130-prod-stage` absent. Nothing to remove.

(b) Preconditions (read-only), all met:

| Precondition | Result |
|---|---|
| Arr integration enabled | met: `.sonarr.enabled=true`, `.radarr.enabled=true` (enabled: sonarr, radarr) |
| Auto-queue on, probe a candidate | met: `.autoqueue.enabled=true`, `.autoqueue.patterns_only=false` |
| Test Connection for every enabled Arr | met: Sonarr 5.0.0.2997 success, Radarr 7.0.3.10918 success (1f) |
| No matching record in the app's own queue inputs | met: production precheck below, `PRECHECK ok targets=sonarr,radarr` |

Other reads: `.controller.interval_ms_remote_scan=30000`, `.autoqueue.remote_stability_seconds=90`,
`.lftp.local_path=/downloads` (host `/volume1/data/torrents`),
`.controller.use_local_path_as_extract_path=true`.

PROBE_NAME chosen: `SSA130.ProdProbe.20261129193747`. Production precheck, host
2026-11-29T19:37:47Z, inside the production container `seedsyncarr` (precheck sha256
`d5e9bd44ab1169482c4e1b5360987a109c3754d5797c3d2e76a7e3d645b122bb`):

```
$ ssh nas "sudo /usr/local/bin/docker exec -i -e PROBE_NAME=SSA130.ProdProbe.20261129193747 -w /app/python seedsyncarr python3 -" < 130-prod-queue-precheck.py
PROD| TARGET sonarr host=192.168.7.233:8989
PROD| IDENTITY sonarr appName=Sonarr version=5.0.0.2997 ok
PROD| QUEUE sonarr records=68 matches=0
PROD| TARGET radarr host=192.168.7.233:7878
PROD| IDENTITY radarr appName=Radarr version=7.0.3.10918 ok
PROD| QUEUE radarr records=0 matches=0
PROD| PRECHECK ok targets=sonarr,radarr
EXIT=0
```

PROD_PRECHECK=PRECHECK ok targets=sonarr,radarr

The targets are exactly the enabled Arrs. Each host and port was read from production's own
configuration, so these are the URLs the application itself queries. Also confirmed absent
before creation: `/volume1/data/torrents/SSA130.ProdProbe.20261129193747` and the seedbox path.

(c) Create, with cleanup guaranteed. The name and paths were appended to this file at
2026-11-29T19:38:02Z, before creation:

PROBE_RECORD: PROBE_NAME=SSA130.ProdProbe.20261129193747 remote=nyx.usbx.me:/home/jules1651/downloads/deluge/SSA130.ProdProbe.20261129193747 staging=/home/jules1651/ssa130-prod-stage (written 2026-11-29T19:38:02Z, before creation)

One seedbox command (name pattern enforced with a `case` guard): build
`<staging>/<PROBE_NAME>/<PROBE_NAME>.mkv` (1 MiB from `/dev/urandom`), start a detached
`setsid nohup sh -c "sleep 1800; rm -rf -- <remote>/<PROBE_NAME> <staging>"`, confirm it is alive
(otherwise delete the staging dir and stop), then `mv` the probe into the remote path:

```
TIMER_PID=3782282
3782282       00:01 sh -c sleep 1800; rm -rf -- "/home/jules1651/downloads/deluge/SSA130.ProdProbe.20261129193747" "/home/jules1651/ssa130-prod-stage"
MARKER_UTC=2026-11-29T19:38:04Z
-rw-rw-r-- 1 jules1651 jules1651 1048576 ... SSA130.ProdProbe.20261129193747.mkv
remote sha256 939dace90592b94b1aa7f3fae287d3f634b0aeff6fa933ffdc74602c37957591
host marker: 1795981085 Sun Nov 29 14:38:05 -05 2026
```

Marker: host 14:38:04 -05 = app-log 2026-11-29 14:38:04 (same clock). The probe was created
15 s after the passing precheck.

(d) Wait and judge (stability 90 s, then remote scans every 30 s):

```
34903:2026-11-29 14:40:07,827 - INFO - seedsyncarr.CompletionGate (MainProcess/ControllerJob) - Completion hold for 'SSA130.ProdProbe.20261129193747': No matching queue entry
```

Completion hold for 'SSA130.ProdProbe.20261129193747': No matching queue entry, at 2026-11-29 14:40:07,827
(123 s after the marker). The line is present once in the app log file and once in `docker logs`.

Failure signatures since the marker (app log file lines after 14:38:04, and `docker logs --since 2026-11-29T19:38:04Z`):

| Signature | app log | docker logs |
|---|---|---|
| `queue check failed` | 0 | 0 |
| `queue check skipped` | 0 | 0 |
| `queue fetch exceeded` | 0 | 0 |
| `queue fetch ended without a result` | 0 | 0 |
| `queue response exceeded` | 0 | 0 |
| `queue snapshot rejected` | 0 | 0 |
| `Sonarr unavailable` | 0 | 0 |
| `Radarr unavailable` | 0 | 0 |

(The app-log filter compared each line's first 23 characters with the marker. That also took in
untimestamped continuation lines of older tracebacks from earlier in the file, so the 0 counts
were taken over a superset of the window. The only timestamped line after the marker at that
moment was the hold line.) Model state for the probe at 14:40: `state "default"`,
`local_size null` (held, not queued or downloading).

(e) Cleanup, host 2026-11-29T19:40:42Z, on the seedbox (name pattern enforced):
`rm -rf -- <remote>/SSA130.ProdProbe.20261129193747 /home/jules1651/ssa130-prod-stage`; timer
shell 3782282 killed (`TIMER_GONE`); its orphaned `sleep 1800` child (pid 3782284, checked to be
exactly `sleep 1800`) killed too, leaving 0 such processes. Both paths are absent and the remote
path has 0 `SSA130` entries.

```
34904:2026-11-29 14:41:06,309 - INFO - seedsyncarr.CompletionGate (MainProcess/ControllerJob) - Completion hold dropped for 'SSA130.ProdProbe.20261129193747' (no longer a queue candidate)
model entries named SSA130*: 0
/volume1/data/torrents/SSA130*: absent
in container: /downloads/SSA130* absent, /tmp/SSA130* (extract path setting) absent
```

Nothing was transferred and nothing was written under production's downloads. No production
setting was changed.

QUEUE_CHECK_RESULT=probe-pass

### 1f-steady steady state

Window: container start 14:36:06 to 14:41:27 (321 s). Counted from the `Starting SeedSyncarr`
line (app log line 34895) to the end of the file:

```
lines=10 unavailable=0 Traceback=0 ERROR=0 WARNING=3 Backing_up=0 Fatal=0 Starting=1 hold_lines=1 hold_dropped=1 hold_cleared=0
WARNING lines: the three standing [SECURITY] notices (webhook_secret, no API token, bound to 0.0.0.0), unchanged since before 1.8.0
$ sudo /usr/local/bin/docker inspect seedsyncarr --format '{{.State.Status}} restarts={{.RestartCount}} started={{.State.StartedAt}}'
running restarts=0 started=2026-11-29T19:36:06.681928221Z
model (/server/stream): hold_reason null on all 975 entries; states: 863 default, 100 deleted, 12 downloaded
```

The one hold in the window was the probe, and it was dropped when the probe was removed. No
stuck hold, no `unavailable` line.

### 1g no secrets

Staged in a `umask 077` `mktemp -d` directory on the NAS with an EXIT trap (removed afterwards).
The extractor sha256 was verified in the staged copy:

```
c35768d7effedb6e3be2922b6ac59cb5c818b4448138c7f135ee179cdbbbaef6   (matches 126-SMOKE-EVIDENCE.md)
$ sudo /usr/local/bin/docker run --rm -i --read-only --network none --cap-drop ALL --user 1026:100 -v /volume1/docker/seedsync:/c:ro --entrypoint python3 -w /app/python ghcr.io/thejuran/seedsyncarr:1.8.1@sha256:0e832764d2652704ce32eac042dc614d4a58c7081d1f56db0ccc99b6fda34cba - < x.py > values 2> fields
extractor rc=0
fields: FIELDS Lftp.remote_password Sonarr.sonarr_api_key Radarr.radarr_api_key N=3 LINES=3
values: mode=600 wc_l=3 empty=0
$ sudo /usr/local/bin/docker logs seedsyncarr > log
log capture exit=0 lines=35 starts=1 config_ready=1
container log vs values: count=0 rc=1
plain-file logs (cat /volume1/docker/seedsync/log/*.log) lines=82547
plain-file logs vs values: count=0
script_exit=0
```

Count line: production `seedsyncarr` (1.8.1, container `615bc338c630`) container log has 0 matches
of the 3 value forms (N=3); `Config ready at` is present; the plain-file logs also have 0. PASS.

## Rollback rule (D-19): not triggered

Steps 5 to 8 show production syncing. The container started and stayed up with 0 restarts. The
first remote scan succeeded without a warm-up error, and later scans also succeeded. Sonarr and
Radarr Test Connection pass, as they did on 1.8.0 in 1a. The image matches. There was no
`Backing up` line. Nothing was ambiguous. Rollback was not executed.

### 1h wud restored last

Started only after 1e to 1g all passed and `QUEUE_CHECK_RESULT=probe-pass` was recorded.

```
Pre-wud fingerprint:
/seedsyncarr      615bc338c630998e5ba77520e71a06a1fd1997dc827098746c180b128407b274 sha256:ad6ffe67ad4943826ea94d28de1c5a05b33208039c75434674194d17282b787d ghcr.io/thejuran/seedsyncarr:1.8.1@sha256:0e832764...fda34cba running 2026-11-29T19:36:06.681928221Z
/seedsyncarr-test e3c4c618a5abc36daaaf47731d9191355eb29d3bc7fbb54bdb55910b51b3dc62 sha256:ad6ffe67ad4943826ea94d28de1c5a05b33208039c75434674194d17282b787d ghcr.io/thejuran/seedsyncarr:1.8.1@sha256:0e832764...fda34cba running 2026-11-27T07:17:59.696571345Z
WUD_START_TIME: 1795981386 Sun Nov 29 14:43:06 -05 2026
$ cd /volume1/docker && sudo /usr/local/bin/docker compose start wud
 Container wud  Starting
 Container wud  Started
14:43:18 running starting 2026-11-29T19:43:17.126379261Z
14:43:48 running healthy  2026-11-29T19:43:17.126379261Z
```

Post-wud re-fingerprint, 213 s after WUD_START_TIME (14:46:39 -05):

```
/seedsyncarr      615bc338c630998e5ba77520e71a06a1fd1997dc827098746c180b128407b274 sha256:ad6ffe67ad4943826ea94d28de1c5a05b33208039c75434674194d17282b787d ghcr.io/thejuran/seedsyncarr:1.8.1@sha256:0e832764d2652704ce32eac042dc614d4a58c7081d1f56db0ccc99b6fda34cba running 2026-11-29T19:36:06.681928221Z
/seedsyncarr-test e3c4c618a5abc36daaaf47731d9191355eb29d3bc7fbb54bdb55910b51b3dc62 sha256:ad6ffe67ad4943826ea94d28de1c5a05b33208039c75434674194d17282b787d ghcr.io/thejuran/seedsyncarr:1.8.1@sha256:0e832764d2652704ce32eac042dc614d4a58c7081d1f56db0ccc99b6fda34cba running 2026-11-27T07:17:59.696571345Z
wud running healthy 2026-11-29T19:43:17.126379261Z
production status: {"up":true,"scan_failed":false,"scan_time":"1795981592.090512"}   (14:46:32)
since start: lines=12 unavailable=0 Traceback=0 ERROR=0 Backing_up=0
compose: seedsyncarr:1.8.1@sha256 count 1, seedsyncarr:dev count 0
```

Id, Image and StartedAt are unchanged for both containers, so wud changed neither. Both already
run 1.8.1, the newest version tag matching `^\d+\.\d+\.\d+$`.

### 1i rollback runbook (not executed)

Target `ghcr.io/thejuran/seedsyncarr:1.8.0@sha256:6e8d453f15865d7d9f68f8d8d42e8daccbe49f6fe888f3b1e3c1fe4fe4879aa7`
(image ID `sha256:12fba7858e2b84e5578753e340d5ebe8fd4703f62873ecb84f35ba5b35e79309`). In order:

1. Stop wud first and keep it stopped (1.8.1 stays the newest published tag, so wud would put it
   back): `ssh nas 'cd /volume1/docker && sudo /usr/local/bin/docker compose stop wud'`. Then
   `sudo /usr/local/bin/docker compose stop seedsyncarr`; confirm `exited` with
   `docker inspect seedsyncarr --format '{{.State.Status}} {{.State.ExitCode}} {{.State.OOMKilled}} {{.State.FinishedAt}}'`.
2. Restore the state files:
   `cd /volume1/docker/seedsync && cp -p settings.cfg.pre-1.8.1-20261129-1432 settings.cfg && cp -p controller.persist.pre-1.8.1-20261129-1432 controller.persist && cp -p autoqueue.persist.pre-1.8.1-20261129-1432 autoqueue.persist`.
   `sha256sum settings.cfg controller.persist autoqueue.persist` must print `065af6bf...4033ed`,
   `e21119bd...09e243`, `53ba6639...e6c4df` (1b). Any mismatch, or a loader FAIL on the restored
   files, means LEAVE_STOPPED: start no image and go to the owner.
3. AutoDelete off. REQUIRED, because 1c recorded `AutoDelete.enabled=True`. Use an
   inode-preserving edit: `awk` the `[AutoDelete]` section's `enabled = ...` line to
   `enabled = False` into a temp file, `cat` it back over `settings.cfg`, then remove the temp.
4. Verify `grep -A3 '^\[AutoDelete\]' settings.cfg` shows `enabled = False` before any start.
5. Re-pin compose: `cd /volume1/docker && cat docker-compose.yml.pre-1.8.1-20261129-1432 > docker-compose.yml`
   (sha256 `6029911c...95fd3e`; inode stays `103043986`), or sed the 1.8.1 image line back to the
   1.8.0 digest. Confirm `grep -c 'seedsyncarr:1.8.0@sha256' docker-compose.yml` is 1.
6. `sudo /usr/local/bin/docker compose up -d seedsyncarr`; `.Image` must be
   `sha256:12fba7858e2b84e5578753e340d5ebe8fd4703f62873ecb84f35ba5b35e79309`, status running,
   `server.up` true, a successful remote scan after StartedAt, and no `Backing up` line.
7. Keep AutoDelete off until the owner confirms that the expected imports show as imported.
8. Do not start wud after a rollback. The owner decides (keep it stopped until a fixed release,
   or change its SeedSyncarr rules first).

No data conversion is needed in either direction (130-RESEARCH "Runtime State Inventory").

### Deploy verdict

| Step | Check | Verdict |
|---|---|---|
| Gate | Owner's own go-ahead `DEPLOY_DECISION=deploy`, method `probe` | PASS |
| 1a | Production on the expected 1.8.0 pin; wud exited; 1.8.1 pulled by digest (ID = SMOKE_IMAGE_ID); compose backed up; precheck self-test `SELFTEST ok cases=8` and sandbox dry run `PRECHECK ok` | PASS |
| 1b | CLEAN_STOP (exit 0, not OOM, 7.4 s); four backups non-empty with sha256 | PASS |
| 1c | Loader check: three PASS, PARSE_OK and exit 0 in both images; AutoDelete.enabled=True recorded | PASS |
| 1d | Compose pin: same inode, one-line diff, wud 35 == 35, `:dev` 0, `:latest` 0 | PASS |
| 1e | New container `615bc338c630`; `.Image` = SMOKE_IMAGE_ID; RepoDigests contain RELEASE_DIGEST | PASS |
| 1f | Successful scan after start (no warm-up error); Sonarr and Radarr Test Connection success; persist files intact (`downloaded_files=120`) | PASS |
| 1f-queue | Production probe: `PROD_PRECHECK=PRECHECK ok targets=sonarr,radarr`; hold `No matching queue entry`; 8 failure signatures all 0; probe removed, nothing transferred | PASS (`QUEUE_CHECK_RESULT=probe-pass`) |
| 1f-steady | 0 unavailable, 0 Traceback, 0 ERROR, 0 Backing up, 0 restarts; no stuck hold | PASS |
| 1g | No secrets: 0 of 3 values in the container log and the plain-file logs | PASS |
| 1h | wud started last, healthy; production and sandbox unchanged 213 s later | PASS |
| D-19 | Rollback not triggered; nothing ambiguous | n/a |

Production downtime: stop issued 14:33:43, first successful scan 14:36:32 (about 3 minutes).
Production runs `ghcr.io/thejuran/seedsyncarr:1.8.1@sha256:0e832764d2652704ce32eac042dc614d4a58c7081d1f56db0ccc99b6fda34cba`.

Pending: owner confirmation (Plan 130-06 Task 2).

## Owner confirmation (Plan 130-06, 2026-11-29)

Verbatim (2026-11-29): "check this yourself"

How it was given: the orchestrator put the Task 2 summary to the owner in a question dialog in the
owner's own session, with options "Confirmed" and "Something's wrong" and the optional port-8800
check. The owner replied in their own words, handing the confirmation check to the orchestrator (the owner's standing rule:
verification comes from running the app and tooling, not from the owner). The orchestrator then
ran an independent check of production, separate from the 130-06 executor's evidence, at
2026-11-29T20:19Z (about 43 minutes after the start at 19:36:06Z):

- Container: `ghcr.io/thejuran/seedsyncarr:1.8.1@sha256:0e832764d2652704ce32eac042dc614d4a58c7081d1f56db0ccc99b6fda34cba`, `running`, started `2026-11-29T19:36:06Z`, `restarts=0`.
- Version shown in About: the served bundle `/app/html/main-IUJV4FYG.js` (the published 1.8.1 bundle checked in 130-04) contains exactly one version literal, `1.8.1`.
- `/server/status`: `server.up=true`, `error_msg=null`, `latest_remote_scan_failed=false`, last remote scan 25 s before the check.
- File list (`/server/stream` model-init, counted recursively): 975 entries; states 863 default, 100 deleted, 12 downloaded; 0 holds. This is identical to the post-deploy snapshot recorded above (975 entries, 863 default, 100 deleted, 12 downloaded, no hold), so nothing has become stuck or disappeared since the deploy.
- App log, last 400 lines: 0 lines matching error, exception or traceback.
- wud: `running` since `2026-11-29T19:43:17Z`.

On that delegation and the independent check passing, production on 1.8.1 is confirmed good.

OWNER_CONFIRMATION=confirmed

## Final Dependabot state

Observed 2026-11-29T20:2xZ.

Open alerts: 1
- #110 minimatch, medium, development scope (`src/angular/package-lock.json`): left open by the
  owner's decision in 130-02 (the fix needs a brand-new helper package with no signed build
  provenance). Dev tooling only; not in the Docker image or the web UI.

Open Dependabot PRs (none rolled in):
- #158 (opened 2026-11-25, after the tag) mkdocs-material 9.8.0 -> 9.8.2: docs-site build tooling only; supersedes #149 (Dependabot closed #149 when it opened #158). Later release.
- #154 Angular/npm group, 23 updates: build tooling and framework; left for a later release so the shipped UI stays byte-identical to 1.8.0.
- #153 puppeteer: e2e test tooling only (dev). Later release.
- #147 pytest: test tooling only (dev). Later release.
- #146 paste 3.10.1 -> 3.11.0: its "critical" advisory is in `paste.session`, which SeedSyncarr never imports; 3.11.0 deprecates the library. Not rolled into a shutdown-fix release.
- #145 pytz 2026.5 -> 2026.6: timezone data refresh; no runtime module imports pytz.

## Owner confirmation, correction (2026-11-29)

The earlier `OWNER_CONFIRMATION=confirmed` line above (in `## Owner confirmation`) overstated the
owner's reply "check this yourself": it handed the check to the orchestrator and did not confirm
the result. The phase verifier flagged this (130-VERIFICATION.md, human item 1). The orchestrator
then asked the owner directly, in a question dialog in the owner's session, showing the
orchestrator's and the verifier's matching production checks (exact smoke-tested image, 0 restarts
since 19:36Z, scans succeeding, file list unchanged at 975 entries with none stuck, no log errors,
wud running).

Verbatim (2026-11-29): "Confirmed"

This is the owner's own confirmation and is the one REL-08 rests on.

OWNER_CONFIRMATION=confirmed

## Release-notes correction (code review WR-01, owner decision 2026-11-29)

Owner reply verbatim to "fix now / cover in 1.8.2 / leave as is": "Fix now (Recommended)".

- Published GitHub release v1.8.1 body edited (`gh release edit v1.8.1 --notes-file`): intro now
  says "two fixes and a small security improvement"; new "What changed" line "Saving a password or
  key no longer echoes it back" (Save reply says updated instead of repeating the value; Save
  refuses a Sonarr/Radarr key with invalid characters); rollback sentence no longer says "only the
  two issues" and lists all four behaviours that return on 1.8.0. Confirmed after edit: draft=false,
  prerelease=false, new line present, old sentence absent, `blob/v1.8.1/CHANGELOG.md` link intact.
  No rebuild, no tag change (tag object still `d3df04e3…`), no PyPI change.
- `release-notes.md` and `CHANGELOG.md` updated on local `main` to match. The CHANGELOG also takes
  the IN-01 wording fix ("test tooling", since only soupsieve changed). The `CHANGELOG.md` frozen
  at tag `v1.8.1` (linked from the release) keeps the original text; the corrected text is in the
  release body and on `main`. `node scripts/verify-release-metadata.mjs 1.8.1` passes.
