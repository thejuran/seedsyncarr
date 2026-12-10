<!-- generated-by: gsd-doc-writer -->
# Configuration

Seedsyncarr is configured through a single INI-format file, `settings.cfg`, stored in the config directory specified at startup via the `-c` flag. On first run, a default `settings.cfg` is automatically created with placeholder values. The application will refuse to start the sync controller until all required placeholder values are replaced.

---

## Config File Format

The config file uses standard INI format with named sections. On Docker, the file is located at `/config/settings.cfg`. On a direct install, it lives in the directory passed to `-c`.

```ini
[General]
debug = False
verbose = False
webhook_secret =
api_token =
allowed_hostname =

[Lftp]
remote_address = <replace me>
remote_username = <replace me>
remote_password = <replace me>
remote_port = 22
remote_path = <replace me>
local_path = <replace me>
remote_path_to_scan_script = /tmp
use_ssh_key = False
num_max_parallel_downloads = 2
num_max_parallel_files_per_download = 4
num_max_connections_per_root_file = 4
num_max_connections_per_dir_file = 4
num_max_total_connections = 16
# use_temp_file is ignored since 1.7.5: temporary .lftp names are always used
use_temp_file = False

[Controller]
interval_ms_remote_scan = 30000
interval_ms_local_scan = 10000
interval_ms_downloading_scan = 1000
extract_path = /tmp
use_local_path_as_extract_path = True
max_tracked_files = 10000

[Web]
port = 8800

[AutoQueue]
enabled = True
patterns_only = False
auto_extract = True

[Sonarr]
enabled = False
sonarr_url =
sonarr_api_key =

[Radarr]
enabled = False
radarr_url =
radarr_api_key =

[AutoDelete]
enabled = False
dry_run = False
delay_seconds = 60

[Encryption]
enabled = False
```

---

## Required vs Optional Settings

Settings marked **Required** contain the placeholder value `<replace me>` by default. The application detects these placeholders at startup and will not begin syncing until they are replaced with real values. Settings can be changed at runtime through the web UI at `http://<host>:8800/settings` or via the config API.

### [General]

| Setting | Required | Default | Description |
|---|---|---|---|
| `debug` | Optional | `False` | Enable verbose debug logging. |
| `verbose` | Optional | `False` | Enable extra verbose output. |
| `webhook_secret` | Optional | _(empty)_ | HMAC-SHA256 secret for verifying incoming webhook signatures. When empty, webhook signature verification is skipped and any caller can trigger a webhook. |
| `api_token` | Optional | _(empty)_ | Bearer token required on all `/server/*` API requests. When empty, the API accepts all requests without authentication. A warning is emitted at startup when this is not set. |
| `allowed_hostname` | Optional | _(empty)_ | Hostname the web server will accept in the HTTP `Host` header. When empty, any hostname is accepted (required for Docker environments with dynamic hostnames). When set, only `localhost`, `127.0.0.1`, `[::1]`, and this value are allowed. |

### [Lftp]

| Setting | Required | Default | Description |
|---|---|---|---|
| `remote_address` | **Required** | — | Hostname or IP address of the remote server. |
| `remote_username` | **Required** | — | SSH/SFTP username on the remote server. |
| `remote_password` | **Required** | — | Password for the remote user. Ignored when `use_ssh_key` is `True`. |
| `remote_port` | Optional | `22` | SSH port on the remote server. Must be a positive integer. |
| `remote_path` | **Required** | — | Absolute path on the remote server to scan for files. |
| `local_path` | **Required** | `/downloads/` (Docker) | Absolute local path where files are downloaded. The Docker image pre-fills this with `/downloads/`. |
| `remote_path_to_scan_script` | Optional | `/tmp` | Path on the remote server where the scan helper script is uploaded before execution. |
| `use_ssh_key` | Optional | `False` | Use SSH key authentication instead of password. The key must already be present in the SSH config for the running user. |
| `num_max_parallel_downloads` | Optional | `2` | Maximum number of files or directories to download concurrently. Must be ≥ 1. |
| `num_max_parallel_files_per_download` | Optional | `4` | Maximum number of files within a single directory download to transfer in parallel. Must be ≥ 1. |
| `num_max_connections_per_root_file` | Optional | `4` | Maximum LFTP connections per top-level file transfer. Must be ≥ 1. |
| `num_max_connections_per_dir_file` | Optional | `4` | Maximum LFTP connections per file inside a directory transfer. Must be ≥ 1. |
| `num_max_total_connections` | Optional | `16` | Hard cap on total simultaneous LFTP connections. `0` means unlimited. |
| `use_temp_file` | Optional | `False` | Ignored since 1.7.5 — temporary `.lftp` names are always used so an incomplete copy is never at an importable path; the key is still accepted for compatibility. The Settings page no longer shows this option. |

### [Controller]

| Setting | Required | Default | Description |
|---|---|---|---|
| `interval_ms_remote_scan` | Optional | `30000` | How often (in ms) to scan the remote server for new files. With pruning enabled, a transfer only counts as finished after a seedbox scan that starts once lftp has let go of it, so keep this interval well below the pruning retry window (24 × `autodelete.delay_seconds`). |
| `interval_ms_local_scan` | Optional | `10000` | How often (in ms) to scan the local download directory. |
| `interval_ms_downloading_scan` | Optional | `1000` | How often (in ms) to poll active transfers for progress updates. |
| `extract_path` | Optional | `/tmp` | Directory where archives are extracted. Overridden when `use_local_path_as_extract_path` is `True`. |
| `use_local_path_as_extract_path` | Optional | `True` | When `True`, archives are extracted into the same directory as the download (`local_path`). |
| `max_tracked_files` | Optional | `10000` | Maximum number of file entries tracked in the controller's state. Must be ≥ 1. |

Archives are never unpacked directly into their final directory. Each one is extracted into a staging directory on the same filesystem, `<extract root>/.seedsyncarr-extracting/<release>/…` (where the extract root is `local_path` when `use_local_path_as_extract_path` is `True`, otherwise `extract_path`), and the output is moved into place with an atomic rename once the extractor has finished. Symlinks inside an archive are never published; each is dropped with a warning naming its target. Sonarr/Radarr completed-download handling scans the release folder, so it can only ever see complete files. The staging directory is hidden from the local scan and from the UI; if one is left behind by an interrupted extraction it is deleted at the next startup with a warning, and the archives are still in place to be extracted again.

Transfers are never written directly into the downloads folder either. Each transfer is written into its own staging folder, `<local_path>/.seedsyncarr-transferring/<id>/`, and the release folder, or the single file, is moved into `local_path` only after it has finished and has matched the seedbox listing, file for file and size for size, on a seedbox scan that started after lftp finished with it. The move is one move that never replaces or merges into an existing item; if something is already there under the release's name, the release is held until that name is free. That passed check is saved with the transfer. If the seedbox copy is removed after the check but before the release could be moved (for example while it waited because an item with the same name was in the downloads folder), the release is still moved, provided the staged files are exactly the ones that were checked (the same files with the same sizes, modification times and inode numbers). If they are not (a file was changed, added or removed, or replaced by a link), the release is not moved and is shown as Held with "Staged copy didn't match the seedbox"; its staged copy is kept. A release whose seedbox copy is removed before any such check has passed is not moved: it is shown as Held with "Removed from seedbox before it could be checked" and its staged copy is kept. After a check has passed, the seedbox listing is compared with the staged copy each time SeedSyncarr fully checks the release, also while the release waits for a free name: a listing that shows less than the staged copy (files gone or smaller, nothing larger and nothing new) counts like a removed seedbox copy, and the release is still moved under the same condition; a listing that shows more than the staged copy (a larger file or a new file, or more entries than SeedSyncarr can verify) cancels the saved check, and a cancelled check is never used again. SECURITY.md (residual risk 1) lists the states in which SeedSyncarr does not fully check a release and so compares no listing. Nothing is ever copied as a fallback. Because the staging folder is inside `local_path`, it is on the same filesystem by construction and there is no setting for it. The staging folder and each transfer's folder are owned by the app user with mode 0700; SeedSyncarr refuses to use them if their owner or permissions were changed or if one of them was replaced by a link, so do not change them by hand. Do not mount anything at the staging path: if another filesystem is mounted there, the move of each finished release fails, and that release is shown as Held with "Couldn't move into the downloads folder" and its staged copy kept, while other transfers go on (each would be held the same way when it finishes). The storage that holds `local_path` must keep stable file identities: a file or folder must keep the same device and inode number for as long as it exists. SeedSyncarr uses these numbers to tell that a staged or published file is still the one it wrote. Local filesystems such as ext4 and btrfs do, including a NAS volume bind-mounted into the container. Two configurations have been reported as not doing so: a CIFS/SMB share mounted with the `noserverino` option, and some FUSE filesystems. This is not a statement about CIFS or FUSE in general; mounts that report stable inode numbers are fine. These two are reports from code review and were not tested by the project. On storage without stable identities SeedSyncarr does not delete anything because of it: staged data is kept; staged scans can fail, with a warning in the app log that the transfer staging folder changed identity, and interrupted transfers are not resumed by themselves while that lasts; and a finished release can be left in the downloads folder as a Held notice ("Couldn't confirm ownership of the copy in downloads. It won't be auto-deleted.") instead of being recorded, in which case it is not pruned. Separately, SeedSyncarr checks at startup that the platform and filesystem can do a move that never replaces; if that support check fails (or a move later reports such moves as unsupported and a new check fails), new transfers are paused for the whole app and a notice is shown. The check is repeated at most every 30 seconds, and new transfers can start again once it passes. If the staging folder is missing from `local_path` while transfers are recorded in it (typically because the share holding `local_path` is not mounted), SeedSyncarr starts no transfers, does not recreate the folder and keeps the records of the staged items, and a notice in the Notifications menu (the bell icon in the header) says that new transfers are paused for as long as this lasts; new transfers start again by themselves when the folder is back: automatic queueing picks a waiting item up again within its normal retry wait of five minutes, and a manual queue works again at once. If the folder was removed on purpose, recreate it or remove the old items with "Delete staged copy"; transfers start again once none of the old items that were transferring or being moved is left, so removing one of several is not enough. If the only item left was in the middle of being moved into the downloads folder, "Delete staged copy" cannot be used for it, and the folder has to be restored or recreated, owned by the user SeedSyncarr runs as and with mode 0700. Staged data is never deleted automatically; remove it from the UI with "Delete staged copy", which deletes only that item's staging folder. Sonarr and Radarr import the finished item from `local_path`; they do not import from the hidden staging folder, and SeedSyncarr does not list the staging folder itself as an item. A symbolic link inside a release that is still in staging is never followed when SeedSyncarr reads the staging folder; the release is not moved. It is shown as Held with "Staged copy didn't match the seedbox", except that a release with something already under its name in the downloads folder shows that reason first, and a release that has no valid check on record when its seedbox copy is removed (it was never checked, or its check was withdrawn by a later listing) shows "Removed from seedbox before it could be checked". Links in the downloads folder itself are shown as before. If `local_path` is changed while transfers are staged, their staged data stays in the old folder, is no longer used, and can be removed by hand. Staging folders that belong to no transfer are reported once in the log at startup and are not deleted.

### [Web]

| Setting | Required | Default | Description |
|---|---|---|---|
| `port` | Optional | `8800` | TCP port the web server listens on. Must be a positive integer. |

### [AutoQueue]

| Setting | Required | Default | Description |
|---|---|---|---|
| `enabled` | Optional | `True` | Automatically queue all newly detected remote files for download. |
| `patterns_only` | Optional | `False` | When `True`, only auto-queue files matching a configured pattern list. |
| `auto_extract` | Optional | `True` | Automatically extract archives after download completes. |

### [Sonarr]

| Setting | Required | Default | Description |
|---|---|---|---|
| `enabled` | Optional | `False` | Enable Sonarr integration. |
| `sonarr_url` | Optional | _(empty)_ | Base URL of the Sonarr instance. <!-- VERIFY: production Sonarr instance URL --> |
| `sonarr_api_key` | Optional | _(empty)_ | Sonarr API key. Redacted in API responses. |

### [Radarr]

| Setting | Required | Default | Description |
|---|---|---|---|
| `enabled` | Optional | `False` | Enable Radarr integration. |
| `radarr_url` | Optional | _(empty)_ | Base URL of the Radarr instance. <!-- VERIFY: production Radarr instance URL --> |
| `radarr_api_key` | Optional | _(empty)_ | Radarr API key. Redacted in API responses. |

### Completion verification (1.7.5)

Since 1.7.5, every transfer downloads to a temporary `.lftp` name and is renamed only when the copy finishes, so an incomplete copy is never sitting at a path Sonarr or Radarr could import. This applies whether or not an integration is enabled.

**With Sonarr or Radarr integration enabled**, automatic transfers wait until that app's download queue reports the release complete. An item whose completion cannot be confirmed is held: it shows as Waiting in the file list, with one of these reasons:

- `Sonarr unavailable` / `Radarr unavailable` — the app could not be reached to check
- `Ambiguous match` — the item matches more than one download in the queue, or a queue entry that cannot be identified
- `Still downloading` — the queue reports the release is not finished on the seedbox
- `No matching queue entry` — no queue entry matches the item (absence does not prove the item is unrelated to Sonarr/Radarr)

Held items are never transferred automatically. To release one deliberately, use the Queue action on it; SeedSyncarr asks "Completion could not be verified. Transfer and release this item anyway?" Confirming applies to that one transfer attempt only — the approval is not remembered, so a later re-queue of the same item is checked again.

Right after SeedSyncarr starts, or right after a transfer of the same item was started, SeedSyncarr may not have read the Sonarr or Radarr queue yet. A Queue in that moment is answered with "Completion not verified yet: Still checking Sonarr's queue. Try again in a moment." (or Radarr's), and the app log names the same reason ("Still checking Sonarr's queue"). This is not an outage: the same Queue a moment later gets the real answer. On the dashboard the question then reads "SeedSyncarr is still reading the Sonarr or Radarr queue, so completion is not verified yet. Try again in a moment, or transfer and release this item anyway?"; choose Cancel and use Queue again a moment later to get the real answer, or Release to transfer anyway.

**With both Sonarr and Radarr integrations disabled**, SeedSyncarr keeps the pre-1.7.5 stability-based syncing as a compatibility exception. This has a known limitation: stability-based syncing cannot prove the seedbox download is complete. Disabling the integration in SeedSyncarr also does not prove that no external app watches the download folder — it is not a guarantee that completion checking is unnecessary. If Sonarr or Radarr imports from your local download folder, enable the matching integration.

### [AutoDelete]

| Setting | Required | Default | Description |
|---|---|---|---|
| `enabled` | Optional | `False` | Automatically delete the **local** copy of a release after Sonarr/Radarr reports it imported (via webhook). Only releases SeedSyncarr itself transferred are ever eligible: it must hold its own ownership record for the release (written before the transfer starts; the transfer is written to a private staging folder and moved into the downloads folder in one move that never replaces an existing item, see the transfer staging paragraph under [Controller]), and every file in the release folder must be one it transferred or extracted, unchanged since (same size, modification time and inode). A folder containing any other file, including subtitles added by another tool and metadata files such as `.DS_Store`, `@eaDir` or `Thumbs.db`, is left in place and the app log names the file. Files that were in the downloads folder before upgrading to 1.8.2, including partial downloads, are never pruned automatically. If a release is queued again while its folder is still in the downloads folder (a follow-up transfer of a release that grew), nothing is added to that folder: the new transfer is held until the folder is moved or deleted. The remote copy is never touched. |
| `dry_run` | Optional | `False` | When `True`, log what would be deleted without actually deleting. The ownership check always runs in dry-run mode: releases that would be skipped for lack of ownership are logged as skipped with the reason, not as would-be deletions. |
| `delay_seconds` | Optional | `60` | Seconds to wait after the import webhook before deleting the local copy. If the release is still mid-lifecycle when the timer fires (still extracting, a pack sibling still downloading, or not every video in a pack imported yet), the delete is deferred and retried every `delay_seconds`. A delete that is waiting for an extraction, the release's own or another one that can write into its folder, is not abandoned: once it has used its 24 retries it is paused and rescheduled when that extraction ends, and every check runs again before anything is deleted. A delete deferred for any other reason is abandoned with a warning after 24 retries, until the next import webhook. A delete also waits for a seedbox scan after the transfer finished, so keep 24 × `delay_seconds` well above `controller.interval_ms_remote_scan`; otherwise most deletes are abandoned (nothing is deleted wrongly, files are just kept). Must be ≥ 1. |

### [Encryption]

| Setting | Required | Default | Description |
|---|---|---|---|
| `enabled` | Optional | `False` | When `True`, the five secret fields (`webhook_secret`, `api_token`, `remote_password`, `sonarr_api_key`, `radarr_api_key`) are encrypted at rest in `settings.cfg` using Fernet (AES-128-CBC + HMAC-SHA256). A keyfile is created at `<config_dir>/secrets.key` with `0600` permissions on first enable. **The keyfile is critical — back it up alongside `settings.cfg`.** Losing it makes the encrypted secrets unrecoverable. |

#### Keyfile operations

- **Back up `secrets.key`.** Losing the keyfile makes every encrypted secret unrecoverable. Back it up alongside `settings.cfg` using the same secure channel.
- **Disabling for manual editing.** Set `enabled = False` with the app stopped, restart, then edit `settings.cfg`. The next startup writes the five fields back to disk as plaintext. Re-enable by reversing: edit plaintext values, set `enabled = True`, restart; the app re-encrypts in place on boot.
- **Live flag flips.** Toggling the flag while the app is running is supported but the on-disk state lags until the next periodic persist. Operators who need a deterministic on-disk state should stop the app before editing.
- **Key rotation** is out of scope for v1.1.1. Track this against a future milestone if you need it.
- **Decrypt failures** (wrong keyfile, corrupted token) surface as `WARNING` log lines on startup mentioning the field path; the app continues to run with the affected value unreadable.

---

## CLI Arguments

The following flags are passed to `seedsyncarr` (or `python seedsyncarr.py`) at startup and are separate from `settings.cfg`:

| Flag | Required | Description |
|---|---|---|
| `-c`, `--config_dir` | **Required** | Path to the directory containing `settings.cfg` and state persist files. Falls back to `~/.seedsync` if that directory exists. |
| `--logdir` | Optional | Directory for rotating log files. When omitted, logs are written to stdout. |
| `-d`, `--debug` | Optional | Enable debug logging. Equivalent to setting `general.debug = True` in the config file. |
| `--exit` | Optional | Exit immediately on any error instead of staying up in a degraded state. |
| `--html` | Required (unfrozen) | Path to the compiled Angular web UI directory. Pre-set in the Docker image at `/app/html`. |
| `--scanfs` | Required (unfrozen) | Path to the `scanfs` binary. Pre-set in the Docker image at `/app/scanfs`. |

---

## Defaults

| Setting | Default value | Where set |
|---|---|---|
| `general.debug` | `False` | `seedsyncarr.py` `_create_default_config()` |
| `general.verbose` | `False` | `seedsyncarr.py` `_create_default_config()` |
| `general.webhook_secret` | _(empty string)_ | `seedsyncarr.py` `_create_default_config()` |
| `general.api_token` | _(empty string)_ | `seedsyncarr.py` `_create_default_config()` |
| `general.allowed_hostname` | _(empty string)_ | `seedsyncarr.py` `_create_default_config()` |
| `lftp.remote_port` | `22` | `seedsyncarr.py` `_create_default_config()` |
| `lftp.remote_path_to_scan_script` | `/tmp` | `seedsyncarr.py` `_create_default_config()` |
| `lftp.use_ssh_key` | `False` | `seedsyncarr.py` `_create_default_config()` |
| `lftp.num_max_parallel_downloads` | `2` | `seedsyncarr.py` `_create_default_config()` |
| `lftp.num_max_parallel_files_per_download` | `4` | `seedsyncarr.py` `_create_default_config()` |
| `lftp.num_max_connections_per_root_file` | `4` | `seedsyncarr.py` `_create_default_config()` |
| `lftp.num_max_connections_per_dir_file` | `4` | `seedsyncarr.py` `_create_default_config()` |
| `lftp.num_max_total_connections` | `16` | `seedsyncarr.py` `_create_default_config()` |
| `lftp.use_temp_file` | `False` (ignored since 1.7.5; temp files are always on) | `seedsyncarr.py` `_create_default_config()` |
| `lftp.local_path` | `/downloads/` (Docker image only) | `setup_default_config.sh` |
| `controller.interval_ms_remote_scan` | `30000` | `seedsyncarr.py` `_create_default_config()` |
| `controller.interval_ms_local_scan` | `10000` | `seedsyncarr.py` `_create_default_config()` |
| `controller.interval_ms_downloading_scan` | `1000` | `seedsyncarr.py` `_create_default_config()` |
| `controller.extract_path` | `/tmp` | `seedsyncarr.py` `_create_default_config()` |
| `controller.use_local_path_as_extract_path` | `True` | `seedsyncarr.py` `_create_default_config()` |
| `controller.max_tracked_files` | `10000` | `seedsyncarr.py` `_create_default_config()` |
| `web.port` | `8800` | `seedsyncarr.py` `_create_default_config()` |
| `autoqueue.enabled` | `True` | `seedsyncarr.py` `_create_default_config()` |
| `autoqueue.patterns_only` | `False` | `seedsyncarr.py` `_create_default_config()` |
| `autoqueue.auto_extract` | `True` | `seedsyncarr.py` `_create_default_config()` |
| `sonarr.enabled` | `False` | `seedsyncarr.py` `_create_default_config()` |
| `radarr.enabled` | `False` | `seedsyncarr.py` `_create_default_config()` |
| `autodelete.enabled` | `False` | `seedsyncarr.py` `_create_default_config()` |
| `autodelete.dry_run` | `False` | `seedsyncarr.py` `_create_default_config()` |
| `autodelete.delay_seconds` | `60` | `seedsyncarr.py` `_create_default_config()` |

---

## Per-Environment Overrides

There are no separate per-environment config files. The single `settings.cfg` file is used in all environments. Environment-specific values (e.g., different remote servers for staging vs production) must be set directly in the config file for each deployment.

When running via Docker, the staging compose file (`src/docker/stage/docker-image/compose.yml`) accepts two environment variables that control which image is pulled:

| Variable | Description |
|---|---|
| `STAGING_REGISTRY` | Docker registry path for the image under test. <!-- VERIFY: actual registry value --> |
| `STAGING_VERSION` | Image tag/version to deploy. <!-- VERIFY: actual version tag format --> |

---

## Persist State Files

Alongside `settings.cfg`, Seedsyncarr writes two state files to the same config directory. These are managed automatically and do not require manual editing.

| File | Description |
|---|---|
| `controller.persist` | Tracks the state of all known remote and local files. Backed up automatically if corrupted. |
| `autoqueue.persist` | Tracks auto-queue pattern state. Backed up automatically if corrupted. |

Log files are written to the directory specified by `--logdir`, with a 10 MB rotating size limit and 10 backup files kept per log (`seedsyncarr.log`, `web_access.log`).
