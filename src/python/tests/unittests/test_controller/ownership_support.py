"""
Ownership records for test modules whose subject is not ownership.

Auto-delete needs an ownership record, and every file on disk to be owned,
before it removes a local copy. Many controller tests use model-only files
with nothing on disk; these helpers give such an item a valid, complete
record and make the disk scan report exactly what that record lists.

Tests about ownership itself (what is or is not owned, identity matching,
claims) use real files in a temporary folder, as in
test_transfer_ownership.py and test_prune_ownership.py, and must not use
these helpers. Production code never imports this module.
"""

import uuid
from typing import Dict, Optional
from unittest.mock import patch


def fake_identity(seed: int = 1) -> dict:
    """A valid file identity; the same seed always gives the same identity."""
    return {
        "size": 10 * seed,
        "mtime_ns": 1_700_000_000_000_000_000 + seed,
        "ino": 1000 + seed,
        "dev": 7,
        "run": "seed" * 8,
    }


def _legacy_complete_record(name: str, is_dir: bool, files: Optional[Dict[str, dict]]) -> dict:
    """A complete record without the staging keys (the shape from before transfer staging)."""
    if files is None:
        files = {} if is_dir else {name: fake_identity()}
    return {
        "id": uuid.uuid4().hex,
        "claimed_at": 0.0,
        "is_dir": is_dir,
        "complete": True,
        "files": dict(files),
        "extracted": {},
        "absent_since": None,
    }


def seed_owned(persist, name: str, is_dir: bool = False, files: Optional[Dict[str, dict]] = None) -> str:
    """
    Store a complete ownership record for name through persist.ownership_put.

    The record has the shape of a published staged transfer: phase
    "published", no pending files and no held reason.

    files defaults to one identity under the root name for a file root and to
    no files for a directory root. The record passes the store's own
    validation (ownership_put raises ValueError otherwise). Returns its id.
    """
    record = _legacy_complete_record(name, is_dir, files)
    record.update({"phase": "published", "pending_files": {}, "held_reason": None})
    persist.ownership_put(name, record)
    return record["id"]


def seed_legacy_owned(persist, name: str, is_dir: bool = False, files: Optional[Dict[str, dict]] = None) -> str:
    """
    Store a complete record from before transfer staging (no staging keys).

    For tests about how such a record is treated after the upgrade; files
    defaults as for seed_owned. Returns its id.
    """
    record = _legacy_complete_record(name, is_dir, files)
    persist.ownership_put(name, record)
    return record["id"]


def install_disk_mirror(testcase) -> None:
    """
    Make TransferOwnership's disk scan report exactly what each record lists.

    A root with a record scans as ("ok", its files and extracted entries); a
    root without one scans as ("missing", {}). The mirror says "the disk holds
    exactly what the record lists", which is the right default for tests about
    timers, locks, guards and coverage, and the wrong tool for any test about
    what is or is not owned. The patch is stopped through testcase.addCleanup.
    """
    def scan(self, name, is_dir):
        record = self._persist.ownership_get(name)
        if record is None:
            return "missing", {}
        return "ok", {**record["files"], **record["extracted"]}

    patcher = patch("controller.transfer_ownership.TransferOwnership._scan_disk",
                    autospec=True, side_effect=scan)
    patcher.start()
    testcase.addCleanup(patcher.stop)
