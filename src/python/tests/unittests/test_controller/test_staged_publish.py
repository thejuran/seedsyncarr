"""
Tests for the publication primitives: the no-replace move, its startup probe,
the move-error mapping, the descriptor chain to a transfer's private staging
folder and the link-refusing capture of a staged tree; and for the publisher
that moves a finished staged release into the downloads folder.

Every test runs against real temporary folders.
"""

import errno
import importlib
import itertools
import os
import shutil
import stat
import sys
import tempfile
import time
import unittest
import uuid
from unittest.mock import MagicMock, patch

from common import Constants, sanitize_log_value
from controller import staged_publish
from controller.controller_persist import ControllerPersist
from controller.root_reservation import RootReservations
from controller.transfer_ownership import REASON_UNOWNED_PREFIX, TransferOwnership

from tests.unittests.test_controller.staging_support import seed_staged, staged_path
from tests.unittests.test_controller.test_transfer_ownership import BaseTransferOwnershipTestCase


DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY
STAGING = getattr(Constants, "TRANSFER_STAGING_DIR_NAME", ".seedsyncarr-transferring")

_REAL_OPEN = os.open
_REAL_CLOSE = os.close
_REAL_RMDIR = os.rmdir


class _DescriptorLog:
    """Counts the descriptors opened through os.open and closed through os.close."""

    def __init__(self, open_fn=None):
        self.opened = []
        self.closed = []
        self._open_fn = open_fn or _REAL_OPEN

    def open(self, *args, **kwargs):
        fd = self._open_fn(*args, **kwargs)
        self.opened.append(fd)
        return fd

    def close(self, fd):
        self.closed.append(fd)
        return _REAL_CLOSE(fd)

    def patches(self):
        return patch.object(os, "open", self.open), patch.object(os, "close", self.close)


def _mode(path):
    return stat.S_IMODE(os.lstat(path).st_mode)


def _write(path, data=b"x" * 10):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)
    return path


def _snapshot(path):
    """What is at path, for an unchanged-before-and-after comparison."""
    st = os.lstat(path)
    if stat.S_ISLNK(st.st_mode):
        return ("link", st.st_ino, os.readlink(path))
    if stat.S_ISDIR(st.st_mode):
        return ("dir", st.st_ino, sorted(os.listdir(path)))
    with open(path, "rb") as f:
        return ("file", st.st_ino, f.read())


def test_staging_constant():
    assert Constants.TRANSFER_STAGING_DIR_NAME == ".seedsyncarr-transferring"
    assert not Constants.TRANSFER_STAGING_DIR_NAME.startswith(Constants.EXTRACT_STAGING_DIR_NAME)


class _TempCase(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def _dirfd(self, path):
        fd = os.open(path, DIR_FLAGS)
        self.addCleanup(self._close_quietly, fd)
        return fd

    @staticmethod
    def _close_quietly(fd):
        try:
            os.close(fd)
        except OSError:
            pass

    def _umask(self, value):
        old = os.umask(value)
        self.addCleanup(os.umask, old)


class TestNoReplaceRename(_TempCase):

    def setUp(self):
        super().setUp()
        self.fd = self._dirfd(self.tmp)

    def _p(self, name):
        return os.path.join(self.tmp, name)

    def _assert_refused(self, src, dst, allowed=(errno.EEXIST,)):
        src_before = _snapshot(self._p(src))
        dst_before = _snapshot(self._p(dst))
        with self.assertRaises(OSError) as cm:
            staged_publish.no_replace_rename(self.fd, src, self.fd, dst)
        self.assertIn(cm.exception.errno, allowed)
        self.assertEqual(src_before, _snapshot(self._p(src)))
        self.assertEqual(dst_before, _snapshot(self._p(dst)))

    def test_moves_file_when_destination_absent(self):
        _write(self._p("a"), b"hello")
        staged_publish.no_replace_rename(self.fd, "a", self.fd, "b")
        self.assertFalse(os.path.lexists(self._p("a")))
        with open(self._p("b"), "rb") as f:
            self.assertEqual(b"hello", f.read())

    def test_moves_folder_and_keeps_inode(self):
        _write(self._p("Pack/e1.mkv"))
        dir_ino = os.stat(self._p("Pack")).st_ino
        file_ino = os.stat(self._p("Pack/e1.mkv")).st_ino
        other = os.path.join(self.tmp, "other")
        os.mkdir(other)
        other_fd = self._dirfd(other)
        staged_publish.no_replace_rename(self.fd, "Pack", other_fd, "Pack")
        self.assertFalse(os.path.lexists(self._p("Pack")))
        self.assertEqual(dir_ino, os.stat(os.path.join(other, "Pack")).st_ino)
        self.assertEqual(file_ino, os.stat(os.path.join(other, "Pack", "e1.mkv")).st_ino)

    def test_refuses_existing_file(self):
        _write(self._p("a"), b"new")
        _write(self._p("b"), b"old")
        self._assert_refused("a", "b")

    def test_refuses_existing_folder(self):
        _write(self._p("src/e1.mkv"), b"new")
        _write(self._p("dst/e1.mkv"), b"old")
        self._assert_refused("src", "dst", allowed=(errno.EEXIST, errno.ENOTEMPTY))

    def test_refuses_empty_folder(self):
        _write(self._p("src/e1.mkv"))
        os.mkdir(self._p("dst"))
        self._assert_refused("src", "dst")

    def test_refuses_file_onto_empty_folder(self):
        _write(self._p("a"))
        os.mkdir(self._p("dst"))
        self._assert_refused("a", "dst")

    def test_refuses_dangling_symlink(self):
        _write(self._p("a"))
        os.symlink(os.path.join(self.tmp, "nowhere"), self._p("b"))
        self._assert_refused("a", "b")

    def test_unavailable_raises_enosys(self):
        _write(self._p("a"), b"keep")
        before = _snapshot(self._p("a"))
        with patch.object(staged_publish, "_fn", None):
            with self.assertRaises(OSError) as cm:
                staged_publish.no_replace_rename(self.fd, "a", self.fd, "b")
        self.assertEqual(errno.ENOSYS, cm.exception.errno)
        self.assertEqual(before, _snapshot(self._p("a")))
        self.assertFalse(os.path.lexists(self._p("b")))

    def test_platform_binding(self):
        if sys.platform.startswith("linux"):
            self.assertIsNotNone(staged_publish._fn)
            self.assertEqual(1, staged_publish._flag)
        elif sys.platform == "darwin":
            self.assertIsNotNone(staged_publish._fn)
            self.assertEqual(0x4, staged_publish._flag)
        else:
            self.assertIsNone(staged_publish._fn)


class TestProbe(_TempCase):

    def _root(self):
        return os.path.join(self.tmp, STAGING)

    def _make_root(self):
        os.mkdir(self._root(), 0o700)
        os.chmod(self._root(), 0o700)

    def _probe_entries(self):
        if not os.path.isdir(self._root()) or os.path.islink(self._root()):
            return []
        return [n for n in os.listdir(self._root()) if n.startswith(".probe-")]

    def test_probe_true_and_leaves_nothing(self):
        self._make_root()
        self.assertTrue(staged_publish.probe_no_replace(self.tmp))
        self.assertEqual([], self._probe_entries())

    def test_probe_removes_root_it_created(self):
        self.assertTrue(staged_publish.probe_no_replace(self.tmp))
        self.assertFalse(os.path.lexists(self._root()))

    def test_probe_keeps_existing_root(self):
        self._make_root()
        record = os.path.join(self._root(), uuid.uuid4().hex)
        os.mkdir(record, 0o700)
        self.assertTrue(staged_publish.probe_no_replace(self.tmp))
        self.assertTrue(os.path.isdir(self._root()))
        self.assertTrue(os.path.isdir(record))
        self.assertEqual([], self._probe_entries())

    def test_probe_false_when_unavailable(self):
        self._make_root()
        with patch.object(staged_publish, "_fn", None):
            self.assertFalse(staged_publish.probe_no_replace(self.tmp))
        self.assertEqual([], self._probe_entries())

    def test_probe_false_when_move_replaces(self):
        self._make_root()
        with patch.object(staged_publish, "no_replace_rename", lambda *a: None):
            self.assertFalse(staged_publish.probe_no_replace(self.tmp))
        self.assertEqual([], self._probe_entries())

    def test_probe_false_on_einval(self):
        self._make_root()

        def fail(*args):
            raise OSError(errno.EINVAL, "x")

        with patch.object(staged_publish, "no_replace_rename", fail):
            self.assertFalse(staged_publish.probe_no_replace(self.tmp))
        self.assertEqual([], self._probe_entries())

    def test_probe_false_when_root_unwritable(self):
        _write(self._root(), b"not a folder")
        self.assertFalse(staged_publish.probe_no_replace(self.tmp))
        with open(self._root(), "rb") as f:
            self.assertEqual(b"not a folder", f.read())

    def test_probe_false_when_root_is_symlink(self):
        target = os.path.join(self.tmp, "elsewhere")
        os.mkdir(target, 0o700)
        os.symlink(target, self._root())
        self.assertFalse(staged_publish.probe_no_replace(self.tmp))
        self.assertEqual([], os.listdir(target))
        self.assertTrue(os.path.islink(self._root()))

    def test_probe_false_without_downloads_folder(self):
        missing = os.path.join(self.tmp, "missing")
        self.assertFalse(staged_publish.probe_no_replace(missing))
        self.assertFalse(os.path.lexists(missing))

    def test_probe_created_root_is_0700(self):
        self._umask(0)

        def keep_root(path, *args, **kwargs):
            if path == STAGING:
                return None
            return _REAL_RMDIR(path, *args, **kwargs)

        with patch.object(os, "rmdir", keep_root):
            self.assertTrue(staged_publish.probe_no_replace(self.tmp))
        self.assertTrue(os.path.isdir(self._root()))
        self.assertEqual(0o700, _mode(self._root()))
        self.assertEqual([], self._probe_entries())


class TestStagingChain(_TempCase):

    def setUp(self):
        super().setUp()
        self.dl_fd = self._dirfd(self.tmp)
        self.id = uuid.uuid4().hex
        self.root = os.path.join(self.tmp, STAGING)
        self.record = os.path.join(self.root, self.id)

    def _make_chain(self):
        os.mkdir(self.root)
        os.chmod(self.root, 0o700)
        os.mkdir(self.record)
        os.chmod(self.record, 0o700)

    def _problem(self, fn, *args, **kwargs):
        with self.assertRaises(staged_publish.StagingTrustError) as cm:
            fn(*args, **kwargs)
        return cm.exception.problem

    def _root_fd(self):
        fd = staged_publish.open_staging_root(self.dl_fd)
        self.addCleanup(self._close_quietly, fd)
        return fd

    def test_create_makes_root_and_record_0700(self):
        self._umask(0)
        root_fd = staged_publish.open_staging_root(self.dl_fd, create=True)
        try:
            rec_fd = staged_publish.open_record_dir(root_fd, self.id, create=True)
            os.close(rec_fd)
        finally:
            os.close(root_fd)
        self.assertEqual(0o700, _mode(self.root))
        self.assertEqual(0o700, _mode(self.record))

    def test_create_with_restrictive_umask_still_0700(self):
        self._umask(0o277)
        root_fd = staged_publish.open_staging_root(self.dl_fd, create=True)
        try:
            os.close(staged_publish.open_record_dir(root_fd, self.id, create=True))
        finally:
            os.close(root_fd)
        self.assertEqual(0o700, _mode(self.root))
        self.assertEqual(0o700, _mode(self.record))

    def test_open_existing_chain(self):
        self._make_chain()
        root_fd = staged_publish.open_staging_root(self.dl_fd)
        try:
            rec_fd = staged_publish.open_record_dir(root_fd, self.id)
            try:
                self.assertEqual(os.stat(self.record).st_ino, os.fstat(rec_fd).st_ino)
            finally:
                os.close(rec_fd)
            self.assertEqual(os.stat(self.root).st_ino, os.fstat(root_fd).st_ino)
        finally:
            os.close(root_fd)

    def test_root_missing(self):
        self.assertEqual("missing", self._problem(staged_publish.open_staging_root, self.dl_fd))

    def test_root_is_symlink(self):
        target = os.path.join(self.tmp, "decoy")
        _write(os.path.join(target, self.id, "x"))
        os.chmod(target, 0o700)
        before = _snapshot(target)
        os.symlink(target, self.root)
        self.assertEqual("symlink", self._problem(staged_publish.open_staging_root, self.dl_fd))
        self.assertEqual("symlink", self._problem(staged_publish.open_staging_root, self.dl_fd, create=True))
        self.assertEqual(before, _snapshot(target))
        self.assertEqual(0o700, _mode(target))

    def test_root_is_file(self):
        _write(self.root)
        self.assertEqual("wrong_type", self._problem(staged_publish.open_staging_root, self.dl_fd))
        self.assertEqual("wrong_type", self._problem(staged_publish.open_staging_root, self.dl_fd, create=True))

    def test_record_is_symlink(self):
        self._make_chain()
        os.rmdir(self.record)
        target = os.path.join(self.tmp, "decoy")
        os.mkdir(target, 0o700)
        os.symlink(target, self.record)
        root_fd = self._root_fd()
        self.assertEqual("symlink", self._problem(staged_publish.open_record_dir, root_fd, self.id))

    def test_record_is_file(self):
        self._make_chain()
        os.rmdir(self.record)
        _write(self.record)
        root_fd = self._root_fd()
        self.assertEqual("wrong_type", self._problem(staged_publish.open_record_dir, root_fd, self.id))
        self.assertEqual("wrong_type",
                         self._problem(staged_publish.open_record_dir, root_fd, self.id, create=True))

    def test_record_missing(self):
        self._make_chain()
        os.rmdir(self.record)
        root_fd = self._root_fd()
        self.assertEqual("missing", self._problem(staged_publish.open_record_dir, root_fd, self.id))

    def test_root_wrong_mode_refused_without_create(self):
        self._make_chain()
        os.chmod(self.root, 0o755)
        self.assertEqual("wrong_mode", self._problem(staged_publish.open_staging_root, self.dl_fd))
        self.assertEqual(0o755, _mode(self.root))

    def test_root_wrong_mode_tightened_with_create(self):
        self._make_chain()
        os.chmod(self.root, 0o755)
        fd = staged_publish.open_staging_root(self.dl_fd, create=True)
        os.close(fd)
        self.assertEqual(0o700, _mode(self.root))

    def test_record_wrong_mode_refused_even_with_create(self):
        self._make_chain()
        os.chmod(self.record, 0o750)
        root_fd = self._root_fd()
        self.assertEqual("wrong_mode", self._problem(staged_publish.open_record_dir, root_fd, self.id))
        self.assertEqual("wrong_mode",
                         self._problem(staged_publish.open_record_dir, root_fd, self.id, create=True))
        self.assertEqual(0o750, _mode(self.record))

    def test_wrong_owner_refused(self):
        self._make_chain()
        os.chmod(self.root, 0o750)
        other = os.geteuid() + 1
        with patch.object(os, "geteuid", return_value=other):
            self.assertEqual("wrong_owner", self._problem(staged_publish.open_staging_root, self.dl_fd))
            self.assertEqual("wrong_owner",
                             self._problem(staged_publish.open_staging_root, self.dl_fd, create=True))
        self.assertEqual(0o750, _mode(self.root))
        os.chmod(self.root, 0o700)
        os.chmod(self.record, 0o750)
        root_fd = self._root_fd()
        with patch.object(os, "geteuid", return_value=other):
            self.assertEqual("wrong_owner", self._problem(staged_publish.open_record_dir, root_fd, self.id))
            self.assertEqual("wrong_owner",
                             self._problem(staged_publish.open_record_dir, root_fd, self.id, create=True))
        self.assertEqual(0o750, _mode(self.record))

    def test_bad_record_id(self):
        os.mkdir(self.root, 0o700)
        os.chmod(self.root, 0o700)
        root_fd = self._root_fd()
        for bad in ("", "../x", "A" * 32, "a" * 31):
            for create in (False, True):
                self.assertEqual("bad_id",
                                 self._problem(staged_publish.open_record_dir, root_fd, bad, create=create))
        self.assertEqual([], os.listdir(self.root))
        self.assertFalse(os.path.lexists(os.path.join(self.tmp, "x")))

    def test_root_swapped_for_symlink_after_open_does_not_redirect(self):
        self._make_chain()
        _write(os.path.join(self.record, "x"), b"real")
        original_ino = os.stat(self.record).st_ino
        root_fd = self._root_fd()
        decoy = os.path.join(self.tmp, "decoy")
        _write(os.path.join(decoy, self.id, "x"), b"decoy")
        os.chmod(decoy, 0o700)
        os.chmod(os.path.join(decoy, self.id), 0o700)
        decoy_ino = os.stat(os.path.join(decoy, self.id)).st_ino
        os.rename(self.root, os.path.join(self.tmp, "aside"))
        os.symlink(decoy, self.root)
        rec_fd = staged_publish.open_record_dir(root_fd, self.id)
        try:
            ino = os.fstat(rec_fd).st_ino
        finally:
            os.close(rec_fd)
        self.assertEqual(original_ino, ino)
        self.assertNotEqual(decoy_ino, ino)

    def test_record_swapped_for_symlink_before_open(self):
        self._make_chain()
        root_fd = self._root_fd()
        decoy = os.path.join(self.tmp, "decoy")
        os.mkdir(decoy, 0o700)
        os.rmdir(self.record)
        os.symlink(decoy, self.record)
        self.assertEqual("symlink", self._problem(staged_publish.open_record_dir, root_fd, self.id))

    def _count(self, fn, *args, **kwargs):
        log = _DescriptorLog()
        p_open, p_close = log.patches()
        with p_open, p_close:
            try:
                fd = fn(*args, **kwargs)
            except staged_publish.StagingTrustError:
                return log
        _REAL_CLOSE(fd)
        self.fail("expected a refusal")

    def test_descriptors_closed_on_failure(self):
        other = os.geteuid() + 1
        # Root missing.
        log = self._count(staged_publish.open_staging_root, self.dl_fd)
        self.assertEqual(len(log.opened), len(log.closed))
        # Root wrong mode, wrong owner.
        self._make_chain()
        os.chmod(self.root, 0o755)
        log = self._count(staged_publish.open_staging_root, self.dl_fd)
        self.assertEqual(len(log.opened), len(log.closed))
        with patch.object(os, "geteuid", return_value=other):
            log = self._count(staged_publish.open_staging_root, self.dl_fd, create=True)
        self.assertEqual(len(log.opened), len(log.closed))
        os.chmod(self.root, 0o700)
        root_fd = self._root_fd()
        # Record wrong mode, wrong owner, bad id, file, link.
        os.chmod(self.record, 0o750)
        for create in (False, True):
            log = self._count(staged_publish.open_record_dir, root_fd, self.id, create=create)
            self.assertEqual(len(log.opened), len(log.closed))
        with patch.object(os, "geteuid", return_value=other):
            log = self._count(staged_publish.open_record_dir, root_fd, self.id)
        self.assertEqual(len(log.opened), len(log.closed))
        log = self._count(staged_publish.open_record_dir, root_fd, "bad")
        self.assertEqual(len(log.opened), len(log.closed))
        os.rmdir(self.record)
        os.symlink(self.tmp, self.record)
        log = self._count(staged_publish.open_record_dir, root_fd, self.id)
        self.assertEqual(len(log.opened), len(log.closed))
        # Root a link.
        os.rename(self.root, os.path.join(self.tmp, "aside"))
        os.symlink(os.path.join(self.tmp, "aside"), self.root)
        log = self._count(staged_publish.open_staging_root, self.dl_fd, create=True)
        self.assertEqual(len(log.opened), len(log.closed))

    def test_is_record_id(self):
        self.assertTrue(staged_publish.is_record_id(uuid.uuid4().hex))
        self.assertFalse(staged_publish.is_record_id("a" * 31))
        self.assertFalse(staged_publish.is_record_id("a" * 33))
        self.assertFalse(staged_publish.is_record_id(uuid.uuid4().hex.upper()))
        self.assertFalse(staged_publish.is_record_id(12))
        self.assertFalse(staged_publish.is_record_id(None))

    def test_open_downloads_dir(self):
        fd = staged_publish.open_downloads_dir(self.tmp)
        try:
            self.assertEqual(os.stat(self.tmp).st_ino, os.fstat(fd).st_ino)
        finally:
            os.close(fd)
        self.assertEqual("missing",
                         self._problem(staged_publish.open_downloads_dir, os.path.join(self.tmp, "none")))


class TestClassify(unittest.TestCase):

    def _c(self, code):
        return staged_publish.classify_rename_error(OSError(code, "x"))

    def test_collision(self):
        for code in (errno.EEXIST, errno.ENOTEMPTY):
            self.assertEqual("collision", self._c(code))

    def test_unavailable(self):
        for code in (errno.EINVAL, errno.ENOSYS, errno.EPERM):
            self.assertEqual("safe_publish_unavailable", self._c(code))

    def test_failed(self):
        for code in (errno.EXDEV, errno.EACCES, errno.EIO, errno.ENOSPC):
            self.assertEqual("publish_failed", self._c(code))


class TestCaptureStagedTree(_TempCase):

    LIMIT = 1000

    def setUp(self):
        super().setUp()
        self.stage = os.path.join(self.tmp, uuid.uuid4().hex)
        os.mkdir(self.stage, 0o700)
        self.fd = self._dirfd(self.stage)

    def _p(self, rel):
        return os.path.join(self.stage, *rel.split("/"))

    def _capture(self, name, is_dir, limit=None, check_siblings=True):
        return staged_publish.capture_staged_tree(
            self.fd, name, is_dir, self.LIMIT if limit is None else limit, check_siblings=check_siblings)

    @staticmethod
    def _ident(path):
        st = os.lstat(path)
        return {"size": st.st_size, "mtime_ns": st.st_mtime_ns, "ino": st.st_ino, "dev": st.st_dev}

    def _assert_problem(self, problem, tree):
        self.assertFalse(tree.ok)
        self.assertEqual(problem, tree.problem)

    def test_single_file(self):
        path = _write(self._p("Movie.mkv"), b"abc")
        tree = self._capture("Movie.mkv", False)
        self.assertTrue(tree.ok)
        self.assertIsNone(tree.problem)
        self.assertEqual({"Movie.mkv": self._ident(path)}, tree.files)

    def test_folder_nested(self):
        a = _write(self._p("Pack/e1.mkv"))
        b = _write(self._p("Pack/Season 1/e2.mkv"))
        os.makedirs(self._p("Pack/empty/deeper"))
        tree = self._capture("Pack", True)
        self.assertTrue(tree.ok)
        self.assertEqual({"e1.mkv": self._ident(a), "Season 1/e2.mkv": self._ident(b)}, tree.files)

    def test_missing_root(self):
        self._assert_problem("missing", self._capture("Pack", True))
        self._assert_problem("missing", self._capture("Movie.mkv", False))

    def test_file_where_folder_expected(self):
        _write(self._p("Pack"))
        self._assert_problem("wrong_type", self._capture("Pack", True))

    def test_folder_where_file_expected(self):
        os.mkdir(self._p("Movie.mkv"))
        self._assert_problem("wrong_type", self._capture("Movie.mkv", False))

    def test_root_is_symlink(self):
        target = os.path.join(self.tmp, "real")
        _write(os.path.join(target, "e1.mkv"))
        os.symlink(target, self._p("Pack"))
        self._assert_problem("symlink", self._capture("Pack", True))
        os.symlink(os.path.join(target, "e1.mkv"), self._p("Movie.mkv"))
        self._assert_problem("symlink", self._capture("Movie.mkv", False, check_siblings=False))

    def test_symlink_inside(self):
        outside = _write(os.path.join(self.tmp, "outside.mkv"))
        _write(self._p("Pack/e1.mkv"))
        os.symlink(outside, self._p("Pack/link.mkv"))
        self._assert_problem("symlink", self._capture("Pack", True))
        os.remove(self._p("Pack/link.mkv"))
        os.symlink(os.path.join(self.tmp, "nowhere"), self._p("Pack/Season 1"))
        self._assert_problem("symlink", self._capture("Pack", True))

    def test_fifo_inside(self):
        _write(self._p("Pack/e1.mkv"))
        os.mkfifo(self._p("Pack/pipe"))
        self._assert_problem("special", self._capture("Pack", True))

    def test_fifo_as_single_file(self):
        os.mkfifo(self._p("Movie.mkv"))
        self._assert_problem("special", self._capture("Movie.mkv", False))

    def test_leftover_temp_inside(self):
        _write(self._p("Pack/e1.mkv.lftp"))
        self._assert_problem("leftover", self._capture("Pack", True))

    def test_leftover_status_inside(self):
        _write(self._p("Pack/Season 1/e1.mkv.lftp-pget-status"))
        self._assert_problem("leftover", self._capture("Pack", True))

    def test_leftover_beside_single_file(self):
        _write(self._p("Movie.mkv"))
        _write(self._p("Movie.mkv.lftp"))
        self._assert_problem("leftover", self._capture("Movie.mkv", False))

    def test_unexpected_sibling_single_file(self):
        _write(self._p("Movie.mkv"))
        _write(self._p("notes.txt"))
        self._assert_problem("unexpected", self._capture("Movie.mkv", False))

    def test_unexpected_sibling_folder_release(self):
        _write(self._p("Pack/e1.mkv"))
        _write(self._p("Other/e1.mkv"))
        self._assert_problem("unexpected", self._capture("Pack", True))

    def test_unexpected_subfolder_sibling(self):
        _write(self._p("Movie.mkv"))
        os.mkdir(self._p("extra"))
        self._assert_problem("unexpected", self._capture("Movie.mkv", False))

    def test_unexpected_empty_file_sibling(self):
        _write(self._p("Pack/e1.mkv"))
        _write(self._p("empty"), b"")
        self._assert_problem("unexpected", self._capture("Pack", True))

    def test_check_siblings_false_ignores_siblings(self):
        a = _write(self._p("Pack/e1.mkv"))
        _write(self._p("Other/e1.mkv"))
        _write(self._p("notes.txt"))
        m = _write(self._p("Movie.mkv"))
        _write(self._p("Movie.mkv.lftp"))
        tree = self._capture("Pack", True, check_siblings=False)
        self.assertTrue(tree.ok)
        self.assertEqual({"e1.mkv": self._ident(a)}, tree.files)
        tree = self._capture("Movie.mkv", False, check_siblings=False)
        self.assertTrue(tree.ok)
        self.assertEqual({"Movie.mkv": self._ident(m)}, tree.files)

    def test_over_limit(self):
        for i in range(6):
            _write(self._p("Pack/e{}.mkv".format(i)))
        self._assert_problem("too_many", self._capture("Pack", True, limit=5))
        self.assertTrue(self._capture("Pack", True, limit=6).ok)

    def _logged_capture(self, name, is_dir, **kwargs):
        log = _DescriptorLog()
        p_open, p_close = log.patches()
        with p_open, p_close:
            tree = self._capture(name, is_dir, **kwargs)
        return log, tree

    def test_descriptors_closed(self):
        _write(self._p("Pack/e1.mkv"))
        _write(self._p("Pack/Season 1/e2.mkv"))
        log, tree = self._logged_capture("Pack", True)
        self.assertTrue(tree.ok)
        self.assertGreater(len(log.opened), 0)
        self.assertEqual(len(log.opened), len(log.closed))

        os.symlink(os.path.join(self.tmp, "nowhere"), self._p("Pack/Season 1/link"))
        log, tree = self._logged_capture("Pack", True)
        self.assertEqual("symlink", tree.problem)
        self.assertEqual(len(log.opened), len(log.closed))
        os.remove(self._p("Pack/Season 1/link"))

        os.mkfifo(self._p("Pack/Season 1/pipe"))
        log, tree = self._logged_capture("Pack", True)
        self.assertEqual("special", tree.problem)
        self.assertEqual(len(log.opened), len(log.closed))
        os.remove(self._p("Pack/Season 1/pipe"))

        log, tree = self._logged_capture("Pack", True, limit=2)
        self.assertEqual("too_many", tree.problem)
        self.assertEqual(len(log.opened), len(log.closed))

    def test_swapped_subfolder_is_unreadable(self):
        _write(self._p("Pack/e1.mkv"))
        _write(self._p("Pack/Season 1/e2.mkv"))

        def fake(path, flags, *args, **kwargs):
            if path == "Season 1":
                raise OSError(errno.ELOOP, "Too many levels of symbolic links")
            return _REAL_OPEN(path, flags, *args, **kwargs)

        log = _DescriptorLog(open_fn=fake)
        p_open, p_close = log.patches()
        with p_open, p_close:
            tree = self._capture("Pack", True)
        self._assert_problem("unreadable", tree)
        self.assertEqual(len(log.opened), len(log.closed))


# The publisher

_REAL_NO_REPLACE_RENAME = staged_publish.no_replace_rename
_REAL_CAPTURE = staged_publish.capture_staged_tree
_REAL_FSYNC_DIR_FD = staged_publish.fsync_dir_fd
_REAL_OS_FSYNC = os.fsync
_COMMON_PERSIST = importlib.import_module("common.persist")
_REAL_FSYNC_DIRECTORY = _COMMON_PERSIST._fsync_directory

_FRESH = object()


class _Saver:
    """A persist callback that notes its label in a shared call list and can be made to raise."""

    def __init__(self, calls, label, persist):
        self.calls = calls
        self.label = label
        self.persist = persist
        self.n = 0
        self.fail_on = set()
        self.fail_always = False
        self.saved = []

    def __call__(self):
        self.n += 1
        self.calls.append(self.label)
        if self.fail_always or self.n in self.fail_on:
            raise OSError(errno.EIO, "save failed")
        self.saved.append(self.persist.to_str())


class _Clock:
    """A monotonic clock the test moves by hand; starts far after any real reading."""

    def __init__(self):
        self.now = time.monotonic() + 100_000.0

    def __call__(self):
        return self.now


class TestStagedPublisher(BaseTransferOwnershipTestCase):
    """The publication protocol of StagedPublisher.try_publish (D-29, D-34..D-39, D-42, D-43, D-50, D-53)."""

    FILE = "Movie.mkv"
    PACK = "Pack"
    PACK_FILES = {"e1.mkv": b"a" * 6, "Season 1/e2.mkv": b"b" * 4}
    PACK_REMOTE = {"e1.mkv": 6, "Season 1/e2.mkv": 4}
    FILE_REMOTE = {"Movie.mkv": 10}

    def setUp(self):
        super().setUp()
        self.calls = []
        self.ordinary = _Saver(self.calls, "persist", self.persist)
        self.strict = _Saver(self.calls, "strict", self.persist)
        self.reservations = RootReservations()
        self.pub_logger = MagicMock()
        self._scan_ids = itertools.count(1)
        self._build()
        spacing = patch.object(staged_publish, "_RECHECK_SECONDS", 0.0)
        spacing.start()
        self.addCleanup(spacing.stop)
        self.assertTrue(self.pub.probe())
        # Installed after the probe, so only moves made from here on are seen.
        self.renamed = []
        self.rename_errors = {}
        self.rename_hooks = {}
        mover = patch.object(staged_publish, "no_replace_rename", self._rename)
        mover.start()
        self.addCleanup(mover.stop)

    # Helpers

    def _build(self, strict=True, strict_callback=None):
        callback = (strict_callback or self.strict) if strict else None
        self.own = TransferOwnership(self.context, self.persist, self.logger,
                                     persist_callback=self.ordinary, strict_persist_callback=callback)
        self.pub = staged_publish.StagedPublisher(self.context, self.own, self.persist, self.reservations,
                                                  self.pub_logger)
        self.pub_log = self.pub_logger.getChild.return_value

    def _rename(self, src_fd, src_name, dst_fd, dst_name):
        self.renamed.append(src_name)
        self.calls.append("rename")
        hook = self.rename_hooks.get(src_name)
        if hook is not None:
            hook()
        error = self.rename_errors.get(src_name)
        if error is not None:
            raise error
        return _REAL_NO_REPLACE_RENAME(src_fd, src_name, dst_fd, dst_name)

    def _evidence(self, remote_files, idle=True, remote_ok=True, too_many=False, scan_id=_FRESH):
        if scan_id is _FRESH:
            scan_id = float(next(self._scan_ids))
        return staged_publish.PublishEvidence(idle=idle, remote_ok=remote_ok, remote_files=remote_files,
                                              too_many=too_many, remote_scan_id=scan_id)

    def _file_ev(self, **kwargs):
        return self._evidence(dict(self.FILE_REMOTE), **kwargs)

    def _pack_ev(self, **kwargs):
        return self._evidence(dict(self.PACK_REMOTE), **kwargs)

    def _publish_twice(self, name, evidence):
        self.pub.try_publish(name, evidence)
        return self.pub.try_publish(name, evidence)

    def _seed_file(self, name=None, data=b"m" * 10):
        return seed_staged(self.persist, self.tmp, name or self.FILE, False, files=data)

    def _seed_pack(self, name=None, files=None):
        return seed_staged(self.persist, self.tmp, name or self.PACK, True,
                           files=dict(self.PACK_FILES) if files is None else files)

    def _staged(self, record_id, *parts):
        return staged_path(self.tmp, record_id, *parts)

    def _staging_root(self):
        return os.path.join(self.tmp, Constants.TRANSFER_STAGING_DIR_NAME)

    def _dl(self, *parts):
        return os.path.join(self.tmp, *parts)

    def _rec(self, name):
        return self.persist.ownership_get(name)

    @staticmethod
    def _lident(path):
        st = os.lstat(path)
        return {"size": st.st_size, "mtime_ns": st.st_mtime_ns, "ino": st.st_ino, "dev": st.st_dev}

    def _with_run(self, ident):
        result = dict(ident)
        result["run"] = self.own._run_id
        return result

    @staticmethod
    def _saved_record(saved, name):
        return ControllerPersist.from_str(saved).ownership_get(name)

    def _assert_not_published(self, name, record_id, held=None):
        """Nothing moved, nothing recorded, the release still staged in phase transferring."""
        record = self._rec(name)
        self.assertEqual("transferring", record["phase"])
        self.assertEqual(held, record["held_reason"])
        self.assertEqual({}, record["files"])
        self.assertEqual({}, record["pending_files"])
        self.assertFalse(record["complete"])
        self.assertFalse(os.path.lexists(self._dl(name)))
        self.assertTrue(os.path.lexists(self._staged(record_id, name)))

    def _assert_held(self, name, record_id, reason, outcome):
        self.assertEqual(staged_publish.HELD, outcome)
        self.assertEqual(reason, self.own.held_reason(name))
        self._assert_not_published(name, record_id, held=reason)
        self.assertNotIn(name, self.renamed)
        self.assertTrue(self.ordinary.saved, "the held reason was not saved")
        self.assertEqual(reason, self._saved_record(self.ordinary.saved[-1], name)["held_reason"])

    def _assert_waiting(self, name, record_id, outcome):
        self.assertEqual(staged_publish.WAITING, outcome)
        self._assert_not_published(name, record_id, held=None)
        self.assertNotIn(name, self.renamed)

    def _decoy_with(self, record_id=None, name=None, data=b"m" * 10):
        """A folder outside the downloads folder holding a release that would match."""
        decoy = os.path.join(self.parent, "decoy-" + uuid.uuid4().hex)
        os.mkdir(decoy)
        os.chmod(decoy, 0o700)
        inner = decoy
        if record_id is not None:
            inner = os.path.join(decoy, record_id)
            os.mkdir(inner)
            os.chmod(inner, 0o700)
        with open(os.path.join(inner, name or self.FILE), "wb") as f:
            f.write(data)
        return decoy

    @staticmethod
    def _tree_snapshot(path):
        result = {}
        for dirpath, dirnames, filenames in os.walk(path):
            for fname in filenames:
                full = os.path.join(dirpath, fname)
                with open(full, "rb") as f:
                    result[os.path.relpath(full, path)] = (os.lstat(full).st_ino, f.read())
            for dname in dirnames:
                result[os.path.relpath(os.path.join(dirpath, dname), path) + "/"] = None
        return result

    @staticmethod
    def _fail_fsync_of(path):
        """fsync_dir_fd side effect raising for the folder at path (matched by inode), real otherwise."""
        target = os.lstat(path).st_ino

        def fake(fd):
            if os.fstat(fd).st_ino == target:
                raise OSError(errno.EIO, "sync failed")
            return _REAL_FSYNC_DIR_FD(fd)
        return fake

    @staticmethod
    def _failing_on(calls_to_fail, real):
        state = {"n": 0}

        def fake(*args, **kwargs):
            state["n"] += 1
            if state["n"] in calls_to_fail:
                raise OSError(errno.EIO, "sync failed")
            return real(*args, **kwargs)
        return fake

    # Contract

    def test_outcome_constants(self):
        self.assertEqual("published", staged_publish.PUBLISHED)
        self.assertEqual("waiting", staged_publish.WAITING)
        self.assertEqual("held", staged_publish.HELD)
        self.assertEqual("busy", staged_publish.BUSY)

    def test_publish_evidence_fields(self):
        self.assertEqual(("idle", "remote_ok", "remote_files", "too_many", "remote_scan_id"),
                         staged_publish.PublishEvidence._fields)

    # Happy path

    def test_publishes_single_file(self):
        rid = self._seed_file()
        before = self._lident(self._staged(rid, self.FILE))
        self.assertEqual(staged_publish.PUBLISHED, self._publish_twice(self.FILE, self._file_ev()))
        self.assertEqual(before["ino"], os.lstat(self._dl(self.FILE)).st_ino)
        self.assertFalse(os.path.lexists(self._staged(rid)))
        record = self._rec(self.FILE)
        self.assertTrue(record["complete"])
        self.assertEqual("published", record["phase"])
        self.assertEqual({self.FILE: self._with_run(before)}, record["files"])
        self.assertIsNone(self.own.content_reason(self.FILE))

    def test_publishes_folder(self):
        rid = self._seed_pack()
        folder_ino = os.lstat(self._staged(rid, self.PACK)).st_ino
        self.assertEqual(staged_publish.PUBLISHED, self._publish_twice(self.PACK, self._pack_ev()))
        self.assertEqual(folder_ino, os.lstat(self._dl(self.PACK)).st_ino)
        self.assertTrue(os.path.isfile(self._dl(self.PACK, "e1.mkv")))
        self.assertTrue(os.path.isfile(self._dl(self.PACK, "Season 1", "e2.mkv")))
        self.assertEqual({"e1.mkv", "Season 1/e2.mkv"}, set(self._rec(self.PACK)["files"]))
        self.assertIsNone(self.own.content_reason(self.PACK))

    def test_first_idle_check_waits(self):
        rid = self._seed_file()
        self._assert_waiting(self.FILE, rid, self.pub.try_publish(self.FILE, self._file_ev()))

    def test_persist_called_before_and_after_move(self):
        self._seed_file()
        seen = {}

        def strict_cb():
            if "state" not in seen:
                seen["state"] = self.persist.to_str()
                seen["dest_exists"] = os.path.lexists(self._dl(self.FILE))
            self.strict()
        self._build(strict_callback=strict_cb)
        self.assertTrue(self.pub.probe())
        self.calls.clear()
        self.renamed.clear()
        self.assertEqual(staged_publish.PUBLISHED, self._publish_twice(self.FILE, self._file_ev()))
        self.assertEqual(["strict", "rename", "strict"], [c for c in self.calls if c != "persist"])
        self.assertEqual("strict", self.calls[0])
        saved = self._saved_record(seen["state"], self.FILE)
        self.assertEqual("publishing", saved["phase"])
        self.assertEqual({self.FILE}, set(saved["pending_files"]))
        self.assertFalse(seen["dest_exists"])

    def test_publication_gate_saves_never_use_the_ordinary_callback(self):
        with self.subTest("ordinary failing, strict healthy"):
            self.ordinary.fail_always = True
            self._seed_file()
            self.assertEqual(staged_publish.PUBLISHED, self._publish_twice(self.FILE, self._file_ev()))
        with self.subTest("strict failing, ordinary healthy"):
            self.ordinary.fail_always = False
            self.strict.fail_always = True
            rid = self._seed_file(name="Other.mkv")
            ev = self._evidence({"Other.mkv": 10})
            for _ in range(4):
                self.assertEqual(staged_publish.WAITING, self.pub.try_publish("Other.mkv", ev))
            self._assert_not_published("Other.mkv", rid)

    # Not ready

    def test_not_idle_resets_count(self):
        rid = self._seed_file()
        self.assertEqual(staged_publish.WAITING, self.pub.try_publish(self.FILE, self._file_ev()))
        self.assertEqual(staged_publish.WAITING, self.pub.try_publish(self.FILE, self._file_ev(idle=False)))
        self._assert_waiting(self.FILE, rid, self.pub.try_publish(self.FILE, self._file_ev()))

    def test_stopped_never_published(self):
        rid = self._seed_file()
        self.persist.stopped_file_names.add(self.FILE)
        for _ in range(4):
            self._assert_waiting(self.FILE, rid, self.pub.try_publish(self.FILE, self._file_ev()))

    def test_missing_file_waits(self):
        rid = self._seed_pack()
        os.remove(self._staged(rid, self.PACK, "Season 1", "e2.mkv"))
        self._assert_waiting(self.PACK, rid, self._publish_twice(self.PACK, self._pack_ev()))

    def test_smaller_file_waits(self):
        rid = self._seed_pack(files={"e1.mkv": b"a" * 3, "Season 1/e2.mkv": b"b" * 4})
        self._assert_waiting(self.PACK, rid, self._publish_twice(self.PACK, self._pack_ev()))

    def test_leftover_temp_waits(self):
        files = dict(self.PACK_FILES)
        files["e1.mkv.lftp"] = b"t" * 2
        rid = self._seed_pack(files=files)
        self._assert_waiting(self.PACK, rid, self._publish_twice(self.PACK, self._pack_ev()))

    def test_leftover_status_waits(self):
        files = dict(self.PACK_FILES)
        files["e1.mkv.lftp-pget-status"] = b"s"
        rid = self._seed_pack(files=files)
        self._assert_waiting(self.PACK, rid, self._publish_twice(self.PACK, self._pack_ev()))

    def test_single_file_still_temp_waits(self):
        rid = self._seed_file()
        os.rename(self._staged(rid, self.FILE), self._staged(rid, self.FILE + ".lftp"))
        self.assertEqual(staged_publish.WAITING, self._publish_twice(self.FILE, self._file_ev()))
        self.assertIsNone(self.own.held_reason(self.FILE))
        self.assertEqual("transferring", self._rec(self.FILE)["phase"])
        self.assertFalse(os.path.lexists(self._dl(self.FILE)))
        self.assertTrue(os.path.exists(self._staged(rid, self.FILE + ".lftp")))
        self.assertNotIn(self.FILE, self.renamed)

    def test_remote_not_ok_waits(self):
        rid = self._seed_file()
        self._assert_waiting(self.FILE, rid, self._publish_twice(self.FILE, self._file_ev(remote_ok=False)))

    def test_safe_publish_off_waits(self):
        rid = self._seed_file()
        self.own.set_safe_publish_available(False)
        with patch.object(staged_publish, "probe_no_replace", return_value=False):
            for _ in range(3):
                self._assert_waiting(self.FILE, rid, self.pub.try_publish(self.FILE, self._file_ev()))
        self.assertEqual("unavailable", self.own.safe_publish_status)

    def test_root_busy_returns_busy(self):
        self._seed_file()
        ev = self._file_ev()
        self.assertEqual(staged_publish.WAITING, self.pub.try_publish(self.FILE, ev))
        token = self.reservations.acquire(self.FILE, "delete")
        self.assertEqual(staged_publish.BUSY, self.pub.try_publish(self.FILE, ev))
        self.assertEqual("delete", self.reservations.holder_of(self.FILE))
        self.assertNotIn(self.FILE, self.renamed)
        token.release()
        self.assertEqual(staged_publish.PUBLISHED, self.pub.try_publish(self.FILE, ev))

    def _assert_reservation_free(self, name):
        token = self.reservations.acquire(name, "x")
        self.assertIsNotNone(token)
        token.release()

    def test_reservation_released_on_every_outcome(self):
        self._seed_file()
        self.assertEqual(staged_publish.PUBLISHED, self._publish_twice(self.FILE, self._file_ev()))
        self._assert_reservation_free(self.FILE)
        rid = self._seed_pack()
        os.remove(self._staged(rid, self.PACK, "e1.mkv"))
        self.assertEqual(staged_publish.WAITING, self._publish_twice(self.PACK, self._pack_ev()))
        self._assert_reservation_free(self.PACK)
        self._seed_file(name="Held.mkv")
        self.assertEqual(staged_publish.HELD,
                         self._publish_twice("Held.mkv", self._evidence({"Held.mkv": 10}, too_many=True)))
        self._assert_reservation_free("Held.mkv")

    def test_retry_spacing(self):
        rid = self._seed_pack()
        os.remove(self._staged(rid, self.PACK, "e1.mkv"))
        clock = _Clock()
        captures = []

        def counting(*args, **kwargs):
            captures.append(args)
            return _REAL_CAPTURE(*args, **kwargs)
        with patch.object(staged_publish, "_RECHECK_SECONDS", 10.0), \
                patch.object(staged_publish, "_monotonic", clock), \
                patch.object(staged_publish, "capture_staged_tree", counting):
            self.assertEqual(staged_publish.WAITING, self._publish_twice(self.PACK, self._pack_ev()))
            self.assertEqual(1, len(captures))
            clock.now += 5.0
            self.assertEqual(staged_publish.WAITING, self.pub.try_publish(self.PACK, self._pack_ev()))
            self.assertEqual(1, len(captures))
            clock.now += 6.0
            self.assertEqual(staged_publish.WAITING, self.pub.try_publish(self.PACK, self._pack_ev()))
            self.assertEqual(2, len(captures))

    # Held

    def test_extra_staged_file_held_invalid(self):
        files = dict(self.PACK_FILES)
        files["extra.nfo"] = b"n"
        rid = self._seed_pack(files=files)
        self._assert_held(self.PACK, rid, "staged_invalid", self._publish_twice(self.PACK, self._pack_ev()))

    def test_larger_file_held_invalid(self):
        rid = self._seed_pack(files={"e1.mkv": b"a" * 8, "Season 1/e2.mkv": b"b" * 4})
        self._assert_held(self.PACK, rid, "staged_invalid", self._publish_twice(self.PACK, self._pack_ev()))

    def test_symlink_in_staging_held_invalid(self):
        rid = self._seed_pack()
        os.symlink(self._staged(rid, self.PACK, "e1.mkv"), self._staged(rid, self.PACK, "link.mkv"))
        self._assert_held(self.PACK, rid, "staged_invalid", self._publish_twice(self.PACK, self._pack_ev()))

    def test_fifo_in_staging_held_invalid(self):
        rid = self._seed_pack()
        os.mkfifo(self._staged(rid, self.PACK, "pipe"))
        self._assert_held(self.PACK, rid, "staged_invalid", self._publish_twice(self.PACK, self._pack_ev()))

    def test_wrong_type_held_invalid(self):
        rid = self._seed_file()
        os.remove(self._staged(rid, self.FILE))
        os.mkdir(self._staged(rid, self.FILE))
        self._assert_held(self.FILE, rid, "staged_invalid", self._publish_twice(self.FILE, self._file_ev()))

    def test_too_many_held_invalid(self):
        rid = self._seed_file()
        self._assert_held(self.FILE, rid, "staged_invalid",
                          self._publish_twice(self.FILE, self._file_ev(too_many=True)))

    def test_tree_over_node_limit_held_invalid(self):
        rid = self._seed_pack()
        with patch.object(staged_publish, "_NODE_LIMIT", 1):
            outcome = self._publish_twice(self.PACK, self._pack_ev())
        self._assert_held(self.PACK, rid, "staged_invalid", outcome)

    def test_unexpected_sibling_in_record_folder_held_invalid(self):
        with self.subTest("single file"):
            rid = self._seed_file()
            with open(self._staged(rid, "notes.txt"), "wb") as f:
                f.write(b"n")
            self._assert_held(self.FILE, rid, "staged_invalid", self._publish_twice(self.FILE, self._file_ev()))
        with self.subTest("folder"):
            rid = self._seed_pack()
            with open(self._staged(rid, "notes.txt"), "wb") as f:
                f.write(b"n")
            self._assert_held(self.PACK, rid, "staged_invalid", self._publish_twice(self.PACK, self._pack_ev()))

    def test_source_gone_after_two_scans(self):
        rid = self._seed_file()
        self.assertEqual(staged_publish.WAITING,
                         self._publish_twice(self.FILE, self._evidence(None, scan_id=1.0)))
        self.assertIsNone(self.own.held_reason(self.FILE))
        self._assert_held(self.FILE, rid, "source_gone",
                          self.pub.try_publish(self.FILE, self._evidence(None, scan_id=2.0)))
        self.assertEqual(staged_publish.PUBLISHED, self.pub.try_publish(self.FILE, self._file_ev()))
        self.assertIsNone(self._rec(self.FILE)["held_reason"])

    def test_source_gone_same_scan_counted_once(self):
        rid = self._seed_file()
        for _ in range(4):
            self.assertEqual(staged_publish.WAITING,
                             self.pub.try_publish(self.FILE, self._evidence(None, scan_id=7.0)))
        self.assertIsNone(self.own.held_reason(self.FILE))
        self._assert_held(self.FILE, rid, "source_gone",
                          self.pub.try_publish(self.FILE, self._evidence(None, scan_id=8.0)))

    def test_source_gone_without_scan_id_never_counts(self):
        rid = self._seed_file()
        for _ in range(6):
            self._assert_waiting(self.FILE, rid,
                                 self.pub.try_publish(self.FILE, self._evidence(None, scan_id=None)))

    def test_prestart_destination_file_held_collision(self):
        rid = self._seed_file()
        with open(self._dl(self.FILE), "wb") as f:
            f.write(b"d" * 7)
        dest_ino = os.lstat(self._dl(self.FILE)).st_ino
        self.assertEqual(staged_publish.HELD, self._publish_twice(self.FILE, self._file_ev()))
        self.assertEqual("collision", self.own.held_reason(self.FILE))
        self.assertEqual(7, os.lstat(self._dl(self.FILE)).st_size)
        self.assertEqual(dest_ino, os.lstat(self._dl(self.FILE)).st_ino)
        self.assertTrue(os.path.isfile(self._staged(rid, self.FILE)))
        self.assertNotIn(self.FILE, self.renamed)
        self.assertEqual("collision", self._saved_record(self.ordinary.saved[-1], self.FILE)["held_reason"])

    def _assert_collision_with(self, make):
        rid = self._seed_file()
        make(self._dl(self.FILE))
        self.assertEqual(staged_publish.HELD, self._publish_twice(self.FILE, self._file_ev()))
        self.assertEqual("collision", self.own.held_reason(self.FILE))
        self.assertTrue(os.path.isfile(self._staged(rid, self.FILE)))
        self.assertNotIn(self.FILE, self.renamed)
        self.assertEqual({}, self._rec(self.FILE)["files"])

    def test_destination_empty_folder_held_collision(self):
        self._assert_collision_with(os.mkdir)
        self.assertEqual([], os.listdir(self._dl(self.FILE)))

    def test_destination_dangling_symlink_held_collision(self):
        self._assert_collision_with(lambda p: os.symlink(os.path.join(self.parent, "nowhere"), p))
        self.assertTrue(os.path.islink(self._dl(self.FILE)))

    def test_leftover_beside_destination_held_collision(self):
        def leftover(path):
            with open(path + ".lftp", "wb") as f:
                f.write(b"p")
        self._assert_collision_with(leftover)
        self.assertFalse(os.path.lexists(self._dl(self.FILE)))

    def test_destination_appears_between_check_and_move(self):
        rid = self._seed_file()
        with open(self._dl(self.FILE), "wb") as f:
            f.write(b"d" * 7)
        dest_ino = os.lstat(self._dl(self.FILE)).st_ino
        with patch.object(self.own, "destination_collision", return_value=False):
            outcome = self._publish_twice(self.FILE, self._file_ev())
        self.assertEqual(staged_publish.HELD, outcome)
        record = self._rec(self.FILE)
        self.assertEqual("collision", record["held_reason"])
        self.assertEqual("transferring", record["phase"])
        self.assertEqual({}, record["pending_files"])
        self.assertEqual(dest_ino, os.lstat(self._dl(self.FILE)).st_ino)
        self.assertEqual(7, os.lstat(self._dl(self.FILE)).st_size)
        self.assertTrue(os.path.isfile(self._staged(rid, self.FILE)))
        self.assertEqual(1, self.renamed.count(self.FILE))

    def test_collision_cleared_publishes_automatically(self):
        self._seed_file()
        with open(self._dl(self.FILE), "wb") as f:
            f.write(b"d" * 7)
        self.assertEqual(staged_publish.HELD, self._publish_twice(self.FILE, self._file_ev()))
        os.remove(self._dl(self.FILE))
        self.assertEqual(staged_publish.PUBLISHED, self.pub.try_publish(self.FILE, self._file_ev()))
        self.assertIsNone(self._rec(self.FILE)["held_reason"])
        self.assertTrue(self.own.is_complete(self.FILE))

    def test_collision_reappears_stays_held(self):
        rid = self._seed_file()
        with open(self._dl(self.FILE), "wb") as f:
            f.write(b"d" * 7)
        self.assertEqual(staged_publish.HELD, self._publish_twice(self.FILE, self._file_ev()))
        os.remove(self._dl(self.FILE))
        os.mkdir(self._dl(self.FILE))
        self.assertEqual(staged_publish.HELD, self.pub.try_publish(self.FILE, self._file_ev()))
        self.assertEqual("collision", self.own.held_reason(self.FILE))
        self.assertTrue(os.path.isfile(self._staged(rid, self.FILE)))
        self.assertNotIn(self.FILE, self.renamed)

    def test_exdev_held_publish_failed(self):
        rid = self._seed_file()
        self.rename_errors[self.FILE] = OSError(errno.EXDEV, "x")
        self.assertEqual(staged_publish.HELD, self._publish_twice(self.FILE, self._file_ev()))
        self.assertEqual("publish_failed", self.own.held_reason(self.FILE))
        self._assert_not_published(self.FILE, rid, held="publish_failed")
        self.assertEqual(1, self.pub_log.error.call_count)
        message = self.pub_log.error.call_args[0][0]
        self.assertIn("EXDEV", message)
        self.assertIn(sanitize_log_value(self.FILE), message)
        self.assertNotIn(self.tmp, message)

    def test_eacces_held_publish_failed(self):
        rid = self._seed_file()
        self.rename_errors[self.FILE] = OSError(errno.EACCES, "x")
        self.assertEqual(staged_publish.HELD, self._publish_twice(self.FILE, self._file_ev()))
        self._assert_not_published(self.FILE, rid, held="publish_failed")
        self.assertIn("EACCES", self.pub_log.error.call_args[0][0])

    def test_no_copy_fallback(self):
        rid = self._seed_file()
        self.rename_errors[self.FILE] = OSError(errno.EXDEV, "x")
        recorders = [(shutil, n, MagicMock(wraps=getattr(shutil, n)))
                     for n in ("copy", "copy2", "copytree", "copyfile", "move")]
        recorders += [(os, n, MagicMock(wraps=getattr(os, n))) for n in ("rename", "replace")]
        patches = [patch.object(owner, n, m) for owner, n, m in recorders]
        for p in patches:
            p.start()
        try:
            outcome = self._publish_twice(self.FILE, self._file_ev())
        finally:
            for p in patches:
                p.stop()
        self.assertEqual(staged_publish.HELD, outcome)
        for _, n, m in recorders:
            self.assertFalse(m.called, n)
        self._assert_not_published(self.FILE, rid, held="publish_failed")

    # Trusted chain and substitution (D-53)

    def _assert_chain_refused(self, outcome, decoy, before):
        self.assertEqual(staged_publish.HELD, outcome)
        self.assertEqual("staged_invalid", self.own.held_reason(self.FILE))
        self.assertNotIn(self.FILE, self.renamed)
        self.assertFalse(os.path.lexists(self._dl(self.FILE)))
        record = self._rec(self.FILE)
        self.assertEqual({}, record["files"])
        self.assertEqual({}, record["pending_files"])
        self.assertEqual(before, self._tree_snapshot(decoy))

    def test_staging_root_is_symlink_held_invalid(self):
        rid = self._seed_file()
        decoy = self._decoy_with(record_id=rid)
        before = self._tree_snapshot(decoy)
        root = self._staging_root()
        os.rename(root, root + "-aside")
        os.symlink(decoy, root)
        self._assert_chain_refused(self._publish_twice(self.FILE, self._file_ev()), decoy, before)

    def test_record_dir_is_symlink_held_invalid(self):
        rid = self._seed_file()
        decoy = self._decoy_with()
        before = self._tree_snapshot(decoy)
        os.rename(self._staged(rid), self._staged(rid) + "-aside")
        os.symlink(decoy, self._staged(rid))
        self._assert_chain_refused(self._publish_twice(self.FILE, self._file_ev()), decoy, before)

    def test_record_dir_wrong_mode_held_invalid(self):
        rid = self._seed_file()
        os.chmod(self._staged(rid), 0o755)
        self._assert_held(self.FILE, rid, "staged_invalid", self._publish_twice(self.FILE, self._file_ev()))

    def test_staging_root_wrong_mode_held_invalid(self):
        rid = self._seed_file()
        os.chmod(self._staging_root(), 0o755)
        self._assert_held(self.FILE, rid, "staged_invalid", self._publish_twice(self.FILE, self._file_ev()))
        self.assertEqual(0o755, stat.S_IMODE(os.lstat(self._staging_root()).st_mode))

    def test_wrong_owner_held_invalid(self):
        rid = self._seed_file()
        with patch.object(staged_publish.os, "geteuid", return_value=os.geteuid() + 1):
            outcome = self._publish_twice(self.FILE, self._file_ev())
        self._assert_held(self.FILE, rid, "staged_invalid", outcome)

    def test_staging_root_swapped_after_open_does_not_redirect(self):
        rid = self._seed_file()
        original = self._lident(self._staged(rid, self.FILE))
        decoy = self._decoy_with(record_id=rid)
        before = self._tree_snapshot(decoy)
        root = self._staging_root()
        state = {"swapped": False}

        def swapping(*args, **kwargs):
            if not state["swapped"]:
                state["swapped"] = True
                os.rename(root, root + "-aside")
                os.symlink(decoy, root)
            return _REAL_CAPTURE(*args, **kwargs)
        with patch.object(staged_publish, "capture_staged_tree", swapping):
            outcome = self._publish_twice(self.FILE, self._file_ev())
        self.assertTrue(state["swapped"])
        self.assertEqual(staged_publish.PUBLISHED, outcome)
        self.assertEqual(original["ino"], os.lstat(self._dl(self.FILE)).st_ino)
        self.assertEqual({self.FILE: self._with_run(original)}, self._rec(self.FILE)["files"])
        self.assertEqual(before, self._tree_snapshot(decoy))

    @staticmethod
    def _replace_with_same_size(path, data):
        swap_path = path + ".swap"
        with open(swap_path, "wb") as f:
            f.write(data)
        os.replace(swap_path, path)

    def _assert_unverified(self, name, outcome):
        self.assertEqual(staged_publish.HELD, outcome)
        record = self._rec(name)
        self.assertEqual("unverified", record["phase"])
        self.assertEqual({}, record["files"])
        self.assertEqual({}, record["pending_files"])
        self.assertFalse(self.own.is_complete(name))
        self.assertIsNotNone(self.own.content_reason(name))
        self.assertEqual(1, self.pub_log.error.call_count)
        self.assertNotIn(self.tmp, self.pub_log.error.call_args[0][0])
        self.assertEqual("unverified", self._saved_record(self.ordinary.saved[-1], name)["phase"])

    def test_source_replaced_between_capture_and_move_is_unverified(self):
        rid = self._seed_file()
        old_ino = os.lstat(self._staged(rid, self.FILE)).st_ino
        swapped = {}

        def swap():
            self._replace_with_same_size(self._staged(rid, self.FILE), b"z" * 10)
            swapped["ino"] = os.lstat(self._staged(rid, self.FILE)).st_ino
        self.rename_hooks[self.FILE] = swap
        self._assert_unverified(self.FILE, self._publish_twice(self.FILE, self._file_ev()))
        self.assertNotEqual(old_ino, swapped["ino"])
        self.assertEqual(swapped["ino"], os.lstat(self._dl(self.FILE)).st_ino)
        with open(self._dl(self.FILE), "rb") as f:
            self.assertEqual(b"z" * 10, f.read())

    def test_file_in_folder_replaced_between_capture_and_move_is_unverified(self):
        rid = self._seed_pack()
        self.rename_hooks[self.PACK] = lambda: self._replace_with_same_size(
            self._staged(rid, self.PACK, "e1.mkv"), b"z" * 6)
        self._assert_unverified(self.PACK, self._publish_twice(self.PACK, self._pack_ev()))
        with open(self._dl(self.PACK, "e1.mkv"), "rb") as f:
            self.assertEqual(b"z" * 6, f.read())

    def test_file_added_between_capture_and_move_is_not_recorded(self):
        rid = self._seed_pack()

        def add():
            with open(self._staged(rid, self.PACK, "added.srt"), "wb") as f:
                f.write(b"s")
        self.rename_hooks[self.PACK] = add
        self.assertEqual(staged_publish.PUBLISHED, self._publish_twice(self.PACK, self._pack_ev()))
        self.assertEqual({"e1.mkv", "Season 1/e2.mkv"}, set(self._rec(self.PACK)["files"]))
        reason = self.own.content_reason(self.PACK)
        self.assertTrue(reason.startswith(REASON_UNOWNED_PREFIX), reason)
        self.assertIn("added.srt", reason)

    # Save failures and durability (every durability step is a gate)

    def test_save_before_move_fails_nothing_moved(self):
        rid = self._seed_file()
        self.strict.fail_on = {1}
        self._assert_waiting(self.FILE, rid, self._publish_twice(self.FILE, self._file_ev()))
        self.assertEqual(staged_publish.PUBLISHED, self.pub.try_publish(self.FILE, self._file_ev()))

    def _completion_save_fails(self):
        rid = self._seed_file()
        self.strict.fail_on = {2}
        self.assertEqual(staged_publish.WAITING, self._publish_twice(self.FILE, self._file_ev()))
        return rid

    def test_completion_save_fails_stays_publishing(self):
        self._completion_save_fails()
        record = self._rec(self.FILE)
        self.assertEqual("publishing", record["phase"])
        self.assertEqual({self.FILE}, set(record["pending_files"]))
        self.assertFalse(record["complete"])
        self.assertFalse(self.own.is_complete(self.FILE))
        self.assertIsNotNone(self.own.content_reason(self.FILE))
        saved = self._saved_record(self.strict.saved[-1], self.FILE)
        self.assertEqual("publishing", saved["phase"])
        self.assertEqual({self.FILE}, set(saved["pending_files"]))
        self.assertTrue(os.path.isfile(self._dl(self.FILE)))

    def test_completion_save_fails_then_no_second_move(self):
        self._completion_save_fails()
        self.strict.fail_always = True
        for _ in range(3):
            self.assertEqual(staged_publish.WAITING, self.pub.try_publish(self.FILE, self._file_ev()))
        self.assertEqual(1, self.renamed.count(self.FILE))

    def _dir_fsync_failure(self, which):
        rid = self._seed_file()
        fake = self._fail_fsync_of(self._staged(rid) if which == "staging" else self.tmp)
        complete = MagicMock(wraps=self.own.complete_publication)
        with patch.object(staged_publish, "fsync_dir_fd", fake), \
                patch.object(self.own, "complete_publication", complete):
            outcome = self._publish_twice(self.FILE, self._file_ev())
        self.assertEqual(staged_publish.WAITING, outcome)
        record = self._rec(self.FILE)
        self.assertEqual("publishing", record["phase"])
        self.assertEqual({self.FILE}, set(record["pending_files"]))
        self.assertFalse(record["complete"])
        self.assertEqual(1, self.strict.n)
        complete.assert_not_called()
        self.assertIsNotNone(self.own.content_reason(self.FILE))
        self.assertTrue(os.path.isfile(self._dl(self.FILE)))
        self.assertTrue(os.path.isdir(self._staged(rid)))
        warnings = self._messages("warning")
        self.assertEqual(1, len(warnings), warnings)
        self.assertIn(sanitize_log_value(self.FILE), warnings[0])
        self.assertNotIn(self.tmp, warnings[0])
        # The same failure on a later attempt of the same release logs at DEBUG.
        os.rename(self._dl(self.FILE), self._staged(rid, self.FILE))
        self.assertTrue(self.own.abort_publication(self.FILE, None))
        debug_before = len(self._messages("debug"))
        with patch.object(staged_publish, "fsync_dir_fd", fake):
            self.assertEqual(staged_publish.WAITING, self.pub.try_publish(self.FILE, self._file_ev()))
        self.assertEqual(1, len(self._messages("warning")), self._messages("warning"))
        self.assertGreater(len(self._messages("debug")), debug_before)

    def test_dir_fsync_failure_staging_side_stays_publishing(self):
        self._dir_fsync_failure("staging")

    def test_dir_fsync_failure_downloads_side_stays_publishing(self):
        self._dir_fsync_failure("downloads")

    def test_dir_fsync_failure_then_no_second_move(self):
        rid = self._seed_file()
        with patch.object(staged_publish, "fsync_dir_fd", self._fail_fsync_of(self._staged(rid))):
            self.assertEqual(staged_publish.WAITING, self._publish_twice(self.FILE, self._file_ev()))
        for _ in range(3):
            self.assertEqual(staged_publish.WAITING, self.pub.try_publish(self.FILE, self._file_ev()))
        self.assertEqual(1, self.renamed.count(self.FILE))

    def test_no_strict_callback_never_publishes(self):
        self._build(strict=False)
        self.assertTrue(self.pub.probe())
        rid = self._seed_file()
        for _ in range(4):
            self._assert_waiting(self.FILE, rid, self.pub.try_publish(self.FILE, self._file_ev()))
        self.assertEqual(1, len(self._messages("warning")), self._messages("warning"))

    def _real_state_file(self):
        path = os.path.join(self.parent, "state.json")
        self._build(strict_callback=lambda: self.persist.to_file(path, strict_dir_fsync=True))
        self.assertTrue(self.pub.probe())
        return path

    def test_state_dir_fsync_failure_before_move_stops_publication(self):
        self._real_state_file()
        rid = self._seed_file()
        with patch.object(_COMMON_PERSIST, "_fsync_directory", self._failing_on({1}, _REAL_FSYNC_DIRECTORY)):
            self.pub.try_publish(self.FILE, self._file_ev())
            self.assertFalse(os.path.lexists(self._dl(self.FILE)))
            self._assert_waiting(self.FILE, rid, self.pub.try_publish(self.FILE, self._file_ev()))
            self.assertEqual("transferring", self._rec(self.FILE)["phase"])
            self.assertEqual(staged_publish.PUBLISHED, self.pub.try_publish(self.FILE, self._file_ev()))
        self.assertTrue(self.own.is_complete(self.FILE))

    def test_state_dir_fsync_failure_on_completion_save_stays_publishing(self):
        self._real_state_file()
        self._seed_file()
        with patch.object(_COMMON_PERSIST, "_fsync_directory", self._failing_on({2}, _REAL_FSYNC_DIRECTORY)):
            outcome = self._publish_twice(self.FILE, self._file_ev())
        self.assertEqual(staged_publish.WAITING, outcome)
        record = self._rec(self.FILE)
        self.assertEqual("publishing", record["phase"])
        self.assertFalse(record["complete"])
        self.assertTrue(os.path.isfile(self._dl(self.FILE)))

    def test_state_file_fsync_failure_stops_publication(self):
        self._real_state_file()
        rid = self._seed_file()
        self.pub.try_publish(self.FILE, self._file_ev())
        with patch.object(os, "fsync", self._failing_on({1}, _REAL_OS_FSYNC)):
            self._assert_waiting(self.FILE, rid, self.pub.try_publish(self.FILE, self._file_ev()))
        self.assertEqual("transferring", self._rec(self.FILE)["phase"])

    # Never from the destination

    def test_hand_placed_file_in_claimed_folder_blocks_pruning_after_publish(self):
        self._seed_pack()
        self.assertEqual(staged_publish.PUBLISHED, self._publish_twice(self.PACK, self._pack_ev()))
        with open(self._dl(self.PACK, "extra.srt"), "wb") as f:
            f.write(b"s")
        reason = self.own.content_reason(self.PACK)
        self.assertTrue(reason.startswith(REASON_UNOWNED_PREFIX), reason)
        self.assertIn("extra.srt", reason)
        self.assertNotIn("extra.srt", self._rec(self.PACK)["files"])

    def test_identities_are_pre_move(self):
        self._seed_pack()
        captured = []

        def recording(*args, **kwargs):
            result = _REAL_CAPTURE(*args, **kwargs)
            captured.append((args, kwargs, result))
            return result
        begin = MagicMock(wraps=self.own.begin_publication)
        with patch.object(staged_publish, "capture_staged_tree", recording), \
                patch.object(self.own, "begin_publication", begin):
            self.assertEqual(staged_publish.PUBLISHED, self._publish_twice(self.PACK, self._pack_ev()))
        self.assertEqual(2, len(captured))
        first = captured[0][2]
        self.assertEqual({rel: self._with_run(ident) for rel, ident in first.files.items()},
                         self._rec(self.PACK)["files"])
        self.assertEqual(1, begin.call_count)
        self.assertIs(first.files, begin.call_args[0][1])
        _, second_kwargs, second = captured[1]
        self.assertIs(False, second_kwargs.get("check_siblings"))
        self.assertIsNot(second.files, begin.call_args[0][1])

    # Probe and availability (D-50)

    def test_probe_true_sets_available(self):
        self._build()
        self.assertEqual("unknown", self.own.safe_publish_status)
        self.assertTrue(self.pub.probe())
        self.assertEqual("available", self.own.safe_publish_status)

    def test_probe_false_turns_safe_publish_off(self):
        with patch.object(staged_publish, "probe_no_replace", return_value=False):
            self.assertFalse(self.pub.probe())
        self.assertEqual("unavailable", self.own.safe_publish_status)
        self.assertEqual(1, len(self._messages("error")))

    def test_probe_without_downloads_folder_is_false(self):
        self.context.config.lftp.local_path = None
        probe = MagicMock(return_value=True)
        with patch.object(staged_publish, "probe_no_replace", probe):
            self.assertFalse(self.pub.probe())
        probe.assert_not_called()
        self.assertEqual("unavailable", self.own.safe_publish_status)

    def test_never_probed_publisher_probes_before_publishing(self):
        self._build()
        rid = self._seed_file()
        order = []

        def probe(path):
            order.append("probe")
            return False

        def capture(*args, **kwargs):
            order.append("capture")
            return _REAL_CAPTURE(*args, **kwargs)
        with patch.object(staged_publish, "probe_no_replace", probe), \
                patch.object(staged_publish, "capture_staged_tree", capture):
            self._assert_waiting(self.FILE, rid, self._publish_twice(self.FILE, self._file_ev()))
        self.assertEqual(["probe"], order)
        self.assertEqual("unavailable", self.own.safe_publish_status)

    def test_reprobe_is_rate_limited(self):
        self._build()
        self.own.set_safe_publish_available(False)
        rid = self._seed_file()
        clock = _Clock()
        probe = MagicMock(return_value=False)
        with patch.object(staged_publish, "_monotonic", clock), \
                patch.object(staged_publish, "probe_no_replace", probe):
            for _ in range(4):
                self.assertEqual(staged_publish.WAITING, self.pub.try_publish(self.FILE, self._file_ev()))
                clock.now += 5.0
            self.assertEqual(1, probe.call_count)
            clock.now += 15.0
            self.assertEqual(staged_publish.WAITING, self.pub.try_publish(self.FILE, self._file_ev()))
            self.assertEqual(2, probe.call_count)
        self._assert_not_published(self.FILE, rid)

    def test_availability_recovers_without_restart(self):
        self._build()
        self._seed_file()
        clock = _Clock()
        answers = {"value": False}
        with patch.object(staged_publish, "_monotonic", clock), \
                patch.object(staged_publish, "probe_no_replace", lambda path: answers["value"]):
            self.assertEqual(staged_publish.WAITING, self._publish_twice(self.FILE, self._file_ev()))
            self.assertEqual("unavailable", self.own.safe_publish_status)
            answers["value"] = True
            clock.now += 31.0
            self.assertEqual(staged_publish.PUBLISHED, self.pub.try_publish(self.FILE, self._file_ev()))
        self.assertEqual("available", self.own.safe_publish_status)

    def test_unsupported_errno_with_failing_reprobe_turns_safe_publish_off(self):
        for index, code in enumerate((errno.EINVAL, errno.ENOSYS, errno.EPERM)):
            with self.subTest(errno=errno.errorcode[code]):
                name = "Movie{}.mkv".format(index)
                self.own.set_safe_publish_available(True)
                rid = self._seed_file(name=name)
                self.rename_errors[name] = OSError(code, "x")
                with patch.object(staged_publish, "probe_no_replace", return_value=False):
                    outcome = self._publish_twice(name, self._evidence({name: 10}))
                self.assertEqual(staged_publish.HELD, outcome)
                self.assertEqual("unavailable", self.own.safe_publish_status)
                self._assert_not_published(name, rid, held=None)

    def test_unsupported_errno_with_passing_reprobe_holds_only_this_release(self):
        rid = self._seed_file()
        self.rename_errors[self.FILE] = OSError(errno.EPERM, "x")
        self.assertEqual(staged_publish.HELD, self._publish_twice(self.FILE, self._file_ev()))
        self.assertEqual("publish_failed", self.own.held_reason(self.FILE))
        self.assertEqual("available", self.own.safe_publish_status)
        self._assert_not_published(self.FILE, rid, held="publish_failed")
        self._seed_file(name="Other.mkv")
        self.assertEqual(staged_publish.PUBLISHED,
                         self._publish_twice("Other.mkv", self._evidence({"Other.mkv": 10})))
