"""Staged records on a downloads folder that is present but empty (a locked or unmounted share).

Contract encoded here (CR-01, STAGE-03, D-36, D-48, D-49):
- The staging root is never removed by SeedSyncarr while records exist, so
  its absence means "this is not the folder the transfers were written to".
  Neither startup recovery, nor the idle rule, nor a publication attempt
  reads it as "nothing staged": every transferring, Held and publishing
  record keeps its record id, phase and held reason.
- Nothing is created, moved or deleted in the empty folder standing in for
  the downloads folder, and the real tree set aside is byte-identical
  afterwards.
- Once the real folder is back, the records are shown as before.
- D-55: while the staging root is missing and a transfer is recorded in it,
  nothing is queued, neither by the automatic queue nor by hand, and no
  staging root is made in the stand-in. Transfers resume by themselves
  once the folder is back and a fresh staged scan has been read, within the
  automatic queue's normal retry wait.
- Review WR-01: a missing staging root or an unreadable record folder is
  never read as "nothing staged". A finished release waiting to be moved
  keeps its last staged listing and is not submitted to lftp again: the
  automatic queue waits for a successful staged scan that started after the
  last failed one and after lftp let go of the name, also after a restart,
  after an outage, when a job ended after the last staged scan, and when a
  resumed job ended before lftp ever listed it. A staging root that is gone
  or replaced when the scanner checks it during a staged scan is a failed
  scan as well, so the listing is kept and nothing is queued again. Open
  limit, accepted for 1.8.2 (D-57, backlog 999.11): a root that goes away
  and is back as the same directory while one record folder is listed is
  not seen; test_root_away_and_back_within_one_record_scan_is_not_detected
  in test_staged_scanner.py records it.
  Delete staged copy ends the pause for a transferring record once no other
  such record is left; it is refused for a record that is being published.

These tests drive a real Controller with a real ModelBuilder and a real
state file (staged_scenario.StagedScenarioBase); the D-55 tests add a real
AutoQueue on that controller.
"""

import contextlib
import copy
import os
import shutil
from unittest.mock import MagicMock, patch

from datetime import timedelta

from common import Constants
from controller import AutoQueue, AutoQueuePersist, Controller
from controller import staged_publish
from controller.command_processor import REFUSAL_STAGING_UNAVAILABLE
from controller.controller_persist import ControllerPersist
from controller.delete.delete_process import DeleteStagedProcess
from model import ModelFile
from tests.unittests.test_controller.staged_scenario import StagedScenarioBase
from tests.unittests.test_controller.staging_support import staged_path

DEFAULT = ModelFile.State.DEFAULT
DOWNLOADING = ModelFile.State.DOWNLOADING
HELD = ModelFile.State.HELD

Action = Controller.Command.Action

PARTIAL = "Partial.mkv"
SECOND = "Second.mkv"
HELD_NAME = "Held.mkv"
PUB = "Pub.mkv"
GONE = "Gone.mkv"
BACK = "Back.mkv"
NEW = "New.mkv"
FIN = "Fin.mkv"
PACK = "Pack"


def _tree_snapshot(path):
    """Every entry below path with its inode and, for files, its bytes."""
    result = {}
    for dirpath, dirnames, filenames in os.walk(path):
        for fname in filenames:
            full = os.path.join(dirpath, fname)
            st = os.lstat(full)
            with open(full, "rb") as f:
                result[os.path.relpath(full, path)] = (st.st_ino, f.read())
        for dname in dirnames:
            full = os.path.join(dirpath, dname)
            result[os.path.relpath(full, path) + "/"] = os.lstat(full).st_ino
    return result


class _UnmountedFolderHelpers:
    """The unmount and remount helpers and the fixtures shared by the classes below."""

    def _unmount(self):
        """The downloads folder set aside and an empty folder in its place."""
        self.away = self.dl + "-away"
        self.addCleanup(shutil.rmtree, self.away, True)
        os.rename(self.dl, self.away)
        os.mkdir(self.dl)
        return self.away

    def _remount(self):
        """The real downloads folder back; fails when anything was created in the stand-in."""
        os.rmdir(self.dl)
        os.rename(self.away, self.dl)

    def _ids(self, *names):
        return {name: self._record(name)["id"] for name in names}

    def _assert_kept(self, ids, phases, held):
        for name, record_id in ids.items():
            record = self._record(name)
            self.assertIsNotNone(record, name)
            self.assertEqual(record_id, record["id"], name)
            self.assertEqual(phases[name], record["phase"], name)
            self.assertEqual(held.get(name), record["held_reason"], name)

    def _assert_nothing_done(self):
        self.mock_lftp_manager.queue.assert_not_called()
        self.mock_file_op_manager.delete_local.assert_not_called()

    def _partial_and_held(self):
        """A transferring partial listed on the seedbox, and an item Held for a real collision."""
        self._remote(PARTIAL, 10)
        self._seed(PARTIAL, is_dir=False)
        self._stage_partial(PARTIAL, PARTIAL, 4)
        self._remote(HELD_NAME, 10)
        self._seed(HELD_NAME, is_dir=False, held_reason="collision")
        self._stage(HELD_NAME, 10)
        self._place(HELD_NAME, 7)


class TestStagedRecordsOnEmptyDownloadsFolder(_UnmountedFolderHelpers, StagedScenarioBase):

    # Startup

    def test_restart_with_empty_downloads_folder_keeps_every_staged_record(self):
        self._partial_and_held()
        self._remote(PUB, 10)
        self._seed(PUB, is_dir=False, phase="publishing",
                   pending_files={PUB: {"size": 10, "mtime_ns": 1, "ino": 1, "dev": 1, "run": "previous-run"}})
        self._stage(PUB, 10)
        self._save_state()
        ids = self._ids(PARTIAL, HELD_NAME, PUB)
        phases = {PARTIAL: "transferring", HELD_NAME: "transferring", PUB: "publishing"}
        held = {HELD_NAME: "collision"}
        before = _tree_snapshot(self.dl)

        self._unmount()
        self._restart()
        self._assert_kept(ids, phases, held)
        self._cycles(3)
        self._assert_kept(ids, phases, held)
        self._assert_nothing_done()
        self.assertEqual(DEFAULT, self._state(PARTIAL))
        self.assertEqual(HELD, self._state(HELD_NAME))
        self.assertEqual("collision", self._row(HELD_NAME).staged_reason)
        self.assertEqual([], os.listdir(self.dl))
        self.assertEqual(before, _tree_snapshot(self.away))
        on_disk = self._record(PUB)
        self.assertEqual("publishing", on_disk["phase"])

        self._remount()
        self._restart()
        for name, record_id in ids.items():
            self.assertEqual(record_id, self._record(name)["id"], name)
        self._cycle()
        self.assertEqual(HELD, self._state(HELD_NAME))
        self.assertEqual("collision", self._row(HELD_NAME).staged_reason)
        self._assert_nothing_done()

    # During a run

    def test_downloads_folder_emptied_during_run_keeps_transferring_and_held_records(self):
        self._partial_and_held()
        ids = self._ids(PARTIAL, HELD_NAME)
        phases = {PARTIAL: "transferring", HELD_NAME: "transferring"}
        held = {HELD_NAME: "collision"}
        self._restart()
        self._cycle()
        self.assertEqual(HELD, self._state(HELD_NAME))
        before = _tree_snapshot(self.dl)

        self._unmount()
        self._cycles(4)
        self._assert_kept(ids, phases, held)
        self.assertEqual(HELD, self._state(HELD_NAME))
        self.assertEqual("collision", self._row(HELD_NAME).staged_reason)
        self.assertEqual([], os.listdir(self.dl))
        self.assertEqual(before, _tree_snapshot(self.away))

        self._remount()
        self._cycles(2)
        self._assert_kept(ids, phases, held)
        self.assertEqual(HELD, self._state(HELD_NAME))
        self.assertEqual("collision", self._row(HELD_NAME).staged_reason)
        self._assert_nothing_done()

    def test_held_reasons_unchanged_through_publication_cycles_while_unmounted(self):
        self._remote(BACK, 10)
        self._seed(BACK, is_dir=False, held_reason="source_gone")
        self._stage(BACK, 10)
        self._remote(GONE, 10)
        self._seed(GONE, is_dir=False)
        self._stage(GONE, 10)
        self._save_state()
        ids = self._ids(BACK, GONE)
        phases = {BACK: "transferring", GONE: "transferring"}
        held = {BACK: "source_gone"}
        self._restart()
        before = _tree_snapshot(self.dl)

        self._unmount()
        self._remote_gone(GONE)
        self._cycles(6)
        self._assert_kept(ids, phases, held)
        self.assertEqual([], os.listdir(self.dl))
        self.assertEqual(before, _tree_snapshot(self.away))
        self._assert_nothing_done()


class TestStagingUnavailablePause(_UnmountedFolderHelpers, StagedScenarioBase):
    """D-55 through a real controller and a real AutoQueue on an empty stand-in folder."""

    PAUSE_LINE = AutoQueue.PAUSE_MESSAGE
    RESUME_LINE = AutoQueue.RESUME_MESSAGE

    # Helpers

    def _build_auto_queue(self):
        """A real AutoQueue on the current controller; call it again after every _restart()."""
        autoqueue = self.mock_context.config.autoqueue
        autoqueue.enabled = True
        autoqueue.patterns_only = False
        # An unset mock attribute is truthy and would switch on automatic extraction.
        autoqueue.auto_extract = False
        autoqueue.remote_stability_seconds = 0
        autoqueue.local_stability_seconds = 0
        self.auto_queue = AutoQueue(self.mock_context, AutoQueuePersist(), self.controller)
        # Its own logger, so its lines are told apart from the controller's children
        self.auto_queue.logger = MagicMock()
        return self.auto_queue

    def _round(self):
        """A controller cycle, the auto-queue's sweep, and a cycle that processes what it sent."""
        self._cycle()
        self.auto_queue.process()
        self._cycle()

    def _rounds(self, count):
        for _ in range(count):
            self._round()

    def _aq_lines(self, level, message):
        method = getattr(self.auto_queue.logger, level)
        return [c for c in method.call_args_list if c.args and c.args[0] == message]

    def _three_records(self):
        """A transferring partial, an item Held for a collision, and a publishing record; saved."""
        self._partial_and_held()
        self._remote(PUB, 10)
        self._seed(PUB, is_dir=False, phase="publishing",
                   pending_files={PUB: {"size": 10, "mtime_ns": 1, "ino": 1, "dev": 1, "run": "previous-run"}})
        self._stage(PUB, 10)
        self._save_state()
        return self._snapshot_records(PARTIAL, HELD_NAME, PUB)

    def _snapshot_records(self, *names):
        return {name: dict(self._record(name)) for name in names}

    def _assert_records(self, snapshot):
        for name, before in snapshot.items():
            record = self._record(name)
            self.assertIsNotNone(record, name)
            for key in ("id", "phase", "held_reason", "pending_files"):
                self.assertEqual(before.get(key), record.get(key), "{} {}".format(name, key))

    def _assert_stand_in_empty(self):
        self.assertEqual([], os.listdir(self.dl))

    def _user_queue(self, name):
        cmd = Controller.Command(Action.QUEUE, name, origin=Controller.Command.Origin.USER)
        callback = MagicMock()
        cmd.add_callback(callback)
        self.controller.queue_command(cmd)
        self.controller.process()
        return cmd, callback

    def _assert_staging_refusal(self, name):
        cmd, callback = self._user_queue(name)
        self._assert_refused(callback, 503)
        self.assertEqual(REFUSAL_STAGING_UNAVAILABLE, cmd.refusal_kind)

    def _lftp_queued(self):
        return [c.args for c in self.mock_lftp_manager.queue.call_args_list]

    def _staging_root(self):
        return os.path.join(self.dl, Constants.TRANSFER_STAGING_DIR_NAME)

    def _run_delete_worker(self):
        """Run the real staged-delete worker for the captured call; returns (on_done, logged lines)."""
        call = self.mock_file_op_manager.delete_staged.call_args
        record_id = call.args[0] if call.args else call.kwargs["record_id"]
        with self.assertLogs("DeleteStagedProcess", level="DEBUG") as logs:
            DeleteStagedProcess(staging_root=self._staging_root(), record_id=record_id).run_once()
        return call.kwargs["on_done"], logs.output

    def _delete_staged(self, name):
        """Delete staged copy through the real command, the real worker, then the completion."""
        record_id = self._record(name)["id"]
        self.mock_file_op_manager.delete_staged.reset_mock()
        callback = self._command(Action.DELETE_STAGED, name)
        callback.on_failure.assert_not_called()
        self.mock_file_op_manager.delete_staged.assert_called_once()
        call = self.mock_file_op_manager.delete_staged.call_args
        self.assertEqual(record_id, call.args[0] if call.args else call.kwargs["record_id"])
        on_done, logged = self._run_delete_worker()
        # The worker's part on its own: nothing created, the record still there
        self._assert_stand_in_empty()
        self.assertIsNotNone(self._record(name))
        on_done()
        return logged

    # Automatic queue

    def test_auto_queue_never_resumes_a_kept_partial_on_an_unmounted_folder(self):
        records = self._three_records()
        partial_id = records[PARTIAL]["id"]
        self._unmount()
        self._restart()
        self._build_auto_queue()
        self._cycle()
        self.assertEqual(DEFAULT, self._state(PARTIAL))

        self._rounds(6)
        self.mock_lftp_manager.queue.assert_not_called()
        self._assert_stand_in_empty()
        self._assert_records(records)

        self._restart()
        self._build_auto_queue()
        self._cycle()
        self.assertEqual(DEFAULT, self._state(PARTIAL))
        self._rounds(3)
        self.mock_lftp_manager.queue.assert_not_called()
        self._assert_stand_in_empty()
        self._assert_records(records)

        self._remount()
        for _ in range(6):
            self._round()
            if self.mock_lftp_manager.queue.called:
                break
        self.assertEqual([(PARTIAL, False, staged_path(self.dl, partial_id))], self._lftp_queued())
        self.assertEqual(partial_id, self._record(PARTIAL)["id"])
        self.assertIsNotNone(self._record(HELD_NAME))
        self.assertIsNotNone(self._record(PUB))

    def test_pause_is_logged_once_per_pause(self):
        self._three_records()
        self._unmount()
        self._restart()
        self._build_auto_queue()
        self._cycle()
        self._rounds(6)
        self.assertEqual(1, len(self._aq_lines("warning", self.PAUSE_LINE)))
        self.assertEqual(0, len(self._aq_lines("info", self.RESUME_LINE)))

        self._remount()
        for _ in range(6):
            self._round()
            if self.mock_lftp_manager.queue.called:
                break
        self._rounds(2)
        self.assertEqual(1, len(self._aq_lines("warning", self.PAUSE_LINE)))
        self.assertEqual(1, len(self._aq_lines("info", self.RESUME_LINE)))

    def test_queue_refused_and_nothing_created_when_folder_is_emptied_during_a_run(self):
        self._three_records()
        self._remote(NEW, 10)
        self._restart()
        self._cycle()
        self._build_auto_queue()
        # What the run on the real folder left (its startup recovery already
        # resolved the publishing record's stale pending files)
        records = self._snapshot_records(PARTIAL, HELD_NAME, PUB)

        self._unmount()
        self._cycle()
        self.assertEqual(DEFAULT, self._state(PARTIAL))
        self.assertTrue(self.mock_context.status.controller.safe_publish_available)

        self._rounds(4)
        self.mock_lftp_manager.queue.assert_not_called()
        self._assert_stand_in_empty()

        self._assert_staging_refusal(PARTIAL)
        self._assert_staging_refusal(NEW)
        self.assertIsNone(self._record(NEW))
        self._assert_stand_in_empty()
        self._assert_records(records)
        self.mock_lftp_manager.queue.assert_not_called()

        self._remount()
        _, callback = self._user_queue(PARTIAL)
        callback.on_failure.assert_not_called()
        callback.on_success.assert_called_once()
        self.assertEqual([(PARTIAL, False, staged_path(self.dl, records[PARTIAL]["id"]))], self._lftp_queued())

    def test_item_queued_just_before_the_folder_went_away_resumes_after_the_retry_wait(self):
        records = self._three_records()
        partial_id = records[PARTIAL]["id"]
        self._restart()
        self._cycle()
        # A staged scan that started after the partial was first seen in this run
        self._cycle()
        self._build_auto_queue()
        self.assertEqual(DEFAULT, self._state(PARTIAL))
        first_scan = self.mock_context.status.controller.latest_remote_scan_time

        # The command is sent and its retry wait stamped on the real folder...
        self.auto_queue.process()
        # ...and the folder goes away before the cycle that processes it
        self._unmount()
        self._cycle()
        self.mock_lftp_manager.queue.assert_not_called()
        self._assert_stand_in_empty()

        self._rounds(3)
        self.mock_lftp_manager.queue.assert_not_called()
        self._assert_stand_in_empty()

        self._remount()
        self._tick(1)
        self._rounds(2)
        self.mock_lftp_manager.queue.assert_not_called()
        self.assertEqual(1, len(self._aq_lines("info", self.RESUME_LINE)))

        # Move the scan clock to the first value plus the retry wait
        elapsed = (self._clock - first_scan).total_seconds()
        self._tick(AutoQueue.REQUEUE_COOLDOWN_SECONDS - elapsed)
        for _ in range(2):
            self._round()
            if self.mock_lftp_manager.queue.called:
                break
        self.assertEqual([(PARTIAL, False, staged_path(self.dl, partial_id))], self._lftp_queued())
        self.assertEqual(partial_id, self._record(PARTIAL)["id"])

    # A finished release waiting to be moved (review WR-01)

    def _finished_waiting(self, name, files):
        """name staged complete with its job listed, after a restart and one cycle; a real AutoQueue."""
        self._remote(name, files)
        self._seed(name, is_dir=not isinstance(files, int))
        self._stage(name, files)
        self._save_state()
        self._restart()
        self._jobs(name)
        self._cycle()
        self._build_auto_queue()
        total = files if isinstance(files, int) else sum(files.values())
        self.assertEqual(DOWNLOADING, self._state(name))
        self.assertEqual("transferring", self._record(name)["phase"])
        self.assertEqual(total, self._row(name).staged_size)
        return self._record(name)["id"]

    def _assert_published_without_a_queue(self, name, record_id, limit=6):
        for _ in range(limit):
            self._cycle()
            if self._record(name)["phase"] == "published":
                break
        self.assertEqual("published", self._record(name)["phase"])
        self.mock_lftp_manager.queue.assert_not_called()
        self.assertEqual(record_id, self._record(name)["id"])

    def _pass_before_the_next_staged_scan(self):
        self.auto_queue.process()
        self._cycle(staged_scan=False)

    def _partial_saved(self):
        """A transferring partial (4 of 10 bytes) listed on the seedbox; saved."""
        self._remote(PARTIAL, 10)
        rid = self._seed(PARTIAL, is_dir=False)
        self._stage_partial(PARTIAL, PARTIAL, 4)
        self._save_state()
        return rid

    def _stale_partial_then_complete(self):
        """FIN: the last staged scan held a partial; a newer active scan shows completion."""
        self._remote(FIN, 10)
        self._seed(FIN, is_dir=False)
        self._stage_partial(FIN, FIN, 4)
        self._save_state()
        self._restart()
        self._jobs(FIN)
        self._cycle()
        self._build_auto_queue()
        self._stage(FIN, 10)
        self._cycle(staged_scan=False, active_scan={FIN: 10})
        self.assertEqual(DOWNLOADING, self._state(FIN))
        self.assertEqual(10, self._row(FIN).staged_size)
        return self._record(FIN)["id"]

    def test_finished_unpublished_release_stays_syncing_while_the_folder_is_away(self):
        record_id = self._finished_waiting(FIN, 10)
        records = self._snapshot_records(FIN)
        self._unmount()
        self._jobs()
        for _ in range(3):
            self._round()
            self.assertEqual(DOWNLOADING, self._state(FIN))
            self.assertEqual(10, self._row(FIN).staged_size)
            self._assert_records(records)
            self._assert_stand_in_empty()
            self.mock_lftp_manager.queue.assert_not_called()
        self._remount()
        self._assert_published_without_a_queue(FIN, record_id)

    def test_finished_unpublished_release_is_not_queued_again_after_the_folder_is_back(self):
        record_id = self._finished_waiting(FIN, 10)
        self._unmount()
        self._jobs()
        self._rounds(3)
        self._remount()
        self._pass_before_the_next_staged_scan()
        self.mock_lftp_manager.queue.assert_not_called()
        self._assert_published_without_a_queue(FIN, record_id)

    def test_finished_unpublished_folder_release_is_not_queued_again_after_the_folder_is_back(self):
        record_id = self._finished_waiting(PACK, {"e1.mkv": 5, "e2.mkv": 5})
        self._unmount()
        self._jobs()
        self._rounds(3)
        self._remount()
        self._pass_before_the_next_staged_scan()
        self.mock_lftp_manager.queue.assert_not_called()
        self._assert_published_without_a_queue(PACK, record_id)

    def test_finished_release_is_not_queued_again_after_a_restart_while_the_folder_was_away(self):
        self._remote(FIN, 10)
        record_id = self._seed(FIN, is_dir=False)
        self._stage(FIN, 10)
        self._save_state()
        self._unmount()
        self._restart()
        self._build_auto_queue()
        self._rounds(2)
        self._remount()
        self._pass_before_the_next_staged_scan()
        self.mock_lftp_manager.queue.assert_not_called()
        self._assert_published_without_a_queue(FIN, record_id)

    def test_release_finished_after_the_last_staged_scan_is_not_queued_again(self):
        record_id = self._stale_partial_then_complete()
        self._unmount()
        self._jobs()
        self._rounds(2)
        self._remount()
        self._pass_before_the_next_staged_scan()
        self.mock_lftp_manager.queue.assert_not_called()
        self._assert_published_without_a_queue(FIN, record_id)

    def test_release_whose_job_just_ended_is_not_queued_before_a_fresh_staged_scan(self):
        # Also the case of a share that drops within one scan interval of
        # completion: no staged scan has started since the job ended.
        record_id = self._stale_partial_then_complete()
        self._jobs()
        self._cycle(staged_scan=False)
        self.assertEqual(DEFAULT, self._state(FIN))
        self.assertEqual(4, self._row(FIN).staged_size)
        self._pass_before_the_next_staged_scan()
        self.mock_lftp_manager.queue.assert_not_called()
        self._assert_published_without_a_queue(FIN, record_id)

    def test_scan_result_from_the_outage_read_late_does_not_open_the_queue(self):
        partial_id = self._partial_saved()
        self._restart()
        self._cycle()
        self._build_auto_queue()
        # A good scan that started after the partial's own mark and before the outage
        self._tick()
        before = self._staged_result()
        self._unmount()
        during = self._staged_result()
        self._rounds(2)
        self._remount()

        self._cycle(staged_scan=during)
        self._pass_before_the_next_staged_scan()
        self.mock_lftp_manager.queue.assert_not_called()

        self._cycle(staged_scan=before)
        self._pass_before_the_next_staged_scan()
        self.mock_lftp_manager.queue.assert_not_called()

        self._cycle()
        self._pass_before_the_next_staged_scan()
        self.assertEqual([(PARTIAL, False, staged_path(self.dl, partial_id))], self._lftp_queued())

    def test_kept_partial_resumes_by_itself_after_a_fresh_staged_scan(self):
        partial_id = self._partial_saved()
        self._unmount()
        self._restart()
        self._build_auto_queue()
        self._rounds(2)
        self._remount()
        self._pass_before_the_next_staged_scan()
        self.mock_lftp_manager.queue.assert_not_called()
        for _ in range(3):
            self._round()
            if self.mock_lftp_manager.queue.called:
                break
        self.assertEqual([(PARTIAL, False, staged_path(self.dl, partial_id))], self._lftp_queued())
        self.assertEqual(partial_id, self._record(PARTIAL)["id"])

    def test_kept_partial_resumes_after_the_wall_clock_went_back(self):
        partial_id = self._partial_saved()
        self._unmount()
        self._restart()
        self._build_auto_queue()
        self._rounds(2)
        self._remount()
        self._pass_before_the_next_staged_scan()
        # The wall clock alone steps back; the monotonic clock does not
        self._clock = self._clock - timedelta(hours=2)
        for _ in range(3):
            self._round()
            if self.mock_lftp_manager.queue.called:
                break
        self.assertEqual([(PARTIAL, False, staged_path(self.dl, partial_id))], self._lftp_queued())
        self.assertEqual(partial_id, self._record(PARTIAL)["id"])

    def test_resumed_job_that_ends_before_its_first_status_poll_is_not_queued_again(self):
        partial_id = self._partial_saved()
        self._restart()
        self._cycles(2)
        self._build_auto_queue()
        # Resumed by hand; a manual queue stamps no retry wait
        _, callback = self._user_queue(PARTIAL)
        callback.on_success.assert_called_once()
        self.assertEqual(1, len(self._lftp_queued()))
        # The job runs and ends without ever being listed
        self._stage(PARTIAL, 10)
        self.assertEqual(DEFAULT, self._state(PARTIAL))
        self.assertEqual(4, self._row(PARTIAL).staged_size)
        self.auto_queue.process()
        self._cycle(staged_scan=False, remote_scan=False)
        self.assertEqual(1, len(self._lftp_queued()))
        for _ in range(6):
            self._cycle()
            if self._record(PARTIAL)["phase"] == "published":
                break
        self.assertEqual("published", self._record(PARTIAL)["phase"])
        self.assertEqual(1, len(self._lftp_queued()))
        self.assertEqual(partial_id, self._record(PARTIAL)["id"])

    def test_new_item_without_a_record_is_queued_without_waiting(self):
        self._remote(NEW, 10)
        self._save_state()
        self._restart()
        self._build_auto_queue()
        self._cycle(staged_scan=False)
        self.auto_queue.process()
        self._cycle(staged_scan=False)
        self.assertEqual([NEW], [args[0] for args in self._lftp_queued()])

    def test_unreadable_record_folder_keeps_a_finished_release_out_of_the_queue(self):
        record_id = self._finished_waiting(FIN, 10)
        self._jobs()
        with self._display_scan_failing_for(FIN):
            for _ in range(2):
                self._cycle(remote_scan=False)
                self.auto_queue.process()
                self._cycle(remote_scan=False)
                self.mock_lftp_manager.queue.assert_not_called()
                self.assertEqual(DOWNLOADING, self._state(FIN))
                self.assertEqual(10, self._row(FIN).staged_size)
        self._assert_published_without_a_queue(FIN, record_id)

    def test_unreadable_record_folder_after_a_restart_is_not_queued(self):
        self._remote(FIN, 10)
        record_id = self._seed(FIN, is_dir=False)
        self._stage(FIN, 10)
        self._save_state()
        with self._display_scan_failing_for(FIN):
            self._restart()
            self._build_auto_queue()
            # Feeds the seedbox listing, without which the row is no candidate
            self._cycle()
            self._cycle(remote_scan=False)
            row = self._row(FIN)
            self.assertEqual(DEFAULT, row.state)
            self.assertEqual(10, row.remote_size)
            self.assertTrue(row.local_size is None or row.local_size < 10)
            self.assertEqual("transferring", self._record(FIN)["phase"])
            self.auto_queue.process()
            self._cycle(remote_scan=False)
            self.mock_lftp_manager.queue.assert_not_called()
        self._assert_published_without_a_queue(FIN, record_id)

    # The folder goes away during a staged scan (review WR-01, second review)

    @contextlib.contextmanager
    def _folder_lost_during_the_staged_scan(self, name, read_as_empty=False):
        """The first scan of name's record folder sets the downloads folder aside and then
        runs for real (it fails, the path is gone) or, with read_as_empty, returns an empty
        listing. Every other scan is real. The trigger looks at the path on purpose: the
        downloads-folder scan uses the same method and runs first in a cycle. Yields the
        list of record folder paths at which the folder was lost."""
        from system import SystemScanner as RealScanner
        real_scan = RealScanner.scan
        lost = []

        def scan(this):
            record_id = self.persist.ownership_id(name)
            if not lost and record_id is not None and os.path.basename(this.path_to_scan) == record_id:
                lost.append(this.path_to_scan)
                self._unmount()
                if read_as_empty:
                    return []
            return real_scan(this)

        with patch("controller.scan.staged_scanner.SystemScanner.scan", autospec=True, side_effect=scan):
            yield lost

    def _lose_the_folder_during_a_staged_scan(self, name, files, read_as_empty=False):
        """name finished and waiting to be moved; then one cycle whose staged scan loses the
        downloads folder at name's record folder. Returns (record id, records saved before)."""
        record_id = self._finished_waiting(name, files)
        self._jobs()
        # lftp is seen without the job; without a newer seedbox listing the publisher waits
        self._cycle(remote_scan=False)
        total = files if isinstance(files, int) else sum(files.values())
        self.assertEqual(DOWNLOADING, self._state(name))
        self.assertEqual(total, self._row(name).staged_size)
        self.assertEqual("transferring", self._record(name)["phase"])
        records = self._snapshot_records(name)
        with self._folder_lost_during_the_staged_scan(name, read_as_empty) as lost:
            self._cycle(remote_scan=False)
        # Lost during the staged scan, not before it
        self.assertEqual(1, len(lost))
        return record_id, records

    def test_finished_release_stays_syncing_when_the_folder_goes_away_during_a_staged_scan(self):
        record_id, records = self._lose_the_folder_during_a_staged_scan(FIN, 10)

        def check():
            self.assertEqual(DOWNLOADING, self._state(FIN))
            self.assertEqual(10, self._row(FIN).staged_size)
            self.assertIs(False, self.controller.is_staged_listing_fresh(FIN))
            self._assert_records(records)
            self._assert_stand_in_empty()
            self.mock_lftp_manager.queue.assert_not_called()

        check()
        for _ in range(2):
            self._round()
            check()
        self._remount()
        self._assert_published_without_a_queue(FIN, record_id)

    def test_finished_release_is_not_queued_again_when_the_folder_goes_away_during_a_staged_scan(self):
        record_id, _ = self._lose_the_folder_during_a_staged_scan(FIN, 10)
        self._remount()
        self._pass_before_the_next_staged_scan()
        self.mock_lftp_manager.queue.assert_not_called()
        self._assert_published_without_a_queue(FIN, record_id)

    def test_finished_folder_release_is_not_queued_again_when_the_folder_goes_away_during_a_staged_scan(self):
        record_id, _ = self._lose_the_folder_during_a_staged_scan(PACK, {"e1.mkv": 5, "e2.mkv": 5})
        self._remount()
        self._pass_before_the_next_staged_scan()
        self.mock_lftp_manager.queue.assert_not_called()
        self._assert_published_without_a_queue(PACK, record_id)

    def test_finished_release_is_not_queued_again_when_a_staged_scan_reads_its_folder_as_empty_while_the_folder_goes_away(self):
        record_id, _ = self._lose_the_folder_during_a_staged_scan(FIN, 10, read_as_empty=True)
        self._remount()
        self._pass_before_the_next_staged_scan()
        self.mock_lftp_manager.queue.assert_not_called()
        self._assert_published_without_a_queue(FIN, record_id)

    def test_interrupted_support_check_then_restart_keeps_every_record(self):
        records = self._three_records()
        self._unmount()
        with patch("controller.staged_publish.os.rmdir", side_effect=OSError("interrupted")):
            self._restart()
        self._assert_stand_in_empty()
        self._assert_records(records)

        self._restart()
        self._assert_stand_in_empty()
        self._assert_records(records)
        self._build_auto_queue()
        self._rounds(3)
        self.mock_lftp_manager.queue.assert_not_called()
        self._assert_stand_in_empty()
        self._assert_records(records)

    # The pause in the status stream

    def _staging_available(self):
        return self.mock_context.status.controller.staging_available

    def test_status_reports_the_pause_while_the_staging_folder_is_away(self):
        self._remote(PARTIAL, 10)
        self._seed(PARTIAL, is_dir=False)
        self._stage_partial(PARTIAL, PARTIAL, 4)
        self._save_state()
        self._restart()
        self._cycle()
        self.assertIs(True, self._staging_available())

        self._unmount()
        self._cycle()
        self.assertIs(True, self.controller.is_staging_unavailable())
        self.assertIs(False, self._staging_available())

        self._remount()
        self._cycle()
        self.assertIs(True, self._staging_available())

    def test_status_reports_no_pause_once_no_transfer_is_recorded_in_staging(self):
        self._remote(PARTIAL, 10)
        self._seed(PARTIAL, is_dir=False)
        self._stage_partial(PARTIAL, PARTIAL, 4)
        self._save_state()
        self._unmount()
        self._restart()
        self._cycle()
        self.assertIs(False, self._staging_available())

        self._delete_staged(PARTIAL)
        self.assertIsNone(self._record(PARTIAL))
        self._cycle()
        self.assertIs(True, self._staging_available())
        # Still away: the stand-in is in place, nothing was created in it
        self._assert_stand_in_empty()

    def test_status_reports_no_pause_when_nothing_is_staged(self):
        self._remote(NEW, 10)
        self._save_state()
        self._restart()
        self._unmount()
        self._cycle()
        self.assertIs(True, self._staging_available())

    def _safe_publish_available(self):
        return self.mock_context.status.controller.safe_publish_available

    def _safe_move_status_recovers(self, away, back):
        """A user-stopped transfer in staging, a start with the staging folder away, then the folder back."""
        self._remote(PARTIAL, 10)
        self._seed(PARTIAL, is_dir=False)
        self._stage_partial(PARTIAL, PARTIAL, 4)
        self.persist.stopped_file_names.add(PARTIAL)
        self._save_state()
        record = copy.deepcopy(self._record(PARTIAL))
        away()
        self._restart()
        check = MagicMock(wraps=staged_publish.probe_no_replace)
        with patch.object(staged_publish, "probe_no_replace", check):
            for _ in range(3):
                self._cycle()
                self.assertIs(False, self._safe_publish_available())
                self.assertIs(False, self._staging_available())
            self.assertEqual(0, check.call_count)
            back()
            self._cycle()
            self.assertIs(True, self._staging_available())
            self.assertIs(True, self._safe_publish_available())
            self.assertEqual(1, check.call_count)
            self._cycles(3)
            self.assertEqual(1, check.call_count)
        self.assertEqual("available", self._own().safe_publish_status)
        self.mock_lftp_manager.queue.assert_not_called()
        self.assertEqual(record, self._record(PARTIAL))

    def test_safe_move_status_recovers_by_itself_when_the_share_is_back_and_nothing_is_queued(self):
        """D-75, D-55: with the whole downloads folder away at start, the status clears without a Queue."""
        self._safe_move_status_recovers(self._unmount, self._remount)

    def test_safe_move_status_recovers_by_itself_when_the_staging_folder_is_renamed_back_and_nothing_is_queued(self):
        """D-75, D-55: with only the staging folder renamed away at start, the status clears without a Queue."""
        def away():
            os.rename(self._staging_root(), self._staging_root() + "-away")

        def back():
            os.rename(self._staging_root() + "-away", self._staging_root())
        self._safe_move_status_recovers(away, back)

    _CHECK_NOT_RUN_AT_START = (
        "The safe-move check of the downloads folder was not run because the folder is missing or "
        "is not a folder; new transfers do not start until a check passes. A check can run when a "
        "transfer is queued, when a finished transfer is ready to be moved, and at the next start "
        "if the folder is there then; no check is scheduled on a timer")
    _NOT_AVAILABLE = "Safe move into the downloads folder is not available"

    def test_a_start_without_the_downloads_folder_says_the_check_was_not_run_and_owes_none(self):
        """D-76 as amended: the startup line says the check was not run; nothing is owed to the cycle."""
        self._remote(PARTIAL, 10)
        self._seed(PARTIAL, is_dir=False)
        self._stage_partial(PARTIAL, PARTIAL, 4)
        self.persist.stopped_file_names.add(PARTIAL)
        self._save_state()
        record = copy.deepcopy(self._record(PARTIAL))
        away = self.dl + "-away"
        self.addCleanup(shutil.rmtree, away, True)
        os.rename(self.dl, away)
        self._restart()
        self.assertEqual(1, self._messages("info").count(self._CHECK_NOT_RUN_AT_START),
                         "the startup line has the new text once")
        self.assertEqual([], [m for m in self._messages("info") if "postponed" in m])
        self.assertIs(False, self._safe_publish_available())
        self.assertEqual("unknown", self._own().safe_publish_status)
        publisher = self.controller._Controller__publisher
        check = MagicMock(wraps=staged_publish.probe_no_replace)
        with patch.object(staged_publish, "probe_no_replace", check):
            for _ in range(3):
                self._mono += 31.0
                self._cycle(local_scan=False, staged_scan=False)
                self.assertIs(False, self._safe_publish_available())
            self.assertIs(False, publisher._probe_postponed, "nothing is owed while the folder is missing")
            self.assertEqual(0, check.call_count)
            self.assertFalse(os.path.lexists(self.dl))
            os.rename(away, self.dl)
            for _ in range(3):
                self._mono += 31.0
                self._cycle()
                self.assertIs(False, self._safe_publish_available())
            self.assertIs(False, publisher._probe_postponed)
            self.assertEqual(0, check.call_count)
        self.assertEqual("unknown", self._own().safe_publish_status)
        self.assertEqual([], [m for m in self._messages("error") + self._child_messages("error")
                              if self._NOT_AVAILABLE in m])
        self.mock_lftp_manager.queue.assert_not_called()
        self.assertEqual(record, self._record(PARTIAL))

    # Delete staged copy as the way out

    def test_delete_staged_copy_of_a_kept_partial_ends_the_pause(self):
        self._remote(PARTIAL, 10)
        self._seed(PARTIAL, is_dir=False)
        self._stage_partial(PARTIAL, PARTIAL, 4)
        self._remote(NEW, 10)
        self._save_state()
        before = _tree_snapshot(self.dl)
        self._unmount()
        self._restart()
        self._cycle()

        self.assertTrue(self.controller.is_staging_unavailable())
        self._assert_staging_refusal(NEW)

        logged = self._delete_staged(PARTIAL)
        self.assertIn("staging folder unavailable", " ".join(logged))
        self.assertIsNone(self._record(PARTIAL))
        self.assertIsNone(ControllerPersist.from_file(self.state_path).ownership_get(PARTIAL))
        self.assertFalse(self.controller.is_staging_unavailable())

        _, callback = self._user_queue(NEW)
        callback.on_failure.assert_not_called()
        callback.on_success.assert_called_once()
        self.assertEqual(NEW, self._lftp_queued()[-1][0])

        # The real folder back; the transfer just started went into the stand-in
        shutil.rmtree(self.dl)
        os.rename(self.away, self.dl)
        # Accepted limit (g) of D-56: the bytes stay on the share, the record is gone
        self.assertEqual(before, _tree_snapshot(self.dl))
        self.assertIsNone(self._record(PARTIAL))

    def test_delete_staged_copy_of_one_of_two_records_keeps_the_pause(self):
        self._remote(PARTIAL, 10)
        self._seed(PARTIAL, is_dir=False)
        self._stage_partial(PARTIAL, PARTIAL, 4)
        self._remote(SECOND, 10)
        self._seed(SECOND, is_dir=False)
        self._stage_partial(SECOND, SECOND, 3)
        self._remote(NEW, 10)
        self._save_state()
        before = _tree_snapshot(self.dl)
        second = self._snapshot_records(SECOND)
        self._unmount()
        self._restart()
        self._cycle()

        self._delete_staged(PARTIAL)
        self.assertIsNone(self._record(PARTIAL))
        self._assert_records(second)
        self.assertTrue(self.controller.is_staging_unavailable())
        self._assert_staging_refusal(NEW)
        self._assert_stand_in_empty()

        self._delete_staged(SECOND)
        self.assertIsNone(self._record(SECOND))
        self.assertFalse(self.controller.is_staging_unavailable())

        self._remount()
        self.assertEqual(before, _tree_snapshot(self.dl))

    def test_delete_staged_copy_is_refused_for_a_publishing_record_and_the_pause_stays(self):
        self._remote(PUB, 10)
        self._seed(PUB, is_dir=False, phase="publishing",
                   pending_files={PUB: {"size": 10, "mtime_ns": 1, "ino": 1, "dev": 1, "run": "previous-run"}})
        self._stage(PUB, 10)
        self._remote(NEW, 10)
        self._save_state()
        records = self._snapshot_records(PUB)
        self._unmount()
        self._restart()
        self._cycle()

        callback = self._command(Action.DELETE_STAGED, PUB)
        self._assert_refused(callback, 409)
        self.mock_file_op_manager.delete_staged.assert_not_called()
        self._assert_records(records)
        self.assertEqual("publishing", self._record(PUB)["phase"])
        self.assertTrue(self.controller.is_staging_unavailable())
        self._assert_staging_refusal(NEW)
        self._assert_stand_in_empty()

        self._remount()
        self._cycles(2)
        self.assertFalse(self.controller.is_staging_unavailable())
