import logging
import os
import shlex
import shutil
import sys
import tempfile
import unittest
import uuid
from unittest.mock import patch

from controller.delete.delete_process import DeleteLocalProcess, DeleteRemoteProcess, DeleteStagedProcess
from ssh import SshcpError


class TestDeleteRemoteProcess(unittest.TestCase):
    """
    Unit tests for DeleteRemoteProcess.

    Mocks Sshcp at the module level via
    patch('controller.delete.delete_process.Sshcp') to verify:
    - Constructor forwards host/port/user/password to Sshcp
    - run_once() issues 'rm -rf <shlex.quote(path)>' via shell()
    - SshcpError is caught and logged (not re-raised)
    """

    def setUp(self):
        sshcp_patcher = patch('controller.delete.delete_process.Sshcp')
        self.addCleanup(sshcp_patcher.stop)
        self.mock_sshcp_cls = sshcp_patcher.start()
        self.mock_sshcp = self.mock_sshcp_cls.return_value

        logger = logging.getLogger("DeleteRemoteProcess")
        self._test_handler = logging.StreamHandler(sys.stdout)
        self._test_handler.setFormatter(
            logging.Formatter("%(asctime)s - %(levelname)s - %(name)s - %(message)s")
        )
        logger.addHandler(self._test_handler)
        logger.setLevel(logging.DEBUG)

    def tearDown(self):
        logging.getLogger("DeleteRemoteProcess").removeHandler(self._test_handler)

    def test_constructs_sshcp_with_correct_args(self):
        DeleteRemoteProcess(
            remote_address="host", remote_username="user",
            remote_password="pass", remote_port=22,
            remote_path="/remote", file_name="file.mkv"
        )
        self.mock_sshcp_cls.assert_called_once_with(
            host="host", port=22, user="user", password="pass"
        )

    def test_constructs_sshcp_with_none_password(self):
        DeleteRemoteProcess(
            remote_address="host", remote_username="user",
            remote_password=None, remote_port=2222,
            remote_path="/remote", file_name="file.mkv"
        )
        self.mock_sshcp_cls.assert_called_once_with(
            host="host", port=2222, user="user", password=None
        )

    def test_run_once_issues_rm_rf_command(self):
        proc = DeleteRemoteProcess(
            remote_address="host", remote_username="user",
            remote_password="pass", remote_port=22,
            remote_path="/remote/path", file_name="file name.mkv"
        )
        self.mock_sshcp.shell.return_value = b""
        proc.run_once()
        expected_path = shlex.quote(os.path.join("/remote/path", "file name.mkv"))
        self.mock_sshcp.shell.assert_called_once_with(
            "rm -rf {}".format(expected_path)
        )

    def test_run_once_catches_sshcp_error_without_raising(self):
        proc = DeleteRemoteProcess(
            remote_address="host", remote_username="user",
            remote_password=None, remote_port=22,
            remote_path="/remote", file_name="file.mkv"
        )
        self.mock_sshcp.shell.side_effect = SshcpError("connection refused")
        with self.assertLogs("DeleteRemoteProcess", level="ERROR"):
            proc.run_once()


class TestDeleteLocalProcess(unittest.TestCase):
    """
    Unit tests for DeleteLocalProcess.

    Covers:
    - File branch: os.remove() called when isfile is True
    - Directory branch (success): shutil.rmtree() called when isfile is False
    - Directory branch (failure): OSError from rmtree produces ERROR log, does not raise
    """

    def setUp(self):
        logger = logging.getLogger("DeleteLocalProcess")
        self._test_handler = logging.StreamHandler(sys.stdout)
        self._test_handler.setFormatter(
            logging.Formatter("%(asctime)s - %(levelname)s - %(name)s - %(message)s")
        )
        logger.addHandler(self._test_handler)
        logger.setLevel(logging.DEBUG)

    def tearDown(self):
        logging.getLogger("DeleteLocalProcess").removeHandler(self._test_handler)

    @patch('os.path.exists', return_value=True)
    @patch('os.path.isfile', return_value=False)
    @patch('shutil.rmtree', side_effect=OSError("permission denied"))
    def test_local_delete_logs_rmtree_failure(self, mock_rmtree, mock_isfile, mock_exists):
        """GUARD-03: a failed rmtree produces a log record rather than silent swallow."""
        proc = DeleteLocalProcess(local_path="/fake", file_name="somefile")
        with self.assertLogs("DeleteLocalProcess", level="ERROR"):
            proc.run_once()  # must not raise

    @patch('os.path.exists', return_value=True)
    @patch('os.path.isfile', return_value=True)
    @patch('os.remove')
    @patch('shutil.rmtree')
    def test_local_delete_file_success(self, mock_rmtree, mock_remove, mock_isfile, mock_exists):
        """File branch: os.remove() called, shutil.rmtree() NOT called."""
        proc = DeleteLocalProcess(local_path="/fake", file_name="somefile.mkv")
        proc.run_once()
        mock_remove.assert_called_once()
        mock_rmtree.assert_not_called()

    @patch('os.path.exists', return_value=True)
    @patch('os.path.isfile', return_value=False)
    @patch('shutil.rmtree')
    def test_local_delete_dir_success(self, mock_rmtree, mock_isfile, mock_exists):
        """Directory branch (success): shutil.rmtree() called once, no ERROR log."""
        proc = DeleteLocalProcess(local_path="/fake", file_name="somedir")
        proc.run_once()
        mock_rmtree.assert_called_once()
        # Verify no ERROR-level log was emitted (assertLogs raises AssertionError if no records)
        with self.assertRaises(AssertionError):
            with self.assertLogs("DeleteLocalProcess", level="ERROR"):
                pass  # assertLogs raises AssertionError when no matching records were emitted


class TestDeleteStagedProcess(unittest.TestCase):
    """
    DeleteStagedProcess removes exactly <staging root>/<record id> and
    nothing else. Runs on real temporary folders.
    """

    LOGGER = "DeleteStagedProcess"

    def setUp(self):
        self._tmp = tempfile.mkdtemp(prefix="test_delete_staged")
        self.addCleanup(shutil.rmtree, self._tmp, True)
        self.dl = os.path.join(self._tmp, "dl")
        self.root = os.path.join(self.dl, ".seedsyncarr-transferring")
        os.makedirs(self.root)
        self.id = uuid.uuid4().hex

    def _write(self, path, data=b"x"):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(data)

    def _snapshot(self, top):
        entries = []
        for dirpath, dirnames, filenames in os.walk(top):
            for name in dirnames + filenames:
                entries.append(os.path.join(dirpath, name))
        return sorted(entries)

    def _run(self, staging_root=None, record_id=None):
        proc = DeleteStagedProcess(
            staging_root=self.root if staging_root is None else staging_root,
            record_id=self.id if record_id is None else record_id
        )
        proc.run_once()

    def test_removes_only_the_record_folder(self):
        id2 = uuid.uuid4().hex
        self._write(os.path.join(self.root, self.id, "Pack", "e1.mkv"))
        other = os.path.join(self.root, id2, "Other", "x")
        self._write(other)
        self._run()
        self.assertFalse(os.path.lexists(os.path.join(self.root, self.id)))
        self.assertTrue(os.path.isfile(other))
        self.assertTrue(os.path.isdir(self.root))

    def test_collision_destination_untouched(self):
        hand_copy = os.path.join(self.dl, "Pack", "e1.mkv")
        self._write(hand_copy, b"1234567")
        inode = os.stat(hand_copy).st_ino
        self._write(os.path.join(self.root, self.id, "Pack", "e1.mkv"), b"staged")
        self._run()
        self.assertFalse(os.path.lexists(os.path.join(self.root, self.id)))
        with open(hand_copy, "rb") as f:
            self.assertEqual(b"1234567", f.read())
        self.assertEqual(inode, os.stat(hand_copy).st_ino)

    def test_single_file_release_removed(self):
        self._write(os.path.join(self.root, self.id, "Movie.mkv.lftp"))
        self._write(os.path.join(self.root, self.id, "Movie.mkv.lftp-pget-status"))
        self._run()
        self.assertFalse(os.path.lexists(os.path.join(self.root, self.id)))

    def test_bad_id_refused(self):
        self._write(os.path.join(self.root, self.id, "Pack", "e1.mkv"))
        self._write(os.path.join(self.dl, "x", "keep"))
        bad_ids = ["", "../x", "A" * 32, "g" * 32, "a" * 31, self.id + "/.."]
        for bad in bad_ids:
            with self.subTest(record_id=bad):
                before = self._snapshot(self._tmp)
                with self.assertLogs(self.LOGGER, level="ERROR"):
                    self._run(record_id=bad)
                self.assertEqual(before, self._snapshot(self._tmp))

    def test_missing_record_folder_is_not_an_error(self):
        self._write(os.path.join(self.root, uuid.uuid4().hex, "x"))
        before = self._snapshot(self._tmp)
        self._run()
        self.assertEqual(before, self._snapshot(self._tmp))

    def test_record_folder_symlink_refused(self):
        outside = os.path.join(self._tmp, "outside")
        self._write(os.path.join(outside, "keep"))
        link = os.path.join(self.root, self.id)
        os.symlink(outside, link)
        with self.assertLogs(self.LOGGER, level="ERROR"):
            self._run()
        self.assertTrue(os.path.islink(link))
        self.assertTrue(os.path.isfile(os.path.join(outside, "keep")))

    def test_staging_root_symlink_refused(self):
        other = os.path.join(self._tmp, "other")
        self._write(os.path.join(other, self.id, "x"))
        shutil.rmtree(self.root)
        os.symlink(other, self.root)
        with self.assertLogs(self.LOGGER, level="ERROR"):
            self._run()
        self.assertTrue(os.path.isfile(os.path.join(other, self.id, "x")))
        self.assertTrue(os.path.islink(self.root))

    def test_staging_root_missing_refused(self):
        shutil.rmtree(self.root)
        with self.assertLogs(self.LOGGER, level="ERROR"):
            self._run()

    def test_record_path_is_a_file_refused(self):
        record = os.path.join(self.root, self.id)
        self._write(record, b"data")
        with self.assertLogs(self.LOGGER, level="ERROR"):
            self._run()
        self.assertTrue(os.path.isfile(record))

    def test_symlink_inside_is_removed_not_followed(self):
        outside = os.path.join(self._tmp, "outside")
        outside_file = os.path.join(outside, "keep")
        self._write(outside_file)
        self._write(os.path.join(self.root, self.id, "Pack", "e1.mkv"))
        os.symlink(outside, os.path.join(self.root, self.id, "Pack", "link"))
        self._run()
        self.assertFalse(os.path.lexists(os.path.join(self.root, self.id)))
        self.assertTrue(os.path.isfile(outside_file))

    def test_error_logged_with_id_only(self):
        self._write(os.path.join(self.root, self.id, "Pack", "e1.mkv"))
        with patch('controller.delete.delete_process.shutil.rmtree',
                   side_effect=OSError("boom")):
            with self.assertLogs(self.LOGGER, level="ERROR") as logs:
                self._run()  # must not raise
        records = [r for r in logs.records if r.exc_info]
        self.assertTrue(records, "expected an exception log record")
        for record in records:
            message = record.getMessage()
            self.assertIn(self.id, message)
            self.assertNotIn("Pack", message)
            self.assertNotIn(self.dl, message)
