"""Delete staged copy, Dismiss notice and the staged guards on the old commands.

Contract encoded here:
- Delete staged copy removes only the staging folder of the item's own
  ownership record. The file-operation manager receives the record id, never
  the name. It is refused while anything may be using the staged data, and
  idle is proven inside the root reservation by a successful lftp status
  that does not list the item. The record is retired only after the child
  has exited and the staging folder is gone.
- Delete Local and Extract cannot reach an item whose transfer lives in
  staging, nor an unverified copy; both are decided from the ownership
  record, never from the row's state or measured sizes.
- Dismiss notice removes an unverified notice record and nothing else.
- While safe publication is not available (unavailable, or not checked
  yet and within the re-check spacing), queueing is refused (USER, 503) or
  skipped quietly (AUTO).

These tests drive a real Controller on a temporary downloads folder, with
lftp and the file-operation manager mocked, and real folders on disk.
"""

import os
import uuid
from unittest.mock import patch

from common import Constants
from controller import Controller
from controller.delete.delete_process import DeleteStagedProcess
from controller.transfer_ownership import REASON_NO_RECORD
from lftp import LftpJobStatus
from model import ModelFile
from tests.unittests.test_controller.staging_support import seed_staged, staged_path
from tests.unittests.test_controller.test_prune_ownership import BaseOwnershipScenarioTestCase

Action = Controller.Command.Action
Origin = Controller.Command.Origin

RETRY_STATUS = "Transfer status is not available right now; retry '{}' shortly"
PUBLISH_UNAVAILABLE = (
    "New transfers are paused: finished downloads cannot be safely moved into the downloads folder"
)


def _identity(seed=1):
    return {"size": 10 * seed, "mtime_ns": 1_700_000_000_000_000_000 + seed, "ino": 1000 + seed, "dev": 7,
            "run": "r"}


def _job(name):
    return LftpJobStatus(job_id=1, job_type=LftpJobStatus.Type.MIRROR,
                         state=LftpJobStatus.State.RUNNING, name=name, flags="")


class BaseStagedCommandTestCase(BaseOwnershipScenarioTestCase):

    def setUp(self):
        super().setUp()
        # Default: lftp answers with an empty job list, the affirmative idle evidence.
        self.mock_lftp_manager.status.return_value = []

    def _reservations(self):
        return self.controller._Controller__root_reservations

    def _seed(self, name="Pack", is_dir=True, **kwargs):
        return seed_staged(self.persist, self.tmp, name, is_dir, **kwargs)

    def _row(self, name, is_dir=True, state=ModelFile.State.DEFAULT, staged_size=None,
             has_staged_copy=False, local_size=None, remote_size=10, staged_reason=None):
        f = ModelFile(name, is_dir)
        if state != ModelFile.State.DEFAULT:
            f.state = state
        if remote_size is not None:
            f.remote_size = remote_size
        if local_size is not None:
            f.local_size = local_size
        f.staged_size = staged_size
        f.has_staged_copy = has_staged_copy or staged_size is not None
        f.staged_reason = staged_reason
        return self._put_model_file(f)

    def _staged_item(self, name="Pack", is_dir=True, state=ModelFile.State.DEFAULT, staged_size=10,
                     **seed_kwargs):
        record_id = self._seed(name, is_dir, **seed_kwargs)
        self._row(name, is_dir, state=state, staged_size=staged_size,
                  staged_reason=seed_kwargs.get("held_reason"))
        return record_id

    def _staging_root(self):
        return os.path.join(self.tmp, Constants.TRANSFER_STAGING_DIR_NAME)

    def _real_delete(self, run_on_done=True):
        """Run the staged delete the handler asked for, as the manager would."""
        call = self.mock_file_op_manager.delete_staged.call_args
        record_id = call.args[0] if call.args else call.kwargs["record_id"]
        DeleteStagedProcess(staging_root=self._staging_root(), record_id=record_id).run_once()
        if run_on_done:
            call.kwargs["on_done"]()
        return call


class TestDeleteStagedCommand(BaseStagedCommandTestCase):

    def test_passes_record_id_not_name(self):
        record_id = self._staged_item("Pack")
        callback = self._command(Action.DELETE_STAGED, "Pack")
        callback.on_success.assert_called_once()
        self.mock_file_op_manager.delete_staged.assert_called_once()
        call = self.mock_file_op_manager.delete_staged.call_args
        self.assertEqual(record_id, call.args[0])
        everything = list(call.args) + list(call.kwargs.values())
        self.assertNotIn("Pack", [v for v in everything if isinstance(v, str)])
        self.assertIsNotNone(call.kwargs.get("reservation"))
        self.assertTrue(callable(call.kwargs.get("on_done")))

    def test_real_delete_removes_only_staging(self):
        record_id = self._staged_item("Pack")
        other_id = self._seed("Other")
        self._command(Action.DELETE_STAGED, "Pack")
        self._real_delete()
        self.assertFalse(os.path.lexists(staged_path(self.tmp, record_id)))
        self.assertTrue(os.path.isfile(staged_path(self.tmp, other_id, "Other", "e1.mkv")))
        self.assertIsNotNone(self._record("Other"))

    def test_collision_destination_untouched(self):
        record_id = self._staged_item("Pack", held_reason="collision", state=ModelFile.State.HELD)
        hand = self._write("Pack/e1.mkv", b"y" * 7)
        inode = os.stat(hand).st_ino
        callback = self._command(Action.DELETE_STAGED, "Pack")
        callback.on_success.assert_called_once()
        self._real_delete()
        self.assertFalse(os.path.lexists(staged_path(self.tmp, record_id)))
        with open(hand, "rb") as f:
            self.assertEqual(b"y" * 7, f.read())
        self.assertEqual(inode, os.stat(hand).st_ino)

    def test_record_retired_only_after_folder_gone(self):
        self._staged_item("Pack")
        self._command(Action.DELETE_STAGED, "Pack")
        self.assertIsNotNone(self._record("Pack"))
        self.persist_callback.reset_mock()
        self._real_delete()
        self.assertIsNone(self._record("Pack"))
        self.persist_callback.assert_called()

    def test_failed_delete_keeps_record(self):
        record_id = self._staged_item("Pack")
        self._command(Action.DELETE_STAGED, "Pack")
        self.controller.logger.warning.reset_mock()
        call = self.mock_file_op_manager.delete_staged.call_args
        call.kwargs["on_done"]()
        self.assertTrue(os.path.isdir(staged_path(self.tmp, record_id)))
        self.assertIsNotNone(self._record("Pack"))
        self.assertEqual(record_id, self._record("Pack")["id"])
        self.assertTrue(any("could not be deleted" in m for m in self._messages("warning")))

    def test_added_to_stopped_list(self):
        self._staged_item("Pack")
        self._command(Action.DELETE_STAGED, "Pack")
        self.assertIn("Pack", self.persist.stopped_file_names)

    def test_not_added_to_downloaded_list(self):
        self._staged_item("Pack")
        self._command(Action.DELETE_STAGED, "Pack")
        self.assertNotIn("Pack", self.persist.downloaded_file_names)

    def test_refused_without_staged_record(self):
        self._row("Pack")
        callback = self._command(Action.DELETE_STAGED, "Pack")
        self._assert_failed(callback, 404)
        self.mock_file_op_manager.delete_staged.assert_not_called()

    def test_refused_for_unverified_notice(self):
        self._seed("Movie.mkv", False, phase="unverified")
        self._row("Movie.mkv", False)
        callback = self._command(Action.DELETE_STAGED, "Movie.mkv")
        self._assert_failed(callback, 409)
        self.mock_file_op_manager.delete_staged.assert_not_called()

    def test_refused_while_publishing(self):
        self._staged_item("Pack", phase="publishing", pending_files={"e1.mkv": _identity()})
        callback = self._command(Action.DELETE_STAGED, "Pack")
        self._assert_failed(callback, 409)
        self.mock_file_op_manager.delete_staged.assert_not_called()

    def test_refused_while_downloading(self):
        self._staged_item("Pack", state=ModelFile.State.DOWNLOADING)
        callback = self._command(Action.DELETE_STAGED, "Pack")
        self._assert_failed(callback, 409)
        self.mock_file_op_manager.delete_staged.assert_not_called()

    def test_refused_while_queued(self):
        self._staged_item("Pack", state=ModelFile.State.QUEUED)
        callback = self._command(Action.DELETE_STAGED, "Pack")
        self._assert_failed(callback, 409)
        self.mock_file_op_manager.delete_staged.assert_not_called()

    def test_refused_while_submitted_unobserved(self):
        self._staged_item("Pack")
        self.mock_lftp_manager.submitted_unobserved_file_names.return_value = ["Pack"]
        callback = self._command(Action.DELETE_STAGED, "Pack")
        self._assert_failed(callback, 409)
        self.mock_file_op_manager.delete_staged.assert_not_called()

    def test_refused_when_lftp_status_unavailable(self):
        self._staged_item("Pack")
        self.mock_lftp_manager.status.return_value = None
        callback = self._command(Action.DELETE_STAGED, "Pack")
        message = self._assert_failed(callback, 409)
        self.assertEqual(RETRY_STATUS.format("Pack"), message)
        self.mock_file_op_manager.delete_staged.assert_not_called()
        self.assertIsNone(self._reservations().holder_of("Pack"))

    def test_refused_when_status_raises(self):
        self._staged_item("Pack")
        calls = []

        def status():
            # The first call is the handler's; the model update afterwards asks again.
            calls.append(1)
            if len(calls) == 1:
                raise RuntimeError("boom")
            return []

        self.mock_lftp_manager.status.side_effect = status
        callback = self._command(Action.DELETE_STAGED, "Pack")
        message = self._assert_failed(callback, 409)
        self.assertEqual(RETRY_STATUS.format("Pack"), message)
        self.mock_file_op_manager.delete_staged.assert_not_called()
        self.assertIsNone(self._reservations().holder_of("Pack"))

    def test_refused_when_stale_row_but_lftp_lists_job(self):
        self._staged_item("Pack")
        self.mock_lftp_manager.status.return_value = [_job("Pack")]
        callback = self._command(Action.DELETE_STAGED, "Pack")
        self._assert_failed(callback, 409)
        self.mock_file_op_manager.delete_staged.assert_not_called()
        self.assertIsNone(self._reservations().holder_of("Pack"))

    def test_refused_when_submitted_after_successful_status(self):
        self._staged_item("Pack")
        # The pre-check sees nothing; the re-check after the status sees the submission.
        calls = []

        def submitted():
            calls.append(1)
            return [] if len(calls) == 1 else ["Pack"]

        self.mock_lftp_manager.submitted_unobserved_file_names.side_effect = submitted
        callback = self._command(Action.DELETE_STAGED, "Pack")
        self._assert_failed(callback, 409)
        self.mock_file_op_manager.delete_staged.assert_not_called()

    def test_status_is_asked_inside_the_reservation(self):
        self._staged_item("Pack")
        order = []
        rr = self._reservations()
        real_acquire = rr.acquire

        def acquire(name, holder):
            order.append("acquire")
            return real_acquire(name, holder)

        def status():
            order.append("status")
            return []

        def delete_staged(*args, **kwargs):
            order.append("delete_staged")
            return True

        self.mock_lftp_manager.status.side_effect = status
        self.mock_file_op_manager.delete_staged.side_effect = delete_staged
        with patch.object(rr, "acquire", side_effect=acquire):
            callback = self._command(Action.DELETE_STAGED, "Pack")
        callback.on_success.assert_called_once()
        self.assertEqual(["acquire", "status", "delete_staged"], order[:3])

    def test_allowed_only_with_successful_idle_status(self):
        for statuses in ([], [_job("Other")]):
            with self.subTest(statuses=[s.name for s in statuses]):
                self.mock_file_op_manager.delete_staged.reset_mock()
                name = "Pack" + uuid.uuid4().hex[:6]
                record_id = self._staged_item(name)
                self.mock_lftp_manager.status.return_value = statuses
                callback = self._command(Action.DELETE_STAGED, name)
                callback.on_success.assert_called_once()
                self.assertEqual(record_id, self.mock_file_op_manager.delete_staged.call_args.args[0])

    def test_refused_when_root_busy(self):
        self._staged_item("Pack")
        held = self._reservations().acquire("Pack", "publish")
        self.addCleanup(held.release)
        callback = self._command(Action.DELETE_STAGED, "Pack")
        self._assert_failed(callback, 409)
        self.mock_file_op_manager.delete_staged.assert_not_called()
        self.assertEqual("publish", self._reservations().holder_of("Pack"))

    def test_reservation_released_when_manager_raises(self):
        self._staged_item("Pack")
        self.mock_file_op_manager.delete_staged.side_effect = ValueError("Invalid transfer record id")
        callback = self._command(Action.DELETE_STAGED, "Pack")
        message = self._assert_failed(callback, 500)
        self.assertNotIn("Invalid transfer record id", message)
        self.assertIsNone(self._reservations().holder_of("Pack"))
        self.assertIsNotNone(self._record("Pack"))
        self.assertNotIn("Pack", self.persist.stopped_file_names)

    def test_allowed_for_failed_pending_and_held(self):
        cases = [
            ("stopped", ModelFile.State.DEFAULT, 10, None),
            ("pending", ModelFile.State.DEFAULT, 0, None),
            ("collision", ModelFile.State.HELD, 10, "collision"),
            ("source_gone", ModelFile.State.HELD, 10, "source_gone"),
            ("publish_failed", ModelFile.State.HELD, 10, "publish_failed"),
            ("staged_invalid", ModelFile.State.HELD, 10, "staged_invalid"),
        ]
        for label, state, size, reason in cases:
            with self.subTest(label):
                self.mock_file_op_manager.delete_staged.reset_mock()
                name = "Pack-" + label
                record_id = self._staged_item(name, state=state, staged_size=size, held_reason=reason)
                callback = self._command(Action.DELETE_STAGED, name)
                callback.on_success.assert_called_once()
                self.assertEqual(record_id, self.mock_file_op_manager.delete_staged.call_args.args[0])

    def test_allowed_without_measured_size(self):
        for label, state, reason in (("default", ModelFile.State.DEFAULT, None),
                                     ("held", ModelFile.State.HELD, "source_gone")):
            with self.subTest(label):
                self.mock_file_op_manager.delete_staged.reset_mock()
                name = "Pack-" + label
                record_id = self._seed(name, True, held_reason=reason)
                self._row(name, state=state, staged_size=None, has_staged_copy=True, staged_reason=reason)
                callback = self._command(Action.DELETE_STAGED, name)
                callback.on_success.assert_called_once()
                self.assertEqual(record_id, self.mock_file_op_manager.delete_staged.call_args.args[0])
        with self.subTest("size without record"):
            self.mock_file_op_manager.delete_staged.reset_mock()
            self._row("NoRecord", staged_size=4)
            callback = self._command(Action.DELETE_STAGED, "NoRecord")
            self._assert_failed(callback, 404)
            self.mock_file_op_manager.delete_staged.assert_not_called()


class TestStagedGuardsOnOldCommands(BaseStagedCommandTestCase):

    def test_delete_local_refused_for_held(self):
        self._staged_item("Pack", state=ModelFile.State.HELD, held_reason="collision")
        callback = self._command(Action.DELETE_LOCAL, "Pack")
        self._assert_failed(callback, 409)
        self.mock_file_op_manager.delete_local.assert_not_called()

    def test_delete_local_refused_for_staged_only_default(self):
        self._staged_item("Pack", staged_size=4)
        callback = self._command(Action.DELETE_LOCAL, "Pack")
        message = self._assert_failed(callback, 409)
        self.assertIn("Delete staged copy", message)
        self.mock_file_op_manager.delete_local.assert_not_called()
        self.assertIsNotNone(self._record("Pack"))

    def test_delete_local_refused_for_staged_record_without_measured_size(self):
        self._seed("Pack", True)
        hand = self._write("Pack/e1.mkv", b"h" * 5)
        self._row("Pack", staged_size=None, local_size=5)
        callback = self._command(Action.DELETE_LOCAL, "Pack")
        self._assert_failed(callback, 409)
        self.mock_file_op_manager.delete_local.assert_not_called()
        with open(hand, "rb") as f:
            self.assertEqual(b"h" * 5, f.read())

    def test_extract_refused_for_staged_record_without_measured_size(self):
        self._seed("Pack", True)
        self._write("Pack/e1.mkv", b"h" * 5)
        self._row("Pack", staged_size=None, local_size=5)
        callback = self._command(Action.EXTRACT, "Pack")
        self._assert_failed(callback, 409)
        self.mock_file_op_manager.extract.assert_not_called()

    def test_delete_local_refused_for_staged_with_collision_destination(self):
        self._seed("Pack", True, held_reason="collision")
        hand = self._write("Pack/e1.mkv", b"h" * 5)
        self._row("Pack", state=ModelFile.State.HELD, staged_size=10, local_size=5, staged_reason="collision")
        callback = self._command(Action.DELETE_LOCAL, "Pack")
        self._assert_failed(callback, 409)
        self.mock_file_op_manager.delete_local.assert_not_called()
        with open(hand, "rb") as f:
            self.assertEqual(b"h" * 5, f.read())

    def test_delete_local_unchanged_without_staging(self):
        def legacy(name):
            self.persist.ownership_put(name, {
                "id": uuid.uuid4().hex, "claimed_at": 0.0, "is_dir": True, "complete": True,
                "files": {}, "extracted": {}, "absent_since": None,
            })

        def published(name):
            self._seed(name, True, phase="published")

        for label, setup in (("no record", None), ("legacy", legacy), ("published", published)):
            for stray in (None, 4):
                with self.subTest(label, stray_staged_size=stray):
                    self.mock_file_op_manager.delete_local.reset_mock()
                    name = "Item-{}-{}".format(label.replace(" ", "_"), stray)
                    if setup is not None:
                        setup(name)
                    self._write(name + "/e1.mkv")
                    self._row(name, state=ModelFile.State.DOWNLOADED, staged_size=stray, local_size=10)
                    callback = self._command(Action.DELETE_LOCAL, name)
                    callback.on_success.assert_called_once()
                    self.mock_file_op_manager.delete_local.assert_called_once()

    def test_extract_refused_for_staged_only(self):
        self._staged_item("Pack", staged_size=4)
        callback = self._command(Action.EXTRACT, "Pack")
        self._assert_failed(callback, 409)
        self.mock_file_op_manager.extract.assert_not_called()

    def test_delete_local_refused_for_unverified_full_size_copy(self):
        self._seed("Movie.mkv", False, phase="unverified")
        path = self._write("Movie.mkv", b"m" * 10)
        self._row("Movie.mkv", False, state=ModelFile.State.DOWNLOADED, staged_size=None, local_size=10)
        callback = self._command(Action.DELETE_LOCAL, "Movie.mkv")
        message = self._assert_failed(callback, 409)
        self.assertIn("could not be confirmed as written by SeedSyncarr", message)
        self.mock_file_op_manager.delete_local.assert_not_called()
        with open(path, "rb") as f:
            self.assertEqual(b"m" * 10, f.read())
        self.assertIsNotNone(self._record("Movie.mkv"))

    def test_extract_refused_for_unverified_copy(self):
        self._seed("Movie.mkv", False, phase="unverified")
        self._write("Movie.mkv", b"m" * 10)
        self._row("Movie.mkv", False, state=ModelFile.State.DOWNLOADED, staged_size=None, local_size=10)
        callback = self._command(Action.EXTRACT, "Movie.mkv")
        message = self._assert_failed(callback, 409)
        self.assertIn("could not be confirmed as written by SeedSyncarr", message)
        self.mock_file_op_manager.extract.assert_not_called()

    def test_queue_allowed_for_stopped_staged_partial(self):
        self._staged_item("Pack", staged_size=4)
        self.persist.stopped_file_names.add("Pack")
        callback = self._queue("Pack")
        callback.on_success.assert_called_once()
        self.mock_lftp_manager.queue.assert_called_once()
        self.assertEqual("Pack", self.mock_lftp_manager.queue.call_args.args[0])


class TestDismissNoticeCommand(BaseStagedCommandTestCase):

    def test_dismiss_removes_notice_and_no_file(self):
        self._seed("Movie.mkv", False, phase="unverified")
        path = self._write("Movie.mkv", b"m" * 10)
        self._row("Movie.mkv", False, local_size=10)
        self.persist_callback.reset_mock()
        callback = self._command(Action.DISMISS_NOTICE, "Movie.mkv")
        callback.on_success.assert_called_once()
        self.assertIsNone(self._record("Movie.mkv"))
        with open(path, "rb") as f:
            self.assertEqual(b"m" * 10, f.read())
        self.mock_file_op_manager.delete_local.assert_not_called()
        self.mock_file_op_manager.delete_staged.assert_not_called()
        self.persist_callback.assert_called()

    def test_dismiss_grants_no_ownership(self):
        self._seed("Movie.mkv", False, phase="unverified")
        self._write("Movie.mkv", b"m" * 10)
        self._row("Movie.mkv", False, local_size=10)
        self._command(Action.DISMISS_NOTICE, "Movie.mkv")
        own = self._own()
        self.assertFalse(own.has_record("Movie.mkv"))
        self.assertEqual(REASON_NO_RECORD, own.record_reason("Movie.mkv"))

    def test_dismiss_refused_for_staged_record(self):
        self._staged_item("Pack", held_reason="collision", state=ModelFile.State.HELD)
        callback = self._command(Action.DISMISS_NOTICE, "Pack")
        self._assert_failed(callback, 409)
        self.assertIsNotNone(self._record("Pack"))

    def test_dismiss_refused_for_published_record(self):
        self._seed("Pack", True, phase="published")
        self._row("Pack", local_size=10)
        callback = self._command(Action.DISMISS_NOTICE, "Pack")
        self._assert_failed(callback, 409)
        self.assertIsNotNone(self._record("Pack"))

    def test_dismiss_refused_without_record(self):
        self._row("Pack", local_size=10)
        callback = self._command(Action.DISMISS_NOTICE, "Pack")
        self._assert_failed(callback, 404)


class TestQueuePublishUnavailable(BaseStagedCommandTestCase):

    def _skip_lines(self, level):
        return [m for m in self._messages(level) if m.startswith("Skipping auto-queue of 'Show'")]

    def test_publish_unavailable_user_queue_refused_503(self):
        self._own().set_safe_publish_available(False)
        self._remote_root("Show")
        callback = self._queue("Show")
        message = self._assert_failed(callback, 503)
        self.assertEqual(PUBLISH_UNAVAILABLE, message)
        self.mock_lftp_manager.queue.assert_not_called()
        self.assertIsNone(self._record("Show"))
        self.assertNotIn("Show", self.persist.stopped_file_names)
        self.assertNotIn("Show", self.persist.downloaded_file_names)
        self.assertIsNone(self._reservations().holder_of("Show"))

    def test_publish_unavailable_auto_queue_skipped(self):
        self._own().set_safe_publish_available(False)
        self._remote_root("Show")
        callback = self._queue("Show", origin=Origin.AUTO)
        callback.on_success.assert_called_once()
        self.mock_lftp_manager.queue.assert_not_called()
        self.assertIsNone(self._record("Show"))
        self.assertEqual(1, len(self._skip_lines("info")))
        callback = self._queue("Show", origin=Origin.AUTO)
        callback.on_success.assert_called_once()
        self.mock_lftp_manager.queue.assert_not_called()
        self.assertEqual(1, len(self._skip_lines("info")))
        self.assertEqual(1, len(self._skip_lines("debug")))

    def test_publish_available_again_queue_proceeds(self):
        own = self._own()
        own.set_safe_publish_available(False)
        own.set_safe_publish_available(True)
        self._remote_root("Show")
        callback = self._queue("Show")
        callback.on_success.assert_called_once()
        self.mock_lftp_manager.queue.assert_called_once()
        self.assertEqual("Show", self.mock_lftp_manager.queue.call_args.args[0])

    def _unknown_status(self):
        # The controller checks support at startup when the downloads folder
        # exists; put the status back to unknown (the state of a run started
        # without the folder) to pin the queue command's answer for it.
        self._own()._safe_publish_status = "unknown"
        self.assertEqual("unknown", self._own().safe_publish_status)
        self._remote_root("Show")

    def test_publish_status_unknown_rechecked_before_queue(self):
        """D-50: an unchecked status is checked at the queue; a passed check lets the transfer start."""
        self._unknown_status()
        self.controller._Controller__publisher._last_probe = None
        callback = self._queue("Show")
        callback.on_success.assert_called_once()
        self.mock_lftp_manager.queue.assert_called_once()
        self.assertEqual("available", self._own().safe_publish_status)

    def test_publish_status_unknown_refused_within_recheck_spacing(self):
        """D-50: unknown is not available; within the re-check spacing the queue is refused with 503."""
        self._unknown_status()
        callback = self._queue("Show")
        message = self._assert_failed(callback, 503)
        self.assertEqual(PUBLISH_UNAVAILABLE, message)
        self.mock_lftp_manager.queue.assert_not_called()
        self.assertIsNone(self._record("Show"))

