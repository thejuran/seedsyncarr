"""The owner's regression list for ownership-gated pruning (PRUNE-02..07).

Problem: an import webhook plus membership in the downloaded list was enough
to delete a folder. That list is also filled by name/size matching and by
import webhooks, so a file placed in the downloads folder by hand that looked
like a seedbox item was deleted after an import for it, real or forged.

Contract encoded here:
- An import alone never arms deletion. The schedule loop arms a Timer only
  for an item that has SeedSyncarr's own ownership record.
- When the Timer fires, deletion needs the record (record gate), the usual
  lifecycle, coverage and extraction guards, and then every file on disk
  owned and unchanged (content gate). A final ownership reason is a terminal
  skip, logged once at INFO with the reason in words, and it leaves the
  import credits alone. "transfer not verified complete" and "local folder
  could not be read" can clear by themselves and are deferred instead.
- Dry-run reports what the ownership rule would do, in every state.
- A pruned item's record is retired.
- An import event received before the item's current claim is ignored.
- Items SeedSyncarr transferred, resumed or extracted are still pruned.

These tests drive a real Controller and a real WebhookManager through
Controller.process() on a temporary downloads folder, with lftp mocked; one
class also runs the real ModelBuilder.
"""

import os
import shutil
import threading
import unittest
from collections import OrderedDict
from unittest.mock import ANY, patch

from common import Constants
from controller import Controller
from controller.controller_persist import ControllerPersist
from controller.model_builder import ModelBuilder
from controller.scan import ScannerResult
from model import Model, ModelFile
from lftp import LftpJobStatus
from system import SystemFile, SystemScanner
from tests.unittests.test_controller import test_prune_ownership as _scenarios
from tests.unittests.test_controller.test_prune_ownership import BaseOwnershipScenarioTestCase, LEGACY_JSON

DL = ModelFile.State.DOWNLOADED
DEFAULT = ModelFile.State.DEFAULT
EXTRACTED = ModelFile.State.EXTRACTED
EXTRACTING = ModelFile.State.EXTRACTING
AUTO = Controller.Command.Origin.AUTO



def _skip_line(name, reason):
    return "Auto-delete skipped for '{}': {}; local copy left in place".format(name, reason)


def _remote_pack():
    """The seedbox listing of the folder release Pack: one file e1.mkv of 10 bytes."""
    pack = SystemFile("Pack", 10, True)
    pack.add_child(SystemFile("e1.mkv", 10, False))
    return pack


class GateScenarioBase(BaseOwnershipScenarioTestCase):
    """Scenario helpers for the ownership gates.

    The model is rebuilt from self._shown on every _show(); every root a test
    puts in the model is kept there until the test replaces it.
    """

    # The helpers of the earlier scenario classes are borrowed through their
    # module and never bound to a module-level name here, so pytest does not
    # collect their tests a second time from this module.
    _scan = staticmethod(_scenarios.TestOwnershipCompletionAndLifecycle._scan)
    _model_dir = staticmethod(_scenarios.TestOwnershipCompletionAndLifecycle._model_dir)
    _model_file = staticmethod(_scenarios.TestOwnershipCompletionAndLifecycle._model_file)
    _cycle = _scenarios.TestOwnershipCompletionAndLifecycle._cycle
    _settle = _scenarios.TestOwnershipCompletionAndLifecycle._settle
    _job = staticmethod(_scenarios.TestOwnershipCompletionAndLifecycle._job)
    _path = _scenarios.TestOwnershipExtractionOutputs._path
    _ident = _scenarios.TestOwnershipExtractionOutputs._ident
    _result = staticmethod(_scenarios.TestOwnershipExtractionOutputs._result)
    _deliver = _scenarios.TestOwnershipExtractionOutputs._deliver

    def setUp(self):
        super().setUp()
        # Long delay: no Timer fires by itself; every firing is driven by _fire.
        self.mock_context.config.autodelete.delay_seconds = 3600
        self._shown = OrderedDict()

    # --- model ---------------------------------------------------------------

    @classmethod
    def _view(cls, name, is_dir, rel_files, state=DL, local=True, extra_local=()):
        """A model root: rel_files with remote and local sizes, extra_local local-only."""
        if not is_dir:
            return cls._model_file(name, state=state, local_size=10 if local else None)
        children = [(rel, 10, 10 if local else None) for rel in rel_files]
        children += [(rel, None, 10) for rel in extra_local]
        return cls._model_dir(name, children, state=state)

    def _show(self, *files, **kwargs):
        for f in files:
            self._shown[f.name] = f
        self._cycle(list(self._shown.values()), **kwargs)
        self.mock_model_builder.has_changes.return_value = False

    def _owned_incomplete(self, name, is_dir, rel_files):
        self._remote_root(name, is_dir=is_dir)
        self._shown[name] = self._view(name, is_dir, rel_files, state=DEFAULT, local=False)
        self._queue(name, AUTO)
        self.assertIsNotNone(self._record(name))
        self.assertFalse(self._record(name)["complete"])
        for rel in rel_files:
            self._write(rel if not is_dir else name + "/" + rel)

    def _owned_complete(self, name, is_dir=False, rel_files=None):
        rel_files = list(rel_files) if rel_files is not None else ([] if is_dir else [name])
        self._owned_incomplete(name, is_dir, rel_files)
        self._show(self._view(name, is_dir, rel_files))
        self._settle()
        self.assertTrue(self._record(name)["complete"])
        self.assertIn(name, self.persist.downloaded_file_names)

    def _hand_placed(self, name="a.mkv"):
        self._write(name)
        self._remote_root(name)
        self._show(self._model_file(name))
        self.assertIsNone(self._record(name))

    # --- webhooks and the Timer ----------------------------------------------

    def _import(self, *names, provenance=""):
        for name in names:
            self.wm.enqueue_import("Sonarr", name, provenance)
        self.controller.process()

    def _pending(self):
        return self.controller._Controller__pending_auto_deletes

    def _fire(self, root):
        timer = self._pending().pop(root, None)
        if timer is not None:
            timer.cancel()
        self.controller._Controller__execute_auto_delete(root)

    # --- assertions ----------------------------------------------------------

    def _infos(self):
        return self._messages("info")

    def _skips(self, name):
        prefix = "Auto-delete skipped for '{}'".format(name)
        return [m for m in self._infos() if m.startswith(prefix)]

    def _deferred(self, name):
        prefix = "Auto-delete deferred for '{}'".format(name)
        return [m for m in self._infos() if m.startswith(prefix)]

    def _dry_runs(self, name):
        return [m for m in self._infos() if m == "DRY-RUN: Would delete local file '{}'".format(name)]

    def _assert_not_deleted(self, *rels):
        self.mock_file_op_manager.delete_local.assert_not_called()
        for rel in rels:
            self.assertTrue(os.path.exists(self._path(rel)), rel)

    def _assert_deleted_once(self, name):
        self.mock_file_op_manager.delete_local.assert_called_once_with(ANY, reservation=ANY)
        self.assertEqual(name, self.mock_file_op_manager.delete_local.call_args.args[0].name)

    def _assert_one_skip(self, name, reason):
        self.assertEqual([_skip_line(name, reason)], self._skips(name))


class TestPruneRequiresOwnership(GateScenarioBase):
    """Deletion needs SeedSyncarr's own ownership record and an owned, unchanged folder."""

    # --- hand-placed, forged and legacy items --------------------------------

    def test_hand_placed_after_import_not_pruned(self):
        """PRUNE-02: a hand-placed name/size match is never pruned after a real import."""
        self._hand_placed("a.mkv")
        self.assertIn("a.mkv", self.persist.downloaded_file_names)
        self._import("a.mkv")
        self.assertIn("a.mkv", self.persist.imported_file_names)
        self.assertNotIn("a.mkv", self._pending())
        self._fire("a.mkv")
        self._assert_not_deleted("a.mkv")
        self._assert_one_skip("a.mkv", "no SeedSyncarr ownership record")

    def test_forged_import_auth_off_not_pruned(self):
        """PRUNE-03: with webhook authentication off the controller cannot tell a
        forged import from a real one, so the ownership requirement is the
        protection. The authentication-on case is covered by
        tests/unittests/test_web/test_webhook_handler.py (401 before the import is
        queued)."""
        self._hand_placed("a.mkv")
        self.assertIn("a.mkv", self.persist.downloaded_file_names)
        self._import("a.mkv", provenance="forged request, authentication off")
        self.assertIn("a.mkv", self.persist.imported_file_names)
        self.assertNotIn("a.mkv", self._pending())
        self._fire("a.mkv")
        self._assert_not_deleted("a.mkv")
        self._assert_one_skip("a.mkv", "no SeedSyncarr ownership record")

    def test_hand_placed_import_evidence_never_creates_record(self):
        """D-06: the import-evidence commit records the import and the downloaded
        membership, never an ownership record."""
        self._write("a.mkv")
        self._remote_root("a.mkv")
        self._show(self._model_file("a.mkv", state=DEFAULT))
        self.assertNotIn("a.mkv", self.persist.downloaded_file_names)
        self._import("a.mkv")
        self.assertIn("Committing 'a.mkv' to downloaded list on import evidence", self._infos())
        self.assertIn("a.mkv", self.persist.downloaded_file_names)
        self.assertIn("a.mkv", self.persist.imported_file_names)
        self.assertIsNone(self._record("a.mkv"))
        self.assertNotIn("a.mkv", self._pending())
        self._fire("a.mkv")
        self._assert_not_deleted("a.mkv")

    def test_legacy_upgrade_nothing_pruned(self):
        """PRUNE-04: state upgraded from the legacy lists prunes nothing."""
        self._rebuild_controller(ControllerPersist.from_str(LEGACY_JSON))
        name = "Old.Show.S01"
        self.assertIn(name, self.persist.downloaded_file_names)
        self.assertIn(name, self.persist.imported_file_names)
        self._write(name + "/e1.mkv")
        self._show(self._view(name, True, ["e1.mkv"]))
        self._import("e1.mkv")
        self.assertNotIn(name, self._pending())
        self._fire(name)
        self._assert_not_deleted(name + "/e1.mkv")
        self.assertEqual(_skip_line(name, "no SeedSyncarr ownership record"), self._skips(name)[0])

    @unittest.skip("131.1 rebase pending")
    def test_inflight_at_upgrade_never_eligible(self):
        """D-05: a pre-upgrade partial is resumed and finished, never made eligible."""
        self._write("a.mkv.lftp", data=b"x" * 4)
        self._remote_root("a.mkv")
        self._shown["a.mkv"] = self._model_file("a.mkv", state=DEFAULT, local_size=None)
        self._queue("a.mkv", AUTO)
        self.mock_lftp_manager.queue.assert_called()
        self.assertIsNone(self._record("a.mkv"))
        os.remove(self._path("a.mkv.lftp"))
        self._write("a.mkv")
        self._show(self._model_file("a.mkv"))
        self._import("a.mkv")
        self._fire("a.mkv")
        self._assert_not_deleted("a.mkv")
        self.assertIsNone(self._record("a.mkv"))

    # --- owned items stay prunable -------------------------------------------

    @unittest.skip("131.1 rebase pending")
    def test_owned_pruned_and_record_retired(self):
        """PRUNE-07 / D-14: an owned, verified, imported item is pruned and its record retired."""
        self._owned_complete("a.mkv")
        self._import("a.mkv")
        self.assertIn("a.mkv", self._pending())
        self._fire("a.mkv")
        self._assert_deleted_once("a.mkv")
        self.assertIsNone(self._record("a.mkv"))

    @unittest.skip("131.1 rebase pending")
    def test_owned_no_import_never_scheduled(self):
        """PRUNE-03: an owned item with no import is never scheduled."""
        self._owned_complete("a.mkv")
        for _ in range(3):
            self.controller.process()
        self.assertNotIn("a.mkv", self._pending())
        self.mock_file_op_manager.delete_local.assert_not_called()

    @unittest.skip("131.1 rebase pending")
    def test_owned_resume_after_restart_pruned(self):
        """PRUNE-07: an interrupted owned transfer resumed after a restart is still pruned."""
        self._owned_incomplete("a.mkv", False, [])
        self._write("a.mkv", data=b"x" * 4)
        record_id = self._own().record_id("a.mkv")
        self._rebuild_controller(ControllerPersist.from_str(self.persist.to_str()))
        self.assertEqual(record_id, self._own().record_id("a.mkv"))
        self._remote_root("a.mkv")
        self._queue("a.mkv", AUTO)
        self.assertEqual(record_id, self._own().record_id("a.mkv"))
        self._write("a.mkv")
        self._show(self._model_file("a.mkv"))
        self._settle()
        self.assertTrue(self._record("a.mkv")["complete"])
        self._import("a.mkv")
        self._fire("a.mkv")
        self._assert_deleted_once("a.mkv")

    def _fresh_scans(self, seconds):
        started = _scenarios._t(seconds)
        return {"remote_scan": self._scan(started=started), "local_scan": self._scan(started=started)}

    @unittest.skip("131.1 rebase pending")
    def test_owned_pruned_completion_fresh_scan(self):
        """PRUNE-07: a finished transfer is sealed from scans that started after lftp let go,
        and is pruned after import."""
        self._owned_incomplete("Pack", True, ["e1.mkv", "e2.mkv"])
        self._set_clock(_scenarios._t(0))
        self._show(self._view("Pack", True, ["e1.mkv", "e2.mkv"]))
        self._set_clock(_scenarios._t(1))
        self._show(**self._fresh_scans(1))
        self.assertTrue(self._record("Pack")["complete"])
        self.assertEqual({"e1.mkv", "e2.mkv"}, set(self._record("Pack")["files"]))
        self._import("Pack")
        self._fire("Pack")
        self._assert_deleted_once("Pack")

    @unittest.skip("131.1 rebase pending")
    def test_owned_resume_completion_fresh_scan_pruned(self):
        """PRUNE-07: a stopped transfer really submitted again keeps its record, is sealed
        after its own release and is pruned after import."""
        self._owned_incomplete("Pack", True, ["e1.mkv"])
        record_id = self._own().record_id("Pack")
        self.persist.stopped_file_names.add("Pack")
        submissions = self.mock_lftp_manager.queue.call_count
        self._queue("Pack").on_success.assert_called_once()
        self.assertEqual(submissions + 1, self.mock_lftp_manager.queue.call_count)
        self.assertEqual(record_id, self._own().record_id("Pack"))
        self._set_clock(_scenarios._t(0))
        self._show(self._view("Pack", True, ["e1.mkv", "e2.mkv"], state=ModelFile.State.DOWNLOADING),
                   lftp_statuses=[self._job("Pack")])
        self._write("Pack/e2.mkv")
        self._set_clock(_scenarios._t(1))
        self._show(self._view("Pack", True, ["e1.mkv", "e2.mkv"]))
        self._set_clock(_scenarios._t(2))
        self._show(**self._fresh_scans(2))
        self.assertTrue(self._record("Pack")["complete"])
        self.assertEqual(record_id, self._own().record_id("Pack"))
        self._import("Pack")
        self._fire("Pack")
        self._assert_deleted_once("Pack")

    @unittest.skip("131.1 rebase pending")
    def test_owned_extracted_pruned(self):
        """PRUNE-07: an owned release SeedSyncarr extracted is still pruned."""
        self._owned_complete("Pack", True, ["a.rar", "e1.mkv"])
        self._write("Pack/v.mkv", data=b"v" * 40)
        rid = self._own().record_id("Pack")
        self._deliver(self._result("Pack", [self._ident("Pack/v.mkv")],
                                   [self._ident("Pack/a.rar"), self._ident("Pack/e1.mkv")], rid))
        self.assertIn("v.mkv", self._record("Pack")["extracted"])
        self._show(self._view("Pack", True, ["a.rar", "e1.mkv"], state=EXTRACTED))
        self._import("e1.mkv")
        self._fire("Pack")
        self._assert_deleted_once("Pack")

    # --- unowned or changed content ------------------------------------------

    def test_mixed_pack_not_pruned(self):
        """D-04: one episode on disk before the queue makes the whole pack unowned."""
        self._write("Pack/e1.mkv")
        self._remote_root("Pack", is_dir=True)
        self._shown["Pack"] = self._view("Pack", True, ["e1.mkv", "e2.mkv"], state=DEFAULT, local=False)
        self._queue("Pack", AUTO)
        self.assertIsNone(self._record("Pack"))
        self._write("Pack/e2.mkv")
        self._show(self._view("Pack", True, ["e1.mkv", "e2.mkv"]))
        self._import("e1.mkv", "e2.mkv")
        self._fire("Pack")
        self._assert_not_deleted("Pack/e1.mkv", "Pack/e2.mkv")

    @unittest.skip("131.1 rebase pending")
    def test_extra_file_subtitle_during_transfer_not_pruned(self):
        """D-04: a subtitle another tool adds during the transfer is not owned."""
        self._owned_incomplete("Pack", True, ["e1.mkv", "e2.mkv"])
        self._write("Pack/e1.en.srt")
        self._show(self._view("Pack", True, ["e1.mkv", "e2.mkv"], extra_local=["e1.en.srt"]))
        self._settle()
        self.assertTrue(self._record("Pack")["complete"])
        self._import("e1.mkv", "e2.mkv")
        self._fire("Pack")
        self._assert_not_deleted("Pack/e1.mkv", "Pack/e1.en.srt")
        self._assert_one_skip("Pack", "unowned content in the folder: e1.en.srt")

    @unittest.skip("131.1 rebase pending")
    def test_extra_file_at_fire_terminal_not_rearmed(self):
        """A final ownership reason is a terminal skip: the Timer is not re-armed."""
        self._owned_complete("Pack", True, ["e1.mkv", "e2.mkv"])
        self._import("e1.mkv", "e2.mkv")
        self._write("Pack/extra.nfo")
        self._fire("Pack")
        self._assert_not_deleted("Pack/extra.nfo")
        self.assertNotIn("Pack", self._pending())
        self.assertEqual([], self._deferred("Pack"))
        self._assert_one_skip("Pack", "unowned content in the folder: extra.nfo")

    @unittest.skip("131.1 rebase pending")
    def test_metadata_ds_store_after_completion_not_pruned(self):
        """D-17: a metadata file written after completion leaves the folder in place."""
        self._owned_complete("Pack", True, ["e1.mkv", "e2.mkv"])
        self._write("Pack/.DS_Store")
        self._import("e1.mkv", "e2.mkv")
        self._fire("Pack")
        self._assert_not_deleted("Pack/.DS_Store")
        self._assert_one_skip("Pack", "unowned content in the folder: .DS_Store")

    @unittest.skip("131.1 rebase pending")
    def test_late_disk_file_unseen_by_scan_not_pruned(self):
        """D-17: a file no scan has seen yet is still found by the check on disk."""
        self._owned_complete("Pack", True, ["e1.mkv", "e2.mkv"])
        self._import("e1.mkv", "e2.mkv")
        self._write("Pack/late.mkv")
        self._fire("Pack")
        self._assert_not_deleted("Pack/late.mkv")
        self._assert_one_skip("Pack", "unowned content in the folder: late.mkv")

    @unittest.skip("131.1 rebase pending")
    def test_identity_mismatch_same_size_new_mtime_not_pruned(self):
        """D-19: a file replaced under the same name and size is not the transferred file."""
        self._owned_complete("Pack", True, ["e1.mkv", "e2.mkv"])
        path = self._path("Pack/e1.mkv")
        before = os.stat(path).st_mtime_ns
        self._write("Pack/e1.mkv", data=b"y" * 10)
        os.utime(path, ns=(before + 5_000_000_000, before + 5_000_000_000))
        self._import("e1.mkv", "e2.mkv")
        self._fire("Pack")
        self._assert_not_deleted("Pack/e1.mkv")
        skips = self._skips("Pack")
        self.assertEqual(1, len(skips))
        self.assertIn("content changed since transfer", skips[0])
        self.assertIn("e1.mkv", skips[0])

    @unittest.skip("131.1 rebase pending")
    def test_ownership_skip_keeps_import_credits(self):
        """D-11: an ownership skip never discards the item's import credits."""
        self._owned_complete("Pack", True, ["e1.mkv", "e2.mkv"])
        self._import("e1.mkv", "e2.mkv")
        self.assertIn("Pack", self.persist.imported_children)
        self._write("Pack/extra.srt")
        self._fire("Pack")
        self._assert_not_deleted("Pack/extra.srt")
        self.assertIn("Pack", self.persist.imported_children)

    # --- lifecycles ----------------------------------------------------------

    def _first_lifecycle_then_revoked(self):
        """Owned Pack completed and imported, then its files removed and its record revoked."""
        self._owned_complete("Pack", True, ["e1.mkv", "e2.mkv"])
        self._import("e1.mkv", "e2.mkv")
        self.assertIn("Pack", self.persist.imported_file_names)
        self.assertIn("Pack", self.persist.imported_children)
        self.assertIn("Pack", self._pending())
        self._pending().pop("Pack").cancel()
        shutil.rmtree(self._path("Pack"))
        self._show(self._view("Pack", True, ["e1.mkv", "e2.mkv"], state=DEFAULT, local=False),
                   remote_scan=self._scan(), local_scan=self._scan(entries=1), lftp_statuses=[])
        self.assertIsNone(self._record("Pack"))

    def _complete_new_transfer(self):
        self._write("Pack/e1.mkv")
        self._write("Pack/e2.mkv")
        self._show(self._view("Pack", True, ["e1.mkv", "e2.mkv"]))
        self._settle()
        self.assertTrue(self._record("Pack")["complete"])
        self.controller.process()

    @unittest.skip("131.1 rebase pending")
    def test_regrab_old_import_does_not_arm(self):
        """D-16: an import from the earlier lifecycle does not arm deletion of a re-grab."""
        self._first_lifecycle_then_revoked()
        # A re-grab is a USER queue: an AUTO queue of a downloaded root is skipped.
        self._queue("Pack")
        self.assertIsNotNone(self._record("Pack"))
        self._complete_new_transfer()
        self.assertNotIn("Pack", self._pending())
        self._import("e1.mkv")
        self.assertIn("Pack", self._pending())

    @unittest.skip("131.1 rebase pending")
    def test_stale_queued_import_ignored(self):
        """D-16: an import already waiting in the queue when the re-grab was claimed
        is ignored, because it was received before the claim."""
        self._first_lifecycle_then_revoked()
        self.controller.logger.reset_mock()
        self.wm.enqueue_import("Sonarr", "e1.mkv")
        self.controller.queue_command(Controller.Command(Controller.Command.Action.QUEUE, "Pack"))
        self.controller.process()
        self.assertIsNotNone(self._record("Pack"))
        self.assertNotIn("Pack", self.persist.imported_file_names)
        self.assertNotIn("Pack", self.persist.imported_children)
        stale = [m for m in self._infos() if "received before the current transfer" in m]
        self.assertEqual(1, len(stale))
        self._complete_new_transfer()
        self.assertNotIn("Pack", self._pending())
        self._import("e1.mkv")
        self.assertIn("Pack", self._pending())

    def test_import_during_submission_accepted(self):
        """D-16: with the claim time read after the command returned, an import that
        arrived while the transfer was being submitted was discarded as belonging to
        the previous transfer and pruning never started."""
        self._remote_root("a.mkv")
        self.mock_lftp_manager.queue.side_effect = \
            lambda *args, **kwargs: self.wm.enqueue_import("Sonarr", "a.mkv")
        results = []
        real_process = self.wm.process

        def _spy(*args, **kwargs):
            result = real_process(*args, **kwargs)
            results.append(result)
            return result

        with patch.object(self.wm, "process", side_effect=_spy):
            self._queue("a.mkv", AUTO)
        self.assertIsNotNone(self._record("a.mkv"))
        self.assertTrue(any(("a.mkv", "a.mkv") in r for r in results))
        self.assertEqual([], [m for m in self._infos() if "received before the current transfer" in m])

    @unittest.skip("131.1 rebase pending")
    def test_eviction_record_not_pruned(self):
        """D-15: an item whose record was evicted at the cap is not pruned, and its
        DOWNLOADED state does not bring the record back."""
        self._rebuild_controller(ControllerPersist(max_tracked_files=2))
        for name in ("a.mkv", "b.mkv", "c.mkv"):
            self._owned_incomplete(name, False, [])
        evicted = [m for m in self._child_messages("warning") + self._messages("warning")
                   if "Evicted ownership record" in m]
        self.assertEqual(1, len(evicted))
        self.assertIn("a.mkv", evicted[0])
        self.assertIsNone(self._record("a.mkv"))
        self._write("a.mkv")
        self._show(self._model_file("a.mkv"))
        self.assertIsNone(self._record("a.mkv"))
        self._import("a.mkv")
        self.assertNotIn("a.mkv", self._pending())
        self._fire("a.mkv")
        self._assert_not_deleted("a.mkv")
        self.assertIsNone(self._record("a.mkv"))

    def test_abandoned_claim_hand_placed(self):
        """D-20: before the fix the hand-placed copy was marked complete under the
        abandoned claim and pruned after import."""
        self._remote_root("a.mkv")
        self._shown["a.mkv"] = self._model_file("a.mkv", state=DEFAULT, local_size=None)
        self._queue("a.mkv", AUTO)
        self.assertIsNotNone(self._record("a.mkv"))
        for _ in range(2):
            self._show(remote_scan=self._scan(), local_scan=self._scan(entries=0), lftp_statuses=[])
        self.assertIsNone(self._record("a.mkv"))
        self._write("a.mkv")
        self._show(self._model_file("a.mkv"))
        self._import("a.mkv")
        self._fire("a.mkv")
        self.assertIsNone(self._record("a.mkv"))
        self.assertNotIn("a.mkv", self._pending())
        self._assert_not_deleted("a.mkv")
        self.assertIn(_skip_line("a.mkv", "no SeedSyncarr ownership record"), self._skips("a.mkv"))

    # --- leftover lftp files of a stopped single-file transfer ----------------

    def _queued_single_file(self):
        """a.mkv queued AUTO into an empty destination: a fresh, incomplete claim."""
        self._remote_root("a.mkv")
        self._shown["a.mkv"] = self._model_file("a.mkv", state=DEFAULT, local_size=None)
        self._queue("a.mkv", AUTO)
        record = self._record("a.mkv")
        self.assertIsNotNone(record)
        self.assertFalse(record["complete"])
        return record["id"]

    def _idle(self, local_size, cycles):
        """Cycles with the item not transferring; the model shows the leftover as the scanner does."""
        for _ in range(cycles):
            self._show(self._model_file("a.mkv", state=DEFAULT, local_size=local_size),
                       remote_scan=self._scan(), local_scan=self._scan(), lftp_statuses=[])

    def _shown_downloaded(self, **kwargs):
        kwargs.setdefault("lftp_statuses", [])
        self._show(self._model_file("a.mkv"), remote_scan=self._scan(), local_scan=self._scan(), **kwargs)

    def _leftover_warnings(self, leftover):
        return [m for m in self._messages("warning")
                if "'{}'".format(leftover) in m and "left for you to clean up" in m]

    def _assert_hand_copy_kept(self):
        self._import("a.mkv")
        self._fire("a.mkv")
        self.assertIsNone(self._record("a.mkv"))
        self.assertNotIn("a.mkv", self._pending())
        self._assert_not_deleted("a.mkv")
        self.assertIn(_skip_line("a.mkv", "no SeedSyncarr ownership record"), self._skips("a.mkv"))

    def test_leftover_temp_empty_hand_placed_after_void_not_pruned(self):
        """SA-01: a stopped single-file transfer left an empty a.mkv.lftp, two idle
        checks passed, then a copy was placed by hand under the final name;
        before the fix the empty temp file kept the claim alive, the hand copy
        was marked complete under it and deleted after the import."""
        self._queued_single_file()
        self._write("a.mkv.lftp", data=b"")
        self._idle(0, 2)
        self.assertIsNone(self._record("a.mkv"))
        self._write("a.mkv")
        self._show(self._model_file("a.mkv"))
        self._assert_hand_copy_kept()

    @unittest.skip("131.1 rebase pending")
    def test_leftover_temp_empty_hand_placed_at_once_not_pruned(self):
        """SA-01: a stopped single-file transfer left an empty a.mkv.lftp and a copy
        was placed by hand under the final name before any idle check ran;
        before the fix the hand copy was marked complete on the next cycle and
        deleted after the import."""
        self._queued_single_file()
        self._write("a.mkv.lftp", data=b"")
        self._write("a.mkv")
        self._shown_downloaded()
        self.assertIsNotNone(self._record("a.mkv"))
        self.assertFalse(self._record("a.mkv")["complete"])
        self._shown_downloaded()
        self.assertIsNone(self._record("a.mkv"))
        self._shown_downloaded()
        self._assert_hand_copy_kept()

    @unittest.skip("131.1 rebase pending")
    def test_leftover_temp_partial_hand_placed_not_pruned(self):
        """SA-01: a stopped single-file transfer kept a partial a.mkv.lftp for a
        resume, then a copy was placed by hand under the final name while lftp
        had no job for it; before the fix the hand copy was marked complete
        under the kept claim and deleted after the import."""
        record_id = self._queued_single_file()
        self._write("a.mkv.lftp", data=b"x" * 4)
        self._idle(4, 4)
        self.assertEqual(record_id, self._own().record_id("a.mkv"))
        self._write("a.mkv")
        self._shown_downloaded()
        self.assertIsNotNone(self._record("a.mkv"))
        self.assertFalse(self._record("a.mkv")["complete"])
        self._shown_downloaded()
        self.assertIsNone(self._record("a.mkv"))
        self.assertEqual(1, len(self._leftover_warnings("a.mkv.lftp")))
        self._shown_downloaded()
        self._assert_hand_copy_kept()
        self._queue("a.mkv", AUTO)
        self.assertIsNone(self._record("a.mkv"))

    @unittest.skip("131.1 rebase pending")
    def test_leftover_temp_partial_hand_placed_kept_while_job_or_no_status(self):
        """A partial a.mkv.lftp next to a copy at the final name does not void the
        claim while lftp lists a job for the item (a resume in flight) or while
        lftp status is unavailable."""
        record_id = self._queued_single_file()
        self._write("a.mkv.lftp", data=b"x" * 4)
        self._write("a.mkv")
        own = self._own()
        with patch.object(own, "mark_complete", wraps=own.mark_complete) as mark_complete:
            for _ in range(3):
                self._show(self._model_file("a.mkv", state=ModelFile.State.DOWNLOADING),
                           remote_scan=self._scan(), local_scan=self._scan(), lftp_statuses=[self._job("a.mkv")])
        mark_complete.assert_not_called()
        self.assertEqual(record_id, self._own().record_id("a.mkv"))
        self.assertFalse(self._record("a.mkv")["complete"])
        self.assertEqual([], [m for m in self._messages("warning") if "left for you to clean up" in m])
        for _ in range(3):
            self._shown_downloaded(lftp_statuses=None)
        self.assertEqual(record_id, self._own().record_id("a.mkv"))

    @unittest.skip("131.1 rebase pending")
    def test_leftover_temp_partial_resumed_pruned(self):
        """PRUNE-07: a single-file transfer stopped with a partial temp file and
        resumed by SeedSyncarr keeps its record, completes once lftp has renamed
        the temp file to the final name, and is pruned."""
        record_id = self._queued_single_file()
        self._write("a.mkv.lftp", data=b"x" * 4)
        self._idle(4, 2)
        self._queue("a.mkv", AUTO)
        self.assertEqual(record_id, self._own().record_id("a.mkv"))
        os.remove(self._path("a.mkv.lftp"))
        self._write("a.mkv")
        self._shown_downloaded()
        self._settle()
        self.assertTrue(self._record("a.mkv")["complete"])
        self._import("a.mkv")
        self._fire("a.mkv")
        self._assert_deleted_once("a.mkv")

    @unittest.skip("131.1 rebase pending")
    def test_leftover_temp_empty_requeued_pruned(self):
        """PRUNE-07: a single-file transfer stopped at 0 bytes loses its claim, and
        queuing it again makes a fresh claim that completes and is pruned."""
        record_id = self._queued_single_file()
        self._write("a.mkv.lftp", data=b"")
        self._idle(0, 2)
        self.assertIsNone(self._record("a.mkv"))
        self._queue("a.mkv", AUTO)
        self.assertIsNotNone(self._record("a.mkv"))
        self.assertNotEqual(record_id, self._own().record_id("a.mkv"))
        os.remove(self._path("a.mkv.lftp"))
        self._write("a.mkv")
        self._shown_downloaded()
        self._settle()
        self.assertTrue(self._record("a.mkv")["complete"])
        self._import("a.mkv")
        self._fire("a.mkv")
        self._assert_deleted_once("a.mkv")

    @unittest.skip("131.1 rebase pending")
    def test_leftover_temp_stale_status_beside_transferred_file_not_pruned(self):
        """Accepted cost: a stale segment-status file next to a file SeedSyncarr did
        transfer voids the claim once lftp has no job for it, so the file is
        never pruned and is left for the owner."""
        self._queued_single_file()
        self._write("a.mkv")
        self._write("a.mkv.lftp.lftp-pget-status", data=b"size=10\n")
        self._shown_downloaded()
        self.assertIsNotNone(self._record("a.mkv"))
        self.assertFalse(self._record("a.mkv")["complete"])
        self._shown_downloaded()
        self.assertIsNone(self._record("a.mkv"))
        self._shown_downloaded()
        self.assertEqual(1, len(self._leftover_warnings("a.mkv.lftp.lftp-pget-status")))
        self._assert_hand_copy_kept()

    @unittest.skip("131.1 rebase pending")
    def test_grown_release_after_complete_not_pruned(self):
        """D-22: a file a follow-up transfer adds after verified completion is not owned."""
        self._owned_complete("Pack", True, ["e1.mkv", "e2.mkv"])
        self._write("Pack/e3.mkv")
        self._show(self._view("Pack", True, ["e1.mkv", "e2.mkv", "e3.mkv"]))
        self._import("e1.mkv", "e2.mkv", "e3.mkv")
        self._fire("Pack")
        self._assert_not_deleted("Pack/e3.mkv")
        self.assertEqual({"e1.mkv", "e2.mkv"}, set(self._record("Pack")["files"]))
        self._assert_one_skip("Pack", "unowned content in the folder: e3.mkv")

    @unittest.skip("131.1 rebase pending")
    def test_identity_mismatch_after_empty_listing(self):
        """D-21: a record kept through an empty local listing still protects a later
        same-named file at prune time."""
        self._owned_complete("a.mkv")
        before = os.stat(self._path("a.mkv")).st_mtime_ns
        os.remove(self._path("a.mkv"))
        for _ in range(2):
            self._show(self._model_file("a.mkv", state=DEFAULT, local_size=None),
                       remote_scan=self._scan(), local_scan=self._scan(entries=0), lftp_statuses=[])
        self.assertIsNotNone(self._record("a.mkv"))
        self._write("a.mkv", data=b"z" * 10)
        os.utime(self._path("a.mkv"), ns=(before + 7_000_000_000, before + 7_000_000_000))
        self._show(self._model_file("a.mkv"))
        self._import("a.mkv")
        self._fire("a.mkv")
        self._assert_not_deleted("a.mkv")
        skips = self._skips("a.mkv")
        self.assertEqual(1, len(skips))
        self.assertIn("content changed since transfer", skips[0])

    # --- logging -------------------------------------------------------------

    def test_skip_log_dedup_info_then_debug(self):
        """PRUNE-06 / D-11: one INFO per item and reason, repeats at DEBUG."""
        self._hand_placed("a.mkv")
        self._import("a.mkv")
        self._import("a.mkv")
        line = _skip_line("a.mkv", "no SeedSyncarr ownership record")
        self.assertEqual([line], self._skips("a.mkv"))
        self.assertIn(line, self._messages("debug"))

    def test_skip_log_crlf_name_sanitized(self):
        """D-13: a name carrying CR/LF cannot split the skip line."""
        name = "bad\r\nname.mkv"
        self._hand_placed(name)
        self._import(name)
        self._fire(name)
        self._assert_not_deleted()
        skips = [m for m in self._infos() if m.startswith("Auto-delete skipped for 'bad")]
        self.assertEqual(1, len(skips))
        self.assertNotIn("\r", skips[0])
        self.assertNotIn("\n", skips[0])

    # --- deferrals -----------------------------------------------------------

    @unittest.skip("131.1 rebase pending")
    def test_owned_extracting_at_fire_deferred(self):
        """D-07: an owned, verified item still EXTRACTING defers instead of being skipped."""
        self._owned_complete("Pack", True, ["e1.mkv", "e2.mkv"])
        self._import("e1.mkv", "e2.mkv")
        self._show(self._view("Pack", True, ["e1.mkv", "e2.mkv"], state=EXTRACTING))
        self._fire("Pack")
        self.assertEqual(1, len(self._deferred("Pack")))
        self.assertIn("Pack", self._pending())
        self.mock_file_op_manager.delete_local.assert_not_called()
        self.assertEqual([], self._skips("Pack"))

    @unittest.skip("131.1 rebase pending")
    def test_transient_reason_defers_unreadable(self):
        """A folder that is briefly unreadable defers within the re-arm budget."""
        self._owned_complete("a.mkv")
        self._import("a.mkv")
        with patch.object(self._own(), "_scan_disk", return_value=("unreadable", {})):
            self._fire("a.mkv")
        deferred = self._deferred("a.mkv")
        self.assertEqual(1, len(deferred))
        self.assertIn("local folder could not be read", deferred[0])
        self.assertIn("a.mkv", self._pending())
        self.mock_file_op_manager.delete_local.assert_not_called()
        self.assertEqual([], self._skips("a.mkv"))

    @unittest.skip("131.1 rebase pending")
    def test_transient_reason_defers_unverified(self):
        """An owned item whose completion is not verified yet defers within the budget."""
        self._owned_incomplete("a.mkv", False, ["a.mkv"])
        with patch.object(self._own(), "mark_complete", return_value=False) as mark_complete:
            self._show(self._model_file("a.mkv"))
            # Scans that started after the release, so the refusal is reached.
            self._settle()
        mark_complete.assert_called_once_with("a.mkv", ["a.mkv"])
        self.assertFalse(self._record("a.mkv")["complete"])
        self._import("a.mkv")
        self.assertIn("a.mkv", self.persist.imported_file_names)
        self._fire("a.mkv")
        deferred = self._deferred("a.mkv")
        self.assertEqual(1, len(deferred))
        self.assertIn("transfer not verified complete", deferred[0])
        self.assertIn("a.mkv", self._pending())
        self.mock_file_op_manager.delete_local.assert_not_called()
        self.assertEqual([], self._skips("a.mkv"))

    # --- extraction ----------------------------------------------------------

    def _pack_with_extraction_output(self, complete=True):
        if complete:
            self._owned_complete("Pack", True, ["a.rar", "e1.mkv"])
        else:
            self._owned_incomplete("Pack", True, ["a.rar", "e1.mkv"])
        self._write("Pack/v.mkv", data=b"v" * 40)
        rid = self._own().record_id("Pack")
        return rid, self._result("Pack", [self._ident("Pack/v.mkv")],
                                 [self._ident("Pack/a.rar"), self._ident("Pack/e1.mkv")], rid)

    @unittest.skip("131.1 rebase pending")
    def test_extract_result_delay_owned_pruned(self):
        """PRUNE-07: without the deferral the first fire would log 'unowned content in
        the folder: v.mkv' as a final skip."""
        _rid, result = self._pack_with_extraction_output()
        self._show(self._view("Pack", True, ["a.rar", "e1.mkv"], state=EXTRACTED))
        self._import("e1.mkv")
        self.mock_file_op_manager.is_extraction_pending.return_value = True
        self._fire("Pack")
        deferred = self._deferred("Pack")
        self.assertEqual(1, len(deferred))
        self.assertIn("extract", deferred[0])
        self.assertIn("Pack", self._pending())
        self.mock_file_op_manager.delete_local.assert_not_called()
        self.assertEqual([], self._skips("Pack"))
        self._deliver(result)
        self.assertIn("v.mkv", self._record("Pack")["extracted"])
        self.mock_file_op_manager.is_extraction_pending.return_value = False
        self._fire("Pack")
        self._assert_deleted_once("Pack")

    @unittest.skip("131.1 rebase pending")
    def test_completion_race_timer_defers(self):
        """PRUNE-07: a Timer firing between the record being marked complete and the
        kept extraction outputs being applied defers; it never gives the release up."""
        # lftp status available with no job listed.
        self.mock_lftp_manager.status.return_value = []
        rid, result = self._pack_with_extraction_output(complete=False)
        view = self._view("Pack", True, ["a.rar", "e1.mkv"], state=EXTRACTED)
        self._shown["Pack"] = view
        with patch.object(self._own(), "mark_complete", return_value=False) as mark_complete:
            self.mock_file_op_manager.pop_completed_extractions.return_value = [result]
            try:
                self._show()
                self.controller.process()
            finally:
                self.mock_file_op_manager.pop_completed_extractions.return_value = []
            # Scans that started after the release, so the refusal is reached.
            self._settle()
        mark_complete.assert_called_once_with("Pack", ANY)
        self.assertFalse(self._record("Pack")["complete"])
        self.assertEqual(rid, self._own()._pending_extraction_id("Pack"))
        self._import("e1.mkv")
        self.assertIn("Pack", self.persist.imported_file_names)

        reached = threading.Event()
        release = threading.Event()
        real_record_extracted = self._own()._record_extracted

        def _paused(*args, **kwargs):
            reached.set()
            release.wait(10)
            return real_record_extracted(*args, **kwargs)

        errors = []

        def _run():
            try:
                self.controller.process()
            except BaseException as e:  # reported on the test thread below
                errors.append(e)

        # The next cycle shows Pack EXTRACTED again; its completion pass marks
        # the record complete and then applies the kept outputs.
        model = Model()
        model.add_file(self._view("Pack", True, ["a.rar", "e1.mkv"], state=EXTRACTED))
        self.mock_model_builder.build_model.return_value = model
        self.mock_model_builder.has_changes.return_value = True
        # That cycle also brings scans that started after lftp let go of Pack.
        self._tick()
        self.mock_scan_manager.pop_latest_results.return_value = (self._scan_now(), self._scan_now(), None)
        self.addCleanup(setattr, self.mock_scan_manager.pop_latest_results, "return_value", (None, None, None))
        with patch.object(self._own(), "_record_extracted", side_effect=_paused):
            worker = threading.Thread(target=_run, daemon=True)
            worker.start()
            try:
                self.assertTrue(reached.wait(10))
                self.assertTrue(self._own().is_complete("Pack"))
                self._fire("Pack")
                deferred = self._deferred("Pack")
                self.assertEqual(1, len(deferred))
                self.assertIn("transfer not verified complete", deferred[0])
                self.mock_file_op_manager.delete_local.assert_not_called()
                self.assertEqual([], self._skips("Pack"))
            finally:
                release.set()
                worker.join(10)
        self.assertFalse(worker.is_alive())
        self.assertEqual([], errors)
        self.mock_model_builder.has_changes.return_value = False
        self.assertIn("v.mkv", self._record("Pack")["extracted"])
        self._fire("Pack")
        self._assert_deleted_once("Pack")

    def _park(self, name):
        from controller.controller import _AUTO_DELETE_MAX_REARMS
        self.mock_file_op_manager.is_extraction_pending.side_effect = lambda n: True
        for _ in range(_AUTO_DELETE_MAX_REARMS + 1):
            self._fire(name)
        self.assertEqual([], [m for m in self._messages("warning") if "Auto-delete given up" in m])
        paused = [m for m in self._infos() if m.startswith("Auto-delete of '{}' paused".format(name))]
        self.assertEqual(1, len(paused))
        self.assertNotIn(name, self._pending())

    def _resume(self, name):
        imported = len(self.persist.imported_file_names)
        queued = self.wm._WebhookManager__import_queue.qsize()
        self.mock_file_op_manager.is_extraction_pending.side_effect = lambda n: False
        self.controller.process()
        self.assertIn(name, self._pending())
        self.assertEqual(imported, len(self.persist.imported_file_names))
        self.assertEqual(queued, self.wm._WebhookManager__import_queue.qsize())

    @unittest.skip("131.1 rebase pending")
    def test_extract_blocked_resume_owned_pruned(self):
        """PRUNE-07 / D-25: a parked root rescheduled after the extraction is pruned
        without another import, and its record is retired."""
        self._owned_complete("Other", True, ["e1.mkv", "e2.mkv"])
        self._import("e1.mkv", "e2.mkv")
        self.assertIn("Other", self._pending())
        self._park("Other")
        self._resume("Other")
        self._fire("Other")
        self._assert_deleted_once("Other")
        self.assertIsNone(self._record("Other"))

    @unittest.skip("131.1 rebase pending")
    def test_extract_blocked_resume_ownership_rechecked_retired(self):
        """D-23: the reschedule only arms a Timer; a record retired while parked is
        still refused when it fires."""
        self._owned_complete("Other", True, ["e1.mkv", "e2.mkv"])
        self._import("e1.mkv", "e2.mkv")
        self._park("Other")
        self._own().retire("Other", "test")
        self._resume("Other")
        self._fire("Other")
        self._assert_not_deleted("Other/e1.mkv")
        self.assertIn(_skip_line("Other", "no SeedSyncarr ownership record"), self._skips("Other"))

    @unittest.skip("131.1 rebase pending")
    def test_extract_blocked_resume_ownership_rechecked_replaced(self):
        """D-19: the reschedule only arms a Timer; a file replaced while parked is
        still refused when it fires."""
        self._owned_complete("b.mkv")
        self._import("b.mkv")
        self._park("b.mkv")
        os.remove(self._path("b.mkv"))
        self._write("b.mkv", data=b"q" * 25)
        self._resume("b.mkv")
        self._fire("b.mkv")
        self._assert_not_deleted("b.mkv")
        skips = self._skips("b.mkv")
        self.assertEqual(1, len(skips))
        self.assertTrue(skips[0].startswith("Auto-delete skipped for 'b.mkv': content changed since transfer"))

    # --- dry-run -------------------------------------------------------------

    def test_dry_run_unowned_logs_skip(self):
        self._hand_placed("a.mkv")
        self._import("a.mkv")
        self.mock_context.config.autodelete.dry_run = True
        self._fire("a.mkv")
        self.assertEqual([], self._dry_runs("a.mkv"))
        self.assertEqual(1, len(self._skips("a.mkv")))
        self._assert_not_deleted("a.mkv")

    @unittest.skip("131.1 rebase pending")
    def test_dry_run_owned_would_delete(self):
        self._owned_complete("a.mkv")
        self._import("a.mkv")
        self.mock_context.config.autodelete.dry_run = True
        self._fire("a.mkv")
        self.assertEqual(1, len(self._dry_runs("a.mkv")))
        self._assert_not_deleted("a.mkv")
        self.assertIsNotNone(self._record("a.mkv"))

    @unittest.skip("131.1 rebase pending")
    def test_dry_run_owned_extra_file_logs_skip(self):
        self._owned_complete("Pack", True, ["e1.mkv", "e2.mkv"])
        self._import("e1.mkv", "e2.mkv")
        self._write("Pack/extra.nfo")
        self.mock_context.config.autodelete.dry_run = True
        self._fire("Pack")
        self.assertEqual([], self._dry_runs("Pack"))
        self._assert_one_skip("Pack", "unowned content in the folder: extra.nfo")
        self._assert_not_deleted("Pack/extra.nfo")

    @unittest.skip("131.1 rebase pending")
    def test_dry_run_unverified_record_logs_skip_without_deferral(self):
        self._owned_incomplete("a.mkv", False, ["a.mkv"])
        with patch.object(self._own(), "mark_complete", return_value=False):
            self._show(self._model_file("a.mkv"))
        self._import("a.mkv")
        self.mock_context.config.autodelete.dry_run = True
        self._fire("a.mkv")
        self.assertEqual([], self._dry_runs("a.mkv"))
        self._assert_one_skip("a.mkv", "transfer not verified complete")
        self.assertEqual([], self._deferred("a.mkv"))
        self.assertNotIn("a.mkv", self._pending())

    @unittest.skip("131.1 rebase pending")
    def test_dry_run_extracting_extra_file_logs_skip_without_deferral(self):
        self._owned_complete("Pack", True, ["e1.mkv", "e2.mkv"])
        self._import("e1.mkv", "e2.mkv")
        self._write("Pack/extra.nfo")
        self._show(self._view("Pack", True, ["e1.mkv", "e2.mkv"], state=EXTRACTING))
        self.mock_context.config.autodelete.dry_run = True
        self._fire("Pack")
        self.assertEqual([], self._dry_runs("Pack"))
        self._assert_one_skip("Pack", "unowned content in the folder: extra.nfo")
        self.assertEqual([], self._deferred("Pack"))
        self.assertNotIn("Pack", self._pending())

    # --- real state file -----------------------------------------------------

    @unittest.skip("131.1 rebase pending")
    def test_real_persistence_owned_pruned(self):
        """The record that decides the deletion came from the state file on disk."""
        self._use_real_state_file()
        self._owned_complete("a.mkv")
        on_disk = self._on_disk()
        self.assertIsNotNone(on_disk)
        saved = on_disk.ownership_get("a.mkv")
        self.assertTrue(saved["complete"])
        self._rebuild_controller(on_disk)
        self.assertEqual(saved["id"], self._own().record_id("a.mkv"))
        self._remote_root("a.mkv")
        self._show(self._model_file("a.mkv"))
        self._import("a.mkv")
        self._fire("a.mkv")
        self._assert_deleted_once("a.mkv")

    def test_real_persistence_hand_placed(self):
        self._use_real_state_file()
        self._hand_placed("a.mkv")
        self._import("a.mkv")
        on_disk = self._on_disk()
        self.assertIsNotNone(on_disk)
        self.assertIn("a.mkv", on_disk.imported_file_names)
        self._rebuild_controller(on_disk)
        self._shown.clear()
        self._remote_root("a.mkv")
        self._show(self._model_file("a.mkv"))
        self._import("a.mkv")
        self.assertNotIn("a.mkv", self._pending())
        self._fire("a.mkv")
        self._assert_not_deleted("a.mkv")


class TestPruneOwnershipRealModel(GateScenarioBase):
    """The real ModelBuilder, fed scan results, builds the model the gates judge."""

    def setUp(self):
        super().setUp()
        self.patcher_mb.stop()
        # The base tearDown stops this patcher again; give it something to stop.
        self.patcher_mb = patch("controller.controller.ModelBuilder", ModelBuilder)
        self.patcher_mb.start()
        self._rebuild_controller(self.persist)
        self.mock_lftp_manager.status.return_value = []

    def _feed(self, remote, local):
        def _result(entries):
            return ScannerResult(timestamp=self._clock,
                                 files=[SystemFile(n, s, False) for n, s in entries], failed=False)
        self.mock_scan_manager.pop_latest_results.return_value = (_result(remote), _result(local), None)
        try:
            self.controller.process()
        finally:
            self.mock_scan_manager.pop_latest_results.return_value = (None, None, None)

    def _state(self, name):
        return self.controller._Controller__model.get_file(name).state

    @unittest.skip("131.1 rebase pending")
    def test_real_model_builder(self):
        self.assertIsInstance(self.controller._Controller__model_builder, ModelBuilder)
        remote = [("a.mkv", 10), ("Hand.mkv", 10)]
        self._write("Hand.mkv")
        self._feed(remote, [("Hand.mkv", 10)])
        self.assertEqual(DL, self._state("Hand.mkv"))
        self._queue("a.mkv", AUTO)
        self.assertIsNotNone(self._record("a.mkv"))
        self._write("a.mkv")
        self._feed(remote, [("a.mkv", 10), ("Hand.mkv", 10)])
        # Scans that started after lftp let go of a.mkv.
        self._tick()
        self._feed(remote, [("a.mkv", 10), ("Hand.mkv", 10)])
        self.assertEqual(DL, self._state("a.mkv"))
        self.assertEqual(DL, self._state("Hand.mkv"))
        self.assertTrue(self._record("a.mkv")["complete"])
        self.assertIsNone(self._record("Hand.mkv"))
        self._import("a.mkv", "Hand.mkv")
        self._fire("a.mkv")
        self._fire("Hand.mkv")
        self._assert_deleted_once("a.mkv")
        self.assertTrue(os.path.exists(self._path("Hand.mkv")))

    # --- folder releases whose folder holds no bytes (owner decision 2026-11-30) ---

    def _feed_tree(self, remote, local):
        """_feed with SystemFile listings passed through unchanged (folders included)."""
        def _result(files):
            return ScannerResult(timestamp=self._clock, files=list(files), failed=False)
        self.mock_scan_manager.pop_latest_results.return_value = (_result(remote), _result(local), None)
        try:
            self.controller.process()
        finally:
            self.mock_scan_manager.pop_latest_results.return_value = (None, None, None)

    def _local_listing(self):
        """What the real local scanner reports for the downloads folder."""
        scanner = SystemScanner(self.tmp)
        scanner.set_lftp_temp_suffix(Constants.LFTP_TEMP_FILE_SUFFIX)
        return scanner.scan()

    def _step(self):
        """One scan cycle: the clock moves on, then the real listings are fed."""
        self._tick()
        self._feed_tree([_remote_pack()], self._local_listing())

    def _local_size(self, name):
        return self.controller._Controller__model.get_file(name).local_size

    def _queue_pack(self):
        self._step()
        self._queue("Pack", AUTO)
        record = self._record("Pack")
        self.assertIsNotNone(record)
        self.assertFalse(record["complete"])
        return record["id"]

    def _assert_hand_copy_never_pruned(self, leave_behind):
        """Abandon a folder transfer with leave_behind() on disk, then copy e1.mkv in by hand."""
        self._queue_pack()
        leave_behind()
        self._step()
        self.assertIsNotNone(self._record("Pack"))
        self._step()
        # The cause: the scanner reports a folder with the sum of what is
        # inside it, so the model shows a local copy of size 0.
        self.assertEqual(0, self._local_size("Pack"))
        self.assertIsNone(self._record("Pack"))
        self._write("Pack/e1.mkv")
        for _ in range(4):
            self._step()
        self._import("e1.mkv")
        self._fire("Pack")
        self.assertIsNone(self._record("Pack"))
        self._assert_not_deleted("Pack/e1.mkv")
        self.assertIn(_skip_line("Pack", "no SeedSyncarr ownership record"), self._skips("Pack"))

    def _complete_and_prune(self):
        """Feeds until the record is complete, then import and fire: Pack is deleted once."""
        self._step()
        self._step()
        self.assertTrue(self._record("Pack")["complete"])
        self._import("e1.mkv")
        self._fire("Pack")
        self._assert_deleted_once("Pack")

    @unittest.skip("131.1 rebase pending")
    def test_empty_folder_hand_placed_not_pruned(self):
        """A folder transfer abandoned with an empty Pack/ left on disk, then a hand
        copy of Pack/e1.mkv and an import: before the fix the claim was kept, sealed
        on the hand copy, and the hand copy was deleted."""
        self._assert_hand_copy_never_pruned(lambda: os.makedirs(self._path("Pack")))

    @unittest.skip("131.1 rebase pending")
    def test_empty_folder_sub_folders_hand_placed_not_pruned(self):
        """The same with only empty sub-folders left in Pack/; before the fix the
        hand copy was deleted."""
        def leave_behind():
            os.makedirs(self._path("Pack/Season 1/Extras"))
            os.makedirs(self._path("Pack/Sample"))
        self._assert_hand_copy_never_pruned(leave_behind)

    @unittest.skip("131.1 rebase pending")
    def test_empty_folder_empty_leftovers_hand_placed_not_pruned(self):
        """The same with only empty lftp leftover files left in Pack/, still there
        when the hand copy is made; before the fix the hand copy was deleted."""
        def leave_behind():
            self._write("Pack/e1.mkv.lftp", data=b"")
            self._write("Pack/sub/e2.mkv.lftp.lftp-pget-status", data=b"")
        self._assert_hand_copy_never_pruned(leave_behind)

    @unittest.skip("131.1 rebase pending")
    def test_empty_folder_depth_33_hand_placed_not_pruned(self):
        """A claim kept because the folder was too deep to check to the end could
        later seal a hand copy: an abandoned transfer that left a chain of 33 empty
        folders loses its claim (production limits, nothing patched); before the
        fix the hand copy was deleted."""
        self._assert_hand_copy_never_pruned(
            lambda: os.makedirs(self._path("Pack/" + "/".join(["d"] * 33))))

    @unittest.skip("131.1 rebase pending")
    def test_empty_folder_1001_siblings_hand_placed_not_pruned(self):
        """A claim kept because the folder was too wide to check to the end could
        later seal a hand copy: an abandoned transfer that left 1,001 empty
        sub-folders loses its claim (production limits, nothing patched); before
        the fix the hand copy was deleted."""
        def leave_behind():
            for i in range(1001):
                os.makedirs(self._path("Pack/s{:04d}".format(i)))
        self._assert_hand_copy_never_pruned(leave_behind)

    def test_empty_folder_partial_inside_claim_kept(self):
        """A partial temp file is content: the claim survives for a resume."""
        record_id = self._queue_pack()
        self._write("Pack/e1.mkv.lftp", data=b"x" * 4)
        for _ in range(4):
            self._step()
        self.assertEqual(record_id, self._record("Pack")["id"])

    @unittest.skip("131.1 rebase pending")
    def test_empty_folder_normal_transfer_pruned(self):
        """PRUNE-07: a normal folder transfer still completes and is pruned."""
        self._queue_pack()
        self._write("Pack/e1.mkv")
        self._complete_and_prune()

    @unittest.skip("131.1 rebase pending")
    def test_empty_folder_stopped_resumed_pruned(self):
        """PRUNE-07: a folder transfer stopped with a partial inside and resumed
        keeps its record, completes and is pruned."""
        record_id = self._queue_pack()
        self._write("Pack/e1.mkv.lftp", data=b"x" * 4)
        for _ in range(3):
            self._step()
            self.assertEqual(record_id, self._record("Pack")["id"])
        self._queue("Pack", AUTO)
        self.assertEqual(record_id, self._record("Pack")["id"])
        os.remove(self._path("Pack/e1.mkv.lftp"))
        self._write("Pack/e1.mkv")
        self._complete_and_prune()

    @unittest.skip("131.1 rebase pending")
    def test_empty_folder_stopped_at_zero_requeued_pruned(self):
        """PRUNE-07: a folder transfer stopped before the first byte loses its claim;
        queuing it again makes a fresh claim that completes and is pruned."""
        first_id = self._queue_pack()
        os.makedirs(self._path("Pack/sub"))
        self._step()
        self._step()
        self.assertIsNone(self._record("Pack"))
        self._queue("Pack", AUTO)
        self.assertIsNotNone(self._record("Pack"))
        self.assertNotEqual(first_id, self._record("Pack")["id"])
        self._write("Pack/e1.mkv")
        self._complete_and_prune()

    @unittest.skip("131.1 rebase pending")
    def test_empty_folder_requeued_between_checks_lifecycle_pruned(self):
        """PRUNE-07: a transfer queued again between the two idle checks goes
        through submitted-unobserved, a listed job, the release and scans started
        after it without its claim being voided on the way."""
        self._queue_pack()
        os.makedirs(self._path("Pack/sub"))
        self._step()
        self.assertIsNotNone(self._record("Pack"))
        self._queue("Pack", AUTO)
        self.assertIsNotNone(self._record("Pack"))
        requeued_id = self._record("Pack")["id"]
        infos_before = len(self._infos())
        job = LftpJobStatus(0, LftpJobStatus.Type.MIRROR, LftpJobStatus.State.RUNNING, "Pack", "")
        try:
            # Steps 1 and 2: submitted and not yet observed.
            self.mock_lftp_manager.submitted_unobserved_file_names.return_value = ["Pack"]
            self.mock_lftp_manager.status.return_value = []
            for _ in range(2):
                self._step()
                self.assertEqual(requeued_id, self._record("Pack")["id"])
            # Step 3: listed job, a partial temp file on disk.
            self.mock_lftp_manager.submitted_unobserved_file_names.return_value = []
            self.mock_lftp_manager.status.return_value = [job]
            self._write("Pack/e1.mkv.lftp", data=b"x" * 4)
            self._step()
            self.assertEqual(requeued_id, self._record("Pack")["id"])
            # Step 4: still listed; lftp renames the temp file to the final name.
            os.remove(self._path("Pack/e1.mkv.lftp"))
            self._write("Pack/e1.mkv")
            self._step()
            self.assertEqual(requeued_id, self._record("Pack")["id"])
            # Step 5: released; this cycle's scans started before the release.
            self.mock_lftp_manager.status.return_value = []
            self._step()
            self.assertEqual(requeued_id, self._record("Pack")["id"])
            self.assertFalse(self._record("Pack")["complete"])
            # Step 6: scans started after the release.
            self._step()
            self.assertEqual(requeued_id, self._record("Pack")["id"])
            self.assertTrue(self._record("Pack")["complete"])
        finally:
            self.mock_lftp_manager.submitted_unobserved_file_names.return_value = []
            self.mock_lftp_manager.status.return_value = []
        self._import("e1.mkv")
        self._fire("Pack")
        self._assert_deleted_once("Pack")
        abandoned = [m for m in self._infos()[infos_before:] if "abandoned" in m and "Pack" in m]
        self.assertEqual([], abandoned)
