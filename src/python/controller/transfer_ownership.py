"""
Transfer ownership: which local files SeedSyncarr itself transferred.

An ownership record says that SeedSyncarr started a transfer of one root
(a top-level file or folder of the downloads folder) while nothing occupied
that name in the downloads folder, into a private staging folder of its own
(<downloads>/.seedsyncarr-transferring/<record id>/), and, once the staged
release has been published into the downloads folder, which files it wrote
and what their on-disk identity (size, mtime_ns, inode, device) was at that
moment. Automatic pruning may only ever delete files covered by such a
record.

The claim made at transfer start is the only creator of records, and
publication is the only way a record becomes complete. An extraction result,
an import event, a name/size match, a file found in the downloads folder or
the legacy "downloaded" list never creates, completes or recreates one. A
claim is refused while anything occupies the destination name, so content
placed by hand, by another tool or by an older version is never owned.

Records live only in ControllerPersist (its ownership_* methods). This class
keeps a few small, bounded in-memory structures under its own lock.

Lock order for the whole controller: root reservation -> Controller model
lock -> auto-delete lock -> ownership locks. The ownership locks (the persist
store's ownership lock and this class's own lock) are leaves: neither is ever
held while calling out (persist, callbacks, disk or logging). persist_now()
must be called with no ownership lock held, because the persist callback
takes the state-file lock and then serializes the ownership store. The root
reservation holders "publish" and "delete_staged" come before every lock
named here.

Manifest paths (the relative paths stored in a record) are only ever
compared with what is on disk. This module never builds a path that is
deleted, and it deletes nothing.
"""

import collections
import enum
import os
import stat
import threading
import time
import uuid
from typing import Collection, Dict, List, Mapping, NamedTuple, Optional, Set, Tuple

from common import sanitize_log_value, Constants
from . import staged_publish
from .auto_delete_manager import _AUTO_DELETE_BFS_NODE_LIMIT
from .controller_persist import ControllerPersist
from .staged_publish import StagingTrustError


# Reasons a prune is skipped. The text is fixed and holds no external value;
# the two prefixed reasons are followed by a sanitized list of paths.
REASON_NO_RECORD = "no SeedSyncarr ownership record"
REASON_INCOMPLETE = "transfer not verified complete"
REASON_LOCAL_MISSING = "local copy not found on disk"
REASON_UNREADABLE = "local folder could not be read"
REASON_TOO_MANY = "too many files to verify ownership"
REASON_REPLACED = "local copy is no longer the transferred item"
REASON_UNOWNED_PREFIX = "unowned content in the folder: "
REASON_CHANGED_PREFIX = "content changed since transfer: "

# Reasons that can clear by themselves (completion not verified yet, folder
# briefly unreadable); a caller retries these instead of treating them as final.
TRANSIENT_REASONS = frozenset({REASON_INCOMPLETE, REASON_UNREADABLE})


# Suffix of the pget status file lftp writes next to a single-file partial.
_PGET_STATUS_SUFFIX = ".lftp-pget-status"

# Bounds of the extraction results kept until completion is verified.
_PENDING_EXTRACTION_MAX_ROOTS = 100
_PENDING_EXTRACTION_MAX_PER_ROOT = ControllerPersist.OWNERSHIP_MAX_FILES_PER_ROOT
_PENDING_EXTRACTION_MAX_ENTRIES = 20_000

# Bound of the per-(item, topic) last-message map used for log dedup.
_LOG_DEDUP_MAX = 1000

# Identity fields read from disk or reported by the extractor.
_IDENTITY_FIELDS = ("size", "mtime_ns", "ino", "dev")

_CAUSE_LOCAL_GONE = "local copy no longer present"
_CAUSE_ABSENT = "gone from seedbox and local folder"
_CAUSE_ABANDONED = "transfer abandoned before writing anything"
_CAUSE_ABANDONED_STARTUP = "transfer abandoned before writing anything (found at startup)"
_CAUSE_LEFTOVER = "leftover lftp file next to the finished file"
_CAUSE_NOTICE_DISMISSED = "unverified notice dismissed"
_CAUSE_STAGED_DELETED = "staged copy deleted"
_CAUSE_UNVERIFIED_GONE = "unverified copy is no longer in the downloads folder"
_CAUSE_STAGING_VACANT_UNVERIFIED = "nothing staged; the copy in the downloads folder is not recorded"

# Reasons a staged transfer can be held in phase transferring, each with the
# fixed text logged when it is set (no path, no errno).
_HELD_REASONS = ("collision", "source_gone", "publish_failed", "staged_invalid")
_HELD_TEXTS = {
    "collision": "'{}' is held: something already exists under its name in the downloads folder; "
                 "the staged copy is kept",
    "source_gone": "'{}' is held: it was removed from the seedbox before it finished; the staged copy is kept",
    "publish_failed": "'{}' is held: it could not be moved into the downloads folder; the staged copy is kept",
    "staged_invalid": "'{}' is held: the staged copy did not match the seedbox; the staged copy is kept",
}

# Bound of the in-memory pre-start collision markers (name -> is_dir).
_COLLISION_MARKER_MAX = 1000

# Values of the safe-publication status.
_SAFE_PUBLISH_UNKNOWN = "unknown"
_SAFE_PUBLISH_AVAILABLE = "available"
_SAFE_PUBLISH_UNAVAILABLE = "unavailable"

# Consecutive qualifying checks before an abandoned claim is voided.
_ABANDONED_STRIKES = 2

# The walk that decides whether a release folder holds no bytes runs on the
# controller thread at each idle check of such a claim, so it is bounded
# (entries read below the release folder, and depth with the release folder
# at 0); when the budget runs out with only empty folders and empty leftovers
# seen, the answer is "exhausted", which a caller reads in its own safe
# direction.
_EMPTY_PROBE_MAX_ENTRIES = 1000
_EMPTY_PROBE_MAX_DEPTH = 32

# Answers of the folder walk.
_PROBE_EMPTY = "empty"
_PROBE_CONTENT = "content"
_PROBE_EXHAUSTED = "exhausted"


def _is_int(value) -> bool:
    """True for an int that is not a bool."""
    return isinstance(value, int) and not isinstance(value, bool)


class StagedRecord(NamedTuple):
    """A record with staged data or an unverified notice, as the model feed reads it."""
    id: str
    is_dir: bool
    phase: str
    held_reason: Optional[str]


class ClaimResult(enum.Enum):
    """Outcome of a transfer-start claim."""
    FRESH = "fresh"
    RESUMED = "resumed"
    UNOWNED = "unowned"


class TransferOwnership:
    """
    Single writer of transfer ownership records.

    A record is claimed for an absent destination and a private staging
    folder, and completed only by the publication of its staged release
    (begin_publication, complete_publication and confirm_completion, driven
    by the StagedPublisher).

    In-memory state, all guarded by self._lock (a leaf), each bounded:
    - _fresh_claims: name -> monotonic time of the FRESH claim; emptied by
      every pop_fresh_claims().
    - _pending_extractions: name -> (record id, outputs, sources) for
      extraction results that arrived before completion was verified; at most
      _PENDING_EXTRACTION_MAX_ROOTS roots, _PENDING_EXTRACTION_MAX_PER_ROOT
      outputs and as many sources per root, _PENDING_EXTRACTION_MAX_ENTRIES
      outputs plus sources in total.
    - _void_strikes: record id -> consecutive abandoned-claim checks; rebuilt
      on every reconcile() call.
    - _absence_run: record ids whose absence count started in this process
      run; intersected with the live record ids on every reconcile() call.
    - _last_logged: (name, topic) -> last text, capped at _LOG_DEDUP_MAX.
    - _unconfirmed: name -> copy of the record as it was before
      complete_publication, kept until confirm_completion or
      reopen_publication; one per name, dropped with the name's other state.
    - _collision_markers: name -> is_dir of destinations found occupied
      before a transfer could start; capped at _COLLISION_MARKER_MAX, never
      saved.
    - _safe_publish_status: "unknown", "available" or "unavailable".
    """

    def __init__(self, context, persist, logger, persist_callback=None, strict_persist_callback=None):
        # Single-underscore storage for injected collaborators, as in
        # AutoDeleteManager; the caller's logger is used directly so log
        # assertions on the controller's logger see these lines.
        self._context = context
        self._persist = persist
        self._persist_callback = persist_callback
        self._strict_persist_callback = strict_persist_callback
        self.logger = logger
        # A fresh run identifier on every process start. Whether the device
        # number of an identity is compared is decided only by the run value
        # stored with that identity, never by anything kept in memory.
        self._run_id = uuid.uuid4().hex
        self._lock = threading.Lock()
        self._fresh_claims: Dict[str, float] = {}
        self._pending_extractions = collections.OrderedDict()
        self._void_strikes: Dict[str, int] = {}
        self._absence_run: Set[str] = set()
        self._last_logged = collections.OrderedDict()
        self._unconfirmed: Dict[str, dict] = {}
        self._collision_markers = collections.OrderedDict()
        self._safe_publish_status = _SAFE_PUBLISH_UNKNOWN

    # Paths and disk probes

    @staticmethod
    def _safe_name(name) -> bool:
        """True for a non-empty str root name that cannot leave the downloads folder."""
        return (isinstance(name, str) and bool(name) and name not in (".", "..")
                and "/" not in name and "\x00" not in name)

    @staticmethod
    def _clean_rel(rel) -> bool:
        """True for a non-empty relative "/"-separated path with no "", "." or ".." segment."""
        if not isinstance(rel, str) or not rel or rel.startswith("/") or "\x00" in rel:
            return False
        return not any(segment in ("", ".", "..") for segment in rel.split("/"))

    def _local_path(self) -> Optional[str]:
        """The configured downloads folder, read at call time, or None."""
        try:
            local_path = self._context.config.lftp.local_path
        except AttributeError:
            return None
        return local_path if isinstance(local_path, str) and local_path else None

    def _root_path(self, name) -> Optional[str]:
        """<local_path>/<name> for a safe name and a configured downloads folder, else None."""
        local_path = self._local_path()
        if local_path is None or not self._safe_name(name):
            return None
        return os.path.join(local_path, name)

    @staticmethod
    def _lexists(path: str) -> bool:
        """
        True when something (a dangling symlink included) is at path.

        Unlike os.path.lexists, only "no such entry" counts as absent; any
        other error (permission denied, I/O error) is raised so the caller
        treats the destination as not provably empty.
        """
        try:
            os.lstat(path)
        except (FileNotFoundError, NotADirectoryError):
            return False
        return True

    @staticmethod
    def _file_leftover_paths(path: str) -> Tuple[str, ...]:
        """
        The files lftp can leave next to a single-file destination when a transfer stops.

        In order: the temp file; the segment-status file of a transfer into
        the temp file, which is the name lftp builds (destination plus the
        status suffix, and the destination is the temp name) and the one
        SeedSyncarr's transfers produce; and the status file of a transfer
        without a temp file, kept as a second probe.

        Probing a name has two effects. It can only make a destination look
        less empty, which is safe for files. And a stale file under any of
        these names next to a finished single file keeps the item from being
        verified complete; once lftp has no job for the item the claim is then
        voided, so SeedSyncarr will not prune that file and it stays for the
        owner to deal with. The log names the leftover.
        """
        temp = path + Constants.LFTP_TEMP_FILE_SUFFIX
        return temp, temp + _PGET_STATUS_SUFFIX, path + _PGET_STATUS_SUFFIX

    @staticmethod
    def _is_empty_regular_file(path: str) -> bool:
        """
        True only for a regular file of size 0 at path.

        A symlink, directory or special file is False. OSError is not caught:
        the caller treats it as "not empty".
        """
        st = os.lstat(path)
        return stat.S_ISREG(st.st_mode) and st.st_size == 0

    @staticmethod
    def _is_leftover_name(name: str) -> bool:
        """
        True for the names lftp gives the temp file and the segment-status
        file of a file it is writing inside a release folder.

        A file named exactly like a suffix is an ordinary file.
        """
        for suffix in (Constants.LFTP_TEMP_FILE_SUFFIX, _PGET_STATUS_SUFFIX):
            if name.endswith(suffix) and len(name) > len(suffix):
                return True
        return False

    def _close_after_error(self, fd: int) -> None:
        """Close fd while an error is already propagating; a close failure must not hide it."""
        try:
            os.close(fd)
        except OSError as e:
            self.logger.debug("Closing a folder descriptor after an error failed: {}".format(type(e).__name__))

    def _probe_folder(self, path: str) -> str:
        """
        Whether the real directory at path holds no bytes: _PROBE_EMPTY,
        _PROBE_CONTENT or _PROBE_EXHAUSTED.

        Empty only when nothing under the folder holds anything SeedSyncarr or
        anyone else wrote: empty sub-folders at any depth count as nothing,
        and so does an empty file under an lftp temp or status name (the rule
        already used for single files). Content is a file with any bytes, an
        empty file under an ordinary name (a zero-byte file is still a file
        and its name does not say who created it; owner ruling of
        2026-11-30), a symbolic link and a special file. Exhausted means the
        folder was too large or too deep to finish and only empty things were
        seen up to there.

        The walk never follows a link and never builds a path below the
        release folder: every folder is opened without following links,
        relative to its parent's descriptor, and listed through its own
        descriptor, so a sub-folder swapped for a link while the walk runs
        fails to open. Each folder's whole listing is judged before the walk
        goes deeper, so content in a folder's own listing is always seen.
        At most one descriptor per level is open, and every descriptor is
        closed on every path. No error is caught here: any OSError reaches
        the caller, which treats the folder as not empty.
        """
        max_entries = _EMPTY_PROBE_MAX_ENTRIES
        max_depth = _EMPTY_PROBE_MAX_DEPTH
        entries_read = 0
        limit_hit: Optional[str] = None
        # Returned by walk() when the entry budget is spent: no further entry is read.
        stop = object()

        def walk(fd: int, depth: int):
            """_PROBE_CONTENT, stop, or None when the folder behind fd held nothing."""
            nonlocal entries_read, limit_hit
            sub_names: List[str] = []
            with os.scandir(fd) as entries:
                for entry in entries:
                    entries_read += 1
                    if entries_read > max_entries:
                        limit_hit = limit_hit or "entry"
                        return stop
                    if entry.is_symlink():
                        return _PROBE_CONTENT
                    if entry.is_dir(follow_symlinks=False):
                        if depth + 1 > max_depth:
                            limit_hit = limit_hit or "depth"
                        else:
                            sub_names.append(entry.name)
                        continue
                    st = entry.stat(follow_symlinks=False)
                    if not (stat.S_ISREG(st.st_mode) and st.st_size == 0
                            and self._is_leftover_name(entry.name)):
                        return _PROBE_CONTENT
            for sub_name in sub_names:
                sub_fd = os.open(sub_name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                try:
                    result = walk(sub_fd, depth + 1)
                except BaseException:
                    self._close_after_error(sub_fd)
                    raise
                os.close(sub_fd)
                if result is not None:
                    return result
            return None

        root_fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            outcome = walk(root_fd, 0)
        except BaseException:
            self._close_after_error(root_fd)
            raise
        os.close(root_fd)

        if outcome == _PROBE_CONTENT:
            return _PROBE_CONTENT
        if limit_hit is not None:
            self.logger.debug("Check of the local folder '{}' stopped at the {} limit".format(
                sanitize_log_value(os.path.basename(path)), limit_hit))
            return _PROBE_EXHAUSTED
        return _PROBE_EMPTY

    def _destination_is_empty(self, name: str, is_dir: bool, exhausted_is_empty: bool = False) -> bool:
        """
        True only when the destination provably holds nothing.

        Directory root: absent, or a real directory that holds no bytes: only
        empty sub-folders, at any depth, and empty lftp leftover files (owner
        decision of 2026-11-30); a symlink or a non-directory at the root is
        content. A folder too large or too deep to check to the end counts as
        empty only for a caller that is about to give up a claim
        (exhausted_is_empty=True), never for one about to make a claim,
        because giving up a claim only removes delete permission. File root:
        none of the final name and the lftp leftover names holds anything; an
        empty regular leftover file counts as nothing written (owner ruling
        2026-11-29), while a leftover with any bytes, a symlink or a special
        file is content (a pre-upgrade single-file partial with bytes still
        is). Any error means "cannot prove empty", so False.
        """
        path = self._root_path(name)
        if path is None:
            return False
        try:
            if is_dir:
                try:
                    st = os.lstat(path)
                except FileNotFoundError:
                    return True
                if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
                    return False
                answer = self._probe_folder(path)
                if answer == _PROBE_EMPTY:
                    return True
                if answer == _PROBE_EXHAUSTED:
                    return exhausted_is_empty
                return False
            if self._lexists(path):
                return False
            for leftover in self._file_leftover_paths(path):
                if self._lexists(leftover) and not self._is_empty_regular_file(leftover):
                    return False
            return True
        except (OSError, ValueError) as e:
            self.logger.warning(
                "Could not inspect the local destination of '{}' ({}); treating it as not empty".format(
                    sanitize_log_value(name), type(e).__name__))
            return False

    def _stat_identity(self, path: str) -> Optional[dict]:
        """
        Identity of a regular file from os.lstat, or None.

        None on any OSError, for anything that is not a regular file (symlinks,
        directories and special files are never owned content), and when the
        filesystem reports no inode (no inode, no verifiable identity).
        """
        try:
            st = os.lstat(path)
        except (OSError, ValueError):
            return None
        if not stat.S_ISREG(st.st_mode) or st.st_ino <= 0:
            return None
        return {"size": st.st_size, "mtime_ns": st.st_mtime_ns, "ino": st.st_ino, "dev": st.st_dev}

    # Logging

    def _log_changed(self, name: str, topic: str, text: str, level: str = "info") -> None:
        """
        Log text at level the first time, at DEBUG while it repeats.

        Every file name in text must already be passed through
        sanitize_log_value. The log call happens after the lock is released.
        """
        key = (name, topic)
        with self._lock:
            repeated = self._last_logged.get(key) == text
            self._last_logged[key] = text
            self._last_logged.move_to_end(key)
            while len(self._last_logged) > _LOG_DEDUP_MAX:
                self._last_logged.popitem(last=False)
        getattr(self.logger, "debug" if repeated else level)(text)

    def _forget_locked(self, name: str, record_id: Optional[str], keep_logs: bool = False) -> None:
        """Drop in-memory state for name and record_id. Caller holds self._lock."""
        self._fresh_claims.pop(name, None)
        self._pending_extractions.pop(name, None)
        self._unconfirmed.pop(name, None)
        if record_id is not None:
            self._void_strikes.pop(record_id, None)
            self._absence_run.discard(record_id)
        if keep_logs:
            return
        for key in [key for key in self._last_logged if key[0] == name]:
            del self._last_logged[key]

    # Claims

    def claim(self, name: str, is_dir: bool) -> ClaimResult:
        """
        Claim ownership of a transfer that is about to start in its own staging folder.

        RESUMED when name has a record in phase transferring: the transfer
        continues into the same staging folder under the same id, whatever
        is in the downloads folder (the queue command has already refused a
        destination collision). FRESH when there is no record or the record
        is published, unverified or from before staging, and nothing occupies
        the destination: the new record (a new id, phase transferring, no
        pending identities, no held reason) replaces the old one (D-16).
        UNOWNED, with no record made, when the name is unsafe, no downloads
        folder is configured, the destination is occupied, the record is in
        phase publishing, or no state-file writer is configured.

        Called by the controller thread inside the root reservation. Writes
        the record to the persist store only; the caller saves the state file
        with persist_now() and then creates the staging folder with
        ensure_staging_dir(). Never calls the persist callback and never
        touches the disk except to probe the destination.
        """
        if not self._safe_name(name):
            self.logger.debug("Ownership claim refused for an unsafe root name")
            return ClaimResult.UNOWNED
        phase = self._persist.ownership_phase(name)
        if phase == "transferring":
            with self._lock:
                self._fresh_claims.pop(name, None)
            return ClaimResult.RESUMED
        if phase == "publishing":
            self.logger.debug("Ownership claim refused for '{}': its release is being published".format(
                sanitize_log_value(name)))
            return ClaimResult.UNOWNED
        if self._local_path() is None or self.destination_collision(name):
            with self._lock:
                self._fresh_claims.pop(name, None)
            self._log_changed(
                name, "claim",
                "Transfer of '{}' not claimed: something already exists under its name in the downloads "
                "folder".format(sanitize_log_value(name)))
            return ClaimResult.UNOWNED
        if self._persist_callback is None:
            # A record that can never reach the state file must not exist
            # in memory either (D-01).
            old_id = self._persist.ownership_id(name)
            self._persist.ownership_remove(name)
            with self._lock:
                self._forget_locked(name, old_id, keep_logs=True)
            self._log_changed(
                name, "claim",
                "Ownership of '{}' not recorded: no state-file writer is configured; the transfer is not "
                "started".format(sanitize_log_value(name)),
                level="warning")
            return ClaimResult.UNOWNED
        # The cutoff for import events is the moment the claim was created;
        # reading the clock later, after the save and the lftp submission,
        # would make a legitimate import that arrives during the submission
        # look older than the claim.
        claimed_mono = time.monotonic()
        record = {
            "id": uuid.uuid4().hex,
            "claimed_at": time.time(),
            "is_dir": bool(is_dir),
            "complete": False,
            "files": {},
            "extracted": {},
            "absent_since": None,
            "phase": "transferring",
            "pending_files": {},
            "held_reason": None,
        }
        old_id = self._persist.ownership_id(name)
        self._persist.ownership_put(name, record)
        with self._lock:
            self._forget_locked(name, old_id)
            self._fresh_claims[name] = claimed_mono
        self.logger.debug("Ownership of '{}' claimed for a new staged transfer".format(sanitize_log_value(name)))
        return ClaimResult.FRESH

    def rollback_claim(self, name: str) -> bool:
        """
        Withdraw the latest claim for name if it was FRESH and is still incomplete.

        The record's staging folder is removed as well when it is empty
        (rmdir relative to the verified staging root, nothing recursive); a
        folder that holds anything is left in place.

        :return: True when the record was removed
        """
        with self._lock:
            was_fresh = self._fresh_claims.pop(name, None) is not None
        if not was_fresh:
            return False
        if self._persist.ownership_states().get(name) is not False:
            return False
        record_id = self._persist.ownership_id(name)
        if not self._persist.ownership_remove(name):
            return False
        with self._lock:
            self._forget_locked(name, record_id)
        if self.valid_record_id(record_id):
            self._remove_vacant_record_dir(name, record_id)
        self.logger.warning(
            "Ownership of '{}' withdrawn: the transfer could not be queued".format(sanitize_log_value(name)))
        return True

    def pop_fresh_claims(self) -> Dict[str, float]:
        """Names claimed FRESH since the last call, each with its claim time; clears them."""
        with self._lock:
            claims = dict(self._fresh_claims)
            self._fresh_claims.clear()
        return claims

    def persist_now(self, strict: bool = False) -> bool:
        """
        Save the state file now through the persist callback.

        Must be called with no ownership lock held. Returns True only when the
        callback returned without raising; False when it raised or when no
        callback was given. Never raises. A failure is logged here with the
        exception type and its sanitized message (server-side detail); the
        caller gets only the bool and writes any user-facing text itself.

        strict=True is for the two saves that gate a publication: the save
        of the publishing record before the move into the downloads folder,
        and the save of its completion after it. It goes through the strict
        callback only, which writes the state file with a required sync of
        the state folder, so a True answer means the record survives a power
        loss. There is no fallback to the ordinary callback, and without a
        strict callback the answer is always False: an ownership object that
        cannot save durably can never complete a publication.
        """
        if strict:
            callback = self._strict_persist_callback
            if callback is None:
                self._log_changed(
                    "", "strict-save",
                    "Durable save of ownership records is not configured; publication into the downloads "
                    "folder is not possible",
                    level="warning")
                return False
        else:
            callback = self._persist_callback
        if callback is None:
            return False
        try:
            callback()
        except Exception as e:
            self.logger.warning("Immediate save of ownership records failed: {}: {}".format(
                type(e).__name__, sanitize_log_value(str(e))))
            return False
        return True

    # Queries (no file lists copied)

    def has_record(self, name: str) -> bool:
        """True when name has an ownership record."""
        return self._persist.ownership_id(name) is not None

    def is_complete(self, name: str) -> bool:
        """True when name has a record that is verified complete."""
        return self._persist.ownership_states().get(name) is True

    def owned_roots(self) -> Dict[str, bool]:
        """Root name to complete flag for every record."""
        return self._persist.ownership_states()

    def record_id(self, name: str) -> Optional[str]:
        """The id of name's record, or None."""
        return self._persist.ownership_id(name)

    # Staging

    @staticmethod
    def valid_record_id(value) -> bool:
        """True for a str of exactly 32 characters, each in 0-9 or a-f (a uuid4 hex)."""
        return staged_publish.is_record_id(value)

    def downloads_dir(self) -> Optional[str]:
        """The configured downloads folder, or None when it is not configured."""
        return self._local_path()

    def staging_root(self) -> Optional[str]:
        """<downloads>/<Constants.TRANSFER_STAGING_DIR_NAME>, or None without a downloads folder."""
        local_path = self._local_path()
        if local_path is None:
            return None
        return os.path.join(local_path, Constants.TRANSFER_STAGING_DIR_NAME)

    def _staging_id(self, name) -> Optional[str]:
        """The id of name's record when the name is safe and the id may name a folder, else None."""
        if not self._safe_name(name):
            return None
        record_id = self._persist.ownership_id(name)
        return record_id if self.valid_record_id(record_id) else None

    def staging_dir(self, name: str) -> Optional[str]:
        """
        <staging root>/<record id> for name's current record.

        Derived on demand and never stored: every fresh claim has a new id,
        so the folder is unique per transfer (D-31, D-32). None when there is
        no record, the name is unsafe, the id is not 32 lower-case hex
        characters or no downloads folder is configured.
        """
        root = self.staging_root()
        record_id = self._staging_id(name)
        if root is None or record_id is None:
            return None
        return os.path.join(root, record_id)

    def _close_all(self, *fds: Optional[int]) -> None:
        """Close every descriptor that was opened; a close failure is logged at DEBUG only."""
        for fd in fds:
            if fd is not None:
                self._close_after_error(fd)

    def _log_staging_refusal(self, name: str, problem: str) -> None:
        self._log_changed(
            name, "staging",
            "Staging folder of '{}' cannot be used ({}); the transfer is not started".format(
                sanitize_log_value(name), problem),
            level="warning")

    def ensure_staging_dir(self, name: str) -> Optional[str]:
        """
        Create (when absent) and verify name's staging folder; return its path, or None.

        Called before every queue, fresh or resumed. The folders are opened
        as a chain of descriptors from the downloads folder: the staging root
        and the record folder are opened without following links, made with
        mode 0700 when absent, and must be real directories owned by the app
        user with mode 0700 (an existing record folder is never adjusted; an
        existing app-owned staging root is tightened to 0700) (D-53).

        lftp writes by path name, so the last step checks the path itself:
        the folder the path resolves to now, following links as lftp will,
        must be the very folder (device and inode) that was verified by
        descriptor. Mode 0700 keeps other accounts out of the folders'
        contents, and this check refuses a path that does not lead to the
        verified folder at the moment of the check. A process running as the
        app user can still swap the path afterwards and redirect lftp's
        writes: that is outside what SeedSyncarr protects against (D-54, the
        owner-accepted app-user trust boundary; not D-53), because such a
        process can already change anything in the downloads folder. The
        publisher verifies the chain again by descriptor before anything is
        moved, and holds the item when it was swapped.

        Never raises. A refusal is logged at WARNING with the release name
        and a problem code or exception type, never a path.
        """
        path = self.staging_dir(name)
        downloads = self._local_path()
        if path is None or downloads is None:
            return None
        record_id = os.path.basename(path)
        problem: Optional[str] = None
        dl_fd = root_fd = rec_fd = None
        try:
            dl_fd = staged_publish.open_downloads_dir(downloads)
            root_fd = staged_publish.open_staging_root(dl_fd, create=True)
            rec_fd = staged_publish.open_record_dir(root_fd, record_id, create=True)
            verified = os.fstat(rec_fd)
            current = os.stat(path)
            if (current.st_dev, current.st_ino) != (verified.st_dev, verified.st_ino):
                problem = "swapped"
        except StagingTrustError as e:
            problem = e.problem
        except (OSError, ValueError) as e:
            problem = type(e).__name__
        finally:
            self._close_all(rec_fd, root_fd, dl_fd)
        if problem is not None:
            self._log_staging_refusal(name, problem)
            return None
        return path

    def _open_staging_root_quietly(self) -> Tuple[Optional[int], Optional[int], Optional[str]]:
        """
        (downloads fd, staging root fd, problem) without creating anything.

        problem is None when both descriptors are open, "missing" when only
        the staging root is absent (the downloads folder descriptor is then
        open), and any other code when the chain cannot be trusted (no
        descriptor is left open).
        """
        downloads = self._local_path()
        if downloads is None:
            return None, None, "unconfigured"
        try:
            dl_fd = staged_publish.open_downloads_dir(downloads)
        except StagingTrustError as e:
            return None, None, "downloads_" + e.problem
        try:
            root_fd = staged_publish.open_staging_root(dl_fd)
        except StagingTrustError as e:
            if e.problem == "missing":
                return dl_fd, None, "missing"
            self._close_all(dl_fd)
            return None, None, e.problem
        except BaseException:
            self._close_all(dl_fd)
            raise
        return dl_fd, root_fd, None

    def staging_is_vacant(self, name: str) -> bool:
        """
        True when name's staging folder is absent or is a real directory with no entries.

        False when anything is in it, when it is not a trusted directory (a
        link, another type, other bits or owner), when the staging root
        exists but cannot be opened as a trusted folder, on any probe error,
        and when the name has no record whose id can name a folder. Works by
        descriptor relative to the verified staging root; never creates.
        """
        record_id = self._staging_id(name)
        if record_id is None:
            return False
        dl_fd, root_fd, problem = self._open_staging_root_quietly()
        rec_fd = None
        try:
            if problem == "missing":
                return True
            if problem is not None:
                self.logger.debug("Staging folder of '{}' not checked: {}".format(
                    sanitize_log_value(name), problem))
                return False
            try:
                st = os.lstat(record_id, dir_fd=root_fd)
            except FileNotFoundError:
                return True
            if not stat.S_ISDIR(st.st_mode):
                return False
            rec_fd = staged_publish.open_record_dir(root_fd, record_id)
            with os.scandir(rec_fd) as entries:
                return next(entries, None) is None
        except StagingTrustError as e:
            self.logger.debug("Staging folder of '{}' not vacant: {}".format(sanitize_log_value(name), e.problem))
            return False
        except (OSError, ValueError) as e:
            self.logger.debug("Staging folder of '{}' not vacant: {}".format(
                sanitize_log_value(name), type(e).__name__))
            return False
        finally:
            self._close_all(rec_fd, root_fd, dl_fd)

    def staged_release_has_no_files(self, name: str) -> bool:
        """
        True when name's staging folder holds only its release folder and that folder holds no file at all.

        Only empty sub-folders, at any depth, may be below the release
        folder; any file (an empty one and an lftp leftover included), any
        link and any other entry answers False, and so does a walk that hits
        _EMPTY_PROBE_MAX_ENTRIES or _EMPTY_PROBE_MAX_DEPTH, an untrusted
        chain, a file record and any read error. Such a release can never be
        published (a publication needs at least one file identity), so the
        idle rule ends its claim like that of a vacant staging folder. Works
        by descriptor from the verified staging root, never follows a link
        and never creates or removes anything.
        """
        record = self._persist.ownership_get(name)
        record_id = self._staging_id(name)
        if record is None or record_id is None or not record["is_dir"]:
            return False
        dl_fd, root_fd, problem = self._open_staging_root_quietly()
        rec_fd = None
        try:
            if problem is not None:
                return False
            rec_fd = staged_publish.open_record_dir(root_fd, record_id)
            with os.scandir(rec_fd) as entries:
                names = [entry.name for _, entry in zip(range(2), entries)]
            if names != [name]:
                return False
            return self._holds_only_folders(rec_fd, name)
        except StagingTrustError:
            return False
        except (OSError, ValueError) as e:
            self.logger.debug("Staged release of '{}' not checked: {}".format(
                sanitize_log_value(name), type(e).__name__))
            return False
        finally:
            self._close_all(rec_fd, root_fd, dl_fd)

    def _holds_only_folders(self, parent_fd: int, name: str) -> bool:
        """True when the real folder name below parent_fd has only real folders below it, within the walk limits."""
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        seen = 0

        def walk(fd: int, depth: int) -> bool:
            nonlocal seen
            sub_names: List[str] = []
            with os.scandir(fd) as entries:
                for entry in entries:
                    seen += 1
                    if seen > _EMPTY_PROBE_MAX_ENTRIES or entry.is_symlink() \
                            or not entry.is_dir(follow_symlinks=False):
                        return False
                    sub_names.append(entry.name)
            if sub_names and depth + 1 > _EMPTY_PROBE_MAX_DEPTH:
                return False
            for sub_name in sub_names:
                sub_fd = os.open(sub_name, flags, dir_fd=fd)
                try:
                    if not walk(sub_fd, depth + 1):
                        return False
                finally:
                    os.close(sub_fd)
            return True

        release_fd = os.open(name, flags, dir_fd=parent_fd)
        try:
            return walk(release_fd, 0)
        finally:
            os.close(release_fd)

    def remove_vacant_staging_dir(self, name: str) -> bool:
        """
        Remove name's staging folder when it is empty; True when it is gone afterwards.

        Only the record folder is removed, by id relative to the verified
        staging-root descriptor and with rmdir, which refuses a folder that
        holds anything. The staging root is never removed. False when the
        folder holds anything, is not a directory, or the staging root cannot
        be trusted.
        """
        record_id = self._staging_id(name)
        if record_id is None:
            return False
        return self._remove_vacant_record_dir(name, record_id)

    def _remove_vacant_record_dir(self, name: str, record_id: str) -> bool:
        """remove_vacant_staging_dir for a record id that is already validated (its record may be gone)."""
        dl_fd, root_fd, problem = self._open_staging_root_quietly()
        try:
            if problem == "missing":
                return True
            if problem is not None:
                self.logger.debug("Staging folder of '{}' not removed: {}".format(
                    sanitize_log_value(name), problem))
                return False
            try:
                st = os.lstat(record_id, dir_fd=root_fd)
            except FileNotFoundError:
                return True
            if not stat.S_ISDIR(st.st_mode):
                return False
            os.rmdir(record_id, dir_fd=root_fd)
            return True
        except (OSError, ValueError) as e:
            self.logger.debug("Staging folder of '{}' not removed: {}".format(
                sanitize_log_value(name), type(e).__name__))
            return False
        finally:
            self._close_all(root_fd, dl_fd)

    def destination_collision(self, name: str) -> bool:
        """
        True when anything occupies name in the downloads folder (D-41).

        Any entry at <downloads>/<name> counts (file, empty file, folder,
        empty folder, symbolic link, dangling link), and so does an lftp temp
        or status file beside that name (a pre-upgrade single-file partial).
        An unsafe name, no configured downloads folder and any probe error
        are collisions too (fail closed). A copy inside the staging folder is
        not looked at.
        """
        path = self._root_path(name)
        if path is None:
            return True
        try:
            if self._lexists(path):
                return True
            return any(self._lexists(leftover) for leftover in self._file_leftover_paths(path))
        except (OSError, ValueError) as e:
            self.logger.debug("Destination check of '{}' failed: {}".format(
                sanitize_log_value(name), type(e).__name__))
            return True

    def phase(self, name: str) -> Optional[str]:
        """The staging phase of name's record, "legacy" for a pre-staging record, None without one."""
        return self._persist.ownership_phase(name)

    def held_reason(self, name: str) -> Optional[str]:
        """The held reason of name's record, or None."""
        record = self._persist.ownership_get(name)
        if record is None:
            return None
        return record.get("held_reason")

    # Publication transitions. None of them saves: the caller saves with
    # persist_now() afterwards, and persist_now() must never be called while
    # an ownership lock is held.

    def begin_publication(self, name: str, pending_files: Dict[str, dict]) -> bool:
        """
        Move a transferring record to publishing with the identities captured in staging.

        Each identity must have exactly the keys size, mtime_ns, ino and dev;
        it is copied and stamped with this run's identifier. A held reason is
        cleared. False, with nothing changed, for a record that is not in
        phase transferring, an unsafe name, an empty or malformed identity
        map, or more identities than one record may hold.
        """
        if not self._safe_name(name) or not isinstance(pending_files, dict) or not pending_files:
            return False
        if len(pending_files) > ControllerPersist.OWNERSHIP_MAX_FILES_PER_ROOT:
            return False
        stamped = {}
        for rel, identity in pending_files.items():
            if not self._clean_rel(rel) or not isinstance(identity, dict):
                return False
            if set(identity.keys()) != set(_IDENTITY_FIELDS):
                return False
            entry = {field: identity[field] for field in _IDENTITY_FIELDS}
            entry["run"] = self._run_id
            stamped[rel] = entry
        if self._persist.ownership_phase(name) != "transferring":
            return False
        return self._persist.ownership_set_phase(name, "publishing", pending_files=stamped)

    def abort_publication(self, name: str, held_reason: Optional[str]) -> bool:
        """
        Return a publishing record to transferring, with held_reason (one of
        the held reasons) or none. False, with nothing changed, otherwise.
        """
        if held_reason is not None and held_reason not in _HELD_REASONS:
            return False
        if self._persist.ownership_phase(name) != "publishing":
            return False
        return self._persist.ownership_set_phase(name, "transferring", held_reason=held_reason)

    def complete_publication(self, name: str) -> bool:
        """
        Mark a publishing record complete; its owned files are exactly its pending identities.

        The completion is provisional until the caller's save is confirmed
        (D-39): the record as it was before is kept in memory, and the caller
        calls confirm_completion after its save succeeded or
        reopen_publication when it failed. Extraction outputs kept for the
        record are applied by confirm_completion, not here.
        """
        record = self._persist.ownership_get(name)
        if record is None or record.get("phase") != "publishing" or not record.get("pending_files"):
            return False
        with self._lock:
            self._unconfirmed[name] = record
        if not self._persist.ownership_mark_complete(name, record["pending_files"]):
            with self._lock:
                if self._unconfirmed.get(name) is record:
                    del self._unconfirmed[name]
            return False
        self.logger.info("Transfer of '{}' verified complete; eligible for pruning after import".format(
            sanitize_log_value(name)))
        return True

    def confirm_completion(self, name: str) -> bool:
        """
        Make name's completion final after the caller's save of it succeeded.

        Drops the kept pre-completion record and applies the extraction
        outputs that were waiting for the record. Returns True when outputs
        were recorded (the caller then saves once more); False when nothing
        was waiting to be confirmed or nothing was recorded.
        """
        with self._lock:
            kept = self._unconfirmed.pop(name, None)
        if kept is None:
            return False
        before = self._persist.ownership_get(name)
        if before is None or before["id"] != kept["id"]:
            return False
        self._apply_pending_extraction(name, kept["id"])
        after = self._persist.ownership_get(name)
        return after is not None and after["extracted"] != before["extracted"]

    def reopen_publication(self, name: str) -> bool:
        """
        Undo name's completion after the caller's save of it failed.

        Puts back the record kept by complete_publication: phase publishing,
        the same id and pending identities, not complete. False, with nothing
        changed on the record, when no completion is waiting for
        confirmation or the record's id changed meanwhile.
        """
        with self._lock:
            kept = self._unconfirmed.pop(name, None)
        if kept is None or self._persist.ownership_id(name) != kept["id"]:
            return False
        try:
            self._persist.ownership_put(name, kept)
        except ValueError as e:
            self.logger.warning("Completion of '{}' could not be undone: {}".format(
                sanitize_log_value(name), type(e).__name__))
            return False
        self.logger.warning("Completion of '{}' was not saved; it stays pending".format(sanitize_log_value(name)))
        return True

    # Recovery of a pending publication

    def pending_matches_destination(self, name: str) -> bool:
        """
        True only when what is at the destination is exactly name's pending publication.

        The record must be in phase publishing with pending identities. The
        destination root must be a real folder for a folder record or a
        regular file for a file record, never a symbolic link, and every
        pending file must be a regular file reached without following any
        link whose identity matches the recorded one (_identity_matches: the
        device number only within the run that recorded it, D-23). Files at
        the destination that are not pending are not looked at; they stay
        unrecorded and block pruning later (D-04).

        Folders are opened relative to their parent's descriptor without
        following links; every descriptor is closed on every path. A
        mismatch or any read error is False and logs one WARNING naming the
        release and the kind of mismatch, never a path.
        """
        record = self._persist.ownership_get(name)
        if record is None or record.get("phase") != "publishing" or not record.get("pending_files"):
            return False
        root = self._root_path(name)
        if root is None:
            return False
        try:
            problem = self._pending_problem(root, name, record)
        except (OSError, ValueError) as e:
            problem = "unreadable: " + type(e).__name__
        if problem is None:
            return True
        self._log_changed(
            name, "recover",
            "The copy of '{}' in the downloads folder does not match its pending publication ({})".format(
                sanitize_log_value(name), problem),
            level="warning")
        return False

    def _pending_problem(self, root: str, name: str, record: dict) -> Optional[str]:
        """The first reason the destination differs from the pending identities, or None. OSError propagates."""
        pending = record["pending_files"]
        st = os.lstat(root)
        if stat.S_ISLNK(st.st_mode):
            return "link"
        if not record["is_dir"]:
            if not stat.S_ISREG(st.st_mode):
                return "type"
            if set(pending) != {name}:
                return "identity"
            if not self._identity_matches(pending[name], self._identity_of(st), self._run_id):
                return "identity"
            return None
        if not stat.S_ISDIR(st.st_mode):
            return "type"
        root_fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            for rel, recorded in pending.items():
                if not self._clean_rel(rel):
                    return "identity"
                problem = self._pending_file_problem(root_fd, rel.split("/"), recorded)
                if problem is not None:
                    return problem
            return None
        finally:
            os.close(root_fd)

    def _pending_file_problem(self, root_fd: int, parts: List[str], recorded: dict) -> Optional[str]:
        """Compare one pending file below root_fd, resolving each folder by descriptor without following links."""
        opened: List[int] = []
        try:
            fd = root_fd
            for part in parts[:-1]:
                try:
                    st = os.lstat(part, dir_fd=fd)
                except FileNotFoundError:
                    return "missing"
                if stat.S_ISLNK(st.st_mode):
                    return "link"
                if not stat.S_ISDIR(st.st_mode):
                    return "type"
                fd = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                opened.append(fd)
            try:
                st = os.lstat(parts[-1], dir_fd=fd)
            except FileNotFoundError:
                return "missing"
            if stat.S_ISLNK(st.st_mode):
                return "link"
            if not stat.S_ISREG(st.st_mode):
                return "type"
            if not self._identity_matches(recorded, self._identity_of(st), self._run_id):
                return "identity"
            return None
        finally:
            for fd in reversed(opened):
                self._close_after_error(fd)

    @staticmethod
    def _identity_of(st: os.stat_result) -> dict:
        return {"size": st.st_size, "mtime_ns": st.st_mtime_ns, "ino": st.st_ino, "dev": st.st_dev}

    def revert_lost_publication(self, name: str, held_reason: Optional[str]) -> bool:
        """
        Put a published record whose release is still in staging back to transferring.

        Only for a record in phase published, and held_reason must be None or
        "collision". The record is replaced in place (same id, is_dir and
        claim fields; a replacement never evicts) by one that is not
        complete and has no files, no extraction outputs and no pending
        identities, so nothing at the destination is owned through it. The
        normal validation then publishes the staged release again. Touches
        no file and does not save; the caller saves.
        """
        if held_reason is not None and held_reason != "collision":
            return False
        record = self._persist.ownership_get(name)
        if record is None or record.get("phase") != "published":
            return False
        record["complete"] = False
        record["files"] = {}
        record["extracted"] = {}
        record["phase"] = "transferring"
        record["pending_files"] = {}
        record["held_reason"] = held_reason
        try:
            self._persist.ownership_put(name, record)
        except ValueError as e:
            self.logger.warning("Ownership record of '{}' could not be reverted: {}".format(
                sanitize_log_value(name), type(e).__name__))
            return False
        with self._lock:
            self._forget_locked(name, record["id"], keep_logs=True)
        self._log_changed(
            name, "recover",
            "'{}' was recorded as moved into the downloads folder but is still in staging; it will be moved "
            "again".format(sanitize_log_value(name)),
            level="warning")
        return True

    # Held and unverified

    def set_held(self, name: str, reason: str) -> bool:
        """Hold a transferring record for one of the held reasons; logged once per reason."""
        if not isinstance(reason, str) or reason not in _HELD_REASONS:
            return False
        if not self._persist.ownership_set_held_reason(name, reason):
            return False
        self._log_changed(name, "held", _HELD_TEXTS[reason].format(sanitize_log_value(name)))
        return True

    def clear_held(self, name: str) -> bool:
        """Clear the held reason of a transferring record; False when there was none."""
        if self.held_reason(name) is None:
            return False
        if not self._persist.ownership_set_held_reason(name, None):
            return False
        self._log_changed(name, "held", "'{}' is no longer held".format(sanitize_log_value(name)))
        return True

    def mark_unverified(self, name: str) -> bool:
        """
        Turn a transferring or publishing record into an unverified notice (D-51).

        The notice holds no files, no pending identities and no delete
        authority; it can only be dismissed. Touches no file.
        """
        if self._persist.ownership_phase(name) not in ("transferring", "publishing"):
            return False
        record_id = self._persist.ownership_id(name)
        if not self._persist.ownership_set_phase(name, "unverified", held_reason="unverified"):
            return False
        with self._lock:
            self._forget_locked(name, record_id, keep_logs=True)
        self.logger.warning(
            "The copy of '{}' in the downloads folder could not be confirmed as written by SeedSyncarr; "
            "it will not be auto-deleted".format(sanitize_log_value(name)))
        return True

    def dismiss_notice(self, name: str) -> bool:
        """Remove an unverified notice. Removes only the record; touches no file."""
        if self._persist.ownership_phase(name) != "unverified":
            return False
        return self.retire(name, _CAUSE_NOTICE_DISMISSED)

    def finish_staged_delete(self, name: str, record_id: str) -> bool:
        """
        Retire a transferring record after its staged copy was deleted.

        Called once the staged-delete child has exited. Retires the record
        only when it still has record_id, is in phase transferring and its
        staging folder no longer exists; otherwise changes nothing, logs a
        WARNING and returns False. Deletes nothing itself.
        """
        if not isinstance(record_id, str) or self._persist.ownership_id(name) != record_id:
            self._log_changed(
                name, "staged-delete",
                "Staged copy of '{}' could not be deleted: the transfer changed meanwhile".format(
                    sanitize_log_value(name)),
                level="warning")
            return False
        if self._persist.ownership_phase(name) != "transferring":
            self._log_changed(
                name, "staged-delete",
                "Staged copy of '{}' could not be deleted: it is being published".format(sanitize_log_value(name)),
                level="warning")
            return False
        path = self.staging_dir(name)
        gone = False
        if path is not None:
            try:
                os.lstat(path)
            except FileNotFoundError:
                gone = True
            except (OSError, ValueError) as e:
                self.logger.debug("Staged copy check of '{}' failed: {}".format(
                    sanitize_log_value(name), type(e).__name__))
        if not gone:
            self._log_changed(
                name, "staged-delete",
                "Staged copy of '{}' could not be deleted; it is kept".format(sanitize_log_value(name)),
                level="warning")
            return False
        return self.retire(name, _CAUSE_STAGED_DELETED)

    def staged_view(self) -> Dict[str, StagedRecord]:
        """Records in phase transferring, publishing or unverified, oldest first."""
        return {
            name: StagedRecord(entry["id"], entry["is_dir"], entry["phase"], entry["held_reason"])
            for name, entry in self._persist.ownership_staged().items()
        }

    # Safe-publication status (D-50)

    @property
    def safe_publish_status(self) -> str:
        """"unknown" until checked, then "available" or "unavailable"."""
        with self._lock:
            return self._safe_publish_status

    @property
    def safe_publish_available(self) -> bool:
        """True only after a support check passed; an unchecked downloads folder is never safe."""
        return self.safe_publish_status == _SAFE_PUBLISH_AVAILABLE

    def set_safe_publish_available(self, available: bool) -> None:
        """Record the outcome of a support check or of a move; nothing sets the status back to unknown."""
        new = _SAFE_PUBLISH_AVAILABLE if available else _SAFE_PUBLISH_UNAVAILABLE
        with self._lock:
            old = self._safe_publish_status
            self._safe_publish_status = new
        if old == new:
            return
        if new == _SAFE_PUBLISH_UNAVAILABLE:
            self.logger.error(
                "Safe move into the downloads folder is not available; new transfers are refused and staged "
                "copies are kept")
        elif old == _SAFE_PUBLISH_UNAVAILABLE:
            self.logger.info("Safe move into the downloads folder is available again")
        else:
            self.logger.debug("Safe move into the downloads folder is available")

    # Collision markers (D-41): in memory only, never saved

    def note_collision(self, name: str, is_dir: bool) -> None:
        """Remember that name could not start because its destination is occupied."""
        with self._lock:
            self._collision_markers[name] = bool(is_dir)
            self._collision_markers.move_to_end(name)
            while len(self._collision_markers) > _COLLISION_MARKER_MAX:
                self._collision_markers.popitem(last=False)

    def collision_markers(self) -> Dict[str, bool]:
        """Name to is_dir for every collision marker, oldest first."""
        with self._lock:
            return dict(self._collision_markers)

    def refresh_collision_markers(self) -> None:
        """Drop markers whose destination is clear or whose name now has a record (disk read outside the lock)."""
        snapshot = self.collision_markers()
        stale = [name for name in snapshot
                 if self._persist.ownership_id(name) is not None or not self.destination_collision(name)]
        if not stale:
            return
        with self._lock:
            for name in stale:
                self._collision_markers.pop(name, None)

    def log_once(self, name: str, topic: str, text: str, level: str = "info") -> None:
        """Log text at level the first time and at DEBUG while it repeats; names in text must be sanitized."""
        self._log_changed(name, topic, text, level=level)

    # Identity

    @staticmethod
    def _identity_matches(recorded, actual, current_run) -> bool:
        """
        The one identity comparison used for extraction inputs and the prune check.

        recorded is a stored identity with its run; actual holds the numbers
        read from disk or reported by the extractor. size, mtime_ns and ino
        must be ints (not bools), equal, with ino > 0. Inside the process run
        that captured the identity the device number is compared as well;
        after a restart it is not, because btrfs subvolumes and bind mounts
        can be renumbered while the files are untouched (D-23, owner
        decision). The run boundary is the run identifier stored with the
        identity compared with the one this process generated at start; no
        in-memory list is consulted. Any missing or wrongly typed field is a
        mismatch (fail closed).

        Owner policy (D-23): within one process run device, inode, size and
        modification time are compared; after a restart inode, size and
        modification time must match and the device number is not compared,
        because device numbers of btrfs subvolumes and container bind mounts
        can change across a remount or restart while the files are untouched.
        The run boundary is the run value stored with each identity against
        self._run_id, so nothing held in memory and no eviction can weaken
        the check inside a run. Missing or unreadable fields always block.
        Residual: this is a practical guard against accidental replacement,
        not proof of identical content. After a restart a replacement file
        with the same size, the same modification time and the same inode
        number matches, which needs no deliberate forgery: the filesystem can
        reuse an inode number, or a different filesystem can be mounted at
        the same path.
        """
        if not isinstance(recorded, dict) or not isinstance(actual, dict):
            return False
        for field in ("size", "mtime_ns", "ino"):
            if not _is_int(recorded.get(field)) or not _is_int(actual.get(field)):
                return False
            if recorded[field] != actual[field]:
                return False
        if recorded["ino"] <= 0:
            return False
        run = recorded.get("run")
        if not isinstance(run, str):
            return False
        if run == current_run:
            if not _is_int(recorded.get("dev")) or not _is_int(actual.get("dev")):
                return False
            return recorded["dev"] == actual["dev"]
        return True

    # Completion

    def mark_complete(self, name: str, rel_paths: List[str]) -> bool:
        """
        Capture the identity of every transferred file and mark the record complete.

        Identity is captured once, at verified completion, and never
        refreshed (D-19). A complete record is never extended: files a
        follow-up transfer adds stay unrecorded and later block pruning of
        the folder (D-22). Never creates a record (D-06). A single-file
        record is not marked complete while any lftp leftover of the file is
        next to it, because lftp renames its temp file to the final name when
        a transfer succeeds.
        """
        record = self._persist.ownership_get(name)
        if record is None or record["complete"]:
            return False
        root_path = self._root_path(name)
        if root_path is None:
            return False
        if not isinstance(rel_paths, (list, tuple)):
            return False
        if len(rel_paths) > ControllerPersist.OWNERSHIP_MAX_FILES_PER_ROOT:
            return False
        if not all(self._clean_rel(rel) for rel in rel_paths):
            return False
        if not record["is_dir"] and any(rel != name for rel in rel_paths):
            return False
        # lftp renames its temp file to the final name when a transfer
        # succeeds, so a leftover next to a final file means the final file
        # was not produced by that rename. The size of the leftover does not
        # matter here. Refusing only withholds completion; whether the claim
        # is given up is reconcile's decision, which has the lftp evidence.
        if not record["is_dir"]:
            try:
                found = next((p for p in self._file_leftover_paths(root_path) if self._lexists(p)), None)
            except (OSError, ValueError) as e:
                self.logger.debug("Leftover check of '{}' failed: {}".format(
                    sanitize_log_value(name), type(e).__name__))
                self._log_changed(
                    name, "complete",
                    "Transfer of '{}' not verified complete: could not check for leftover lftp files; it is "
                    "not eligible for pruning yet".format(sanitize_log_value(name)))
                return False
            if found is not None:
                self._log_changed(
                    name, "complete",
                    "Transfer of '{}' not verified complete: leftover lftp file '{}' is next to it".format(
                        sanitize_log_value(name), sanitize_log_value(os.path.basename(found))))
                return False
        files = {}
        for rel in rel_paths:
            path = os.path.join(root_path, *rel.split("/")) if record["is_dir"] else root_path
            identity = self._stat_identity(path)
            if identity is None:
                self._log_changed(
                    name, "complete",
                    "Could not verify the transferred files of '{}' on disk ({}); it is not eligible for "
                    "pruning yet".format(sanitize_log_value(name), sanitize_log_value(rel)),
                    level="warning")
                return False
            identity["run"] = self._run_id
            files[rel] = identity
        if not self._persist.ownership_mark_complete(name, files):
            return False
        self.logger.info("Transfer of '{}' verified complete; eligible for pruning after import".format(
            sanitize_log_value(name)))
        self._apply_pending_extraction(name, record["id"])
        return True

    def _apply_pending_extraction(self, name: str, record_id: str) -> None:
        """
        Apply the extraction results kept for name to its now complete record.

        ownership_mark_complete and this application are two steps, and the
        pipeline calls mark_complete with no model lock held, so the
        auto-delete Timer can run between them. In that gap the record is
        complete and the extracted files on disk are not on it yet; a content
        check would call them unowned and give the release up for good. The
        entry is therefore kept until the application has returned, so that
        _pending_extraction_id still names this record during it. The entry
        is looked at, not popped, before applying.
        """
        with self._lock:
            entry = self._pending_extractions.get(name)
        if entry is None:
            return
        try:
            if entry[0] != record_id:
                return
            record = self._persist.ownership_get(name)
            if record is None or record["id"] != record_id:
                return
            self._record_extracted(name, record, entry[1], entry[2])
        except Exception as e:
            self._log_changed(
                name, "extract",
                "Extraction outputs of '{}' not recorded as owned: {} while recording them".format(
                    sanitize_log_value(name), type(e).__name__),
                level="warning")
        finally:
            with self._lock:
                if self._pending_extractions.get(name) is entry:
                    del self._pending_extractions[name]

    # Extraction outputs

    def _normalise_entry(self, root_path: str, entry) -> Optional[Tuple[str, dict]]:
        """
        (key, identity) for an entry whose path lies strictly inside root_path, else None.

        The key is the path relative to root_path with "/" separators; the
        identity holds size, mtime_ns, ino and dev as ints (not bools) with
        size >= 0 and ino > 0.
        """
        if not isinstance(entry, dict):
            return None
        path = entry.get("path")
        if not isinstance(path, str) or "\x00" in path:
            return None
        prefix = os.path.normpath(root_path) + os.sep
        normalised = os.path.normpath(path)
        if not normalised.startswith(prefix):
            return None
        key = normalised[len(prefix):].replace(os.sep, "/")
        if not self._clean_rel(key):
            return None
        identity = {}
        for field in _IDENTITY_FIELDS:
            value = entry.get(field)
            if not _is_int(value):
                return None
            identity[field] = value
        if identity["size"] < 0 or identity["ino"] <= 0:
            return None
        return key, identity

    @staticmethod
    def _describe_entry(entry) -> str:
        """Sanitized path of a reported entry for a log line."""
        path = entry.get("path") if isinstance(entry, dict) else None
        return sanitize_log_value(path) if isinstance(path, str) else "an unnamed file"

    def add_extracted(self, name: str, outputs, sources=None, record_id=None,
                      sources_complete=False) -> int:
        """
        Record extraction outputs made from owned, unchanged input files.

        outputs and sources are lists of {"path", "size", "mtime_ns", "ino",
        "dev"}; sources is every file the extractor found in the item's folder
        before it read each archive (companion volumes included), with the
        path alone for one it could not identify; sources_complete is True
        only when it could list them all; record_id is the record generation
        the extraction was submitted under. Results for an incomplete record
        are kept and applied by mark_complete. Never raises on malformed input
        and never creates a record (D-03, D-06).

        :return: The number of outputs recorded now; 0 when refused or kept
        """
        if not isinstance(outputs, list) or not self._safe_name(name):
            return 0
        record = self._persist.ownership_get(name)
        if record is None or not record["is_dir"]:
            return 0
        if not isinstance(record_id, str) or record_id != record["id"]:
            return 0
        if not isinstance(sources, list) or not sources:
            return 0
        sname = sanitize_log_value(name)
        if sources_complete is not True:
            self._log_changed(
                name, "extract",
                "Extraction outputs of '{}' not recorded as owned: the extractor could not list every file "
                "in the folder".format(sname),
                level="warning")
            return 0
        root_path = self._root_path(name)
        if root_path is None:
            return 0
        normalised_outputs = {}
        for entry in outputs:
            item = self._normalise_entry(root_path, entry)
            if item is not None:
                normalised_outputs[item[0]] = item[1]
        normalised_sources = []
        for entry in sources:
            item = self._normalise_entry(root_path, entry)
            if item is None:
                # A file the extractor found but could not identify, or one
                # outside the item's folder, is never trusted.
                self._log_changed(
                    name, "extract",
                    "Extraction outputs of '{}' not recorded as owned: '{}' was in the folder when it was "
                    "extracted and could not be identified as a file SeedSyncarr transferred".format(
                        sname, self._describe_entry(entry)),
                    level="warning")
                return 0
            normalised_sources.append(item)
        if not normalised_outputs:
            return 0
        if not record["complete"]:
            self._keep_pending(name, record_id, normalised_outputs, normalised_sources)
            return 0
        return self._record_extracted(name, record, normalised_outputs, normalised_sources)

    def _keep_pending(self, name: str, record_id: str, outputs: dict, sources: list) -> None:
        """Keep a result for an incomplete record, applying the three bounds first."""
        dropped = []
        with self._lock:
            existing = self._pending_extractions.get(name)
            if existing is not None and existing[0] == record_id:
                merged_outputs = dict(existing[1])
                merged_outputs.update(outputs)
                merged_sources = existing[2] + list(sources)
            else:
                merged_outputs = dict(outputs)
                merged_sources = list(sources)
            if (len(merged_outputs) > _PENDING_EXTRACTION_MAX_PER_ROOT
                    or len(merged_sources) > _PENDING_EXTRACTION_MAX_PER_ROOT):
                self._pending_extractions.pop(name, None)
                dropped.append(name)
            else:
                self._pending_extractions[name] = (record_id, merged_outputs, merged_sources)
                self._pending_extractions.move_to_end(name)
                while len(self._pending_extractions) > _PENDING_EXTRACTION_MAX_ROOTS:
                    dropped.append(self._pending_extractions.popitem(last=False)[0])
                total = sum(len(e[1]) + len(e[2]) for e in self._pending_extractions.values())
                while total > _PENDING_EXTRACTION_MAX_ENTRIES and self._pending_extractions:
                    victim, entry = self._pending_extractions.popitem(last=False)
                    total -= len(entry[1]) + len(entry[2])
                    dropped.append(victim)
        for victim in dropped:
            self.logger.warning(
                "Extraction outputs of '{}' not recorded as owned: too many results waiting for the transfer "
                "to be verified".format(sanitize_log_value(victim)))

    def _record_extracted(self, name: str, record: dict, outputs: dict, sources: list) -> int:
        """
        Record extraction outputs on a complete record.

        Every reported source occurrence must be a file of the record with an
        unchanged identity (a transferred file or an earlier recorded output),
        or one of this result's outputs with the same size, mtime_ns and
        inode. The sources are every file that was in the folder before each
        archive was read, not only the archives the task lists, because the
        extractor also reads companion volumes (.r00, .r01, ...) that the task
        list leaves out; checking the reported sources instead of the folder
        as it is now is what catches a foreign volume that was consumed and
        then removed before the result arrived.
        """
        files = record["files"]
        extracted = record["extracted"]
        for key, identity in sources:
            if key in files and self._identity_matches(files[key], identity, self._run_id):
                continue
            if key in extracted and self._identity_matches(extracted[key], identity, self._run_id):
                continue
            output = outputs.get(key)
            if output is not None and all(output[f] == identity[f] for f in ("size", "mtime_ns", "ino")):
                continue
            self._log_changed(
                name, "extract",
                "Extraction outputs of '{}' not recorded as owned: '{}' was in the folder when it was "
                "extracted and is not a file SeedSyncarr transferred, or changed since the transfer".format(
                    sanitize_log_value(name), sanitize_log_value(key)),
                level="warning")
            return 0
        # The extractor reads every archive volume in the folder, including
        # ones it does not list as a source, so outputs are trusted only when
        # the whole folder is owned now (D-03): every file on disk must be a
        # recorded, unchanged file or one of these outputs as reported. A
        # refusal leaves the outputs unowned, which keeps the folder from
        # being pruned.
        status, entries = self._scan_disk(name, True)
        if status != "ok":
            self._log_changed(
                name, "extract",
                "Extraction outputs of '{}' not recorded as owned: the folder could not be checked".format(
                    sanitize_log_value(name)),
                level="warning")
            return 0
        on_disk = {}
        for key, identity in sorted(entries.items()):
            if identity is not None:
                if key in files and self._identity_matches(files[key], identity, self._run_id):
                    continue
                if key in extracted and self._identity_matches(extracted[key], identity, self._run_id):
                    continue
                output = outputs.get(key)
                if output is not None and all(output[f] == identity[f] for f in ("size", "mtime_ns", "ino")):
                    on_disk[key] = output
                    continue
            self._log_changed(
                name, "extract",
                "Extraction outputs of '{}' not recorded as owned: the folder holds '{}', which SeedSyncarr "
                "did not transfer or extract".format(sanitize_log_value(name), sanitize_log_value(key)),
                level="warning")
            return 0
        # A reported output no longer on disk (already moved by an import) is
        # left out. The extractor is a child of this process and results
        # never cross a restart, so its identities belong to this run.
        stored = {key: dict(identity, run=self._run_id) for key, identity in on_disk.items()}
        if not stored:
            return 0
        if not self._persist.ownership_add_extracted(name, stored):
            self._log_changed(
                name, "extract",
                "Extraction outputs of '{}' not recorded as owned: too many files".format(
                    sanitize_log_value(name)),
                level="warning")
            return 0
        return len(stored)

    def _pending_extraction_id(self, name: str) -> Optional[str]:
        """
        Record id of the extraction results kept for name and not yet applied, or None.

        Reads under the class lock and holds it for nothing else; safe to
        call from the auto-delete Timer thread.
        """
        with self._lock:
            entry = self._pending_extractions.get(name)
            return entry[0] if entry is not None else None

    # Prune eligibility

    def record_reason(self, name: str) -> Optional[str]:
        """
        None when name has an ownership record with delete authority, else REASON_NO_RECORD.

        No disk access; safe to call under the Controller model lock. Every
        pre-upgrade item gets REASON_NO_RECORD too, whatever the legacy lists
        say (D-12). An unverified notice is a record without delete authority
        (D-51): it answers like a name with no record at all.
        """
        phase = self._persist.ownership_phase(name)
        if phase is None or phase == "unverified":
            return REASON_NO_RECORD
        return None

    def _scan_disk(self, name: str, is_dir: bool) -> Tuple[str, Dict[str, Optional[dict]]]:
        """
        Every file found on disk under name, with its identity.

        :return: (status, entries); status is one of "ok", "missing",
                 "unreadable", "too_many", "replaced". With "ok", entries
                 maps each rel path ("/" separators; the root name for a file
                 record) to its identity, or to None for an entry that is not
                 a regular file (symlink, symlinked directory, special file).
        """
        root = self._root_path(name)
        if root is None:
            return "unreadable", {}
        try:
            if not self._lexists(root):
                return "missing", {}
            if not is_dir:
                identity = self._stat_identity(root)
                if identity is None:
                    return "replaced", {}
                return "ok", {name: identity}
            st = os.lstat(root)
            if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
                return "replaced", {}
            errors = []
            entries: Dict[str, Optional[dict]] = {}
            visited = 0
            # Symlinked directories show up in dirnames and are not descended
            # into; they are still recorded, as entries that are never owned.
            for dirpath, dirnames, filenames in os.walk(root, followlinks=False, onerror=errors.append):
                rel_dir = os.path.relpath(dirpath, root)
                prefix = "" if rel_dir == os.curdir else rel_dir.replace(os.sep, "/") + "/"
                # The limit is read at call time so a patch of the module
                # attribute applies; it is checked before each stat call.
                visited += 1
                if visited > _AUTO_DELETE_BFS_NODE_LIMIT:
                    return "too_many", {}
                for dirname in dirnames:
                    if os.path.islink(os.path.join(dirpath, dirname)):
                        visited += 1
                        if visited > _AUTO_DELETE_BFS_NODE_LIMIT:
                            return "too_many", {}
                        entries[prefix + dirname] = None
                for filename in filenames:
                    visited += 1
                    if visited > _AUTO_DELETE_BFS_NODE_LIMIT:
                        return "too_many", {}
                    entries[prefix + filename] = self._stat_identity(os.path.join(dirpath, filename))
            if errors:
                return "unreadable", {}
            return "ok", entries
        except (OSError, ValueError) as e:
            self.logger.warning("Could not read the local copy of '{}' ({})".format(
                sanitize_log_value(name), type(e).__name__))
            return "unreadable", {}

    @staticmethod
    def _listing(paths) -> str:
        """Sorted, sanitized paths, the first five joined, with a "(+N more)" suffix."""
        ordered = sorted(paths)
        text = ", ".join(sanitize_log_value(path) for path in ordered[:5])
        if len(ordered) > 5:
            text += " (+{} more)".format(len(ordered) - 5)
        return text

    def content_reason(self, name: str) -> Optional[str]:
        """
        None when every file on disk under name is owned and unchanged, else the reason it is not.

        Reads the disk. Never mutates the record, never deletes, never raises.
        Fails closed (D-21): None is returned only after every file on disk
        was positively matched; any unexpected error is REASON_UNREADABLE.
        """
        try:
            # The kept extraction entry is read before the record, never
            # after. mark_complete marks the record complete first and applies
            # the extraction outputs kept for it second, with no model lock
            # held, so this can run on the auto-delete Timer thread between
            # the two: the record is complete and the extracted files on disk
            # are not on it yet, which the disk check below would report as
            # unowned content, a final answer. While the kept entry for this
            # record is there, the transfer is not verified as far as pruning
            # is concerned and the answer is the retriable one. An entry gone
            # at this read was applied before the record is read, so the
            # record read next carries its outputs; reading the record first
            # could pair a record without the outputs with an entry removed
            # in between. An entry cannot first appear after this read for an
            # extraction the Timer got past, because the extraction request
            # stays open, and the Timer defers, until add_extracted has stored
            # or kept the result. An entry under another record id belongs to
            # an earlier transfer and is ignored.
            pending_id = self._pending_extraction_id(name)
            record = self._persist.ownership_get(name)
            if record is None:
                return REASON_NO_RECORD
            if not record["complete"]:
                return REASON_INCOMPLETE
            if pending_id is not None and pending_id == record["id"]:
                return REASON_INCOMPLETE
            status, entries = self._scan_disk(name, record["is_dir"])
            if status != "ok":
                return {
                    "missing": REASON_LOCAL_MISSING,
                    "unreadable": REASON_UNREADABLE,
                    "too_many": REASON_TOO_MANY,
                    "replaced": REASON_REPLACED,
                }.get(status, REASON_UNREADABLE)
            files = record["files"]
            extracted = record["extracted"]
            unowned = []
            changed = []
            # Recorded paths that are no longer on disk (moved by an import)
            # are not looked at: only what would be deleted must be owned.
            for rel, identity in entries.items():
                recorded = [store[rel] for store in (files, extracted) if rel in store]
                if identity is None or not recorded:
                    unowned.append(rel)
                elif not any(self._identity_matches(r, identity, self._run_id) for r in recorded):
                    changed.append(rel)
            if unowned:
                return REASON_UNOWNED_PREFIX + self._listing(unowned)
            if changed:
                return REASON_CHANGED_PREFIX + self._listing(changed)
            return None
        except Exception as e:
            self.logger.warning("Ownership check of '{}' failed ({}); it is not eligible for pruning".format(
                sanitize_log_value(name), type(e).__name__))
            return REASON_UNREADABLE

    def log_skip(self, name: str, reason: str) -> None:
        """
        Log a skipped prune: INFO on a first or changed reason, DEBUG on a repeat (D-11).

        reason is one of this module's reasons; any paths in it were
        sanitized by content_reason.
        """
        self._log_changed(name, "skip", "Auto-delete skipped for '{}': {}; local copy left in place".format(
            sanitize_log_value(name), reason))

    # Retirement

    def retire(self, name: str, cause: str) -> bool:
        """Remove name's record and its in-memory state; log the cause. Returns the removal result."""
        record_id = self._persist.ownership_id(name)
        removed = self._persist.ownership_remove(name)
        if removed:
            with self._lock:
                self._forget_locked(name, record_id)
            self.logger.info("Ownership record for '{}' retired: {}".format(sanitize_log_value(name), cause))
        return removed

    def _local_folder_present(self) -> bool:
        """True when the configured downloads folder is a directory."""
        local_path = self._local_path()
        return local_path is not None and os.path.isdir(local_path)

    def _leftover_beside_final(self, name: str) -> Optional[str]:
        """
        The first lftp leftover path found next to name's final file, or None.

        None as well when the final name is absent and when anything cannot
        be probed (a probe error is never evidence; logged at DEBUG).
        """
        path = self._root_path(name)
        if path is None:
            return None
        try:
            if not self._lexists(path):
                return None
            return next((p for p in self._file_leftover_paths(path) if self._lexists(p)), None)
        except (OSError, ValueError) as e:
            self.logger.debug("Leftover check of '{}' failed: {}".format(
                sanitize_log_value(name), type(e).__name__))
            return None

    def reconcile(self,
                  present: Mapping[str, Optional[int]],
                  remote_scan_ok: bool,
                  local_scan_ok: bool,
                  local_listing_nonempty: bool,
                  in_flight: Optional[Set[str]],
                  now: float,
                  absence_threshold: float,
                  busy: Optional[Collection[str]] = None,
                  fresh_published: Optional[Collection[str]] = None) -> List[Tuple[str, str]]:
        """
        Revoke and retire records whose files are gone or were never written;
        a folder that holds no bytes counts as never written.

        Step 1b also gives up an incomplete single-file claim whose final file
        sits next to an lftp leftover on two consecutive checks while lftp has
        no job for it.

        Records with a staging phase follow their own rules and never the
        downloads-folder rules above:
        - transferring: kept through any number of idle checks while its
          staging folder holds anything, held or not, whether or not the
          seedbox copy is still there. A staging folder that is absent or
          empty, or whose release folder holds no file at all (such a release
          can never be published), on _ABANDONED_STRIKES consecutive checks
          (lftp status known
          and no job for the name, the local scan successful, the name's root
          reservation not held) ends the record: with something at the
          destination it becomes an unverified notice, otherwise the empty
          staging folder is removed and the record retired as abandoned.
        - publishing: untouched here (resolved by the publisher).
        - unverified: retired once its copy is absent from the downloads
          folder on _ABANDONED_STRIKES consecutive checks with a successful
          local scan; no file is touched.
        - published: the existing steps, except that a name in
          fresh_published is exempt from steps 2 and 4.

        :param present: every root name in the model to its local_size, None
                        when it has no local copy
        :param in_flight: root names lftp has a job for or that are
                          submitted-unobserved; None when lftp status was
                          unavailable this cycle
        :param busy: root names whose root reservation is held right now
        :param fresh_published: names of records published in this run for
                                which no downloads-folder scan that started
                                after the publication has been fed yet
        :return: The (name, cause) pairs retired or turned into a notice;
                 the caller saves when it is not empty
        """
        states = self._persist.ownership_states()
        ids = {name: self._persist.ownership_id(name) for name in states}
        live_ids = {record_id for record_id in ids.values() if record_id is not None}
        with self._lock:
            self._absence_run &= live_ids
            previous_strikes = dict(self._void_strikes)
        strikes: Dict[str, int] = {}
        local_folder_ok = local_scan_ok and self._local_folder_present()
        retired: List[Tuple[str, str]] = []

        busy_names = frozenset(busy or ())
        fresh_names = frozenset(fresh_published or ())

        for name, complete in states.items():
            record_id = ids.get(name)
            if record_id is None:
                continue
            in_present = name in present
            local_size = present.get(name) if in_present else None

            # Records with staged data, a pending publication or an
            # unverified notice are never judged by the downloads folder:
            # their bytes live in staging, so an empty or absent destination
            # and a seedbox copy that is gone say nothing about them (RESEARCH
            # Pitfalls 1 and 2). Steps 1, 1b, 2 and 4 do not apply to them.
            phase = self._persist.ownership_phase(name)
            if phase == "transferring":
                outcome = self._staged_idle_check(name, record_id, in_flight, busy_names, local_folder_ok,
                                                  previous_strikes, strikes)
                if outcome is not None:
                    retired.append((name, outcome))
                continue
            if phase == "unverified":
                outcome = self._unverified_check(name, record_id, local_folder_ok, previous_strikes, strikes)
                if outcome is not None:
                    retired.append((name, outcome))
                continue
            if phase == "publishing":
                continue
            if phase == "published" and name in fresh_names:
                # Until a downloads scan that started after the publication has
                # been fed, a missing local size is not evidence that the
                # published copy is gone: with another item in the downloads
                # folder, step 2 would retire the record of a release in the
                # very cycle it was published (PRUNE-07). The caller decides
                # when the exemption ends; this method keeps no clock for it.
                self._clear_absence(name, record_id)
                continue

            record = self._persist.ownership_get(name) if not complete else None
            idle = (record is not None and in_flight is not None and name not in in_flight
                    and local_folder_ok)

            # 1. Abandoned claim (D-20). This is what stops a copy placed by
            # hand after a stop at zero bytes, a failed lftp job or a queue
            # lost in a restart from being marked complete later. Two
            # consecutive checks are required so that one status listing that
            # misses a just-submitted job cannot void a live claim. Voiding
            # only removes delete permission; a later queue into the empty
            # destination makes a fresh claim (D-16).
            # The local scanner reports a leftover temp file under the final
            # name with the temp file's size, and a folder with the sum of
            # what is inside it, so an empty leftover, an empty folder, and a
            # folder holding only empty sub-folders or empty leftovers all
            # show as a local copy of size 0; size 0 can also mean "status
            # file says nothing done" or a folder holding 0-byte files. The
            # model's size only decides whether the disk is looked at, and the
            # disk probe below remains the authority: anything with bytes
            # keeps the claim so that a resume stays owned. A folder too large
            # or too deep to check to the end, in which only empty things were
            # seen, is given up as well, because a claim kept on such a folder
            # could later be completed over files someone copied in.
            if idle and (local_size is None or local_size == 0):
                if self._destination_is_empty(name, record["is_dir"], exhausted_is_empty=True):
                    count = previous_strikes.get(record_id, 0) + 1
                    if count >= _ABANDONED_STRIKES:
                        if self.retire(name, _CAUSE_ABANDONED):
                            retired.append((name, _CAUSE_ABANDONED))
                        continue
                    strikes[record_id] = count

            # 1b. Leftover next to the final file (owner decision 2026-11-30).
            # lftp removes its status file and renames its temp file to the
            # final name inside the job, so a leftover next to a final file
            # while lftp has no job for the item means the final file did not
            # come from that rename. SeedSyncarr cannot tell its own file from
            # a hand-placed one then, and gives up the claim. Two consecutive
            # checks with lftp status are required so that neither lftp's own
            # finish nor a resume can be caught in between. A stale leftover
            # next to a genuine download costs the pruning of that one file
            # (accepted). Step 1 needs the final name absent, so the two steps
            # never both count a strike in one check.
            if idle and not record["is_dir"]:
                leftover = self._leftover_beside_final(name)
                if leftover is not None:
                    count = previous_strikes.get(record_id, 0) + 1
                    if count >= _ABANDONED_STRIKES:
                        self.logger.warning(
                            "'{}' has a leftover lftp file '{}' next to it and lftp is not transferring it. "
                            "SeedSyncarr no longer treats this file as its own transfer and will not prune it; "
                            "it is left for you to clean up.".format(
                                sanitize_log_value(name), sanitize_log_value(os.path.basename(leftover))))
                        if self.retire(name, _CAUSE_LEFTOVER):
                            retired.append((name, _CAUSE_LEFTOVER))
                        continue
                    strikes[record_id] = count

            # 2. Local copy gone (D-18), even though the seedbox copy may
            # remain. D-21: an empty successful local listing is what an
            # unmounted or unavailable downloads folder looks like, so it
            # never revokes a completed record at once; such a record stays
            # until step 4 retires it, which needs the item gone from both
            # sides, so there is no fixed time limit while the seedbox copy
            # remains. That is acceptable only because the identity check
            # (D-19) fails closed for any later same-named file.
            if complete and local_scan_ok and local_listing_nonempty and local_size is None:
                if self.retire(name, _CAUSE_LOCAL_GONE):
                    retired.append((name, _CAUSE_LOCAL_GONE))
                continue

            # 3. Still in the model: not absent.
            if in_present:
                self._clear_absence(name, record_id)
                continue

            # 4. Absent from the model. The threshold measures an unbroken run
            # of successful absence observations inside one process run. A
            # failed or missing scan on either side is not evidence of
            # absence, and the time it lasts must not count (D-14): keeping
            # the old timestamp across failures would retire a record on the
            # first good scan after hours of failed ones. Starting again only
            # makes a record linger, which the identity check (D-19) and the
            # record cap (D-15) cover. An empty listing is accepted here:
            # sustained absence on both sides with both scans succeeding is
            # the existing rule's protection against flaps.
            if not remote_scan_ok or not local_scan_ok:
                self._clear_absence(name, record_id)
                continue
            record = self._persist.ownership_get(name)
            if record is None:
                continue
            absent_since = record["absent_since"]
            with self._lock:
                counting = record_id in self._absence_run
            if absent_since is None or not counting:
                self._persist.ownership_set_absent_since(name, now)
                with self._lock:
                    self._absence_run.add(record_id)
            elif now - absent_since > absence_threshold:
                if self.retire(name, _CAUSE_ABSENT):
                    retired.append((name, _CAUSE_ABSENT))

        with self._lock:
            self._void_strikes = strikes
        return retired

    def _destination_present(self, name: str) -> bool:
        """True when anything is at name in the downloads folder; an error or an unusable name counts as present."""
        path = self._root_path(name)
        if path is None:
            return True
        try:
            return self._lexists(path)
        except (OSError, ValueError) as e:
            self.logger.debug("Destination check of '{}' failed: {}".format(
                sanitize_log_value(name), type(e).__name__))
            return True

    def _staged_idle_check(self, name: str, record_id: str, in_flight: Optional[Set[str]], busy: Collection[str],
                           local_folder_ok: bool, previous_strikes: Dict[str, int],
                           strikes: Dict[str, int]) -> Optional[str]:
        """
        The idle rule of a transferring record: the cause when it ended the record, else None.

        A name whose root reservation is held does not count and resets its
        strikes: a staged delete under way during a collision empties the
        staging folder while a destination exists, and the reservation holder
        finishes or fails that delete; this rule must not race it.
        """
        if in_flight is None or name in in_flight or name in busy or not local_folder_ok:
            return None
        if not self.staging_is_vacant(name) and not self.staged_release_has_no_files(name):
            return None
        count = previous_strikes.get(record_id, 0) + 1
        if count < _ABANDONED_STRIKES:
            strikes[record_id] = count
            return None
        if self._destination_present(name):
            if self.mark_unverified(name):
                return _CAUSE_STAGING_VACANT_UNVERIFIED
            return None
        self.remove_vacant_staging_dir(name)
        if self.retire(name, _CAUSE_ABANDONED):
            return _CAUSE_ABANDONED
        return None

    def _unverified_check(self, name: str, record_id: str, local_folder_ok: bool,
                          previous_strikes: Dict[str, int], strikes: Dict[str, int]) -> Optional[str]:
        """Retire an unverified notice whose copy is gone from the downloads folder; touches no file."""
        if not local_folder_ok or self._destination_present(name):
            return None
        count = previous_strikes.get(record_id, 0) + 1
        if count < _ABANDONED_STRIKES:
            strikes[record_id] = count
            return None
        if self.retire(name, _CAUSE_UNVERIFIED_GONE):
            return _CAUSE_UNVERIFIED_GONE
        return None

    def _clear_absence(self, name: str, record_id: str) -> None:
        """Clear absent_since for name and stop its absence count."""
        self._persist.ownership_set_absent_since(name, None)
        with self._lock:
            self._absence_run.discard(record_id)

    def void_abandoned_at_startup(self) -> List[str]:
        """
        Void every incomplete record without a staging phase whose destination is empty on disk.

        lftp runs as a child of this process and starts with an empty queue,
        so at startup no transfer is in flight; an incomplete record with
        nothing on disk is therefore a claim whose transfer never wrote
        anything, including a claim whose withdrawal could not be saved before
        a crash. An empty leftover temp file counts as nothing written. A
        release folder holding only empty sub-folders and empty leftover files
        counts as nothing written, and so does one too large or too deep to
        check to the end in which only such things were seen. The Controller
        calls this once, before any command. A missing downloads folder is not
        evidence of anything, so nothing is voided then.

        :return: The names voided
        """
        if not self._local_folder_present():
            return []
        voided = []
        for name, complete in self._persist.ownership_states().items():
            # Records with a staging phase are judged by
            # StagedPublisher.recover_at_startup, never by what is or is not
            # in the downloads folder.
            if self._persist.ownership_phase(name) != "legacy":
                continue
            if complete:
                continue
            record = self._persist.ownership_get(name)
            if record is None or not self._destination_is_empty(name, record["is_dir"], exhausted_is_empty=True):
                continue
            if self.retire(name, _CAUSE_ABANDONED_STARTUP):
                voided.append(name)
        return voided
