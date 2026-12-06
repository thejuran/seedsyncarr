import contextlib
import os
import queue
import unittest
from unittest.mock import patch

from controller.scan.active_scanner import ActiveScanner
from system import SystemScannerError, SystemFile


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


class TestActiveScanner(unittest.TestCase):
    """
    Unit tests for ActiveScanner.

    Mocks multiprocessing.Queue (replaced with stdlib queue.Queue to avoid
    pickle issues with MagicMock) and SystemScanner at the module level.

    Does NOT duplicate the 3-tuple contract test already in
    test_scanner_process.py::TestIScannerContract.

    Test paths (per D-12):
    - Empty queue on first scan
    - Single set_active_files then scan
    - Multiple set_active_files calls (drain loop -- last list wins)
    - SystemScannerError suppression
    """

    def setUp(self):
        # Patch multiprocessing.Queue to use stdlib queue.Queue (no pickle needed)
        queue_patcher = patch(
            'controller.scan.active_scanner.multiprocessing.Queue',
            side_effect=lambda: queue.Queue()
        )
        self.addCleanup(queue_patcher.stop)
        queue_patcher.start()

        scanner_patcher = patch('controller.scan.active_scanner.SystemScanner')
        self.addCleanup(scanner_patcher.stop)
        self.mock_scanner_cls = scanner_patcher.start()
        self.mock_scanner = self.mock_scanner_cls.return_value

    def test_scan_returns_empty_on_first_call(self):
        scanner = ActiveScanner("/local/path")
        files, total, used = scanner.scan()
        self.assertEqual([], files)
        self.assertIsNone(total)
        self.assertIsNone(used)

    def test_set_active_files_then_scan_returns_scanned_file(self):
        scanner = ActiveScanner("/local/path")
        f = SystemFile("a.mkv", 100, False)
        self.mock_scanner.scan_single.return_value = f
        scanner.set_active_files(["a.mkv"])
        files, total, used = scanner.scan()
        self.assertEqual([f], files)
        self.assertIsNone(total)
        self.assertIsNone(used)

    def test_scan_drains_all_queued_puts_uses_last(self):
        """Multiple set_active_files calls -- queue drains; last list is used."""
        scanner = ActiveScanner("/local/path")
        f_new = SystemFile("new.mkv", 20, False)
        self.mock_scanner.scan_single.return_value = f_new
        scanner.set_active_files(["old.mkv"])
        scanner.set_active_files(["new.mkv"])
        files, _, _ = scanner.scan()
        # Drain loop consumes both puts; last list ("new.mkv") wins
        self.assertEqual(1, len(files))
        self.assertEqual("new.mkv", files[0].name)

    def test_scan_suppresses_system_scanner_error(self):
        scanner = ActiveScanner("/local/path")
        scanner.set_active_files(["missing.mkv"])
        self.mock_scanner.scan_single.side_effect = SystemScannerError("not found")
        files, total, used = scanner.scan()
        self.assertEqual([], files)
        self.assertIsNone(total)
        self.assertIsNone(used)


class TestActiveScannerTempFileAndBackoff(unittest.TestCase):
    """Tests for ActiveScanner temp-file resolution and log backoff, using the
    real SystemScanner against a temp directory.

    Incident 2026-08-22: with use_temp_file enabled the active scanner looked
    up the final file name while lftp was still writing '<name>.lftp', logging
    'Path does not exist' once per second for the entire transfer (~172k
    lines/day measured). The scanner must resolve temp files like the local
    scanner does, and repeated misses for the same name must back off to
    debug level after the first warning.
    """

    def setUp(self):
        import tempfile
        self.tmpdir_obj = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir_obj.cleanup)
        self.tmpdir = self.tmpdir_obj.name
        from unittest.mock import MagicMock
        import logging
        self.logger = MagicMock(spec=logging.Logger)

    def _make_scanner(self, use_temp_file):
        scanner = ActiveScanner(self.tmpdir, use_temp_file=use_temp_file)
        scanner.logger = self.logger
        return scanner

    def _set_active(self, scanner, names):
        # Direct assignment: the multiprocessing queue's feeder thread makes
        # queue-based delivery timing-dependent in-process; queue plumbing is
        # covered by TestActiveScanner above.
        scanner._ActiveScanner__active_files = list(names)

    def test_resolves_lftp_temp_file_when_enabled(self):
        import os
        with open(os.path.join(self.tmpdir, "a.mkv.lftp"), "w") as f:
            f.write("partial")
        scanner = self._make_scanner(use_temp_file=True)
        self._set_active(scanner, ["a.mkv"])

        files, _, _ = scanner.scan()

        self.assertEqual(1, len(files))
        self.assertEqual("a.mkv", files[0].name)
        self.logger.warning.assert_not_called()

    def test_does_not_resolve_temp_file_when_disabled(self):
        import os
        with open(os.path.join(self.tmpdir, "a.mkv.lftp"), "w") as f:
            f.write("partial")
        scanner = self._make_scanner(use_temp_file=False)
        self._set_active(scanner, ["a.mkv"])

        files, _, _ = scanner.scan()

        self.assertEqual(0, len(files))

    def test_missing_path_warns_only_once_then_debug(self):
        scanner = self._make_scanner(use_temp_file=True)
        self._set_active(scanner, ["missing.mkv"])

        scanner.scan()
        scanner.scan()
        scanner.scan()

        self.assertEqual(1, self.logger.warning.call_count)
        self.assertGreaterEqual(self.logger.debug.call_count, 2)

    def test_miss_counter_resets_when_file_appears(self):
        import os
        scanner = self._make_scanner(use_temp_file=True)
        self._set_active(scanner, ["late.mkv"])
        scanner.scan()  # miss -> warning

        with open(os.path.join(self.tmpdir, "late.mkv"), "w") as f:
            f.write("data")
        scanner.scan()  # hit -> counter reset

        os.remove(os.path.join(self.tmpdir, "late.mkv"))
        scanner.scan()  # miss again -> warns again

        self.assertEqual(2, self.logger.warning.call_count)


class TestActiveScannerStagedPairs(unittest.TestCase):
    """A running transfer lives at <downloads>/.seedsyncarr-transferring/<id>/.
    A (name, record_id) entry is scanned there and reported under the root
    name; a same-named item in the downloads folder is never mistaken for the
    progress of the staged transfer."""

    RID = "0123456789abcdef0123456789abcdef"

    def setUp(self):
        import tempfile
        import logging
        from unittest.mock import MagicMock
        self.tmpdir_obj = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir_obj.cleanup)
        self.tmpdir = self.tmpdir_obj.name
        self.logger = MagicMock(spec=logging.Logger)

    def _write(self, rel_parts, size):
        import os
        path = os.path.join(self.tmpdir, *rel_parts)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(b"x" * size)

    def _staged(self, *parts):
        from common import Constants
        return (Constants.TRANSFER_STAGING_DIR_NAME, self.RID) + parts

    def _scanner(self, entries, use_temp_file=True):
        scanner = ActiveScanner(self.tmpdir, use_temp_file=use_temp_file)
        scanner.logger = self.logger
        # Direct assignment; queue plumbing is covered by TestActiveScanner.
        scanner._ActiveScanner__active_files = list(entries)
        return scanner

    def test_pair_scanned_in_staging(self):
        self._write(self._staged("Movie.mkv.lftp"), 4)
        files, _, _ = self._scanner([("Movie.mkv", self.RID)]).scan()
        self.assertEqual(1, len(files))
        self.assertEqual("Movie.mkv", files[0].name)
        self.assertEqual(4, files[0].size)

    def test_pair_ignores_downloads_copy(self):
        self._write(self._staged("Movie.mkv.lftp"), 4)
        self._write(("Movie.mkv",), 99)
        files, _, _ = self._scanner([("Movie.mkv", self.RID)]).scan()
        self.assertEqual(1, len(files))
        self.assertEqual(4, files[0].size)

    def test_pair_missing_in_staging_does_not_fall_back_to_downloads(self):
        self._write(("Movie.mkv",), 99)
        files, _, _ = self._scanner([("Movie.mkv", self.RID)]).scan()
        self.assertEqual([], files)

    def test_pair_dir_children_kept(self):
        self._write(self._staged("Pack", "e1.mkv"), 3)
        self._write(self._staged("Pack", "e2.mkv.lftp"), 5)
        files, _, _ = self._scanner([("Pack", self.RID)]).scan()
        self.assertEqual(1, len(files))
        self.assertEqual("Pack", files[0].name)
        self.assertTrue(files[0].is_dir)
        self.assertEqual(["e1.mkv", "e2.mkv"], [c.name for c in files[0].children])
        self.assertEqual(8, files[0].size)

    def test_pair_bad_id_is_a_miss(self):
        self._write(("x", "Movie.mkv"), 4)
        scanner = self._scanner([("Movie.mkv", "../x")])
        files, _, _ = scanner.scan()
        self.assertEqual([], files)
        scanner.scan()
        self.assertEqual(1, self.logger.warning.call_count)

    def test_pair_miss_warns_once_then_debug(self):
        scanner = self._scanner([("Movie.mkv", self.RID)])
        scanner.scan()
        scanner.scan()
        scanner.scan()
        self.assertEqual(1, self.logger.warning.call_count)
        self.assertGreaterEqual(self.logger.debug.call_count, 2)

    def test_plain_name_scanned_in_downloads(self):
        self._write(("Extracting.rar",), 6)
        files, _, _ = self._scanner(["Extracting.rar"]).scan()
        self.assertEqual(1, len(files))
        self.assertEqual("Extracting.rar", files[0].name)
        self.assertEqual(6, files[0].size)

    def test_mixed_entries(self):
        self._write(("Extracting.rar",), 6)
        self._write(self._staged("Movie.mkv.lftp"), 4)
        self._write(("Movie.mkv",), 99)
        files, _, _ = self._scanner(["Extracting.rar", ("Movie.mkv", self.RID)]).scan()
        sizes = {f.name: f.size for f in files}
        self.assertEqual({"Extracting.rar": 6, "Movie.mkv": 4}, sizes)

    # Symbolic links in the staging folder of a running transfer are never followed (D-59)

    def _outside(self):
        """A folder outside the downloads folder, holding a 4096-byte file."""
        import shutil
        import tempfile
        outside = tempfile.mkdtemp(prefix="test_active_scanner_outside")
        self.addCleanup(shutil.rmtree, outside, True)
        with open(os.path.join(outside, "big.bin"), "wb") as f:
            f.write(b"x" * 4096)
        return outside

    def _staged_path(self, *parts):
        return os.path.join(self.tmpdir, *self._staged(*parts))

    def test_pair_whose_release_is_a_link_is_not_followed(self):
        outside = self._outside()
        link = self._staged_path("Movie")
        os.makedirs(os.path.dirname(link))
        os.symlink(outside, link)
        scanner = self._scanner([("Movie", self.RID)])
        with _fenced_scandir(self.tmpdir):
            files, _, _ = scanner.scan()
        self.assertEqual(1, len(files))
        self.assertEqual("Movie", files[0].name)
        self.assertFalse(files[0].is_dir)
        self.assertEqual([], files[0].children)
        self.assertEqual(os.lstat(link).st_size, files[0].size)

    def test_pair_folder_with_a_link_inside_is_not_followed(self):
        self._write(self._staged("Pack", "e1.mkv"), 10)
        link = self._staged_path("Pack", "root")
        os.symlink("/", link)
        scanner = self._scanner([("Pack", self.RID)])
        with _fenced_scandir(self.tmpdir):
            files, _, _ = scanner.scan()
        self.assertEqual(1, len(files))
        self.assertEqual("Pack", files[0].name)
        self.assertEqual(10 + os.lstat(link).st_size, files[0].size)

    def test_pair_under_a_staging_folder_that_is_a_link_is_a_miss(self):
        from common import Constants
        outside = self._outside()
        os.makedirs(os.path.join(outside, self.RID))
        with open(os.path.join(outside, self.RID, "Movie"), "wb") as f:
            f.write(b"x" * 10)
        # Nothing in the release's own path is a link here; the link is a parent
        # folder, which reading the last component without following links does
        # not catch.
        os.symlink(outside, os.path.join(self.tmpdir, Constants.TRANSFER_STAGING_DIR_NAME))
        files, _, _ = self._scanner([("Movie", self.RID)]).scan()
        self.assertEqual([], files)

    def test_pair_under_a_record_folder_that_is_a_link_is_a_miss(self):
        from common import Constants
        outside = self._outside()
        with open(os.path.join(outside, "Movie"), "wb") as f:
            f.write(b"x" * 10)
        staging = os.path.join(self.tmpdir, Constants.TRANSFER_STAGING_DIR_NAME)
        os.makedirs(staging)
        os.symlink(outside, os.path.join(staging, self.RID))
        files, _, _ = self._scanner([("Movie", self.RID)]).scan()
        self.assertEqual([], files)

    def test_plain_name_in_the_downloads_folder_still_follows_links(self):
        outside = self._outside()
        os.symlink(outside, os.path.join(self.tmpdir, "Linked"))
        files, _, _ = self._scanner(["Linked"]).scan()
        self.assertEqual(1, len(files))
        self.assertTrue(files[0].is_dir)
        self.assertEqual(4096, files[0].size)
