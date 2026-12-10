"""Staged releases that hold a symbolic link, at controller level (D-59).

The staging scans never follow a symbolic link: a link is one entry with its
own size, so the staged size shown for a release does not include anything
behind it, and a link cannot make the scan read outside the staging folder.

The hold itself is not new: the publisher's own check of staging refuses a
release that is or holds a link, and the record is Held with reason
staged_invalid ("Staged copy didn't match the seedbox"). These tests pin that
the hold still happens, that the release is never moved into the downloads
folder and that it is not queued again because of its smaller staged size.

A staged root of the wrong type (a link, or a regular file where a folder
release is expected) must not stop the model build when lftp lists a job for
the release and the seedbox does not list it (review WR-01 of 2026-12-06).
The tests of that case pin that every cycle builds a model, that nothing is
moved or queued, that the release is Held once lftp has let go of it, and that
the staged entry and whatever a link points to are left as they were.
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

    # -- a staged root of the wrong type under a listed lftp job (review WR-01) ----

    def _wrong_root(self, form):
        """Make the staged path of PACK a link to an outside folder ("link") or a regular
        file of 10 bytes ("file"). Returns the path and the outside folder (None for a file)."""
        self._ensure_record_dir(PACK)
        root = self._staged_file(PACK)
        if form == "link":
            outside = self._outside()
            os.symlink(outside, root)
            return root, outside
        self._write(root, 10)
        return root, None

    @staticmethod
    def _contents(folder):
        """The bytes of every regular file under folder, by relative path."""
        contents = {}
        for dirpath, _dirnames, filenames in os.walk(folder):
            for name in filenames:
                path = os.path.join(dirpath, name)
                if os.path.isfile(path) and not os.path.islink(path):
                    with open(path, "rb") as f:
                        contents[os.path.relpath(path, folder)] = f.read()
        return contents

    def _before(self, outside):
        if outside is None:
            return None
        return self._snapshot(outside), self._contents(outside)

    def _assert_left_as_it_was(self, root, outside, before):
        self.assertTrue(os.path.lexists(root))
        if outside is not None:
            self.assertTrue(os.path.islink(root))
            self.assertEqual(outside, os.readlink(root))
            self.assertEqual(before, (self._snapshot(outside), self._contents(outside)))
        else:
            self.assertTrue(os.path.isfile(root))
            self.assertFalse(os.path.islink(root))
            self.assertEqual(10, os.lstat(root).st_size)
            with open(root, "rb") as f:
                self.assertEqual(b"x" * 10, f.read())

    def _never_listed_scenario(self, form):
        # No seedbox listing gives the type: the record says folder
        self._seed(PACK, is_dir=True)
        root, outside = self._wrong_root(form)
        before = self._before(outside)
        self._jobs(PACK)

        with _fenced_scandir(self.dl):
            # Must not raise "Mismatch in is_dir between sources"
            self._cycles(5)

        # Not asserted: the row state while lftp lists the job (shown as syncing)
        row = self._row(PACK)
        self.assertTrue(row.is_dir)
        self.assertIsNone(row.local_size)
        self.assertEqual(os.lstat(root).st_size, row.staged_size)
        self.assertFalse(os.path.lexists(self._path(PACK)))
        self._assert_no_queue(PACK)

        self._jobs()
        with _fenced_scandir(self.dl):
            self._cycles(5)

        row = self._row(PACK)
        self.assertEqual(HELD, row.state)
        self.assertTrue(row.is_dir)
        # The seedbox never listed the release, so it was never checked: in this
        # scenario (a running controller, no saved check for the release) the
        # publisher reaches its check of the release root only with a seedbox
        # listing, and holds the release as source_gone. This is not a rule for
        # staged_invalid in general: the startup recovery and a publication with a
        # saved check can give that reason without a listing; neither is tested here.
        self.assertEqual("source_gone", row.staged_reason)
        self.assertEqual("transferring", self._record(PACK)["phase"])
        self.assertFalse(os.path.lexists(self._path(PACK)))
        self._assert_no_queue(PACK)
        self._assert_left_as_it_was(root, outside, before)

    def _held_first_scenario(self, form):
        self._remote(PACK, PACK_FILES)
        self._seed(PACK)
        root, outside = self._wrong_root(form)
        before = self._before(outside)

        with _fenced_scandir(self.dl):
            self._cycles(4)
        row = self._row(PACK)
        self.assertEqual(HELD, row.state)
        self.assertEqual("staged_invalid", row.staged_reason)

        self._remote_gone(PACK)
        self._jobs(PACK)
        with _fenced_scandir(self.dl):
            # Must not raise "Mismatch in is_dir between sources"
            self._cycles(5)

        # Not asserted: the row state while lftp lists the job (shown as syncing)
        self.assertEqual("staged_invalid", self._record(PACK)["held_reason"])
        self.assertFalse(os.path.lexists(self._path(PACK)))
        self._assert_no_queue(PACK)

        self._jobs()
        with _fenced_scandir(self.dl):
            self._cycle()
        row = self._row(PACK)
        self.assertEqual(HELD, row.state)
        self.assertEqual("staged_invalid", row.staged_reason)

        with _fenced_scandir(self.dl):
            self._cycles(5)
        row = self._row(PACK)
        # Only the state is pinned here: two seedbox scans without the release
        # replace the reason with source_gone (existing behaviour).
        # The owner ruled on 2026-12-07 (review WR-02 and IN-02): a release with
        # no saved check keeps source_gone, and a checked release whose staged
        # copy changed is held as staged_invalid (plan 131.1-42). This scenario
        # has no saved check, so only the state is pinned, as before.
        self.assertEqual(HELD, row.state)
        self.assertFalse(os.path.lexists(self._path(PACK)))
        self._assert_no_queue(PACK)
        self._assert_left_as_it_was(root, outside, before)

    def test_release_that_is_a_link_under_a_listed_folder_job_without_a_seedbox_listing_is_held(self):
        self._never_listed_scenario("link")

    def test_release_that_is_a_regular_file_under_a_listed_folder_job_without_a_seedbox_listing_is_held(self):
        self._never_listed_scenario("file")

    def test_held_release_that_is_a_link_keeps_its_hold_when_the_seedbox_copy_goes_while_a_job_is_listed(self):
        self._held_first_scenario("link")

    def test_held_release_that_is_a_regular_file_keeps_its_hold_when_the_seedbox_copy_goes_while_a_job_is_listed(self):
        self._held_first_scenario("file")
