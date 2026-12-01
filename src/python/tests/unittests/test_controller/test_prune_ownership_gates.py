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

Under transfer staging a release reaches the downloads folder only by
publication: its files are written into a private staging folder, recorded
and moved to <downloads>/<name> once lftp has let go of it. Every gate above
applies to releases that became complete that way; a release that is only
staged is never deleted, and nothing placed in the downloads folder by hand
ever gains an identity on a record.

These tests drive a real Controller and a real WebhookManager through
Controller.process() on a temporary downloads folder, with lftp mocked. The
gate classes build the model by hand; TestPruneOwnershipRealModel runs the
real ModelBuilder on real scans of the downloads and staging folders.
"""

import os
import shutil
import tempfile
import threading
from collections import OrderedDict
from datetime import datetime
from unittest.mock import ANY, patch

from common import Constants
from controller import Controller
from controller.controller_persist import ControllerPersist
from controller.extract import ExtractCompletedResult
from controller.model_builder import ModelBuilder
from controller.staged_publish import BUSY, PUBLISHED, WAITING
from model import ModelFile
from tests.unittests.test_controller import test_prune_ownership as _scenarios
from tests.unittests.test_controller.staged_scenario import StagedScenarioBase
from tests.unittests.test_controller.test_prune_ownership import (
    COLLISION_ERROR, LEGACY_JSON, BaseOwnershipScenarioTestCase)

DL = ModelFile.State.DOWNLOADED
DEFAULT = ModelFile.State.DEFAULT
EXTRACTED = ModelFile.State.EXTRACTED
EXTRACTING = ModelFile.State.EXTRACTING
HELD = ModelFile.State.HELD
AUTO = Controller.Command.Origin.AUTO
Action = Controller.Command.Action
MOVIE = "a.mkv"
OTHER = "Other.mkv"
# The folder release Pack: one 10-byte file e1.mkv.
PACK = {"e1.mkv": 10}


def _skip_line(name, reason):
    return "Auto-delete skipped for '{}': {}; local copy left in place".format(name, reason)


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
    _spy_publications = _scenarios.TestOwnershipCompletionAndLifecycle._spy_publications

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
        """Queue name and let lftp's work land in its staging folder: rel_files with 10 bytes each."""
        self._remote_root(name, is_dir=is_dir)
        self._shown[name] = self._view(name, is_dir, rel_files, state=DEFAULT, local=False)
        self._queue(name, AUTO)
        self.assertIsNotNone(self._record(name))
        self.assertFalse(self._record(name)["complete"])
        for rel in rel_files:
            self._stage(name, rel)

    def _owned_complete(self, name, is_dir=False, rel_files=None):
        """An owned release that became complete through publication of its staged files."""
        rel_files = list(rel_files) if rel_files is not None else ([] if is_dir else [name])
        self._owned_incomplete(name, is_dir, rel_files)
        self._show(self._view(name, is_dir, rel_files))
        self._settle()
        self.assertTrue(self._record(name)["complete"])
        self.assertEqual("published", self._own().phase(name))
        self.assertIn(name, self.persist.downloaded_file_names)
        for rel in rel_files:
            self.assertTrue(os.path.isfile(self._path(rel if not is_dir else name + "/" + rel)), rel)

    def _stage_partial(self, name, rel, data=b"x" * 4):
        """An lftp temp file for rel of name's release in its staging folder, as a stopped transfer leaves it."""
        folder = self._staging(name)
        if rel == name:
            path = os.path.join(folder, name)
        else:
            path = os.path.join(folder, name, *rel.split("/"))
        path += Constants.LFTP_TEMP_FILE_SUFFIX
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(data)
        return path

    def _publisher(self):
        return self.controller._Controller__publisher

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

    def test_inflight_at_upgrade_never_eligible(self):
        """D-05: a pre-upgrade partial at the destination is never made eligible. It is a
        destination collision: the queue is refused, no record is made and the partial is
        left as it is; a copy the owner finishes by hand under that name is never pruned."""
        partial = self._write("a.mkv.lftp", data=b"x" * 4)
        self._remote_root("a.mkv")
        self._shown["a.mkv"] = self._model_file("a.mkv", state=DEFAULT, local_size=None)
        self._queue("a.mkv", AUTO)
        self.mock_lftp_manager.queue.assert_not_called()
        self.assertIsNone(self._record("a.mkv"))
        with open(partial, "rb") as f:
            self.assertEqual(b"x" * 4, f.read())
        os.remove(self._path("a.mkv.lftp"))
        self._write("a.mkv")
        self._show(self._model_file("a.mkv"))
        self._import("a.mkv")
        self._fire("a.mkv")
        self._assert_not_deleted("a.mkv")
        self.assertIsNone(self._record("a.mkv"))

    # --- owned items stay prunable -------------------------------------------

    def test_owned_pruned_and_record_retired(self):
        """PRUNE-07 / D-14: an owned, verified, imported item is pruned and its record retired."""
        self._owned_complete("a.mkv")
        self._import("a.mkv")
        self.assertIn("a.mkv", self._pending())
        self._fire("a.mkv")
        self._assert_deleted_once("a.mkv")
        self.assertIsNone(self._record("a.mkv"))

    def test_gate_published_release_deleted_once(self):
        """D-04 / D-07 / D-19: a release that became complete through publication has the
        record, a matching import and the delay, and every file in its folder is the one
        published: it is deleted once and its record retired."""
        self._owned_complete("Pack", True, ["e1.mkv", "e2.mkv"])
        record = self._record("Pack")
        self.assertEqual({"e1.mkv", "e2.mkv"}, set(record["files"]))
        self.assertIsNone(self._own().record_reason("Pack"))
        self.assertIsNone(self._own().content_reason("Pack"))
        self.assertNotIn("Pack", self._pending())
        self._import("e1.mkv", "e2.mkv")
        self.assertIn("Pack", self._pending())
        self._fire("Pack")
        self._assert_deleted_once("Pack")
        self.assertIsNone(self._record("Pack"))
        self.assertEqual([], self._skips("Pack"))

    def test_gate_staged_only_release_never_deleted(self):
        """T-131.1-80: a release complete in its staging folder but not published (the
        publication found the name reserved) is never deleted after an import: the
        record is not complete, so the gate answers "transfer not verified complete"
        and nothing in the downloads folder or the staging folder is touched."""
        self._owned_incomplete("Pack", True, ["e1.mkv", "e2.mkv"])
        staged = os.path.join(self._staging("Pack"), "Pack")
        answers = self._spy_publications()
        held = self.controller._Controller__root_reservations.acquire("Pack", "test")
        self.assertIsNotNone(held)
        try:
            self._show(self._view("Pack", True, ["e1.mkv", "e2.mkv"]))
            self._settle()
        finally:
            held.release()
        self.assertIn(("Pack", BUSY), answers)
        self.assertNotIn(("Pack", PUBLISHED), answers)
        self.assertFalse(self._record("Pack")["complete"])
        self.assertEqual("transferring", self._own().phase("Pack"))
        self.assertFalse(os.path.lexists(self._path("Pack")))
        self._import("e1.mkv", "e2.mkv")
        self._fire("Pack")
        self.mock_file_op_manager.delete_local.assert_not_called()
        self.assertNotIn(("Pack", PUBLISHED), answers)
        self.assertFalse(self._record("Pack")["complete"])
        reasons = self._skips("Pack") + self._deferred("Pack")
        self.assertEqual(1, len(reasons))
        self.assertIn("transfer not verified complete", reasons[0])
        for rel in ("e1.mkv", "e2.mkv"):
            self.assertTrue(os.path.isfile(os.path.join(staged, rel)), rel)

    def test_owned_no_import_never_scheduled(self):
        """PRUNE-03: an owned item with no import is never scheduled."""
        self._owned_complete("a.mkv")
        for _ in range(3):
            self.controller.process()
        self.assertNotIn("a.mkv", self._pending())
        self.mock_file_op_manager.delete_local.assert_not_called()

    def test_owned_resume_after_restart_pruned(self):
        """PRUNE-07: an interrupted owned transfer, its partial in the staging folder, resumed
        after a restart keeps its record, is published and is still pruned."""
        self._owned_incomplete("a.mkv", False, [])
        self._stage_partial("a.mkv", "a.mkv")
        record_id = self._own().record_id("a.mkv")
        self._rebuild_controller(ControllerPersist.from_str(self.persist.to_str()))
        self.assertEqual(record_id, self._own().record_id("a.mkv"))
        self._remote_root("a.mkv")
        self._queue("a.mkv", AUTO)
        self.assertEqual(record_id, self._own().record_id("a.mkv"))
        self._stage("a.mkv", "a.mkv")
        self._show(self._model_file("a.mkv"))
        self._settle()
        self.assertTrue(self._record("a.mkv")["complete"])
        self._import("a.mkv")
        self._fire("a.mkv")
        self._assert_deleted_once("a.mkv")

    def _fresh_scans(self, seconds):
        started = _scenarios._t(seconds)
        return {"remote_scan": self._scan(started=started), "local_scan": self._scan(started=started)}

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
        self._stage("Pack", "e2.mkv")
        self._set_clock(_scenarios._t(1))
        self._show(self._view("Pack", True, ["e1.mkv", "e2.mkv"]))
        self._set_clock(_scenarios._t(2))
        self._show(**self._fresh_scans(2))
        self.assertTrue(self._record("Pack")["complete"])
        self.assertEqual(record_id, self._own().record_id("Pack"))
        self._import("Pack")
        self._fire("Pack")
        self._assert_deleted_once("Pack")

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

    def test_extra_file_subtitle_during_transfer_not_pruned(self):
        """D-04: a subtitle another tool adds is not owned. During the transfer the release
        lives in its private staging folder, so the tool can only add to the folder once it is
        published (a file it puts at the destination before that is a collision:
        test_prune_ownership.py::TestStagedOwnershipRegressions::test_hand_placed_extra_file_mid_transfer_blocks_prune).
        Only the staged files are recorded; the subtitle keeps the folder."""
        self._owned_incomplete("Pack", True, ["e1.mkv", "e2.mkv"])
        self._show(self._view("Pack", True, ["e1.mkv", "e2.mkv"]))
        self._settle()
        self.assertTrue(self._record("Pack")["complete"])
        self._write("Pack/e1.en.srt")
        self._show(self._view("Pack", True, ["e1.mkv", "e2.mkv"], extra_local=["e1.en.srt"]))
        self.assertEqual({"e1.mkv", "e2.mkv"}, set(self._record("Pack")["files"]))
        self._import("e1.mkv", "e2.mkv")
        self._fire("Pack")
        self._assert_not_deleted("Pack/e1.mkv", "Pack/e1.en.srt")
        self._assert_one_skip("Pack", "unowned content in the folder: e1.en.srt")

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

    def test_metadata_ds_store_after_completion_not_pruned(self):
        """D-17: a metadata file written after completion leaves the folder in place."""
        self._owned_complete("Pack", True, ["e1.mkv", "e2.mkv"])
        self._write("Pack/.DS_Store")
        self._import("e1.mkv", "e2.mkv")
        self._fire("Pack")
        self._assert_not_deleted("Pack/.DS_Store")
        self._assert_one_skip("Pack", "unowned content in the folder: .DS_Store")

    def test_late_disk_file_unseen_by_scan_not_pruned(self):
        """D-17: a file no scan has seen yet is still found by the check on disk."""
        self._owned_complete("Pack", True, ["e1.mkv", "e2.mkv"])
        self._import("e1.mkv", "e2.mkv")
        self._write("Pack/late.mkv")
        self._fire("Pack")
        self._assert_not_deleted("Pack/late.mkv")
        self._assert_one_skip("Pack", "unowned content in the folder: late.mkv")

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
        """The re-grab's files land in its staging folder and are published."""
        self._stage("Pack", "e1.mkv")
        self._stage("Pack", "e2.mkv")
        self._show(self._view("Pack", True, ["e1.mkv", "e2.mkv"]))
        self._settle()
        self.assertTrue(self._record("Pack")["complete"])
        self.controller.process()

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

    def test_eviction_record_not_pruned(self):
        """D-15: an item whose record was evicted at the cap is not pruned, and its
        DOWNLOADED state does not bring the record back. Only published records are
        evicted (a record with staged data never is), so the oldest published release
        loses its record when a new transfer is claimed at the cap."""
        self._rebuild_controller(ControllerPersist(max_tracked_files=2))
        self._owned_complete("a.mkv")
        self._owned_complete("b.mkv")
        self._owned_incomplete("c.mkv", False, [])
        evicted = [m for m in self._child_messages("warning") + self._messages("warning")
                   if "Evicted ownership record" in m]
        self.assertEqual(1, len(evicted))
        self.assertIn("a.mkv", evicted[0])
        self.assertIsNone(self._record("a.mkv"))
        self.assertTrue(os.path.isfile(self._path("a.mkv")))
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

    def _idle_fresh(self, cycles, **kwargs):
        """Cycles with a.mkv shown downloaded and scans that started after any release mark."""
        kwargs.setdefault("lftp_statuses", [])
        for _ in range(cycles):
            self._tick()
            self._show(self._model_file("a.mkv"), remote_scan=self._scan_now(), local_scan=self._scan_now(),
                       **kwargs)

    @staticmethod
    def _bytes(path):
        with open(path, "rb") as f:
            return f.read()

    def _assert_hand_copy_never_owned(self):
        """The copy at <downloads>/a.mkv is never recorded, published over or pruned, and a
        later queue of the name is refused as a collision."""
        hand = self._path("a.mkv")
        data = self._bytes(hand)
        ino = os.stat(hand).st_ino
        record = self._record("a.mkv")
        if record is not None:
            self.assertFalse(record["complete"])
            self.assertEqual({}, record["files"])
            self.assertEqual("transferring", self._own().phase("a.mkv"))
        self._import("a.mkv")
        self._fire("a.mkv")
        self._assert_not_deleted("a.mkv")
        self.assertEqual(data, self._bytes(hand))
        self.assertEqual(ino, os.stat(hand).st_ino)
        submissions = self.mock_lftp_manager.queue.call_count
        message = self._assert_failed(self._queue("a.mkv"), 409)
        self.assertEqual(COLLISION_ERROR.format("a.mkv"), message)
        self.assertEqual(submissions, self.mock_lftp_manager.queue.call_count)
        record = self._record("a.mkv")
        if record is not None:
            self.assertFalse(record["complete"])
            self.assertEqual({}, record["files"])

    def test_leftover_temp_empty_hand_placed_at_once_not_pruned(self):
        """SA-01: a stopped single-file transfer left an empty a.mkv.lftp and a copy
        was placed by hand under the final name before any idle check ran;
        before the fix the hand copy was marked complete on the next cycle and
        deleted after the import. Under staging the empty temp file is in the
        staging folder, where it keeps the claim for a resume; the claim never
        gains the hand copy at the destination."""
        record_id = self._queued_single_file()
        temp = self._stage_partial("a.mkv", "a.mkv", data=b"")
        self._write("a.mkv")
        answers = self._spy_publications()
        self._idle_fresh(3)
        self.assertNotIn(("a.mkv", PUBLISHED), answers)
        self.assertEqual(record_id, self._own().record_id("a.mkv"))
        self.assertTrue(os.path.isfile(temp))
        self._assert_hand_copy_never_owned()

    def test_leftover_temp_partial_hand_placed_not_pruned(self):
        """SA-01: a stopped single-file transfer kept a partial a.mkv.lftp for a
        resume, then a copy was placed by hand under the final name while lftp
        had no job for it; before the fix the hand copy was marked complete
        under the kept claim and deleted after the import. Under staging the
        partial is in the staging folder and keeps its claim; the hand copy is
        never recorded or pruned, and the partial is left as it was."""
        record_id = self._queued_single_file()
        temp = self._stage_partial("a.mkv", "a.mkv")
        self._idle(None, 4)
        self.assertEqual(record_id, self._own().record_id("a.mkv"))
        self._write("a.mkv")
        answers = self._spy_publications()
        self._idle_fresh(3)
        self.assertNotIn(("a.mkv", PUBLISHED), answers)
        self.assertEqual(record_id, self._own().record_id("a.mkv"))
        self.assertEqual([], [m for m in self._messages("warning") if "left for you to clean up" in m])
        self._assert_hand_copy_never_owned()
        self.assertEqual(b"x" * 4, self._bytes(temp))

    def test_leftover_temp_partial_hand_placed_kept_while_job_or_no_status(self):
        """A partial a.mkv.lftp next to a file at the final name in the staging folder
        keeps the claim and is not published while lftp lists a job for the item
        (a resume in flight) or while lftp status is unavailable, however fresh
        the scans."""
        record_id = self._queued_single_file()
        temp = self._stage_partial("a.mkv", "a.mkv")
        final = os.path.join(self._staging("a.mkv"), "a.mkv")
        with open(final, "wb") as f:
            f.write(b"x" * 10)
        answers = self._spy_publications()
        for _ in range(3):
            self._tick()
            self._show(self._model_file("a.mkv", state=ModelFile.State.DOWNLOADING),
                       remote_scan=self._scan_now(), local_scan=self._scan_now(),
                       lftp_statuses=[self._job("a.mkv")])
        self.assertNotIn(("a.mkv", PUBLISHED), answers)
        self.assertEqual(record_id, self._own().record_id("a.mkv"))
        self.assertFalse(self._record("a.mkv")["complete"])
        self.assertEqual([], [m for m in self._messages("warning") if "left for you to clean up" in m])
        self._idle_fresh(3, lftp_statuses=None)
        self.assertNotIn(("a.mkv", PUBLISHED), answers)
        self.assertEqual(record_id, self._own().record_id("a.mkv"))
        self.assertFalse(self._record("a.mkv")["complete"])
        self.assertFalse(os.path.lexists(self._path("a.mkv")))
        self.assertTrue(os.path.isfile(temp))
        self.assertTrue(os.path.isfile(final))

    def test_leftover_temp_partial_resumed_pruned(self):
        """PRUNE-07: a single-file transfer stopped with a partial temp file in its
        staging folder and resumed by SeedSyncarr keeps its record, is published
        once lftp has renamed the temp file to the final name, and is pruned."""
        record_id = self._queued_single_file()
        self._stage_partial("a.mkv", "a.mkv")
        self._idle(None, 2)
        self._queue("a.mkv", AUTO)
        self.assertEqual(record_id, self._own().record_id("a.mkv"))
        self._stage("a.mkv", "a.mkv")
        self._shown_downloaded()
        self._settle()
        self.assertTrue(self._record("a.mkv")["complete"])
        self.assertEqual(record_id, self._own().record_id("a.mkv"))
        self._import("a.mkv")
        self._fire("a.mkv")
        self._assert_deleted_once("a.mkv")

    def test_leftover_temp_empty_requeued_pruned(self):
        """PRUNE-07: a single-file transfer stopped before lftp wrote anything into its
        staging folder loses its claim on two idle checks, and queuing it again makes
        a fresh claim (a new id) that is published and pruned."""
        record_id = self._queued_single_file()
        self.assertEqual([], os.listdir(self._staging("a.mkv")))
        self._idle(None, 2)
        self.assertIsNone(self._record("a.mkv"))
        self._queue("a.mkv", AUTO)
        self.assertIsNotNone(self._record("a.mkv"))
        self.assertNotEqual(record_id, self._own().record_id("a.mkv"))
        self._stage("a.mkv", "a.mkv")
        self._shown_downloaded()
        self._settle()
        self.assertTrue(self._record("a.mkv")["complete"])
        self._import("a.mkv")
        self._fire("a.mkv")
        self._assert_deleted_once("a.mkv")

    def test_leftover_temp_stale_status_beside_transferred_file_not_pruned(self):
        """Accepted cost, restated for staging: a stale segment-status file next to a
        file SeedSyncarr transferred stays in the staging folder, and a release with
        an lftp leftover in it is never published. Nothing reaches the downloads
        folder, so nothing is pruned; the record and the staged bytes are kept for
        the owner."""
        record_id = self._queued_single_file()
        staged = self._stage("a.mkv", "a.mkv")
        status = staged + Constants.LFTP_TEMP_FILE_SUFFIX + ".lftp-pget-status"
        with open(status, "wb") as f:
            f.write(b"size=10\n")
        answers = self._spy_publications()
        self._idle_fresh(3)
        self.assertNotIn(("a.mkv", PUBLISHED), answers)
        self.assertEqual(record_id, self._own().record_id("a.mkv"))
        self.assertFalse(self._record("a.mkv")["complete"])
        self.assertFalse(os.path.lexists(self._path("a.mkv")))
        self._import("a.mkv")
        self._fire("a.mkv")
        self.mock_file_op_manager.delete_local.assert_not_called()
        self.assertTrue(os.path.isfile(staged))
        self.assertTrue(os.path.isfile(status))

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

    def test_transient_reason_defers_unverified(self):
        """An owned item whose completion is not verified yet defers within the budget.
        The staged release is offered for publication and the publisher does not publish
        it yet."""
        self._owned_incomplete("a.mkv", False, ["a.mkv"])
        with patch.object(self._publisher(), "try_publish", return_value=WAITING) as try_publish:
            self._show(self._model_file("a.mkv"))
            # Scans that started after the release, so publication is attempted.
            self._settle()
        try_publish.assert_called_with("a.mkv", ANY)
        self.assertFalse(self._record("a.mkv")["complete"])
        self.assertEqual("transferring", self._own().phase("a.mkv"))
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

    def _pack_with_extraction_output(self):
        """Published Pack (a.rar, e1.mkv) with v.mkv extracted into it and a result reporting it."""
        self._owned_complete("Pack", True, ["a.rar", "e1.mkv"])
        self._write("Pack/v.mkv", data=b"v" * 40)
        rid = self._own().record_id("Pack")
        return rid, self._result("Pack", [self._ident("Pack/v.mkv")],
                                 [self._ident("Pack/a.rar"), self._ident("Pack/e1.mkv")], rid)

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

    def test_completion_race_timer_defers(self):
        """PRUNE-07: a Timer firing between the publication marking the record complete and
        the kept extraction outputs being applied defers; it never gives the release up.

        The extraction result arrives while the release is still staged, so it is kept
        for the record. Its output v.mkv is made beside the downloads folder and moved
        into the published folder when the publication's completing save runs, which
        is where an extraction finishing alongside the publication leaves it."""
        self._owned_incomplete("Pack", True, ["a.rar", "e1.mkv"])
        rid = self._own().record_id("Pack")
        staged = os.path.join(self._staging("Pack"), "Pack")
        aside = tempfile.mkdtemp(prefix="extract-out-", dir=os.path.dirname(self.tmp))
        self.addCleanup(shutil.rmtree, aside, True)
        made = os.path.join(aside, "v.mkv")
        with open(made, "wb") as f:
            f.write(b"v" * 40)

        def _reported(path, rel):
            st = os.lstat(path)
            return {"path": self._path("Pack/" + rel), "size": st.st_size, "mtime_ns": st.st_mtime_ns,
                    "ino": st.st_ino, "dev": st.st_dev}
        sources = [_reported(os.path.join(staged, rel), rel) for rel in ("a.rar", "e1.mkv")]
        result = self._result("Pack", [_reported(made, "v.mkv")], sources, rid)

        def _strict_save():
            if os.path.isdir(self._path("Pack")) and os.path.lexists(made):
                os.rename(made, self._path("Pack/v.mkv"))
        self.strict_persist_callback.side_effect = _strict_save

        # lftp has let go of Pack; no scan has started since.
        self._show(self._view("Pack", True, ["a.rar", "e1.mkv"], state=EXTRACTED))
        self._deliver(result)
        self.assertFalse(self._record("Pack")["complete"])
        self.assertEqual(rid, self._own()._pending_extraction_id("Pack"))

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
                # The second idle check, with scans that started after lftp let go:
                # the publication marks the record complete, then applies the kept outputs.
                _scenarios.TestOwnershipCompletionAndLifecycle._cycle(
                    self, [], remote_scan=self._scan_now(), local_scan=self._scan_now(), changed=False)
            except BaseException as e:  # reported on the test thread below
                errors.append(e)

        self._tick()
        with patch.object(self._own(), "_record_extracted", side_effect=_paused):
            worker = threading.Thread(target=_run, daemon=True)
            worker.start()
            try:
                self.assertTrue(reached.wait(10))
                self.assertTrue(self._own().is_complete("Pack"))
                self.assertTrue(os.path.isfile(self._path("Pack/v.mkv")))
                # The content check alone already gives the retriable answer.
                self.assertEqual("transfer not verified complete", self._own().content_reason("Pack"))
                self._fire("Pack")
                # The publication still holds the name's reservation, so the
                # firing is deferred before any ownership check runs.
                deferred = self._deferred("Pack")
                self.assertEqual(1, len(deferred))
                self.assertIn("root operation in progress", deferred[0])
                self.assertIn("Pack", self._pending())
                self.mock_file_op_manager.delete_local.assert_not_called()
                self.assertEqual([], self._skips("Pack"))
            finally:
                release.set()
                worker.join(10)
        self.assertFalse(worker.is_alive())
        self.assertEqual([], errors)
        self.assertIn("v.mkv", self._record("Pack")["extracted"])
        self.assertIsNone(self._own().content_reason("Pack"))
        # Sonarr imports once the release is in the downloads folder.
        self._import("e1.mkv")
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

    def test_dry_run_owned_would_delete(self):
        self._owned_complete("a.mkv")
        self._import("a.mkv")
        self.mock_context.config.autodelete.dry_run = True
        self._fire("a.mkv")
        self.assertEqual(1, len(self._dry_runs("a.mkv")))
        self._assert_not_deleted("a.mkv")
        self.assertIsNotNone(self._record("a.mkv"))

    def test_dry_run_owned_extra_file_logs_skip(self):
        self._owned_complete("Pack", True, ["e1.mkv", "e2.mkv"])
        self._import("e1.mkv", "e2.mkv")
        self._write("Pack/extra.nfo")
        self.mock_context.config.autodelete.dry_run = True
        self._fire("Pack")
        self.assertEqual([], self._dry_runs("Pack"))
        self._assert_one_skip("Pack", "unowned content in the folder: extra.nfo")
        self._assert_not_deleted("Pack/extra.nfo")

    def test_dry_run_unverified_record_logs_skip_without_deferral(self):
        self._owned_incomplete("a.mkv", False, ["a.mkv"])
        with patch.object(self._publisher(), "try_publish", return_value=WAITING) as try_publish:
            self._show(self._model_file("a.mkv"))
            self._settle()
        try_publish.assert_called_with("a.mkv", ANY)
        self.assertFalse(self._record("a.mkv")["complete"])
        self._import("a.mkv")
        self.mock_context.config.autodelete.dry_run = True
        self._fire("a.mkv")
        self.assertEqual([], self._dry_runs("a.mkv"))
        self._assert_one_skip("a.mkv", "transfer not verified complete")
        self.assertEqual([], self._deferred("a.mkv"))
        self.assertNotIn("a.mkv", self._pending())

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


class TestPruneOwnershipRealModel(StagedScenarioBase):
    """The real ModelBuilder builds the model the gates judge, fed every cycle with a real
    LocalScanner scan of the downloads folder and a real StagedScanner scan of the staging
    folder (StagedScenarioBase); lftp is mocked. A release reaches the downloads folder, at
    <downloads>/<name> where Sonarr and Radarr see it, only by publication."""

    _snapshot = _scenarios.TestStagedOwnershipRegressions._snapshot
    _not_owned = _scenarios.TestStagedOwnershipRegressions._not_owned
    _owned_published = _scenarios.TestStagedOwnershipRegressions._owned_published
    _queue_release = _scenarios.TestStagedOwnershipRegressions._queue_release
    _spy_publications = _scenarios.TestOwnershipCompletionAndLifecycle._spy_publications

    # --- helpers -------------------------------------------------------------

    def _deferred(self, name):
        prefix = "Auto-delete deferred for '{}'".format(name)
        return [m for m in self._messages("info") if m.startswith(prefix)]

    def _pending(self):
        return self.controller._Controller__pending_auto_deletes

    def _queue_pack(self):
        """Pack (one 10-byte e1.mkv) listed on the seedbox and queued: a fresh, incomplete record."""
        self._remote("Pack", PACK)
        self._cycle()
        self._queue_release("Pack", AUTO)
        record = self._record("Pack")
        self.assertIsNotNone(record)
        self.assertFalse(record["complete"])
        self.assertEqual("transferring", self._own().phase("Pack"))
        return record["id"]

    def _staged_release(self, name="Pack"):
        """The release folder of name in its staging folder (made when absent)."""
        path = os.path.join(self._ensure_record_dir(name), name)
        os.makedirs(path, exist_ok=True)
        return path

    def _not_downloaded(self, name):
        if self._has_row(name):
            self.assertNotIn(self._state(name), (DL, EXTRACTED))
        self.assertNotIn(name, self.persist.downloaded_file_names)
        self.assertFalse(self.controller.is_file_downloaded(name))

    def _publish_and_prune(self, answers, name="Pack", imports=("e1.mkv",)):
        """lftp has let go of name: it is published once, listed at <downloads>/<name> as Downloaded,
        and pruned once after the import."""
        self._jobs()
        self._until_published(name)
        self._cycle()
        self.assertEqual(1, answers.count((name, PUBLISHED)))
        self.assertEqual(DL, self._state(name))
        self.assertIn(name, self.persist.downloaded_file_names)
        self.assertTrue(os.path.isfile(self._path(name + "/e1.mkv")))
        self.assertEqual(os.path.join(self.dl, name), self._path(name))
        self._import(*imports)
        self.assertIn(name, self._pending())
        self.mock_file_op_manager.delete_local.assert_not_called()
        self._fire(name)
        self._assert_deleted_once(name)

    # --- the main path ---------------------------------------------------------

    def test_real_model_builder(self):
        """PRUNE-07: queue, stage, publish, import, fire: deleted once. A hand-placed name/size
        match beside it is Downloaded too, has no record and is never pruned."""
        self.assertIsInstance(self.controller._Controller__model_builder, ModelBuilder)
        self._remote(MOVIE, 10)
        self._remote("Hand.mkv", 10)
        self._place("Hand.mkv", 10)
        self._cycle()
        self.assertEqual(DL, self._state("Hand.mkv"))
        self._queue_release(MOVIE, AUTO)
        self.assertIsNotNone(self._record(MOVIE))
        answers = self._spy_publications()
        self._jobs(MOVIE)
        self._stage(MOVIE, 10)
        self._cycle()
        self.assertFalse(os.path.lexists(self._path(MOVIE)))
        self._not_downloaded(MOVIE)
        # Feeds with the job gone until the release is published.
        self._jobs()
        self._until_published(MOVIE)
        self._cycle()
        self.assertEqual(1, answers.count((MOVIE, PUBLISHED)))
        self.assertTrue(os.path.isfile(os.path.join(self.dl, MOVIE)))
        self.assertEqual(DL, self._state(MOVIE))
        self.assertEqual(DL, self._state("Hand.mkv"))
        self.assertTrue(self._record(MOVIE)["complete"])
        self.assertIsNone(self._record("Hand.mkv"))
        self._import(MOVIE, "Hand.mkv")
        self._fire(MOVIE)
        self._fire("Hand.mkv")
        self._assert_deleted_once(MOVIE)
        self.assertTrue(os.path.exists(self._path("Hand.mkv")))

    # --- folder transfers, stopped, resumed and queued again (PRUNE-07) -------

    def test_empty_folder_normal_transfer_pruned(self):
        """PRUNE-07: a normal folder transfer is published once and pruned."""
        answers = self._spy_publications()
        self._queue_pack()
        self._jobs("Pack")
        self._stage("Pack", PACK)
        self._cycle()
        self.assertFalse(os.path.lexists(self._path("Pack")))
        self._publish_and_prune(answers)

    def test_empty_folder_stopped_resumed_pruned(self):
        """PRUNE-07: a folder transfer stopped with a partial in its staging folder and resumed
        keeps its record (the same id), is published once and is pruned."""
        answers = self._spy_publications()
        record_id = self._queue_pack()
        staging = self._record_dir("Pack")
        self._jobs("Pack")
        partial = self._stage_partial("Pack", "e1.mkv", 4)
        self._cycle()
        self._jobs()
        for _ in range(3):
            self._cycle()
            self.assertEqual(record_id, self._record("Pack")["id"])
            self.assertTrue(os.path.isfile(partial))
            self.assertFalse(os.path.lexists(self._path("Pack")))
        self._queue_release("Pack", AUTO)
        self.assertEqual(record_id, self._record("Pack")["id"])
        self.mock_lftp_manager.queue.assert_called_with("Pack", True, staging)
        self._jobs("Pack")
        self._stage("Pack", PACK)
        self._cycle()
        self._jobs()
        self._until_published("Pack")
        self.assertEqual(record_id, self._record("Pack")["id"])
        self.assertEqual([], [m for m in self._messages("info")
                              if m.startswith("Ownership record for 'Pack' retired")])
        self._publish_and_prune(answers)

    def test_empty_folder_stopped_at_zero_requeued_pruned(self):
        """PRUNE-07: a folder transfer stopped before the first byte, with only an empty
        sub-folder in its staging folder, loses its record on two idle checks; queuing it again
        makes a fresh record (a new id) that is published once and pruned."""
        answers = self._spy_publications()
        first_id = self._queue_pack()
        os.makedirs(os.path.join(self._staged_release(), "sub"))
        self._cycle()
        self._cycle()
        self.assertIsNone(self._record("Pack"))
        self.assertFalse(os.path.lexists(self._path("Pack")))
        self._queue_release("Pack", AUTO)
        self.assertIsNotNone(self._record("Pack"))
        self.assertNotEqual(first_id, self._record("Pack")["id"])
        self._jobs("Pack")
        self._stage("Pack", PACK)
        self._cycle()
        self._publish_and_prune(answers)

    def test_empty_folder_requeued_between_checks_lifecycle_pruned(self):
        """PRUNE-07: a transfer queued again between the two idle checks goes through
        submitted-unobserved, a listed job, the release and scans started after it with the
        same record id all the way, is published once and is pruned."""
        record_id = self._queue_pack()
        # lftp made an empty sub-folder and was stopped before the first byte.
        self._jobs("Pack")
        os.makedirs(os.path.join(self._staged_release(), "sub"))
        self._cycle()
        self._jobs()
        # The first idle check.
        self._cycle()
        self.assertEqual(record_id, self._record("Pack")["id"])
        self._queue_release("Pack", AUTO)
        self.assertEqual(record_id, self._record("Pack")["id"])
        infos_before = len(self._messages("info"))
        answers = self._spy_publications()
        try:
            # Steps 1 and 2: submitted and not yet observed.
            self.mock_lftp_manager.submitted_unobserved_file_names.return_value = ["Pack"]
            for _ in range(2):
                self._cycle()
                self.assertEqual(record_id, self._record("Pack")["id"])
            # Step 3: listed job, a partial in the staging folder.
            self.mock_lftp_manager.submitted_unobserved_file_names.return_value = []
            self._jobs("Pack")
            self._stage_partial("Pack", "e1.mkv", 4)
            self._cycle()
            self.assertEqual(record_id, self._record("Pack")["id"])
            # Step 4: still listed; lftp renames the temp file to the final name.
            self._stage("Pack", PACK)
            self._cycle()
            self.assertEqual(record_id, self._record("Pack")["id"])
            self.assertFalse(self._record("Pack")["complete"])
            # Step 5: released; this cycle's seedbox scan did not start after the release.
            self._jobs()
            self._cycle()
            self.assertEqual(record_id, self._record("Pack")["id"])
            self.assertFalse(self._record("Pack")["complete"])
            self.assertNotIn(("Pack", PUBLISHED), answers)
            # Step 6: a seedbox scan that started after the release.
            self._cycle()
            self.assertEqual(record_id, self._record("Pack")["id"])
            self.assertTrue(self._record("Pack")["complete"])
        finally:
            self.mock_lftp_manager.submitted_unobserved_file_names.return_value = []
        self._publish_and_prune(answers)
        abandoned = [m for m in self._messages("info")[infos_before:] if "abandoned" in m and "Pack" in m]
        self.assertEqual([], abandoned)

    # --- hand-made folders where an abandoned transfer was (PRUNE-02) ----------

    def _assert_hand_copy_never_pruned(self, leave_behind, record_kept):
        """Abandon a folder transfer with leave_behind(release folder in staging) left in its
        staging folder. The downloads folder holds nothing of it; the person then makes Pack/
        and Pack/e1.mkv there by hand. The copy is never recorded and never pruned, a later
        queue is refused as a collision, and its bytes are unchanged.

        record_kept: whether the leftovers keep the claim for a resume (anything that is not
        an empty folder tree within the walk limits does) or the idle rule retires it.
        """
        record_id = self._queue_pack()
        leave_behind(self._staged_release())
        self._cycles(2)
        self.assertFalse(os.path.lexists(self._path("Pack")))
        if record_kept:
            self.assertEqual(record_id, self._own().record_id("Pack"))
        else:
            self.assertIsNone(self._record("Pack"))
        self._place("Pack/e1.mkv", 10)
        before = self._snapshot("Pack/e1.mkv")
        self._cycles(4)
        self._not_owned("Pack", "e1.mkv")
        record = self._record("Pack")
        if record_kept:
            self.assertEqual(record_id, record["id"])
            self.assertFalse(record["complete"])
            self.assertEqual({}, record["files"])
        else:
            self.assertIsNone(record)
        submissions = self.mock_lftp_manager.queue.call_count
        callback = self._command(Action.QUEUE, "Pack")
        self._assert_refused(callback, 409)
        self.assertEqual(COLLISION_ERROR.format("Pack"), callback.on_failure.call_args.args[0])
        self.assertEqual(submissions, self.mock_lftp_manager.queue.call_count)
        self._import("e1.mkv")
        self._fire("Pack")
        self._assert_not_deleted("Pack/e1.mkv")
        if not record_kept:
            self.assertIsNone(self._record("Pack"))
            self.assertIn(_skip_line("Pack", "no SeedSyncarr ownership record"), self._skips("Pack"))
        self.assertEqual(before, self._snapshot("Pack/e1.mkv"))

    def test_empty_folder_hand_placed_not_pruned(self):
        """An abandoned folder transfer left an empty release folder in staging, then a hand copy
        of Pack/e1.mkv and an import: before staging the claim was kept, sealed on the hand
        copy, and the hand copy was deleted. Now the claim is retired and the copy is a stranger."""
        self._assert_hand_copy_never_pruned(lambda release: None, record_kept=False)

    def test_empty_folder_sub_folders_hand_placed_not_pruned(self):
        """The same with only empty sub-folders left in the staged release folder."""
        def leave_behind(release):
            os.makedirs(os.path.join(release, "Season 1", "Extras"))
            os.makedirs(os.path.join(release, "Sample"))
        self._assert_hand_copy_never_pruned(leave_behind, record_kept=False)

    def test_empty_folder_empty_leftovers_hand_placed_not_pruned(self):
        """The same with only empty lftp leftover files in the staged release folder: they keep
        the claim for a resume, and the claim never gains the hand copy."""
        def leave_behind(release):
            self._write(os.path.join(release, "e1.mkv" + Constants.LFTP_TEMP_FILE_SUFFIX), b"")
            self._write(os.path.join(release, "sub", "e2.mkv.lftp.lftp-pget-status"), b"")
        self._assert_hand_copy_never_pruned(leave_behind, record_kept=True)

    def test_empty_folder_depth_33_hand_placed_not_pruned(self):
        """A chain of 33 empty folders in the staged release folder is too deep to check to the
        end (production limits, nothing patched), so the claim is kept; it never gains the hand
        copy at the destination."""
        self._assert_hand_copy_never_pruned(
            lambda release: os.makedirs(os.path.join(release, *(["d"] * 33))), record_kept=True)

    def test_empty_folder_1001_siblings_hand_placed_not_pruned(self):
        """1,001 empty sub-folders in the staged release folder are too many to check to the end
        (production limits, nothing patched), so the claim is kept; it never gains the hand copy
        at the destination."""
        def leave_behind(release):
            for i in range(1001):
                os.makedirs(os.path.join(release, "s{:04d}".format(i)))
        self._assert_hand_copy_never_pruned(leave_behind, record_kept=True)

    def test_empty_folder_partial_in_staging_claim_kept(self):
        """A partial temp file in the staging folder is content: the record survives four idle
        feeds for a resume, and nothing reaches the downloads folder."""
        record_id = self._queue_pack()
        partial = self._stage_partial("Pack", "e1.mkv", 4)
        for _ in range(4):
            self._cycle()
            self.assertEqual(record_id, self._record("Pack")["id"])
        self.assertEqual(4, os.path.getsize(partial))
        self.assertFalse(os.path.lexists(self._path("Pack")))
        self._not_downloaded("Pack")

    # --- what the model never counts as Downloaded ------------------------------

    def test_real_model_never_downloaded_from_staging(self):
        """T-131.1-80: the full release staged and its publication blocked by a held
        reservation: over five feeds the row is never Downloaded and the downloaded list never
        gains the name. Once the reservation is free it is published."""
        self._queue_pack()
        self._stage("Pack", PACK)
        held = self.controller._Controller__root_reservations.acquire("Pack", "test")
        self.assertIsNotNone(held)
        try:
            for _ in range(5):
                self._cycle()
                self._not_downloaded("Pack")
                self.assertFalse(self._own().is_complete("Pack"))
                self.assertFalse(os.path.lexists(self._path("Pack")))
        finally:
            held.release()
        self._until_published("Pack")
        self._cycle()
        self.assertEqual(DL, self._state("Pack"))

    def test_real_model_extracted_release_pruned(self):
        """D-40: a published archive release is pruned only after its extraction outputs are
        recorded; while an extraction that can write into the folder is pending, pruning
        pauses (D-25, D-26)."""
        files = {"a.rar": 10, "e1.mkv": 10}
        self._owned_published("Pack", files)
        rid = self._own().record_id("Pack")
        self._place("Pack/v.mkv", 40)
        self._cycle()
        # Both video files imported: only ownership and extraction can hold the folder back.
        self._import("e1.mkv", "v.mkv")
        self.mock_file_op_manager.is_extraction_pending.return_value = True
        try:
            self._fire("Pack")
        finally:
            self.mock_file_op_manager.is_extraction_pending.return_value = False
        deferred = self._deferred("Pack")
        self.assertEqual(1, len(deferred))
        self.assertIn("extract", deferred[0])
        self.assertEqual([], self._skips("Pack"))
        self.mock_file_op_manager.delete_local.assert_not_called()
        # Before the outputs are recorded: not deleted.
        self._fire("Pack")
        self._assert_not_deleted("Pack/v.mkv", "Pack/e1.mkv")
        self.assertTrue(any("v.mkv" in m for m in self._skips("Pack")), self._skips("Pack"))
        result = ExtractCompletedResult(datetime.now(), "Pack", True)
        result.outputs = [self._ident("Pack/v.mkv")]
        result.sources = [self._ident("Pack/a.rar"), self._ident("Pack/e1.mkv")]
        result.ownership_id = rid
        result.sources_complete = True
        self.mock_file_op_manager.pop_completed_extractions.return_value = [result]
        try:
            self._cycle()
        finally:
            self.mock_file_op_manager.pop_completed_extractions.return_value = []
        self.assertIn("v.mkv", self._record("Pack")["extracted"])
        self._cycle()
        self._import("e1.mkv", "v.mkv")
        self._fire("Pack")
        self._assert_deleted_once("Pack")

    def test_real_model_unverified_full_size_copy_never_pruned(self):
        """D-51: a transfer that staged nothing with a hand copy of exactly the seedbox size at
        its destination becomes an unverified notice. Over five feeds the row is Held, never
        Downloaded, the downloaded list never gains the name, and import and fire delete
        nothing."""
        self._remote(MOVIE, 10)
        self._cycle()
        self._queue_release(MOVIE)
        self._place(MOVIE, 10)
        before = self._snapshot(MOVIE)
        self._cycles(2)
        self.assertEqual("unverified", self._own().phase(MOVIE))
        self.assertEqual({}, self._record(MOVIE)["files"])
        for _ in range(5):
            self._cycle()
            self.assertEqual(HELD, self._state(MOVIE))
            self._not_downloaded(MOVIE)
        self._import(MOVIE)
        self._fire(MOVIE)
        self.mock_file_op_manager.delete_local.assert_not_called()
        self._not_downloaded(MOVIE)
        self.assertEqual(before, self._snapshot(MOVIE))

    def test_real_model_staging_record_ignores_downloads_copy(self):
        """A transferring record with nothing staged yet (lftp lists the job) and a full-size
        hand copy at the destination: the downloads copy is not the transfer, and the row is
        never Downloaded over five feeds."""
        self._remote(MOVIE, 10)
        self._cycle()
        self._queue_release(MOVIE)
        self._jobs(MOVIE)
        self._place(MOVIE, 10)
        for _ in range(5):
            self._cycle()
            self.assertNotEqual(DL, self._state(MOVIE))
            self._not_downloaded(MOVIE)
            self.assertEqual("transferring", self._own().phase(MOVIE))
        self._not_owned(MOVIE, MOVIE)

    def test_real_model_published_record_survives_delayed_downloads_scan(self):
        """Plan review round 2, PRUNE-07: with an unrelated item already listed, a release
        queued, staged and published keeps its complete record over five feeds that carry no
        downloads scan started after the publication: the row stays Syncing and nothing is
        queued again. A fresh downloads scan makes it Downloaded, and it is pruned once after
        import; the unrelated item is untouched."""
        self._remote(OTHER, 3)
        self._place(OTHER, 3)
        self._remote(MOVIE, 10)
        self._cycle()
        self._queue_release(MOVIE)
        self._jobs(MOVIE)
        self._stage(MOVIE, 10)
        self._cycle()
        self._jobs()
        self._until_published(MOVIE)
        submissions = self.mock_lftp_manager.queue.call_count
        for _ in range(5):
            self._cycle(local_scan=False)
            record = self._record(MOVIE)
            self.assertIsNotNone(record)
            self.assertTrue(record["complete"])
            self.assertEqual(ModelFile.State.DOWNLOADING, self._state(MOVIE))
            self.assertEqual(submissions, self.mock_lftp_manager.queue.call_count)
        self._cycle()
        self.assertEqual(DL, self._state(MOVIE))
        self._import(MOVIE, OTHER)
        self._fire(MOVIE)
        self._fire(OTHER)
        self._assert_deleted_once(MOVIE)
        self.assertTrue(os.path.isfile(self._path(OTHER)))

    def test_real_model_import_before_publication_not_committed(self):
        """Plan review round 2: a staged partial, a colliding hand copy at the destination and an
        import for the name: the downloaded list never gains the name while the record is
        transferring. After the hand copy is removed and the full release is staged it is
        published, Downloaded, and only then committed and pruned after import."""
        self._remote(MOVIE, 10)
        self._cycle()
        self._queue_release(MOVIE)
        self._stage_partial(MOVIE, MOVIE, 4)
        self._place(MOVIE, 10)
        self._cycle()
        self._import(MOVIE)
        for _ in range(3):
            self._cycle()
            self.assertEqual("transferring", self._own().phase(MOVIE))
            self._not_downloaded(MOVIE)
        os.remove(self._path(MOVIE))
        self._stage(MOVIE, 10)
        for _ in range(8):
            self._cycle()
            if self._own().is_complete(MOVIE):
                break
            self.assertNotIn(MOVIE, self.persist.downloaded_file_names)
        self.assertTrue(self._own().is_complete(MOVIE))
        self._cycle()
        self.assertEqual(DL, self._state(MOVIE))
        self.assertIn(MOVIE, self.persist.downloaded_file_names)
        self._import(MOVIE)
        self._fire(MOVIE)
        self._assert_deleted_once(MOVIE)
