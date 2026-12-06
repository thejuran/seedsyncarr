"""SystemScanner's no-follow mode for symbolic links (D-59).

The staging scans turn link following off: a link is one entry with its own
size, and nothing behind it is listed, counted or opened. The default mode,
used by the downloads-folder scan and the seedbox scan, still follows links.

Every scan that could follow a link to a place outside the temporary folder
runs inside a fence that fails the test as soon as a folder outside the
scanned path is listed, so a followed link never walks the workstation's disk.
"""

import contextlib
import os
import shutil
import tempfile
import unittest
from unittest.mock import patch

from system import SystemScanner, SystemScannerError


STATUS_TEXT = "size=999\n0.pos=5\n0.limit=999\n"


@contextlib.contextmanager
def _fenced_scandir(allowed_root):
    """Within the block, os.scandir (as system.scanner sees it) raises AssertionError for any
    folder that does not resolve inside allowed_root. A descriptor argument is passed through."""
    real_scandir = os.scandir
    allowed = os.path.realpath(allowed_root)

    def fenced(path="."):
        if isinstance(path, int):
            return real_scandir(path)
        resolved = os.path.realpath(path)
        if resolved != allowed and not resolved.startswith(allowed + os.sep):
            raise AssertionError("scan left the staging folder: {}".format(resolved))
        return real_scandir(path)

    with patch("system.scanner.os.scandir", new=fenced):
        yield


class TestSystemScannerNoFollow(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.mkdtemp(prefix="test_scanner_symlinks")
        self.addCleanup(shutil.rmtree, self.temp_dir, True)
        self.scan_dir = os.path.join(self.temp_dir, "scan")
        self.outside = os.path.join(self.temp_dir, "outside")
        os.makedirs(self.scan_dir)
        os.makedirs(self.outside)
        self.big = os.path.join(self.outside, "big.bin")
        self._write(self.big, 4096)

    @staticmethod
    def _write(path, data):
        if isinstance(data, int):
            data = b"x" * data
        elif isinstance(data, str):
            data = data.encode()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(data)

    def _in_scan(self, *parts):
        return os.path.join(self.scan_dir, *parts)

    def _scanner(self, follow=False, path=None):
        scanner = SystemScanner(path if path is not None else self.scan_dir)
        if not follow:
            scanner.set_follow_symlinks(False)
        return scanner

    @staticmethod
    def _by_name(files):
        return {f.name: f for f in files}

    def _link_size(self, *parts):
        return os.lstat(self._in_scan(*parts)).st_size

    def _pack_with_folder_link(self):
        self._write(self._in_scan("Pack", "e1.mkv"), 10)
        os.symlink(self.outside, self._in_scan("Pack", "out"))

    def test_link_to_a_folder_is_one_entry_and_is_not_entered(self):
        self._pack_with_folder_link()
        scanner = self._scanner()
        with _fenced_scandir(self.scan_dir):
            files = scanner.scan()
        pack = self._by_name(files)["Pack"]
        out = self._by_name(pack.children)["out"]
        self.assertFalse(out.is_dir)
        self.assertEqual([], out.children)
        self.assertEqual(self._link_size("Pack", "out"), out.size)
        self.assertEqual(10 + self._link_size("Pack", "out"), pack.size)

    def test_link_to_the_filesystem_root_is_not_entered(self):
        self._write(self._in_scan("Pack", "e1.mkv"), 10)
        os.symlink("/", self._in_scan("Pack", "root"))
        scanner = self._scanner()
        with _fenced_scandir(self.scan_dir):
            files = scanner.scan()
        root = self._by_name(self._by_name(files)["Pack"].children)["root"]
        self.assertFalse(root.is_dir)

    def test_link_loops_are_not_entered(self):
        self._write(self._in_scan("Pack", "e1.mkv"), 10)
        os.symlink(".", self._in_scan("Pack", "self"))
        os.symlink("..", self._in_scan("Pack", "up"))
        scanner = self._scanner()
        with _fenced_scandir(self.scan_dir):
            files = scanner.scan()
        children = self._by_name(self._by_name(files)["Pack"].children)
        self.assertFalse(children["self"].is_dir)
        self.assertFalse(children["up"].is_dir)

    def test_link_to_a_file_has_the_size_of_the_link(self):
        os.symlink(self.big, self._in_scan("big"))
        scanner = self._scanner()
        with _fenced_scandir(self.scan_dir):
            files = scanner.scan()
        big = self._by_name(files)["big"]
        self.assertEqual(self._link_size("big"), big.size)
        self.assertNotEqual(4096, big.size)

    def test_dangling_link_is_listed_as_an_entry(self):
        os.symlink(os.path.join(self.temp_dir, "does-not-exist"), self._in_scan("gone"))
        scanner = self._scanner()
        with _fenced_scandir(self.scan_dir):
            files = scanner.scan()
        gone = self._by_name(files).get("gone")
        self.assertIsNotNone(gone)
        self.assertFalse(gone.is_dir)

    def test_status_file_that_is_a_link_is_not_read(self):
        self._write(self._in_scan("a.mkv"), 10)
        status = os.path.join(self.outside, "status.txt")
        self._write(status, STATUS_TEXT)
        os.symlink(status, self._in_scan("a.mkv.lftp-pget-status"))
        scanner = self._scanner()
        with _fenced_scandir(self.scan_dir):
            files = scanner.scan()
        self.assertEqual(10, self._by_name(files)["a.mkv"].size)

    def test_regular_status_file_is_still_read(self):
        self._write(self._in_scan("a.mkv"), 10)
        self._write(self._in_scan("a.mkv.lftp-pget-status"), STATUS_TEXT)
        expected = self._by_name(self._scanner(follow=True).scan())["a.mkv"].size
        scanner = self._scanner()
        with _fenced_scandir(self.scan_dir):
            files = scanner.scan()
        self.assertEqual(expected, self._by_name(files)["a.mkv"].size)

    def test_scanned_path_that_is_a_link_is_refused(self):
        linked = os.path.join(self.temp_dir, "linked-scan")
        os.symlink(self.outside, linked)
        scanner = self._scanner(path=linked)
        with _fenced_scandir(self.scan_dir):
            with self.assertRaises(SystemScannerError):
                scanner.scan()

    def test_scan_single_reports_a_link_without_following_it(self):
        os.symlink(self.outside, self._in_scan("rel"))
        scanner = self._scanner()
        with _fenced_scandir(self.scan_dir):
            found = scanner.scan_single("rel")
        self.assertEqual("rel", found.name)
        self.assertFalse(found.is_dir)
        self.assertEqual([], found.children)
        self.assertEqual(self._link_size("rel"), found.size)

    def test_scan_single_ignores_a_temp_path_that_is_a_link(self):
        os.symlink(self.big, self._in_scan("x.lftp"))
        scanner = self._scanner()
        scanner.set_lftp_temp_suffix(".lftp")
        with _fenced_scandir(self.scan_dir):
            with self.assertRaises(SystemScannerError):
                scanner.scan_single("x")

    def _assert_same_tree(self, expected, actual):
        self.assertEqual([f.name for f in expected], [f.name for f in actual])
        for e, a in zip(expected, actual):
            self.assertEqual(e.size, a.size, e.name)
            self.assertEqual(e.is_dir, a.is_dir, e.name)
            self._assert_same_tree(e.children, a.children)

    def test_tree_without_links_is_read_the_same_in_both_modes(self):
        self._write(self._in_scan("Pack", "e1.mkv"), 10)
        self._write(self._in_scan("Pack", "sub", "e2.mkv"), 7)
        self._write(self._in_scan("Pack", "e3.mkv.lftp"), 3)
        self._write(self._in_scan("a.mkv"), 10)
        self._write(self._in_scan("a.mkv.lftp-pget-status"), STATUS_TEXT)
        follow = self._scanner(follow=True)
        follow.set_lftp_temp_suffix(".lftp")
        no_follow = self._scanner()
        no_follow.set_lftp_temp_suffix(".lftp")
        expected = follow.scan()
        with _fenced_scandir(self.scan_dir):
            actual = no_follow.scan()
        self._assert_same_tree(expected, actual)

    def test_default_mode_still_follows_links(self):
        """The downloads-folder scan and the seedbox scan use the default; D-59 changes the staging scans only."""
        self._pack_with_folder_link()
        files = self._scanner(follow=True).scan()
        out = self._by_name(self._by_name(files)["Pack"].children)["out"]
        self.assertTrue(out.is_dir)
        self.assertEqual(["big.bin"], [c.name for c in out.children])
        self.assertEqual(4096, out.size)


if __name__ == "__main__":
    unittest.main()
