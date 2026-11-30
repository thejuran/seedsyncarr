"""
Tests for the publication primitives: the no-replace move, its startup probe,
the move-error mapping, the descriptor chain to a transfer's private staging
folder and the link-refusing capture of a staged tree.

Every test runs against real temporary folders.
"""

import errno
import os
import shutil
import stat
import sys
import tempfile
import unittest
import uuid
from unittest.mock import patch

from common import Constants
from controller import staged_publish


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
