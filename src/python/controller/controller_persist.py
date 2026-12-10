import collections
import copy
import json
import logging
import threading
from typing import Any, Dict, List, Optional

from common import overrides, Constants, Persist, PersistError, BoundedOrderedSet, sanitize_log_value

class ControllerPersist(Persist):
    """
    Persisting state for controller.

    Uses BoundedOrderedSet for downloaded and extracted file name tracking
    to prevent unbounded memory growth. Oldest entries are evicted when
    the configured limit is reached.
    """

    # Keys
    __KEY_DOWNLOADED_FILE_NAMES = "downloaded"
    __KEY_EXTRACTED_FILE_NAMES = "extracted"
    __KEY_STOPPED_FILE_NAMES = "stopped"
    __KEY_IMPORTED_FILE_NAMES = "imported"
    __KEY_IMPORTED_CHILDREN = "imported_children"
    __KEY_ABSENT_SINCE = "absent_since"
    __KEY_OWNERSHIP = "ownership"

    # Exact key set of one per-file identity inside an ownership record
    _OWNERSHIP_IDENTITY_KEYS = frozenset(("size", "mtime_ns", "ino", "dev", "run"))

    # Staging phases of an ownership record. A record without the staging
    # keys is the legacy shape and is reported as phase "legacy".
    OWNERSHIP_PHASES = ("transferring", "publishing", "published", "unverified")

    # Reasons a staged record is held. "unverified" pairs only with phase
    # "unverified"; reasons shown in the UI but never stored are not listed.
    OWNERSHIP_HELD_REASONS = ("collision", "source_gone", "publish_failed", "staged_invalid", "unverified")

    # Phases whose record still describes staged data or an unverified
    # notice; such a record is never evicted by the record cap or file budget
    _OWNERSHIP_STAGED_PHASES = frozenset(("transferring", "publishing", "unverified"))

    # Staging keys: a record holds all three or none of them
    _OWNERSHIP_STAGING_KEYS = ("phase", "pending_files", "held_reason")

    # Optional key of a staged record: the saved post-transfer check, a
    # fingerprint of the staged files that matched the seedbox listing
    _OWNERSHIP_VERIFIED_KEY = "verified"

    # Exact key set of the saved post-transfer check
    _OWNERSHIP_VERIFIED_KEYS = frozenset(("count", "digest", "digest_dev", "run"))

    # Phases whose record may carry the saved post-transfer check
    _OWNERSHIP_VERIFIED_PHASES = frozenset(("transferring", "publishing"))

    # Characters of a SHA-256 hex digest as stored
    _HEX_DIGITS = frozenset("0123456789abcdef")

    # Default maximum tracked files (shared between downloaded and extracted)
    DEFAULT_MAX_TRACKED_FILES = 10000

    # Default maximum children tracked per root (per-pack cap, separate from global
    # max_tracked_files which caps the number of root keys). Per-root eviction
    # prevents one noisy multi-season release from evicting another pack's
    # still-needed entries.
    DEFAULT_MAX_CHILDREN_PER_ROOT = 500

    # Maximum file identities (files plus extracted) in one ownership record.
    # Equals the auto-delete BFS node limit, so a record can never describe
    # more files than the prune-time check will walk.
    OWNERSHIP_MAX_FILES_PER_ROOT = 10_000

    # Maximum file identities across all ownership records. One identity is
    # roughly 170 bytes of JSON including its run identifier, so the ownership
    # section stays near 17 MB at the very worst and a few hundred kB for a
    # normal library; the nominal product of the other two caps (10 000
    # records times 10 000 files) is never reachable.
    OWNERSHIP_MAX_TOTAL_FILES = 100_000

    def __init__(self, max_tracked_files: Optional[int] = None):
        """
        Initialize controller persist state.

        :param max_tracked_files: Maximum files to track in each collection.
                                  If None, uses DEFAULT_MAX_TRACKED_FILES.
        """
        self._max_tracked_files = max_tracked_files or self.DEFAULT_MAX_TRACKED_FILES
        self._logger = logging.getLogger("ControllerPersist")
        self.downloaded_file_names: BoundedOrderedSet[str] = BoundedOrderedSet(
            maxlen=self._max_tracked_files
        )
        self.extracted_file_names: BoundedOrderedSet[str] = BoundedOrderedSet(
            maxlen=self._max_tracked_files
        )
        # Track files that were explicitly stopped by user - these should not
        # be auto-queued on restart even if they have no local content
        self.stopped_file_names: BoundedOrderedSet[str] = BoundedOrderedSet(
            maxlen=self._max_tracked_files
        )
        # Track files that Sonarr has imported - used for import detection
        # and preventing duplicate processing
        self.imported_file_names: BoundedOrderedSet[str] = BoundedOrderedSet(
            maxlen=self._max_tracked_files
        )
        # Per-child import tracking: keys are root model file names, values are
        # BoundedOrderedSet of imported child basenames. Two bounds apply:
        #   - Per-root set maxlen = DEFAULT_MAX_CHILDREN_PER_ROOT (500 children)
        #   - Global root-key cap = self._max_tracked_files (10000 roots)
        # See phase 75 (GH #19) D-01, D-02.
        self.imported_children: "collections.OrderedDict[str, BoundedOrderedSet[str]]" = collections.OrderedDict()
        # Absence tracking for lifecycle detection: maps a downloaded file name
        # to the epoch timestamp when it was first observed missing from the
        # model (gone from both local and remote). Used by ModelPipeline to
        # detect a re-grab (re-appearance after sustained absence) and clear
        # stale downloaded/imported tracking. Keys are a subset of
        # downloaded_file_names, so size is bounded by max_tracked_files.
        self.absent_since: dict = {}
        # Transfer ownership records: root name -> record (see
        # _valid_ownership_record for the shape, including the optional
        # "verified" check of a staged record), oldest first. The only
        # writer is the transfer-start claim (TransferOwnership); the legacy
        # downloaded list, import evidence and Delete Local never write it.
        # Callers go through the ownership_* methods and never mutate this
        # dict directly. Guarded by _ownership_lock, a leaf lock: no logging,
        # callback or other lock is taken while it is held, because the
        # controller thread, the auto-delete Timer thread and the main-thread
        # save all touch it.
        self.ownership: "collections.OrderedDict[str, dict]" = collections.OrderedDict()
        self._ownership_lock = threading.Lock()
        # Number of ownership records evicted by the record cap or file budget
        self._ownership_evictions = 0
        # File identities (files plus extracted) across all ownership records,
        # maintained under _ownership_lock by every mutator
        self._ownership_file_count = 0
        # True when the loaded state file predates the ownership section, so
        # the app can show the one-time upgrade notice. Set by from_str.
        self.legacy_upgrade = False

    def add_imported_child(self, root: str, child: str) -> None:
        """
        Record that a specific child basename has been imported for a given root.

        Creates the per-root BoundedOrderedSet on first touch. Enforces two bounds:
        per-root maxlen (DEFAULT_MAX_CHILDREN_PER_ROOT) and a global cap on the
        number of tracked roots (self._max_tracked_files, evicting the oldest
        root via OrderedDict.popitem(last=False)).

        Eviction events are logged at debug level, matching the style of
        from_str's per-collection eviction logs (see imported_file_names loader).

        :param root: Root model file name (dict key).
        :param child: Child basename to record.
        """
        if root not in self.imported_children:
            # Enforce global root-key cap BEFORE inserting the new root
            if len(self.imported_children) >= self._max_tracked_files:
                evicted_root, _ = self.imported_children.popitem(last=False)
                self._logger.debug(
                    "Evicted imported_children root '{}' (limit: {})".format(
                        evicted_root, self._max_tracked_files
                    )
                )
            self.imported_children[root] = BoundedOrderedSet(
                maxlen=self.DEFAULT_MAX_CHILDREN_PER_ROOT
            )
        evicted_child = self.imported_children[root].add(child)
        if evicted_child:
            self._logger.debug(
                "Evicted child '{}' from imported_children['{}'] (per-root limit: {})".format(
                    evicted_child, root, self.DEFAULT_MAX_CHILDREN_PER_ROOT
                )
            )

    @staticmethod
    def _is_number(value: Any) -> bool:
        """True for an int or float that is not a bool."""
        return isinstance(value, (int, float)) and not isinstance(value, bool)

    @staticmethod
    def _is_int(value: Any) -> bool:
        """True for an int that is not a bool."""
        return isinstance(value, int) and not isinstance(value, bool)

    @staticmethod
    def _valid_ownership_entry(key: Any, identity: Any) -> bool:
        """
        Check one file entry of an ownership record: its relative path and identity.

        The path must be a non-empty str that is relative (no leading "/"),
        holds no NUL and has no "", "." or ".." segment when split on "/".
        The identity must be a dict with exactly the keys size, mtime_ns, ino,
        dev and run: the first four ints (not bools) with size >= 0 and
        ino > 0, and run a non-empty str naming the process run that captured
        it. An identity missing any field is invalid, never "partly known",
        so a missing field can never later be read as a match.
        """
        if not isinstance(key, str) or not key:
            return False
        if key.startswith("/") or "\x00" in key:
            return False
        if any(segment in ("", ".", "..") for segment in key.split("/")):
            return False
        if not isinstance(identity, dict):
            return False
        if set(identity.keys()) != ControllerPersist._OWNERSHIP_IDENTITY_KEYS:
            return False
        for field in ("size", "mtime_ns", "ino", "dev"):
            if not ControllerPersist._is_int(identity[field]):
                return False
        if identity["size"] < 0 or identity["ino"] <= 0:
            return False
        run = identity["run"]
        return isinstance(run, str) and bool(run)

    @staticmethod
    def _valid_ownership_entries(entries: Any) -> bool:
        """True when entries is a dict whose every item passes _valid_ownership_entry."""
        if not isinstance(entries, dict):
            return False
        return all(ControllerPersist._valid_ownership_entry(key, identity)
                   for key, identity in entries.items())

    @staticmethod
    def _valid_ownership_verified(value: Any) -> bool:
        """
        Check the shape of a saved post-transfer check.

        A dict with exactly the keys count, digest, digest_dev and run:
        count an int (not a bool) from 1 to OWNERSHIP_MAX_FILES_PER_ROOT,
        digest and digest_dev strings of exactly 64 lowercase hexadecimal
        characters, run a non-empty str naming the process run that made it.
        """
        if not isinstance(value, dict):
            return False
        if set(value.keys()) != ControllerPersist._OWNERSHIP_VERIFIED_KEYS:
            return False
        count = value["count"]
        if not ControllerPersist._is_int(count):
            return False
        if not 1 <= count <= ControllerPersist.OWNERSHIP_MAX_FILES_PER_ROOT:
            return False
        for field in ("digest", "digest_dev"):
            digest = value[field]
            if not isinstance(digest, str) or len(digest) != 64:
                return False
            if not set(digest) <= ControllerPersist._HEX_DIGITS:
                return False
        run = value["run"]
        return isinstance(run, str) and bool(run)

    @staticmethod
    def _valid_ownership_record(record: Any) -> bool:
        """
        Check the shape of one ownership record.

        Used by from_str (records that fail are skipped) and by ownership_put
        (records that fail raise), so runtime and load accept exactly the
        same data and nothing stored in memory can vanish on reload.

        The staging keys phase, pending_files and held_reason are all present
        or all absent (legacy shape). When present: phase is one of
        OWNERSHIP_PHASES; held_reason is None or one of OWNERSHIP_HELD_REASONS;
        complete is True exactly when phase is "published"; pending_files is a
        valid entries dict that is non-empty only in phase "publishing";
        phase "unverified" and reason "unverified" occur only together; and
        pending_files counts toward OWNERSHIP_MAX_FILES_PER_ROOT.

        The optional key "verified" (the saved post-transfer check) is
        allowed only on a record with the staging keys in phase transferring
        or publishing, and its value must pass _valid_ownership_verified. It
        is one fixed-size value and does not count toward the file limits.
        A record without the key validates as if the key did not exist.
        """
        if not isinstance(record, dict):
            return False
        record_id = record.get("id")
        if not isinstance(record_id, str) or not record_id:
            return False
        if not ControllerPersist._is_number(record.get("claimed_at")):
            return False
        if not isinstance(record.get("is_dir"), bool):
            return False
        if not isinstance(record.get("complete"), bool):
            return False
        files = record.get("files")
        extracted = record.get("extracted")
        if not ControllerPersist._valid_ownership_entries(files):
            return False
        if not ControllerPersist._valid_ownership_entries(extracted):
            return False
        if "absent_since" not in record:
            return False
        absent_since = record["absent_since"]
        if absent_since is not None and not ControllerPersist._is_number(absent_since):
            return False
        present = [key in record for key in ControllerPersist._OWNERSHIP_STAGING_KEYS]
        has_verified = ControllerPersist._OWNERSHIP_VERIFIED_KEY in record
        if not any(present):
            if has_verified:
                return False
            return len(files) + len(extracted) <= ControllerPersist.OWNERSHIP_MAX_FILES_PER_ROOT
        if not all(present):
            return False
        phase = record["phase"]
        pending = record["pending_files"]
        held_reason = record["held_reason"]
        if not isinstance(phase, str) or phase not in ControllerPersist.OWNERSHIP_PHASES:
            return False
        if has_verified and (
                phase not in ControllerPersist._OWNERSHIP_VERIFIED_PHASES
                or not ControllerPersist._valid_ownership_verified(
                    record[ControllerPersist._OWNERSHIP_VERIFIED_KEY])):
            return False
        if held_reason is not None and (
                not isinstance(held_reason, str)
                or held_reason not in ControllerPersist.OWNERSHIP_HELD_REASONS):
            return False
        if record["complete"] != (phase == "published"):
            return False
        if not ControllerPersist._valid_ownership_entries(pending):
            return False
        if pending and phase != "publishing":
            return False
        if (phase == "unverified") != (held_reason == "unverified"):
            return False
        total = len(files) + len(extracted) + len(pending)
        return total <= ControllerPersist.OWNERSHIP_MAX_FILES_PER_ROOT

    @staticmethod
    def _strip_unreadable_verified(record: Any) -> bool:
        """
        Remove a saved post-transfer check from a loaded record when it cannot stand.

        It cannot stand when its value fails _valid_ownership_verified, the
        record has no staging keys, or the record's phase is neither
        transferring nor publishing. Returns True when a check was removed.
        """
        key = ControllerPersist._OWNERSHIP_VERIFIED_KEY
        if not isinstance(record, dict) or key not in record:
            return False
        if (ControllerPersist._valid_ownership_verified(record[key])
                and record.get("phase") in ControllerPersist._OWNERSHIP_VERIFIED_PHASES):
            return False
        del record[key]
        return True

    @staticmethod
    def _ownership_record_file_count(record: dict) -> int:
        """Number of file identities (files, extracted and pending_files) in one record."""
        return len(record["files"]) + len(record["extracted"]) + len(record.get("pending_files", ()))

    @classmethod
    def _ownership_evictable(cls, record: dict) -> bool:
        """True unless the record still describes staged data or an unverified notice."""
        return record.get("phase") not in cls._OWNERSHIP_STAGED_PHASES

    def _oldest_evictable(self, keep_root: Optional[str]) -> Optional[str]:
        """
        Oldest root whose record may be evicted, skipping keep_root, or None.

        Must be called with _ownership_lock held.
        """
        return next((root for root, record in self.ownership.items()
                     if root != keep_root and self._ownership_evictable(record)), None)

    def _enforce_file_budget(self, keep_root: str) -> List[str]:
        """
        Evict the oldest records until the total file budget holds.

        Must be called with _ownership_lock held. The record named keep_root
        (the one just written) is never evicted, nor is a record with staged
        data or an unverified notice; the pass stops when no evictable record
        is left, so the budget may then stay exceeded. At least one record is
        always kept. Returns the evicted root names for the caller to log
        after releasing the lock.
        """
        evicted = []
        while (self._ownership_file_count > self.OWNERSHIP_MAX_TOTAL_FILES
               and len(self.ownership) > 1):
            victim = self._oldest_evictable(keep_root)
            if victim is None:
                break
            record = self.ownership.pop(victim)
            self._ownership_file_count -= self._ownership_record_file_count(record)
            self._ownership_evictions += 1
            evicted.append(victim)
        return evicted

    def _log_ownership_evictions(self, cap_evicted: Optional[str], budget_evicted: List[str]) -> None:
        """Log one WARNING per evicted ownership record. Never called under the lock."""
        if cap_evicted is not None:
            self._logger.warning(
                "Evicted ownership record for '{}' (limit: {}); it will not be pruned "
                "automatically".format(sanitize_log_value(cap_evicted), self._max_tracked_files)
            )
        for root in budget_evicted:
            self._logger.warning(
                "Evicted ownership record for '{}' (file budget: {}); it will not be pruned "
                "automatically".format(sanitize_log_value(root), self.OWNERSHIP_MAX_TOTAL_FILES)
            )

    def ownership_get(self, root: str) -> Optional[dict]:
        """Return a deep copy of the ownership record for root, or None."""
        with self._ownership_lock:
            record = self.ownership.get(root)
            return copy.deepcopy(record) if record is not None else None

    def ownership_put(self, root: str, record: dict) -> Optional[str]:
        """
        Insert or replace the ownership record for root.

        The root moves to the newest position. A replacement never evicts; a
        new root at the record cap (max_tracked_files) evicts the oldest
        record without staged data, and the total file budget may evict
        further such records. A record in phase transferring, publishing or
        unverified is never evicted. Each eviction is logged at WARNING.

        :return: The name of the evicted root (the record-cap eviction first,
                 else the first file-budget eviction), or None
        :raises ValueError: root is not a str, record fails the loader's shape
                            check, or the record cap is reached and every
                            record has staged data (nothing is stored)
        """
        if not isinstance(root, str):
            raise ValueError("ownership root must be a str, got {}".format(type(root).__name__))
        if not self._valid_ownership_record(record):
            raise ValueError("invalid ownership record")
        stored = copy.deepcopy(record)
        cap_evicted = None
        with self._ownership_lock:
            if root not in self.ownership and len(self.ownership) >= self._max_tracked_files:
                cap_evicted = self._oldest_evictable(None)
                if cap_evicted is None:
                    raise ValueError("ownership record cap reached and every record has staged data")
            existing = self.ownership.pop(root, None)
            if existing is not None:
                self._ownership_file_count -= self._ownership_record_file_count(existing)
            elif cap_evicted is not None:
                old = self.ownership.pop(cap_evicted)
                self._ownership_file_count -= self._ownership_record_file_count(old)
                self._ownership_evictions += 1
            self.ownership[root] = stored
            self._ownership_file_count += self._ownership_record_file_count(stored)
            budget_evicted = self._enforce_file_budget(root)
        self._log_ownership_evictions(cap_evicted, budget_evicted)
        if cap_evicted is not None:
            return cap_evicted
        return budget_evicted[0] if budget_evicted else None

    def ownership_mark_complete(self, root: str, files: dict) -> bool:
        """
        Store the completion file list for root and mark the record complete.

        A record with the staging keys also moves to phase "published" with
        pending_files and held_reason cleared and its saved post-transfer
        check removed in the same step; a legacy record gains no keys.

        :return: False (nothing stored) when root has no record, it is already
                 complete, any entry fails validation, or files plus the
                 record's extracted entries would exceed
                 OWNERSHIP_MAX_FILES_PER_ROOT; otherwise True
        """
        if not self._valid_ownership_entries(files):
            return False
        stored = copy.deepcopy(files)
        with self._ownership_lock:
            record = self.ownership.get(root)
            if record is None or record["complete"]:
                return False
            if len(stored) + len(record["extracted"]) > self.OWNERSHIP_MAX_FILES_PER_ROOT:
                return False
            self._ownership_file_count -= self._ownership_record_file_count(record)
            record["files"] = stored
            record["complete"] = True
            if "phase" in record:
                record["phase"] = "published"
                record["pending_files"] = {}
                record["held_reason"] = None
            record.pop(self._OWNERSHIP_VERIFIED_KEY, None)
            self._ownership_file_count += self._ownership_record_file_count(record)
            budget_evicted = self._enforce_file_budget(root)
        self._log_ownership_evictions(None, budget_evicted)
        return True

    def ownership_add_extracted(self, root: str, outputs: dict) -> bool:
        """
        Merge extraction outputs into the record's extracted entries (later value wins).

        :return: False (nothing stored) when root has no record, it is not
                 complete, any entry fails validation, or the merged files
                 plus extracted would exceed OWNERSHIP_MAX_FILES_PER_ROOT;
                 otherwise True
        """
        if not self._valid_ownership_entries(outputs):
            return False
        additions = copy.deepcopy(outputs)
        with self._ownership_lock:
            record = self.ownership.get(root)
            if record is None or not record["complete"]:
                return False
            merged = dict(record["extracted"])
            merged.update(additions)
            if len(record["files"]) + len(merged) > self.OWNERSHIP_MAX_FILES_PER_ROOT:
                return False
            self._ownership_file_count += len(merged) - len(record["extracted"])
            record["extracted"] = merged
            budget_evicted = self._enforce_file_budget(root)
        self._log_ownership_evictions(None, budget_evicted)
        return True

    def ownership_set_absent_since(self, root: str, timestamp: Optional[float]) -> bool:
        """
        Set (or clear with None) the absent_since timestamp of root's record.

        :return: False when root has no record or timestamp is neither None
                 nor a number; otherwise True
        """
        if timestamp is not None and not self._is_number(timestamp):
            return False
        with self._ownership_lock:
            record = self.ownership.get(root)
            if record is None:
                return False
            record["absent_since"] = None if timestamp is None else float(timestamp)
            return True

    def ownership_phase(self, root: str) -> Optional[str]:
        """The staging phase of root's record, "legacy" without the staging keys, or None without a record."""
        with self._ownership_lock:
            record = self.ownership.get(root)
            if record is None:
                return None
            return record.get("phase", "legacy")

    def ownership_set_phase(self, root: str, phase: str, pending_files: Optional[dict] = None,
                            held_reason: Optional[str] = None) -> bool:
        """
        Move root's record to phase transferring, publishing or unverified.

        Phase "published" is reached only through ownership_mark_complete.
        pending_files is stored (as a deep copy) only for phase "publishing"
        and emptied otherwise; phase "unverified" also empties files, clears
        complete and removes the saved post-transfer check, which phases
        transferring and publishing keep. held_reason replaces the stored
        reason.

        :return: False (nothing changed) when root has no record, the record
                 is legacy-shaped, the phase is not one of the three, any
                 pending entry fails validation, or the resulting record
                 would fail the loader's shape check; otherwise True
        """
        if not isinstance(phase, str) or phase not in self._OWNERSHIP_STAGED_PHASES:
            return False
        if phase == "publishing":
            if not self._valid_ownership_entries(pending_files):
                return False
            pending = copy.deepcopy(pending_files)
        else:
            pending = {}
        with self._ownership_lock:
            record = self.ownership.get(root)
            if record is None or "phase" not in record:
                return False
            candidate = dict(record)
            candidate["phase"] = phase
            candidate["pending_files"] = pending
            candidate["held_reason"] = held_reason
            if phase == "unverified":
                candidate["files"] = {}
                candidate["complete"] = False
                candidate.pop(self._OWNERSHIP_VERIFIED_KEY, None)
            if not self._valid_ownership_record(candidate):
                return False
            self._ownership_file_count += (self._ownership_record_file_count(candidate)
                                           - self._ownership_record_file_count(record))
            record.update(candidate)
            if phase == "unverified":
                # update() adds and replaces keys but never removes one
                record.pop(self._OWNERSHIP_VERIFIED_KEY, None)
            budget_evicted = self._enforce_file_budget(root)
        self._log_ownership_evictions(None, budget_evicted)
        return True

    def ownership_set_held_reason(self, root: str, held_reason: Optional[str]) -> bool:
        """
        Set (or clear with None) the held reason of root's record in phase transferring.

        :return: False when root has no record, the record is not in phase
                 "transferring", or held_reason is "unverified" or not one of
                 OWNERSHIP_HELD_REASONS; otherwise True
        """
        if held_reason is not None and (held_reason == "unverified"
                                        or held_reason not in self.OWNERSHIP_HELD_REASONS):
            return False
        with self._ownership_lock:
            record = self.ownership.get(root)
            if record is None or record.get("phase") != "transferring":
                return False
            record["held_reason"] = held_reason
            return True

    def ownership_verified(self, root: str) -> Optional[dict]:
        """A copy of the saved post-transfer check of root's record, or None."""
        with self._ownership_lock:
            record = self.ownership.get(root)
            if record is None:
                return None
            value = record.get(self._OWNERSHIP_VERIFIED_KEY)
            return dict(value) if isinstance(value, dict) else None

    def ownership_set_verified(self, root: str, marker: Optional[dict]) -> bool:
        """
        Store (or remove with None) the saved post-transfer check of root's record.

        Only a record in phase transferring takes a new check; a stored copy
        of marker is kept. With None the key is removed.

        :return: False (nothing changed) when root has no record, the record
                 is not in phase "transferring", or marker is not None and
                 fails _valid_ownership_verified. With None: True when a
                 check was removed, False when there was none. With a
                 marker: True when the stored value changed, False when an
                 equal value was already stored.
        """
        if marker is not None and not self._valid_ownership_verified(marker):
            return False
        stored = None if marker is None else dict(marker)
        with self._ownership_lock:
            record = self.ownership.get(root)
            if record is None or record.get("phase") != "transferring":
                return False
            if stored is None:
                return record.pop(self._OWNERSHIP_VERIFIED_KEY, None) is not None
            if record.get(self._OWNERSHIP_VERIFIED_KEY) == stored:
                return False
            record[self._OWNERSHIP_VERIFIED_KEY] = stored
            return True

    def ownership_staged(self) -> Dict[str, dict]:
        """
        Snapshot of records with staged data or an unverified notice, oldest first.

        Each value is a new dict with the keys id, is_dir, phase and held_reason.
        """
        with self._ownership_lock:
            return {
                root: {
                    "id": record["id"],
                    "is_dir": record["is_dir"],
                    "phase": record["phase"],
                    "held_reason": record["held_reason"],
                }
                for root, record in self.ownership.items()
                if record.get("phase") in self._OWNERSHIP_STAGED_PHASES
            }

    def ownership_remove(self, root: str) -> bool:
        """Remove root's ownership record. Returns False when there was none."""
        with self._ownership_lock:
            record = self.ownership.pop(root, None)
            if record is None:
                return False
            self._ownership_file_count -= self._ownership_record_file_count(record)
            return True

    def ownership_roots(self) -> List[str]:
        """Snapshot list of root names that have an ownership record, oldest first."""
        with self._ownership_lock:
            return list(self.ownership.keys())

    def ownership_states(self) -> Dict[str, bool]:
        """Root name to record `complete` flag, oldest first; copies no file lists."""
        with self._ownership_lock:
            return {root: record["complete"] for root, record in self.ownership.items()}

    def ownership_id(self, root: str) -> Optional[str]:
        """The id of root's ownership record, or None."""
        with self._ownership_lock:
            record = self.ownership.get(root)
            return record["id"] if record is not None else None

    def set_base_logger(self, base_logger: logging.Logger):
        """Set the base logger for this persist instance."""
        self._logger = base_logger.getChild("ControllerPersist")

    @property
    def max_tracked_files(self) -> int:
        """Maximum files tracked in each collection."""
        return self._max_tracked_files

    def get_eviction_stats(self) -> dict:
        """
        Get eviction statistics for monitoring.

        :return: Dict with eviction counts for each collection
        """
        with self._ownership_lock:
            ownership_evictions = self._ownership_evictions
            ownership_root_count = len(self.ownership)
            ownership_file_count = self._ownership_file_count
        return {
            'ownership_evictions': ownership_evictions,
            'ownership_root_count': ownership_root_count,
            'ownership_file_count': ownership_file_count,
            'downloaded_evictions': self.downloaded_file_names.total_evictions,
            'extracted_evictions': self.extracted_file_names.total_evictions,
            'stopped_evictions': self.stopped_file_names.total_evictions,
            'imported_evictions': self.imported_file_names.total_evictions,
            'imported_children_evictions': sum(
                bset.total_evictions for bset in self.imported_children.values()
            ),
            'imported_children_root_count': len(self.imported_children),
            'max_tracked_files': self._max_tracked_files
        }

    @classmethod
    @overrides(Persist)
    def from_str(cls: "ControllerPersist", content: str,
                 max_tracked_files: Optional[int] = None) -> "ControllerPersist":
        """
        Create ControllerPersist from serialized string.

        If the stored data exceeds max_tracked_files, the oldest entries
        (first in the list) are evicted to fit within the limit.

        :param content: JSON string with downloaded, extracted, and stopped lists
        :param max_tracked_files: Maximum files to track (uses default if None)
        :return: ControllerPersist instance
        """
        persist = ControllerPersist(max_tracked_files=max_tracked_files)
        try:
            dct = json.loads(content)
            downloaded_list = dct[ControllerPersist.__KEY_DOWNLOADED_FILE_NAMES]
            extracted_list = dct[ControllerPersist.__KEY_EXTRACTED_FILE_NAMES]
            # stopped_list is optional for backwards compatibility with old persist files
            stopped_list = dct.get(ControllerPersist.__KEY_STOPPED_FILE_NAMES, [])

            # Add items in order - if we exceed maxlen, oldest items are evicted
            for name in downloaded_list:
                evicted = persist.downloaded_file_names.add(name)
                if evicted:
                    persist._logger.debug(
                        "Evicted '{}' from downloaded files during load (limit: {})".format(
                            evicted, persist._max_tracked_files
                        )
                    )

            for name in extracted_list:
                evicted = persist.extracted_file_names.add(name)
                if evicted:
                    persist._logger.debug(
                        "Evicted '{}' from extracted files during load (limit: {})".format(
                            evicted, persist._max_tracked_files
                        )
                    )

            for name in stopped_list:
                evicted = persist.stopped_file_names.add(name)
                if evicted:
                    persist._logger.debug(
                        "Evicted '{}' from stopped files during load (limit: {})".format(
                            evicted, persist._max_tracked_files
                        )
                    )

            # imported_list is optional for backwards compatibility with old persist files
            imported_list = dct.get(ControllerPersist.__KEY_IMPORTED_FILE_NAMES, [])
            for name in imported_list:
                evicted = persist.imported_file_names.add(name)
                if evicted:
                    persist._logger.debug(
                        "Evicted '{}' from imported files during load (limit: {})".format(
                            evicted, persist._max_tracked_files
                        )
                    )

            # imported_children is optional for backwards compatibility with old persist files
            imported_children_dct = dct.get(ControllerPersist.__KEY_IMPORTED_CHILDREN, {})
            if not isinstance(imported_children_dct, dict):
                raise PersistError(
                    "Error parsing ControllerPersist: 'imported_children' must be a dict, "
                    "got {}".format(type(imported_children_dct).__name__)
                )
            for root_name, child_list in imported_children_dct.items():
                if not isinstance(root_name, str):
                    raise PersistError(
                        "Error parsing ControllerPersist: imported_children keys must be strings"
                    )
                if not isinstance(child_list, list):
                    raise PersistError(
                        "Error parsing ControllerPersist: imported_children['{}'] must be a list, "
                        "got {}".format(root_name, type(child_list).__name__)
                    )
                for child_name in child_list:
                    if not isinstance(child_name, str):
                        # Skip non-string entries silently -- tolerant of schema drift
                        continue
                    persist.add_imported_child(root_name, child_name)

            # absent_since is optional for backwards compatibility with old persist files
            absent_since_dct = dct.get(ControllerPersist.__KEY_ABSENT_SINCE, {})
            if not isinstance(absent_since_dct, dict):
                raise PersistError(
                    "Error parsing ControllerPersist: 'absent_since' must be a dict, "
                    "got {}".format(type(absent_since_dct).__name__)
                )
            for file_name, timestamp in absent_since_dct.items():
                if not isinstance(file_name, str) or not isinstance(timestamp, (int, float)):
                    # Skip malformed entries silently -- tolerant of schema drift
                    continue
                persist.absent_since[file_name] = float(timestamp)

            # ownership is absent in every state file written before it existed;
            # its absence marks a legacy upgrade (one-time upgrade notice)
            ownership_dct = dct.get(ControllerPersist.__KEY_OWNERSHIP, None)
            persist.legacy_upgrade = ownership_dct is None
            if ownership_dct is not None and not isinstance(ownership_dct, dict):
                raise PersistError(
                    "Error parsing ControllerPersist: 'ownership' must be a dict, "
                    "got {}".format(type(ownership_dct).__name__)
                )
            dropped_checks = 0
            for root_name, record in (ownership_dct or {}).items():
                # A saved post-transfer check that cannot be read costs only
                # itself: the record is kept and its release counts as not
                # checked.
                if ControllerPersist._strip_unreadable_verified(record):
                    dropped_checks += 1
                if not isinstance(root_name, str) or not ControllerPersist._valid_ownership_record(record):
                    # Skip malformed records: the item is then unowned, which is
                    # the safe direction (it will not be pruned automatically)
                    continue
                # ownership_put applies the record cap and the file budget, with
                # their WARNINGs, on load as at runtime. At the cap with only
                # staged records left it refuses the record, which then stays
                # unowned like a malformed one.
                try:
                    persist.ownership_put(root_name, record)
                except ValueError:
                    persist._logger.warning(
                        "Skipped ownership record for '{}' on load (limit: {}); every kept record "
                        "has staged data".format(sanitize_log_value(root_name), persist._max_tracked_files)
                    )
            if dropped_checks > 0:
                persist._logger.warning(
                    "Dropped the saved seedbox check of {} transfer record(s) while loading the state "
                    "file: it could not be read. Those releases count as not checked.".format(dropped_checks)
                )

            return persist
        except (json.decoder.JSONDecodeError, KeyError, TypeError, AttributeError) as e:
            raise PersistError("Error parsing ControllerPersist - {}: {}".format(
                type(e).__name__, str(e))
            )

    @overrides(Persist)
    def to_str(self) -> str:
        """
        Serialize to JSON string.

        Items are stored in insertion order (oldest first).
        """
        dct = dict()
        dct[ControllerPersist.__KEY_DOWNLOADED_FILE_NAMES] = self.downloaded_file_names.as_list()
        dct[ControllerPersist.__KEY_EXTRACTED_FILE_NAMES] = self.extracted_file_names.as_list()
        dct[ControllerPersist.__KEY_STOPPED_FILE_NAMES] = self.stopped_file_names.as_list()
        dct[ControllerPersist.__KEY_IMPORTED_FILE_NAMES] = self.imported_file_names.as_list()
        dct[ControllerPersist.__KEY_IMPORTED_CHILDREN] = {
            root: bset.as_list() for root, bset in self.imported_children.items()
        }
        dct[ControllerPersist.__KEY_ABSENT_SINCE] = dict(self.absent_since)
        # Serialize ownership from a deep-copied snapshot so the leaf lock is
        # not held during JSON encoding. The copy is paid only when the state
        # file is written, never per controller cycle, and the file budget
        # bounds it. Always written, also when empty: its presence marks that
        # the upgrade notice has had its chance.
        with self._ownership_lock:
            ownership_snapshot = {
                root: copy.deepcopy(record) for root, record in self.ownership.items()
            }
        dct[ControllerPersist.__KEY_OWNERSHIP] = ownership_snapshot
        return json.dumps(dct, indent=Constants.JSON_PRETTY_PRINT_INDENT)

    @classmethod
    def from_file_with_limit(cls, file_path: str,
                             max_tracked_files: Optional[int] = None) -> "ControllerPersist":
        """
        Load ControllerPersist from file with a specified limit.

        :param file_path: Path to the persist file
        :param max_tracked_files: Maximum files to track (uses default if None)
        :return: ControllerPersist instance
        """
        import os
        if not os.path.isfile(file_path):
            return cls(max_tracked_files=max_tracked_files)
        with open(file_path, "r") as f:
            return cls.from_str(f.read(), max_tracked_files=max_tracked_files)
