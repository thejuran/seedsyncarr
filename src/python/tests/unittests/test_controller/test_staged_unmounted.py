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
  staging root is made in the stand-in. Transfers resume by themselves when
  the folder is back, within the automatic queue's normal retry wait.
  Delete staged copy ends the pause for a transferring record once no other
  such record is left; it is refused for a record that is being published.

These tests drive a real Controller with a real ModelBuilder and a real
state file (staged_scenario.StagedScenarioBase); the D-55 tests add a real
AutoQueue on that controller.
"""

import os
import shutil
from unittest.mock import MagicMock, patch

from common import Constants
from controller import AutoQueue, AutoQueuePersist, Controller
from controller.command_processor import REFUSAL_STAGING_UNAVAILABLE
from controller.controller_persist import ControllerPersist
from controller.delete.delete_process import DeleteStagedProcess
from model import ModelFile
from tests.unittests.test_controller.staged_scenario import StagedScenarioBase
from tests.unittests.test_controller.staging_support import staged_path

DEFAULT = ModelFile.State.DEFAULT
HELD = ModelFile.State.HELD

Action = Controller.Command.Action

PARTIAL = "Partial.mkv"
SECOND = "Second.mkv"
HELD_NAME = "Held.mkv"
PUB = "Pub.mkv"
GONE = "Gone.mkv"
BACK = "Back.mkv"
NEW = "New.mkv"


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
