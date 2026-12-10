# Changelog

All notable changes to SeedSyncarr are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/).

## [Unreleased]

Draft notes for 1.8.2. This release makes Post-Import Pruning delete only what
SeedSyncarr itself transferred. Read the upgrade notice before upgrading if you
use pruning.

### Upgrade notice

> Pruning safety upgrade: existing files without a SeedSyncarr ownership record will no longer be automatically deleted, including partial downloads started before this upgrade. Review and clean up these files manually when appropriate. New transfers recorded by SeedSyncarr remain eligible for pruning after import.

Before this release, a file in the downloads folder could be pruned when its
name and size matched a seedbox item and an import webhook arrived, even if
SeedSyncarr never transferred it. Pruning now needs SeedSyncarr's own record of
the transfer. No such record exists for anything downloaded before the upgrade,
so those files stay until you remove them. The same message is written once to
the app log at the first start after the upgrade. (PRUNE-04, PRUNE-05)

**Finish active transfers before upgrading.** From this release, downloads are
written to a hidden staging folder and moved into the downloads folder when
complete. A transfer that is half-finished in the downloads folder when you
upgrade is not resumed, adopted or deleted: SeedSyncarr shows it as already in
the downloads folder and will not download over it. Inspect it, then move it
aside or delete it and queue the download again. The same advice is written
once to the app log at the first start after the upgrade. (STAGE-06)

- Downgrading to 1.8.1 or earlier discards the new ownership records. The
  older version then prunes by its old rule again, and after upgrading once
  more every release already on disk counts as pre-upgrade. After a downgrade,
  the folder `.seedsyncarr-transferring` in the downloads folder is shown as an
  ordinary item by the older version; staged copies in it can be removed by
  hand.
- The storage that holds the downloads folder must keep stable file identities
  (device and inode numbers). A CIFS/SMB share mounted with `noserverino` and
  some FUSE filesystems have been reported not to; on such storage nothing is
  deleted, but interrupted transfers may not resume and finished releases may
  not be pruned. See the transfer staging notes in docs/CONFIGURATION.md.

### Security

- Post-Import Pruning now deletes a local release only when SeedSyncarr holds
  its own ownership record for it. The record is written before the transfer
  starts; the transfer is written to a private staging folder and moved into
  the downloads folder by SeedSyncarr in one move that never replaces an
  existing item, with the identity of each of its own staged files saved before
  that move. An import webhook, a name and size match, or the old "downloaded"
  list never authorizes a deletion on its own. (PRUNE-01, PRUNE-02, PRUNE-03,
  PRUNE-04)
- A file placed in the downloads folder by hand or by another tool, at any time, is never recorded as transferred, so it is not pruned, within the limits described in SECURITY.md (residual risk 1, the trust-boundary note for accounts that can write to the downloads folder, and residual risk 2). An existing item with the same name as a release is never overwritten or merged into. (PRUNE-02, STAGE-01, STAGE-04)
- A release folder is pruned only when every file in it is one SeedSyncarr
  transferred or extracted and is unchanged since. A folder holding any other
  file, such as subtitles added by another tool or metadata files
  (`.DS_Store`, `@eaDir`, `Thumbs.db`), is left in place whole. (PRUNE-02)

### Changed

- When an imported release is not pruned for one of these reasons, the app
  log says so once, with the reason and the file that blocked it. (PRUNE-06)
- Releases SeedSyncarr transfers after the upgrade, including interrupted
  transfers it resumes and releases it extracts, are pruned as before after
  import and the safety delay. (PRUNE-07)
- A transfer is not started when its ownership record cannot be written to the
  state file (for example a full or read-only config volume); the command
  fails and the log says why. Nothing is transferred or changed, and the item
  can be retried once the storage problem is fixed. (PRUNE-01)
- A release appears in the downloads folder only when it is complete. A
  multi-episode pack is imported by Sonarr only once the whole pack has
  arrived. (STAGE-01)
- Queuing a release while an earlier copy with the same name is still in the
  downloads folder no longer resumes into that copy or adds files to it. The
  release is held until the existing copy is moved or deleted, then finishes
  by itself. (STAGE-04)
- New Held state, listed under Errors with its reason and the staged size, and
  a "Delete staged copy" action that removes only the staged data of that
  item. (STAGE-05)
- Staged data is kept until you delete it; it is never removed automatically.
- If the downloads folder cannot do a safe move, new transfers are paused and a
  notice is shown. (STAGE-01)
- New transfers also pause while the staging folder is missing from the
  downloads folder and transfers are recorded in it (for example when the share
  is not mounted). They resume by themselves when it is back, within the normal
  retry wait of automatic queueing. If the folder was removed on purpose, see
  the configuration reference (docs/CONFIGURATION.md, transfer staging) for how
  to end the pause. While they are paused,
  a notice in the Notifications menu (the bell icon in the header) says so.
  (STAGE-03)
- Stop and resume continue from the staged data. (STAGE-02)
- A finished release that matched the seedbox is still moved into the
  downloads folder when its seedbox copy has been removed in the meantime (for
  example while it waited for a free name), as long as its staged files are
  unchanged. If they changed after the check, the release is held as "Staged
  copy didn't match the seedbox". A release whose seedbox copy disappears
  before it was checked is still held, and its Held label now reads "Removed
  from seedbox before it could be checked". (STAGE-01, STAGE-03, STAGE-05)
- Symbolic links inside a release in staging are never followed when the
  staging folder is read. (STAGE-05)
- The staged scan now logs a warning when the staging folder changes identity
  (its device or inode number), which points to storage without stable file
  identities, for example a CIFS share mounted with `noserverino`.
- A manual Queue made before the Sonarr or Radarr queue had been read (for
  example right after a start) was refused as "Sonarr unavailable". It now
  says the queue is still being checked and to try again in a moment. The
  dashboard's question says the same and still offers Release.
- Sizes and speeds in the dashboard's transfer rows, and the speed card, were
  rounded to a single leading digit (a 13.3 GB release showed as "10 GB",
  523 MB as "500 MB"). They are now shown with three significant digits. The
  storage cards are unchanged. (STAGE-05)

## [1.8.1] - 2026-11-22

A patch release with two fixes and a small security improvement. Upgrading
from 1.8.0 needs no configuration changes.

### Fixed

- Sonarr and Radarr API keys saved with stray spaces or tabs around them, for
  example from copy-paste, now work for saving, Test Connection and queue
  checks alike, and a missing or malformed key holds downloads safely instead
  of being sent. (ARR-01, ARR-02, ARR-03)
- Stopping or restarting SeedSyncarr no longer hangs or leaves the web server
  half-stopped, and one part of the web service failing to stop no longer
  prevents the rest from stopping. (WEB-01, WEB-02)

### Security

- Saving a password, API key, token or webhook secret no longer repeats the
  value back in the server's reply; the reply now says the setting was
  updated. Save also refuses a Sonarr or Radarr API key that contains invalid
  characters, with a message saying so. (ARR-01)

### Changed

- A development-only dependency update for test tooling; nothing inside the
  Docker image, the web UI or the PyPI package changed because of it.

## [1.8.0] - 2026-10-28

A reliability release. It closes a second credential-exposure issue alongside
the Test Connection fix below, which is why this is a minor version rather
than a patch; it also fixes three smaller startup, shutdown and browser-tab
issues. Upgrading from 1.7.6 needs no configuration changes.

### Security

- Upgrading fixes an issue present in SeedSyncarr 1.7.6 and earlier: a
  specially crafted URL could trick Test Connection into sending its request
  somewhere other than the address shown.
- Test Connection now also refuses multicast addresses and deprecated IPv6
  site-local addresses, which the previous check did not block. (LAN-02)
- A crafted URL containing a backslash could make Test Connection reach a
  destination the check had refused, because the check and the connection
  library read the URL differently. Test Connection now checks the exact URL
  it connects to and refuses any URL the two could read differently, which is
  why international host names must be entered in their `xn--` form.
- The cloud-metadata addresses `fd00:ec2::254` (AWS, IPv6) and
  `100.100.100.200` (Alibaba Cloud) are blocked even though they sit inside
  the IPv6 unique-local and Tailscale/CGNAT ranges that are otherwise
  allowed (`100.100.100.100`, Tailscale MagicDNS, is unaffected), and IPv6
  transition-address forms (6to4, Teredo, NAT64, IPv4-compatible) are
  refused explicitly so behaviour does not depend on the Python version.
  (LAN-02)
- Versions 1.0.0 through 1.7.6 sent the configured API token to GitHub's
  update-check request on every page load; GitHub rejected it, and no other
  destination ever received it. 1.8.0 sends the token only to SeedSyncarr's
  own API, which also means the update notice now works correctly for users
  who have a token configured (GitHub's 401 response had been silently
  suppressing it). If you have an API token configured, rotating it after
  upgrading is a cheap precaution, not required. (SEC-02)

### Changed

- Test Connection for Sonarr and Radarr now accepts local network and
  Docker container addresses (examples: `http://192.168.1.20:8989`,
  `http://sonarr:8989`), including Tailscale addresses as before; `localhost`
  and other loopback addresses are accepted only on port 8989 or 7878, so a
  Sonarr or Radarr on a custom port should be entered by LAN address or
  container name; cloud-metadata and link-local destinations such as
  `169.254.169.254` stay blocked, as do unspecified, multicast and reserved
  addresses, and redirects are still not followed. A refused address now gets
  a specific reason instead of the old "private/reserved IP address" message.
  Leading and trailing spaces around a saved URL are now ignored.
  (LAN-01, LAN-02)
- Test Connection now refuses URLs that are malformed or could be read two
  ways: URLs containing spaces, backslashes, control or non-ASCII characters
  (enter international host names in their `xn--` form), a user name or password
  in the URL, a query string or fragment (`?` or `#`), or a malformed host
  name are all refused, each with a specific reason. (LAN-02)
- Dependency updates: the shipped CA certificate bundle was refreshed,
  Angular framework packages in the web UI received patch updates, and
  build, test and documentation tooling was updated; every Dependabot alert
  open at the time of this release is closed.

### Fixed

- Webhook test events now show up in the application log, and a completion
  hold that is dropped without a release is now logged as "dropped" rather
  than "cleared", so the two cases are no longer indistinguishable.
  (LOG-01, LOG-02)
- If startup fails partway through, the parts that already started are now
  shut down cleanly; one part failing to shut down no longer stops the rest
  from shutting down. (LIFE-01, LIFE-02)
- A slow or backgrounded browser tab now catches up to the current state
  instead of falling further behind, with bounded memory use.
  (STRM-01, STRM-02)

## [1.7.6] - 2026-10-15

A security release. Every container start printed the whole settings file,
secrets included, to the container log. This release stops that and closes
two related paths that could write credentials to the application log. There
are no transfer, import or UI changes over 1.7.5.

### Security

- Versions 1.0.0 through 1.7.5 printed the full `settings.cfg` to the
  container log (`docker logs`) on every start. That includes the seedbox
  password, the Sonarr and Radarr API keys, the webhook secret and the API
  token, readable as plain text unless settings encryption was turned on.
  1.7.6 prints a single "Config ready" status line and nothing from the file.
  In addition, configuration-error tracebacks (for example a password
  containing a `%` sign) could expose credentials in the application log
  files under `/config/log`. Users should rotate those credentials, recreate
  the container (the old container's log is kept until the container is
  removed), delete or review the application log files under `/config/log`,
  and review any forwarded or backed-up copies of container or application
  logs. (SEC-01)

### Changed

- Changed container startup to print
  `Config ready at /config/settings.cfg (existing config kept)` (or
  `default config generated` on first run) instead of the contents of the
  settings file. (SEC-01)
- Changed debug-level config logging to redact every setting marked secret,
  found from the setting declarations (`Config.secret_fields()`) rather than
  a hand-kept list, so a future secret setting is redacted automatically.
  (SEC-01)
- Changed an unreadable `settings.cfg` (for example a hand-edited value with
  a stray `%`) to stop the app with a one-line `Fatal:` message that names
  the setting but not its value, and to leave the file unchanged. Before, the
  error could print the value, and the app replaced the file with defaults
  (which have no API token) and started anyway. (SEC-01)
- The Python test container now sees the image scripts, so the startup-output
  regression test runs in CI. (SEC-01)

### Fixed

- Fixed saving a setting whose value contains `%` (for example a password
  typed in Settings): the save failed with an error that included the value,
  which was then written to the log, and the restart after a settings change
  stopped. Values with `%` are now saved and read back unchanged, and any
  remaining save error names the setting only. (SEC-01)

## [1.7.5] - 2026-10-15

A safety release. Two incidents in October 2026 drive most of it. In the
first (Obsession), a download that was still being written on the seedbox was
copied early: lftp finished against the short remote file, renamed it to its
final name, and Radarr imported a file about 800 MB short (55,477,377,022 B on
the seedbox, 54,676,946,944 B imported). In the second (Days of Hope), Sonarr
reported season-pack episodes as imported about a minute before the pack
finished transferring; those notices were rejected as "no transfer evidence",
were never repeated, and auto-delete deferred 24 times and gave up, leaving the
pack on disk. This release also carries the two safety follow-ups deferred from
1.7.4 and repairs the PyPI package.

### Changed

- Changed automatic transfers to wait for Sonarr/Radarr to confirm that the
  seedbox download is complete when either integration is enabled. Before
  queueing, SeedSyncarr reads each enabled app's download queue (one shared
  fetch per app per check, with capped backoff while an app is unreachable)
  and releases a root only when a queue record names it exactly (its
  `outputPath` basename equals the root name) and every record for that
  download reports `status` completed with nothing left to download. Size and
  modification-time stability are supporting evidence only. A root that cannot
  be proven complete is held and retried indefinitely, never released because
  time passed. With one app unreachable, the other app can still prove a
  release it identifies exactly. (IMP-02)
- Changed held roots to show as **Waiting** in the file list with a reason:
  "Sonarr unavailable", "Radarr unavailable", "Ambiguous match",
  "Still downloading" or "No matching queue entry". Holds are logged when they
  start, when the reason changes and when they clear — not on every retry.
  (IMP-02)
- Changed the Queue action for an unverified root to ask
  "Completion could not be verified. Transfer and release this item anyway?"
  The confirmation applies to that one transfer attempt only and is never
  remembered for re-queues. The single-file
  `POST /server/command/queue/<file>` endpoint now answers `428` for an
  unverified root unless `release_unverified=true` is passed; completion is
  re-checked when the queued command actually runs. (IMP-02)
- Changed every transfer to write under a temporary `<name>.lftp` file until
  the copy is complete, so an interrupted, retried or restart-recovered copy
  is never at a path Sonarr/Radarr can import. The "Rename unfinished/
  downloading files" setting is removed from the Settings page; the
  `use_temp_file` key is still accepted in `settings.cfg` and ignored. (IMP-01)
- With both Sonarr and Radarr integrations disabled, SeedSyncarr keeps the
  pre-1.7.5 stability-based syncing as a compatibility exception. It cannot
  prove that the seedbox download finished in that mode.

### Fixed

- Fixed the lftp command stream drifting out of step after a command timed
  out: a late reply from the timed-out command could be read as the answer to
  the next one. The stream is now resynchronized before it is used again, and
  a failed resync no longer stops shutdown before child processes are stopped.
  (XFER-06)
- Fixed the auto-delete timer being able to fire for a root whose transfer
  had been submitted to lftp but not yet observed in its status. Deletion and
  queueing now reserve the root for their whole lifetime — including the
  deletion subprocess and its launch — so a delete and a queue of the same
  root can never overlap. A re-queue or lifecycle reset cancels any
  auto-delete timer armed for the previous attempt. (DEL-01)
- Fixed season-pack episodes imported while their siblings were still
  transferring losing their import credit. A Sonarr/Radarr notice for a
  uniquely identified, fully transferred episode is now credited and saved
  immediately, survives a restart, and lets cleanup finish once the whole
  pack is transferred and every required video is imported. Credit alone
  never authorizes deleting the folder, and the ambiguous-file-name rejection
  from 1.7.4 still applies. A notice naming the pack folder itself while the
  pack is still transferring is ignored rather than kept for later. (IMP-03)
- Fixed the PyPI package: the wheel and sdist now contain only the
  application modules with correct paths, and CI builds and checks the
  package on every push before anything is published. (REL-02)

### Security

- Rolled in dependency updates: `cryptography` 50.0.2 and `pytz` 2026.5
  (shipped), and `source-map-js` 1.2.2 (build-only; GHSA advisory for
  event-loop denial of service via indexed source-map section offsets).

## [1.7.4] - 2026-10-09

1.7.3 was never tagged; the staged-extraction and auto-delete re-arm fixes
written up for it below ship in this release together with the safety patch.

Two defects from one incident (2026-09-16, a 96-volume rar'd 2160p release
with a 38.5 GB mkv inside). Archives were unpacked straight into the release
folder, so Radarr's completed-download handling — which watches that same
folder through the download-client path mapping — saw the mkv appear next to
the rars and imported a ~6 GB partial of it 90 seconds into a 12-minute
extraction, deleting the previous 68.8 GB library file as an "Upgrade" on the
way. The outcome was only benign because Radarr hardlinked on the same volume
and unrar kept writing into the shared inode; a copy fallback would have left
a truncated library file. The import webhook then armed auto-delete, whose
timer fired while the root was still extracting, logged a skip, and was never
re-armed — the 77 GB local copy (rars plus mkv) would have sat forever. Same
family as the v1.7.1 truncated-snapshot incidents, on the extract side
instead of the transfer side.

### Fixed

- Fixed extraction output being visible to Sonarr/Radarr while it was still
  being written. Each archive is now unpacked into a staging directory on the
  same filesystem, `<extract root>/.seedsyncarr-extracting/<release>/…`, and
  its output is moved into the release folder with an atomic rename only
  after the extractor returns successfully — so the arrs can only ever see a
  complete file. A failed extraction leaves the release folder untouched and
  discards the staging output; an extracted file or directory whose target
  already exists (e.g. a truncated copy from a pre-fix extraction) replaces
  it, whatever the existing entry's type; any symlink an archive carries is
  dropped with a warning naming its target and is never published into the
  release folder. The staging
  directory is excluded from the local scan so it never appears in the UI,
  and a stale one left by an interrupted extraction is removed at startup
  with a warning. A release still reports extraction complete only after
  every one of its archives has been extracted and moved.
- Fixed an auto-delete that was skipped for a retriable reason never being
  retried. The code called these skips "retriable", but the timer was only
  ever armed by the webhook path, so a root still extracting (or a pack with
  a sibling still downloading, or not every episode imported yet) at
  timer-fire time was silently abandoned. Those skips now re-arm the timer
  for another `delay_seconds`, logging
  `Auto-delete deferred for '<root>' (attempt n/24): <reason>; retrying in <delay> s`
  each time, and give up with a single warning after 24 deferrals (about two
  hours at a 300 s delay). Terminal skips — feature disabled, dry-run, file
  gone from the model, no download evidence, BFS node limit — still never
  re-arm; a fresh webhook import resets the budget; shutdown cancels re-armed
  timers like any other.
- Fixed a Sonarr/Radarr import being credited to the wrong download when its
  file name matched more than one release. The webhook handler credited the
  import to whichever release it happened to look up last, so auto-delete
  could remove a download that had not been imported. A webhook file name
  that matches more than one release — across releases or within one pack,
  compared case-insensitively — is now rejected with a warning naming the
  candidates; nothing is recorded as imported and nothing is deleted for it.
- Fixed a momentary lftp hiccup being read as "nothing is downloading". An
  unreadable or timed-out lftp status is now treated as "unavailable" rather
  than "no jobs": files keep their Downloading/Queued state, nothing is
  marked downloaded because a preallocated local file happens to have its
  full size, and nothing is re-queued, deleted or extracted on that cycle.
  The status parser no longer swallows the header line of the job that
  follows a job it cannot fully parse, and the remote and local "stable for
  N seconds" clocks advance only on successful scans, so a failed scan can
  no longer make a growing file look stable.
- Changed Stop while lftp status is unavailable to report an error instead
  of a false success. Stop used to say it had succeeded while lftp kept
  downloading; it now returns the generic "Lftp error", marks nothing as
  stopped, and can be retried once status recovers.
- Fixed a failed save leaving `settings.cfg`, `controller.persist` or
  `autoqueue.persist` empty or partial. The old writer truncated the file
  before serializing, so a serialization error, a full disk or a crash
  mid-write left a file the next start treated as corrupt, set aside, and
  replaced with defaults. Each file is now written to a 0600 temp file in
  the same directory, flushed to disk, and swapped in with an atomic rename;
  on any failure the previous good copy stays in place and the temp file is
  removed.

### Internal

- `Constants.EXTRACT_STAGING_DIR_NAME` is shared by the extract dispatcher
  (writer) and the local scanner (exclusion) so the two cannot disagree.
- New `test_dispatch_staging.py` proves the release folder does not change
  while a patched extractor is mid-write, that the final file has its full
  size when `extract_completed` fires, that a failed extraction leaves no
  residue, existing-target replacement, directory merge, stale-staging
  startup cleanup, and one real zip round trip through patool. New
  `test_auto_delete_rearm.py` replays the incident timeline and covers the
  unsafe-child and partial-coverage deferrals, every terminal skip, the
  give-up path, counter reset on success and on a fresh webhook, and
  shutdown cancellation of a re-armed timer. The existing extract dispatch
  tests now expect the staging path as the extractor's output directory.
- New `test_import_ambiguity.py` covers cross-release and within-pack
  file-name collisions on the webhook path. New
  `test_transfer_state_safety.py`, `test_scan_clock_safety.py` and
  `test_lftp_status_contract.py` cover the unavailable-status contract, the
  Stop error, the parser's job-header handling, and scan-clock stability.
  New `TestPersistAtomicWrite` in `test_persist.py` injects a failure at
  every step of the persist write and checks the original survives
  byte-for-byte with no temp file left behind.
- Each safety fix was recorded failing before the change and passing after
  it; the evidence lives in `116-REL01-EVIDENCE.md`,
  `117-REL01-EVIDENCE.md` and `118-REL01-EVIDENCE.md` under `.planning/`.

## [1.7.2] - 2026-09-05

A hotfix for a regression introduced by v1.7.1's level-triggered auto-queue
sweep: the moment a transfer finished, the sweep could re-queue it. The
controller reads lftp job status synchronously but local folder scans arrive
asynchronously, so the first cycle after lftp renamed the finished temp file
could pair "no lftp job" with a scan that still showed the partial size —
which is exactly the stranded-partial shape v1.7.1 was built to recover.
Because the re-download started before the next scan, the app never saw the
file as downloaded, the Radarr import that followed was rejected as having
no transfer evidence, and a duplicate 33 GB copy was pulled from the seedbox
(incident 2026-09-05, Road to Perdition).

### Fixed

- Fixed the auto-queue sweep re-queueing a transfer that had just completed
  when the first post-completion cycle saw a stale local scan. A file is now
  only a sweep candidate once it has been continuously idle with an
  unchanged local size for `local_stability_seconds` (default 30) of the
  local-scan clock; leaving the idle state restarts the window regardless
  of size history, so a completed transfer is always re-read by a fresh scan
  (and committed as downloaded) before the sweep may act on it. Stranded
  partials still recover, about 30 seconds later than in v1.7.1.

### Added

- New config `AutoQueue.local_stability_seconds` (integer ≥ 0; 0 disables
  the gate). Existing config files migrate automatically with the default
  of 30; e2e disables it alongside the remote gate.

### Internal

- New `TestAutoQueueLocalStabilityGate` suite replays the incident on the
  local scan clock: stale-scan completion, interrupted-transfer recovery,
  window restart on leaving idle with an unchanged (sparse) local size,
  datetime scan times, no-scan-yet blocking, and the disabled-gate path.

## [1.7.1] - 2026-09-05

A hotfix for a defect the v1.7.0 postmortem confirmed in production three
times in one week: releases grabbed while the seedbox torrent was still
downloading were synced as truncated snapshots, imported truncated into the
media library by Sonarr/Radarr, and never completed. The truncation escaped
every v1.7.0 gate because auto-queue was edge-triggered: completing the
partial transfer required a remote-size-change event to arrive at exactly
the right moment, which the queue→transfer→complete window never allowed.

### Fixed

- Fixed in-progress seedbox torrents being synced as truncated snapshots and
  never re-queued (incidents 2026-08-29 The Young Ones S02 at 69–99% per
  episode, 2026-09-02 28 Days Later at 98.6%, 2026-09-03 Fawlty Towers S02
  at 77–95%; all three imported truncated into the library). Auto-queue is
  now a level-triggered sweep over the current model: any idle file whose
  remote copy is bigger than its local copy is re-queued once its remote
  size has been stable for `remote_stability_seconds` (default 90) of the
  remote-scan clock — so a torrent still being written on the seedbox is
  never grabbed mid-write, and a stranded partial recovers on the next scan
  cycle without needing an event. User-stopped and already-downloaded files
  stay excluded via the existing persist guards.

### Added

- New config `AutoQueue.remote_stability_seconds` (integer ≥ 0; 0 disables
  the stability gate). Existing config files migrate automatically with the
  default of 90. The one visible trade-off: brand-new downloads start about
  90 seconds later than before — the price of never syncing a half-written
  torrent.

### Internal

- A 300-second scan-clock cooldown between sweep attempts for the same file
  prevents duplicate lftp queue commands while a just-queued file waits for
  its transfer to appear (applied independent of the stability gate).
- Auto-queue's stability clock consumes the remote scanner's `datetime`
  timestamps directly; new tests pin the datetime contract, the stability
  gate, the stranded-partial sweep, the disabled-gate cooldown, and a
  composed ModelBuilder→diff→listener pipeline reproduction of the
  postmortem incident shape.

## [1.7.0] - 2026-08-27

A reliability release closing the August incident cluster: releases that were
downloaded, imported, and deliberately deleted kept re-downloading from the
seedbox at every app restart; an auto-delete triggered by a Sonarr import
deleted a directory SeedSyncarr never owned; the ActiveScanner logged one
warning per second for entire transfers; and a wedged lftp could freeze the
whole app for hours — invisibly, because the container's log driver had
silently stopped recording. The root cause was one state-model gap with five
faces: completed transfers frequently never reached the persisted `downloaded`
list, and everything dangerous keyed off that list being right. Downloaded
tracking is now evidence-based and self-healing, destructive actions require
it, and existing persist files migrate themselves on first start with no
manual step.

### Fixed

- Fixed deleted releases re-downloading at every restart (incidents
  2026-08-22 and 2026-08-27). Completed-transfer tracking was edge-triggered:
  a release was only committed to the `downloaded` list if a model rebuild
  happened to observe the moment it finished, which restarts, duplicate lftp
  jobs, and fast import-then-delete sequences routinely prevented. Releases
  stuck in `imported`-but-not-`downloaded` were re-queued en masse seconds
  after every app restart (verified in production logs: nine releases queued
  in one millisecond after a restart). The commit is now level-triggered —
  every model build records any complete or imported release — and existing
  persist files self-heal on the first build after upgrade.
- Fixed auto-delete acting on directories SeedSyncarr never downloaded
  (incident 2026-08-21: a Sonarr import from an unrelated application's
  directory under the staging root deleted that entire directory). Webhook
  imports are only recorded — and auto-delete only armed — for releases with
  download evidence: already tracked as downloaded, or a complete local copy
  of a release that exists on the seedbox. Auto-delete additionally refuses
  outright to delete anything not in the downloaded list.
- Fixed the delete/re-queue race: auto-queue commands now re-check the
  stopped/downloaded guards at execution time, so a Delete Local landing
  between an auto-queue decision and its execution wins instead of being
  overwritten. Auto-queue commands also no longer clear the stopped flag.
- Fixed ActiveScanner logging "Path does not exist" once per second for the
  entire duration of every temp-file download (~172k lines/day measured).
  The active scanner now resolves `.lftp` temp names like the local scanner
  always has, and any genuinely missing path warns once then backs off to
  debug until it resolves.
- Fixed a wedged lftp freezing the app for hours. Every controller cycle
  called lftp status with a 180-second timeout; with lftp stuck, commands
  drained at minutes per cycle and the web worker pool exhausted (port
  accepted connections then reset). A circuit breaker now detects a stalled
  status call (>30s) and backs off polling for 60s, keeping the app
  responsive while lftp recovers.
- Fixed e2e seed fixture to poll for the "Skipped (remote)" badge after a
  local delete instead of racing the model update.

### Changed

- Delete Local is now a durable decision: a locally deleted release shows the
  amber "Skipped (remote)" badge and will not re-download while its seedbox
  copy remains. To deliberately re-download, press Queue — an explicit user
  Queue now clears the release's tracking and starts a fresh lifecycle.
  (Sonarr/Radarr re-grabs are unaffected: the 24-hour re-grab detection from
  1.6.0 still clears tracking automatically.)
- Logs are now written to rotating files under `/config/log` in addition to
  stdout. During the August incidents, Synology's container log driver had
  silently dropped all output for five days after hitting its size cap,
  leaving the incidents undiagnosable; file logs survive independent of the
  container log driver while `docker logs` keeps working.
- CI pins ruff to the version in poetry.lock (an unpinned install pulled the
  new ruff 0.16 release, whose changed defaults failed the whole tree with
  926 errors unrelated to the change under test).

### Security

- Sanitized remote-scanner-derived file names in the two new downloaded-list
  log calls (CWE-117 log injection), keeping the codebase-wide convention.
- Resolved all 22 open Dependabot alerts across pip and npm, including:
  cryptography 48.0.1 → 50.0.1 (2 high), pymdown-extensions → 11.0.2 (high +
  medium), webob → 1.8.11, fast-uri → 3.1.6 (high), postcss → 8.5.26 (high +
  medium), socket.io-parser → 4.2.7 (high), ip-address → 10.5.0 (high + 2
  medium), @angular/common → 22.1.3 (high), hono → 4.13.3 and
  @hono/node-server → 1.19.17 (4 medium/low), and removal of undici (1 high,
  4 medium). Also setuptools → 83.0.0 (moderate) and assorted dev-dependency
  updates (pytest, testfixtures, mkdocs-material, puppeteer, ruff 0.15.22).

## [1.6.0] - 2026-07-23

A reliability release driven by a production incident: a completed seedbox
download was silently never synced, because tracking state left over from an
earlier download/import of the same release name permanently blacklisted it
from auto-queue while the failure was invisible in the dashboard. This release
fixes the root causes, makes *arr import detection strictly evidence-based,
and surfaces skipped files in the UI. Existing config and persist files load
unchanged; a new persist field (`absent_since`) is added automatically on the
next save, with no migration step.

### Fixed

- Fixed re-grabbed releases being silently blacklisted forever. Downloaded and
  imported tracking entries are keyed by file name and were kept indefinitely,
  so when Sonarr/Radarr re-grabbed a release that had been synced and imported
  months earlier, the re-appearing remote file was marked Deleted and
  auto-queue skipped it with no error. SeedSyncarr now records when a tracked
  file disappears from both the seedbox and local storage; if it re-appears
  remotely after more than 24 hours of absence, that is treated as a new
  lifecycle (a re-grab) and the stale tracking is cleared so the file syncs
  fresh. The 24-hour threshold prevents a transient empty remote scan from
  clearing tracking en masse (which would re-download still-seeding,
  already-imported files), and the absence clock only advances on successful
  remote scans, so a seedbox outage does not count toward it.
- Fixed interrupted downloads becoming permanently un-queueable. A file was
  marked "downloaded" as soon as its transfer started writing bytes; if the
  transfer was interrupted (app restart, lftp crash) and the partial file
  disappeared, the file was marked Deleted on the next model build and skipped
  by auto-queue forever. Only completed downloads are now tracked. Files that
  did complete and were then moved or deleted by external tools (e.g. a
  Sonarr/Radarr import) still never re-download.
- Fixed a webhook false-import vector. A Sonarr/Radarr "Download" event
  without a source file path fell back to the release title — which for a
  single-file release equals the tracked file name exactly — so such an event
  could mark a file imported (and arm auto-delete) without any real import.
  Import detection now requires `movieFile.sourcePath` /
  `episodeFile.sourcePath`; Download events without it are logged and ignored.
  The failure direction is safe: a missed import means no auto-delete, never a
  wrong one.
- Fixed the dashboard file list being able to freeze silently and render zero
  files: an error while processing a single model update killed the update
  subscription permanently. The view now recovers by rebuilding from the full
  model and keeps processing subsequent updates.
- Fixed the System Event Log spinner never resolving when no log lines arrive
  within the stream's short replay window. It now shows "No recent events"
  once the stream connects.

### Changed

- The initial file list is sent to the browser as a single snapshot event
  instead of one event per file. With hundreds of tracked files, the per-file
  burst forced the frontend through hundreds of re-sort/render cycles on page
  load and could starve the browser main thread.
- Files in the Deleted state that still exist on the seedbox with no local
  copy now show an amber "Skipped (remote)" badge instead of a red "Deleted"
  badge, making intentionally-skipped (and wrongly-stuck) files visible at a
  glance.
- Every webhook import decision is now logged with its provenance (event type
  and the payload field that produced the file name), and ignored webhook
  event types are logged at INFO, so any unexplained import mark can be traced
  to the exact webhook that caused it.

## [1.5.1] - 2026-07-06

A bug-fix release. It stops the container from slowly accumulating defunct
("zombie") child processes over time. Existing config files load unchanged with
no migration step.

### Fixed

- Fixed an accumulation of zombie (`<defunct>`) child processes. The application
  process ran as PID 1 inside the container, and a plain PID 1 does not receive
  the kernel's automatic reaping of children that exit or are reparented to it.
  Because the app spawns `ssh`/`scp` (remote scan) and `lftp` (downloads) on
  every scan cycle, exited children piled up as zombies — over a thousand were
  observed in long-running deployments, which would eventually exhaust the
  process table and prevent new processes from starting. The app is now launched
  under `tini` as the container's init, which reaps these children. Signal
  forwarding is preserved, so container stop/restart behaves exactly as before.
  This is a Docker-image change only; there are no application-code or config
  changes.

## [1.5.0] - 2026-06-22

A reliability and security-maintenance release. It makes the remote scanner
recover automatically from transient network blips instead of going dark until
a manual restart, and clears every outstanding dependency advisory. Existing
config files load unchanged with no migration step.

### Added

- Automatic scanner recovery from transient remote name-resolution failures.
  A scan that hits a momentary DNS/SSH name-resolution error (for example
  `Could not resolve hostname` or a fleeting `Bad hostname`) is now retried
  in-scan with bounded, jittered backoff (a capped number of attempts, never an
  infinite loop) instead of terminating the scanner. The file list keeps
  updating once the blip clears. A genuinely wrong or persistently-unresolvable
  host still surfaces to the operator exactly as before once retries are
  exhausted, so real configuration mistakes still stop and prompt.
- Bounded controller auto-restart. If the controller dies from a
  permanent-class error it now auto-restarts through the existing service
  recovery path instead of staying down indefinitely, with the restart budget
  bounded so an unrecoverable condition cannot become a restart loop. UI-driven
  restarts do not consume the auto-recovery budget.

### Security

- Cleared all 8 open Dependabot alerts (3 high, 5 medium) by merging the
  outstanding dependency PRs and forcing the build-time `piscina` dependency to
  a patched version via an npm override. No runtime image changes — the affected
  packages are build/dev tooling only.

## [1.4.2] - 2026-06-15

A bug-fix and security-maintenance release. It fixes a startup hang that could
leave the container unable to serve after a fresh deploy, and clears the
remaining flagged dependency advisories. Existing config files load unchanged
with no migration step.

### Fixed

- Fixed a startup hang on Linux deployments. The multiprocessing logger forced
  the `spawn` start method, which launched a resource-tracker helper that
  re-execs the interpreter; on some container filesystems that step blocked
  indefinitely, so the web server never started and the container wedged during
  config setup. The logger now uses `fork` where available (Linux), falling
  back to the platform default elsewhere.

### Security

- Updated `cryptography` to 48.0.1, which ships patched OpenSSL in its wheels
  (resolves two high-severity Dependabot alerts).
- Updated `@angular/common` and `@angular/compiler` to 22.0.1, resolving
  high-severity cache-poisoning and date-formatting denial-of-service issues and
  a two-way-binding sanitization bypass.
- Updated the `vite` and `@babel/core` build dependencies to patched versions,
  clearing the remaining flagged build-time advisories.

## [1.4.1] - 2026-06-15

A security-maintenance release. No behavior changes — it pulls in upstream patches for two flagged frontend build/runtime dependencies. Existing config files load unchanged with no migration step.

### Security

- Updated `@angular/core` to 22.0.1, which patches a high-severity client-hydration issue (DOM clobbering and response-cache poisoning) in the Angular runtime (resolves Dependabot alert GHSA-rgjc-h3x7-9mwg).
- Pinned `esbuild` to 0.28.1 to clear two flagged build-time advisories (Dependabot alerts #20 and #21).

## [1.4.0] - 2026-06-03

A hardening and documentation release that closes the remaining public-facing rough edges and rebuilds the project's documentation surface. The one breaking change is the config-set endpoint moving from a GET path to a POST body so credentials no longer travel in URLs or server logs; on-disk config files (including encrypted ones) load unchanged with no migration step.

### Changed

- **Breaking:** Configuration values are now set via `POST /server/config/set` with a JSON body (`{section, key, value}`); the legacy `GET /server/config/set/{section}/{key}/{value}` path has been removed so credential values no longer appear as URL path segments in access logs, browser history, or reverse-proxy logs. The Angular settings page and the end-to-end setup use the new endpoint; saved settings round-trip unchanged.

### Added

- A prominent startup warning when the server binds to a non-loopback interface with no `api_token` configured, so an unauthenticated posture is no longer silent (default behavior unchanged).
- A prominent startup warning when the webhook endpoint is reachable with no `webhook_secret` set and `webhook_require_secret` off (default behavior unchanged).
- A one-time warning when startup falls back to the legacy `~/.seedsync` configuration directory because the configured directory is absent.

### Fixed

- Failures during local file deletion are now logged with context instead of being silently swallowed, so a failed cleanup leaves an observable signal in the logs.
- Background process startup now strips non-picklable thread objects from the subprocess state during serialization (via `__getstate__`), so `AppProcess` subclasses pickle cleanly and the full test suite passes under both `fork` and `spawn` start methods.

### Documentation

- Rebuilt the README, `SECURITY.md`, and community-health files (`CONTRIBUTING.md`, `CODE_OF_CONDUCT.md`) and added a v1.4.0 release entry, following a cynical-reader teardown and an adversarial content pass over the drafts.
- Renamed `LICENSE.txt` to `LICENSE` so the repository license is detected correctly, and added run/tooling artifacts to `.gitignore`.

## [1.3.0] - 2026-06-02

A reliability and quality release delivered across four work streams (test coverage, known bugs + security, dependency cleanup, and a behavior-preserving backend refactor). No configuration changes or migrations are required; existing config files (including encrypted ones) load unchanged.

### Security

- The Sonarr/Radarr webhook can now be configured to reject unauthenticated calls when no secret is set (opt-in fail-closed, default behavior unchanged), and is rate-limited like other mutable endpoints.
- Remote- and user-supplied file names are sanitized for CR/LF and control characters before reaching log lines, closing a log-forging surface (CWE-117).
- The config API response no longer distinguishes set-vs-unset secret fields beyond the explicit boolean flag.
- The confirmation modal is now built structurally via `Renderer2` text nodes instead of an `innerHTML` sink, eliminating an XSS vector when rendering file names.

### Fixed

- Auto-delete timers are tracked and cancelled on controller shutdown, and a timer callback that fires during shutdown no-ops instead of acting against a half-torn-down model.
- The SSE stream registry no longer leaves an orphaned subscription when a reconnect fires in the same tick as a timeout.
- Background multiprocessing logging now creates its queue from a shared `spawn`-compatible context, fixing failures under `spawn`-mode process startup.

### Changed

- Removed three end-of-life frontend dependencies (jQuery 4, Font Awesome 4.7, and css-element-queries) and migrated all icons to Phosphor; the production bundle ships less code with no visual or behavioral change.
- Development-only mock fixtures are now fully excluded from the production bundle via Angular `fileReplacements`.
- Refactored several large backend components into smaller, single-responsibility pieces — declarative `Config` secret-field discovery, a shared single-action request-dispatch helper, and decomposition of the `Controller` class into focused collaborators. Behavior is unchanged.
- Closed eight test-coverage gaps and ratcheted CI coverage floors (Python and Angular) so regressions are caught earlier.

## [1.2.5] - 2026-05-28

### Security

- Updated `tmp` to 0.2.7 to address GHSA-ph9p-34f9-6g65 / CVE-2026-44705 (path traversal via unsanitized prefix/postfix). The vulnerable package was a transitive dependency of the Angular test toolchain only and is not present in the published Docker runtime, but the lockfile has been updated to clear the advisory.

### Changed

- Updated Angular framework and CLI to 21.2.14, along with `@typescript-eslint/*` 8.60.0 and `sass` 1.100.0.
- Updated development tooling: Puppeteer 25.1.0, Ruff 0.15.14, and `testfixtures` 12.0.0.

## [1.2.4] - 2026-05-20

### Changed

- Refreshed frontend and Python dependencies, including Angular 21.2.13 patch updates, `zone.js` 0.16.2, `requests` 2.34.2, and `patool` 4.0.5.
- Updated development tooling: Puppeteer 25, Playwright 1.60, TypeScript ESLint 8.59.4, ESLint 10.4, and Ruff 0.15.13.

## [1.2.3] - 2026-05-11

### Security

- Updated `urllib3` to 2.7.0 to address GHSA-mf9v-mfxr-j63j / CVE-2026-44432.

### Changed

- Refreshed frontend and Python runtime dependencies, including timezone data.
- Updated frontend build dependencies and resolved dependency advisory coverage in the web UI toolchain.
- Improved release validation so future published versions are checked against their release metadata before publishing.

## [1.2.2] - 2026-05-05

### Fixed

- Failed remote, local, or active scans are ignored when feeding the model builder, preventing transient scan failures from clearing visible transfer state.
- Scanner dead-process detection now avoids false error reports during shutdown, terminates scanner subprocesses after unexpected failures, and surfaces a clear controller error without internal diagnostic details.

## [1.2.1] - 2026-04-29

### Changed

- Updated development dependencies including Angular npm packages, PostCSS, Ruff, and PyInstaller.

### Fixed

- Repaired E2E CI SSH-key mounting for current GitHub Actions/Node runner behavior.
- Restored E2E setup completeness by supplying required remote password and rate-limit fixture values.
- Fixed E2E remote filesystem permissions for the SSH user and remote scan directory.
- Scoped compose builds to test services, forced the default buildx builder for compose steps, and resolved Python test build/lint failures.

## [1.2.0] - 2026-04-28

### Added

- Sliding-window rate limiting for mutable HTTP endpoints, with unit coverage for controller, config, and status handlers.
- Additional backend coverage for SSE streaming, webhooks, `DeleteRemoteProcess`, `ActiveScanner`, and scanner/process edge cases.
- Logs and Settings E2E specs plus page-object helpers for the web UI.
- Docker E2E validation scripts for compose schema, status parsing, setup patterns, and run-time environment checks.

### Changed

- Migrated Angular HTTP tests to the modern `provideHttpClient` / `provideHttpClientTesting` APIs.
- Refactored Python test helpers and controller fixtures to reduce duplication and make integration tests clearer.
- Documented Python test architecture tradeoffs and known coverage gaps.

### Fixed

- Fixed Python test defects around false coverage, temporary-file leaks, bare file handles, logger handler leaks, swallowed thread assertions, and busy-wait CPU spin.
- Fixed Angular test issues around fakeAsync cleanup, subscription teardown, optional assertion guards, and stale comments.
- Fixed E2E flakiness around Playwright selectors, API response waiting, arm64 sort determinism, Docker health checks, and shell-script failure handling.

### Security

- Hardened GitHub Actions CI with least-privilege permissions, SHA-pinned actions, safer expression quoting, and stricter shell behavior.
- Hardened E2E Docker SSH flows with ephemeral keys, non-root `sshd`, password-auth removal, and clearer key-generation failure handling.
- Tightened Semgrep rules for JavaScript NoSQL-injection and XSS eval patterns, reducing false positives while preserving signal.

## [1.1.2] - 2026-04-23

### Fixed

- Bulk-actions bar now sticks to the bottom of the viewport instead of rendering inline below the table, making it visible without scrolling.

## [1.1.1] - 2026-04-22

### Added

- Optional encryption at rest for config secrets (API token, webhook secret, Sonarr/Radarr API keys, remote password). Enable via `[Encryption]` section in config; a keyfile is generated on first enable with restrictive permissions.
- pip install support (`pip install seedsyncarr`) as an alternative to Docker.

### Changed

- Phosphor Icons self-hosted via npm instead of unpkg CDN — eliminates external script dependency and CSP violations.
- Removed Google Fonts (Inter, JetBrains Mono) — restored system font stack for zero external font dependencies.
- Replaced Debian package distribution with pip install.

### Fixed

- Bulk-actions bar now shows "Re-Queue from Remote" when the selection includes deleted files, matching the single-file behavior.
- Auto-delete for multi-file packs waits until every child file is confirmed as imported before deleting, preventing premature deletion when an import is silently rejected.
- E2E tests no longer fail due to CSP violations from external CDN resources.

### Security

- Updated `basic-ftp` transitive dependency to 5.3.0+ to close a denial-of-service advisory (GHSA-rp42-5vxx-qpwr).

## [1.1.0] - 2026-04-20

### Added

- Per-file selection and shift-range select with a bulk-actions bar for Queue, Stop, Extract, Delete Local, and Delete Remote operations on multiple files.
- Dashboard filter with URL persistence: filter transfers by status with state preserved in the browser URL for sharing and page reloads.
- Storage capacity tiles on the dashboard showing local disk and seedbox usage with warning and danger color thresholds.
- New navigation bar with live connection status indicator and notification panel.

### Changed

- Transfer table redesigned with search, pagination, status badges, and progress bars.
- Settings page reorganized into card sections with toggle switches and inline AutoQueue pattern management.
- Logs page updated with full-viewport terminal view, log-level filter buttons, and regex search.
- About page updated with version badge and system information table.
- Color theme unified consistently across all pages.

## [1.0.0] - 2026-04-08

### Added

- LFTP-based file synchronization from remote seedbox to local server
- Web UI for monitoring and controlling transfers with real-time status via SSE
- Sonarr and Radarr webhook integration for automated media imports with auto-delete
- AutoQueue with pattern-based file selection
- Automatic file extraction after sync completes
- Docker images for amd64 and arm64
- Dark mode UI with Deep Moss and Amber palette
- API token authentication (Bearer tokens)
- Security hardening: HMAC webhooks, CSP, DNS rebinding prevention, credential redaction

[1.4.0]: https://github.com/thejuran/seedsyncarr/compare/v1.3.0...v1.4.0
[1.3.0]: https://github.com/thejuran/seedsyncarr/compare/v1.2.5...v1.3.0
[1.2.3]: https://github.com/thejuran/seedsyncarr/compare/v1.2.2...v1.2.3
[1.2.2]: https://github.com/thejuran/seedsyncarr/compare/v1.2.1...v1.2.2
[1.2.1]: https://github.com/thejuran/seedsyncarr/compare/v1.2.0...v1.2.1
[1.2.0]: https://github.com/thejuran/seedsyncarr/compare/v1.1.2...v1.2.0
[1.1.2]: https://github.com/thejuran/seedsyncarr/compare/v1.1.1...v1.1.2
[1.1.1]: https://github.com/thejuran/seedsyncarr/compare/v1.1.0...v1.1.1
[1.1.0]: https://github.com/thejuran/seedsyncarr/compare/v1.0.0...v1.1.0
[1.0.0]: https://github.com/thejuran/seedsyncarr/releases/tag/v1.0.0
