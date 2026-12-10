"""
Tests for the publication primitives: the no-replace move, its startup probe,
the move-error mapping, the descriptor chain to a transfer's private staging
folder and the link-refusing capture of a staged tree; and for the publisher
that moves a finished staged release into the downloads folder.

Every test runs against real temporary folders.
"""

import copy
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
from controller.transfer_ownership import REASON_NO_RECORD, REASON_UNOWNED_PREFIX, TransferOwnership

from tests.unittests.test_controller.ownership_support import seed_legacy_owned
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


    # The open-only form of the check (D-55) and its clean-up authority

    def test_probe_no_replace_without_create_root(self):
        self.assertIsNone(staged_publish.probe_no_replace(self.tmp, create_root=False))
        self.assertEqual([], os.listdir(self.tmp))
        self._make_root()
        self.assertIs(True, staged_publish.probe_no_replace(self.tmp, create_root=False))
        self.assertTrue(os.path.isdir(self._root()))
        self.assertEqual([], os.listdir(self._root()))
        os.rmdir(self._root())
        self.assertIs(True, staged_publish.probe_no_replace(self.tmp))
        self.assertFalse(os.path.lexists(self._root()))

    def test_open_only_probe_tightens_an_app_owned_root(self):
        os.mkdir(self._root())
        os.chmod(self._root(), 0o755)
        self.assertIs(True, staged_publish.probe_no_replace(self.tmp, create_root=False))
        self.assertTrue(os.path.isdir(self._root()))
        self.assertEqual([], os.listdir(self._root()))
        self.assertEqual(0o700, _mode(self._root()))
        os.rmdir(self._root())
        target = os.path.join(self.tmp, "elsewhere")
        os.mkdir(target, 0o700)
        os.symlink(target, self._root())
        self.assertIs(False, staged_publish.probe_no_replace(self.tmp, create_root=False))
        self.assertTrue(os.path.islink(self._root()))
        self.assertEqual(target, os.readlink(self._root()))
        self.assertEqual([], os.listdir(target))

    def test_open_only_probe_never_removes_a_root_that_appeared(self):
        real = staged_publish.open_staging_root
        state = {"n": 0}

        def appearing(*args, **kwargs):
            state["n"] += 1
            if state["n"] == 1:
                self._make_root()
            return real(*args, **kwargs)
        with patch.object(staged_publish, "open_staging_root", appearing):
            self.assertIs(True, staged_publish.probe_no_replace(self.tmp, create_root=False))
        self.assertTrue(os.path.isdir(self._root()))
        self.assertEqual([], os.listdir(self._root()))

    def test_creating_probe_removes_only_a_root_it_made(self):
        with self.subTest("absent before"):
            self.assertIs(True, staged_publish.probe_no_replace(self.tmp))
            self.assertFalse(os.path.lexists(self._root()))
        with self.subTest("present before"):
            self._make_root()
            self.assertIs(True, staged_publish.probe_no_replace(self.tmp))
            self.assertTrue(os.path.isdir(self._root()))
            self.assertEqual([], os.listdir(self._root()))
            os.rmdir(self._root())
        with self.subTest("appearing just before the check's own creation"):
            real_mkdir = os.mkdir
            state = {"done": False}

            def mkdir(path, *args, **kwargs):
                if path == STAGING and not state["done"]:
                    state["done"] = True
                    real_mkdir(self._root(), 0o700)
                    os.chmod(self._root(), 0o700)
                return real_mkdir(path, *args, **kwargs)
            with patch.object(os, "mkdir", mkdir):
                self.assertIs(True, staged_publish.probe_no_replace(self.tmp))
            self.assertTrue(state["done"])
            self.assertTrue(os.path.isdir(self._root()))
            self.assertEqual([], os.listdir(self._root()))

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

    def test_open_staging_root_tighten_existing_keyword(self):
        os.mkdir(self.root)
        os.chmod(self.root, 0o755)
        self.assertEqual("wrong_mode", self._problem(staged_publish.open_staging_root, self.dl_fd))
        self.assertEqual(0o755, _mode(self.root))
        fd = staged_publish.open_staging_root(self.dl_fd, create=False, tighten_existing=True)
        os.close(fd)
        self.assertEqual(0o700, _mode(self.root))
        os.rmdir(self.root)
        self.assertEqual("missing", self._problem(staged_publish.open_staging_root, self.dl_fd,
                                                  create=False, tighten_existing=True))
        self.assertEqual([], os.listdir(self.tmp))
        os.close(staged_publish.open_staging_root(self.dl_fd, create=True))
        self.assertEqual(0o700, _mode(self.root))
        os.chmod(self.root, 0o755)
        os.close(staged_publish.open_staging_root(self.dl_fd, create=True))
        self.assertEqual(0o700, _mode(self.root))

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


class _PublisherCase(BaseTransferOwnershipTestCase):
    """Fixture of the publisher tests: a real downloads folder, recording save callbacks and a recording move."""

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


class TestStagedPublisher(_PublisherCase):
    """The publication protocol of StagedPublisher.try_publish (D-29, D-34..D-39, D-42, D-43, D-50, D-53)."""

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

    def test_remote_not_ok_does_not_arm_retry_spacing(self):
        # Waiting for a seedbox scan newer than the release walks nothing on
        # disk, so it must not delay the check that follows the fresh scan.
        rid = self._seed_file()
        clock = _Clock()
        with patch.object(staged_publish, "_RECHECK_SECONDS", 10.0), \
                patch.object(staged_publish, "_monotonic", clock):
            self._assert_waiting(self.FILE, rid,
                                 self._publish_twice(self.FILE, self._file_ev(remote_ok=False)))
            clock.now += 0.5
            self.assertEqual(staged_publish.PUBLISHED, self.pub.try_publish(self.FILE, self._file_ev()))
        self.assertIn(self.FILE, self.renamed)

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

    def test_moved_copy_that_does_not_match_is_reported_and_kept(self):
        """D-61: an identity check that fails after the move fails clearly and deletes nothing.
        On storage without stable inode numbers this is what a finished release would meet."""
        rid = self._seed_file()
        self.rename_hooks[self.FILE] = lambda: self._replace_with_same_size(
            self._staged(rid, self.FILE), b"z" * 10)

        outcome = self._publish_twice(self.FILE, self._file_ev())

        self._assert_unverified(self.FILE, outcome)
        with open(self._dl(self.FILE), "rb") as f:
            self.assertEqual(b"z" * 10, f.read())
        # The staged name is gone because it was moved; nothing is left to delete in staging
        self.assertFalse(os.path.lexists(self._staged(rid, self.FILE)))
        self.assertEqual(1, self.pub_log.error.call_count)
        message = self.pub_log.error.call_args[0][0]
        self.assertIn("does not match what was staged", message)
        self.assertIn("not recorded", message)
        self.assertNotIn(self.tmp, message)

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
        # Once the strict save works again, the pending publication is
        # completed in the run, without a second move.
        self.strict.fail_always = False
        self.assertEqual(staged_publish.PUBLISHED, self.pub.try_publish(self.FILE, self._file_ev()))
        record = self._rec(self.FILE)
        self.assertTrue(record["complete"])
        self.assertEqual({self.FILE}, set(record["files"]))
        self.assertEqual(os.lstat(self._dl(self.FILE)).st_ino, record["files"][self.FILE]["ino"])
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
        self.assertEqual(staged_publish.PUBLISHED, self.pub.try_publish(self.FILE, self._file_ev()))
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

        def probe(path, create_root=True):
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
                patch.object(staged_publish, "probe_no_replace", lambda path, create_root=True: answers["value"]):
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


class _CheckCase(_PublisherCase):
    """
    Helpers of the tests of a saved post-transfer check (D-58): a release
    checked against a fresh seedbox listing and kept from the move, a gone
    seedbox copy, a restart from a saved state text and a real state file.
    """

    def _listing(self, name, is_dir, **kwargs):
        """The seedbox listing that matches the seeded release name."""
        return self._evidence(dict(self.PACK_REMOTE) if is_dir else {name: 10}, **kwargs)

    def _seed(self, name, is_dir):
        return self._seed_pack(name=name) if is_dir else self._seed_file(name=name)

    def _checked_but_held(self, name, is_dir):
        """A complete release, matched by a fresh listing and held for a collision; returns its record id."""
        rid = self._seed(name, is_dir)
        with open(self._dl(name), "wb") as f:
            f.write(b"d" * 7)
        outcome = self._publish_twice(name, self._listing(name, is_dir))
        self.assertEqual(staged_publish.HELD, outcome)
        self.assertEqual("collision", self.own.held_reason(name))
        self.assertTrue(self.own.has_verification(name), "no check was kept")
        self.assertTrue(self.strict.saved, "the check was not saved durably")
        self.assertIsNotNone(self._saved_record(self.strict.saved[-1], name).get("verified"))
        return rid

    def _gone(self, **kwargs):
        return self._evidence(None, **kwargs)

    def _restart_from(self, saved, strict=True):
        """A new process started from the state text saved; the new publisher is probed."""
        self.persist = ControllerPersist.from_str(saved, max_tracked_files=100)
        self.ordinary = _Saver(self.calls, "persist", self.persist)
        self.strict = _Saver(self.calls, "strict", self.persist)
        self.reservations = RootReservations()
        self._build(strict=strict)
        self.assertTrue(self.pub.probe())
        return self.persist, self.own, self.pub

    def _state_file(self):
        """A real state file written by the strict save; every durable attempt is counted."""
        path = os.path.join(self.parent, "state.json")
        self.durable_attempts = 0

        def strict_cb():
            self.durable_attempts += 1
            self.persist.to_file(path, strict_dir_fsync=True)
            self.strict.saved.append(self.persist.to_str())
        self._build(strict_callback=strict_cb)
        self.assertTrue(self.pub.probe())
        return path

    @staticmethod
    def _state_text(path):
        """The state file as it is on disk now (what a process restart reads)."""
        with open(path, "r") as f:
            return f.read()

    def _fail_both_saves(self):
        self.strict.fail_always = True
        self.ordinary.fail_always = True

    def _saves_work(self):
        self.strict.fail_always = False
        self.ordinary.fail_always = False

    def _verified_in(self, saved, name):
        record = self._saved_record(saved, name)
        return None if record is None else record.get("verified")

    def _own_lines(self, level, text, name=None):
        return [m for m in self._messages(level)
                if text in m and (name is None or sanitize_log_value(name) in m)]

    def _assert_never_published(self, outcomes, name):
        self.assertNotIn(staged_publish.PUBLISHED, outcomes)
        self.assertFalse(os.path.lexists(self._dl(name)))


class TestVerifiedSourceGone(_CheckCase):
    """
    A release whose staged copy matched a fresh seedbox listing keeps that
    check with its record and is published from it when the seedbox copy is
    gone or partly gone, only while the staged copy is exactly the checked
    one (D-58, D-63). The disappearance itself is never evidence.
    """

    def test_checked_file_is_published_after_the_seedbox_copy_is_gone(self):
        rid = self._checked_but_held(self.FILE, False)
        before = self._lident(self._staged(rid, self.FILE))
        os.remove(self._dl(self.FILE))
        self.calls.clear()
        self.assertEqual(staged_publish.PUBLISHED, self.pub.try_publish(self.FILE, self._gone()))
        with open(self._dl(self.FILE), "rb") as f:
            self.assertEqual(b"m" * 10, f.read())
        record = self._rec(self.FILE)
        self.assertTrue(record["complete"])
        self.assertEqual("published", record["phase"])
        self.assertEqual({self.FILE: self._with_run(before)}, record["files"])
        self.assertNotIn("verified", record)
        self.assertEqual(1, self.calls.count("rename"))
        self.assertLess(self.calls.index("strict"), self.calls.index("rename"))
        self.assertEqual(1, len(self._own_lines("info", "has not changed since", self.FILE)),
                         self._messages("info"))

    def test_checked_folder_is_published_after_the_seedbox_copy_is_gone(self):
        rid = self._checked_but_held(self.PACK, True)
        before = {rel: self._with_run(self._lident(self._staged(rid, self.PACK, *rel.split("/"))))
                  for rel in self.PACK_FILES}
        os.remove(self._dl(self.PACK))
        self.calls.clear()
        self.assertEqual(staged_publish.PUBLISHED, self.pub.try_publish(self.PACK, self._gone()))
        self.assertTrue(os.path.isfile(self._dl(self.PACK, "e1.mkv")))
        self.assertTrue(os.path.isfile(self._dl(self.PACK, "Season 1", "e2.mkv")))
        record = self._rec(self.PACK)
        self.assertTrue(record["complete"])
        self.assertEqual("published", record["phase"])
        self.assertEqual(before, record["files"])
        self.assertNotIn("verified", record)
        self.assertEqual(1, self.calls.count("rename"))
        self.assertLess(self.calls.index("strict"), self.calls.index("rename"))

    def test_complete_release_that_was_never_checked_stays_held_when_the_seedbox_copy_is_gone(self):
        rid = self._seed_file()
        for _ in range(2):
            self.assertEqual(staged_publish.WAITING,
                             self.pub.try_publish(self.FILE, self._file_ev(remote_ok=False)))
        self.assertFalse(self.own.has_verification(self.FILE))
        self.assertEqual(staged_publish.WAITING, self.pub.try_publish(self.FILE, self._gone()))
        self.assertEqual(staged_publish.HELD, self.pub.try_publish(self.FILE, self._gone()))
        self._assert_held(self.FILE, rid, "source_gone", self.pub.try_publish(self.FILE, self._gone()))
        self.assertEqual([], self.renamed)
        self.assertFalse(self.own.has_verification(self.FILE))

    def test_a_gone_seedbox_copy_never_writes_a_check(self):
        self._seed_file()
        with open(self._dl(self.FILE), "wb") as f:
            f.write(b"d" * 7)
        for _ in range(4):
            self.pub.try_publish(self.FILE, self._gone())
            self.assertFalse(self.own.has_verification(self.FILE))
        os.remove(self._dl(self.FILE))
        outcomes = [self.pub.try_publish(self.FILE, self._gone()) for _ in range(2)]
        self.assertNotIn(staged_publish.PUBLISHED, outcomes)
        self.assertEqual("source_gone", self.own.held_reason(self.FILE))
        self.assertFalse(self.own.has_verification(self.FILE))
        for saved in self.strict.saved:
            self.assertIsNone(self._verified_in(saved, self.FILE))

    def test_changed_staged_copy_is_not_published(self):
        outside = os.path.join(self.parent, "outside.mkv")
        with open(outside, "wb") as f:
            f.write(b"o" * 6)

        def replaced(rid, name):
            TestStagedPublisher._replace_with_same_size(self._staged(rid, name), b"z" * 10)

        def appended(rid, name):
            with open(self._staged(rid, name), "ab") as f:
                f.write(b"x")

        def touched(rid, name):
            path = self._staged(rid, name)
            st = os.lstat(path)
            os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))

        def added(rid, name):
            with open(self._staged(rid, name, "extra.mkv"), "wb") as f:
                f.write(b"e")

        def removed(rid, name):
            os.remove(self._staged(rid, name, "Season 1", "e2.mkv"))

        def linked(rid, name):
            path = self._staged(rid, name, "e1.mkv")
            os.remove(path)
            os.symlink(outside, path)

        cases = (("ChangedReplaced.mkv", False, replaced),
                 ("ChangedAppended.mkv", False, appended),
                 ("ChangedTouched.mkv", False, touched),
                 ("ChangedAdded", True, added),
                 ("ChangedRemoved", True, removed),
                 ("ChangedLinked", True, linked))
        for name, is_dir, change in cases:
            with self.subTest(change.__name__):
                rid = self._checked_but_held(name, is_dir)
                change(rid, name)
                os.remove(self._dl(name))
                # One seedbox scan only: a checked copy that is known to differ
                # is held at once, not after two scans missed it.
                outcomes = [self.pub.try_publish(name, self._gone(scan_id=900.0)) for _ in range(3)]
                self._assert_never_published(outcomes, name)
                self.assertEqual([staged_publish.HELD] * 3, outcomes)
                self.assertEqual("staged_invalid", self.own.held_reason(name))
                self.assertTrue(self.own.has_verification(name))
                self.assertTrue(os.path.lexists(self._staged(rid, name)))
                self.assertEqual(1, len(self._own_lines("warning", "is not the one that was checked", name)),
                                 self._messages("warning"))

    def test_checked_release_whose_staged_copy_cannot_be_read_yet_is_held_as_not_matching_after_two_scans(self):
        def missing(rid, name):
            os.remove(self._staged(rid, name))

        def leftover(rid, name):
            with open(self._staged(rid, name + ".lftp"), "wb") as f:
                f.write(b"t")

        def unreadable(rid, name):
            pass

        def _listing_fails(*args, **kwargs):
            return staged_publish.StagedTree(False, {}, "unreadable")

        cases = (("UnreadMissing.mkv", missing, None),
                 ("UnreadLeftover.mkv", leftover, lambda rid, name: os.remove(self._staged(rid, name + ".lftp"))),
                 ("UnreadListing.mkv", unreadable, lambda rid, name: None))
        for name, change, restore in cases:
            with self.subTest(change.__name__):
                rid = self._checked_but_held(name, False)
                change(rid, name)
                os.remove(self._dl(name))
                # A listing that fails inside the opened staging folder.
                capture = _listing_fails if change is unreadable else _REAL_CAPTURE
                with patch.object(staged_publish, "capture_staged_tree", capture):
                    first = self.pub.try_publish(name, self._gone(scan_id=1001.0))
                    self.assertEqual(staged_publish.WAITING, first)
                    self.assertNotEqual("source_gone", self.own.held_reason(name))
                    second = self.pub.try_publish(name, self._gone(scan_id=1001.0))
                    self.assertEqual(staged_publish.WAITING, second)
                    self.assertNotEqual("source_gone", self.own.held_reason(name))
                    third = self.pub.try_publish(name, self._gone(scan_id=1002.0))
                    self.assertNotEqual("source_gone", self.own.held_reason(name))
                    self.assertEqual(staged_publish.HELD, third)
                    self.assertEqual("staged_invalid", self.own.held_reason(name))
                self.assertNotIn(name, self.renamed)
                self.assertTrue(self.own.has_verification(name))
                if restore is not None:
                    restore(rid, name)
                    self.assertEqual(staged_publish.PUBLISHED, self.pub.try_publish(name, self._gone()))

    def test_changed_copy_that_is_put_back_exactly_is_published(self):
        rid = self._checked_but_held(self.FILE, False)
        path = self._staged(rid, self.FILE)
        st = os.lstat(path)
        os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))
        os.remove(self._dl(self.FILE))
        self.assertNotEqual(staged_publish.PUBLISHED, self.pub.try_publish(self.FILE, self._gone()))
        os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))
        self.assertEqual(staged_publish.PUBLISHED, self.pub.try_publish(self.FILE, self._gone()))

    def test_checked_release_whose_staging_folder_cannot_be_opened_keeps_waiting(self):
        self._checked_but_held(self.FILE, False)
        os.remove(self._dl(self.FILE))

        def refused(*args, **kwargs):
            raise staged_publish.StagingTrustError("unreadable")
        with patch.object(staged_publish, "open_record_dir", refused):
            for scan_id in (2001.0, 2002.0, 2003.0):
                self.assertEqual(staged_publish.WAITING, self.pub.try_publish(self.FILE, self._gone(scan_id=scan_id)))
        self.assertNotIn(self.own.held_reason(self.FILE), ("staged_invalid", "source_gone"))
        self.assertNotIn(self.FILE, self.renamed)
        self.assertTrue(self.own.has_verification(self.FILE))
        self.assertEqual(staged_publish.PUBLISHED, self.pub.try_publish(self.FILE, self._gone()))

    def test_release_already_held_as_not_matching_keeps_its_reason_while_its_staging_folder_cannot_be_opened(self):
        rid = self._checked_but_held(self.FILE, False)
        os.remove(self._dl(self.FILE))
        if not self.own.set_held(self.FILE, "staged_invalid"):
            self.own.clear_held(self.FILE)
            self.assertTrue(self.own.set_held(self.FILE, "staged_invalid"))
        self.assertEqual("staged_invalid", self.own.held_reason(self.FILE))

        def refused(*args, **kwargs):
            raise staged_publish.StagingTrustError("unreadable")
        with patch.object(staged_publish, "open_record_dir", refused):
            for scan_id in (3001.0, 3002.0, 3003.0):
                outcome = self.pub.try_publish(self.FILE, self._gone(scan_id=scan_id))
                self.assertNotEqual(staged_publish.PUBLISHED, outcome)
                self.assertNotIn(self.FILE, self.renamed)
                self.assertEqual("staged_invalid", self.own.held_reason(self.FILE))
                self.assertTrue(self.own.has_verification(self.FILE))
                self.assertTrue(os.path.lexists(self._staged(rid, self.FILE)))
                self.assertEqual(staged_publish.WAITING, outcome)

    def test_checked_release_with_a_collision_stays_held_as_collision(self):
        self._checked_but_held(self.FILE, False)
        dest_before = _snapshot(self._dl(self.FILE))
        for _ in range(3):
            self.assertEqual(staged_publish.HELD, self.pub.try_publish(self.FILE, self._gone()))
            self.assertEqual("collision", self.own.held_reason(self.FILE))
            self.assertEqual(dest_before, _snapshot(self._dl(self.FILE)))
        self.assertEqual([], self.renamed)
        os.remove(self._dl(self.FILE))
        self.assertEqual(staged_publish.PUBLISHED, self.pub.try_publish(self.FILE, self._gone()))

    def test_a_larger_listing_during_a_collision_hold_removes_the_check(self):
        self._checked_but_held(self.FILE, False)
        self.assertEqual(staged_publish.HELD, self.pub.try_publish(self.FILE, self._evidence({self.FILE: 12})))
        self.assertEqual("collision", self.own.held_reason(self.FILE))
        self.assertFalse(self.own.has_verification(self.FILE))
        self.assertIsNone(self._verified_in(self.strict.saved[-1], self.FILE))
        # The check is gone: this is the first of the two scans that must miss it.
        self.assertEqual(staged_publish.WAITING, self.pub.try_publish(self.FILE, self._gone()))
        self.assertEqual("collision", self.own.held_reason(self.FILE))
        os.remove(self._dl(self.FILE))
        outcomes = [self.pub.try_publish(self.FILE, self._gone()) for _ in range(3)]
        self._assert_never_published(outcomes, self.FILE)
        self.assertEqual(staged_publish.HELD, outcomes[-1])
        self.assertEqual("source_gone", self.own.held_reason(self.FILE))
        self.assertEqual([], self.renamed)

    def _listing_removes_the_check(self, prefix, remote, held_reason_free):
        for keep_collision in (True, False):
            with self.subTest(collision=keep_collision):
                name = prefix + ("Kept" if keep_collision else "Free")
                self._checked_but_held(name, True)
                if not keep_collision:
                    os.remove(self._dl(name))
                outcome = self.pub.try_publish(name, self._evidence(dict(remote)))
                self.assertFalse(self.own.has_verification(name))
                if keep_collision:
                    self.assertEqual(staged_publish.HELD, outcome)
                    self.assertEqual("collision", self.own.held_reason(name))
                    os.remove(self._dl(name))
                else:
                    self.assertEqual(staged_publish.HELD if held_reason_free else staged_publish.WAITING, outcome)
                    self.assertEqual(held_reason_free, self.own.held_reason(name))
                outcomes = [self.pub.try_publish(name, self._gone()) for _ in range(3)]
                self._assert_never_published(outcomes, name)

    def test_a_listing_with_an_extra_file_removes_the_check(self):
        remote = dict(self.PACK_REMOTE)
        remote["extra.mkv"] = 3
        self._listing_removes_the_check("Extra", remote, None)

    def test_a_listing_that_is_smaller_in_one_file_and_larger_in_another_removes_the_check(self):
        self._listing_removes_the_check("Mixed", {"e1.mkv": 5, "Season 1/e2.mkv": 5}, "staged_invalid")

    def test_a_held_release_is_compared_once_per_seedbox_scan(self):
        self._checked_but_held(self.FILE, False)
        counter = {"n": 0}

        def counting(*args, **kwargs):
            counter["n"] += 1
            return _REAL_CAPTURE(*args, **kwargs)
        with patch.object(staged_publish, "capture_staged_tree", counting):
            evidence = self._evidence(dict(self.FILE_REMOTE), scan_id=500.0)
            for _ in range(3):
                self.assertEqual(staged_publish.HELD, self.pub.try_publish(self.FILE, evidence))
            self.assertLessEqual(counter["n"], 1)
            first = counter["n"]
            self.assertEqual(staged_publish.HELD,
                             self.pub.try_publish(self.FILE, self._evidence(dict(self.FILE_REMOTE), scan_id=501.0)))
            self.assertEqual(first + 1, counter["n"])

    def test_checked_release_waits_while_the_listing_is_not_fresh(self):
        self._checked_but_held(self.FILE, False)
        os.remove(self._dl(self.FILE))
        for _ in range(2):
            self.assertEqual(staged_publish.WAITING, self.pub.try_publish(self.FILE, self._gone(remote_ok=False)))
        self.assertEqual([], self.renamed)
        self.assertTrue(self.own.has_verification(self.FILE))

    def test_failed_move_then_gone_seedbox_copy_is_published_on_the_next_try(self):
        self._seed_file()
        self.rename_errors[self.FILE] = OSError(errno.EXDEV, "cross-device")
        self.assertEqual(staged_publish.HELD, self._publish_twice(self.FILE, self._file_ev()))
        self.assertEqual("publish_failed", self.own.held_reason(self.FILE))
        self.assertIsNotNone(self._verified_in(self.strict.saved[-1], self.FILE))
        del self.rename_errors[self.FILE]
        self.assertEqual(staged_publish.PUBLISHED, self.pub.try_publish(self.FILE, self._gone()))

    def test_keeping_a_check_adds_no_save(self):
        with self.subTest("plain publication"):
            self._seed_file()
            self.calls.clear()
            self.assertEqual(staged_publish.PUBLISHED, self._publish_twice(self.FILE, self._file_ev()))
            before_move = self.calls[:self.calls.index("rename")]
            self.assertEqual(1, before_move.count("strict"))
            self.assertEqual(0, before_move.count("persist"))
        with self.subTest("held for a collision"):
            name = "Second.mkv"
            self.calls.clear()
            self._checked_but_held(name, False)
            self.assertEqual(1, self.calls.count("strict"))
            ordinary_n, strict_n = self.ordinary.n, self.strict.n
            for _ in range(3):
                self.assertEqual(staged_publish.HELD, self.pub.try_publish(name, self._listing(name, False)))
            self.assertEqual((ordinary_n, strict_n), (self.ordinary.n, self.strict.n))

    def test_within_one_run_a_changed_device_number_is_not_published(self):
        self._checked_but_held(self.FILE, False)
        os.remove(self._dl(self.FILE))

        def renumbered(*args, **kwargs):
            tree = _REAL_CAPTURE(*args, **kwargs)
            files = {rel: dict(ident, dev=ident["dev"] + 1) for rel, ident in tree.files.items()}
            return staged_publish.StagedTree(tree.ok, files, tree.problem)
        with patch.object(staged_publish, "capture_staged_tree", renumbered):
            outcomes = [self.pub.try_publish(self.FILE, self._gone()) for _ in range(3)]
        self._assert_never_published(outcomes, self.FILE)
        self.assertEqual("staged_invalid", self.own.held_reason(self.FILE))

    def _assert_published_from_check(self, name):
        record = self._rec(name)
        self.assertTrue(record["complete"])
        self.assertEqual(1, self.calls.count("rename"))
        self.assertLess(self.calls.index("strict"), self.calls.index("rename"))

    def test_a_listing_with_less_than_staging_keeps_the_check_and_the_release_is_published(self):
        with self.subTest("a file missing from the listing, collision kept, then removed"):
            name = "LessPackA"
            self._checked_but_held(name, True)
            less = {"e1.mkv": 6}
            self.assertEqual(staged_publish.HELD, self.pub.try_publish(name, self._evidence(dict(less))))
            self.assertEqual("collision", self.own.held_reason(name))
            self.assertTrue(self.own.has_verification(name))
            os.remove(self._dl(name))
            self.calls.clear()
            self.assertEqual(staged_publish.PUBLISHED, self.pub.try_publish(name, self._evidence(dict(less))))
            self.assertTrue(os.path.isfile(self._dl(name, "e1.mkv")))
            self.assertTrue(os.path.isfile(self._dl(name, "Season 1", "e2.mkv")))
            self._assert_published_from_check(name)
        with self.subTest("a single file listed smaller"):
            name = "LessFileB.mkv"
            self._checked_but_held(name, False)
            os.remove(self._dl(name))
            self.calls.clear()
            self.assertEqual(staged_publish.PUBLISHED, self.pub.try_publish(name, self._evidence({name: 4})))
            self._assert_published_from_check(name)
        with self.subTest("a folder file listed one byte smaller"):
            name = "LessPackC"
            self._checked_but_held(name, True)
            os.remove(self._dl(name))
            self.calls.clear()
            self.assertEqual(staged_publish.PUBLISHED,
                             self.pub.try_publish(name, self._evidence({"e1.mkv": 5, "Season 1/e2.mkv": 4})))
            self._assert_published_from_check(name)

    def test_less_than_staging_with_a_changed_staged_copy_is_not_published(self):
        name = "LessChanged"
        rid = self._checked_but_held(name, True)
        os.remove(self._dl(name))
        TestStagedPublisher._replace_with_same_size(self._staged(rid, name, "e1.mkv"), b"z" * 6)
        outcome = self.pub.try_publish(name, self._evidence({"e1.mkv": 5, "Season 1/e2.mkv": 4}))
        self.assertEqual(staged_publish.HELD, outcome)
        self.assertEqual("staged_invalid", self.own.held_reason(name))
        self.assertEqual([], self.renamed)
        self.assertTrue(self.own.has_verification(name))
        self.assertEqual(1, len(self._own_lines("warning", "is not the one that was checked", name)),
                         self._messages("warning"))

    def test_less_than_staging_without_a_check_is_held_as_before(self):
        rid = self._seed_pack()
        outcome = self._publish_twice(self.PACK, self._evidence({"e1.mkv": 6}))
        self._assert_held(self.PACK, rid, "staged_invalid", outcome)
        self.assertFalse(self.own.has_verification(self.PACK))

    def test_no_check_is_saved_while_the_release_is_stopped(self):
        rid = self._seed_file()
        self.persist.stopped_file_names.add(self.FILE)
        for _ in range(4):
            self.assertEqual(staged_publish.WAITING, self.pub.try_publish(self.FILE, self._file_ev()))
            self.assertFalse(self.own.has_verification(self.FILE))
        for saved in self.strict.saved:
            self.assertIsNone(self._verified_in(saved, self.FILE))
        self.persist.stopped_file_names.discard(self.FILE)
        outcomes = [self.pub.try_publish(self.FILE, self._gone()) for _ in range(5)]
        self.assertNotIn(staged_publish.PUBLISHED, outcomes)
        self.assertEqual(staged_publish.HELD, outcomes[-1])
        self.assertEqual("source_gone", self.own.held_reason(self.FILE))
        self.assertEqual([], self.renamed)
        self.assertTrue(os.path.isfile(self._staged(rid, self.FILE)))

    def test_no_check_is_saved_while_safe_moves_are_unavailable(self):
        self._seed_file()
        with patch.object(staged_publish, "probe_no_replace", return_value=False):
            self.assertFalse(self.pub.probe())
            self.assertEqual("unavailable", self.own.safe_publish_status)
            for _ in range(4):
                self.assertEqual(staged_publish.WAITING, self.pub.try_publish(self.FILE, self._file_ev()))
                self.assertFalse(self.own.has_verification(self.FILE))
        self.assertTrue(self.pub.probe())
        outcomes = [self.pub.try_publish(self.FILE, self._gone()) for _ in range(5)]
        self.assertNotIn(staged_publish.PUBLISHED, outcomes)
        self.assertEqual(staged_publish.HELD, outcomes[-1])
        self.assertEqual("source_gone", self.own.held_reason(self.FILE))
        # The probe's own moves go through the recording mover; only the release counts.
        self.assertNotIn(self.FILE, self.renamed)

    def test_an_over_limit_listing_removes_the_check(self):
        self._checked_but_held(self.PACK, True)
        outcome = self.pub.try_publish(self.PACK, self._evidence(None, too_many=True))
        self.assertEqual(staged_publish.HELD, outcome)
        self.assertEqual("staged_invalid", self.own.held_reason(self.PACK))
        self.assertFalse(self.own.has_verification(self.PACK))
        self.assertIsNone(self._verified_in(self.strict.saved[-1], self.PACK))
        os.remove(self._dl(self.PACK))
        outcomes = [self.pub.try_publish(self.PACK, self._gone()) for _ in range(3)]
        self._assert_never_published(outcomes, self.PACK)
        self.assertEqual(staged_publish.HELD, outcomes[-1])
        self.assertEqual("source_gone", self.own.held_reason(self.PACK))
        self.assertEqual([], self.renamed)

    def test_an_over_limit_listing_that_is_not_fresh_keeps_the_check(self):
        """A listing that is not fresh is never evidence, in either direction: it removes no check."""
        self._checked_but_held(self.PACK, True)
        strict_n = self.strict.n
        outcome = self.pub.try_publish(self.PACK, self._evidence(None, too_many=True, remote_ok=False))
        self.assertEqual(staged_publish.HELD, outcome)
        self.assertEqual("staged_invalid", self.own.held_reason(self.PACK))
        self.assertTrue(self.own.has_verification(self.PACK))
        self.assertEqual(strict_n, self.strict.n)
        os.remove(self._dl(self.PACK))
        self.assertEqual(staged_publish.PUBLISHED, self.pub.try_publish(self.PACK, self._gone()))
        self.assertTrue(os.path.isfile(self._dl(self.PACK, "e1.mkv")))
        self.assertTrue(os.path.isfile(self._dl(self.PACK, "Season 1", "e2.mkv")))

    def test_a_removed_collision_after_a_larger_listing_clears_the_held_reason(self):
        rid = self._checked_but_held(self.FILE, False)
        self.assertEqual(staged_publish.HELD, self.pub.try_publish(self.FILE, self._evidence({self.FILE: 12})))
        self.assertEqual("collision", self.own.held_reason(self.FILE))
        os.remove(self._dl(self.FILE))
        self.assertEqual(staged_publish.WAITING, self.pub.try_publish(self.FILE, self._evidence({self.FILE: 12})))
        self.assertIsNone(self.own.held_reason(self.FILE))
        self.assertIsNone(self._saved_record(self.ordinary.saved[-1], self.FILE)["held_reason"])
        self.assertFalse(self.own.has_verification(self.FILE))
        self.assertEqual([], self.renamed)
        outcomes = [self.pub.try_publish(self.FILE, self._gone()) for _ in range(3)]
        self._assert_never_published(outcomes, self.FILE)
        self.assertEqual(staged_publish.HELD, outcomes[-1])
        self.assertEqual("source_gone", self.own.held_reason(self.FILE))
        self.assertTrue(os.path.isfile(self._staged(rid, self.FILE)))

    def test_a_removed_collision_clears_the_held_reason_of_a_partial_release(self):
        name = "PartialFree.mkv"
        rid = self._seed_file(name=name, data=b"p" * 4)
        with open(self._dl(name), "wb") as f:
            f.write(b"d" * 7)
        self.assertEqual(staged_publish.HELD, self._publish_twice(name, self._evidence({name: 10})))
        self.assertEqual("collision", self.own.held_reason(name))
        os.remove(self._dl(name))
        self.assertEqual(staged_publish.WAITING, self.pub.try_publish(name, self._evidence({name: 10})))
        self.assertIsNone(self.own.held_reason(name))
        self.assertIsNone(self._saved_record(self.ordinary.saved[-1], name)["held_reason"])
        self.assertFalse(self.own.has_verification(name))
        self.assertEqual([], self.renamed)
        with open(self._staged(rid, name), "rb") as f:
            self.assertEqual(b"p" * 4, f.read())

    def _failed_move(self):
        rid = self._seed_file()
        self.rename_errors[self.FILE] = OSError(errno.EXDEV, "cross-device")
        self.assertEqual(staged_publish.HELD, self._publish_twice(self.FILE, self._file_ev()))
        self.assertEqual("publish_failed", self.own.held_reason(self.FILE))
        return rid

    def test_a_failed_move_reason_is_cleared_when_a_listing_shows_more(self):
        self._failed_move()
        self.assertEqual(staged_publish.WAITING, self.pub.try_publish(self.FILE, self._evidence({self.FILE: 12})))
        self.assertIsNone(self.own.held_reason(self.FILE))
        self.assertIsNone(self._saved_record(self.ordinary.saved[-1], self.FILE)["held_reason"])
        self.assertFalse(self.own.has_verification(self.FILE))
        # The failed move is in self.renamed: the fixture notes the attempt before it raises.
        moves = self.renamed.count(self.FILE)
        self.assertEqual(1, moves)
        del self.rename_errors[self.FILE]
        outcomes = [self.pub.try_publish(self.FILE, self._gone()) for _ in range(3)]
        self.assertNotIn(staged_publish.PUBLISHED, outcomes)
        self.assertEqual(staged_publish.HELD, outcomes[-1])
        self.assertEqual("source_gone", self.own.held_reason(self.FILE))
        self.assertEqual(moves, self.renamed.count(self.FILE))

    def test_a_failed_move_keeps_its_reason_until_a_listing_shows_more(self):
        self._failed_move()
        self.assertEqual(staged_publish.WAITING,
                         self.pub.try_publish(self.FILE, self._file_ev(remote_ok=False)))
        self.assertEqual("publish_failed", self.own.held_reason(self.FILE))
        root = self._staging_root()
        os.rename(root, root + "-aside")
        try:
            self.assertEqual(staged_publish.WAITING, self.pub.try_publish(self.FILE, self._file_ev()))
            self.assertEqual("publish_failed", self.own.held_reason(self.FILE))
        finally:
            os.rename(root + "-aside", root)
        self.assertEqual(staged_publish.HELD, self.pub.try_publish(self.FILE, self._file_ev()))
        self.assertEqual("publish_failed", self.own.held_reason(self.FILE))

    def test_a_mismatch_hold_keeps_its_reason_when_a_listing_shows_only_more(self):
        """
        Owner ruling D-69: a release held because its staged copy did not
        match the seedbox keeps that reason when a later listing shows only
        more than staging. Only a stored collision reason, and a failed-move
        reason on MORE, are cleared so that a release resumes (D-67).
        """
        rid = self._seed_pack()
        outcome = self._publish_twice(self.PACK, self._evidence({"e1.mkv": 5, "Season 1/e2.mkv": 5}))
        self._assert_held(self.PACK, rid, "staged_invalid", outcome)
        strict_n = self.strict.n
        renamed = list(self.renamed)
        for _ in range(3):
            outcome = self.pub.try_publish(self.PACK, self._evidence({"e1.mkv": 6, "Season 1/e2.mkv": 5}))
            self.assertEqual(staged_publish.WAITING, outcome)
            self.assertEqual("staged_invalid", self.own.held_reason(self.PACK))
            self.assertEqual("staged_invalid", self._saved_record(self.ordinary.saved[-1], self.PACK)["held_reason"])
            self.assertFalse(self.own.has_verification(self.PACK))
            for saved in self.strict.saved:
                self.assertIsNone(self._verified_in(saved, self.PACK))
        extra = {"e1.mkv": 6, "Season 1/e2.mkv": 4, "extra.mkv": 1}
        self.pub.try_publish(self.PACK, self._evidence(extra))
        self.assertEqual("staged_invalid", self.own.held_reason(self.PACK))
        self.assertEqual(strict_n, self.strict.n)
        self.assertEqual(renamed, self.renamed)
        self.assertFalse(os.path.lexists(self._dl(self.PACK)))
        self.assertTrue(os.path.isfile(self._staged(rid, self.PACK, "e1.mkv")))
        self.assertTrue(os.path.isfile(self._staged(rid, self.PACK, "Season 1", "e2.mkv")))

    # A staged_invalid hold set by the two-scan gone path (D-72) against a
    # staged_invalid hold set because the staged copy did not match (D-69).

    def _with_leftover(self, rid, name):
        with open(self._staged(rid, name + ".lftp"), "wb") as f:
            f.write(b"t")

    def _held_on_the_gone_path(self, name):
        """Two different seedbox scans without the release: held as staged_invalid by the gone path."""
        outcomes = [self.pub.try_publish(name, self._gone()) for _ in range(2)]
        self.assertEqual([staged_publish.WAITING, staged_publish.HELD], outcomes)
        self.assertEqual("staged_invalid", self.own.held_reason(name))

    def _leftover_gone_path_hold(self, name):
        """A checked release with an lftp leftover next to its staged copy, held by the gone path."""
        rid = self._checked_but_held(name, False)
        self._with_leftover(rid, name)
        os.remove(self._dl(name))
        self._held_on_the_gone_path(name)
        return rid

    @staticmethod
    def _touch(path):
        st = os.lstat(path)
        os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))

    def test_a_gone_path_hold_is_cleared_when_the_seedbox_lists_the_release_again(self):
        """D-72: a hold the gone path set ends on the first full check on which a fresh listing shows the release."""
        def missing(rid, name):
            os.remove(self._staged(rid, name))

        def leftover(rid, name):
            self._with_leftover(rid, name)

        def unreadable(rid, name):
            pass

        def _listing_fails(*args, **kwargs):
            return staged_publish.StagedTree(False, {}, "unreadable")

        cases = (("ListedMissing.mkv", missing),
                 ("ListedLeftover.mkv", leftover),
                 ("ListedUnreadable.mkv", unreadable))
        for name, change in cases:
            with self.subTest(change.__name__):
                rid = self._checked_but_held(name, False)
                change(rid, name)
                os.remove(self._dl(name))
                capture = _listing_fails if change is unreadable else _REAL_CAPTURE
                with patch.object(staged_publish, "capture_staged_tree", capture):
                    self._held_on_the_gone_path(name)
                    for _ in range(3):
                        outcome = self.pub.try_publish(name, self._listing(name, False))
                        self.assertEqual(staged_publish.WAITING, outcome)
                        self.assertIsNone(self.own.held_reason(name))
                        self.assertIsNone(self._saved_record(self.ordinary.saved[-1], name)["held_reason"])
                        self.assertNotIn(name, self.renamed)
                        self.assertFalse(os.path.lexists(self._dl(name)))
                        self.assertTrue(self.own.has_verification(name))

    def test_a_gone_path_hold_with_an_lftp_leftover_is_published_once_the_leftover_is_gone_and_the_listing_matches(
            self):
        """D-72: the leftover form waits once it is listed again and is then published by itself."""
        name = "ListedThenPublished.mkv"
        rid = self._leftover_gone_path_hold(name)
        self.assertEqual(staged_publish.WAITING, self.pub.try_publish(name, self._listing(name, False)))
        self.assertIsNone(self.own.held_reason(name))
        os.remove(self._staged(rid, name + ".lftp"))
        self.assertEqual(staged_publish.PUBLISHED, self.pub.try_publish(name, self._listing(name, False)))
        with open(self._dl(name), "rb") as f:
            self.assertEqual(b"m" * 10, f.read())

    def test_a_gone_path_hold_confirmed_as_a_mismatch_keeps_its_reason_when_a_listing_shows_only_more(self):
        """D-69: once a later full check finds the staged copy changed, the hold is a mismatch hold."""
        name = "ConfirmedMismatch.mkv"
        rid = self._leftover_gone_path_hold(name)
        os.remove(self._staged(rid, name + ".lftp"))
        self._touch(self._staged(rid, name))
        self.assertEqual(staged_publish.HELD, self.pub.try_publish(name, self._gone()))
        self.assertEqual("staged_invalid", self.own.held_reason(name))
        for _ in range(3):
            self.assertEqual(staged_publish.WAITING, self.pub.try_publish(name, self._evidence({name: 11})))
            self.assertEqual("staged_invalid", self.own.held_reason(name))
            self.assertNotIn(name, self.renamed)
            self.assertFalse(os.path.lexists(self._dl(name)))

    def test_a_mismatch_hold_met_by_the_gone_path_is_not_cleared_when_the_seedbox_lists_the_release_again(self):
        """D-72 and D-69: only a hold the gone path set is cleared, not a mismatch hold it meets later."""
        name = "MismatchThenGone.mkv"
        rid = self._checked_but_held(name, False)
        os.remove(self._dl(name))
        self._touch(self._staged(rid, name))
        self.assertEqual(staged_publish.HELD, self.pub.try_publish(name, self._gone()))
        self.assertEqual("staged_invalid", self.own.held_reason(name))
        os.remove(self._staged(rid, name))
        self._held_on_the_gone_path(name)
        for _ in range(3):
            self.assertEqual(staged_publish.WAITING, self.pub.try_publish(name, self._listing(name, False)))
            self.assertEqual("staged_invalid", self.own.held_reason(name))
            self.assertNotIn(name, self.renamed)

    def test_a_mismatch_hold_keeps_its_reason_when_its_staged_copy_goes_missing_while_listed(self):
        """D-69: a mismatch hold is not cleared when its staged copy goes missing while the release is listed."""
        name = "MismatchMissing.mkv"
        rid = self._seed_file(name=name)
        outcome = self._publish_twice(name, self._evidence({name: 9}))
        self.assertEqual(staged_publish.HELD, outcome)
        self.assertEqual("staged_invalid", self.own.held_reason(name))
        os.remove(self._staged(rid, name))
        for _ in range(3):
            self.assertEqual(staged_publish.WAITING, self.pub.try_publish(name, self._evidence({name: 10})))
            self.assertEqual("staged_invalid", self.own.held_reason(name))

    def test_a_gone_path_hold_from_before_a_restart_keeps_its_reason_until_the_release_can_be_published(self):
        """
        D-73: the gone-path marker is not kept across a restart, so after a
        restart (startup recovery run) the leftover form keeps its reason
        while listed, and is published once the leftover is gone. The missing
        form after a restart is decided by startup recovery and is not tested here.
        """
        name = "RestartedLeftover.mkv"
        rid = self._leftover_gone_path_hold(name)
        self._restart_from(self.ordinary.saved[-1])
        self.assertNotIn(name, self.pub.recover_at_startup())
        self.assertEqual("staged_invalid", self.own.held_reason(name))
        # The first call after a restart waits on the idle count; the three
        # calls after it are full checks.
        for _ in range(4):
            outcome = self.pub.try_publish(name, self._listing(name, False))
            self.assertEqual(staged_publish.WAITING, outcome)
            self.assertEqual("staged_invalid", self.own.held_reason(name))
            self.assertEqual("staged_invalid", self._saved_record(self.persist.to_str(), name)["held_reason"])
            if self.ordinary.saved:
                self.assertEqual("staged_invalid",
                                 self._saved_record(self.ordinary.saved[-1], name)["held_reason"])
            self.assertNotIn(name, self.renamed)
        os.remove(self._staged(rid, name + ".lftp"))
        self.assertEqual(staged_publish.PUBLISHED, self.pub.try_publish(name, self._listing(name, False)))
        with open(self._dl(name), "rb") as f:
            self.assertEqual(b"m" * 10, f.read())

    def test_a_gone_path_hold_found_to_be_a_mismatch_when_listed_again_is_held_and_stays_held(self):
        """D-69: a mismatch found on the check that clears a gone-path hold is stored, saved and kept."""
        def less(rid, name):
            self._touch(self._staged(rid, name))
            return {name: 9}

        def mixed(rid, name):
            return {name: 9, "extra.bin": 1}

        for name, change in (("ListedLess.mkv", less), ("ListedMixed.mkv", mixed)):
            with self.subTest(change.__name__):
                rid = self._leftover_gone_path_hold(name)
                os.remove(self._staged(rid, name + ".lftp"))
                listing = change(rid, name)
                self.assertEqual(staged_publish.HELD, self.pub.try_publish(name, self._evidence(listing)))
                self.assertEqual("staged_invalid", self.own.held_reason(name))
                self.assertEqual("staged_invalid", self._saved_record(self.ordinary.saved[-1], name)["held_reason"])
                for _ in range(3):
                    self.assertEqual(staged_publish.WAITING, self.pub.try_publish(name, self._evidence({name: 11})))
                    self.assertEqual("staged_invalid", self.own.held_reason(name))
                    self.assertEqual("staged_invalid",
                                     self._saved_record(self.ordinary.saved[-1], name)["held_reason"])
                    self.assertNotIn(name, self.renamed)
                    self.assertFalse(os.path.lexists(self._dl(name)))

    def test_the_gone_path_hold_marker_ends_with_the_hold_and_with_the_record(self):
        """D-72: the marker of a gone-path hold ends when publication begins and when the record is no longer staged."""
        marked = getattr(self.pub, "_gone_path_holds", None)
        self.assertIsNotNone(marked, "the publisher keeps no gone-path holds")
        # Publication begins and its durable save fails.
        first = "MarkerPublication.mkv"
        rid = self._leftover_gone_path_hold(first)
        self.assertIn(rid, self.pub._gone_path_holds)
        os.remove(self._staged(rid, first + ".lftp"))
        self.strict.fail_on = {self.strict.n + 1}
        self.assertEqual(staged_publish.WAITING, self.pub.try_publish(first, self._gone()))
        self.assertIsNone(self.own.held_reason(first))
        self.assertNotIn(first, self.renamed)
        self.assertNotIn(rid, self.pub._gone_path_holds)
        # The record is no longer staged.
        second = "MarkerRetired.mkv"
        rid = self._leftover_gone_path_hold(second)
        self.assertIn(rid, self.pub._gone_path_holds)
        self.assertTrue(self.own.retire(second, "test"))
        self.assertEqual(staged_publish.WAITING, self.pub.try_publish(second, self._gone()))
        self.assertNotIn(rid, self.pub._gone_path_holds)


class TestCheckIsSavedDurably(_CheckCase):
    """
    A kept or removed check is saved with the durable save, the answer is
    used, and a failed save is tried again on every later full check until
    it succeeds (Codex HIGH 2). What a restart finds depends on what reached
    the disk; each test that restarts says which restart it models.
    """

    def _with_collision(self, name=None, is_dir=False):
        name = name or self.FILE
        rid = self._seed(name, is_dir)
        with open(self._dl(name), "wb") as f:
            f.write(b"d" * 7)
        return rid

    def _no_saved_check(self, saver, name=None):
        for saved in saver.saved:
            self.assertIsNone(self._verified_in(saved, name or self.FILE))

    def test_failed_write_of_a_kept_check_is_retried_until_it_is_saved(self):
        self._with_collision()
        self.strict.fail_on = {1}
        self.assertEqual(staged_publish.HELD, self._publish_twice(self.FILE, self._file_ev()))
        self.assertEqual("collision", self.own.held_reason(self.FILE))
        self.assertTrue(self.own.has_verification(self.FILE))
        self._no_saved_check(self.strict)
        self.assertEqual(staged_publish.HELD, self.pub.try_publish(self.FILE, self._file_ev()))
        self.assertIsNotNone(self._verified_in(self.strict.saved[-1], self.FILE))
        strict_n = self.strict.n
        for _ in range(3):
            self.pub.try_publish(self.FILE, self._file_ev())
        self.assertEqual(strict_n, self.strict.n)

    def test_failed_folder_sync_of_a_kept_check_is_retried(self):
        """
        Models a process restart, which reads the replaced state file. After
        a power loss before the retry the older file may be back, which is
        the safe direction for a kept check (F4).
        """
        path = self._state_file()
        self._with_collision()
        with patch.object(_COMMON_PERSIST, "_fsync_directory", self._failing_on({1}, _REAL_FSYNC_DIRECTORY)):
            self.assertEqual(staged_publish.HELD, self._publish_twice(self.FILE, self._file_ev()))
            self.assertTrue(self.own.has_verification(self.FILE))
            # The file was replaced before the folder sync failed.
            self.assertIsNotNone(self._verified_in(self._state_text(path), self.FILE))
            self.assertEqual([], self.strict.saved)
            attempts = self.durable_attempts
            self.assertEqual(staged_publish.HELD, self.pub.try_publish(self.FILE, self._file_ev()))
            self.assertEqual(attempts + 1, self.durable_attempts)
            self.assertEqual(1, len(self.strict.saved))
            for _ in range(3):
                self.pub.try_publish(self.FILE, self._file_ev())
            self.assertEqual(attempts + 1, self.durable_attempts)
        self._restart_from(self._state_text(path))
        os.remove(self._dl(self.FILE))
        self.assertEqual(staged_publish.PUBLISHED, self._publish_twice(self.FILE, self._gone()))

    def test_failed_folder_sync_of_a_removed_check_then_a_process_restart_has_no_check(self):
        """
        Models a process restart after a failed folder sync: the replaced
        state file is read. A power loss in that window may bring the older
        file back, which is the case accepted under D-68 (F5b).
        """
        path = self._state_file()
        self._checked_but_held(self.FILE, False)
        with patch.object(_COMMON_PERSIST, "_fsync_directory", self._failing_on({1}, _REAL_FSYNC_DIRECTORY)):
            self.pub.try_publish(self.FILE, self._evidence({self.FILE: 12}))
        self.assertFalse(self.own.has_verification(self.FILE))
        self.assertIsNone(self._verified_in(self._state_text(path), self.FILE))
        self._restart_from(self._state_text(path))
        self.assertFalse(self.own.has_verification(self.FILE))
        os.remove(self._dl(self.FILE))
        outcomes = [self.pub.try_publish(self.FILE, self._gone()) for _ in range(3)]
        self._assert_never_published(outcomes, self.FILE)

    def test_failed_write_of_a_removed_check_is_retried_until_it_is_saved(self):
        """Models a process restart from the last successful durable save."""
        self._checked_but_held(self.FILE, False)
        self.strict.fail_on = {self.strict.n + 1}
        self.pub.try_publish(self.FILE, self._evidence({self.FILE: 12}))
        self.assertFalse(self.own.has_verification(self.FILE))
        self.assertIsNotNone(self._verified_in(self.strict.saved[-1], self.FILE))
        self.pub.try_publish(self.FILE, self._evidence({self.FILE: 12}))
        self.assertIsNone(self._verified_in(self.strict.saved[-1], self.FILE))
        strict_n = self.strict.n
        for _ in range(3):
            self.pub.try_publish(self.FILE, self._evidence({self.FILE: 12}))
        self.assertEqual(strict_n, self.strict.n)
        self._restart_from(self.strict.saved[-1])
        os.remove(self._dl(self.FILE))
        outcomes = [self.pub.try_publish(self.FILE, self._gone()) for _ in range(3)]
        self._assert_never_published(outcomes, self.FILE)

    def test_failed_write_of_a_check_removed_by_an_over_limit_listing_is_retried(self):
        self._checked_but_held(self.PACK, True)
        self.strict.fail_on = {self.strict.n + 1}
        outcome = self.pub.try_publish(self.PACK, self._evidence(None, too_many=True))
        self.assertEqual(staged_publish.HELD, outcome)
        self.assertEqual("staged_invalid", self.own.held_reason(self.PACK))
        self.assertFalse(self.own.has_verification(self.PACK))
        self.assertIsNotNone(self._verified_in(self.strict.saved[-1], self.PACK))
        self.pub.try_publish(self.PACK, self._evidence(None, too_many=True))
        self.assertIsNone(self._verified_in(self.strict.saved[-1], self.PACK))
        strict_n = self.strict.n
        for _ in range(3):
            self.pub.try_publish(self.PACK, self._evidence(None, too_many=True))
        self.assertEqual(strict_n, self.strict.n)

    def test_restart_before_a_failed_save_of_a_kept_check_was_retried_falls_back_to_held(self):
        """
        The safe direction. The fallback to Held needs both saves to fail:
        the durable save, and the best-effort ordinary save that follows a
        failed durable one. Models a restart, by process restart or power
        loss, with the older state file on disk.
        """
        self._with_collision()
        before = self.persist.to_str()
        self.assertIsNone(self._verified_in(before, self.FILE))
        self._fail_both_saves()
        self.assertEqual(staged_publish.HELD, self._publish_twice(self.FILE, self._file_ev()))
        self.assertEqual("collision", self.own.held_reason(self.FILE))
        self.assertTrue(self.own.has_verification(self.FILE))
        self.assertEqual([], self.strict.saved)
        self.assertEqual([], self.ordinary.saved)
        self._restart_from(before)
        self.assertFalse(self.own.has_verification(self.FILE))
        os.remove(self._dl(self.FILE))
        outcomes = [self.pub.try_publish(self.FILE, self._gone()) for _ in range(3)]
        self._assert_never_published(outcomes, self.FILE)
        self.assertEqual(staged_publish.HELD, outcomes[-1])
        self.assertEqual("source_gone", self.own.held_reason(self.FILE))

    def test_restart_after_only_the_durable_save_of_a_kept_check_failed_still_has_the_check(self):
        """
        Models a process restart after the best-effort ordinary save wrote
        the check; the comparison it records really happened.
        """
        self._with_collision()
        self.strict.fail_on = {1}
        self.assertEqual(staged_publish.HELD, self._publish_twice(self.FILE, self._file_ev()))
        self._no_saved_check(self.strict)
        self.assertIsNotNone(self._verified_in(self.ordinary.saved[-1], self.FILE))
        self._restart_from(self.ordinary.saved[-1])
        self.assertTrue(self.own.has_verification(self.FILE))
        os.remove(self._dl(self.FILE))
        self.assertEqual(staged_publish.PUBLISHED, self._publish_twice(self.FILE, self._gone()))

    def _removal_not_saved_then_restarted(self):
        self._checked_but_held(self.FILE, False)
        before = self.persist.to_str()
        self.assertIsNotNone(self._verified_in(before, self.FILE))
        strict_saved, ordinary_saved = len(self.strict.saved), len(self.ordinary.saved)
        self._fail_both_saves()
        self.pub.try_publish(self.FILE, self._evidence({self.FILE: 12}))
        self.assertFalse(self.own.has_verification(self.FILE))
        self.assertEqual((strict_saved, ordinary_saved), (len(self.strict.saved), len(self.ordinary.saved)))
        self._restart_from(before)
        self.assertTrue(self.own.has_verification(self.FILE))

    def test_restart_before_a_failed_removal_was_saved_brings_the_check_back(self):
        """
        Accepted behaviour (owner decision D-68, plan 131.1-36): a check whose
        removal could be saved neither durably nor by the ordinary save is
        back after a restart that comes before a later save succeeds. It is
        removed again on the next full check that sees more than staging.
        Models a restart, by process restart or power loss, with the older
        state file on disk. If this test fails because the check is not
        back, the behaviour changed: change this test, F5b and the records
        that name D-68.
        """
        self._removal_not_saved_then_restarted()
        self._publish_twice(self.FILE, self._evidence({self.FILE: 12}))
        self.assertFalse(self.own.has_verification(self.FILE))
        self.assertIsNone(self._verified_in(self.strict.saved[-1], self.FILE))

    def test_after_a_failed_removal_and_a_restart_a_gone_seedbox_copy_is_published_from_the_old_check(self):
        """
        Accepted behaviour (owner decision D-68): after a removal that could
        not be saved at all and a restart, a seedbox copy that is gone before
        a listing shows more again lets the release be published from the
        staged copy the old check covered. It needs failing disk writes, a
        restart and that order of events. Recorded so that it is a known
        outcome. Not closed with a write-ahead protocol in 1.8.2. Models a
        restart, by process restart or power loss, with the older state file
        on disk.
        """
        self._removal_not_saved_then_restarted()
        os.remove(self._dl(self.FILE))
        self.assertEqual(staged_publish.PUBLISHED, self._publish_twice(self.FILE, self._gone()))
        with open(self._dl(self.FILE), "rb") as f:
            self.assertEqual(b"m" * 10, f.read())

    def test_restart_after_only_the_durable_save_of_a_removal_failed_has_no_check(self):
        """
        D-68 needs both saves to fail: when only the durable save fails, the
        best-effort ordinary save writes the removal. Models a process
        restart that reads it.
        """
        self._checked_but_held(self.FILE, False)
        self.strict.fail_on = {self.strict.n + 1}
        self.pub.try_publish(self.FILE, self._evidence({self.FILE: 12}))
        self.assertEqual("collision", self.own.held_reason(self.FILE))
        self.assertIsNone(self._verified_in(self.ordinary.saved[-1], self.FILE))
        self._restart_from(self.ordinary.saved[-1])
        self.assertFalse(self.own.has_verification(self.FILE))
        os.remove(self._dl(self.FILE))
        outcomes = [self.pub.try_publish(self.FILE, self._gone()) for _ in range(3)]
        self._assert_never_published(outcomes, self.FILE)

    def test_no_durable_save_is_configured(self):
        self._build(strict=False)
        self.assertTrue(self.pub.probe())
        self._with_collision()
        self.assertEqual(staged_publish.WAITING, self.pub.try_publish(self.FILE, self._file_ev()))
        self.assertEqual(staged_publish.HELD, self.pub.try_publish(self.FILE, self._file_ev()))
        self.assertEqual("collision", self.own.held_reason(self.FILE))
        self.assertTrue(self.own.has_verification(self.FILE))
        for _ in range(3):
            self.assertEqual(staged_publish.HELD, self.pub.try_publish(self.FILE, self._file_ev()))
            self.assertEqual("collision", self.own.held_reason(self.FILE))
            self.assertTrue(self.own.has_verification(self.FILE))

    def test_a_failed_save_of_a_check_is_not_retried_while_the_staging_root_is_missing(self):
        self._with_collision()
        self.strict.fail_on = {1}
        self.assertEqual(staged_publish.HELD, self._publish_twice(self.FILE, self._file_ev()))
        self.assertTrue(self.own.has_verification(self.FILE))
        self._no_saved_check(self.strict)
        strict_n, ordinary_n = self.strict.n, self.ordinary.n
        root = self._staging_root()
        os.rename(root, root + "-aside")
        try:
            for _ in range(2):
                self.assertEqual(staged_publish.WAITING, self.pub.try_publish(self.FILE, self._file_ev()))
                self.assertEqual((strict_n, ordinary_n), (self.strict.n, self.ordinary.n))
        finally:
            os.rename(root + "-aside", root)
        self.pub.try_publish(self.FILE, self._evidence(None, too_many=True, remote_ok=False))
        self.assertEqual(strict_n, self.strict.n)
        self.assertEqual(staged_publish.HELD, self.pub.try_publish(self.FILE, self._file_ev()))
        self.assertEqual("collision", self.own.held_reason(self.FILE))
        self.assertEqual(strict_n + 1, self.strict.n)
        self.assertIsNotNone(self._verified_in(self.strict.saved[-1], self.FILE))


class TestStagedPublisherCrashRecovery(_PublisherCase):
    """
    Startup recovery and in-run resolution of pending publications (STAGE-03, D-36, D-39, D-51, D-53).

    A crash is simulated by reloading the state file as it was saved at the
    failure point into a new ControllerPersist, with a new ownership object
    (a new run id) and a new publisher.
    """

    # Helpers

    def _restart(self, saved, strict=True):
        """A new process started from the saved state file; the new publisher is probed."""
        self.persist = ControllerPersist.from_str(saved, max_tracked_files=100)
        self.ordinary = _Saver(self.calls, "persist", self.persist)
        self.strict = _Saver(self.calls, "strict", self.persist)
        self.reservations = RootReservations()
        self._build(strict=strict)
        self.assertTrue(self.pub.probe())
        return self.persist, self.own, self.pub

    def _armed(self, crash_at=None):
        """
        Rebuild over the current persist with a strict save that notes the
        state file at every call and stops the process (SystemExit) at call
        crash_at instead of saving.
        """
        states = []

        def strict_cb():
            states.append(self.persist.to_str())
            if len(states) == crash_at:
                raise SystemExit("crash")
            self.strict()
        self._build(strict_callback=strict_cb)
        self.assertTrue(self.pub.probe())
        return states

    def _ev_for(self, name, is_dir):
        return self._pack_ev() if is_dir else self._evidence({name: 10})

    def _seed_release(self, name, is_dir):
        return self._seed_pack(name=name) if is_dir else self._seed_file(name=name)

    def _crash_after_move(self, name, is_dir):
        """Publish name until it was moved and stop before its completion is saved; returns (id, saved state)."""
        rid = self._seed_release(name, is_dir)
        states = self._armed(crash_at=2)
        ev = self._ev_for(name, is_dir)
        self.assertEqual(staged_publish.WAITING, self.pub.try_publish(name, ev))
        with self.assertRaises(SystemExit):
            self.pub.try_publish(name, ev)
        self.assertTrue(os.path.lexists(self._dl(name)))
        self.assertEqual("publishing", self._saved_record(states[0], name)["phase"])
        return rid, states[0]

    def _published_with_snapshots(self, name, is_dir):
        """Publish name; returns (id, state before the pending save, state after publication, evidence)."""
        rid = self._seed_release(name, is_dir)
        older = self.persist.to_str()
        ev = self._ev_for(name, is_dir)
        self.assertEqual(staged_publish.PUBLISHED, self._publish_twice(name, ev))
        newer = self.persist.to_str()
        return rid, older, newer, ev

    def _move_back(self, name, rid):
        """The move did not survive: the release back in its 0700 record folder, nothing at the destination."""
        folder = self._staged(rid)
        os.makedirs(folder, exist_ok=True)
        os.chmod(folder, 0o700)
        os.rename(self._dl(name), self._staged(rid, name))

    def _begin_staged(self, name, rid, move=False):
        """Put name's single-file record into phase publishing with its staged identity; optionally move it."""
        self.assertTrue(self.own.begin_publication(name, {name: self._lident(self._staged(rid, name))}))
        if move:
            os.rename(self._staged(rid, name), self._dl(name))

    def _staged_identities(self, rid, name, is_dir):
        if not is_dir:
            return {name: self._lident(self._staged(rid, name))}
        return {rel: self._lident(self._staged(rid, name, *rel.split("/"))) for rel in self.PACK_FILES}

    @staticmethod
    def _without_run(entries):
        return {rel: {k: v for k, v in ident.items() if k != "run"} for rel, ident in entries.items()}

    def _dest_snapshot(self, name):
        path = self._dl(name)
        st = os.lstat(path)
        if stat.S_ISDIR(st.st_mode):
            return ("dir", st.st_ino, self._tree_snapshot(path))
        return _snapshot(path)

    def _pub_messages(self, level):
        return [str(c.args[0]) for c in getattr(self.pub_log, level).call_args_list if c.args]

    def _assert_unverified_after_recover(self, name, changed):
        self.assertEqual([name], changed)
        record = self._rec(name)
        self.assertEqual("unverified", record["phase"])
        self.assertEqual({}, record["files"])
        self.assertEqual({}, record["pending_files"])
        self.assertFalse(record["complete"])
        self.assertFalse(self.own.is_complete(name))
        self.assertEqual(REASON_NO_RECORD, self.own.record_reason(name))
        self.assertIsNotNone(self.own.content_reason(name))

    def _tamper_then_recover(self, name, is_dir, tamper):
        rid, saved = self._crash_after_move(name, is_dir)
        tamper(name)
        before = self._dest_snapshot(name)
        self._restart(saved)
        self._assert_unverified_after_recover(name, self.pub.recover_at_startup())
        self.assertEqual(before, self._dest_snapshot(name))
        return rid

    # Crash between the pending save and the move

    def test_crash_after_pending_saved_before_move(self):
        rid = self._seed_file()
        states = self._armed()
        self.rename_errors[self.FILE] = SystemExit("crash")
        self.assertEqual(staged_publish.WAITING, self.pub.try_publish(self.FILE, self._file_ev()))
        with self.assertRaises(SystemExit):
            self.pub.try_publish(self.FILE, self._file_ev())
        del self.rename_errors[self.FILE]
        self._restart(states[0])
        self.assertEqual("publishing", self._rec(self.FILE)["phase"])
        self.assertEqual([self.FILE], self.pub.recover_at_startup())
        record = self._rec(self.FILE)
        self.assertEqual("transferring", record["phase"])
        self.assertEqual({}, record["pending_files"])
        self.assertIsNone(record["held_reason"])
        self.assertTrue(os.path.isfile(self._staged(rid, self.FILE)))
        self.assertFalse(os.path.lexists(self._dl(self.FILE)))
        self.assertEqual(staged_publish.PUBLISHED, self._publish_twice(self.FILE, self._file_ev()))
        self.assertTrue(self.own.is_complete(self.FILE))

    # Crash between the move and the completion

    def test_crash_after_move_before_complete_recovers_on_exact_match(self):
        for name, is_dir in ((self.PACK, True), (self.FILE, False)):
            with self.subTest(name=name):
                rid, saved = self._crash_after_move(name, is_dir)
                pending = self._without_run(self._saved_record(saved, name)["pending_files"])
                self.assertTrue(os.path.isdir(self._staged(rid)))
                self._restart(saved)
                self.assertEqual([name], self.pub.recover_at_startup())
                record = self._rec(name)
                self.assertTrue(record["complete"])
                self.assertEqual("published", record["phase"])
                self.assertEqual(pending, self._without_run(record["files"]))
                self.assertIsNone(self.own.content_reason(name))
                self.assertFalse(os.path.lexists(self._staged(rid)))

    def test_crash_recover_ignores_device_number_change(self):
        rid, saved = self._crash_after_move(self.PACK, True)
        reloaded = ControllerPersist.from_str(saved, max_tracked_files=100)
        record = reloaded.ownership_get(self.PACK)
        for ident in record["pending_files"].values():
            ident["dev"] += 1
        reloaded.ownership_put(self.PACK, record)
        self._restart(reloaded.to_str())
        self.assertEqual([self.PACK], self.pub.recover_at_startup())
        self.assertTrue(self.own.is_complete(self.PACK))
        self.assertIsNone(self.own.content_reason(self.PACK))

    def test_crash_recover_mismatch_inode_is_unverified(self):
        def new_inode(name):
            path = self._dl(name, "e1.mkv")
            st = os.lstat(path)
            with open(path, "rb") as f:
                data = f.read()
            _write(path + ".new", data)
            os.replace(path + ".new", path)
            os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))
            self.assertNotEqual(st.st_ino, os.lstat(path).st_ino)
            self.assertEqual(st.st_size, os.lstat(path).st_size)
        self._tamper_then_recover(self.PACK, True, new_inode)

    def test_crash_recover_mismatch_size_is_unverified(self):
        def grow(name):
            path = self._dl(name, "e1.mkv")
            st = os.lstat(path)
            with open(path, "ab") as f:
                f.write(b"z")
            os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))
        self._tamper_then_recover(self.PACK, True, grow)

    def test_crash_recover_mismatch_mtime_is_unverified(self):
        def touch(name):
            path = self._dl(name, "e1.mkv")
            st = os.lstat(path)
            os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))
        self._tamper_then_recover(self.PACK, True, touch)

    def test_crash_recover_missing_file_is_unverified(self):
        self._tamper_then_recover(self.PACK, True, lambda name: os.remove(self._dl(name, "Season 1", "e2.mkv")))

    def test_crash_recover_destination_root_symlink_is_unverified(self):
        def link_root(name):
            aside = os.path.join(self.parent, "aside-" + name)
            os.rename(self._dl(name), aside)
            os.symlink(aside, self._dl(name))
        self._tamper_then_recover(self.PACK, True, link_root)
        self.assertTrue(os.path.islink(self._dl(self.PACK)))

    def test_crash_recover_wrong_root_type_is_unverified(self):
        def folder_instead(name):
            os.rename(self._dl(name), os.path.join(self.parent, "aside-" + name))
            os.mkdir(self._dl(name))
        self._tamper_then_recover(self.FILE, False, folder_instead)

    def test_crash_recover_symlinked_subfolder_is_unverified(self):
        def link_sub(name):
            aside = os.path.join(self.parent, "aside-season")
            os.rename(self._dl(name, "Season 1"), aside)
            os.symlink(aside, self._dl(name, "Season 1"))
        self._tamper_then_recover(self.PACK, True, link_sub)

    def test_crash_recover_unreadable_destination_is_unverified(self):
        rid, saved = self._crash_after_move(self.PACK, True)
        before = self._dest_snapshot(self.PACK)
        self._restart(saved)
        target = self._dl(self.PACK)
        real = os.lstat

        def lstat(path, *args, **kwargs):
            if path == target:
                raise PermissionError(errno.EACCES, "Permission denied", path)
            return real(path, *args, **kwargs)
        with patch.object(os, "lstat", lstat):
            changed = self.pub.recover_at_startup()
        self._assert_unverified_after_recover(self.PACK, changed)
        self.assertEqual(before, self._dest_snapshot(self.PACK))

    def test_crash_recover_extra_destination_file_stays_unrecorded(self):
        rid, saved = self._crash_after_move(self.PACK, True)
        pending = self._without_run(self._saved_record(saved, self.PACK)["pending_files"])
        _write(self._dl(self.PACK, "extra.srt"), b"s")
        self._restart(saved)
        self.assertEqual([self.PACK], self.pub.recover_at_startup())
        record = self._rec(self.PACK)
        self.assertTrue(record["complete"])
        self.assertEqual(pending, self._without_run(record["files"]))
        reason = self.own.content_reason(self.PACK)
        self.assertTrue(reason.startswith(REASON_UNOWNED_PREFIX), reason)
        self.assertIn("extra.srt", reason)

    # Other rows of the recovery table

    def test_recover_publishing_staged_and_destination_is_collision(self):
        rid = self._seed_file()
        self._begin_staged(self.FILE, rid)
        _write(self._dl(self.FILE), b"h" * 7)
        self._restart(self.persist.to_str())
        hand = self._dest_snapshot(self.FILE)
        staged = _snapshot(self._staged(rid, self.FILE))
        self.assertEqual([self.FILE], self.pub.recover_at_startup())
        record = self._rec(self.FILE)
        self.assertEqual("transferring", record["phase"])
        self.assertEqual("collision", record["held_reason"])
        self.assertEqual({}, record["pending_files"])
        self.assertEqual(hand, self._dest_snapshot(self.FILE))
        self.assertEqual(staged, _snapshot(self._staged(rid, self.FILE)))

    def test_recover_publishing_nothing_anywhere_is_retired(self):
        rid = self._seed_file()
        self._begin_staged(self.FILE, rid)
        os.remove(self._staged(rid, self.FILE))
        self._restart(self.persist.to_str())
        self.assertEqual([self.FILE], self.pub.recover_at_startup())
        self.assertFalse(self.own.has_record(self.FILE))
        self.assertFalse(os.path.lexists(self._staged(rid)))
        self.assertFalse(os.path.lexists(self._dl(self.FILE)))

    def test_recover_transferring_vacant_with_destination_is_unverified(self):
        for absent in (False, True):
            with self.subTest(record_folder_absent=absent):
                name = "V{}.mkv".format(int(absent))
                rid = self._seed_file(name=name)
                if absent:
                    shutil.rmtree(self._staged(rid))
                else:
                    os.remove(self._staged(rid, name))
                _write(self._dl(name), b"h" * 5)
                hand = self._dest_snapshot(name)
                self._restart(self.persist.to_str())
                self._assert_unverified_after_recover(name, self.pub.recover_at_startup())
                self.assertEqual(hand, self._dest_snapshot(name))

    def test_recover_transferring_vacant_without_destination_is_retired(self):
        rid = self._seed_file()
        os.remove(self._staged(rid, self.FILE))
        self._restart(self.persist.to_str())
        self.assertEqual([self.FILE], self.pub.recover_at_startup())
        self.assertFalse(self.own.has_record(self.FILE))
        self.assertFalse(os.path.lexists(self._staged(rid)))
        self.assertTrue(os.path.isdir(self._staging_root()))

    def test_recover_keeps_partial_staging(self):
        rid = self._seed_file()
        os.remove(self._staged(rid, self.FILE))
        _write(self._staged(rid, self.FILE + ".lftp"), b"p" * 4)
        self._restart(self.persist.to_str())
        record = self._rec(self.FILE)
        tree = self._tree_snapshot(self._staged(rid))
        self.assertEqual([], self.pub.recover_at_startup())
        self.assertEqual(record, self._rec(self.FILE))
        self.assertEqual(rid, self.own.record_id(self.FILE))
        self.assertEqual(tree, self._tree_snapshot(self._staged(rid)))

    def test_recover_keeps_held_records(self):
        rids = {}
        for reason in ("collision", "source_gone", "publish_failed", "staged_invalid"):
            name = reason + ".mkv"
            rids[name] = seed_staged(self.persist, self.tmp, name, False, held_reason=reason)
        self._restart(self.persist.to_str())
        records = {name: self._rec(name) for name in rids}
        tree = self._tree_snapshot(self._staging_root())
        self.assertEqual([], self.pub.recover_at_startup())
        for name in rids:
            self.assertEqual(records[name], self._rec(name))
        self.assertEqual(tree, self._tree_snapshot(self._staging_root()))

    def test_recover_keeps_empty_leftover_staging(self):
        rid = self._seed_file()
        os.remove(self._staged(rid, self.FILE))
        _write(self._staged(rid, self.FILE + ".lftp"), b"")
        self._restart(self.persist.to_str())
        record = self._rec(self.FILE)
        self.assertEqual([], self.pub.recover_at_startup())
        self.assertEqual(record, self._rec(self.FILE))
        self.assertTrue(os.path.isfile(self._staged(rid, self.FILE + ".lftp")))

    def test_recover_never_deletes_staged_data(self):
        rid_a = self._seed_file(name="A.mkv")
        os.remove(self._staged(rid_a, "A.mkv"))
        _write(self._staged(rid_a, "A.mkv.lftp"), b"p" * 4)
        seed_staged(self.persist, self.tmp, "B.mkv", False, held_reason="collision")
        rid_c = self._seed_pack(name="C")
        shutil.rmtree(self._staged(rid_c, "C"))
        rid_d, saved = self._crash_after_move("D", True)
        self._restart(saved)
        before = self._tree_snapshot(self._staging_root())
        self.assertEqual({"C", "D"}, set(self.pub.recover_at_startup()))
        expected = {key: value for key, value in before.items() if key not in (rid_c + "/", rid_d + "/")}
        self.assertEqual(expected, self._tree_snapshot(self._staging_root()))
        self.assertTrue(self.own.is_complete("D"))
        self.assertFalse(self.own.has_record("C"))

    # Untrusted staging (D-53)

    def test_recover_untrusted_staging_root_symlink(self):
        rids = {name: self._seed_file(name=name) for name in ("T.mkv", "P1.mkv", "P2.mkv", "P3.mkv")}
        self._begin_staged("P1.mkv", rids["P1.mkv"])
        self._begin_staged("P2.mkv", rids["P2.mkv"], move=True)
        self._begin_staged("P3.mkv", rids["P3.mkv"], move=True)
        st = os.lstat(self._dl("P3.mkv"))
        os.utime(self._dl("P3.mkv"), ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))
        self._restart(self.persist.to_str())
        decoy = os.path.join(self.parent, "decoy-root")
        os.mkdir(decoy)
        os.chmod(decoy, 0o700)
        for name, rid in rids.items():
            os.mkdir(os.path.join(decoy, rid))
            os.chmod(os.path.join(decoy, rid), 0o700)
            _write(os.path.join(decoy, rid, name), b"m" * 10)
        before = self._tree_snapshot(decoy)
        root = self._staging_root()
        os.rename(root, root + "-aside")
        os.symlink(decoy, root)
        self.pub.recover_at_startup()
        transferring = self._rec("T.mkv")
        self.assertEqual(("transferring", "staged_invalid"), (transferring["phase"], transferring["held_reason"]))
        p1 = self._rec("P1.mkv")
        self.assertEqual(("transferring", "staged_invalid", {}), (p1["phase"], p1["held_reason"], p1["pending_files"]))
        self.assertFalse(os.path.lexists(self._dl("P1.mkv")))
        self.assertTrue(self.own.is_complete("P2.mkv"))
        self.assertEqual("published", self._rec("P2.mkv")["phase"])
        self.assertEqual("unverified", self._rec("P3.mkv")["phase"])
        self.assertEqual(before, self._tree_snapshot(decoy))
        self.assertNotIn("T.mkv", self.renamed)
        self.assertNotIn("P1.mkv", self.renamed)

    def test_recover_untrusted_record_dir_wrong_mode(self):
        rid = self._seed_file()
        os.chmod(self._staged(rid), 0o755)
        self._restart(self.persist.to_str())
        self.assertEqual([self.FILE], self.pub.recover_at_startup())
        record = self._rec(self.FILE)
        self.assertEqual(("transferring", "staged_invalid"), (record["phase"], record["held_reason"]))
        for _ in range(3):
            self.assertNotEqual(staged_publish.PUBLISHED, self.pub.try_publish(self.FILE, self._file_ev()))
        self.assertNotIn(self.FILE, self.renamed)
        self.assertTrue(os.path.isfile(self._staged(rid, self.FILE)))
        self.assertFalse(self.own.is_complete(self.FILE))

    # Completed records whose move did not survive

    def test_recover_published_with_empty_record_folder_removes_folder_only(self):
        rid, older, newer, ev = self._published_with_snapshots(self.FILE, False)
        os.mkdir(self._staged(rid))
        os.chmod(self._staged(rid), 0o700)
        self._restart(newer)
        record = self._rec(self.FILE)
        self.assertEqual([], self.pub.recover_at_startup())
        self.assertFalse(os.path.lexists(self._staged(rid)))
        self.assertEqual(record, self._rec(self.FILE))
        self.assertIsNone(self.own.content_reason(self.FILE))

    def test_recover_published_untrusted_staging_unchanged(self):
        rid, older, newer, ev = self._published_with_snapshots(self.FILE, False)
        self._restart(newer)
        decoy = self._decoy_with(record_id=rid)
        before = self._tree_snapshot(decoy)
        root = self._staging_root()
        os.rename(root, root + "-aside")
        os.symlink(decoy, root)
        record = self._rec(self.FILE)
        warnings_before = len(self._pub_messages("warning"))
        self.assertEqual([], self.pub.recover_at_startup())
        self.assertEqual(record, self._rec(self.FILE))
        self.assertEqual(1, len(self._pub_messages("warning")) - warnings_before)
        self.assertEqual(before, self._tree_snapshot(decoy))
        self.assertIsNone(self.own.content_reason(self.FILE))

    def test_recover_published_without_record_folder_is_not_probed(self):
        names = ["Done{}.mkv".format(i) for i in range(10)]
        for name in names:
            seed_staged(self.persist, self.tmp, name, False, phase="published")
        root = self._staging_root()
        os.makedirs(root, exist_ok=True)
        os.chmod(root, 0o700)
        seen = []
        real = os.lstat

        def lstat(path, *args, **kwargs):
            seen.append(path)
            return real(path, *args, **kwargs)
        with patch.object(os, "lstat", lstat):
            self.assertEqual([], self.pub.recover_at_startup())
        probed = [p for p in seen if isinstance(p, str) and os.path.basename(p) in names]
        self.assertEqual([], probed)
        for name in names:
            self.assertEqual("published", self._rec(name)["phase"])

    # The four combinations of what a power loss can keep (D-39)

    def _assert_state_lost_move_survived(self, name, is_dir):
        rid, older, newer, ev = self._published_with_snapshots(name, is_dir)
        before = self._dest_snapshot(name)
        self._restart(older)
        record = self._rec(name)
        self.assertEqual("transferring", record["phase"])
        self.assertEqual({}, record["pending_files"])
        self._assert_unverified_after_recover(name, self.pub.recover_at_startup())
        self.assertEqual(before, self._dest_snapshot(name))

    def test_recover_from_older_snapshot_after_lost_pending_save(self):
        self._assert_state_lost_move_survived(self.FILE, False)

    def test_recover_from_older_snapshot_move_not_survived(self):
        rid = self._seed_file()
        older = self.persist.to_str()
        self._restart(older)
        self.assertEqual([], self.pub.recover_at_startup())
        self.assertEqual("transferring", self._rec(self.FILE)["phase"])
        self.assertTrue(os.path.isfile(self._staged(rid, self.FILE)))
        self.assertEqual(staged_publish.PUBLISHED, self._publish_twice(self.FILE, self._file_ev()))
        self.assertTrue(self.own.is_complete(self.FILE))

    def test_recover_combo_state_lost_move_survived(self):
        self._assert_state_lost_move_survived(self.PACK, True)

    def test_recover_combo_state_survived_move_lost(self):
        for name, is_dir in ((self.PACK, True), (self.FILE, False)):
            with self.subTest(name=name):
                rid, older, newer, ev = self._published_with_snapshots(name, is_dir)
                self._move_back(name, rid)
                identities = self._staged_identities(rid, name, is_dir)
                staged = self._tree_snapshot(self._staged(rid))
                self._restart(newer)
                self.assertEqual([name], self.pub.recover_at_startup())
                record = self._rec(name)
                self.assertEqual("transferring", record["phase"])
                self.assertFalse(record["complete"])
                self.assertEqual({}, record["files"])
                self.assertEqual({}, record["pending_files"])
                self.assertIsNone(record["held_reason"])
                self.assertEqual(rid, record["id"])
                self.assertIsNotNone(self.own.content_reason(name))
                self.assertEqual(staged, self._tree_snapshot(self._staged(rid)))
                self.assertEqual(staged_publish.PUBLISHED, self._publish_twice(name, ev))
                record = self._rec(name)
                self.assertTrue(record["complete"])
                self.assertEqual({rel: self._with_run(ident) for rel, ident in identities.items()}, record["files"])

    def test_recover_combo_state_survived_move_lost_destination_present(self):
        rid, older, newer, ev = self._published_with_snapshots(self.FILE, False)
        self._move_back(self.FILE, rid)
        _write(self._dl(self.FILE), b"h" * 7)
        hand = self._dest_snapshot(self.FILE)
        self._restart(newer)
        self.assertEqual([self.FILE], self.pub.recover_at_startup())
        record = self._rec(self.FILE)
        self.assertEqual(("transferring", "collision"), (record["phase"], record["held_reason"]))
        self.assertEqual({}, record["files"])
        self.assertFalse(record["complete"])
        self.assertEqual(hand, self._dest_snapshot(self.FILE))
        self.assertTrue(os.path.isfile(self._staged(rid, self.FILE)))

    def test_recover_combo_publishing_state_survived_move_lost(self):
        rid, saved = self._crash_after_move(self.FILE, False)
        self._move_back(self.FILE, rid)
        self._restart(saved)
        self.assertEqual([self.FILE], self.pub.recover_at_startup())
        record = self._rec(self.FILE)
        self.assertEqual(("transferring", None, {}), (record["phase"], record["held_reason"], record["pending_files"]))
        self.assertEqual(staged_publish.PUBLISHED, self._publish_twice(self.FILE, self._file_ev()))
        self.assertTrue(self.own.is_complete(self.FILE))

    def test_recover_combo_both_lost(self):
        rid, older, newer, ev = self._published_with_snapshots(self.FILE, False)
        self._move_back(self.FILE, rid)
        self._restart(older)
        self.assertEqual([], self.pub.recover_at_startup())
        record = self._rec(self.FILE)
        self.assertEqual(("transferring", rid), (record["phase"], record["id"]))
        self.assertEqual(staged_publish.PUBLISHED, self._publish_twice(self.FILE, ev))
        self.assertTrue(self.own.is_complete(self.FILE))

    def test_recover_combo_neither_lost(self):
        rid, older, newer, ev = self._published_with_snapshots(self.FILE, False)
        self._restart(newer)
        self.assertEqual([], self.pub.recover_at_startup())
        record = self._rec(self.FILE)
        self.assertTrue(record["complete"])
        self.assertEqual("published", record["phase"])
        self.assertIsNone(self.own.content_reason(self.FILE))

    # Reporting, scope and robustness

    def test_recover_reports_orphan_folders_once(self):
        root = self._staging_root()
        os.makedirs(root, exist_ok=True)
        os.chmod(root, 0o700)
        orphans = [uuid.uuid4().hex for _ in range(2)]
        for orphan in orphans:
            os.mkdir(os.path.join(root, orphan))
            os.chmod(os.path.join(root, orphan), 0o700)
        _write(os.path.join(root, orphans[0], "x.mkv"))
        self.assertEqual([], self.pub.recover_at_startup())
        warnings = self._pub_messages("warning")
        self.assertEqual(1, len(warnings), warnings)
        self.assertIn("2 staging folder", warnings[0])
        for orphan in orphans:
            self.assertTrue(os.path.isdir(os.path.join(root, orphan)))
        self.assertTrue(os.path.isfile(os.path.join(root, orphans[0], "x.mkv")))

    def test_recover_without_downloads_folder_is_noop(self):
        """Without a downloads folder no staged record is changed and nothing on disk is read."""
        rid = self._seed_file()
        os.remove(self._staged(rid, self.FILE))
        for value in (None, os.path.join(self.parent, "missing")):
            with self.subTest(local_path=value):
                self.context.config.lftp.local_path = value
                with patch.object(staged_publish, "open_downloads_dir", side_effect=AssertionError("disk read")), \
                        patch.object(staged_publish.os, "lstat", side_effect=AssertionError("disk read")):
                    self.assertEqual([], self.pub.recover_at_startup())
                self.assertEqual("transferring", self._rec(self.FILE)["phase"])
                self.assertEqual(rid, self._rec(self.FILE)["id"])

    def test_recover_without_downloads_folder_still_retires_legacy_incomplete(self):
        """C6: the legacy retirement reads the state only, so it also runs without a downloads folder."""
        self.persist.ownership_put("Legacy", self._record(complete=False))
        rid = self._seed_file()
        for value in (None, os.path.join(self.parent, "missing")):
            with self.subTest(local_path=value):
                self.persist.ownership_put("Legacy", self._record(complete=False))
                self.context.config.lftp.local_path = value
                saves = self.ordinary.n
                self.assertEqual(["Legacy"], self.pub.recover_at_startup())
                self.assertIsNone(self._rec("Legacy"))
                self.assertEqual(saves + 1, self.ordinary.n)
                self.assertEqual(rid, self._rec(self.FILE)["id"])
                self.assertIn("Ownership record for 'Legacy' retired: started before transfer staging; not owned",
                              [str(c.args[0]) for c in self.logger.info.call_args_list if c.args])

    def test_recover_retires_legacy_incomplete_keeps_legacy_complete(self):
        """D-05, D-44: an incomplete record from before staging is not owned; a complete one is kept."""
        os.makedirs(self._dl("Legacy"))
        partial = self._dl("Legacy", "e1.mkv.lftp")
        with open(partial, "wb") as f:
            f.write(b"p" * 4)
        done = self._dl("Done.mkv")
        with open(done, "wb") as f:
            f.write(b"d" * 10)
        self.persist.ownership_put("Legacy", self._record(complete=False))
        seed_legacy_owned(self.persist, "Done.mkv", False, files={"Done.mkv": dict(self._lident(done), run="previous")})
        done_record = self._rec("Done.mkv")
        before = {path: (os.lstat(path).st_ino, os.lstat(path).st_mtime_ns, open(path, "rb").read())
                  for path in (partial, done)}
        self.assertEqual(["Legacy"], self.pub.recover_at_startup())
        self.assertIsNone(self._rec("Legacy"))
        self.assertEqual(done_record, self._rec("Done.mkv"))
        self.assertTrue(self.own.is_complete("Done.mkv"))
        self.assertIsNone(self.own.content_reason("Done.mkv"))
        after = {path: (os.lstat(path).st_ino, os.lstat(path).st_mtime_ns, open(path, "rb").read())
                 for path in (partial, done)}
        self.assertEqual(before, after)
        on_disk = ControllerPersist.from_str(self.ordinary.saved[-1])
        self.assertIsNone(on_disk.ownership_get("Legacy"))

    def test_recover_survives_one_bad_record(self):
        for name in ("A.mkv", "B.mkv"):
            self._begin_staged(name, self._seed_file(name=name), move=True)
        self._restart(self.persist.to_str())
        real = self.own.pending_matches_destination

        def matches(name):
            if name == "A.mkv":
                raise RuntimeError("boom")
            return real(name)
        with patch.object(self.own, "pending_matches_destination", side_effect=matches):
            changed = self.pub.recover_at_startup()
        self.assertEqual({"A.mkv", "B.mkv"}, set(changed))
        self.assertEqual("unverified", self._rec("A.mkv")["phase"])
        self.assertTrue(self.own.is_complete("B.mkv"))
        self.assertEqual(1, self.pub_log.exception.call_count)

    def test_recover_saves_its_changes(self):
        with self.subTest("changed, nothing completed"):
            rid = self._seed_file(name="V.mkv")
            os.remove(self._staged(rid, "V.mkv"))
            _write(self._dl("V.mkv"))
            self._restart(self.persist.to_str())
            ordinary, strict = self.ordinary.n, self.strict.n
            self.assertEqual(["V.mkv"], self.pub.recover_at_startup())
            self.assertEqual((1, 0), (self.ordinary.n - ordinary, self.strict.n - strict))
            self.assertEqual("unverified", self._saved_record(self.ordinary.saved[-1], "V.mkv")["phase"])
        with self.subTest("completed"):
            rid, saved = self._crash_after_move(self.FILE, False)
            self._restart(saved)
            ordinary, strict = self.ordinary.n, self.strict.n
            self.assertEqual([self.FILE], self.pub.recover_at_startup())
            self.assertEqual((0, 1), (self.ordinary.n - ordinary, self.strict.n - strict))
            self.assertTrue(self._saved_record(self.strict.saved[-1], self.FILE)["complete"])

    def test_recover_save_failure_reopens_completions(self):
        rid, saved = self._crash_after_move(self.FILE, False)
        self._restart(saved)
        errors_before = len(self._pub_messages("error"))
        self.strict.fail_always = True
        self.assertEqual([], self.pub.recover_at_startup())
        record = self._rec(self.FILE)
        self.assertEqual("publishing", record["phase"])
        self.assertEqual({self.FILE}, set(record["pending_files"]))
        self.assertFalse(record["complete"])
        self.assertEqual(1, len(self._pub_messages("error")) - errors_before)
        self.strict.fail_always = False
        self.assertEqual(staged_publish.PUBLISHED, self.pub.try_publish(self.FILE, self._file_ev()))
        self.assertTrue(self.own.is_complete(self.FILE))

    def test_recover_completion_needs_strict_save(self):
        rid, saved = self._crash_after_move(self.FILE, False)
        self._restart(saved, strict=False)
        self.pub.recover_at_startup()
        self.assertEqual("publishing", self._rec(self.FILE)["phase"])
        for _ in range(3):
            self.assertEqual(staged_publish.WAITING, self.pub.try_publish(self.FILE, self._file_ev()))
        record = self._rec(self.FILE)
        self.assertEqual("publishing", record["phase"])
        self.assertFalse(record["complete"])
        self.assertFalse(self.own.is_complete(self.FILE))

    def test_recover_dir_fsync_failure_leaves_publishing(self):
        rid, saved = self._crash_after_move(self.FILE, False)
        self._restart(saved)
        complete = MagicMock(wraps=self.own.complete_publication)
        with patch.object(staged_publish, "fsync_dir_fd", side_effect=OSError(errno.EIO, "sync failed")), \
                patch.object(self.own, "complete_publication", complete):
            self.assertEqual([], self.pub.recover_at_startup())
        complete.assert_not_called()
        record = self._rec(self.FILE)
        self.assertEqual("publishing", record["phase"])
        self.assertEqual({self.FILE}, set(record["pending_files"]))
        self.assertFalse(record["complete"])
        self.assertEqual(staged_publish.PUBLISHED, self.pub.try_publish(self.FILE, self._file_ev()))
        self.assertTrue(self.own.is_complete(self.FILE))

    # A downloads folder that is present but empty (CR-01, STAGE-03)

    def _unmount(self):
        """The downloads folder set aside and an empty folder in its place (a locked or unmounted share)."""
        self.away = self.tmp + "-away"
        os.rename(self.tmp, self.away)
        os.mkdir(self.tmp)
        return self.away

    def _remount(self):
        """The real downloads folder back; fails when anything was created in the stand-in."""
        os.rmdir(self.tmp)
        os.rename(self.away, self.tmp)

    def _three_staged_records(self):
        """A transferring partial, a transferring folder held for a collision and a publishing folder."""
        rid_partial = self._seed_file(name="Partial.mkv")
        os.remove(self._staged(rid_partial, "Partial.mkv"))
        _write(self._staged(rid_partial, "Partial.mkv.lftp"), b"p" * 4)
        seed_staged(self.persist, self.tmp, "HeldPack", True, held_reason="collision")
        rid_pub = self._seed_pack(name="Pub")
        self.assertTrue(self.own.begin_publication("Pub", self._staged_identities(rid_pub, "Pub", True)))
        self._restart(self.persist.to_str())
        return {name: copy.deepcopy(self._rec(name)) for name in ("Partial.mkv", "HeldPack", "Pub")}

    def _assert_records_unchanged(self, records):
        for name, record in records.items():
            self.assertEqual(record, self._rec(name), name)
            self.assertIsNotNone(record["id"])

    def test_recover_empty_downloads_folder_keeps_staged_held_and_publishing_records(self):
        records = self._three_staged_records()
        self.assertEqual("publishing", records["Pub"]["phase"])
        self.assertTrue(records["Pub"]["pending_files"])
        before = self._tree_snapshot(self.tmp)
        saves = (self.ordinary.n, self.strict.n)
        self._unmount()
        self.assertEqual([], self.pub.recover_at_startup())
        self._assert_records_unchanged(records)
        self.assertEqual(saves, (self.ordinary.n, self.strict.n))
        self.assertEqual(before, self._tree_snapshot(self.away))
        self.assertEqual([], os.listdir(self.tmp))
        warnings = self._pub_messages("warning")
        self.assertEqual(1, len(warnings), warnings)
        self.assertIn("3", warnings[0])
        self.assertNotIn(self.parent, warnings[0])
        self.assertNotIn(self.tmp, warnings[0])
        self.assertEqual([], [m for m in self._messages("warning") if "staging" in m.lower()])
        self._remount()
        self.assertEqual(before, self._tree_snapshot(self.tmp))

    def test_recover_missing_staging_root_with_destination_keeps_records(self):
        records = self._three_staged_records()
        before = self._tree_snapshot(self.tmp)
        self._unmount()
        _write(self._dl("Partial.mkv"), b"h" * 10)
        _write(self._dl("HeldPack", "e1.mkv"), b"h" * 10)
        for rel, data in self.PACK_FILES.items():
            _write(self._dl("Pub", *rel.split("/")), data)
        placed = self._tree_snapshot(self.tmp)
        self.assertEqual([], self.pub.recover_at_startup())
        self._assert_records_unchanged(records)
        for name in records:
            self.assertNotEqual("unverified", self._rec(name)["phase"])
            self.assertFalse(self._rec(name)["complete"])
        self.assertEqual(placed, self._tree_snapshot(self.tmp))
        self.assertEqual(before, self._tree_snapshot(self.away))

    def test_recover_absent_record_folder_under_present_root_still_retired(self):
        rid = self._seed_file()
        shutil.rmtree(self._staged(rid))
        self._restart(self.persist.to_str())
        self.assertEqual([self.FILE], self.pub.recover_at_startup())
        self.assertFalse(self.own.has_record(self.FILE))
        self.assertTrue(os.path.isdir(self._staging_root()))
        self.assertEqual([], self._pub_messages("warning"))

    def test_resolve_in_run_missing_staging_root_keeps_publishing_record(self):
        rids = {}
        for name, moved in (("Staged.mkv", False), ("Moved.mkv", True)):
            rids[name] = self._seed_file(name=name)
            self._begin_staged(name, rids[name], move=moved)
        records = {name: copy.deepcopy(self._rec(name)) for name in rids}
        before = self._tree_snapshot(self.tmp)
        saves = (self.ordinary.n, self.strict.n)
        self._unmount()
        for _ in range(3):
            for name in rids:
                outcome = self.pub.try_publish(name, self._evidence({name: 10}))
                self.assertNotIn(outcome, (staged_publish.PUBLISHED, staged_publish.HELD), name)
        self._assert_records_unchanged(records)
        for name in rids:
            self.assertEqual("publishing", self._rec(name)["phase"])
            self.assertTrue(self._rec(name)["pending_files"])
            warnings = [m for m in self._messages("warning") if "'{}'".format(name) in m]
            self.assertEqual(1, len(warnings), warnings)
            self.assertNotIn(self.parent, warnings[0])
        self.assertEqual(saves, (self.ordinary.n, self.strict.n))
        self.assertEqual([], self.renamed)
        self.assertEqual(before, self._tree_snapshot(self.away))
        self.assertEqual([], os.listdir(self.tmp))

    def test_try_publish_missing_staging_root_changes_no_held_reason(self):
        gone = self._seed_file(name="Gone.mkv")
        back = seed_staged(self.persist, self.tmp, "Back.mkv", False, files=b"m" * 10, held_reason="source_gone")
        coll = self._seed_file(name="Coll.mkv")
        many = self._seed_file(name="Many.mkv")
        records = {name: copy.deepcopy(self._rec(name)) for name in ("Gone.mkv", "Back.mkv", "Coll.mkv", "Many.mkv")}
        before = self._tree_snapshot(self.tmp)
        saves = (self.ordinary.n, self.strict.n)
        self._unmount()
        with self.subTest("release gone from the seedbox on different scans"):
            for scan_id in (1.0, 2.0, 3.0, 4.0):
                self.assertEqual(staged_publish.WAITING,
                                 self.pub.try_publish("Gone.mkv", self._evidence(None, scan_id=scan_id)))
            self.assertIsNone(self.own.held_reason("Gone.mkv"))
        with self.subTest("source_gone kept while the release is listed again"):
            for _ in range(3):
                self.assertEqual(staged_publish.WAITING,
                                 self.pub.try_publish("Back.mkv", self._evidence({"Back.mkv": 10})))
            self.assertEqual("source_gone", self.own.held_reason("Back.mkv"))
        with self.subTest("entry at the release's name in the stand-in folder"):
            _write(self._dl("Coll.mkv"), b"h" * 7)
            for _ in range(3):
                self.assertEqual(staged_publish.WAITING,
                                 self.pub.try_publish("Coll.mkv", self._evidence({"Coll.mkv": 10})))
            self.assertIsNone(self.own.held_reason("Coll.mkv"))
        with self.subTest("too many files"):
            for _ in range(3):
                self.assertEqual(staged_publish.WAITING,
                                 self.pub.try_publish("Many.mkv", self._evidence({"Many.mkv": 10}, too_many=True)))
            self.assertIsNone(self.own.held_reason("Many.mkv"))
        self._assert_records_unchanged(records)
        self.assertEqual(saves, (self.ordinary.n, self.strict.n))
        self.assertEqual([], self.renamed)
        self.assertEqual(before, self._tree_snapshot(self.away))
        os.remove(self._dl("Coll.mkv"))
        self._remount()
        self.assertEqual(staged_publish.PUBLISHED, self.pub.try_publish("Coll.mkv", self._evidence({"Coll.mkv": 10})))
        self.assertTrue(self.own.is_complete("Coll.mkv"))
        for name, rid in (("Gone.mkv", gone), ("Back.mkv", back), ("Many.mkv", many)):
            self.assertEqual(rid, self.own.record_id(name))
        self.assertEqual(coll, records["Coll.mkv"]["id"])

    # In-run resolution of a record left in phase publishing

    def test_in_run_publishing_record_is_resolved(self):
        with self.subTest("moved, exact match"):
            rid = self._seed_file(name="M.mkv")
            self._begin_staged("M.mkv", rid, move=True)
            self.assertEqual(staged_publish.PUBLISHED, self.pub.try_publish("M.mkv", self._evidence({"M.mkv": 10})))
            self.assertTrue(self.own.is_complete("M.mkv"))
            self.assertFalse(os.path.lexists(self._staged(rid)))
        with self.subTest("still staged, destination present"):
            rid = self._seed_file(name="C.mkv")
            self._begin_staged("C.mkv", rid)
            _write(self._dl("C.mkv"), b"h" * 3)
            self.assertEqual(staged_publish.HELD, self.pub.try_publish("C.mkv", self._evidence({"C.mkv": 10})))
            record = self._rec("C.mkv")
            self.assertEqual(("transferring", "collision"), (record["phase"], record["held_reason"]))
        with self.subTest("moved, changed"):
            rid = self._seed_file(name="X.mkv")
            self._begin_staged("X.mkv", rid, move=True)
            st = os.lstat(self._dl("X.mkv"))
            os.utime(self._dl("X.mkv"), ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))
            self.assertEqual(staged_publish.HELD, self.pub.try_publish("X.mkv", self._evidence({"X.mkv": 10})))
            self.assertEqual("unverified", self._rec("X.mkv")["phase"])
        with self.subTest("still staged, nothing at the destination"):
            rid = self._seed_file(name="S.mkv")
            self._begin_staged("S.mkv", rid)
            self.assertEqual(staged_publish.WAITING, self.pub.try_publish("S.mkv", self._evidence({"S.mkv": 10})))
            record = self._rec("S.mkv")
            self.assertEqual(("transferring", None), (record["phase"], record["held_reason"]))
        for name in ("M.mkv", "C.mkv", "X.mkv", "S.mkv"):
            self.assertNotEqual("publishing", self._rec(name)["phase"])

    def _failed_completion_save(self, fail_on):
        rid = self._seed_file()
        self.strict.fail_on = set(fail_on)
        self.assertEqual(staged_publish.WAITING, self._publish_twice(self.FILE, self._file_ev()))
        self.assertEqual("publishing", self._rec(self.FILE)["phase"])
        self.assertTrue(os.path.isfile(self._dl(self.FILE)))
        return rid

    def test_in_run_completion_after_failed_save(self):
        self._failed_completion_save({2})
        pending = self._rec(self.FILE)["pending_files"]
        self.assertEqual(staged_publish.PUBLISHED, self.pub.try_publish(self.FILE, self._file_ev()))
        record = self._rec(self.FILE)
        self.assertTrue(record["complete"])
        self.assertEqual(pending, record["files"])
        self.assertEqual(1, self.renamed.count(self.FILE))

    def test_in_run_completion_save_fails_again_stays_publishing(self):
        self._failed_completion_save({2, 3})
        self.assertEqual(staged_publish.WAITING, self.pub.try_publish(self.FILE, self._file_ev()))
        record = self._rec(self.FILE)
        self.assertEqual("publishing", record["phase"])
        self.assertFalse(record["complete"])
        self.assertEqual(1, self.renamed.count(self.FILE))

    def test_in_run_dir_fsync_failure_retried_then_published(self):
        rid = self._seed_file()
        with patch.object(staged_publish, "fsync_dir_fd", self._fail_fsync_of(self._staged(rid))):
            self.assertEqual(staged_publish.WAITING, self._publish_twice(self.FILE, self._file_ev()))
        self.assertEqual("publishing", self._rec(self.FILE)["phase"])
        order = []
        rec_ino = os.lstat(self._staged(rid)).st_ino
        dl_ino = os.lstat(self.tmp).st_ino

        def sync(fd):
            ino = os.fstat(fd).st_ino
            order.append("staging" if ino == rec_ino else "downloads" if ino == dl_ino else "other")
            return _REAL_FSYNC_DIR_FD(fd)
        real_complete = self.own.complete_publication

        def complete(name):
            order.append("complete")
            return real_complete(name)
        with patch.object(staged_publish, "fsync_dir_fd", sync), \
                patch.object(self.own, "complete_publication", complete):
            self.assertEqual(staged_publish.PUBLISHED, self.pub.try_publish(self.FILE, self._file_ev()))
        self.assertIn("complete", order)
        self.assertEqual({"staging", "downloads"}, set(order[:order.index("complete")]))
        self.assertFalse(os.path.lexists(self._staged(rid)))
        self.assertTrue(self.own.is_complete(self.FILE))
        self.assertEqual(1, self.renamed.count(self.FILE))

    def test_in_run_dir_fsync_still_failing_stays_publishing(self):
        rid = self._seed_file()
        with patch.object(staged_publish, "fsync_dir_fd", self._fail_fsync_of(self._staged(rid))):
            self.assertEqual(staged_publish.WAITING, self._publish_twice(self.FILE, self._file_ev()))
            self.assertEqual(staged_publish.WAITING, self.pub.try_publish(self.FILE, self._file_ev()))
        record = self._rec(self.FILE)
        self.assertEqual("publishing", record["phase"])
        self.assertFalse(record["complete"])
        self.assertEqual(1, self.strict.n)
        self.assertEqual(1, len(self._messages("warning")), self._messages("warning"))

    def test_in_run_resolve_takes_the_reservation(self):
        self._failed_completion_save({2})
        token = self.reservations.acquire(self.FILE, "delete_staged")
        self.assertEqual(staged_publish.BUSY, self.pub.try_publish(self.FILE, self._file_ev()))
        record = self._rec(self.FILE)
        self.assertEqual("publishing", record["phase"])
        self.assertFalse(record["complete"])
        token.release()
        self.assertEqual(staged_publish.PUBLISHED, self.pub.try_publish(self.FILE, self._file_ev()))

    # A saved post-transfer check across a restart (D-58)

    def _checked_then_restarted(self, name, is_dir):
        """
        A complete release matched by a fresh listing and held for a
        collision, then a process restart from the last ordinary save;
        returns the record id.
        """
        rid = self._seed_release(name, is_dir)
        with open(self._dl(name), "wb") as f:
            f.write(b"d" * 7)
        self.assertEqual(staged_publish.HELD, self._publish_twice(name, self._ev_for(name, is_dir)))
        self.assertEqual("collision", self.own.held_reason(name))
        self.assertTrue(self.own.has_verification(name), "no check was kept")
        self.assertTrue(self.strict.saved, "the check was not saved durably")
        self.assertIsNotNone(self._saved_record(self.strict.saved[-1], name).get("verified"))
        saved = self.ordinary.saved[-1]
        self._restart(saved)
        return rid

    def test_checked_release_is_published_after_a_restart_when_the_seedbox_copy_is_gone(self):
        """Models a process restart from the saved state file."""
        for name, is_dir in (("RestartFile.mkv", False), ("RestartPack", True)):
            with self.subTest(name):
                self._checked_then_restarted(name, is_dir)
                self.assertTrue(self.own.has_verification(name))
                os.remove(self._dl(name))
                self.assertEqual(staged_publish.PUBLISHED, self._publish_twice(name, self._evidence(None)))
                self.assertTrue(self._rec(name)["complete"])

    def test_after_a_restart_a_renumbered_device_does_not_block_a_checked_release(self):
        """Models a process restart after which the device number differs (D-23)."""
        self._checked_then_restarted(self.FILE, False)
        os.remove(self._dl(self.FILE))

        def renumbered(*args, **kwargs):
            tree = _REAL_CAPTURE(*args, **kwargs)
            files = {rel: dict(ident, dev=ident["dev"] + 1) for rel, ident in tree.files.items()}
            return staged_publish.StagedTree(tree.ok, files, tree.problem)
        with patch.object(staged_publish, "capture_staged_tree", renumbered):
            self.assertEqual(staged_publish.PUBLISHED, self._publish_twice(self.FILE, self._evidence(None)))

    def test_staged_copy_changed_while_stopped_is_not_published(self):
        """Models a process restart; the staged file was replaced while the app was not running."""
        rid = self._checked_then_restarted(self.FILE, False)
        TestStagedPublisher._replace_with_same_size(self._staged(rid, self.FILE), b"z" * 10)
        os.remove(self._dl(self.FILE))
        outcomes = [self.pub.try_publish(self.FILE, self._evidence(None)) for _ in range(3)]
        self.assertNotIn(staged_publish.PUBLISHED, outcomes)
        self.assertFalse(os.path.lexists(self._dl(self.FILE)))
        self.assertEqual("staged_invalid", self.own.held_reason(self.FILE))

    def test_crash_before_the_move_keeps_the_check(self):
        """Models a crash after the durable save and before the move, then a process restart."""
        self._seed_file()

        def crash():
            raise SystemExit("crash")
        self.rename_hooks[self.FILE] = crash
        with self.assertRaises(SystemExit):
            self._publish_twice(self.FILE, self._file_ev())
        saved = self.strict.saved[-1]
        record = self._saved_record(saved, self.FILE)
        self.assertEqual("publishing", record["phase"])
        self.assertIsNotNone(record.get("verified"))
        self._restart(saved)
        self.rename_hooks.clear()
        self.pub.recover_at_startup()
        self.assertEqual("transferring", self.own.phase(self.FILE))
        self.assertTrue(self.own.has_verification(self.FILE))
        self.assertEqual(staged_publish.PUBLISHED, self._publish_twice(self.FILE, self._evidence(None)))


class TestSupportCheckWhileStagingUnavailable(_PublisherCase):
    """D-55: the support check only opens the staging root while staged records exist."""

    def _unmount(self):
        """The downloads folder set aside and an empty folder in its place (a locked or unmounted share)."""
        self.away = self.tmp + "-away"
        os.rename(self.tmp, self.away)
        os.mkdir(self.tmp)
        return self.away

    def _remount(self):
        os.rmdir(self.tmp)
        os.rename(self.away, self.tmp)

    def _unknown(self):
        """A new ownership object and publisher over the same state: status unknown, never probed."""
        self._build()
        self.assertEqual("unknown", self.own.safe_publish_status)

    def _two_records(self):
        """A transferring and a publishing record under a real staging root."""
        self._seed_file()
        self._seed_pack(name="Pub")
        self.persist.ownership_put("Pub", dict(self.persist.ownership_get("Pub"), phase="publishing"))
        return {name: copy.deepcopy(self._rec(name)) for name in (self.FILE, "Pub")}

    def _assert_records(self, records):
        for name, record in records.items():
            self.assertEqual(record, self._rec(name), name)

    def test_probe_postponed_while_staging_unavailable(self):
        self._seed_file()
        shutil.rmtree(self._staging_root())
        self._unknown()
        listing = sorted(os.listdir(self.tmp))
        before = self.pub._last_probe
        check = MagicMock(wraps=staged_publish.probe_no_replace)
        with patch.object(staged_publish, "probe_no_replace", check):
            self.assertIs(False, self.pub.probe())
            self.assertEqual(1, check.call_count)
            self.assertIs(False, check.call_args.kwargs.get("create_root"))
            self.assertEqual("unknown", self.own.safe_publish_status)
            self.assertEqual(listing, sorted(os.listdir(self.tmp)))
            self.assertEqual(before, self.pub._last_probe)
            self.own.set_safe_publish_available(True)
            self.assertIs(True, self.pub.probe())
            self.assertEqual("available", self.own.safe_publish_status)
        self.assertEqual(listing, sorted(os.listdir(self.tmp)))

    def test_ensure_probed_runs_as_soon_as_staging_is_back(self):
        self._seed_file()
        shutil.rmtree(self._staging_root())
        self._unknown()
        self.assertIs(False, self.pub.ensure_probed())
        self.assertIs(False, self.pub.ensure_probed())
        self.assertFalse(os.path.lexists(self._staging_root()))
        os.mkdir(self._staging_root(), 0o700)
        os.chmod(self._staging_root(), 0o700)
        self.assertIs(True, self.pub.ensure_probed())
        self.assertEqual("available", self.own.safe_publish_status)

    def test_probe_runs_without_staged_records(self):
        self._unknown()
        self.assertFalse(os.path.lexists(self._staging_root()))
        check = MagicMock(wraps=staged_publish.probe_no_replace)
        with patch.object(staged_publish, "probe_no_replace", check):
            self.assertIs(True, self.pub.probe())
        self.assertEqual(1, check.call_count)
        self.assertEqual((self.tmp,), check.call_args.args)
        self.assertEqual({}, check.call_args.kwargs)
        self.assertFalse(os.path.lexists(self._staging_root()))

    def test_try_publish_creates_nothing_while_staging_unavailable(self):
        rid = self._seed_file()
        shutil.rmtree(self._staging_root())
        self._unknown()
        record = copy.deepcopy(self._rec(self.FILE))
        listing = sorted(os.listdir(self.tmp))
        self.assertEqual(staged_publish.WAITING, self._publish_twice(self.FILE, self._file_ev()))
        self.assertEqual(listing, sorted(os.listdir(self.tmp)))
        self.assertEqual(record, self._rec(self.FILE))
        self.assertEqual(rid, self._rec(self.FILE)["id"])

    def test_open_only_probe_tightens_an_app_owned_root_through_the_publisher(self):
        self._seed_file()
        os.chmod(self._staging_root(), 0o755)
        self._unknown()
        self.assertIs(True, self.pub.probe())
        self.assertEqual("available", self.own.safe_publish_status)
        self.assertEqual(0o700, _mode(self._staging_root()))

    def test_open_only_probe_never_removes_a_root_that_appeared_through_the_publisher(self):
        self._seed_file()
        shutil.rmtree(self._staging_root())
        self._unknown()
        real = staged_publish.open_staging_root
        state = {"n": 0}

        def appearing(*args, **kwargs):
            state["n"] += 1
            if state["n"] == 1:
                os.mkdir(self._staging_root(), 0o700)
                os.chmod(self._staging_root(), 0o700)
            return real(*args, **kwargs)
        with patch.object(staged_publish, "open_staging_root", appearing):
            self.assertIs(True, self.pub.probe())
        self.assertTrue(os.path.isdir(self._staging_root()))
        self.assertEqual([], os.listdir(self._staging_root()))
        self.assertEqual("available", self.own.safe_publish_status)

    def test_interrupted_probe_cleanup_cannot_leave_a_root_for_staged_records(self):
        records = self._two_records()
        shutil.rmtree(self._staging_root())
        self._unknown()

        def rmdir(path, *args, **kwargs):
            if path == STAGING:
                raise OSError(errno.EIO, "clean-up interrupted")
            return _REAL_RMDIR(path, *args, **kwargs)
        with patch.object(os, "rmdir", rmdir):
            self.pub.probe()
        self.assertEqual([], self.pub.recover_at_startup())
        self.assertFalse(os.path.lexists(self._staging_root()))
        self._assert_records(records)

    def test_swap_before_probe_creates_nothing(self):
        records = self._two_records()
        self._unknown()
        before = self.pub._last_probe
        real = staged_publish.open_downloads_dir
        state = {"swapped": False}

        def swapping(*args, **kwargs):
            if not state["swapped"]:
                state["swapped"] = True
                self._unmount()
            return real(*args, **kwargs)
        with patch.object(staged_publish, "open_downloads_dir", swapping):
            self.pub.probe()
        self.assertTrue(state["swapped"])
        self.assertEqual([], os.listdir(self.tmp))
        self.assertEqual("unknown", self.own.safe_publish_status)
        self.assertEqual(before, self.pub._last_probe)
        self.assertEqual([], self.pub.recover_at_startup())
        self._assert_records(records)
        self.assertEqual([], os.listdir(self.tmp))
        self._remount()

    # A postponed check repeated by the controller cycle (D-75)

    def _recheck(self):
        """Call the cycle's re-check; an AssertionError, not an AttributeError, while it is absent."""
        recheck = getattr(self.pub, "recheck_postponed", None)
        self.assertIsNotNone(recheck)
        recheck()

    def _clock(self, start=1000.0):
        """A monotonic clock moved by hand through self.now."""
        self.now = start
        clock = patch.object(staged_publish, "_monotonic", lambda: self.now)
        clock.start()
        self.addCleanup(clock.stop)

    def _postponed(self):
        """A transfer recorded in staging, the staging root missing, and the first check postponed."""
        self._seed_file()
        shutil.rmtree(self._staging_root())
        self._unknown()
        self.assertIs(False, self.pub.probe())
        self.assertEqual("unknown", self.own.safe_publish_status)

    def _root_back(self):
        os.mkdir(self._staging_root(), 0o700)
        os.chmod(self._staging_root(), 0o700)

    def test_a_postponed_check_runs_again_by_itself_once_the_staging_folder_is_back(self):
        """D-75, D-55: no check while the staging folder is away, one check once it is back."""
        self._postponed()
        listing = sorted(os.listdir(self.tmp))
        check = MagicMock(wraps=staged_publish.probe_no_replace)
        with patch.object(staged_publish, "probe_no_replace", check):
            self._recheck()
            self._recheck()
            self.assertEqual(0, check.call_count)
            self.assertEqual("unknown", self.own.safe_publish_status)
            self.assertEqual(listing, sorted(os.listdir(self.tmp)))
            self._root_back()
            self._recheck()
            self.assertEqual(1, check.call_count)
            self.assertIs(False, check.call_args.kwargs.get("create_root"))
            self.assertEqual("available", self.own.safe_publish_status)
            self._recheck()
            self.assertEqual(1, check.call_count)

    def test_a_check_that_was_never_postponed_is_not_run_again_by_itself(self):
        """D-75, D-50: a real failure that was never postponed is repeated on demand only."""
        self._clock()
        self._unknown()
        check = MagicMock(return_value=False)
        with patch.object(staged_publish, "probe_no_replace", check):
            self._recheck()
            self.assertEqual(0, check.call_count)
            self.assertEqual("unknown", self.own.safe_publish_status)
            self.assertIs(False, self.pub.probe())
            self.assertEqual("unavailable", self.own.safe_publish_status)
            self.assertEqual(1, check.call_count)
            self.now += 31.0
            self._recheck()
            self.assertEqual(1, check.call_count)
            self.assertIs(False, self.pub.ensure_probed())
            self.assertEqual(2, check.call_count)

    def test_a_postponed_check_that_fails_is_repeated_only_after_the_recheck_interval_until_it_passes(self):
        """D-75: after a postponement a failing check is repeated every _REPROBE_SECONDS, exactly, until it passes."""
        self._clock()
        self._postponed()
        self._root_back()
        check = MagicMock(return_value=False)
        with patch.object(staged_publish, "probe_no_replace", check):
            self._recheck()
            self.assertEqual(1, check.call_count)
            self.assertEqual("unavailable", self.own.safe_publish_status)
            self.now += 29.0
            self._recheck()
            self.assertEqual(1, check.call_count)
            self.now += 1.0
            self._recheck()
            self.assertEqual(2, check.call_count)
            self.assertEqual("unavailable", self.own.safe_publish_status)
            check.return_value = True
            self.now += 29.0
            self._recheck()
            self.assertEqual(2, check.call_count)
            self.now += 1.0
            self._recheck()
            self.assertEqual(3, check.call_count)
            self.assertEqual("available", self.own.safe_publish_status)
            self.own.set_safe_publish_available(False)
            self.now += 31.0
            self._recheck()
            self.assertEqual(3, check.call_count)
            self.assertEqual("unavailable", self.own.safe_publish_status)

    def test_a_postponed_check_that_passed_on_a_queue_is_owed_no_more(self):
        """D-75, D-50: after a pass on demand a later failure is repeated on demand only."""
        self._clock()
        self._postponed()
        self._root_back()
        self.assertIs(True, self.pub.ensure_probed())
        self.own.set_safe_publish_available(False)
        self.now += 31.0
        check = MagicMock(return_value=True)
        with patch.object(staged_publish, "probe_no_replace", check):
            self._recheck()
        self.assertEqual(0, check.call_count)
        self.assertEqual("unavailable", self.own.safe_publish_status)

    def test_a_postponement_while_safe_moves_were_available_leaves_nothing_owed(self):
        """D-75, D-50: a postponement while safe moves are available owes no check to the cycle."""
        self._clock()
        self._seed_file()
        self._unknown()
        self.assertIs(True, self.pub.probe())
        shutil.rmtree(self._staging_root())
        self.assertIs(True, self.pub.probe())
        self.assertEqual("available", self.own.safe_publish_status)
        self._root_back()
        self._recheck()
        self.own.set_safe_publish_available(False)
        self.now += 31.0
        check = MagicMock(return_value=True)
        with patch.object(staged_publish, "probe_no_replace", check):
            self._recheck()
        self.assertEqual(0, check.call_count)
        self.assertEqual("unavailable", self.own.safe_publish_status)

    def test_a_postponement_after_a_failed_check_waits_out_the_recheck_interval(self):
        """D-75, D-55: a postponement keeps the time of the last real check, so the repeat waits out its interval."""
        self._clock()
        self._postponed()
        self._root_back()
        failing = MagicMock(return_value=False)
        with patch.object(staged_publish, "probe_no_replace", failing):
            self._recheck()
            self.assertEqual(1, failing.call_count)
            self.assertEqual("unavailable", self.own.safe_publish_status)
        self.assertEqual(1000.0, self.pub._last_probe)
        shutil.rmtree(self._staging_root())
        check = MagicMock(wraps=staged_publish.probe_no_replace)
        with patch.object(staged_publish, "probe_no_replace", check):
            self.now += 10.0
            self.assertIs(False, self.pub.probe())
            self.assertEqual(1, check.call_count)
            self.assertIs(False, check.call_args.kwargs.get("create_root"))
            self.assertEqual(1000.0, self.pub._last_probe)
            self._recheck()
            self.assertEqual(1, check.call_count)
            self._root_back()
            self.now += 10.0
            self._recheck()
            self.assertEqual(1, check.call_count)
            self.assertEqual("unavailable", self.own.safe_publish_status)
            self.now += 10.0
            self._recheck()
            self.assertEqual(2, check.call_count)
            self.assertIs(False, check.call_args.kwargs.get("create_root"))
            self.assertEqual("available", self.own.safe_publish_status)

    def test_a_postponed_check_creates_nothing_when_the_staging_folder_goes_away_just_before_it(self):
        """D-75, D-55: a staging folder lost between the look and the check is not created; the check stays owed."""
        self._postponed()
        self._root_back()
        listing = sorted(n for n in os.listdir(self.tmp) if n != Constants.TRANSFER_STAGING_DIR_NAME)
        real = self.own.staging_unavailable
        looks = []

        def vanishing():
            answer = real()
            looks.append(answer)
            shutil.rmtree(self._staging_root())
            return answer
        check = MagicMock(wraps=staged_publish.probe_no_replace)
        with patch.object(staged_publish, "probe_no_replace", check):
            with patch.object(self.own, "staging_unavailable", vanishing):
                self._recheck()
            self.assertEqual([False], looks)
            self.assertEqual(1, check.call_count)
            self.assertIs(False, check.call_args.kwargs.get("create_root"))
            self.assertEqual("unknown", self.own.safe_publish_status)
            self.assertFalse(os.path.lexists(self._staging_root()))
            self.assertEqual(listing, sorted(os.listdir(self.tmp)))
            self._recheck()
            self.assertEqual(1, check.call_count)
            self._root_back()
            self._recheck()
            self.assertEqual(2, check.call_count)
            self.assertEqual("available", self.own.safe_publish_status)

    # An owed check of a downloads folder that cannot be opened (IN-01 of the plan 50 review)

    _NOT_AVAILABLE_LINE = (
        "Safe move into the downloads folder is not available; new transfers are refused and staged copies are kept")
    _AVAILABLE_AGAIN_LINE = "Safe move into the downloads folder is available again"

    def _ownership_lines(self, level, text):
        """The calls of the ownership logger at a level whose first positional argument is text."""
        return [c for c in getattr(self.logger, level).call_args_list if c.args and c.args[0] == text]

    def test_an_owed_check_of_a_downloads_folder_that_cannot_be_opened_keeps_the_recheck_interval(self):
        """IN-01, D-75, D-55: an owed check of a downloads folder that does not open keeps its interval."""
        self._clock()
        self._postponed()
        self._root_back()
        listing = sorted(os.listdir(self.tmp))
        errors = len(self._ownership_lines("error", self._NOT_AVAILABLE_LINE))
        infos = len(self._ownership_lines("info", self._AVAILABLE_AGAIN_LINE))

        def unopenable(downloads_dir):
            raise staged_publish.StagingTrustError("unreadable")
        check = MagicMock(wraps=staged_publish.probe_no_replace)
        with patch.object(staged_publish, "probe_no_replace", check):
            unopened = patch.object(staged_publish, "open_downloads_dir", unopenable)
            unopened.start()
            try:
                self.assertTrue(os.path.isdir(self.tmp))
                self._recheck()
                self.assertEqual(1, check.call_count)
                self.assertIs(False, check.call_args.kwargs.get("create_root"))
                self.assertEqual("unavailable", self.own.safe_publish_status)
                self.assertEqual(errors + 1, len(self._ownership_lines("error", self._NOT_AVAILABLE_LINE)))
                self.now += 29.0
                self._recheck()
                self.assertEqual(1, check.call_count, "no check before the interval is over")
                self.now += 1.0
                self._recheck()
                self.assertEqual(2, check.call_count)
                self.assertIs(False, check.call_args.kwargs.get("create_root"))
                self.assertEqual("unavailable", self.own.safe_publish_status)
                self.assertEqual(errors + 1, len(self._ownership_lines("error", self._NOT_AVAILABLE_LINE)),
                                 "a second failed check writes no ERROR line")
                self.assertEqual(infos, len(self._ownership_lines("info", self._AVAILABLE_AGAIN_LINE)))
            finally:
                unopened.stop()
            self.assertEqual(listing, sorted(os.listdir(self.tmp)))
            self.now += 29.0
            self._recheck()
            self.assertEqual(2, check.call_count)
            self.now += 1.0
            self._recheck()
            self.assertEqual(3, check.call_count)
            self.assertIs(False, check.call_args.kwargs.get("create_root"))
            self.assertEqual("available", self.own.safe_publish_status)
        self.assertEqual(errors + 1, len(self._ownership_lines("error", self._NOT_AVAILABLE_LINE)))
        self.assertEqual(infos + 1, len(self._ownership_lines("info", self._AVAILABLE_AGAIN_LINE)),
                         "the recovery line is written once at INFO")
        self.assertEqual(listing, sorted(os.listdir(self.tmp)))
