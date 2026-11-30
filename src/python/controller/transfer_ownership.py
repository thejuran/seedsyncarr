"""
Transfer ownership: which local files SeedSyncarr itself transferred.

An ownership record says that SeedSyncarr started a transfer of one root
(a top-level file or folder of the downloads folder) into a destination that
was empty on disk, and, once the transfer is verified complete, which files
it wrote and what their on-disk identity (size, mtime_ns, inode, device) was
at that moment. Automatic pruning may only ever delete files covered by such
a record.

The claim made at transfer start is the only creator of records. A
completion, an extraction result, an import event, a name/size match or the
legacy "downloaded" list never creates or recreates one. A claim on a
destination that already holds content keeps an existing record (a resume of
SeedSyncarr's own transfer) and creates none otherwise (content placed by
hand, by another tool or by an older version is never owned).

Records live only in ControllerPersist (its ownership_* methods). This class
keeps a few small, bounded in-memory structures under its own lock.

Lock order for the whole controller: root reservation -> Controller model
lock -> auto-delete lock -> ownership locks. The ownership locks (the persist
store's ownership lock and this class's own lock) are leaves: neither is ever
held while calling out (persist, callbacks, disk or logging). persist_now()
must be called with no ownership lock held, because the persist callback
takes the state-file lock and then serializes the ownership store.

Manifest paths (the relative paths stored in a record) are only ever
compared with what is on disk. This module never builds a path that is
deleted, and it deletes nothing.
"""

import collections
import enum
import os  # noqa: F401
import threading
import time  # noqa: F401
import uuid
from typing import Dict, List, Mapping, Optional, Set, Tuple

from common import sanitize_log_value, Constants  # noqa: F401
from .controller_persist import ControllerPersist


# Suffix of the pget status file lftp writes next to a single-file partial.
_PGET_STATUS_SUFFIX = ".lftp-pget-status"

# Bounds of the extraction results kept until completion is verified.
_PENDING_EXTRACTION_MAX_ROOTS = 100
_PENDING_EXTRACTION_MAX_PER_ROOT = ControllerPersist.OWNERSHIP_MAX_FILES_PER_ROOT
_PENDING_EXTRACTION_MAX_ENTRIES = 20_000

# Bound of the per-(item, topic) last-message map used for log dedup.
_LOG_DEDUP_MAX = 1000


class ClaimResult(enum.Enum):
    """Outcome of a transfer-start claim."""
    FRESH = "fresh"
    RESUMED = "resumed"
    UNOWNED = "unowned"


class TransferOwnership:
    """Single writer of transfer ownership records."""

    def __init__(self, context, persist, logger, persist_callback=None):
        self._context = context
        self._persist = persist
        self._persist_callback = persist_callback
        self.logger = logger
        self._run_id = uuid.uuid4().hex
        self._lock = threading.Lock()
        self._fresh_claims: Dict[str, float] = {}
        self._pending_extractions = collections.OrderedDict()
        self._void_strikes: Dict[str, int] = {}
        self._absence_run: Set[str] = set()
        self._last_logged = collections.OrderedDict()

    def claim(self, name: str, is_dir: bool) -> ClaimResult:
        """Claim ownership of a transfer that is about to start."""
        raise NotImplementedError

    def rollback_claim(self, name: str) -> bool:
        """Withdraw the latest FRESH claim for name if it is still incomplete."""
        raise NotImplementedError

    def pop_fresh_claims(self) -> Dict[str, float]:
        """Names claimed FRESH since the last call, each with its claim time."""
        raise NotImplementedError

    def persist_now(self) -> bool:
        """Save the state file now; True only when it was written."""
        raise NotImplementedError

    def has_record(self, name: str) -> bool:
        """True when name has an ownership record."""
        raise NotImplementedError

    def is_complete(self, name: str) -> bool:
        """True when name has a record that is verified complete."""
        raise NotImplementedError

    def owned_roots(self) -> Dict[str, bool]:
        """Root name to complete flag for every record."""
        raise NotImplementedError

    def record_id(self, name: str) -> Optional[str]:
        """The id of name's record, or None."""
        raise NotImplementedError

    def mark_complete(self, name: str, rel_paths: List[str]) -> bool:
        """Capture the identity of every transferred file and mark the record complete."""
        raise NotImplementedError

    def add_extracted(self, name: str, outputs, sources=None, record_id=None,
                      sources_complete=False) -> int:
        """Record extraction outputs made from owned, unchanged input files."""
        raise NotImplementedError

    def retire(self, name: str, cause: str) -> bool:
        """Remove name's record and log the cause."""
        raise NotImplementedError

    def reconcile(self,
                  present: Mapping[str, Optional[int]],
                  remote_scan_ok: bool,
                  local_scan_ok: bool,
                  local_listing_nonempty: bool,
                  in_flight: Optional[Set[str]],
                  now: float,
                  absence_threshold: float) -> List[Tuple[str, str]]:
        """Revoke and retire records whose files are gone or were never written."""
        raise NotImplementedError

    def void_abandoned_at_startup(self) -> List[str]:
        """Void every incomplete record whose destination is empty on disk."""
        raise NotImplementedError

    def _pending_extraction_id(self, name: str) -> Optional[str]:
        """Record id of the extraction results kept for name, or None."""
        raise NotImplementedError

    def _record_extracted(self, name: str, record: dict, outputs: dict, sources: list) -> int:
        """Record extraction outputs on a complete record."""
        raise NotImplementedError

    def _destination_is_empty(self, name: str, is_dir: bool) -> bool:
        """True only when the destination provably holds nothing."""
        raise NotImplementedError

    def _stat_identity(self, path: str) -> Optional[dict]:
        """Identity of a regular file from os.lstat, or None."""
        raise NotImplementedError

    def _log_changed(self, name: str, topic: str, text: str, level: str = "info") -> None:
        """Log text at level the first time, at DEBUG while it repeats."""
        raise NotImplementedError

    @staticmethod
    def _identity_matches(recorded, actual, current_run) -> bool:
        """The one identity comparison used for extraction inputs and the prune check."""
        raise NotImplementedError
