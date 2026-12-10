import contextlib
import logging
import os
import shutil
import tempfile
import types
import unittest
from unittest.mock import MagicMock, patch

from common import Constants
from controller.scan import ScannerError, ScannerProcess, StagedScanner
from controller.scan import staged_scanner as staged_scanner_module
from system import SystemScannerError


ID1 = "0123456789abcdef0123456789abcdef"
ID2 = "fedcba9876543210fedcba9876543210"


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

    @staticmethod
    def _split(files):
        """(names of the record roots, sorted unread ids from the reserved root)."""
        unread_name = getattr(staged_scanner_module, "UNREAD_ROOT_NAME", None)
        roots = [f.name for f in files if f.name != unread_name]
        unread = []
        for f in files:
            if unread_name is not None and f.name == unread_name:
                unread = sorted(c.name for c in f.children)
        return roots, unread

    def _assert_recoverable_failure(self, scanner):
        with self.assertRaises(ScannerError) as ctx:
            scanner.scan()
        self.assertTrue(ctx.exception.recoverable)

    def test_missing_staging_root_is_a_recoverable_failed_scan(self):
        scanner, records = self._recording_scanner()
        for _ in range(3):
            self._assert_recoverable_failure(scanner)
        self.assertEqual(1, len(self._messages(records, logging.DEBUG, "staging folder")))
        self.assertEqual([], [r for r in records if r.levelno >= logging.WARNING])
        for r in records:
            self.assertNotIn(self.root, r.getMessage())
            self.assertNotIn(self.temp_dir, r.getMessage())

    def test_symlinked_staging_root_is_a_recoverable_failed_scan(self):
        target = os.path.join(self.temp_dir, "elsewhere")
        os.makedirs(os.path.join(target, ID1))
        os.symlink(target, self.root)
        self._assert_recoverable_failure(self._scanner())

    def test_staging_root_that_is_a_file_is_a_recoverable_failed_scan(self):
        with open(self.root, "wb") as f:
            f.write(b"x")
        self._assert_recoverable_failure(self._scanner())

    def test_missing_root_is_reported_again_after_it_was_back(self):
        scanner, records = self._recording_scanner()

        def root_lines():
            return self._messages(records, logging.DEBUG, "staging folder")

        self._assert_recoverable_failure(scanner)
        self.assertEqual(1, len(root_lines()))

        self._touch(ID1, "A.mkv")
        files, _, _ = scanner.scan()
        self.assertEqual(([ID1], []), self._split(files))

        moved = self.root + "-moved"
        os.rename(self.root, moved)
        self._assert_recoverable_failure(scanner)
        self.assertEqual(2, len(root_lines()))

        os.rename(moved, self.root)
        files, _, _ = scanner.scan()
        self.assertEqual(([ID1], []), self._split(files))

    def test_scanner_process_stamps_good_and_failed_results_with_a_monotonic_start(self):
        stub = MagicMock()
        process = ScannerProcess(scanner=stub, interval_in_ms=0, verbose=False)
        results = MagicMock()
        process._ScannerProcess__queue = results
        with patch("controller.scan.scanner_process.time.monotonic", return_value=4242.5):
            stub.scan.return_value = ([], None, None)
            process.run_loop()
            stub.scan.side_effect = ScannerError("unavailable", recoverable=True)
            process.run_loop()
        self.assertEqual(2, results.put.call_count)
        good, failed = (c.args[0] for c in results.put.call_args_list)
        self.assertFalse(good.failed)
        self.assertTrue(failed.failed)
        self.assertEqual(4242.5, getattr(good, "monotonic_start", None))
        self.assertEqual(4242.5, getattr(failed, "monotonic_start", None))

    def test_unread_marker_is_absent_when_every_folder_is_read(self):
        from controller.scan import UNREAD_ROOT_NAME
        from controller.scan.staged_scanner import is_record_id
        self._touch(ID1, "A.mkv")
        self._touch(ID2, "B.mkv")
        files, _, _ = self._scanner().scan()
        self.assertNotIn(UNREAD_ROOT_NAME, [f.name for f in files])
        self.assertEqual([ID1, ID2], [f.name for f in files])
        self.assertFalse(is_record_id(UNREAD_ROOT_NAME))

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

    @staticmethod
    def _scan_hooked(hook):
        """Every record folder scan calls hook(this, real_scan) and returns what it returns;
        the hook decides whether the real scan runs."""
        from system import SystemScanner as RealScanner
        real_scan = RealScanner.scan

        def scan(this):
            return hook(this, real_scan)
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
                self.assertEqual(([ID2], [ID1]), self._split(files))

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

        self.assertEqual(([ID2], [ID1]), self._split(files))
        self.assertEqual(1, len(self._messages(records, logging.WARNING)))

    def test_readable_again_folder_is_reported_again(self):
        self._touch(ID1, "A.mkv")
        self._touch(ID2, "B.mkv")
        scanner, _ = self._recording_scanner()

        with self._scan_raising_for(ID1, lambda p: PermissionError(13, "Permission denied", p)):
            files, _, _ = scanner.scan()
        self.assertEqual(([ID2], [ID1]), self._split(files))

        files, _, _ = scanner.scan()
        self.assertEqual(([ID1, ID2], []), self._split(files))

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

    def test_root_vanishing_before_listing_is_a_recoverable_failed_scan(self):
        self._touch(ID1, "A.mkv")

        def vanish(real_scandir):
            raise FileNotFoundError(2, "No such file or directory")

        with self._scandir_for_root(vanish):
            self._assert_recoverable_failure(self._scanner())

    # The staging root is lost after the root listing (review WR-01, second review)

    def _stage_two(self):
        self._touch(ID1, "A.mkv")
        self._touch(ID2, "B.mkv")

    def _assert_both_listed_again(self):
        files, _, _ = self._scanner().scan()
        self.assertEqual(([ID1, ID2], []), self._split(files))

    def test_root_renamed_away_during_a_record_scan_is_a_recoverable_failed_scan(self):
        self._stage_two()
        scanner, records = self._recording_scanner()
        moved = self.root + "-moved"

        def rename_away(path):
            os.rename(self.root, moved)
            return SystemScannerError("gone")

        with self._scan_raising_for(ID1, rename_away):
            self._assert_recoverable_failure(scanner)

        self.assertEqual(1, len(self._messages(records, logging.DEBUG, "staging folder")))
        self.assertEqual([], [r for r in records if r.levelno >= logging.WARNING])
        for r in records:
            self.assertNotIn(self.root, r.getMessage())
            self.assertNotIn(self.temp_dir, r.getMessage())

        os.rename(moved, self.root)
        files, _, _ = scanner.scan()
        self.assertEqual(([ID1, ID2], []), self._split(files))

    def test_root_replaced_by_a_file_during_a_record_scan_is_a_recoverable_failed_scan(self):
        self._stage_two()

        def replace_by_file(path):
            shutil.rmtree(self.root)
            with open(self.root, "wb") as f:
                f.write(b"x")
            return NotADirectoryError(20, "Not a directory", path)

        with self._scan_raising_for(ID1, replace_by_file):
            self._assert_recoverable_failure(self._scanner())

    def test_root_away_only_while_one_record_folder_is_scanned_is_a_recoverable_failed_scan(self):
        # The root is the same directory again when the scan ends, so only the
        # check made before ID1 is classified as absent can see the loss.
        self._stage_two()
        moved = self.root + "-moved"

        def hook(this, real_scan):
            if this.path_to_scan.endswith(ID1):
                os.rename(self.root, moved)
            elif this.path_to_scan.endswith(ID2) and os.path.lexists(moved):
                os.rename(moved, self.root)
            return real_scan(this)

        with self._scan_hooked(hook):
            self._assert_recoverable_failure(self._scanner())
        if os.path.lexists(moved):
            os.rename(moved, self.root)
        self._assert_both_listed_again()

    def test_root_swapped_for_another_folder_during_a_record_scan_is_a_recoverable_failed_scan(self):
        # The path is a directory again, but not the one the scan started on;
        # the old one still exists under its new name, so the new one cannot
        # have its inode.
        self._stage_two()

        def swap(path):
            os.rename(self.root, self.root + "-moved")
            os.mkdir(self.root)
            return SystemScannerError("gone")

        with self._scan_raising_for(ID1, swap):
            self._assert_recoverable_failure(self._scanner())

    def test_root_lost_while_a_record_scan_still_returns_a_listing_is_a_recoverable_failed_scan(self):
        # SystemScanner skips entries that vanish while it reads a folder
        # (system/scanner.py, __create_children), so a folder scan can come
        # back empty, without an error, when the root goes away under it. No
        # folder is classified as absent here; only the check before the
        # return sees the loss.
        self._stage_two()

        def hook(this, real_scan):
            if this.path_to_scan.endswith(ID2):
                os.rename(self.root, self.root + "-moved")
                return []
            return real_scan(this)

        with self._scan_hooked(hook):
            self._assert_recoverable_failure(self._scanner())

    def test_root_with_the_same_inode_on_another_device_is_a_recoverable_failed_scan(self):
        # Same inode number, other device: two file systems can use the same
        # inode number, so the inode alone does not name a directory. Nothing
        # is renamed and no folder is classified, so only the check before the
        # return sees it.
        self._stage_two()
        real_lstat = os.lstat
        root = self.root
        switched = []

        def lstat(path, *args, **kwargs):
            result = real_lstat(path, *args, **kwargs)
            if switched and os.fspath(path) == root:
                return types.SimpleNamespace(st_mode=result.st_mode, st_ino=result.st_ino,
                                             st_dev=result.st_dev + 1)
            return result

        def hook(this, real_scan):
            if this.path_to_scan.endswith(ID2):
                switched.append(True)
            return real_scan(this)

        with patch("controller.scan.staged_scanner.os.lstat", side_effect=lstat):
            with self._scan_hooked(hook):
                self._assert_recoverable_failure(self._scanner())
        self.assertTrue(switched)

    def test_root_lost_at_a_failed_entry_type_check_is_a_recoverable_failed_scan(self):
        # This reaches the classification through the failed entry type check,
        # the first of its two call sites. The root is the same directory again
        # before any record folder is scanned and before the scan ends, so only
        # the check made at this call site can see the loss.
        self._stage_two()
        root = self.root
        moved = self.root + "-moved"

        class _Entry:
            def __init__(self, entry):
                self.name = entry.name
                self.path = entry.path

            def is_dir(self, follow_symlinks=True):
                if self.name == ID1:
                    os.rename(root, moved)
                    raise PermissionError(13, "Permission denied")
                if os.path.lexists(moved):
                    os.rename(moved, root)
                return True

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
                    yield _Entry(entry)

        try:
            with self._scandir_for_root(_Listing):
                self._assert_recoverable_failure(self._scanner())
        finally:
            if os.path.lexists(moved):
                os.rename(moved, root)
        self._assert_both_listed_again()

    def test_root_away_and_back_within_one_record_scan_is_not_detected(self):
        """Known limit, not closed (plan 131.1-33, T-131.1-33-03; accepted for 1.8.2
        under D-57, full closure is backlog 999.11): a staging root that goes away
        and is back as the same directory while one record folder is scanned is
        not seen, because every check finds the root in place. The folder scan
        can return a shortened or empty listing and the staged scan is still a
        good one. If this test fails because the scan now fails or reports the
        folder as unread, the limit was closed: change this test and the records
        that name it."""
        self._stage_two()
        moved = self.root + "-moved"
        reachable = []

        def hook(this, real_scan):
            if this.path_to_scan.endswith(ID2):
                os.rename(self.root, moved)
                reachable.append(os.path.lexists(this.path_to_scan))
                os.rename(moved, self.root)
                return []
            return real_scan(this)

        with self._scan_hooked(hook):
            files, _, _ = self._scanner().scan()

        self.assertEqual([False], reachable)
        self.assertEqual(([ID1, ID2], []), self._split(files))
        by_name = {f.name: f for f in files}
        self.assertEqual([], by_name[ID2].children)

    # A staging folder whose identity changed is reported in plain language (D-61)

    @contextlib.contextmanager
    def _root_on_another_device(self, switch):
        """Within the block, os.lstat of the staging root answers another device (the real mode
        and inode, the device plus one) while switch["on"] is True, from the second look at the
        root in a scan on; the first look of each scan (the one the scan starts from) is real.
        A test sets switch["looks"] to 0 before each scan()."""
        real_lstat = os.lstat
        root = self.root
        switch.setdefault("looks", 0)

        def lstat(path, *args, **kwargs):
            result = real_lstat(path, *args, **kwargs)
            if os.fspath(path) != root:
                return result
            switch["looks"] += 1
            if switch["on"] and switch["looks"] > 1:
                return types.SimpleNamespace(st_mode=result.st_mode, st_ino=result.st_ino,
                                             st_dev=result.st_dev + 1)
            return result

        with patch("controller.scan.staged_scanner.os.lstat", side_effect=lstat):
            yield

    @staticmethod
    def _identity_warnings(records):
        return [r.getMessage() for r in records
                if r.levelno == logging.WARNING and "changed identity" in r.getMessage()]

    def test_staging_folder_with_another_identity_logs_one_plain_warning(self):
        self._stage_two()
        scanner, records = self._recording_scanner()
        switch = {"on": True, "looks": 0}

        with self._root_on_another_device(switch):
            self._assert_recoverable_failure(scanner)

        warnings = [r.getMessage() for r in records if r.levelno == logging.WARNING]
        self.assertEqual(1, len(warnings))
        self.assertEqual([], [r for r in records if r.levelno >= logging.ERROR])
        message = warnings[0]
        for needle in ("changed identity", "noserverino", "FUSE", "kept"):
            self.assertIn(needle, message)
        self.assertNotIn(self.root, message)
        self.assertNotIn(self.temp_dir, message)

    def test_identity_warning_is_written_once_per_episode(self):
        self._stage_two()
        scanner, records = self._recording_scanner()
        switch = {"on": True, "looks": 0}

        with self._root_on_another_device(switch):
            for _ in range(3):
                switch["looks"] = 0
                self._assert_recoverable_failure(scanner)
            self.assertEqual(1, len(self._identity_warnings(records)))

            switch["on"] = False
            switch["looks"] = 0
            files, _, _ = scanner.scan()
            self.assertEqual(([ID1, ID2], []), self._split(files))

            switch["on"] = True
            switch["looks"] = 0
            self._assert_recoverable_failure(scanner)
        self.assertEqual(2, len(self._identity_warnings(records)))

    def test_swapped_staging_folder_gets_the_identity_warning(self):
        self._stage_two()
        scanner, records = self._recording_scanner()

        def swap(path):
            os.rename(self.root, self.root + "-moved")
            os.mkdir(self.root)
            return SystemScannerError("gone")

        with self._scan_raising_for(ID1, swap):
            self._assert_recoverable_failure(scanner)

        self.assertEqual(1, len(self._identity_warnings(records)))

    def test_missing_or_replaced_by_a_file_stays_debug_only(self):
        def rename_away(path):
            os.rename(self.root, self.root + "-moved")
            return SystemScannerError("gone")

        def replace_by_file(path):
            shutil.rmtree(self.root)
            with open(self.root, "wb") as f:
                f.write(b"x")
            return NotADirectoryError(20, "Not a directory", path)

        for label, action in (("renamed away", rename_away), ("replaced by a file", replace_by_file)):
            with self.subTest(label):
                for leftover in (self.root, self.root + "-moved"):
                    if os.path.isdir(leftover):
                        shutil.rmtree(leftover)
                    elif os.path.lexists(leftover):
                        os.remove(leftover)
                self._stage_two()
                scanner, records = self._recording_scanner()
                with self._scan_raising_for(ID1, action):
                    self._assert_recoverable_failure(scanner)
                self.assertEqual([], [r for r in records if r.levelno >= logging.WARNING])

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

        self.assertEqual(([ID2], [ID1]), self._split(files))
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
        self.assertEqual(([ID1, ID2], []), self._split(files))
        self.assertEqual(1, len(warnings()))

        with self._scan_raising_for(ID1, denied):
            scanner.scan()
        self.assertEqual(2, len(warnings()))

    def _lstat_raising_for(self, record_id, exc):
        real_lstat = os.lstat
        path = os.path.join(self.root, record_id)

        def lstat(p, *args, **kwargs):
            if os.fspath(p) == path:
                raise exc
            return real_lstat(p, *args, **kwargs)
        return patch("controller.scan.staged_scanner.os.lstat", side_effect=lstat)

    def test_folder_that_cannot_be_reached_is_unread_not_gone(self):
        for exc in (PermissionError(13, "Permission denied"), OSError(5, "Input/output error")):
            with self.subTest(error=type(exc).__name__, errno=exc.errno):
                shutil.rmtree(self.root, True)
                self._touch(ID1, "A.mkv")
                self._touch(ID2, "B.mkv")
                scanner, records = self._recording_scanner()
                with self._scan_raising_for(ID1, lambda p: SystemScannerError("unreadable")):
                    with self._lstat_raising_for(ID1, exc):
                        files, _, _ = scanner.scan()
                self.assertEqual(([ID2], [ID1]), self._split(files))
                self.assertEqual(1, len(self._messages(records, logging.WARNING)))

    def test_folder_replaced_by_a_file_or_a_link_is_not_unread(self):
        def by_file(path):
            shutil.rmtree(path)
            with open(path, "wb") as f:
                f.write(b"x")
            return NotADirectoryError(20, "Not a directory", path)

        def by_link(path):
            shutil.rmtree(path)
            target = os.path.join(self.temp_dir, "linked-target")
            os.makedirs(target, exist_ok=True)
            os.symlink(target, path)
            return SystemScannerError("replaced")

        for name, replace in (("file", by_file), ("link", by_link)):
            with self.subTest(replaced_by=name):
                shutil.rmtree(self.root, True)
                self._touch(ID1, "A.mkv")
                self._touch(ID2, "B.mkv")
                scanner, _ = self._recording_scanner()
                with self._scan_raising_for(ID1, replace):
                    files, _, _ = scanner.scan()
                self.assertEqual(([ID2], []), self._split(files))
                files, _, _ = scanner.scan()
                self.assertEqual(([ID2], []), self._split(files))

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

    # Symbolic links inside a record folder are never followed (review SA-02, D-59)

    def _outside(self):
        """A folder beside the scanner's temporary folder, holding a 4096-byte file."""
        outside = tempfile.mkdtemp(prefix="test_staged_scanner_outside")
        self.addCleanup(shutil.rmtree, outside, True)
        with open(os.path.join(outside, "big.bin"), "wb") as f:
            f.write(b"x" * 4096)
        return outside

    @staticmethod
    def _by_name(files):
        return {f.name: f for f in files}

    def test_link_to_a_folder_outside_staging_is_not_followed(self):
        outside = self._outside()
        self._touch(ID1, "Pack", "e1.mkv")
        link = os.path.join(self.root, ID1, "Pack", "out")
        os.symlink(outside, link)
        scanner = self._scanner()
        with _fenced_scandir(self.temp_dir):
            files, _, _ = scanner.scan()
        self.assertEqual(([ID1], []), self._split(files))
        root = self._by_name(files)[ID1]
        self.assertEqual(10 + os.lstat(link).st_size, root.size)
        out = self._by_name(self._by_name(root.children)["Pack"].children)["out"]
        self.assertFalse(out.is_dir)
        self.assertEqual([], out.children)

    def test_link_to_the_filesystem_root_is_not_followed(self):
        self._touch(ID1, "Pack", "e1.mkv")
        os.symlink("/", os.path.join(self.root, ID1, "Pack", "root"))
        scanner = self._scanner()
        with _fenced_scandir(self.temp_dir):
            files, _, _ = scanner.scan()
        self.assertEqual(([ID1], []), self._split(files))

    def test_link_loop_is_a_good_scan(self):
        self._touch(ID1, "Pack", "e1.mkv")
        os.symlink(".", os.path.join(self.root, ID1, "Pack", "self"))
        os.symlink(os.path.join(self.root, ID1), os.path.join(self.root, ID1, "Pack", "rec"))
        scanner, records = self._recording_scanner()
        with _fenced_scandir(self.temp_dir):
            files, _, _ = scanner.scan()
        self.assertEqual(([ID1], []), self._split(files))
        self.assertEqual([], [r.getMessage() for r in records if r.levelno >= logging.WARNING])

    def test_release_that_is_a_link_is_listed_but_not_followed(self):
        outside = self._outside()
        os.makedirs(os.path.join(self.root, ID1))
        link = os.path.join(self.root, ID1, "Movie")
        os.symlink(outside, link)
        scanner = self._scanner()
        with _fenced_scandir(self.temp_dir):
            files, _, _ = scanner.scan()
        root = self._by_name(files)[ID1]
        self.assertEqual(1, len(root.children))
        movie = root.children[0]
        self.assertFalse(movie.is_dir)
        self.assertEqual(os.lstat(link).st_size, movie.size)

    def test_status_file_link_in_staging_is_not_read(self):
        outside = self._outside()
        status = os.path.join(outside, "status.txt")
        with open(status, "w") as f:
            f.write("size=999\n0.pos=5\n0.limit=999\n")
        self._touch(ID1, "a.mkv")
        os.symlink(status, os.path.join(self.root, ID1, "a.mkv.lftp-pget-status"))
        scanner = self._scanner()
        with _fenced_scandir(self.temp_dir):
            files, _, _ = scanner.scan()
        self.assertEqual(10, self._by_name(files)[ID1].size)


if __name__ == "__main__":
    unittest.main()
