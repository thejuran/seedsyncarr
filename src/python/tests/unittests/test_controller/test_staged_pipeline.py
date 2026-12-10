"""Staged transfers at controller level: model feed, publication, Held rows and startup.

Contract encoded here:
- Staged data reaches the model only as staged entries chosen by ownership
  kind; a staging record never borrows a same-named copy in the downloads
  folder, and staged bytes never make a row Downloaded.
- A finished staged release is published by the model pipeline once lftp has
  let go of it and a seedbox scan that started after that is in use. Its row
  becomes Downloaded only after the move, the saved completion and a
  downloads-folder scan that lists it; until then it is shown as Syncing and
  its ownership record is kept, whatever else is in the downloads folder.
- An import notification never counts a staged or unverified item as
  downloaded.
- Held rows keep their reason across cycles and restarts; an unverified
  notice is Held at every size and never pruned.
- At startup the controller checks no-replace support (only when the
  downloads folder exists) and recovers pending publications before any
  command; publication needs the durable save callback.
- Published releases SeedSyncarr transferred are still pruned after import
  (PRUNE-07).

These tests drive a real Controller and a real ModelBuilder through
Controller.process() on a temporary downloads folder, with lftp mocked
(staged_scenario.StagedScenarioBase).
"""

import errno
import os
import shutil
from datetime import datetime, timedelta
from unittest.mock import MagicMock, patch

from controller import AutoQueue, AutoQueuePersist, Controller
from controller import controller as controller_module
from controller import model_pipeline as model_pipeline_module
from controller import staged_publish
from controller.command_processor import CommandProcessor
from controller.controller_persist import ControllerPersist
from controller.extract import ExtractCompletedResult
from controller.model_builder import STAGED_KIND_RECORD
from controller.scan import ScannerResult
from controller.staged_publish import StagedPublisher
from model import ModelFile
from system import SystemFile
from tests.unittests.test_controller.staged_scenario import StagedScenarioBase
from tests.unittests.test_controller.staging_support import staged_path
from tests.unittests.test_controller.test_prune_ownership import D09_NOTICE, LEGACY_JSON

DEFAULT = ModelFile.State.DEFAULT
DOWNLOADING = ModelFile.State.DOWNLOADING
DOWNLOADED = ModelFile.State.DOWNLOADED
EXTRACTED = ModelFile.State.EXTRACTED
HELD = ModelFile.State.HELD
Action = Controller.Command.Action

MOVIE = "Movie.mkv"
PACK = "Pack"
PACK_FILES = {"e1.mkv": 6, "s/e2.mkv": 4}
OTHER = "Other.mkv"

STAGING_NOTICE = (
    "Transfer staging upgrade: downloads are now written to a hidden staging folder and moved into the downloads "
    "folder when complete. Finish active transfers before upgrading. A partial download left in the downloads "
    "folder by an earlier version is not resumed, adopted or deleted: inspect it, move it aside or delete it, then "
    "queue the download again."
)


class _StagedCase(StagedScenarioBase):
    """Shared setups; not collected itself."""

    def _movie(self, staged=10, job=False):
        """Movie.mkv (10 bytes) on the seedbox with a staging record; staged is the staged
        size (10: the finished file, a smaller number: an lftp temp file, 0: nothing)."""
        self._remote(MOVIE, 10)
        rid = self._seed(MOVIE)
        if staged == 10:
            self._stage(MOVIE, 10)
        elif staged:
            self._stage_partial(MOVIE, MOVIE, staged)
        if job:
            self._jobs(MOVIE)
        return rid

    def _other_listed(self):
        """Another item in the downloads folder, listed by one downloads scan."""
        self._remote(OTHER, 3)
        self._place(OTHER, 3)
        self._remote(MOVIE, 10)
        self._cycle()

    def _not_downloaded(self, name):
        if self._has_row(name):
            self.assertNotIn(self._state(name), (DOWNLOADED, EXTRACTED))
        self.assertNotIn(name, self.persist.downloaded_file_names)

    def _published_movie(self):
        rid = self._movie()
        self._until_published(MOVIE)
        self._cycle()
        return rid

    def _recovered_setup(self):
        """A publication interrupted after its move: the release is at the destination and matches."""
        self._remote(MOVIE, 10)
        self._place(MOVIE, 10)
        return self._seed(MOVIE, phase="publishing", pending_files={MOVIE: self._identity(MOVIE)})

    def _held_collision(self):
        self._movie()
        self._cycle()
        self._place(MOVIE, 7)
        self._cycles(4)
        self.assertEqual(HELD, self._state(MOVIE))
        self.assertEqual("collision", self._row(MOVIE).staged_reason)


class TestStagedPublishFlow(_StagedCase):

    def test_staged_transfer_shows_progress_from_staging(self):
        self._movie(staged=4, job=True)
        self._cycle()
        row = self._row(MOVIE)
        self.assertEqual(DOWNLOADING, row.state)
        self.assertEqual(4, row.local_size)
        self.assertEqual(4, row.staged_size)
        self.assertFalse(os.path.lexists(self._path(MOVIE)))

    def test_owned_pruned_after_publication(self):
        """PRUNE-07: a published release SeedSyncarr transferred is pruned after import."""
        rid = self._movie()
        self._until_published(MOVIE)
        self._cycle()
        self.assertTrue(os.path.isfile(self._path(MOVIE)))
        self.assertFalse(os.path.lexists(staged_path(self.dl, rid)))
        self.assertEqual(DOWNLOADED, self._state(MOVIE))
        self._import(MOVIE)
        self._fire(MOVIE)
        self._assert_deleted_once(MOVIE)

    def test_owned_pruned_folder_release(self):
        """PRUNE-07: the same for a folder release."""
        self._remote(PACK, PACK_FILES)
        rid = self._seed(PACK)
        self._stage(PACK, PACK_FILES)
        self._until_published(PACK)
        self._cycle()
        self.assertTrue(os.path.isfile(self._path("Pack/s/e2.mkv")))
        self.assertFalse(os.path.lexists(staged_path(self.dl, rid)))
        self.assertEqual(DOWNLOADED, self._state(PACK))
        self._import("e1.mkv", "e2.mkv")
        self._fire(PACK)
        self._assert_deleted_once(PACK)

    def test_never_downloaded_before_publication(self):
        self._movie(staged=4, job=True)
        self._cycle()
        self._not_downloaded(MOVIE)
        self._stage(MOVIE, 10)
        self._cycle()
        self._not_downloaded(MOVIE)
        self._jobs()
        for _ in range(8):
            self._cycle()
            self._not_downloaded(MOVIE)
            if self._own().is_complete(MOVIE):
                break
        self.assertTrue(self._own().is_complete(MOVIE))

    def test_row_stays_syncing_between_move_and_scan(self):
        self._movie()
        self._until_published(MOVIE)
        # The model of the publication cycle was built before the move.
        self.assertEqual(DOWNLOADING, self._state(MOVIE))
        self._cycle(local_scan=False)
        self.assertEqual(DOWNLOADING, self._state(MOVIE))
        self._assert_no_queue(MOVIE)

    def test_completion_save_failure_row_not_downloaded_until_saved(self):
        """C1: a completion whose durable save failed is not Downloaded, not extracted and not pruned."""
        self._movie()
        strict_calls = []

        def fail_after_first():
            strict_calls.append(1)
            return len(strict_calls) >= 2
        self.fail_strict = fail_after_first
        for _ in range(6):
            self._cycle()
            self._not_downloaded(MOVIE)
        self.assertTrue(os.path.isfile(self._path(MOVIE)))
        self.assertFalse(self._own().is_complete(MOVIE))
        self.assertEqual("publishing", self._own().phase(MOVIE))
        self._import(MOVIE)
        self._fire(MOVIE)
        self._cycle()
        self._not_downloaded(MOVIE)
        self.mock_file_op_manager.extract.assert_not_called()
        self.mock_file_op_manager.delete_local.assert_not_called()

        self.fail_strict = False
        self._until_published(MOVIE)
        self._cycle()
        self.assertEqual(DOWNLOADED, self._state(MOVIE))
        self.assertIn(MOVIE, self.persist.downloaded_file_names)
        self._import(MOVIE)
        self._fire(MOVIE)
        self._assert_deleted_once(MOVIE)

    def test_partial_is_not_published(self):
        self._movie(staged=4)
        self._cycles(5)
        self.assertFalse(os.path.lexists(self._path(MOVIE)))
        self.assertEqual("transferring", self._own().phase(MOVIE))
        self._not_downloaded(MOVIE)

    def test_resumed_pruned(self):
        """PRUNE-07: a staged partial left idle and resumed is published under the same id and pruned."""
        rid = self._movie(staged=4)
        for _ in range(3):
            self._cycle()
            self.assertEqual(rid, self._own().record_id(MOVIE))
        self._jobs(MOVIE)
        self._cycle()
        self.assertEqual(rid, self._own().record_id(MOVIE))
        self._stage(MOVIE, 10)
        self._jobs()
        self._until_published(MOVIE)
        self.assertEqual(rid, self._own().record_id(MOVIE))
        self._cycle()
        self._import(MOVIE)
        self._fire(MOVIE)
        self._assert_deleted_once(MOVIE)

    def test_publish_waits_for_seedbox_listing_started_after_release(self):
        self._movie(job=True)
        self._cycle()
        old = ScannerResult(timestamp=self._clock, files=self._remote_files())
        self._jobs()
        self._cycles(4, remote_scan=old)
        self.assertFalse(self._own().is_complete(MOVIE))
        self.assertFalse(os.path.lexists(self._path(MOVIE)))
        self._until_published(MOVIE)
        self.assertTrue(os.path.isfile(self._path(MOVIE)))

    def test_stopped_item_not_published(self):
        self._movie()
        self.persist.stopped_file_names.add(MOVIE)
        self._cycles(5)
        self.assertFalse(os.path.lexists(self._path(MOVIE)))
        self.assertEqual("transferring", self._own().phase(MOVIE))
        row = self._row(MOVIE)
        self.assertEqual(DEFAULT, row.state)
        self.assertEqual(10, row.staged_size)
        self.assertIs(True, row.staged_stopped)

    def test_restart_interrupted_partial_is_pending_not_failed(self):
        """D-49: a partial interrupted by a restart is shown Pending (staged_stopped False)."""
        self._remote(OTHER, 5)
        self._movie(staged=4)
        self._restart()
        self._cycle()
        row = self._row(MOVIE)
        self.assertEqual(DEFAULT, row.state)
        self.assertEqual(4, row.local_size)
        self.assertEqual(10, row.remote_size)
        self.assertIs(False, row.staged_stopped)
        self.assertIsNone(self._row(OTHER).staged_stopped)
        self.persist.stopped_file_names.add(MOVIE)
        self._cycle()
        self.assertIs(True, self._row(MOVIE).staged_stopped)

    def test_extracted_release_pruned(self):
        """PRUNE-07, D-40: a published archive release with recorded extraction outputs is pruned."""
        files = {"a.rar": 10, "e1.mkv": 10}
        self._remote(PACK, files)
        rid = self._seed(PACK)
        self._stage(PACK, files)
        self._until_published(PACK)
        self._cycle()
        self.assertEqual(DOWNLOADED, self._state(PACK))
        self._place("Pack/v.mkv", 40)
        self._cycle()
        # Both video files imported: only ownership can hold the folder back.
        self._import("e1.mkv", "v.mkv")
        self._fire(PACK)
        self.mock_file_op_manager.delete_local.assert_not_called()
        self.assertTrue(any("v.mkv" in m for m in self._skips(PACK)), self._skips(PACK))

        result = ExtractCompletedResult(datetime.now(), PACK, True)
        result.outputs = [self._ident("Pack/v.mkv")]
        result.sources = [self._ident("Pack/a.rar"), self._ident("Pack/e1.mkv")]
        result.ownership_id = rid
        result.sources_complete = True
        self.mock_file_op_manager.pop_completed_extractions.return_value = [result]
        try:
            self._cycle()
        finally:
            self.mock_file_op_manager.pop_completed_extractions.return_value = []
        self.assertIn("v.mkv", self._record(PACK)["extracted"])
        self._cycle()
        self._import("e1.mkv", "v.mkv")
        self._fire(PACK)
        self._assert_deleted_once(PACK)

    def test_hand_placed_in_published_folder_blocks_prune(self):
        """PRUNE-02: a file added by hand to a published folder blocks its pruning."""
        self._remote(PACK, PACK_FILES)
        self._seed(PACK)
        self._stage(PACK, PACK_FILES)
        self._until_published(PACK)
        self._cycle()
        self._place("Pack/extra.srt", 3)
        self._cycle()
        self._import("e1.mkv", "e2.mkv")
        self._fire(PACK)
        self._assert_not_deleted("Pack/extra.srt", "Pack/e1.mkv")
        self.assertTrue(any("extra.srt" in m for m in self._skips(PACK)), self._skips(PACK))

    def test_publish_uses_reservation(self):
        self._movie()
        held = self.controller._Controller__root_reservations.acquire(MOVIE, "delete")
        self.assertIsNotNone(held)
        self._cycles(4)
        self.assertFalse(self._own().is_complete(MOVIE))
        self.assertFalse(os.path.lexists(self._path(MOVIE)))
        held.release()
        self._until_published(MOVIE)

    def test_published_record_survives_delayed_downloads_scan(self):
        """Round 2, PRUNE-07: a slow downloads scanner never costs a published release its record."""
        self._other_listed()
        self._seed(MOVIE)
        self._stage(MOVIE, 10)
        self._until_published(MOVIE)
        for _ in range(5):
            self._cycle(local_scan=False)
            record = self._record(MOVIE)
            self.assertIsNotNone(record)
            self.assertTrue(record["complete"])
            self.assertEqual(DOWNLOADING, self._state(MOVIE))
            self._assert_no_queue(MOVIE)
        self._cycle()
        self.assertEqual(DOWNLOADED, self._state(MOVIE))
        self._import(MOVIE, OTHER)
        self._fire(MOVIE)
        self._fire(OTHER)
        self._assert_deleted_once(MOVIE)

    def test_published_record_survives_its_own_publication_cycle(self):
        self._other_listed()
        self._seed(MOVIE)
        self._stage(MOVIE, 10)
        self._until_published(MOVIE)
        record = self._record(MOVIE)
        self.assertIsNotNone(record)
        self.assertTrue(record["complete"])

    def test_published_without_staged_snapshot_keeps_record(self):
        self._remote(OTHER, 3)
        self._place(OTHER, 3)
        self._remote(MOVIE, 10)
        self._cycle(staged_scan=False)
        self._seed(MOVIE)
        self._stage(MOVIE, 10)
        self._until_published(MOVIE, staged_scan=False)
        self.assertTrue(self._record(MOVIE)["complete"])
        self._cycle(staged_scan=False, local_scan=False)
        self.assertTrue(self._record(MOVIE)["complete"])
        self._cycle(staged_scan=False)
        self.assertEqual(DOWNLOADED, self._state(MOVIE))
        self._import(MOVIE)
        self._fire(MOVIE)
        self._assert_deleted_once(MOVIE)

    def test_published_copy_removed_before_scan_is_revoked_after_scan(self):
        self._other_listed()
        self._seed(MOVIE)
        self._stage(MOVIE, 10)
        self._until_published(MOVIE)
        os.remove(self._path(MOVIE))
        self._cycle()
        self.assertIsNone(self._record(MOVIE))
        self._import(MOVIE)
        self._fire(MOVIE)
        self.mock_file_op_manager.delete_local.assert_not_called()

    def test_import_before_publication_not_committed_and_partial_resumes(self):
        """Round 2: an import for a staged name does not count it as downloaded."""
        self._movie(staged=4)
        self._place(MOVIE, 10)
        self._cycle()
        self._import(MOVIE)
        for _ in range(3):
            self._cycle()
            self.assertNotIn(MOVIE, self.persist.downloaded_file_names)
            self.assertFalse(self.controller.is_file_downloaded(MOVIE))
        # The same with the import already on record (the import-evidence
        # rule of the model pipeline).
        self.persist.imported_file_names.add(MOVIE)
        for size in (5, 6):
            # The partial grows, so the model is rebuilt in this cycle.
            self._stage_partial(MOVIE, MOVIE, size)
            self._cycle()
            self.assertNotIn(MOVIE, self.persist.downloaded_file_names)
            self.assertFalse(self.controller.is_file_downloaded(MOVIE))
        os.remove(self._path(MOVIE))
        self._stage(MOVIE, 10)
        for _ in range(8):
            self._cycle()
            if self._own().is_complete(MOVIE):
                break
            self.assertNotIn(MOVIE, self.persist.downloaded_file_names)
        self.assertTrue(self._own().is_complete(MOVIE))
        self._cycle()
        self.assertEqual(DOWNLOADED, self._state(MOVIE))
        self.assertIn(MOVIE, self.persist.downloaded_file_names)

    def test_import_under_unverified_notice_not_committed(self):
        self._remote(MOVIE, 10)
        self._seed(MOVIE, phase="unverified")
        self._place(MOVIE, 10)
        self._cycle()
        self._import(MOVIE)
        for _ in range(3):
            self._cycle()
            self.assertNotIn(MOVIE, self.persist.downloaded_file_names)
        self.persist.imported_file_names.add(MOVIE)
        for size in (9, 10):
            # The copy changes, so the model is rebuilt in this cycle.
            self._place(MOVIE, size)
            self._cycle()
            self.assertNotIn(MOVIE, self.persist.downloaded_file_names)


class TestStagedSnapshots(_StagedCase):

    def test_record_missing_from_staged_scan_never_uses_downloads_copy(self):
        """C3: with no staged listing the record is still fed as such; the downloads copy is not its progress."""
        self._movie(staged=4)
        self._place(MOVIE, 10)
        for _ in range(4):
            self._cycle(staged_scan=False)
            row = self._row(MOVIE)
            self.assertNotIn(row.state, (DOWNLOADED, EXTRACTED))
            self.assertIsNone(row.local_size)
            self.assertNotIn(MOVIE, self.persist.downloaded_file_names)
            entry = self._fed(MOVIE)
            self.assertIsNotNone(entry)
            self.assertEqual(STAGED_KIND_RECORD, entry.kind)
            self.assertIsNone(entry.file)
        self.mock_file_op_manager.extract.assert_not_called()
        self._import(MOVIE)
        self._fire(MOVIE)
        self.mock_file_op_manager.delete_local.assert_not_called()

    def test_record_missing_from_one_staged_scan_keeps_staged_kind(self):
        self._movie(staged=4, job=True)
        self._place(MOVIE, 10)
        self._cycle()
        self.assertEqual(4, self._fed(MOVIE).file.size)
        self.assertEqual(4, self._row(MOVIE).local_size)
        self._cycle(staged_scan=[])
        entry = self._fed(MOVIE)
        self.assertEqual(STAGED_KIND_RECORD, entry.kind)
        self.assertIsNone(entry.file)
        self.assertNotEqual(10, self._row(MOVIE).local_size)
        self.assertNotIn(self._state(MOVIE), (DOWNLOADED, EXTRACTED))

    def test_stale_active_snapshot_dropped_when_job_ends(self):
        """C8: an active snapshot never outlives its transfer."""
        self._movie(staged=4, job=True)
        self._cycle(active_scan={MOVIE: 4}, staged_scan=False)
        active_at = self._clock
        self.assertEqual(4, self._row(MOVIE).local_size)
        self._stage(MOVIE, 10)
        self._jobs()
        forced = self.mock_scan_manager.force_local_scan.call_count
        # The staged listing of the full file comes from a scan that started
        # before the active snapshot; only the end of the job retires the
        # snapshot.
        older = ScannerResult(timestamp=active_at - timedelta(milliseconds=500), files=self._scan_staged())
        self._cycle(staged_scan=older)
        self.assertEqual(10, self._fed(MOVIE).file.size)
        self.assertEqual(DOWNLOADING, self._state(MOVIE))
        self.assertGreater(self.mock_scan_manager.force_local_scan.call_count, forced)
        self._until_published(MOVIE)

    def test_fresher_snapshot_wins_while_job_runs(self):
        self._movie(staged=4, job=True)
        older_staged = self._staged_result(offset=-5)
        self._cycle(active_scan={MOVIE: 6}, staged_scan=older_staged)
        self.assertEqual(6, self._row(MOVIE).local_size)
        older_active = ScannerResult(timestamp=self._clock - timedelta(seconds=5),
                                     files=[SystemFile(MOVIE, 6, False)])
        self._cycle(active_scan=older_active, staged_scan=True)
        self.assertEqual(4, self._row(MOVIE).local_size)

    def test_active_snapshot_dropped_when_record_id_changes(self):
        old_id = self._movie(staged=4, job=True)
        self._cycle(active_scan={MOVIE: 6}, staged_scan=False)
        self.assertEqual(6, self._fed(MOVIE).file.size)
        self.persist.ownership_remove(MOVIE)
        new_id = self._seed(MOVIE)
        self.assertNotEqual(old_id, new_id)
        self._cycle(staged_scan=False)
        entry = self._fed(MOVIE)
        self.assertEqual(STAGED_KIND_RECORD, entry.kind)
        self.assertIsNone(entry.file)

    def test_bridge_row_is_syncing_even_with_partial_snapshot(self):
        self._movie(staged=4, job=True)
        self._cycle(active_scan={MOVIE: 4}, staged_scan=False)
        self._stage(MOVIE, 10)
        self._jobs()
        self._until_published(MOVIE, staged_scan=False)
        self._cycle(local_scan=False, staged_scan=False)
        self.assertEqual(DOWNLOADING, self._state(MOVIE))
        self._assert_no_queue(MOVIE)


class TestStagedListingFreshness(_StagedCase):
    """Review WR-01: the staged listing is kept when a staged scan fails or a record folder
    cannot be read, and the automatic queue is told whether it is fresh for a name."""

    def _partial_with_job(self):
        """A transferring record with a partial of 4 of 10 bytes, its job listed, one cycle."""
        rid = self._movie(staged=4, job=True)
        self._cycle()
        self.assertEqual(4, self._fed(MOVIE).file.size)
        return rid

    def _pipeline(self):
        return self.controller._Controller__model_pipeline

    def _fresh(self, name=MOVIE):
        return self._pipeline().staged_listing_fresh(name)

    def _failed_staged(self):
        result = ScannerResult(timestamp=self._clock, files=[], failed=True, error_message="unavailable")
        result.monotonic_start = self._mono
        return result

    def test_failed_staged_scan_keeps_the_listing(self):
        self._partial_with_job()
        self._cycle(staged_scan=self._failed_staged())
        self.assertEqual(4, self._fed(MOVIE).file.size)

    def test_unread_folder_keeps_its_last_listing(self):
        self._partial_with_job()
        with self._display_scan_failing_for(MOVIE):
            for _ in range(2):
                self._cycle()
                entry = self._fed(MOVIE)
                self.assertIsNotNone(entry.file)
                self.assertEqual(4, entry.file.size)

    def test_kept_listing_of_an_unread_folder_never_beats_a_newer_active_snapshot(self):
        self._partial_with_job()
        with self._display_scan_failing_for(MOVIE):
            self._cycle(active_scan={MOVIE: 8})
            self.assertEqual(8, self._fed(MOVIE).file.size)
            for _ in range(2):
                self._cycle()
                self.assertEqual(8, self._fed(MOVIE).file.size)

    def test_unread_folder_without_an_earlier_listing_has_no_snapshot(self):
        self._partial_with_job()
        self._restart()
        with self._display_scan_failing_for(MOVIE):
            self._cycle()
            self.assertIsNone(self._fed(MOVIE).file)

    def test_staged_listing_fresh_rules(self):
        self._partial_with_job()
        self._restart()
        self.assertTrue(self._fresh("Nothing.mkv"))
        # No staged scan was fed in this run yet
        self.assertFalse(self._fresh())
        self._jobs(MOVIE)
        self._cycle()
        # The job is listed
        self.assertFalse(self._fresh())
        self._tick()
        mid = self._staged_result()
        self._jobs()
        self._cycle(staged_scan=mid)
        # That scan started before the job was seen gone
        self.assertFalse(self._fresh())
        self._cycle()
        self.assertTrue(self._fresh())
        self._cycle(staged_scan=self._failed_staged())
        self.assertFalse(self._fresh())
        # A good scan that started before the failed one was read
        self._cycle(staged_scan=mid)
        self.assertFalse(self._fresh())
        self._cycle()
        self.assertTrue(self._fresh())
        with self._display_scan_failing_for(MOVIE):
            self._cycle()
            self.assertFalse(self._fresh())
        self._cycle()
        self.assertTrue(self._fresh())

    def test_record_whose_folder_is_confirmed_absent_qualifies(self):
        self._partial_with_job()
        shutil.rmtree(self._record_dir(MOVIE))
        self._jobs()
        self._cycles(2)
        self.assertTrue(self._fresh())
        self.assertIsNotNone(self._record(MOVIE))

    def test_gate_state_follows_the_record(self):
        self._partial_with_job()
        self._jobs()
        self._cycle()
        self.persist.ownership_remove(MOVIE)
        self._cycle()
        self.assertTrue(self._fresh())
        self.assertNotIn(MOVIE, self._pipeline()._staged_idle_marks)

        self._seed(MOVIE)
        self._stage_partial(MOVIE, MOVIE, 4)
        self._cycle()
        self.assertFalse(self._fresh())
        self._cycle()
        self.assertTrue(self._fresh())

        # Replaced by a new record of the same name, with no cycle in between
        old_id = self._record(MOVIE)["id"]
        self.persist.ownership_remove(MOVIE)
        self._seed(MOVIE)
        self._stage_partial(MOVIE, MOVIE, 4)
        self.assertNotEqual(old_id, self._record(MOVIE)["id"])
        self._cycle()
        self.assertFalse(self._fresh())
        self._cycle()
        self.assertTrue(self._fresh())

        # lftp's status unavailable for one cycle
        self.mock_lftp_manager.status.side_effect = lambda: None
        self._cycle()
        self.assertFalse(self._fresh())
        self.mock_lftp_manager.status.side_effect = self._statuses
        self._cycle()
        self.assertFalse(self._fresh())
        self._cycle()
        self.assertTrue(self._fresh())


class TestStagedHeldRows(_StagedCase):

    def test_collision_mid_transfer_held(self):
        """STAGE-04, D-42: a copy placed at the destination before publication holds the release."""
        self._held_collision()
        row = self._row(MOVIE)
        self.assertEqual(10, row.staged_size)
        self.assertEqual(7, os.path.getsize(self._path(MOVIE)))
        self.assertFalse(self._own().is_complete(MOVIE))
        self._import(MOVIE)
        self._fire(MOVIE)
        self.mock_file_op_manager.delete_local.assert_not_called()

    def test_collision_cleared_auto_publishes(self):
        """D-43: once the destination is clear the release is published with no command."""
        self._held_collision()
        os.remove(self._path(MOVIE))
        self._until_published(MOVIE)
        self._cycle()
        self.assertEqual(DOWNLOADED, self._state(MOVIE))
        self.mock_lftp_manager.queue.assert_not_called()

    def test_collision_stopped_not_auto_published(self):
        self._held_collision()
        self.persist.stopped_file_names.add(MOVIE)
        os.remove(self._path(MOVIE))
        self._cycles(5)
        self.assertFalse(self._own().is_complete(MOVIE))
        self.assertFalse(os.path.lexists(self._path(MOVIE)))

    def test_source_gone_row_stays_visible(self):
        """D-48: a release gone from the seedbox stays listed as Held."""
        self._movie()
        self._remote_gone(MOVIE)
        self._cycles(5)
        self.assertTrue(self._has_row(MOVIE))
        row = self._row(MOVIE)
        self.assertEqual(HELD, row.state)
        self.assertEqual("source_gone", row.staged_reason)
        self.assertEqual(10, row.staged_size)
        self.assertIsNone(row.remote_size)

    def test_source_gone_needs_two_different_scans(self):
        self._movie()
        self._remote_gone(MOVIE)
        self._cycle()
        same = ScannerResult(timestamp=self._clock + timedelta(milliseconds=500), files=self._remote_files())
        self._cycles(5, remote_scan=same)
        self.assertNotEqual(HELD, self._state(MOVIE))
        self.assertIsNone(self._own().held_reason(MOVIE))
        self._cycles(3)
        self.assertEqual(HELD, self._state(MOVIE))
        self.assertEqual("source_gone", self._row(MOVIE).staged_reason)

    def test_staged_invalid_row(self):
        self._movie()
        self._write(os.path.join(self._record_dir(MOVIE), "extra.txt"), 3)
        self._cycles(4)
        self.assertEqual(HELD, self._state(MOVIE))
        self.assertEqual("staged_invalid", self._row(MOVIE).staged_reason)

    def test_publish_failed_row(self):
        self._movie()
        with patch("controller.staged_publish.no_replace_rename",
                   side_effect=OSError(errno.EXDEV, "Cross-device link")):
            self._cycles(4)
        self.assertEqual(HELD, self._state(MOVIE))
        self.assertEqual("publish_failed", self._row(MOVIE).staged_reason)
        self.assertEqual(10, os.path.getsize(self._staged_file(MOVIE)))
        self.assertTrue(any("Moving 'Movie.mkv' into the downloads folder failed" in m
                            for m in self._child_messages("error")))

    def test_held_survives_restart(self):
        """D-36: the record id, reason and staged bytes survive a restart."""
        self._held_collision()
        rid = self._own().record_id(MOVIE)
        self._restart()
        self._cycle()
        self.assertEqual(rid, self._own().record_id(MOVIE))
        self.assertEqual("collision", self._own().held_reason(MOVIE))
        self.assertEqual(10, os.path.getsize(self._staged_file(MOVIE)))
        self.assertEqual(HELD, self._state(MOVIE))
        self.assertEqual("collision", self._row(MOVIE).staged_reason)

    def test_unverified_row(self):
        """D-51: an unverified notice is Held with no staged size and never pruned."""
        self._remote(MOVIE, 10)
        self._seed(MOVIE, phase="unverified")
        self._place(MOVIE, 6)
        self._cycles(3)
        row = self._row(MOVIE)
        self.assertEqual(HELD, row.state)
        self.assertEqual("unverified", row.staged_reason)
        self.assertIsNone(row.staged_size)
        self._import(MOVIE)
        self._fire(MOVIE)
        self.mock_file_op_manager.delete_local.assert_not_called()

    def _assert_unverified_held(self):
        for _ in range(3):
            self._cycle()
            row = self._row(MOVIE)
            self.assertEqual(HELD, row.state)
            self.assertEqual("unverified", row.staged_reason)
        self.mock_file_op_manager.extract.assert_not_called()
        self._import(MOVIE)
        self._fire(MOVIE)
        self.mock_file_op_manager.delete_local.assert_not_called()
        self._assert_refused(self._command(Action.DELETE_LOCAL, MOVIE), 409)
        self._assert_refused(self._command(Action.EXTRACT, MOVIE), 409)
        self.assertNotIn(self._state(MOVIE), (DOWNLOADED, EXTRACTED))

    def test_unverified_full_size_copy_is_held_not_downloaded(self):
        """D-51: a full-size copy under a notice is Held, never Downloaded, extracted or pruned."""
        self._remote(MOVIE, 10)
        self._seed(MOVIE, phase="unverified")
        self._place(MOVIE, 10)
        self._assert_unverified_held()
        self.assertNotIn(MOVIE, self.persist.downloaded_file_names)
        # The same with the name already in the downloaded and extracted lists.
        self.persist.downloaded_file_names.add(MOVIE)
        self.persist.extracted_file_names.add(MOVIE)
        self._save_state()
        self._restart()
        self._assert_unverified_held()

    def test_unverified_notice_retired_when_copy_removed(self):
        self._remote(MOVIE, 10)
        self._seed(MOVIE, phase="unverified")
        self._place(MOVIE, 6)
        self._cycle()
        os.remove(self._path(MOVIE))
        self._cycles(4)
        self.assertIsNone(self._record(MOVIE))
        self.assertEqual(DEFAULT, self._state(MOVIE))
        self.mock_file_op_manager.delete_local.assert_not_called()


class TestSafePublishUnavailable(_StagedCase):

    def _patch_probe(self, value):
        patcher = patch("controller.staged_publish.probe_no_replace", return_value=value)
        probe = patcher.start()
        self.addCleanup(patcher.stop)
        return probe

    def _status_flag(self):
        return self.mock_context.status.controller.safe_publish_available

    def test_publish_unavailable_staged_rows_held(self):
        self._patch_probe(False)
        self._rebuild()
        self._movie()
        self._remote("Part.mkv", 10)
        self._seed("Part.mkv")
        self._stage_partial("Part.mkv", "Part.mkv", 4)
        self.persist.stopped_file_names.add("Part.mkv")
        self._cycles(5)
        self.assertEqual(HELD, self._state(MOVIE))
        self.assertEqual("safe_publish_unavailable", self._row(MOVIE).staged_reason)
        self.assertEqual(DEFAULT, self._state("Part.mkv"))
        self.assertFalse(os.path.lexists(self._path(MOVIE)))
        self.assertIs(False, self._status_flag())

    def test_publish_unavailable_from_move_errno(self):
        self._movie()
        self._cycle()
        with patch("controller.staged_publish.no_replace_rename", side_effect=OSError(errno.EINVAL, "Invalid")), \
                patch("controller.staged_publish.probe_no_replace", return_value=False):
            self._cycles(4)
            self.assertIs(False, self._status_flag())
            self.assertEqual(HELD, self._state(MOVIE))
            self.assertEqual("safe_publish_unavailable", self._row(MOVIE).staged_reason)

    def test_publish_unavailable_recovers_without_restart(self):
        probe = self._patch_probe(False)
        self._rebuild()
        self._movie()
        self._cycles(3)
        self.assertEqual(HELD, self._state(MOVIE))
        self.assertIs(False, self._status_flag())
        probe.return_value = True
        self._mono += 30
        self._until_published(MOVIE)
        self.assertIs(True, self._status_flag())

    def test_publish_available_status_true_after_startup_probe(self):
        self.mock_context.status.controller.safe_publish_available = None
        self._rebuild()
        self.assertIs(True, self._status_flag())
        self.assertEqual("available", self._own().safe_publish_status)


class TestStartupWiring(_StagedCase):

    def test_probe_and_recover_run_before_commands(self):
        order = []
        real_probe = StagedPublisher.probe
        real_recover = StagedPublisher.recover_at_startup
        real_handle = CommandProcessor.handle

        def probe(publisher):
            order.append("probe")
            return real_probe(publisher)

        def recover(publisher):
            order.append("recover")
            return real_recover(publisher)

        def handle(processor, file, command):
            order.append("handle")
            return real_handle(processor, file, command)

        with patch.object(StagedPublisher, "probe", probe), \
                patch.object(StagedPublisher, "recover_at_startup", recover), \
                patch.object(CommandProcessor, "handle", handle):
            self._rebuild()
            self._put_model_file(MOVIE)
            self._command(Action.STOP, MOVIE)
        self.assertEqual(["probe", "recover", "handle"], order)

    def test_downloads_folder_absent_status_unknown_not_available(self):
        """C4: without the downloads folder the support check is postponed and nothing is assumed."""
        missing = os.path.join(self.tmp, "absent")
        self._set_downloads(missing)
        with patch("controller.staged_publish.probe_no_replace", return_value=True) as probe:
            self._rebuild()
            probe.assert_not_called()
        self.assertFalse(os.path.exists(missing))
        self.assertEqual("unknown", self._own().safe_publish_status)
        self.assertFalse(self._own().safe_publish_available)
        self.assertIs(False, self.mock_context.status.controller.safe_publish_available)

    def test_downloads_folder_appears_later_is_probed_before_publishing(self):
        later = os.path.join(self.tmp, "later")
        self._set_downloads(later)
        events = []
        real_probe = staged_publish.probe_no_replace
        real_rename = staged_publish.no_replace_rename

        def probe(path, create_root=True):
            events.append("probe")
            return real_probe(path)

        def rename(*args):
            events.append("move")
            return real_rename(*args)

        with patch("controller.staged_publish.probe_no_replace", side_effect=probe), \
                patch("controller.staged_publish.no_replace_rename", side_effect=rename):
            self._rebuild()
            self.assertEqual([], events)
            os.makedirs(later)
            self._movie()
            self._until_published(MOVIE)
        self.assertEqual("probe", events[0])
        self.assertIn("move", events)
        self.assertTrue(os.path.isfile(self._path(MOVIE)))

    def test_crash_mid_publication_recovered_at_restart(self):
        """STAGE-03: a publication interrupted after its move is completed at startup and pruned later."""
        self._recovered_setup()
        self._restart()
        self.assertTrue(self._own().is_complete(MOVIE))
        self._cycle()
        self.assertEqual(DOWNLOADED, self._state(MOVIE))
        self._import(MOVIE)
        self._fire(MOVIE)
        self._assert_deleted_once(MOVIE)

    def _replace_destination(self):
        """Replace the destination with another file of the same name and size (a new inode)."""
        self._place(MOVIE + ".new", 10)
        os.replace(self._path(MOVIE + ".new"), self._path(MOVIE))

    def test_crash_mid_publication_mismatch_is_held_notice(self):
        self._recovered_setup()
        self._replace_destination()
        self._restart()
        self._cycle()
        self.assertEqual(HELD, self._state(MOVIE))
        self.assertEqual("unverified", self._row(MOVIE).staged_reason)
        self._import(MOVIE)
        self._fire(MOVIE)
        self.mock_file_op_manager.delete_local.assert_not_called()

    def test_restart_keeps_staged_partial_record(self):
        """C7: recovery and the legacy startup voiding both keep a staged partial's record."""
        rid = self._movie(staged=4)
        partial = self._staged_file(MOVIE) + ".lftp"
        self._restart()
        self.assertEqual(rid, self._own().record_id(MOVIE))
        self.assertEqual("transferring", self._own().phase(MOVIE))
        self.assertEqual(4, os.path.getsize(partial))
        self._stage(MOVIE, 10)
        self._until_published(MOVIE)
        self.assertEqual(rid, self._own().record_id(MOVIE))

    def test_startup_changes_are_saved(self):
        self._recovered_setup()
        self._replace_destination()
        before = self.persist_callback.call_count
        self._restart()
        self.assertEqual("unverified", self._own().phase(MOVIE))
        self.assertGreater(self.persist_callback.call_count, before)
        on_disk = ControllerPersist.from_file(self.state_path)
        self.assertEqual("unverified", on_disk.ownership_phase(MOVIE))

    def test_crash_recovered_record_not_retired_before_first_downloads_scan(self):
        """Round 2: a publication completed by recovery keeps its record until a later downloads scan."""
        self._remote(OTHER, 3)
        self._place(OTHER, 3)
        self._recovered_setup()
        started_before = self._clock
        self._restart()
        self.assertTrue(self._own().is_complete(MOVIE))
        stale = ScannerResult(timestamp=started_before - timedelta(seconds=1), files=[SystemFile(OTHER, 3, False)])
        self._cycle(local_scan=stale)
        for _ in range(5):
            self._cycle(local_scan=False)
            record = self._record(MOVIE)
            self.assertIsNotNone(record)
            self.assertTrue(record["complete"])
        self._cycle()
        self.assertEqual(DOWNLOADED, self._state(MOVIE))
        self._import(MOVIE)
        self._fire(MOVIE)
        self._assert_deleted_once(MOVIE)

    def test_controller_without_strict_callback_never_publishes(self):
        self._rebuild(strict=False)
        self._movie()
        self._cycles(5)
        self.assertFalse(self._own().is_complete(MOVIE))
        self.assertEqual("transferring", self._own().phase(MOVIE))
        self.assertFalse(os.path.lexists(self._path(MOVIE)))
        self._rebuild(strict=True)
        self._until_published(MOVIE)

    def test_controller_passes_strict_callback_to_ownership(self):
        self._movie()
        self.saves.clear()
        self._until_published(MOVIE)
        self.assertEqual(2, self.saves.count("strict"))
        self._remote("Two.mkv", 10)
        self._seed("Two.mkv")
        self._stage("Two.mkv", 10)
        self._cycle()
        self._place("Two.mkv", 2)
        self.saves.clear()
        self._cycles(4)
        self.assertEqual("collision", self._own().held_reason("Two.mkv"))
        self.assertIn("ordinary", self.saves)
        self.assertEqual(1, self.saves.count("strict"))

    def test_no_staging_folder_left_by_probe(self):
        self._rebuild()
        self.assertEqual([], os.listdir(self.dl))


class TestStagingUpgradeNotice(_StagedCase):

    def test_upgrade_logs_both_notices_once(self):
        self.controller.logger.warning.reset_mock()
        self._build(persist=ControllerPersist.from_str(LEGACY_JSON))
        warnings = self._messages("warning")
        self.assertEqual(1, warnings.count(D09_NOTICE))
        self.assertEqual(1, warnings.count(STAGING_NOTICE))
        self.assertLess(warnings.index(D09_NOTICE), warnings.index(STAGING_NOTICE))
        self.controller.logger.warning.reset_mock()
        self._rebuild()
        warnings = self._messages("warning")
        self.assertNotIn(D09_NOTICE, warnings)
        self.assertNotIn(STAGING_NOTICE, warnings)

    def test_upgrade_notice_not_on_fresh_install(self):
        self.controller.logger.warning.reset_mock()
        self._build(persist=ControllerPersist(max_tracked_files=100))
        warnings = self._messages("warning")
        self.assertNotIn(D09_NOTICE, warnings)
        self.assertNotIn(STAGING_NOTICE, warnings)

    def test_staging_upgrade_notice_text(self):
        self.assertEqual(STAGING_NOTICE, getattr(controller_module, "_STAGING_UPGRADE_NOTICE", None))


class TestActiveScanPairs(_StagedCase):

    def test_running_staged_transfer_sent_as_pair(self):
        rid = self._movie(staged=4)
        self._remote(OTHER, 10)
        self.mock_file_op_manager.get_active_extracting_file_names.return_value = ["Extracting.Pack"]
        self._jobs(MOVIE, OTHER)
        self._cycle()
        entries = self.mock_scan_manager.update_active_files.call_args.args[0]
        self.assertIn((MOVIE, rid), entries)
        self.assertNotIn(MOVIE, entries)
        self.assertIn(OTHER, entries)
        self.assertIn("Extracting.Pack", entries)


class TestVerifiedSourceGonePipeline(_StagedCase):
    """
    D-58 and D-63 through the real pipeline: a release whose staged copy
    matched a fresh seedbox listing is still moved when its seedbox copy is
    gone, while a listing that shows more than staging removes the check.
    """

    SECOND = "Second.mkv"

    def _build_auto_queue(self):
        """A real AutoQueue on the current controller, as the unmounted-folder tests build it."""
        autoqueue = self.mock_context.config.autoqueue
        autoqueue.enabled = True
        autoqueue.patterns_only = False
        # An unset mock attribute is truthy and would switch on automatic extraction.
        autoqueue.auto_extract = False
        autoqueue.remote_stability_seconds = 0
        autoqueue.local_stability_seconds = 0
        auto_queue = AutoQueue(self.mock_context, AutoQueuePersist(), self.controller)
        auto_queue.logger = MagicMock()
        return auto_queue

    def _round(self, auto_queue):
        self._cycle()
        auto_queue.process()
        self._cycle()

    def _cycles_without(self, name, count):
        """New seedbox scans, one per cycle; the downloads folder never holds name."""
        for _ in range(count):
            self._cycle()
            self.assertFalse(os.path.lexists(self._path(name)))

    def test_collision_held_release_is_published_after_the_seedbox_copy_and_the_collision_are_gone(self):
        self._held_collision()
        rid = self.persist.ownership_id(MOVIE)
        self._remote_gone(MOVIE)
        self._cycles(4)
        self.assertEqual(HELD, self._state(MOVIE))
        self.assertEqual("collision", self._row(MOVIE).staged_reason)
        self.assertEqual(7, os.path.getsize(self._path(MOVIE)))
        self._unplace(MOVIE)
        self._until_published(MOVIE)
        self.assertEqual(10, os.path.getsize(self._path(MOVIE)))
        self.assertFalse(os.path.lexists(staged_path(self.dl, rid, MOVIE)))
        self.assertTrue(self._own().is_complete(MOVIE))
        self._cycles(4)
        self.assertIsNotNone(self._record(MOVIE))
        self.assertTrue(self._own().is_complete(MOVIE))
        self.assertTrue(self._has_row(MOVIE))
        self.assertNotEqual(HELD, self._state(MOVIE))
        self.assertIsNone(self._row(MOVIE).staged_reason)
        # With no seedbox copy the row is a local-only row, as for any
        # published release whose seedbox copy went away; a real auto-queue
        # shows that nothing queues it again.
        auto_queue = self._build_auto_queue()
        for _ in range(3):
            self._round(auto_queue)
        self.mock_lftp_manager.queue.assert_not_called()

    def test_checked_release_survives_a_restart_and_is_published_when_the_seedbox_copy_is_gone(self):
        """Models a process restart: the state is read back from the saved file."""
        self._held_collision()
        self._restart()
        self._remote_gone(MOVIE)
        self._unplace(MOVIE)
        self._until_published(MOVIE)
        self.assertTrue(self._own().is_complete(MOVIE))

    def test_release_published_from_a_saved_check_is_pruned_like_one_whose_seedbox_copy_went_later(self):
        """
        A release moved from a saved check is an ordinary published release;
        whatever pruning does with a published release whose seedbox copy is
        gone, it does the same with this one.
        """
        self._held_collision()
        self._remote_gone(MOVIE)
        self._cycles(2)
        self._unplace(MOVIE)
        self._until_published(MOVIE)
        self._remote(self.SECOND, 10)
        self._seed(self.SECOND)
        self._stage(self.SECOND, 10)
        self._until_published(self.SECOND)
        self._remote_gone(self.SECOND)
        self._cycles(2)
        self.assertEqual(self._own().is_complete(MOVIE), self._own().is_complete(self.SECOND))
        self._import(MOVIE)
        self._fire(MOVIE)
        self._cycle()
        self._import(self.SECOND)
        self._fire(self.SECOND)
        self._cycle()
        deleted = [c.args[0].name for c in self.mock_file_op_manager.delete_local.call_args_list]
        self.assertEqual(MOVIE in deleted, self.SECOND in deleted)
        self.assertEqual(os.path.lexists(self._path(MOVIE)), os.path.lexists(self._path(self.SECOND)))

    def test_a_larger_listing_during_a_collision_hold_blocks_publication(self):
        """D-63: a listing that shows more than staging removes the check, also during a collision hold."""
        self._held_collision()
        rid = self.persist.ownership_id(MOVIE)
        self._remote(MOVIE, 12)
        self._cycles(4)
        self.assertEqual(HELD, self._state(MOVIE))
        self.assertEqual("collision", self._row(MOVIE).staged_reason)
        self._remote_gone(MOVIE)
        self._cycles(2)
        self._unplace(MOVIE)
        self._cycles_without(MOVIE, 4)
        self.assertEqual(10, os.path.getsize(staged_path(self.dl, rid, MOVIE)))
        self.assertFalse(self._own().is_complete(MOVIE))
        self.assertEqual(HELD, self._state(MOVIE))
        self.assertEqual("source_gone", self._row(MOVIE).staged_reason)

    def test_checked_release_whose_staged_copy_changed_is_held_as_not_matching_when_the_seedbox_copy_is_gone(self):
        """A checked release whose staged copy changed afterwards reads as a mismatch, not as removed before the check."""
        self._held_collision()
        rid = self.persist.ownership_id(MOVIE)
        staged = staged_path(self.dl, rid, MOVIE)
        with open(staged, "ab") as f:
            f.write(b"x")
        self._remote_gone(MOVIE)
        self._cycles(2)
        self._unplace(MOVIE)
        self._cycles_without(MOVIE, 4)
        self.assertEqual(HELD, self._state(MOVIE))
        self.assertEqual("staged_invalid", self._row(MOVIE).staged_reason)
        self.assertFalse(os.path.lexists(self._path(MOVIE)))
        self.assertFalse(self._own().is_complete(MOVIE))
        self.assertEqual(11, os.path.getsize(staged))

    def test_a_gone_path_hold_row_leaves_held_when_the_seedbox_lists_the_release_again(self):
        """D-72: a row held as staged_invalid by the gone path leaves Held once the seedbox lists the release again."""
        self._held_collision()
        self._write(os.path.join(self._record_dir(MOVIE), MOVIE + ".lftp"), 1)
        self._remote_gone(MOVIE)
        self._cycles(2)
        self._unplace(MOVIE)
        self._cycles_without(MOVIE, 4)
        self.assertEqual(HELD, self._state(MOVIE))
        self.assertEqual("staged_invalid", self._row(MOVIE).staged_reason)
        self._remote(MOVIE, 10)
        self._cycles(3)
        self.assertNotEqual(HELD, self._state(MOVIE))
        self.assertIsNone(self._row(MOVIE).staged_reason)
        self.assertIsNone(self._record(MOVIE)["held_reason"])
        self.assertFalse(os.path.lexists(self._path(MOVIE)))

    def test_a_smaller_listing_after_the_check_still_publishes(self):
        """D-63: a listing that shows less than staging counts like a gone seedbox copy."""
        self._held_collision()
        self._remote(MOVIE, 4)
        self._cycles(2)
        self.assertEqual(HELD, self._state(MOVIE))
        self.assertEqual("collision", self._row(MOVIE).staged_reason)
        self._unplace(MOVIE)
        self._until_published(MOVIE)
        self.assertEqual(10, os.path.getsize(self._path(MOVIE)))
        self.assertTrue(self._own().is_complete(MOVIE))
        self._assert_no_queue(MOVIE)

    def test_an_over_limit_listing_during_a_collision_hold_blocks_publication(self):
        """Codex round 2, HIGH 1: a fresh listing with more entries than can be verified removes the check."""
        self._remote(PACK, PACK_FILES)
        rid = self._seed(PACK)
        self._stage(PACK, PACK_FILES)
        self._cycle()
        self._place(PACK, 7)
        self._cycles(4)
        self.assertEqual(HELD, self._state(PACK))
        self.assertEqual("collision", self._row(PACK).staged_reason)
        with patch.object(model_pipeline_module, "_AUTO_DELETE_BFS_NODE_LIMIT", 1):
            self._cycles(4)
            self.assertEqual(HELD, self._state(PACK))
            self.assertEqual("staged_invalid", self._row(PACK).staged_reason)
            self._remote_gone(PACK)
        self._unplace(PACK)
        self._cycles_without(PACK, 4)
        for rel, size in PACK_FILES.items():
            self.assertEqual(size, os.path.getsize(staged_path(self.dl, rid, PACK, *rel.split("/"))))
        self.assertFalse(self._own().is_complete(PACK))
        self.assertEqual(HELD, self._state(PACK))
        self.assertEqual("source_gone", self._row(PACK).staged_reason)

    def test_a_release_whose_collision_is_removed_after_a_larger_listing_is_resumed(self):
        """
        D-67: with no collision and only larger or extra files on the seedbox,
        the release goes back to waiting and is resumed like any unfinished
        transfer. A stored collision reason that stayed after the item was
        removed kept the row Held, and nothing ever queued it again.
        """
        self._held_collision()
        self._remote(MOVIE, 12)
        self._cycles(3)
        self.assertEqual(HELD, self._state(MOVIE))
        self.assertEqual("collision", self._row(MOVIE).staged_reason)
        rid = self.persist.ownership_id(MOVIE)
        self._unplace(MOVIE)
        auto_queue = self._build_auto_queue()
        for _ in range(6):
            self._round(auto_queue)
            if self.mock_lftp_manager.queue.called:
                break
        self.assertNotEqual(HELD, self._state(MOVIE))
        self.assertIsNone(self._row(MOVIE).staged_reason)
        self.assertIsNone(self._record(MOVIE)["held_reason"])
        self.assertEqual([(MOVIE, False, staged_path(self.dl, rid))],
                         [c.args for c in self.mock_lftp_manager.queue.call_args_list])
        self.assertFalse(os.path.lexists(self._path(MOVIE)))
        self.assertEqual(10, os.path.getsize(staged_path(self.dl, rid, MOVIE)))
        self.assertFalse(self._own().is_complete(MOVIE))

    def test_a_mismatch_hold_is_not_resumed_when_a_listing_shows_only_more(self):
        """
        Owner ruling D-69: a mismatch hold stays as it is when a later
        listing shows only more than staging; the transfer is not queued
        again by that.
        """
        name = "MixedPack"
        self._remote(name, {"e1.mkv": 5, "Season 1/e2.mkv": 5})
        rid = self._seed(name)
        self._stage(name, {"e1.mkv": 6, "Season 1/e2.mkv": 4})
        self._cycles(4)
        self.assertEqual(HELD, self._state(name))
        self.assertEqual("staged_invalid", self._row(name).staged_reason)
        self._remote(name, {"e1.mkv": 6, "Season 1/e2.mkv": 5})
        auto_queue = self._build_auto_queue()
        for _ in range(6):
            self._round(auto_queue)
            self.assertEqual(HELD, self._state(name))
            self.assertEqual("staged_invalid", self._row(name).staged_reason)
            self.assertEqual("staged_invalid", self._record(name)["held_reason"])
            self.mock_lftp_manager.queue.assert_not_called()
            self.assertFalse(os.path.lexists(self._path(name)))
        self.assertEqual(6, os.path.getsize(staged_path(self.dl, rid, name, "e1.mkv")))
        self.assertEqual(4, os.path.getsize(staged_path(self.dl, rid, name, "Season 1", "e2.mkv")))
        self.assertFalse(self._own().is_complete(name))
