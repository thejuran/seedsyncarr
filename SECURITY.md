# Security Policy

## Supported Versions

The following versions of SeedSyncarr receive security updates:

| Version | Supported          |
| ------- | ------------------ |
| 1.x.x   | :white_check_mark: |
| < 1.0   | :x:                |

## Reporting a Vulnerability

We take security vulnerabilities seriously. If you discover a security issue, please report it responsibly.

### How to Report

1. **Do not** open a public GitHub issue for security vulnerabilities
2. Use the GitHub private security advisory: **[Report a vulnerability](https://github.com/thejuran/seedsyncarr/security/advisories/new)**
3. Include the following information:
   - Description of the vulnerability
   - Steps to reproduce
   - Potential impact
   - Suggested fix (if any)

### What to Expect

- **Acknowledgment**: Within 48 hours of your report
- **Initial assessment**: Within 1 week
- **Resolution timeline**: Depends on severity, typically 2-4 weeks for critical issues

### Disclosure Policy

- We will work with you to understand and resolve the issue
- We request that you give us reasonable time to address the vulnerability before public disclosure
- We will credit you in the security advisory (unless you prefer to remain anonymous)

## Security posture

SeedSyncarr is designed to be self-hosted on a private network. Some of the protections below are always on (connection-URL guard, CSP headers, rate limiting, log-injection protection, pruning eligibility checks); others are off until you configure them (encryption at rest, Bearer auth, webhook signature verification):

- **Encrypted secrets at rest (opt-in)** — Off by default: unless you set `[Encryption] enabled = True` in `settings.cfg`, secrets are stored in plaintext. When enabled, the seedbox password, API tokens, webhook secrets, and *arr API keys are Fernet-encrypted in the config file (AES-128-CBC + HMAC-SHA256); the keyfile is created with restrictive (0600) permissions on first enable.
- **Webhook signature verification (opt-in)** — Off unless `webhook_secret` is set. When it is set, each Sonarr/Radarr webhook call must carry an HMAC-SHA256 of the request body in the `X-Webhook-Signature` header; a missing or invalid signature is rejected with 401. With `webhook_require_secret = true` and no `webhook_secret` set, every call is rejected with 503 (a configuration guard, since there is no secret to verify against). Sonarr and Radarr do not sign requests (they send only fixed headers or basic auth), so with a direct Sonarr/Radarr webhook either of those configurations rejects their import webhooks, imports are never confirmed and pruning stops. Verification therefore needs a sender that signs each request, and for direct Sonarr/Radarr webhooks the practical protection is restricting network access to port 8800.
- **Pruning eligibility (always on when Post-Import Pruning is enabled)** — An import webhook never authorizes a deletion by itself. SeedSyncarr deletes a local release only when it holds its own ownership record for it (written before the transfer started into an empty destination; never created from a name or size match, an import webhook, or the pre-1.8.2 downloaded list), the transfer was verified complete, and every file in the folder is one it transferred or extracted and still has the recorded size, modification time and inode (see the residual risks for what this comparison does not catch). Anything else in the folder, including metadata files, leaves the whole folder in place, and the reason is logged. A transfer whose ownership record cannot be saved is not started; nothing is transferred or changed, and it can be retried once the storage problem is fixed. A claim for a transfer that was abandoned before anything was written is dropped, so a copy placed there by hand later is not pruned. Manual Delete Local in the UI is a user action and is not subject to this check.
- **Bearer auth** — When `api_token` is set, the `/server/*` API requires a Bearer token (constant-time compare; allow-all when unset for backward compatibility), except for three exempt routes: the webhook endpoints, the health check (`/server/status`) and the live event stream (`/server/stream`, which carries the application log and the full seedbox and local file list). Set `api_token` for any non-loopback bind. Note that the web UI shell is served on the same address and carries the token so the in-browser app can call the API; `api_token` gates the API, not network reachability of the UI — put SeedSyncarr behind an authenticating reverse proxy for any untrusted network.
- **IP-resolution guard on *arr connection URLs** — When you test a Sonarr/Radarr connection, the URL is resolved via `socket.getaddrinfo` before any request. Private-network addresses (LAN ranges, Tailscale/CGNAT, and Docker container or host names that resolve to them) and public addresses are allowed; cloud-metadata and other link-local addresses, unspecified, reserved and multicast addresses, and loopback addresses outside Sonarr's and Radarr's default ports (8989/7878) are refused with a specific reason, and URLs that could be read two ways are refused. This is an SSRF guard scoped to the *arr connection URL (not a full SSRF library; DNS-rebinding/TOCTOU is a documented out-of-scope limitation for a homelab tool). SeedSyncarr *receives* import webhooks; it does not send outbound webhooks.
- **CSP headers** — A Content Security Policy header is sent on all responses, layered with Angular's hash-based meta CSP.
- **Rate limiting** — The following endpoints carry rate-limiting decorators: the Sonarr/Radarr webhook endpoints (60 req/60s), the POST config-set endpoint (60 req/60s), the Sonarr/Radarr test-connection endpoints (5 req/60s), the bulk-command endpoint (10 req/60s), and the status endpoint (60 req/60s). Single-file command endpoints, the server-restart endpoint, and autoqueue endpoints are not rate-limited.
- **Log-injection protection** — File names are sanitized for CR/LF and control characters before reaching log lines (CWE-117).

**This is not a substitute for network isolation.** Place SeedSyncarr behind a reverse proxy with authentication if you expose it beyond localhost.

**Residual risks of Post-Import Pruning.** The ownership rule is a safety fix; it narrows what pruning can delete, but it does not claim zero data-loss risk. These cases are accepted and remain:

1. A copy SeedSyncarr did not write, sitting in a folder it claimed, at the moment the transfer is verified complete. SeedSyncarr records what is on disk at that moment as transferred. This can happen in three ways: someone copies a file into the release folder under the exact name of a file SeedSyncarr is transferring while that transfer is queued or running; SeedSyncarr wrote part of a file, the transfer was abandoned, and a person or another tool finished the file; or a transfer was abandoned before anything was written and a same-named copy was placed there before SeedSyncarr dropped the claim (it does so after two checks that find nothing being transferred and nothing on disk, and at startup) or while SeedSyncarr was not running. A file changed or replaced after the transfer is verified complete is caught by the identity comparison in most cases, not in all (see 5).
2. A file written into a release folder between the final ownership check and the removal of the folder is removed with it. The window has no fixed length. SeedSyncarr keeps its own transfers out of it, and its own extractions as far as it can tell where they write: a transfer or an extraction of the same release is refused while the deletion runs, and the deletion waits while one is submitted or running; an extraction that can write into other release folders (a single-file archive extracted into the downloads folder, any extraction when the extraction folder contains the downloads folder or lies inside it, and any extraction when SeedSyncarr cannot establish how the two folders relate) is held back until no folder is being checked or deleted, and no folder is checked or deleted while such an extraction is queued or running. An extraction into a separate folder holds back only its own release. The two folders are compared at startup by resolved path and by device and inode number, so one directory reached under two paths (for example the same host directory mounted twice into the container) counts as one folder; if either folder does not exist at startup, or the comparison fails, the relation counts as unknown and is treated like overlapping folders. Pruning that waited for an extraction is taken up again when the extraction ends, with every check repeated. Before it unpacks an archive, and again before it moves the result into place, SeedSyncarr checks that its staging folder and its output folder still lie inside the extraction folder once symbolic links are followed, and refuses the extraction if they do not. Three cases remain. (a) A symbolic link swapped in for the staging folder, the output folder or one of their parent folders after the first check, while the archive is being unpacked. Files can then already have been written outside the extraction folder by the time of the second check. That check refuses to move anything into place, but it cannot undo what was already written, and SeedSyncarr does not delete anything outside the extraction folder to tidy up. (b) A symbolic link put in place after that second check, or swapped for a folder while the files are being moved. Both (a) and (b) take someone with write access to the extraction folder placing the link deliberately while an extraction is running. (c) Two different folders that share storage through nested mounts SeedSyncarr cannot see from the paths it is given, for example an extraction folder mounted from a host directory that contains the host directory of the downloads folder. Equal device and inode numbers identify one folder under two names; different numbers do not prove that two folders are separate. In any of these cases extracted files can land in a release folder that pruning was not being kept away from. If that folder is being removed at that moment, those files are removed with it; otherwise the folder is left in place afterwards, because it now holds a file SeedSyncarr has no record of. Holding pruning back does not prevent an extraction from writing outside its intended folder, so it does not close this. Programs other than SeedSyncarr are not held off at all, and a manual Delete Local is a user action and is not held off.
3. With webhook verification off, a forged import, or an old import sent again, can bring forward the pruning of the local copy of a release SeedSyncarr itself transferred, before Sonarr or Radarr has imported it; the seedbox copy is not affected. Restrict who can reach port 8800.
4. If the local copy of a release SeedSyncarr transferred is removed outside SeedSyncarr and the downloads folder is then empty, SeedSyncarr cannot tell an empty folder from an unmounted share and keeps the release's ownership record. The record is cleared only when the release has also disappeared from the seedbox and has stayed absent on both sides; while the seedbox copy remains there is no time limit. During that time a file placed under the same name is still not pruned unless its size, modification time and inode all match what SeedSyncarr recorded; a missing, unreadable or different identity always blocks the deletion.
5. The check that a file is still the one SeedSyncarr transferred compares size, modification time and inode number, and the device number as well until SeedSyncarr is next restarted (device numbers can change across a restart on btrfs and bind mounts, so they are not compared after one). A file whose identity cannot be read always blocks the deletion. This is a practical guard against accidental replacement, not a content hash and not proof that the content is identical, and it does not catch every replacement: a filesystem can reuse an inode number, and a different filesystem mounted at the same path can present a file with the same size, modification time and inode number. Anyone who can edit SeedSyncarr's state file in the config directory can change what SeedSyncarr believes it transferred; protect that directory as you would the files themselves.

## Security Best Practices for Users

When deploying SeedSyncarr:

1. **Keep SeedSyncarr updated** to the latest version
2. **Use strong passwords** for SSH connections to your remote server
3. **Restrict network access** to the SeedSyncarr web UI (use a reverse proxy with authentication if exposing to the internet)
4. **Use SSH keys** instead of passwords when possible
5. **Review file permissions** on your local download directory
