"""Staged releases that hold a symbolic link, at controller level (D-59).

The staging scans never follow a symbolic link: a link is one entry with its
own size, so the staged size shown for a release does not include anything
behind it, and a link cannot make the scan read outside the staging folder.

The hold itself is not new: the publisher's own check of staging refuses a
release that is or holds a link, and the record is Held with reason
staged_invalid ("Staged copy didn't match the seedbox"). These tests pin that
the hold still happens, that the release is never moved into the downloads
folder and that it is not queued again because of its smaller staged size.
"""

import contextlib
import os
import shutil
import tempfile
from unittest.mock import patch

from model import ModelFile
from tests.unittests.test_controller.staged_scenario import StagedScenarioBase

HELD = ModelFile.State.HELD

MOVIE = "Movie.mkv"
PACK = "Pack"
PACK_FILES = {"e1.mkv": 6, "s/e2.mkv": 4}


@contextlib.contextmanager
def _fenced_scandir(allowed_root):
    """Within the block, os.scandir (as system.scanner sees it) raises AssertionError for any
    folder that does not resolve inside allowed_root. A descriptor argument is passed through."""
    real_scandir = os.scandir
    allowed = os.path.realpath(allowed_root)

    def fenced(path="."):
        if isinstance(path, int):
            return real_scandir(path)
        resolved = os.path.realpath(path)
        if resolved != allowed and not resolved.startswith(allowed + os.sep):
            raise AssertionError("scan left the staging folder: {}".format(resolved))
        return real_scandir(path)

    with patch("system.scanner.os.scandir", new=fenced):
        yield


class TestStagedSymlinks(StagedScenarioBase):
    def _outside(self):
        """A folder outside the downloads folder, holding a 4096-byte file."""
        outside = tempfile.mkdtemp(prefix="staged-symlinks-outside-")
        self.addCleanup(shutil.rmtree, outside, True)
        with open(os.path.join(outside, "big.bin"), "wb") as f:
            f.write(b"x" * 4096)
        return outside

    @staticmethod
    def _snapshot(folder):
        listing = []
        for dirpath, dirnames, filenames in os.walk(folder):
            for name in sorted(dirnames + filenames):
                path = os.path.join(dirpath, name)
                listing.append((os.path.relpath(path, folder), os.lstat(path).st_size))
        return sorted(listing)

    def test_folder_release_with_a_link_inside_is_held_sized_without_the_target_and_not_queued_again(self):
        outside = self._outside()
        remote_files = dict(PACK_FILES)
        # The seedbox scan follows links, so it lists what is behind one
        remote_files["extras/big.bin"] = 4096
        self._remote(PACK, remote_files)
        self._seed(PACK)
        self._stage(PACK, PACK_FILES)
        link = os.path.join(self._record_dir(PACK), PACK, "extras")
        os.symlink(outside, link)
        before = self._snapshot(outside)

        with _fenced_scandir(self.dl):
            self._cycles(5)

        row = self._row(PACK)
        self.assertEqual(HELD, row.state)
        self.assertEqual("staged_invalid", row.staged_reason)
        self.assertEqual(sum(PACK_FILES.values()) + os.lstat(link).st_size, row.staged_size)
        self.assertFalse(os.path.lexists(self._path(PACK)))
        self._assert_no_queue(PACK)
        self.assertEqual(before, self._snapshot(outside))

    def test_single_file_release_that_is_a_link_is_held(self):
        outside = self._outside()
        self._remote(MOVIE, 10)
        self._seed(MOVIE)
        self._ensure_record_dir(MOVIE)
        link = self._staged_file(MOVIE)
        os.symlink(os.path.join(outside, "big.bin"), link)

        with _fenced_scandir(self.dl):
            self._cycles(5)

        row = self._row(MOVIE)
        self.assertEqual(HELD, row.state)
        self.assertEqual("staged_invalid", row.staged_reason)
        self.assertEqual(os.lstat(link).st_size, row.staged_size)
        self.assertFalse(os.path.lexists(self._path(MOVIE)))
        self._assert_no_queue(MOVIE)

    def test_release_that_is_a_link_to_a_folder_is_held(self):
        """The seedbox scan follows the link and lists a folder; the staged scan lists one
        entry that is not a folder. The disagreement must not stop the model build."""
        outside = self._outside()
        self._remote(PACK, {"big.bin": 4096})
        self._seed(PACK)
        self._ensure_record_dir(PACK)
        link = self._staged_file(PACK)
        os.symlink(outside, link)

        with _fenced_scandir(self.dl):
            self._cycles(5)

        row = self._row(PACK)
        self.assertEqual(HELD, row.state)
        self.assertTrue(row.is_dir)
        self.assertEqual("staged_invalid", row.staged_reason)
        self.assertEqual(os.lstat(link).st_size, row.staged_size)
        self.assertFalse(os.path.lexists(self._path(PACK)))
        self._assert_no_queue(PACK)
