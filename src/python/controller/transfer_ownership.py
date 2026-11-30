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
import os
import stat
import threading
import time
import uuid
from typing import Dict, List, Mapping, Optional, Set, Tuple

from common import sanitize_log_value, Constants
from .auto_delete_manager import _AUTO_DELETE_BFS_NODE_LIMIT
from .controller_persist import ControllerPersist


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


class ClaimResult(enum.Enum):
    """Outcome of a transfer-start claim."""
    FRESH = "fresh"
    RESUMED = "resumed"
    UNOWNED = "unowned"


class TransferOwnership:
    """
    Single writer of transfer ownership records.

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
    """

    def __init__(self, context, persist, logger, persist_callback=None):
        # Single-underscore storage for injected collaborators, as in
        # AutoDeleteManager; the caller's logger is used directly so log
        # assertions on the controller's logger see these lines.
        self._context = context
        self._persist = persist
        self._persist_callback = persist_callback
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
        Claim ownership of a transfer that is about to start.

        Called by the controller thread inside the root reservation. Writes
        the record to the persist store only; the caller saves the state file
        with persist_now(). Never calls the persist callback.
        """
        if not self._safe_name(name):
            self.logger.debug("Ownership claim refused for an unsafe root name")
            return ClaimResult.UNOWNED
        # The same probe decides voiding, so a transfer queued again after its
        # claim was voided over an empty folder makes a fresh claim; a folder
        # that could not be checked to the end never gets one. Pruning later
        # still requires every file in the folder to be in the record, so an
        # empty leftover that is still there blocks it.
        if self._destination_is_empty(name, is_dir):
            if self._persist_callback is None:
                # A record that can never reach the state file must not exist
                # in memory either (D-01).
                old_id = self._persist.ownership_id(name)
                self._persist.ownership_remove(name)
                with self._lock:
                    self._forget_locked(name, old_id, keep_logs=True)
                self._log_changed(
                    name, "claim",
                    "Ownership of '{}' not recorded: no state-file writer is configured; it will not be "
                    "pruned automatically".format(sanitize_log_value(name)),
                    level="warning")
                return ClaimResult.UNOWNED
            # The cutoff for import events is the moment the claim was
            # created; reading the clock later, after the save and the lftp
            # submission, would make a legitimate import that arrives during
            # the submission look older than the claim.
            claimed_mono = time.monotonic()
            record = {
                "id": uuid.uuid4().hex,
                "claimed_at": time.time(),
                "is_dir": bool(is_dir),
                "complete": False,
                "files": {},
                "extracted": {},
                "absent_since": None,
            }
            old_id = self._persist.ownership_id(name)
            self._persist.ownership_put(name, record)
            with self._lock:
                self._forget_locked(name, old_id)
                self._fresh_claims[name] = claimed_mono
            self.logger.debug("Ownership of '{}' claimed for a new transfer".format(sanitize_log_value(name)))
            return ClaimResult.FRESH
        if self._persist.ownership_id(name) is not None:
            with self._lock:
                self._fresh_claims.pop(name, None)
            return ClaimResult.RESUMED
        with self._lock:
            self._fresh_claims.pop(name, None)
        self._log_changed(
            name, "claim",
            "Transfer of '{}' continues content that has no SeedSyncarr ownership record; it will not be "
            "pruned automatically".format(sanitize_log_value(name)))
        return ClaimResult.UNOWNED

    def rollback_claim(self, name: str) -> bool:
        """
        Withdraw the latest claim for name if it was FRESH and is still incomplete.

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
        self.logger.warning(
            "Ownership of '{}' withdrawn: the transfer could not be queued".format(sanitize_log_value(name)))
        return True

    def pop_fresh_claims(self) -> Dict[str, float]:
        """Names claimed FRESH since the last call, each with its claim time; clears them."""
        with self._lock:
            claims = dict(self._fresh_claims)
            self._fresh_claims.clear()
        return claims

    def persist_now(self) -> bool:
        """
        Save the state file now through the persist callback.

        Must be called with no ownership lock held. Returns True only when the
        callback returned without raising; False when it raised or when no
        callback was given. Never raises. A failure is logged here with the
        exception type and its sanitized message (server-side detail); the
        caller gets only the bool and writes any user-facing text itself.
        """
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
        None when name has an ownership record, else REASON_NO_RECORD.

        No disk access; safe to call under the Controller model lock. Every
        pre-upgrade item gets REASON_NO_RECORD too, whatever the legacy lists
        say (D-12).
        """
        return REASON_NO_RECORD if self._persist.ownership_get(name) is None else None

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
                  absence_threshold: float) -> List[Tuple[str, str]]:
        """
        Revoke and retire records whose files are gone or were never written;
        a folder that holds no bytes counts as never written.

        Step 1b also gives up an incomplete single-file claim whose final file
        sits next to an lftp leftover on two consecutive checks while lftp has
        no job for it.

        :param present: every root name in the model to its local_size, None
                        when it has no local copy
        :param in_flight: root names lftp has a job for or that are
                          submitted-unobserved; None when lftp status was
                          unavailable this cycle
        :return: The (name, cause) pairs retired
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

        for name, complete in states.items():
            record_id = ids.get(name)
            if record_id is None:
                continue
            in_present = name in present
            local_size = present.get(name) if in_present else None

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

    def _clear_absence(self, name: str, record_id: str) -> None:
        """Clear absent_since for name and stop its absence count."""
        self._persist.ownership_set_absent_since(name, None)
        with self._lock:
            self._absence_run.discard(record_id)

    def void_abandoned_at_startup(self) -> List[str]:
        """
        Void every incomplete record whose destination is empty on disk.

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
            if complete:
                continue
            record = self._persist.ownership_get(name)
            if record is None or not self._destination_is_empty(name, record["is_dir"], exhausted_is_empty=True):
                continue
            if self.retire(name, _CAUSE_ABANDONED_STARTUP):
                voided.append(name)
        return voided
