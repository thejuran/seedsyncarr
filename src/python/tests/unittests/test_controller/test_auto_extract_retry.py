"""A refused automatic extraction is retried without filling the log (WR-03).

Problem: automatic extraction sent EXTRACT once, when an item became
DOWNLOADED, with no callback. The controller refuses that command with 409
while another operation holds the item (or its transfer is submitted and not
yet observed) and with 503 while too many extractions are pending, so a
refused command was never sent again and a rar-only release stayed
unextracted for good.

These tests run a refused automatic extraction through the real controller
command handling (real Controller, real CommandProcessor, real AutoQueue;
lftp, the file operation manager and the model builder are mocks) and count
the log lines of AutoQueue and the controller together, because the lines
that repeat on every retry are written by the controller, not by AutoQueue.
The file operation manager is a mock in that harness, so its own refusal line
is tested on a real manager in the second class of this module.
"""

import logging
import shutil
import tempfile
import unittest
from datetime import datetime
from unittest.mock import MagicMock, patch

from controller import AutoQueue, AutoQueuePersist, Controller, FileOperationManager
from controller.extract import ExtractCompletedResult
from model import ModelFile
from tests.unittests.test_controller import test_prune_ownership as _scenarios
from tests.unittests.test_controller.test_prune_ownership import BaseOwnershipScenarioTestCase

PACK_FILES = [("e1.mkv", 10, 10)]
EXTRACT = Controller.Command.Action.EXTRACT


class TestAutoExtractRetryOnControllerPath(BaseOwnershipScenarioTestCase):
    """A refused automatic extraction on the real command path."""

    # Borrowed through the module so pytest does not collect that class's
    # tests a second time from this module.
    _model_dir = staticmethod(_scenarios.TestOwnershipCompletionAndLifecycle._model_dir)
    _cycle = _scenarios.TestOwnershipCompletionAndLifecycle._cycle

    def setUp(self):
        super().setUp()
        autoqueue = self.mock_context.config.autoqueue
        autoqueue.enabled = True
        autoqueue.patterns_only = False
        autoqueue.auto_extract = True
        autoqueue.remote_stability_seconds = 0
        autoqueue.local_stability_seconds = 0
        status = self.mock_context.status.controller
        status.latest_remote_scan_time = None
        status.latest_local_scan_time = None
        status.latest_successful_remote_scan_time = None
        status.latest_successful_local_scan_time = None
        self._write("Pack/e1.mkv")

    # --- helpers -------------------------------------------------------------

    def _show_pack(self):
        pack = self._model_dir("Pack", PACK_FILES)
        pack.is_extractable = True
        self._cycle([pack])
        self.mock_model_builder.has_changes.return_value = False

    def _controller_command(self, quiet):
        command = Controller.Command(EXTRACT, "Pack")
        if quiet:
            command.quiet = True
        callback = MagicMock()
        command.add_callback(callback)
        self.controller.queue_command(command)
        self.controller.process()
        return callback

    def _log_calls(self, level):
        """First arguments of every `level` call on the context logger and all its children."""
        out = []
        for name, args, _ in self.mock_context.logger.mock_calls:
            if name.endswith("." + level) and args:
                out.append(str(args[0]))
        return out

    def _loud_pack_count(self):
        """INFO-or-higher lines of AutoQueue and the controller that mention Pack or a refusal."""
        lines = self._log_calls("info") + self._log_calls("warning") + self._log_calls("error")
        return len([m for m in lines if "Pack" in m or "Command failed" in m])

    def _spy_commands(self):
        spy = MagicMock(wraps=self.controller.queue_command)
        self.controller.queue_command = spy
        return spy

    @staticmethod
    def _extract_sent(spy):
        return [c.args[0] for c in spy.call_args_list if c.args[0].action == EXTRACT]

    def _start_auto_queue(self, mock_time):
        mock_time.monotonic.return_value = 1000.0
        auto_queue = AutoQueue(self.mock_context, AutoQueuePersist(), self.controller)
        self._show_pack()
        return auto_queue

    def _round(self, auto_queue, mock_time):
        auto_queue.process()
        self.controller.process()
        mock_time.monotonic.return_value += 400.0

    # --- controller only -----------------------------------------------------

    def test_extract_refused_quiet_command_logs_at_debug(self):
        self._show_pack()
        self.mock_lftp_manager.submitted_unobserved_file_names.return_value = ["Pack"]
        callback = self._controller_command(quiet=True)
        callback.on_failure.assert_called_once()
        self.assertEqual(409, callback.on_failure.call_args.args[1])
        self.assertEqual([], [m for m in self._log_calls("info") if "Received command" in m])
        self.assertEqual([], [m for m in self._log_calls("warning") if "Command failed" in m])
        self.assertEqual(1, len([m for m in self._log_calls("debug") if "Received command" in m]))
        self.assertEqual(1, len([m for m in self._log_calls("debug") if "Command failed" in m]))

    def test_extract_refused_plain_command_logs_as_before(self):
        self._show_pack()
        self.mock_lftp_manager.submitted_unobserved_file_names.return_value = ["Pack"]
        callback = self._controller_command(quiet=False)
        callback.on_failure.assert_called_once()
        self.assertEqual(409, callback.on_failure.call_args.args[1])
        self.assertEqual(1, len([m for m in self._log_calls("info") if "Received command" in m]))
        self.assertEqual(1, len([m for m in self._log_calls("warning") if "Command failed" in m]))

    def test_extract_refused_quiet_command_accepted_logs_receipt_at_debug(self):
        self._show_pack()
        callback = self._controller_command(quiet=True)
        callback.on_success.assert_called_once()
        callback.on_failure.assert_not_called()
        self.assertEqual([], [m for m in self._log_calls("info") if "Received command" in m])
        self.assertEqual(1, len([m for m in self._log_calls("debug") if "Received command" in m]))

    # --- end to end ------------------------------------------------------------

    def test_extract_refused_409_end_to_end_retried_without_log_growth(self):
        self.mock_lftp_manager.submitted_unobserved_file_names.return_value = ["Pack"]
        spy = self._spy_commands()
        with patch("controller.auto_queue.time", create=True) as mock_time:
            auto_queue = self._start_auto_queue(mock_time)
            counts = []
            for _ in range(6):
                self._round(auto_queue, mock_time)
                counts.append(self._loud_pack_count())
            self.assertGreaterEqual(len(self._extract_sent(spy)), 6)
            self.assertEqual(counts[1], counts[5], counts)
            self.mock_file_op_manager.extract.assert_not_called()

            # The refusal ends
            self.mock_lftp_manager.submitted_unobserved_file_names.return_value = []
            self._round(auto_queue, mock_time)
            self.mock_file_op_manager.extract.assert_called_once()
            self.assertEqual("Pack", self.mock_file_op_manager.extract.call_args.args[0].name)
            accepted = [m for m in self._log_calls("info") if "accepted" in m and "Pack" in m]
            self.assertEqual(1, len(accepted))

            sent = len(self._extract_sent(spy))
            self._round(auto_queue, mock_time)
            self._round(auto_queue, mock_time)
            self.assertEqual(sent, len(self._extract_sent(spy)))

    def test_extract_refused_503_end_to_end_retried_without_log_growth(self):
        self.mock_file_op_manager.extract.return_value = False
        spy = self._spy_commands()
        with patch("controller.auto_queue.time", create=True) as mock_time:
            auto_queue = self._start_auto_queue(mock_time)
            counts = []
            for _ in range(4):
                self._round(auto_queue, mock_time)
                counts.append(self._loud_pack_count())
            self.assertEqual(4, self.mock_file_op_manager.extract.call_count)
            for c in self.mock_file_op_manager.extract.call_args_list:
                self.assertEqual("Pack", c.args[0].name)
            self.assertEqual(counts[1], counts[3], counts)

            self.mock_file_op_manager.extract.return_value = True
            self._round(auto_queue, mock_time)
            self.assertEqual(5, self.mock_file_op_manager.extract.call_count)
            sent = len(self._extract_sent(spy))
            self._round(auto_queue, mock_time)
            self._round(auto_queue, mock_time)
            self.assertEqual(sent, len(self._extract_sent(spy)))
            self.assertEqual(5, self.mock_file_op_manager.extract.call_count)

    def test_extract_refused_never_when_held_back_request_is_accepted(self):
        # A request the manager holds back returns True: the command succeeded
        self.mock_file_op_manager.extract.return_value = True
        spy = self._spy_commands()
        with patch("controller.auto_queue.time", create=True) as mock_time:
            auto_queue = self._start_auto_queue(mock_time)
            for _ in range(3):
                self._round(auto_queue, mock_time)
        self.assertEqual(1, len(self._extract_sent(spy)))
        self.mock_file_op_manager.extract.assert_called_once()


class TestExtractRefusalLogOnRealManager(unittest.TestCase):
    """The file operation manager's own "already pending" line, on a real manager.

    The end-to-end tests above mock the manager, and the manager writes its
    own line before it returns False; an automatic extraction that stays
    refused is retried, so without a limit every retry would write it again.
    """

    def setUp(self):
        self.local = tempfile.mkdtemp(prefix="extract-refused-")
        self.addCleanup(shutil.rmtree, self.local, True)
        self.log = logging.getLogger("test_auto_extract_retry.manager")
        self.log.setLevel(logging.DEBUG)
        self.records = []
        records = self.records

        class _Collect(logging.Handler):
            def emit(self, record):
                records.append(record)

        handler = _Collect(level=logging.DEBUG)
        self.log.addHandler(handler)
        self.addCleanup(self.log.removeHandler, handler)

        patcher = patch("controller.file_operation_manager._MAX_OPEN_EXTRACTIONS", 2)
        patcher.start()
        self.addCleanup(patcher.stop)

        self.manager, self.mock_extract = self._manager()
        self.assertTrue(self.manager.extract(ModelFile("Fill.1", True)))
        self.assertTrue(self.manager.extract(ModelFile("Fill.2", True)))
        del self.records[:]

    # --- helpers -------------------------------------------------------------

    def _manager(self):
        context = MagicMock()
        context.logger = self.log
        context.config.lftp.local_path = self.local
        context.config.lftp.use_ssh_key = True
        context.config.controller.use_local_path_as_extract_path = True
        context.config.controller.extract_path = None
        with patch('controller.file_operation_manager.ExtractProcess') as mock_extract_class:
            mock_extract = MagicMock()
            mock_extract.pop_closed.return_value = []
            mock_extract_class.return_value = mock_extract
            manager = FileOperationManager(context, MagicMock(), MagicMock(), MagicMock())
        return manager, mock_extract

    def _close(self, name, seq):
        self.manager.mark_extraction_results_applied(
            [ExtractCompletedResult(datetime.now(), name, True, seq=seq)])

    def _refuse(self, name):
        self.assertFalse(self.manager.extract(ModelFile(name, True)))

    def _warnings(self):
        return [r.getMessage() for r in self.records if r.levelno == logging.WARNING]

    def _debugs(self):
        return [r.getMessage() for r in self.records if r.levelno == logging.DEBUG]

    def _remembered(self):
        return self.manager._FileOperationManager__extract_refusal_logged

    def _overflow_sequence(self):
        """Alpha and Bravo are remembered; Charlie starts an overflow episode; four rounds follow."""
        self._refuse("Alpha")
        self._refuse("Bravo")
        warnings = self._warnings()
        self.assertEqual(2, len(warnings))
        self.assertIn("'Alpha'", warnings[0])
        self.assertIn("'Bravo'", warnings[1])
        for w in warnings:
            self.assertIn("already pending", w)

        self._refuse("Charlie")
        warnings = self._warnings()
        self.assertEqual(3, len(warnings))
        self.assertIn("further items", warnings[2])
        self.assertIn("already pending", warnings[2])
        for name in ("Alpha", "Bravo", "Charlie", "Delta"):
            self.assertNotIn(name, warnings[2])

        for round_no in range(4):
            debugs_before = len(self._debugs())
            for name in ("Alpha", "Bravo", "Charlie", "Delta"):
                self._refuse(name)
            self.assertEqual(3, len(self._warnings()), "round {}".format(round_no + 1))
            self.assertEqual(debugs_before + 4, len(self._debugs()), "round {}".format(round_no + 1))

    # --- tests ---------------------------------------------------------------

    def test_extract_refused_same_item_warns_once(self):
        for _ in range(5):
            self._refuse("Pack")
        warnings = [m for m in self._warnings() if "Pack" in m and "already pending" in m]
        debugs = [m for m in self._debugs() if "Pack" in m and "already pending" in m]
        self.assertEqual(1, len(self._warnings()))
        self.assertEqual(1, len(warnings))
        self.assertEqual(4, len(debugs))

    def test_extract_refused_other_item_warns_on_its_own(self):
        self._refuse("Pack")
        self._refuse("Pack")
        self._refuse("Other")
        warnings = self._warnings()
        self.assertEqual(2, len(warnings))
        self.assertIn("'Pack'", warnings[0])
        self.assertIn("'Other'", warnings[1])

    def test_extract_refused_warns_again_after_acceptance(self):
        self._refuse("Pack")
        self._refuse("Pack")
        self.assertEqual(1, len(self._warnings()))
        self._close("Fill.1", 1)
        self.assertTrue(self.manager.extract(ModelFile("Pack", True)))
        self._refuse("Pack")
        warnings = self._warnings()
        self.assertEqual(2, len(warnings))
        self.assertIn("'Pack'", warnings[1])

    def test_extract_refused_manager_remembers_at_most_cap_items(self):
        self._overflow_sequence()
        self.assertLessEqual(len(self._remembered()), 2)

    def test_extract_refused_overflow_episode_ends_when_there_is_room(self):
        self._overflow_sequence()
        self._close("Fill.1", 1)
        self.assertTrue(self.manager.extract(ModelFile("Alpha", True)))
        self.assertNotIn("Alpha", self._remembered())

        self._refuse("Charlie")
        warnings = self._warnings()
        self.assertEqual(4, len(warnings))
        self.assertIn("'Charlie'", warnings[3])

        self._refuse("Delta")
        warnings = self._warnings()
        self.assertEqual(5, len(warnings))
        self.assertIn("further items", warnings[4])
        self.assertNotIn("Delta", warnings[4])

        for _ in range(3):
            self._refuse("Charlie")
            self._refuse("Delta")
        self.assertEqual(5, len(self._warnings()))

    def test_extract_refused_log_lines_have_no_raw_crlf(self):
        self._refuse("Bad\r\nFORGED")
        self._refuse("Bad\r\nFORGED")
        self.assertEqual(1, len(self._warnings()))
        self.assertGreaterEqual(len(self.records), 2)
        for record in self.records:
            self.assertNotIn("\r", record.getMessage())
            self.assertNotIn("\n", record.getMessage())
