import logging
import os
import shutil
import tempfile
import unittest
from unittest.mock import patch

from common import Constants
from controller.scan import ScannerError, StagedScanner
from system import SystemScannerError


ID1 = "0123456789abcdef0123456789abcdef"
ID2 = "fedcba9876543210fedcba9876543210"


class TestStagedScanner(unittest.TestCase):
    """
    StagedScanner lists <downloads>/.seedsyncarr-transferring/<record id>/
    folders as roots named by the record id. It is the only channel through
    which staged bytes are reported; the local scan never sees them.
    """

    def setUp(self):
        self.temp_dir = tempfile.mkdtemp(prefix="test_staged_scanner")
        self.addCleanup(shutil.rmtree, self.temp_dir, True)
        self.root = os.path.join(self.temp_dir, Constants.TRANSFER_STAGING_DIR_NAME)

    def _touch(self, *parts, size=10):
        path = os.path.join(self.root, *parts)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(bytearray([0xff] * size))

    def _scanner(self):
        scanner = StagedScanner(self.temp_dir)
        silent = logging.getLogger("test_staged_scanner_silent")
        silent.addHandler(logging.NullHandler())
        silent.propagate = False
        scanner.logger = silent
        return scanner

    def test_missing_staging_root_is_empty(self):
        self.assertEqual(([], None, None), self._scanner().scan())

    def test_symlinked_staging_root_is_treated_as_absent(self):
        target = os.path.join(self.temp_dir, "elsewhere")
        os.makedirs(os.path.join(target, ID1))
        os.symlink(target, self.root)
        self.assertEqual(([], None, None), self._scanner().scan())

    def test_lists_record_folders(self):
        self._touch(ID1, "Pack", "e1.mkv", size=10)
        self._touch(ID2, "Movie.mkv", size=7)

        files, total, used = self._scanner().scan()

        self.assertIsNone(total)
        self.assertIsNone(used)
        by_name = {f.name: f for f in files}
        self.assertEqual({ID1, ID2}, set(by_name))

        rec1 = by_name[ID1]
        self.assertTrue(rec1.is_dir)
        self.assertEqual(10, rec1.size)
        self.assertEqual(["Pack"], [c.name for c in rec1.children])
        pack = rec1.children[0]
        self.assertTrue(pack.is_dir)
        self.assertEqual(10, pack.size)
        self.assertEqual(["e1.mkv"], [c.name for c in pack.children])

        rec2 = by_name[ID2]
        self.assertEqual(["Movie.mkv"], [c.name for c in rec2.children])
        self.assertEqual(7, rec2.children[0].size)
        self.assertEqual(7, rec2.size)

    def test_temp_file_reported_under_final_name(self):
        self._touch(ID1, "Movie.mkv" + Constants.LFTP_TEMP_FILE_SUFFIX, size=4)

        files, _, _ = self._scanner().scan()

        self.assertEqual(1, len(files))
        self.assertEqual(["Movie.mkv"], [c.name for c in files[0].children])
        self.assertEqual(4, files[0].children[0].size)

    def test_non_id_entries_skipped(self):
        self._touch(ID1, "Movie.mkv")
        os.makedirs(os.path.join(self.root, ".probe-abc"))
        self._touch("notes.txt")
        os.makedirs(os.path.join(self.root, "0" * 31))
        os.makedirs(os.path.join(self.root, "ABCDEF0123456789ABCDEF0123456789"))

        files, _, _ = self._scanner().scan()

        self.assertEqual([ID1], [f.name for f in files])

    def test_file_named_like_id_skipped(self):
        self._touch(ID1, size=3)
        files, _, _ = self._scanner().scan()
        self.assertEqual([], files)

    def test_symlinked_record_folder_skipped(self):
        target = os.path.join(self.temp_dir, "outside")
        os.makedirs(target)
        with open(os.path.join(target, "secret.mkv"), "wb") as f:
            f.write(b"x")
        os.makedirs(self.root)
        os.symlink(target, os.path.join(self.root, ID2))

        files, _, _ = self._scanner().scan()

        self.assertEqual([], files)

    def test_empty_record_folder_listed_with_no_children(self):
        os.makedirs(os.path.join(self.root, ID1))

        files, _, _ = self._scanner().scan()

        self.assertEqual([ID1], [f.name for f in files])
        self.assertEqual([], files[0].children)
        self.assertEqual(0, files[0].size)

    def test_record_folder_vanishing_mid_scan_is_skipped(self):
        self._touch(ID1, "A.mkv")
        self._touch(ID2, "B.mkv")
        from system import SystemScanner as RealScanner
        real_scan = RealScanner.scan

        def vanishing_scan(this):
            if this.path_to_scan.endswith(ID1):
                # Published or deleted between listing and scanning
                shutil.rmtree(this.path_to_scan)
            return real_scan(this)

        with patch("system.SystemScanner.scan", autospec=True, side_effect=vanishing_scan):
            files, _, _ = self._scanner().scan()

        self.assertEqual([ID2], [f.name for f in files])

    def test_unreadable_root_raises_scanner_error(self):
        self._touch(ID1, "A.mkv")
        with patch("controller.scan.staged_scanner.SystemScanner.scan",
                   side_effect=SystemScannerError("unreadable")):
            with self.assertRaises(ScannerError) as ctx:
                self._scanner().scan()
        self.assertFalse(ctx.exception.recoverable)

    def test_root_listing_os_error_raises_scanner_error(self):
        self._touch(ID1, "A.mkv")
        with patch("controller.scan.staged_scanner.os.scandir", side_effect=OSError("denied")):
            with self.assertRaises(ScannerError) as ctx:
                self._scanner().scan()
        self.assertFalse(ctx.exception.recoverable)


if __name__ == "__main__":
    unittest.main()
