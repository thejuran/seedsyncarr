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

    # --- Races, unreadable folders and an unreadable staging root ---

    def _recording_scanner(self):
        scanner = StagedScanner(self.temp_dir)
        records = []

        class _ListHandler(logging.Handler):
            def emit(self, record):
                records.append(record)

        logger = logging.getLogger("test_staged_scanner_recording_{}".format(id(records)))
        logger.handlers = []
        logger.addHandler(_ListHandler())
        logger.setLevel(logging.DEBUG)
        logger.propagate = False
        scanner.logger = logger
        return scanner, records

    @staticmethod
    def _messages(records, level, *needles):
        return [r.getMessage() for r in records
                if r.levelno == level and all(n in r.getMessage() for n in needles)]

    def _scan_raising_for(self, record_id, exc_factory):
        from system import SystemScanner as RealScanner
        real_scan = RealScanner.scan

        def scan(this):
            if this.path_to_scan.endswith(record_id):
                raise exc_factory(this.path_to_scan)
            return real_scan(this)
        return patch("controller.scan.staged_scanner.SystemScanner.scan",
                     autospec=True, side_effect=scan)

    def _lstat_raising_for_root(self, exc):
        real_lstat = os.lstat
        root = self.root

        def lstat(path, *args, **kwargs):
            if os.fspath(path) == root:
                raise exc
            return real_lstat(path, *args, **kwargs)
        return patch("controller.scan.staged_scanner.os.lstat", side_effect=lstat)

    def _scandir_for_root(self, root_factory):
        # os.scandir is one function shared by every module; only the staging
        # root listing is replaced, every other listing stays real.
        real_scandir = os.scandir
        root = self.root

        def scandir(path=".", *args, **kwargs):
            if os.fspath(path) == root:
                return root_factory(real_scandir)
            return real_scandir(path, *args, **kwargs)
        return patch("controller.scan.staged_scanner.os.scandir", side_effect=scandir)

    def test_record_folder_vanishing_with_file_not_found_is_skipped(self):
        self._touch(ID1, "A.mkv")
        self._touch(ID2, "B.mkv")

        def vanish(path):
            shutil.rmtree(path)
            return FileNotFoundError(2, "No such file or directory", path)

        with self._scan_raising_for(ID1, vanish):
            files, _, _ = self._scanner().scan()

        self.assertEqual([ID2], [f.name for f in files])

    def test_record_folder_replaced_by_file_is_left_out(self):
        self._touch(ID1, "A.mkv")
        self._touch(ID2, "B.mkv")
        scanner, records = self._recording_scanner()

        def replace_by_file(path):
            shutil.rmtree(path)
            with open(path, "wb") as f:
                f.write(b"x")
            return NotADirectoryError(20, "Not a directory", path)

        with self._scan_raising_for(ID1, replace_by_file):
            files, _, _ = scanner.scan()

        self.assertEqual([ID2], [f.name for f in files])
        self.assertEqual(1, len(self._messages(records, logging.WARNING, ID1)))

    def test_unreadable_record_folder_is_left_out_and_warned_once(self):
        self._touch(ID1, "A.mkv")
        self._touch(ID2, "B.mkv")
        scanner, records = self._recording_scanner()

        with self._scan_raising_for(ID1, lambda p: PermissionError(13, "Permission denied", p)):
            for _ in range(3):
                files, _, _ = scanner.scan()
                self.assertEqual([ID2], [f.name for f in files])

        self.assertEqual(1, len(self._messages(records, logging.WARNING, ID1, "PermissionError")))
        for r in records:
            if r.levelno >= logging.WARNING:
                self.assertNotIn(self.root, r.getMessage())
                self.assertIsNone(r.exc_info)

    def test_record_scan_error_with_existing_folder_is_left_out(self):
        self._touch(ID1, "A.mkv")
        self._touch(ID2, "B.mkv")
        scanner, records = self._recording_scanner()

        with self._scan_raising_for(ID1, lambda p: SystemScannerError("unreadable")):
            files, _, _ = scanner.scan()

        self.assertEqual([ID2], [f.name for f in files])
        self.assertEqual(1, len(self._messages(records, logging.WARNING)))

    def test_readable_again_folder_is_reported_again(self):
        self._touch(ID1, "A.mkv")
        self._touch(ID2, "B.mkv")
        scanner, _ = self._recording_scanner()

        with self._scan_raising_for(ID1, lambda p: PermissionError(13, "Permission denied", p)):
            files, _, _ = scanner.scan()
        self.assertEqual([ID2], [f.name for f in files])

        files, _, _ = scanner.scan()
        self.assertEqual([ID1, ID2], [f.name for f in files])

    def test_root_stat_error_is_recoverable(self):
        self._touch(ID1, "A.mkv")
        with self._lstat_raising_for_root(PermissionError(13, "Permission denied")):
            with self.assertRaises(ScannerError) as ctx:
                self._scanner().scan()
        self.assertTrue(ctx.exception.recoverable)

    def test_root_listing_error_is_recoverable(self):
        self._touch(ID1, "A.mkv")

        def fail(real_scandir):
            raise OSError(5, "Input/output error")

        with self._scandir_for_root(fail):
            with self.assertRaises(ScannerError) as ctx:
                self._scanner().scan()
        self.assertTrue(ctx.exception.recoverable)

    def test_root_vanishing_before_listing_is_empty(self):
        self._touch(ID1, "A.mkv")

        def vanish(real_scandir):
            raise FileNotFoundError(2, "No such file or directory")

        with self._scandir_for_root(vanish):
            self.assertEqual(([], None, None), self._scanner().scan())

    def test_error_while_iterating_root_is_recoverable(self):
        self._touch(ID1, "A.mkv")
        self._touch(ID2, "B.mkv")
        root = self.root

        class _FailingListing:
            def __init__(self, real_scandir):
                self._real = real_scandir

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def __iter__(self):
                with self._real(root) as entries:
                    first = sorted(entries, key=lambda e: e.name)[0]
                yield first
                raise OSError(5, "Input/output error")

        with self._scandir_for_root(_FailingListing):
            with self.assertRaises(ScannerError) as ctx:
                self._scanner().scan()
        self.assertTrue(ctx.exception.recoverable)

    def test_entry_type_check_error_leaves_only_that_folder_out(self):
        self._touch(ID1, "A.mkv")
        self._touch(ID2, "B.mkv")
        scanner, records = self._recording_scanner()
        root = self.root

        class _BrokenEntry:
            def __init__(self, entry):
                self.name = entry.name
                self.path = entry.path

            def is_dir(self, follow_symlinks=True):
                raise OSError(5, "Input/output error")

        class _Listing:
            def __init__(self, real_scandir):
                self._real = real_scandir

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def __iter__(self):
                with self._real(root) as entries:
                    collected = sorted(entries, key=lambda e: e.name)
                for entry in collected:
                    yield _BrokenEntry(entry) if entry.name == ID1 else entry

        with self._scandir_for_root(_Listing):
            files, _, _ = scanner.scan()

        self.assertEqual([ID2], [f.name for f in files])
        self.assertEqual(1, len(self._messages(records, logging.WARNING, ID1)))

    def test_unreadable_folder_is_warned_again_after_it_recovered(self):
        self._touch(ID1, "A.mkv")
        self._touch(ID2, "B.mkv")
        scanner, records = self._recording_scanner()

        def denied(p):
            return PermissionError(13, "Permission denied", p)

        def warnings():
            return self._messages(records, logging.WARNING, ID1, "PermissionError")

        with self._scan_raising_for(ID1, denied):
            scanner.scan()
        self.assertEqual(1, len(warnings()))

        with self._scan_raising_for(ID1, denied):
            scanner.scan()
        self.assertEqual(1, len(warnings()))
        self.assertGreaterEqual(
            len(self._messages(records, logging.DEBUG, ID1, "PermissionError")), 1)

        files, _, _ = scanner.scan()
        self.assertEqual([ID1, ID2], [f.name for f in files])
        self.assertEqual(1, len(warnings()))

        with self._scan_raising_for(ID1, denied):
            scanner.scan()
        self.assertEqual(2, len(warnings()))

    def test_root_error_is_reported_again_after_a_successful_scan(self):
        self._touch(ID1, "A.mkv")
        scanner, records = self._recording_scanner()

        def errors():
            return self._messages(records, logging.ERROR)

        for _ in range(2):
            with self._lstat_raising_for_root(PermissionError(13, "Permission denied")):
                with self.assertRaises(ScannerError) as ctx:
                    scanner.scan()
            self.assertTrue(ctx.exception.recoverable)
            self.assertEqual(1, len(errors()))
        self.assertGreaterEqual(len(self._messages(records, logging.DEBUG)), 1)

        files, _, _ = scanner.scan()
        self.assertEqual([ID1], [f.name for f in files])

        with self._lstat_raising_for_root(PermissionError(13, "Permission denied")):
            with self.assertRaises(ScannerError) as ctx:
                scanner.scan()
        self.assertTrue(ctx.exception.recoverable)
        self.assertEqual(2, len(errors()))
        for r in records:
            self.assertNotIn(self.root, r.getMessage())
            self.assertIsNone(r.exc_info)


if __name__ == "__main__":
    unittest.main()
