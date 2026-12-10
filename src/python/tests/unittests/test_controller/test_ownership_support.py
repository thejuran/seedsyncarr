"""
Tests for the ownership test-support helpers.

Nothing else exercises fake_identity, seed_owned and install_disk_mirror
directly, so these tests check them against the real prune eligibility check:
a seeded item passes TransferOwnership.content_reason under the disk mirror,
an item that was not seeded does not, and without the mirror a seeded
model-only item is not eligible either.
"""

import shutil
import tempfile
import unittest
from unittest.mock import MagicMock

from controller.controller_persist import ControllerPersist
from controller.transfer_ownership import REASON_NO_RECORD, TransferOwnership

from tests.unittests.test_controller.ownership_support import (
    fake_identity, install_disk_mirror, seed_legacy_owned, seed_owned,
)


class TestOwnershipSupport(unittest.TestCase):
    def setUp(self):
        # An empty downloads folder: the real disk scan finds nothing there.
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.context = MagicMock()
        self.context.config.lftp.local_path = self.tmp
        self.logger = MagicMock()
        self.persist = ControllerPersist(max_tracked_files=100)
        self.own = TransferOwnership(self.context, self.persist, self.logger,
                                     persist_callback=MagicMock())

    def test_fake_identity_is_deterministic_per_seed(self):
        self.assertEqual(fake_identity(3), fake_identity(3))
        self.assertNotEqual(fake_identity(1), fake_identity(2))
        self.assertGreater(fake_identity()["ino"], 0)

    def test_seeded_file_root_is_eligible_under_mirror(self):
        install_disk_mirror(self)
        record_id = seed_owned(self.persist, "Show.S01E01.mkv")
        self.assertEqual(record_id, self.persist.ownership_id("Show.S01E01.mkv"))
        self.assertIsNone(self.own.record_reason("Show.S01E01.mkv"))
        self.assertIsNone(self.own.content_reason("Show.S01E01.mkv"))

    def test_seeded_record_is_a_published_staged_record(self):
        seed_owned(self.persist, "Show.S01E05.mkv")
        record = self.persist.ownership_get("Show.S01E05.mkv")
        self.assertTrue(record["complete"])
        self.assertEqual("published", record["phase"])
        self.assertEqual({}, record["pending_files"])
        self.assertIsNone(record["held_reason"])
        self.assertEqual("published", self.persist.ownership_phase("Show.S01E05.mkv"))
        self.assertTrue(self.own.is_complete("Show.S01E05.mkv"))

    def test_legacy_seed_is_a_complete_record_without_staging_keys(self):
        seed_legacy_owned(self.persist, "Old.S01E01.mkv")
        record = self.persist.ownership_get("Old.S01E01.mkv")
        self.assertTrue(record["complete"])
        for key in ("phase", "pending_files", "held_reason"):
            self.assertNotIn(key, record)
        self.assertEqual("legacy", self.persist.ownership_phase("Old.S01E01.mkv"))
        self.assertTrue(self.own.is_complete("Old.S01E01.mkv"))

    def test_seeded_directory_root_is_eligible_under_mirror(self):
        install_disk_mirror(self)
        seed_owned(self.persist, "Pack.S01", is_dir=True)
        self.assertTrue(self.persist.ownership_get("Pack.S01")["is_dir"])
        self.assertIsNone(self.own.content_reason("Pack.S01"))

    def test_seeded_directory_root_with_files_is_eligible_under_mirror(self):
        install_disk_mirror(self)
        seed_owned(self.persist, "Pack.S02", is_dir=True,
                   files={"e01.mkv": fake_identity(1), "e02.mkv": fake_identity(2)})
        self.assertIsNone(self.own.content_reason("Pack.S02"))

    def test_unseeded_item_is_not_eligible(self):
        install_disk_mirror(self)
        self.assertEqual(REASON_NO_RECORD, self.own.record_reason("Never.Seeded.mkv"))
        self.assertEqual(REASON_NO_RECORD, self.own.content_reason("Never.Seeded.mkv"))

    def test_seeded_record_survives_persist_round_trip(self):
        seed_owned(self.persist, "Show.S01E02.mkv")
        seed_owned(self.persist, "Pack.S01", is_dir=True)
        reloaded = ControllerPersist.from_str(self.persist.to_str())
        self.assertEqual(self.persist.ownership_get("Show.S01E02.mkv"),
                         reloaded.ownership_get("Show.S01E02.mkv"))
        self.assertEqual(self.persist.ownership_get("Pack.S01"),
                         reloaded.ownership_get("Pack.S01"))

    def test_removed_seed_is_not_eligible_again(self):
        install_disk_mirror(self)
        seed_owned(self.persist, "Show.S01E03.mkv")
        self.assertIsNone(self.own.content_reason("Show.S01E03.mkv"))
        self.assertTrue(self.persist.ownership_remove("Show.S01E03.mkv"))
        self.assertEqual(REASON_NO_RECORD, self.own.content_reason("Show.S01E03.mkv"))
        seed_owned(self.persist, "Show.S01E03.mkv")
        self.assertIsNone(self.own.content_reason("Show.S01E03.mkv"))

    def test_seeded_item_without_mirror_is_not_eligible(self):
        seed_owned(self.persist, "Show.S01E04.mkv")
        self.assertIsNone(self.own.record_reason("Show.S01E04.mkv"))
        self.assertIsNotNone(self.own.content_reason("Show.S01E04.mkv"))


if __name__ == "__main__":
    unittest.main()
