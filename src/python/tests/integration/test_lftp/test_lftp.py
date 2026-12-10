import grp
import logging
import os
import shutil
import sys
import tempfile
import unittest
from filecmp import dircmp

import pytest

from tests.utils import TestUtils
from lftp import Lftp


_TEST_GROUP = "testgroup"


class TestLftp(unittest.TestCase):
    temp_dir = None

    @classmethod
    def setUpClass(cls):
        # Create a temp directory
        TestLftp.temp_dir = tempfile.mkdtemp(prefix="test_lftp_")

        # Allow group access for the seedsyncarrtest account via testgroup
        gid = grp.getgrnam(_TEST_GROUP).gr_gid
        os.chown(TestLftp.temp_dir, -1, gid)
        TestUtils.chmod_from_to(TestLftp.temp_dir, tempfile.gettempdir(), 0o775)

    @classmethod
    def tearDownClass(cls):
        # Cleanup
        shutil.rmtree(TestLftp.temp_dir)

    def setUp(self):
        os.mkdir(os.path.join(TestLftp.temp_dir, "remote"))
        os.mkdir(os.path.join(TestLftp.temp_dir, "local"))
        self.local_dir = os.path.join(TestLftp.temp_dir, "local")

        # Note: seedsyncarrtest account must be set up. See DeveloperReadme.md for details
        self.lftp = Lftp(address="localhost", port=22, user="seedsyncarrtest", password=None)
        self.lftp.set_base_remote_dir_path(os.path.join(TestLftp.temp_dir, "remote"))
        self.lftp.set_base_local_dir_path(self.local_dir)
        logger = logging.getLogger()
        logger.setLevel(logging.DEBUG)
        self._test_handler = logging.StreamHandler(sys.stdout)
        formatter = logging.Formatter("%(asctime)s - %(levelname)s - %(name)s - %(message)s")
        self._test_handler.setFormatter(formatter)
        logger.addHandler(self._test_handler)
        self.lftp.set_base_logger(logger)

        # Verbose logging
        self.lftp.set_verbose_logging(True)

    def tearDown(self):
        logging.getLogger().removeHandler(self._test_handler)
        self.lftp.exit()
        shutil.rmtree(os.path.join(TestLftp.temp_dir, "remote"))
        shutil.rmtree(os.path.join(TestLftp.temp_dir, "local"))

    def my_mkdir(self, *args):
        os.mkdir(os.path.join(TestLftp.temp_dir, "remote", *args))

    def my_touch(self, size: int, *args):
        path = os.path.join(TestLftp.temp_dir, "remote", *args)
        with open(path, 'wb') as f:
            f.write(bytearray(os.urandom(size)))

    def assert_local_equals_remote(self):
        dcmp = dircmp(os.path.join(TestLftp.temp_dir, "remote"),
                      os.path.join(TestLftp.temp_dir, "local"))
        self.assertFalse(dcmp.left_only)
        self.assertFalse(dcmp.right_only)
        self.assertFalse(dcmp.diff_files)

    @pytest.mark.timeout(5)
    def test_download_1(self):
        """File names with single quotes"""
        self.lftp.num_parallel_jobs = 2
        self.lftp.rate_limit = 300

        self.my_mkdir("aaa'aaa")
        self.my_touch(128, "aaa'aaa", "aa'aa'aa.txt")
        self.my_touch(256, "b''b''b.txt")
        self.my_mkdir("c'c'c'c")
        self.my_touch(100, "c'c'c'c", "c'''c.txt")
        self.my_touch(200, "d'''d.txt")

        self.lftp.queue("aaa'aaa", True, self.local_dir)
        self.lftp.queue("b''b''b.txt", False, self.local_dir)
        self.lftp.queue("c'c'c'c", True, self.local_dir)
        self.lftp.queue("d'''d.txt", False, self.local_dir)

        # Wait until all downloads are done
        while self.lftp.status():
            pass

        self.assert_local_equals_remote()

    @pytest.mark.timeout(5)
    def test_download_2(self):
        """File names with double quotes"""
        self.lftp.num_parallel_jobs = 2
        self.lftp.rate_limit = 300

        self.my_mkdir("aaa\"aaa")
        self.my_touch(128, "aaa\"aaa", "aa\"aa\"aa.txt")
        self.my_touch(256, "b\"\"b\"\"b.txt")
        self.my_mkdir("c\"c\"c\"c")
        self.my_touch(100, "c\"c\"c\"c", "c\"\"\"c.txt")
        self.my_touch(200, "d\"\"\"d.txt")

        self.lftp.queue("aaa\"aaa", True, self.local_dir)
        self.lftp.queue("b\"\"b\"\"b.txt", False, self.local_dir)
        self.lftp.queue("c\"c\"c\"c", True, self.local_dir)
        self.lftp.queue("d\"\"\"d.txt", False, self.local_dir)

        # Wait until all downloads are done
        while self.lftp.status():
            pass

        self.assert_local_equals_remote()

    @pytest.mark.timeout(5)
    def test_download_3(self):
        """File names with quotes and spaces"""
        self.lftp.num_parallel_jobs = 2
        self.lftp.rate_limit = 300

        self.my_mkdir("a' aa\"aaa")
        self.my_touch(128, "a' aa\"aaa", "aa\"a ' a\"aa.txt")
        self.my_touch(256, "\"b ' \"b\" ' \"b.txt")
        self.my_mkdir("'c\" c \" 'c' \"c\"")
        self.my_touch(100, "'c\" c \" 'c' \"c\"", "c' \" ' \" ' \"c.txt")
        self.my_touch(200, "d\" ' \" ' \"d.txt")

        self.lftp.queue("a' aa\"aaa", True, self.local_dir)
        self.lftp.queue("\"b ' \"b\" ' \"b.txt", False, self.local_dir)
        self.lftp.queue("'c\" c \" 'c' \"c\"", True, self.local_dir)
        self.lftp.queue("d\" ' \" ' \"d.txt", False, self.local_dir)

        # Wait until all downloads are done
        while self.lftp.status():
            pass

        self.assert_local_equals_remote()

    @pytest.mark.timeout(5)
    def test_download_4(self):
        """File names with ' -o '"""
        self.lftp.num_parallel_jobs = 2
        self.lftp.rate_limit = 300

        self.my_mkdir("a -o a")
        self.my_touch(128, "a -o a", "a -o a.txt")
        self.my_touch(256, "b -o b.txt")
        self.my_mkdir("c -o c")
        self.my_touch(100, "c -o c", "c -o c.txt")
        self.my_touch(200, "d -o d.txt")

        self.lftp.queue("a -o a", True, self.local_dir)
        self.lftp.queue("b -o b.txt", False, self.local_dir)
        self.lftp.queue("c -o c", True, self.local_dir)
        self.lftp.queue("d -o d.txt", False, self.local_dir)

        # Wait until all downloads are done
        while self.lftp.status():
            pass

        self.assert_local_equals_remote()
