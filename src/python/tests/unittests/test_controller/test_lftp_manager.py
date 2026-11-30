import threading
import unittest
from unittest.mock import MagicMock, patch

from common import Constants
from controller import LftpManager
from lftp import LftpError, LftpJobStatus, LftpJobStatusParserError


_STAGING = "/local/path/.seedsyncarr-transferring/0123456789abcdef0123456789abcdef"


class TestLftpManager(unittest.TestCase):
    """Unit tests for LftpManager."""

    def setUp(self):
        """Set up mocked context for tests."""
        self.mock_context = MagicMock()
        self.mock_context.logger = MagicMock()

        # Mock config attributes
        self.mock_context.config.lftp.remote_address = "remote.server.com"
        self.mock_context.config.lftp.remote_port = 22
        self.mock_context.config.lftp.remote_username = "user"
        self.mock_context.config.lftp.remote_password = "password"  # Test-only credential — not a real secret (mock, no real connection)
        self.mock_context.config.lftp.use_ssh_key = False
        self.mock_context.config.lftp.remote_path = "/remote/path"
        self.mock_context.config.lftp.local_path = "/local/path"
        self.mock_context.config.lftp.num_max_parallel_downloads = 2
        self.mock_context.config.lftp.num_max_parallel_files_per_download = 3
        self.mock_context.config.lftp.num_max_connections_per_root_file = 4
        self.mock_context.config.lftp.num_max_connections_per_dir_file = 2
        self.mock_context.config.lftp.num_max_total_connections = 8
        self.mock_context.config.lftp.use_temp_file = True
        self.mock_context.config.lftp.rate_limit = 0
        self.mock_context.config.general.verbose = False

    @patch('controller.lftp_manager.Lftp')
    def test_init_creates_lftp_with_correct_config(self, mock_lftp_class):
        """Test that __init__ creates Lftp with correct configuration."""
        mock_lftp = MagicMock()
        mock_lftp_class.return_value = mock_lftp

        manager = LftpManager(self.mock_context)  # noqa: F841

        # Verify Lftp was created with correct arguments
        mock_lftp_class.assert_called_once_with(
            address="remote.server.com",
            port=22,
            user="user",
            password="password"
        )

        # Verify configuration was applied
        self.assertEqual(mock_lftp.num_parallel_jobs, 2)
        self.assertEqual(mock_lftp.num_parallel_files, 3)
        self.assertEqual(mock_lftp.num_connections_per_root_file, 4)
        self.assertEqual(mock_lftp.num_connections_per_dir_file, 2)
        self.assertEqual(mock_lftp.num_max_total_connections, 8)
        self.assertTrue(mock_lftp.use_temp_file)

    @patch('controller.lftp_manager.Lftp')
    def test_init_uses_none_password_with_ssh_key(self, mock_lftp_class):
        """Test that SSH key mode uses None for password."""
        self.mock_context.config.lftp.use_ssh_key = True
        mock_lftp = MagicMock()
        mock_lftp_class.return_value = mock_lftp

        manager = LftpManager(self.mock_context)  # noqa: F841

        # Verify Lftp was created with password=None
        call_args = mock_lftp_class.call_args
        self.assertIsNone(call_args.kwargs['password'])

    @patch('controller.lftp_manager.Lftp')
    def test_init_applies_rate_limit_when_positive(self, mock_lftp_class):
        """Test that __init__ applies rate_limit to lftp when > 0."""
        self.mock_context.config.lftp.rate_limit = 500
        mock_lftp = MagicMock()
        mock_lftp_class.return_value = mock_lftp

        manager = LftpManager(self.mock_context)  # noqa: F841

        # rate_limit should have been set on the lftp instance
        self.assertEqual(mock_lftp.rate_limit, 500)

    @patch('controller.lftp_manager.Lftp')
    def test_init_skips_rate_limit_when_zero(self, mock_lftp_class):
        """Test that __init__ does not set rate_limit on lftp when 0 (unlimited)."""
        self.mock_context.config.lftp.rate_limit = 0
        mock_lftp = MagicMock()
        mock_lftp_class.return_value = mock_lftp

        manager = LftpManager(self.mock_context)  # noqa: F841

        # MagicMock auto-creates attributes on access as MagicMock objects (not 0).
        # Production code only assigns rate_limit when rate_limit > 0.
        # If rate_limit were assigned 0, this assertion would catch it.
        self.assertNotEqual(mock_lftp.rate_limit, 0)

    @patch('controller.lftp_manager.Lftp')
    def test_queue_passes_local_dir(self, mock_lftp_class):
        """queue() hands the per-job target folder through to Lftp.queue()."""
        mock_lftp = MagicMock()
        mock_lftp_class.return_value = mock_lftp

        manager = LftpManager(self.mock_context)
        manager.queue("a", True, "/x/y")

        mock_lftp.queue.assert_called_once_with("a", True, "/x/y")

    @patch('controller.lftp_manager.Lftp')
    def test_queue_without_local_dir_uses_configured_local_path(self, mock_lftp_class):
        """Without a target folder, queue() falls back to the configured
        downloads folder (temporary, until every caller passes a target)."""
        mock_lftp = MagicMock()
        mock_lftp_class.return_value = mock_lftp

        manager = LftpManager(self.mock_context)
        manager.queue("a", True)

        mock_lftp.queue.assert_called_once_with("a", True, "/local/path")

    @patch('controller.lftp_manager.Lftp')
    def test_queue_propagates_lftp_error(self, mock_lftp_class):
        """Test that queue() propagates LftpError."""
        mock_lftp = MagicMock()
        mock_lftp.queue.side_effect = LftpError("Queue failed")
        mock_lftp_class.return_value = mock_lftp

        manager = LftpManager(self.mock_context)

        with self.assertRaises(LftpError):
            manager.queue("test_file", is_dir=False, local_dir=_STAGING)

    @patch('controller.lftp_manager.Lftp')
    def test_queue_syncs_rate_limit_from_config(self, mock_lftp_class):
        """Test that queue() re-applies rate_limit when config changes at runtime."""
        mock_lftp = MagicMock()
        mock_lftp_class.return_value = mock_lftp

        manager = LftpManager(self.mock_context)

        # Simulate runtime config change via REST API
        self.mock_context.config.lftp.rate_limit = 100

        manager.queue("test_file", is_dir=False, local_dir=_STAGING)

        # rate_limit should have been applied to the lftp instance
        self.assertEqual(mock_lftp.rate_limit, 100)

    @patch('controller.lftp_manager.Lftp')
    def test_kill_delegates_to_lftp(self, mock_lftp_class):
        """Test that kill() delegates to Lftp.kill()."""
        mock_lftp = MagicMock()
        mock_lftp_class.return_value = mock_lftp

        manager = LftpManager(self.mock_context)
        manager.kill("test_file")

        mock_lftp.kill.assert_called_once_with("test_file")

    @patch('controller.lftp_manager.Lftp')
    def test_kill_propagates_lftp_error(self, mock_lftp_class):
        """Test that kill() propagates LftpError."""
        mock_lftp = MagicMock()
        mock_lftp.kill.side_effect = LftpError("Kill failed")
        mock_lftp_class.return_value = mock_lftp

        manager = LftpManager(self.mock_context)

        with self.assertRaises(LftpError):
            manager.kill("test_file")

    @patch('controller.lftp_manager.Lftp')
    def test_status_returns_lftp_status(self, mock_lftp_class):
        """Test that status() returns Lftp status."""
        mock_lftp = MagicMock()
        mock_status = [MagicMock(), MagicMock()]
        mock_lftp.status.return_value = mock_status
        mock_lftp_class.return_value = mock_lftp

        manager = LftpManager(self.mock_context)
        result = manager.status()

        self.assertEqual(result, mock_status)
        mock_lftp.status.assert_called_once()

    @patch('controller.lftp_manager.Lftp')
    def test_status_returns_none_on_lftp_error(self, mock_lftp_class):
        """Test that status() returns None on LftpError."""
        mock_lftp = MagicMock()
        mock_lftp.status.side_effect = LftpError("Status failed")
        mock_lftp_class.return_value = mock_lftp

        manager = LftpManager(self.mock_context)
        result = manager.status()

        self.assertIsNone(result)

    @patch('controller.lftp_manager.Lftp')
    def test_status_returns_none_on_parser_error(self, mock_lftp_class):
        """Test that status() returns None on LftpJobStatusParserError."""
        mock_lftp = MagicMock()
        mock_lftp.status.side_effect = LftpJobStatusParserError("Parse failed")
        mock_lftp_class.return_value = mock_lftp

        manager = LftpManager(self.mock_context)
        result = manager.status()

        self.assertIsNone(result)

    @patch('controller.lftp_manager.Lftp')
    def test_status_passes_none_through_unchanged(self, mock_lftp_class):
        """New-contract (XFER-02): an unavailable Lftp status (None) is passed
        through as None; no consumer converts unavailable into "no jobs"."""
        mock_lftp = MagicMock()
        mock_lftp.status.return_value = None
        mock_lftp_class.return_value = mock_lftp

        manager = LftpManager(self.mock_context)

        self.assertIsNone(manager.status())

    @patch('controller.lftp_manager.Lftp')
    def test_status_passes_empty_list_through_unchanged(self, mock_lftp_class):
        """New-contract (XFER-02): a genuinely empty Lftp status ([]) is passed
        through as [], never turned into unavailable (None)."""
        mock_lftp = MagicMock()
        mock_lftp.status.return_value = []
        mock_lftp_class.return_value = mock_lftp

        manager = LftpManager(self.mock_context)
        result = manager.status()

        self.assertIsNot(None, result)
        self.assertEqual([], result)

    @staticmethod
    def _other_job_status() -> LftpJobStatus:
        return LftpJobStatus(job_id=1,
                             job_type=LftpJobStatus.Type.PGET,
                             state=LftpJobStatus.State.RUNNING,
                             name="other.rar",
                             flags="")

    @patch('controller.lftp_manager.Lftp')
    def test_queue_records_submitted_unobserved_file(self, mock_lftp_class):
        """New-contract (XFER-02): a QUEUE that lftp accepted is recorded as
        submitted before first successful status (codex finding)."""
        mock_lftp = MagicMock()
        mock_lftp_class.return_value = mock_lftp

        manager = LftpManager(self.mock_context)
        manager.queue("a.rar", False, _STAGING)
        self.assertEqual(["a.rar"], manager.submitted_unobserved_file_names())

        manager.queue("b.rar", False, _STAGING)
        self.assertEqual(["a.rar", "b.rar"], sorted(manager.submitted_unobserved_file_names()))

    @patch('controller.lftp_manager.Lftp')
    def test_queue_failure_does_not_record_submission(self, mock_lftp_class):
        """New-contract (XFER-02): a QUEUE that lftp rejected was never
        submitted, so it is not tracked."""
        mock_lftp = MagicMock()
        mock_lftp.queue.side_effect = LftpError("boom")
        mock_lftp_class.return_value = mock_lftp

        manager = LftpManager(self.mock_context)
        with self.assertRaises(LftpError):
            manager.queue("a.rar", False, _STAGING)
        self.assertEqual([], manager.submitted_unobserved_file_names())

    @patch('controller.lftp_manager.Lftp')
    def test_successful_status_clears_submitted_set(self, mock_lftp_class):
        """New-contract (XFER-02): any successful status reconciles the
        submitted set, even one that does not list the submitted job."""
        mock_lftp = MagicMock()
        mock_lftp.status.return_value = [self._other_job_status()]
        mock_lftp_class.return_value = mock_lftp

        manager = LftpManager(self.mock_context)
        manager.queue("a.rar", False, _STAGING)
        manager.status()
        self.assertEqual([], manager.submitted_unobserved_file_names())

    @patch('controller.lftp_manager.Lftp')
    def test_genuinely_empty_status_clears_submitted_set(self, mock_lftp_class):
        """New-contract (XFER-02): a genuinely empty status ([]) is a
        successful observation and clears the submitted set."""
        mock_lftp = MagicMock()
        mock_lftp.status.return_value = []
        mock_lftp_class.return_value = mock_lftp

        manager = LftpManager(self.mock_context)
        manager.queue("a.rar", False, _STAGING)
        self.assertEqual([], manager.status())
        self.assertEqual([], manager.submitted_unobserved_file_names())

    @patch('controller.lftp_manager.Lftp')
    def test_unavailable_status_keeps_submitted_set(self, mock_lftp_class):
        """New-contract (XFER-02): an unavailable status observed nothing, so
        a file submitted before first successful status stays tracked."""
        mock_lftp = MagicMock()
        mock_lftp_class.return_value = mock_lftp

        manager = LftpManager(self.mock_context)
        manager.queue("a.rar", False, _STAGING)

        mock_lftp.status.return_value = None
        self.assertIsNone(manager.status())
        self.assertEqual(["a.rar"], manager.submitted_unobserved_file_names())

        mock_lftp.status.side_effect = LftpJobStatusParserError("bad")
        self.assertIsNone(manager.status())
        self.assertEqual(["a.rar"], manager.submitted_unobserved_file_names())

        mock_lftp.status.side_effect = LftpError("down")
        self.assertIsNone(manager.status())
        self.assertEqual(["a.rar"], manager.submitted_unobserved_file_names())

    @patch('controller.lftp_manager.Lftp')
    def test_submitted_unobserved_file_names_returns_copy(self, mock_lftp_class):
        """New-contract (XFER-02): callers cannot mutate the tracked set."""
        mock_lftp = MagicMock()
        mock_lftp_class.return_value = mock_lftp

        manager = LftpManager(self.mock_context)
        manager.queue("a.rar", False, _STAGING)
        names = manager.submitted_unobserved_file_names()
        names.append("x.rar")
        names.remove("a.rar")
        self.assertEqual(["a.rar"], manager.submitted_unobserved_file_names())

    @patch('controller.lftp_manager.Lftp')
    def test_submitted_set_snapshot_is_lock_protected(self, mock_lftp_class):
        """DEL-01: the auto-delete Timer thread reads the submitted set while
        the controller thread mutates it, so every access goes through a
        lock and readers get a fresh snapshot list."""
        mock_lftp = MagicMock()
        mock_lftp_class.return_value = mock_lftp

        manager = LftpManager(self.mock_context)
        manager.queue("a", False, _STAGING)
        self.assertEqual(["a"], manager.submitted_unobserved_file_names())

        lock = getattr(manager, "_LftpManager__submitted_lock", None)
        self.assertIsNotNone(lock, "submitted set must be guarded by a lock")
        self.assertIsInstance(lock, type(threading.Lock()))
        self.assertIsNot(
            manager.submitted_unobserved_file_names(),
            manager.submitted_unobserved_file_names()
        )

    @patch('controller.lftp_manager.Lftp')
    def test_queue_adds_name_before_lftp_queue_and_discards_on_error(self, mock_lftp_class):
        """DEL-01: the name is tracked BEFORE lftp gets the job, so the Timer
        can never observe lftp holding a job the set does not; a rejected
        QUEUE discards it again and the error propagates."""
        mock_lftp = MagicMock()
        mock_lftp_class.return_value = mock_lftp
        manager = LftpManager(self.mock_context)

        seen_during_queue = []
        mock_lftp.queue.side_effect = \
            lambda name, is_dir, local_dir: seen_during_queue.append(manager.submitted_unobserved_file_names())
        manager.queue("a", False, _STAGING)
        self.assertEqual([["a"]], seen_during_queue)
        self.assertEqual(["a"], manager.submitted_unobserved_file_names())

        mock_lftp.queue.side_effect = LftpError("rejected")
        with self.assertRaises(LftpError):
            manager.queue("b", False, _STAGING)
        self.assertEqual(["a"], manager.submitted_unobserved_file_names())

    @patch('controller.lftp_manager.Lftp')
    def test_successful_kill_reconciles_submitted_name(self, mock_lftp_class):
        """New-contract (XFER-02, codex pass-3): Lftp.kill polls status
        directly, so a kill that returned reconciles the killed name (and only
        that name) out of the submitted set."""
        mock_lftp = MagicMock()
        mock_lftp.status.return_value = None
        mock_lftp.kill.return_value = True
        mock_lftp_class.return_value = mock_lftp

        manager = LftpManager(self.mock_context)
        manager.queue("a.rar", False, _STAGING)
        manager.queue("b.rar", False, _STAGING)
        manager.status()
        self.assertEqual(["a.rar", "b.rar"], sorted(manager.submitted_unobserved_file_names()))

        manager.kill("a.rar")
        mock_lftp.kill.assert_called_once_with("a.rar")
        self.assertEqual(["b.rar"], manager.submitted_unobserved_file_names())

    @patch('controller.lftp_manager.Lftp')
    def test_kill_not_found_still_reconciles_submitted_name(self, mock_lftp_class):
        """New-contract (XFER-02, codex pass-3): Lftp.kill returning False
        means its status poll succeeded and the job is not listed, which is a
        reconciliation of the submitted name."""
        mock_lftp = MagicMock()
        mock_lftp.kill.return_value = False
        mock_lftp_class.return_value = mock_lftp

        manager = LftpManager(self.mock_context)
        manager.queue("a.rar", False, _STAGING)
        manager.kill("a.rar")
        self.assertEqual([], manager.submitted_unobserved_file_names())

    @patch('controller.lftp_manager.Lftp')
    def test_failed_kill_keeps_submitted_name(self, mock_lftp_class):
        """New-contract (XFER-02, codex pass-3): a kill that raised observed
        nothing, so a file submitted before first successful status keeps its
        protection."""
        mock_lftp = MagicMock()
        mock_lftp_class.return_value = mock_lftp

        manager = LftpManager(self.mock_context)
        manager.queue("a.rar", False, _STAGING)

        mock_lftp.kill.side_effect = LftpError("down")
        with self.assertRaises(LftpError):
            manager.kill("a.rar")
        self.assertEqual(["a.rar"], manager.submitted_unobserved_file_names())

        mock_lftp.kill.side_effect = LftpJobStatusParserError(
            "Lftp status unavailable; cannot locate job to kill")
        with self.assertRaises(LftpJobStatusParserError):
            manager.kill("a.rar")
        self.assertEqual(["a.rar"], manager.submitted_unobserved_file_names())

    @patch('controller.lftp_manager.Lftp')
    def test_exit_delegates_to_lftp(self, mock_lftp_class):
        """Test that exit() delegates to Lftp.exit()."""
        mock_lftp = MagicMock()
        mock_lftp_class.return_value = mock_lftp

        manager = LftpManager(self.mock_context)
        manager.exit()

        mock_lftp.exit.assert_called_once()

    @patch('controller.lftp_manager.Lftp')
    def test_raise_pending_error_delegates_to_lftp(self, mock_lftp_class):
        """Test that raise_pending_error() delegates to Lftp."""
        mock_lftp = MagicMock()
        mock_lftp_class.return_value = mock_lftp

        manager = LftpManager(self.mock_context)
        manager.raise_pending_error()

        mock_lftp.raise_pending_error.assert_called_once()

    @patch('controller.lftp_manager.Lftp')
    def test_lftp_property_returns_underlying_lftp(self, mock_lftp_class):
        """Test that lftp property returns the underlying Lftp instance."""
        mock_lftp = MagicMock()
        mock_lftp_class.return_value = mock_lftp

        manager = LftpManager(self.mock_context)
        result = manager.lftp

        self.assertIs(result, mock_lftp)

    @patch('controller.lftp_manager.Lftp')
    def test_use_temp_file_forced_true_when_config_false(self, mock_lftp_class):
        """IMP-01 / D-18: in-flight copies are always *.lftp, whatever the
        legacy use_temp_file key says; the ignored key is logged once."""
        mock_lftp = MagicMock()
        mock_lftp_class.return_value = mock_lftp
        self.mock_context.config.lftp.use_temp_file = False
        manager_logger = self.mock_context.logger.getChild.return_value

        LftpManager(self.mock_context)

        self.assertIs(True, mock_lftp.use_temp_file)
        self.assertEqual("*" + Constants.LFTP_TEMP_FILE_SUFFIX, mock_lftp.temp_file_name)
        notices = [c for c in manager_logger.info.call_args_list + manager_logger.warning.call_args_list
                   if "use_temp_file" in str(c[0][0])]
        self.assertEqual(1, len(notices))
        self.assertIn("ignored", str(notices[0][0][0]))

    @patch('controller.lftp_manager.Lftp')
    def test_use_temp_file_true_logs_no_ignored_notice(self, mock_lftp_class):
        mock_lftp = MagicMock()
        mock_lftp_class.return_value = mock_lftp
        manager_logger = self.mock_context.logger.getChild.return_value

        LftpManager(self.mock_context)

        self.assertIs(True, mock_lftp.use_temp_file)
        notices = [c for c in manager_logger.info.call_args_list + manager_logger.warning.call_args_list
                   if "use_temp_file" in str(c[0][0])]
        self.assertEqual([], notices)


if __name__ == '__main__':
    unittest.main()


class TestLftpManagerStatusCircuitBreaker(unittest.TestCase):
    """A wedged lftp makes every status() call stall for the full pexpect
    timeout (180s), starving the controller loop (incident 2026-08-27: bulk
    delete commands executed hours late, UI worker pool exhausted). After a
    stalled call, status polling must back off instead of stalling every
    cycle."""

    def setUp(self):
        self.mock_context = MagicMock()
        self.mock_context.logger = MagicMock()
        self.mock_context.config.lftp.remote_address = "remote.server.com"
        self.mock_context.config.lftp.remote_port = 22
        self.mock_context.config.lftp.remote_username = "user"
        self.mock_context.config.lftp.remote_password = "password"  # Test-only credential
        self.mock_context.config.lftp.use_ssh_key = False
        self.mock_context.config.lftp.remote_path = "/remote/path"
        self.mock_context.config.lftp.local_path = "/local/path"
        self.mock_context.config.lftp.num_max_parallel_downloads = 2
        self.mock_context.config.lftp.num_max_parallel_files_per_download = 3
        self.mock_context.config.lftp.num_max_connections_per_root_file = 4
        self.mock_context.config.lftp.num_max_connections_per_dir_file = 2
        self.mock_context.config.lftp.num_max_total_connections = 8
        self.mock_context.config.lftp.use_temp_file = True
        self.mock_context.config.lftp.rate_limit = 0
        self.mock_context.config.general.verbose = False

    @patch('controller.lftp_manager.time')
    @patch('controller.lftp_manager.Lftp')
    def test_stalled_status_triggers_backoff(self, mock_lftp_class, mock_time):
        mock_lftp = mock_lftp_class.return_value
        manager = LftpManager(self.mock_context)

        # First call stalls (clock jumps past the stall threshold during it)
        clock = [1000.0]

        def fake_monotonic():
            return clock[0]

        def stalled_status():
            clock[0] += LftpManager.STATUS_STALL_THRESHOLD_SECS + 1
            return []

        mock_time.monotonic.side_effect = fake_monotonic
        mock_lftp.status.side_effect = stalled_status

        manager.status()
        self.assertEqual(1, mock_lftp.status.call_count)

        # Within the backoff window: no lftp call, returns None
        result = manager.status()
        self.assertIsNone(result)
        self.assertEqual(1, mock_lftp.status.call_count)

        # After the backoff window expires, polling resumes
        clock[0] += LftpManager.STATUS_BACKOFF_SECS + 1
        mock_lftp.status.side_effect = lambda: []
        manager.status()
        self.assertEqual(2, mock_lftp.status.call_count)

    @patch('controller.lftp_manager.time')
    @patch('controller.lftp_manager.Lftp')
    def test_fast_status_does_not_trigger_backoff(self, mock_lftp_class, mock_time):
        mock_lftp = mock_lftp_class.return_value
        manager = LftpManager(self.mock_context)
        mock_time.monotonic.return_value = 1000.0
        mock_lftp.status.return_value = []

        manager.status()
        manager.status()

        self.assertEqual(2, mock_lftp.status.call_count)
