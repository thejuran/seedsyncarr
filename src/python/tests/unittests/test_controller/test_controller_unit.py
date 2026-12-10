import threading
import time
import os
from unittest.mock import ANY, MagicMock, patch

from controller import Controller
from controller.arr_queue import ArrTarget, QueueRecord
from controller.completion_gate import CompletionGate, Verdict
from controller.controller import ControllerError, _PendingNotice
from controller.model_pipeline import ModelPipeline
from model import ModelFile, IModelListener, ModelDiff, Model
from lftp import LftpError, LftpJobStatus, LftpJobStatusParserError
from tests.unittests.test_controller.base import BaseControllerTestCase
from tests.unittests.test_controller.test_completion_gate import FakeArrClient


class TestControllerInit(BaseControllerTestCase):
    """Tests for Controller.__init__ constructor."""

    def test_init_creates_model_builder(self):
        self.mock_model_builder_cls.assert_called_once()
        self.mock_model_builder.set_base_logger.assert_called_once()
        self.mock_model_builder.set_downloaded_files.assert_called_once_with(
            self.persist.downloaded_file_names
        )
        self.mock_model_builder.set_extracted_files.assert_called_once_with(
            self.persist.extracted_file_names
        )

    def test_init_creates_lftp_manager(self):
        self.mock_lftp_manager_cls.assert_called_once()

    def test_init_creates_scan_manager(self):
        self.mock_scan_manager_cls.assert_called_once()

    def test_init_creates_file_operation_manager(self):
        self.mock_file_op_manager_cls.assert_called_once()

    def test_init_creates_memory_monitor(self):
        self.mock_memory_monitor_cls.assert_called_once()
        self.mock_memory_monitor.set_base_logger.assert_called_once()
        # 9 data sources: downloaded_files, extracted_files, stopped_files, model_files,
        # downloaded_evictions, extracted_evictions, stopped_evictions,
        # imported_files, imported_evictions
        self.assertEqual(9, self.mock_memory_monitor.register_data_source.call_count)

    def test_init_creates_multiprocessing_logger(self):
        self.mock_mp_logger_cls.assert_called_once()

    def test_init_creates_logger_as_child(self):
        self.mock_context.logger.getChild.assert_called_with("Controller")
        self.assertEqual(
            self.mock_context.logger.getChild.return_value,
            self.controller.logger
        )


class TestControllerLifecycle(BaseControllerTestCase):
    """Tests for Controller start/exit/process lifecycle."""

    def test_start_starts_scan_manager(self):
        self.controller.start()
        self.mock_scan_manager.start.assert_called_once()

    def test_start_starts_file_op_manager(self):
        self.controller.start()
        self.mock_file_op_manager.start.assert_called_once()

    def test_start_starts_mp_logger(self):
        self.controller.start()
        self.mock_mp_logger.start.assert_called_once()

    def test_exit_stops_all_managers(self):
        self.controller.start()
        self.controller.exit()
        self.mock_lftp_manager.exit.assert_called_once()
        self.mock_scan_manager.stop.assert_called_once()
        self.mock_file_op_manager.stop.assert_called_once()
        self.mock_mp_logger.stop.assert_called_once()

    def test_exit_stops_every_manager_even_when_lftp_exit_fails(self):
        self.controller.start()
        self.mock_lftp_manager.exit.side_effect = LftpError("lftp command stream not synchronized")
        self.mock_scan_manager.stop.side_effect = RuntimeError("scanner stop failed")
        self.controller.exit()  # failures are logged, never abort the remaining cleanup
        self.mock_lftp_manager.exit.assert_called_once()
        self.mock_scan_manager.stop.assert_called_once()
        self.mock_file_op_manager.stop.assert_called_once()
        self.mock_mp_logger.stop.assert_called_once()
        self.assertEqual(2, self.controller.logger.exception.call_count)

    def test_exit_without_start_is_safe(self):
        self.controller.exit()  # should not raise
        self.mock_scan_manager.stop.assert_not_called()

    def test_process_without_start_raises_error(self):
        with self.assertRaises(ControllerError):
            self.controller.process()


class TestControllerPublicAPI(BaseControllerTestCase):
    """Tests for Controller public API methods."""

    def test_get_model_files_returns_empty_list(self):
        result = self.controller.get_model_files()
        self.assertEqual([], result)

    def test_get_model_files_returns_added_files(self):
        self._add_file_to_model("file1", remote_size=100)
        self._add_file_to_model("file2", remote_size=200)
        result = self.controller.get_model_files()
        self.assertEqual(2, len(result))
        names = {f.name for f in result}
        self.assertEqual({"file1", "file2"}, names)

    def test_is_file_stopped_false_initially(self):
        self.assertFalse(self.controller.is_file_stopped("file"))

    def test_is_file_stopped_true_after_adding(self):
        self.persist.stopped_file_names.add("stopped_file")
        self.assertTrue(self.controller.is_file_stopped("stopped_file"))

    def test_is_file_downloaded_false_initially(self):
        self.assertFalse(self.controller.is_file_downloaded("file"))

    def test_is_file_downloaded_true_after_adding(self):
        self.persist.downloaded_file_names.add("dl_file")
        self.assertTrue(self.controller.is_file_downloaded("dl_file"))

    def test_add_model_listener(self):
        mock_listener = MagicMock(spec=IModelListener)
        self.controller.add_model_listener(mock_listener)
        # Adding a file should trigger the listener
        self._add_file_to_model("new_file", remote_size=100)
        mock_listener.file_added.assert_called_once()

    def test_remove_model_listener(self):
        mock_listener = MagicMock(spec=IModelListener)
        self.controller.add_model_listener(mock_listener)
        self.controller.remove_model_listener(mock_listener)
        # Adding a file should NOT trigger the removed listener
        self._add_file_to_model("new_file", remote_size=100)
        mock_listener.file_added.assert_not_called()

    def test_get_model_files_and_add_listener_returns_files(self):
        self._add_file_to_model("existing_file", remote_size=100)
        mock_listener = MagicMock(spec=IModelListener)
        result = self.controller.get_model_files_and_add_listener(mock_listener)
        self.assertEqual(1, len(result))
        self.assertEqual("existing_file", result[0].name)
        # Listener should be active - adding another file triggers it
        self._add_file_to_model("another_file", remote_size=200)
        mock_listener.file_added.assert_called_once()

    def test_queue_command_adds_to_queue(self):
        cmd = Controller.Command(Controller.Command.Action.QUEUE, "file")
        self.controller.queue_command(cmd)
        self.assertEqual(1, self.controller._Controller__command_queue.qsize())


class TestControllerCommandQueue(BaseControllerTestCase):
    """Tests for QUEUE command processing."""

    def setUp(self):
        super().setUp()
        self._make_controller_started()

    def test_queue_success_calls_lftp_queue(self):
        self._add_file_to_model("file", remote_size=5000)
        mock_cb = MagicMock(spec=Controller.Command.ICallback)
        self._queue_and_process_command(
            Controller.Command.Action.QUEUE, "file", [mock_cb]
        )
        self.mock_lftp_manager.queue.assert_called_once_with("file", False, ANY)
        mock_cb.on_success.assert_called_once()
        # lftp's target is the release's own staging folder, named by its record id
        target = self.mock_lftp_manager.queue.call_args.args[2]
        record_id = self.persist.ownership_id("file")
        self.assertIsNotNone(record_id)
        self.assertTrue(
            target.endswith(os.path.join(".seedsyncarr-transferring", record_id)), target)

    def test_queue_directory_calls_lftp_with_is_dir_true(self):
        self._add_file_to_model("dir", is_dir=True, remote_size=5000)
        self._queue_and_process_command(
            Controller.Command.Action.QUEUE, "dir"
        )
        self.mock_lftp_manager.queue.assert_called_once_with("dir", True, ANY)

    def test_queue_no_remote_size_returns_404(self):
        self._add_file_to_model("file", remote_size=None)
        mock_cb = MagicMock(spec=Controller.Command.ICallback)
        self._queue_and_process_command(
            Controller.Command.Action.QUEUE, "file", [mock_cb]
        )
        mock_cb.on_failure.assert_called_once()
        args = mock_cb.on_failure.call_args
        self.assertIn("does not exist remotely", args[0][0])
        self.assertEqual(404, args[0][1])

    def test_queue_lftp_error_returns_500(self):
        self._add_file_to_model("file", remote_size=5000)
        self.mock_lftp_manager.queue.side_effect = LftpError("connection failed")
        mock_cb = MagicMock(spec=Controller.Command.ICallback)
        self._queue_and_process_command(
            Controller.Command.Action.QUEUE, "file", [mock_cb]
        )
        mock_cb.on_failure.assert_called_once()
        args = mock_cb.on_failure.call_args
        self.assertEqual(500, args[0][1])

    def test_queue_removes_from_stopped_files(self):
        self.persist.stopped_file_names.add("file")
        self._add_file_to_model("file", remote_size=5000)
        self._queue_and_process_command(
            Controller.Command.Action.QUEUE, "file"
        )
        self.assertNotIn("file", self.persist.stopped_file_names)


class TestControllerCommandStop(BaseControllerTestCase):
    """Tests for STOP command processing."""

    def setUp(self):
        super().setUp()
        self._make_controller_started()

    def test_stop_downloading_file_succeeds(self):
        self._add_file_to_model(
            "file", state=ModelFile.State.DOWNLOADING, remote_size=5000
        )
        mock_cb = MagicMock(spec=Controller.Command.ICallback)
        self._queue_and_process_command(
            Controller.Command.Action.STOP, "file", [mock_cb]
        )
        self.mock_lftp_manager.kill.assert_called_once_with("file")
        mock_cb.on_success.assert_called_once()

    def test_stop_queued_file_succeeds(self):
        self._add_file_to_model(
            "file", state=ModelFile.State.QUEUED, remote_size=5000
        )
        mock_cb = MagicMock(spec=Controller.Command.ICallback)
        self._queue_and_process_command(
            Controller.Command.Action.STOP, "file", [mock_cb]
        )
        mock_cb.on_success.assert_called_once()

    def test_stop_default_state_returns_409(self):
        self._add_file_to_model(
            "file", state=ModelFile.State.DEFAULT, remote_size=5000
        )
        mock_cb = MagicMock(spec=Controller.Command.ICallback)
        self._queue_and_process_command(
            Controller.Command.Action.STOP, "file", [mock_cb]
        )
        mock_cb.on_failure.assert_called_once()
        args = mock_cb.on_failure.call_args
        self.assertIn("not Queued or Downloading", args[0][0])
        self.assertEqual(409, args[0][1])

    def test_stop_lftp_error_returns_500(self):
        self._add_file_to_model(
            "file", state=ModelFile.State.DOWNLOADING, remote_size=5000
        )
        self.mock_lftp_manager.kill.side_effect = LftpError("error")
        mock_cb = MagicMock(spec=Controller.Command.ICallback)
        self._queue_and_process_command(
            Controller.Command.Action.STOP, "file", [mock_cb]
        )
        mock_cb.on_failure.assert_called_once()
        args = mock_cb.on_failure.call_args
        self.assertEqual(500, args[0][1])

    def test_stop_lftp_parser_error_returns_500(self):
        self._add_file_to_model(
            "file", state=ModelFile.State.DOWNLOADING, remote_size=5000
        )
        self.mock_lftp_manager.kill.side_effect = LftpJobStatusParserError("parse error")
        mock_cb = MagicMock(spec=Controller.Command.ICallback)
        self._queue_and_process_command(
            Controller.Command.Action.STOP, "file", [mock_cb]
        )
        mock_cb.on_failure.assert_called_once()
        args = mock_cb.on_failure.call_args
        self.assertEqual(500, args[0][1])

    def test_stop_adds_to_stopped_files(self):
        self._add_file_to_model(
            "file", state=ModelFile.State.DOWNLOADING, remote_size=5000
        )
        self._queue_and_process_command(
            Controller.Command.Action.STOP, "file"
        )
        self.assertIn("file", self.persist.stopped_file_names)


class TestControllerCommandExtract(BaseControllerTestCase):
    """Tests for EXTRACT command processing."""

    def setUp(self):
        super().setUp()
        self._make_controller_started()

    def test_extract_downloaded_file_succeeds(self):
        self._add_file_to_model(
            "file", state=ModelFile.State.DOWNLOADED, local_size=5000, remote_size=5000
        )
        mock_cb = MagicMock(spec=Controller.Command.ICallback)
        self._queue_and_process_command(
            Controller.Command.Action.EXTRACT, "file", [mock_cb]
        )
        self.mock_file_op_manager.extract.assert_called_once()
        mock_cb.on_success.assert_called_once()

    def test_extract_default_state_with_local_succeeds(self):
        self._add_file_to_model(
            "file", state=ModelFile.State.DEFAULT, local_size=5000, remote_size=5000
        )
        mock_cb = MagicMock(spec=Controller.Command.ICallback)
        self._queue_and_process_command(
            Controller.Command.Action.EXTRACT, "file", [mock_cb]
        )
        mock_cb.on_success.assert_called_once()

    def test_extract_extracted_state_succeeds(self):
        self._add_file_to_model(
            "file", state=ModelFile.State.EXTRACTED, local_size=5000, remote_size=5000
        )
        mock_cb = MagicMock(spec=Controller.Command.ICallback)
        self._queue_and_process_command(
            Controller.Command.Action.EXTRACT, "file", [mock_cb]
        )
        mock_cb.on_success.assert_called_once()

    def test_extract_downloading_state_returns_409(self):
        self._add_file_to_model(
            "file", state=ModelFile.State.DOWNLOADING, remote_size=5000, local_size=1000
        )
        mock_cb = MagicMock(spec=Controller.Command.ICallback)
        self._queue_and_process_command(
            Controller.Command.Action.EXTRACT, "file", [mock_cb]
        )
        mock_cb.on_failure.assert_called_once()
        args = mock_cb.on_failure.call_args
        self.assertEqual(409, args[0][1])

    def test_extract_no_local_size_returns_404(self):
        self._add_file_to_model(
            "file", state=ModelFile.State.DOWNLOADED, remote_size=5000, local_size=None
        )
        mock_cb = MagicMock(spec=Controller.Command.ICallback)
        self._queue_and_process_command(
            Controller.Command.Action.EXTRACT, "file", [mock_cb]
        )
        mock_cb.on_failure.assert_called_once()
        args = mock_cb.on_failure.call_args
        self.assertIn("does not exist locally", args[0][0])
        self.assertEqual(404, args[0][1])


class TestControllerCommandDelete(BaseControllerTestCase):
    """Tests for DELETE_LOCAL and DELETE_REMOTE command processing."""

    def setUp(self):
        super().setUp()
        self._make_controller_started()

    def test_delete_local_downloaded_succeeds(self):
        self._add_file_to_model(
            "file", state=ModelFile.State.DOWNLOADED, local_size=5000, remote_size=5000
        )
        mock_cb = MagicMock(spec=Controller.Command.ICallback)
        self._queue_and_process_command(
            Controller.Command.Action.DELETE_LOCAL, "file", [mock_cb]
        )
        self.mock_file_op_manager.delete_local.assert_called_once()
        mock_cb.on_success.assert_called_once()

    def test_delete_local_downloading_returns_409(self):
        self._add_file_to_model(
            "file", state=ModelFile.State.DOWNLOADING, remote_size=5000, local_size=1000
        )
        mock_cb = MagicMock(spec=Controller.Command.ICallback)
        self._queue_and_process_command(
            Controller.Command.Action.DELETE_LOCAL, "file", [mock_cb]
        )
        mock_cb.on_failure.assert_called_once()
        args = mock_cb.on_failure.call_args
        self.assertEqual(409, args[0][1])

    def test_delete_local_no_local_returns_404(self):
        self._add_file_to_model(
            "file", state=ModelFile.State.DEFAULT, remote_size=5000, local_size=None
        )
        mock_cb = MagicMock(spec=Controller.Command.ICallback)
        self._queue_and_process_command(
            Controller.Command.Action.DELETE_LOCAL, "file", [mock_cb]
        )
        mock_cb.on_failure.assert_called_once()
        args = mock_cb.on_failure.call_args
        self.assertEqual(404, args[0][1])

    def test_delete_local_adds_to_stopped(self):
        self._add_file_to_model(
            "file", state=ModelFile.State.DOWNLOADED, local_size=5000, remote_size=5000
        )
        self._queue_and_process_command(
            Controller.Command.Action.DELETE_LOCAL, "file"
        )
        self.assertIn("file", self.persist.stopped_file_names)

    def test_delete_remote_default_succeeds(self):
        self._add_file_to_model(
            "file", state=ModelFile.State.DEFAULT, remote_size=5000
        )
        mock_cb = MagicMock(spec=Controller.Command.ICallback)
        self._queue_and_process_command(
            Controller.Command.Action.DELETE_REMOTE, "file", [mock_cb]
        )
        self.mock_file_op_manager.delete_remote.assert_called_once()
        mock_cb.on_success.assert_called_once()

    def test_delete_remote_deleted_state_succeeds(self):
        self._add_file_to_model(
            "file", state=ModelFile.State.DELETED, remote_size=5000
        )
        mock_cb = MagicMock(spec=Controller.Command.ICallback)
        self._queue_and_process_command(
            Controller.Command.Action.DELETE_REMOTE, "file", [mock_cb]
        )
        mock_cb.on_success.assert_called_once()

    def test_delete_remote_downloading_returns_409(self):
        self._add_file_to_model(
            "file", state=ModelFile.State.DOWNLOADING, remote_size=5000, local_size=1000
        )
        mock_cb = MagicMock(spec=Controller.Command.ICallback)
        self._queue_and_process_command(
            Controller.Command.Action.DELETE_REMOTE, "file", [mock_cb]
        )
        mock_cb.on_failure.assert_called_once()
        args = mock_cb.on_failure.call_args
        self.assertEqual(409, args[0][1])

    def test_delete_remote_no_remote_returns_404(self):
        self._add_file_to_model(
            "file", state=ModelFile.State.DEFAULT, remote_size=None, local_size=5000
        )
        mock_cb = MagicMock(spec=Controller.Command.ICallback)
        self._queue_and_process_command(
            Controller.Command.Action.DELETE_REMOTE, "file", [mock_cb]
        )
        mock_cb.on_failure.assert_called_once()
        args = mock_cb.on_failure.call_args
        self.assertEqual(404, args[0][1])


class TestControllerCommandCommon(BaseControllerTestCase):
    """Tests for common command processing paths."""

    def setUp(self):
        super().setUp()
        self._make_controller_started()

    def test_command_file_not_found_returns_404(self):
        mock_cb = MagicMock(spec=Controller.Command.ICallback)
        self._queue_and_process_command(
            Controller.Command.Action.QUEUE, "nonexistent", [mock_cb]
        )
        mock_cb.on_failure.assert_called_once()
        args = mock_cb.on_failure.call_args
        self.assertIn("not found", args[0][0])
        self.assertEqual(404, args[0][1])

    def test_command_success_notifies_all_callbacks(self):
        self._add_file_to_model("file", remote_size=5000)
        mock_cb1 = MagicMock(spec=Controller.Command.ICallback)
        mock_cb2 = MagicMock(spec=Controller.Command.ICallback)
        mock_cb3 = MagicMock(spec=Controller.Command.ICallback)
        self._queue_and_process_command(
            Controller.Command.Action.QUEUE, "file", [mock_cb1, mock_cb2, mock_cb3]
        )
        mock_cb1.on_success.assert_called_once()
        mock_cb2.on_success.assert_called_once()
        mock_cb3.on_success.assert_called_once()

    def test_command_failure_notifies_all_callbacks(self):
        mock_cb1 = MagicMock(spec=Controller.Command.ICallback)
        mock_cb2 = MagicMock(spec=Controller.Command.ICallback)
        self._queue_and_process_command(
            Controller.Command.Action.QUEUE, "nonexistent", [mock_cb1, mock_cb2]
        )
        mock_cb1.on_failure.assert_called_once()
        mock_cb2.on_failure.assert_called_once()

    def test_command_no_callbacks_no_crash(self):
        self._add_file_to_model("file", remote_size=5000)
        # Should not raise even with no callbacks
        self._queue_and_process_command(
            Controller.Command.Action.QUEUE, "file"
        )

    def test_multiple_commands_in_single_process(self):
        self._add_file_to_model("file1", remote_size=5000)
        self._add_file_to_model("file2", remote_size=3000)
        mock_cb1 = MagicMock(spec=Controller.Command.ICallback)
        mock_cb2 = MagicMock(spec=Controller.Command.ICallback)
        cmd1 = Controller.Command(Controller.Command.Action.QUEUE, "file1")
        cmd1.add_callback(mock_cb1)
        cmd2 = Controller.Command(Controller.Command.Action.QUEUE, "file2")
        cmd2.add_callback(mock_cb2)
        self.controller.queue_command(cmd1)
        self.controller.queue_command(cmd2)
        self.controller.process()
        mock_cb1.on_success.assert_called_once()
        mock_cb2.on_success.assert_called_once()
        self.assertEqual(2, self.mock_lftp_manager.queue.call_count)


class TestControllerCollect(BaseControllerTestCase):
    """Tests for Controller._collect_* data collection methods."""

    def test_collect_scan_results_delegates_to_scan_manager(self):
        expected = (MagicMock(), MagicMock(), MagicMock())
        self.mock_scan_manager.pop_latest_results.return_value = expected
        result = self.controller._collect_scan_results()
        self.mock_scan_manager.pop_latest_results.assert_called_once()
        self.assertEqual(expected, result)

    def test_collect_lftp_status_delegates_to_lftp_manager(self):
        expected = [MagicMock()]
        self.mock_lftp_manager.status.return_value = expected
        result = self.controller._collect_lftp_status()
        self.mock_lftp_manager.status.assert_called_once()
        self.assertEqual(expected, result)

    def test_collect_extract_results_delegates_to_file_op_manager(self):
        mock_statuses = MagicMock()
        mock_completed = [MagicMock()]
        self.mock_file_op_manager.pop_extract_statuses.return_value = mock_statuses
        self.mock_file_op_manager.pop_completed_extractions.return_value = mock_completed
        statuses, completed = self.controller._collect_extract_results()
        self.mock_file_op_manager.pop_extract_statuses.assert_called_once()
        self.mock_file_op_manager.pop_completed_extractions.assert_called_once()
        self.assertEqual(mock_statuses, statuses)
        self.assertEqual(mock_completed, completed)


class TestControllerFeedModelBuilder(BaseControllerTestCase):
    """Tests for Controller._feed_model_builder()."""

    def test_remote_scan_sets_remote_files(self):
        remote_scan = MagicMock(failed=False)
        self.controller._feed_model_builder(
            remote_scan, None, None, None, None, []
        )
        self.mock_model_builder.set_remote_files.assert_called_once_with(remote_scan.files)

    def test_local_scan_sets_local_files(self):
        local_scan = MagicMock(failed=False)
        self.controller._feed_model_builder(
            None, local_scan, None, None, None, []
        )
        self.mock_model_builder.set_local_files.assert_called_once_with(local_scan.files)

    def test_active_scan_sets_active_files(self):
        active_scan = MagicMock(failed=False)
        self.controller._feed_model_builder(
            None, None, active_scan, None, None, []
        )
        self.mock_model_builder.set_active_files.assert_called_once_with(active_scan.files)

    def test_lftp_statuses_sets_lftp_statuses(self):
        lftp_statuses = [MagicMock()]
        self.controller._feed_model_builder(
            None, None, None, lftp_statuses, None, []
        )
        self.mock_model_builder.set_lftp_statuses.assert_called_once_with(lftp_statuses)

    def test_extract_statuses_sets_extract_statuses(self):
        extract_statuses = MagicMock()
        extract_statuses.statuses = [MagicMock()]
        self.controller._feed_model_builder(
            None, None, None, None, extract_statuses, []
        )
        self.mock_model_builder.set_extract_statuses.assert_called_once_with(
            extract_statuses.statuses
        )

    def test_extracted_results_adds_to_persist_and_sets_extracted_files(self):
        result = MagicMock()
        result.name = "extracted_file"
        # Reset mock since __init__ already called set_extracted_files once
        self.mock_model_builder.set_extracted_files.reset_mock()
        self.controller._feed_model_builder(
            None, None, None, None, None, [result]
        )
        self.assertIn("extracted_file", self.persist.extracted_file_names)
        self.mock_model_builder.set_extracted_files.assert_called_once_with(
            self.persist.extracted_file_names
        )

    def test_all_none_no_set_methods_called(self):
        # Reset mocks since __init__ already called set_extracted_files and set_downloaded_files
        self.mock_model_builder.set_extracted_files.reset_mock()
        self.mock_model_builder.set_downloaded_files.reset_mock()
        self.controller._feed_model_builder(
            None, None, None, None, None, []
        )
        self.mock_model_builder.set_remote_files.assert_not_called()
        self.mock_model_builder.set_local_files.assert_not_called()
        self.mock_model_builder.set_active_files.assert_not_called()
        self.mock_model_builder.set_lftp_statuses.assert_not_called()
        self.mock_model_builder.set_extract_statuses.assert_not_called()
        self.mock_model_builder.set_extracted_files.assert_not_called()

    def test_multiple_extracted_results(self):
        result1 = MagicMock()
        result1.name = "file_a"
        result2 = MagicMock()
        result2.name = "file_b"
        # Reset mock since __init__ already called set_extracted_files once
        self.mock_model_builder.set_extracted_files.reset_mock()
        self.controller._feed_model_builder(
            None, None, None, None, None, [result1, result2]
        )
        self.assertIn("file_a", self.persist.extracted_file_names)
        self.assertIn("file_b", self.persist.extracted_file_names)
        self.mock_model_builder.set_extracted_files.assert_called_once()


    def test_failed_remote_scan_does_not_set_remote_files(self):
        remote_scan = MagicMock(failed=True)
        self.controller._feed_model_builder(
            remote_scan, None, None, None, None, []
        )
        self.mock_model_builder.set_remote_files.assert_not_called()

    def test_failed_local_scan_does_not_set_local_files(self):
        local_scan = MagicMock(failed=True)
        self.controller._feed_model_builder(
            None, local_scan, None, None, None, []
        )
        self.mock_model_builder.set_local_files.assert_not_called()

    def test_failed_active_scan_does_not_set_active_files(self):
        active_scan = MagicMock(failed=True)
        self.controller._feed_model_builder(
            None, None, active_scan, None, None, []
        )
        self.mock_model_builder.set_active_files.assert_not_called()

    def test_feed_syncs_completion_holds(self):
        """IMP-02: the gate's current holds feed the builder every cycle."""
        self.mock_completion_gate.holds = {"X": "no_queue_entry"}
        self.controller._feed_model_builder(None, None, None, None, None, [])
        self.mock_model_builder.set_hold_reasons.assert_called_once_with({"X": "no_queue_entry"})

    def test_process_syncs_completion_holds_once_per_cycle(self):
        """IMP-02: one process() cycle syncs the hold reasons exactly once."""
        self._make_controller_started()
        self.mock_completion_gate.holds = {"X": "no_queue_entry"}
        self.controller.process()
        self.mock_model_builder.set_hold_reasons.assert_called_once_with({"X": "no_queue_entry"})


def _seed_pending_notice(controller, root_name, matched_name):
    """Insert a pending import notice for root_name under its current generation."""
    generation = controller._Controller__root_lifecycle_generation[root_name]
    controller._Controller__pending_child_notices[(root_name, matched_name)] = _PendingNotice(
        root_name, matched_name, "{}/{}".format(root_name, matched_name), generation, time.time()
    )
    return generation


def _pending_roots(controller):
    return {n.root_name for n in controller._Controller__pending_child_notices.values()}


class TestControllerNoTrackingBeforeCompletion(BaseControllerTestCase):
    """Regression tests: files must NOT be tracked as downloaded before completion.

    Incident 2026-07-23: a file that started DOWNLOADING (local_size > 0) was
    added to downloaded_file_names immediately. When the transfer was
    interrupted and the partial file disappeared, the file was marked DELETED
    on the next model build (name tracked + no local file) and auto-queue
    permanently skipped it via is_file_downloaded(). Only COMPLETED downloads
    may be tracked (Controller._detect_and_track_download).
    """

    def _apply_diff(self, diff):
        self.controller._apply_model_diff([diff])

    def test_added_downloading_with_local_size_not_tracked(self):
        f = ModelFile("file", False)
        f.state = ModelFile.State.DOWNLOADING
        f.local_size = 100
        self._apply_diff(ModelDiff(ModelDiff.Change.ADDED, None, f))
        self.assertNotIn("file", self.persist.downloaded_file_names)

    def test_updated_default_to_downloading_with_content_not_tracked(self):
        old_f = ModelFile("file", False)
        old_f.state = ModelFile.State.DEFAULT
        new_f = ModelFile("file", False)
        new_f.state = ModelFile.State.DOWNLOADING
        new_f.local_size = 500
        # File must exist in model for the UPDATED diff to apply
        self._apply_diff(ModelDiff(ModelDiff.Change.ADDED, None, old_f))
        self._apply_diff(ModelDiff(ModelDiff.Change.UPDATED, old_f, new_f))
        self.assertNotIn("file", self.persist.downloaded_file_names)

    def test_interrupted_download_with_partial_gone_is_requeueable(self):
        """The incident scenario end-to-end at the tracking layer:
        DOWNLOADING (partial content) -> interrupted -> partial gone ->
        file must NOT be in downloaded_file_names, so auto-queue's
        is_file_downloaded() returns False and the file can re-queue.
        """
        f1 = ModelFile("file", False)
        f1.state = ModelFile.State.DOWNLOADING
        f1.remote_size = 1000
        f1.local_size = 400
        self._apply_diff(ModelDiff(ModelDiff.Change.ADDED, None, f1))

        # Interrupted: partial file disappears, file returns to DEFAULT
        f2 = ModelFile("file", False)
        f2.state = ModelFile.State.DEFAULT
        f2.remote_size = 1000
        self._apply_diff(ModelDiff(ModelDiff.Change.UPDATED, f1, f2))

        self.assertNotIn("file", self.persist.downloaded_file_names)
        self.assertFalse(self.controller.is_file_downloaded("file"))

    def test_completed_download_is_still_tracked(self):
        """The original purpose is preserved: a COMPLETED download that is
        later moved/deleted by external tools must not re-download."""
        f1 = ModelFile("file", False)
        f1.state = ModelFile.State.DOWNLOADING
        f1.remote_size = 1000
        f1.local_size = 400
        self._apply_diff(ModelDiff(ModelDiff.Change.ADDED, None, f1))

        f2 = ModelFile("file", False)
        f2.state = ModelFile.State.DOWNLOADED
        f2.remote_size = 1000
        f2.local_size = 1000
        self._apply_diff(ModelDiff(ModelDiff.Change.UPDATED, f1, f2))

        self.assertIn("file", self.persist.downloaded_file_names)
        self.assertTrue(self.controller.is_file_downloaded("file"))


class TestControllerLifecycleReset(BaseControllerTestCase):
    """Tests for ModelPipeline._prune_downloaded_files lifecycle detection.

    Incident 2026-07-23: Radarr re-grabbed a release it had already imported
    months earlier. The stale downloaded/imported persist entries (keyed by
    bare file name) marked the re-appearing remote file DELETED and auto-queue
    skipped it forever. A file that re-appears remotely after sustained absence
    (> 24h) is a new lifecycle and its stale tracking must be cleared.
    """

    OLD = 25 * 3600  # absence older than the 24h threshold
    RECENT = 60      # absence within the threshold (e.g. scan flap)

    def setUp(self):
        super().setUp()
        self.pipeline = self.controller._Controller__model_pipeline
        self.ok_scan = MagicMock(failed=False)

    def _absent_for(self, seconds):
        return time.time() - seconds

    def test_regrab_after_long_absence_clears_tracking(self):
        self.persist.downloaded_file_names.add("file")
        self.persist.imported_file_names.add("file")
        self.persist.add_imported_child("file", "file")
        self.persist.absent_since["file"] = self._absent_for(self.OLD)
        self._add_file_to_model("file", remote_size=1000)

        self.pipeline._prune_downloaded_files(self.ok_scan)

        self.assertNotIn("file", self.persist.downloaded_file_names)
        self.assertNotIn("file", self.persist.imported_file_names)
        self.assertNotIn("file", self.persist.imported_children)
        self.assertNotIn("file", self.persist.absent_since)
        self.assertFalse(self.controller.is_file_downloaded("file"))

    def test_regrab_after_long_absence_resets_proof_and_pending_notices(self):
        """A same-name re-grab must not inherit the previous lifecycle's
        completion proof or pending import notices."""
        self.persist.downloaded_file_names.add("file")
        self.persist.absent_since["file"] = self._absent_for(self.OLD)
        self._add_file_to_model("file", remote_size=1000)
        old_generation = _seed_pending_notice(self.controller, "file", "child.mkv")
        _seed_pending_notice(self.controller, "other", "child.mkv")

        self.pipeline._prune_downloaded_files(self.ok_scan)

        self.mock_completion_gate.invalidate.assert_called_once()
        name, cause = self.mock_completion_gate.invalidate.call_args[0]
        self.assertEqual("file", name)
        self.assertIn("lifecycle", cause)
        self.assertEqual({"other"}, _pending_roots(self.controller))
        self.assertEqual(old_generation + 1,
                         self.controller._Controller__root_lifecycle_generation["file"])

    def test_reappearance_within_threshold_does_not_reset_proof(self):
        self.persist.downloaded_file_names.add("file")
        self.persist.absent_since["file"] = self._absent_for(self.RECENT)
        self._add_file_to_model("file", remote_size=1000)
        _seed_pending_notice(self.controller, "file", "child.mkv")

        self.pipeline._prune_downloaded_files(self.ok_scan)

        self.mock_completion_gate.invalidate.assert_not_called()
        self.assertEqual({"file"}, _pending_roots(self.controller))

    def test_reappearance_within_threshold_keeps_tracking(self):
        # A transient empty remote scan (flap) must NOT clear tracking,
        # else still-seeding imported files would mass re-download
        self.persist.downloaded_file_names.add("file")
        self.persist.imported_file_names.add("file")
        self.persist.absent_since["file"] = self._absent_for(self.RECENT)
        self._add_file_to_model("file", remote_size=1000)

        self.pipeline._prune_downloaded_files(self.ok_scan)

        self.assertIn("file", self.persist.downloaded_file_names)
        self.assertIn("file", self.persist.imported_file_names)
        # Absence record cleared: the file is present again
        self.assertNotIn("file", self.persist.absent_since)

    def test_missing_file_starts_absence_clock(self):
        self.persist.downloaded_file_names.add("ghost")

        self.pipeline._prune_downloaded_files(self.ok_scan)

        self.assertIn("ghost", self.persist.absent_since)
        # Still tracked: absence alone must never clear (moved-by-Sonarr files
        # would re-download when the torrent is eventually removed remotely)
        self.assertIn("ghost", self.persist.downloaded_file_names)

    def test_absence_clock_not_restarted_on_later_cycles(self):
        self.persist.downloaded_file_names.add("ghost")
        original = self._absent_for(self.OLD)
        self.persist.absent_since["ghost"] = original

        self.pipeline._prune_downloaded_files(self.ok_scan)

        self.assertEqual(original, self.persist.absent_since["ghost"])

    def test_reappearance_local_only_does_not_clear(self):
        # Re-appearing with NO remote size (local-only) is not a re-grab
        self.persist.downloaded_file_names.add("file")
        self.persist.absent_since["file"] = self._absent_for(self.OLD)
        self._add_file_to_model("file", local_size=1000)

        self.pipeline._prune_downloaded_files(self.ok_scan)

        self.assertIn("file", self.persist.downloaded_file_names)
        self.assertNotIn("file", self.persist.absent_since)

    def test_failed_remote_scan_does_not_advance_absence(self):
        self.persist.downloaded_file_names.add("ghost")

        self.pipeline._prune_downloaded_files(MagicMock(failed=True))
        self.assertNotIn("ghost", self.persist.absent_since)

        self.pipeline._prune_downloaded_files(None)
        self.assertNotIn("ghost", self.persist.absent_since)

    def test_absence_records_pruned_for_untracked_names(self):
        # Entry left behind after eviction/clear of downloaded_file_names
        self.persist.absent_since["stale"] = self._absent_for(self.OLD)

        self.pipeline._prune_downloaded_files(self.ok_scan)

        self.assertNotIn("stale", self.persist.absent_since)


class TestControllerDetectAndTrackDownload(BaseControllerTestCase):
    """Tests for Controller._detect_and_track_download()."""

    def test_added_downloaded_tracked(self):
        f = ModelFile("file", False)
        f.state = ModelFile.State.DOWNLOADED
        diff = ModelDiff(ModelDiff.Change.ADDED, None, f)
        self.controller._detect_and_track_download(diff)
        self.assertIn("file", self.persist.downloaded_file_names)

    def test_updated_downloading_to_downloaded_tracked(self):
        old_f = ModelFile("file", False)
        old_f.state = ModelFile.State.DOWNLOADING
        new_f = ModelFile("file", False)
        new_f.state = ModelFile.State.DOWNLOADED
        diff = ModelDiff(ModelDiff.Change.UPDATED, old_f, new_f)
        self.controller._detect_and_track_download(diff)
        self.assertIn("file", self.persist.downloaded_file_names)

    def test_updated_downloaded_to_downloaded_not_retracked(self):
        old_f = ModelFile("file", False)
        old_f.state = ModelFile.State.DOWNLOADED
        new_f = ModelFile("file", False)
        new_f.state = ModelFile.State.DOWNLOADED
        diff = ModelDiff(ModelDiff.Change.UPDATED, old_f, new_f)
        self.mock_model_builder.set_downloaded_files.reset_mock()
        self.controller._detect_and_track_download(diff)
        # Should NOT track because old_file.state was already DOWNLOADED
        self.mock_model_builder.set_downloaded_files.assert_not_called()

    def test_added_queued_not_tracked(self):
        f = ModelFile("file", False)
        f.state = ModelFile.State.QUEUED
        diff = ModelDiff(ModelDiff.Change.ADDED, None, f)
        self.controller._detect_and_track_download(diff)
        self.assertNotIn("file", self.persist.downloaded_file_names)

    def test_removed_not_tracked(self):
        old_f = ModelFile("file", False)
        old_f.state = ModelFile.State.DOWNLOADED
        diff = ModelDiff(ModelDiff.Change.REMOVED, old_f, None)
        self.mock_model_builder.set_downloaded_files.reset_mock()
        self.controller._detect_and_track_download(diff)
        self.mock_model_builder.set_downloaded_files.assert_not_called()

    def test_updated_to_non_downloaded_not_tracked(self):
        old_f = ModelFile("file", False)
        old_f.state = ModelFile.State.DOWNLOADING
        new_f = ModelFile("file", False)
        new_f.state = ModelFile.State.QUEUED
        diff = ModelDiff(ModelDiff.Change.UPDATED, old_f, new_f)
        self.mock_model_builder.set_downloaded_files.reset_mock()
        self.controller._detect_and_track_download(diff)
        self.mock_model_builder.set_downloaded_files.assert_not_called()


class TestControllerPruneExtracted(BaseControllerTestCase):
    """Tests for Controller._prune_extracted_files()."""

    def test_file_in_persist_and_model_with_deleted_state_removed(self):
        self.persist.extracted_file_names.add("file")
        self._add_file_to_model("file", state=ModelFile.State.DELETED)
        self.controller._prune_extracted_files()
        self.assertNotIn("file", self.persist.extracted_file_names)

    def test_file_in_persist_and_model_with_downloaded_state_kept(self):
        self.persist.extracted_file_names.add("file")
        self._add_file_to_model("file", state=ModelFile.State.DOWNLOADED, local_size=100)
        self.controller._prune_extracted_files()
        self.assertIn("file", self.persist.extracted_file_names)

    def test_file_in_persist_but_not_in_model_kept(self):
        self.persist.extracted_file_names.add("missing_file")
        # Do NOT add file to model -- scans may not be available
        self.controller._prune_extracted_files()
        self.assertIn("missing_file", self.persist.extracted_file_names)

    def test_empty_persist_no_crash(self):
        # persist.extracted_file_names is empty by default
        self.controller._prune_extracted_files()  # should not raise


class TestControllerApplyModelDiff(BaseControllerTestCase):
    """Tests for Controller._apply_model_diff()."""

    def test_added_file_appears_in_model(self):
        f = ModelFile("new_file", False)
        f.remote_size = 1000
        diff = ModelDiff(ModelDiff.Change.ADDED, None, f)
        self.controller._apply_model_diff([diff])
        result = self.controller._Controller__model.get_file("new_file")
        self.assertEqual("new_file", result.name)

    def test_removed_file_gone_from_model(self):
        self._add_file_to_model("old_file", remote_size=1000)
        old_f = self.controller._Controller__model.get_file("old_file")
        diff = ModelDiff(ModelDiff.Change.REMOVED, old_f, None)
        self.controller._apply_model_diff([diff])
        self.assertNotIn("old_file", self.controller._Controller__model.get_file_names())

    def test_updated_file_updated_in_model(self):
        self._add_file_to_model("file", remote_size=1000)
        new_f = ModelFile("file", False)
        new_f.remote_size = 2000
        old_f = self.controller._Controller__model.get_file("file")
        diff = ModelDiff(ModelDiff.Change.UPDATED, old_f, new_f)
        self.controller._apply_model_diff([diff])
        result = self.controller._Controller__model.get_file("file")
        self.assertEqual(2000, result.remote_size)

    def test_mixed_diffs_correct_final_state(self):
        self._add_file_to_model("remove_me", remote_size=100)
        old_f = self.controller._Controller__model.get_file("remove_me")
        f_add_b = ModelFile("add_b", False)
        f_add_b.remote_size = 200
        f_add_c = ModelFile("add_c", False)
        f_add_c.remote_size = 300
        diffs = [
            ModelDiff(ModelDiff.Change.REMOVED, old_f, None),
            ModelDiff(ModelDiff.Change.ADDED, None, f_add_b),
            ModelDiff(ModelDiff.Change.ADDED, None, f_add_c),
        ]
        self.controller._apply_model_diff(diffs)
        file_names = self.controller._Controller__model.get_file_names()
        self.assertNotIn("remove_me", file_names)
        self.assertIn("add_b", file_names)
        self.assertIn("add_c", file_names)

    def test_empty_diff_no_crash(self):
        self.controller._apply_model_diff([])  # should not raise

    def test_added_downloaded_state_triggers_tracking(self):
        f = ModelFile("dl_file", False)
        f.state = ModelFile.State.DOWNLOADED
        diff = ModelDiff(ModelDiff.Change.ADDED, None, f)
        self.controller._apply_model_diff([diff])
        self.assertIn("dl_file", self.persist.downloaded_file_names)

    def test_removed_root_resets_proof_and_pending_notices(self):
        """A root leaving the model drops its completion proof and its
        pending import notices."""
        self._add_file_to_model("X", remote_size=1000)
        old_f = self.controller._Controller__model.get_file("X")
        old_generation = _seed_pending_notice(self.controller, "X", "child.mkv")

        self.controller._apply_model_diff([ModelDiff(ModelDiff.Change.REMOVED, old_f, None)])

        self.mock_completion_gate.invalidate.assert_called_once()
        name, cause = self.mock_completion_gate.invalidate.call_args[0]
        self.assertEqual("X", name)
        self.assertIn("removed", cause)
        self.assertEqual(set(), _pending_roots(self.controller))
        self.assertEqual(old_generation + 1,
                         self.controller._Controller__root_lifecycle_generation["X"])

    def test_added_and_updated_roots_do_not_reset(self):
        self._add_file_to_model("U", remote_size=1000)
        old_u = self.controller._Controller__model.get_file("U")
        new_u = ModelFile("U", False)
        new_u.remote_size = 2000
        new_a = ModelFile("A", False)
        new_a.remote_size = 10
        _seed_pending_notice(self.controller, "U", "child.mkv")
        _seed_pending_notice(self.controller, "A", "child.mkv")
        gens = dict(self.controller._Controller__root_lifecycle_generation)

        self.controller._apply_model_diff([
            ModelDiff(ModelDiff.Change.ADDED, None, new_a),
            ModelDiff(ModelDiff.Change.UPDATED, old_u, new_u),
        ])

        self.mock_completion_gate.invalidate.assert_not_called()
        self.assertEqual({"U", "A"}, _pending_roots(self.controller))
        self.assertEqual(gens, dict(self.controller._Controller__root_lifecycle_generation))


class TestRootLifecycleResetCallback(BaseControllerTestCase):
    """Controller._on_root_lifecycle_reset is the single reset entry point for
    the per-root caches that must not survive a new download lifecycle."""

    def test_callback_invalidates_proof_and_discards_notices(self):
        old_generation = _seed_pending_notice(self.controller, "X", "child.mkv")

        result = self.controller._on_root_lifecycle_reset("X", "why")

        self.assertIsNone(result)
        self.mock_completion_gate.invalidate.assert_called_once_with("X", "why")
        self.assertEqual(set(), _pending_roots(self.controller))
        self.assertEqual(old_generation + 1,
                         self.controller._Controller__root_lifecycle_generation["X"])

    def test_callback_does_not_take_model_lock(self):
        """Both pipeline call sites hold the model lock; re-taking it would deadlock."""
        lock = self.controller._Controller__model_lock
        with lock:
            worker = threading.Thread(
                target=self.controller._on_root_lifecycle_reset, args=("X", "under lock"), daemon=True
            )
            worker.start()
            worker.join(timeout=2)
            self.assertFalse(worker.is_alive(), "callback blocked on the model lock")
        self.mock_completion_gate.invalidate.assert_called_once_with("X", "under lock")


class TestModelPipelineWithoutLifecycleCallback(BaseControllerTestCase):
    """A pipeline built without on_lifecycle_reset or a gate never raises."""

    def _pipeline(self):
        model = Model()
        return model, ModelPipeline(
            context=self.mock_context,
            persist=self.persist,
            model=model,
            model_lock=threading.Lock(),
            model_builder=MagicMock(),
            scan_manager=MagicMock(),
            lftp_manager=MagicMock(),
            file_op_manager=MagicMock(),
            logger=MagicMock(),
        )

    def test_removed_diff_without_callback(self):
        model, pipeline = self._pipeline()
        f = ModelFile("X", False)
        f.remote_size = 1
        model.add_file(f)
        pipeline.apply_model_diff([ModelDiff(ModelDiff.Change.REMOVED, f, None)])
        self.assertNotIn("X", model.get_file_names())

    def test_new_lifecycle_without_callback(self):
        model, pipeline = self._pipeline()
        f = ModelFile("X", False)
        f.remote_size = 1
        model.add_file(f)
        self.persist.downloaded_file_names.add("X")
        self.persist.absent_since["X"] = time.time() - 25 * 3600
        pipeline._prune_downloaded_files(MagicMock(failed=False))
        self.assertNotIn("X", self.persist.downloaded_file_names)

    def test_feed_without_gate_does_not_sync_holds(self):
        _, pipeline = self._pipeline()
        pipeline.feed_model_builder(None, None, None, None, None, [])
        pipeline._model_builder.set_hold_reasons.assert_not_called()


class TestControllerActiveFileTracking(BaseControllerTestCase):
    """Tests for Controller._update_active_file_tracking()."""

    def test_running_lftp_statuses_updates_active_list(self):
        mock_status = MagicMock()
        mock_status.state = LftpJobStatus.State.RUNNING
        mock_status.name = "file_a"
        self.controller._update_active_file_tracking([mock_status], None)
        self.assertEqual(["file_a"],
                         self.controller._Controller__active_downloading_file_names)

    def test_queued_lftp_status_empty_list(self):
        mock_status = MagicMock()
        mock_status.state = LftpJobStatus.State.QUEUED
        mock_status.name = "file_a"
        self.controller._update_active_file_tracking([mock_status], None)
        self.assertEqual([],
                         self.controller._Controller__active_downloading_file_names)

    def test_none_lftp_statuses_preserves_existing_list(self):
        self.controller._Controller__active_downloading_file_names = ["existing"]
        self.controller._update_active_file_tracking(None, None)
        self.assertEqual(["existing"],
                         self.controller._Controller__active_downloading_file_names)

    def test_calls_scan_manager_update_active_files(self):
        mock_status = MagicMock()
        mock_status.state = LftpJobStatus.State.RUNNING
        mock_status.name = "file_a"
        self.mock_file_op_manager.get_active_extracting_file_names.return_value = ["extract_b"]
        self.controller._update_active_file_tracking([mock_status], None)
        self.mock_scan_manager.update_active_files.assert_called_once_with(
            ["file_a", "extract_b"]
        )


class TestControllerBuildAndApplyModel(BaseControllerTestCase):
    """Tests for Controller._build_and_apply_model()."""

    def test_no_changes_build_model_not_called(self):
        self.mock_model_builder.has_changes.return_value = False
        self.controller._build_and_apply_model(None)
        self.mock_model_builder.build_model.assert_not_called()

    def test_has_changes_build_model_called(self):
        self.mock_model_builder.has_changes.return_value = True
        new_model = Model()
        self.mock_model_builder.build_model.return_value = new_model
        self.controller._build_and_apply_model(None)
        self.mock_model_builder.build_model.assert_called_once()

    def test_has_changes_new_file_appears_in_controller_model(self):
        self.mock_model_builder.has_changes.return_value = True
        new_model = Model()
        f = ModelFile("brand_new", False)
        f.remote_size = 999
        new_model.add_file(f)
        self.mock_model_builder.build_model.return_value = new_model
        self.controller._build_and_apply_model(None)
        result = self.controller._Controller__model.get_file("brand_new")
        self.assertEqual("brand_new", result.name)

    def test_has_changes_empty_model_no_change(self):
        self.mock_model_builder.has_changes.return_value = True
        new_model = Model()
        self.mock_model_builder.build_model.return_value = new_model
        self.controller._build_and_apply_model(None)
        self.assertEqual(set(), self.controller._Controller__model.get_file_names())


class TestControllerUpdateStatus(BaseControllerTestCase):
    """Tests for Controller._update_controller_status()."""

    def test_remote_scan_updates_status(self):
        remote_scan = MagicMock()
        remote_scan.timestamp = 12345
        remote_scan.failed = False
        remote_scan.error_message = None
        # Phase 74-02: capacity fields default to None on the mock so the
        # capacity-write block is skipped (this test covers scan-time fields only).
        remote_scan.total_bytes = None
        remote_scan.used_bytes = None
        self.controller._update_controller_status(remote_scan, None)
        self.assertEqual(12345,
                         self.mock_context.status.controller.latest_remote_scan_time)
        self.assertEqual(False,
                         self.mock_context.status.controller.latest_remote_scan_failed)
        self.assertIsNone(
            self.mock_context.status.controller.latest_remote_scan_error)

    def test_local_scan_updates_status(self):
        local_scan = MagicMock()
        local_scan.timestamp = 67890
        # Phase 74-02: see above — skip capacity-write block in this test.
        local_scan.total_bytes = None
        local_scan.used_bytes = None
        self.controller._update_controller_status(None, local_scan)
        self.assertEqual(67890,
                         self.mock_context.status.controller.latest_local_scan_time)

    def test_both_none_no_crash(self):
        self.controller._update_controller_status(None, None)  # should not raise


class TestControllerPropagateExceptions(BaseControllerTestCase):
    """Tests for Controller.__propagate_exceptions and process()."""

    def setUp(self):
        super().setUp()
        self._make_controller_started()

    def test_process_calls_all_propagation_methods(self):
        self.controller.process()
        self.mock_lftp_manager.raise_pending_error.assert_called_once()
        self.mock_scan_manager.propagate_exceptions.assert_called_once()
        self.mock_mp_logger.propagate_exception.assert_called_once()
        self.mock_file_op_manager.propagate_exception.assert_called_once()

    def test_lftp_error_from_raise_pending_error_propagates(self):
        self.mock_lftp_manager.raise_pending_error.side_effect = LftpError("lftp broke")
        with self.assertRaises(LftpError):
            self.controller.process()

    def test_process_calls_cleanup_completed_processes(self):
        self.controller.process()
        self.mock_file_op_manager.cleanup_completed_processes.assert_called_once()


class TestControllerWebhookIntegration(BaseControllerTestCase):
    """Tests for Controller webhook integration."""

    def setUp(self):
        super().setUp()
        self._make_controller_started()

    def test_process_calls_webhook_manager(self):
        self.controller.process()
        self.assertTrue(self.mock_webhook_manager.process.called)

    def test_webhook_imports_added_to_persist(self):
        # Complete local copies: imports are only recorded for releases with
        # download evidence (see TestWebhookImportEvidenceGate).
        self._add_file_to_model("File.A", remote_size=5000, local_size=5000)
        self._add_file_to_model("File.B", remote_size=3000, local_size=3000)
        self.mock_webhook_manager.process.return_value = [("File.A", "File.A"), ("File.B", "File.B")]
        self.controller.process()
        self.assertIn("File.A", self.persist.imported_file_names)
        self.assertIn("File.B", self.persist.imported_file_names)

    def test_webhook_no_imports_when_empty(self):
        self.mock_webhook_manager.process.return_value = []
        self.controller.process()
        self.assertEqual(0, len(self.persist.imported_file_names))

    def test_webhook_name_lookup_includes_root_names(self):
        """Verify name_to_paths dict passed to webhook_manager includes root file names."""
        self._add_file_to_model("File.A", remote_size=5000)
        self._add_file_to_model("File.B", remote_size=3000)
        self.controller.process()
        call_args = self.mock_webhook_manager.process.call_args[0][0]
        self.assertIn("file.a", call_args)
        self.assertEqual({"File.A": "File.A"}, call_args["file.a"])
        self.assertIn("file.b", call_args)
        self.assertEqual({"File.B": "File.B"}, call_args["file.b"])

    def test_webhook_name_lookup_includes_child_names(self):
        """Verify name_to_paths dict includes child file paths mapped to root."""
        # Create a directory with children
        root_dir = ModelFile("ShowDir", True)
        root_dir.remote_size = 5000
        child1 = ModelFile("Episode.S01E01.mkv", False)
        child1.remote_size = 2000
        child2 = ModelFile("Episode.S01E02.mkv", False)
        child2.remote_size = 3000
        root_dir.add_child(child1)
        root_dir.add_child(child2)
        self.controller._Controller__model.add_file(root_dir)
        self.controller.process()
        call_args = self.mock_webhook_manager.process.call_args[0][0]
        # Root name should be in the lookup
        self.assertIn("showdir", call_args)
        self.assertEqual({"ShowDir": "ShowDir"}, call_args["showdir"])
        # Child names should map their full path back to root name
        self.assertIn("episode.s01e01.mkv", call_args)
        self.assertEqual({"ShowDir/Episode.S01E01.mkv": "ShowDir"}, call_args["episode.s01e01.mkv"])
        self.assertIn("episode.s01e02.mkv", call_args)
        self.assertEqual({"ShowDir/Episode.S01E02.mkv": "ShowDir"}, call_args["episode.s01e02.mkv"])

    def test_webhook_name_lookup_includes_nested_child_names(self):
        """Verify name_to_paths dict includes deeply nested child names."""
        root_dir = ModelFile("ShowDir", True)
        root_dir.remote_size = 5000
        sub_dir = ModelFile("Season 1", True)
        root_dir.add_child(sub_dir)
        child = ModelFile("Episode.S01E01.mkv", False)
        child.remote_size = 2000
        sub_dir.add_child(child)
        self.controller._Controller__model.add_file(root_dir)
        self.controller.process()
        call_args = self.mock_webhook_manager.process.call_args[0][0]
        self.assertIn("showdir", call_args)
        self.assertIn("season 1", call_args)
        self.assertEqual({"ShowDir/Season 1": "ShowDir"}, call_args["season 1"])
        self.assertIn("episode.s01e01.mkv", call_args)
        self.assertEqual({"ShowDir/Season 1/Episode.S01E01.mkv": "ShowDir"}, call_args["episode.s01e01.mkv"])


class TestControllerWebhookThreadSafety(BaseControllerTestCase):
    """Tests verifying model lock is acquired during webhook import processing."""

    def setUp(self):
        super().setUp()
        self._make_controller_started()

    def test_check_webhook_imports_acquires_model_lock_for_name_lookup(self):
        """Verify model lock is held when iterating model file names for name_to_paths."""
        lock_was_held = []
        original_get_file_names = self.controller._Controller__model.get_file_names

        def check_lock_on_get_file_names():
            lock_was_held.append(self.controller._Controller__model_lock.locked())
            return original_get_file_names()

        self.controller._Controller__model.get_file_names = check_lock_on_get_file_names
        self.controller.process()
        self.assertTrue(
            any(lock_was_held),
            "Model lock must be held during get_file_names in webhook import name lookup"
        )

    def test_check_webhook_imports_acquires_model_lock_for_model_mutation(self):
        """Verify model lock is held when calling update_file for import status."""
        lock_held_during_update = []
        # Add a file to the model so an import can be processed. Complete
        # local copy: the import evidence gate must accept it.
        f = ModelFile("test_file.mkv", False)
        f.remote_size = 1000
        f.local_size = 1000
        self.controller._Controller__model.add_file(f)
        # Webhook manager reports this file was imported
        self.mock_webhook_manager.process.return_value = [("test_file.mkv", "test_file.mkv")]
        # Intercept update_file to check lock state
        original_update_file = self.controller._Controller__model.update_file

        def check_lock_on_update(new_file):
            lock_held_during_update.append(self.controller._Controller__model_lock.locked())
            return original_update_file(new_file)

        self.controller._Controller__model.update_file = check_lock_on_update
        self.controller.process()
        self.assertTrue(
            len(lock_held_during_update) > 0,
            "update_file must be called during webhook import"
        )
        self.assertTrue(
            lock_held_during_update[0],
            "Model lock must be held during update_file in webhook import"
        )


class TestCommitDownloadedMembership(BaseControllerTestCase):
    """Tests for ModelPipeline._commit_downloaded_membership().

    Incident 2026-08-22: completed transfers repeatedly failed to reach
    downloaded_file_names because the only writer (_detect_and_track_download)
    is edge-triggered on an observed diff transition into DOWNLOADED. Restarts,
    duplicate lftp jobs, and deletes-before-observation all skip the edge.
    The commit must be level-triggered: any build where the file is complete
    commits it, and imported-but-untracked files whose local copy is gone are
    self-healed so the restart burst cannot re-queue them.
    """

    def setUp(self):
        super().setUp()
        self.pipeline = self.controller._Controller__model_pipeline

    def test_downloaded_state_is_committed(self):
        self._add_file_to_model(
            "file", state=ModelFile.State.DOWNLOADED, remote_size=1000, local_size=1000
        )
        self.pipeline._commit_downloaded_membership()
        self.assertIn("file", self.persist.downloaded_file_names)

    def test_extracted_state_is_committed(self):
        self._add_file_to_model(
            "file", state=ModelFile.State.EXTRACTED, remote_size=1000, local_size=1000
        )
        self.pipeline._commit_downloaded_membership()
        self.assertIn("file", self.persist.downloaded_file_names)

    def test_downloading_state_is_not_committed(self):
        # Preserves incident 2026-07-23 protection: partial downloads must
        # stay untracked so an interrupted transfer can re-queue.
        self._add_file_to_model(
            "file", state=ModelFile.State.DOWNLOADING, remote_size=1000, local_size=400
        )
        self.pipeline._commit_downloaded_membership()
        self.assertNotIn("file", self.persist.downloaded_file_names)

    def test_imported_file_with_local_absent_is_self_healed(self):
        # The 2026-08-22 loop cohort: imported by Sonarr, local copy deleted,
        # never committed to downloaded. Must be recorded as downloaded so it
        # is not re-queued at the next restart burst.
        self.persist.imported_file_names.add("file")
        self._add_file_to_model("file", state=ModelFile.State.DEFAULT, remote_size=1000)
        self.pipeline._commit_downloaded_membership()
        self.assertIn("file", self.persist.downloaded_file_names)

    def test_unimported_remote_only_file_is_not_self_healed(self):
        # A genuinely new remote release must remain queueable.
        self._add_file_to_model("file", state=ModelFile.State.DEFAULT, remote_size=1000)
        self.pipeline._commit_downloaded_membership()
        self.assertNotIn("file", self.persist.downloaded_file_names)

    def test_imported_local_only_file_is_not_self_healed(self):
        # iplayer analog: a local-only dir that a webhook marked imported has
        # no remote copy and was never downloaded by us; it must not enter
        # downloaded (which would arm auto-delete for it).
        self.persist.imported_file_names.add("iplayer")
        self._add_file_to_model("iplayer", is_dir=True, local_size=1000)
        self.pipeline._commit_downloaded_membership()
        self.assertNotIn("iplayer", self.persist.downloaded_file_names)

    def test_imported_file_with_local_present_is_committed(self):
        # Imported and still on disk but missed the transition edge (e.g.
        # restart mid-lifecycle): imported implies the transfer completed.
        self.persist.imported_file_names.add("file")
        self._add_file_to_model(
            "file", state=ModelFile.State.DEFAULT, remote_size=1000, local_size=1000
        )
        self.pipeline._commit_downloaded_membership()
        self.assertIn("file", self.persist.downloaded_file_names)

    def test_commit_updates_model_builder(self):
        # The builder must see the updated set so the file can be marked
        # DELETED (Skipped remote) on the next build.
        self._add_file_to_model(
            "file", state=ModelFile.State.DOWNLOADED, remote_size=1000, local_size=1000
        )
        self.mock_model_builder.set_downloaded_files.reset_mock()
        self.pipeline._commit_downloaded_membership()
        self.mock_model_builder.set_downloaded_files.assert_called_once_with(
            self.persist.downloaded_file_names
        )

    def test_no_change_does_not_update_model_builder(self):
        self.persist.downloaded_file_names.add("file")
        self._add_file_to_model(
            "file", state=ModelFile.State.DOWNLOADED, remote_size=1000, local_size=1000
        )
        self.mock_model_builder.set_downloaded_files.reset_mock()
        self.pipeline._commit_downloaded_membership()
        self.mock_model_builder.set_downloaded_files.assert_not_called()

    def test_build_and_apply_model_runs_commit_pass(self):
        # Wire-in: the commit pass must run as part of every model build.
        new_model = Model()
        f = ModelFile("file", False)
        f.state = ModelFile.State.DOWNLOADED
        f.remote_size = 1000
        f.local_size = 1000
        new_model.add_file(f)
        self.mock_model_builder.has_changes.return_value = True
        self.mock_model_builder.build_model.return_value = new_model
        self.controller._build_and_apply_model(None)
        self.assertIn("file", self.persist.downloaded_file_names)


class TestRestartBurstRegression(BaseControllerTestCase):
    """Regression for the 2026-08-22 restart burst.

    Reproduction (from production logs, 15:02:32): app restarts, remote scan
    lands, and AutoQueue mass-queues every release that is present remotely,
    absent locally, and missing from downloaded/stopped — including releases
    Sonarr had imported and auto-delete had removed. The persist showed these
    in 'imported' only, with absent_since empty.
    """

    def _make_auto_queue(self):
        from controller import AutoQueue, AutoQueuePersist
        aq_context = MagicMock()
        aq_context.logger = MagicMock()
        aq_context.config.autoqueue.enabled = True
        aq_context.config.autoqueue.patterns_only = False
        aq_context.config.autoqueue.auto_extract = False
        aq_context.config.autoqueue.remote_stability_seconds = 0
        aq_context.config.autoqueue.local_stability_seconds = 0
        aq_context.status.controller.latest_remote_scan_time = None
        aq_context.status.controller.latest_local_scan_time = None
        aq_context.status.controller.latest_successful_remote_scan_time = None
        aq_context.status.controller.latest_successful_local_scan_time = None
        return AutoQueue(aq_context, AutoQueuePersist(), self.controller)

    def _simulate_restart_build(self, model_files):
        """Simulate the first model build after a restart: the builder emits
        a fresh model and the pipeline applies it (firing file_added events)."""
        new_model = Model()
        for f in model_files:
            new_model.add_file(f)
        self.mock_model_builder.has_changes.return_value = True
        self.mock_model_builder.build_model.return_value = new_model
        self.controller._build_and_apply_model(None)

    def test_imported_but_untracked_deleted_file_is_not_requeued(self):
        # Persist state from the incident: imported only, downloaded empty,
        # absent_since empty. Remote copy present, local copy absent.
        self.persist.imported_file_names.add("file")
        self.assertEqual({}, self.persist.absent_since)

        auto_queue = self._make_auto_queue()
        f = ModelFile("file", False)
        f.remote_size = 1000
        self._simulate_restart_build([f])
        auto_queue.process()

        self.assertEqual(
            0, self.controller._Controller__command_queue.qsize(),
            "restart burst must not re-queue an imported-and-deleted release"
        )

    def test_new_remote_release_is_still_queued(self):
        # Control: a release we have never seen must still auto-queue.
        auto_queue = self._make_auto_queue()
        f = ModelFile("file", False)
        f.remote_size = 1000
        self._simulate_restart_build([f])
        auto_queue.process()

        self.assertEqual(1, self.controller._Controller__command_queue.qsize())


class TestControllerCommandQueueOrigin(BaseControllerTestCase):
    """Tests for QUEUE command origin: auto-queue commands re-check guards at
    execution time; only user commands clear tracking for a fresh lifecycle.

    Incident 2026-08-27: a user bulk Delete Local raced already-enqueued
    auto-queue commands; the QUEUE executed after the delete, erasing the
    stopped guard and re-downloading the release.
    """

    def setUp(self):
        super().setUp()
        self._make_controller_started()

    def _process_queue_command(self, origin):
        cmd = Controller.Command(
            Controller.Command.Action.QUEUE, "file", origin=origin
        )
        self.controller.queue_command(cmd)
        self.controller.process()
        return cmd

    def test_command_default_origin_is_user(self):
        cmd = Controller.Command(Controller.Command.Action.QUEUE, "file")
        self.assertEqual(Controller.Command.Origin.USER, cmd.origin)

    def test_auto_queue_skips_when_file_stopped_at_execution(self):
        self._add_file_to_model("file", remote_size=1000)
        self.persist.stopped_file_names.add("file")
        self._process_queue_command(Controller.Command.Origin.AUTO)
        self.mock_lftp_manager.queue.assert_not_called()
        self.assertIn("file", self.persist.stopped_file_names)

    def test_auto_queue_skips_when_file_downloaded_at_execution(self):
        self._add_file_to_model("file", remote_size=1000)
        self.persist.downloaded_file_names.add("file")
        self._process_queue_command(Controller.Command.Origin.AUTO)
        self.mock_lftp_manager.queue.assert_not_called()
        self.assertIn("file", self.persist.downloaded_file_names)

    def test_auto_queue_proceeds_when_unguarded(self):
        self._add_file_to_model("file", remote_size=1000)
        self._process_queue_command(Controller.Command.Origin.AUTO)
        self.mock_lftp_manager.queue.assert_called_once_with("file", False, ANY)

    def test_user_queue_clears_tracking_for_fresh_lifecycle(self):
        # A user explicitly queueing a file is a deliberate re-download: all
        # tracking that would suppress or misrepresent the new lifecycle is
        # cleared (stopped, downloaded, imported, per-child imports).
        self._add_file_to_model("file", remote_size=1000)
        self.persist.stopped_file_names.add("file")
        self.persist.downloaded_file_names.add("file")
        self.persist.imported_file_names.add("file")
        self.persist.add_imported_child("file", "child.mkv")
        self._process_queue_command(Controller.Command.Origin.USER)
        self.mock_lftp_manager.queue.assert_called_once_with("file", False, ANY)
        self.assertNotIn("file", self.persist.stopped_file_names)
        self.assertNotIn("file", self.persist.downloaded_file_names)
        self.assertNotIn("file", self.persist.imported_file_names)
        self.assertNotIn("file", self.persist.imported_children)


class TestControllerCommandDeleteRecordsDownloaded(BaseControllerTestCase):
    """DELETE_LOCAL must durably record the deletion so the release is never
    re-queued while its remote copy persists (incident 2026-08-27: deleted
    releases re-downloaded within the same minute)."""

    def setUp(self):
        super().setUp()
        self._make_controller_started()

    def test_delete_local_adds_to_downloaded(self):
        self._add_file_to_model(
            "file", state=ModelFile.State.DOWNLOADED, remote_size=1000, local_size=1000
        )
        self._queue_and_process_command(Controller.Command.Action.DELETE_LOCAL, "file")
        self.assertIn("file", self.persist.downloaded_file_names)

    def test_delete_remote_does_not_add_to_downloaded(self):
        self._add_file_to_model(
            "file", state=ModelFile.State.DOWNLOADED, remote_size=1000, local_size=1000
        )
        self._queue_and_process_command(Controller.Command.Action.DELETE_REMOTE, "file")
        self.assertNotIn("file", self.persist.downloaded_file_names)


class TestControllerCommandSubmittedUnobservedGuard(BaseControllerTestCase):
    """XFER-02 (codex pass-2 command-ordering finding): commands are handled
    against the ModelFile frozen at the last build, before the model is
    rebuilt, so a QUEUE accepted by lftp earlier in the same batch is invisible
    in file.state. The handlers must consult the LftpManager's set of
    submitted-but-unobserved names and refuse to act on them."""

    def setUp(self):
        super().setUp()
        self._make_controller_started()
        self.mock_lftp_manager.submitted_unobserved_file_names.return_value = ["file"]

    def test_extract_rejected_while_submitted_unobserved(self):
        self._add_file_to_model(
            "file", state=ModelFile.State.DEFAULT, local_size=5000, remote_size=5000
        )
        mock_cb = MagicMock(spec=Controller.Command.ICallback)
        self._queue_and_process_command(
            Controller.Command.Action.EXTRACT, "file", [mock_cb]
        )
        self.mock_file_op_manager.extract.assert_not_called()
        mock_cb.on_failure.assert_called_once()
        self.assertEqual(409, mock_cb.on_failure.call_args[0][1])

    def test_delete_local_rejected_while_submitted_unobserved(self):
        self._add_file_to_model(
            "file", state=ModelFile.State.DEFAULT, local_size=5000, remote_size=5000
        )
        mock_cb = MagicMock(spec=Controller.Command.ICallback)
        self._queue_and_process_command(
            Controller.Command.Action.DELETE_LOCAL, "file", [mock_cb]
        )
        self.mock_file_op_manager.delete_local.assert_not_called()
        mock_cb.on_failure.assert_called_once()
        self.assertEqual(409, mock_cb.on_failure.call_args[0][1])
        self.assertNotIn("file", self.persist.stopped_file_names)
        self.assertNotIn("file", self.persist.downloaded_file_names)

    def test_delete_remote_rejected_while_submitted_unobserved(self):
        self._add_file_to_model(
            "file", state=ModelFile.State.DEFAULT, local_size=5000, remote_size=5000
        )
        mock_cb = MagicMock(spec=Controller.Command.ICallback)
        self._queue_and_process_command(
            Controller.Command.Action.DELETE_REMOTE, "file", [mock_cb]
        )
        self.mock_file_op_manager.delete_remote.assert_not_called()
        mock_cb.on_failure.assert_called_once()
        self.assertEqual(409, mock_cb.on_failure.call_args[0][1])

    def test_queue_not_resubmitted_while_submitted_unobserved(self):
        self.persist.stopped_file_names.add("file")
        self._add_file_to_model(
            "file", state=ModelFile.State.DEFAULT, local_size=5000, remote_size=5000
        )
        mock_cb = MagicMock(spec=Controller.Command.ICallback)
        self._queue_and_process_command(
            Controller.Command.Action.QUEUE, "file", [mock_cb]
        )
        self.mock_lftp_manager.queue.assert_not_called()
        mock_cb.on_success.assert_called_once()
        mock_cb.on_failure.assert_not_called()
        self.assertNotIn("file", self.persist.stopped_file_names)


class TestQueueCompletionGate(BaseControllerTestCase):
    """
    IMP-02 execution-time gate (incident 2026-10-13, Obsession): every QUEUE
    re-checks the completion verdict inside the per-root reservation. AUTO
    skips quietly while held; USER gets 428 unless that one command carries
    release_unverified (D-08, never remembered). A proof authorizes exactly
    one transfer start, and no call site ever waits on an arr fetch.
    """

    NAME = "Obsession.2025.1080p.WEB.H264-CiNEPHiLES.mkv"
    SIZE = 55477377022

    def setUp(self):
        super().setUp()
        self._make_controller_started()
        self._add_file_to_model(self.NAME, remote_size=self.SIZE)

    def _queue(self, origin=None, release_unverified=None):
        kwargs = {}
        if origin is not None:
            kwargs["origin"] = origin
        if release_unverified is not None:
            kwargs["release_unverified"] = release_unverified
        cmd = Controller.Command(Controller.Command.Action.QUEUE, self.NAME, **kwargs)
        cb = MagicMock(spec=Controller.Command.ICallback)
        cmd.add_callback(cb)
        self.last_command = cmd
        self.controller.queue_command(cmd)
        started = time.monotonic()
        self.controller.process()
        elapsed = time.monotonic() - started
        return cb, elapsed

    def _processor_logger(self):
        return self.controller._Controller__command_processor.logger

    def _warnings_containing(self, text):
        return [c for c in self._processor_logger().warning.call_args_list if text in str(c)]

    def _assert_428(self, cb, label):
        cb.on_success.assert_not_called()
        cb.on_failure.assert_called_once()
        message, code = cb.on_failure.call_args[0][0], cb.on_failure.call_args[0][1]
        self.assertEqual(428, code)
        self.assertEqual("Completion could not be verified: {}".format(label), message)

    def _assert_428_not_read_yet(self, cb, arr):
        cb.on_success.assert_not_called()
        cb.on_failure.assert_called_once()
        message, code = cb.on_failure.call_args[0][0], cb.on_failure.call_args[0][1]
        self.assertEqual(428, code)
        self.assertEqual(
            "Completion not verified yet: Still checking {}'s queue. Try again in a moment.".format(arr),
            message)

    # ------------------------------------------------------- mocked verdicts

    def test_user_queue_unverified_returns_428(self):
        self.mock_completion_gate.verdict.return_value = Verdict.hold("still_downloading")
        cb, _ = self._queue()
        self._assert_428(cb, "Still downloading")
        self.mock_lftp_manager.queue.assert_not_called()
        self.mock_completion_gate.invalidate.assert_not_called()

    def test_user_queue_with_release_flag_submits_once_with_warning(self):
        self.mock_completion_gate.verdict.return_value = Verdict.hold("still_downloading")
        cb, _ = self._queue(release_unverified=True)
        cb.on_success.assert_called_once()
        self.mock_lftp_manager.queue.assert_called_once_with(self.NAME, False, ANY)
        self.assertEqual(1, len(self._warnings_containing("Manual release of unverified")))

    def test_release_approval_is_not_remembered(self):
        self.mock_completion_gate.verdict.return_value = Verdict.hold("still_downloading")
        cb, _ = self._queue(release_unverified=True)
        cb.on_success.assert_called_once()
        cb, _ = self._queue()
        self._assert_428(cb, "Still downloading")
        self.mock_lftp_manager.queue.assert_called_once()

    def test_release_flag_defaults_false_on_command(self):
        cmd = Controller.Command(Controller.Command.Action.QUEUE, self.NAME)
        self.assertIs(False, cmd.release_unverified)
        cmd = Controller.Command(Controller.Command.Action.QUEUE, self.NAME, release_unverified=True)
        self.assertIs(True, cmd.release_unverified)

    def test_auto_queue_unverified_is_quiet_skip(self):
        self.mock_completion_gate.verdict.return_value = Verdict.hold("still_downloading")
        cb, _ = self._queue(origin=Controller.Command.Origin.AUTO)
        cb.on_success.assert_called_once()
        cb.on_failure.assert_not_called()
        self.mock_lftp_manager.queue.assert_not_called()

    def test_auto_queue_ignores_release_flag(self):
        self.mock_completion_gate.verdict.return_value = Verdict.hold("still_downloading")
        cb, _ = self._queue(origin=Controller.Command.Origin.AUTO, release_unverified=True)
        cb.on_success.assert_called_once()
        self.mock_lftp_manager.queue.assert_not_called()

    def test_not_required_verdict_queues_without_flag(self):
        self.mock_completion_gate.verdict.return_value = Verdict.not_required()
        cb, _ = self._queue()
        cb.on_success.assert_called_once()
        self.mock_lftp_manager.queue.assert_called_once_with(self.NAME, False, ANY)

    def test_verdict_receives_name_and_remote_size(self):
        self._queue()
        self.mock_completion_gate.verdict.assert_called_once_with(self.NAME, self.SIZE)

    def test_proof_consumed_on_successful_submission(self):
        # USER
        cb, _ = self._queue()
        cb.on_success.assert_called_once()
        self.mock_lftp_manager.queue.assert_called_once()
        self.mock_completion_gate.invalidate.assert_called_once_with(self.NAME, "transfer submitted")
        # AUTO
        self.mock_lftp_manager.queue.reset_mock()
        self.mock_completion_gate.invalidate.reset_mock()
        cb, _ = self._queue(origin=Controller.Command.Origin.AUTO)
        cb.on_success.assert_called_once()
        self.mock_lftp_manager.queue.assert_called_once()
        self.mock_completion_gate.invalidate.assert_called_once_with(self.NAME, "transfer submitted")
        # lftp refuses: nothing was submitted, the proof stays
        self.mock_lftp_manager.queue.reset_mock()
        self.mock_completion_gate.invalidate.reset_mock()
        self.mock_lftp_manager.queue.side_effect = LftpError("connection failed")
        cb, _ = self._queue()
        self.assertEqual(500, cb.on_failure.call_args[0][1])
        self.mock_completion_gate.invalidate.assert_not_called()

    def test_proof_not_consumed_when_submission_skipped_as_unobserved(self):
        self.mock_lftp_manager.submitted_unobserved_file_names.return_value = {self.NAME}
        cb, _ = self._queue()
        cb.on_success.assert_called_once()
        self.mock_lftp_manager.queue.assert_not_called()
        self.mock_completion_gate.invalidate.assert_not_called()

    def test_gate_recheck_runs_inside_root_reservation(self):
        reservations = self.controller._Controller__root_reservations
        holders = []

        def verdict(name, remote_size):
            holders.append(reservations.holder_of(name))
            return Verdict.proven()

        self.mock_completion_gate.verdict.side_effect = verdict
        cb, _ = self._queue()
        cb.on_success.assert_called_once()
        self.assertEqual(["queue"], holders)
        self.mock_lftp_manager.queue.assert_called_once()
        self.assertIsNone(reservations.holder_of(self.NAME))

    # ----------------------------------------- real gate behind the patcher

    def _real_gate(self):
        self.fake_now = 0.0
        self.fake_client = FakeArrClient(targets=[
            ArrTarget("Sonarr", "sonarr", "http://sonarr", "k1"),
            ArrTarget("Radarr", "radarr", "http://radarr", "k2"),
        ])
        gate = CompletionGate(context=MagicMock(), client=self.fake_client, clock=lambda: self.fake_now)
        self.mock_completion_gate.verdict.side_effect = gate.verdict
        self.mock_completion_gate.invalidate.side_effect = gate.invalidate
        self.mock_completion_gate.label.side_effect = gate.label
        self.mock_completion_gate.pending_label.side_effect = lambda code: gate.pending_label(code)
        return gate

    def _done_record(self):
        return QueueRecord(self.NAME, "ABC", "completed", 0, True, None)

    def _assert_requeue_scenario(self, radarr_refresh_proves):
        gate = self._real_gate()
        self.fake_client.responses = {"sonarr": None, "radarr": [self._done_record()]}
        # Pre-warm exactly like an AutoQueue sweep: start, then apply.
        gate.evaluate({self.NAME: self.SIZE})
        gate.evaluate({self.NAME: self.SIZE})

        # (1) Radarr proves the release on its own while Sonarr is down (D-17).
        cb, _ = self._queue()
        cb.on_success.assert_called_once()
        self.assertEqual(1, self.mock_lftp_manager.queue.call_count)
        self.assertNotIn(self.NAME, gate._proofs, "submission consumes the proof")

        # (2) The transfer is interrupted (root DEFAULT again); Sonarr's backoff
        # has elapsed and Radarr's forced refresh is due.
        self.fake_now = 31.0

        # (3a) The verdict starts both fetches and answers at once with a
        # provisional hold: 428, never a wait on the controller thread. The
        # label names Radarr, whose pre-invalidation record is the evidence
        # waiting on its forced refresh.
        cb, elapsed = self._queue()
        self._assert_428_not_read_yet(cb, "Radarr")
        self.assertEqual({}, gate.holds, "the 3a hold is provisional")
        self.assertEqual(1, self.mock_lftp_manager.queue.call_count)
        self.assertLess(elapsed, 0.1)

        # (3b) The forced refreshes complete.
        self.fake_now = 32.0
        if not radarr_refresh_proves:
            self.fake_client.responses = {"sonarr": None, "radarr": None}
        cb, elapsed = self._queue()
        self.assertLess(elapsed, 0.1)
        return cb

    def test_requeue_after_submission_reproves_from_responding_arr_while_other_unavailable(self):
        cb = self._assert_requeue_scenario(radarr_refresh_proves=True)
        cb.on_failure.assert_not_called()
        cb.on_success.assert_called_once()
        self.assertEqual(2, self.mock_lftp_manager.queue.call_count)

    def test_requeue_after_submission_stays_held_when_nothing_fresh_proves(self):
        cb = self._assert_requeue_scenario(radarr_refresh_proves=False)
        self._assert_428(cb, "Sonarr unavailable")
        self.assertEqual(1, self.mock_lftp_manager.queue.call_count)

    def test_user_queue_returns_428_immediately_while_fetch_pending(self):
        gate = self._real_gate()
        self.fake_client.stalled = {"sonarr", "radarr"}

        cb, elapsed = self._queue()
        self._assert_428_not_read_yet(cb, "Sonarr")
        self.assertLess(elapsed, 0.1)
        self.mock_lftp_manager.queue.assert_not_called()
        self.assertEqual({}, gate.holds, "provisional holds are not registered")
        hold_lines = [c for c in gate.logger.info.call_args_list if "hold" in str(c)]
        self.assertEqual([], hold_lines)

        cb, elapsed = self._queue(origin=Controller.Command.Origin.AUTO)
        cb.on_success.assert_called_once()
        self.assertLess(elapsed, 0.1)
        self.mock_lftp_manager.queue.assert_not_called()

        # Confirmed manual release works while evidence is still pending.
        cb, elapsed = self._queue(release_unverified=True)
        cb.on_success.assert_called_once()
        self.assertLess(elapsed, 0.1)
        self.assertEqual(1, self.mock_lftp_manager.queue.call_count)
        self.assertEqual(1, len(self._warnings_containing("Manual release of unverified")))

        # The arrs answer; the sweep applies the results and the forced
        # post-submission refresh, then the next click succeeds.
        self.fake_client.stalled = set()
        self.fake_client.responses = {"sonarr": [], "radarr": [self._done_record()]}
        gate.evaluate({self.NAME: self.SIZE})
        gate.evaluate({self.NAME: self.SIZE})
        cb, elapsed = self._queue()
        cb.on_failure.assert_not_called()
        cb.on_success.assert_called_once()
        self.assertLess(elapsed, 0.1)
        self.assertEqual(2, self.mock_lftp_manager.queue.call_count)


    def test_manual_release_while_fetch_pending_logs_the_not_read_yet_label(self):
        self._real_gate()
        self.fake_client.stalled = {"sonarr", "radarr"}
        cb, _ = self._queue(release_unverified=True)
        cb.on_success.assert_called_once()
        self.mock_lftp_manager.queue.assert_called_once()
        warnings = self._warnings_containing("Manual release of unverified")
        self.assertEqual(1, len(warnings))
        self.assertIn("Still checking Sonarr's queue", str(warnings[0]))
        self.assertNotIn("Sonarr unavailable", str(warnings[0]))

    def test_auto_queue_skip_while_fetch_pending_logs_the_not_read_yet_label(self):
        self._real_gate()
        self.fake_client.stalled = {"sonarr", "radarr"}
        cb, _ = self._queue(origin=Controller.Command.Origin.AUTO)
        cb.on_success.assert_called_once()
        self.mock_lftp_manager.queue.assert_not_called()
        lines = [c for c in self._processor_logger().info.call_args_list
                 if "completion not verified (Still checking Sonarr's queue)" in str(c)]
        self.assertEqual(1, len(lines))

    def test_user_queue_refused_while_fetch_pending_carries_the_completion_pending_kind(self):
        self._real_gate()
        self.fake_client.stalled = {"sonarr", "radarr"}
        cb, _ = self._queue()
        self.assertEqual(428, cb.on_failure.call_args[0][1])
        self.assertEqual("completion_pending", self.last_command.refusal_kind)

        cb, _ = self._queue(origin=Controller.Command.Origin.AUTO)
        cb.on_success.assert_called_once()
        self.mock_lftp_manager.queue.assert_not_called()
        self.assertIsNone(self.last_command.refusal_kind)

        cb, _ = self._queue(release_unverified=True)
        cb.on_success.assert_called_once()
        self.mock_lftp_manager.queue.assert_called_once()
        self.assertIsNone(self.last_command.refusal_kind)

    def test_user_queue_refused_after_a_failed_fetch_carries_no_refusal_kind(self):
        gate = self._real_gate()
        self.fake_client.responses = {"sonarr": None, "radarr": None}
        gate.evaluate({self.NAME: self.SIZE})
        gate.evaluate({self.NAME: self.SIZE})
        cb, _ = self._queue()
        self._assert_428(cb, "Sonarr unavailable")
        self.assertIsNone(self.last_command.refusal_kind)


class TestResyncModelFiles(BaseControllerTestCase):
    """Controller.resync_model_files(discard_backlog) runs discard_backlog and
    takes the model snapshot inside one __model_lock acquisition (D-03)."""

    def test_resync_calls_discard_and_returns_current_files(self):
        self._add_file_to_model("a.txt")
        self._add_file_to_model("b.txt")
        discard = MagicMock()

        files = self.controller.resync_model_files(discard)

        discard.assert_called_once_with()
        self.assertEqual({"a.txt", "b.txt"}, {f.name for f in files})

    def test_discard_runs_while_model_lock_held(self):
        lock = self.controller._Controller__model_lock
        observed = {}

        def discard():
            observed["locked"] = lock.locked()

        self.controller.resync_model_files(discard)

        self.assertTrue(observed["locked"], "discard_backlog did not run while __model_lock was held")

    def test_resync_blocks_until_model_lock_released(self):
        lock = self.controller._Controller__model_lock
        result = {}

        with lock:
            self._add_file_to_model("under_lock.txt")
            worker = threading.Thread(
                target=lambda: result.update(files=self.controller.resync_model_files(lambda: None)),
                daemon=True,
            )
            worker.start()
            worker.join(timeout=0.3)
            self.assertTrue(worker.is_alive(), "resync_model_files did not block on the held lock")

        worker.join(timeout=2)
        self.assertFalse(worker.is_alive(), "resync_model_files did not finish after the lock was released")
        names = {f.name for f in result["files"]}
        self.assertIn("under_lock.txt", names)

    def test_resync_with_real_listener_discards_backlog_and_keeps_later_events(self):
        from web.handler.stream_model import WebResponseModelListener

        listener = WebResponseModelListener()
        self.controller.get_model_files_and_add_listener(listener)
        try:
            self._add_file_to_model("one.txt")
            self._add_file_to_model("two.txt")
            self._add_file_to_model("three.txt")
            self.assertEqual(3, listener.get_queue_size())

            files = self.controller.resync_model_files(listener.clear)

            self.assertEqual(0, listener.get_queue_size())
            self.assertEqual({"one.txt", "two.txt", "three.txt"}, {f.name for f in files})

            with self.controller._Controller__model_lock:
                self._add_file_to_model("late.txt")

            self.assertEqual(1, listener.get_queue_size())
            event = listener.get_next_event()
            self.assertEqual("late.txt", event.new_file.name)
        finally:
            self.controller.remove_model_listener(listener)

    def test_resync_does_not_change_listeners(self):
        model = self.controller._Controller__model
        with patch.object(model, "add_listener", wraps=model.add_listener) as add_spy, \
                patch.object(model, "remove_listener", wraps=model.remove_listener) as remove_spy:
            self.controller.resync_model_files(lambda: None)

            add_spy.assert_not_called()
            remove_spy.assert_not_called()

    def test_discard_exception_propagates_and_releases_lock(self):
        lock = self.controller._Controller__model_lock

        def discard():
            raise RuntimeError("boom")

        with self.assertRaises(RuntimeError):
            self.controller.resync_model_files(discard)

        self.assertFalse(lock.locked())
