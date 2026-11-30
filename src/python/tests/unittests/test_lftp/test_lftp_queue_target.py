"""
Command-string tests for the per-job local target folder of Lftp.queue.

Each lftp job writes into a folder chosen for that job (its private staging
folder), not into the shared base local folder. These tests build a real Lftp
with pexpect.spawn patched and capture the command string queue() hands to the
private command runner, so they need no lftp binary.
"""
import unittest
from unittest.mock import MagicMock, patch

from lftp import Lftp, LftpError


_STAGING = "/downloads/.seedsyncarr-transferring/abc"


def _make_lftp() -> Lftp:
    with patch('pexpect.spawn') as mock_spawn:
        mock_spawn.return_value = MagicMock()
        lftp = Lftp(address="localhost", port=22, user="testuser", password="testpass")
    lftp.set_base_remote_dir_path("/remote")
    lftp.set_base_local_dir_path("/downloads")
    return lftp


class TestLftpQueueTarget(unittest.TestCase):
    def setUp(self):
        self.lftp = _make_lftp()
        self.run_command = MagicMock(return_value="")
        # queue() sends its command through the name-mangled private runner;
        # an instance attribute shadows the class method.
        self.lftp._Lftp__run_command = self.run_command

    def _sent_command(self) -> str:
        self.assertEqual(1, self.run_command.call_count)
        # A folder job leaves an empty slot where a file job has "-o", so the
        # raw command holds a double space; compare whitespace-normalized.
        return " ".join(self.run_command.call_args.args[0].split())

    def test_file_job_targets_local_dir(self):
        self.lftp.queue("Movie.mkv", False, _STAGING)
        command = self._sent_command()
        self.assertIn(
            'pget -c "/remote/Movie.mkv" -o "/downloads/.seedsyncarr-transferring/abc/"',
            command
        )

    def test_dir_job_targets_local_dir(self):
        self.lftp.queue("Pack", True, _STAGING)
        command = self._sent_command()
        self.assertIn(
            'mirror -c "/remote/Pack" "/downloads/.seedsyncarr-transferring/abc/"',
            command
        )
        self.assertNotIn(" -o ", command)

    def test_base_local_dir_not_used(self):
        self.lftp.queue("Movie.mkv", False, _STAGING)
        command = self._sent_command()
        self.assertNotIn('"/downloads/"', command)
        # The only occurrence of the base folder is inside the staging path.
        self.assertEqual(1, command.count("/downloads/"))
        self.assertIn("/downloads/.seedsyncarr-transferring/abc/", command)

    def test_local_dir_quotes_escaped(self):
        self.lftp.queue("Movie.mkv", False, "/dl/a\"b'c")
        command = self._sent_command()
        self.assertIn('-o "/dl/a\\"b\\\'c/"', command)

    def test_local_dir_newline_refused(self):
        with self.assertRaises(LftpError):
            self.lftp.queue("Movie.mkv", False, "/dl/a\nkill all")
        self.run_command.assert_not_called()

    def test_local_dir_carriage_return_refused(self):
        with self.assertRaises(LftpError):
            self.lftp.queue("Movie.mkv", False, "/dl/a\rkill all")
        self.run_command.assert_not_called()

    def test_local_dir_nul_refused(self):
        with self.assertRaises(LftpError):
            self.lftp.queue("Movie.mkv", False, "/dl/a\x00b")
        self.run_command.assert_not_called()

    def test_local_dir_empty_refused(self):
        with self.assertRaises(LftpError):
            self.lftp.queue("Movie.mkv", False, "")
        self.run_command.assert_not_called()

    def test_local_dir_none_refused(self):
        with self.assertRaises(LftpError):
            self.lftp.queue("Movie.mkv", False, None)  # type: ignore[arg-type]
        self.run_command.assert_not_called()

    def test_local_dir_required(self):
        with self.assertRaises(TypeError):
            self.lftp.queue("a", False)  # type: ignore[call-arg]
        self.run_command.assert_not_called()


if __name__ == "__main__":
    unittest.main()
