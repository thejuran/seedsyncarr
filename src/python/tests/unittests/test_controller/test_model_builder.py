import logging
import sys
import unittest
from unittest.mock import patch
from datetime import datetime

from system import SystemFile
from lftp import LftpJobStatus
from model import ModelError, ModelFile, Model
from controller import ModelBuilder
from controller.extract import ExtractStatus
from common.bounded_ordered_set import BoundedOrderedSet


class TestModelBuilder(unittest.TestCase):
    def setUp(self):
        logger = logging.getLogger(TestModelBuilder.__name__)
        self._log_handler = logging.StreamHandler(sys.stdout)
        logger.addHandler(self._log_handler)
        logger.setLevel(logging.DEBUG)
        formatter = logging.Formatter("%(asctime)s - %(levelname)s - %(name)s - %(message)s")
        self._log_handler.setFormatter(formatter)
        self._logger = logger
        self.model_builder = ModelBuilder()
        self.model_builder.set_base_logger(logger)

    def tearDown(self):
        self._logger.removeHandler(self._log_handler)

    def __build_test_model_children_tree_1(self) -> Model:
        """Build a test model for children testing"""
        self.model_builder.clear()

        r_a = SystemFile("a", 1024, True)
        r_aa = SystemFile("aa", 512, False)
        r_a.add_child(r_aa)
        r_ab = SystemFile("ab", 512, False)
        r_a.add_child(r_ab)
        r_b = SystemFile("b", 3090, True)
        r_ba = SystemFile("ba", 2048, True)
        r_b.add_child(r_ba)
        r_baa = SystemFile("baa", 2048, False)
        r_ba.add_child(r_baa)
        r_bb = SystemFile("bb", 42, True)  # only in remote
        r_b.add_child(r_bb)
        r_bba = SystemFile("bba", 42, False)  # only in remote
        r_bb.add_child(r_bba)
        r_bd = SystemFile("bd", 1000, False)
        r_b.add_child(r_bd)
        r_c = SystemFile("c", 1234, False)  # only in remote
        r_d = SystemFile("d", 5678, True)  # only in remote
        r_da = SystemFile("da", 5678, False)  # only in remote
        r_d.add_child(r_da)

        l_a = SystemFile("a", 1024, True)
        l_aa = SystemFile("aa", 512, False)
        l_a.add_child(l_aa)
        l_ab = SystemFile("ab", 512, False)
        l_a.add_child(l_ab)
        l_b = SystemFile("b", 1611, True)
        l_ba = SystemFile("ba", 512, True)
        l_b.add_child(l_ba)
        l_baa = SystemFile("baa", 512, False)
        l_ba.add_child(l_baa)
        l_bc = SystemFile("bc", 99, True)  # only in local
        l_b.add_child(l_bc)
        l_bca = SystemFile("bca", 99, False)  # only in local
        l_bc.add_child(l_bca)
        l_bd = SystemFile("bd", 1000, False)
        l_b.add_child(l_bd)

        s_b = LftpJobStatus(0, LftpJobStatus.Type.MIRROR, LftpJobStatus.State.RUNNING, "b", "")
        s_b.total_transfer_state = LftpJobStatus.TransferState(1611, 3090, 52, 10, 1000)
        s_b.add_active_file_transfer_state("ba/baa", LftpJobStatus.TransferState(512, 2048, 25, 5, 500))
        s_c = LftpJobStatus(0, LftpJobStatus.Type.PGET, LftpJobStatus.State.QUEUED, "c", "")
        s_d = LftpJobStatus(0, LftpJobStatus.Type.MIRROR, LftpJobStatus.State.QUEUED, "d", "")

        self.model_builder.set_remote_files([r_a, r_b, r_c, r_d])
        self.model_builder.set_local_files([l_a, l_b])
        self.model_builder.set_lftp_statuses([s_b, s_c, s_d])
        return self.model_builder.build_model()

    def test_build_file_names(self):
        remote_files = [SystemFile("a", 0, False), SystemFile("b", 0, False)]
        local_files = [SystemFile("b", 0, False), SystemFile("c", 0, False)]
        statuses = [LftpJobStatus(0, LftpJobStatus.Type.PGET, LftpJobStatus.State.QUEUED, "b", ""),
                    LftpJobStatus(0, LftpJobStatus.Type.PGET, LftpJobStatus.State.QUEUED, "d", "")]
        self.model_builder.set_remote_files(remote_files)
        self.model_builder.set_local_files(local_files)
        self.model_builder.set_lftp_statuses(statuses)
        model = self.model_builder.build_model()
        self.assertEqual({"a", "b", "c", "d"}, model.get_file_names())

    def test_build_is_dir(self):
        # remote
        self.model_builder.clear()
        self.model_builder.set_remote_files([SystemFile("a", 0, False)])
        model = self.model_builder.build_model()
        self.assertEqual(False, model.get_file("a").is_dir)
        self.model_builder.clear()
        self.model_builder.set_remote_files([SystemFile("a", 0, True)])
        model = self.model_builder.build_model()
        self.assertEqual(True, model.get_file("a").is_dir)

        # local
        self.model_builder.clear()
        self.model_builder.set_local_files([SystemFile("a", 0, False)])
        model = self.model_builder.build_model()
        self.assertEqual(False, model.get_file("a").is_dir)
        self.model_builder.clear()
        self.model_builder.set_local_files([SystemFile("a", 0, True)])
        model = self.model_builder.build_model()
        self.assertEqual(True, model.get_file("a").is_dir)

        # statuses
        self.model_builder.clear()
        self.model_builder.set_lftp_statuses([
            LftpJobStatus(0, LftpJobStatus.Type.PGET, LftpJobStatus.State.QUEUED, "a", "")
        ])
        model = self.model_builder.build_model()
        self.assertEqual(False, model.get_file("a").is_dir)
        self.model_builder.clear()
        self.model_builder.set_lftp_statuses([
            LftpJobStatus(0, LftpJobStatus.Type.MIRROR, LftpJobStatus.State.QUEUED, "a", "")
        ])
        model = self.model_builder.build_model()
        self.assertEqual(True, model.get_file("a").is_dir)

        # all three
        self.model_builder.set_remote_files([SystemFile("a", 0, False)])
        self.model_builder.set_local_files([SystemFile("a", 0, False)])
        self.model_builder.set_lftp_statuses([
            LftpJobStatus(0, LftpJobStatus.Type.PGET, LftpJobStatus.State.QUEUED, "a", "")
        ])
        model = self.model_builder.build_model()
        self.assertEqual(False, model.get_file("a").is_dir)
        self.model_builder.set_remote_files([SystemFile("a", 0, True)])
        self.model_builder.set_local_files([SystemFile("a", 0, True)])
        self.model_builder.set_lftp_statuses([
            LftpJobStatus(0, LftpJobStatus.Type.MIRROR, LftpJobStatus.State.QUEUED, "a", "")
        ])
        model = self.model_builder.build_model()
        self.assertEqual(True, model.get_file("a").is_dir)

    def test_build_mismatch_is_dir(self):
        """Mismatching is_dir raises error"""
        # remote mismatches
        self.model_builder.clear()
        self.model_builder.set_remote_files([SystemFile("a", 0, True)])
        self.model_builder.set_local_files([SystemFile("a", 0, False)])
        self.model_builder.set_lftp_statuses([
            LftpJobStatus(0, LftpJobStatus.Type.PGET, LftpJobStatus.State.QUEUED, "a", "")
        ])
        with self.assertRaises(ModelError) as context:
            self.model_builder.build_model()
        self.assertTrue(str(context.exception).startswith("Mismatch in is_dir"))

        # local mismatches
        self.model_builder.clear()
        self.model_builder.set_remote_files([SystemFile("a", 0, False)])
        self.model_builder.set_local_files([SystemFile("a", 0, True)])
        self.model_builder.set_lftp_statuses([
            LftpJobStatus(0, LftpJobStatus.Type.PGET, LftpJobStatus.State.QUEUED, "a", "")
        ])
        with self.assertRaises(ModelError) as context:
            self.model_builder.build_model()
        self.assertTrue(str(context.exception).startswith("Mismatch in is_dir"))

        # status mismatches
        self.model_builder.clear()
        self.model_builder.set_remote_files([SystemFile("a", 0, False)])
        self.model_builder.set_local_files([SystemFile("a", 0, False)])
        self.model_builder.set_lftp_statuses([
            LftpJobStatus(0, LftpJobStatus.Type.MIRROR, LftpJobStatus.State.QUEUED, "a", "")
        ])
        with self.assertRaises(ModelError) as context:
            self.model_builder.build_model()
        self.assertTrue(str(context.exception).startswith("Mismatch in is_dir"))

        # extracting mismatches
        self.model_builder.clear()
        self.model_builder.set_remote_files([SystemFile("a", 0, False)])
        self.model_builder.set_local_files([SystemFile("a", 0, False)])
        self.model_builder.set_extract_statuses([ExtractStatus("a", True, ExtractStatus.State.EXTRACTING)])
        with self.assertRaises(ModelError) as context:
            self.model_builder.build_model()
        self.assertTrue(str(context.exception).startswith("Mismatch in is_dir between file and extract status"))

    def test_build_state(self):
        # Queued
        self.model_builder.clear()
        self.model_builder.set_remote_files([SystemFile("a", 0, False)])
        self.model_builder.set_local_files([SystemFile("a", 0, False)])
        self.model_builder.set_lftp_statuses([
            LftpJobStatus(0, LftpJobStatus.Type.PGET, LftpJobStatus.State.QUEUED, "a", "")
        ])
        model = self.model_builder.build_model()
        self.assertEqual(ModelFile.State.QUEUED, model.get_file("a").state)

        # Downloading
        self.model_builder.clear()
        self.model_builder.set_remote_files([SystemFile("a", 0, False)])
        self.model_builder.set_local_files([SystemFile("a", 0, False)])
        self.model_builder.set_lftp_statuses([
            LftpJobStatus(0, LftpJobStatus.Type.PGET, LftpJobStatus.State.RUNNING, "a", "")
        ])
        model = self.model_builder.build_model()
        self.assertEqual(ModelFile.State.DOWNLOADING, model.get_file("a").state)

        # Default
        self.model_builder.clear()
        self.model_builder.set_remote_files([SystemFile("a", 100, False)])
        self.model_builder.set_local_files([SystemFile("a", 0, False)])
        model = self.model_builder.build_model()
        self.assertEqual(ModelFile.State.DEFAULT, model.get_file("a").state)

        # Default - local only
        self.model_builder.clear()
        self.model_builder.set_local_files([SystemFile("a", 100, False)])
        model = self.model_builder.build_model()
        self.assertEqual(ModelFile.State.DEFAULT, model.get_file("a").state)

        # Downloaded
        self.model_builder.clear()
        self.model_builder.set_remote_files([SystemFile("a", 100, False)])
        self.model_builder.set_local_files([SystemFile("a", 100, False)])
        model = self.model_builder.build_model()
        self.assertEqual(ModelFile.State.DOWNLOADED, model.get_file("a").state)

        # Deleted
        self.model_builder.clear()
        self.model_builder.set_remote_files([SystemFile("a", 100, False)])
        self.model_builder.set_downloaded_files(BoundedOrderedSet(iterable=["a"]))
        model = self.model_builder.build_model()
        self.assertEqual(ModelFile.State.DELETED, model.get_file("a").state)

        # Deleted but Queued
        self.model_builder.clear()
        self.model_builder.set_remote_files([SystemFile("a", 100, False)])
        self.model_builder.set_downloaded_files(BoundedOrderedSet(iterable=["a"]))
        self.model_builder.set_lftp_statuses([
            LftpJobStatus(0, LftpJobStatus.Type.PGET, LftpJobStatus.State.QUEUED, "a", "")
        ])
        model = self.model_builder.build_model()
        self.assertEqual(ModelFile.State.QUEUED, model.get_file("a").state)

        # Deleted but Downloading
        self.model_builder.clear()
        self.model_builder.set_remote_files([SystemFile("a", 100, False)])
        self.model_builder.set_downloaded_files(BoundedOrderedSet(iterable=["a"]))
        self.model_builder.set_lftp_statuses([
            LftpJobStatus(0, LftpJobStatus.Type.PGET, LftpJobStatus.State.RUNNING, "a", "")
        ])
        model = self.model_builder.build_model()
        self.assertEqual(ModelFile.State.DOWNLOADING, model.get_file("a").state)

        # Deleted, then partially Downloaded
        self.model_builder.clear()
        self.model_builder.set_remote_files([SystemFile("a", 100, False)])
        self.model_builder.set_local_files([SystemFile("a", 50, False)])
        self.model_builder.set_downloaded_files(BoundedOrderedSet(iterable=["a"]))
        model = self.model_builder.build_model()
        self.assertEqual(ModelFile.State.DEFAULT, model.get_file("a").state)

        # Downloaded, and Extracting
        self.model_builder.clear()
        self.model_builder.set_remote_files([SystemFile("a", 100, False)])
        self.model_builder.set_local_files([SystemFile("a", 100, False)])
        self.model_builder.set_extract_statuses([ExtractStatus("a", False, ExtractStatus.State.EXTRACTING)])
        model = self.model_builder.build_model()
        self.assertEqual(ModelFile.State.EXTRACTING, model.get_file("a").state)

        # Local-only, and Extracting
        self.model_builder.clear()
        self.model_builder.set_local_files([SystemFile("a", 100, False)])
        self.model_builder.set_extract_statuses([ExtractStatus("a", False, ExtractStatus.State.EXTRACTING)])
        model = self.model_builder.build_model()
        self.assertEqual(ModelFile.State.EXTRACTING, model.get_file("a").state)

        # Remote-only, and Extracting (unexpected: should fall-back to Default)
        self.model_builder.clear()
        self.model_builder.set_remote_files([SystemFile("a", 100, False)])
        self.model_builder.set_extract_statuses([ExtractStatus("a", False, ExtractStatus.State.EXTRACTING)])
        model = self.model_builder.build_model()
        self.assertEqual(ModelFile.State.DEFAULT, model.get_file("a").state)

        # Extracting and Downloading/Queued (unexpected: should ignore Extracting)
        self.model_builder.clear()
        self.model_builder.set_remote_files([SystemFile("a", 100, False)])
        self.model_builder.set_local_files([SystemFile("a", 50, False)])
        self.model_builder.set_lftp_statuses([
            LftpJobStatus(0, LftpJobStatus.Type.PGET, LftpJobStatus.State.RUNNING, "a", "")
        ])
        self.model_builder.set_extract_statuses([ExtractStatus("a", False, ExtractStatus.State.EXTRACTING)])
        model = self.model_builder.build_model()
        self.assertEqual(ModelFile.State.DOWNLOADING, model.get_file("a").state)

        # Extracting and Deleted (unexpected: should ignore Extracting)
        self.model_builder.clear()
        self.model_builder.set_remote_files([SystemFile("a", 100, False)])
        self.model_builder.set_downloaded_files(BoundedOrderedSet(iterable=["a"]))
        self.model_builder.set_extract_statuses([ExtractStatus("a", False, ExtractStatus.State.EXTRACTING)])
        model = self.model_builder.build_model()
        self.assertEqual(ModelFile.State.DELETED, model.get_file("a").state)

        # Downloaded+Extracted, but extracting again
        self.model_builder.clear()
        self.model_builder.set_remote_files([SystemFile("a", 100, False)])
        self.model_builder.set_local_files([SystemFile("a", 100, False)])
        self.model_builder.set_downloaded_files(BoundedOrderedSet(iterable=["a"]))
        self.model_builder.set_extracted_files({"a"})
        self.model_builder.set_extract_statuses([ExtractStatus("a", False, ExtractStatus.State.EXTRACTING)])
        model = self.model_builder.build_model()
        self.assertEqual(ModelFile.State.EXTRACTING, model.get_file("a").state)

        # Downloaded, and Extracted
        self.model_builder.clear()
        self.model_builder.set_remote_files([SystemFile("a", 100, False)])
        self.model_builder.set_local_files([SystemFile("a", 100, False)])
        self.model_builder.set_extracted_files({"a"})
        model = self.model_builder.build_model()
        self.assertEqual(ModelFile.State.EXTRACTED, model.get_file("a").state)

        # Local-only, and Extracted
        self.model_builder.clear()
        self.model_builder.set_local_files([SystemFile("a", 100, False)])
        self.model_builder.set_extracted_files({"a"})
        model = self.model_builder.build_model()
        self.assertEqual(ModelFile.State.DEFAULT, model.get_file("a").state)

        # Remote-only, and Extracted
        self.model_builder.clear()
        self.model_builder.set_remote_files([SystemFile("a", 100, False)])
        self.model_builder.set_extracted_files({"a"})
        model = self.model_builder.build_model()
        self.assertEqual(ModelFile.State.DEFAULT, model.get_file("a").state)

        # Extracted, but Downloading/Queued (possible after deletion)
        self.model_builder.clear()
        self.model_builder.set_remote_files([SystemFile("a", 100, False)])
        self.model_builder.set_local_files([SystemFile("a", 50, False)])
        self.model_builder.set_lftp_statuses([
            LftpJobStatus(0, LftpJobStatus.Type.PGET, LftpJobStatus.State.RUNNING, "a", "")
        ])
        self.model_builder.set_extracted_files({"a"})
        model = self.model_builder.build_model()
        self.assertEqual(ModelFile.State.DOWNLOADING, model.get_file("a").state)

        # Extracted and Deleted
        self.model_builder.clear()
        self.model_builder.set_remote_files([SystemFile("a", 100, False)])
        self.model_builder.set_downloaded_files(BoundedOrderedSet(iterable=["a"]))
        self.model_builder.set_extracted_files({"a"})
        model = self.model_builder.build_model()
        self.assertEqual(ModelFile.State.DELETED, model.get_file("a").state)

    def test_build_remote_size(self):
        self.model_builder.set_remote_files([SystemFile("a", 42, False)])
        model = self.model_builder.build_model()
        self.assertEqual(42, model.get_file("a").remote_size)

        self.model_builder.clear()
        self.model_builder.set_local_files([SystemFile("a", 42, False)])
        model = self.model_builder.build_model()
        self.assertEqual(None, model.get_file("a").remote_size)

        self.model_builder.clear()
        self.model_builder.set_lftp_statuses([
            LftpJobStatus(0, LftpJobStatus.Type.PGET, LftpJobStatus.State.QUEUED, "a", "")
        ])
        model = self.model_builder.build_model()
        self.assertEqual(None, model.get_file("a").remote_size)

    def test_build_remote_size_from_status_is_ignored(self):
        self.model_builder.set_remote_files([SystemFile("a", 42, False)])
        s = LftpJobStatus(0, LftpJobStatus.Type.PGET, LftpJobStatus.State.RUNNING, "a", "")
        s.total_transfer_state = LftpJobStatus.TransferState(None, 12345, None, None, None)
        self.model_builder.set_lftp_statuses([s])
        model = self.model_builder.build_model()
        self.assertEqual(42, model.get_file("a").remote_size)

    def test_build_local_size(self):
        self.model_builder.set_local_files([SystemFile("a", 42, False)])
        model = self.model_builder.build_model()
        self.assertEqual(42, model.get_file("a").local_size)

        self.model_builder.clear()
        self.model_builder.set_remote_files([SystemFile("a", 42, False)])
        model = self.model_builder.build_model()
        self.assertEqual(None, model.get_file("a").local_size)

        self.model_builder.clear()
        self.model_builder.set_lftp_statuses([
            LftpJobStatus(0, LftpJobStatus.Type.PGET, LftpJobStatus.State.QUEUED, "a", "")
        ])
        model = self.model_builder.build_model()
        self.assertEqual(None, model.get_file("a").local_size)

    def test_build_local_size_from_status_is_ignored(self):
        self.model_builder.set_local_files([SystemFile("a", 42, False)])
        s = LftpJobStatus(0, LftpJobStatus.Type.PGET, LftpJobStatus.State.RUNNING, "a", "")
        s.total_transfer_state = LftpJobStatus.TransferState(12345, 1000, 0.25, None, None)
        self.model_builder.set_lftp_statuses([s])
        model = self.model_builder.build_model()
        self.assertEqual(42, model.get_file("a").local_size)

    def test_build_local_size_downloading(self):
        self.model_builder.set_local_files([SystemFile("a", 42, False)])
        self.model_builder.set_active_files([SystemFile("a", 99, False)])
        s = LftpJobStatus(0, LftpJobStatus.Type.PGET, LftpJobStatus.State.RUNNING, "a", "")
        s.total_transfer_state = LftpJobStatus.TransferState(12345, 1000, 0.25, None, None)
        self.model_builder.set_lftp_statuses([s])
        model = self.model_builder.build_model()
        self.assertEqual(99, model.get_file("a").local_size)

    def test_build_downloading_state_is_retained(self):
        # downloading files latest info should be retained even after
        # they have stopped downloading
        self.model_builder.set_local_files([SystemFile("a", 42, False)])
        self.model_builder.set_active_files([SystemFile("a", 99, False)])
        s = LftpJobStatus(0, LftpJobStatus.Type.PGET, LftpJobStatus.State.RUNNING, "a", "")
        s.total_transfer_state = LftpJobStatus.TransferState(12345, 1000, 0.25, None, None)
        self.model_builder.set_lftp_statuses([s])
        model = self.model_builder.build_model()
        self.assertEqual(99, model.get_file("a").local_size)

        # set active files to empty
        self.model_builder.set_active_files([])
        s = LftpJobStatus(0, LftpJobStatus.Type.PGET, LftpJobStatus.State.RUNNING, "a", "")
        s.total_transfer_state = LftpJobStatus.TransferState(12345, 1000, 0.25, None, None)
        self.model_builder.set_lftp_statuses([s])
        model = self.model_builder.build_model()
        self.assertEqual(99, model.get_file("a").local_size)

    def test_build_downloading_speed(self):
        s = LftpJobStatus(0, LftpJobStatus.Type.PGET, LftpJobStatus.State.RUNNING, "a", "")
        s.total_transfer_state = LftpJobStatus.TransferState(None, None, None, 1234, None)
        self.model_builder.set_lftp_statuses([s])
        model = self.model_builder.build_model()
        self.assertEqual(1234, model.get_file("a").downloading_speed)

        self.model_builder.clear()
        s = LftpJobStatus(0, LftpJobStatus.Type.PGET, LftpJobStatus.State.RUNNING, "a", "")
        self.model_builder.set_lftp_statuses([s])
        model = self.model_builder.build_model()
        self.assertEqual(None, model.get_file("a").downloading_speed)

        self.model_builder.clear()
        self.model_builder.set_local_files([SystemFile("a", 42, False)])
        model = self.model_builder.build_model()
        self.assertEqual(None, model.get_file("a").downloading_speed)

        self.model_builder.clear()
        self.model_builder.set_remote_files([SystemFile("a", 42, False)])
        model = self.model_builder.build_model()
        self.assertEqual(None, model.get_file("a").downloading_speed)

    def test_build_eta(self):
        s = LftpJobStatus(0, LftpJobStatus.Type.PGET, LftpJobStatus.State.RUNNING, "a", "")
        s.total_transfer_state = LftpJobStatus.TransferState(None, None, None, None, 4567)
        self.model_builder.set_lftp_statuses([s])
        model = self.model_builder.build_model()
        self.assertEqual(4567, model.get_file("a").eta)

        self.model_builder.clear()
        s = LftpJobStatus(0, LftpJobStatus.Type.PGET, LftpJobStatus.State.RUNNING, "a", "")
        self.model_builder.set_lftp_statuses([s])
        model = self.model_builder.build_model()
        self.assertEqual(None, model.get_file("a").eta)

        self.model_builder.clear()
        self.model_builder.set_local_files([SystemFile("a", 42, False)])
        model = self.model_builder.build_model()
        self.assertEqual(None, model.get_file("a").eta)

        self.model_builder.clear()
        self.model_builder.set_remote_files([SystemFile("a", 42, False)])
        model = self.model_builder.build_model()
        self.assertEqual(None, model.get_file("a").eta)

    def test_build_estimated_eta(self):
        s = LftpJobStatus(0, LftpJobStatus.Type.PGET, LftpJobStatus.State.RUNNING, "a", "")
        s.total_transfer_state = LftpJobStatus.TransferState(None, None, None, 100, None)
        self.model_builder.set_lftp_statuses([s])
        self.model_builder.set_remote_files([SystemFile("a", 2000, False)])
        self.model_builder.set_local_files([SystemFile("a", 1000, False)])
        model = self.model_builder.build_model()
        self.assertEqual(10, model.get_file("a").eta)

        # round up
        self.model_builder.clear()
        s = LftpJobStatus(0, LftpJobStatus.Type.PGET, LftpJobStatus.State.RUNNING, "a", "")
        s.total_transfer_state = LftpJobStatus.TransferState(None, None, None, 133, None)
        self.model_builder.set_lftp_statuses([s])
        self.model_builder.set_remote_files([SystemFile("a", 2000, False)])
        self.model_builder.set_local_files([SystemFile("a", 1000, False)])
        model = self.model_builder.build_model()
        self.assertEqual(8, model.get_file("a").eta)

        # round up
        self.model_builder.clear()
        s = LftpJobStatus(0, LftpJobStatus.Type.PGET, LftpJobStatus.State.RUNNING, "a", "")
        s.total_transfer_state = LftpJobStatus.TransferState(None, None, None, 133, None)
        self.model_builder.set_lftp_statuses([s])
        self.model_builder.set_remote_files([SystemFile("a", 2000, False)])
        self.model_builder.set_local_files([SystemFile("a", 1999, False)])
        model = self.model_builder.build_model()
        self.assertEqual(1, model.get_file("a").eta)

        # zero downloading speed
        self.model_builder.clear()
        s = LftpJobStatus(0, LftpJobStatus.Type.PGET, LftpJobStatus.State.RUNNING, "a", "")
        s.total_transfer_state = LftpJobStatus.TransferState(None, None, None, 0, None)
        self.model_builder.set_lftp_statuses([s])
        self.model_builder.set_remote_files([SystemFile("a", 2000, False)])
        self.model_builder.set_local_files([SystemFile("a", 1000, False)])
        model = self.model_builder.build_model()
        self.assertEqual(None, model.get_file("a").eta)

        # finished
        self.model_builder.clear()
        s = LftpJobStatus(0, LftpJobStatus.Type.PGET, LftpJobStatus.State.RUNNING, "a", "")
        s.total_transfer_state = LftpJobStatus.TransferState(None, None, None, 200, None)
        self.model_builder.set_lftp_statuses([s])
        self.model_builder.set_remote_files([SystemFile("a", 2000, False)])
        self.model_builder.set_local_files([SystemFile("a", 2000, False)])
        model = self.model_builder.build_model()
        self.assertEqual(0, model.get_file("a").eta)

        # local size larger than remote
        self.model_builder.clear()
        s = LftpJobStatus(0, LftpJobStatus.Type.PGET, LftpJobStatus.State.RUNNING, "a", "")
        s.total_transfer_state = LftpJobStatus.TransferState(None, None, None, 200, None)
        self.model_builder.set_lftp_statuses([s])
        self.model_builder.set_remote_files([SystemFile("a", 2000, False)])
        self.model_builder.set_local_files([SystemFile("a", 3000, False)])
        model = self.model_builder.build_model()
        self.assertEqual(0, model.get_file("a").eta)

    def test_build_estimated_eta_remote_size_none(self):
        """_estimate_root_eta returns None (no crash) when remote_size is None (CRASH-02)."""
        # Simulate: file is DOWNLOADING (has LFTP RUNNING status with speed) but
        # remote scanner has not returned size info yet (remote_size stays None from ModelFile init)
        s = LftpJobStatus(0, LftpJobStatus.Type.PGET, LftpJobStatus.State.RUNNING, "a", "")
        s.total_transfer_state = LftpJobStatus.TransferState(None, None, None, 100, None)
        self.model_builder.set_lftp_statuses([s])
        self.model_builder.set_local_files([SystemFile("a", 1000, False)])
        # No remote file set -> remote_size will be None on the ModelFile
        model = self.model_builder.build_model()
        # Must not crash with TypeError; eta should remain None
        self.assertIsNone(model.get_file("a").eta)

    def test_build_children_names(self):
        model = self.__build_test_model_children_tree_1()
        self.assertEqual({"a", "b", "c", "d"}, model.get_file_names())
        m_a_ch = {m.name: m for m in model.get_file("a").get_children()}
        self.assertEqual({"aa", "ab"}, m_a_ch.keys())
        m_b_ch = {m.name: m for m in model.get_file("b").get_children()}
        self.assertEqual({"ba", "bb", "bc", "bd"}, m_b_ch.keys())
        m_ba_ch = {m.name: m for m in m_b_ch["ba"].get_children()}
        self.assertEqual({"baa"}, m_ba_ch.keys())
        m_baa_ch = {m.name: m for m in m_ba_ch["baa"].get_children()}
        self.assertEqual(0, len(m_baa_ch.keys()))
        m_bb_ch = {m.name: m for m in m_b_ch["bb"].get_children()}
        self.assertEqual({"bba"}, m_bb_ch.keys())
        m_bba_ch = {m.name: m for m in m_bb_ch["bba"].get_children()}
        self.assertEqual(0, len(m_bba_ch.keys()))
        m_bc_ch = {m.name: m for m in m_b_ch["bc"].get_children()}
        self.assertEqual({"bca"}, m_bc_ch.keys())
        m_bca_ch = {m.name: m for m in m_bc_ch["bca"].get_children()}
        self.assertEqual(0, len(m_bca_ch.keys()))
        m_c_ch = {m.name: m for m in model.get_file("c").get_children()}
        self.assertEqual(0, len(m_c_ch.keys()))
        m_d_ch = {m.name: m for m in model.get_file("d").get_children()}
        self.assertEqual({"da"}, m_d_ch.keys())
        m_da_ch = {m.name: m for m in m_d_ch["da"].get_children()}
        self.assertEqual(0, len(m_da_ch.keys()))

    def test_build_children_is_dir(self):
        model = self.__build_test_model_children_tree_1()
        m_a = model.get_file("a")
        self.assertEqual(True, m_a.is_dir)
        m_a_ch = {m.name: m for m in model.get_file("a").get_children()}
        m_aa = m_a_ch["aa"]
        self.assertEqual(False, m_aa.is_dir)
        m_ab = m_a_ch["ab"]
        self.assertEqual(False, m_ab.is_dir)
        m_b = model.get_file("b")
        self.assertEqual(True, m_b.is_dir)
        m_b_ch = {m.name: m for m in model.get_file("b").get_children()}
        m_ba = m_b_ch["ba"]
        self.assertEqual(True, m_ba.is_dir)
        m_baa = m_ba.get_children()[0]
        self.assertEqual(False, m_baa.is_dir)
        m_bb = m_b_ch["bb"]
        self.assertEqual(True, m_bb.is_dir)
        m_bba = m_bb.get_children()[0]
        self.assertEqual(False, m_bba.is_dir)
        m_bc = m_b_ch["bc"]
        self.assertEqual(True, m_bc.is_dir)
        m_bca = m_bc.get_children()[0]
        self.assertEqual(False, m_bca.is_dir)
        m_bd = m_b_ch["bd"]
        self.assertEqual(False, m_bd.is_dir)
        m_c = model.get_file("c")
        self.assertEqual(False, m_c.is_dir)
        m_d = model.get_file("d")
        self.assertEqual(True, m_d.is_dir)
        m_d_ch = {m.name: m for m in model.get_file("d").get_children()}
        m_da = m_d_ch["da"]
        self.assertEqual(False, m_da.is_dir)

    def test_build_children_mismatch_is_dir(self):
        """Mismatching is_dir in a child raises error"""
        r_a = SystemFile("a", 0, True)
        r_aa = SystemFile("aa", 0, True)
        r_a.add_child(r_aa)
        l_a = SystemFile("a", 0, True)
        l_aa = SystemFile("aa", 0, False)
        l_a.add_child(l_aa)
        self.model_builder.set_remote_files([r_a])
        self.model_builder.set_local_files([l_a])
        with self.assertRaises(ModelError) as context:
            self.model_builder.build_model()
        self.assertTrue(str(context.exception).startswith("Mismatch in is_dir between child"))

    def test_build_children_sizes(self):
        model = self.__build_test_model_children_tree_1()
        m_a = model.get_file("a")
        self.assertEqual((1024, 1024, 1024), (m_a.remote_size, m_a.local_size, m_a.transferred_size))
        m_a_ch = {m.name: m for m in model.get_file("a").get_children()}
        m_aa = m_a_ch["aa"]
        self.assertEqual((512, 512, 512), (m_aa.remote_size, m_aa.local_size, m_aa.transferred_size))
        m_ab = m_a_ch["ab"]
        self.assertEqual((512, 512, 512), (m_ab.remote_size, m_ab.local_size, m_ab.transferred_size))
        m_b = model.get_file("b")
        self.assertEqual((3090, 1611, 1512), (m_b.remote_size, m_b.local_size, m_b.transferred_size))
        m_b_ch = {m.name: m for m in model.get_file("b").get_children()}
        m_ba = m_b_ch["ba"]
        self.assertEqual((2048, 512, 512), (m_ba.remote_size, m_ba.local_size, m_ba.transferred_size))
        m_baa = m_ba.get_children()[0]
        self.assertEqual((2048, 512, 512), (m_baa.remote_size, m_baa.local_size, m_baa.transferred_size))
        m_bb = m_b_ch["bb"]
        self.assertEqual((42, None, None), (m_bb.remote_size, m_bb.local_size, m_bb.transferred_size))
        m_bba = m_bb.get_children()[0]
        self.assertEqual((42, None, None), (m_bba.remote_size, m_bba.local_size, m_bba.transferred_size))
        m_bc = m_b_ch["bc"]
        self.assertEqual((None, 99, None), (m_bc.remote_size, m_bc.local_size, m_bc.transferred_size))
        m_bca = m_bc.get_children()[0]
        self.assertEqual((None, 99, None), (m_bca.remote_size, m_bca.local_size, m_bca.transferred_size))
        m_bd = m_b_ch["bd"]
        self.assertEqual((1000, 1000, 1000), (m_bd.remote_size, m_bd.local_size, m_bd.transferred_size))
        m_c = model.get_file("c")
        self.assertEqual((1234, None, None), (m_c.remote_size, m_c.local_size, m_c.transferred_size))
        m_d = model.get_file("d")
        self.assertEqual((5678, None, None), (m_d.remote_size, m_d.local_size, m_d.transferred_size))
        m_d_ch = {m.name: m for m in model.get_file("d").get_children()}
        m_da = m_d_ch["da"]
        self.assertEqual((5678, None, None), (m_da.remote_size, m_da.local_size, m_da.transferred_size))

    def test_build_children_state_default(self):
        """File only exists remotely"""
        r_a = SystemFile("a", 300, True)
        r_aa = SystemFile("aa", 100, True)
        r_a.add_child(r_aa)
        r_aaa = SystemFile("aaa", 100, False)
        r_aa.add_child(r_aaa)
        r_ab = SystemFile("ab", 200, False)
        r_a.add_child(r_ab)

        self.model_builder.set_remote_files([r_a])
        model = self.model_builder.build_model()
        m_a = model.get_file("a")
        self.assertEqual(ModelFile.State.DEFAULT, m_a.state)
        m_a_ch = {m.name: m for m in model.get_file("a").get_children()}
        m_aa = m_a_ch["aa"]
        self.assertEqual(ModelFile.State.DEFAULT, m_aa.state)
        m_aaa = m_aa.get_children()[0]
        self.assertEqual(ModelFile.State.DEFAULT, m_aaa.state)
        m_ab = m_a_ch["ab"]
        self.assertEqual(ModelFile.State.DEFAULT, m_ab.state)

    def test_build_children_state_default_partial(self):
        """File is partially downloaded"""
        r_a = SystemFile("a", 300, True)
        r_aa = SystemFile("aa", 100, True)
        r_a.add_child(r_aa)
        r_aaa = SystemFile("aaa", 100, False)
        r_aa.add_child(r_aaa)
        r_ab = SystemFile("ab", 200, False)
        r_a.add_child(r_ab)

        l_a = SystemFile("a", 150, True)
        l_aa = SystemFile("aa", 50, True)
        l_a.add_child(l_aa)
        l_aaa = SystemFile("aaa", 50, False)
        l_aa.add_child(l_aaa)
        l_ab = SystemFile("ab", 100, False)
        l_a.add_child(l_ab)

        self.model_builder.set_remote_files([r_a])
        self.model_builder.set_local_files([l_a])
        model = self.model_builder.build_model()
        m_a = model.get_file("a")
        self.assertEqual(ModelFile.State.DEFAULT, m_a.state)
        m_a_ch = {m.name: m for m in model.get_file("a").get_children()}
        m_aa = m_a_ch["aa"]
        self.assertEqual(ModelFile.State.DEFAULT, m_aa.state)
        m_aaa = m_aa.get_children()[0]
        self.assertEqual(ModelFile.State.DEFAULT, m_aaa.state)
        m_ab = m_a_ch["ab"]
        self.assertEqual(ModelFile.State.DEFAULT, m_ab.state)

    def test_build_children_state_default_extra(self):
        """File only exists locally"""
        l_a = SystemFile("a", 150, True)
        l_aa = SystemFile("aa", 50, True)
        l_a.add_child(l_aa)
        l_aaa = SystemFile("aaa", 50, False)
        l_aa.add_child(l_aaa)
        l_ab = SystemFile("ab", 100, False)
        l_a.add_child(l_ab)

        self.model_builder.set_local_files([l_a])
        model = self.model_builder.build_model()
        m_a = model.get_file("a")
        self.assertEqual(ModelFile.State.DEFAULT, m_a.state)
        m_a_ch = {m.name: m for m in model.get_file("a").get_children()}
        m_aa = m_a_ch["aa"]
        self.assertEqual(ModelFile.State.DEFAULT, m_aa.state)
        m_aaa = m_aa.get_children()[0]
        self.assertEqual(ModelFile.State.DEFAULT, m_aaa.state)
        m_ab = m_a_ch["ab"]
        self.assertEqual(ModelFile.State.DEFAULT, m_ab.state)

    def test_build_children_state_downloaded_full(self):
        r_a = SystemFile("a", 300, True)
        r_aa = SystemFile("aa", 100, True)
        r_a.add_child(r_aa)
        r_aaa = SystemFile("aaa", 100, False)
        r_aa.add_child(r_aaa)
        r_ab = SystemFile("ab", 200, False)
        r_a.add_child(r_ab)

        l_a = SystemFile("a", 300, True)
        l_aa = SystemFile("aa", 100, True)
        l_a.add_child(l_aa)
        l_aaa = SystemFile("aaa", 100, False)
        l_aa.add_child(l_aaa)
        l_ab = SystemFile("ab", 200, False)
        l_a.add_child(l_ab)

        self.model_builder.set_remote_files([r_a])
        self.model_builder.set_local_files([l_a])

        model = self.model_builder.build_model()
        m_a = model.get_file("a")
        self.assertEqual(ModelFile.State.DOWNLOADED, m_a.state)
        m_a_ch = {m.name: m for m in model.get_file("a").get_children()}
        m_aa = m_a_ch["aa"]
        self.assertEqual(ModelFile.State.DEFAULT, m_aa.state)
        m_aaa = m_aa.get_children()[0]
        self.assertEqual(ModelFile.State.DOWNLOADED, m_aaa.state)
        m_ab = m_a_ch["ab"]
        self.assertEqual(ModelFile.State.DOWNLOADED, m_ab.state)

    def test_build_children_state_downloaded_full_extra(self):
        """Fully downloaded but with an extra local-only file"""
        r_a = SystemFile("a", 300, True)
        r_aa = SystemFile("aa", 100, True)
        r_a.add_child(r_aa)
        r_aaa = SystemFile("aaa", 100, False)
        r_aa.add_child(r_aaa)
        r_ab = SystemFile("ab", 200, False)
        r_a.add_child(r_ab)

        l_a = SystemFile("a", 400, True)
        l_aa = SystemFile("aa", 100, True)
        l_a.add_child(l_aa)
        l_aaa = SystemFile("aaa", 100, False)
        l_aa.add_child(l_aaa)
        l_ab = SystemFile("ab", 200, False)
        l_a.add_child(l_ab)
        l_ac = SystemFile("ac", 100, True)  # local only
        l_a.add_child(l_ac)
        l_aca = SystemFile("aca", 100, False)  # local only
        l_ac.add_child(l_aca)

        self.model_builder.set_remote_files([r_a])
        self.model_builder.set_local_files([l_a])

        model = self.model_builder.build_model()
        m_a = model.get_file("a")
        self.assertEqual(ModelFile.State.DOWNLOADED, m_a.state)
        m_a_ch = {m.name: m for m in model.get_file("a").get_children()}
        m_aa = m_a_ch["aa"]
        self.assertEqual(ModelFile.State.DEFAULT, m_aa.state)
        m_aaa = m_aa.get_children()[0]
        self.assertEqual(ModelFile.State.DOWNLOADED, m_aaa.state)
        m_ab = m_a_ch["ab"]
        self.assertEqual(ModelFile.State.DOWNLOADED, m_ab.state)
        l_ac = SystemFile("ac", 100, True)  # local only
        l_a.add_child(l_ac)
        l_aca = SystemFile("aca", 100, False)  # local only
        l_ac.add_child(l_aca)

    def test_build_children_state_downloaded_partial(self):
        r_a = SystemFile("a", 300, True)
        r_aa = SystemFile("aa", 100, True)
        r_a.add_child(r_aa)
        r_aaa = SystemFile("aaa", 100, False)
        r_aa.add_child(r_aaa)
        r_ab = SystemFile("ab", 200, False)
        r_a.add_child(r_ab)

        l_a = SystemFile("a", 250, True)
        l_aa = SystemFile("aa", 50, True)
        l_a.add_child(l_aa)
        l_aaa = SystemFile("aaa", 50, False)
        l_aa.add_child(l_aaa)
        l_ab = SystemFile("ab", 200, False)
        l_a.add_child(l_ab)

        self.model_builder.set_remote_files([r_a])
        self.model_builder.set_local_files([l_a])

        model = self.model_builder.build_model()
        m_a = model.get_file("a")
        self.assertEqual(ModelFile.State.DEFAULT, m_a.state)
        m_a_ch = {m.name: m for m in model.get_file("a").get_children()}
        m_aa = m_a_ch["aa"]
        self.assertEqual(ModelFile.State.DEFAULT, m_aa.state)
        m_aaa = m_aa.get_children()[0]
        self.assertEqual(ModelFile.State.DEFAULT, m_aaa.state)
        m_ab = m_a_ch["ab"]
        self.assertEqual(ModelFile.State.DOWNLOADED, m_ab.state)

    def test_build_children_state_downloaded_partial_extra(self):
        """Partially downloaded but with an extra local-only file"""
        r_a = SystemFile("a", 300, True)
        r_aa = SystemFile("aa", 100, True)
        r_a.add_child(r_aa)
        r_aaa = SystemFile("aaa", 100, False)
        r_aa.add_child(r_aaa)
        r_ab = SystemFile("ab", 200, False)
        r_a.add_child(r_ab)

        l_a = SystemFile("a", 350, True)
        l_aa = SystemFile("aa", 50, True)
        l_a.add_child(l_aa)
        l_aaa = SystemFile("aaa", 50, False)
        l_aa.add_child(l_aaa)
        l_ab = SystemFile("ab", 200, False)
        l_a.add_child(l_ab)
        l_ac = SystemFile("ac", 100, True)  # local only
        l_a.add_child(l_ac)
        l_aca = SystemFile("aca", 100, False)  # local only
        l_ac.add_child(l_aca)

        self.model_builder.set_remote_files([r_a])
        self.model_builder.set_local_files([l_a])

        model = self.model_builder.build_model()
        m_a = model.get_file("a")
        self.assertEqual(ModelFile.State.DEFAULT, m_a.state)
        m_a_ch = {m.name: m for m in model.get_file("a").get_children()}
        m_aa = m_a_ch["aa"]
        self.assertEqual(ModelFile.State.DEFAULT, m_aa.state)
        m_aaa = m_aa.get_children()[0]
        self.assertEqual(ModelFile.State.DEFAULT, m_aaa.state)
        m_ab = m_a_ch["ab"]
        self.assertEqual(ModelFile.State.DOWNLOADED, m_ab.state)
        m_ac = m_a_ch["ac"]
        self.assertEqual(ModelFile.State.DEFAULT, m_ac.state)
        m_aca = m_ac.get_children()[0]
        self.assertEqual(ModelFile.State.DEFAULT, m_aca.state)

    def test_build_children_state_queued(self):
        r_a = SystemFile("a", 0, True)
        r_aa = SystemFile("aa", 0, True)
        r_a.add_child(r_aa)
        r_aaa = SystemFile("aaa", 0, False)
        r_aa.add_child(r_aaa)
        r_ab = SystemFile("ab", 0, False)
        r_a.add_child(r_ab)
        s_a = LftpJobStatus(0, LftpJobStatus.Type.MIRROR, LftpJobStatus.State.QUEUED, "a", "")
        self.model_builder.set_remote_files([r_a])
        self.model_builder.set_lftp_statuses([s_a])

        model = self.model_builder.build_model()
        m_a = model.get_file("a")
        self.assertEqual(ModelFile.State.QUEUED, m_a.state)
        m_a_ch = {m.name: m for m in model.get_file("a").get_children()}
        m_aa = m_a_ch["aa"]
        self.assertEqual(ModelFile.State.DEFAULT, m_aa.state)
        m_aaa = m_aa.get_children()[0]
        self.assertEqual(ModelFile.State.QUEUED, m_aaa.state)
        m_ab = m_a_ch["ab"]
        self.assertEqual(ModelFile.State.QUEUED, m_ab.state)

    def test_build_children_state_downloading_1(self):
        # Child files are active
        r_a = SystemFile("a", 0, True)
        r_aa = SystemFile("aa", 0, True)
        r_a.add_child(r_aa)
        r_aaa = SystemFile("aaa", 0, False)
        r_aa.add_child(r_aaa)
        r_ab = SystemFile("ab", 0, False)
        r_a.add_child(r_ab)
        s_a = LftpJobStatus(0, LftpJobStatus.Type.MIRROR, LftpJobStatus.State.RUNNING, "a", "")
        s_a.add_active_file_transfer_state("aa/aaa", LftpJobStatus.TransferState(None, None, None, None, None))
        s_a.add_active_file_transfer_state("ab", LftpJobStatus.TransferState(None, None, None, None, None))
        self.model_builder.set_remote_files([r_a])
        self.model_builder.set_lftp_statuses([s_a])

        model = self.model_builder.build_model()
        m_a = model.get_file("a")
        self.assertEqual(ModelFile.State.DOWNLOADING, m_a.state)
        m_a_ch = {m.name: m for m in model.get_file("a").get_children()}
        m_aa = m_a_ch["aa"]
        self.assertEqual(ModelFile.State.DEFAULT, m_aa.state)
        m_aaa = m_aa.get_children()[0]
        self.assertEqual(ModelFile.State.DOWNLOADING, m_aaa.state)
        m_ab = m_a_ch["ab"]
        self.assertEqual(ModelFile.State.DOWNLOADING, m_ab.state)

    def test_build_children_state_downloading_2(self):
        # Child files are finished
        r_a = SystemFile("a", 150, True)
        r_aa = SystemFile("aa", 100, True)
        r_a.add_child(r_aa)
        r_aaa = SystemFile("aaa", 100, False)
        r_aa.add_child(r_aaa)
        r_ab = SystemFile("ab", 50, False)
        r_a.add_child(r_ab)

        s_a = LftpJobStatus(0, LftpJobStatus.Type.MIRROR, LftpJobStatus.State.RUNNING, "a", "")
        self.model_builder.set_remote_files([r_a])
        self.model_builder.set_local_files([r_a])
        self.model_builder.set_lftp_statuses([s_a])

        model = self.model_builder.build_model()
        m_a = model.get_file("a")
        self.assertEqual(ModelFile.State.DOWNLOADING, m_a.state)
        m_a_ch = {m.name: m for m in model.get_file("a").get_children()}
        m_aa = m_a_ch["aa"]
        self.assertEqual(ModelFile.State.DEFAULT, m_aa.state)
        m_aaa = m_aa.get_children()[0]
        self.assertEqual(ModelFile.State.DOWNLOADED, m_aaa.state)
        m_ab = m_a_ch["ab"]
        self.assertEqual(ModelFile.State.DOWNLOADED, m_ab.state)

    def test_build_children_state_downloading_3(self):
        # Child files are queued
        r_a = SystemFile("a", 0, True)
        r_aa = SystemFile("aa", 0, True)
        r_a.add_child(r_aa)
        r_aaa = SystemFile("aaa", 0, False)
        r_aa.add_child(r_aaa)
        r_ab = SystemFile("ab", 0, False)
        r_a.add_child(r_ab)
        s_a = LftpJobStatus(0, LftpJobStatus.Type.MIRROR, LftpJobStatus.State.RUNNING, "a", "")
        self.model_builder.set_remote_files([r_a])
        self.model_builder.set_lftp_statuses([s_a])

        model = self.model_builder.build_model()
        m_a = model.get_file("a")
        self.assertEqual(ModelFile.State.DOWNLOADING, m_a.state)
        m_a_ch = {m.name: m for m in model.get_file("a").get_children()}
        m_aa = m_a_ch["aa"]
        self.assertEqual(ModelFile.State.DEFAULT, m_aa.state)
        m_aaa = m_aa.get_children()[0]
        self.assertEqual(ModelFile.State.QUEUED, m_aaa.state)
        m_ab = m_a_ch["ab"]
        self.assertEqual(ModelFile.State.QUEUED, m_ab.state)

    def test_build_children_state_downloading_4(self):
        # Child files are only present in local
        r_a = SystemFile("a", 0, True)
        r_aa = SystemFile("aa", 0, True)
        r_a.add_child(r_aa)
        l_a = SystemFile("a", 0, True)
        l_aa = SystemFile("aa", 0, True)
        l_a.add_child(l_aa)
        l_aaa = SystemFile("aaa", 0, False)
        l_aa.add_child(l_aaa)
        l_ab = SystemFile("ab", 0, False)
        l_a.add_child(l_ab)
        s_a = LftpJobStatus(0, LftpJobStatus.Type.MIRROR, LftpJobStatus.State.RUNNING, "a", "")
        self.model_builder.set_remote_files([r_a])
        self.model_builder.set_local_files([l_a])
        self.model_builder.set_lftp_statuses([s_a])

        model = self.model_builder.build_model()
        m_a = model.get_file("a")
        self.assertEqual(ModelFile.State.DOWNLOADING, m_a.state)
        m_a_ch = {m.name: m for m in model.get_file("a").get_children()}
        m_aa = m_a_ch["aa"]
        self.assertEqual(ModelFile.State.DEFAULT, m_aa.state)
        m_aaa = m_aa.get_children()[0]
        self.assertEqual(ModelFile.State.DEFAULT, m_aaa.state)
        m_ab = m_a_ch["ab"]
        self.assertEqual(ModelFile.State.DEFAULT, m_ab.state)

    def test_build_children_state_all(self):
        model = self.__build_test_model_children_tree_1()
        m_a = model.get_file("a")
        self.assertEqual(ModelFile.State.DOWNLOADED, m_a.state)
        m_a_ch = {m.name: m for m in model.get_file("a").get_children()}
        m_aa = m_a_ch["aa"]
        self.assertEqual(ModelFile.State.DOWNLOADED, m_aa.state)
        m_ab = m_a_ch["ab"]
        self.assertEqual(ModelFile.State.DOWNLOADED, m_ab.state)
        m_b = model.get_file("b")
        self.assertEqual(ModelFile.State.DOWNLOADING, m_b.state)
        m_b_ch = {m.name: m for m in model.get_file("b").get_children()}
        m_ba = m_b_ch["ba"]
        self.assertEqual(ModelFile.State.DEFAULT, m_ba.state)
        m_baa = m_ba.get_children()[0]
        self.assertEqual(ModelFile.State.DOWNLOADING, m_baa.state)
        m_bb = m_b_ch["bb"]
        self.assertEqual(ModelFile.State.DEFAULT, m_bb.state)
        m_bba = m_bb.get_children()[0]
        self.assertEqual(ModelFile.State.QUEUED, m_bba.state)
        m_bc = m_b_ch["bc"]
        self.assertEqual(ModelFile.State.DEFAULT, m_bc.state)
        m_bca = m_bc.get_children()[0]
        self.assertEqual(ModelFile.State.DEFAULT, m_bca.state)
        m_bd = m_b_ch["bd"]
        self.assertEqual(ModelFile.State.DOWNLOADED, m_bd.state)
        m_c = model.get_file("c")
        self.assertEqual(ModelFile.State.QUEUED, m_c.state)
        m_d = model.get_file("d")
        self.assertEqual(ModelFile.State.QUEUED, m_d.state)
        m_d_ch = {m.name: m for m in model.get_file("d").get_children()}
        m_da = m_d_ch["da"]
        self.assertEqual(ModelFile.State.QUEUED, m_da.state)

    def test_build_children_downloading_speed(self):
        model = self.__build_test_model_children_tree_1()
        m_a = model.get_file("a")
        self.assertEqual(None, m_a.downloading_speed)
        m_a_ch = {m.name: m for m in model.get_file("a").get_children()}
        m_aa = m_a_ch["aa"]
        self.assertEqual(None, m_aa.downloading_speed)
        m_ab = m_a_ch["ab"]
        self.assertEqual(None, m_ab.downloading_speed)
        m_b = model.get_file("b")
        self.assertEqual(10, m_b.downloading_speed)
        m_b_ch = {m.name: m for m in model.get_file("b").get_children()}
        m_ba = m_b_ch["ba"]
        self.assertEqual(None, m_ba.downloading_speed)
        m_baa = m_ba.get_children()[0]
        self.assertEqual(5, m_baa.downloading_speed)
        m_bb = m_b_ch["bb"]
        self.assertEqual(None, m_bb.downloading_speed)
        m_bba = m_bb.get_children()[0]
        self.assertEqual(None, m_bba.downloading_speed)
        m_bc = m_b_ch["bc"]
        self.assertEqual(None, m_bc.downloading_speed)
        m_bca = m_bc.get_children()[0]
        self.assertEqual(None, m_bca.downloading_speed)
        m_bd = m_b_ch["bd"]
        self.assertEqual(None, m_bd.downloading_speed)
        m_c = model.get_file("c")
        self.assertEqual(None, m_c.downloading_speed)
        m_d = model.get_file("d")
        self.assertEqual(None, m_d.downloading_speed)
        m_d_ch = {m.name: m for m in model.get_file("d").get_children()}
        m_da = m_d_ch["da"]
        self.assertEqual(None, m_da.downloading_speed)

    def test_build_children_eta(self):
        model = self.__build_test_model_children_tree_1()
        m_a = model.get_file("a")
        self.assertEqual(None, m_a.eta)
        m_a_ch = {m.name: m for m in model.get_file("a").get_children()}
        m_aa = m_a_ch["aa"]
        self.assertEqual(None, m_aa.eta)
        m_ab = m_a_ch["ab"]
        self.assertEqual(None, m_ab.eta)
        m_b = model.get_file("b")
        self.assertEqual(1000, m_b.eta)
        m_b_ch = {m.name: m for m in model.get_file("b").get_children()}
        m_ba = m_b_ch["ba"]
        self.assertEqual(None, m_ba.eta)
        m_baa = m_ba.get_children()[0]
        self.assertEqual(500, m_baa.eta)
        m_bb = m_b_ch["bb"]
        self.assertEqual(None, m_bb.eta)
        m_bba = m_bb.get_children()[0]
        self.assertEqual(None, m_bba.eta)
        m_bc = m_b_ch["bc"]
        self.assertEqual(None, m_bc.eta)
        m_bca = m_bc.get_children()[0]
        self.assertEqual(None, m_bca.eta)
        m_bd = m_b_ch["bd"]
        self.assertEqual(None, m_bd.eta)
        m_c = model.get_file("c")
        self.assertEqual(None, m_c.eta)
        m_d = model.get_file("d")
        self.assertEqual(None, m_d.eta)
        m_d_ch = {m.name: m for m in model.get_file("d").get_children()}
        m_da = m_d_ch["da"]
        self.assertEqual(None, m_da.eta)

    @patch("controller.model_builder.Extract")
    def test_build_sets_is_extractable(self, mock_extract_module):
        mock_is_archive_fast = mock_extract_module.is_archive_fast
        is_archive_list = []

        def _is_archive_fast(name: str):
            return name in is_archive_list
        mock_is_archive_fast.side_effect = _is_archive_fast

        # Root local file
        self.model_builder.clear()
        is_archive_list = ["a"]
        self.model_builder.set_local_files([SystemFile("a", 10, False), SystemFile("b", 10, False)])
        model = self.model_builder.build_model()
        self.assertTrue(model.get_file("a").is_extractable)
        self.assertFalse(model.get_file("b").is_extractable)

        # Root remote file
        self.model_builder.clear()
        is_archive_list = ["b"]
        self.model_builder.set_remote_files([SystemFile("a", 10, False), SystemFile("b", 10, False)])
        model = self.model_builder.build_model()
        self.assertFalse(model.get_file("a").is_extractable)
        self.assertTrue(model.get_file("b").is_extractable)

        # Directory with archive
        self.model_builder.clear()
        is_archive_list = ["aa"]
        a = SystemFile("a", 10, True)
        aa = SystemFile("aa", 10, False)
        a.add_child(aa)
        self.model_builder.set_local_files([a])
        model = self.model_builder.build_model()
        self.assertTrue(model.get_file("a").is_extractable)
        self.assertEqual("aa", model.get_file("a").get_children()[0].name)
        self.assertTrue(model.get_file("a").get_children()[0].is_extractable)

        # Directory with non-archive
        self.model_builder.clear()
        is_archive_list = ["aa"]
        a = SystemFile("a", 10, True)
        aa = SystemFile("ab", 10, False)
        a.add_child(aa)
        self.model_builder.set_local_files([a])
        model = self.model_builder.build_model()
        self.assertFalse(model.get_file("a").is_extractable)
        self.assertEqual("ab", model.get_file("a").get_children()[0].name)
        self.assertFalse(model.get_file("a").get_children()[0].is_extractable)

        # Directory with archive and non-archive
        self.model_builder.clear()
        is_archive_list = ["ab"]
        a = SystemFile("a", 10, True)
        aa = SystemFile("aa", 10, False)
        ab = SystemFile("ab", 10, False)
        a.add_child(aa)
        a.add_child(ab)
        self.model_builder.set_local_files([a])
        model = self.model_builder.build_model()
        self.assertTrue(model.get_file("a").is_extractable)
        a_children = {f.name: f for f in model.get_file("a").get_children()}
        self.assertFalse(a_children["aa"].is_extractable)
        self.assertTrue(a_children["ab"].is_extractable)

        # Directory with archive and non-archive sub-directories
        self.model_builder.clear()
        is_archive_list = ["aba"]
        a = SystemFile("a", 10, True)
        aa = SystemFile("aa", 10, True)
        aaa = SystemFile("aaa", 10, False)
        ab = SystemFile("ab", 10, True)
        aba = SystemFile("aba", 10, False)
        a.add_child(aa)
        a.add_child(ab)
        aa.add_child(aaa)
        ab.add_child(aba)
        self.model_builder.set_local_files([a])
        model = self.model_builder.build_model()
        self.assertTrue(model.get_file("a").is_extractable)
        a_children = {f.name: f for f in model.get_file("a").get_children()}
        self.assertFalse(a_children["aa"].is_extractable)
        self.assertEqual("aaa", a_children["aa"].get_children()[0].name)
        self.assertFalse(a_children["aa"].get_children()[0].is_extractable)
        self.assertTrue(a_children["ab"].is_extractable)
        self.assertEqual("aba", a_children["ab"].get_children()[0].name)
        self.assertTrue(a_children["ab"].get_children()[0].is_extractable)

        # Directory name passes is_archive, but not file
        self.model_builder.clear()
        is_archive_list = ["a"]
        a = SystemFile("a", 10, True)
        aa = SystemFile("aa", 10, False)
        a.add_child(aa)
        self.model_builder.set_local_files([a])
        model = self.model_builder.build_model()
        self.assertFalse(model.get_file("a").is_extractable)
        self.assertEqual("aa", model.get_file("a").get_children()[0].name)
        self.assertFalse(model.get_file("a").get_children()[0].is_extractable)

    def test_build_transferred_size(self):
        # both remote and local
        self.model_builder.set_remote_files([SystemFile("a", 42, False)])
        self.model_builder.set_local_files([SystemFile("a", 22, False)])
        model = self.model_builder.build_model()
        self.assertEqual(22, model.get_file("a").transferred_size)

        # remote but no local
        self.model_builder.clear()
        self.model_builder.set_remote_files([SystemFile("a", 42, False)])
        model = self.model_builder.build_model()
        self.assertEqual(None, model.get_file("a").transferred_size)

        # local but no remote
        self.model_builder.clear()
        self.model_builder.set_local_files([SystemFile("a", 22, False)])
        model = self.model_builder.build_model()
        self.assertEqual(None, model.get_file("a").transferred_size)

        # local size larger than remote
        self.model_builder.clear()
        self.model_builder.set_remote_files([SystemFile("a", 42, False)])
        self.model_builder.set_local_files([SystemFile("a", 55, False)])
        model = self.model_builder.build_model()
        self.assertEqual(42, model.get_file("a").transferred_size)

        # both remote and local directory (but no children specified)
        self.model_builder.clear()
        self.model_builder.set_remote_files([SystemFile("a", 42, True)])
        self.model_builder.set_local_files([SystemFile("a", 22, True)])
        model = self.model_builder.build_model()
        self.assertEqual(0, model.get_file("a").transferred_size)

        # remote only directory
        self.model_builder.clear()
        self.model_builder.set_remote_files([SystemFile("a", 42, True)])
        model = self.model_builder.build_model()
        self.assertEqual(None, model.get_file("a").transferred_size)

        # local only directory
        self.model_builder.clear()
        self.model_builder.set_local_files([SystemFile("a", 22, True)])
        model = self.model_builder.build_model()
        self.assertEqual(None, model.get_file("a").transferred_size)

    def test_build_local_created_timestamp(self):
        self.model_builder.set_local_files([
            SystemFile("a", 42, False, time_created=datetime(2018, 11, 9, 21, 40, 18)),
            SystemFile("b", 42, False)
        ])
        model = self.model_builder.build_model()
        self.assertEqual(datetime(2018, 11, 9, 21, 40, 18),
                         model.get_file("a").local_created_timestamp)
        self.assertIsNone(model.get_file("b").local_created_timestamp)

    def test_build_local_modified_timestamp(self):
        self.model_builder.set_local_files([
            SystemFile("a", 42, False, time_modified=datetime(2018, 11, 9, 21, 40, 18)),
            SystemFile("b", 42, False)
        ])
        model = self.model_builder.build_model()
        self.assertEqual(datetime(2018, 11, 9, 21, 40, 18),
                         model.get_file("a").local_modified_timestamp)
        self.assertIsNone(model.get_file("b").local_modified_timestamp)

    def test_build_remote_created_timestamp(self):
        self.model_builder.set_remote_files([
            SystemFile("a", 42, False, time_created=datetime(2018, 11, 9, 21, 40, 18)),
            SystemFile("b", 42, False)
        ])
        model = self.model_builder.build_model()
        self.assertEqual(datetime(2018, 11, 9, 21, 40, 18),
                         model.get_file("a").remote_created_timestamp)
        self.assertIsNone(model.get_file("b").remote_created_timestamp)

    def test_build_remote_modified_timestamp(self):
        self.model_builder.set_remote_files([
            SystemFile("a", 42, False, time_modified=datetime(2018, 11, 9, 21, 40, 18)),
            SystemFile("b", 42, False)
        ])
        model = self.model_builder.build_model()
        self.assertEqual(datetime(2018, 11, 9, 21, 40, 18),
                         model.get_file("a").remote_modified_timestamp)
        self.assertIsNone(model.get_file("b").remote_modified_timestamp)

    def test_rebuild(self):
        remote_files = [SystemFile("a", 0, False), SystemFile("b", 0, False)]
        local_files = [SystemFile("b", 0, False), SystemFile("c", 0, False)]
        statuses = [LftpJobStatus(0, LftpJobStatus.Type.PGET, LftpJobStatus.State.QUEUED, "b", ""),
                    LftpJobStatus(0, LftpJobStatus.Type.PGET, LftpJobStatus.State.QUEUED, "d", "")]
        self.model_builder.set_remote_files(remote_files)
        self.model_builder.set_local_files(local_files)
        self.model_builder.set_lftp_statuses(statuses)
        model = self.model_builder.build_model()
        self.assertEqual({"a", "b", "c", "d"}, model.get_file_names())

        self.assertFalse(self.model_builder.has_changes())

        # Set without any changes
        remote_files = [SystemFile("a", 0, False), SystemFile("b", 0, False)]
        self.model_builder.set_remote_files(remote_files)
        self.assertFalse(self.model_builder.has_changes())
        model = self.model_builder.build_model()
        self.assertEqual({"a", "b", "c", "d"}, model.get_file_names())

        # Set with changes
        remote_files = [SystemFile("b", 0, False), SystemFile("e", 0, False)]
        self.model_builder.set_remote_files(remote_files)
        self.assertTrue(self.model_builder.has_changes())
        model = self.model_builder.build_model()
        self.assertEqual({"b", "c", "d", "e"}, model.get_file_names())

    def test_rebuild_on_active_files(self):
        self.assertTrue(self.model_builder.has_changes())

        # Initial set
        self.model_builder.set_active_files([
            SystemFile("a", 10),
            SystemFile("b", 20)
        ])
        self.model_builder.build_model()
        self.assertFalse(self.model_builder.has_changes())

        # Invalidates even on same active files
        self.model_builder.set_active_files([
            SystemFile("a", 10),
            SystemFile("b", 20)
        ])
        self.assertTrue(self.model_builder.has_changes())
        self.model_builder.build_model()

        # Does not invalidate on empty active files
        self.model_builder.set_active_files([])
        self.assertFalse(self.model_builder.has_changes())

    def test_rebuild_on_local_files(self):
        self.assertTrue(self.model_builder.has_changes())

        # Initial set
        self.model_builder.set_local_files([
            SystemFile("a", 10),
            SystemFile("b", 20)
        ])
        self.model_builder.build_model()
        self.assertFalse(self.model_builder.has_changes())

        # Does not invalidate on same
        self.model_builder.set_local_files([
            SystemFile("a", 10),
            SystemFile("b", 20)
        ])
        self.assertFalse(self.model_builder.has_changes())

        # Invalidate on different
        self.model_builder.set_local_files([
            SystemFile("a", 10),
            SystemFile("b", 21)
        ])
        self.assertTrue(self.model_builder.has_changes())

    def test_rebuild_on_remote_files(self):
        self.assertTrue(self.model_builder.has_changes())

        # Initial set
        self.model_builder.set_remote_files([
            SystemFile("a", 10),
            SystemFile("b", 20)
        ])
        self.model_builder.build_model()
        self.assertFalse(self.model_builder.has_changes())

        # Does not invalidate on same
        self.model_builder.set_remote_files([
            SystemFile("a", 10),
            SystemFile("b", 20)
        ])
        self.assertFalse(self.model_builder.has_changes())

        # Invalidate on different
        self.model_builder.set_remote_files([
            SystemFile("a", 10),
            SystemFile("b", 21)
        ])
        self.assertTrue(self.model_builder.has_changes())

    def test_rebuild_on_lftp_statuses(self):
        self.assertTrue(self.model_builder.has_changes())

        # Initial set
        s1 = LftpJobStatus(3, LftpJobStatus.Type.MIRROR, LftpJobStatus.State.RUNNING, "a", "flags")
        s1.total_transfer_state = LftpJobStatus.TransferState(100, 200, 50, 10, 50)
        s2 = LftpJobStatus(3, LftpJobStatus.Type.PGET, LftpJobStatus.State.QUEUED, "b", "flags")
        self.model_builder.set_lftp_statuses([s1, s2])
        self.model_builder.build_model()
        self.assertFalse(self.model_builder.has_changes())

        # Does not invalidate on same
        s1a = LftpJobStatus(3, LftpJobStatus.Type.MIRROR, LftpJobStatus.State.RUNNING, "a", "flags")
        s1a.total_transfer_state = LftpJobStatus.TransferState(100, 200, 50, 10, 50)
        s2a = LftpJobStatus(3, LftpJobStatus.Type.PGET, LftpJobStatus.State.QUEUED, "b", "flags")
        self.model_builder.set_lftp_statuses([s1a, s2a])
        self.assertFalse(self.model_builder.has_changes())

        # Invalidate on different
        s1b = LftpJobStatus(3, LftpJobStatus.Type.MIRROR, LftpJobStatus.State.RUNNING, "a", "flags")
        s1b.total_transfer_state = LftpJobStatus.TransferState(150, 200, 50, 10, 50)
        s2b = LftpJobStatus(3, LftpJobStatus.Type.PGET, LftpJobStatus.State.QUEUED, "b", "flags")
        self.model_builder.set_lftp_statuses([s1b, s2b])
        self.assertTrue(self.model_builder.has_changes())

    def test_rebuild_on_downloaded_files(self):
        self.assertTrue(self.model_builder.has_changes())

        # Initial set
        self.model_builder.set_downloaded_files(BoundedOrderedSet(iterable=["a", "b"]))
        self.model_builder.build_model()
        self.assertFalse(self.model_builder.has_changes())

        # Does not invalidate on same
        self.model_builder.set_downloaded_files(BoundedOrderedSet(iterable=["a", "b"]))
        self.assertFalse(self.model_builder.has_changes())

        # Invalidate on different
        self.model_builder.set_downloaded_files(BoundedOrderedSet(iterable=["a", "c"]))
        self.assertTrue(self.model_builder.has_changes())

    def test_rebuild_on_extract_statuses(self):
        self.assertTrue(self.model_builder.has_changes())

        # Initial set
        self.model_builder.set_extract_statuses([
            ExtractStatus("a", True, ExtractStatus.State.EXTRACTING),
            ExtractStatus("a", True, ExtractStatus.State.EXTRACTING)
        ])
        self.model_builder.build_model()
        self.assertFalse(self.model_builder.has_changes())

        # Does not invalidate on same
        self.model_builder.set_extract_statuses([
            ExtractStatus("a", True, ExtractStatus.State.EXTRACTING),
            ExtractStatus("a", True, ExtractStatus.State.EXTRACTING)
        ])
        self.assertFalse(self.model_builder.has_changes())

        # Invalidate on different
        self.model_builder.set_extract_statuses([
            ExtractStatus("a", True, ExtractStatus.State.EXTRACTING),
            ExtractStatus("c", True, ExtractStatus.State.EXTRACTING)
        ])
        self.assertTrue(self.model_builder.has_changes())

    def test_rebuild_on_extracted_files(self):
        self.assertTrue(self.model_builder.has_changes())

        # Initial set
        self.model_builder.set_extracted_files({"a", "b"})
        self.model_builder.build_model()
        self.assertFalse(self.model_builder.has_changes())

        # Does not invalidate on same
        self.model_builder.set_extracted_files({"a", "b"})
        self.assertFalse(self.model_builder.has_changes())

        # Invalidate on different
        self.model_builder.set_extracted_files({"a", "c"})
        self.assertTrue(self.model_builder.has_changes())

    def test_submitted_file_without_status_is_queued(self):
        """New-contract (XFER-02): a file submitted to lftp but not yet
        observed in a successful status builds as QUEUED."""
        self.model_builder.set_remote_files([SystemFile("a.rar", 1000, False)])
        self.model_builder.set_local_files([SystemFile("a.rar", 400, False)])
        self.model_builder.set_submitted_files(["a.rar"])
        model = self.model_builder.build_model()
        m_a = model.get_file("a.rar")
        self.assertEqual(ModelFile.State.QUEUED, m_a.state)
        self.assertEqual(1000, m_a.remote_size)
        self.assertEqual(400, m_a.local_size)

    def test_submitted_file_with_preallocated_local_size_is_not_downloaded(self):
        """New-contract (XFER-02): a preallocated local size must not mark a
        submitted-but-unobserved transfer DOWNLOADED."""
        self.model_builder.set_remote_files([SystemFile("a.rar", 1000, False)])
        self.model_builder.set_local_files([SystemFile("a.rar", 1000, False)])
        self.model_builder.set_submitted_files(["a.rar"])
        model = self.model_builder.build_model()
        self.assertEqual(ModelFile.State.QUEUED, model.get_file("a.rar").state)

        # Control: the same sizes without a pending submission are DOWNLOADED
        self.model_builder.set_submitted_files([])
        model = self.model_builder.build_model()
        self.assertEqual(ModelFile.State.DOWNLOADED, model.get_file("a.rar").state)

    def test_lftp_status_takes_precedence_over_submitted(self):
        """New-contract (XFER-02): an observed lftp status always wins over
        the submitted set."""
        self.model_builder.set_remote_files([SystemFile("a.rar", 1000, False)])
        self.model_builder.set_submitted_files(["a.rar"])

        s_running = LftpJobStatus(0, LftpJobStatus.Type.PGET, LftpJobStatus.State.RUNNING, "a.rar", "")
        s_running.total_transfer_state = LftpJobStatus.TransferState(100, 1000, 10, 50, 90)
        self.model_builder.set_lftp_statuses([s_running])
        model = self.model_builder.build_model()
        self.assertEqual(ModelFile.State.DOWNLOADING, model.get_file("a.rar").state)
        self.assertEqual(50, model.get_file("a.rar").downloading_speed)

        s_queued = LftpJobStatus(0, LftpJobStatus.Type.PGET, LftpJobStatus.State.QUEUED, "a.rar", "")
        self.model_builder.set_lftp_statuses([s_queued])
        model = self.model_builder.build_model()
        m_a = model.get_file("a.rar")
        self.assertEqual(ModelFile.State.QUEUED, m_a.state)
        self.assertEqual(1000, m_a.remote_size)
        self.assertIsNone(m_a.downloading_speed)

    def test_submitted_name_with_no_other_source_is_ignored(self):
        """New-contract (XFER-02): a submitted name with no remote, local or
        status source is ignored rather than raising ModelError."""
        self.model_builder.set_remote_files([SystemFile("a.rar", 1000, False)])
        self.model_builder.set_local_files([SystemFile("a.rar", 400, False)])
        self.model_builder.set_submitted_files(["ghost.rar"])
        model = self.model_builder.build_model()
        self.assertEqual(["a.rar"], sorted(model.get_file_names()))
        self.assertEqual(ModelFile.State.DEFAULT, model.get_file("a.rar").state)

    def test_submitted_directory_children_are_queued(self):
        """New-contract (XFER-02): a submitted directory builds as QUEUED and
        its remote children follow the existing queued-root rule."""
        r_d = SystemFile("d", 100, True)
        r_dx = SystemFile("x", 100, False)
        r_d.add_child(r_dx)
        self.model_builder.set_remote_files([r_d])
        self.model_builder.set_submitted_files(["d"])
        model = self.model_builder.build_model()
        m_d = model.get_file("d")
        self.assertEqual(ModelFile.State.QUEUED, m_d.state)
        m_dx = m_d.get_children()[0]
        self.assertEqual("x", m_dx.name)
        self.assertEqual(ModelFile.State.QUEUED, m_dx.state)

    def test_set_submitted_files_invalidates_cache_only_on_change(self):
        """New-contract (XFER-02): the cached model is invalidated only when
        submitted membership actually changes."""
        self.model_builder.set_remote_files([SystemFile("a.rar", 1000, False)])
        self.model_builder.build_model()
        self.assertFalse(self.model_builder.has_changes())

        self.model_builder.set_submitted_files(["a.rar"])
        self.assertTrue(self.model_builder.has_changes())
        self.model_builder.build_model()

        self.model_builder.set_submitted_files(["a.rar"])
        self.assertFalse(self.model_builder.has_changes())

        self.model_builder.set_submitted_files([])
        self.assertTrue(self.model_builder.has_changes())

    def test_clear_resets_submitted_files(self):
        """New-contract (XFER-02): clear() drops the submitted set."""
        self.model_builder.set_submitted_files(["a.rar"])
        self.model_builder.clear()
        self.model_builder.set_remote_files([SystemFile("a.rar", 1000, False)])
        self.model_builder.set_local_files([SystemFile("a.rar", 400, False)])
        model = self.model_builder.build_model()
        self.assertEqual(ModelFile.State.DEFAULT, model.get_file("a.rar").state)

    def test_hold_reason_applied_to_default_root(self):
        """A held remote-only root (DEFAULT) carries the gate's reason code."""
        self.model_builder.set_remote_files([SystemFile("A", 1000, False)])
        self.model_builder.set_hold_reasons({"A": "still_downloading"})
        model = self.model_builder.build_model()
        m_a = model.get_file("A")
        self.assertEqual(ModelFile.State.DEFAULT, m_a.state)
        self.assertEqual("still_downloading", m_a.hold_reason)

    def test_hold_reason_not_applied_to_transferring_root(self):
        """A root with an lftp status never carries a stale hold reason."""
        self.model_builder.set_remote_files([SystemFile("A", 1000, False)])
        self.model_builder.set_hold_reasons({"A": "still_downloading"})
        s_running = LftpJobStatus(0, LftpJobStatus.Type.PGET, LftpJobStatus.State.RUNNING, "A", "")
        s_running.total_transfer_state = LftpJobStatus.TransferState(100, 1000, 10, 50, 90)
        self.model_builder.set_lftp_statuses([s_running])
        model = self.model_builder.build_model()
        m_a = model.get_file("A")
        self.assertEqual(ModelFile.State.DOWNLOADING, m_a.state)
        self.assertIsNone(m_a.hold_reason)

        s_queued = LftpJobStatus(0, LftpJobStatus.Type.PGET, LftpJobStatus.State.QUEUED, "A", "")
        self.model_builder.set_lftp_statuses([s_queued])
        model = self.model_builder.build_model()
        self.assertEqual(ModelFile.State.QUEUED, model.get_file("A").state)
        self.assertIsNone(model.get_file("A").hold_reason)

    def test_hold_reason_not_applied_to_downloaded_root(self):
        """A completed (non-DEFAULT) root never carries a hold reason."""
        self.model_builder.set_remote_files([SystemFile("A", 1000, False)])
        self.model_builder.set_local_files([SystemFile("A", 1000, False)])
        self.model_builder.set_hold_reasons({"A": "ambiguous_match"})
        model = self.model_builder.build_model()
        self.assertEqual(ModelFile.State.DOWNLOADED, model.get_file("A").state)
        self.assertIsNone(model.get_file("A").hold_reason)

    def test_hold_reason_not_applied_to_children(self):
        """Hold reasons are a root-level attribute only."""
        r_d = SystemFile("d", 100, True)
        r_d.add_child(SystemFile("x", 100, False))
        self.model_builder.set_remote_files([r_d])
        self.model_builder.set_hold_reasons({"d": "no_queue_entry", "x": "no_queue_entry"})
        model = self.model_builder.build_model()
        m_d = model.get_file("d")
        self.assertEqual("no_queue_entry", m_d.hold_reason)
        self.assertIsNone(m_d.get_children()[0].hold_reason)

    def test_set_hold_reasons_invalidates_cache_only_on_change(self):
        """The cached model is invalidated only when the hold mapping changes."""
        self.model_builder.set_remote_files([SystemFile("A", 1000, False)])
        self.model_builder.build_model()
        self.assertFalse(self.model_builder.has_changes())

        self.model_builder.set_hold_reasons({"A": "still_downloading"})
        self.assertTrue(self.model_builder.has_changes())
        self.model_builder.build_model()

        self.model_builder.set_hold_reasons({"A": "still_downloading"})
        self.assertFalse(self.model_builder.has_changes())

        self.model_builder.set_hold_reasons({"A": "ambiguous_match"})
        self.assertTrue(self.model_builder.has_changes())
        model = self.model_builder.build_model()
        self.assertEqual("ambiguous_match", model.get_file("A").hold_reason)

        self.model_builder.set_hold_reasons({})
        self.assertTrue(self.model_builder.has_changes())
        model = self.model_builder.build_model()
        self.assertIsNone(model.get_file("A").hold_reason)

    def test_set_hold_reasons_copies_input(self):
        """Mutating the caller's dict after the call does not leak into the builder."""
        reasons = {"A": "still_downloading"}
        self.model_builder.set_hold_reasons(reasons)
        reasons["A"] = "ambiguous_match"
        self.model_builder.set_remote_files([SystemFile("A", 1000, False)])
        model = self.model_builder.build_model()
        self.assertEqual("still_downloading", model.get_file("A").hold_reason)

    def test_clear_resets_hold_reasons(self):
        """clear() drops the hold reasons."""
        self.model_builder.set_hold_reasons({"A": "still_downloading"})
        self.model_builder.clear()
        self.model_builder.set_remote_files([SystemFile("A", 1000, False)])
        model = self.model_builder.build_model()
        self.assertIsNone(model.get_file("A").hold_reason)

    def test_hold_reason_for_unknown_name_is_ignored(self):
        """A reason for a name not in the model is ignored."""
        self.model_builder.set_remote_files([SystemFile("A", 1000, False)])
        self.model_builder.set_hold_reasons({"ghost": "no_queue_entry"})
        model = self.model_builder.build_model()
        self.assertEqual(["A"], sorted(model.get_file_names()))
        self.assertIsNone(model.get_file("A").hold_reason)


class TestModelBuilderStaged(unittest.TestCase):
    """
    Staged data is a separate model input: it describes a transfer that lives in
    the staging folder, and it must never make a row Downloaded, Deleted or
    Extracted.
    """

    def setUp(self):
        from controller import model_builder
        self.mb = model_builder
        self.model_builder = ModelBuilder()
        self.model_builder.set_base_logger(logging.getLogger(TestModelBuilderStaged.__name__))

    # -- helpers ---------------------------------------------------------------

    @staticmethod
    def _movie(size: int = 100) -> SystemFile:
        return SystemFile("Movie.mkv", size, False)

    @staticmethod
    def _pack(e1: int = 60, e2: int = 40) -> SystemFile:
        pack = SystemFile("Pack", e1 + e2, True)
        pack.add_child(SystemFile("e1.mkv", e1, False))
        pack.add_child(SystemFile("e2.mkv", e2, False))
        return pack

    def _entry(self, kind=None, is_dir=False, file=None, reason=None, stopped=False):
        return self.mb.StagedInfo(
            kind=self.mb.STAGED_KIND_RECORD if kind is None else kind,
            is_dir=is_dir,
            file=file,
            reason=reason,
            stopped=stopped,
        )

    @staticmethod
    def _running_status(name: str = "Movie.mkv", is_dir: bool = False) -> LftpJobStatus:
        job_type = LftpJobStatus.Type.MIRROR if is_dir else LftpJobStatus.Type.PGET
        status = LftpJobStatus(0, job_type, LftpJobStatus.State.RUNNING, name, "")
        status.total_transfer_state = LftpJobStatus.TransferState(30, 100, 30, 25, 3)
        return status

    @staticmethod
    def _queued_status(name: str = "Movie.mkv") -> LftpJobStatus:
        return LftpJobStatus(0, LftpJobStatus.Type.PGET, LftpJobStatus.State.QUEUED, name, "")

    def _build(self):
        return self.model_builder.build_model()

    # -- regression guard ------------------------------------------------------

    def test_no_staged_entries_model_unchanged(self):
        scenarios = [
            # downloading
            dict(remote=[self._movie()], local=[self._movie(30)],
                 statuses=[self._running_status()], downloaded=None),
            # downloaded
            dict(remote=[self._movie(), self._pack()], local=[self._movie(), self._pack()],
                 statuses=[], downloaded=None),
            # deleted
            dict(remote=[self._movie()], local=[], statuses=[],
                 downloaded=["Movie.mkv"]),
        ]
        for scenario in scenarios:
            models = []
            for with_staged in (False, True):
                builder = ModelBuilder()
                builder.set_remote_files(scenario["remote"])
                builder.set_local_files(scenario["local"])
                builder.set_lftp_statuses(scenario["statuses"])
                if scenario["downloaded"] is not None:
                    builder.set_downloaded_files(BoundedOrderedSet(iterable=scenario["downloaded"]))
                if with_staged:
                    builder.set_staged({})
                models.append(builder.build_model())
            plain, staged = models
            self.assertEqual(plain.get_file_names(), staged.get_file_names())
            for name in plain.get_file_names():
                self.assertEqual(plain.get_file(name), staged.get_file(name))

    # -- running transfers -----------------------------------------------------

    def test_running_transfer_sizes_from_staged(self):
        self.model_builder.set_remote_files([self._movie()])
        self.model_builder.set_lftp_statuses([self._running_status()])
        baseline = self._build().get_file("Movie.mkv")

        self.model_builder.set_staged({"Movie.mkv": self._entry(file=self._movie(30))})
        m = self._build().get_file("Movie.mkv")
        self.assertEqual(ModelFile.State.DOWNLOADING, m.state)
        self.assertEqual(30, m.local_size)
        self.assertEqual(30, m.transferred_size)
        self.assertEqual(30, m.staged_size)
        self.assertIsNone(m.staged_reason)
        self.assertEqual(baseline.downloading_speed, m.downloading_speed)
        self.assertEqual(baseline.eta, m.eta)

    def test_running_folder_children_from_staged(self):
        self.model_builder.set_remote_files([self._pack()])
        self.model_builder.set_lftp_statuses([self._running_status("Pack", is_dir=True)])
        self.model_builder.set_staged({"Pack": self._entry(is_dir=True, file=self._pack(60, 10))})
        m = self._build().get_file("Pack")
        self.assertEqual(ModelFile.State.DOWNLOADING, m.state)
        sizes = {child.name: child.local_size for child in m.get_children()}
        self.assertEqual({"e1.mkv": 60, "e2.mkv": 10}, sizes)

    def test_staged_ignores_downloads_copy(self):
        self.model_builder.set_remote_files([self._movie()])
        self.model_builder.set_local_files([self._movie(100)])
        self.model_builder.set_staged({"Movie.mkv": self._entry(file=self._movie(30))})
        m = self._build().get_file("Movie.mkv")
        self.assertEqual(30, m.local_size)
        self.assertNotEqual(ModelFile.State.DOWNLOADED, m.state)

    # -- complete or partial staged data without a job --------------------------

    def test_staged_complete_is_not_downloaded(self):
        self.model_builder.set_remote_files([self._movie()])
        self.model_builder.set_staged({"Movie.mkv": self._entry(file=self._movie(100))})
        m = self._build().get_file("Movie.mkv")
        self.assertEqual(ModelFile.State.DOWNLOADING, m.state)
        self.assertIsNone(m.downloading_speed)

    def test_staged_complete_folder_is_not_downloaded(self):
        self.model_builder.set_remote_files([self._pack()])
        self.model_builder.set_staged({"Pack": self._entry(is_dir=True, file=self._pack())})
        m = self._build().get_file("Pack")
        self.assertEqual(ModelFile.State.DOWNLOADING, m.state)

    def test_staged_complete_stopped_is_default(self):
        self.model_builder.set_remote_files([self._movie()])
        self.model_builder.set_staged({"Movie.mkv": self._entry(file=self._movie(100), stopped=True)})
        m = self._build().get_file("Movie.mkv")
        self.assertEqual(ModelFile.State.DEFAULT, m.state)
        self.assertEqual(100, m.staged_size)

    def test_staged_partial_is_default(self):
        self.model_builder.set_remote_files([self._movie()])
        self.model_builder.set_staged({"Movie.mkv": self._entry(file=self._movie(30))})
        m = self._build().get_file("Movie.mkv")
        self.assertEqual(ModelFile.State.DEFAULT, m.state)
        self.assertEqual(30, m.local_size)
        self.assertEqual(30, m.staged_size)
        self.assertIsNone(m.staged_reason)

    def test_staged_never_deleted(self):
        self.model_builder.set_remote_files([self._movie()])
        self.model_builder.set_downloaded_files(BoundedOrderedSet(iterable=["Movie.mkv"]))
        self.model_builder.set_staged({"Movie.mkv": self._entry(file=self._movie(30))})
        m = self._build().get_file("Movie.mkv")
        self.assertNotEqual(ModelFile.State.DELETED, m.state)

    def test_staged_never_extracted(self):
        self.model_builder.set_remote_files([self._movie()])
        self.model_builder.set_extracted_files({"Movie.mkv"})
        self.model_builder.set_staged({"Movie.mkv": self._entry(file=self._movie(100))})
        m = self._build().get_file("Movie.mkv")
        self.assertNotEqual(ModelFile.State.EXTRACTED, m.state)
        self.assertNotEqual(ModelFile.State.DOWNLOADED, m.state)

    # -- Held ------------------------------------------------------------------

    def test_held_with_reason(self):
        for reason in ("collision", "source_gone", "publish_failed",
                       "staged_invalid", "safe_publish_unavailable"):
            with self.subTest(reason=reason):
                self.model_builder.clear()
                self.model_builder.set_remote_files([self._movie()])
                self.model_builder.set_staged(
                    {"Movie.mkv": self._entry(file=self._movie(100), reason=reason)})
                m = self._build().get_file("Movie.mkv")
                self.assertEqual(ModelFile.State.HELD, m.state)
                self.assertEqual(reason, m.staged_reason)
                self.assertEqual(100, m.staged_size)

    def test_held_not_applied_while_job_listed(self):
        self.model_builder.set_remote_files([self._movie()])
        self.model_builder.set_lftp_statuses([self._queued_status()])
        self.model_builder.set_staged(
            {"Movie.mkv": self._entry(file=self._movie(30), reason="collision")})
        m = self._build().get_file("Movie.mkv")
        self.assertEqual(ModelFile.State.QUEUED, m.state)
        self.assertIsNone(m.staged_reason)

    def test_source_gone_root_stays_in_model(self):
        staged = self._pack(60, 40)
        self.model_builder.set_staged(
            {"Pack": self._entry(is_dir=True, file=staged, reason="source_gone")})
        model = self._build()
        self.assertIn("Pack", model.get_file_names())
        m = model.get_file("Pack")
        self.assertEqual(ModelFile.State.HELD, m.state)
        self.assertIsNone(m.remote_size)
        self.assertEqual(staged.size, m.local_size)
        self.assertEqual({"e1.mkv", "e2.mkv"}, {c.name for c in m.get_children()})

    # -- pre-start collision marker -------------------------------------------

    def test_prestart_collision_marker_on_default_row(self):
        self.model_builder.set_remote_files([self._movie()])
        self.model_builder.set_local_files([self._movie(30)])
        self.model_builder.set_staged({"Movie.mkv": self._entry(
            kind=self.mb.STAGED_KIND_MARKER, reason="collision")})
        m = self._build().get_file("Movie.mkv")
        self.assertEqual(ModelFile.State.HELD, m.state)
        self.assertEqual("collision", m.staged_reason)
        self.assertIsNone(m.staged_size)
        self.assertEqual(30, m.local_size)

    def test_prestart_collision_marker_keeps_downloaded_row(self):
        self.model_builder.set_remote_files([self._movie()])
        self.model_builder.set_local_files([self._movie(100)])
        self.model_builder.set_staged({"Movie.mkv": self._entry(
            kind=self.mb.STAGED_KIND_MARKER, reason="collision")})
        m = self._build().get_file("Movie.mkv")
        self.assertEqual(ModelFile.State.DOWNLOADED, m.state)
        self.assertIsNone(m.staged_reason)

    # -- unverified notice -----------------------------------------------------

    def _notice(self, is_dir=False):
        return self._entry(kind=self.mb.STAGED_KIND_NOTICE, is_dir=is_dir, reason="unverified")

    def test_unverified_notice_row(self):
        self.model_builder.set_remote_files([self._movie()])
        self.model_builder.set_local_files([self._movie(40)])
        self.model_builder.set_staged({"Movie.mkv": self._notice()})
        m = self._build().get_file("Movie.mkv")
        self.assertEqual(ModelFile.State.HELD, m.state)
        self.assertEqual("unverified", m.staged_reason)
        self.assertIsNone(m.staged_size)
        self.assertEqual(40, m.local_size)

    def test_unverified_full_size_copy_is_held(self):
        self.model_builder.set_remote_files([self._movie()])
        self.model_builder.set_local_files([self._movie(100)])
        self.model_builder.set_staged({"Movie.mkv": self._notice()})
        m = self._build().get_file("Movie.mkv")
        self.assertEqual(ModelFile.State.HELD, m.state)
        self.assertEqual("unverified", m.staged_reason)

    def test_unverified_larger_copy_is_held(self):
        self.model_builder.set_remote_files([self._movie()])
        self.model_builder.set_local_files([self._movie(150)])
        self.model_builder.set_staged({"Movie.mkv": self._notice()})
        self.assertEqual(ModelFile.State.HELD, self._build().get_file("Movie.mkv").state)

    def test_unverified_full_size_folder_is_held(self):
        self.model_builder.set_remote_files([self._pack()])
        self.model_builder.set_local_files([self._pack()])
        self.model_builder.set_staged({"Pack": self._notice(is_dir=True)})
        self.assertEqual(ModelFile.State.HELD, self._build().get_file("Pack").state)

    def test_unverified_in_downloaded_set_is_held(self):
        self.model_builder.set_remote_files([self._movie()])
        self.model_builder.set_local_files([self._movie(100)])
        self.model_builder.set_downloaded_files(BoundedOrderedSet(iterable=["Movie.mkv"]))
        self.model_builder.set_staged({"Movie.mkv": self._notice()})
        self.assertEqual(ModelFile.State.HELD, self._build().get_file("Movie.mkv").state)

    def test_unverified_in_extracted_set_is_held(self):
        self.model_builder.set_remote_files([self._movie()])
        self.model_builder.set_local_files([self._movie(100)])
        self.model_builder.set_extracted_files({"Movie.mkv"})
        self.model_builder.set_staged({"Movie.mkv": self._notice()})
        self.assertEqual(ModelFile.State.HELD, self._build().get_file("Movie.mkv").state)

    def test_unverified_copy_gone_stays_held(self):
        self.model_builder.set_remote_files([self._movie()])
        self.model_builder.set_downloaded_files(BoundedOrderedSet(iterable=["Movie.mkv"]))
        self.model_builder.set_staged({"Movie.mkv": self._notice()})
        self.assertEqual(ModelFile.State.HELD, self._build().get_file("Movie.mkv").state)

    def test_unverified_not_applied_while_job_listed(self):
        self.model_builder.set_remote_files([self._movie()])
        self.model_builder.set_lftp_statuses([self._queued_status()])
        self.model_builder.set_staged({"Movie.mkv": self._notice()})
        m = self._build().get_file("Movie.mkv")
        self.assertEqual(ModelFile.State.QUEUED, m.state)
        self.assertIsNone(m.staged_reason)

    def test_notice_only_root_without_any_source(self):
        self.model_builder.set_staged({"Gone": self._notice(is_dir=True)})
        model = self._build()
        self.assertIn("Gone", model.get_file_names())
        m = model.get_file("Gone")
        self.assertTrue(m.is_dir)
        self.assertEqual(ModelFile.State.HELD, m.state)

    # -- record without a staged snapshot --------------------------------------

    def test_record_without_snapshot_ignores_downloads_copy(self):
        self.model_builder.set_remote_files([self._movie()])
        self.model_builder.set_local_files([self._movie(100)])
        self.model_builder.set_downloaded_files(BoundedOrderedSet(iterable=["Movie.mkv"]))
        self.model_builder.set_staged({"Movie.mkv": self._entry()})
        m = self._build().get_file("Movie.mkv")
        self.assertEqual(ModelFile.State.DEFAULT, m.state)
        self.assertIsNone(m.local_size)
        self.assertIsNone(m.staged_size)

    def test_record_without_snapshot_with_reason_is_held(self):
        self.model_builder.set_remote_files([self._movie()])
        self.model_builder.set_local_files([self._movie(100)])
        self.model_builder.set_downloaded_files(BoundedOrderedSet(iterable=["Movie.mkv"]))
        self.model_builder.set_staged({"Movie.mkv": self._entry(reason="collision")})
        m = self._build().get_file("Movie.mkv")
        self.assertEqual(ModelFile.State.HELD, m.state)
        self.assertIsNone(m.local_size)

    def test_record_without_snapshot_never_deleted_or_extracted(self):
        self.model_builder.set_remote_files([self._movie()])
        self.model_builder.set_downloaded_files(BoundedOrderedSet(iterable=["Movie.mkv"]))
        self.model_builder.set_extracted_files({"Movie.mkv"})
        self.model_builder.set_staged({"Movie.mkv": self._entry()})
        m = self._build().get_file("Movie.mkv")
        self.assertNotIn(m.state, (ModelFile.State.DELETED, ModelFile.State.EXTRACTED,
                                   ModelFile.State.DOWNLOADED))

    # -- bridge ----------------------------------------------------------------

    def test_bridge_is_syncing_with_partial_snapshot(self):
        self.model_builder.set_remote_files([self._movie()])
        self.model_builder.set_local_files([self._movie(100)])
        self.model_builder.set_staged({"Movie.mkv": self._entry(
            kind=self.mb.STAGED_KIND_BRIDGE, file=self._movie(30))})
        m = self._build().get_file("Movie.mkv")
        self.assertEqual(ModelFile.State.DOWNLOADING, m.state)
        self.assertEqual(30, m.local_size)

    def test_bridge_is_syncing_without_snapshot(self):
        self.model_builder.set_remote_files([self._movie()])
        self.model_builder.set_local_files([self._movie(100)])
        self.model_builder.set_staged({"Movie.mkv": self._entry(kind=self.mb.STAGED_KIND_BRIDGE)})
        m = self._build().get_file("Movie.mkv")
        self.assertEqual(ModelFile.State.DOWNLOADING, m.state)
        self.assertIsNone(m.local_size)

    # -- staged links whose seedbox target is a folder (D-59) ----------------------
    # The staging scans never follow a symbolic link, the seedbox scan does: a link
    # to a folder is a folder on the seedbox and one entry that is not a folder in
    # staging. That staged copy is Held by the publisher; the model build must not fail.

    def test_staged_child_link_where_the_seedbox_has_a_folder_does_not_fail(self):
        remote = self._pack()
        extras = SystemFile("extras", 4096, True)
        extras.add_child(SystemFile("big.bin", 4096, False))
        remote.add_child(extras)
        staged = self._pack()
        staged.add_child(SystemFile("extras", 50, False))
        self.model_builder.set_remote_files([remote])
        self.model_builder.set_staged({"Pack": self._entry(is_dir=True, file=staged, reason="staged_invalid")})
        m = self._build().get_file("Pack")
        self.assertEqual(ModelFile.State.HELD, m.state)
        self.assertEqual(staged.size, m.staged_size)
        children = {child.name: child for child in m.get_children()}
        self.assertTrue(children["extras"].is_dir)
        self.assertIsNone(children["extras"].local_size)
        self.assertEqual(60, children["e1.mkv"].local_size)

    def test_staged_root_link_where_the_seedbox_has_a_folder_does_not_fail(self):
        self.model_builder.set_remote_files([self._pack()])
        self.model_builder.set_staged({"Pack": self._entry(is_dir=True, file=SystemFile("Pack", 50, False),
                                                           reason="staged_invalid")})
        m = self._build().get_file("Pack")
        self.assertEqual(ModelFile.State.HELD, m.state)
        self.assertTrue(m.is_dir)
        self.assertEqual(50, m.staged_size)

    def test_downloads_folder_type_mismatch_still_fails(self):
        """Only staged data is let through: the downloads-folder listing keeps its check."""
        self.model_builder.set_remote_files([self._pack()])
        self.model_builder.set_local_files([SystemFile("Pack", 50, False)])
        with self.assertRaises(ModelError):
            self._build()

    # -- staged roots of another type than the other sources (review WR-01) -------
    # Without a seedbox listing the staged root is compared with the lftp job type,
    # else with the record's own type. A link or a regular file where a folder is
    # expected (or the reverse) is no local source and must not fail the build.

    def test_staged_root_of_another_type_than_the_lftp_job_without_a_seedbox_listing_does_not_fail(self):
        kinds = (self.mb.STAGED_KIND_RECORD, self.mb.STAGED_KIND_BRIDGE)
        for kind in kinds:
            for job_is_dir in (True, False):
                for record_is_dir in (True, False):
                    for staged_is_dir in (True, False):
                        with self.subTest(kind=kind, job_is_dir=job_is_dir, record_is_dir=record_is_dir,
                                          staged_is_dir=staged_is_dir):
                            self.model_builder.clear()
                            self.model_builder.set_lftp_statuses([self._running_status("Pack", is_dir=job_is_dir)])
                            self.model_builder.set_staged({"Pack": self._entry(
                                kind=kind, is_dir=record_is_dir, file=SystemFile("Pack", 50, staged_is_dir))})
                            m = self._build().get_file("Pack")
                            self.assertEqual(job_is_dir, m.is_dir)
                            self.assertEqual(ModelFile.State.DOWNLOADING, m.state)
                            if staged_is_dir == job_is_dir:
                                self.assertEqual(50, m.local_size)
                            else:
                                self.assertIsNone(m.local_size)
                            if kind == self.mb.STAGED_KIND_RECORD:
                                self.assertEqual(50, m.staged_size)

    def test_staged_root_of_another_type_than_its_record_with_no_other_source_is_no_local_source(self):
        for record_is_dir in (True, False):
            for staged_is_dir in (True, False):
                with self.subTest(record_is_dir=record_is_dir, staged_is_dir=staged_is_dir):
                    self.model_builder.clear()
                    self.model_builder.set_staged({"Pack": self._entry(
                        is_dir=record_is_dir, file=SystemFile("Pack", 50, staged_is_dir), reason="source_gone")})
                    m = self._build().get_file("Pack")
                    self.assertEqual(ModelFile.State.HELD, m.state)
                    self.assertEqual(record_is_dir, m.is_dir)
                    if staged_is_dir == record_is_dir:
                        self.assertEqual(50, m.local_size)
                    else:
                        self.assertIsNone(m.local_size)
                    self.assertEqual(50, m.staged_size)

    def test_downloads_folder_type_mismatch_with_the_lftp_job_still_fails(self):
        """The downloads-folder listing keeps its check against the lftp job type too."""
        self.model_builder.set_lftp_statuses([self._running_status("Pack", is_dir=True)])
        self.model_builder.set_local_files([SystemFile("Pack", 50, False)])
        with self.assertRaises(ModelError):
            self._build()

    def test_staged_root_that_agrees_with_its_record_but_not_with_the_seedbox_listing_is_dropped(self):
        """The seedbox listing is asked before the record's own type."""
        cases = (
            ("seedbox folder", self._pack(), False, SystemFile("Pack", 50, False)),
            ("seedbox file", SystemFile("Pack", 100, False), True, self._pack(30, 20)),
        )
        for label, remote, record_is_dir, staged in cases:
            with self.subTest(label):
                self.model_builder.clear()
                self.model_builder.set_remote_files([remote])
                self.model_builder.set_staged({"Pack": self._entry(is_dir=record_is_dir, file=staged)})
                m = self._build().get_file("Pack")
                self.assertEqual(remote.is_dir, m.is_dir)
                self.assertIsNone(m.local_size)
                self.assertEqual(50, m.staged_size)

    # -- flags -----------------------------------------------------------------

    def _flags_for(self, entry):
        self.model_builder.clear()
        self.model_builder.set_remote_files([self._movie()])
        self.model_builder.set_staged({} if entry is None else {"Movie.mkv": entry})
        return self._build().get_file("Movie.mkv")

    def test_staged_stopped_flag(self):
        self.assertIs(True, self._flags_for(self._entry(file=self._movie(30), stopped=True)).staged_stopped)
        self.assertIs(False, self._flags_for(self._entry(file=self._movie(30), stopped=False)).staged_stopped)
        for kind in (self.mb.STAGED_KIND_MARKER, self.mb.STAGED_KIND_NOTICE, self.mb.STAGED_KIND_BRIDGE):
            with self.subTest(kind=kind):
                m = self._flags_for(self._entry(kind=kind, reason="collision", stopped=True))
                self.assertIsNone(m.staged_stopped)
        self.assertIsNone(self._flags_for(None).staged_stopped)

    def test_has_staged_copy_flag(self):
        self.assertTrue(self._flags_for(self._entry(file=self._movie(30))).has_staged_copy)
        m = self._flags_for(self._entry())
        self.assertTrue(m.has_staged_copy)
        self.assertIsNone(m.staged_size)
        m = self._flags_for(self._entry(reason="source_gone"))
        self.assertEqual(ModelFile.State.HELD, m.state)
        self.assertTrue(m.has_staged_copy)
        for kind in (self.mb.STAGED_KIND_MARKER, self.mb.STAGED_KIND_NOTICE, self.mb.STAGED_KIND_BRIDGE):
            with self.subTest(kind=kind):
                m = self._flags_for(self._entry(kind=kind, reason="collision"))
                self.assertFalse(m.has_staged_copy)
        self.assertFalse(self._flags_for(None).has_staged_copy)

    # -- setter contract -------------------------------------------------------

    def test_unknown_kind_refused(self):
        self.model_builder.set_remote_files([self._movie()])
        self.model_builder.set_staged({"Movie.mkv": self._entry(file=self._movie(30))})
        with self.assertRaises(ValueError):
            self.model_builder.set_staged({"Movie.mkv": self._entry(kind="x")})
        m = self._build().get_file("Movie.mkv")
        self.assertEqual(30, m.staged_size)
        self.assertTrue(m.has_staged_copy)

    def test_completion_gate_hold_reason_only_on_default(self):
        self.model_builder.set_remote_files([self._movie(), self._pack()])
        self.model_builder.set_hold_reasons({"Movie.mkv": "still_downloading", "Pack": "still_downloading"})
        self.model_builder.set_staged({
            "Movie.mkv": self._entry(file=self._movie(100), reason="collision"),
            "Pack": self._entry(is_dir=True, file=self._pack(30, 0)),
        })
        model = self._build()
        held = model.get_file("Movie.mkv")
        self.assertEqual(ModelFile.State.HELD, held.state)
        self.assertIsNone(held.hold_reason)
        partial = model.get_file("Pack")
        self.assertEqual(ModelFile.State.DEFAULT, partial.state)
        self.assertEqual("still_downloading", partial.hold_reason)

    def test_set_staged_invalidates_cache(self):
        self.model_builder.set_remote_files([self._movie()])
        self.model_builder.build_model()
        self.assertFalse(self.model_builder.has_changes())

        self.model_builder.set_staged({"Movie.mkv": self._entry(file=self._movie(30))})
        self.assertTrue(self.model_builder.has_changes())
        self.model_builder.build_model()

        self.model_builder.set_staged({"Movie.mkv": self._entry(file=self._movie(30))})
        self.assertFalse(self.model_builder.has_changes())

        self.model_builder.set_staged({"Movie.mkv": self._entry(file=self._movie(40))})
        self.assertTrue(self.model_builder.has_changes())
        self.model_builder.build_model()

        self.model_builder.set_staged({})
        self.assertTrue(self.model_builder.has_changes())

    def test_clear_resets_staged(self):
        self.model_builder.set_staged({"Movie.mkv": self._entry(file=self._movie(30))})
        self.model_builder.clear()
        self.model_builder.set_remote_files([self._movie()])
        m = self._build().get_file("Movie.mkv")
        self.assertIsNone(m.staged_size)
        self.assertFalse(m.has_staged_copy)
        self.assertIsNone(m.local_size)
