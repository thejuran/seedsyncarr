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
"""

import ctypes
import errno
import logging
import os
import shutil
import stat
import sys
import uuid
from typing import Dict, List, NamedTuple, Optional

from common import Constants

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


def open_staging_root(downloads_fd: int, create: bool = False) -> int:
    """
    A descriptor of the staging root inside the downloads folder.

    With create the root is made when absent, and an existing app-owned root
    with other permission bits is set to 0700. The caller closes the result.
    """
    return _open_private_dir(downloads_fd, Constants.TRANSFER_STAGING_DIR_NAME,
                             create=create, tighten_existing=create)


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


def probe_no_replace(downloads_dir: str) -> bool:
    """
    Whether the no-replace move works in the downloads folder's filesystem.

    Inside a fresh probe folder under the staging root: moving a file onto
    another must fail with EEXIST and leave both, and moving it to a free name
    must succeed. Any other result, and any error, answers False; nothing is
    raised. The probe folder is always removed, and so is the staging root
    when it did not exist before the probe.
    """
    dl_fd = root_fd = probe_fd = None
    probe_name = None
    root_was_absent = False
    try:
        dl_fd = open_downloads_dir(downloads_dir)
        root_was_absent = not _exists_at(dl_fd, Constants.TRANSFER_STAGING_DIR_NAME)
        root_fd = open_staging_root(dl_fd, create=True)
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
            if root_was_absent:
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
