"""
Staged ownership records and their staging folders, for tests only.

A staged transfer is a record in phase transferring or publishing plus its
private folder <downloads>/.seedsyncarr-transferring/<record id>/ holding the
release. seed_staged builds both in one call so that tests of the publisher,
the command handlers and the model feed start from a valid state. The record
passes ControllerPersist.ownership_put (it raises otherwise), and the staging
root and record folder get permission bits exactly 0700 whatever the umask,
because the trusted descriptor chain refuses any other mode.

Production code never imports this module.
"""

import os
import uuid
from typing import Dict, Optional, Union

from common import Constants

_PRIVATE_MODE = 0o700
_DEFAULT_CONTENT = b"x" * 10


def staged_path(local_path: str, record_id: str, *parts: str) -> str:
    """<local_path>/.seedsyncarr-transferring/<record_id>/<parts...>."""
    return os.path.join(local_path, Constants.TRANSFER_STAGING_DIR_NAME, record_id, *parts)


def _private_dir(path: str) -> None:
    """Make path (when absent) and set its bits to exactly 0700."""
    os.makedirs(path, exist_ok=True)
    os.chmod(path, _PRIVATE_MODE)


def seed_staged(persist,
                local_path: str,
                name: str,
                is_dir: bool,
                phase: str = "transferring",
                files: Optional[Union[bytes, Dict[str, bytes]]] = None,
                held_reason: Optional[str] = None,
                pending_files: Optional[Dict[str, dict]] = None,
                record_id: Optional[str] = None) -> str:
    """
    Store a staged ownership record for name and, for phases transferring and
    publishing, create its staging folder holding the release.

    files is, for a folder release, a map of paths below the release folder
    ("/" separated) to their bytes (default: one 10-byte "e1.mkv"), and for a
    single-file release the bytes of the file (default: 10 bytes). For phase
    "unverified" the held reason defaults to "unverified", as the store
    requires. pending_files is stored as given (it must already carry "run").
    Returns the record id.
    """
    if record_id is None:
        record_id = uuid.uuid4().hex
    if phase == "unverified" and held_reason is None:
        held_reason = "unverified"
    persist.ownership_put(name, {
        "id": record_id,
        "claimed_at": 0.0,
        "is_dir": bool(is_dir),
        "complete": phase == "published",
        "files": {},
        "extracted": {},
        "absent_since": None,
        "phase": phase,
        "pending_files": dict(pending_files or {}),
        "held_reason": held_reason,
    })
    if phase not in ("transferring", "publishing"):
        return record_id

    root = os.path.join(local_path, Constants.TRANSFER_STAGING_DIR_NAME)
    _private_dir(root)
    record_dir = os.path.join(root, record_id)
    _private_dir(record_dir)
    release = os.path.join(record_dir, name)
    if is_dir:
        contents = {"e1.mkv": _DEFAULT_CONTENT} if files is None else files
        os.makedirs(release, exist_ok=True)
        for rel, data in contents.items():
            path = os.path.join(release, *rel.split("/"))
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "wb") as f:
                f.write(data)
    else:
        with open(release, "wb") as f:
            f.write(_DEFAULT_CONTENT if files is None else files)
    return record_id
