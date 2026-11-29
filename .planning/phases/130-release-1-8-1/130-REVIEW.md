---
phase: 130-release-1-8-1
reviewed: 2026-11-29T00:00:00Z
depth: standard
files_reviewed: 5
files_reviewed_list:
  - src/python/pyproject.toml
  - package.json
  - src/angular/package.json
  - CHANGELOG.md
  - release-notes.md
findings:
  critical: 0
  warning: 1
  info: 3
  total: 4
status: issues_found
---

# Phase 130: Code Review Report

**Reviewed:** 2026-11-29
**Depth:** standard
**Files Reviewed:** 5 (plus the three lockfile diffs: `src/python/poetry.lock`, `package-lock.json`, `src/angular/package-lock.json`)
**Status:** issues_found

## Summary

I reviewed `git diff 9d89848c f94fc0a8` for the five release files and the three lockfiles, then checked the wording against what Phase 128 and Phase 129 actually changed (`git diff v1.8.0 9d89848c -- src`).

**What is correct:**

- **Version numbers match everywhere.** Every place that carries a version says 1.8.1: both version fields in `pyproject.toml`, both `package.json` files, and both `package-lock.json` files (root entry and the `packages[""]` entry). `node scripts/verify-release-metadata.mjs 1.8.1` passes. No 1.8.0 version is left behind anywhere outside the changelog history and the rollback text.
- **The two Python version floors work together.** The public package floor (`[project] requires-python = ">=3.11,<3.13"`) stays as it was, so PyPI users see no change. The stricter `>=3.11.5` floor applies only inside Poetry, and Poetry supports a narrower limit there for exactly this purpose. The lock file records `>=3.11.5,<3.13`, so the lock was rebuilt against the new floor. soupsieve is a test-only package: it is marked `extra == "dev"` and pulled in through webtest. The image build runs `poetry install --only main`, so soupsieve never reaches the shipped Docker image. The changelog's "nothing inside the Docker image ... changed" is therefore true for this package. The image builds on `python:3.11-slim`, which is well above 3.11.5.
- **The two fix descriptions match the code.** For Phase 128, Sonarr/Radarr keys are now trimmed when saved, when Test Connection runs, and when the queue is checked. A missing or invalid key now skips the queue check and holds downloads with an "unavailable" status. For Phase 129, the web service's cleanup steps are isolated from each other, the wait for the server thread has a time limit, and the stop is race-free.
- **The rollback steps work.** The 1.8.0 digest in the notes, `sha256:6e8d453f…79aa7`, is the real multi-platform digest. I checked it live with `docker buildx imagetools inspect ghcr.io/thejuran/seedsyncarr:1.8.0` (amd64 and arm64). The claim that 1.8.0 reads keys saved by 1.8.1 holds, because 1.8.1 saves trimmed keys, which 1.8.0 already accepts.
- **The `{{VERSION}}` link is not a leftover placeholder.** The publish step in `ci.yml` (line 332) fills it in, and the release-metadata check requires it.
- **The changelog date matches the tag date.** Both are 2026-11-22.

**Main concern:** the release notes leave out two user-visible changes that Phase 128 shipped. The rollback section then says rolling back restores "only" the two listed issues, which is not accurate (WR-01). Everything else is minor wording.

Because 1.8.1 is already tagged and published, all fixes below are text edits. They can go into the published GitHub release body (editing it does not rebuild anything) and/or the 1.8.2 changelog. None of them justifies a re-release.

The convention checks did not run: no file in scope is JS/TS (the `package.json` files are data).

## Narrative Findings (AI reviewer)

## Warnings

### WR-01: Release notes leave out two Phase 128 changes, so "rolling back brings back only the two issues" is inaccurate

**File:** `release-notes.md:31` (also `release-notes.md:5`, `CHANGELOG.md:12-15`)
**Issue:** Phase 128 shipped two user-visible changes beyond "keys with stray spaces now work". Neither appears in the changelog or the release notes:

1. **The Save response no longer repeats secret values.** In 1.8.0 (`v1.8.0:src/python/web/handler/config.py`), saving any setting returned `"<section>.<key> set to <value>"`, including passwords, API keys, the API token and the webhook secret. Commit 6bb9928e changed secret settings to return `"<section>.<key> updated"`, and a rejected secret value is no longer quoted in the error. This is a small credential-exposure fix: the values went back to the user's own browser, but they could end up in browser dev tools, proxy logs or HAR captures. 1.8.0 listed comparable items under `### Security`.
2. **Save now refuses Sonarr/Radarr keys with invalid characters** ("Sonarr API key contains invalid characters"). A key made only of spaces is refused with the generic message "Invalid request body". 1.8.0 stored these keys without complaint.

Because these are missing, the rollback paragraph's promise is wrong. It says "Rolling back brings back only the two issues fixed in 1.8.1". A user who rolls back also gets the secret echo back, and Save goes back to accepting malformed keys. The impact is low, but a rollback section exists so that people can trust its claims.
**Fix:** Add a line under a `### Security` heading in the 1.8.1 changelog section and to the "What changed" list in the published release body, for example:
```markdown
- **Saving a password or key no longer echoes it back** — when you save a password, API key, token or webhook secret, the server's reply now says "updated" instead of repeating the value. Save also refuses a Sonarr/Radarr key containing invalid characters, with a message saying so.
```
Then change line 31 to: "Rolling back brings back the issues fixed in 1.8.1: an API key with stray spaces can be rejected again, a stop or restart can hang again, and saving a secret setting repeats its value back in the server's reply again. The security fixes from 1.8.0 remain in place."

## Info

### IN-01: The changelog mentions "lint tooling" updates that did not happen

**File:** `CHANGELOG.md:24-26`
**Issue:** The `### Changed` entry says "Development-only dependency updates for test and lint tooling". The only dependency that changed is soupsieve 2.9.1 → 4.1.3, which the test stack uses (webtest → beautifulsoup4). The owner declined the lint-side change, the minimatch roll-in (130-02, `PKG_DECISION=decline`), so lint tooling did not change. Both `package-lock.json` diffs touch version fields only.
**Fix:** Change the wording to "A development-only update to test tooling (soupsieve); nothing inside the Docker image, the web UI or the PyPI package changed because of it."

### IN-02: Nothing in `pyproject.toml` explains why the two Python floors differ

**File:** `src/python/pyproject.toml:10` and `:53`
**Issue:** The split works today (see Summary), but nothing in the file says it is deliberate. A future dependency bump or cleanup could "fix" the mismatch in either direction. Raising `requires-python` to 3.11.5 would needlessly tighten the published PyPI package. Lowering the Poetry floor back to 3.11 would make `poetry lock` fall back to the vulnerable soupsieve 2.x. A side effect worth knowing: contributors on Python 3.11.0–3.11.4 can no longer run `poetry install` at all, even with `--only main`, because Poetry checks the interpreter against this floor.
**Fix:** Add a comment above line 53:
```toml
# Poetry-only floor: soupsieve >=4 (dev/test dependency, Dependabot #108/#109/#111/#112)
# needs Python >=3.11.5. [project] requires-python stays >=3.11 on purpose so the
# published PyPI package's floor is unchanged. Keep the two in sync only deliberately.
python = ">=3.11.5,<3.13"
```

### IN-03: The rollback digest is a bare hash, not a reference users can paste

**File:** `release-notes.md:26`
**Issue:** Step 4 gives `sha256:6e8d453f…` on its own. A user who pins by digest has to put the full reference together themselves (`ghcr.io/thejuran/seedsyncarr:1.8.0@sha256:…`). Pasting just the hash into the `image:` line of a compose file fails.
**Fix:** Write it out in full: "if you pin by digest, use `ghcr.io/thejuran/seedsyncarr:1.8.0@sha256:6e8d453f15865d7d9f68f8d8d42e8daccbe49f6fe888f3b1e3c1fe4fe4879aa7`".

## Set aside (needs ruling)

### SA-01: The open minimatch Dependabot alert (#110) is not mentioned in the release notes

**Where:** `release-notes.md` / `CHANGELOG.md:22-26`
**Why excluded:** This was an owner decision in 130-02. The fix needed a helper package with no provenance attestation, so it was declined. Disclosing known open dev-only alerts in public notes is a product and policy question, not a correctness defect.
**Effect if left as is:** None for users of the image or the PyPI package, since minimatch is in the development build tree only. A reader of the Dependabot tab sees one open alert that the notes do not explain.
**Needs:** A ruling. Either accept (no mention), or add one line to the 1.8.2 notes when it is fixed.

---

_Reviewed: 2026-11-29_
_Reviewer: Claude (bm-code-reviewer)_
_Depth: standard_
