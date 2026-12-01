import logging
import os
import shlex
import shutil
import tempfile
import threading
import time
import unittest
from datetime import datetime
from unittest.mock import MagicMock, patch

import pytest

from controller import FileOperationManager
from controller.command_processor import CommandProcessor
from controller.completion_gate import Verdict
from controller.controller import Controller
from controller.root_reservation import RootReservations
from controller.transfer_ownership import ClaimResult
from controller.delete.delete_process import DeleteRemoteProcess
from controller.extract import ExtractCompletedResult, ExtractDispatch, ExtractListener, ExtractStatus, \
    ExtractStatusResult
from model import ModelFile


class TestFileOperationManager(unittest.TestCase):
    """Unit tests for FileOperationManager."""

    def setUp(self):
        """Set up mocked dependencies for tests."""
        self.mock_context = MagicMock()
        self.mock_context.logger = MagicMock()

        # Mock config attributes
        self.mock_context.config.lftp.local_path = "/local/path"
        self.mock_context.config.lftp.remote_address = "remote.server.com"
        self.mock_context.config.lftp.remote_username = "user"
        self.mock_context.config.lftp.remote_password = "password"  # Test-only credential — not a real secret (mock, no real connection)
        self.mock_context.config.lftp.use_ssh_key = False
        self.mock_context.config.lftp.remote_port = 22
        self.mock_context.config.lftp.remote_path = "/remote/path"
        self.mock_context.config.controller.use_local_path_as_extract_path = True
        self.mock_context.config.controller.extract_path = "/extract/path"

        self.mock_mp_logger = MagicMock()
        self.mock_force_local_scan = MagicMock()
        self.mock_force_remote_scan = MagicMock()

    @patch('controller.file_operation_manager.ExtractProcess')
    def test_init_creates_extract_process_with_local_path(self, mock_extract_class):
        """Test that __init__ creates ExtractProcess with local_path when configured."""
        self.mock_context.config.controller.use_local_path_as_extract_path = True

        manager = FileOperationManager(  # noqa: F841
            self.mock_context,
            self.mock_mp_logger,
            self.mock_force_local_scan,
            self.mock_force_remote_scan
        )

        mock_extract_class.assert_called_once_with(
            out_dir_path="/local/path",
            local_path="/local/path"
        )

    @patch('controller.file_operation_manager.ExtractProcess')
    def test_init_creates_extract_process_with_extract_path(self, mock_extract_class):
        """Test that __init__ creates ExtractProcess with extract_path when configured."""
        self.mock_context.config.controller.use_local_path_as_extract_path = False

        manager = FileOperationManager(  # noqa: F841
            self.mock_context,
            self.mock_mp_logger,
            self.mock_force_local_scan,
            self.mock_force_remote_scan
        )

        mock_extract_class.assert_called_once_with(
            out_dir_path="/extract/path",
            local_path="/local/path"
        )

    @patch('controller.file_operation_manager.ExtractProcess')
    def test_start_starts_extract_process(self, mock_extract_class):
        """Test that start() starts the extract process."""
        mock_extract = MagicMock()
        mock_extract_class.return_value = mock_extract

        manager = FileOperationManager(
            self.mock_context,
            self.mock_mp_logger,
            self.mock_force_local_scan,
            self.mock_force_remote_scan
        )
        manager.start()

        mock_extract.start.assert_called_once()

    @patch('controller.file_operation_manager.ExtractProcess')
    def test_stop_terminates_and_joins_extract_process(self, mock_extract_class):
        """Test that stop() terminates and joins the extract process."""
        mock_extract = MagicMock()
        mock_extract_class.return_value = mock_extract

        manager = FileOperationManager(
            self.mock_context,
            self.mock_mp_logger,
            self.mock_force_local_scan,
            self.mock_force_remote_scan
        )
        manager.start()
        manager.stop()

        mock_extract.terminate.assert_called_once()
        mock_extract.join.assert_called_once()

    @patch('controller.file_operation_manager.ExtractProcess')
    def test_stop_without_start_is_safe(self, mock_extract_class):
        """Test that stop() without start() doesn't raise errors."""
        mock_extract = MagicMock()
        mock_extract_class.return_value = mock_extract

        manager = FileOperationManager(
            self.mock_context,
            self.mock_mp_logger,
            self.mock_force_local_scan,
            self.mock_force_remote_scan
        )
        # Should not raise
        manager.stop()

        mock_extract.terminate.assert_not_called()

    @patch('controller.file_operation_manager.ExtractProcess')
    def test_extract_delegates_to_extract_process(self, mock_extract_class):
        """Test that extract() delegates to ExtractProcess.extract()."""
        mock_extract = MagicMock()
        mock_extract_class.return_value = mock_extract
        mock_file = MagicMock()

        manager = FileOperationManager(
            self.mock_context,
            self.mock_mp_logger,
            self.mock_force_local_scan,
            self.mock_force_remote_scan
        )
        manager.extract(mock_file)

        mock_extract.extract.assert_called_once_with(mock_file, ownership_id=None, seq=1)

    @patch('controller.file_operation_manager.ExtractProcess')
    def test_pop_extract_statuses_delegates_to_extract_process(self, mock_extract_class):
        """Test that pop_extract_statuses() delegates to ExtractProcess."""
        mock_extract = MagicMock()
        mock_statuses = MagicMock()
        mock_extract.pop_latest_statuses.return_value = mock_statuses
        mock_extract_class.return_value = mock_extract

        manager = FileOperationManager(
            self.mock_context,
            self.mock_mp_logger,
            self.mock_force_local_scan,
            self.mock_force_remote_scan
        )
        result = manager.pop_extract_statuses()

        self.assertEqual(result, mock_statuses)

    @patch('controller.file_operation_manager.ExtractProcess')
    def test_pop_completed_extractions_delegates_to_extract_process(self, mock_extract_class):
        """Test that pop_completed_extractions() delegates to ExtractProcess."""
        mock_extract = MagicMock()
        mock_completed = [MagicMock(), MagicMock()]
        mock_extract.pop_completed.return_value = mock_completed
        mock_extract_class.return_value = mock_extract

        manager = FileOperationManager(
            self.mock_context,
            self.mock_mp_logger,
            self.mock_force_local_scan,
            self.mock_force_remote_scan
        )
        result = manager.pop_completed_extractions()

        self.assertEqual(result, mock_completed)

    @patch('controller.file_operation_manager.ExtractProcess')
    def test_get_active_extracting_file_names_returns_empty_initially(self, mock_extract_class):
        """Test that get_active_extracting_file_names() returns empty list initially."""
        mock_extract_class.return_value = MagicMock()

        manager = FileOperationManager(
            self.mock_context,
            self.mock_mp_logger,
            self.mock_force_local_scan,
            self.mock_force_remote_scan
        )
        result = manager.get_active_extracting_file_names()

        self.assertEqual(result, [])

    @patch('controller.file_operation_manager.ExtractProcess')
    def test_update_active_extracting_files_updates_list(self, mock_extract_class):
        """Test that update_active_extracting_files() updates the active list."""
        mock_extract_class.return_value = MagicMock()

        # Create mock extract statuses
        mock_status1 = MagicMock()
        mock_status1.name = "file1"
        mock_status1.state = ExtractStatus.State.EXTRACTING

        mock_status2 = MagicMock()
        mock_status2.name = "file2"
        mock_status2.state = ExtractStatus.State.EXTRACTING

        # Third status with a different state (not EXTRACTING)
        # ExtractStatus.State only has EXTRACTING, so we use a mock state
        mock_status3 = MagicMock()
        mock_status3.name = "file3"
        mock_status3.state = MagicMock()  # Any state that isn't EXTRACTING

        mock_statuses = MagicMock()
        mock_statuses.statuses = [mock_status1, mock_status2, mock_status3]

        manager = FileOperationManager(
            self.mock_context,
            self.mock_mp_logger,
            self.mock_force_local_scan,
            self.mock_force_remote_scan
        )
        manager.update_active_extracting_files(mock_statuses)
        result = manager.get_active_extracting_file_names()

        self.assertEqual(result, ["file1", "file2"])

    @patch('controller.file_operation_manager.ExtractProcess')
    def test_update_active_extracting_files_handles_none(self, mock_extract_class):
        """Test that update_active_extracting_files() handles None input."""
        mock_extract_class.return_value = MagicMock()

        manager = FileOperationManager(
            self.mock_context,
            self.mock_mp_logger,
            self.mock_force_local_scan,
            self.mock_force_remote_scan
        )
        # Should not raise
        manager.update_active_extracting_files(None)
        result = manager.get_active_extracting_file_names()

        self.assertEqual(result, [])

    @patch('controller.file_operation_manager.DeleteLocalProcess')
    @patch('controller.file_operation_manager.ExtractProcess')
    def test_delete_local_starts_delete_process(self, mock_extract_class, mock_delete_class):
        """Test that delete_local() starts a DeleteLocalProcess."""
        mock_extract_class.return_value = MagicMock()
        mock_delete = MagicMock()
        mock_delete_class.return_value = mock_delete
        mock_file = MagicMock()
        mock_file.name = "test_file"

        manager = FileOperationManager(
            self.mock_context,
            self.mock_mp_logger,
            self.mock_force_local_scan,
            self.mock_force_remote_scan
        )
        result = manager.delete_local(mock_file)

        self.assertTrue(result)
        mock_delete_class.assert_called_once_with(
            local_path="/local/path",
            file_name="test_file"
        )
        mock_delete.start.assert_called_once()

    @patch('controller.file_operation_manager.DeleteRemoteProcess')
    @patch('controller.file_operation_manager.ExtractProcess')
    def test_delete_remote_starts_delete_process(self, mock_extract_class, mock_delete_class):
        """Test that delete_remote() starts a DeleteRemoteProcess."""
        mock_extract_class.return_value = MagicMock()
        mock_delete = MagicMock()
        mock_delete_class.return_value = mock_delete
        mock_file = MagicMock()
        mock_file.name = "test_file"

        manager = FileOperationManager(
            self.mock_context,
            self.mock_mp_logger,
            self.mock_force_local_scan,
            self.mock_force_remote_scan
        )
        result = manager.delete_remote(mock_file)

        self.assertTrue(result)
        mock_delete_class.assert_called_once_with(
            remote_address="remote.server.com",
            remote_username="user",
            remote_password="password",
            remote_port=22,
            remote_path="/remote/path",
            file_name="test_file"
        )
        mock_delete.start.assert_called_once()

    @patch('controller.file_operation_manager.DeleteRemoteProcess')
    @patch('controller.file_operation_manager.ExtractProcess')
    def test_delete_remote_uses_none_password_with_ssh_key(self, mock_extract_class, mock_delete_class):
        """Test that delete_remote() uses None password with SSH key mode."""
        self.mock_context.config.lftp.use_ssh_key = True
        mock_extract_class.return_value = MagicMock()
        mock_delete = MagicMock()
        mock_delete_class.return_value = mock_delete
        mock_file = MagicMock()
        mock_file.name = "test_file"

        manager = FileOperationManager(
            self.mock_context,
            self.mock_mp_logger,
            self.mock_force_local_scan,
            self.mock_force_remote_scan
        )
        manager.delete_remote(mock_file)

        call_kwargs = mock_delete_class.call_args.kwargs
        self.assertIsNone(call_kwargs['remote_password'])

    @patch('controller.file_operation_manager.DeleteLocalProcess')
    @patch('controller.file_operation_manager.ExtractProcess')
    def test_cleanup_completed_processes_calls_callbacks(self, mock_extract_class, mock_delete_class):
        """Test that cleanup_completed_processes() calls post callbacks for completed processes."""
        mock_extract_class.return_value = MagicMock()
        mock_delete = MagicMock()
        mock_delete.is_alive.return_value = False
        mock_delete_class.return_value = mock_delete
        mock_file = MagicMock()
        mock_file.name = "test_file"

        manager = FileOperationManager(
            self.mock_context,
            self.mock_mp_logger,
            self.mock_force_local_scan,
            self.mock_force_remote_scan
        )
        manager.delete_local(mock_file)
        manager.cleanup_completed_processes()

        self.mock_force_local_scan.assert_called_once()
        mock_delete.propagate_exception.assert_called_once()

    @patch('controller.file_operation_manager.DeleteLocalProcess')
    @patch('controller.file_operation_manager.ExtractProcess')
    def test_cleanup_completed_processes_keeps_active(self, mock_extract_class, mock_delete_class):
        """Test that cleanup_completed_processes() keeps active processes."""
        mock_extract_class.return_value = MagicMock()
        mock_delete = MagicMock()
        mock_delete.is_alive.return_value = True  # Still running
        mock_delete_class.return_value = mock_delete
        mock_file = MagicMock()
        mock_file.name = "test_file"

        manager = FileOperationManager(
            self.mock_context,
            self.mock_mp_logger,
            self.mock_force_local_scan,
            self.mock_force_remote_scan
        )
        manager.delete_local(mock_file)
        manager.cleanup_completed_processes()

        # Callback should not be called for active processes
        self.mock_force_local_scan.assert_not_called()

    # --- Root reservation lifetime (DEL-01) --------------------------------
    # delete_local only STARTS a DeleteLocalProcess and returns at once; the
    # child deletes for seconds to minutes afterwards. A reservation handed to
    # delete_local must therefore be held until cleanup_completed_processes
    # observes the child dead, and never released for a child that has not
    # been started yet.

    def _make_manager(self):
        return FileOperationManager(
            self.mock_context,
            self.mock_mp_logger,
            self.mock_force_local_scan,
            self.mock_force_remote_scan
        )

    @staticmethod
    def _named_file(name="f"):
        mock_file = MagicMock()
        mock_file.name = name
        return mock_file

    @patch('controller.file_operation_manager.DeleteLocalProcess')
    @patch('controller.file_operation_manager.ExtractProcess')
    def test_delete_local_holds_reservation_until_process_exit(self, mock_extract_class, mock_delete_class):
        mock_delete = MagicMock()
        mock_delete.is_alive.return_value = True
        mock_delete_class.return_value = mock_delete
        reservations = RootReservations()
        token = reservations.acquire("f", "delete")
        try:
            manager = self._make_manager()
            self.assertTrue(manager.delete_local(self._named_file(), reservation=token))
            # delete_local returned, but the child is still deleting
            self.assertEqual("delete", reservations.holder_of("f"))

            manager.cleanup_completed_processes()
            self.assertEqual("delete", reservations.holder_of("f"))
            self.mock_force_local_scan.assert_not_called()

            mock_delete.is_alive.return_value = False
            manager.cleanup_completed_processes()
            self.assertIsNone(reservations.holder_of("f"))
            self.mock_force_local_scan.assert_called_once()
            mock_delete.propagate_exception.assert_called_once()
        finally:
            token.release()

    @patch('controller.file_operation_manager.DeleteLocalProcess')
    @patch('controller.file_operation_manager.ExtractProcess')
    def test_delete_local_releases_reservation_on_launch_failure(self, mock_extract_class, mock_delete_class):
        mock_delete = MagicMock()
        mock_delete.is_alive.return_value = False
        mock_delete.start.side_effect = RuntimeError("fork failed")
        mock_delete_class.return_value = mock_delete
        reservations = RootReservations()
        token = reservations.acquire("f", "delete")
        try:
            manager = self._make_manager()
            with self.assertRaises(RuntimeError):
                manager.delete_local(self._named_file(), reservation=token)
            self.assertIsNone(reservations.holder_of("f"))

            # The failed wrapper was never tracked: nothing to clean up
            manager.cleanup_completed_processes()
            self.mock_force_local_scan.assert_not_called()
            mock_delete.propagate_exception.assert_not_called()
        finally:
            token.release()

    @patch('controller.file_operation_manager.DeleteLocalProcess')
    @patch('controller.file_operation_manager.ExtractProcess')
    def test_cleanup_releases_reservation_even_when_propagate_exception_raises(
            self, mock_extract_class, mock_delete_class):
        mock_delete = MagicMock()
        mock_delete.is_alive.return_value = False
        mock_delete.propagate_exception.side_effect = RuntimeError("child died")
        mock_delete_class.return_value = mock_delete
        reservations = RootReservations()
        token = reservations.acquire("f", "delete")
        try:
            manager = self._make_manager()
            manager.delete_local(self._named_file(), reservation=token)
            with self.assertRaises(RuntimeError):
                manager.cleanup_completed_processes()
            # A crashed child can never pin the root
            self.assertIsNone(reservations.holder_of("f"))
        finally:
            token.release()

    @patch('controller.file_operation_manager.DeleteLocalProcess')
    @patch('controller.file_operation_manager.ExtractProcess')
    def test_stop_releases_outstanding_reservations(self, mock_extract_class, mock_delete_class):
        mock_delete = MagicMock()
        mock_delete.is_alive.return_value = True
        mock_delete_class.return_value = mock_delete
        reservations = RootReservations()

        # Started manager
        token = reservations.acquire("f", "delete")
        try:
            manager = self._make_manager()
            manager.start()
            manager.delete_local(self._named_file(), reservation=token)
            self.assertEqual("delete", reservations.holder_of("f"))
            manager.stop()
            self.assertIsNone(reservations.holder_of("f"))
        finally:
            token.release()

        # Never-started manager: the sweep runs before the early return
        token = reservations.acquire("g", "delete")
        try:
            manager = self._make_manager()
            manager.delete_local(self._named_file("g"), reservation=token)
            self.assertEqual("delete", reservations.holder_of("g"))
            manager.stop()
            self.assertIsNone(reservations.holder_of("g"))
        finally:
            token.release()

    @patch('controller.file_operation_manager.DeleteLocalProcess')
    @patch('controller.file_operation_manager.ExtractProcess')
    def test_stop_cleanup_isolation_release_error_continues(self, mock_extract_class, mock_delete_class):
        """LIFE-02: one wrapper's reservation.release() raising does not
        skip releasing the remaining reservations or stopping the extract
        process."""
        mock_extract = MagicMock()
        mock_extract_class.return_value = mock_extract
        mock_delete = MagicMock()
        mock_delete.is_alive.return_value = True
        mock_delete_class.return_value = mock_delete

        bad_reservation = MagicMock()
        bad_reservation.name = "f"
        bad_reservation.release.side_effect = RuntimeError("boom")

        reservations = RootReservations()
        good_token = reservations.acquire("g", "delete")
        try:
            manager = self._make_manager()
            manager.start()
            manager.delete_local(self._named_file("f"), reservation=bad_reservation)
            manager.delete_local(self._named_file("g"), reservation=good_token)
            self.assertEqual("delete", reservations.holder_of("g"))

            manager.stop()  # must not raise

            self.assertIsNone(reservations.holder_of("g"))
            mock_extract.terminate.assert_called_once()
            mock_extract.join.assert_called_once()
            manager.logger.exception.assert_called_once()
        finally:
            good_token.release()

    @patch('controller.file_operation_manager.DeleteLocalProcess')
    @patch('controller.file_operation_manager.ExtractProcess')
    def test_delete_local_without_reservation_keeps_legacy_behavior(self, mock_extract_class, mock_delete_class):
        mock_delete = MagicMock()
        mock_delete.is_alive.return_value = False
        mock_delete_class.return_value = mock_delete

        manager = self._make_manager()
        self.assertTrue(manager.delete_local(self._named_file("test_file")))
        mock_delete_class.assert_called_once_with(local_path="/local/path", file_name="test_file")
        mock_delete.start.assert_called_once()

        manager.cleanup_completed_processes()
        self.mock_force_local_scan.assert_called_once()
        mock_delete.propagate_exception.assert_called_once()

    @patch('controller.file_operation_manager.DeleteLocalProcess')
    @patch('controller.file_operation_manager.ExtractProcess')
    def test_delete_local_and_cleanup_from_two_threads_do_not_lose_wrappers(
            self, mock_extract_class, mock_delete_class):
        """The auto-delete Timer thread appends wrappers while the controller
        thread sweeps them; no wrapper may be lost in between."""
        mock_delete = MagicMock()
        mock_delete.is_alive.return_value = False
        mock_delete_class.return_value = mock_delete
        manager = self._make_manager()
        mock_file = self._named_file()
        errors = []

        def _appender():
            try:
                for _ in range(200):
                    manager.delete_local(mock_file)
            except Exception as e:  # pragma: no cover - surfaced via errors
                errors.append(e)

        appender = threading.Thread(target=_appender, daemon=True)
        appender.start()
        while appender.is_alive():
            manager.cleanup_completed_processes()
        appender.join(timeout=5)
        self.assertFalse(appender.is_alive())
        manager.cleanup_completed_processes()

        self.assertEqual([], errors)
        self.assertEqual(200, self.mock_force_local_scan.call_count)

    @patch('controller.file_operation_manager.DeleteLocalProcess')
    @patch('controller.file_operation_manager.ExtractProcess')
    def test_reservation_held_across_register_start_window(self, mock_extract_class, mock_delete_class):
        """Launch window: a multiprocessing.Process reports is_alive() False
        until start() has run. A cleanup sweep that runs while the launching
        thread is inside start() must neither reap the wrapper nor release
        the reservation, and a USER QUEUE must stay refused."""
        in_launch = threading.Event()
        proceed = threading.Event()
        started = threading.Event()
        child_alive = [True]
        proceed_waits = []

        def _start():
            in_launch.set()
            proceed_waits.append(proceed.wait(timeout=5))
            started.set()

        mock_delete = MagicMock()
        mock_delete.is_alive.side_effect = lambda: started.is_set() and child_alive[0]
        mock_delete.start.side_effect = _start
        mock_delete_class.return_value = mock_delete

        manager = self._make_manager()
        reservations = RootReservations()
        mock_lftp = MagicMock()
        mock_lftp.submitted_unobserved_file_names.return_value = []
        staging_dir = "/downloads/.seedsyncarr-transferring/0123456789abcdef0123456789abcdef"
        processor = CommandProcessor(
            lftp_manager=mock_lftp,
            file_op_manager=manager,
            persist=MagicMock(),
            logger=logging.getLogger("test_launch_window"),
            root_reservations=reservations,
            completion_gate=MagicMock(**{"verdict.return_value": Verdict.proven()}),
            ownership=MagicMock(**{
                "destination_collision.return_value": False,
                "phase.return_value": None,
                "claim.return_value": ClaimResult.FRESH,
                "persist_now.return_value": True,
                "ensure_staging_dir.return_value": staging_dir,
            }),
            publisher=MagicMock(**{"ensure_probed.return_value": True}),
        )
        mock_file = self._named_file()
        mock_file.remote_size = 1234
        mock_file.is_dir = False

        token = reservations.acquire("f", "delete")
        results = []
        launcher = threading.Thread(
            target=lambda: results.append(manager.delete_local(mock_file, reservation=token)),
            daemon=True,
        )
        try:
            launcher.start()
            self.assertTrue(in_launch.wait(timeout=5), "launcher never reached start()")

            # Controller.process() runs a sweep while the child is unstarted
            manager.cleanup_completed_processes()
            self.assertEqual("delete", reservations.holder_of("f"))
            self.mock_force_local_scan.assert_not_called()
            mock_delete.propagate_exception.assert_not_called()

            ok, msg, code = processor.handle(
                mock_file, Controller.Command(Controller.Command.Action.QUEUE, "f")
            )
            self.assertFalse(ok)
            self.assertEqual(409, code)
            self.assertIn("operation in progress", msg)
            mock_lftp.queue.assert_not_called()

            proceed.set()
            launcher.join(timeout=5)
            self.assertFalse(launcher.is_alive())
            self.assertEqual([True], proceed_waits)
            self.assertEqual([True], results)
            self.assertEqual("delete", reservations.holder_of("f"))

            # Started child still running
            manager.cleanup_completed_processes()
            self.assertEqual("delete", reservations.holder_of("f"))

            # Child exits -> next sweep releases the root
            child_alive[0] = False
            manager.cleanup_completed_processes()
            self.assertIsNone(reservations.holder_of("f"))
            self.mock_force_local_scan.assert_called_once()
            mock_delete.propagate_exception.assert_called_once()

            ok, msg, code = processor.handle(
                mock_file, Controller.Command(Controller.Command.Action.QUEUE, "f")
            )
            self.assertTrue(ok)
            mock_lftp.queue.assert_called_once_with("f", False, staging_dir)
        finally:
            proceed.set()
            launcher.join(timeout=5)
            token.release()

    @patch('controller.file_operation_manager.ExtractProcess')
    def test_propagate_exception_delegates_to_extract_process(self, mock_extract_class):
        """Test that propagate_exception() delegates to ExtractProcess."""
        mock_extract = MagicMock()
        mock_extract_class.return_value = mock_extract

        manager = FileOperationManager(
            self.mock_context,
            self.mock_mp_logger,
            self.mock_force_local_scan,
            self.mock_force_remote_scan
        )
        manager.propagate_exception()

        mock_extract.propagate_exception.assert_called_once()

    # --- Staged copy deletion ----------------------------------------------
    # delete_staged deletes <local_path>/.seedsyncarr-transferring/<id> only,
    # under the same reservation lifetime as delete_local.

    _STAGED_ID = "0123456789abcdef0123456789abcdef"

    @patch('controller.file_operation_manager.DeleteStagedProcess')
    @patch('controller.file_operation_manager.ExtractProcess')
    def test_delete_staged_launches_process_with_staging_root(self, mock_extract_class, mock_staged_class):
        mock_staged = MagicMock()
        mock_staged_class.return_value = mock_staged
        manager = self._make_manager()
        self.assertTrue(manager.delete_staged(self._STAGED_ID))
        mock_staged_class.assert_called_once_with(
            staging_root=os.path.join("/local/path", ".seedsyncarr-transferring"),
            record_id=self._STAGED_ID
        )
        mock_staged.set_multiprocessing_logger.assert_called_once_with(self.mock_mp_logger)
        mock_staged.start.assert_called_once()

    @patch('controller.file_operation_manager.DeleteStagedProcess')
    @patch('controller.file_operation_manager.ExtractProcess')
    def test_delete_staged_holds_reservation_until_child_exits(self, mock_extract_class, mock_staged_class):
        mock_staged = MagicMock()
        mock_staged.is_alive.return_value = True
        mock_staged_class.return_value = mock_staged
        reservations = RootReservations()
        token = reservations.acquire("Pack", "delete_staged")
        on_done = MagicMock()
        try:
            manager = self._make_manager()
            self.assertTrue(manager.delete_staged(self._STAGED_ID, reservation=token, on_done=on_done))
            self.assertEqual("delete_staged", reservations.holder_of("Pack"))

            manager.cleanup_completed_processes()
            self.assertEqual("delete_staged", reservations.holder_of("Pack"))
            on_done.assert_not_called()
            self.mock_force_local_scan.assert_not_called()

            mock_staged.is_alive.return_value = False
            manager.cleanup_completed_processes()
            self.assertIsNone(reservations.holder_of("Pack"))
            on_done.assert_called_once_with()
            self.mock_force_local_scan.assert_called_once()
            mock_staged.propagate_exception.assert_called_once()
        finally:
            token.release()

    @patch('controller.file_operation_manager.DeleteStagedProcess')
    @patch('controller.file_operation_manager.ExtractProcess')
    def test_delete_staged_runs_on_done_before_release(self, mock_extract_class, mock_staged_class):
        mock_staged = MagicMock()
        mock_staged.is_alive.return_value = False
        mock_staged_class.return_value = mock_staged
        order = []
        self.mock_force_local_scan.side_effect = lambda: order.append("scan")
        reservation = MagicMock()
        reservation.release.side_effect = lambda: order.append("release")
        manager = self._make_manager()
        manager.delete_staged(self._STAGED_ID, reservation=reservation,
                              on_done=lambda: order.append("on_done"))
        self.assertEqual([], order)
        manager.cleanup_completed_processes()
        self.assertEqual(["scan", "on_done", "release"], order)

    @patch('controller.file_operation_manager.DeleteStagedProcess')
    @patch('controller.file_operation_manager.ExtractProcess')
    def test_delete_staged_on_done_failure_still_releases(self, mock_extract_class, mock_staged_class):
        mock_staged = MagicMock()
        mock_staged.is_alive.return_value = False
        mock_staged_class.return_value = mock_staged
        reservations = RootReservations()
        token = reservations.acquire("Pack", "delete_staged")
        try:
            manager = self._make_manager()
            manager.delete_staged(self._STAGED_ID, reservation=token,
                                  on_done=MagicMock(side_effect=RuntimeError("callback failed")))
            manager.cleanup_completed_processes()
            self.assertIsNone(reservations.holder_of("Pack"))
            self.mock_context.logger.getChild.return_value.exception.assert_called()
        finally:
            token.release()

    @patch('controller.file_operation_manager.DeleteStagedProcess')
    @patch('controller.file_operation_manager.ExtractProcess')
    def test_delete_staged_releases_reservation_when_construction_fails(self, mock_extract_class, mock_staged_class):
        mock_staged_class.side_effect = RuntimeError("construction failed")
        reservations = RootReservations()
        token = reservations.acquire("Pack", "delete_staged")
        try:
            manager = self._make_manager()
            with self.assertRaises(RuntimeError):
                manager.delete_staged(self._STAGED_ID, reservation=token)
            self.assertIsNone(reservations.holder_of("Pack"))
            manager.cleanup_completed_processes()
            self.mock_force_local_scan.assert_not_called()
        finally:
            token.release()

    @patch('controller.file_operation_manager.DeleteStagedProcess')
    @patch('controller.file_operation_manager.ExtractProcess')
    def test_delete_staged_releases_reservation_on_launch_failure(self, mock_extract_class, mock_staged_class):
        mock_staged = MagicMock()
        mock_staged.start.side_effect = RuntimeError("fork failed")
        mock_staged_class.return_value = mock_staged
        reservations = RootReservations()
        token = reservations.acquire("Pack", "delete_staged")
        on_done = MagicMock()
        try:
            manager = self._make_manager()
            with self.assertRaises(RuntimeError):
                manager.delete_staged(self._STAGED_ID, reservation=token, on_done=on_done)
            self.assertIsNone(reservations.holder_of("Pack"))
            manager.cleanup_completed_processes()
            on_done.assert_not_called()
        finally:
            token.release()

    @patch('controller.file_operation_manager.DeleteStagedProcess')
    @patch('controller.file_operation_manager.ExtractProcess')
    def test_delete_staged_bad_id_refused_before_launch(self, mock_extract_class, mock_staged_class):
        manager = self._make_manager()
        for bad in ["", "../x", "A" * 32, "g" * 32, "a" * 31, self._STAGED_ID + "/..", None]:
            with self.subTest(record_id=bad):
                reservations = RootReservations()
                token = reservations.acquire("Pack", "delete_staged")
                try:
                    with self.assertRaises(ValueError):
                        manager.delete_staged(bad, reservation=token)
                    self.assertIsNone(reservations.holder_of("Pack"))
                finally:
                    token.release()
        mock_staged_class.assert_not_called()


class TestDeleteRemoteProcessShellEscaping(unittest.TestCase):
    """Tests that DeleteRemoteProcess uses shlex.quote to escape shell metacharacters."""

    def _make_process(self, file_name: str) -> DeleteRemoteProcess:
        return DeleteRemoteProcess(
            remote_address="remote.server.com",
            remote_username="user",
            remote_password="password",
            remote_port=22,
            remote_path="/remote/path",
            file_name=file_name
        )

    @patch('controller.delete.delete_process.Sshcp')
    def test_delete_remote_escapes_single_quotes_in_filename(self, mock_sshcp_cls):
        """File names containing single quotes are properly escaped."""
        mock_ssh = MagicMock()
        mock_ssh.shell.return_value = b""
        mock_sshcp_cls.return_value = mock_ssh

        process = self._make_process("it's a file")
        process.run_once()

        file_path = "/remote/path/it's a file"
        expected_cmd = "rm -rf {}".format(shlex.quote(file_path))
        mock_ssh.shell.assert_called_once_with(expected_cmd)
        # Verify the single quote in the filename is properly escaped by shlex.quote
        # shlex.quote converts: /remote/path/it's a file -> '/remote/path/it'"'"'s a file'
        # The embedded single quote becomes '"'"' (end quote, literal ', re-open quote)
        self.assertIn("'\"'\"'", expected_cmd)

    @patch('controller.delete.delete_process.Sshcp')
    def test_delete_remote_escapes_semicolons_in_filename(self, mock_sshcp_cls):
        """File names containing semicolons are properly escaped so metacharacter is not interpreted."""
        mock_ssh = MagicMock()
        mock_ssh.shell.return_value = b""
        mock_sshcp_cls.return_value = mock_ssh

        process = self._make_process("file; rm -rf /")
        process.run_once()

        file_path = "/remote/path/file; rm -rf /"
        expected_cmd = "rm -rf {}".format(shlex.quote(file_path))
        mock_ssh.shell.assert_called_once_with(expected_cmd)
        # The entire path (including semicolon) must be wrapped in a single quoted token
        # shlex.quote produces: '/remote/path/file; rm -rf /'
        # The semicolon appears inside single quotes — safe for the shell
        self.assertTrue(expected_cmd.startswith("rm -rf '"))

    @patch('controller.delete.delete_process.Sshcp')
    def test_delete_remote_normal_filename(self, mock_sshcp_cls):
        """Normal file names are safely quoted by shlex.quote (no injection possible)."""
        mock_ssh = MagicMock()
        mock_ssh.shell.return_value = b""
        mock_sshcp_cls.return_value = mock_ssh

        process = self._make_process("normal_file.txt")
        process.run_once()

        file_path = "/remote/path/normal_file.txt"
        expected_cmd = "rm -rf {}".format(shlex.quote(file_path))
        mock_ssh.shell.assert_called_once_with(expected_cmd)


class TestExtractionPending(unittest.TestCase):
    """Extraction request table: pruning stays away from every folder an open
    extraction can write to, until that request's outcome has been applied.

    DIR is a directory item "Pack", ARCH a single-file archive "bundle.rar".
    The extraction scope comes from the configured folders: SAME (the
    extraction folder is the downloads folder), DISJOINT (separate trees) or
    OVERLAP (one inside the other, or the relation is unknown).
    """

    def setUp(self):
        self.local = self._mkdtemp()
        self.dir_item = ModelFile("Pack", True)
        self.arch_item = ModelFile("bundle.rar", False)
        self.real_realpath = os.path.realpath
        self.real_samefile = os.path.samefile

    # --- helpers -------------------------------------------------------------

    def _mkdtemp(self):
        path = tempfile.mkdtemp(prefix="extraction-pending-")
        self.addCleanup(shutil.rmtree, path, True)
        return path

    def _context(self, flag=True, extract_path=None, local_path=None):
        context = MagicMock()
        context.logger = MagicMock()
        context.config.lftp.local_path = self.local if local_path is None else local_path
        context.config.lftp.use_ssh_key = True
        context.config.controller.use_local_path_as_extract_path = flag
        context.config.controller.extract_path = extract_path
        return context

    def _manager(self, context=None, **kwargs):
        """Build a manager with ExtractProcess patched; returns (manager, extract process mock)."""
        if context is None:
            context = self._context(**kwargs)
        with patch('controller.file_operation_manager.ExtractProcess') as mock_extract_class:
            mock_extract = MagicMock()
            mock_extract.pop_closed.return_value = []
            mock_extract_class.return_value = mock_extract
            manager = FileOperationManager(context, MagicMock(), MagicMock(), MagicMock())
        return manager, mock_extract

    @staticmethod
    def _completion(name, seq, is_dir=True):
        return ExtractCompletedResult(datetime.now(), name, is_dir, seq=seq)

    def _samefile_for(self, a, b):
        """A samefile stand-in that reports True only for the resolved pair (a, b), in either order."""
        pair = {self.real_realpath(a), self.real_realpath(b)}

        def _fake(x, y):
            resolved = {self.real_realpath(x), self.real_realpath(y)}
            return len(pair) == 2 and resolved == pair
        return _fake

    # --- request table -------------------------------------------------------

    def test_extraction_pending_extract_registers_request(self):
        manager, mock_extract = self._manager()
        self.assertTrue(manager.extract(self.dir_item, ownership_id="rid"))
        mock_extract.extract.assert_called_once_with(self.dir_item, ownership_id="rid", seq=1)
        self.assertTrue(manager.is_extraction_pending("Pack"))
        self.assertFalse(manager.is_extraction_pending("Other"))

    def test_extraction_pending_second_request_numbered_two(self):
        manager, mock_extract = self._manager()
        manager.extract(self.dir_item)
        other = ModelFile("Other", True)
        manager.extract(other)
        self.assertEqual(2, mock_extract.extract.call_count)
        self.assertEqual(2, mock_extract.extract.call_args.kwargs["seq"])
        self.assertIs(other, mock_extract.extract.call_args.args[0])

    def test_extraction_pending_status_before_result_keeps_mark(self):
        """The worker drops a task from its listing before it reports the completion,
        and the two travel on separate queues (Codex round 2, HIGH 3)."""
        manager, mock_extract = self._manager()
        manager.extract(self.dir_item)
        manager.update_active_extracting_files(ExtractStatusResult(datetime.now(), []))
        self.assertTrue(manager.is_extraction_pending("Pack"))
        self.assertEqual([], manager.get_active_extracting_file_names())

    def test_extraction_pending_status_before_result_cleared_when_applied(self):
        manager, mock_extract = self._manager()
        manager.extract(self.dir_item)
        manager.update_active_extracting_files(ExtractStatusResult(datetime.now(), []))
        self.assertTrue(manager.is_extraction_pending("Pack"))
        manager.mark_extraction_results_applied([self._completion("Pack", 1)])
        self.assertFalse(manager.is_extraction_pending("Pack"))

    def test_extraction_pending_completion_applied_before_any_status(self):
        manager, mock_extract = self._manager()
        manager.extract(self.dir_item)
        manager.mark_extraction_results_applied([self._completion("Pack", 1)])
        self.assertFalse(manager.is_extraction_pending("Pack"))

    def test_extraction_pending_closed_number_clears(self):
        manager, mock_extract = self._manager()
        manager.extract(self.dir_item)
        mock_extract.pop_closed.return_value = [1]
        manager.update_active_extracting_files(None)
        self.assertFalse(manager.is_extraction_pending("Pack"))

    @pytest.mark.timeout(10)
    def test_extraction_pending_cleared_after_unexpected_worker_error(self):
        """An unexpected worker error (not an ExtractError) closes the request, so the
        pause on every other item ends without a restart.

        The single-file archive in the same-folder scope can publish into other
        release folders, so its open request blocks every item. The process
        boundary between the dispatch and the manager is replaced by a list here;
        the real boundary is covered by test_extract_process.py in Linux PR CI.
        """
        manager, mock_extract = self._manager()
        self.assertTrue(manager.extract(self.arch_item))
        mock_extract.extract.assert_called_once_with(self.arch_item, ownership_id=None, seq=1)

        # Before the failure: the open request blocks the item and every other item
        self.assertTrue(manager.is_extraction_pending("bundle.rar"))
        self.assertTrue(manager.is_extraction_pending("Other"))

        out_dir = self._mkdtemp()
        extract_patcher = patch('controller.extract.dispatch.Extract')
        mock_extract_module = extract_patcher.start()
        self.addCleanup(extract_patcher.stop)
        mock_extract_module.is_archive.return_value = True
        mock_extract_module.extract_archive.side_effect = PermissionError("denied")

        closed = []

        class _Listener(ExtractListener):
            def extract_completed(self, name, is_dir, outputs=None, sources=None,
                                  ownership_id=None, seq=0, sources_complete=False):
                pass

            def extract_failed(self, name, is_dir):
                pass

            def extract_request_closed(self, seq):
                closed.append(seq)

        dispatch = ExtractDispatch(out_dir_path=out_dir, local_path=self.local)
        dispatch.add_listener(_Listener())
        dispatch.start()
        self.addCleanup(dispatch.stop)

        archive = ModelFile("bundle.rar", False)
        archive.local_size = 100
        dispatch.extract(archive, seq=1)

        deadline = time.monotonic() + 3.0
        while 1 not in closed and time.monotonic() < deadline:
            time.sleep(0.01)

        mock_extract.pop_closed.return_value = list(closed)
        manager.update_active_extracting_files(None)

        # After: the closed number has been taken up, nothing is blocked
        self.assertFalse(manager.is_extraction_pending("bundle.rar"))
        self.assertFalse(manager.is_extraction_pending("Other"))

    def test_extraction_pending_two_requests_same_item(self):
        manager, mock_extract = self._manager()
        manager.extract(self.dir_item)
        manager.extract(self.dir_item)
        mock_extract.pop_closed.return_value = [2]
        manager.update_active_extracting_files(None)
        self.assertTrue(manager.is_extraction_pending("Pack"))
        mock_extract.pop_closed.return_value = []
        manager.mark_extraction_results_applied([self._completion("Pack", 1)])
        self.assertFalse(manager.is_extraction_pending("Pack"))

    def test_extraction_pending_malformed_results_ignored(self):
        manager, mock_extract = self._manager()
        manager.extract(self.dir_item)
        for results in ([MagicMock()], [self._completion("Pack", 0)], None, [self._completion("Pack", 99)],
                        [None], MagicMock(), [self._completion("Pack", True)]):
            with self.subTest(results=repr(results)):
                manager.mark_extraction_results_applied(results)
                self.assertTrue(manager.is_extraction_pending("Pack"))

    def test_extraction_pending_malformed_closed_ignored(self):
        manager, mock_extract = self._manager()
        manager.extract(self.dir_item)
        for closed in (MagicMock(), None):
            with self.subTest(closed=repr(closed)):
                mock_extract.pop_closed.return_value = closed
                manager.update_active_extracting_files(None)
                self.assertTrue(manager.is_extraction_pending("Pack"))

    def test_extraction_pending_extract_raises_not_left_pending(self):
        manager, mock_extract = self._manager()
        mock_extract.extract.side_effect = RuntimeError("queue broken")
        with self.assertRaises(RuntimeError):
            manager.extract(self.dir_item)
        self.assertFalse(manager.is_extraction_pending("Pack"))

    def test_extraction_pending_limit_refuses_further_request(self):
        manager, mock_extract = self._manager()
        with patch('controller.file_operation_manager._MAX_OPEN_EXTRACTIONS', 2):
            self.assertTrue(manager.extract(ModelFile("A", True)))
            self.assertTrue(manager.extract(ModelFile("B", True)))
            self.assertFalse(manager.extract(ModelFile("C", True)))
        self.assertEqual(2, mock_extract.extract.call_count)
        self.assertFalse(manager.is_extraction_pending("C"))

    def test_extraction_pending_stop_clears_everything(self):
        manager, mock_extract = self._manager()
        manager.start()
        manager.extract(self.dir_item)
        manager.extract(self.arch_item, others_busy=lambda: True)
        manager.stop()
        self.assertFalse(manager.is_extraction_pending("Pack"))
        self.assertFalse(manager.is_extraction_pending("Other"))
        self.assertEqual(0, manager.submit_parked_extractions(lambda: False))
        self.assertEqual(1, mock_extract.extract.call_count)

    # --- scope ---------------------------------------------------------------

    def test_extraction_pending_cross_root_single_file_archive(self):
        """A single-file archive is published into the downloads folder root and can
        merge into another release's folder (Codex round 2, HIGH 2)."""
        manager, mock_extract = self._manager()
        manager.extract(self.arch_item)
        self.assertTrue(manager.is_extraction_pending("Pack"))
        self.assertTrue(manager.is_extraction_pending("anything else"))
        manager.mark_extraction_results_applied([self._completion("bundle.rar", 1, is_dir=False)])
        self.assertFalse(manager.is_extraction_pending("Pack"))
        self.assertFalse(manager.is_extraction_pending("anything else"))

    def test_extraction_pending_disjoint_folders_directory(self):
        extract_path = self._mkdtemp()
        manager, mock_extract = self._manager(flag=False, extract_path=extract_path)
        manager.extract(self.dir_item)
        self.assertTrue(manager.is_extraction_pending("Pack"))
        self.assertFalse(manager.is_extraction_pending("Other"))

    def test_extraction_pending_disjoint_folders_single_file_sent_at_once(self):
        """With a separate extraction tree nothing reaches a release folder, so an open
        extraction must not pause other releases (Codex round 3, HIGH)."""
        extract_path = self._mkdtemp()
        manager, mock_extract = self._manager(flag=False, extract_path=extract_path)
        probe = MagicMock(return_value=True)
        self.assertTrue(manager.extract(self.arch_item, others_busy=probe))
        self.assertTrue(manager.is_extraction_pending("bundle.rar"))
        self.assertFalse(manager.is_extraction_pending("Pack"))
        mock_extract.extract.assert_called_once_with(self.arch_item, ownership_id=None, seq=1)
        probe.assert_not_called()

    def test_extraction_pending_cross_root_extract_inside_local(self):
        extract_path = os.path.join(self.local, "extracted")
        os.makedirs(extract_path)
        manager, mock_extract = self._manager(flag=False, extract_path=extract_path)
        manager.extract(self.dir_item)
        self.assertTrue(manager.is_extraction_pending("Other"))

    def test_extraction_pending_cross_root_local_inside_extract(self):
        extract_path = self._mkdtemp()
        local = os.path.join(extract_path, "downloads")
        os.makedirs(local)
        manager, mock_extract = self._manager(flag=False, extract_path=extract_path, local_path=local)
        manager.extract(self.dir_item)
        self.assertTrue(manager.is_extraction_pending("Other"))

    def test_extraction_pending_same_directory(self):
        link_parent = self._mkdtemp()
        link = os.path.join(link_parent, "alias")
        os.symlink(self.local, link)
        for label, extract_path in (("same path", self.local), ("through a symlink", link)):
            with self.subTest(label):
                manager, _ = self._manager(flag=False, extract_path=extract_path)
                manager.extract(self.dir_item)
                self.assertFalse(manager.is_extraction_pending("Other"))
                manager, _ = self._manager(flag=False, extract_path=extract_path)
                manager.extract(self.arch_item)
                self.assertTrue(manager.is_extraction_pending("Other"))

    def test_extraction_pending_samefile_alias(self):
        """The same host directory bind-mounted at two paths is one folder (D-26)."""
        extract_path = self._mkdtemp()
        fake = self._samefile_for(extract_path, self.local)
        with patch('controller.file_operation_manager.os.path.samefile', side_effect=fake):
            manager, _ = self._manager(flag=False, extract_path=extract_path)
        manager.extract(self.dir_item)
        self.assertFalse(manager.is_extraction_pending("Other"))
        with patch('controller.file_operation_manager.os.path.samefile', side_effect=fake):
            manager, _ = self._manager(flag=False, extract_path=extract_path)
        manager.extract(self.arch_item)
        self.assertTrue(manager.is_extraction_pending("Other"))

    def test_extraction_pending_cross_root_samefile_ancestor_of_local(self):
        """The parent of the downloads folder is the extraction folder under another name."""
        local = os.path.join(self._mkdtemp(), "downloads")
        os.makedirs(local)
        extract_path = os.path.join(self._mkdtemp(), "extracted")
        os.makedirs(extract_path)
        fake = self._samefile_for(os.path.dirname(local), extract_path)
        with patch('controller.file_operation_manager.os.path.samefile', side_effect=fake):
            manager, _ = self._manager(flag=False, extract_path=extract_path, local_path=local)
        manager.extract(self.dir_item)
        self.assertTrue(manager.is_extraction_pending("Other"))

    def test_extraction_pending_cross_root_samefile_ancestor_of_extract(self):
        """The parent of the extraction folder is the downloads folder under another name."""
        local = os.path.join(self._mkdtemp(), "downloads")
        os.makedirs(local)
        extract_path = os.path.join(self._mkdtemp(), "extracted")
        os.makedirs(extract_path)
        fake = self._samefile_for(os.path.dirname(extract_path), local)
        with patch('controller.file_operation_manager.os.path.samefile', side_effect=fake):
            manager, _ = self._manager(flag=False, extract_path=extract_path, local_path=local)
        manager.extract(self.dir_item)
        self.assertTrue(manager.is_extraction_pending("Other"))

    def test_extraction_pending_uncertain_blocks(self):
        """A destination that cannot be established marks every item (fail closed)."""
        separate = self._mkdtemp()
        missing = os.path.join(self._mkdtemp(), "never-created")
        regular = os.path.join(self._mkdtemp(), "a-file")
        with open(regular, "w") as f:
            f.write("x")

        def _mock_config():
            context = MagicMock()
            context.logger = MagicMock()
            return context

        cases = [
            ("a MagicMock config", lambda: _mock_config(), None),
            ("extract_path None", lambda: self._context(flag=False, extract_path=None), None),
            ("extract_path empty", lambda: self._context(flag=False, extract_path=""), None),
            ("extract_path not a str", lambda: self._context(flag=False, extract_path=5), None),
            ("local_path not a str", lambda: self._context(flag=False, extract_path=separate, local_path=5), None),
            ("flag not a bool", lambda: self._context(flag="yes", extract_path=separate), None),
            ("realpath raises", lambda: self._context(flag=False, extract_path=separate),
             'controller.file_operation_manager.os.path.realpath'),
            ("samefile raises", lambda: self._context(flag=False, extract_path=separate),
             'controller.file_operation_manager.os.path.samefile'),
            ("extract_path missing", lambda: self._context(flag=False, extract_path=missing), None),
            ("extract_path a regular file", lambda: self._context(flag=False, extract_path=regular), None),
        ]
        for label, make_context, raising in cases:
            with self.subTest(label):
                context = make_context()
                if raising is not None:
                    with patch(raising, side_effect=OSError("stat failed")):
                        manager, _ = self._manager(context=context)
                else:
                    manager, _ = self._manager(context=context)
                manager.extract(self.dir_item)
                self.assertTrue(manager.is_extraction_pending("Other"))

    # --- held back -----------------------------------------------------------

    def test_extraction_pending_parked_while_others_busy(self):
        manager, mock_extract = self._manager()
        self.assertTrue(manager.extract(self.arch_item, others_busy=lambda: True))
        mock_extract.extract.assert_not_called()
        self.assertTrue(manager.is_extraction_pending("bundle.rar"))
        self.assertTrue(manager.is_extraction_pending("Pack"))

    def test_extraction_pending_parked_submitted_when_free(self):
        manager, mock_extract = self._manager()
        manager.extract(self.arch_item, ownership_id="rid", others_busy=lambda: True)
        self.assertEqual(0, manager.submit_parked_extractions(lambda: True))
        mock_extract.extract.assert_not_called()
        self.assertEqual(1, manager.submit_parked_extractions(lambda: False))
        mock_extract.extract.assert_called_once_with(self.arch_item, ownership_id="rid", seq=1)
        self.assertEqual(0, manager.submit_parked_extractions(lambda: False))
        self.assertTrue(manager.is_extraction_pending("Pack"))

    def test_extraction_pending_directory_item_not_held_back(self):
        """An extraction confined to its own folder needs only its own reservation."""
        manager, mock_extract = self._manager()
        probe = MagicMock(return_value=True)
        manager.extract(self.dir_item, others_busy=probe)
        mock_extract.extract.assert_called_once_with(self.dir_item, ownership_id=None, seq=1)
        probe.assert_not_called()

    def test_extraction_pending_parked_send_raises_closes_request(self):
        manager, mock_extract = self._manager()
        manager.extract(self.arch_item, others_busy=lambda: True)
        manager.logger = MagicMock()
        mock_extract.extract.side_effect = RuntimeError("queue broken")
        self.assertEqual(0, manager.submit_parked_extractions(lambda: False))
        self.assertEqual(1, manager.logger.warning.call_count)
        self.assertFalse(manager.is_extraction_pending("Pack"))
        self.assertFalse(manager.is_extraction_pending("bundle.rar"))


if __name__ == '__main__':
    unittest.main()
