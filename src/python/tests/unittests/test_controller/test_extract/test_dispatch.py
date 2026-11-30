import unittest
import os
from unittest.mock import ANY, patch, MagicMock, call
import time
import threading
import logging
import sys

import pytest

from common import overrides, Constants
from model import ModelFile
from controller.extract import ExtractDispatch, ExtractDispatchError, ExtractListener, \
                                ExtractError, ExtractStatus


class DummyExtractListener(ExtractListener):
    @overrides(ExtractListener)
    def extract_completed(self, name: str, is_dir: bool, outputs=None, sources=None,
                          ownership_id=None, seq=0, sources_complete=False):
        pass

    @overrides(ExtractListener)
    def extract_failed(self, name: str, is_dir: bool):
        pass


class TestExtractDispatch(unittest.TestCase):
    def setUp(self):
        extract_patcher = patch('controller.extract.dispatch.Extract')
        self.addCleanup(extract_patcher.stop)
        mock_extract_module = extract_patcher.start()
        self.mock_is_archive = mock_extract_module.is_archive
        self.mock_extract_archive = mock_extract_module.extract_archive

        self.out_dir_path = os.path.join("out", "dir")
        self.local_path = os.path.join("local", "path")
        # Archives are unpacked into <out dir>/.seedsyncarr-extracting/<root>/...
        # and moved into <out dir>/... afterwards; the Extract mock sees the
        # staging path (see TestExtractDispatchStaging for the move itself).
        self.staging_root = os.path.join(self.out_dir_path, Constants.EXTRACT_STAGING_DIR_NAME)
        self.dispatch = ExtractDispatch(
            out_dir_path=self.out_dir_path,
            local_path=self.local_path
        )

        self.listener = DummyExtractListener()
        self.listener.extract_completed = MagicMock()
        self.listener.extract_failed = MagicMock()

        logger = logging.getLogger()
        self._test_handler = logging.StreamHandler(sys.stdout)
        logger.addHandler(self._test_handler)
        logger.setLevel(logging.DEBUG)
        formatter = logging.Formatter("%(asctime)s - %(levelname)s - %(name)s - %(message)s")
        self._test_handler.setFormatter(formatter)

        self.dispatch.start()

    def tearDown(self):
        logging.getLogger().removeHandler(self._test_handler)
        if self.dispatch:
            self.dispatch.stop()

    def test_extract_single_raises_error_on_remote_only_file(self):
        mf = ModelFile("aaa", False)
        mf.local_size = None
        with self.assertRaises(ExtractDispatchError) as ctx:
            self.dispatch.extract(mf)
        self.assertTrue(str(ctx.exception).startswith("File does not exist locally"))

        mf = ModelFile("aaa", False)
        mf.local_size = 0
        with self.assertRaises(ExtractDispatchError) as ctx:
            self.dispatch.extract(mf)
        self.assertTrue(str(ctx.exception).startswith("File does not exist locally"))

    def test_extract_single_raises_error_on_bad_archive(self):
        self.mock_is_archive.return_value = False

        mf = ModelFile("aaa", False)
        mf.local_size = 100

        with self.assertRaises(ExtractDispatchError) as ctx:
            self.dispatch.extract(mf)
        self.assertTrue(str(ctx.exception).startswith("File is not an archive"))
        self.mock_is_archive.assert_called_once_with(os.path.join(self.local_path, mf.name))

    @pytest.mark.timeout(2)
    def test_extract_single(self):
        self.mock_is_archive.return_value = True

        mf = ModelFile("aaa", False)
        mf.local_size = 100

        self.dispatch.extract(mf)

        while self.mock_extract_archive.call_count < 1:
            pass
        self.mock_extract_archive.assert_called_once_with(
            archive_path=os.path.join(self.local_path, "aaa"),
            out_dir_path=os.path.join(self.staging_root, "aaa")
        )

    @pytest.mark.timeout(2)
    def test_extract_maintains_order(self):
        self.mock_is_archive.return_value = True

        mf1 = ModelFile("aaa", False)
        mf1.local_size = 100
        mf2 = ModelFile("bbb", False)
        mf2.local_size = 100
        mf3 = ModelFile("ccc", False)
        mf3.local_size = 100

        self.dispatch.extract(mf1)
        self.dispatch.extract(mf2)
        self.dispatch.extract(mf3)

        while self.mock_extract_archive.call_count < 3:
            pass
        self.assertEqual(3, self.mock_extract_archive.call_count)
        args_list = self.mock_extract_archive.call_args_list
        self.assertEqual(args_list, [
            call(
                archive_path=os.path.join(self.local_path, "aaa"),
                out_dir_path=os.path.join(self.staging_root, "aaa")
            ),
            call(
                archive_path=os.path.join(self.local_path, "bbb"),
                out_dir_path=os.path.join(self.staging_root, "bbb")
            ),
            call(
                archive_path=os.path.join(self.local_path, "ccc"),
                out_dir_path=os.path.join(self.staging_root, "ccc")
            )
        ])

    @pytest.mark.timeout(2)
    def test_extract_calls_listener_on_completed(self):
        self.mock_is_archive.return_value = True

        mf1 = ModelFile("aaa", False)
        mf1.local_size = 100

        self.dispatch.add_listener(self.listener)
        self.dispatch.extract(mf1)

        while self.mock_extract_archive.call_count < 1 \
                or self.listener.extract_completed.call_count < 1:
            pass
        self.assertEqual(1, self.mock_extract_archive.call_count)
        self.listener.extract_completed.assert_called_once_with("aaa", False, outputs=ANY, sources=ANY, ownership_id=None, seq=0, sources_complete=ANY)
        self.listener.extract_failed.assert_not_called()

    @pytest.mark.timeout(2)
    def test_extract_calls_listener_on_failed(self):
        self.mock_is_archive.return_value = True

        def _extract_archive(**kwargs):
            raise ExtractError()
        self.mock_extract_archive.side_effect = _extract_archive

        mf1 = ModelFile("aaa", False)
        mf1.local_size = 100

        self.dispatch.add_listener(self.listener)
        self.dispatch.extract(mf1)

        while self.mock_extract_archive.call_count < 1 \
                or self.listener.extract_failed.call_count < 1:
            pass
        self.assertEqual(1, self.mock_extract_archive.call_count)
        self.listener.extract_completed.assert_not_called()
        self.listener.extract_failed.assert_called_once_with("aaa", False)

    @staticmethod
    def _wait_until(predicate, timeout_secs=3.0):
        """Poll predicate until it is true or the deadline passes; a dead worker ends as a failed assertion."""
        deadline = time.monotonic() + timeout_secs
        while not predicate():
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.01)
        return True

    def _assert_unexpected_worker_error_closes_request(self, error: Exception):
        """An error that is not an ExtractError ends the task as failed and closes its request."""
        self.mock_is_archive.return_value = True
        self.mock_extract_archive.side_effect = error
        self.listener.extract_request_closed = MagicMock()

        mf = ModelFile("aaa", False)
        mf.local_size = 100

        self.dispatch.add_listener(self.listener)
        self.dispatch.extract(mf, seq=7)

        self._wait_until(lambda: self.listener.extract_request_closed.call_count >= 1)
        self.listener.extract_failed.assert_called_once_with("aaa", False)
        self.listener.extract_request_closed.assert_called_once_with(7)
        self.listener.extract_completed.assert_not_called()

    @pytest.mark.timeout(5)
    def test_unexpected_worker_error_permission_error_closes_request(self):
        self._assert_unexpected_worker_error_closes_request(PermissionError("denied"))

    @pytest.mark.timeout(5)
    def test_unexpected_worker_error_os_error_closes_request(self):
        self._assert_unexpected_worker_error_closes_request(OSError("io"))

    @pytest.mark.timeout(5)
    def test_unexpected_worker_error_runtime_error_closes_request(self):
        self._assert_unexpected_worker_error_closes_request(RuntimeError("boom"))

    @pytest.mark.timeout(5)
    def test_unexpected_worker_error_value_error_closes_request(self):
        self._assert_unexpected_worker_error_closes_request(ValueError("bad"))

    @pytest.mark.timeout(5)
    def test_unexpected_worker_error_worker_survives_for_next_task(self):
        self.mock_is_archive.return_value = True
        self.mock_extract_archive.side_effect = [PermissionError("denied"), None]
        self.listener.extract_request_closed = MagicMock()

        mf1 = ModelFile("aaa", False)
        mf1.local_size = 100
        mf2 = ModelFile("bbb", False)
        mf2.local_size = 100

        self.dispatch.add_listener(self.listener)
        self.dispatch.extract(mf1, seq=7)
        self.dispatch.extract(mf2, seq=8)

        self._wait_until(lambda: self.listener.extract_completed.call_count >= 1)
        self.listener.extract_completed.assert_called_once_with(
            "bbb", False, outputs=ANY, sources=ANY, ownership_id=None, seq=8, sources_complete=ANY
        )
        self.listener.extract_failed.assert_called_once_with("aaa", False)
        self.listener.extract_request_closed.assert_called_once_with(7)

    @pytest.mark.timeout(5)
    def test_unexpected_worker_error_logged_with_traceback(self):
        self.mock_is_archive.return_value = True
        self.mock_extract_archive.side_effect = PermissionError("denied")
        self.listener.extract_request_closed = MagicMock()
        mock_logger = MagicMock()
        self.dispatch.logger = mock_logger

        mf = ModelFile("aaa", False)
        mf.local_size = 100

        self.dispatch.add_listener(self.listener)
        self.dispatch.extract(mf, seq=7)

        self._wait_until(lambda: self.listener.extract_request_closed.call_count >= 1)
        messages = [str(c.args[0]) for c in mock_logger.exception.call_args_list if c.args]
        self.assertTrue(any("Unexpected error during extraction" in m for m in messages),
                        "logger.exception calls: {}".format(messages))

    @pytest.mark.timeout(5)
    def test_extract_calls_listeners_in_correct_sequence(self):
        self.mock_is_archive.return_value = True
        self.count = 0

        def _extract_archive(**kwargs):
            # raise error for first and third extractions
            self.count += 1
            if self.count in (1, 3):
                raise ExtractError()
        self.mock_extract_archive.side_effect = _extract_archive

        mf1 = ModelFile("aaa", False)
        mf1.local_size = 100
        mf2 = ModelFile("bbb", False)
        mf2.local_size = 100
        mf3 = ModelFile("ccc", False)
        mf3.local_size = 100

        listener_calls = []

        def _completed(name, is_dir, **_kwargs):
            listener_calls.append((True, name, is_dir))

        def _failed(name, is_dir):
            listener_calls.append((False, name, is_dir))

        self.listener.extract_completed.side_effect = _completed
        self.listener.extract_failed.side_effect = _failed

        self.dispatch.add_listener(self.listener)
        self.dispatch.extract(mf1)
        self.dispatch.extract(mf2)
        self.dispatch.extract(mf3)

        while self.mock_extract_archive.call_count < 3 \
                or self.listener.extract_failed.call_count < 2 \
                or self.listener.extract_completed.call_count < 1:
            pass
        self.assertEqual(3, self.mock_extract_archive.call_count)
        self.assertEqual(
            [(False, "aaa", False), (True, "bbb", False), (False, "ccc", False)],
            listener_calls
        )

    @pytest.mark.timeout(2)
    def test_extract_skips_remaining_on_shutdown(self):
        # Send two extract commands
        # Call shutdown after first one runs
        # Check that second command did not run
        self.mock_is_archive.return_value = True

        self.call_stop = False
        shutdown_event = threading.Event()

        def _extract_archive(**kwargs):
            print(kwargs)
            self.call_stop = True
            shutdown_event.wait(0.5)  # wait a bit so shutdown is called

        self.mock_extract_archive.side_effect = _extract_archive

        mf1 = ModelFile("aaa", False)
        mf1.local_size = 100
        mf2 = ModelFile("bbb", False)
        mf2.local_size = 100

        self.dispatch.add_listener(self.listener)
        self.dispatch.extract(mf1)
        self.dispatch.extract(mf2)

        while not self.call_stop:
            pass
        self.dispatch.stop()
        shutdown_event.set()

        while self.mock_extract_archive.call_count < 1 \
                or self.listener.extract_completed.call_count < 1:
            pass
        self.assertEqual(1, self.mock_extract_archive.call_count)
        self.listener.extract_completed.assert_called_once_with("aaa", False, outputs=ANY, sources=ANY, ownership_id=None, seq=0, sources_complete=ANY)
        self.listener.extract_failed.assert_not_called()

    def test_extract_dir_raises_error_on_empty_dir(self):
        mf = ModelFile("aaa", True)

        with self.assertRaises(ExtractDispatchError) as ctx:
            self.dispatch.extract(mf)
        self.assertTrue(str(ctx.exception).startswith("Directory does not contain any archives"))

    def test_extract_dir_raises_error_on_no_archives(self):
        self.mock_is_archive.return_value = False

        a = ModelFile("a", True)
        a.local_size = 100
        aa = ModelFile("aa", False)
        aa.local_size = 50
        a.add_child(aa)
        ab = ModelFile("ab", False)
        ab.local_size = 50
        a.add_child(ab)

        with self.assertRaises(ExtractDispatchError) as ctx:
            self.dispatch.extract(a)
        self.assertTrue(str(ctx.exception).startswith("Directory does not contain any archives"))

    def test_extract_dir_raises_error_on_no_local_files(self):
        self.mock_is_archive.return_value = True

        a = ModelFile("a", True)
        a.remote_size = 100
        aa = ModelFile("aa", False)
        aa.remote_size = 50
        a.add_child(aa)
        ab = ModelFile("ab", False)
        ab.remote_size = 50
        a.add_child(ab)

        with self.assertRaises(ExtractDispatchError) as ctx:
            self.dispatch.extract(a)
        self.assertTrue(str(ctx.exception).startswith("Directory does not contain any archives"))

    @pytest.mark.timeout(2)
    def test_extract_dir(self):
        self.mock_is_archive.return_value = True
        self.actual_calls = set()

        def _extract(archive_path: str, out_dir_path: str):
            self.actual_calls.add((archive_path, out_dir_path))
        self.mock_extract_archive.side_effect = _extract

        a = ModelFile("a", True)
        a.local_size = 500
        aa = ModelFile("aa", True)
        aa.local_size = 300
        a.add_child(aa)
        aaa = ModelFile("aaa", False)
        aaa.local_size = 100
        aa.add_child(aaa)
        aab = ModelFile("aab", False)
        aab.local_size = 100
        aa.add_child(aab)
        aac = ModelFile("aac", True)
        aac.local_size = 100
        aa.add_child(aac)
        aaca = ModelFile("aaca", False)
        aaca.local_size = 100
        aac.add_child(aaca)
        ab = ModelFile("ab", True)
        ab.local_size = 100
        a.add_child(ab)
        aba = ModelFile("aba", False)
        aba.local_size = 100
        ab.add_child(aba)
        ac = ModelFile("ac", False)
        ac.local_size = 100
        a.add_child(ac)

        self.dispatch.add_listener(self.listener)
        self.dispatch.extract(a)
        while self.listener.extract_completed.call_count < 1:
            pass
        self.listener.extract_completed.assert_called_once_with("a", True, outputs=ANY, sources=ANY, ownership_id=None, seq=0, sources_complete=ANY)

        golden_calls = {
            (
                os.path.join(self.local_path, "a", "aa", "aaa"),
                os.path.join(self.staging_root, "a", "aa")
            ),
            (
                os.path.join(self.local_path, "a", "aa", "aab"),
                os.path.join(self.staging_root, "a", "aa")
            ),
            (
                os.path.join(self.local_path, "a", "aa", "aac", "aaca"),
                os.path.join(self.staging_root, "a", "aa", "aac")
            ),
            (
                os.path.join(self.local_path, "a", "ab", "aba"),
                os.path.join(self.staging_root, "a", "ab")
            ),
            (
                os.path.join(self.local_path, "a", "ac"),
                os.path.join(self.staging_root, "a")
            ),
        }
        self.assertEqual(5, self.mock_extract_archive.call_count)
        self.assertEqual(golden_calls, self.actual_calls)

    @pytest.mark.timeout(2)
    def test_extract_dir_skips_remote_files(self):
        self.mock_is_archive.return_value = True
        self.actual_calls = set()

        def _extract(archive_path: str, out_dir_path: str):
            self.actual_calls.add((archive_path, out_dir_path))
        self.mock_extract_archive.side_effect = _extract

        a = ModelFile("a", True)
        a.local_size = 500
        aa = ModelFile("aa", True)
        aa.local_size = 300
        a.add_child(aa)
        aaa = ModelFile("aaa", False)
        aaa.local_size = 100
        aa.add_child(aaa)
        aab = ModelFile("aab", False)
        aab.remote_size = 100
        aa.add_child(aab)
        aac = ModelFile("aac", True)
        aac.local_size = 100
        aa.add_child(aac)
        aaca = ModelFile("aaca", False)
        aaca.local_size = 100
        aac.add_child(aaca)
        ab = ModelFile("ab", True)
        ab.local_size = 100
        a.add_child(ab)
        aba = ModelFile("aba", False)
        aba.local_size = 100
        ab.add_child(aba)
        ac = ModelFile("ac", False)
        ac.remote_size = 100
        a.add_child(ac)

        self.dispatch.add_listener(self.listener)
        self.dispatch.extract(a)
        while self.listener.extract_completed.call_count < 1:
            pass
        self.listener.extract_completed.assert_called_once_with("a", True, outputs=ANY, sources=ANY, ownership_id=None, seq=0, sources_complete=ANY)

        golden_calls = {
            (
                os.path.join(self.local_path, "a", "aa", "aaa"),
                os.path.join(self.staging_root, "a", "aa")
            ),
            (
                os.path.join(self.local_path, "a", "aa", "aac", "aaca"),
                os.path.join(self.staging_root, "a", "aa", "aac")
            ),
            (
                os.path.join(self.local_path, "a", "ab", "aba"),
                os.path.join(self.staging_root, "a", "ab")
            ),
        }
        self.assertEqual(3, self.mock_extract_archive.call_count)
        self.assertEqual(golden_calls, self.actual_calls)

    @pytest.mark.timeout(2)
    def test_extract_dir_skips_non_archive_files(self):
        def _is_archive(archive_path: str):
            return archive_path in (
                os.path.join(self.local_path, "a", "aa", "aaa"),
                os.path.join(self.local_path, "a", "aa", "aac", "aaca"),
                os.path.join(self.local_path, "a", "ab", "aba")
            )
        self.mock_is_archive.side_effect = _is_archive
        self.actual_calls = set()

        def _extract(archive_path: str, out_dir_path: str):
            self.actual_calls.add((archive_path, out_dir_path))
        self.mock_extract_archive.side_effect = _extract

        a = ModelFile("a", True)
        a.local_size = 500
        aa = ModelFile("aa", True)
        aa.local_size = 300
        a.add_child(aa)
        aaa = ModelFile("aaa", False)
        aaa.local_size = 100
        aa.add_child(aaa)
        aab = ModelFile("aab", False)
        aab.local_size = 100
        aa.add_child(aab)
        aac = ModelFile("aac", True)
        aac.local_size = 100
        aa.add_child(aac)
        aaca = ModelFile("aaca", False)
        aaca.local_size = 100
        aac.add_child(aaca)
        ab = ModelFile("ab", True)
        ab.local_size = 100
        a.add_child(ab)
        aba = ModelFile("aba", False)
        aba.local_size = 100
        ab.add_child(aba)
        ac = ModelFile("ac", False)
        ac.local_size = 100
        a.add_child(ac)

        self.dispatch.add_listener(self.listener)
        self.dispatch.extract(a)
        while self.listener.extract_completed.call_count < 1:
            pass
        self.listener.extract_completed.assert_called_once_with("a", True, outputs=ANY, sources=ANY, ownership_id=None, seq=0, sources_complete=ANY)

        golden_calls = {
            (
                os.path.join(self.local_path, "a", "aa", "aaa"),
                os.path.join(self.staging_root, "a", "aa")
            ),
            (
                os.path.join(self.local_path, "a", "aa", "aac", "aaca"),
                os.path.join(self.staging_root, "a", "aa", "aac")
            ),
            (
                os.path.join(self.local_path, "a", "ab", "aba"),
                os.path.join(self.staging_root, "a", "ab")
            ),
        }
        self.assertEqual(3, self.mock_extract_archive.call_count)
        self.assertEqual(golden_calls, self.actual_calls)

    @pytest.mark.timeout(2)
    def test_extract_dir_does_not_extract_split_rar_files(self):
        self.mock_is_archive.return_value = True
        self.actual_calls = set()

        def _extract(archive_path: str, out_dir_path: str):
            self.actual_calls.add((archive_path, out_dir_path))
        self.mock_extract_archive.side_effect = _extract

        a = ModelFile("a", True)
        a.local_size = 80
        aa = ModelFile("aa.rar", False)
        aa.local_size = 10
        a.add_child(aa)
        aa0 = ModelFile("aa.r00", False)
        aa0.local_size = 10
        a.add_child(aa0)
        aa1 = ModelFile("aa.r01", False)
        aa1.local_size = 10
        a.add_child(aa1)
        aa2 = ModelFile("aa.r02", False)
        aa2.local_size = 10
        a.add_child(aa2)
        aa15 = ModelFile("aa.r15", False)
        aa15.local_size = 10
        a.add_child(aa15)
        ab = ModelFile("ab.rar", False)
        ab.local_size = 10
        a.add_child(ab)
        ab0 = ModelFile("ab.r000", False)
        ab0.local_size = 10
        a.add_child(ab0)
        ab1 = ModelFile("ab.r001", False)
        ab1.local_size = 10
        a.add_child(ab1)
        ac = ModelFile("ac", True)
        ac.local_size = 20
        a.add_child(ac)
        aca = ModelFile("aca", True)
        aca.local_size = 20
        ac.add_child(aca)
        acaa = ModelFile("acaa.rar", False)
        acaa.local_size = 10
        aca.add_child(acaa)
        acaa0 = ModelFile("acaa.r00", False)
        acaa0.local_size = 10
        aca.add_child(acaa0)

        self.dispatch.add_listener(self.listener)
        self.dispatch.extract(a)
        while self.listener.extract_completed.call_count < 1:
            pass
        self.listener.extract_completed.assert_called_once_with("a", True, outputs=ANY, sources=ANY, ownership_id=None, seq=0, sources_complete=ANY)

        golden_calls = {
            (
                os.path.join(self.local_path, "a", "aa.rar"),
                os.path.join(self.staging_root, "a")
            ),
            (
                os.path.join(self.local_path, "a", "ab.rar"),
                os.path.join(self.staging_root, "a")
            ),
            (
                os.path.join(self.local_path, "a", "ac", "aca", "acaa.rar"),
                os.path.join(self.staging_root, "a", "ac", "aca")
            ),
        }
        self.assertEqual(3, self.mock_extract_archive.call_count)
        self.assertEqual(golden_calls, self.actual_calls)

    @pytest.mark.timeout(2)
    def test_extract_dir_exits_command_early_on_shutdown(self):
        # Send extract dir command with two archives
        # Call shutdown after first extract but before second
        # Verify second extract is not called
        self.mock_is_archive.return_value = True

        self.call_stop = False
        shutdown_event = threading.Event()

        def _extract_archive(**kwargs):
            print(kwargs)
            self.call_stop = True
            shutdown_event.wait(0.5)  # wait a bit so shutdown is called

        self.mock_extract_archive.side_effect = _extract_archive

        a = ModelFile("a", True)
        a.local_size = 200
        aa = ModelFile("aa", False)
        aa.local_size = 100
        a.add_child(aa)
        ab = ModelFile("ab", False)
        ab.local_size = 100
        a.add_child(ab)

        self.dispatch.add_listener(self.listener)
        self.dispatch.extract(a)

        while not self.call_stop:
            pass
        self.dispatch.stop()
        shutdown_event.set()

        while self.mock_extract_archive.call_count < 1 \
                or self.listener.extract_failed.call_count < 1:
            pass
        self.listener.extract_completed.assert_not_called()
        self.listener.extract_failed.assert_called_once_with("a", True)
        self.assertEqual(1, self.mock_extract_archive.call_count)

    @pytest.mark.timeout(2)
    def test_status(self):
        self.mock_is_archive.return_value = True
        self.send_count = 0
        self.rx_count = 0

        def _extract(**kwargs):
            # barrier implementation
            while self.send_count <= self.rx_count:
                pass
            self.rx_count += 1
        self.mock_extract_archive.side_effect = _extract

        a = ModelFile("a", True)
        a.local_size = 200
        aa = ModelFile("aa", False)
        aa.local_size = 100
        a.add_child(aa)
        ab = ModelFile("ab", False)
        ab.local_size = 100
        a.add_child(ab)
        b = ModelFile("b", True)
        b.local_size = 100
        ba = ModelFile("ba", False)
        ba.local_size = 100
        b.add_child(ba)
        c = ModelFile("c", False)
        c.local_size = 100

        # Initial status should be empty
        status = self.dispatch.status()
        self.assertEqual(0, len(status))

        self.dispatch.add_listener(self.listener)
        self.dispatch.extract(a)
        self.dispatch.extract(b)
        self.dispatch.extract(c)

        status = self.dispatch.status()
        self.assertEqual(3, len(status))
        self.assertEqual("a", status[0].name)
        self.assertEqual(True, status[0].is_dir)
        self.assertEqual(ExtractStatus.State.EXTRACTING, status[0].state)
        self.assertEqual("b", status[1].name)
        self.assertEqual(True, status[1].is_dir)
        self.assertEqual(ExtractStatus.State.EXTRACTING, status[1].state)
        self.assertEqual("c", status[2].name)
        self.assertEqual(False, status[2].is_dir)
        self.assertEqual(ExtractStatus.State.EXTRACTING, status[2].state)

        # Wait for first dir to start extracting
        self.send_count = 1
        while self.rx_count < self.send_count:
            pass

        status = self.dispatch.status()
        self.assertEqual(3, len(status))
        self.assertEqual("a", status[0].name)
        self.assertEqual(True, status[0].is_dir)
        self.assertEqual(ExtractStatus.State.EXTRACTING, status[0].state)
        self.assertEqual("b", status[1].name)
        self.assertEqual(True, status[1].is_dir)
        self.assertEqual(ExtractStatus.State.EXTRACTING, status[1].state)
        self.assertEqual("c", status[2].name)
        self.assertEqual(False, status[2].is_dir)
        self.assertEqual(ExtractStatus.State.EXTRACTING, status[2].state)

        # After first directory finishes
        self.send_count = 2
        while self.listener.extract_completed.call_count < 1:
            pass
        self.listener.extract_completed.assert_called_with("a", True, outputs=ANY, sources=ANY, ownership_id=None, seq=0, sources_complete=ANY)

        status = self.dispatch.status()
        self.assertEqual(2, len(status))
        self.assertEqual("b", status[0].name)
        self.assertEqual(True, status[0].is_dir)
        self.assertEqual(ExtractStatus.State.EXTRACTING, status[0].state)
        self.assertEqual("c", status[1].name)
        self.assertEqual(False, status[1].is_dir)
        self.assertEqual(ExtractStatus.State.EXTRACTING, status[1].state)

        # After second directory finishes
        self.send_count = 3
        while self.listener.extract_completed.call_count < 2:
            pass
        self.listener.extract_completed.assert_called_with("b", True, outputs=ANY, sources=ANY, ownership_id=None, seq=0, sources_complete=ANY)

        status = self.dispatch.status()
        self.assertEqual(1, len(status))
        self.assertEqual("c", status[0].name)
        self.assertEqual(False, status[0].is_dir)
        self.assertEqual(ExtractStatus.State.EXTRACTING, status[0].state)

        # After third/last file finishes
        self.send_count = 4
        while self.listener.extract_completed.call_count < 3:
            pass
        self.listener.extract_completed.assert_called_with("c", False, outputs=ANY, sources=ANY, ownership_id=None, seq=0, sources_complete=ANY)

        status = self.dispatch.status()
        self.assertEqual(0, len(status))

    @pytest.mark.timeout(2)
    def test_extract_ignores_duplicate_calls(self):
        # Send two extract commands to same file
        # Expect that only one extract operation is performed
        self.mock_is_archive.return_value = True

        self.barrier = False

        def _extract_archive(**kwargs):
            print(kwargs)
            while not self.barrier:
                pass

        self.mock_extract_archive.side_effect = _extract_archive

        a = ModelFile("a", False)
        a.local_size = 200

        self.dispatch.add_listener(self.listener)
        self.dispatch.extract(a)
        self.dispatch.extract(a)

        time.sleep(0.01)
        self.barrier = True

        time.sleep(0.01)

        while self.mock_extract_archive.call_count < 1 or \
                self.listener.extract_completed.call_count < 1:
            pass
        time.sleep(0.01)
        self.listener.extract_completed.assert_called_once_with("a", False, outputs=ANY, sources=ANY, ownership_id=None, seq=0, sources_complete=ANY)
        self.listener.extract_failed.assert_not_called()
        self.assertEqual(1, self.mock_extract_archive.call_count)


class TestExtractDispatchThreadSafety(unittest.TestCase):
    def setUp(self):
        extract_patcher = patch('controller.extract.dispatch.Extract')
        self.addCleanup(extract_patcher.stop)
        mock_extract_module = extract_patcher.start()
        self.mock_is_archive = mock_extract_module.is_archive
        self.mock_extract_archive = mock_extract_module.extract_archive

        self.out_dir_path = os.path.join("out", "dir")
        self.local_path = os.path.join("local", "path")
        self.dispatch = ExtractDispatch(
            out_dir_path=self.out_dir_path,
            local_path=self.local_path
        )

        self.listener = DummyExtractListener()
        self.listener.extract_completed = MagicMock()
        self.listener.extract_failed = MagicMock()

        logger = logging.getLogger()
        self._test_handler = logging.StreamHandler(sys.stdout)
        logger.addHandler(self._test_handler)
        logger.setLevel(logging.DEBUG)
        formatter = logging.Formatter("%(asctime)s - %(levelname)s - %(name)s - %(message)s")
        self._test_handler.setFormatter(formatter)

        self.dispatch.start()

    def tearDown(self):
        logging.getLogger().removeHandler(self._test_handler)
        if self.dispatch:
            self.dispatch.stop()

    @pytest.mark.timeout(5)
    def test_status_returns_consistent_snapshot(self):
        """Verify status() returns a consistent snapshot even with concurrent modifications."""
        self.mock_is_archive.return_value = True

        # Create files and add to queue
        files = []
        for i in range(10):
            mf = ModelFile("file{}".format(i), False)
            mf.local_size = 100
            files.append(mf)

        # Block extraction so tasks stay in queue
        barrier = threading.Event()

        def _block_extract(**kwargs):
            barrier.wait(timeout=5)
        self.mock_extract_archive.side_effect = _block_extract

        for mf in files:
            self.dispatch.extract(mf)

        # Call status multiple times - should not raise or return inconsistent data
        for _ in range(20):
            status = self.dispatch.status()
            # Status should have a consistent count (may decrease as worker processes)
            self.assertIsInstance(status, list)
            for s in status:
                self.assertIsInstance(s, ExtractStatus)

        barrier.set()

    @pytest.mark.timeout(5)
    def test_extract_duplicate_check_is_safe(self):
        """Verify duplicate check in extract() does not raise under concurrent access."""
        self.mock_is_archive.return_value = True

        # Block extraction so tasks stay in queue long enough to test duplicates
        barrier = threading.Event()

        def _block_extract(**kwargs):
            barrier.wait(timeout=5)
        self.mock_extract_archive.side_effect = _block_extract

        mf = ModelFile("aaa", False)
        mf.local_size = 100

        # Add file once to queue it
        self.dispatch.extract(mf)

        # Call extract again concurrently from multiple threads - should not raise
        errors = []

        def _try_extract():
            try:
                self.dispatch.extract(mf)
            except Exception as e:
                errors.append(e)

        threads = [threading.Thread(target=_try_extract) for _ in range(5)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        # No errors should have occurred during concurrent duplicate checks
        self.assertEqual([], errors)

        barrier.set()

    @pytest.mark.timeout(5)
    def test_listener_notification_allows_concurrent_add(self):
        """Verify listener notification uses copy-under-lock so adding during notify is safe."""
        self.mock_is_archive.return_value = True

        second_listener = DummyExtractListener()
        second_listener.extract_completed = MagicMock()
        second_listener.extract_failed = MagicMock()

        def _on_complete(name, is_dir, **_kwargs):
            # Add another listener during notification -- would fail without copy-under-lock
            self.dispatch.add_listener(second_listener)
        self.listener.extract_completed = MagicMock(side_effect=_on_complete)

        mf = ModelFile("aaa", False)
        mf.local_size = 100

        self.dispatch.add_listener(self.listener)
        self.dispatch.extract(mf)

        # Wait for completion
        while self.listener.extract_completed.call_count < 1:
            pass
        time.sleep(0.01)

        self.listener.extract_completed.assert_called_once_with("aaa", False, outputs=ANY, sources=ANY, ownership_id=None, seq=0, sources_complete=ANY)
        # Second listener was added during notification, should not have been called for this event
        second_listener.extract_completed.assert_not_called()
