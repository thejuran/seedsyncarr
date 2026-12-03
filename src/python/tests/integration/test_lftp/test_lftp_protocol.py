import grp
import logging
import os
import shutil
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

import pytest

from lftp import Lftp, LftpJobStatus, LftpError, LftpJobStatusParserError


# Malformed `jobs -v` block reused from
# tests/unittests/test_lftp/test_job_status_parser.py::test_raises_error_on_bad_status
# (final content line `bad string uh oh`). Feeding this through the GENUINE
# LftpJobStatusParser.parse() makes it raise LftpJobStatusParserError, which is what
# the real-parser recovery test below relies on (truth #1, COVMED-03).
_MALFORMED_JOBS_OUTPUT = """
        [0] queue (sftp://someone:@localhost)
        sftp://someone:@localhost/home/someone
        Now executing: [1] mirror -c /tmp/test_controllerw0sbqxe_/remote/ra /tmp/test_controllerw0sbqxe_/local/ -- 0/1.1k (0%)
        -[2] mirror -c /tmp/test_controllerw0sbqxe_/remote/rb /tmp/test_controllerw0sbqxe_/local/ -- 49/9.3k (0%)
        Commands queued:
        1.  pget -c "/tmp/test_controllerw0sbqxe_/remote/rc" -o "/tmp/test_controllerw0sbqxe_/local/"
        bad string uh oh
        """


# Test credentials for Docker-based test container (see test/python/Dockerfile).
# These are NOT production secrets — they exist only in the ephemeral test environment.
_TEST_USER = "seedsyncarrtest"
_TEST_GROUP = "testgroup"


class TestLftpProtocol(unittest.TestCase):
    temp_dir = None

    @classmethod
    def setUpClass(cls):
        # Create a temp directory
        TestLftpProtocol.temp_dir = tempfile.mkdtemp(prefix="test_lftp_")
        print(f"Temp dir: {TestLftpProtocol.temp_dir}")

        # Allow group access for the seedsyncarrtest account via testgroup
        gid = grp.getgrnam(_TEST_GROUP).gr_gid
        os.chown(TestLftpProtocol.temp_dir, -1, gid)
        os.chmod(TestLftpProtocol.temp_dir, 0o750)

        # Create some test directories
        # remote [dir] for remote path
        #   a [dir]
        #     aa [file,       24*1024 bytes]
        #     ab [file,  2*1024*1024 bytes]
        #   b [dir]
        #     ba [dir]
        #       baa [file, 128*1024 bytes]
        #       bab [file, 128*1024 bytes]
        #     bb [file, 128*1024 bytes]
        #   c [file, 1234 bytes]
        #   "d d" [file, 128*1024 bytes]
        #   "e e" [dir]
        #     "e e a" [file, 128*1024 bytes]
        #   áßç [dir]
        #     dőÀ [file, 128*1024 bytes]
        #   üæÒ [file, 256*1024 bytes]
        # local [dir] for local path, cleared before every test

        def my_mkdir(*args):
            os.mkdir(os.path.join(TestLftpProtocol.temp_dir, *args))

        def my_touch(size, *args):
            path = os.path.join(TestLftpProtocol.temp_dir, *args)
            with open(path, 'wb') as f:
                f.write(bytearray([0xff]*size))

        def my_mkdir_latin(*args):
            os.mkdir(os.path.join(TestLftpProtocol.temp_dir.encode('latin-1'), *args))

        def my_touch_latin(size, *args):
            path = os.path.join(TestLftpProtocol.temp_dir.encode('latin-1'), *args)
            with open(path, 'wb') as f:
                f.write(bytearray([0xff]*size))

        my_mkdir("remote")
        my_mkdir("remote", "a")
        my_touch(24*1024, "remote", "a", "aa")
        my_touch(24*1024*1024, "remote", "a", "ab")
        my_mkdir("remote", "b")
        my_mkdir("remote", "b", "ba")
        my_touch(128*1024, "remote", "b", "ba", "baa")
        my_touch(128*1024, "remote", "b", "ba", "bab")
        my_touch(128*1024, "remote", "b", "bb")
        my_touch(1234, "remote", "c")
        my_touch(128*1024, "remote", "d d")
        my_mkdir("remote", "e e")
        my_touch(128*1024, "remote", "e e", "e e a")
        my_mkdir("remote", "áßç")
        my_touch(128*1024, "remote", "áßç", "dőÀ")
        my_touch(256*1024, "remote", "üæÒ")
        my_mkdir_latin(b"remote", b"f\xe9g")
        my_touch_latin(128*1024, b"remote", b"f\xe9g", b"d\xe9f")
        my_touch_latin(256*1024, b"remote", b"g\xe9h")
        my_mkdir_latin(b"remote", b"latin")
        my_touch_latin(128*1024, b"remote", b"latin", b"d\xe9f")
        my_mkdir("local")

    @classmethod
    def tearDownClass(cls):
        # Cleanup
        shutil.rmtree(TestLftpProtocol.temp_dir)

    def setUp(self):
        # Delete and recreate the local dir
        shutil.rmtree(os.path.join(TestLftpProtocol.temp_dir, "local"))
        os.mkdir(os.path.join(TestLftpProtocol.temp_dir, "local"))
        self.local_dir = os.path.join(TestLftpProtocol.temp_dir, "local")
        self.remote_dir = os.path.join(TestLftpProtocol.temp_dir, "remote")

        # Note: seedsyncarrtest account must be set up. See DeveloperReadme.md for details
        self.host = "localhost"
        self.port = 22
        self.user = _TEST_USER

        # Default lftp instance - use key-based login
        self.lftp = Lftp(address=self.host, port=self.port, user=self.user, password=None)
        self.lftp.set_base_remote_dir_path(self.remote_dir)
        self.lftp.set_base_local_dir_path(self.local_dir)
        self.lftp.set_verbose_logging(True)

        logger = logging.getLogger()
        logger.setLevel(logging.DEBUG)
        self._test_handler = logging.StreamHandler(sys.stdout)
        formatter = logging.Formatter("%(asctime)s - %(levelname)s - %(name)s - %(message)s")
        self._test_handler.setFormatter(formatter)
        logger.addHandler(self._test_handler)

    def tearDown(self):
        logging.getLogger().removeHandler(self._test_handler)
        self.lftp.raise_pending_error()
        self.lftp.exit()

    def test_num_connections_per_dir_file(self):
        self.lftp.num_connections_per_dir_file = 5
        self.assertEqual(5, self.lftp.num_connections_per_dir_file)
        with self.assertRaises(ValueError):
            self.lftp.num_connections_per_dir_file = -1

    def test_num_connections_per_root_file(self):
        self.lftp.num_connections_per_root_file = 5
        self.assertEqual(5, self.lftp.num_connections_per_root_file)
        with self.assertRaises(ValueError):
            self.lftp.num_connections_per_root_file = -1

    def test_num_parallel_files(self):
        self.lftp.num_parallel_files = 5
        self.assertEqual(5, self.lftp.num_parallel_files)
        with self.assertRaises(ValueError):
            self.lftp.num_parallel_files = -1

    def test_num_max_total_connections(self):
        self.lftp.num_max_total_connections = 5
        self.assertEqual(5, self.lftp.num_max_total_connections)
        self.lftp.num_max_total_connections = 0
        self.assertEqual(0, self.lftp.num_max_total_connections)
        with self.assertRaises(ValueError):
            self.lftp.num_max_total_connections = -1

    def test_rate_limit(self):
        self.lftp.rate_limit = 500
        self.assertEqual("500", self.lftp.rate_limit)
        self.lftp.rate_limit = "2k"
        self.assertEqual("2k", self.lftp.rate_limit)
        self.lftp.rate_limit = "1M"
        self.assertEqual("1M", self.lftp.rate_limit)

    def test_min_chunk_size(self):
        self.lftp.min_chunk_size = 500
        self.assertEqual("500", self.lftp.min_chunk_size)
        self.lftp.min_chunk_size = "2k"
        self.assertEqual("2k", self.lftp.min_chunk_size)
        self.lftp.min_chunk_size = "1M"
        self.assertEqual("1M", self.lftp.min_chunk_size)

    def test_num_parallel_jobs(self):
        self.lftp.num_parallel_jobs = 5
        self.assertEqual(5, self.lftp.num_parallel_jobs)
        with self.assertRaises(ValueError):
            self.lftp.num_parallel_jobs = -1

    def test_move_background_on_exit(self):
        self.lftp.move_background_on_exit = True
        self.assertEqual(True, self.lftp.move_background_on_exit)
        self.lftp.move_background_on_exit = False
        self.assertEqual(False, self.lftp.move_background_on_exit)

    def test_use_temp_file(self):
        self.lftp.use_temp_file = True
        self.assertEqual(True, self.lftp.use_temp_file)
        self.lftp.use_temp_file = False
        self.assertEqual(False, self.lftp.use_temp_file)

    def test_temp_file_name(self):
        self.lftp.temp_file_name = "*.lftp"
        self.assertEqual("*.lftp", self.lftp.temp_file_name)
        self.lftp.temp_file_name = "*.temp"
        self.assertEqual("*.temp", self.lftp.temp_file_name)

    def test_sftp_auto_confirm(self):
        self.lftp.sftp_auto_confirm = True
        self.assertEqual(True, self.lftp.sftp_auto_confirm)
        self.lftp.sftp_auto_confirm = False
        self.assertEqual(False, self.lftp.sftp_auto_confirm)

    def test_sftp_connect_program(self):
        self.lftp.sftp_connect_program = "program -a -f"
        self.assertEqual("\"program -a -f\"", self.lftp.sftp_connect_program)
        self.lftp.sftp_connect_program = "\"abc -d\""
        self.assertEqual("\"abc -d\"", self.lftp.sftp_connect_program)

    def test_status_empty(self):
        statuses = self.lftp.status()
        self.assertEqual(0, len(statuses))

    @pytest.mark.timeout(5)
    def test_queue_file(self):
        self.lftp.rate_limit = 10  # so jobs don't finish right away
        self.lftp.queue("c", False, self.local_dir)
        while True:
            statuses = self.lftp.status()
            if len(statuses) > 0:
                break
            time.sleep(0.01)
        self.assertEqual(1, len(statuses))
        self.assertEqual("c", statuses[0].name)
        self.assertEqual(LftpJobStatus.Type.PGET, statuses[0].type)
        self.assertEqual(LftpJobStatus.State.RUNNING, statuses[0].state)

    @pytest.mark.timeout(5)
    def test_queue_dir(self):
        self.lftp.rate_limit = 10  # so jobs don't finish right away
        self.lftp.queue("a", True, self.local_dir)
        while True:
            statuses = self.lftp.status()
            if len(statuses) > 0:
                break
            time.sleep(0.01)
        self.assertEqual(1, len(statuses))
        self.assertEqual("a", statuses[0].name)
        self.assertEqual(LftpJobStatus.Type.MIRROR, statuses[0].type)
        self.assertEqual(LftpJobStatus.State.RUNNING, statuses[0].state)

    def _wait_until_no_jobs(self):
        while True:
            statuses = self.lftp.status()
            if statuses is not None and len(statuses) == 0:
                return
            time.sleep(0.01)

    def _files_named(self, name: str):
        found = []
        for root, dirs, files in os.walk(self.local_dir):
            if name in files or name in dirs:
                found.append(os.path.join(root, name))
        return found

    @pytest.mark.timeout(15)
    def test_queue_file_into_staging_dir(self):
        staging_dir = os.path.join(self.local_dir, ".seedsyncarr-transferring", "abc")
        os.makedirs(staging_dir)
        self.lftp.rate_limit = 500  # listed on first status, done in a few seconds
        self.lftp.queue("c", False, staging_dir)
        while True:
            statuses = self.lftp.status()
            if len(statuses) > 0:
                break
            time.sleep(0.01)
        self.assertEqual(1, len(statuses))
        self.assertEqual("c", statuses[0].name)
        self.assertEqual(LftpJobStatus.Type.PGET, statuses[0].type)

        self._wait_until_no_jobs()
        self.lftp.raise_pending_error()
        self.assertTrue(os.path.isfile(os.path.join(staging_dir, "c")))
        self.assertEqual(1234, os.path.getsize(os.path.join(staging_dir, "c")))
        self.assertFalse(os.path.exists(os.path.join(self.local_dir, "c")))

    @pytest.mark.timeout(15)
    def test_queue_dir_into_staging_dir(self):
        staging_dir = os.path.join(self.local_dir, ".seedsyncarr-transferring", "abc")
        os.makedirs(staging_dir)
        self.lftp.rate_limit = 100000  # listed on first status, done in a few seconds
        self.lftp.queue("b", True, staging_dir)
        while True:
            statuses = self.lftp.status()
            if len(statuses) > 0:
                break
            time.sleep(0.01)
        self.assertEqual(1, len(statuses))
        self.assertEqual("b", statuses[0].name)
        self.assertEqual(LftpJobStatus.Type.MIRROR, statuses[0].type)

        self._wait_until_no_jobs()
        self.lftp.raise_pending_error()
        self.assertTrue(os.path.isfile(os.path.join(staging_dir, "b", "bb")))
        self.assertTrue(os.path.isfile(os.path.join(staging_dir, "b", "ba", "baa")))
        self.assertTrue(os.path.isfile(os.path.join(staging_dir, "b", "ba", "bab")))
        self.assertFalse(os.path.exists(os.path.join(self.local_dir, "b")))

    @pytest.mark.timeout(10)
    def test_queue_file_into_missing_dir_fails(self):
        """pget needs its target folder to exist; a missing one fails the job
        and nothing named like the item lands anywhere under the local folder"""
        missing_dir = os.path.join(self.local_dir, ".seedsyncarr-transferring", "missing")
        self.lftp.queue("c", False, missing_dir)
        self._wait_until_no_jobs()
        try:
            self.lftp.raise_pending_error()
        except LftpError:
            pass  # the job's own failure; the file system check below is the contract
        self.assertEqual([], self._files_named("c"))

    @pytest.mark.timeout(5)
    def test_queue_file_with_spaces(self):
        self.lftp.rate_limit = 10  # so jobs don't finish right away
        self.lftp.queue("d d", False, self.local_dir)
        while True:
            statuses = self.lftp.status()
            self.lftp.raise_pending_error()
            if len(statuses) > 0:
                break
            time.sleep(0.01)
        self.assertEqual(1, len(statuses))
        self.assertEqual("d d", statuses[0].name)
        self.assertEqual(LftpJobStatus.Type.PGET, statuses[0].type)
        self.assertEqual(LftpJobStatus.State.RUNNING, statuses[0].state)

    @pytest.mark.timeout(5)
    def test_queue_dir_with_spaces(self):
        self.lftp.rate_limit = 10  # so jobs don't finish right away
        self.lftp.queue("e e", True, self.local_dir)
        while True:
            statuses = self.lftp.status()
            if len(statuses) > 0:
                break
            time.sleep(0.01)
        self.assertEqual(1, len(statuses))
        self.assertEqual("e e", statuses[0].name)
        self.assertEqual(LftpJobStatus.Type.MIRROR, statuses[0].type)
        self.assertEqual(LftpJobStatus.State.RUNNING, statuses[0].state)

    @pytest.mark.timeout(5)
    def test_queue_file_with_unicode(self):
        self.lftp.rate_limit = 10  # so jobs don't finish right away
        self.lftp.queue("üæÒ", False, self.local_dir)
        while True:
            statuses = self.lftp.status()
            if len(statuses) > 0:
                break
            time.sleep(0.01)
        self.assertEqual(1, len(statuses))
        self.assertEqual("üæÒ", statuses[0].name)
        self.assertEqual(LftpJobStatus.Type.PGET, statuses[0].type)
        self.assertEqual(LftpJobStatus.State.RUNNING, statuses[0].state)

    @pytest.mark.timeout(5)
    def test_queue_dir_with_latin(self):
        self.lftp.rate_limit = 100  # so jobs don't finish right away
        self.lftp.queue("latin", True, self.local_dir)
        while True:
            statuses = self.lftp.status()
            self.lftp.raise_pending_error()
            if len(statuses) > 0:
                break
            time.sleep(0.01)
        self.assertEqual(1, len(statuses))
        self.assertEqual("latin", statuses[0].name)
        self.assertEqual(LftpJobStatus.Type.MIRROR, statuses[0].type)
        self.assertEqual(LftpJobStatus.State.RUNNING, statuses[0].state)
        # Download over 100 bytes without errors
        while True:
            statuses = self.lftp.status()
            self.lftp.raise_pending_error()
            size_local = statuses[0].total_transfer_state.size_local
            if size_local and size_local > 100:
                break
            time.sleep(0.01)

    @pytest.mark.timeout(5)
    def test_queue_dir_with_unicode(self):
        self.lftp.rate_limit = 10  # so jobs don't finish right away
        self.lftp.queue("áßç", True, self.local_dir)
        while True:
            statuses = self.lftp.status()
            self.lftp.raise_pending_error()
            if len(statuses) > 0:
                break
            time.sleep(0.01)
        self.assertEqual(1, len(statuses))
        self.assertEqual("áßç", statuses[0].name)
        self.assertEqual(LftpJobStatus.Type.MIRROR, statuses[0].type)
        self.assertEqual(LftpJobStatus.State.RUNNING, statuses[0].state)

    @pytest.mark.timeout(5)
    def test_queue_num_parallel_jobs(self):
        self.lftp.num_parallel_jobs = 2
        self.lftp.rate_limit = 10  # so jobs don't finish right away
        self.lftp.queue("a", True, self.local_dir)
        self.lftp.queue("c", False, self.local_dir)
        self.lftp.queue("b", True, self.local_dir)
        while True:
            statuses = self.lftp.status()
            self.lftp.raise_pending_error()
            if len(statuses) > 2:
                break
            time.sleep(0.01)
        self.assertEqual(3, len(statuses))
        # queued jobs
        self.assertEqual("b", statuses[0].name)
        self.assertEqual(LftpJobStatus.Type.MIRROR, statuses[0].type)
        self.assertEqual(LftpJobStatus.State.QUEUED, statuses[0].state)
        # running jobs
        self.assertEqual("a", statuses[1].name)
        self.assertEqual(LftpJobStatus.Type.MIRROR, statuses[1].type)
        self.assertEqual(LftpJobStatus.State.RUNNING, statuses[1].state)
        self.assertEqual("c", statuses[2].name)
        self.assertEqual(LftpJobStatus.Type.PGET, statuses[2].type)
        self.assertEqual(LftpJobStatus.State.RUNNING, statuses[2].state)

    @pytest.mark.timeout(5)
    def test_kill_all(self):
        self.lftp.num_parallel_jobs = 2
        self.lftp.rate_limit = 10  # so jobs don't finish right away
        self.lftp.queue("a", True, self.local_dir)
        self.lftp.queue("c", False, self.local_dir)
        self.lftp.queue("b", True, self.local_dir)
        while True:
            statuses = self.lftp.status()
            self.lftp.raise_pending_error()
            if len(statuses) > 2:
                break
            time.sleep(0.01)
        self.assertEqual(3, len(statuses))
        self.lftp.kill_all()
        statuses = self.lftp.status()
        while True:
            statuses = self.lftp.status()
            self.lftp.raise_pending_error()
            if len(statuses) == 0:
                break
            time.sleep(0.01)
        statuses = self.lftp.status()
        self.assertEqual(0, len(statuses))

    @pytest.mark.timeout(5)
    def test_kill_all_and_queue_again(self):
        self.lftp.num_parallel_jobs = 2
        self.lftp.rate_limit = 10  # so jobs don't finish right away
        self.lftp.queue("a", True, self.local_dir)
        self.lftp.queue("c", False, self.local_dir)
        self.lftp.queue("b", True, self.local_dir)
        while True:
            statuses = self.lftp.status()
            self.lftp.raise_pending_error()
            if len(statuses) > 2:
                break
            time.sleep(0.01)
        self.assertEqual(3, len(statuses))
        self.lftp.kill_all()
        while True:
            statuses = self.lftp.status()
            self.lftp.raise_pending_error()
            if len(statuses) == 0:
                break
            time.sleep(0.01)
        self.assertEqual(0, len(statuses))
        self.lftp.queue("b", True, self.local_dir)
        while True:
            statuses = self.lftp.status()
            self.lftp.raise_pending_error()
            if len(statuses) > 0:
                break
            time.sleep(0.01)
        self.assertEqual(1, len(statuses))
        self.assertEqual("b", statuses[0].name)
        self.assertEqual(LftpJobStatus.Type.MIRROR, statuses[0].type)
        self.assertEqual(LftpJobStatus.State.RUNNING, statuses[0].state)

    @pytest.mark.timeout(5)
    def test_kill_queued_job(self):
        self.lftp.rate_limit = 10  # so jobs don't finish right away
        self.lftp.num_parallel_jobs = 1
        self.lftp.queue("a", True, self.local_dir)  # this job will run
        self.lftp.queue("b", True, self.local_dir)  # this job will queue
        while True:
            statuses = self.lftp.status()
            self.lftp.raise_pending_error()
            if len(statuses) > 1:
                break
            time.sleep(0.01)
        self.assertEqual(2, len(statuses))
        self.assertEqual("b", statuses[0].name)
        self.assertEqual(LftpJobStatus.State.QUEUED, statuses[0].state)
        self.assertEqual("a", statuses[1].name)
        self.assertEqual(LftpJobStatus.State.RUNNING, statuses[1].state)
        self.assertEqual(True, self.lftp.kill("b"))
        while True:
            statuses = self.lftp.status()
            self.lftp.raise_pending_error()
            if len(statuses) > 0:
                break
            time.sleep(0.01)
        self.assertEqual(1, len(statuses))
        self.assertEqual("a", statuses[0].name)
        self.assertEqual(LftpJobStatus.State.RUNNING, statuses[0].state)

    @pytest.mark.timeout(5)
    def test_kill_running_job(self):
        self.lftp.rate_limit = 10  # so jobs don't finish right away
        self.lftp.queue("a", True, self.local_dir)
        while True:
            statuses = self.lftp.status()
            self.lftp.raise_pending_error()
            if len(statuses) > 0:
                break
            time.sleep(0.01)
        self.assertEqual(1, len(statuses))
        self.assertEqual("a", statuses[0].name)
        self.assertEqual(LftpJobStatus.State.RUNNING, statuses[0].state)
        self.assertEqual(True, self.lftp.kill("a"))
        while True:
            statuses = self.lftp.status()
            self.lftp.raise_pending_error()
            if len(statuses) == 0:
                break
            time.sleep(0.01)
        self.assertEqual(0, len(statuses))

    @pytest.mark.timeout(5)
    def test_kill_missing_job(self):
        self.lftp.rate_limit = 10  # so jobs don't finish right away
        self.lftp.queue("a", True, self.local_dir)
        while True:
            statuses = self.lftp.status()
            self.lftp.raise_pending_error()
            if len(statuses) > 0:
                break
            time.sleep(0.01)
        self.assertEqual(1, len(statuses))
        self.assertEqual("a", statuses[0].name)
        self.assertEqual(LftpJobStatus.State.RUNNING, statuses[0].state)
        self.assertEqual(False, self.lftp.kill("b"))
        self.assertEqual(True, self.lftp.kill("a"))
        while True:
            statuses = self.lftp.status()
            self.lftp.raise_pending_error()
            if len(statuses) == 0:
                break
            time.sleep(0.01)
        self.assertEqual(0, len(statuses))

    @pytest.mark.timeout(5)
    def test_kill_job_1(self):
        """Queued and running jobs killed one at a time"""
        self.lftp.rate_limit = 10  # so jobs don't finish right away
        self.lftp.num_parallel_jobs = 2
        # 2 jobs running, 3 jobs queued
        self.lftp.queue("a", True, self.local_dir)  # running
        self.lftp.queue("d d", False, self.local_dir)  # running
        self.lftp.queue("b", True, self.local_dir)  # queued
        self.lftp.queue("c", False, self.local_dir)  # queued
        self.lftp.queue("e e", True, self.local_dir)  # queued

        Q = LftpJobStatus.State.QUEUED
        R = LftpJobStatus.State.RUNNING

        while True:
            statuses = self.lftp.status()
            self.lftp.raise_pending_error()
            if len(statuses) > 4:
                break
            time.sleep(0.01)
        self.assertEqual(5, len(statuses))
        self.assertEqual(["b", "c", "e e", "a", "d d"], [s.name for s in statuses])
        self.assertEqual([Q, Q, Q, R, R], [s.state for s in statuses])

        # kill the queued jobs one-by-one
        self.lftp.kill("c")
        while True:
            statuses = self.lftp.status()
            self.lftp.raise_pending_error()
            if len(statuses) == 4:
                break
            time.sleep(0.01)
        self.assertEqual(4, len(statuses))
        self.assertEqual(["b", "e e", "a", "d d"], [s.name for s in statuses])
        self.assertEqual([Q, Q, R, R], [s.state for s in statuses])
        self.lftp.kill("b")
        while True:
            statuses = self.lftp.status()
            self.lftp.raise_pending_error()
            if len(statuses) == 3:
                break
            time.sleep(0.01)
        self.assertEqual(3, len(statuses))
        self.assertEqual(["e e", "a", "d d"], [s.name for s in statuses])
        self.assertEqual([Q, R, R], [s.state for s in statuses])
        self.lftp.kill("e e")
        while True:
            statuses = self.lftp.status()
            self.lftp.raise_pending_error()
            if len(statuses) == 2:
                break
            time.sleep(0.01)
        self.assertEqual(2, len(statuses))
        self.assertEqual(["a", "d d"], [s.name for s in statuses])
        self.assertEqual([R, R], [s.state for s in statuses])
        # kill the running jobs one-by-one
        self.lftp.kill("d d")
        statuses = self.lftp.status()
        while True:
            statuses = self.lftp.status()
            self.lftp.raise_pending_error()
            if len(statuses) == 1:
                break
            time.sleep(0.01)
        self.assertEqual("a", statuses[0].name)
        self.assertEqual(R, statuses[0].state)
        self.lftp.kill("a")
        while True:
            statuses = self.lftp.status()
            self.lftp.raise_pending_error()
            if len(statuses) == 0:
                break
            time.sleep(0.01)
        self.assertEqual(0, len(statuses))

    @pytest.mark.timeout(5)
    def test_queued_and_kill_jobs_1(self):
        """Queued and running jobs killed one at a time"""
        self.lftp.rate_limit = 10  # so jobs don't finish right away
        self.lftp.num_parallel_jobs = 2

        Q = LftpJobStatus.State.QUEUED
        R = LftpJobStatus.State.RUNNING

        # add 3 jobs - a, dd, b
        self.lftp.queue("a", True, self.local_dir)
        self.lftp.queue("d d", False, self.local_dir)
        self.lftp.queue("b", True, self.local_dir)
        while True:
            statuses = self.lftp.status()
            self.lftp.raise_pending_error()
            if len(statuses) > 2:
                break
            time.sleep(0.01)
        self.assertEqual(3, len(statuses))
        self.assertEqual(["b", "a", "d d"], [s.name for s in statuses])
        self.assertEqual([Q, R, R], [s.state for s in statuses])

        # remove dd (running)
        self.lftp.kill("d d")
        while True:
            statuses = self.lftp.status()
            self.lftp.raise_pending_error()
            if len(statuses) == 2:
                break
            time.sleep(0.01)
        self.assertEqual(2, len(statuses))
        self.assertEqual(["a", "b"], [s.name for s in statuses])
        self.assertEqual([R, R], [s.state for s in statuses])

        # remove a (running)
        self.lftp.kill("a")
        while True:
            statuses = self.lftp.status()
            self.lftp.raise_pending_error()
            if len(statuses) == 1:
                break
            time.sleep(0.01)
        self.assertEqual(1, len(statuses))
        self.assertEqual(["b"], [s.name for s in statuses])
        self.assertEqual([R], [s.state for s in statuses])

        # add 3 jobs - c, ee, a
        self.lftp.queue("c", False, self.local_dir)
        self.lftp.queue("e e", True, self.local_dir)
        self.lftp.queue("a", True, self.local_dir)
        while True:
            statuses = self.lftp.status()
            self.lftp.raise_pending_error()
            if len(statuses) == 4:
                break
            time.sleep(0.01)
        self.assertEqual(4, len(statuses))
        self.assertEqual(["e e", "a", "b", "c"], [s.name for s in statuses])
        self.assertEqual([Q, Q, R, R], [s.state for s in statuses])

        # remove ee (queued) and b (running)
        self.lftp.kill("e e")
        while True:
            statuses = self.lftp.status()
            self.lftp.raise_pending_error()
            if len(statuses) == 3:
                break
            time.sleep(0.01)
        self.assertEqual(3, len(statuses))
        self.assertEqual(["a", "b", "c"], [s.name for s in statuses])
        self.assertEqual([Q, R, R], [s.state for s in statuses])
        self.lftp.kill("b")
        while True:
            statuses = self.lftp.status()
            self.lftp.raise_pending_error()
            if len(statuses) == 2:
                break
            time.sleep(0.01)
        self.assertEqual(2, len(statuses))
        self.assertEqual(["c", "a"], [s.name for s in statuses])
        self.assertEqual([R, R], [s.state for s in statuses])

        # remove all
        self.lftp.kill_all()
        while True:
            statuses = self.lftp.status()
            self.lftp.raise_pending_error()
            if len(statuses) == 0:
                break
            time.sleep(0.01)
        self.assertEqual(0, len(statuses))

    @pytest.mark.timeout(5)
    def test_queue_dir_wrong_file_type(self):
        """check that queueing a dir with PGET fails gracefully"""
        # passing dir as a file
        print("Queuing dir as a file")
        self.lftp.queue("a", False, self.local_dir)
        # wait for command to fail
        while True:
            statuses = self.lftp.status()
            if len(statuses) == 0:
                break
            time.sleep(0.01)
        with self.assertRaises(LftpError) as ctx:
            self.lftp.raise_pending_error()
        self.assertTrue("Access failed" in str(ctx.exception))
        # next status should be empty
        print("Getting empty status")
        statuses = self.lftp.status()
        self.assertEqual(0, len(statuses))

    @pytest.mark.timeout(5)
    def test_queue_file_wrong_file_type(self):
        """check that queueing a file with MIRROR fails gracefully"""
        # passing file as a dir
        print("Queuing file as a dir")
        self.lftp.queue("c", True, self.local_dir)
        # wait for command to fail
        while True:
            statuses = self.lftp.status()
            if len(statuses) == 0:
                break
            time.sleep(0.01)
        with self.assertRaises(LftpError) as ctx:
            self.lftp.raise_pending_error()
        self.assertTrue("Access failed" in str(ctx.exception))
        # next status should be empty
        print("Getting empty status")
        statuses = self.lftp.status()
        self.assertEqual(0, len(statuses))

    @pytest.mark.timeout(5)
    def test_queue_missing_file(self):
        """check that queueing non-existing file fails gracefully"""
        self.lftp.queue("non-existing-file", False, self.local_dir)
        # wait for command to fail
        while True:
            statuses = self.lftp.status()
            if len(statuses) == 0:
                break
            time.sleep(0.01)
        with self.assertRaises(LftpError) as ctx:
            self.lftp.raise_pending_error()
        self.assertTrue("No such file" in str(ctx.exception))
        # next status should be empty
        print("Getting empty status")
        statuses = self.lftp.status()
        self.assertEqual(0, len(statuses))

    @pytest.mark.timeout(5)
    def test_queue_missing_dir(self):
        """check that queueing non-existing directory fails gracefully"""

        self.lftp.queue("non-existing-folder", True, self.local_dir)
        # wait for command to fail
        while True:
            statuses = self.lftp.status()
            if len(statuses) == 0:
                break
            time.sleep(0.01)
        with self.assertRaises(LftpError) as ctx:
            self.lftp.raise_pending_error()
        self.assertTrue("No such file" in str(ctx.exception))
        # next status should be empty
        print("Getting empty status")
        statuses = self.lftp.status()
        self.assertEqual(0, len(statuses))

    # ------------------------------------------------------------------
    # COVMED-03: LftpJobStatusParser ValueError recovery (status() counter)
    #
    # The real lftp binary always emits well-formed `jobs -v`, so these tests
    # inject a deterministic parser failure into the real-Lftp fixture from setUp.
    #
    #   * test_status_real_parser_raises_on_malformed_output uses the REAL parser
    #     (it patches `_Lftp__run_command` to return the malformed fixture, NOT
    #     `parse`), proving end-to-end that malformed `jobs -v` makes the genuine
    #     LftpJobStatusParser.parse() raise LftpJobStatusParserError (truth #1).
    #   * The other three tests scope ONLY the controller consecutive-error
    #     counter, so they stub `parse` to raise -- parser correctness is already
    #     covered by the real-parser test above.
    #
    # All patches are scoped via `with patch.object(...)` so they are removed
    # before tearDown's real-binary `exit()` runs (see the fixture teardown
    # caveat in 97-PATTERNS.md). Name-mangled access (`_Lftp__run_command`,
    # `_Lftp__job_status_parser`) is acceptable white-box coupling for a
    # recovery test.
    # ------------------------------------------------------------------

    @pytest.mark.timeout(5)
    def test_status_real_parser_raises_on_malformed_output(self):
        """REAL parser (truth #1): malformed `jobs -v` flows through the genuine
        LftpJobStatusParser.parse() and raises LftpJobStatusParserError. Proven
        WITHOUT stubbing parse(): __run_command returns the malformed fixture so
        the real parser runs. Counter starts at 0, so the 1st and 2nd consecutive
        real-parser failures are reported unavailable (None) and the 3rd re-raises --
        confirming both that the real parser raised and the >MAX re-raise path."""
        with patch.object(self.lftp, "_Lftp__run_command",
                          return_value=_MALFORMED_JOBS_OUTPUT):
            # 1st real-parser failure: counter -> 1 (<= MAX), unavailable
            self.assertIsNone(self.lftp.status())
            # 2nd real-parser failure: counter -> 2 (== MAX), unavailable
            self.assertIsNone(self.lftp.status())
            # 3rd real-parser failure: counter -> 3 (> MAX), re-raises
            with self.assertRaises(LftpJobStatusParserError):
                self.lftp.status()

    @pytest.mark.timeout(5)
    def test_status_parser_error_increments_and_swallows(self):
        """Controller counter: the 1st and 2nd consecutive parse errors increment
        __consecutive_status_errors to 1 then 2 (both <= MAX) and are reported
        unavailable -- status() returns None (never []) without raising.
        (parse-stub scope: counter only.)"""
        with patch.object(self.lftp._Lftp__job_status_parser, "parse",
                          side_effect=[
                              LftpJobStatusParserError("Error parsing lftp job status"),
                              LftpJobStatusParserError("Error parsing lftp job status"),
                          ]):
            self.assertIsNone(self.lftp.status())  # count -> 1, unavailable
            self.assertIsNone(self.lftp.status())  # count -> 2, unavailable

    @pytest.mark.timeout(5)
    def test_status_parser_error_exceeds_max_reraises(self):
        """Controller counter: the 3rd consecutive parse error pushes the counter
        to 3 (> MAX_CONSECUTIVE_STATUS_ERRORS=2) so status() re-raises
        LftpJobStatusParserError. (parse-stub scope: counter only.)"""
        with patch.object(self.lftp._Lftp__job_status_parser, "parse",
                          side_effect=[
                              LftpJobStatusParserError("Error parsing lftp job status"),
                              LftpJobStatusParserError("Error parsing lftp job status"),
                              LftpJobStatusParserError("Error parsing lftp job status"),
                          ]):
            self.assertIsNone(self.lftp.status())  # count -> 1, unavailable
            self.assertIsNone(self.lftp.status())  # count -> 2, unavailable
            with self.assertRaises(LftpJobStatusParserError):
                self.lftp.status()                    # count -> 3, re-raises

    @pytest.mark.timeout(5)
    def test_status_parser_error_counter_resets_on_success(self):
        """Controller counter: a successful status() between errors resets
        __consecutive_status_errors to 0 (lftp.py:305 success branch). Proven via
        public status() returns only: drive 2 errors (count -> 2), then a success
        (a clean parse returning []), then 2 MORE errors -- both are reported
        unavailable (None). Had the counter NOT reset, the very next error would be count
        3 (> MAX) and would re-raise. (parse-stub scope: counter only.)"""
        with patch.object(self.lftp._Lftp__job_status_parser, "parse",
                          side_effect=[
                              LftpJobStatusParserError("Error parsing lftp job status"),
                              LftpJobStatusParserError("Error parsing lftp job status"),
                              [],  # SUCCESS: clean parse -> resets counter to 0
                              LftpJobStatusParserError("Error parsing lftp job status"),
                              LftpJobStatusParserError("Error parsing lftp job status"),
                          ]):
            self.assertIsNone(self.lftp.status())  # error, count -> 1, unavailable
            self.assertIsNone(self.lftp.status())  # error, count -> 2, unavailable
            self.assertEqual([], self.lftp.status())  # SUCCESS -> count reset to 0
            # After reset, two further errors are reported unavailable again (count -> 1, 2),
            # NOT re-raised -- proving the reset happened.
            self.assertIsNone(self.lftp.status())  # error, count -> 1, unavailable
            self.assertIsNone(self.lftp.status())  # error, count -> 2, unavailable

