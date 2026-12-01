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

These tests drive a real Controller with a real ModelBuilder and a real
state file (staged_scenario.StagedScenarioBase), without an auto-queue.
"""

import os
import shutil

from model import ModelFile
from tests.unittests.test_controller.staged_scenario import StagedScenarioBase

DEFAULT = ModelFile.State.DEFAULT
HELD = ModelFile.State.HELD

PARTIAL = "Partial.mkv"
HELD_NAME = "Held.mkv"
PUB = "Pub.mkv"
GONE = "Gone.mkv"
BACK = "Back.mkv"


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


class TestStagedRecordsOnEmptyDownloadsFolder(StagedScenarioBase):

    # Helpers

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
