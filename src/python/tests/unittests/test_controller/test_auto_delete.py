import json
import pytest
import threading
from unittest.mock import ANY, MagicMock

from controller import Controller
from controller.controller_persist import ControllerPersist
from model import ModelFile, ModelError
from tests.unittests.test_controller.base import BaseControllerTestCase
from tests.unittests.test_controller.ownership_support import install_disk_mirror, seed_owned


class BaseAutoDeleteTestCase(BaseControllerTestCase):
    """Extends BaseControllerTestCase with auto-delete defaults and timer cleanup."""

    def setUp(self):
        super().setUp()
        self.mock_context.config.autodelete.enabled = True
        self.mock_context.config.autodelete.dry_run = False
        self.mock_context.config.autodelete.delay_seconds = 10
        # Re-create controller with auto-delete enabled
        self.controller = Controller(
            context=self.mock_context,
            persist=self.persist,
            webhook_manager=self.mock_webhook_manager,
            persist_callback=self.persist_callback,
            strict_persist_callback=self.strict_persist_callback,
        )
        # Auto-delete refuses to act on entries SeedSyncarr never downloaded
        # (evidence gate). Seed the canonical names used by these tests so
        # they exercise the guards/locks/coverage logic behind the gate.
        # When the deletion evidence is the ownership record, the records
        # seeded here (with a disk mirror reporting exactly what each record
        # lists) are that evidence; the downloaded seeding keeps the
        # import-recording path working.
        install_disk_mirror(self)
        for name in ("test_file.mkv", "Pack.S01", "single_file.mkv",
                     "toggle_file.mkv", "control_test.mkv", "shutdown_test.mkv",
                     "midcallback_test.mkv", "exit_test.mkv",
                     "model_lock_test.mkv", "lock_release_test.mkv"):
            self.persist.downloaded_file_names.add(name)
            seed_owned(self.persist, name, is_dir=(name == "Pack.S01"))

    def _logged(self, level):
        """Every message the controller logged at level, as str."""
        method = getattr(self.controller.logger, level)
        return [str(c.args[0]) for c in method.call_args_list if c.args]

    def _assert_deferred(self, name, reason_fragment):
        """The Timer deferred name with a reason containing reason_fragment."""
        hits = [m for m in self._logged("info")
                if m.startswith("Auto-delete deferred for '{}'".format(name)) and reason_fragment in m]
        self.assertTrue(hits, "Expected an 'Auto-delete deferred' INFO for '{}' naming '{}'".format(
            name, reason_fragment))

    def _assert_no_gate_stopped(self, name):
        """No evidence, ownership, deferral or give-up line was logged for name."""
        prefixes = tuple(p.format(name) for p in (
            "Auto-delete refused for '{}'", "Auto-delete skipped for '{}'",
            "Auto-delete deferred for '{}'", "Auto-delete given up for '{}'"))
        stopped = [m for level in ("info", "warning") for m in self._logged(level) if m.startswith(prefixes)]
        self.assertEqual([], stopped)

    def tearDown(self):
        # Cancel pending timers before stopping patches
        for timer in list(self.controller._Controller__pending_auto_deletes.values()):
            timer.cancel()
        self.controller._Controller__pending_auto_deletes.clear()
        super().tearDown()


class TestAutoDeleteScheduling(BaseAutoDeleteTestCase):
    """Test auto-delete scheduling from __schedule_auto_delete."""

    def test_pending_auto_deletes_initialized_empty(self):
        """Verify __pending_auto_deletes dict exists and starts empty."""
        self.assertEqual({}, self.controller._Controller__pending_auto_deletes)

    def test_schedule_creates_timer(self):
        """Verify scheduling creates a timer entry."""
        self.controller._Controller__schedule_auto_delete("test_file.mkv")
        self.assertIn("test_file.mkv", self.controller._Controller__pending_auto_deletes)
        timer = self.controller._Controller__pending_auto_deletes["test_file.mkv"]
        self.assertIsInstance(timer, threading.Timer)

    def test_schedule_timer_is_daemon(self):
        """Verify timer is a daemon thread (won't prevent process exit)."""
        self.controller._Controller__schedule_auto_delete("test_file.mkv")
        timer = self.controller._Controller__pending_auto_deletes["test_file.mkv"]
        self.assertTrue(timer.daemon)

    def test_schedule_cancels_existing_timer(self):
        """Verify re-scheduling cancels the old timer and creates a new one."""
        self.controller._Controller__schedule_auto_delete("test_file.mkv")
        old_timer = self.controller._Controller__pending_auto_deletes["test_file.mkv"]
        self.controller._Controller__schedule_auto_delete("test_file.mkv")
        new_timer = self.controller._Controller__pending_auto_deletes["test_file.mkv"]
        self.assertIsNot(old_timer, new_timer)
        # Old timer should be canceled
        self.assertTrue(old_timer.finished.is_set() or not old_timer.is_alive())

    def test_schedule_multiple_files(self):
        """Verify multiple files can have independent timers."""
        self.controller._Controller__schedule_auto_delete("file1.mkv")
        self.controller._Controller__schedule_auto_delete("file2.mkv")
        self.assertEqual(2, len(self.controller._Controller__pending_auto_deletes))
        self.assertIn("file1.mkv", self.controller._Controller__pending_auto_deletes)
        self.assertIn("file2.mkv", self.controller._Controller__pending_auto_deletes)


class TestAutoDeleteExecution(BaseAutoDeleteTestCase):
    """Test auto-delete execution (timer callback)."""

    def _make_safe_mock_file(self, state=ModelFile.State.DOWNLOADED, is_dir=False, children=None):
        """Helper: build a ModelFile mock that passes the state + pack guards."""
        mock_file = MagicMock(spec=ModelFile)
        mock_file.state = state
        mock_file.is_dir = is_dir
        mock_file.get_children.return_value = children or []
        return mock_file

    def test_execute_calls_delete_local(self):
        """Verify execution calls delete_local (not delete_remote)."""
        mock_file = self._make_safe_mock_file()
        self.controller._Controller__model.get_file = MagicMock(return_value=mock_file)

        self.controller._Controller__execute_auto_delete("test_file.mkv")

        self.mock_file_op_manager.delete_local.assert_called_once_with(mock_file, reservation=ANY)

    def test_execute_never_calls_delete_remote(self):
        """SAFETY: Verify execution NEVER calls delete_remote."""
        mock_file = self._make_safe_mock_file()
        self.controller._Controller__model.get_file = MagicMock(return_value=mock_file)

        self.controller._Controller__execute_auto_delete("test_file.mkv")

        self.mock_file_op_manager.delete_remote.assert_not_called()

    def test_execute_dry_run_does_not_delete(self):
        """Verify dry-run mode logs but does not delete."""
        self.mock_context.config.autodelete.dry_run = True
        # Dry-run is judged after the record gate and the content check, so
        # the item must be in the model like for a real deletion.
        mock_file = self._make_safe_mock_file()
        self.controller._Controller__model.get_file = MagicMock(return_value=mock_file)

        self.controller._Controller__execute_auto_delete("test_file.mkv")

        self.mock_file_op_manager.delete_local.assert_not_called()
        self.mock_file_op_manager.delete_remote.assert_not_called()
        self.assertIn("DRY-RUN: Would delete local file 'test_file.mkv'", self._logged("info"))

    def test_execute_disabled_skips_deletion(self):
        """Verify disabled config skips deletion even if timer fires."""
        self.mock_context.config.autodelete.enabled = False

        self.controller._Controller__execute_auto_delete("test_file.mkv")

        self.mock_file_op_manager.delete_local.assert_not_called()

    def test_execute_handles_model_error(self):
        """Verify ModelError is caught gracefully when file no longer exists."""
        self.controller._Controller__model.get_file = MagicMock(
            side_effect=ModelError("not found")
        )

        # Should not raise
        self.controller._Controller__execute_auto_delete("test_file.mkv")

        self.mock_file_op_manager.delete_local.assert_not_called()

    def test_execute_removes_from_pending_dict(self):
        """Verify execution removes file from pending dict."""
        mock_file = self._make_safe_mock_file()
        self.controller._Controller__model.get_file = MagicMock(return_value=mock_file)
        # Pre-populate pending dict
        self.controller._Controller__pending_auto_deletes["test_file.mkv"] = MagicMock()

        self.controller._Controller__execute_auto_delete("test_file.mkv")

        self.assertNotIn("test_file.mkv", self.controller._Controller__pending_auto_deletes)

    def test_execute_removes_from_pending_dict_even_on_error(self):
        """Verify pending dict cleanup happens even if ModelError occurs."""
        self.controller._Controller__model.get_file = MagicMock(
            side_effect=ModelError("not found")
        )
        self.controller._Controller__pending_auto_deletes["test_file.mkv"] = MagicMock()

        self.controller._Controller__execute_auto_delete("test_file.mkv")

        self.assertNotIn("test_file.mkv", self.controller._Controller__pending_auto_deletes)

    def test_execute_acquires_model_lock(self):
        """Verify auto-delete callback acquires model lock before reading model."""
        lock_was_held = []

        def check_lock(name):
            lock_was_held.append(self.controller._Controller__model_lock.locked())
            return self._make_safe_mock_file()

        self.controller._Controller__model.get_file = MagicMock(side_effect=check_lock)
        self.controller._Controller__execute_auto_delete("test_file.mkv")
        self.assertTrue(lock_was_held[0], "Model lock must be held during get_file in auto-delete")

    def test_execute_releases_lock_before_delete_local(self):
        """Verify model lock is released before calling delete_local (avoid blocking)."""
        lock_held_during_delete = []
        mock_file = self._make_safe_mock_file()
        self.controller._Controller__model.get_file = MagicMock(return_value=mock_file)

        def check_lock_on_delete(file, reservation=None):
            lock_held_during_delete.append(self.controller._Controller__model_lock.locked())

        self.mock_file_op_manager.delete_local.side_effect = check_lock_on_delete
        self.controller._Controller__execute_auto_delete("test_file.mkv")
        self.assertFalse(
            lock_held_during_delete[0],
            "Model lock must NOT be held during delete_local"
        )

    # --- State guard: skip deletion when root is in an active state -----------

    def _run_skip_on_root_state_test(self, state):
        """Helper: assert auto-delete is skipped when the root is in `state`."""
        mock_file = self._make_safe_mock_file(state=state)
        self.controller._Controller__model.get_file = MagicMock(return_value=mock_file)
        self.controller._Controller__execute_auto_delete("test_file.mkv")
        self.mock_file_op_manager.delete_local.assert_not_called()
        self._assert_deferred("test_file.mkv", "file is in state {}".format(str(state)))

    def test_execute_skips_when_root_is_downloading(self):
        self._run_skip_on_root_state_test(ModelFile.State.DOWNLOADING)

    def test_execute_skips_when_root_is_queued(self):
        self._run_skip_on_root_state_test(ModelFile.State.QUEUED)

    def test_execute_skips_when_root_is_extracting(self):
        self._run_skip_on_root_state_test(ModelFile.State.EXTRACTING)

    def test_execute_skips_when_root_is_deleted(self):
        self._run_skip_on_root_state_test(ModelFile.State.DELETED)

    def test_execute_proceeds_when_root_is_default(self):
        mock_file = self._make_safe_mock_file(state=ModelFile.State.DEFAULT)
        self.controller._Controller__model.get_file = MagicMock(return_value=mock_file)
        self.controller._Controller__execute_auto_delete("test_file.mkv")
        self.mock_file_op_manager.delete_local.assert_called_once_with(mock_file, reservation=ANY)

    def test_execute_proceeds_when_root_is_extracted(self):
        mock_file = self._make_safe_mock_file(state=ModelFile.State.EXTRACTED)
        self.controller._Controller__model.get_file = MagicMock(return_value=mock_file)
        self.controller._Controller__execute_auto_delete("test_file.mkv")
        self.mock_file_op_manager.delete_local.assert_called_once_with(mock_file, reservation=ANY)

    # --- Pack guard: skip deletion when any descendant is in an active state --

    def _make_child(self, name, state=ModelFile.State.DOWNLOADED, children=None, is_dir=None):
        child = MagicMock(spec=ModelFile)
        child.name = name
        child.state = state
        child.get_children.return_value = children or []
        # is_dir defaults to whether children were provided. MagicMock(spec=ModelFile)
        # would otherwise leave `is_dir` as a truthy MagicMock, breaking the coverage
        # guard's `not child.is_dir` leaf check.
        child.is_dir = is_dir if is_dir is not None else bool(children)
        return child

    def test_execute_skips_dir_when_direct_child_is_downloading(self):
        child = self._make_child("ep01.mkv", state=ModelFile.State.DOWNLOADING)
        mock_file = self._make_safe_mock_file(is_dir=True, children=[child])
        self.controller._Controller__model.get_file = MagicMock(return_value=mock_file)
        self.controller._Controller__execute_auto_delete("Pack.S01")
        self.mock_file_op_manager.delete_local.assert_not_called()
        self._assert_deferred("Pack.S01", "")

    def test_execute_skips_dir_when_direct_child_is_extracting(self):
        child = self._make_child("ep02.mkv", state=ModelFile.State.EXTRACTING)
        mock_file = self._make_safe_mock_file(is_dir=True, children=[child])
        self.controller._Controller__model.get_file = MagicMock(return_value=mock_file)
        self.controller._Controller__execute_auto_delete("Pack.S01")
        self.mock_file_op_manager.delete_local.assert_not_called()
        self._assert_deferred("Pack.S01", "")

    def test_execute_skips_dir_when_nested_child_is_queued(self):
        grandchild = self._make_child("sample.mkv", state=ModelFile.State.QUEUED)
        child = self._make_child("Samples", children=[grandchild])
        mock_file = self._make_safe_mock_file(is_dir=True, children=[child])
        self.controller._Controller__model.get_file = MagicMock(return_value=mock_file)
        self.controller._Controller__execute_auto_delete("Pack.S01")
        self.mock_file_op_manager.delete_local.assert_not_called()
        self._assert_deferred("Pack.S01", "")

    def test_execute_proceeds_dir_when_all_children_safe(self):
        child_a = self._make_child("ep01.mkv", state=ModelFile.State.DOWNLOADED)
        child_b = self._make_child("ep02.mkv", state=ModelFile.State.EXTRACTED)
        mock_file = self._make_safe_mock_file(is_dir=True, children=[child_a, child_b])
        self.controller._Controller__model.get_file = MagicMock(return_value=mock_file)
        self.controller._Controller__execute_auto_delete("Pack.S01")
        self.mock_file_op_manager.delete_local.assert_called_once_with(mock_file, reservation=ANY)


class TestAutoDeleteCoverageGuard(TestAutoDeleteExecution):
    """Phase 75 (GH #19): per-child coverage guard in __execute_auto_delete.

    Reuses _make_safe_mock_file and _make_child from TestAutoDeleteExecution.
    Seeds self.persist.imported_children directly to simulate webhook-driven
    per-child state (the webhook path itself is exercised in
    TestAutoDeleteIntegration).
    """

    def test_execute_proceeds_single_file_root_when_root_imported(self):
        """D-11: non-dir root bypasses the coverage guard entirely (single-file
        pass-through -- pre-PR-18 behavior preserved)."""
        mock_file = self._make_safe_mock_file(is_dir=False)
        self.controller._Controller__model.get_file = MagicMock(return_value=mock_file)
        self.persist.imported_file_names.add("single_file.mkv")
        # Intentionally NOT seeding imported_children -- single-file roots never
        # touch it (coverage check gated on file.is_dir == True).
        self.controller._Controller__execute_auto_delete("single_file.mkv")
        self.mock_file_op_manager.delete_local.assert_called_once_with(mock_file, reservation=ANY)

    def test_execute_proceeds_dir_when_all_video_children_imported(self):
        """D-08 full-coverage path: every on-disk video basename covered -> delete."""
        child_a = self._make_child("ep01.mkv")
        child_b = self._make_child("ep02.mkv")
        mock_file = self._make_safe_mock_file(is_dir=True, children=[child_a, child_b])
        self.controller._Controller__model.get_file = MagicMock(return_value=mock_file)
        self.persist.add_imported_child("Pack.S01", "ep01.mkv")
        self.persist.add_imported_child("Pack.S01", "ep02.mkv")
        self.controller._Controller__execute_auto_delete("Pack.S01")
        self.mock_file_op_manager.delete_local.assert_called_once_with(mock_file, reservation=ANY)

    def test_execute_skips_dir_when_one_video_child_missing(self):
        """D-08 partial-coverage path: one on-disk video missing from imported
        children -> skip + INFO log containing 'partial import' and the
        missing basename. This is the canonical GH #19 regression test."""
        child_a = self._make_child("ep01.mkv")
        child_b = self._make_child("ep02.mkv")
        mock_file = self._make_safe_mock_file(is_dir=True, children=[child_a, child_b])
        self.controller._Controller__model.get_file = MagicMock(return_value=mock_file)
        # Seed only ep01 -- ep02 is on disk but not imported
        self.persist.add_imported_child("Pack.S01", "ep01.mkv")

        self.controller._Controller__execute_auto_delete("Pack.S01")

        self.mock_file_op_manager.delete_local.assert_not_called()
        # Verify the D-16 log phrasing
        logged_messages = [
            str(call) for call in self.controller.logger.info.call_args_list
        ]
        partial_hits = [m for m in logged_messages if "partial import" in m and "Pack.S01" in m]
        self.assertTrue(partial_hits, "Expected 'partial import' INFO log for 'Pack.S01'")
        missing_hits = [m for m in logged_messages if "ep02.mkv" in m]
        self.assertTrue(missing_hits, "Expected missing basename 'ep02.mkv' in log")

    def test_execute_proceeds_dir_when_non_video_files_uncovered(self):
        """D-10: non-allowlisted extensions (.nfo, .txt) are ignored by the
        coverage guard. Only .mkv must be covered for delete to proceed."""
        child_video = self._make_child("ep01.mkv")
        child_nfo = self._make_child("ep01.nfo")
        child_sample = self._make_child("sample.txt")
        mock_file = self._make_safe_mock_file(
            is_dir=True,
            children=[child_video, child_nfo, child_sample],
        )
        self.controller._Controller__model.get_file = MagicMock(return_value=mock_file)
        # Only the video is covered -- .nfo and .txt are out of the allowlist
        self.persist.add_imported_child("Pack.S01", "ep01.mkv")

        self.controller._Controller__execute_auto_delete("Pack.S01")

        self.mock_file_op_manager.delete_local.assert_called_once_with(mock_file, reservation=ANY)

    def test_execute_proceeds_dir_when_no_imported_children_entry_legacy(self):
        """D-14 grandfather: root tracked in imported_file_names but absent
        from imported_children (pre-upgrade state) -> delete proceeds."""
        child_a = self._make_child("ep01.mkv")
        mock_file = self._make_safe_mock_file(is_dir=True, children=[child_a])
        self.controller._Controller__model.get_file = MagicMock(return_value=mock_file)
        # Populate imported_file_names (root tracked) but NOT imported_children
        self.persist.imported_file_names.add("Pack.S01")
        self.assertNotIn("Pack.S01", self.persist.imported_children)

        self.controller._Controller__execute_auto_delete("Pack.S01")

        self.mock_file_op_manager.delete_local.assert_called_once_with(mock_file, reservation=ANY)

    def test_execute_clears_imported_children_after_delete(self):
        """D-04: after successful delete, the per-root entry is removed from
        imported_children to keep persist small and avoid stale data."""
        child_a = self._make_child("ep01.mkv")
        mock_file = self._make_safe_mock_file(is_dir=True, children=[child_a])
        self.controller._Controller__model.get_file = MagicMock(return_value=mock_file)
        self.persist.add_imported_child("Pack.S01", "ep01.mkv")
        self.assertIn("Pack.S01", self.persist.imported_children)

        self.controller._Controller__execute_auto_delete("Pack.S01")

        self.mock_file_op_manager.delete_local.assert_called_once_with(mock_file, reservation=ANY)
        self.assertNotIn("Pack.S01", self.persist.imported_children)

    def test_execute_coverage_check_is_case_insensitive(self):
        """Case-insensitive matching: imported_children stored lowercase,
        on-disk basename may be mixed case -- delete still proceeds."""
        child_mixed_case = self._make_child("Ep01.MKV")
        mock_file = self._make_safe_mock_file(is_dir=True, children=[child_mixed_case])
        self.controller._Controller__model.get_file = MagicMock(return_value=mock_file)
        # Stored as lowercase (what the controller writes via matched_name.lower())
        self.persist.add_imported_child("Pack.S01", "ep01.mkv")

        self.controller._Controller__execute_auto_delete("Pack.S01")

        self.mock_file_op_manager.delete_local.assert_called_once_with(mock_file, reservation=ANY)


class TestAutoDeletePersistRehydration(TestAutoDeleteExecution):
    """D-20: partial-coverage state survives JSON round-trip (restart)."""

    def test_imported_children_partial_coverage_survives_restart(self):
        """Seed partial coverage, round-trip through to_str/from_str, replace
        the controller's persist with the rehydrated copy, and confirm
        Timer-fire still skips -- proving persist rehydration works."""
        # Seed the original persist
        self.persist.imported_file_names.add("Pack.S01")
        self.persist.add_imported_child("Pack.S01", "ep01.mkv")
        # Round-trip
        serialized = self.persist.to_str()
        rehydrated = ControllerPersist.from_str(serialized, max_tracked_files=100)
        # Swap the controller's persist for the rehydrated copy
        self.controller._Controller__persist = rehydrated
        # Confirm the rehydrated persist contains the seeded state
        self.assertIn("Pack.S01", rehydrated.imported_children)
        self.assertIn("ep01.mkv", rehydrated.imported_children["Pack.S01"])
        # Now run Timer-fire with an on-disk pack containing BOTH ep01 and ep02
        child_a = self._make_child("ep01.mkv")
        child_b = self._make_child("ep02.mkv")
        mock_file = self._make_safe_mock_file(is_dir=True, children=[child_a, child_b])
        self.controller._Controller__model.get_file = MagicMock(return_value=mock_file)

        self.controller._Controller__execute_auto_delete("Pack.S01")

        # ep02 was not in the persisted imported_children -> partial coverage -> skip
        self.mock_file_op_manager.delete_local.assert_not_called()
        self.assertTrue([m for m in self._logged("info") if "partial import" in m and "ep02.mkv" in m])


class TestAutoDeleteDuplicateBasenameGuard(TestAutoDeleteExecution):
    """Delete-time guard: a pack in which two or more distinct video paths
    share a basename (case-insensitive) is never auto-deleted, because one
    imported basename cannot prove every copy was imported (D-05).

    The guard applies regardless of persisted coverage, including legacy
    records that read as fully covered (D-07) and the no-entry grandfather
    path (D-14). Only video files count (D-05a).
    """

    def _two_disc_pack(self, name1="movie.mkv", name2="movie.mkv"):
        disc1 = self._make_child("Disc1", children=[self._make_child(name1)])
        disc2 = self._make_child("Disc2", children=[self._make_child(name2)])
        mock_file = self._make_safe_mock_file(is_dir=True, children=[disc1, disc2])
        self.controller._Controller__model.get_file = MagicMock(return_value=mock_file)
        return mock_file

    def _assert_duplicate_skip_logged(self):
        """The duplicate-basename guard, not an earlier gate, stopped the delete."""
        self.assertTrue([m for m in self._logged("warning")
                         if m.startswith("Auto-delete skipped for 'Pack.S01'")
                         and "appear at more than one path" in m])

    def test_duplicate_video_basenames_block_delete_despite_legacy_full_coverage(self):
        """D-07: a pre-1.7.4 persist whose imported_children[root] already
        holds the duplicated basename reads as fully covered; the guard must
        still prevent the delete."""
        legacy = ControllerPersist.from_str(json.dumps({
            "downloaded": ["Pack.S01"],
            "extracted": [],
            "stopped": [],
            "imported": ["Pack.S01"],
            "imported_children": {"Pack.S01": ["movie.mkv"]},
        }), max_tracked_files=100)
        # AutoDeleteManager holds its own persist reference; swap both or the
        # coverage check would read the empty shared persist and take the
        # grandfather path instead of the legacy record.
        self.controller._Controller__persist = legacy
        self.controller._Controller__auto_delete_mgr._persist = legacy
        self.assertIn(
            "movie.mkv",
            [c.lower() for c in legacy.imported_children["Pack.S01"].as_list()],
        )
        self._two_disc_pack()

        self.controller._Controller__execute_auto_delete("Pack.S01")

        self.mock_file_op_manager.delete_local.assert_not_called()
        self._assert_duplicate_skip_logged()

    def test_duplicate_video_basenames_block_delete_without_imported_children_entry(self):
        """D-14 grandfather: no per-root imported_children entry would normally
        treat the pack as fully imported; duplicate video basenames still
        block the delete."""
        self.persist.imported_file_names.add("Pack.S01")
        self.assertNotIn("Pack.S01", self.persist.imported_children)
        self._two_disc_pack()

        self.controller._Controller__execute_auto_delete("Pack.S01")

        self.mock_file_op_manager.delete_local.assert_not_called()
        self._assert_duplicate_skip_logged()

    def test_duplicate_video_basenames_case_insensitive(self):
        """D-05: basenames are compared case-insensitively, so Disc1/Movie.MKV
        and Disc2/movie.mkv are duplicates."""
        self._two_disc_pack(name1="Movie.MKV", name2="movie.mkv")
        self.persist.add_imported_child("Pack.S01", "movie.mkv")

        self.controller._Controller__execute_auto_delete("Pack.S01")

        self.mock_file_op_manager.delete_local.assert_not_called()
        self._assert_duplicate_skip_logged()

    def test_duplicate_non_video_basenames_do_not_block_delete(self):
        """D-05a: repeated subtitle or metadata basenames (per-episode
        Subs/<ep>/English.srt, per-disc info.nfo) never contribute to coverage
        and must not block a fully covered pack."""
        ep01 = self._make_child("ep01.mkv")
        ep02 = self._make_child("ep02.mkv")
        subs = self._make_child("Subs", children=[
            self._make_child("E01", children=[self._make_child("English.srt")]),
            self._make_child("E02", children=[self._make_child("English.srt")]),
        ])
        disc1 = self._make_child("Disc1", children=[self._make_child("info.nfo")])
        disc2 = self._make_child("Disc2", children=[self._make_child("info.nfo")])
        mock_file = self._make_safe_mock_file(
            is_dir=True, children=[ep01, ep02, subs, disc1, disc2],
        )
        self.controller._Controller__model.get_file = MagicMock(return_value=mock_file)
        self.persist.add_imported_child("Pack.S01", "ep01.mkv")
        self.persist.add_imported_child("Pack.S01", "ep02.mkv")

        self.controller._Controller__execute_auto_delete("Pack.S01")

        self.mock_file_op_manager.delete_local.assert_called_once_with(mock_file, reservation=ANY)


class TestAutoDeleteShutdown(BaseAutoDeleteTestCase):
    """Test timer cleanup on controller exit."""

    def test_exit_cancels_all_pending_timers(self):
        """Verify exit() cancels all pending auto-delete timers."""
        # Schedule some timers
        self.controller._Controller__schedule_auto_delete("file1.mkv")
        self.controller._Controller__schedule_auto_delete("file2.mkv")
        self.assertEqual(2, len(self.controller._Controller__pending_auto_deletes))

        # Mark as started so exit() runs cleanup
        self.controller._Controller__started = True

        self.controller.exit()

        self.assertEqual(0, len(self.controller._Controller__pending_auto_deletes))

    def test_exit_without_pending_timers(self):
        """Verify exit() works cleanly with no pending timers."""
        self.controller._Controller__started = True

        # Should not raise
        self.controller.exit()

        self.assertEqual(0, len(self.controller._Controller__pending_auto_deletes))


class TestAutoDeleteIntegration(BaseAutoDeleteTestCase):
    """Test auto-delete scheduling triggered from check_webhook_imports via process()."""

    def _make_controller_started(self):
        """Helper: set __started flag and configure no-op model update mocks."""
        self.controller._Controller__started = True
        self.mock_scan_manager.pop_latest_results.return_value = (None, None, None)
        self.mock_lftp_manager.status.return_value = None
        self.mock_file_op_manager.pop_extract_statuses.return_value = None
        self.mock_file_op_manager.pop_completed_extractions.return_value = []
        self.mock_model_builder.has_changes.return_value = False

    def test_webhook_import_triggers_auto_delete_schedule(self):
        """Verify webhook import detection schedules auto-delete when enabled."""
        self._make_controller_started()
        # Add file to model
        f = ModelFile("test_file.mkv", False)
        f.remote_size = 1000
        self.controller._Controller__model.add_file(f)
        # Webhook manager reports import
        self.mock_webhook_manager.process.return_value = [("test_file.mkv", "test_file.mkv")]

        self.controller.process()

        self.assertIn("test_file.mkv", self.controller._Controller__pending_auto_deletes)

    def test_webhook_import_no_schedule_when_disabled(self):
        """Verify webhook import does NOT schedule auto-delete when disabled."""
        self._make_controller_started()
        self.mock_context.config.autodelete.enabled = False
        # Add file to model
        f = ModelFile("test_file.mkv", False)
        f.remote_size = 1000
        self.controller._Controller__model.add_file(f)
        self.mock_webhook_manager.process.return_value = [("test_file.mkv", "test_file.mkv")]

        self.controller.process()

        self.assertEqual(0, len(self.controller._Controller__pending_auto_deletes))


class TestAutoDeleteToggleDuringTimer(TestAutoDeleteExecution):
    """COVLOW-01: regression tests proving the auto-delete callback honors a config
    toggle (enabled or dry_run) flipped DURING a live threading.Timer window.

    These tests arm a REAL threading.Timer via __schedule_auto_delete, use a
    threading.Event handshake to guarantee the flip lands strictly before the live
    callback re-reads config (no schedule->flip race), join the pending timer, and
    assert deletion is suppressed (negative tests) or fires (positive control).

    The Event handshake makes correctness STRUCTURAL, not timing-dependent:
    real_execute cannot run before the flip is applied, even on a slow/preempted runner.
    """

    def _run_gated_timer(self, flip):
        """Deterministic Event-handshake real-Timer helper for COVLOW-01 tests.

        Installs a wrapper around __execute_auto_delete BEFORE scheduling so the
        Timer captures it. The wrapper blocks on a threading.Event until the test
        thread applies the flip (or no-op) and signals — guaranteeing the flip lands
        strictly before the live callback reads config.

        The gate FAILS CLOSED: if the event is not set within the wait timeout, the
        wrapper sets self._gate_timed_out = True and returns WITHOUT calling
        real_execute, so a hung test thread surfaces as a deterministic failure rather
        than a vacuous pass.

        Returns mock_file so the positive control can assert against it.
        """
        # Step 0: Reset the per-run gate flag so a stale True from a prior test method
        # on the same instance does not leak (setUp recreates the controller, not self).
        self._gate_timed_out = False

        # Step 1: Short delay — convenience only, correctness does NOT depend on it.
        self.mock_context.config.autodelete.delay_seconds = 0.05

        # Step 2: Wire a safe file so the enabled+non-dry-run path WOULD reach delete_local.
        mock_file = self._make_safe_mock_file()
        self.controller._Controller__model.get_file = MagicMock(return_value=mock_file)

        # Step 3: Capture the real bound callback BEFORE replacing it.
        real_execute = self.controller._Controller__execute_auto_delete

        # Step 4: Build the Event-gated wrapper.
        callback_may_proceed = threading.Event()

        def gated_execute(file_name, *args):
            # *args forwards the Timer's lifecycle epoch to the real callback.
            gate_opened = callback_may_proceed.wait(timeout=5)
            if not gate_opened:
                # Gate timed out — fail closed: do NOT call real_execute.
                self._gate_timed_out = True
                return
            real_execute(file_name, *args)

        # Install BEFORE scheduling so the Timer captures gated_execute as its callback.
        self.controller._Controller__execute_auto_delete = gated_execute

        # Step 5: Arm the real timer; read it back out of the pending dict.
        self.controller._Controller__schedule_auto_delete("toggle_file.mkv")
        timer = self.controller._Controller__pending_auto_deletes["toggle_file.mkv"]

        # Step 6: Apply the flip (or no-op) on the TEST thread.
        # gated_execute is blocked on callback_may_proceed, so the timer-thread
        # callback CANNOT have read config yet — flip is guaranteed to land first.
        flip()

        # Step 7: Release the callback. The wrapper now proceeds into real_execute
        # which re-reads the (already-flipped) config.
        callback_may_proceed.set()

        # Step 8: Join and verify the callback actually ran.
        timer.join(timeout=5)
        self.assertFalse(timer.is_alive(), "Timer thread did not complete within 5s")
        self.assertFalse(
            getattr(self, "_gate_timed_out", False),
            "Event gate timed out — the real callback was aborted before the config re-read; "
            "test setup is wrong"
        )

        return mock_file

    @pytest.mark.timeout(10)
    def test_disabled_flip_during_timer_window_skips_delete(self):
        """COVLOW-01 (a): flip enabled True->False during live-Timer window suppresses deletion.

        Proves __execute_auto_delete (controller.py:839-843) re-reads config when the
        Timer fires, honoring a mid-window toggle. The mandatory log assertion confirms
        the live callback reached the enabled re-read branch (not just that the thread
        ended without calling delete_local).
        """
        mock_file = self._run_gated_timer(  # noqa: F841
            flip=lambda: setattr(self.mock_context.config.autodelete, "enabled", False)
        )

        # Deletion must be suppressed.
        self.mock_file_op_manager.delete_local.assert_not_called()
        self.mock_file_op_manager.delete_remote.assert_not_called()

        # MANDATORY: the live callback must have reached the enabled re-read branch
        # (controller.py:839-843) — not just ended without calling delete_local.
        logged = [str(c) for c in self.controller.logger.info.call_args_list]
        self.assertTrue(
            [m for m in logged if "feature was disabled" in m],
            "Expected 'feature was disabled' INFO log from the live callback "
            "(controller.py:841) — proves the callback reached the enabled re-read branch"
        )

    @pytest.mark.timeout(10)
    def test_dry_run_flip_during_timer_window_skips_delete(self):
        """COVLOW-01 (b): flip dry_run False->True during live-Timer window suppresses deletion.

        Proves __execute_auto_delete (controller.py:846-850) re-reads config when the
        Timer fires, honoring a mid-window dry_run toggle. The mandatory log assertion
        confirms the live callback reached the dry_run re-read branch.
        """
        mock_file = self._run_gated_timer(  # noqa: F841
            flip=lambda: setattr(self.mock_context.config.autodelete, "dry_run", True)
        )

        # Deletion must be suppressed.
        self.mock_file_op_manager.delete_local.assert_not_called()
        self.mock_file_op_manager.delete_remote.assert_not_called()

        # MANDATORY: the live callback must have reached the dry_run re-read branch
        # (controller.py:846-850) — not just ended without calling delete_local.
        logged = [str(c) for c in self.controller.logger.info.call_args_list]
        self.assertTrue(
            [m for m in logged if "DRY-RUN: Would delete" in m],
            "Expected 'DRY-RUN: Would delete' INFO log from the live callback "
            "(controller.py:848) — proves the callback reached the dry_run re-read branch"
        )

    @pytest.mark.timeout(10)
    def test_no_flip_during_timer_window_deletes(self):
        """COVLOW-01 (c) POSITIVE CONTROL: no flip -> deletion fires through live-Timer path.

        Proves the SAME Event-gated real-Timer path genuinely reaches delete_local when
        config stays enabled + non-dry-run. Without this, the two negative assert_not_called
        results cannot prove the config re-read caused the suppression (F3 non-vacuity).
        """
        mock_file = self._run_gated_timer(flip=lambda: None)

        # Positive control: deletion MUST be called.
        self.mock_file_op_manager.delete_local.assert_called_once_with(mock_file, reservation=ANY)


class TestAutoDeleteShutdownGuard(BaseAutoDeleteTestCase):
    """BUG-03 criterion #2: synchronous shutdown-guard regression tests.

    Proves that a fired auto-delete callback that encounters a set
    __shutdown_event performs no model read (entry guard) and, even when
    shutdown begins mid-callback after the entry guard, performs no
    imported_children.pop and no delete_local dispatch (final-commit guard
    serialized under __auto_delete_lock).

    All tests invoke __execute_auto_delete DIRECTLY and SYNCHRONOUSLY — no
    threading.Timer, no gate Event reused from TestAutoDeleteToggleDuringTimer.
    A short-circuiting entry guard never reaches a gated wrapper body; reusing
    the gate would either hang or false-pass.
    """

    def _make_safe_mock_file(self, state=ModelFile.State.DOWNLOADED, is_dir=False, children=None):
        """Build a ModelFile mock that passes all state + pack guards."""
        mock_file = MagicMock(spec=ModelFile)
        mock_file.state = state
        mock_file.is_dir = is_dir
        mock_file.get_children.return_value = children or []
        return mock_file

    # ------------------------------------------------------------------ #
    # Test A — entry guard: event set BEFORE invocation                   #
    # ------------------------------------------------------------------ #

    def test_a_entry_guard_no_delete_when_shutdown_set_before_invoke(self):
        """BUG-03 criterion #2 Test A (entry guard).

        Set __shutdown_event BEFORE calling __execute_auto_delete.
        Asserts: delete_local is NOT called AND imported_children entry for
        the file is NOT popped.

        RED: fails before Task 2 lands (__shutdown_event attribute absent
        → AttributeError, or guard absent → delete still dispatched).
        GREEN: entry guard returns early → no delete, no pop.
        """
        file_name = "shutdown_test.mkv"
        mock_file = self._make_safe_mock_file()
        self.controller._Controller__model.get_file = MagicMock(return_value=mock_file)

        # Seed imported_children so we can assert the pop does NOT happen.
        self.persist.add_imported_child(file_name, "ep01.mkv")
        self.assertIn(file_name, self.persist.imported_children)

        # Set shutdown event BEFORE entry — simulates callback firing after
        # exit() has already set the event.
        self.controller._Controller__shutdown_event.set()

        self.controller._Controller__execute_auto_delete(file_name)

        # Guard: no dispatch against a stopped subsystem.
        self.mock_file_op_manager.delete_local.assert_not_called()
        self.mock_file_op_manager.delete_remote.assert_not_called()
        # Guard: no persist mutation when suppressed (criterion #2).
        self.assertIn(
            file_name,
            self.persist.imported_children,
            "imported_children must NOT be popped when shutdown suppresses auto-delete",
        )

    # ------------------------------------------------------------------ #
    # Test B — mid-callback / pre-commit guard                            #
    # ------------------------------------------------------------------ #

    def test_b_final_commit_guard_no_delete_when_shutdown_set_mid_callback(self):
        """BUG-03 criterion #2 Test B (final-commit guard).

        Shutdown begins AFTER the entry guard passes but BEFORE the final
        commit step.  Uses a side_effect on model.get_file to inject the
        shutdown signal in the middle of the __model_lock work — after the
        entry window, before the lock-serialized commit block.

        Asserts: delete_local is NOT called AND imported_children is NOT
        popped — proving the FINAL guard (not the entry guard) is responsible
        for suppression.

        RED: fails before Task 2 lands (final-commit guard absent →
        delete_local still called after model lock released).
        GREEN: final-commit guard under __auto_delete_lock fires → return,
        no pop, no dispatch.
        """
        file_name = "midcallback_test.mkv"
        mock_file = self._make_safe_mock_file()

        # Seed imported_children so we can assert no pop on suppression.
        self.persist.add_imported_child(file_name, "ep01.mkv")
        self.assertIn(file_name, self.persist.imported_children)

        # Side-effect: called during __model_lock work.  Sets the shutdown
        # event and returns the normal file value so all model-path guards
        # pass — the ONLY thing that should suppress delete is the final
        # commit guard that runs after __model_lock releases.
        def set_event_and_return(name):
            self.controller._Controller__shutdown_event.set()
            return mock_file

        self.controller._Controller__model.get_file = MagicMock(
            side_effect=set_event_and_return
        )

        self.controller._Controller__execute_auto_delete(file_name)

        # Final-commit guard must prevent dispatch.
        self.mock_file_op_manager.delete_local.assert_not_called()
        self.mock_file_op_manager.delete_remote.assert_not_called()
        # No gate ahead of the final commit stopped it: the shutdown re-check did.
        self._assert_no_gate_stopped(file_name)
        # No persist mutation (criterion #2: no pop when suppressed).
        self.assertIn(
            file_name,
            self.persist.imported_children,
            "imported_children must NOT be popped when final-commit guard suppresses",
        )

    # ------------------------------------------------------------------ #
    # Test C — positive control                                           #
    # ------------------------------------------------------------------ #

    def test_c_positive_control_delete_fires_when_no_shutdown(self):
        """BUG-03 criterion #2 Test C (positive control).

        __shutdown_event is NEVER set.  Asserts: delete_local is called
        exactly once with the eligible file AND imported_children entry is
        popped.  Proves the guards are what suppresses A and B — not some
        other code path.

        Must PASS both before and after Task 2 (guard code never activates).
        """
        file_name = "control_test.mkv"
        mock_file = self._make_safe_mock_file()
        self.controller._Controller__model.get_file = MagicMock(return_value=mock_file)

        # Seed imported_children to verify the pop DOES happen on normal delete.
        self.persist.add_imported_child(file_name, "ep01.mkv")
        self.assertIn(file_name, self.persist.imported_children)

        # Event never set — normal execution path.
        self.controller._Controller__execute_auto_delete(file_name)

        # Positive control: delete must fire.
        self.mock_file_op_manager.delete_local.assert_called_once_with(mock_file, reservation=ANY)
        # And the per-child entry must be cleaned up.
        self.assertNotIn(
            file_name,
            self.persist.imported_children,
            "imported_children must be popped on a normal (non-suppressed) auto-delete",
        )

    # ------------------------------------------------------------------ #
    # Test D — criterion #1 verify-only: no timer armed after exit()     #
    # ------------------------------------------------------------------ #

    @pytest.mark.timeout(10)
    def test_d_criterion1_no_timer_armed_after_exit(self):
        """BUG-03 criterion #1 (verify-only per D-01): no timer remains armed
        after exit().

        Schedules a real auto-delete timer via the production
        __schedule_auto_delete path (long delay so it never fires), calls
        exit(), and asserts both that the pending dict is empty and that the
        timer itself is no longer alive.

        This pins the already-shipped cancel-on-exit behaviour from Phase 101
        Plan 05 — no new production code is required or expected to make this
        test pass.
        """
        file_name = "exit_test.mkv"

        # Use a very long delay so the timer cannot fire during the test.
        self.mock_context.config.autodelete.delay_seconds = 300

        # Schedule via the production path to arm a real Timer.
        self.controller._Controller__schedule_auto_delete(file_name)
        timer = self.controller._Controller__pending_auto_deletes[file_name]
        self.assertTrue(timer.is_alive(), "Timer must be alive before exit()")

        # Mark started so exit() runs cleanup.
        self.controller._Controller__started = True

        self.controller.exit()

        # Criterion #1: no timer armed after exit().
        self.assertEqual(
            {},
            self.controller._Controller__pending_auto_deletes,
            "Pending auto-deletes dict must be empty after exit()",
        )
        # timer.cancel() sets the internal finished Event synchronously, so
        # finished.is_set() is the reliable "was cancelled" signal.  The
        # thread may still be technically alive for a brief moment after cancel
        # (it takes a scheduler tick for the wait() call to unblock), so we
        # prefer the canonical finished.is_set() check over is_alive().
        self.assertTrue(
            timer.finished.is_set(),
            "Timer.finished must be set after exit() (timer was cancelled)",
        )


class TestAutoDeleteModelLockSerialization(BaseAutoDeleteTestCase):
    """Code-review fix (102-02): regression test pinning that imported_children.pop
    in the final-commit block of __execute_auto_delete executes while __model_lock
    is held, not only under __auto_delete_lock.

    Context: Phase 102 plan 01's BUG-03 fix moved the pop OUT of __model_lock and
    INTO __auto_delete_lock to apply the shutdown-event guard. This is thread-unsafe
    because every other accessor of imported_children (add_imported_child at
    controller.py:804, the BFS-limit pop at ~928, the coverage-guard read at ~938)
    holds __model_lock. __execute_auto_delete runs on a daemon threading.Timer thread
    concurrently with add_imported_child on the controller process() thread; without
    __model_lock serialization both threads can mutate the same OrderedDict without
    exclusion, causing structural corruption or wrong coverage results.

    The correct lock order is __model_lock THEN __auto_delete_lock (nested):
    exit() takes ONLY __auto_delete_lock (never __model_lock), so acquiring
    __model_lock first cannot deadlock against exit().

    RED: fails against the Phase-102-plan-01 code where pop is ONLY under
         __auto_delete_lock — __model_lock.locked() is False at pop call time.
    GREEN: passes after the fix nests __auto_delete_lock inside __model_lock —
           __model_lock.locked() is True at pop call time.
    """

    def _make_safe_mock_file(self, state=ModelFile.State.DOWNLOADED, is_dir=False, children=None):
        """Build a ModelFile mock that passes all state + pack guards."""
        mock_file = MagicMock(spec=ModelFile)
        mock_file.state = state
        mock_file.is_dir = is_dir
        mock_file.get_children.return_value = children or []
        return mock_file

    def test_imported_children_pop_holds_model_lock(self):
        """Regression: imported_children.pop in the final-commit block must execute
        while __model_lock is held — not only under __auto_delete_lock.

        Mechanism: replaces imported_children.pop with a wrapper whose side_effect
        asserts __model_lock.locked() is True at call time. Because the test is
        synchronous and single-threaded, locked() returning True means the current
        (and only) thread holds the lock — i.e. we are inside a `with __model_lock:`
        context. In the buggy code the pop runs after __model_lock was released;
        locked() returns False and the inner assertEqual fails.

        Also asserts:
        - The pop wrapper was called exactly once (the pop DOES run on the positive path).
        - delete_local was called exactly once (dispatch still fires, lock held correctly).
        """
        file_name = "model_lock_test.mkv"
        mock_file = self._make_safe_mock_file()
        self.controller._Controller__model.get_file = MagicMock(return_value=mock_file)

        # Seed a child entry so the pop has something to remove and the call is
        # unambiguously from the final-commit path (not from the BFS-limit path at
        # ~928 which also calls pop and which IS already under __model_lock).
        self.persist.add_imported_child(file_name, "ep01.mkv")
        self.assertIn(file_name, self.persist.imported_children)

        # Capture the real OrderedDict.pop before replacing it.
        real_pop = self.persist.imported_children.pop
        pop_call_count = []
        model_lock_held_at_pop = []

        def asserting_pop(key, *args):
            # Record whether __model_lock is held at the moment pop is called.
            model_lock_held_at_pop.append(
                self.controller._Controller__model_lock.locked()
            )
            pop_call_count.append(1)
            return real_pop(key, *args)

        self.persist.imported_children.pop = asserting_pop

        # Shutdown event NOT set — take the full positive path to reach the
        # final-commit block where the pop runs.
        self.controller._Controller__execute_auto_delete(file_name)

        # The pop wrapper must have been called exactly once (the final-commit pop).
        self.assertEqual(
            1,
            len(pop_call_count),
            "imported_children.pop must be called exactly once on the positive path",
        )
        # Core assertion: __model_lock was held when pop executed.
        # FAILS in Phase-102-plan-01 code (pop is only under __auto_delete_lock).
        # PASSES after the fix (pop nested inside with __model_lock:).
        self.assertTrue(
            model_lock_held_at_pop[0],
            "__model_lock must be held during imported_children.pop in the final-commit "
            "block — it is NOT under the current (buggy) code, allowing a concurrent "
            "add_imported_child on the process() thread to race the pop without exclusion.",
        )
        # Positive-path invariants: dispatch still fires and entry was cleared.
        self.mock_file_op_manager.delete_local.assert_called_once_with(mock_file, reservation=ANY)
        self.assertNotIn(file_name, self.persist.imported_children)

    def test_delete_local_is_outside_model_lock(self):
        """Confirm that delete_local is dispatched OUTSIDE __model_lock (must still
        hold after the fix; ensures the fix does not accidentally hold __model_lock
        across the subprocess-spawning delete_local call, which would starve model
        updates on the controller process() thread).

        Reuses the existing TestAutoDeleteExecution.test_execute_releases_lock_before_delete_local
        semantics but lives here so the model-lock serialization class is self-contained.
        """
        file_name = "lock_release_test.mkv"
        mock_file = self._make_safe_mock_file()
        self.controller._Controller__model.get_file = MagicMock(return_value=mock_file)

        lock_held_during_delete = []

        def check_lock_on_delete(file, reservation=None):
            lock_held_during_delete.append(
                self.controller._Controller__model_lock.locked()
            )

        self.mock_file_op_manager.delete_local.side_effect = check_lock_on_delete

        self.controller._Controller__execute_auto_delete(file_name)

        self.assertFalse(
            lock_held_during_delete[0],
            "__model_lock must NOT be held during delete_local (it spawns a subprocess; "
            "holding the lock would starve model updates on the controller thread)",
        )


class TestAutoDeleteDownloadedGate(BaseAutoDeleteTestCase):
    """Auto-delete must refuse to act on any entry SeedSyncarr never downloaded.

    Incident 2026-08-21: Sonarr imports from /data/torrents/iplayer (a
    directory owned by another application) matched model children under the
    'iplayer' root; auto-delete then deleted the entire directory. Membership
    in downloaded_file_names is the required evidence.
    """

    def _make_safe_mock_file(self, state=ModelFile.State.DOWNLOADED, is_dir=False, children=None):
        mock_file = MagicMock(spec=ModelFile)
        mock_file.state = state
        mock_file.is_dir = is_dir
        mock_file.get_children.return_value = children or []
        return mock_file

    def test_execute_refuses_when_not_downloaded(self):
        mock_file = self._make_safe_mock_file()
        self.controller._Controller__model.get_file = MagicMock(return_value=mock_file)
        self.assertNotIn("iplayer", self.persist.downloaded_file_names)

        self.controller._Controller__execute_auto_delete("iplayer")

        self.mock_file_op_manager.delete_local.assert_not_called()
        self.assertIn(
            "Auto-delete skipped for 'iplayer': no SeedSyncarr ownership record; local copy left in place",
            self._logged("info"))

    def test_execute_proceeds_when_downloaded(self):
        mock_file = self._make_safe_mock_file()
        self.controller._Controller__model.get_file = MagicMock(return_value=mock_file)
        self.persist.downloaded_file_names.add("test_file.mkv")
        seed_owned(self.persist, "test_file.mkv")

        self.controller._Controller__execute_auto_delete("test_file.mkv")

        self.mock_file_op_manager.delete_local.assert_called_once_with(mock_file, reservation=ANY)


class TestWebhookImportEvidenceGate(BaseAutoDeleteTestCase):
    """Webhook imports are only recorded (and auto-delete armed) for releases
    with download evidence: either already in downloaded_file_names, or a
    complete local copy of a remote release (which is then committed).

    Incident 2026-08-21: an import matched under a root SeedSyncarr never
    downloaded ('iplayer'); recording it armed auto-delete for a foreign dir.
    """

    def _process_with_import(self, root_name, matched_name=None):
        self.controller._Controller__started = True
        self.mock_scan_manager.pop_latest_results.return_value = (None, None, None)
        self.mock_lftp_manager.status.return_value = None
        self.mock_file_op_manager.pop_extract_statuses.return_value = None
        self.mock_file_op_manager.pop_completed_extractions.return_value = []
        self.mock_model_builder.has_changes.return_value = False
        self.mock_webhook_manager.process.return_value = [
            (root_name, matched_name or root_name)
        ]
        self.controller.process()

    def test_import_refused_without_evidence(self):
        # Local-only dir (iplayer analog): no remote copy, not downloaded.
        f = ModelFile("iplayer", True)
        f.local_size = 1000
        self.controller._Controller__model.add_file(f)

        self._process_with_import("iplayer")

        self.assertNotIn("iplayer", self.persist.imported_file_names)
        self.assertNotIn("iplayer", self.controller._Controller__pending_auto_deletes)

    def test_import_refused_for_remote_only_file_not_downloaded(self):
        # Remote-only file that was never transferred: no evidence.
        f = ModelFile("release.mkv", False)
        f.remote_size = 1000
        self.controller._Controller__model.add_file(f)

        self._process_with_import("release.mkv")

        self.assertNotIn("release.mkv", self.persist.imported_file_names)
        self.assertNotIn("release.mkv", self.controller._Controller__pending_auto_deletes)

    def test_import_recorded_when_already_downloaded(self):
        f = ModelFile("release.mkv", False)
        f.remote_size = 1000
        self.controller._Controller__model.add_file(f)
        self.persist.downloaded_file_names.add("release.mkv")
        seed_owned(self.persist, "release.mkv")

        self._process_with_import("release.mkv")

        self.assertIn("release.mkv", self.persist.imported_file_names)
        self.assertIn("release.mkv", self.controller._Controller__pending_auto_deletes)

    def test_import_with_complete_local_copy_commits_and_records(self):
        # Transfer evidence at import time: remote release fully present
        # locally. Committed to downloaded and the import recorded, covering
        # the race where Sonarr imports before the next model build commits.
        f = ModelFile("release.mkv", False)
        f.remote_size = 1000
        f.local_size = 1000
        self.controller._Controller__model.add_file(f)
        # The copy is SeedSyncarr's own transfer; the import commit itself
        # never creates an ownership record.
        seed_owned(self.persist, "release.mkv")

        self._process_with_import("release.mkv")

        self.assertIn("release.mkv", self.persist.downloaded_file_names)
        self.assertIn("release.mkv", self.persist.imported_file_names)
        self.assertIn("release.mkv", self.controller._Controller__pending_auto_deletes)
