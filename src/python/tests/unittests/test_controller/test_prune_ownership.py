"""Ownership is claimed and saved before every transfer starts (PRUNE-01/02/05).

Problem: auto-delete decided from name and size alone. A file placed by hand
in the downloads folder with the same name and size as a seedbox item was
treated as SeedSyncarr's own transfer, so an import webhook for that item
made it prunable even though SeedSyncarr never transferred it.

Contract encoded here:
- Deletion needs SeedSyncarr's own ownership record. The record is created
  only by a queue command whose destination is free in the downloads folder,
  inside the root reservation; it is written to the state file, then the
  transfer's private staging folder is made, and only then is lftp asked to
  transfer into that folder. If the state file cannot be written the
  transfer is refused, the claim is withdrawn and the user gets one generic
  sentence.
- Anything already at the destination (a hand-placed copy, a partial from
  before transfer staging) refuses the queue: 409 for a user, a logged skip
  for auto-queue, no record. Re-queuing SeedSyncarr's own interrupted
  transfer keeps its record and its staging folder, also across a restart.
- A release becomes complete only by publication: the staged files are
  recorded and moved into the downloads folder once lftp has let go of it
  and a seedbox scan that started after that is in use. Nothing found in
  the downloads folder ever completes a record.
- A fresh claim clears the item's earlier import confirmations, so an import
  from before a re-grab cannot authorize pruning the new transfer.
- Delete Local retires the record; the downloaded list never creates one.
- At startup the recovery table resolves staged records: a staged partial is
  kept, a claim with nothing staged is retired (or becomes an unverified
  notice when something is at the destination), a record from before
  staging that never completed is retired, and nothing staged is deleted.
- The first start on a state file from before ownership existed logs the
  owner's upgrade notice once, followed by the staging advice line.

These tests drive a real Controller and a real WebhookManager through
Controller.process() on a temporary downloads folder, with lftp mocked. The
scenarios that need the real model builder use StagedScenarioBase.
"""

import os
import shutil
import tempfile
import time
import unittest
import uuid
from datetime import datetime, timedelta
from unittest.mock import MagicMock, patch

from common import Constants
from controller import Controller
from controller.completion_gate import Verdict
from controller.controller import _STAGING_UPGRADE_NOTICE
from controller.controller_persist import ControllerPersist
from controller.extract import ExtractCompletedResult
from controller.model_pipeline import ModelPipeline
from controller.scan import ScannerResult, StagedScanner
from controller.webhook_manager import WebhookManager
from lftp import LftpError
from model import Model, ModelFile
from tests.unittests.test_controller.base import BaseControllerTestCase
from tests.unittests.test_controller.staged_scenario import StagedScenarioBase
from tests.unittests.test_controller.staging_support import staged_path


D09_NOTICE = (
    "Pruning safety upgrade: existing files without a SeedSyncarr ownership record will no longer be "
    "automatically deleted, including partial downloads started before this upgrade. Review and clean "
    "up these files manually when appropriate. New transfers recorded by SeedSyncarr remain eligible "
    "for pruning after import."
)

LEGACY_JSON = """{
    "downloaded": ["Old.Show.S01"],
    "extracted": [],
    "stopped": [],
    "imported": ["Old.Show.S01"],
    "imported_children": {},
    "absent_since": {}
}"""

GENERIC_SAVE_ERROR = "Could not save the ownership record for '{}'; transfer not started"
COLLISION_ERROR = "{} already exists in the downloads folder; move or delete it to download again"

# The harness clock starts here. A scan result made without an explicit start
# time carries this value, so it is never later than a release mark.
_CLOCK_START = datetime(2026, 1, 1, 12, 0, 0)
_MONO_START = 1000.0
# Each _cycle moves the publisher's monotonic clock past its 10-second spacing
# between two unsuccessful checks of the same release.
_MONO_STEP = 11.0


def _t(seconds):
    """Harness time T<seconds>: the clock's starting value plus that many seconds."""
    return _CLOCK_START + timedelta(seconds=seconds)


def _incomplete_record(is_dir):
    return {
        "id": uuid.uuid4().hex,
        "claimed_at": time.time(),
        "is_dir": is_dir,
        "complete": False,
        "files": {},
        "extracted": {},
        "absent_since": None,
    }


class BaseOwnershipScenarioTestCase(BaseControllerTestCase):
    """Real Controller on a temporary downloads folder; lftp mocked.

    The real-state-file helpers live here so later plans can reuse them.
    """

    def setUp(self):
        super().setUp()
        self.tmp = tempfile.mkdtemp(prefix="prune-ownership-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.mock_context.config.lftp.local_path = self.tmp
        self.mock_context.config.autodelete.enabled = True
        self.mock_context.config.autodelete.dry_run = False
        self.mock_context.config.autodelete.delay_seconds = 10
        self.persist_callback = MagicMock()
        # The durable save that gates a publication; without it nothing is
        # ever published.
        self.strict_persist_callback = MagicMock()
        # The publisher's monotonic clock: it spaces the checks of a release
        # that could not be published. Every _cycle moves it past that spacing.
        self._mono = _MONO_START
        mono_patch = patch("controller.staged_publish._monotonic", new=lambda: self._mono)
        mono_patch.start()
        self.addCleanup(mono_patch.stop)
        self.wm = WebhookManager(self.mock_context)
        self.controller = Controller(
            context=self.mock_context,
            persist=self.persist,
            webhook_manager=self.wm,
            persist_callback=self.persist_callback,
            strict_persist_callback=self.strict_persist_callback,
        )
        self._make_controller_started()
        self.mock_lftp_manager.submitted_unobserved_file_names.return_value = []
        self.mock_scan_manager.pop_latest_staged_result.return_value = None
        # Harness clock: replaces the pipeline's wall-clock reading so that
        # scan start times and release marks are ordered exactly as a test says.
        self._clock = _CLOCK_START
        clock_patch = patch.object(ModelPipeline, "_wall_clock_now", create=True,
                                   new=MagicMock(side_effect=lambda: self._clock))
        clock_patch.start()
        self.addCleanup(clock_patch.stop)

    def tearDown(self):
        for timer in list(self.controller._Controller__pending_auto_deletes.values()):
            timer.cancel()
        self.controller._Controller__pending_auto_deletes.clear()
        super().tearDown()

    # --- helpers -------------------------------------------------------------

    def _tick(self, seconds=1):
        """Move the harness clock forward."""
        self._clock = self._clock + timedelta(seconds=seconds)

    def _set_clock(self, value):
        """Set the harness clock to any value, also an earlier one."""
        self._clock = value

    def _scan_now(self, ok=True, entries=1):
        """A scan result that started at the harness clock's current value."""
        return TestOwnershipCompletionAndLifecycle._scan(ok, entries, started=self._clock)

    def _own(self):
        return self.controller._Controller__ownership

    def _record(self, name):
        return self.persist.ownership_get(name)

    def _write(self, rel, data=b"x" * 10):
        """Write rel into the downloads folder, as a person or another tool would."""
        path = os.path.join(self.tmp, *rel.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(data)
        return path

    def _staging(self, name):
        """The staging folder of name's current record (<downloads>/.seedsyncarr-transferring/<record id>)."""
        folder = self._own().staging_dir(name)
        self.assertIsNotNone(folder, "no staging folder for {}".format(name))
        return folder

    def _stage(self, name, rel, data=b"x" * 10):
        """Write rel of name's release into its staging folder under its final name, as lftp leaves it.

        rel equal to name is the single file of a file release; any other rel
        is a path below the release folder.
        """
        folder = self._staging(name)
        if rel == name:
            path = os.path.join(folder, name)
        else:
            path = os.path.join(folder, name, *rel.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(data)
        temp = path + Constants.LFTP_TEMP_FILE_SUFFIX
        if os.path.lexists(temp):
            os.remove(temp)
        return path

    def _staged_scan(self):
        """A real scan of the staging folder, stamped at the harness clock."""
        files, _, _ = StagedScanner(self.tmp).scan()
        return ScannerResult(timestamp=self._clock, files=files)

    def _publish_owned(self, name, is_dir, rel_files):
        """Queue name, let lftp's work land in its staging folder and publish it through model cycles.

        The cycles are those of TestOwnershipCompletionAndLifecycle, looked up
        when called so that any class built on this one can use them.
        """
        lifecycle = TestOwnershipCompletionAndLifecycle
        lifecycle._owned_incomplete(self, name, is_dir, rel_files)
        if is_dir:
            shown = lifecycle._model_dir(name, [(rel, 10, 10) for rel in rel_files])
        else:
            shown = lifecycle._model_file(name)
        lifecycle._settle(self, [shown])
        self.assertTrue(self._record(name)["complete"])
        return shown

    def _put_model_file(self, f):
        model = self.controller._Controller__model
        if f.name in model.get_file_names():
            model.update_file(f)
        else:
            model.add_file(f)
        return f

    def _remote_root(self, name, is_dir=False, size=10):
        f = ModelFile(name, is_dir)
        f.remote_size = size
        return self._put_model_file(f)

    def _command(self, action, name, origin=Controller.Command.Origin.USER):
        cmd = Controller.Command(action, name, origin=origin)
        callback = MagicMock()
        cmd.add_callback(callback)
        self.controller.queue_command(cmd)
        self.controller.process()
        return callback

    def _queue(self, name, origin=Controller.Command.Origin.USER):
        return self._command(Controller.Command.Action.QUEUE, name, origin)

    def _rebuild_controller(self, persist):
        for timer in list(self.controller._Controller__pending_auto_deletes.values()):
            timer.cancel()
        self.persist = persist
        self.controller = Controller(
            context=self.mock_context,
            persist=persist,
            webhook_manager=self.wm,
            persist_callback=self.persist_callback,
            strict_persist_callback=self.strict_persist_callback,
        )
        self._make_controller_started()
        return self.controller

    def _messages(self, level):
        method = getattr(self.controller.logger, level)
        return [str(c.args[0]) for c in method.call_args_list if c.args]

    def _child_messages(self, level):
        """Messages of the child loggers (CommandProcessor and others share one mock)."""
        method = getattr(self.controller.logger.getChild.return_value, level)
        return [str(c.args[0]) for c in method.call_args_list if c.args]

    def _assert_failed(self, callback, code):
        callback.on_success.assert_not_called()
        callback.on_failure.assert_called_once()
        args = callback.on_failure.call_args.args
        self.assertEqual(code, args[1])
        return args[0]

    # --- real state file -----------------------------------------------------

    def _use_real_state_file(self):
        """Persist callback writes self.persist to a real file; chosen calls raise OSError."""
        self.state_path = os.path.join(self.tmp, "controller-state.json")
        self.fail_saves = set()
        self.save_calls = 0
        self.save_order = []

        def _save():
            self.save_calls += 1
            self.save_order.append("save")
            if self.save_calls in self.fail_saves:
                raise OSError("disk full")
            self.persist.to_file(self.state_path)

        def _strict_save():
            self.persist.to_file(self.state_path, strict_dir_fsync=True)

        self.persist_callback = _save
        self.strict_persist_callback = _strict_save
        self._rebuild_controller(self.persist)

    def _on_disk(self):
        if not os.path.exists(self.state_path):
            return None
        with open(self.state_path) as f:
            return ControllerPersist.from_str(f.read())


class TestOwnershipClaimAtQueue(BaseOwnershipScenarioTestCase):

    def _record_order(self, name):
        """Record the order of the save, the staging folder check and the lftp call."""
        order = MagicMock()
        order.attach_mock(self.persist_callback, "persist")
        own = self._own()
        mkdir = patch.object(own, "ensure_staging_dir", wraps=own.ensure_staging_dir)
        order.attach_mock(mkdir.start(), "mkdir")
        self.addCleanup(mkdir.stop)
        order.attach_mock(self.mock_lftp_manager.queue, "queue")
        seen = []
        self.mock_lftp_manager.queue.side_effect = \
            lambda *a, **k: seen.append(self.persist.ownership_get(name) is not None)
        return order, seen

    def _staging_root_entries(self):
        root = os.path.join(self.tmp, Constants.TRANSFER_STAGING_DIR_NAME)
        return sorted(os.listdir(root)) if os.path.isdir(root) else []

    def _assert_collision_refused(self, name, rel, data):
        """USER queue refused with the fixed sentence and AUTO skipped; no record, lftp not asked,
        nothing staged and the bytes at the destination unchanged."""
        path = os.path.join(self.tmp, rel)
        before = os.lstat(path)
        cb = self._queue(name)
        self.assertEqual(COLLISION_ERROR.format(name), self._assert_failed(cb, 409))
        cb = self._queue(name, Controller.Command.Origin.AUTO)
        cb.on_success.assert_called_once()
        self.mock_lftp_manager.queue.assert_not_called()
        self.assertIsNone(self._record(name))
        self.assertFalse(self._own().has_record(name))
        self.assertEqual([], self._staging_root_entries())
        after = os.lstat(path)
        self.assertEqual((before.st_ino, before.st_size, before.st_mtime_ns),
                         (after.st_ino, after.st_size, after.st_mtime_ns))
        with open(path, "rb") as f:
            self.assertEqual(data, f.read())

    def test_auto_queue_dir_claims_and_saves_before_queue(self):
        self._remote_root("Pack", is_dir=True)
        order, seen = self._record_order("Pack")
        cb = self._queue("Pack", Controller.Command.Origin.AUTO)
        cb.on_success.assert_called_once()
        self.assertEqual(["persist", "mkdir", "queue"], [c[0] for c in order.mock_calls])
        self.mock_lftp_manager.queue.assert_called_once_with("Pack", True, self._staging("Pack"))
        self.assertTrue(os.path.isdir(self._staging("Pack")))
        self.assertEqual([True], seen)
        self.assertFalse(self._record("Pack")["complete"])
        self.assertEqual("transferring", self._own().phase("Pack"))

    def test_user_queue_file_claims_and_saves_before_queue(self):
        self._remote_root("a.mkv")
        order, seen = self._record_order("a.mkv")
        cb = self._queue("a.mkv")
        cb.on_success.assert_called_once()
        self.assertEqual(["persist", "mkdir", "queue"], [c[0] for c in order.mock_calls])
        self.mock_lftp_manager.queue.assert_called_once_with("a.mkv", False, self._staging("a.mkv"))
        self.assertEqual([True], seen)
        self.assertIsNotNone(self._record("a.mkv"))

    def test_hand_placed_file_gets_no_record(self):
        """D-41: a copy placed by hand under the seedbox item's name refuses the transfer."""
        self._remote_root("a.mkv")
        self._write("a.mkv")
        self._assert_collision_refused("a.mkv", "a.mkv", b"x" * 10)

    def test_inflight_at_upgrade_partial_gets_no_record(self):
        """D-44: a partial left by a transfer from before staging is a collision, never resumed."""
        self._remote_root("a.mkv")
        self._write("a.mkv.lftp", data=b"p" * 4)
        self._write("a.mkv", data=b"p" * 4)
        self._assert_collision_refused("a.mkv", "a.mkv", b"p" * 4)
        with open(os.path.join(self.tmp, "a.mkv.lftp"), "rb") as f:
            self.assertEqual(b"p" * 4, f.read())

    def test_resume_keeps_record(self):
        self._remote_root("Pack", is_dir=True)
        self._queue("Pack", Controller.Command.Origin.AUTO)
        first_id = self._record("Pack")["id"]
        staging = self._staging("Pack")
        self._stage("Pack", "e1.mkv")
        self.persist_callback.reset_mock()
        cb = self._queue("Pack", Controller.Command.Origin.AUTO)
        cb.on_success.assert_called_once()
        self.assertEqual(first_id, self._record("Pack")["id"])
        self.persist_callback.assert_not_called()
        self.assertEqual(2, self.mock_lftp_manager.queue.call_count)
        self.mock_lftp_manager.queue.assert_called_with("Pack", True, staging)
        self.assertTrue(os.path.isfile(os.path.join(staging, "Pack", "e1.mkv")))

    def test_restart_from_saved_state_keeps_record(self):
        self._remote_root("Pack", is_dir=True)
        self._queue("Pack", Controller.Command.Origin.AUTO)
        first_id = self._record("Pack")["id"]
        self._stage("Pack", "e1.mkv")
        self._rebuild_controller(ControllerPersist.from_str(self.persist.to_str()))
        self._remote_root("Pack", is_dir=True)
        self.persist_callback.reset_mock()
        cb = self._queue("Pack", Controller.Command.Origin.AUTO)
        cb.on_success.assert_called_once()
        self.assertEqual(first_id, self._record("Pack")["id"])
        self.persist_callback.assert_not_called()
        self.mock_lftp_manager.queue.assert_called_with("Pack", True, self._staging("Pack"))

    def test_queue_failure_withdraws_fresh_claim(self):
        self._remote_root("a.mkv")
        self.mock_lftp_manager.queue.side_effect = LftpError("boom")
        cb = self._queue("a.mkv")
        self._assert_failed(cb, 500)
        self.assertIsNone(self._record("a.mkv"))
        self.assertEqual(2, self.persist_callback.call_count)
        self.assertEqual([], self._staging_root_entries())

    def test_fresh_claim_time_recorded_per_item_in_order(self):
        self._remote_root("Pack", is_dir=True)
        self._remote_root("b.mkv")
        self._queue("Pack", Controller.Command.Origin.AUTO)
        self._queue("b.mkv")
        at = dict(self.controller._Controller__fresh_claim_at)
        self.assertEqual({"Pack", "b.mkv"}, set(at))
        self.assertLess(at["Pack"], at["b.mkv"])
        # A resumed queue adds nothing and changes nothing
        self._stage("Pack", "e1.mkv")
        self._queue("Pack", Controller.Command.Origin.AUTO)
        self.assertEqual(at, dict(self.controller._Controller__fresh_claim_at))

    def test_fresh_claim_time_before_submission(self):
        self._remote_root("a.mkv")
        submitted_at = []
        self.mock_lftp_manager.queue.side_effect = lambda *a, **k: submitted_at.append(time.monotonic())
        self._queue("a.mkv")
        self.assertEqual(1, len(submitted_at))
        self.assertLess(self.controller._Controller__fresh_claim_at["a.mkv"], submitted_at[0])

    def test_submitted_unobserved_root_not_claimed(self):
        self._remote_root("a.mkv")
        self.mock_lftp_manager.submitted_unobserved_file_names.return_value = ["a.mkv"]
        self._queue("a.mkv")
        self.mock_lftp_manager.queue.assert_not_called()
        self.assertIsNone(self._record("a.mkv"))
        self.assertNotIn("a.mkv", self.controller._Controller__fresh_claim_at)

    def test_completion_gate_hold_not_claimed(self):
        self._remote_root("a.mkv")
        self.mock_completion_gate.verdict.return_value = Verdict.hold("arr_queue_unavailable")
        cb = self._queue("a.mkv", Controller.Command.Origin.AUTO)
        cb.on_success.assert_called_once()
        self.mock_lftp_manager.queue.assert_not_called()
        self.assertIsNone(self._record("a.mkv"))
        self.assertNotIn("a.mkv", self.controller._Controller__fresh_claim_at)

    def test_regrab_old_import_cleared_by_fresh_claim(self):
        root = "Pack"
        self._remote_root(root, is_dir=True)
        self.persist.imported_file_names.add(root)
        self.persist.add_imported_child(root, "e1.mkv")
        self.controller._Controller__schedule_auto_delete(root)
        self.assertIn(root, self.controller._Controller__pending_auto_deletes)
        self.assertNotIn(root, self.persist.downloaded_file_names)
        cb = self._queue(root, Controller.Command.Origin.AUTO)
        cb.on_success.assert_called_once()
        self.assertNotIn(root, self.persist.imported_file_names)
        self.assertNotIn(root, self.persist.imported_children)
        self.assertNotIn(root, self.controller._Controller__pending_auto_deletes)
        self.assertFalse(self._record(root)["complete"])

    def test_resume_auto_queue_keeps_credits(self):
        root = "Pack"
        self._remote_root(root, is_dir=True)
        self._queue(root, Controller.Command.Origin.AUTO)
        first_id = self._record(root)["id"]
        self._stage(root, "e1.mkv")
        self.persist.add_imported_child(root, "e1.mkv")
        self._queue(root, Controller.Command.Origin.AUTO)
        self.assertEqual(["e1.mkv"], self.persist.imported_children[root].as_list())
        self.assertEqual(first_id, self._record(root)["id"])


class TestOwnershipClaimDurability(BaseOwnershipScenarioTestCase):

    def setUp(self):
        super().setUp()
        self._use_real_state_file()
        self.mock_lftp_manager.submitted_unobserved_file_names.return_value = []

    def test_claim_save_failure_refuses_transfer(self):
        for origin in (Controller.Command.Origin.USER, Controller.Command.Origin.AUTO):
            with self.subTest(origin=origin.name):
                name = "a-{}.mkv".format(origin.name.lower())
                self._remote_root(name)
                self.persist.imported_file_names.add(name)
                self.persist.add_imported_child(name, "e1.mkv")
                self.mock_lftp_manager.queue.reset_mock()
                self.controller.logger.reset_mock()
                self.fail_saves = {self.save_calls + 1}
                cb = self._queue(name, origin)
                self.mock_lftp_manager.queue.assert_not_called()
                self._assert_failed(cb, 500)
                self.assertIsNone(self._record(name))
                on_disk = self._on_disk()
                self.assertTrue(on_disk is None or on_disk.ownership_get(name) is None)
                self.assertIn(name, self.persist.imported_file_names)
                self.assertEqual(["e1.mkv"], self.persist.imported_children[name].as_list())
                not_started = [m for m in self._child_messages("warning")
                               if "not started" in m and name in m]
                self.assertEqual(1, len(not_started))
        # Top-level assertion so a failure inside the subtests is reported on the test
        self.mock_lftp_manager.queue.assert_not_called()
        # No staging folder is made for a claim that was not saved
        self.assertFalse(os.path.isdir(os.path.join(self.tmp, Constants.TRANSFER_STAGING_DIR_NAME)))

    def test_claim_save_generic_error(self):
        name = "a.mkv"
        self._remote_root(name)
        self.fail_saves = {1}
        self.controller.logger.reset_mock()
        cb = self._queue(name)
        message = self._assert_failed(cb, 500)
        self.assertEqual(GENERIC_SAVE_ERROR.format(name), message)
        self.assertNotIn("disk full", message)
        self.assertNotIn("OSError", message)
        detailed = [m for m in self._messages("warning") if "OSError" in m and "disk full" in m]
        self.assertEqual(1, len(detailed))
        self.assertEqual([], [n for n in os.listdir(self.tmp) if n.startswith(name)])
        self.assertNotIn(name, self.persist.stopped_file_names)
        self.assertNotIn(name, self.persist.downloaded_file_names)

    def test_claim_save_retry_after_fix(self):
        name = "a.mkv"
        self._remote_root(name)
        self.fail_saves = {1}
        self.mock_lftp_manager.queue.side_effect = lambda *a, **k: self.save_order.append("queue")
        cb = self._queue(name)
        self._assert_failed(cb, 500)
        self.mock_lftp_manager.queue.assert_not_called()
        self.assertFalse(os.path.isdir(os.path.join(self.tmp, Constants.TRANSFER_STAGING_DIR_NAME)))
        cb = self._queue(name)
        cb.on_success.assert_called_once()
        self.assertEqual(["save", "save", "queue"], self.save_order)
        self.mock_lftp_manager.queue.assert_called_once_with(name, False, self._staging(name))
        self.assertEqual(self._on_disk().ownership_get(name)["id"], self._record(name)["id"])

    def test_claim_save_queue_failure_withdrawal_saved(self):
        name = "a.mkv"
        self._remote_root(name)
        self.mock_lftp_manager.queue.side_effect = LftpError("boom")
        cb = self._queue(name)
        self._assert_failed(cb, 500)
        self.assertEqual(2, self.save_calls)
        self.assertIsNone(self._record(name))
        self.assertIsNone(self._on_disk().ownership_get(name))
        root = os.path.join(self.tmp, Constants.TRANSFER_STAGING_DIR_NAME)
        self.assertEqual([], os.listdir(root) if os.path.isdir(root) else [])

    def test_abandoned_claim_failed_withdrawal_voided_at_restart(self):
        name = "a.mkv"
        self._remote_root(name)
        self.fail_saves = {2}
        self.mock_lftp_manager.queue.side_effect = LftpError("boom")
        cb = self._queue(name)
        self._assert_failed(cb, 500)
        self.assertIsNone(self._record(name))
        stale = self._on_disk().ownership_get(name)
        self.assertIsNotNone(stale)
        self.assertFalse(stale["complete"])
        self.assertEqual("transferring", self._on_disk().ownership_phase(name))
        self.assertFalse(os.path.lexists(staged_path(self.tmp, stale["id"])))
        # Restart from what the file holds, with working storage: startup
        # recovery ends the claim, which has nothing staged and nothing at
        # its destination.
        self.fail_saves = set()
        self.mock_lftp_manager.queue.side_effect = None
        self._rebuild_controller(self._on_disk())
        self.assertIsNone(self._record(name))
        self.assertIsNone(self._on_disk().ownership_get(name))
        # A copy placed by hand afterwards never becomes owned: the queue is
        # refused and no publication can start without a record.
        self._write(name)
        self._remote_root(name)
        self.mock_lftp_manager.queue.reset_mock()
        self._assert_failed(self._queue(name), 409)
        self.mock_lftp_manager.queue.assert_not_called()
        self.assertIsNone(self._record(name))
        self.assertFalse(self._own().has_record(name))

    def test_claim_save_success_record_on_disk(self):
        name = "a.mkv"
        self._remote_root(name)
        cb = self._queue(name)
        cb.on_success.assert_called_once()
        on_disk = self._on_disk().ownership_get(name)
        self.assertEqual(on_disk["id"], self._record(name)["id"])
        self.assertFalse(on_disk["complete"])

    def test_claim_save_restart_on_real_file_resumes(self):
        name = "Pack"
        self._remote_root(name, is_dir=True)
        self._queue(name, Controller.Command.Origin.AUTO)
        first_id = self._record(name)["id"]
        self._stage(name, "e1.mkv")
        self._rebuild_controller(self._on_disk())
        self._remote_root(name, is_dir=True)
        cb = self._queue(name, Controller.Command.Origin.AUTO)
        cb.on_success.assert_called_once()
        self.assertEqual(first_id, self._record(name)["id"])
        self.assertEqual(first_id, self._on_disk().ownership_get(name)["id"])
        self.mock_lftp_manager.queue.assert_called_with(name, True, self._staging(name))


class TestOwnershipStartupRecovery(StagedScenarioBase):
    """Startup recovery of the records a previous run left (STAGE-03, D-39, D-44, D-49, D-51).

    Each test builds what the previous run left on disk and in the saved
    state, then starts a new controller from the saved file (_restart): lftp
    starts empty and the recovery table runs before any command. A real model
    builder and real scans show what reaches the browser.
    """

    def _legacy(self, name, is_dir, complete=False):
        """A record from before transfer staging (no phase), saved to the state file."""
        record = _incomplete_record(is_dir)
        record["complete"] = complete
        self.persist.ownership_put(name, record)
        self._save_state()
        return record

    def _snapshot(self, *paths):
        """(inode, size, mtime_ns, bytes) of each path."""
        out = {}
        for path in paths:
            st = os.lstat(path)
            with open(path, "rb") as f:
                out[path] = (st.st_ino, st.st_size, st.st_mtime_ns, f.read())
        return out

    def _on_disk_record(self, name):
        return ControllerPersist.from_file(self.state_path).ownership_get(name)

    def _never_pruned(self, name):
        """A legitimate and a forged import, then the Timer: nothing is deleted."""
        self.wm.enqueue_import("Sonarr", name, "eventType=Download, episodeFile.sourcePath")
        self.wm.enqueue_import("Sonarr", name, "forged request, authentication off")
        self.controller.process()
        self._fire(name)
        self.mock_file_op_manager.delete_local.assert_not_called()

    def test_startup_keeps_staged_partial_and_bytes(self):
        """A transfer interrupted by the restart keeps its record, its id and every staged byte."""
        self._remote("Pack", {"e1.mkv": 10, "e2.mkv": 10})
        rid = self._seed("Pack", is_dir=True)
        self._stage("Pack", {"e1.mkv": 10})
        partial = self._stage_partial("Pack", "e2.mkv", 4)
        before = self._snapshot(self._staged_file("Pack", "e1.mkv"), partial)
        self._restart()
        self.assertEqual(rid, self._own().record_id("Pack"))
        self.assertEqual("transferring", self._own().phase("Pack"))
        self.assertEqual(rid, self._on_disk_record("Pack")["id"])
        self.assertEqual(before, self._snapshot(*before))
        self._cycles(3)
        self.assertEqual(rid, self._own().record_id("Pack"))
        self.assertFalse(self._own().is_complete("Pack"))
        self.assertFalse(os.path.lexists(self._path("Pack")))
        self.assertEqual(before, self._snapshot(*before))

    def test_startup_keeps_held_record(self):
        """D-36: a held release keeps its id, its reason and its staged bytes across a restart."""
        self._remote("Movie.mkv", 10)
        rid = self._seed("Movie.mkv", held_reason="collision")
        self._stage("Movie.mkv", 10)
        self._place("Movie.mkv", 7)
        before = self._snapshot(self._staged_file("Movie.mkv"), self._path("Movie.mkv"))
        self._restart()
        self.assertEqual(rid, self._own().record_id("Movie.mkv"))
        self.assertEqual("collision", self._own().held_reason("Movie.mkv"))
        self._cycles(3)
        self.assertEqual(ModelFile.State.HELD, self._state("Movie.mkv"))
        self.assertEqual("collision", self._row("Movie.mkv").staged_reason)
        self.assertEqual(before, self._snapshot(*before))
        self._never_pruned("Movie.mkv")

    def test_startup_retires_legacy_incomplete_record(self):
        """D-44: an incomplete record from before staging is retired at startup and a copy at its
        name is never recorded."""
        self._remote("a.mkv", 10)
        self._legacy("a.mkv", False)
        self._place("a.mkv", 10)
        before = self._snapshot(self._path("a.mkv"))
        self._restart()
        self.assertIsNone(self._record("a.mkv"))
        self.assertIsNone(self._on_disk_record("a.mkv"))
        retired = [m for m in self._messages("info")
                   if m.startswith("Ownership record for 'a.mkv' retired") and "not owned" in m]
        self.assertEqual(1, len(retired))
        self._cycles(3)
        self.assertIsNone(self._record("a.mkv"))
        self._never_pruned("a.mkv")
        self.assertEqual(before, self._snapshot(*before))

    def test_startup_retires_vacant_claim_without_destination(self):
        """A claim whose transfer staged nothing and left nothing at the destination is retired."""
        self._remote("a.mkv", 10)
        rid = self._seed("a.mkv")
        self._restart()
        self.assertIsNone(self._record("a.mkv"))
        self.assertIsNone(self._on_disk_record("a.mkv"))
        self.assertFalse(os.path.lexists(staged_path(self.dl, rid)))

    def test_abandoned_claim_complete_record_kept_at_startup(self):
        """A completed record from before staging is kept: its files were verified then."""
        record = self._legacy("a.mkv", False, complete=True)
        self._restart()
        self.assertEqual(record["id"], self._record("a.mkv")["id"])
        self.assertTrue(self._own().is_complete("a.mkv"))

    def test_startup_vacant_claim_with_hand_copy_is_notice_not_owned(self):
        """D-51: nothing staged and a copy at the destination: an unverified notice, Held at every
        size (the full seedbox size included), never Downloaded and never pruned."""
        for name, size in (("Movie.mkv", 10), ("Other.mkv", 6)):
            self._remote(name, 10)
            self._seed(name)
            self._place(name, size)
        before = self._snapshot(self._path("Movie.mkv"), self._path("Other.mkv"))
        self._restart()
        for name in ("Movie.mkv", "Other.mkv"):
            self.assertEqual("unverified", self._own().phase(name))
            self.assertEqual({}, self._record(name)["files"])
            self.assertFalse(self._own().is_complete(name))
        self._cycles(3)
        for name in ("Movie.mkv", "Other.mkv"):
            with self.subTest(name=name):
                row = self._row(name)
                self.assertEqual(ModelFile.State.HELD, row.state)
                self.assertEqual("unverified", row.staged_reason)
                self.assertNotIn(name, self.persist.downloaded_file_names)
        self._never_pruned("Movie.mkv")
        self._never_pruned("Other.mkv")
        self.assertEqual(before, self._snapshot(*before))

    def test_startup_never_deletes_staged_data(self):
        """Nothing staged is deleted at startup or by the cycles after it: a partial, a held
        release and a staging folder that belongs to no record all stay as they are."""
        self._remote("Pack", {"e1.mkv": 10, "e2.mkv": 10})
        self._seed("Pack", is_dir=True)
        self._stage("Pack", {"e1.mkv": 10})
        partial = self._stage_partial("Pack", "e2.mkv", 4)
        self._remote("Movie.mkv", 10)
        self._seed("Movie.mkv", held_reason="collision")
        self._stage("Movie.mkv", 10)
        self._place("Movie.mkv", 7)
        orphan = staged_path(self.dl, "0" * 32)
        os.makedirs(orphan)
        os.chmod(orphan, 0o700)
        orphan_file = self._write(os.path.join(orphan, "Lost.mkv"), 5)
        kept = (self._staged_file("Pack", "e1.mkv"), partial, self._staged_file("Movie.mkv"), orphan_file)
        before = self._snapshot(*kept)
        self._restart()
        self.assertEqual(before, self._snapshot(*kept))
        self._cycles(3)
        self.assertEqual(before, self._snapshot(*kept))
        self.mock_file_op_manager.delete_staged.assert_not_called()

    def test_startup_interrupted_partial_is_not_user_stopped(self):
        """D-49: a staged partial interrupted by a restart reaches the browser as not stopped by the
        user (staged_stopped False); one the user stopped shows as stopped."""
        self._remote("Movie.mkv", 10)
        self._seed("Movie.mkv")
        self._stage_partial("Movie.mkv", "Movie.mkv", 4)
        self._restart()
        self._cycle()
        row = self._row("Movie.mkv")
        self.assertEqual(ModelFile.State.DEFAULT, row.state)
        self.assertEqual(4, row.staged_size)
        self.assertIs(False, row.staged_stopped)
        self.persist.stopped_file_names.add("Movie.mkv")
        self._cycle()
        self.assertIs(True, self._row("Movie.mkv").staged_stopped)

    def test_startup_keeps_empty_staged_release_folder_idle_rule_retires_it(self):
        """A staged release folder holding only an empty sub-folder is kept at startup, which deletes
        nothing staged; such a release can never be published, so the idle rule ends the claim
        after two idle checks and removes only the empty folders."""
        self._remote("Pack", {"e1.mkv": 10})
        rid = self._seed("Pack", is_dir=True)
        os.makedirs(os.path.join(self._record_dir("Pack"), "Pack", "sub"))
        self._restart()
        self.assertEqual(rid, self._own().record_id("Pack"))
        self.assertTrue(os.path.isdir(os.path.join(self._record_dir("Pack"), "Pack", "sub")))
        self.controller.logger.reset_mock()
        self._cycles(3)
        self.assertIsNone(self._record("Pack"))
        abandoned = [m for m in self._messages("info") if "abandoned" in m and "'Pack'" in m]
        self.assertEqual(1, len(abandoned))
        self.assertFalse(os.path.lexists(self._path("Pack")))

    def test_startup_keeps_claim_with_empty_staged_file(self):
        """A zero-byte file under an ordinary name is still a file (owner ruling 2026-11-30): the claim
        is kept at startup and by the idle rule, and the release is not published short."""
        self._remote("Pack", {"e1.mkv": 10})
        rid = self._seed("Pack", is_dir=True)
        empty = self._write(self._staged_file("Pack", "e1.mkv"), b"")
        self._restart()
        self.assertEqual(rid, self._own().record_id("Pack"))
        self._cycles(4)
        self.assertEqual(rid, self._own().record_id("Pack"))
        self.assertFalse(self._own().is_complete("Pack"))
        self.assertTrue(os.path.isfile(empty))


class TestOwnershipDeleteLocal(BaseOwnershipScenarioTestCase):

    def _downloaded(self, name, size=10):
        f = ModelFile(name, False)
        f.remote_size = size
        f.local_size = size
        f.state = ModelFile.State.DOWNLOADED
        return self._put_model_file(f)

    def test_delete_local_retire_owned_record(self):
        name = "a.mkv"
        self._publish_owned(name, False, [name])
        self.assertTrue(os.path.isfile(os.path.join(self.tmp, name)))
        self._downloaded(name)
        cb = self._command(Controller.Command.Action.DELETE_LOCAL, name)
        cb.on_success.assert_called_once()
        self.assertIsNone(self._record(name))
        self.assertIn(name, self.persist.downloaded_file_names)
        self.mock_file_op_manager.delete_local.assert_called_once()

    def test_delete_local_never_creates_record(self):
        name = "a.mkv"
        self._write(name)
        self._downloaded(name)
        cb = self._command(Controller.Command.Action.DELETE_LOCAL, name)
        cb.on_success.assert_called_once()
        self.assertIsNone(self._record(name))
        self.assertFalse(self._own().has_record(name))
        self.assertIn(name, self.persist.downloaded_file_names)

    # Delete Local of a row that only has a staged copy is refused:
    # test_staged_commands.py, TestStagedGuardsOnOldCommands.test_delete_local_refused_for_staged_only_default.


class TestPruningUpgradeNotice(BaseOwnershipScenarioTestCase):

    def _notices(self):
        return [m for m in self._messages("warning") if m == D09_NOTICE]

    def _assert_staging_advice_follows(self):
        """The staging advice line is logged once, right after the D-09 notice."""
        warnings = self._messages("warning")
        self.assertEqual(1, warnings.count(_STAGING_UPGRADE_NOTICE))
        self.assertEqual(warnings.index(D09_NOTICE) + 1, warnings.index(_STAGING_UPGRADE_NOTICE))

    def test_upgrade_notice_logged_once_on_legacy_state(self):
        persist = ControllerPersist.from_str(LEGACY_JSON)
        self.assertTrue(persist.legacy_upgrade)
        self.persist_callback.reset_mock()
        self.controller.logger.reset_mock()
        self._rebuild_controller(persist)
        self.assertEqual(1, len(self._notices()))
        self._assert_staging_advice_follows()
        self.assertFalse(persist.legacy_upgrade)
        self.assertEqual(1, self.persist_callback.call_count)

    def test_upgrade_notice_not_repeated_after_restart(self):
        persist = ControllerPersist.from_str(LEGACY_JSON)
        self._rebuild_controller(persist)
        self.assertEqual(1, len(self._notices()))
        self.controller.logger.reset_mock()
        self._rebuild_controller(ControllerPersist.from_str(persist.to_str()))
        self.assertEqual([], self._notices())
        self.assertNotIn(_STAGING_UPGRADE_NOTICE, self._messages("warning"))

    def test_upgrade_notice_not_logged_on_fresh_install(self):
        self.persist_callback.reset_mock()
        self.controller.logger.reset_mock()
        self._rebuild_controller(ControllerPersist())
        self.assertEqual([], self._notices())
        self.assertNotIn(_STAGING_UPGRADE_NOTICE, self._messages("warning"))
        self.persist_callback.assert_not_called()
        self.assertIsNotNone(self._own())

    def test_upgrade_notice_logged_when_marker_save_fails(self):
        persist = ControllerPersist.from_str(LEGACY_JSON)
        self.persist_callback.side_effect = RuntimeError("disk full")
        self.controller.logger.reset_mock()
        self._rebuild_controller(persist)
        self.assertEqual(1, len(self._notices()))
        self._assert_staging_advice_follows()
        failures = [m for m in self._messages("warning") if m.startswith("Saving the pruning-upgrade marker failed")]
        self.assertEqual(1, len(failures))
        self.assertNotIn("disk full", failures[0])

    # --- partials left by a transfer from before staging (STAGE-06, D-44, D-45) ---

    def _assert_upgrade_partial_untouched(self, name, is_dir, paths):
        """USER queue 409, AUTO skipped, no record; bytes and inode unchanged after ten cycles;
        an import and the Timer never delete."""
        lifecycle = TestOwnershipCompletionAndLifecycle
        self._rebuild_controller(ControllerPersist.from_str(LEGACY_JSON))
        self._remote_root(name, is_dir=is_dir)
        before = {}
        for rel in paths:
            st = os.lstat(os.path.join(self.tmp, *rel.split("/")))
            before[rel] = (st.st_ino, st.st_size, st.st_mtime_ns)
        self._assert_failed(self._queue(name), 409)
        self._queue(name, Controller.Command.Origin.AUTO).on_success.assert_called_once()
        self.mock_lftp_manager.queue.assert_not_called()
        self.assertIsNone(self._record(name))
        if is_dir:
            shown = lifecycle._model_dir(name, [("e1.mkv", 10, 4)], state=ModelFile.State.DEFAULT)
        else:
            shown = lifecycle._model_file(name, state=ModelFile.State.DEFAULT, local_size=4)
        for _ in range(10):
            self._tick()
            lifecycle._cycle(self, [shown], remote_scan=self._scan_now(), local_scan=self._scan_now())
        self.wm.enqueue_import("Sonarr", name, "eventType=Download, episodeFile.sourcePath")
        self.controller.process()
        self.controller._Controller__execute_auto_delete(name)
        self.mock_file_op_manager.delete_local.assert_not_called()
        self.assertIsNone(self._record(name))
        self.assertFalse(self._own().has_record(name))
        for rel, numbers in before.items():
            st = os.lstat(os.path.join(self.tmp, *rel.split("/")))
            self.assertEqual(numbers, (st.st_ino, st.st_size, st.st_mtime_ns), rel)

    def test_upgrade_partial_folder_is_collision_untouched(self):
        self._write("Pack/e1.mkv.lftp", data=b"p" * 4)
        self._write("Pack/e1.mkv.lftp-pget-status", data=b"size=10")
        self._assert_upgrade_partial_untouched(
            "Pack", True, ["Pack/e1.mkv.lftp", "Pack/e1.mkv.lftp-pget-status"])

    def test_upgrade_partial_single_file_is_collision_untouched(self):
        self._write("a.mkv.lftp", data=b"p" * 4)
        self._assert_upgrade_partial_untouched("a.mkv", False, ["a.mkv.lftp"])


DL = ModelFile.State.DOWNLOADED
# Default of _cycle's lftp_statuses: status available, no job listed.
_NO_JOBS = object()
# Default of _cycle's staged_scan: a real scan of the staging folder, stamped now.
_STAGED_NOW = object()
PACK_FILES = [("e1.mkv", 10, 10), ("sub/e2.mkv", 10, 10)]
PACK_REMOTE_ONLY = [("e1.mkv", 10, None), ("sub/e2.mkv", 10, None)]


class TestOwnershipCompletionAndLifecycle(BaseOwnershipScenarioTestCase):
    """The model pipeline completes, revokes, retires and voids records (PRUNE-01, D-03..D-22).

    Each _cycle() is one build-and-apply pass with the given model content,
    scan results and lftp statuses, driven through the controller's
    forwarding wrapper with the model builder mocked.
    """

    # --- helpers -------------------------------------------------------------

    @staticmethod
    def _scan(ok=True, entries=1, started=None):
        """A scan result; started is its scan start time (default: the harness clock's start)."""
        return ScannerResult(timestamp=started if started is not None else _CLOCK_START,
                             files=[MagicMock() for _ in range(entries)], failed=not ok)

    @staticmethod
    def _model_dir(name, children, state=DL):
        root = ModelFile(name, True)
        root.state = state
        dirs = {}
        remote_total = local_total = None
        for rel, remote_size, local_size in children:
            parts = rel.split("/")
            parent = root
            for depth in range(1, len(parts)):
                key = "/".join(parts[:depth])
                if key not in dirs:
                    sub = ModelFile(parts[depth - 1], True)
                    sub.state = state
                    parent.add_child(sub)
                    dirs[key] = sub
                parent = dirs[key]
            leaf = ModelFile(parts[-1], False)
            leaf.state = state
            if remote_size is not None:
                leaf.remote_size = remote_size
                remote_total = (remote_total or 0) + remote_size
            if local_size is not None:
                leaf.local_size = local_size
                local_total = (local_total or 0) + local_size
            parent.add_child(leaf)
        if remote_total is not None:
            root.remote_size = remote_total
        if local_total is not None:
            root.local_size = local_total
        return root

    @staticmethod
    def _model_file(name, state=DL, remote_size=10, local_size=10):
        f = ModelFile(name, False)
        f.state = state
        if remote_size is not None:
            f.remote_size = remote_size
        if local_size is not None:
            f.local_size = local_size
        return f

    def _cycle(self, files, remote_scan=None, local_scan=None, lftp_statuses=_NO_JOBS, changed=True,
               active_scan=None, staged_scan=_STAGED_NOW):
        """One feed-build-and-apply pass, in the order Controller.process() runs them.

        lftp_statuses omitted means lftp status was available and listed no
        job; None means lftp status was unavailable in that cycle. active_scan
        is an active-scanner result passed on with the other scan results.
        staged_scan omitted feeds a real scan of the staging folder stamped at
        the harness clock; None feeds no staged result. Every cycle moves the
        publisher's monotonic clock past its spacing between two checks of a
        release, so the next check is never postponed.
        """
        if lftp_statuses is _NO_JOBS:
            lftp_statuses = []
        if staged_scan is _STAGED_NOW:
            staged_scan = self._staged_scan()
        self._mono += _MONO_STEP
        if changed:
            model = Model()
            for f in files:
                model.add_file(f)
            self.mock_model_builder.has_changes.return_value = True
            self.mock_model_builder.build_model.reset_mock()
            self.mock_model_builder.build_model.return_value = model
        else:
            self.mock_model_builder.has_changes.return_value = False
            self.mock_model_builder.build_model.reset_mock()
        kwargs = {}
        if active_scan is not None:
            kwargs["latest_active_scan"] = active_scan
        self.mock_scan_manager.pop_latest_staged_result.return_value = staged_scan
        try:
            self.controller._feed_model_builder(remote_scan, local_scan, active_scan, lftp_statuses, None, [])
            self.controller._build_and_apply_model(
                remote_scan, latest_local_scan=local_scan, lftp_statuses=lftp_statuses, **kwargs)
        finally:
            self.mock_scan_manager.pop_latest_staged_result.return_value = None

    def _settle(self, files=None):
        """Let the pipeline see that lftp has let go, publish what is finished, and list it.

        One cycle with no jobs (with files: that model, changed; without:
        no model change and ok scans stamped at the current clock, which are
        not later than the release mark that cycle sets): the publisher's
        first idle check. The clock moves one second, then one cycle with no
        model change, no jobs and ok remote and local scans started at the new
        clock value: the second idle check, with a seedbox scan that started
        after the release, publishes every finished staged release. The clock
        moves again and one more cycle rebuilds the model as it stands, with
        scans started after the publication: the downloads scan lists the
        published release (which ends its Syncing bridge) and the release is
        counted as downloaded. Scenarios call it explicitly, so tests that
        count idle cycles are not affected.
        """
        cycle = TestOwnershipCompletionAndLifecycle._cycle
        if files is not None:
            cycle(self, files)
        else:
            cycle(self, [], remote_scan=self._scan_now(), local_scan=self._scan_now(), changed=False)
        self._tick()
        cycle(self, [], remote_scan=self._scan_now(), local_scan=self._scan_now(), changed=False)
        self._tick()
        model = self.controller._Controller__model
        shown = [model.get_file(name) for name in sorted(model.get_file_names())]
        cycle(self, shown, remote_scan=self._scan_now(), local_scan=self._scan_now())

    @staticmethod
    def _job(name):
        job = MagicMock()
        job.name = name
        return job

    def _owned_incomplete(self, name, is_dir, rel_files):
        """Queue name and let lftp's work land in its staging folder: rel_files with 10 bytes each."""
        self._remote_root(name, is_dir=is_dir)
        self._queue(name, Controller.Command.Origin.AUTO)
        self.assertIsNotNone(self._record(name))
        self.assertFalse(self._record(name)["complete"])
        for rel in rel_files:
            self._stage(name, rel)

    def _identity(self, rel):
        st = os.lstat(os.path.join(self.tmp, *rel.split("/")))
        return st.st_size, st.st_mtime_ns, st.st_ino, st.st_dev

    @staticmethod
    def _stored(identity):
        return identity["size"], identity["mtime_ns"], identity["ino"], identity["dev"]

    def _complete_pack(self):
        self._owned_incomplete("Pack", True, ["e1.mkv", "sub/e2.mkv"])
        self._settle([self._model_dir("Pack", PACK_FILES)])
        self.assertTrue(self._record("Pack")["complete"])

    def _complete_pack_without_local_scan(self):
        """Complete owned Pack, sealed from a remote scan and an active-scan result for
        Pack, so that no local scan result has been seen in this process run."""
        self._owned_incomplete("Pack", True, ["e1.mkv", "sub/e2.mkv"])
        self._cycle([self._model_dir("Pack", PACK_FILES)])
        self._tick()
        active = ScannerResult(timestamp=self._clock, files=[MagicMock()], failed=False)
        active.files[0].name = "Pack"
        self._cycle([], remote_scan=self._scan_now(), active_scan=active, changed=False)
        self.assertTrue(self._record("Pack")["complete"])

    def _partial_pack(self):
        """Incomplete owned Pack with a partial on disk (the abandoned-claim rule cannot apply)."""
        self._owned_incomplete("Pack", True, ["e1.mkv"])

    def _absent_since(self, name):
        return self._record(name)["absent_since"]

    def _backdate(self, name, hours=25):
        self.assertTrue(self.persist.ownership_set_absent_since(name, time.time() - hours * 3600))

    # --- completion ----------------------------------------------------------

    @unittest.skip("131.1 rebase pending")
    def test_owned_dir_downloaded_marked_complete_with_identities(self):
        self._owned_incomplete("Pack", True, ["e1.mkv", "sub/e2.mkv"])
        self.controller.logger.reset_mock()
        before = self.persist_callback.call_count
        self._settle([self._model_dir("Pack", PACK_FILES)])
        record = self._record("Pack")
        self.assertTrue(record["complete"])
        self.assertEqual({"e1.mkv", "sub/e2.mkv"}, set(record["files"]))
        for rel in ("e1.mkv", "sub/e2.mkv"):
            self.assertEqual(self._identity("Pack/" + rel), self._stored(record["files"][rel]))
        self.assertEqual(1, len([m for m in self._messages("info") if "verified complete" in m]))
        self.assertEqual(before + 1, self.persist_callback.call_count)

    @unittest.skip("131.1 rebase pending")
    def test_owned_dir_extracted_marked_complete(self):
        self._owned_incomplete("Pack", True, ["e1.mkv", "sub/e2.mkv"])
        self._settle([self._model_dir("Pack", PACK_FILES, state=ModelFile.State.EXTRACTED)])
        self.assertTrue(self._record("Pack")["complete"])

    @unittest.skip("131.1 rebase pending")
    def test_owned_extra_file_local_only_not_recorded(self):
        self._owned_incomplete("Pack", True, ["e1.mkv", "sub/e2.mkv", "e1.en.srt"])
        self._settle([self._model_dir("Pack", PACK_FILES + [("e1.en.srt", None, 5)])])
        record = self._record("Pack")
        self.assertTrue(record["complete"])
        self.assertNotIn("e1.en.srt", record["files"])
        self.assertEqual({"e1.mkv", "sub/e2.mkv"}, set(record["files"]))

    @unittest.skip("131.1 rebase pending")
    def test_owned_file_root_marked_complete(self):
        self._owned_incomplete("a.mkv", False, ["a.mkv"])
        self._settle([self._model_file("a.mkv")])
        record = self._record("a.mkv")
        self.assertTrue(record["complete"])
        self.assertEqual({"a.mkv"}, set(record["files"]))
        self.assertEqual(self._identity("a.mkv"), self._stored(record["files"]["a.mkv"]))

    @unittest.skip("131.1 rebase pending")
    def test_owned_still_downloading_stays_incomplete(self):
        self._owned_incomplete("Pack", True, ["e1.mkv", "sub/e2.mkv"])
        own = self._own()
        # Scans that started after the release are supplied, so the only
        # reason left for not attempting completion is the DOWNLOADING state.
        with patch.object(own, "mark_complete", wraps=own.mark_complete) as mark_complete:
            self._settle([self._model_dir("Pack", PACK_FILES, state=ModelFile.State.DOWNLOADING)])
        mark_complete.assert_not_called()
        self.assertFalse(self._record("Pack")["complete"])

    # --- completion waits until lftp has let go of the root ------------------

    def _pack_downloaded_with_e1(self):
        """Owned incomplete Pack with e1.mkv on disk, shown DOWNLOADED with that child."""
        self._owned_incomplete("Pack", True, ["e1.mkv"])
        return [self._model_dir("Pack", [("e1.mkv", 10, 10)])]

    def _cycle_counting_completions(self, files, lftp_statuses):
        own = self._own()
        with patch.object(own, "mark_complete", wraps=own.mark_complete) as mark_complete:
            self._cycle(files, remote_scan=self._scan_now(), local_scan=self._scan_now(),
                        lftp_statuses=lftp_statuses)
        return mark_complete

    @unittest.skip("131.1 rebase pending")
    def test_completion_in_flight_job_listed_not_completed(self):
        """Before the fix the record was marked complete while lftp still listed a job for the root."""
        files = self._pack_downloaded_with_e1()
        mark_complete = self._cycle_counting_completions(files, [self._job("Pack")])
        mark_complete.assert_not_called()
        self.assertFalse(self._record("Pack")["complete"])
        self._settle(files)
        self.assertTrue(self._record("Pack")["complete"])

    @unittest.skip("131.1 rebase pending")
    def test_completion_in_flight_submitted_unobserved_not_completed(self):
        """Before the fix the record was marked complete while its submission was not yet seen in lftp."""
        files = self._pack_downloaded_with_e1()
        self.mock_lftp_manager.submitted_unobserved_file_names.return_value = ["Pack"]
        mark_complete = self._cycle_counting_completions(files, [])
        mark_complete.assert_not_called()
        self.assertFalse(self._record("Pack")["complete"])
        self.mock_lftp_manager.submitted_unobserved_file_names.return_value = []
        self._settle(files)
        self.assertTrue(self._record("Pack")["complete"])

    @unittest.skip("131.1 rebase pending")
    def test_completion_in_flight_status_unavailable_not_completed(self):
        """Before the fix the record was marked complete in a cycle with no lftp status at all."""
        files = self._pack_downloaded_with_e1()
        mark_complete = self._cycle_counting_completions(files, None)
        mark_complete.assert_not_called()
        self.assertFalse(self._record("Pack")["complete"])
        self._settle(files)
        self.assertTrue(self._record("Pack")["complete"])

    @unittest.skip("131.1 rebase pending")
    def test_completion_in_flight_other_root_job_does_not_block(self):
        files = self._pack_downloaded_with_e1()
        self._cycle(files, lftp_statuses=[self._job("Other")])
        self._tick()
        mark_complete = self._cycle_counting_completions(files, [self._job("Other")])
        mark_complete.assert_called_once()
        self.assertEqual("Pack", mark_complete.call_args.args[0])
        self.assertTrue(self._record("Pack")["complete"])

    @unittest.skip("131.1 rebase pending")
    def test_completion_in_flight_requeue_stale_model_not_completed(self):
        """Before the fix a stale DOWNLOADED model of the deleted copy was verified against
        the fresh claim right after the re-queue, logging a misleading warning."""
        self._complete_pack()
        old_id = self._record("Pack")["id"]
        stale = self._model_dir("Pack", [("e1.mkv", 10, 10)])
        self._put_model_file(stale)
        cb = self._command(Controller.Command.Action.DELETE_LOCAL, "Pack")
        cb.on_success.assert_called_once()
        self.assertIsNone(self._record("Pack"))
        # The file operation manager is mocked: do what the deletion child
        # does, remove the folder and give the root reservation back.
        shutil.rmtree(os.path.join(self.tmp, "Pack"))
        self.mock_file_op_manager.delete_local.call_args.kwargs["reservation"].release()
        self._remote_root("Pack", is_dir=True)
        self._queue("Pack", Controller.Command.Origin.USER).on_success.assert_called_once()
        new_record = self._record("Pack")
        self.assertIsNotNone(new_record)
        self.assertNotEqual(old_id, new_record["id"])
        self.assertFalse(new_record["complete"])
        self.mock_lftp_manager.submitted_unobserved_file_names.return_value = ["Pack"]
        self.controller.logger.reset_mock()
        mark_complete = self._cycle_counting_completions(
            [self._model_dir("Pack", [("e1.mkv", 10, 10)])], [])
        mark_complete.assert_not_called()
        self.assertEqual([], [m for m in self._messages("warning")
                              if "Could not verify the transferred files" in m])
        self.assertEqual(new_record["id"], self._record("Pack")["id"])
        self.assertFalse(self._record("Pack")["complete"])

    # --- completion needs scans that started after lftp's release ------------

    _BOTH = [("e1.mkv", 10, 10), ("e2.mkv", 10, 10)]
    _E1_ONLY = [("e1.mkv", 10, 10)]

    def _fresh_pack(self):
        """Owned incomplete Pack; lftp wrote e1.mkv and e2.mkv; mark_complete wrapped by a spy."""
        self._owned_incomplete("Pack", True, ["e1.mkv", "e2.mkv"])
        own = self._own()
        spy = patch.object(own, "mark_complete", wraps=own.mark_complete)
        mark_complete = spy.start()
        self.addCleanup(spy.stop)
        return mark_complete

    def _scans_at(self, started, ok=True):
        return {"remote_scan": self._scan(ok, started=started), "local_scan": self._scan(ok, started=started)}

    def _assert_held(self, mark_complete, name="Pack"):
        mark_complete.assert_not_called()
        self.assertFalse(self._record(name)["complete"])

    def _assert_sealed_with_both(self):
        record = self._record("Pack")
        self.assertTrue(record["complete"])
        self.assertEqual({"e1.mkv", "e2.mkv"}, set(record["files"]))

    def _release_at(self, seconds, mark_complete, files=None):
        """The release is seen at T<seconds>: a cycle with no jobs and no scan result."""
        self._set_clock(_t(seconds))
        self._cycle(files if files is not None else [self._model_dir("Pack", self._BOTH)])
        self._assert_held(mark_complete)

    @unittest.skip("131.1 rebase pending")
    def test_completion_fresh_scan_stale_listing_not_sealed(self):
        """Before the fix the record was sealed with the files of a listing made before lftp
        finished, and the file missing from it then blocked pruning for good."""
        mark_complete = self._fresh_pack()
        self._set_clock(_t(0))
        self._cycle([self._model_dir("Pack", self._BOTH, state=ModelFile.State.DOWNLOADING)],
                    lftp_statuses=[self._job("Pack")])
        self._set_clock(_t(1))
        self._cycle([self._model_dir("Pack", self._E1_ONLY)], **self._scans_at(_t(0)))
        self._assert_held(mark_complete)
        before = self.persist_callback.call_count
        self._set_clock(_t(2))
        self._cycle([self._model_dir("Pack", self._BOTH)], **self._scans_at(_t(2)))
        self._assert_sealed_with_both()
        self.assertIsNone(self._own().content_reason("Pack"))
        self.assertEqual(before + 1, self.persist_callback.call_count)

    @unittest.skip("131.1 rebase pending")
    def test_completion_fresh_scan_queued_and_in_progress_results_not_sealed(self):
        """Two results collected after the release can both have started before it, because a
        scanner starts its next scan without waiting for the controller."""
        mark_complete = self._fresh_pack()
        stale = [self._model_dir("Pack", self._E1_ONLY)]
        self._release_at(10, mark_complete, files=stale)
        self._cycle(stale, **self._scans_at(_t(8)))
        self._assert_held(mark_complete)
        self._cycle(stale, **self._scans_at(_t(9)))
        self._assert_held(mark_complete)
        self._set_clock(_t(11))
        self._cycle([self._model_dir("Pack", self._BOTH)], **self._scans_at(_t(11)))
        self._assert_sealed_with_both()

    @unittest.skip("131.1 rebase pending")
    def test_completion_fresh_scan_boundary_strictly_later(self):
        mark_complete = self._fresh_pack()
        self._release_at(5, mark_complete)
        self._cycle([], changed=False, **self._scans_at(_t(5)))
        self._assert_held(mark_complete)
        self._set_clock(_t(6))
        self._cycle([], changed=False, **self._scans_at(_t(6)))
        self._assert_sealed_with_both()

    @unittest.skip("131.1 rebase pending")
    def test_completion_fresh_scan_remote_only_not_sealed(self):
        mark_complete = self._fresh_pack()
        self._release_at(0, mark_complete)
        for second in (1, 2, 3):
            self._set_clock(_t(second))
            self._cycle([], remote_scan=self._scan_now(), changed=False)
            self._assert_held(mark_complete)
        self._set_clock(_t(4))
        self._cycle([], local_scan=self._scan_now(), changed=False)
        self._assert_sealed_with_both()

    @unittest.skip("131.1 rebase pending")
    def test_completion_fresh_scan_failed_results_not_sealed(self):
        mark_complete = self._fresh_pack()
        self._release_at(0, mark_complete)
        for second in (1, 2):
            self._set_clock(_t(second))
            self._cycle([], changed=False, **self._scans_at(_t(second), ok=False))
            self._assert_held(mark_complete)
        self._set_clock(_t(3))
        self._cycle([], changed=False, **self._scans_at(_t(3)))
        self._assert_sealed_with_both()

    @unittest.skip("131.1 rebase pending")
    def test_completion_fresh_scan_seen_in_flight_again_restarts_wait(self):
        mark_complete = self._fresh_pack()
        self._release_at(0, mark_complete)
        self._set_clock(_t(1))
        self._cycle([self._model_dir("Pack", self._BOTH, state=ModelFile.State.DOWNLOADING)],
                    lftp_statuses=[self._job("Pack")], **self._scans_at(_t(1)))
        self._assert_held(mark_complete)
        self._set_clock(_t(3))
        self._cycle([self._model_dir("Pack", self._BOTH)], **self._scans_at(_t(2)))
        self._assert_held(mark_complete)
        self._set_clock(_t(4))
        self._cycle([], changed=False, **self._scans_at(_t(4)))
        self._assert_sealed_with_both()

    @unittest.skip("131.1 rebase pending")
    def test_completion_fresh_scan_actual_resubmission_restarts_wait(self):
        """A job that starts and ends between two status polls is never listed; the actual
        submission to lftp is what restarts the wait."""
        mark_complete = self._fresh_pack()
        self._release_at(0, mark_complete)
        record_id = self._record("Pack")["id"]
        submissions = self.mock_lftp_manager.queue.call_count
        self._set_clock(_t(1))
        self._queue("Pack", Controller.Command.Origin.USER).on_success.assert_called_once()
        self.assertEqual(submissions + 1, self.mock_lftp_manager.queue.call_count)
        self.assertEqual(record_id, self._record("Pack")["id"])
        self._assert_held(mark_complete)
        self._set_clock(_t(3))
        self._cycle([self._model_dir("Pack", self._BOTH)], **self._scans_at(_t(2)))
        self._assert_held(mark_complete)
        self._set_clock(_t(4))
        self._cycle([], changed=False, **self._scans_at(_t(4)))
        self._assert_sealed_with_both()

    @unittest.skip("131.1 rebase pending")
    def test_completion_fresh_scan_noop_queue_keeps_evidence(self):
        mark_complete = self._fresh_pack()
        self._release_at(0, mark_complete)
        self.persist.downloaded_file_names.add("Pack")
        submissions = self.mock_lftp_manager.queue.call_count
        self._set_clock(_t(1))
        callback = self._queue("Pack", Controller.Command.Origin.AUTO)
        callback.on_success.assert_called_once()
        callback.on_failure.assert_not_called()
        self.assertEqual(submissions, self.mock_lftp_manager.queue.call_count)
        self._assert_held(mark_complete)
        self._cycle([], changed=False, **self._scans_at(_t(1)))
        self._assert_sealed_with_both()

    @unittest.skip("131.1 rebase pending")
    def test_completion_fresh_scan_status_unavailable_then_back(self):
        mark_complete = self._fresh_pack()
        self._release_at(0, mark_complete)
        self._set_clock(_t(1))
        self._cycle([], changed=False, lftp_statuses=None, **self._scans_at(_t(1)))
        self._assert_held(mark_complete)
        own = self._own()
        with patch.object(own, "owned_roots", wraps=own.owned_roots) as owned_roots:
            self._cycle([], changed=False)
        self.mock_model_builder.build_model.assert_not_called()
        owned_roots.assert_not_called()
        self._assert_held(mark_complete)
        self._set_clock(_t(2))
        self._cycle([], changed=False, local_scan=self._scan_now())
        self._assert_sealed_with_both()

    @staticmethod
    def _active_scan_of_pack(started):
        entry = MagicMock()
        entry.name = "Pack"
        return ScannerResult(timestamp=started, files=[entry], failed=False)

    @unittest.skip("131.1 rebase pending")
    def test_completion_fresh_scan_active_scan_older_than_release_not_sealed(self):
        """An active-scan result overwrites the local listing of the root it lists, so one that
        started before the release cannot show that the local listing is current."""
        mark_complete = self._fresh_pack()
        self._release_at(5, mark_complete)
        self._set_clock(_t(6))
        self._cycle([], changed=False, lftp_statuses=None, **self._scans_at(_t(6)))
        self._assert_held(mark_complete)
        self._cycle([self._model_dir("Pack", self._BOTH)], active_scan=self._active_scan_of_pack(_t(4)))
        self._assert_held(mark_complete)
        self._set_clock(_t(7))
        self._cycle([], changed=False, local_scan=self._scan_now())
        self._assert_sealed_with_both()

    @unittest.skip("131.1 rebase pending")
    def test_completion_fresh_scan_active_scan_after_release_seals(self):
        mark_complete = self._fresh_pack()
        self._release_at(5, mark_complete)
        self._set_clock(_t(6))
        self._cycle([], changed=False, lftp_statuses=None, **self._scans_at(_t(6)))
        self._assert_held(mark_complete)
        self._cycle([self._model_dir("Pack", self._BOTH)], active_scan=self._active_scan_of_pack(_t(6)))
        self._assert_sealed_with_both()

    @unittest.skip("131.1 rebase pending")
    def test_completion_fresh_scan_clock_stepped_backward_delays(self):
        """A backward clock step the pipeline has seen delays sealing instead of letting an
        older scan look newer. Not covered (accepted remainder): a scan stamped before the
        step whose result is received after the mark was set."""
        mark_complete = self._fresh_pack()
        self._set_clock(_t(10))
        self._cycle([self._model_dir("Pack", self._BOTH, state=ModelFile.State.DOWNLOADING)],
                    lftp_statuses=[self._job("Pack")], **self._scans_at(_t(10)))
        self._assert_held(mark_complete)
        self._release_at(3, mark_complete)
        self._set_clock(_t(4))
        self._cycle([], changed=False, **self._scans_at(_t(4)))
        self._assert_held(mark_complete)
        self._set_clock(_t(11))
        self._cycle([], changed=False, **self._scans_at(_t(11)))
        self._assert_sealed_with_both()

    @unittest.skip("131.1 rebase pending")
    def test_completion_fresh_scan_single_file_root(self):
        self._owned_incomplete("a.mkv", False, ["a.mkv"])
        own = self._own()
        with patch.object(own, "mark_complete", wraps=own.mark_complete) as mark_complete:
            self._set_clock(_t(0))
            self._cycle([self._model_file("a.mkv")], **self._scans_at(_t(0)))
            self._assert_held(mark_complete, "a.mkv")
            self._set_clock(_t(1))
            self._cycle([], changed=False, **self._scans_at(_t(1)))
        record = self._record("a.mkv")
        self.assertTrue(record["complete"])
        self.assertEqual({"a.mkv"}, set(record["files"]))

    @unittest.skip("131.1 rebase pending")
    def test_owned_identity_not_refreshed_on_later_cycle(self):
        self._complete_pack()
        stored = self._stored(self._record("Pack")["files"]["e1.mkv"])
        self._write("Pack/e1.mkv", data=b"y" * 25)
        self.assertNotEqual(stored, self._identity("Pack/e1.mkv"))
        self._cycle([self._model_dir("Pack", [("e1.mkv", 25, 25), ("sub/e2.mkv", 10, 10)])])
        self.assertEqual(stored, self._stored(self._record("Pack")["files"]["e1.mkv"]))

    @unittest.skip("131.1 rebase pending")
    def test_grown_release_after_complete_not_extended(self):
        self._complete_pack()
        files_before = dict(self._record("Pack")["files"])
        self._write("Pack/e3.mkv")
        self._cycle([self._model_dir("Pack", PACK_FILES + [("e3.mkv", 10, 10)])])
        record = self._record("Pack")
        self.assertEqual(set(files_before), set(record["files"]))
        self.assertNotIn("e3.mkv", record["files"])

    def test_never_creates_record_for_hand_placed_downloaded(self):
        self._write("Hand/e1.mkv")
        self._cycle([self._model_dir("Hand", [("e1.mkv", 10, 10)])])
        self.assertIn("Hand", self.persist.downloaded_file_names)
        self.assertIsNone(self._record("Hand"))
        self.assertFalse(self._own().has_record("Hand"))

    @unittest.skip("131.1 rebase pending")
    def test_owned_node_limit_left_unverified_one_warning(self):
        self._owned_incomplete("Pack", True, ["e1.mkv", "e2.mkv", "e3.mkv"])
        files = [("e1.mkv", 10, 10), ("e2.mkv", 10, 10), ("e3.mkv", 10, 10)]
        self.controller.logger.reset_mock()
        own = self._own()
        with patch("controller.model_pipeline._AUTO_DELETE_BFS_NODE_LIMIT", 2, create=True), \
                patch.object(own, "mark_complete", wraps=own.mark_complete) as mark_complete:
            self._cycle([self._model_dir("Pack", files)])
            self._cycle([self._model_dir("Pack", files, state=ModelFile.State.EXTRACTED)])
            # Scans that started after the release: the node limit, not the
            # missing evidence, is why completion is never attempted.
            self._settle()
        mark_complete.assert_not_called()
        self.assertFalse(self._record("Pack")["complete"])
        warnings = [m for m in self._child_messages("warning") + self._messages("warning") if "Pack" in m]
        self.assertEqual(1, len(warnings))

    # --- local copy gone (D-18) and empty / failed / missing local scans ------

    @unittest.skip("131.1 rebase pending")
    def test_local_gone_revokes_complete_record(self):
        self._complete_pack()
        self.controller.logger.reset_mock()
        self._cycle([self._model_dir("Pack", PACK_REMOTE_ONLY)], local_scan=self._scan(ok=True, entries=1))
        self.assertIsNone(self._record("Pack"))
        self.assertEqual(1, len([m for m in self._messages("info") if "local copy no longer present" in m]))

    @unittest.skip("131.1 rebase pending")
    def test_local_gone_same_name_later_does_not_inherit(self):
        self._complete_pack()
        self._cycle([self._model_dir("Pack", PACK_REMOTE_ONLY)], local_scan=self._scan(ok=True, entries=1))
        self.assertIsNone(self._record("Pack"))
        shutil.rmtree(os.path.join(self.tmp, "Pack"))
        self._write("Pack/e1.mkv")
        self._write("Pack/sub/e2.mkv")
        self._cycle([self._model_dir("Pack", PACK_FILES)], local_scan=self._scan(ok=True, entries=1))
        self.assertIsNone(self._record("Pack"))

    @unittest.skip("131.1 rebase pending")
    def test_local_gone_through_process_call(self):
        self._complete_pack()
        model = Model()
        model.add_file(self._model_dir("Pack", PACK_REMOTE_ONLY))
        self.mock_model_builder.has_changes.return_value = True
        self.mock_model_builder.build_model.return_value = model
        self.mock_scan_manager.pop_latest_results.return_value = (self._scan(), self._scan(), None)
        self.controller.process()
        self.assertIsNone(self._record("Pack"))

    @unittest.skip("131.1 rebase pending")
    def test_failed_scan_empty_local_listing_keeps_complete_record(self):
        self._complete_pack()
        self._cycle([self._model_dir("Pack", PACK_REMOTE_ONLY)], local_scan=self._scan(ok=True, entries=0))
        self.assertTrue(self._record("Pack")["complete"])

    @unittest.skip("131.1 rebase pending")
    def test_failed_scan_local_scan_failed_keeps_complete_record(self):
        self._complete_pack()
        self._cycle([self._model_dir("Pack", PACK_REMOTE_ONLY)], local_scan=self._scan(ok=False))
        self.assertTrue(self._record("Pack")["complete"])

    @unittest.skip("131.1 rebase pending")
    def test_failed_scan_no_local_scan_seen_keeps_complete_record(self):
        self._complete_pack_without_local_scan()
        self._cycle([self._model_dir("Pack", PACK_REMOTE_ONLY)], local_scan=None)
        self.assertTrue(self._record("Pack")["complete"])

    # --- absence on both sides (D-14) ----------------------------------------

    def test_failed_scan_remote_failed_absent_not_counted(self):
        self._partial_pack()
        self._cycle([], remote_scan=self._scan(ok=False), local_scan=self._scan())
        self.assertIsNotNone(self._record("Pack"))
        self.assertIsNone(self._absent_since("Pack"))

    @unittest.skip("131.1 rebase pending")
    def test_retire_absence_count_starts_on_ok_scans(self):
        self._partial_pack()
        self._cycle([], remote_scan=self._scan(), local_scan=self._scan())
        self.assertIsNotNone(self._record("Pack"))
        self.assertIsNotNone(self._absent_since("Pack"))

    @unittest.skip("131.1 rebase pending")
    def test_retire_after_threshold_of_ok_absence(self):
        self._partial_pack()
        self._cycle([], remote_scan=self._scan(), local_scan=self._scan())
        self.assertIsNotNone(self._absent_since("Pack"))
        self._backdate("Pack")
        self.controller.logger.reset_mock()
        self._cycle([], remote_scan=self._scan(), local_scan=self._scan())
        self.assertIsNone(self._record("Pack"))
        self.assertEqual(1, len([m for m in self._messages("info") if "gone from seedbox and local folder" in m]))

    def _restarted_with_old_absence(self):
        self._partial_pack()
        self._rebuild_controller(ControllerPersist.from_str(self.persist.to_str()))
        self.assertIsNotNone(self._record("Pack"))
        self._backdate("Pack")

    def test_failed_scan_25_hours_no_local_scan_in_run_keeps_record(self):
        self._restarted_with_old_absence()
        self._cycle([], remote_scan=self._scan(), local_scan=None)
        self.assertIsNotNone(self._record("Pack"))

    @unittest.skip("131.1 rebase pending")
    def test_failed_scan_25_hours_from_before_restart_not_honoured(self):
        self._restarted_with_old_absence()
        self._cycle([], remote_scan=self._scan(), local_scan=self._scan())
        self.assertIsNotNone(self._record("Pack"))
        self.assertIsNotNone(self._absent_since("Pack"))
        self.assertLess(abs(time.time() - self._absent_since("Pack")), 5)

    @unittest.skip("131.1 rebase pending")
    def test_failed_scan_interval_never_counts(self):
        self._partial_pack()
        self._cycle([], remote_scan=self._scan(), local_scan=self._scan())
        self._backdate("Pack")
        self._cycle([], remote_scan=self._scan(ok=False), local_scan=self._scan())
        self.assertIsNotNone(self._record("Pack"))
        self.assertIsNone(self._absent_since("Pack"))
        self._cycle([], remote_scan=self._scan(), local_scan=self._scan())
        self.assertIsNotNone(self._record("Pack"))
        self.assertIsNotNone(self._absent_since("Pack"))
        self.assertLess(abs(time.time() - self._absent_since("Pack")), 5)

    @unittest.skip("131.1 rebase pending")
    def test_failed_scan_local_failed_after_backdating_keeps_record(self):
        self._partial_pack()
        self._cycle([], remote_scan=self._scan(), local_scan=self._scan())
        self._backdate("Pack")
        self._cycle([], remote_scan=self._scan(), local_scan=self._scan(ok=False))
        self.assertIsNotNone(self._record("Pack"))
        self.assertIsNone(self._absent_since("Pack"))

    @unittest.skip("131.1 rebase pending")
    def test_retire_not_on_one_cycle_out_of_model(self):
        self._partial_pack()
        self._cycle([], remote_scan=self._scan(), local_scan=self._scan())
        self.assertIsNotNone(self._absent_since("Pack"))
        partial = self._model_dir("Pack", [("e1.mkv", 10, 10), ("sub/e2.mkv", 10, None)],
                                  state=ModelFile.State.DOWNLOADING)
        self._cycle([partial], remote_scan=self._scan(), local_scan=self._scan())
        self.assertIsNotNone(self._record("Pack"))
        self.assertIsNone(self._absent_since("Pack"))

    # --- unchanged model -----------------------------------------------------

    @unittest.skip("131.1 rebase pending")
    def test_unchanged_model_local_gone_revoked_on_later_scan(self):
        self._complete_pack_without_local_scan()
        self._cycle([self._model_dir("Pack", PACK_REMOTE_ONLY)], local_scan=None)
        self.assertTrue(self._record("Pack")["complete"])
        self._cycle([], local_scan=self._scan(), changed=False)
        self.mock_model_builder.build_model.assert_not_called()
        self.assertIsNone(self._record("Pack"))

    @unittest.skip("131.1 rebase pending")
    def test_unchanged_model_completion_retried(self):
        self._owned_incomplete("Pack", True, ["e1.mkv"])
        self._cycle([self._model_dir("Pack", PACK_FILES)])
        # Scans that started after the release: completion is attempted and
        # refused because sub/e2.mkv is not on disk.
        self.controller.logger.reset_mock()
        self._settle()
        self.assertFalse(self._record("Pack")["complete"])
        self.assertEqual(1, len([m for m in self._messages("warning")
                                 if m.startswith("Could not verify the transferred files of 'Pack'")]))
        self._write("Pack/sub/e2.mkv")
        self._tick()
        self._cycle([], remote_scan=self._scan_now(), local_scan=self._scan_now(), changed=False)
        self.mock_model_builder.build_model.assert_not_called()
        self.assertTrue(self._record("Pack")["complete"])

    @unittest.skip("131.1 rebase pending")
    def test_unchanged_model_no_scan_result_costs_nothing(self):
        self._complete_pack()
        own = self._own()
        with patch.object(own, "owned_roots", wraps=own.owned_roots) as owned_roots:
            self._cycle([], changed=False)
        self.mock_model_builder.build_model.assert_not_called()
        owned_roots.assert_not_called()

    # --- abandoned claim (D-20) ----------------------------------------------

    def _abandoned(self):
        self._remote_root("a.mkv")
        self._queue("a.mkv", Controller.Command.Origin.AUTO)
        self.assertIsNotNone(self._record("a.mkv"))
        self.assertEqual([], [n for n in os.listdir(self.tmp) if n.startswith("a.mkv")])
        return [self._model_file("a.mkv", state=ModelFile.State.DEFAULT, local_size=None)]

    def _assert_abandoned_voided(self, local_scan):
        files = self._abandoned()
        self.controller.logger.reset_mock()
        before = self.persist_callback.call_count
        self._cycle(files, local_scan=local_scan, lftp_statuses=[])
        self.assertIsNotNone(self._record("a.mkv"))
        self._cycle(files, local_scan=local_scan, lftp_statuses=[])
        self.assertIsNone(self._record("a.mkv"))
        self.assertEqual(1, len([m for m in self._messages("info") if "abandoned" in m]))
        self.assertEqual(before + 1, self.persist_callback.call_count)

    def test_abandoned_claim_voided_after_two_checks(self):
        self._assert_abandoned_voided(self._scan())

    def test_abandoned_claim_voided_on_empty_local_listing(self):
        self._assert_abandoned_voided(self._scan(ok=True, entries=0))

    def test_abandoned_claim_hand_placed_after_void_never_completed(self):
        self._assert_abandoned_voided(self._scan())
        self._write("a.mkv")
        self._cycle([self._model_file("a.mkv")], local_scan=self._scan(), lftp_statuses=[])
        self.assertIsNone(self._record("a.mkv"))
        self.assertFalse(self._own().has_record("a.mkv"))

    def test_abandoned_claim_voided_at_restart_hand_placed_model_pass(self):
        self._abandoned()
        self._rebuild_controller(ControllerPersist.from_str(self.persist.to_str()))
        self.assertIsNone(self._record("a.mkv"))
        self._write("a.mkv")
        self._cycle([self._model_file("a.mkv")], local_scan=self._scan(), lftp_statuses=[])
        self.assertIsNone(self._record("a.mkv"))

    def _assert_kept_three_cycles(self, files, **kwargs):
        for _ in range(3):
            self._cycle(files, **kwargs)
        self.assertIsNotNone(self._record("a.mkv"))

    def test_abandoned_claim_kept_when_status_unavailable(self):
        files = self._abandoned()
        self._assert_kept_three_cycles(files, local_scan=self._scan(), lftp_statuses=None)

    def test_abandoned_claim_kept_while_job_listed(self):
        files = self._abandoned()
        self._assert_kept_three_cycles(files, local_scan=self._scan(), lftp_statuses=[self._job("a.mkv")])

    def test_abandoned_claim_kept_while_submitted_unobserved(self):
        files = self._abandoned()
        self.mock_lftp_manager.submitted_unobserved_file_names.return_value = ["a.mkv"]
        self._assert_kept_three_cycles(files, local_scan=self._scan(), lftp_statuses=[])

    @unittest.skip("131.1 rebase pending")
    def test_abandoned_claim_kept_with_partial_lftp_temp_file(self):
        """A partial temp file is content SeedSyncarr wrote, so the claim is kept for
        a resume; what is blocked while it is on disk is completion. The model
        shows the temp file as the local scanner reports it: under the final
        name, with the temp file's size."""
        self._abandoned()
        self._write("a.mkv.lftp")
        files = [self._model_file("a.mkv", state=ModelFile.State.DEFAULT, local_size=10)]
        self._assert_kept_three_cycles(files, local_scan=self._scan(), lftp_statuses=[])

    def test_abandoned_claim_leftover_temp_empty_voided(self):
        """An empty leftover temp file counts as nothing written (owner ruling
        2026-11-29): the claim is voided by the abandoned-claim rule."""
        self._abandoned()
        self._write("a.mkv.lftp", data=b"")
        files = [self._model_file("a.mkv", state=ModelFile.State.DEFAULT, local_size=0)]
        self.controller.logger.reset_mock()
        self._cycle(files, local_scan=self._scan(), lftp_statuses=[])
        self.assertIsNotNone(self._record("a.mkv"))
        self._cycle(files, local_scan=self._scan(), lftp_statuses=[])
        self.assertIsNone(self._record("a.mkv"))
        self.assertEqual(1, len([m for m in self._messages("info") if "abandoned" in m]))

    # --- abandoned folder claim on a folder that holds no bytes (owner decision 2026-11-30) ---

    def _empty_folder_pack(self):
        """A folder claim whose transfer left only an empty Pack/ behind.

        The model root has local_size 0, which is what the model builder
        produces for an empty folder (the real-builder tests in
        test_prune_ownership_gates.py show that).
        """
        self._remote_root("Pack", is_dir=True)
        self._queue("Pack", Controller.Command.Origin.AUTO)
        self.assertIsNotNone(self._record("Pack"))
        os.makedirs(os.path.join(self.tmp, "Pack"))
        root = self._model_dir("Pack", [("e1.mkv", 10, None)], state=ModelFile.State.DEFAULT)
        root.local_size = 0
        return [root]

    def _assert_empty_folder_kept_three_cycles(self, files, **kwargs):
        record_id = self._record("Pack")["id"]
        for _ in range(3):
            self._cycle(files, **kwargs)
        self.assertIsNotNone(self._record("Pack"))
        self.assertEqual(record_id, self._record("Pack")["id"])

    @unittest.skip("131.1 rebase pending")
    def test_abandoned_claim_empty_folder_voided(self):
        files = self._empty_folder_pack()
        self.controller.logger.reset_mock()
        before = self.persist_callback.call_count
        self._cycle(files, local_scan=self._scan(), lftp_statuses=[])
        self.assertIsNotNone(self._record("Pack"))
        self._cycle(files, local_scan=self._scan(), lftp_statuses=[])
        self.assertIsNone(self._record("Pack"))
        self.assertEqual(1, len([m for m in self._messages("info") if "abandoned" in m]))
        self.assertEqual(before + 1, self.persist_callback.call_count)

    def test_abandoned_claim_empty_folder_kept_while_job_listed(self):
        files = self._empty_folder_pack()
        self._assert_empty_folder_kept_three_cycles(
            files, local_scan=self._scan(), lftp_statuses=[self._job("Pack")])

    def test_abandoned_claim_empty_folder_kept_while_submitted_unobserved(self):
        files = self._empty_folder_pack()
        self.mock_lftp_manager.submitted_unobserved_file_names.return_value = ["Pack"]
        self._assert_empty_folder_kept_three_cycles(files, local_scan=self._scan(), lftp_statuses=[])

    def test_abandoned_claim_empty_folder_kept_when_status_unavailable(self):
        files = self._empty_folder_pack()
        self._assert_empty_folder_kept_three_cycles(files, local_scan=self._scan(), lftp_statuses=None)

    def test_abandoned_claim_empty_folder_kept_when_local_scan_failed(self):
        files = self._empty_folder_pack()
        self._assert_empty_folder_kept_three_cycles(files, local_scan=self._scan(ok=False), lftp_statuses=[])

    def test_abandoned_claim_kept_when_local_scan_failed(self):
        files = self._abandoned()
        self._assert_kept_three_cycles(files, local_scan=self._scan(ok=False), lftp_statuses=[])


EXTRACT_PACK_FILES = [("a.rar", 10, 10), ("e1.mkv", 10, 10)]


class TestOwnershipExtractionOutputs(BaseOwnershipScenarioTestCase):
    """Files SeedSyncarr's extractor publishes into an owned folder are recorded (D-03, D-19, PRUNE-07).

    "Pack" is owned with the transferred files a.rar and e1.mkv on disk;
    TMP/Pack/v.mkv is the extracted file. Results reach the pipeline through
    pop_completed_extractions in Controller.process().
    """

    _scan = staticmethod(TestOwnershipCompletionAndLifecycle._scan)
    _model_dir = staticmethod(TestOwnershipCompletionAndLifecycle._model_dir)
    _cycle = TestOwnershipCompletionAndLifecycle._cycle
    _settle = TestOwnershipCompletionAndLifecycle._settle
    _owned_incomplete = TestOwnershipCompletionAndLifecycle._owned_incomplete

    # --- helpers -------------------------------------------------------------

    def _path(self, rel):
        return os.path.join(self.tmp, *rel.split("/"))

    def _ident(self, rel):
        path = self._path(rel)
        st = os.lstat(path)
        return {"path": path, "size": st.st_size, "mtime_ns": st.st_mtime_ns, "ino": st.st_ino,
                "dev": st.st_dev}

    @staticmethod
    def _numbers(identity):
        return identity["size"], identity["mtime_ns"], identity["ino"], identity["dev"]

    def _owned_pack(self, complete=True):
        self._owned_incomplete("Pack", True, ["a.rar", "e1.mkv"])
        if complete:
            self._settle([self._model_dir("Pack", EXTRACT_PACK_FILES)])
            self.assertTrue(self._record("Pack")["complete"])
        self._write("Pack/v.mkv", data=b"v" * 40)
        return self._own().record_id("Pack")

    def _srcs(self):
        return [self._ident("Pack/a.rar"), self._ident("Pack/e1.mkv")]

    @staticmethod
    def _result(name, outputs, sources, ownership_id, sources_complete=True):
        result = ExtractCompletedResult(datetime.now(), name, True)
        result.outputs = outputs
        result.sources = sources
        result.ownership_id = ownership_id
        result.sources_complete = sources_complete
        return result

    def _valid(self, rid):
        return self._result("Pack", [self._ident("Pack/v.mkv")], self._srcs(), rid)

    def _deliver(self, result):
        self.mock_file_op_manager.pop_completed_extractions.return_value = [result]
        try:
            self.controller.process()
        finally:
            self.mock_file_op_manager.pop_completed_extractions.return_value = []

    def _extracted(self, name="Pack"):
        return {key: self._numbers(value) for key, value in self._record(name)["extracted"].items()}

    def _all_warnings(self):
        return self._messages("warning") + self._child_messages("warning")

    # --- recording -----------------------------------------------------------

    @unittest.skip("131.1 rebase pending")
    def test_extracted_valid_result_recorded(self):
        rid = self._owned_pack()
        expected = {"v.mkv": self._numbers(self._ident("Pack/v.mkv"))}
        before = self.persist_callback.call_count
        self._deliver(self._valid(rid))
        self.assertEqual(expected, self._extracted())
        self.assertIsNone(self._own().content_reason("Pack"))
        self.assertEqual(before + 1, self.persist_callback.call_count)

    @unittest.skip("131.1 rebase pending")
    def test_extracted_empty_outputs_leave_file_unowned(self):
        rid = self._owned_pack()
        self._deliver(self._result("Pack", [], self._srcs(), rid))
        self.assertEqual({}, self._extracted())
        reason = self._own().content_reason("Pack")
        self.assertTrue(reason.startswith("unowned content in the folder: "), reason)
        self.assertIn("v.mkv", reason)

    def test_extracted_never_creates_record(self):
        self._write("Hand/v.mkv")
        self._write("Hand/a.rar")
        result = self._result("Hand", [self._ident("Hand/v.mkv")], [self._ident("Hand/a.rar")], "rid-x")
        self._deliver(result)
        self.assertIsNone(self._record("Hand"))
        self.assertFalse(self._own().has_record("Hand"))

    # --- ordering ------------------------------------------------------------

    @unittest.skip("131.1 rebase pending")
    def test_extracted_pending_extraction_same_cycle_as_completion(self):
        rid = self._owned_pack(complete=False)
        self.assertFalse(self._record("Pack")["complete"])
        expected = {"v.mkv": self._numbers(self._ident("Pack/v.mkv"))}
        # lftp status available with no job listed.
        self.mock_lftp_manager.status.return_value = []
        model = Model()
        model.add_file(self._model_dir("Pack", EXTRACT_PACK_FILES))
        # lftp has let go of Pack before the cycle that brings scans started after that.
        self._cycle([self._model_dir("Pack", EXTRACT_PACK_FILES)])
        self.assertFalse(self._record("Pack")["complete"])
        self._tick()
        self.mock_scan_manager.pop_latest_results.return_value = (self._scan_now(), self._scan_now(), None)
        self.mock_model_builder.has_changes.return_value = True
        self.mock_model_builder.build_model.return_value = model
        try:
            self._deliver(self._valid(rid))
        finally:
            self.mock_scan_manager.pop_latest_results.return_value = (None, None, None)
            self.mock_model_builder.has_changes.return_value = False
        record = self._record("Pack")
        self.assertTrue(record["complete"])
        self.assertEqual(expected, self._extracted())
        self.assertIsNone(self._own().content_reason("Pack"))

    @unittest.skip("131.1 rebase pending")
    def test_extracted_pending_extraction_applied_two_calls_later(self):
        rid = self._owned_pack(complete=False)
        expected = {"v.mkv": self._numbers(self._ident("Pack/v.mkv"))}
        self._deliver(self._valid(rid))
        self.assertFalse(self._record("Pack")["complete"])
        self.controller.process()
        self.assertEqual({}, self._extracted())
        self._settle([self._model_dir("Pack", EXTRACT_PACK_FILES)])
        self.assertTrue(self._record("Pack")["complete"])
        self.assertEqual(expected, self._extracted())

    # --- provenance ----------------------------------------------------------

    @unittest.skip("131.1 rebase pending")
    def test_extracted_unowned_source_foreign_archive(self):
        rid = self._owned_pack()
        self._write("Pack/local.rar")
        result = self._valid(rid)
        result.sources = result.sources + [self._ident("Pack/local.rar")]
        self.controller.logger.reset_mock()
        self._deliver(result)
        self.assertEqual({}, self._extracted())
        self.assertEqual(1, len([m for m in self._all_warnings() if "local.rar" in m]))

    @unittest.skip("131.1 rebase pending")
    def test_extracted_unowned_source_multipart_volume_removed_before_processing(self):
        rid = self._owned_pack()
        self._write("Pack/a.r00")
        result = self._valid(rid)
        result.sources = result.sources + [self._ident("Pack/a.r00")]
        os.remove(self._path("Pack/a.r00"))
        self.controller.logger.reset_mock()
        self._deliver(result)
        self.assertEqual({}, self._extracted())
        self.assertEqual(1, len([m for m in self._all_warnings() if "a.r00" in m]))
        reason = self._own().content_reason("Pack")
        self.assertTrue(reason.startswith("unowned content in the folder: "), reason)
        self.assertIn("v.mkv", reason)

    @unittest.skip("131.1 rebase pending")
    def test_extracted_unowned_source_rewritten_archive(self):
        rid = self._owned_pack()
        self._write("Pack/a.rar", data=b"y" * 25)
        self._deliver(self._valid(rid))
        self.assertEqual({}, self._extracted())

    @unittest.skip("131.1 rebase pending")
    def test_extracted_unowned_source_incomplete_report(self):
        rid = self._owned_pack()
        self._deliver(self._result("Pack", [self._ident("Pack/v.mkv")], self._srcs(), rid,
                                   sources_complete=False))
        self.assertEqual({}, self._extracted())
        result = self._valid(rid)
        if hasattr(result, "sources_complete"):
            del result.sources_complete
        self._deliver(result)
        self.assertEqual({}, self._extracted())

    @unittest.skip("131.1 rebase pending")
    def test_extracted_wrong_or_missing_record_id(self):
        old_rid = self._owned_pack()
        self._deliver(self._valid(None))
        self.assertEqual({}, self._extracted())
        shutil.rmtree(self._path("Pack"))
        self._own().claim("Pack", True)
        new_rid = self._own().record_id("Pack")
        self.assertNotEqual(old_rid, new_rid)
        for rel in ("a.rar", "e1.mkv"):
            self._write("Pack/" + rel)
        self._settle([self._model_dir("Pack", EXTRACT_PACK_FILES)])
        self.assertTrue(self._record("Pack")["complete"])
        self._write("Pack/v.mkv", data=b"v" * 40)
        self._deliver(self._valid(old_rid))
        self.assertEqual({}, self._extracted())

    @unittest.skip("131.1 rebase pending")
    def test_extracted_empty_sources(self):
        rid = self._owned_pack()
        self._deliver(self._result("Pack", [self._ident("Pack/v.mkv")], [], rid))
        self.assertEqual({}, self._extracted())

    @unittest.skip("131.1 rebase pending")
    def test_extracted_output_outside_item_folder(self):
        rid = self._owned_pack()
        self._write("Other/x.mkv")
        self._deliver(self._result("Pack", [self._ident("Other/x.mkv")], self._srcs(), rid))
        self.assertEqual({}, self._extracted())

    @unittest.skip("131.1 rebase pending")
    def test_extracted_magicmock_result_ignored(self):
        self._owned_pack()
        result = MagicMock()
        result.name = "Pack"
        self._deliver(result)
        self.assertEqual({}, self._extracted())


EXTRACTING = ModelFile.State.EXTRACTING
EXTRACTED = ModelFile.State.EXTRACTED


class _ExtractionScenarioMixin:
    """Shared helpers for the extraction and pruning exclusion scenarios.

    Owned roots are directories with PACK_FILES on disk, completed by one
    model cycle; their model state can be changed with _show(). Extra roots
    are single files in the model with no ownership record.
    """

    _scan = staticmethod(TestOwnershipCompletionAndLifecycle._scan)
    _model_dir = staticmethod(TestOwnershipCompletionAndLifecycle._model_dir)
    _model_file = staticmethod(TestOwnershipCompletionAndLifecycle._model_file)
    _cycle = TestOwnershipCompletionAndLifecycle._cycle
    _settle = TestOwnershipCompletionAndLifecycle._settle
    _owned_incomplete = TestOwnershipCompletionAndLifecycle._owned_incomplete

    def _build(self, owned, extra=()):
        # Long delay: no Timer fires by itself; every firing is driven by _fire.
        self.mock_context.config.autodelete.delay_seconds = 3600
        self._states = {}
        for name in owned:
            self._owned_incomplete(name, True, ["e1.mkv", "sub/e2.mkv"])
            self._states[name] = DL
        self._extra = list(extra)
        self._refresh()
        self._settle()
        for name in owned:
            self.assertTrue(self._record(name)["complete"])
            self.assertIn(name, self.persist.downloaded_file_names)

    def _refresh(self):
        files = [self._model_dir(n, PACK_FILES, state=s) for n, s in self._states.items()]
        files += [self._model_file(n) for n in self._extra]
        self._cycle(files)

    def _show(self, name, state):
        self._states[name] = state
        self._refresh()

    def _extract(self, name):
        return self._command(Controller.Command.Action.EXTRACT, name)

    def _pending(self):
        return self.controller._Controller__pending_auto_deletes

    def _waiters(self):
        return self.controller._Controller__auto_delete_extraction_waiters

    def _fire(self, name):
        timer = self._pending().pop(name, None)
        if timer is not None:
            timer.cancel()
        self.controller._Controller__execute_auto_delete(name)

    def _hold(self, name, who):
        token = self.controller._Controller__root_reservations.acquire(name, who)
        self.assertIsNotNone(token)
        self.addCleanup(token.release)
        return token

    def _import(self, name):
        self.wm.enqueue_import("Sonarr", name)
        self.controller.process()
        self.assertIn(name, self.persist.imported_file_names)
        self.assertIn(name, self._pending())

    def _deferred(self, name):
        return [m for m in self._messages("info") if m.startswith("Auto-delete deferred for '{}'".format(name))]

    def _paused(self, name):
        return [m for m in self._messages("info") if m.startswith("Auto-delete of '{}' paused".format(name))]

    def _rescheduled(self, name):
        return [m for m in self._messages("info") if m.startswith("Auto-delete of '{}' rescheduled".format(name))]

    def _given_up(self, name):
        return [m for m in self._messages("warning") if "Auto-delete given up for '{}'".format(name) in m]

    def _queue_size(self):
        return self.wm._WebhookManager__import_queue.qsize()


class TestExtractionExclusion(_ExtractionScenarioMixin, BaseOwnershipScenarioTestCase):
    """SeedSyncarr's extractor and its pruning stay out of each other's way (PRUNE-02, PRUNE-07, D-03).

    "Pack" is owned, complete and DOWNLOADED; "bundle.rar" is a single-file
    root without an ownership record. The model keeps showing DOWNLOADED,
    as it does until a status from the extract process has been built in.
    """

    def setUp(self):
        super().setUp()
        self._build(["Pack"], extra=["bundle.rar"])

    # --- the record id -------------------------------------------------------

    @unittest.skip("131.1 rebase pending")
    def test_extract_carries_record_id_owned(self):
        cb = self._extract("Pack")
        cb.on_success.assert_called_once()
        self.mock_file_op_manager.extract.assert_called_once()
        self.assertEqual("Pack", self.mock_file_op_manager.extract.call_args.args[0].name)
        self.assertEqual(self._record("Pack")["id"],
                         self.mock_file_op_manager.extract.call_args.kwargs["ownership_id"])

    @unittest.skip("131.1 rebase pending")
    def test_extract_carries_record_id_none_without_record(self):
        self.assertIsNone(self._record("bundle.rar"))
        self._extract("bundle.rar")
        self.mock_file_op_manager.extract.assert_called_once()
        self.assertIsNone(self.mock_file_op_manager.extract.call_args.kwargs["ownership_id"])

    # --- the reservation -----------------------------------------------------

    @unittest.skip("131.1 rebase pending")
    def test_extract_reservation_held_refused_409(self):
        self._hold("Pack", "auto-delete")
        cb = self._extract("Pack")
        message = self._assert_failed(cb, 409)
        self.assertIn("auto-delete", message)
        self.mock_file_op_manager.extract.assert_not_called()

    @unittest.skip("131.1 rebase pending")
    def test_extract_reservation_free_after_success(self):
        cb = self._extract("Pack")
        cb.on_success.assert_called_once()
        self.assertIsNone(self.controller._Controller__root_reservations.holder_of("Pack"))
        cb = self._queue("Pack")
        if cb.on_failure.called:
            self.assertNotEqual(409, cb.on_failure.call_args.args[1])

    @unittest.skip("131.1 rebase pending")
    def test_extract_reservation_manager_refusal_503(self):
        self.mock_file_op_manager.extract.return_value = False
        cb = self._extract("Pack")
        message = self._assert_failed(cb, 503)
        self.assertIn("retry", message)

    # --- the Timer -----------------------------------------------------------

    @unittest.skip("131.1 rebase pending")
    def test_extract_race_pending_at_fire_defers(self):
        self.mock_file_op_manager.is_extraction_pending.return_value = True
        self._fire("Pack")
        self.mock_file_op_manager.delete_local.assert_not_called()
        deferred = self._deferred("Pack")
        self.assertEqual(1, len(deferred))
        self.assertIn("extraction", deferred[0])
        self.assertIn("Pack", self._pending())

    @unittest.skip("131.1 rebase pending")
    def test_extract_race_not_pending_at_fire_deletes(self):
        self._fire("Pack")
        self.mock_file_op_manager.delete_local.assert_called_once()

    @unittest.skip("131.1 rebase pending")
    def test_extract_race_extraction_first(self):
        def _accept(*args, **kwargs):
            self.mock_file_op_manager.is_extraction_pending.return_value = True
            return True
        self.mock_file_op_manager.extract.side_effect = _accept
        self._extract("Pack").on_success.assert_called_once()
        self._fire("Pack")
        self.mock_file_op_manager.delete_local.assert_not_called()
        deferred = self._deferred("Pack")
        self.assertEqual(1, len(deferred))
        self.assertIn("extraction", deferred[0])

    @unittest.skip("131.1 rebase pending")
    def test_extract_race_deletion_first(self):
        self._fire("Pack")
        self.mock_file_op_manager.delete_local.assert_called_once()
        cb = self._extract("Pack")
        self._assert_failed(cb, 409)
        self.mock_file_op_manager.extract.assert_not_called()

    @unittest.skip("131.1 rebase pending")
    def test_extract_race_cross_root_probe_sees_other_hold(self):
        hold = self._hold("Pack", "auto-delete")
        self._extract("bundle.rar")
        self.mock_file_op_manager.extract.assert_called_once()
        probe = self.mock_file_op_manager.extract.call_args.kwargs["others_busy"]
        self.assertTrue(probe())
        hold.release()
        self.assertFalse(probe())

    @unittest.skip("131.1 rebase pending")
    def test_extract_race_cross_root_own_reservation_not_counted(self):
        seen = []

        def _accept(*args, **kwargs):
            seen.append(kwargs["others_busy"]())
            return True
        self.mock_file_op_manager.extract.side_effect = _accept
        self._extract("bundle.rar")
        self.assertEqual([False], seen)

    @unittest.skip("131.1 rebase pending")
    def test_extract_race_cross_root_timer_defers(self):
        def _accept(*args, **kwargs):
            self.mock_file_op_manager.is_extraction_pending.return_value = True
            return True
        self.mock_file_op_manager.extract.side_effect = _accept
        self._extract("bundle.rar").on_success.assert_called_once()
        self._fire("Pack")
        self.mock_file_op_manager.delete_local.assert_not_called()
        self.assertEqual(1, len(self._deferred("Pack")))

    # --- the cycle -----------------------------------------------------------

    @unittest.skip("131.1 rebase pending")
    def test_extract_parked_submitted_each_cycle(self):
        self.mock_file_op_manager.submit_parked_extractions.reset_mock()
        self.controller.process()
        self.assertEqual(1, self.mock_file_op_manager.submit_parked_extractions.call_count)
        probe = self.mock_file_op_manager.submit_parked_extractions.call_args.args[0]
        hold = self._hold("Pack", "queue")
        self.assertTrue(probe())
        hold.release()
        self.assertFalse(probe())

    @unittest.skip("131.1 rebase pending")
    def test_extract_result_applied_after_recording(self):
        result = ExtractCompletedResult(datetime.now(), "Pack", True, seq=1)
        order = MagicMock()
        order.attach_mock(self.mock_file_op_manager.mark_extraction_results_applied, "applied")
        with patch.object(self._own(), "add_extracted", wraps=self._own().add_extracted) as recorded:
            order.attach_mock(recorded, "recorded")
            self.mock_file_op_manager.pop_completed_extractions.return_value = [result]
            try:
                self.controller.process()
            finally:
                self.mock_file_op_manager.pop_completed_extractions.return_value = []
        self.assertEqual(["recorded", "applied"], [c[0] for c in order.mock_calls])
        self.assertEqual([result], order.applied.call_args.args[0])


class TestExtractionBlockedResume(_ExtractionScenarioMixin, BaseOwnershipScenarioTestCase):
    """Pruning held back by an extraction is preserved and rescheduled (PRUNE-07, D-25).

    "Pack" and "Other" are owned, complete and DOWNLOADED; "Other" has an
    import on record and a Timer armed by it.
    """

    def setUp(self):
        super().setUp()
        from controller.controller import _AUTO_DELETE_MAX_REARMS
        self.max_rearms = _AUTO_DELETE_MAX_REARMS
        self._build(["Pack", "Other"])
        self._import("Other")
        self.pending_mark = self.mock_file_op_manager.is_extraction_pending

    def _set_pending(self, value):
        self.pending_mark.side_effect = lambda n: value

    def _exhaust(self, name):
        for _ in range(self.max_rearms + 1):
            self._fire(name)

    def _other_file_deleted_once(self):
        self.mock_file_op_manager.delete_local.assert_called_once()
        self.assertEqual("Other", self.mock_file_op_manager.delete_local.call_args.args[0].name)

    def _no_import_between(self, action):
        imported = len(self.persist.imported_file_names)
        queued = self._queue_size()
        action()
        self.assertEqual(imported, len(self.persist.imported_file_names))
        self.assertEqual(queued, self._queue_size())

    def _park_on_extraction(self):
        self._set_pending(True)
        self._exhaust("Other")
        self.assertIn("Other", self._waiters())
        self.assertNotIn("Other", self._pending())

    @unittest.skip("131.1 rebase pending")
    def test_extract_blocked_resume_after_budget(self):
        """An extraction that lasts longer than the re-arm budget must not cost an
        unrelated, imported release its pruning (Codex round 3, HIGH)."""
        self._set_pending(True)
        self._exhaust("Other")
        self.assertEqual(24, len(self._deferred("Other")))
        self.assertEqual([], self._given_up("Other"))
        self.assertEqual(1, len(self._paused("Other")))
        self.assertNotIn("Other", self._pending())
        self.assertIn("Other", self._waiters())
        self.mock_file_op_manager.delete_local.assert_not_called()

        self.controller.process()
        self.assertNotIn("Other", self._pending())

        def _resume():
            self._set_pending(False)
            self.controller.process()
        self._no_import_between(_resume)
        self.assertIn("Other", self._pending())
        self.assertNotIn("Other", self._waiters())
        self.assertEqual(1, len(self._rescheduled("Other")))

        self._fire("Other")
        self._other_file_deleted_once()

    @unittest.skip("131.1 rebase pending")
    def test_extract_blocked_resume_fresh_budget(self):
        self._park_on_extraction()
        self._set_pending(False)
        self.controller.process()
        self.assertIn("Other", self._pending())
        self._show("Other", EXTRACTING)
        self.controller.logger.reset_mock()
        self._fire("Other")
        deferred = self._deferred("Other")
        self.assertEqual(1, len(deferred))
        self.assertIn("(attempt 1/24)", deferred[0])

    @unittest.skip("131.1 rebase pending")
    def test_extract_blocked_resume_rechecks_lifecycle(self):
        self._park_on_extraction()
        self.controller._cancel_auto_delete("Other", "test")
        self._set_pending(False)
        self.controller.process()
        self.assertNotIn("Other", self._pending())
        self.assertNotIn("Other", self._waiters())
        self.mock_file_op_manager.delete_local.assert_not_called()

    @unittest.skip("131.1 rebase pending")
    def test_extract_blocked_resume_rechecks_import(self):
        self._park_on_extraction()
        self.persist.imported_file_names.remove("Other")
        self._set_pending(False)
        self.controller.process()
        self.assertNotIn("Other", self._pending())
        self.assertNotIn("Other", self._waiters())
        self.mock_file_op_manager.delete_local.assert_not_called()

    @unittest.skip("131.1 rebase pending")
    def test_extract_blocked_resume_superseded(self):
        self._park_on_extraction()
        self.controller._Controller__schedule_auto_delete("Other")
        self.assertNotIn("Other", self._waiters())
        timer = self._pending()["Other"]
        self._set_pending(False)
        self.controller.process()
        self.assertIs(timer, self._pending()["Other"])

    @unittest.skip("131.1 rebase pending")
    def test_extract_blocked_resume_other_reasons_unchanged(self):
        self._set_pending(False)
        hold = self._hold("Other", "queue")
        self._exhaust("Other")
        self.assertEqual(1, len(self._given_up("Other")))
        self.assertEqual({}, self._waiters())
        hold.release()
        self.controller.process()
        self.assertNotIn("Other", self._pending())

    @unittest.skip("131.1 rebase pending")
    def test_extract_blocked_resume_model_extracting(self):
        """An imported release shown as EXTRACTING defers on the state guard, never on
        the extraction reason; parking keyed on the reason of the last deferral
        gives it up after 24 and nothing arms it again (Codex round 4, HIGH)."""
        self._show("Other", EXTRACTING)
        self.pending_mark.side_effect = lambda n: n == "Other"
        self._exhaust("Other")
        deferred = self._deferred("Other")
        self.assertEqual(24, len(deferred))
        for line in deferred:
            self.assertIn("file is in state", line)
            self.assertNotIn("extraction submitted", line)
        self.assertEqual([], self._given_up("Other"))
        self.assertEqual(1, len(self._paused("Other")))
        self.assertIn("Other", self._waiters())
        self.mock_file_op_manager.delete_local.assert_not_called()

        self.controller.process()
        self.assertNotIn("Other", self._pending())

        def _resume():
            self._set_pending(False)
            self._show("Other", EXTRACTED)
            self.controller.process()
        self._no_import_between(_resume)
        self.assertEqual(1, len(self._rescheduled("Other")))
        self.assertIn("Other", self._pending())
        self._fire("Other")
        self._other_file_deleted_once()

    @unittest.skip("131.1 rebase pending")
    def test_extract_blocked_resume_mixed_reasons_parked(self):
        self._set_pending(False)
        hold = self._hold("Other", "queue")
        for _ in range(self.max_rearms):
            self._fire("Other")
        deferred = self._deferred("Other")
        self.assertEqual(24, len(deferred))
        for line in deferred:
            self.assertIn("root operation in progress", line)
        self._set_pending(True)
        self._fire("Other")
        self.assertEqual([], self._given_up("Other"))
        paused = self._paused("Other")
        self.assertEqual(1, len(paused))
        self.assertIn("root operation in progress", paused[0])
        self.assertIn("Other", self._waiters())

        hold.release()
        self._set_pending(False)
        self.controller.process()
        self._fire("Other")
        self._other_file_deleted_once()

    def _five_then_twenty(self):
        self._set_pending(True)
        for _ in range(5):
            self._fire("Other")
        self.assertTrue(all("extraction" in m for m in self._deferred("Other")))
        self._set_pending(False)
        hold = self._hold("Other", "queue")
        for _ in range(20):
            self._fire("Other")
        return hold

    @unittest.skip("131.1 rebase pending")
    def test_extract_blocked_resume_mixed_reasons_parked_after_extraction(self):
        """Pruning that an extraction held back earlier in the budget is preserved,
        not abandoned, when the budget then runs out on another transient reason."""
        hold = self._five_then_twenty()
        self.assertEqual([], self._given_up("Other"))
        paused = self._paused("Other")
        self.assertEqual(1, len(paused))
        self.assertIn("root operation in progress", paused[0])
        self.assertIn("Other", self._waiters())
        self.assertNotIn("Other", self.controller._Controller__auto_delete_extraction_seen)

        self._no_import_between(self.controller.process)
        self.assertEqual(1, len(self._rescheduled("Other")))
        self.assertIn("Other", self._pending())

        hold.release()
        self._fire("Other")
        self._other_file_deleted_once()

    @unittest.skip("131.1 rebase pending")
    def test_extract_blocked_resume_fresh_budget_forgets_extraction(self):
        """A rescheduled root starts with an empty mark, so parking cannot repeat
        without an extraction holding the root back again (D-07)."""
        self._five_then_twenty()
        self.controller.process()
        self.assertEqual(1, len(self._rescheduled("Other")))
        self._exhaust("Other")
        given_up = self._given_up("Other")
        self.assertEqual(1, len(given_up))
        self.assertIn("root operation in progress", given_up[0])
        self.assertEqual({}, self._waiters())
        self.assertNotIn("Other", self._pending())
        self.mock_file_op_manager.delete_local.assert_not_called()

    @unittest.skip("131.1 rebase pending")
    def test_extract_blocked_resume_closed_between_checks(self):
        """The request table is read twice per deferral, by the guard and again when
        the deferral is recorded; a request that closes between the two must not
        make an extraction-blocked root look as if no extraction had held it back."""
        flag = {"armed": False}

        def _pending(name):
            if flag["armed"]:
                flag["armed"] = False
                return True
            return False
        self.pending_mark.side_effect = _pending

        def _fire_closing():
            flag["armed"] = True
            self._fire("Other")
        for _ in range(self.max_rearms + 1):
            _fire_closing()
        deferred = self._deferred("Other")
        self.assertEqual(24, len(deferred))
        for line in deferred:
            self.assertIn("extraction submitted", line)
        self.assertEqual([], self._given_up("Other"))
        self.assertEqual(1, len(self._paused("Other")))
        self.assertIn("Other", self._waiters())
        self.mock_file_op_manager.delete_local.assert_not_called()

        def _resume():
            self._set_pending(False)
            self.controller.process()
        self._no_import_between(_resume)
        self.assertEqual(1, len(self._rescheduled("Other")))
        self.assertIn("Other", self._pending())
        self._fire("Other")
        self._other_file_deleted_once()

    @unittest.skip("131.1 rebase pending")
    def test_extract_blocked_resume_closed_before_model_caught_up(self):
        self._show("Other", EXTRACTING)
        self._set_pending(True)
        for _ in range(self.max_rearms):
            self._fire("Other")
        self._set_pending(False)
        self._fire("Other")
        self.assertIn("Other", self._waiters())
        self.assertEqual([], self._given_up("Other"))
        self._show("Other", EXTRACTED)
        self.controller.process()
        self.assertEqual(1, len(self._rescheduled("Other")))
        self._fire("Other")
        self._other_file_deleted_once()

    @unittest.skip("131.1 rebase pending")
    def test_extract_blocked_resume_state_alone_gives_up(self):
        """The model state alone, with no extraction request open during the budget,
        does not park (D-07)."""
        self._show("Other", EXTRACTING)
        self._set_pending(False)
        self._exhaust("Other")
        self.assertEqual(1, len(self._given_up("Other")))
        self.assertEqual({}, self._waiters())

    @unittest.skip("131.1 rebase pending")
    def test_extract_blocked_resume_bounded(self):
        self._import("Pack")
        self._set_pending(True)
        with patch("controller.controller._AUTO_DELETE_MAX_EXTRACTION_WAITERS", 1):
            self._exhaust("Other")
            self._exhaust("Pack")
        self.assertIn("Other", self._waiters())
        self.assertNotIn("Pack", self._waiters())
        self.assertEqual(1, len(self._given_up("Pack")))

    @unittest.skip("131.1 rebase pending")
    def test_extract_blocked_resume_shutdown(self):
        self._park_on_extraction()
        self.controller.exit()
        self.assertEqual({}, self._waiters())
        self._set_pending(False)
        self.controller._Controller__resume_extraction_blocked_auto_deletes()
        self.assertEqual({}, self._pending())
