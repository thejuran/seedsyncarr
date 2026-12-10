"""
Publication primitives for transfers written into private staging folders.

A transfer is written into its own folder below the staging root
(Constants.TRANSFER_STAGING_DIR_NAME inside the downloads folder) and, once
finished and checked, published into the downloads folder with one move that
can never replace anything. This module holds the building blocks:

- no_replace_rename: the only move publication uses. It asks the kernel for a
  move that fails with EEXIST when anything exists at the destination (glibc
  renameat2 with RENAME_NOREPLACE, macOS renameatx_np with RENAME_EXCL). There
  is no fallback: without one of them the move raises ENOSYS. Nothing here
  copies, overwrites or merges.
- probe_no_replace: a startup check that the no-replace move works in the
  downloads folder's filesystem.
- classify_rename_error: maps a move error to one of three fixed reason codes;
  errno values and paths stay in the server log.
- open_downloads_dir / open_staging_root / open_record_dir: a chain of
  directory descriptors from the configured downloads folder to one
  transfer's staging folder. Every link of the chain below the downloads
  folder is opened without following symbolic links, relative to its parent's
  descriptor, and checked on the opened descriptor (a real directory, owned
  by the app user, mode 0700), so replacing a folder with a link after it was
  opened cannot redirect a later open, move or capture.
- capture_staged_tree: the identity of every regular file of a staged
  release, read through descriptors opened without following links, refusing
  anything that is not plain release content.
- StagedPublisher: the one place that moves a finished, checked release from
  its staging folder into the downloads folder and makes its ownership
  durable as part of that move.
"""

import ctypes
import errno
import logging
import os
import shutil
import stat
import sys
import time
import uuid
from typing import Dict, List, NamedTuple, Optional, Set

from common import Constants, sanitize_log_value

_logger = logging.getLogger(Constants.SERVICE_NAME).getChild("StagedPublish")

_RENAME_NOREPLACE = 1      # linux/fs.h
_RENAME_EXCL = 0x00000004  # macOS sys/stdio.h

_PGET_STATUS_SUFFIX = ".lftp-pget-status"
_HEX_DIGITS = frozenset("0123456789abcdef")
_RECORD_ID_LENGTH = 32
_PRIVATE_MODE = 0o700
_DIR_NOFOLLOW = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
# Deepest folder nesting the staged-tree capture descends into; a deeper tree
# is refused like one with too many entries (one descriptor is open per level).
_CAPTURE_MAX_DEPTH = 32

REASON_COLLISION = "collision"
REASON_SAFE_PUBLISH_UNAVAILABLE = "safe_publish_unavailable"
REASON_PUBLISH_FAILED = "publish_failed"


def _bind():
    """The libc no-replace move for this platform and its flag, or (None, 0)."""
    try:
        libc = ctypes.CDLL(None, use_errno=True)
    except OSError:
        return None, 0
    if sys.platform.startswith("linux") and hasattr(libc, "renameat2"):
        fn, flag = libc.renameat2, _RENAME_NOREPLACE
    elif sys.platform == "darwin" and hasattr(libc, "renameatx_np"):
        fn, flag = libc.renameatx_np, _RENAME_EXCL
    else:
        return None, 0
    fn.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    fn.restype = ctypes.c_int
    return fn, flag


_fn, _flag = _bind()


def _check_component(name: str) -> bytes:
    """name encoded for the kernel; it must be a single path component."""
    if not isinstance(name, str) or name in ("", ".", "..") or "/" in name or "\0" in name:
        raise ValueError("expected a single path component")
    return os.fsencode(name)


def no_replace_rename(src_dir_fd: int, src_name: str, dst_dir_fd: int, dst_name: str) -> None:
    """
    Move src_name (relative to src_dir_fd) to dst_name (relative to dst_dir_fd)
    only when nothing at all exists at the destination.

    Raises OSError with the kernel's errno: EEXIST (or ENOTEMPTY) when the
    destination exists in any form, a dangling symbolic link and an empty
    folder included; ENOSYS when the platform has no no-replace move. On any
    error both sides are left as they were. There is no fallback.
    """
    src = _check_component(src_name)
    dst = _check_component(dst_name)
    fn = _fn
    if fn is None:
        raise OSError(errno.ENOSYS, os.strerror(errno.ENOSYS))
    if fn(src_dir_fd, src, dst_dir_fd, dst, _flag) != 0:
        err = ctypes.get_errno()
        raise OSError(err, os.strerror(err))


def fsync_dir_fd(fd: int) -> None:
    """Flush a directory's entries to disk (the caller owns fd)."""
    os.fsync(fd)


def classify_rename_error(err: OSError) -> str:
    """
    The fixed reason code for a failed move.

    EEXIST/ENOTEMPTY: something is already at the destination. EINVAL/ENOSYS/
    EPERM: the filesystem cannot do a no-replace move. Everything else, EXDEV
    included, is a plain failure; nothing is ever copied instead.
    """
    code = err.errno
    if code in (errno.EEXIST, errno.ENOTEMPTY):
        return REASON_COLLISION
    if code in (errno.EINVAL, errno.ENOSYS, errno.EPERM):
        return REASON_SAFE_PUBLISH_UNAVAILABLE
    return REASON_PUBLISH_FAILED


def is_record_id(value) -> bool:
    """True for a str of exactly 32 lower-case hex digits (a uuid4 hex)."""
    return (isinstance(value, str) and len(value) == _RECORD_ID_LENGTH
            and all(c in _HEX_DIGITS for c in value))


class StagingTrustError(Exception):
    """
    A staging folder that cannot be trusted or opened.

    problem is one of "missing", "symlink", "wrong_type", "wrong_owner",
    "wrong_mode", "bad_id", "unreadable".
    """

    def __init__(self, problem: str):
        super().__init__(problem)
        self.problem = problem


def _close_quietly(fd: int) -> None:
    """Close fd while an error is already propagating; a close failure must not hide it."""
    try:
        os.close(fd)
    except OSError as e:
        _logger.debug("Closing a folder descriptor after an error failed: {}".format(type(e).__name__))


def _classify_open_failure(name: str, parent_fd: int) -> str:
    try:
        st = os.lstat(name, dir_fd=parent_fd)
    except FileNotFoundError:
        return "missing"
    except (OSError, ValueError):
        return "unreadable"
    if stat.S_ISLNK(st.st_mode):
        return "symlink"
    if not stat.S_ISDIR(st.st_mode):
        return "wrong_type"
    return "unreadable"


def _open_private_dir(parent_fd: int, name: str, create: bool, tighten_existing: bool) -> int:
    """
    Open name relative to parent_fd without following links and check the
    opened descriptor: a directory owned by the app user with mode 0700.

    With create, the folder is made (mode 0700) when absent, and its bits are
    set to 0700 on the descriptor when this call made it, or, with
    tighten_existing, when an existing app-owned folder has other bits.
    """
    created = False
    if create:
        try:
            os.mkdir(name, _PRIVATE_MODE, dir_fd=parent_fd)
            created = True
        except FileExistsError:
            pass
        except (OSError, ValueError):
            problem = _classify_open_failure(name, parent_fd)
            raise StagingTrustError("unreadable" if problem == "missing" else problem) from None
    try:
        fd = os.open(name, _DIR_NOFOLLOW, dir_fd=parent_fd)
    except (OSError, ValueError):
        raise StagingTrustError(_classify_open_failure(name, parent_fd)) from None
    try:
        st = os.fstat(fd)
        if not stat.S_ISDIR(st.st_mode):
            raise StagingTrustError("wrong_type")
        if st.st_uid != os.geteuid():
            raise StagingTrustError("wrong_owner")
        if stat.S_IMODE(st.st_mode) != _PRIVATE_MODE and (created or tighten_existing):
            os.fchmod(fd, _PRIVATE_MODE)
            st = os.fstat(fd)
        if stat.S_IMODE(st.st_mode) != _PRIVATE_MODE:
            raise StagingTrustError("wrong_mode")
    except StagingTrustError:
        _close_quietly(fd)
        raise
    except (OSError, ValueError):
        _close_quietly(fd)
        raise StagingTrustError("unreadable") from None
    except BaseException:
        _close_quietly(fd)
        raise
    return fd


def open_downloads_dir(downloads_dir: str) -> int:
    """
    The trust anchor: a descriptor of the configured downloads folder.

    The configured path is the only place a symbolic link is followed (the
    administrator may point it through one). The caller closes the result.
    """
    try:
        return os.open(downloads_dir, os.O_RDONLY | os.O_DIRECTORY)
    except FileNotFoundError:
        raise StagingTrustError("missing") from None
    except (OSError, ValueError):
        raise StagingTrustError("unreadable") from None


def open_staging_root(downloads_fd: int, create: bool = False,
                      tighten_existing: Optional[bool] = None) -> int:
    """
    A descriptor of the staging root inside the downloads folder.

    With create the root is made when absent. With tighten_existing (by
    default the same as create) an existing app-owned root with other
    permission bits is set to 0700 on the opened descriptor; that changes
    permission bits only and creates nothing. A symbolic link, a
    non-directory and a root of another owner are refused, never adjusted.
    The caller closes the result.
    """
    tighten = create if tighten_existing is None else tighten_existing
    return _open_private_dir(downloads_fd, Constants.TRANSFER_STAGING_DIR_NAME,
                             create=create, tighten_existing=tighten)


def open_record_dir(root_fd: int, record_id: str, create: bool = False) -> int:
    """
    A descriptor of one transfer's staging folder inside the staging root.

    With create the folder is made when absent; an existing folder with other
    bits or another owner is refused, never adjusted. The caller closes the
    result.
    """
    if not is_record_id(record_id):
        raise StagingTrustError("bad_id")
    return _open_private_dir(root_fd, record_id, create=create, tighten_existing=False)


def _read_small(dir_fd: int, name: str) -> bytes:
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=dir_fd)
    try:
        return os.read(fd, 64)
    finally:
        os.close(fd)


def _write_small(dir_fd: int, name: str, data: bytes) -> None:
    fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=dir_fd)
    try:
        os.write(fd, data)
    finally:
        os.close(fd)


def _exists_at(dir_fd: int, name: str) -> bool:
    try:
        os.lstat(name, dir_fd=dir_fd)
    except FileNotFoundError:
        return False
    return True


def probe_no_replace(downloads_dir: str, create_root: bool = True) -> Optional[bool]:
    """
    Whether the no-replace move works in the downloads folder's filesystem.

    Inside a fresh probe folder under the staging root: moving a file onto
    another must fail with EEXIST and leave both, and moving it to a free name
    must succeed. Any other result, and any error, answers False; nothing is
    raised.

    With create_root the staging root is made when absent (mode 0700, by
    descriptor relative to the downloads folder). Without it nothing is
    made: a missing staging root answers None, meaning "not checked: the
    staging root is missing and may not be created now" (D-55). In both
    modes an existing app-owned root with other permission bits is set to
    0700 and used.

    The probe folder is always removed. The staging root is removed only
    when this call created it, never a root that was there before or that
    appeared while the check ran.
    """
    dl_fd = root_fd = probe_fd = None
    probe_name = None
    root_created = False
    try:
        dl_fd = open_downloads_dir(downloads_dir)
        if create_root:
            try:
                os.mkdir(Constants.TRANSFER_STAGING_DIR_NAME, _PRIVATE_MODE, dir_fd=dl_fd)
                root_created = True
            except FileExistsError:
                pass
        try:
            root_fd = open_staging_root(dl_fd, create=False, tighten_existing=True)
        except StagingTrustError as e:
            if not create_root and e.problem == "missing":
                _logger.debug("No-replace move probe not run: the staging root is missing")
                return None
            raise
        probe_name = ".probe-" + uuid.uuid4().hex
        os.mkdir(probe_name, _PRIVATE_MODE, dir_fd=root_fd)
        probe_fd = os.open(probe_name, _DIR_NOFOLLOW, dir_fd=root_fd)
        _write_small(probe_fd, "a", b"a")
        _write_small(probe_fd, "b", b"b")
        try:
            no_replace_rename(probe_fd, "a", probe_fd, "b")
        except OSError as e:
            if e.errno != errno.EEXIST:
                _logger.debug("No-replace move probe: collision gave errno {}".format(e.errno))
                return False
        else:
            _logger.debug("No-replace move probe: a move onto an existing file did not fail")
            return False
        if _read_small(probe_fd, "a") != b"a" or _read_small(probe_fd, "b") != b"b":
            return False
        no_replace_rename(probe_fd, "a", probe_fd, "c")
        if _exists_at(probe_fd, "a") or _read_small(probe_fd, "c") != b"a":
            return False
        return True
    except Exception as e:
        _logger.debug("No-replace move probe failed: {}".format(
            getattr(e, "problem", None) or type(e).__name__))
        return False
    finally:
        if probe_fd is not None:
            _close_quietly(probe_fd)
        if root_fd is not None:
            if probe_name is not None:
                try:
                    shutil.rmtree(probe_name, dir_fd=root_fd, ignore_errors=True)
                except (OSError, NotImplementedError) as e:
                    _logger.debug("Removing the probe folder failed: {}".format(type(e).__name__))
            _close_quietly(root_fd)
        if dl_fd is not None:
            # Only a root this very call made is removed (root_created is set
            # after its own successful mkdir and nowhere else).
            if root_created:
                try:
                    os.rmdir(Constants.TRANSFER_STAGING_DIR_NAME, dir_fd=dl_fd)
                except OSError as e:
                    _logger.debug("Removing the staging root after the probe failed: {}".format(
                        type(e).__name__))
            _close_quietly(dl_fd)


class StagedTree(NamedTuple):
    """
    Result of capture_staged_tree.

    files maps a relative path to {"size", "mtime_ns", "ino", "dev"}: for a
    single-file release the release name, for a folder release paths below
    it joined with "/". problem is None when ok.
    """
    ok: bool
    files: Dict[str, dict]
    problem: Optional[str]


def _is_leftover_name(name: str) -> bool:
    """True for the names lftp gives its temp and segment-status files."""
    for suffix in (Constants.LFTP_TEMP_FILE_SUFFIX, _PGET_STATUS_SUFFIX):
        if name.endswith(suffix) and len(name) > len(suffix):
            return True
    return False


def _identity(st: os.stat_result) -> dict:
    return {"size": st.st_size, "mtime_ns": st.st_mtime_ns, "ino": st.st_ino, "dev": st.st_dev}


def _refused(problem: str) -> StagedTree:
    return StagedTree(False, {}, problem)


def _sibling_problem(staging_dir_fd: int, name: str) -> Optional[str]:
    """leftover/unexpected for the first entry beside name, else None."""
    with os.scandir(staging_dir_fd) as entries:
        for entry in entries:
            if entry.name == name:
                continue
            return "leftover" if _is_leftover_name(entry.name) else "unexpected"
    return None


def capture_staged_tree(staging_dir_fd: int, name: str, is_dir: bool, node_limit: int,
                        check_siblings: bool = True) -> StagedTree:
    """
    The identity of every regular file of the release name inside the folder
    behind staging_dir_fd.

    Refused (ok False) when the release is absent ("missing"), a symbolic link
    ("symlink"), of the other type ("wrong_type"); when it holds a link
    ("symlink"), a special file ("special"), an lftp temp or status file
    ("leftover"), more than node_limit entries or folders nested too deeply
    ("too_many"); or when anything cannot be read ("unreadable"). With
    check_siblings, any other entry beside the release is refused too
    ("leftover" for an lftp name, "unexpected" otherwise).

    Folders are opened relative to their parent's descriptor without following
    links; every descriptor is closed on every path.
    """
    try:
        try:
            st = os.lstat(name, dir_fd=staging_dir_fd)
        except FileNotFoundError:
            return _refused("missing")
        if stat.S_ISLNK(st.st_mode):
            return _refused("symlink")
        if stat.S_ISDIR(st.st_mode) != bool(is_dir):
            return _refused("wrong_type")
        if check_siblings:
            problem = _sibling_problem(staging_dir_fd, name)
            if problem is not None:
                return _refused(problem)
        if not is_dir:
            if not stat.S_ISREG(st.st_mode) or st.st_ino <= 0:
                return _refused("special")
            return StagedTree(True, {name: _identity(st)}, None)
        return _capture_folder(staging_dir_fd, name, node_limit)
    except (OSError, ValueError):
        return _refused("unreadable")


def _capture_folder(parent_fd: int, name: str, node_limit: int) -> StagedTree:
    files: Dict[str, dict] = {}
    count = 0

    def walk(fd: int, prefix: str, depth: int) -> Optional[str]:
        nonlocal count
        sub_names: List[str] = []
        with os.scandir(fd) as entries:
            for entry in entries:
                count += 1
                if count > node_limit:
                    return "too_many"
                if entry.is_symlink():
                    return "symlink"
                if _is_leftover_name(entry.name):
                    return "leftover"
                if entry.is_dir(follow_symlinks=False):
                    sub_names.append(entry.name)
                    continue
                est = entry.stat(follow_symlinks=False)
                if not stat.S_ISREG(est.st_mode) or est.st_ino <= 0:
                    return "special"
                files[prefix + entry.name] = _identity(est)
        if sub_names and depth + 1 > _CAPTURE_MAX_DEPTH:
            return "too_many"
        for sub_name in sub_names:
            sub_fd = os.open(sub_name, _DIR_NOFOLLOW, dir_fd=fd)
            try:
                result = walk(sub_fd, prefix + sub_name + "/", depth + 1)
            except BaseException:
                _close_quietly(sub_fd)
                raise
            os.close(sub_fd)
            if result is not None:
                return result
        return None

    root_fd = os.open(name, _DIR_NOFOLLOW, dir_fd=parent_fd)
    try:
        problem = walk(root_fd, "", 0)
    except BaseException:
        _close_quietly(root_fd)
        raise
    os.close(root_fd)
    if problem is not None:
        return _refused(problem)
    return StagedTree(True, files, None)


# Publication

PUBLISHED = "published"
WAITING = "waiting"
HELD = "held"
BUSY = "busy"

# Consecutive checks on which lftp must have let go of a release.
_IDLE_CHECKS_REQUIRED = 2
# Successful seedbox scans (told apart by their scan id) that must miss a
# release before it is held as gone from the seedbox.
_SOURCE_GONE_CHECKS = 2
# Seconds before a release whose last full check was unsuccessful is walked again.
_RECHECK_SECONDS = 10.0
# Seconds between support checks while safe publication is not available.
_REPROBE_SECONDS = 30.0
# Entries read when capturing a staged tree; the value of
# _AUTO_DELETE_BFS_NODE_LIMIT, not imported so that this module does not
# depend on the auto-delete manager.
_NODE_LIMIT = 10_000

# The monotonic clock used for the retry spacing and the re-check rate limit.
_monotonic = time.monotonic

_HELD_STAGED_INVALID = "staged_invalid"
_HELD_SOURCE_GONE = "source_gone"

# Chain problems that may clear by themselves (wait) and tree problems that
# mean the staged copy is partial or briefly unreadable (wait); every other
# problem means the staged copy cannot be trusted (hold).
_CHAIN_WAIT_PROBLEMS = frozenset({"missing", "unreadable"})
_TREE_WAIT_PROBLEMS = frozenset({"missing", "leftover", "unreadable"})

_IDENTITY_KEYS = ("ino", "size", "mtime_ns", "dev")

# What a record folder holds, as recovery reads it through the trusted chain.
_STAGED_YES = "yes"
_STAGED_OTHER = "other"
_STAGED_EMPTY = "empty"
_STAGED_ABSENT = "absent"
_STAGED_UNTRUSTED = "untrusted"
# The staging root (or the downloads folder itself) is not there: this is not
# the folder the transfers were written to, so nothing is known about them.
_STAGED_ROOT_MISSING = "root_missing"

# Outcomes of resolving one record.
_UNCHANGED = "unchanged"
_CHANGED = "changed"
_COMPLETED = "completed"

_CAUSE_PUBLICATION_LOST = "publication interrupted; nothing was found"
_CAUSE_ABANDONED_STARTUP = "transfer abandoned before writing anything (found at startup)"
_CAUSE_LEGACY_NOT_OWNED = "started before transfer staging; not owned"

# The in-run line for a release kept because the staging root is missing; the
# name is filled in sanitized, and the text names no path.
_ROOT_MISSING_TEXT = ("The staging folder is missing from the downloads folder; the record of '{}' is kept "
                      "unchanged until it is back")

# Answers of StagedPublisher._compare_with_listing: the staged copy against a
# seedbox listing. MATCH: the same paths with equal sizes. LESS: the listing
# lacks a staged file or lists one smaller, and lists nothing larger or
# absent from staging. MORE: the listing has a file staging lacks or lists
# one larger, and nothing less. MIXED: both kinds of difference.
_MATCH = "match"
_LESS = "less"
_MORE = "more"
_MIXED = "mixed"

# The two lines for a release that is gone or partly gone from the seedbox
# and has a saved check; the name is filled in sanitized, no path is named.
_VERIFIED_PUBLISH_TEXT = (
    "'{}' is gone or partly gone from the seedbox. Its staged copy was checked against the seedbox after the "
    "transfer finished and has not changed since; it is moved into the downloads folder")
_VERIFIED_CHANGED_TEXT = (
    "'{}' is gone or partly gone from the seedbox, and its staged copy is not the one that was checked against "
    "the seedbox; it is not moved")


class _Resolution(NamedTuple):
    """
    Outcome of resolving one staged record: _UNCHANGED, _CHANGED or
    _COMPLETED (provisional, the caller saves and confirms it); text is the
    log line for a change (sanitized, no path); staging_trusted is False when
    the staging chain could not be trusted, so that nothing in staging is
    touched afterwards; root_missing is True when the record was left
    unchanged because the staging root was missing.
    """
    outcome: str
    text: Optional[str]
    staging_trusted: bool
    root_missing: bool = False


class PublishEvidence(NamedTuple):
    """
    What the caller knows about one release at this cycle.

    idle: lftp status was available this cycle and the release is neither a
    listed job nor submitted and unobserved. remote_ok: the seedbox listing in
    use comes from a successful scan that started after lftp let go of the
    release. remote_files: path to size of every file of the release on the
    seedbox, in the key format of StagedTree.files; None when the release is
    not in the seedbox listing. Such a release is published only from a
    check kept with its record, made when a fresh listing matched the staged
    copy, and only while the staged copy is still exactly that one; without
    one it is held as gone after two scans miss it. The disappearance itself
    is never evidence (D-58). too_many: the release has more files than can
    be verified. remote_scan_id: the start time of the seedbox scan the
    listing comes from (two evidences with the same value describe the same
    scan); None when no scan is known.
    """
    idle: bool
    remote_ok: bool
    remote_files: Optional[Dict[str, int]]
    too_many: bool
    remote_scan_id: Optional[float]


def _errno_text(err: OSError):
    """(errno name, strerror text) of err, safe for an error without an errno."""
    code = err.errno
    if not isinstance(code, int):
        return "unknown", "no error number"
    return errno.errorcode.get(code, str(code)), os.strerror(code)


class StagedPublisher:
    """
    Publishes a finished staged release into the downloads folder.

    Ordering guarantee: the identities recorded as transferred are captured
    from SeedSyncarr's own staged files and written to the state file before
    the move; nothing found in the downloads folder afterwards is ever
    recorded. The move is one no-replace move of the release folder, or of
    the single file, and the record is marked complete and saved after it.
    try_publish answers "published" only after that save succeeded.

    Durability is a gate at three points, and a failure at any of them stops
    the publication where it is. Before the move, the record with the staged
    identities is saved through the strict save (state file content synced,
    atomic replace, and the state folder synced, each of which must succeed);
    on a failure nothing is moved, the record is put back to transferring and
    the attempt is repeated on a later cycle. After the move, the staging
    record folder and the downloads folder are both synced; when either sync
    fails the record stays publishing, the answer is "waiting", and a later
    cycle repeats the syncs before anything is confirmed; a release is never
    reported published on a move that was not synced. At completion, the
    completing save is strict as well; when it fails the record is put back
    to publishing. A kept or removed post-transfer check is saved with the
    durable save as well and its answer is used: a failed save is tried
    again on every later full check of the release until it succeeds. The
    check grants nothing by itself, but a removal lost at a restart could
    let a release be published from a check a later listing disproved.
    Every other save made here (held reasons, the unverified notice) is
    best-effort, because none of them grants anything.

    A release whose staged copy matched a fresh seedbox listing keeps that
    check with its record. When the seedbox copy is later gone, or listed
    with less than staging, the release is still published, from the
    check, but only while the staged copy is exactly the one that was
    checked; a listing that shows more than staging removes the check. A
    release without such a check is held as gone after two seedbox scans
    miss it; the disappearance itself is never evidence (D-58, D-63). A
    checked release whose staged copy cannot be read while the seedbox copy
    is gone is held as staged_invalid after two scans; that hold is
    remembered and cleared when a fresh listing shows the release again,
    unlike a hold for a staged copy that did not match (D-69, D-72). What
    is remembered is kept in memory only, not across a restart (D-73).

    Fail-closed outcomes: a partial staged copy waits in staging; a staged
    copy that can never match, a collision at the destination, a release gone
    from the seedbox and a failed move are held with their staged data kept;
    a release that changed between capture and move becomes an unverified
    notice with no files and no delete authority. There is no copy fallback.

    The staging folders are reached only through a chain of descriptors from
    the downloads folder (staging root, then record folder), each opened
    without following links and each an app-owned directory with mode 0700;
    the move is made by descriptor and bare name, so replacing a folder after
    it was opened cannot redirect it.

    For a process running as the app user, a same-name, same-size
    replacement of a staged file before the capture is not detected (D-53,
    owner-accepted). A redirect of lftp's path-based writes before
    publication is not prevented; it is only detected here as a swapped chain
    and the release is held (D-54, the owner-accepted app-user trust
    boundary).

    A record left in phase publishing (by a failed sync, a failed completing
    save or a crash) is never moved again. It is resolved by the recovery
    table: at startup by recover_at_startup, during a run by try_publish
    under the publish reservation. A pending publication is completed only
    when what is at the destination matches its pending identities exactly
    (pending_matches_destination), after the folder syncs and through the
    strict save; otherwise the copy in the downloads folder is left unowned.

    All per-record counters are used only on the controller thread.
    """

    def __init__(self, context, ownership, persist, root_reservations, logger):
        # Single-underscore storage for injected collaborators, as in
        # TransferOwnership and ModelPipeline.
        self._context = context
        self._ownership = ownership
        self._persist = persist
        self._root_reservations = root_reservations
        self.logger = logger.getChild("StagedPublisher")
        # Keyed by record id; entries for ids no longer staged are dropped at
        # the start of every try_publish.
        self._idle_counts: Dict[str, int] = {}
        self._gone_counts: Dict[str, tuple] = {}
        self._last_unsuccessful: Dict[str, float] = {}
        self._last_move_error: Dict[str, str] = {}
        # The seedbox scan a held release was last compared on, and the
        # records whose kept or removed check is not yet confirmed saved.
        self._compared_scans: Dict[str, Optional[float]] = {}
        self._unsaved_checks: Set[str] = set()
        # Records whose staged_invalid hold was set by the two-scan gone path
        # (D-72); only such a hold is cleared when a fresh listing shows the
        # release again. In memory only: it grants nothing, it only decides
        # whether a Held label is removed (D-73).
        self._gone_path_holds: Set[str] = set()
        self._last_probe: Optional[float] = None
        # A support check was postponed because the staging folder was missing
        # (D-55) and no check has passed since, so the controller cycle owes it
        # (D-75). In memory only and never saved: a restart starts with nothing
        # owed. Used only on the controller thread.
        self._probe_postponed = False

    # Support check (D-50)

    def probe(self) -> bool:
        """
        Run the no-replace support check now and record its outcome on the ownership object.

        While a record is in phase transferring or publishing the check may
        only open the staging root (D-55); when the root is missing the check
        is postponed: the status is left as it was, the re-check interval is
        not started, and the current availability is returned. The postponed
        check is remembered until a check passes (recheck_postponed, D-75).
        """
        downloads = self._ownership.downloads_dir()
        if not downloads:
            self._last_probe = _monotonic()
            self._ownership.set_safe_publish_available(False)
            return False
        # Compared with "is True": several tests hand the publisher a mock
        # ownership, whose truthy answer must not change the call.
        records = self._ownership.has_staged_records() is True
        if records:
            answer = probe_no_replace(downloads, create_root=False)
        else:
            answer = probe_no_replace(downloads)
        if answer is None:
            self._probe_postponed = True
            self.logger.debug("Safe-move check postponed while the staging folder is unavailable")
            return self._ownership.safe_publish_available
        self._last_probe = _monotonic()
        available = bool(answer)
        if available:
            self._probe_postponed = False
        self._ownership.set_safe_publish_available(available)
        return available

    def ensure_probed(self) -> bool:
        """
        True when safe publication is available.

        Otherwise the support check is run again, at most once every
        _REPROBE_SECONDS. Availability comes back on demand through this
        method and, for a postponed check, through recheck_postponed from the
        controller cycle. A check postponed under D-55 starts no interval, so
        the real check runs as soon as the staging folder is back.
        """
        if self._ownership.safe_publish_available:
            return True
        if self._last_probe is not None and _monotonic() - self._last_probe < _REPROBE_SECONDS:
            return False
        return self.probe()

    def recheck_postponed(self) -> None:
        """
        Repeat a postponed support check once the staging folder is back (D-75); called once per controller cycle.

        No check runs while staging_unavailable() is True (D-55), and checks
        keep the _REPROBE_SECONDS spacing of ensure_probed until one passes.
        The owed check is kept in memory only, not across a restart.
        """
        if not self._probe_postponed:
            return
        if self._ownership.safe_publish_available:
            self._probe_postponed = False
            return
        if self._ownership.staging_unavailable() is True:
            return
        self.ensure_probed()

    # Counters

    def _drop_stale(self, live_ids) -> None:
        for counters in (self._idle_counts, self._gone_counts, self._last_unsuccessful, self._last_move_error,
                         self._compared_scans):
            for record_id in [rid for rid in counters if rid not in live_ids]:
                del counters[record_id]
        self._unsaved_checks.intersection_update(live_ids)
        self._gone_path_holds.intersection_update(live_ids)

    def _forget(self, record_id: str) -> None:
        self._idle_counts.pop(record_id, None)
        self._gone_counts.pop(record_id, None)
        self._last_unsuccessful.pop(record_id, None)
        self._compared_scans.pop(record_id, None)
        self._unsaved_checks.discard(record_id)
        self._gone_path_holds.discard(record_id)

    def _note_check(self, record_id: str, changed: bool) -> None:
        """Remember that the kept or removed check of record_id must still be saved durably."""
        if changed:
            self._unsaved_checks.add(record_id)

    def _save_check(self, record_id: str) -> bool:
        """
        Save a kept or removed check of record_id durably; True when nothing is outstanding.

        The answer of the save is used: a check that is only in memory is
        lost at a restart, and a removed one comes back. A failed save keeps
        the record id, so the save is tried again on the next full check.
        """
        if record_id not in self._unsaved_checks:
            return True
        if not self._ownership.persist_now(strict=True):
            return False
        self._unsaved_checks.discard(record_id)
        return True

    def _unsuccessful(self, record_id: str, outcome: str, held_changed: bool, save_check: bool = True) -> str:
        """
        Finish an unsuccessful full check: save a kept or removed check
        durably (unless save_check is False), save a changed held reason,
        note the time. When the durable save of a check failed, the ordinary
        save is made as a best effort even if no held reason changed.
        """
        check_saved = self._save_check(record_id) if save_check else True
        if held_changed or not check_saved:
            self._ownership.persist_now()
        self._last_unsuccessful[record_id] = _monotonic()
        return outcome

    def _hold(self, name: str, record, reason: str, held_changed: bool, save_check: bool = True,
              gone_path: bool = False) -> str:
        if not gone_path:
            # Any other path asserting the hold makes it its own (D-69).
            self._gone_path_holds.discard(record.id)
        if record.held_reason != reason and self._ownership.set_held(name, reason):
            held_changed = True
        return self._unsuccessful(record.id, HELD, held_changed, save_check=save_check)

    def _source_gone(self, name: str, record, evidence: PublishEvidence, held_changed: bool,
                     reason: str = _HELD_SOURCE_GONE) -> str:
        """
        A release not in a fresh seedbox listing that cannot be published:
        held once two different seedbox scans missed it. The reason is
        source_gone for a release with no saved check, and staged_invalid
        for a checked release whose staged copy cannot be read yet. A
        staged_invalid hold set here is remembered and cleared when a fresh
        listing shows the release again (D-72).
        """
        record_id = record.id
        count, last_scan = self._gone_counts.get(record_id, (0, None))
        scan_id = evidence.remote_scan_id
        if scan_id is None or scan_id == last_scan:
            return self._unsuccessful(record_id, WAITING, held_changed)
        count += 1
        self._gone_counts[record_id] = (count, scan_id)
        if count >= _SOURCE_GONE_CHECKS:
            may_mark = reason == _HELD_STAGED_INVALID and (
                record.held_reason != reason or record_id in self._gone_path_holds)
            outcome = self._hold(name, record, reason, held_changed, gone_path=True)
            if may_mark and self._ownership.held_reason(name) == reason:
                self._gone_path_holds.add(record_id)
            return outcome
        return self._unsuccessful(record_id, WAITING, held_changed)

    @staticmethod
    def _compare_with_listing(files: Dict[str, dict], remote: Dict[str, int]) -> str:
        """_MATCH, _LESS, _MORE or _MIXED for a captured staged copy against a seedbox listing."""
        less = more = False
        for path, identity in files.items():
            remote_size = remote.get(path)
            if remote_size is None or identity["size"] > remote_size:
                less = True
        for path, remote_size in remote.items():
            staged = files.get(path)
            if staged is None or staged["size"] < remote_size:
                more = True
        if less and more:
            return _MIXED
        if less:
            return _LESS
        if more:
            return _MORE
        return _MATCH

    def _compare_while_held(self, name: str, record, remote: Dict[str, int], downloads: str,
                            scan_id: Optional[float]) -> bool:
        """
        Compare the staged copy of a release held for a collision with a new
        seedbox listing; True when the kept check changed.

        The wait for a free name can outlast the seedbox copy (D-43), so a
        match is kept as a check while the release waits; a listing that
        shows more than staging must remove the check also during the hold
        (D-63). Less than staging changes nothing here. A chain or capture
        that fails changes nothing and notes no scan, so the next full check
        looks again. Never changes the outcome: the release stays held.
        """
        record_id = record.id
        dl_fd = root_fd = rec_fd = None
        try:
            try:
                dl_fd = open_downloads_dir(downloads)
                root_fd = open_staging_root(dl_fd)
                rec_fd = open_record_dir(root_fd, record_id)
            except StagingTrustError as e:
                self.logger.debug("Staging folder of held '{}' not compared: {}".format(
                    sanitize_log_value(name), e.problem))
                return False
            tree = capture_staged_tree(rec_fd, name, record.is_dir, _NODE_LIMIT)
        finally:
            for fd in (rec_fd, root_fd, dl_fd):
                if fd is not None:
                    _close_quietly(fd)
        if not tree.ok:
            return False
        answer = self._compare_with_listing(tree.files, remote)
        if answer == _MATCH:
            changed = self._ownership.record_verification(name, tree.files)
        elif answer == _LESS:
            changed = False
        else:
            changed = self._ownership.clear_verification(name)
        self._note_check(record_id, changed)
        self._compared_scans[record_id] = scan_id
        return changed

    # Publication

    def try_publish(self, name: str, evidence: PublishEvidence) -> str:
        """
        Publish name's staged release when it is finished and checked.

        Returns PUBLISHED, WAITING, HELD or BUSY; nothing else is returned and
        nothing is raised for a disk or move error.
        """
        view = self._ownership.staged_view()
        self._drop_stale({record.id for record in view.values()})
        record = view.get(name)
        if record is not None and record.phase == "publishing":
            return self._resolve_in_run(name)
        if record is None or record.phase != "transferring":
            return WAITING
        record_id = record.id
        if name in self._persist.stopped_file_names:
            self._idle_counts.pop(record_id, None)
            return WAITING
        if not evidence.idle:
            self._idle_counts.pop(record_id, None)
            return WAITING
        idle_count = min(self._idle_counts.get(record_id, 0) + 1, _IDLE_CHECKS_REQUIRED)
        self._idle_counts[record_id] = idle_count
        if idle_count < _IDLE_CHECKS_REQUIRED:
            return WAITING
        if not self.ensure_probed():
            return WAITING
        last = self._last_unsuccessful.get(record_id)
        if last is not None and _monotonic() - last < _RECHECK_SECONDS:
            return WAITING
        reservation = self._root_reservations.acquire(name, "publish")
        if reservation is None:
            return BUSY
        try:
            return self._publish_reserved(name, record, evidence)
        finally:
            reservation.release()

    def _publish_reserved(self, name: str, record, evidence: PublishEvidence) -> str:
        record_id = record.id
        # Before anything below can set or clear a held reason: without the
        # staging root the downloads folder is not the one the release was
        # staged in, so neither the seedbox listing nor the destination says
        # anything about it.
        if self._ownership.staging_root_missing():
            self._ownership.log_once(name, "staging-root-missing",
                                     _ROOT_MISSING_TEXT.format(sanitize_log_value(name)), level="warning")
            return self._unsuccessful(record_id, WAITING, False, save_check=False)
        if evidence.too_many:
            # A fresh listing with more entries than can be verified says the
            # seedbox copy is not what was checked, so a saved check goes; a
            # listing that is not fresh is no evidence and removes nothing.
            if not evidence.remote_ok:
                return self._hold(name, record, _HELD_STAGED_INVALID, False, save_check=False)
            self._note_check(record_id, self._ownership.clear_verification(name))
            return self._hold(name, record, _HELD_STAGED_INVALID, False)
        if not evidence.remote_ok:
            # No time is noted: nothing was walked on disk, and the seedbox
            # scan this waits for is the first one after lftp lets go, so
            # spacing here would only publish every release late.
            return WAITING
        remote = evidence.remote_files
        held_changed = False
        if remote is None:
            # Gone from the seedbox: only a saved check can let the release
            # be published, never the disappearance itself (D-58).
            if not self._ownership.has_verification(name):
                return self._source_gone(name, record, evidence, False)
        else:
            self._gone_counts.pop(record_id, None)
            gone_path_hold = record_id in self._gone_path_holds
            self._gone_path_holds.discard(record_id)
            # A listed release is no longer gone: a gone hold ends, and so does
            # a staged_invalid hold the gone path set (D-72), never a mismatch hold (D-69).
            if record.held_reason == _HELD_SOURCE_GONE or (
                    record.held_reason == _HELD_STAGED_INVALID and gone_path_hold):
                held_changed = self._ownership.clear_held(name)
                # _hold compares this snapshot; a mismatch found below must store its reason again.
                record = record._replace(held_reason=None)
        if self._ownership.destination_collision(name):
            if remote is not None:
                downloads = self._ownership.downloads_dir()
                scan_id = evidence.remote_scan_id
                if downloads is not None and (scan_id is None or self._compared_scans.get(record_id) != scan_id):
                    self._compare_while_held(name, record, remote, downloads, scan_id)
            return self._hold(name, record, REASON_COLLISION, held_changed)
        if record.held_reason == REASON_COLLISION:
            # Nothing is at the destination any more. A collision reason that
            # is no longer true would keep the row Held with nothing for the
            # user to act on, and the transfer would never resume (D-67).
            held_changed = self._ownership.clear_held(name) or held_changed
        downloads = self._ownership.downloads_dir()
        if downloads is None:
            return self._unsuccessful(record_id, WAITING, held_changed)

        dl_fd = root_fd = rec_fd = None
        try:
            try:
                dl_fd = open_downloads_dir(downloads)
                root_fd = open_staging_root(dl_fd)
                rec_fd = open_record_dir(root_fd, record_id)
            except StagingTrustError as e:
                if e.problem in _CHAIN_WAIT_PROBLEMS:
                    self.logger.debug("Staging folder of '{}' not ready: {}".format(
                        sanitize_log_value(name), e.problem))
                    return self._unsuccessful(record_id, WAITING, held_changed)
                self._ownership.log_once(
                    name, "publish-chain",
                    "Staging folder of '{}' cannot be trusted ({}); nothing is moved".format(
                        sanitize_log_value(name), e.problem),
                    level="warning")
                return self._hold(name, record, _HELD_STAGED_INVALID, held_changed)

            tree = capture_staged_tree(rec_fd, name, record.is_dir, _NODE_LIMIT)
            if remote is None:
                # A saved check exists here, so the release was checked: a copy
                # that is no longer the checked one is a mismatch, not a removal
                # before the check. Problems that can clear by themselves wait
                # two seedbox scans first.
                if not tree.ok or not self._ownership.verification_matches(name, tree.files):
                    if tree.ok or tree.problem not in _TREE_WAIT_PROBLEMS:
                        self._ownership.log_once(
                            name, "publish-verified", _VERIFIED_CHANGED_TEXT.format(sanitize_log_value(name)),
                            level="warning")
                        return self._hold(name, record, _HELD_STAGED_INVALID, held_changed)
                    return self._source_gone(name, record, evidence, held_changed, reason=_HELD_STAGED_INVALID)
                self._gone_counts.pop(record_id, None)
                self._ownership.log_once(
                    name, "publish-verified", _VERIFIED_PUBLISH_TEXT.format(sanitize_log_value(name)))
            else:
                if not tree.ok:
                    if tree.problem in _TREE_WAIT_PROBLEMS:
                        return self._unsuccessful(record_id, WAITING, held_changed)
                    return self._hold(name, record, _HELD_STAGED_INVALID, held_changed)
                answer = self._compare_with_listing(tree.files, remote)
                if answer == _MATCH:
                    self._note_check(record_id, self._ownership.record_verification(name, tree.files))
                elif answer == _LESS:
                    # The seedbox copy is going away piece by piece: like a
                    # gone copy, only a matching saved check publishes it.
                    if not self._ownership.verification_matches(name, tree.files):
                        if self._ownership.has_verification(name):
                            self._ownership.log_once(
                                name, "publish-verified",
                                _VERIFIED_CHANGED_TEXT.format(sanitize_log_value(name)), level="warning")
                        return self._hold(name, record, _HELD_STAGED_INVALID, held_changed)
                    self._ownership.log_once(
                        name, "publish-verified", _VERIFIED_PUBLISH_TEXT.format(sanitize_log_value(name)))
                else:
                    # The seedbox copy is no longer what was checked (D-63).
                    self._note_check(record_id, self._ownership.clear_verification(name))
                    if answer == _MIXED:
                        return self._hold(name, record, _HELD_STAGED_INVALID, held_changed)
                    if record.held_reason == REASON_PUBLISH_FAILED:
                        # The failed move is moot: the copy needs more bytes
                        # before it is a candidate for the move again (D-67).
                        held_changed = self._ownership.clear_held(name) or held_changed
                    return self._unsuccessful(record_id, WAITING, held_changed)

            if not self._ownership.begin_publication(name, tree.files):
                # Includes a release with no files at all: nothing can be
                # recorded for it, so it is never published.
                self._ownership.log_once(
                    name, "publish",
                    "Publication of '{}' postponed: the staged copy cannot be recorded".format(
                        sanitize_log_value(name)),
                    level="debug")
                return self._unsuccessful(record_id, WAITING, held_changed)
            # Publication has begun and the held reason is cleared, so the gone-path marker
            # ends with it; _move_failed and _resolve write a reason only after
            # this point or at startup, in a new process with no marker.
            self._gone_path_holds.discard(record_id)
            if not self._ownership.persist_now(strict=True):
                self._ownership.abort_publication(name, None)
                self._ownership.log_once(
                    name, "publish",
                    "Publication of '{}' postponed: its ownership record could not be saved durably".format(
                        sanitize_log_value(name)))
                # The durable save of a kept check was this save; it is
                # tried again on the next full check.
                return self._unsuccessful(record_id, WAITING, held_changed, save_check=False)
            self._unsaved_checks.discard(record_id)

            try:
                no_replace_rename(rec_fd, name, dl_fd, name)
            except OSError as err:
                return self._move_failed(name, record, err)

            if not self._sync_folders(name, (("staging", rec_fd), ("downloads", dl_fd))):
                return WAITING

            moved = capture_staged_tree(dl_fd, name, record.is_dir, _NODE_LIMIT, check_siblings=False)
            if not self._matches(tree.files, moved):
                self._ownership.mark_unverified(name)
                self._ownership.persist_now()
                self.logger.error(
                    "The moved copy of '{}' does not match what was staged; it was not recorded".format(
                        sanitize_log_value(name)))
                self._forget(record_id)
                return HELD
        finally:
            for fd in (rec_fd, root_fd, dl_fd):
                if fd is not None:
                    _close_quietly(fd)

        return self._complete(name, record_id)

    @staticmethod
    def _matches(captured: Dict[str, dict], moved: StagedTree) -> bool:
        """Every captured file is in the moved release with the same identity; extras are ignored."""
        if not moved.ok:
            return False
        for path, identity in captured.items():
            found = moved.files.get(path)
            if found is None or any(found[key] != identity[key] for key in _IDENTITY_KEYS):
                return False
        return True

    def _move_failed(self, name: str, record, err: OSError) -> str:
        reason = classify_rename_error(err)
        if reason == REASON_SAFE_PUBLISH_UNAVAILABLE:
            # Check the platform again at once: a failing check turns safe
            # publication off for the whole app (the status says why, the
            # record keeps no reason); a passing one means only this release
            # failed.
            reason = REASON_PUBLISH_FAILED if self.probe() else None
        self._ownership.abort_publication(name, reason)
        self._ownership.persist_now()
        code, text = _errno_text(err)
        message = "Moving '{}' into the downloads folder failed: {} ({}); the staged copy is kept".format(
            sanitize_log_value(name), code, text)
        # A held release is tried again on later cycles; the same failure is
        # logged at ERROR once per record and at DEBUG while it repeats.
        repeated = self._last_move_error.get(record.id) == message
        self._last_move_error[record.id] = message
        (self.logger.debug if repeated else self.logger.error)(message)
        self._last_unsuccessful[record.id] = _monotonic()
        return HELD

    def _complete(self, name: str, record_id: str) -> str:
        if not self._ownership.complete_publication(name):
            self._ownership.log_once(
                name, "publish-complete",
                "Publication of '{}' could not be completed; it stays pending".format(sanitize_log_value(name)),
                level="warning")
            return WAITING
        if not self._ownership.persist_now(strict=True):
            self._ownership.reopen_publication(name)
            self._ownership.log_once(
                name, "publish-complete",
                "Completion of '{}' could not be saved durably; it stays pending".format(sanitize_log_value(name)),
                level="error")
            return WAITING
        if self._ownership.confirm_completion(name):
            # Ordinary save of the extraction outputs recorded on
            # confirmation; persist_now logs a failure, and the outputs stay
            # in memory for the next save.
            self._ownership.persist_now()
        self._ownership.remove_vacant_staging_dir(name)
        self._forget(record_id)
        return PUBLISHED

    def _sync_folders(self, name: str, targets) -> bool:
        """fsync every (label, descriptor) in order; the first failure is logged once and answers False."""
        for folder, fd in targets:
            try:
                fsync_dir_fd(fd)
            except OSError as err:
                self._ownership.log_once(
                    name, "publish-sync",
                    "Publication of '{}' is not confirmed yet: the {} folder could not be synced ({})".format(
                        sanitize_log_value(name), folder, _errno_text(err)[0]),
                    level="warning")
                return False
        return True

    # Recovery of pending publications (STAGE-03, D-39)

    @staticmethod
    def _downloads_present(downloads: Optional[str]) -> bool:
        return bool(downloads) and os.path.isdir(downloads)

    @staticmethod
    def _destination_exists(downloads: str, name: str) -> bool:
        """True when lstat of <downloads>/<name> succeeds or fails with anything but not-found."""
        try:
            _check_component(name)
        except ValueError:
            return True
        try:
            os.lstat(os.path.join(downloads, name))
        except FileNotFoundError:
            return False
        except (OSError, ValueError):
            return True
        return True

    @staticmethod
    def _staged_state(downloads: str, record_id: str, name: str) -> str:
        """
        What name's record folder holds, read only through the trusted chain.

        _STAGED_YES: the release entry is there. _STAGED_OTHER: the folder
        holds other entries only. _STAGED_EMPTY: the folder is empty.
        _STAGED_ABSENT: the staging root is there and the record folder is
        not. _STAGED_ROOT_MISSING: the downloads folder or the staging root
        is not there; SeedSyncarr never removes the staging root while
        records exist, so this says nothing about the record.
        _STAGED_UNTRUSTED: a link, another type, owner or permission bits
        anywhere in the chain, or any read error. Every descriptor is closed
        on every path.
        """
        dl_fd = root_fd = rec_fd = None
        try:
            try:
                dl_fd = open_downloads_dir(downloads)
                root_fd = open_staging_root(dl_fd)
            except StagingTrustError as e:
                return _STAGED_ROOT_MISSING if e.problem == "missing" else _STAGED_UNTRUSTED
            try:
                rec_fd = open_record_dir(root_fd, record_id)
            except StagingTrustError as e:
                return _STAGED_ABSENT if e.problem == "missing" else _STAGED_UNTRUSTED
            _check_component(name)
            try:
                os.lstat(name, dir_fd=rec_fd)
                return _STAGED_YES
            except FileNotFoundError:
                pass
            with os.scandir(rec_fd) as entries:
                return _STAGED_EMPTY if next(entries, None) is None else _STAGED_OTHER
        except (OSError, ValueError):
            return _STAGED_UNTRUSTED
        finally:
            for fd in (rec_fd, root_fd, dl_fd):
                if fd is not None:
                    _close_quietly(fd)

    def _sync_after_move(self, name: str, record_id: str, downloads: str) -> bool:
        """
        Sync what a publication's move changed before it is completed.

        The staging record folder when it opens through the trusted chain
        (the staging root in its place when the record folder is absent),
        then the downloads folder. An untrusted chain leaves the downloads
        folder alone to sync. Any failed sync answers False.
        """
        dl_fd = root_fd = rec_fd = None
        try:
            try:
                dl_fd = open_downloads_dir(downloads)
            except StagingTrustError as e:
                self.logger.debug("Downloads folder not synced for '{}': {}".format(
                    sanitize_log_value(name), e.problem))
                return False
            targets = []
            try:
                root_fd = open_staging_root(dl_fd)
            except StagingTrustError:
                root_fd = None
            if root_fd is not None:
                try:
                    rec_fd = open_record_dir(root_fd, record_id)
                    targets.append(("staging", rec_fd))
                except StagingTrustError as e:
                    if e.problem == "missing":
                        targets.append(("staging", root_fd))
            targets.append(("downloads", dl_fd))
            return self._sync_folders(name, targets)
        finally:
            for fd in (rec_fd, root_fd, dl_fd):
                if fd is not None:
                    _close_quietly(fd)

    def _resolve(self, name: str, record, downloads: str) -> "_Resolution":
        """
        Apply the recovery table to one record in phase transferring, publishing or unverified.

        Records in phase transferring are only resolved at startup, when no
        lftp job can be running. A completion is never made without its
        folder syncs, and it is provisional: the caller saves it through the
        strict save and confirms or reopens it. Nothing staged is deleted;
        the only removal is rmdir of an empty record folder whose record is
        retired. A missing staging root leaves the record unchanged in both
        phases (flagged root_missing); nothing is logged here for it, the
        callers do.
        """
        phase = record.phase
        sname = sanitize_log_value(name)
        if phase not in ("transferring", "publishing"):
            return _Resolution(_UNCHANGED, None, True)
        staged = self._staged_state(downloads, record.id, name)
        if staged == _STAGED_ROOT_MISSING:
            return _Resolution(_UNCHANGED, None, True, root_missing=True)
        own = self._ownership

        if phase == "transferring":
            if staged in (_STAGED_YES, _STAGED_OTHER):
                return _Resolution(_UNCHANGED, None, True)
            if staged == _STAGED_UNTRUSTED:
                if record.held_reason == _HELD_STAGED_INVALID or not own.set_held(name, _HELD_STAGED_INVALID):
                    return _Resolution(_UNCHANGED, None, False)
                return _Resolution(_CHANGED, "'{}': its staging folder cannot be trusted; it is held".format(sname),
                                   False)
            if self._destination_exists(downloads, name):
                if not own.mark_unverified(name):
                    return _Resolution(_UNCHANGED, None, True)
                return _Resolution(_CHANGED, "'{}': nothing staged and a copy in the downloads folder; the copy "
                                             "is not recorded".format(sname), True)
            own.remove_vacant_staging_dir(name)
            if not own.retire(name, _CAUSE_ABANDONED_STARTUP):
                return _Resolution(_UNCHANGED, None, True)
            return _Resolution(_CHANGED, "'{}': nothing staged and nothing in the downloads folder; its record "
                                         "was removed".format(sname), True)

        destination = self._destination_exists(downloads, name)
        trusted = staged != _STAGED_UNTRUSTED
        if staged == _STAGED_YES:
            held = REASON_COLLISION if destination else None
            if not own.abort_publication(name, held):
                return _Resolution(_UNCHANGED, None, True)
            text = ("'{}': the release is still in staging and something else is in the downloads folder; it is "
                    "held" if destination else "'{}': the release is still in staging; it will be moved again")
            return _Resolution(_CHANGED, text.format(sname), True)
        if not destination:
            if not trusted:
                if not own.abort_publication(name, _HELD_STAGED_INVALID):
                    return _Resolution(_UNCHANGED, None, False)
                return _Resolution(_CHANGED, "'{}': its staging folder cannot be trusted and nothing is in the "
                                             "downloads folder; it is held".format(sname), False)
            own.remove_vacant_staging_dir(name)
            if not own.retire(name, _CAUSE_PUBLICATION_LOST):
                return _Resolution(_UNCHANGED, None, True)
            return _Resolution(_CHANGED, "'{}': neither the staged release nor a moved copy was found; its "
                                         "record was removed".format(sname), True)
        if not own.pending_matches_destination(name):
            if not own.mark_unverified(name):
                return _Resolution(_UNCHANGED, None, trusted)
            return _Resolution(_CHANGED, "'{}': the copy in the downloads folder does not match what was "
                                         "staged; it is not recorded".format(sname), trusted)
        if not self._sync_after_move(name, record.id, downloads):
            return _Resolution(_UNCHANGED, None, trusted)
        if not own.complete_publication(name):
            own.log_once(name, "publish-complete",
                         "Publication of '{}' could not be completed; it stays pending".format(sname),
                         level="warning")
            return _Resolution(_UNCHANGED, None, trusted)
        return _Resolution(_COMPLETED, None, trusted)

    def _resolve_in_run(self, name: str) -> str:
        """
        Resolve a record left in phase publishing during a run (a failed
        folder sync or a failed completing save), inside the publish
        reservation. The answer is PUBLISHED only after the folder syncs and
        the strict save of the completion succeeded.
        """
        reservation = self._root_reservations.acquire(name, "publish")
        if reservation is None:
            return BUSY
        try:
            record = self._ownership.staged_view().get(name)
            if record is None or record.phase != "publishing":
                return WAITING
            downloads = self._ownership.downloads_dir()
            if not self._downloads_present(downloads):
                return WAITING
            resolution = self._resolve(name, record, downloads)
            if resolution.root_missing:
                self._ownership.log_once(name, "staging-root-missing",
                                         _ROOT_MISSING_TEXT.format(sanitize_log_value(name)), level="warning")
            if resolution.outcome == _COMPLETED:
                if not self._ownership.persist_now(strict=True):
                    self._ownership.reopen_publication(name)
                    self._ownership.log_once(
                        name, "publish-complete",
                        "Completion of '{}' could not be saved durably; it stays pending".format(
                            sanitize_log_value(name)),
                        level="error")
                    return WAITING
                if self._ownership.confirm_completion(name):
                    self._ownership.persist_now()
                if resolution.staging_trusted:
                    self._ownership.remove_vacant_staging_dir(name)
                self._forget(record.id)
                return PUBLISHED
            if resolution.outcome == _CHANGED:
                self.logger.info("Pending publication of {}".format(resolution.text))
                self._ownership.persist_now()
                if self._ownership.phase(name) == "unverified" or self._ownership.held_reason(name) is not None:
                    return HELD
            return WAITING
        finally:
            reservation.release()

    # The extraction staging cleanup (ExtractDispatch.__remove_stale_staging)
    # deletes stale folders at startup. That pattern must never be copied
    # here: startup recovery deletes no staged data (D-36). The only removal
    # below is rmdir of an empty record folder, through
    # TransferOwnership.remove_vacant_staging_dir.

    def recover_at_startup(self) -> List[str]:
        """
        Resolve every staged record left by the previous run; returns the names whose record changed.

        Called once at startup, before any transfer is queued. First, every
        incomplete record from before transfer staging is retired as not
        owned (D-05, D-44): its transfer wrote into the downloads folder,
        where SeedSyncarr cannot tell its bytes from anyone else's. That step
        reads the state only, touches nothing on disk and runs whether or not
        the downloads folder is there, so such a record can never be completed
        from a copy that appears once the folder is mounted; complete records
        from before staging are kept. Then, with the downloads folder present,
        records in phase transferring, publishing and unverified follow the
        recovery table (_resolve), except that every such record is left
        unchanged while the staging root is missing (one WARNING with their
        count for the whole pass); then the staging root is listed once, completed
        records whose id-named folder is still there are checked (the move
        of a completed publication may not have survived a power loss), and
        staging folders that belong to no record are reported, never
        deleted. Changes are saved here: through the strict save when a
        publication was completed (every completion of the pass is put back
        to publishing when it fails), the ordinary save otherwise.
        """
        changed: List[str] = self._retire_legacy_incomplete()
        downloads = self._ownership.downloads_dir()
        if not self._downloads_present(downloads):
            if changed:
                self._ownership.persist_now()
            return changed
        completed: List[str] = []
        untrusted: set = set()
        root_missing = 0
        for name, record in self._ownership.staged_view().items():
            try:
                resolution = self._resolve(name, record, downloads)
            except Exception:
                self.logger.exception("Startup recovery of '{}' failed".format(sanitize_log_value(name)))
                resolution = _Resolution(_UNCHANGED, None, True)
                if record.phase == "publishing" and self._ownership.mark_unverified(name):
                    resolution = _Resolution(_CHANGED, "'{}': it could not be checked; the copy in the downloads "
                                                       "folder is not recorded".format(sanitize_log_value(name)),
                                             True)
            if resolution.root_missing:
                root_missing += 1
            if not resolution.staging_trusted:
                untrusted.add(name)
            if resolution.outcome == _COMPLETED:
                completed.append(name)
            elif resolution.outcome == _CHANGED:
                changed.append(name)
                self.logger.info("Startup recovery of {}".format(resolution.text))
        if root_missing:
            self.logger.warning(
                "The staging folder is missing from the downloads folder while {} transfer(s) are recorded in it; "
                "their records are kept unchanged until it is back".format(root_missing))

        changed.extend(self._recover_published(downloads, set(completed)))

        confirmed: List[str] = []
        if completed:
            if self._ownership.persist_now(strict=True):
                outputs = False
                for name in completed:
                    if self._ownership.confirm_completion(name):
                        outputs = True
                if outputs:
                    self._ownership.persist_now()
                for name in completed:
                    if name not in untrusted:
                        self._ownership.remove_vacant_staging_dir(name)
                    self.logger.info("Startup recovery of '{}': the interrupted publication was completed".format(
                        sanitize_log_value(name)))
                confirmed = completed
            else:
                for name in completed:
                    self._ownership.reopen_publication(name)
                self.logger.error(
                    "{} interrupted publication(s) could not be completed at startup because the state file could "
                    "not be saved durably; they stay pending and are tried again".format(len(completed)))
                if changed:
                    self._ownership.persist_now()
        elif changed:
            self._ownership.persist_now()
        return changed + confirmed

    def _retire_legacy_incomplete(self) -> List[str]:
        """Retire every incomplete record without a staging phase; returns their names. No disk access."""
        retired: List[str] = []
        for name, complete in self._ownership.owned_roots().items():
            if complete or self._ownership.phase(name) != "legacy":
                continue
            if self._ownership.retire(name, _CAUSE_LEGACY_NOT_OWNED):
                retired.append(name)
        return retired

    def _recover_published(self, downloads: str, skip) -> List[str]:
        """
        The startup rows for completed records, and the orphan report, from one listing of the staging root.

        Only completed records whose id-named folder is in the staging root
        are looked at. Returns the names whose record was put back to
        transferring.
        """
        changed: List[str] = []
        dl_fd = root_fd = None
        try:
            try:
                dl_fd = open_downloads_dir(downloads)
                root_fd = open_staging_root(dl_fd)
            except StagingTrustError as e:
                if e.problem != "missing":
                    self.logger.warning(
                        "The staging folder cannot be trusted ({}); completed transfers and leftover staging "
                        "folders were not checked".format(e.problem))
                return changed
            try:
                with os.scandir(root_fd) as entries:
                    folder_ids = {entry.name for entry in entries
                                  if is_record_id(entry.name) and entry.is_dir(follow_symlinks=False)}
            except OSError as e:
                self.logger.warning("The staging folder could not be listed ({})".format(type(e).__name__))
                return changed

            record_ids = set()
            for name in self._ownership.owned_roots():
                record_id = self._ownership.record_id(name)
                if record_id is None:
                    continue
                record_ids.add(record_id)
                if name in skip or record_id not in folder_ids or self._ownership.phase(name) != "published":
                    continue
                try:
                    text = self._recover_one_published(name, record_id, downloads, root_fd)
                except Exception:
                    self.logger.exception("Startup recovery of '{}' failed".format(sanitize_log_value(name)))
                    continue
                if text is not None:
                    changed.append(name)
                    self.logger.info("Startup recovery of {}".format(text))

            orphans = len(folder_ids - record_ids)
            if orphans:
                self.logger.warning(
                    "{} staging folder(s) in {} belong to no transfer; they are kept and can be removed by "
                    "hand".format(orphans, os.path.join(downloads, Constants.TRANSFER_STAGING_DIR_NAME)))
            return changed
        finally:
            for fd in (root_fd, dl_fd):
                if fd is not None:
                    _close_quietly(fd)

    def _recover_one_published(self, name: str, record_id: str, downloads: str, root_fd: int) -> Optional[str]:
        """A completed record whose record folder exists; the log text when its record changed, else None."""
        sname = sanitize_log_value(name)
        try:
            rec_fd = open_record_dir(root_fd, record_id)
        except StagingTrustError as e:
            if e.problem != "missing":
                self.logger.warning(
                    "Staging folder of '{}' cannot be trusted ({}); its completed record is kept as it is".format(
                        sname, e.problem))
            return None
        try:
            _check_component(name)
            try:
                os.lstat(name, dir_fd=rec_fd)
                staged = True
            except FileNotFoundError:
                staged = False
            empty = False
            if not staged:
                with os.scandir(rec_fd) as entries:
                    empty = next(entries, None) is None
        finally:
            _close_quietly(rec_fd)
        if not staged:
            if empty:
                self._ownership.remove_vacant_staging_dir(name)
            return None
        destination = self._destination_exists(downloads, name)
        if not self._ownership.revert_lost_publication(name, REASON_COLLISION if destination else None):
            return None
        if destination:
            return ("'{}': recorded as moved but still in staging, and something else is in the downloads folder; "
                    "it is held".format(sname))
        return "'{}': recorded as moved but still in staging; it will be moved again".format(sname)
