"""Queue commands under transfer staging, at controller level.

Contract encoded here:
- Every transfer SeedSyncarr starts is written into its own private staging
  folder <downloads>/.seedsyncarr-transferring/<record id>/ (mode 0700,
  owned by the app user). The ownership record is saved first, the folder is
  created and verified through the descriptor chain next, and only then is
  lftp asked, with that folder as the job's target. Nothing is ever started
  into the downloads folder.
- No transfer starts without a passed safe-publication check; an unchecked
  status is re-checked at most every 30 seconds.
- A transfer does not start while anything exists at the destination name in
  the downloads folder (file, folder, link, or an lftp temp or status file
  beside the name). A USER queue is refused with 409, an AUTO queue skipped
  once with an INFO line; the row shows Held until the destination is gone.
- Stopping and queuing again resumes into the same staging folder; a re-grab
  gets a new record and a new folder.
- A partial left in the downloads folder by an earlier version is never
  adopted, resumed or deleted; an incomplete record from before staging is
  retired at startup, even without the downloads folder.
- A copy placed by hand is never recorded and never pruned.

These tests drive a real Controller and a real ModelBuilder through
Controller.process() on a temporary downloads folder, with lftp mocked
(staged_scenario.StagedScenarioBase).
"""

import copy
import os
import re
import shutil
import stat
import tempfile
import time
import uuid
from unittest.mock import MagicMock, patch

from common import Constants
from controller import Controller
from controller import staged_publish
from controller.command_processor import REFUSAL_KINDS
from controller.completion_gate import Verdict
from controller.controller_persist import ControllerPersist
from controller.staged_publish import StagedPublisher
from controller.transfer_ownership import TransferOwnership
from lftp import LftpError
from model import ModelFile
from tests.unittests.test_controller.staged_scenario import StagedScenarioBase
from tests.unittests.test_controller.staging_support import staged_path

DEFAULT = ModelFile.State.DEFAULT
DOWNLOADED = ModelFile.State.DOWNLOADED
HELD = ModelFile.State.HELD
Action = Controller.Command.Action
Origin = Controller.Command.Origin

MOVIE = "Movie.mkv"
PACK = "Pack"
PACK_FILES = {"e1.mkv": 6, "s/e2.mkv": 4}
OTHER = "Other.mkv"

COLLISION_MESSAGE = "Movie.mkv already exists in the downloads folder; move or delete it to download again"
NOT_STARTED = "Transfer of 'Movie.mkv' could not be started"
SAVE_FAILED = "Could not save the ownership record for 'Movie.mkv'; transfer not started"
PUBLISH_UNAVAILABLE = (
    "New transfers are paused: finished downloads cannot be safely moved into the downloads folder"
)
LEGACY_CAUSE = "started before transfer staging; not owned"
RECORD_ID = re.compile(r"^[0-9a-f]{32}$")


def _legacy_record(is_dir, complete=False, files=None):
    """A Phase 131 ownership record: no staging keys."""
    return {
        "id": uuid.uuid4().hex,
        "claimed_at": time.time(),
        "is_dir": is_dir,
        "complete": complete,
        "files": dict(files or {}),
        "extracted": {},
        "absent_since": None,
    }


class _TransferCase(StagedScenarioBase):
    """Shared helpers; not collected itself."""

    def setUp(self):
        super().setUp()
        # lftp lists a job for every name it accepted, until a test says otherwise.
        self.mock_lftp_manager.queue.side_effect = self._lftp_accepts
        self.outside = tempfile.mkdtemp(prefix="staged-outside-")
        self.addCleanup(shutil.rmtree, self.outside, True)

    def _lftp_accepts(self, name, *args, **kwargs):
        if name not in self._job_names:
            self._job_names.append(name)

    def _queue(self, name, origin=Origin.USER):
        return self._command(Action.QUEUE, name, origin)

    def _ready(self, name, files, **cycle_kwargs):
        """name on the seedbox and listed in the model."""
        self._remote(name, files)
        self._cycle(**cycle_kwargs)

    def _message(self, callback):
        return callback.on_failure.call_args.args[0]

    def _root(self):
        return os.path.join(self.dl, Constants.TRANSFER_STAGING_DIR_NAME)

    def _assert_no_staging_folder(self):
        root = self._root()
        self.assertTrue(not os.path.lexists(root) or os.listdir(root) == [],
                        os.listdir(root) if os.path.isdir(root) else root)

    def _queued_movie(self):
        """Movie.mkv queued by the user; returns (record id, staging folder)."""
        self._ready(MOVIE, 10)
        callback = self._queue(MOVIE)
        callback.on_success.assert_called_once()
        rid = self._own().record_id(MOVIE)
        self.assertIsNotNone(rid)
        return rid, staged_path(self.dl, rid)

    def _stopped_partial(self):
        """Movie.mkv queued, a 4-byte partial staged, then stopped by the user and idle."""
        rid, folder = self._queued_movie()
        self._stage_partial(MOVIE, MOVIE, 4)
        self._cycle()
        self.assertEqual(ModelFile.State.DOWNLOADING, self._state(MOVIE))
        stop = self._command(Action.STOP, MOVIE)
        stop.on_success.assert_called_once()
        self._jobs()
        return rid, folder

    def _skip_lines(self, name, level="info"):
        prefix = "Skipping auto-queue of '{}'".format(name)
        return [m for m in self._messages(level) if m.startswith(prefix)]

    def _snapshot(self, path):
        """Every entry at path and beside it (lftp names), with inode, type, size, mtime and content."""
        out = {}

        def entry(p, rel):
            st = os.lstat(p)
            data = None
            if stat.S_ISREG(st.st_mode):
                with open(p, "rb") as f:
                    data = f.read()
            elif stat.S_ISLNK(st.st_mode):
                data = os.readlink(p)
            out[rel] = (st.st_ino, stat.S_IFMT(st.st_mode), st.st_size, st.st_mtime_ns, data)
            if stat.S_ISDIR(st.st_mode):
                for child in sorted(os.listdir(p)):
                    entry(os.path.join(p, child), rel + "/" + child)

        for candidate in (path, path + ".lftp", path + ".lftp.lftp-pget-status", path + ".lftp-pget-status"):
            if os.path.lexists(candidate):
                entry(candidate, os.path.basename(candidate))
        return out

    def _decoy(self, name="decoy"):
        path = os.path.join(self.outside, name)
        os.makedirs(path)
        os.chmod(path, 0o700)
        return path


class TestQueueIntoStaging(_TransferCase):

    def test_queue_creates_staging_record_and_folder(self):
        self._ready(MOVIE, 10)
        old = os.umask(0)
        try:
            callback = self._queue(MOVIE)
        finally:
            os.umask(old)
        callback.on_success.assert_called_once()
        record = self._record(MOVIE)
        self.assertEqual("transferring", record["phase"])
        self.assertRegex(record["id"], RECORD_ID)
        self.assertEqual({}, record["pending_files"])
        self.assertIsNone(record["held_reason"])
        folder = staged_path(self.dl, record["id"])
        self.assertTrue(os.path.isdir(folder))
        for path in (self._root(), folder):
            st = os.lstat(path)
            self.assertTrue(stat.S_ISDIR(st.st_mode))
            self.assertEqual(0o700, stat.S_IMODE(st.st_mode), path)
            self.assertEqual(os.geteuid(), st.st_uid)
        self.assertFalse(os.path.lexists(self._path(MOVIE)))

    def test_lftp_given_staging_folder(self):
        rid, folder = self._queued_movie()
        self.mock_lftp_manager.queue.assert_called_once_with(MOVIE, False, folder)
        self.mock_lftp_manager.queue.reset_mock()
        self._ready(PACK, PACK_FILES)
        self._queue(PACK).on_success.assert_called_once()
        pack_folder = staged_path(self.dl, self._own().record_id(PACK))
        self.mock_lftp_manager.queue.assert_called_once_with(PACK, True, pack_folder)

    def test_order_probe_persist_mkdir_queue(self):
        self._ready(MOVIE, 10)
        order = []
        real_probe = StagedPublisher.ensure_probed
        real_mkdir = TransferOwnership.ensure_staging_dir

        def probe(publisher):
            order.append("probe_check")
            return real_probe(publisher)

        def mkdir(ownership, name):
            order.append("mkdir")
            return real_mkdir(ownership, name)

        def save():
            order.append("persist")
            self._ordinary_save()

        def queue(name, *args, **kwargs):
            order.append("queue")
            self._lftp_accepts(name)

        self.persist_callback.side_effect = save
        self.mock_lftp_manager.queue.side_effect = queue
        with patch.object(StagedPublisher, "ensure_probed", probe), \
                patch.object(TransferOwnership, "ensure_staging_dir", mkdir):
            self._queue(MOVIE).on_success.assert_called_once()
        self.assertIn("queue", order)
        self.assertEqual(["probe_check", "persist", "mkdir", "queue"], order[:order.index("queue") + 1])

    def test_auto_queue_same_as_user_queue(self):
        self._ready(MOVIE, 10)
        self._queue(MOVIE, Origin.AUTO).on_success.assert_called_once()
        record = self._record(MOVIE)
        self.assertEqual("transferring", record["phase"])
        folder = staged_path(self.dl, record["id"])
        self.assertTrue(os.path.isdir(folder))
        self.mock_lftp_manager.queue.assert_called_once_with(MOVIE, False, folder)
        self.assertFalse(os.path.lexists(self._path(MOVIE)))

    def test_save_failure_refuses_transfer(self):
        self._ready(MOVIE, 10)
        self.fail_ordinary = True
        callback = self._queue(MOVIE)
        self._assert_refused(callback, 500)
        self.assertEqual(SAVE_FAILED, self._message(callback))
        self._assert_no_staging_folder()
        self.mock_lftp_manager.queue.assert_not_called()
        self.assertIsNone(self._record(MOVIE))
        self.assertNotIn(MOVIE, self.persist.stopped_file_names)
        self.assertNotIn(MOVIE, self.persist.downloaded_file_names)

    def test_mkdir_failure_refuses_transfer(self):
        self._ready(MOVIE, 10)
        with patch.object(TransferOwnership, "ensure_staging_dir", return_value=None):
            callback = self._queue(MOVIE)
        self._assert_refused(callback, 500)
        self.assertEqual(NOT_STARTED, self._message(callback))
        self.mock_lftp_manager.queue.assert_not_called()
        self.assertIsNone(self._record(MOVIE))
        on_disk = ControllerPersist.from_file(self.state_path)
        self.assertIsNone(on_disk.ownership_get(MOVIE))
        self._assert_no_staging_folder()

    def test_lftp_error_withdraws_claim_and_removes_empty_folder(self):
        self._ready(MOVIE, 10)
        seen = {}

        def refuse(name, *args, **kwargs):
            seen["id"] = self.persist.ownership_id(name)
            seen["folder_existed"] = os.path.isdir(staged_path(self.dl, seen["id"]))
            raise LftpError("boom")

        self.mock_lftp_manager.queue.side_effect = refuse
        callback = self._queue(MOVIE)
        self._assert_refused(callback, 500)
        self.assertIsNone(self._record(MOVIE))
        self.assertTrue(seen["folder_existed"])
        self.assertFalse(os.path.lexists(staged_path(self.dl, seen["id"])))

    def test_staged_resume_after_stop_uses_same_folder(self):
        rid, folder = self._stopped_partial()
        partial = self._staged_file(MOVIE) + Constants.LFTP_TEMP_FILE_SUFFIX
        self._queue(MOVIE).on_success.assert_called_once()
        self.assertEqual(rid, self._own().record_id(MOVIE))
        self.assertEqual(2, self.mock_lftp_manager.queue.call_count)
        self.assertEqual((MOVIE, False, folder), self.mock_lftp_manager.queue.call_args.args)
        self.assertEqual(4, os.path.getsize(partial))

    def test_resume_recreates_missing_folder(self):
        rid, folder = self._stopped_partial()
        shutil.rmtree(folder)
        self._queue(MOVIE).on_success.assert_called_once()
        self.assertEqual(rid, self._own().record_id(MOVIE))
        self.assertTrue(os.path.isdir(folder))
        self.assertEqual(0o700, stat.S_IMODE(os.lstat(folder).st_mode))
        self.assertEqual((MOVIE, False, folder), self.mock_lftp_manager.queue.call_args.args)

    def test_regrab_after_published_copy_removed_gets_new_folder(self):
        self._remote(OTHER, 3)
        self._place(OTHER, 3)
        old_id, old_folder = self._queued_movie()
        self._stage(MOVIE, 10)
        self._jobs()
        self._until_published(MOVIE)
        self._cycle()
        self.assertEqual(DOWNLOADED, self._state(MOVIE))
        os.remove(self._path(MOVIE))
        for _ in range(5):
            self._cycle()
            if self._record(MOVIE) is None:
                break
        self._queue(MOVIE).on_success.assert_called_once()
        record = self._record(MOVIE)
        self.assertNotEqual(old_id, record["id"])
        self.assertEqual("transferring", record["phase"])
        new_folder = staged_path(self.dl, record["id"])
        self.assertNotEqual(old_folder, new_folder)
        self.assertTrue(os.path.isdir(new_folder))
        self.assertEqual((MOVIE, False, new_folder), self.mock_lftp_manager.queue.call_args.args)

    def test_queue_refused_while_publishing(self):
        self._remote(MOVIE, 10)
        pending = {MOVIE: {"size": 10, "mtime_ns": 1, "ino": 1, "dev": 1, "run": "r"}}
        self._seed(MOVIE, phase="publishing", pending_files=pending)
        self._put_model_file(MOVIE)
        callback = self._queue(MOVIE)
        self._assert_refused(callback, 409)
        self.mock_lftp_manager.queue.assert_not_called()

    def test_unowned_claim_never_starts_transfer(self):
        self.persist_callback = None
        self._rebuild()
        self._ready(MOVIE, 10)
        callback = self._queue(MOVIE)
        self._assert_refused(callback, 500)
        self.assertEqual(NOT_STARTED, self._message(callback))
        self.mock_lftp_manager.queue.assert_not_called()
        self._queue(MOVIE, Origin.AUTO).on_success.assert_called_once()
        self.mock_lftp_manager.queue.assert_not_called()
        self.assertIsNone(self._record(MOVIE))

    def test_end_to_end_owned_pruned(self):
        """PRUNE-07: a release queued through the real queue path is published and pruned after import."""
        self._queued_movie()
        self._stage(MOVIE, 10)
        self._cycle()
        self._jobs()
        self._until_published(MOVIE)
        self._cycle()
        self.assertEqual(DOWNLOADED, self._state(MOVIE))
        self._import(MOVIE)
        self._fire(MOVIE)
        self._assert_deleted_once(MOVIE)


class TestStagingFolderTrust(_TransferCase):
    """D-53: the staging chain is verified immediately before every queue."""

    def test_queue_refused_when_staging_root_is_symlink(self):
        self._ready(MOVIE, 10)
        decoy = self._decoy()
        os.symlink(decoy, self._root())
        callback = self._queue(MOVIE)
        self._assert_refused(callback, 500)
        self.assertEqual([], os.listdir(decoy))
        self.mock_lftp_manager.queue.assert_not_called()
        self.assertIsNone(self._record(MOVIE))

    def test_queue_refused_when_staging_root_has_other_owner(self):
        self._ready(MOVIE, 10)
        os.mkdir(self._root(), 0o700)
        other = os.geteuid() + 1
        with patch("controller.staged_publish.os.geteuid", return_value=other):
            callback = self._queue(MOVIE)
        self._assert_refused(callback, 500)
        self.mock_lftp_manager.queue.assert_not_called()
        self.assertIsNone(self._record(MOVIE))
        self.assertEqual([], os.listdir(self._root()))

    def test_resume_refused_when_record_dir_mode_changed(self):
        rid, folder = self._stopped_partial()
        partial = self._staged_file(MOVIE) + Constants.LFTP_TEMP_FILE_SUFFIX
        os.chmod(folder, 0o755)
        callback = self._queue(MOVIE)
        self._assert_refused(callback, 500)
        self.assertEqual(1, self.mock_lftp_manager.queue.call_count)
        with open(partial, "rb") as f:
            self.assertEqual(b"x" * 4, f.read())
        self.assertEqual(rid, self._own().record_id(MOVIE))

    def test_resume_refused_when_record_dir_replaced_by_symlink(self):
        rid, folder = self._stopped_partial()
        os.rename(folder, os.path.join(self.outside, "aside"))
        decoy = self._decoy()
        os.symlink(decoy, folder)
        callback = self._queue(MOVIE)
        self._assert_refused(callback, 500)
        self.assertEqual(1, self.mock_lftp_manager.queue.call_count)
        self.assertEqual([], os.listdir(decoy))
        self.assertEqual(rid, self._own().record_id(MOVIE))

    def _assert_held_invalid_and_untouched(self, decoy_file):
        self.assertEqual(HELD, self._state(MOVIE))
        self.assertEqual("staged_invalid", self._row(MOVIE).staged_reason)
        self.assertFalse(os.path.lexists(self._path(MOVIE)))
        self.assertFalse(self._own().is_complete(MOVIE))
        record = self._record(MOVIE)
        self.assertEqual({}, record["files"])
        self.assertEqual({}, record["pending_files"])
        with open(decoy_file, "rb") as f:
            self.assertEqual(b"x" * 10, f.read())

    def test_record_dir_replaced_after_queue_is_held_at_publication(self):
        rid, folder = self._queued_movie()
        os.rmdir(folder)
        decoy = self._decoy()
        decoy_file = self._write(os.path.join(decoy, MOVIE), 10)
        os.symlink(decoy, folder)
        self._jobs()
        self._cycles(5)
        self._assert_held_invalid_and_untouched(decoy_file)

    def test_staging_root_replaced_after_queue_is_held_at_publication(self):
        rid, folder = self._queued_movie()
        decoy = self._decoy()
        decoy_record = os.path.join(decoy, rid)
        os.mkdir(decoy_record, 0o700)
        decoy_file = self._write(os.path.join(decoy_record, MOVIE), 10)
        shutil.rmtree(self._root())
        os.symlink(decoy, self._root())
        self._jobs()
        self._cycles(5)
        self._assert_held_invalid_and_untouched(decoy_file)

    def test_unexpected_file_in_staging_blocks_publication(self):
        rid, folder = self._queued_movie()
        self._stage(MOVIE, 10)
        self._write(os.path.join(folder, "notes.txt"), 3)
        self._jobs()
        self._cycles(5)
        self.assertEqual(HELD, self._state(MOVIE))
        self.assertEqual("staged_invalid", self._row(MOVIE).staged_reason)
        self.assertFalse(os.path.lexists(self._path(MOVIE)))
        self.assertFalse(self._own().is_complete(MOVIE))


class TestSafePublishPrecondition(_TransferCase):
    """C4, D-50: a passed support check comes before any claim, folder or lftp call."""

    def _patch_probe(self, value=None, side_effect=None):
        patcher = patch("controller.staged_publish.probe_no_replace", return_value=value, side_effect=side_effect)
        probe = patcher.start()
        self.addCleanup(patcher.stop)
        return probe

    def _missing_downloads(self):
        missing = os.path.join(self.tmp, "absent")
        self._set_downloads(missing)
        self._rebuild()
        self.assertEqual("unknown", self._own().safe_publish_status)
        self._ready(MOVIE, 10, local_scan=False, staged_scan=False)
        return missing

    def test_publish_precondition_unknown_status_refuses_queue(self):
        missing = self._missing_downloads()
        callback = self._queue(MOVIE)
        self._assert_refused(callback, 503)
        self.assertEqual(PUBLISH_UNAVAILABLE, self._message(callback))
        self.mock_lftp_manager.queue.assert_not_called()
        self.assertIsNone(self._record(MOVIE))
        self.assertFalse(os.path.exists(missing))
        self._queue(MOVIE, Origin.AUTO).on_success.assert_called_once()
        self.mock_lftp_manager.queue.assert_not_called()
        self.assertEqual(1, len(self._skip_lines(MOVIE)))
        self.assertIsNone(self._record(MOVIE))
        self.assertFalse(os.path.exists(missing))

    def test_publish_precondition_probe_runs_before_staging_dir(self):
        missing = self._missing_downloads()
        os.makedirs(missing)
        order = []
        real_probe = staged_publish.probe_no_replace
        real_mkdir = TransferOwnership.ensure_staging_dir

        def probe(path):
            order.append("probe")
            return real_probe(path)

        def mkdir(ownership, name):
            order.append("mkdir")
            return real_mkdir(ownership, name)

        def save():
            order.append("persist")
            self._ordinary_save()

        def queue(name, *args, **kwargs):
            order.append("queue")
            self._lftp_accepts(name)

        self._patch_probe(side_effect=probe)
        self.persist_callback.side_effect = save
        self.mock_lftp_manager.queue.side_effect = queue
        with patch.object(TransferOwnership, "ensure_staging_dir", mkdir):
            self._queue(MOVIE).on_success.assert_called_once()
        self.assertIn("queue", order)
        self.assertEqual(["probe", "persist", "mkdir", "queue"], order[:order.index("queue") + 1])
        self.assertEqual("transferring", self._own().phase(MOVIE))

    def test_publish_precondition_failed_probe_creates_nothing(self):
        self._patch_probe(False)
        self._rebuild()
        self._ready(MOVIE, 10)
        callback = self._queue(MOVIE)
        self._assert_refused(callback, 503)
        self.assertIsNone(self._record(MOVIE))
        self.assertFalse(os.path.lexists(self._root()))
        self.mock_lftp_manager.queue.assert_not_called()

    def test_publish_precondition_reprobe_is_rate_limited(self):
        probe = self._patch_probe(False)
        self._rebuild()
        self._ready(MOVIE, 10)
        probe.reset_mock()
        self._mono += 31
        for _ in range(3):
            self._assert_refused(self._queue(MOVIE), 503)
        self.assertEqual(1, probe.call_count)
        self._mono += 31
        self._assert_refused(self._queue(MOVIE), 503)
        self.assertEqual(2, probe.call_count)
        self.mock_lftp_manager.queue.assert_not_called()

    def test_publish_precondition_recovers_without_restart(self):
        probe = self._patch_probe(False)
        self._rebuild()
        self._ready(MOVIE, 10)
        self._mono += 31
        self._assert_refused(self._queue(MOVIE), 503)
        probe.return_value = True
        self._mono += 31
        self._queue(MOVIE).on_success.assert_called_once()
        record = self._record(MOVIE)
        self.assertEqual("transferring", record["phase"])
        self.mock_lftp_manager.queue.assert_called_once_with(MOVIE, False, staged_path(self.dl, record["id"]))
        self._cycle()
        self.assertIs(True, self.mock_context.status.controller.safe_publish_available)


class TestPrestartCollision(_TransferCase):
    """D-41: anything at the destination name refuses the start and is left exactly as it is."""

    def _refused_for(self, make):
        self._ready(MOVIE, 10)
        make(self._path(MOVIE))
        before = self._snapshot(self._path(MOVIE))
        self.assertNotEqual({}, before)
        callback = self._queue(MOVIE)
        self._assert_refused(callback, 409)
        self.assertEqual(COLLISION_MESSAGE, self._message(callback))
        self.mock_lftp_manager.queue.assert_not_called()
        self.assertIsNone(self._record(MOVIE))
        self._assert_no_staging_folder()
        self.assertEqual(before, self._snapshot(self._path(MOVIE)))

    def test_collision_user_queue_refused_file(self):
        self._refused_for(lambda path: self._write(path, 3))

    def test_collision_user_queue_refused_empty_file(self):
        self._refused_for(lambda path: self._write(path, b""))

    def test_collision_user_queue_refused_folder_with_file(self):
        self._refused_for(lambda path: self._write(os.path.join(path, "a.txt"), 3))

    def test_collision_user_queue_refused_empty_folder(self):
        self._refused_for(os.mkdir)

    def test_collision_user_queue_refused_symlink_to_file(self):
        target = self._write(os.path.join(self.outside, "target.mkv"), 10)
        self._refused_for(lambda path: os.symlink(target, path))

    def test_collision_user_queue_refused_dangling_symlink(self):
        self._refused_for(lambda path: os.symlink(os.path.join(self.outside, "nothing"), path))

    def test_collision_user_queue_refused_lftp_temp_only(self):
        self._refused_for(lambda path: self._write(path + ".lftp", 3))

    def test_collision_user_queue_refused_pget_status_only(self):
        self._refused_for(lambda path: self._write(path + ".lftp.lftp-pget-status", 3))

    def test_collision_auto_queue_skipped_and_logged_once(self):
        self._ready(MOVIE, 10)
        self._place(MOVIE, 3)
        self._queue(MOVIE, Origin.AUTO).on_success.assert_called_once()
        self.mock_lftp_manager.queue.assert_not_called()
        self.assertEqual(1, len(self._skip_lines(MOVIE)))
        self._queue(MOVIE, Origin.AUTO).on_success.assert_called_once()
        self.mock_lftp_manager.queue.assert_not_called()
        self.assertEqual(1, len(self._skip_lines(MOVIE)))
        self.assertEqual(1, len(self._skip_lines(MOVIE, "debug")))
        self.assertIsNone(self._record(MOVIE))

    def test_collision_row_shows_held(self):
        self._ready(MOVIE, 10)
        self._place(MOVIE, 3)
        self._cycle()
        self._assert_refused(self._queue(MOVIE), 409)
        self._cycle()
        row = self._row(MOVIE)
        self.assertEqual(HELD, row.state)
        self.assertEqual("collision", row.staged_reason)
        self.assertIsNone(row.staged_size)
        self._assert_no_queue(MOVIE)

    def test_collision_keeps_downloaded_row(self):
        """D-46: a complete copy already in the downloads folder keeps today's display and is never pruned."""
        self._ready(MOVIE, 10)
        self._place(MOVIE, 10)
        self._cycle()
        self.assertEqual(DOWNLOADED, self._state(MOVIE))
        self._assert_refused(self._queue(MOVIE), 409)
        self._cycles(2)
        self.assertEqual(DOWNLOADED, self._state(MOVIE))
        self._import(MOVIE)
        self._fire(MOVIE)
        self._assert_not_deleted(MOVIE)
        self.assertIsNone(self._record(MOVIE))

    def test_collision_cleared_item_queues_again(self):
        self._ready(MOVIE, 10)
        self._place(MOVIE, 3)
        self._assert_refused(self._queue(MOVIE), 409)
        self._cycle()
        self.assertEqual(HELD, self._state(MOVIE))
        os.remove(self._path(MOVIE))
        self._cycle()
        # The marker is dropped at the end of the cycle that first sees the
        # name free; the model built in the next cycle no longer has it.
        self.assertNotIn(MOVIE, self._own().collision_markers())
        self._cycle()
        self.assertEqual(DEFAULT, self._state(MOVIE))
        self._queue(MOVIE).on_success.assert_called_once()
        self.assertEqual("transferring", self._own().phase(MOVIE))
        self.mock_lftp_manager.queue.assert_called_once_with(
            MOVIE, False, staged_path(self.dl, self._own().record_id(MOVIE)))

    def test_collision_probe_error_refuses(self):
        self._ready(MOVIE, 10)
        destination = self._path(MOVIE)
        real_lstat = os.lstat

        def lstat(path, *args, **kwargs):
            if path == destination:
                raise PermissionError(13, "Permission denied")
            return real_lstat(path, *args, **kwargs)

        with patch("controller.transfer_ownership.os.lstat", side_effect=lstat):
            callback = self._queue(MOVIE)
        self._assert_refused(callback, 409)
        self.mock_lftp_manager.queue.assert_not_called()
        self.assertIsNone(self._record(MOVIE))

    def test_resume_with_destination_present_refused_collision(self):
        rid, folder = self._stopped_partial()
        partial = self._staged_file(MOVIE) + Constants.LFTP_TEMP_FILE_SUFFIX
        self._place(MOVIE, 10)
        callback = self._queue(MOVIE)
        self._assert_refused(callback, 409)
        self.assertEqual(COLLISION_MESSAGE, self._message(callback))
        self.assertEqual(1, self.mock_lftp_manager.queue.call_count)
        self.assertEqual(4, os.path.getsize(partial))
        self.assertEqual(rid, self._own().record_id(MOVIE))


class TestUpgradePartials(_TransferCase):
    """STAGE-06, D-44: what an earlier version left in the downloads folder is never adopted."""

    def _legacy_state(self, name, is_dir, **kwargs):
        self.persist.ownership_put(name, _legacy_record(is_dir, **kwargs))
        self._save_state()

    def _retired_lines(self, name):
        text = "Ownership record for '{}' retired: {}".format(name, LEGACY_CAUSE)
        return [m for m in self._messages("info") if m == text]

    def test_upgrade_legacy_incomplete_record_retired_at_startup(self):
        self._legacy_state(PACK, True)
        self._place("Pack/e1.mkv.lftp", 4)
        before = self._snapshot(self._path(PACK))
        self._restart()
        self.assertIsNone(self._record(PACK))
        self.assertEqual(1, len(self._retired_lines(PACK)), self._messages("info"))
        self.assertEqual(before, self._snapshot(self._path(PACK)))

    def test_upgrade_legacy_incomplete_retired_without_downloads_folder(self):
        """C6: the retirement needs no disk, so a copy that shows up later can never complete the record."""
        self._legacy_state(PACK, True)
        missing = os.path.join(self.tmp, "absent")
        self._set_downloads(missing)
        self._restart()
        self.assertIsNone(self._record(PACK))
        os.makedirs(missing)
        self._remote(PACK, {"e1.mkv": 6})
        self._place("Pack/e1.mkv", 6)
        before = self._snapshot(self._path(PACK))
        self._cycles(20)
        self.assertIsNone(self._record(PACK))
        self.assertEqual({}, self._own().owned_roots())
        self._import("e1.mkv")
        self._fire(PACK)
        self.mock_file_op_manager.delete_local.assert_not_called()
        self.assertEqual(before, self._snapshot(self._path(PACK)))

    def test_upgrade_no_downloads_folder_completion_path(self):
        self.assertFalse(hasattr(TransferOwnership, "mark_complete"))
        self.assertFalse(hasattr(TransferOwnership, "void_abandoned_at_startup"))

    def test_upgrade_legacy_complete_record_kept(self):
        self._remote(MOVIE, 10)
        self._place(MOVIE, 10)
        self.persist.downloaded_file_names.add(MOVIE)
        self._legacy_state(MOVIE, False, complete=True, files={MOVIE: self._identity(MOVIE)})
        rid = self.persist.ownership_id(MOVIE)
        self._restart()
        self.assertEqual(rid, self._own().record_id(MOVIE))
        self.assertTrue(self._own().is_complete(MOVIE))
        self._cycle()
        self.assertEqual(DOWNLOADED, self._state(MOVIE))
        self._import(MOVIE)
        self._fire(MOVIE)
        self._assert_deleted_once(MOVIE)

    def _partial_untouched(self, name, rel, remote):
        self._remote(name, remote)
        self._place(rel, 4)
        self._cycle()
        before = self._snapshot(self._path(name))
        self._assert_refused(self._queue(name), 409)
        self._queue(name, Origin.AUTO).on_success.assert_called_once()
        attempts = [Origin.USER, Origin.AUTO, Origin.USER]
        for i in range(10):
            self._cycle()
            if i % 3 == 0 and attempts:
                self._queue(name, attempts.pop(0))
        self.assertEqual([], attempts)
        self.assertEqual(before, self._snapshot(self._path(name)))
        self.assertIsNone(self._record(name))
        self.mock_lftp_manager.queue.assert_not_called()

    def test_upgrade_folder_partial_is_collision_and_untouched(self):
        self._partial_untouched(PACK, "Pack/e1.mkv.lftp", PACK_FILES)

    def test_upgrade_single_file_partial_is_collision_and_untouched(self):
        self._partial_untouched(MOVIE, MOVIE + ".lftp", 10)

    def test_upgrade_partial_never_published_or_pruned(self):
        self._remote(PACK, PACK_FILES)
        self._place("Pack/e1.mkv.lftp", 4)
        self._cycle()
        self._assert_refused(self._queue(PACK), 409)
        self._cycles(5)
        self._import("e1.mkv", "e2.mkv")
        self._fire(PACK)
        self.mock_file_op_manager.delete_local.assert_not_called()
        self.assertIsNone(self._record(PACK))
        self.assertTrue(os.path.isfile(self._path("Pack/e1.mkv.lftp")))

    def test_upgrade_partial_removed_then_clean_download(self):
        self._remote(MOVIE, 10)
        self._place(MOVIE + ".lftp", 4)
        self._cycle()
        self._assert_refused(self._queue(MOVIE), 409)
        os.remove(self._path(MOVIE + ".lftp"))
        self._cycle()
        self._queue(MOVIE).on_success.assert_called_once()
        self.assertEqual("transferring", self._own().phase(MOVIE))
        self._stage(MOVIE, 10)
        self._jobs()
        self._until_published(MOVIE)
        self._cycle()
        self.assertEqual(DOWNLOADED, self._state(MOVIE))
        self._import(MOVIE)
        self._fire(MOVIE)
        self._assert_deleted_once(MOVIE)


class TestHandPlacedNeverOwned(_TransferCase):
    """PRUNE-02 through the real queue path: a copy placed by hand is never recorded or pruned."""

    HAND = b"h" * 10

    def _hand_copy(self):
        return self._place(MOVIE, self.HAND)

    def _assert_hand_copy_kept(self):
        with open(self._path(MOVIE), "rb") as f:
            self.assertEqual(self.HAND, f.read())

    def test_hand_placed_before_transfer_blocks_it(self):
        self._ready(MOVIE, 10)
        self._hand_copy()
        self._assert_refused(self._queue(MOVIE), 409)
        self.assertIsNone(self._record(MOVIE))
        self.mock_lftp_manager.queue.assert_not_called()

    def test_hand_placed_during_transfer_into_downloads(self):
        self._queued_movie()
        self._stage_partial(MOVIE, MOVIE, 4)
        self._cycle()
        self._hand_copy()
        self._stage(MOVIE, 10)
        self._jobs()
        self._cycles(5)
        self.assertEqual("collision", self._own().held_reason(MOVIE))
        self.assertEqual({}, self._record(MOVIE)["files"])
        self.assertFalse(self._own().is_complete(MOVIE))
        self._import(MOVIE)
        self._fire(MOVIE)
        self.mock_file_op_manager.delete_local.assert_not_called()
        self._assert_hand_copy_kept()

    def test_hand_placed_into_published_folder_after_transfer(self):
        self._ready(PACK, PACK_FILES)
        self._queue(PACK).on_success.assert_called_once()
        self._stage(PACK, PACK_FILES)
        self._jobs()
        self._until_published(PACK)
        self._cycle()
        self._place("Pack/extra.srt", 3)
        self._cycle()
        self._import("e1.mkv", "e2.mkv")
        self._fire(PACK)
        self._assert_not_deleted("Pack/extra.srt", "Pack/e1.mkv")

    def test_hand_placed_while_stopped(self):
        self._queued_movie()
        self._stage_partial(MOVIE, MOVIE, 4)
        self._cycle()
        self._hand_copy()
        self._restart()
        self._stage(MOVIE, 10)
        self._cycles(5)
        self.assertEqual("collision", self._own().held_reason(MOVIE))
        self.assertEqual({}, self._record(MOVIE)["files"])
        self.assertFalse(self._own().is_complete(MOVIE))
        self._import(MOVIE)
        self._fire(MOVIE)
        self.mock_file_op_manager.delete_local.assert_not_called()
        self._assert_hand_copy_kept()

    def test_hand_placed_copy_with_abandoned_claim(self):
        self._queued_movie()
        self._hand_copy()
        self._jobs()
        self._cycles(5)
        record = self._record(MOVIE)
        if record is not None:
            self.assertEqual("unverified", record["phase"])
            self.assertEqual({}, record["files"])
            row = self._row(MOVIE)
            self.assertEqual(HELD, row.state)
            self.assertEqual("unverified", row.staged_reason)
        self.assertFalse(self._own().is_complete(MOVIE))
        self._import(MOVIE)
        self._fire(MOVIE)
        self.mock_file_op_manager.delete_local.assert_not_called()
        self._assert_hand_copy_kept()


class TestRefusalMessages(_TransferCase):
    """T-131.1-71: a refusal names the requested item only; no path, record id or errno reaches the user."""

    def _assert_plain(self, message, record_id=None):
        self.assertNotIn(self.dl, message)
        self.assertNotIn(Constants.TRANSFER_STAGING_DIR_NAME, message)
        self.assertNotIn("rrno", message)
        self.assertIsNone(re.search(r"[0-9a-f]{32}", message))
        if record_id is not None:
            self.assertNotIn(record_id, message)

    def test_collision_refusal_is_plain(self):
        self._ready(MOVIE, 10)
        self._place(MOVIE, 3)
        callback = self._queue(MOVIE)
        self._assert_refused(callback, 409)
        self._assert_plain(self._message(callback))

    def test_untrusted_staging_refusal_is_plain(self):
        rid, folder = self._stopped_partial()
        os.chmod(folder, 0o755)
        callback = self._queue(MOVIE)
        self._assert_refused(callback, 500)
        self.assertEqual(NOT_STARTED, self._message(callback))
        self._assert_plain(self._message(callback), rid)

    def test_lftp_refusal_withdraws_without_staging_detail(self):
        self._ready(MOVIE, 10)
        self.mock_lftp_manager.queue.side_effect = LftpError("boom")
        callback = self._queue(MOVIE)
        self._assert_refused(callback, 500)
        self._assert_plain(self._message(callback))
        self.assertIsNone(self._record(MOVIE))
        self._assert_no_staging_folder()


class TestRefusalKind(_TransferCase):
    """WR-05: a refused USER queue names its reason so the UI tells a collision from a busy item."""

    def _queue_command(self, name):
        cmd = Controller.Command(Action.QUEUE, name)
        callback = MagicMock()
        cmd.add_callback(callback)
        self.controller.queue_command(cmd)
        self.controller.process()
        return cmd, callback

    def test_refusal_kinds_fixed_set(self):
        self.assertEqual(frozenset({"collision", "busy", "staging_unavailable", "completion_pending"}),
                         REFUSAL_KINDS)

    def test_new_command_has_no_refusal_kind(self):
        self.assertIsNone(Controller.Command(Action.QUEUE, MOVIE).refusal_kind)

    def test_collision_refusal_kind(self):
        self._ready(MOVIE, 10)
        self._place(MOVIE, 3)
        cmd, callback = self._queue_command(MOVIE)
        self._assert_refused(callback, 409)
        self.assertEqual("collision", cmd.refusal_kind)

    def test_held_root_refusal_kind_busy(self):
        self._ready(MOVIE, 10)
        token = self.controller._Controller__root_reservations.acquire(MOVIE, "delete")
        self.assertIsNotNone(token)
        self.addCleanup(token.release)
        cmd, callback = self._queue_command(MOVIE)
        self._assert_refused(callback, 409)
        self.assertEqual("busy", cmd.refusal_kind)
        self.mock_lftp_manager.queue.assert_not_called()

    def test_publishing_refusal_kind_busy(self):
        self._remote(MOVIE, 10)
        pending = {MOVIE: {"size": 10, "mtime_ns": 1, "ino": 1, "dev": 1, "run": "r"}}
        self._seed(MOVIE, phase="publishing", pending_files=pending)
        self._put_model_file(MOVIE)
        cmd, callback = self._queue_command(MOVIE)
        self._assert_refused(callback, 409)
        self.assertEqual("busy", cmd.refusal_kind)

    def test_not_on_seedbox_has_no_refusal_kind(self):
        self._cycle()
        cmd, callback = self._queue_command("Absent.mkv")
        self._assert_refused(callback, 404)
        self.assertIsNone(cmd.refusal_kind)

    def test_publish_unavailable_has_no_refusal_kind(self):
        self._set_downloads(os.path.join(self.tmp, "absent"))
        self._rebuild()
        self._ready(MOVIE, 10, local_scan=False, staged_scan=False)
        cmd, callback = self._queue_command(MOVIE)
        self._assert_refused(callback, 503)
        self.assertIsNone(cmd.refusal_kind)

    def test_completion_not_verified_has_no_refusal_kind(self):
        self.mock_completion_gate.verdict.return_value = Verdict.hold("still_downloading")
        self._ready(MOVIE, 10)
        cmd, callback = self._queue_command(MOVIE)
        self._assert_refused(callback, 428)
        self.assertIsNone(cmd.refusal_kind)

    def test_successful_queue_has_no_refusal_kind(self):
        self._ready(MOVIE, 10)
        cmd, callback = self._queue_command(MOVIE)
        callback.on_success.assert_called_once()
        self.assertIsNone(cmd.refusal_kind)


STAGING_UNAVAILABLE = ("New transfers are paused: the staging folder in the downloads folder is unavailable. "
                       "They resume automatically when it is back.")


class TestStagingUnavailableQueue(_TransferCase):
    """D-55: no transfer starts and no staging root is made while the root is missing beside staged records."""

    def _queue_command(self, name, origin=Origin.USER):
        cmd = Controller.Command(Action.QUEUE, name, origin=origin)
        callback = MagicMock()
        cmd.add_callback(callback)
        self.controller.queue_command(cmd)
        self.controller.process()
        return cmd, callback

    def _unavailable(self):
        """Movie.mkv has a transferring record with a staged partial; Other.mkv is new; the root is removed."""
        self._ready(MOVIE, 10)
        rid = self._seed(MOVIE)
        self._stage_partial(MOVIE, MOVIE, 4)
        self._ready(OTHER, 10)
        shutil.rmtree(self._root())
        self.assertIs(True, self._own().staging_unavailable())
        return rid

    def _swap_downloads(self):
        """The downloads folder set aside and an empty folder in its place (a locked or unmounted share)."""
        self.away = self.dl + "-away"
        os.rename(self.dl, self.away)
        os.mkdir(self.dl)

    def _restore_downloads(self):
        os.rmdir(self.dl)
        os.rename(self.away, self.dl)

    def _partial_bytes(self, rid):
        with open(staged_path(self.dl, rid, MOVIE + Constants.LFTP_TEMP_FILE_SUFFIX), "rb") as f:
            return f.read()

    def test_user_queue_refused_while_staging_unavailable_resumed(self):
        self._unavailable()
        record = copy.deepcopy(self._record(MOVIE))
        saves = list(self.saves)
        cmd, callback = self._queue_command(MOVIE)
        self._assert_refused(callback, 503)
        self.assertEqual("staging_unavailable", cmd.refusal_kind)
        self.assertEqual(STAGING_UNAVAILABLE, self._message(callback))
        self.assertNotIn(self.dl, self._message(callback))
        self.mock_lftp_manager.queue.assert_not_called()
        self.assertFalse(os.path.lexists(self._root()))
        self.assertEqual(record, self._record(MOVIE))
        self.assertEqual(saves, self.saves)

    def test_user_queue_refused_while_staging_unavailable_fresh(self):
        self._unavailable()
        self.persist.stopped_file_names.add(OTHER)
        self.persist.downloaded_file_names.add(OTHER)
        self.persist.imported_file_names.add(OTHER)
        cmd, callback = self._queue_command(OTHER)
        self._assert_refused(callback, 503)
        self.assertEqual("staging_unavailable", cmd.refusal_kind)
        self.assertEqual(STAGING_UNAVAILABLE, self._message(callback))
        self.assertIsNone(self._record(OTHER))
        self.assertNotIn(OTHER, self._own().collision_markers())
        self.assertIn(OTHER, self.persist.stopped_file_names)
        self.assertIn(OTHER, self.persist.downloaded_file_names)
        self.assertIn(OTHER, self.persist.imported_file_names)
        self.mock_lftp_manager.queue.assert_not_called()
        self.assertFalse(os.path.lexists(self._root()))

    def test_auto_queue_command_skipped_while_staging_unavailable(self):
        self._unavailable()
        for name in (MOVIE, OTHER):
            with self.subTest(name=name):
                for _ in range(2):
                    cmd, callback = self._queue_command(name, Origin.AUTO)
                    callback.on_success.assert_called_once()
                    callback.on_failure.assert_not_called()
                    self.assertIsNone(cmd.refusal_kind)
                self.assertEqual(1, len(self._skip_lines(name)))
                self.assertEqual(1, len(self._skip_lines(name, "debug")))
                self.assertIn("staging folder is unavailable", self._skip_lines(name)[0])
        self.mock_lftp_manager.queue.assert_not_called()
        self.assertFalse(os.path.lexists(self._root()))
        self.assertIsNone(self._record(OTHER))

    def test_staging_unavailable_is_checked_before_the_support_check(self):
        self._unavailable()
        probe = MagicMock(return_value=True)
        with patch.object(StagedPublisher, "ensure_probed", probe):
            cmd, callback = self._queue_command(MOVIE)
        self._assert_refused(callback, 503)
        probe.assert_not_called()

    def test_staging_unavailable_refusal_wins_over_collision_and_publishing(self):
        self._ready(PACK, PACK_FILES)
        pending = {"e1.mkv": {"size": 6, "mtime_ns": 1, "ino": 1, "dev": 1, "run": "r"}}
        self._seed(PACK, phase="publishing", pending_files=pending)
        self._unavailable()
        self._place(MOVIE, 3)
        for name in (MOVIE, PACK):
            with self.subTest(name=name):
                cmd, callback = self._queue_command(name)
                self._assert_refused(callback, 503)
                self.assertEqual("staging_unavailable", cmd.refusal_kind)
                self.assertNotIn(name, self._own().collision_markers())
        self.mock_lftp_manager.queue.assert_not_called()

    def test_queue_resumes_when_staging_root_is_back(self):
        rid = self._unavailable()
        self._assert_refused(self._queue_command(MOVIE)[1], 503)
        os.mkdir(self._root())
        os.chmod(self._root(), 0o700)
        cmd, callback = self._queue_command(MOVIE)
        callback.on_success.assert_called_once()
        self.assertIsNone(cmd.refusal_kind)
        self.assertEqual(rid, self._own().record_id(MOVIE))
        self.mock_lftp_manager.queue.assert_called_once_with(MOVIE, False, staged_path(self.dl, rid))

    def test_queue_not_refused_without_staged_records(self):
        self._ready(MOVIE, 10)
        self.assertFalse(os.path.lexists(self._root()))
        cmd, callback = self._queue_command(MOVIE)
        callback.on_success.assert_called_once()
        self.assertIsNone(cmd.refusal_kind)
        self.assertTrue(os.path.isdir(self._root()))
        self.assertTrue(os.path.isdir(staged_path(self.dl, self._own().record_id(MOVIE))))

    def test_staging_root_exists_and_is_synced_before_first_record_is_saved(self):
        self._ready(MOVIE, 10)
        self.assertFalse(os.path.lexists(self._root()))
        events = []
        real_sync = staged_publish.fsync_dir_fd

        def sync(fd):
            events.append("sync")
            return real_sync(fd)

        def save():
            events.append(("save", self.persist.ownership_get(MOVIE) is not None, os.path.isdir(self._root())))
            self._ordinary_save()

        self.persist_callback.side_effect = save
        with patch.object(staged_publish, "fsync_dir_fd", sync):
            self._queue_command(MOVIE)[1].on_success.assert_called_once()
        first_save = next(i for i, e in enumerate(events) if isinstance(e, tuple) and e[1])
        self.assertTrue(events[first_save][2], events)
        self.assertEqual(2, events[:first_save].count("sync"), events)

    def test_first_transfer_refused_when_the_new_staging_root_cannot_be_synced(self):
        self._ready(MOVIE, 10)
        saves = list(self.saves)

        def fail(fd):
            raise OSError(5, "I/O error")
        with patch.object(staged_publish, "fsync_dir_fd", fail):
            callback = self._queue(MOVIE)
            self._assert_refused(callback, 500)
            self.assertEqual(NOT_STARTED, self._message(callback))
            self.assertIsNone(self._record(MOVIE))
            self.assertEqual(saves, self.saves)
            self.mock_lftp_manager.queue.assert_not_called()
            self._assert_no_staging_folder()
            self._queue(MOVIE, Origin.AUTO).on_success.assert_called_once()
            self.assertEqual(1, len(self._skip_lines(MOVIE)))
            self.assertIsNone(self._record(MOVIE))
            self.mock_lftp_manager.queue.assert_not_called()
        self._queue(MOVIE).on_success.assert_called_once()
        self.assertEqual("transferring", self._own().phase(MOVIE))

    def test_unusable_staging_root_refuses_before_claim(self):
        self._ready(MOVIE, 10)
        decoy = self._decoy()
        os.symlink(decoy, self._root())
        saves = list(self.saves)
        callback = self._queue(MOVIE)
        self._assert_refused(callback, 500)
        self.assertEqual(NOT_STARTED, self._message(callback))
        self.assertIsNone(self._record(MOVIE))
        self.assertEqual(saves, self.saves)
        self._queue(MOVIE, Origin.AUTO).on_success.assert_called_once()
        self.assertEqual(1, len(self._skip_lines(MOVIE)))
        self.mock_lftp_manager.queue.assert_not_called()
        self.assertEqual([], os.listdir(decoy))

    def _mode(self, path):
        return stat.S_IMODE(os.lstat(path).st_mode)

    def test_resumed_queue_tightens_an_app_owned_staging_root_during_a_run(self):
        rid, folder = self._stopped_partial()
        data = self._partial_bytes(rid)
        self.assertEqual("available", self._own().safe_publish_status)
        os.chmod(self._root(), 0o755)
        self.assertIs(False, self._own().staging_unavailable())
        cmd, callback = self._queue_command(MOVIE)
        callback.on_success.assert_called_once()
        self.assertIsNone(cmd.refusal_kind)
        self.assertEqual((MOVIE, False, folder), self.mock_lftp_manager.queue.call_args.args)
        self.assertEqual(rid, self._own().record_id(MOVIE))
        self.assertEqual(data, self._partial_bytes(rid))
        self.assertEqual(0o700, self._mode(self._root()))

    def test_resumed_queue_tightens_an_app_owned_staging_root_after_restart(self):
        rid, folder = self._stopped_partial()
        self._save_state()
        os.chmod(self._root(), 0o755)
        self._restart()
        self.assertEqual("available", self._own().safe_publish_status)
        self.assertEqual(rid, self._own().record_id(MOVIE))
        self.assertEqual("transferring", self._own().phase(MOVIE))
        self._cycle()
        callback = self._queue(MOVIE)
        callback.on_success.assert_called_once()
        self.assertEqual((MOVIE, False, folder), self.mock_lftp_manager.queue.call_args.args)
        self.assertEqual(0o700, self._mode(self._root()))

    def test_resumed_queue_still_refuses_what_is_not_only_loose_bits(self):
        rid, folder = self._stopped_partial()
        self.assertEqual("available", self._own().safe_publish_status)
        calls = self.mock_lftp_manager.queue.call_count

        def refused():
            callback = self._queue(MOVIE)
            self._assert_refused(callback, 500)
            self.assertEqual(NOT_STARTED, self._message(callback))
            self.assertEqual(calls, self.mock_lftp_manager.queue.call_count)
            self.assertEqual(rid, self._own().record_id(MOVIE))
            self.assertEqual("transferring", self._own().phase(MOVIE))

        with self.subTest("root of another owner"):
            os.chmod(self._root(), 0o755)
            with patch("controller.staged_publish.os.geteuid", return_value=os.geteuid() + 1):
                refused()
            self.assertEqual(0o755, self._mode(self._root()))
            os.chmod(self._root(), 0o700)
        with self.subTest("record folder with other bits"):
            os.chmod(folder, 0o755)
            refused()
            self.assertEqual(0o755, self._mode(folder))
            os.chmod(folder, 0o700)
        with self.subTest("root replaced by a symbolic link"):
            aside = os.path.join(self.outside, "root-aside")
            os.rename(self._root(), aside)
            decoy = self._decoy("other-folder")
            os.symlink(decoy, self._root())
            refused()
            self.assertTrue(os.path.islink(self._root()))
            self.assertEqual(decoy, os.readlink(self._root()))
            self.assertEqual([], os.listdir(decoy))
            self.assertEqual(0o700, self._mode(decoy))

    def test_share_swapped_after_the_check_resumed_queue_creates_nothing(self):
        rid, folder = self._queued_movie()
        self._stage_partial(MOVIE, MOVIE, 4)
        data = self._partial_bytes(rid)
        self._ready(PACK, PACK_FILES)
        self._queue(PACK).on_success.assert_called_once()
        self.assertEqual("available", self._own().safe_publish_status)
        records = {name: copy.deepcopy(self._record(name)) for name in (MOVIE, PACK)}
        calls = self.mock_lftp_manager.queue.call_count
        real = TransferOwnership.ensure_staging_root

        def swapping(ownership):
            self._swap_downloads()
            return real(ownership)
        with patch.object(TransferOwnership, "ensure_staging_root", swapping):
            callback = self._queue(MOVIE)
        self._assert_refused(callback, 500)
        self.assertEqual(NOT_STARTED, self._message(callback))
        self.assertEqual(calls, self.mock_lftp_manager.queue.call_count)
        self.assertEqual([], os.listdir(self.dl))
        for name, record in records.items():
            self.assertEqual(record, self._record(name), name)
        own = self._own()
        for k in range(3):
            self.assertEqual([], own.reconcile({}, True, True, False, set(), 10_000.0 + k * 1000.0, 100.0))
        self.assertEqual([], os.listdir(self.dl))
        for name, record in records.items():
            self.assertEqual(record, self._record(name), name)
        self._restore_downloads()
        self.assertEqual(data, self._partial_bytes(rid))

    def _fresh_queue_swapped_before_record_folder(self):
        real = TransferOwnership.ensure_staging_dir
        calls = self.mock_lftp_manager.queue.call_count

        def swapping(ownership, name):
            self._swap_downloads()
            return real(ownership, name)
        with patch.object(TransferOwnership, "ensure_staging_dir", swapping):
            callback = self._queue(MOVIE)
        self._assert_refused(callback, 500)
        self.assertEqual(NOT_STARTED, self._message(callback))
        self.assertEqual(calls, self.mock_lftp_manager.queue.call_count)
        self.assertEqual([], os.listdir(self.dl))
        self.assertIsNone(self._record(MOVIE))
        self.assertIsNone(ControllerPersist.from_file(self.state_path).ownership_get(MOVIE))

    def test_share_swapped_before_the_record_folder_fresh_queue_creates_nothing(self):
        self._ready(MOVIE, 10)
        self.assertFalse(os.path.lexists(self._root()))
        self._fresh_queue_swapped_before_record_folder()
        self._restore_downloads()

    def test_share_swapped_before_the_record_folder_fresh_queue_keeps_an_older_record(self):
        self._ready(PACK, PACK_FILES)
        rid = self._seed(PACK)
        self._stage(PACK, PACK_FILES)
        record = copy.deepcopy(self._record(PACK))
        self._ready(MOVIE, 10)
        self._fresh_queue_swapped_before_record_folder()
        self.assertEqual(record, self._record(PACK))
        self.assertEqual(rid, ControllerPersist.from_file(self.state_path).ownership_get(PACK)["id"])
        self._restore_downloads()
        self.assertTrue(os.path.isfile(staged_path(self.dl, rid, PACK, "e1.mkv")))
