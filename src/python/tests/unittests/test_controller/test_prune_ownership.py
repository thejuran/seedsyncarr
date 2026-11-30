"""Ownership is claimed and saved before every transfer starts (PRUNE-01/02/05).

Problem: auto-delete decided from name and size alone. A file placed by hand
in the downloads folder with the same name and size as a seedbox item was
treated as SeedSyncarr's own transfer, so an import webhook for that item
made it prunable even though SeedSyncarr never transferred it.

Contract encoded here:
- Deletion needs SeedSyncarr's own ownership record. The record is created
  only by a queue command whose destination is empty on disk, inside the
  root reservation, and it is written to the state file before lftp is asked
  to transfer. If the state file cannot be written the transfer is refused,
  the claim is withdrawn and the user gets one generic sentence.
- Queuing into existing content (a hand-placed copy, a pre-upgrade partial)
  creates no record; re-queuing SeedSyncarr's own interrupted transfer keeps
  its record, also across a restart.
- A fresh claim clears the item's earlier import confirmations, so an import
  from before a re-grab cannot authorize pruning the new transfer.
- Delete Local retires the record; the downloaded list never creates one.
- Abandoned claims (incomplete record, empty destination) are voided at
  startup.
- The first start on a state file from before ownership existed logs the
  owner's upgrade notice once.

These tests drive a real Controller and a real WebhookManager through
Controller.process() on a temporary downloads folder, with lftp mocked.
"""

import os
import shutil
import tempfile
import time
import uuid
from unittest.mock import MagicMock

from controller import Controller
from controller.completion_gate import Verdict
from controller.controller_persist import ControllerPersist
from controller.webhook_manager import WebhookManager
from lftp import LftpError
from model import ModelFile
from tests.unittests.test_controller.base import BaseControllerTestCase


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
        self.wm = WebhookManager(self.mock_context)
        self.controller = Controller(
            context=self.mock_context,
            persist=self.persist,
            webhook_manager=self.wm,
            persist_callback=self.persist_callback,
        )
        self._make_controller_started()
        self.mock_lftp_manager.submitted_unobserved_file_names.return_value = []

    def tearDown(self):
        for timer in list(self.controller._Controller__pending_auto_deletes.values()):
            timer.cancel()
        self.controller._Controller__pending_auto_deletes.clear()
        super().tearDown()

    # --- helpers -------------------------------------------------------------

    def _own(self):
        return self.controller._Controller__ownership

    def _record(self, name):
        return self.persist.ownership_get(name)

    def _write(self, rel, data=b"x" * 10):
        path = os.path.join(self.tmp, *rel.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(data)
        return path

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

        self.persist_callback = _save
        self._rebuild_controller(self.persist)

    def _on_disk(self):
        if not os.path.exists(self.state_path):
            return None
        with open(self.state_path) as f:
            return ControllerPersist.from_str(f.read())


class TestOwnershipClaimAtQueue(BaseOwnershipScenarioTestCase):

    def _record_order(self, name):
        order = MagicMock()
        order.attach_mock(self.persist_callback, "persist")
        order.attach_mock(self.mock_lftp_manager.queue, "queue")
        seen = []
        self.mock_lftp_manager.queue.side_effect = \
            lambda *a, **k: seen.append(self.persist.ownership_get(name) is not None)
        return order, seen

    def test_auto_queue_dir_claims_and_saves_before_queue(self):
        self._remote_root("Pack", is_dir=True)
        order, seen = self._record_order("Pack")
        cb = self._queue("Pack", Controller.Command.Origin.AUTO)
        cb.on_success.assert_called_once()
        self.assertEqual(["persist", "queue"], [c[0] for c in order.mock_calls])
        self.mock_lftp_manager.queue.assert_called_once_with("Pack", True)
        self.assertEqual([True], seen)
        self.assertFalse(self._record("Pack")["complete"])

    def test_user_queue_file_claims_and_saves_before_queue(self):
        self._remote_root("a.mkv")
        order, seen = self._record_order("a.mkv")
        cb = self._queue("a.mkv")
        cb.on_success.assert_called_once()
        self.assertEqual(["persist", "queue"], [c[0] for c in order.mock_calls])
        self.assertEqual([True], seen)
        self.assertIsNotNone(self._record("a.mkv"))

    def test_hand_placed_file_gets_no_record(self):
        self._remote_root("a.mkv")
        self._write("a.mkv")
        cb = self._queue("a.mkv")
        cb.on_success.assert_called_once()
        self.mock_lftp_manager.queue.assert_called_once_with("a.mkv", False)
        self.assertIsNone(self._record("a.mkv"))
        self.assertFalse(self._own().has_record("a.mkv"))
        infos = [m for m in self._messages("info") if "will not be pruned automatically" in m]
        self.assertEqual(1, len(infos))

    def test_inflight_at_upgrade_partial_gets_no_record(self):
        self._remote_root("a.mkv")
        self._write("a.mkv.lftp")
        cb = self._queue("a.mkv", Controller.Command.Origin.AUTO)
        cb.on_success.assert_called_once()
        self.mock_lftp_manager.queue.assert_called_once_with("a.mkv", False)
        self.assertIsNone(self._record("a.mkv"))
        self.assertFalse(self._own().has_record("a.mkv"))

    def test_resume_keeps_record(self):
        self._remote_root("Pack", is_dir=True)
        self._queue("Pack", Controller.Command.Origin.AUTO)
        first_id = self._record("Pack")["id"]
        self._write("Pack/e1.mkv")
        self.persist_callback.reset_mock()
        cb = self._queue("Pack", Controller.Command.Origin.AUTO)
        cb.on_success.assert_called_once()
        self.assertEqual(first_id, self._record("Pack")["id"])
        self.persist_callback.assert_not_called()
        self.assertEqual(2, self.mock_lftp_manager.queue.call_count)

    def test_restart_from_saved_state_keeps_record(self):
        self._remote_root("Pack", is_dir=True)
        self._queue("Pack", Controller.Command.Origin.AUTO)
        first_id = self._record("Pack")["id"]
        self._write("Pack/e1.mkv")
        self._rebuild_controller(ControllerPersist.from_str(self.persist.to_str()))
        self._remote_root("Pack", is_dir=True)
        self.persist_callback.reset_mock()
        cb = self._queue("Pack", Controller.Command.Origin.AUTO)
        cb.on_success.assert_called_once()
        self.assertEqual(first_id, self._record("Pack")["id"])
        self.persist_callback.assert_not_called()

    def test_queue_failure_withdraws_fresh_claim(self):
        self._remote_root("a.mkv")
        self.mock_lftp_manager.queue.side_effect = LftpError("boom")
        cb = self._queue("a.mkv")
        self._assert_failed(cb, 500)
        self.assertIsNone(self._record("a.mkv"))
        self.assertEqual(2, self.persist_callback.call_count)

    def test_fresh_claim_time_recorded_per_item_in_order(self):
        self._remote_root("Pack", is_dir=True)
        self._remote_root("b.mkv")
        self._queue("Pack", Controller.Command.Origin.AUTO)
        self._queue("b.mkv")
        at = dict(self.controller._Controller__fresh_claim_at)
        self.assertEqual({"Pack", "b.mkv"}, set(at))
        self.assertLess(at["Pack"], at["b.mkv"])
        # A resumed queue adds nothing and changes nothing
        self._write("Pack/e1.mkv")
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
        self._write("Pack/e1.mkv")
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
        cb = self._queue(name)
        cb.on_success.assert_called_once()
        self.assertEqual(["save", "save", "queue"], self.save_order)
        self.mock_lftp_manager.queue.assert_called_once_with(name, False)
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
        # Restart from what the file holds, with working storage
        self.fail_saves = set()
        self.mock_lftp_manager.queue.side_effect = None
        self._rebuild_controller(self._on_disk())
        self.assertIsNone(self._record(name))
        self.assertIsNone(self._on_disk().ownership_get(name))
        # A copy placed by hand afterwards never becomes owned
        self._write(name)
        self.assertFalse(self._own().mark_complete(name, [name]))
        self.assertIsNone(self._record(name))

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
        self._write("Pack/e1.mkv")
        self._rebuild_controller(self._on_disk())
        self._remote_root(name, is_dir=True)
        cb = self._queue(name, Controller.Command.Origin.AUTO)
        cb.on_success.assert_called_once()
        self.assertEqual(first_id, self._record(name)["id"])
        self.assertEqual(first_id, self._on_disk().ownership_get(name)["id"])


class TestOwnershipStartupVoiding(BaseOwnershipScenarioTestCase):

    def _persist_with(self, name, record):
        persist = ControllerPersist(max_tracked_files=100)
        persist.ownership_put(name, record)
        return persist

    def test_abandoned_claim_voided_at_startup(self):
        persist = self._persist_with("a.mkv", _incomplete_record(False))
        self.persist_callback.reset_mock()
        self.controller.logger.reset_mock()
        self._rebuild_controller(persist)
        self.assertIsNone(self._record("a.mkv"))
        self.assertEqual(1, self.persist_callback.call_count)
        abandoned = [m for m in self._messages("info") if "abandoned" in m]
        self.assertEqual(1, len(abandoned))

    def test_abandoned_claim_with_partial_kept_at_startup(self):
        record = _incomplete_record(True)
        persist = self._persist_with("Pack", record)
        self._write("Pack/e1.mkv")
        self.persist_callback.reset_mock()
        self._rebuild_controller(persist)
        self.assertEqual(record["id"], self._record("Pack")["id"])
        self.persist_callback.assert_not_called()
        self.assertTrue(self._own().has_record("Pack"))

    def test_abandoned_claim_complete_record_kept_at_startup(self):
        record = _incomplete_record(False)
        record["complete"] = True
        persist = self._persist_with("a.mkv", record)
        self._rebuild_controller(persist)
        self.assertEqual(record["id"], self._record("a.mkv")["id"])
        self.assertTrue(self._own().is_complete("a.mkv"))


class TestOwnershipDeleteLocal(BaseOwnershipScenarioTestCase):

    def _downloaded(self, name, size=10):
        f = ModelFile(name, False)
        f.remote_size = size
        f.local_size = size
        f.state = ModelFile.State.DOWNLOADED
        return self._put_model_file(f)

    def test_delete_local_retire_owned_record(self):
        name = "a.mkv"
        self._remote_root(name)
        self._queue(name)
        self.assertIsNotNone(self._record(name))
        self._write(name)
        self.assertTrue(self._own().mark_complete(name, [name]))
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


class TestPruningUpgradeNotice(BaseOwnershipScenarioTestCase):

    def _notices(self):
        return [m for m in self._messages("warning") if m == D09_NOTICE]

    def test_upgrade_notice_logged_once_on_legacy_state(self):
        persist = ControllerPersist.from_str(LEGACY_JSON)
        self.assertTrue(persist.legacy_upgrade)
        self.persist_callback.reset_mock()
        self.controller.logger.reset_mock()
        self._rebuild_controller(persist)
        self.assertEqual(1, len(self._notices()))
        self.assertFalse(persist.legacy_upgrade)
        self.assertEqual(1, self.persist_callback.call_count)

    def test_upgrade_notice_not_repeated_after_restart(self):
        persist = ControllerPersist.from_str(LEGACY_JSON)
        self._rebuild_controller(persist)
        self.assertEqual(1, len(self._notices()))
        self.controller.logger.reset_mock()
        self._rebuild_controller(ControllerPersist.from_str(persist.to_str()))
        self.assertEqual([], self._notices())

    def test_upgrade_notice_not_logged_on_fresh_install(self):
        self.persist_callback.reset_mock()
        self.controller.logger.reset_mock()
        self._rebuild_controller(ControllerPersist())
        self.assertEqual([], self._notices())
        self.persist_callback.assert_not_called()
        self.assertIsNotNone(self._own())

    def test_upgrade_notice_logged_when_marker_save_fails(self):
        persist = ControllerPersist.from_str(LEGACY_JSON)
        self.persist_callback.side_effect = RuntimeError("disk full")
        self.controller.logger.reset_mock()
        self._rebuild_controller(persist)
        self.assertEqual(1, len(self._notices()))
        failures = [m for m in self._messages("warning") if m.startswith("Saving the pruning-upgrade marker failed")]
        self.assertEqual(1, len(failures))
        self.assertNotIn("disk full", failures[0])
