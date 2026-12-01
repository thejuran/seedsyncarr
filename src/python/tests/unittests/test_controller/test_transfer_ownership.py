"""
Contract tests for TransferOwnership, the single writer of ownership records.

A transfer is SeedSyncarr's own only when it was claimed while nothing
occupied its name in the downloads folder, written into a private staging
folder and published from there: the files recorded as owned are the ones
captured in staging, moved into the downloads folder with a no-replace move.
Anything found in the downloads folder is never recorded. These tests run the
collaborator against a real temporary downloads folder and a real
ControllerPersist, and build owned releases through the real publication
steps.
"""

import collections
import contextlib
import copy
import itertools
import os
import shutil
import tempfile
import threading
import unittest
import uuid
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from common import Constants
from controller import staged_publish, transfer_ownership
from controller.controller_persist import ControllerPersist
from controller.staged_publish import StagedPublisher
from system import SystemScanner
from controller.transfer_ownership import (
    ClaimResult, TransferOwnership,
    REASON_NO_RECORD, REASON_INCOMPLETE, REASON_LOCAL_MISSING, REASON_UNREADABLE,
    REASON_TOO_MANY, REASON_REPLACED, REASON_UNOWNED_PREFIX, REASON_CHANGED_PREFIX,
    TRANSIENT_REASONS,
)

from tests.unittests.test_controller.ownership_support import seed_legacy_owned
from tests.unittests.test_controller.staging_support import staged_path


HOUR = 3600.0
THRESHOLD = 100.0
IDENT_FIELDS = ("size", "mtime_ns", "ino", "dev")
CAUSE_LOCAL_GONE = "local copy no longer present"
CAUSE_ABSENT = "gone from seedbox and local folder"
CAUSE_ABANDONED = "transfer abandoned before writing anything"
CAUSE_UNVERIFIED = "nothing staged; the copy in the downloads folder is not recorded"

# Entry budget of the capture of a staged release in these tests.
CAPTURE_NODE_LIMIT = 1000

# The files lftp can leave next to a single-file destination, in probe order:
# the temp file, the segment-status file of a transfer into the temp file, and
# the segment-status file of a transfer without a temp file.
LEFTOVER_SUFFIXES = (".lftp", ".lftp.lftp-pget-status", ".lftp-pget-status")
LEFTOVER_SIZES = (("empty", b""), ("partial", b"x" * 4))

# Names lftp gives the leftovers of a file it writes inside a release folder.
FOLDER_LEFTOVER_NAMES = ("e1.mkv.lftp", "e1.mkv.lftp.lftp-pget-status", "e1.mkv.lftp-pget-status")

# The real functions, captured before any test patches them.
_REAL_OPEN = os.open
_REAL_CLOSE = os.close
_REAL_SCANDIR = os.scandir


def _entry_limit(value):
    """Patch the folder walk's entry limit (referenced through the module)."""
    return patch.object(transfer_ownership, "_EMPTY_PROBE_MAX_ENTRIES", value, create=True)


def _depth_limit(value):
    """Patch the folder walk's depth limit (referenced through the module)."""
    return patch.object(transfer_ownership, "_EMPTY_PROBE_MAX_DEPTH", value, create=True)



def _open_swapping(sub_path, target_path):
    """
    os.open side effect that swaps a sub-folder for a link while the walk runs.

    The first time "sub" is opened relative to a parent descriptor, the real
    folder at sub_path is removed and a symbolic link to target_path is put in
    its place; then the real open runs with the same arguments.
    """
    state = {"swapped": False}

    def fake(path, flags, *args, **kwargs):
        if not state["swapped"] and path == "sub" and kwargs.get("dir_fd") is not None:
            state["swapped"] = True
            os.rmdir(sub_path)
            os.symlink(target_path, sub_path)
        return _REAL_OPEN(path, flags, *args, **kwargs)
    return fake


def _scandir_failing_after_first():
    """os.scandir side effect: the first listing is real, every later one raises."""
    calls = {"n": 0}

    def fake(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] > 1:
            raise OSError("sub-folder listing failed")
        return _REAL_SCANDIR(*args, **kwargs)
    return fake


class _DescriptorLog:
    """Notes every descriptor opened through os.open and closed through os.close."""

    def __init__(self, open_fn=None):
        self.opened = []
        self.closed = []
        self._open_fn = open_fn or _REAL_OPEN

    def open(self, *args, **kwargs):
        fd = self._open_fn(*args, **kwargs)
        self.opened.append(fd)
        return fd

    def close(self, fd):
        self.closed.append(fd)
        return _REAL_CLOSE(fd)


class BaseTransferOwnershipTestCase(unittest.TestCase):
    """Shared fixture: a temporary downloads folder, a real persist, a mock logger."""

    def setUp(self):
        self.parent = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.parent, True)
        self.tmp = os.path.join(self.parent, "downloads")
        os.mkdir(self.tmp)
        self.context = MagicMock()
        self.context.config.lftp.local_path = self.tmp
        self.persist = ControllerPersist(max_tracked_files=100)
        self.logger = MagicMock()
        self.persist_callback = MagicMock()
        self.own = TransferOwnership(self.context, self.persist, self.logger,
                                     persist_callback=self.persist_callback)

    # Helpers

    def _path(self, rel):
        return os.path.join(self.tmp, *rel.split("/"))

    def _write(self, rel, data=b"x" * 10):
        path = self._path(rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(data)
        return path

    def _messages(self, level):
        method = getattr(self.logger, level)
        return [str(c.args[0]) for c in method.call_args_list if c.args]

    @staticmethod
    def _ident(path):
        st = os.lstat(path)
        return {"path": path, "size": st.st_size, "mtime_ns": st.st_mtime_ns,
                "ino": st.st_ino, "dev": st.st_dev}

    def _stored(self, ident):
        result = {field: ident[field] for field in IDENT_FIELDS}
        result["run"] = self.own._run_id
        return result

    @staticmethod
    def _record(complete=False, files=None):
        return {"id": uuid.uuid4().hex, "claimed_at": 1.0, "is_dir": True,
                "complete": complete, "files": files or {}, "extracted": {},
                "absent_since": None}

    # Staging and publication through the real primitives

    def _staging_path(self, name, *parts):
        """<downloads>/.seedsyncarr-transferring/<record id of name>/<parts...>."""
        return staged_path(self.tmp, self.own.record_id(name), *parts)

    @staticmethod
    def _write_at(path, data=b"x" * 10):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(data)
        return path

    def _claim_staging(self, name="Pack", is_dir=True):
        """A FRESH claim of name with its (empty) staging folder created; returns the record id."""
        self.assertTrue(self.own.ensure_staging_root())
        self.assertEqual(ClaimResult.FRESH, self.own.claim(name, is_dir))
        self.assertIsNotNone(self.own.ensure_staging_dir(name))
        return self.own.record_id(name)

    def _stage(self, name="Pack", files=("e1.mkv",), is_dir=True):
        """
        Claim name FRESH, create its staging folder and write the release into it.

        files is a sequence of paths below the release folder (10 bytes
        each) or a map of such paths to their bytes; for a single-file
        release it holds the release name only. Returns the record id.
        """
        record_id = self._claim_staging(name, is_dir)
        contents = files if isinstance(files, dict) else {rel: b"x" * 10 for rel in files}
        if not is_dir:
            self.assertEqual([name], list(contents))
            self._write_at(self._staging_path(name, name), contents[name])
            return record_id
        os.mkdir(self._staging_path(name, name))
        for rel, data in contents.items():
            self._write_at(self._staging_path(name, name, *rel.split("/")), data)
        return record_id

    def _stage_folders(self, name, *folders, files=None):
        """A staged folder release holding the given sub-folders (and files, a map of path to bytes)."""
        record_id = self._stage(name, files or {})
        for rel in folders:
            os.makedirs(self._staging_path(name, name, *rel.split("/")))
        return record_id

    @contextlib.contextmanager
    def _chain(self, name):
        """(downloads fd, record folder fd) of name's staging folder, opened through the trusted chain."""
        fds = []
        try:
            fds.append(staged_publish.open_downloads_dir(self.tmp))
            fds.append(staged_publish.open_staging_root(fds[0]))
            fds.append(staged_publish.open_record_dir(fds[1], self.own.record_id(name)))
            yield fds[0], fds[2]
        finally:
            for fd in reversed(fds):
                _REAL_CLOSE(fd)

    def _capture(self, name="Pack"):
        """capture_staged_tree of name's staged release, as the publisher captures it."""
        is_dir = self.persist.ownership_get(name)["is_dir"]
        with self._chain(name) as (_dl_fd, rec_fd):
            return staged_publish.capture_staged_tree(rec_fd, name, is_dir, CAPTURE_NODE_LIMIT)

    def _move_staged(self, name="Pack"):
        """
        Capture the staged release, begin its publication and move it into the
        downloads folder with the no-replace move; returns the captured identities.
        The record is left in phase publishing.
        """
        tree = self._capture(name)
        self.assertTrue(tree.ok, tree.problem)
        self.assertTrue(self.own.begin_publication(name, tree.files))
        with self._chain(name) as (dl_fd, rec_fd):
            staged_publish.no_replace_rename(rec_fd, name, dl_fd, name)
        return tree.files

    def _finish_publication(self, name="Pack"):
        """Complete a publishing record and confirm it; returns what confirm_completion answered."""
        self.assertTrue(self.own.complete_publication(name))
        return self.own.confirm_completion(name)

    def _publish(self, name="Pack", files=("e1.mkv",), is_dir=True):
        """
        An owned, completed release on disk, built by real publication: claim,
        staging folder, staged files, captured identities, begin, no-replace
        move, complete and confirm. Returns the captured identities.
        """
        self._stage(name, files, is_dir)
        identities = self._move_staged(name)
        self._finish_publication(name)
        self.assertEqual("published", self.own.phase(name))
        return identities

    def _owned_pack(self, name="Pack", files=("e1.mkv",)):
        self._publish(name, files)

    def _incomplete_with_partial(self, name="Pack"):
        """A transferring record with a partial lftp file in its staging folder; returns the record id."""
        return self._stage(name, {"e1.mkv.lftp": b"x" * 10})

    def _reconcile(self, present, now, own=None, **overrides):
        args = {"remote_scan_ok": True, "local_scan_ok": True,
                "local_listing_nonempty": True, "in_flight": set(),
                "absence_threshold": THRESHOLD}
        args.update(overrides)
        return (own or self.own).reconcile(present=present, now=now, **args)

    def _absent_since(self, name="Pack"):
        return self.persist.ownership_get(name)["absent_since"]

    def _symlink_outside(self, rel, kind):
        """A symbolic link at rel to a target outside the downloads folder (or none)."""
        path = self._path(rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        target = os.path.join(self.parent, "target-" + uuid.uuid4().hex)
        if kind == "file":
            with open(target, "wb"):
                pass
        elif kind == "folder":
            os.mkdir(target)
        os.symlink(target, path)
        return path

    def _fifo(self, rel):
        path = self._path(rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        os.mkfifo(path)
        return path


class TestTransferOwnershipClaim(BaseTransferOwnershipTestCase):
    """Claim decisions: FRESH only when nothing occupies the destination (D-01, D-02, D-05, D-16, D-41)."""

    def test_claim_fresh_when_destination_absent(self):
        for name, is_dir in (("Pack", True), ("a.mkv", False)):
            with self.subTest(name=name):
                self.assertEqual(ClaimResult.FRESH, self.own.claim(name, is_dir))
                record = self.persist.ownership_get(name)
                self.assertEqual("transferring", record["phase"])
                self.assertFalse(record["complete"])
                self.assertEqual(is_dir, record["is_dir"])
                self.assertEqual({}, record["files"])
                self.assertEqual({}, record["pending_files"])
                self.assertIsNone(record["held_reason"])
                # The claim probes the destination only; the staging folder is
                # made afterwards by ensure_staging_dir.
                self.assertFalse(os.path.lexists(self.own.staging_dir(name)))
                self.assertFalse(os.path.lexists(self._path(name)))

    def test_claim_unowned_over_existing_file(self):
        for name, is_dir in (("Pack", True), ("a.mkv", False)):
            with self.subTest(name=name):
                self._write(name)
                self.assertEqual(ClaimResult.UNOWNED, self.own.claim(name, is_dir))
                self.assertFalse(self.own.has_record(name))
        self.assertFalse(os.path.lexists(os.path.join(self.tmp, Constants.TRANSFER_STAGING_DIR_NAME)))

    def test_claim_fresh_dir_missing(self):
        self.assertEqual(ClaimResult.FRESH, self.own.claim("Pack", True))
        record = self.persist.ownership_get("Pack")
        self.assertIsNotNone(record)
        self.assertFalse(record["complete"])
        self.assertTrue(record["is_dir"])
        self.assertRegex(record["id"], r"^[0-9a-f]{32}$")
        self.assertEqual({}, record["files"])

    def test_claim_unowned_over_empty_folder(self):
        """Any existing entry is a collision, an empty folder included (D-41)."""
        os.mkdir(self._path("Pack"))
        self.assertEqual(ClaimResult.UNOWNED, self.own.claim("Pack", True))
        self.assertFalse(self.own.has_record("Pack"))
        self.assertEqual([], os.listdir(self._path("Pack")))

    def test_claim_fresh_file_root_nothing_present(self):
        self.assertEqual(ClaimResult.FRESH, self.own.claim("a.mkv", False))
        self.assertFalse(self.persist.ownership_get("a.mkv")["is_dir"])

    def test_claim_mixed_pack_dir_with_content_no_record(self):
        self._write("Pack/e1.mkv")
        self.assertEqual(ClaimResult.UNOWNED, self.own.claim("Pack", True))
        self.assertFalse(self.own.has_record("Pack"))

    def test_claim_hand_placed_file_no_record(self):
        self._write("a.mkv")
        self.assertEqual(ClaimResult.UNOWNED, self.own.claim("a.mkv", False))
        self.assertFalse(self.own.has_record("a.mkv"))

    def test_claim_inflight_at_upgrade_lftp_temp(self):
        self._write("a.mkv.lftp")
        self.assertEqual(ClaimResult.UNOWNED, self.own.claim("a.mkv", False))
        self.assertFalse(self.own.has_record("a.mkv"))

    def test_claim_inflight_at_upgrade_pget_status(self):
        self._write("a.mkv.lftp-pget-status")
        self.assertEqual(ClaimResult.UNOWNED, self.own.claim("a.mkv", False))
        self.assertFalse(self.own.has_record("a.mkv"))

    def test_claim_unowned_over_leftover_temp_file(self):
        """An lftp leftover beside the name is a collision even when it is empty (D-41)."""
        for i, suffix in enumerate(LEFTOVER_SUFFIXES):
            with self.subTest(suffix=suffix):
                name = "e{}.mkv".format(i)
                self._write(name + suffix, data=b"")
                self.assertEqual(ClaimResult.UNOWNED, self.own.claim(name, False))
                self.assertFalse(self.own.has_record(name))

    def test_claim_leftover_temp_partial_unowned(self):
        for i, suffix in enumerate(LEFTOVER_SUFFIXES):
            with self.subTest(suffix=suffix):
                name = "p{}.mkv".format(i)
                self._write(name + suffix, data=b"x" * 4)
                self.assertEqual(ClaimResult.UNOWNED, self.own.claim(name, False))
                self.assertFalse(self.own.has_record(name))

    def test_claim_leftover_temp_not_regular_unowned(self):
        """A symlink (dangling, or to an empty file), a directory or a FIFO under a
        leftover name is content, never "nothing written"."""
        empty_target = os.path.join(self.parent, "empty")
        with open(empty_target, "wb"):
            pass
        kinds = ("dangling", "to_empty", "directory", "fifo")
        for i, (suffix, kind) in enumerate(itertools.product(LEFTOVER_SUFFIXES, kinds)):
            with self.subTest(suffix=suffix, kind=kind):
                name = "s{}.mkv".format(i)
                path = self._path(name + suffix)
                if kind == "dangling":
                    os.symlink(os.path.join(self.parent, "nowhere"), path)
                elif kind == "to_empty":
                    os.symlink(empty_target, path)
                elif kind == "directory":
                    os.mkdir(path)
                else:
                    os.mkfifo(path)
                self.assertEqual(ClaimResult.UNOWNED, self.own.claim(name, False))
                self.assertFalse(self.own.has_record(name))

    def test_claim_leftover_temp_empty_with_final_name_unowned(self):
        self._write("a.mkv")
        self._write("a.mkv.lftp", data=b"")
        self.assertEqual(ClaimResult.UNOWNED, self.own.claim("a.mkv", False))
        self.assertFalse(self.own.has_record("a.mkv"))

    def test_claim_hand_placed_dangling_symlink(self):
        os.symlink(os.path.join(self.parent, "nowhere"), self._path("a.mkv"))
        self.assertEqual(ClaimResult.UNOWNED, self.own.claim("a.mkv", False))
        self.assertFalse(self.own.has_record("a.mkv"))

    def test_claim_hand_placed_symlinked_empty_dir(self):
        target = os.path.join(self.parent, "elsewhere")
        os.mkdir(target)
        os.symlink(target, self._path("Pack"))
        self.assertEqual(ClaimResult.UNOWNED, self.own.claim("Pack", True))
        self.assertFalse(self.own.has_record("Pack"))

    def test_claim_resume_incomplete_record_kept(self):
        self.assertEqual(ClaimResult.FRESH, self.own.claim("Pack", True))
        rid = self.own.record_id("Pack")
        self._write("Pack/e1.mkv.lftp")
        self.assertEqual(ClaimResult.RESUMED, self.own.claim("Pack", True))
        self.assertEqual(rid, self.own.record_id("Pack"))

    def test_claim_regrab_empty_destination_replaces_older_record(self):
        """A published, unverified or pre-staging record is replaced by a new claim once
        nothing is at the destination (D-16)."""
        self.assertEqual({}, self.own.owned_roots())
        for kind in ("published", "unverified", "legacy_incomplete"):
            with self.subTest(kind=kind):
                name = "Pack-" + kind
                if kind == "published":
                    self._publish(name)
                    shutil.rmtree(self._path(name))
                elif kind == "unverified":
                    self.assertEqual(ClaimResult.FRESH, self.own.claim(name, True))
                    self.assertTrue(self.own.mark_unverified(name))
                else:
                    self.persist.ownership_put(name, self._record())
                    self.assertEqual("legacy", self.own.phase(name))
                old_id = self.own.record_id(name)
                self.assertEqual(ClaimResult.FRESH, self.own.claim(name, True))
                record = self.persist.ownership_get(name)
                self.assertNotEqual(old_id, record["id"])
                self.assertFalse(record["complete"])
                self.assertEqual({}, record["files"])
                self.assertEqual("transferring", record["phase"])

    def test_claim_resumed_keeps_id(self):
        """A transferring record resumes into the same staging folder under the same id,
        whatever is in the downloads folder."""
        record_id = self._incomplete_with_partial("Pack")
        self.assertEqual(ClaimResult.RESUMED, self.own.claim("Pack", True))
        self.assertEqual(record_id, self.own.record_id("Pack"))
        self._write("Pack/e1.mkv")
        self.assertEqual(ClaimResult.RESUMED, self.own.claim("Pack", True))
        self.assertEqual(record_id, self.own.record_id("Pack"))
        self.assertTrue(self.own.set_held("Pack", "collision"))
        self.assertEqual(ClaimResult.RESUMED, self.own.claim("Pack", True))
        record = self.persist.ownership_get("Pack")
        self.assertEqual(record_id, record["id"])
        self.assertEqual({}, record["files"])
        self.assertFalse(record["complete"])
        self.assertTrue(os.path.isfile(self._staging_path("Pack", "Pack", "e1.mkv.lftp")))

    def test_claim_unsafe_names_unowned(self):
        self.assertEqual({}, self.own.owned_roots())
        before_parent = sorted(os.listdir(self.parent))
        before_tmp = sorted(os.listdir(self.tmp))
        for name in ("a/b", "..", ".", "", "x\0y"):
            for is_dir in (True, False):
                with self.subTest(name=name, is_dir=is_dir):
                    self.assertEqual(ClaimResult.UNOWNED, self.own.claim(name, is_dir))
                    self.assertFalse(self.own.has_record(name))
        self.assertEqual(before_parent, sorted(os.listdir(self.parent)))
        self.assertEqual(before_tmp, sorted(os.listdir(self.tmp)))
        self.assertEqual([], self.persist.ownership_roots())

    def test_claim_probe_error_unowned(self):
        os.mkdir(self._path("Pack"))
        with patch("controller.transfer_ownership.os.scandir", side_effect=OSError("boom")):
            self.assertEqual(ClaimResult.UNOWNED, self.own.claim("Pack", True))
        self.assertFalse(self.own.has_record("Pack"))
        self.context.config.lftp.local_path = 5
        self.assertEqual(ClaimResult.UNOWNED, self.own.claim("Other", True))
        self.assertFalse(self.own.has_record("Other"))

    def test_claim_mixed_pack_unowned_twice_logs_info_then_debug(self):
        self._write("Pack/e1.mkv")
        self.own.claim("Pack", True)
        self.own.claim("Pack", True)
        infos = [m for m in self._messages("info") if "Pack" in m]
        self.assertEqual(1, len(infos))
        self.assertIn(infos[0], self._messages("debug"))

    def test_claim_pop_fresh_claims_fresh_only(self):
        self.assertEqual(ClaimResult.FRESH, self.own.claim("a", True))
        self.assertEqual(ClaimResult.FRESH, self.own.claim("b", True))
        self._write("b/e1.mkv")
        self.assertEqual(ClaimResult.RESUMED, self.own.claim("b", True))
        first = self.own.pop_fresh_claims()
        self.assertEqual(["a"], list(first.keys()))
        self.assertIsInstance(first["a"], float)
        self.assertEqual({}, self.own.pop_fresh_claims())

    def test_fresh_claim_time_is_moment_of_claim(self):
        clock = itertools.chain([100.0], itertools.repeat(200.0))
        with patch("controller.transfer_ownership.time.monotonic", side_effect=lambda: next(clock)):
            self.assertEqual(ClaimResult.FRESH, self.own.claim("a", True))
            popped = self.own.pop_fresh_claims()
        self.assertEqual({"a": 100.0}, popped)

    def test_claim_rollback_after_fresh(self):
        self.assertEqual(ClaimResult.FRESH, self.own.claim("Pack", True))
        self.assertTrue(self.own.rollback_claim("Pack"))
        self.assertFalse(self.own.has_record("Pack"))
        self.assertEqual({}, self.own.pop_fresh_claims())

    def test_claim_rollback_after_resume_false(self):
        self.assertEqual(ClaimResult.FRESH, self.own.claim("Pack", True))
        self._write("Pack/e1.mkv.lftp")
        self.assertEqual(ClaimResult.RESUMED, self.own.claim("Pack", True))
        self.assertFalse(self.own.rollback_claim("Pack"))
        self.assertTrue(self.own.has_record("Pack"))

    def test_persist_now_calls_callback_claim_does_not(self):
        self.assertEqual(ClaimResult.FRESH, self.own.claim("Pack", True))
        self.persist_callback.assert_not_called()
        self.assertIs(True, self.own.persist_now())
        self.persist_callback.assert_called_once_with()

    def test_persist_now_failure_returns_false_and_logs_sanitized(self):
        self.persist_callback.side_effect = RuntimeError("disk detail\r\nINFO forged")
        result = self.own.persist_now()
        self.assertIs(False, result)
        warnings = self._messages("warning")
        self.assertEqual(1, len(warnings))
        self.assertIn("RuntimeError", warnings[0])
        self.assertIn("disk detail", warnings[0])
        self.assertNotIn("\r", warnings[0])
        self.assertNotIn("\n", warnings[0])

    def test_persist_now_without_callback_false(self):
        own2 = TransferOwnership(self.context, self.persist, self.logger)
        self.assertIs(False, own2.persist_now())

    def test_claim_without_state_file_writer_unowned(self):
        own2 = TransferOwnership(self.context, self.persist, self.logger)
        self.persist.ownership_put("Pack", self._record())
        self.assertEqual(ClaimResult.UNOWNED, own2.claim("Pack", True))
        self.assertFalse(own2.has_record("Pack"))
        self.assertIsNone(self.persist.ownership_get("Pack"))
        warnings = [m for m in self._messages("warning") if "Pack" in m]
        self.assertEqual(1, len(warnings))
        self.assertIn("state-file writer", warnings[0])
        self.assertEqual(ClaimResult.UNOWNED, own2.claim("Pack", True))
        self.assertEqual(1, len([m for m in self._messages("warning") if "Pack" in m]))
        self.assertIn(warnings[0], self._messages("debug"))

    def test_claim_record_id_known_and_unknown(self):
        self.assertEqual(ClaimResult.FRESH, self.own.claim("Pack", True))
        self.assertEqual(self.persist.ownership_get("Pack")["id"], self.own.record_id("Pack"))
        self.assertIsNone(self.own.record_id("Unknown"))

    def test_restart_reload_claim_resumes(self):
        self.assertEqual(ClaimResult.FRESH, self.own.claim("Pack", True))
        self._write("Pack/e1.mkv")
        p2 = ControllerPersist.from_str(self.persist.to_str())
        own2 = TransferOwnership(self.context, p2, self.logger, persist_callback=MagicMock())
        self.assertEqual(ClaimResult.RESUMED, own2.claim("Pack", True))
        self.assertEqual(self.own.record_id("Pack"), own2.record_id("Pack"))

    # A release folder that holds no bytes (owner decision 2026-11-30)

    def test_claim_unowned_over_folder_of_empty_sub_folders(self):
        os.makedirs(self._path("Pack/a/b/c"))
        os.makedirs(self._path("Pack/d"))
        self.assertEqual(ClaimResult.UNOWNED, self.own.claim("Pack", True))
        self.assertFalse(self.own.has_record("Pack"))

    def test_claim_unowned_over_folder_of_empty_leftovers(self):
        i = 0
        for leftover in FOLDER_LEFTOVER_NAMES:
            for where in ("top", "sub"):
                root = "Pack{}".format(i)
                i += 1
                rel = root + "/" + leftover if where == "top" else root + "/sub/" + leftover
                with self.subTest(leftover=leftover, where=where):
                    self._write(rel, data=b"")
                    self.assertEqual(ClaimResult.UNOWNED, self.own.claim(root, True))
                    self.assertFalse(self.own.has_record(root))

    def test_claim_empty_folder_bytes_unowned(self):
        cases = (
            ("Deep", "Deep/a/b/c/x.bin", b"x"),
            ("PartialTemp", "PartialTemp/e1.mkv.lftp", b"x" * 4),
            ("PartialStatus", "PartialStatus/e1.mkv.lftp-pget-status", b"x" * 4),
        )
        for root, rel, data in cases:
            with self.subTest(rel=rel):
                self._write(rel, data=data)
                self.assertEqual(ClaimResult.UNOWNED, self.own.claim(root, True))
                self.assertFalse(self.own.has_record(root))

    def test_claim_empty_folder_ordinary_empty_file_unowned(self):
        """A zero-byte file under an ordinary name is still a file (owner ruling 2026-11-30)."""
        cases = (
            ("Top", "Top/e1.mkv"),
            ("Nested", "Nested/sub/note.txt"),
            ("BareTemp", "BareTemp/.lftp"),
            ("BareStatus", "BareStatus/.lftp-pget-status"),
        )
        for root, rel in cases:
            with self.subTest(rel=rel):
                self._write(rel, data=b"")
                self.assertEqual(ClaimResult.UNOWNED, self.own.claim(root, True))
                self.assertFalse(self.own.has_record(root))

    def test_claim_empty_folder_not_regular_unowned(self):
        kinds = ("dangling", "file", "folder", "fifo")
        names = ("x.mkv", "x.mkv.lftp")
        places = ("", "sub/")
        for i, (kind, name, place) in enumerate(itertools.product(kinds, names, places)):
            root = "Odd{}".format(i)
            rel = root + "/" + place + name
            with self.subTest(kind=kind, name=name, place=place):
                if kind == "fifo":
                    self._fifo(rel)
                else:
                    self._symlink_outside(rel, kind)
                self.assertEqual(ClaimResult.UNOWNED, self.own.claim(root, True))
                self.assertFalse(self.own.has_record(root))

    def test_claim_unowned_when_destination_check_fails(self):
        """A destination that cannot be probed counts as occupied (fail closed)."""
        for name, probed in (("Pack", "Pack"), ("a.mkv", "a.mkv.lftp")):
            with self.subTest(probed=probed):
                target = self._path(probed)
                real_lstat = os.lstat

                def fake_lstat(path, *args, _target=target, _real=real_lstat, **kwargs):
                    if path == _target:
                        raise PermissionError(13, "Permission denied", path)
                    return _real(path, *args, **kwargs)

                with patch("controller.transfer_ownership.os.lstat", side_effect=fake_lstat):
                    self.assertEqual(ClaimResult.UNOWNED, self.own.claim(name, name == "Pack"))
                self.assertFalse(self.own.has_record(name))


class TestTransferOwnershipCompletion(BaseTransferOwnershipTestCase):
    """Identity capture at publication: only SeedSyncarr's own staged files are recorded (D-19, D-22, D-06)."""

    def _assert_not_completed(self, name):
        self.assertFalse(self.own.is_complete(name))
        self.assertTrue(self.own.has_record(name))
        self.assertEqual("transferring", self.own.phase(name))
        self.assertEqual({}, self.persist.ownership_get(name)["files"])
        self.assertEqual(REASON_INCOMPLETE, self.own.content_reason(name))

    def _stage_file_with_sibling(self, name, sibling, data):
        """A staged single-file release with another entry beside it in its staging folder."""
        self._stage(name, (name,), is_dir=False)
        return self._write_at(self._staging_path(name, sibling), data)

    def test_publication_dir_captures_identity_and_run(self):
        self._stage("Pack", {"e1.mkv": b"x" * 10, "sub/e2.mkv": b"y" * 20})
        self._move_staged("Pack")
        self._finish_publication("Pack")
        record = self.persist.ownership_get("Pack")
        self.assertTrue(record["complete"])
        for rel in ("e1.mkv", "sub/e2.mkv"):
            st = os.lstat(self._path("Pack/" + rel))
            self.assertEqual({"size": st.st_size, "mtime_ns": st.st_mtime_ns, "ino": st.st_ino,
                              "dev": st.st_dev, "run": self.own._run_id}, record["files"][rel])

    def test_publication_file_root(self):
        self._publish("a.mkv", ("a.mkv",), is_dir=False)
        path = self._path("a.mkv")
        self.assertEqual({"a.mkv": self._stored(self._ident(path))},
                         self.persist.ownership_get("a.mkv")["files"])

    def test_publication_records_only_staged_identities(self):
        """The record holds exactly the identities captured in staging; nothing found in
        the downloads folder is ever added to it."""
        staged_inodes = {}
        self._stage("Pack", ("e1.mkv", "sub/e2.mkv"))
        for rel in ("e1.mkv", "sub/e2.mkv"):
            staged_inodes[rel] = os.lstat(self._staging_path("Pack", "Pack", *rel.split("/"))).st_ino
        captured = self._move_staged("Pack")
        self.assertEqual({"e1.mkv", "sub/e2.mkv"}, set(captured))
        self._write("Pack/late.nfo")
        self._finish_publication("Pack")
        files = self.persist.ownership_get("Pack")["files"]
        self.assertEqual(set(captured), set(files))
        for rel, identity in captured.items():
            self.assertEqual(dict(identity, run=self.own._run_id), files[rel])
            self.assertEqual(staged_inodes[rel], files[rel]["ino"])
        self.assertEqual(REASON_UNOWNED_PREFIX + "late.nfo", self.own.content_reason("Pack"))

    def test_publication_refused_with_leftover_beside_staged_file(self):
        """A single-file release is never captured while any lftp leftover of it is in its
        staging folder, whatever the leftover's size."""
        cases = list(itertools.product(LEFTOVER_SUFFIXES, LEFTOVER_SIZES))
        for i, (suffix, (size_label, data)) in enumerate(cases):
            with self.subTest(suffix=suffix, size=size_label):
                name = "a{}.mkv".format(i)
                self._stage_file_with_sibling(name, name + suffix, data)
                tree = self._capture(name)
                self.assertFalse(tree.ok)
                self.assertEqual("leftover", tree.problem)
                self._assert_not_completed(name)

    def test_publication_completes_once_leftover_gone(self):
        """lftp finishing its own rename and cleanup in staging: once the leftover is gone
        the release is captured and published."""
        leftover = self._stage_file_with_sibling("a.mkv", "a.mkv.lftp", b"")
        self.assertEqual("leftover", self._capture("a.mkv").problem)
        os.remove(leftover)
        self._move_staged("a.mkv")
        self._finish_publication("a.mkv")
        self.assertEqual({"a.mkv": self._stored(self._ident(self._path("a.mkv")))},
                         self.persist.ownership_get("a.mkv")["files"])

    def test_publication_refused_when_staging_unreadable(self):
        self._stage("a.mkv", ("a.mkv",), is_dir=False)
        real_lstat = os.lstat

        def fake_lstat(path, *args, **kwargs):
            if path == "a.mkv" and kwargs.get("dir_fd") is not None:
                raise PermissionError(13, "Permission denied")
            return real_lstat(path, *args, **kwargs)

        with patch("controller.transfer_ownership.os.lstat", side_effect=fake_lstat):
            tree = self._capture("a.mkv")
        self.assertFalse(tree.ok)
        self.assertEqual("unreadable", tree.problem)
        self._assert_not_completed("a.mkv")

    def test_publication_refused_with_leftover_inside_staged_folder(self):
        """A stray lftp file inside a staged folder keeps the release from being captured;
        it is never published with the leftover in it."""
        self._stage("Pack", ("e1.mkv", "e1.mkv.lftp"))
        tree = self._capture("Pack")
        self.assertFalse(tree.ok)
        self.assertEqual("leftover", tree.problem)
        self._assert_not_completed("Pack")

    def test_publication_completed_record_never_recaptured(self):
        self._publish("Pack")
        path = self._path("Pack/e1.mkv")
        before = self.persist.ownership_get("Pack")["files"]
        st = os.lstat(path)
        with open(path, "wb") as f:
            f.write(b"z" * 30)
        os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))
        rewritten = {field: self._ident(path)[field] for field in IDENT_FIELDS}
        self.assertFalse(self.own.begin_publication("Pack", {"e1.mkv": rewritten}))
        self.assertFalse(self.own.complete_publication("Pack"))
        self.assertFalse(self.own.confirm_completion("Pack"))
        self.assertEqual(before, self.persist.ownership_get("Pack")["files"])
        self.assertTrue(self.own.content_reason("Pack").startswith(REASON_CHANGED_PREFIX))

    def test_grown_release_after_complete_not_extended(self):
        self._publish("Pack", ("e1.mkv", "sub/e2.mkv"))
        e3 = self._write("Pack/e3.mkv")
        identities = {rel: {field: self._ident(self._path("Pack/" + rel))[field] for field in IDENT_FIELDS}
                      for rel in ("e1.mkv", "sub/e2.mkv")}
        identities["e3.mkv"] = {field: self._ident(e3)[field] for field in IDENT_FIELDS}
        self.assertFalse(self.own.begin_publication("Pack", identities))
        self.assertFalse(self.own.complete_publication("Pack"))
        files = self.persist.ownership_get("Pack")["files"]
        self.assertEqual({"e1.mkv", "sub/e2.mkv"}, set(files.keys()))
        self.assertEqual(REASON_UNOWNED_PREFIX + "e3.mkv", self.own.content_reason("Pack"))

    def test_publication_never_creates_record(self):
        path = self._write("Pack/e1.mkv")
        identity = {field: self._ident(path)[field] for field in IDENT_FIELDS}
        self.assertFalse(self.own.begin_publication("Pack", {"e1.mkv": identity}))
        self.assertFalse(self.own.complete_publication("Pack"))
        self.assertFalse(self.own.confirm_completion("Pack"))
        self.assertFalse(self.own.has_record("Pack"))

    def test_publication_refuses_unverifiable_staged_entry(self):
        """A link or a special file in the staged release is never captured, and an identity
        that misses a field is never accepted."""
        self.assertEqual({}, self.own.owned_roots())
        for case, problem in (("symlink", "symlink"), ("fifo", "special")):
            with self.subTest(case=case):
                name = "Pack_" + case
                self._stage(name, ("ok.mkv",))
                bad = self._staging_path(name, name, "bad.mkv")
                if case == "symlink":
                    os.symlink(self._staging_path(name, name, "ok.mkv"), bad)
                else:
                    os.mkfifo(bad)
                tree = self._capture(name)
                self.assertFalse(tree.ok)
                self.assertEqual(problem, tree.problem)
                self._assert_not_completed(name)
        with self.subTest(case="identity_missing_field"):
            self._stage("Pack_missing", ("ok.mkv",))
            identity = {field: self._ident(self._staging_path("Pack_missing", "Pack_missing", "ok.mkv"))[field]
                        for field in ("size", "mtime_ns", "ino")}
            self.assertFalse(self.own.begin_publication("Pack_missing", {"ok.mkv": identity}))
            self._assert_not_completed("Pack_missing")

    def test_publication_zero_inode_fail_closed(self):
        """A file without an inode has no verifiable identity: it is never captured in
        staging and never reads as an owned file in the downloads folder."""
        self._stage("a.mkv", ("a.mkv",), is_dir=False)
        downloads_copy = self._write("b.mkv")
        real_lstat = os.lstat

        def fake_lstat(path, *args, **kwargs):
            st = real_lstat(path, *args, **kwargs)
            if (path == "a.mkv" and kwargs.get("dir_fd") is not None) or path == downloads_copy:
                return SimpleNamespace(st_mode=st.st_mode, st_size=st.st_size,
                                       st_mtime_ns=st.st_mtime_ns, st_ino=0, st_dev=st.st_dev)
            return st

        with patch("controller.transfer_ownership.os.lstat", side_effect=fake_lstat):
            self.assertIsNone(self.own._stat_identity(downloads_copy))
            tree = self._capture("a.mkv")
        self.assertFalse(tree.ok)
        self.assertEqual("special", tree.problem)
        self._assert_not_completed("a.mkv")

    def test_begin_publication_bad_rel_paths_refused(self):
        self._stage("Pack", ("e1.mkv",))
        identity = {field: self._ident(self._staging_path("Pack", "Pack", "e1.mkv"))[field] for field in IDENT_FIELDS}
        too_many = ["f{}".format(i) for i in range(ControllerPersist.OWNERSHIP_MAX_FILES_PER_ROOT + 1)]
        for paths in (["../x"], ["/abs"], ["e1.mkv", "a//b"], too_many):
            with self.subTest(paths=paths[:2]):
                self.assertFalse(self.own.begin_publication("Pack", {rel: dict(identity) for rel in paths}))
                self._assert_not_completed("Pack")


class TestTransferOwnershipIdentity(BaseTransferOwnershipTestCase):
    """The single identity comparison (D-19, D-21, D-23)."""

    REC = {"size": 1, "mtime_ns": 2, "ino": 3, "dev": 4, "run": "r1"}
    ACT = {"size": 1, "mtime_ns": 2, "ino": 3, "dev": 4}

    def test_identity_run_same_run_all_equal_true_dev_differs_false(self):
        self.assertTrue(TransferOwnership._identity_matches(self.REC, self.ACT, "r1"))
        self.assertFalse(TransferOwnership._identity_matches(self.REC, dict(self.ACT, dev=5), "r1"))

    def test_identity_run_other_run_dev_not_compared(self):
        self.assertTrue(TransferOwnership._identity_matches(self.REC, dict(self.ACT, dev=5), "r2"))
        actual = dict(self.ACT)
        del actual["dev"]
        self.assertTrue(TransferOwnership._identity_matches(self.REC, actual, "r2"))

    def test_identity_run_missing_or_bad_run_false(self):
        self.assertTrue(TransferOwnership._identity_matches(self.REC, self.ACT, "r1"))
        no_run = dict(self.REC)
        del no_run["run"]
        for recorded in (no_run, dict(self.REC, run=5), dict(self.REC, run=None)):
            with self.subTest(recorded=recorded):
                self.assertFalse(TransferOwnership._identity_matches(recorded, self.ACT, "r1"))
                self.assertFalse(TransferOwnership._identity_matches(recorded, self.ACT, "r2"))

    def test_identity_run_bad_core_fields_false(self):
        for run in ("r1", "r2"):
            for field in ("size", "mtime_ns", "ino"):
                for side in ("recorded", "actual"):
                    for bad in ("missing", "str", "bool"):
                        with self.subTest(run=run, field=field, side=side, bad=bad):
                            rec, act = dict(self.REC), dict(self.ACT)
                            target = rec if side == "recorded" else act
                            if bad == "missing":
                                del target[field]
                            elif bad == "str":
                                target[field] = str(target[field])
                            else:
                                target[field] = True
                            self.assertFalse(TransferOwnership._identity_matches(rec, act, run))
            for side in ("recorded", "actual"):
                with self.subTest(run=run, ino_zero=side):
                    rec, act = dict(self.REC, ino=0), dict(self.ACT, ino=0)
                    if side == "recorded":
                        act["ino"] = 3
                    else:
                        rec["ino"] = 3
                    self.assertFalse(TransferOwnership._identity_matches(rec, act, run))
        self.assertFalse(TransferOwnership._identity_matches(None, self.ACT, "r1"))
        self.assertFalse(TransferOwnership._identity_matches(self.REC, None, "r1"))

    def test_identity_run_same_run_dev_missing_or_str_false(self):
        self.assertTrue(TransferOwnership._identity_matches(self.REC, self.ACT, "r1"))
        for side in ("recorded", "actual"):
            for bad in ("missing", "str"):
                with self.subTest(side=side, bad=bad):
                    rec, act = dict(self.REC), dict(self.ACT)
                    target = rec if side == "recorded" else act
                    if bad == "missing":
                        del target["dev"]
                    else:
                        target["dev"] = "4"
                    self.assertFalse(TransferOwnership._identity_matches(rec, act, "r1"))

    def test_identity_run_two_instances_distinct_run_ids(self):
        own2 = TransferOwnership(self.context, self.persist, self.logger, persist_callback=MagicMock())
        self.assertNotEqual(self.own._run_id, own2._run_id)
        for run_id in (self.own._run_id, own2._run_id):
            self.assertRegex(run_id, r"^[0-9a-f]{32}$")
        recorded = dict(self.REC, run=self.own._run_id)
        moved = dict(self.ACT, dev=99)
        self.assertFalse(TransferOwnership._identity_matches(recorded, moved, self.own._run_id))
        self.assertTrue(TransferOwnership._identity_matches(recorded, moved, own2._run_id))


class TestTransferOwnershipExtracted(BaseTransferOwnershipTestCase):
    """Extraction outputs bound to the record generation and owned inputs (D-03)."""

    def setUp(self):
        super().setUp()
        self._publish("Pack", ("a.rar", "e1.mkv"))
        self.rar = self._path("Pack/a.rar")
        self.e1 = self._path("Pack/e1.mkv")
        self.srcs = [self._ident(self.rar), self._ident(self.e1)]
        self.rid = self.own.record_id("Pack")
        self.out = self._ident(self._write("Pack/out/v.mkv", b"v" * 50))

    def _extracted(self, name="Pack"):
        return self.persist.ownership_get(name)["extracted"]

    def _add(self, outputs, sources=None, record_id=None, name="Pack", **kwargs):
        kwargs.setdefault("sources_complete", True)
        return self.own.add_extracted(name, outputs,
                                      sources=self.srcs if sources is None else sources,
                                      record_id=self.rid if record_id is None else record_id,
                                      **kwargs)

    def _incomplete(self, name="Pend"):
        """
        A release moved into the downloads folder whose publication is not
        completed yet (phase publishing), with an extraction output beside its
        files; returns (record id, sources, output).
        """
        self._stage(name, ("a.rar", "e1.mkv"))
        self._move_staged(name)
        srcs = [self._ident(self._path(name + "/a.rar")), self._ident(self._path(name + "/e1.mkv"))]
        out = self._ident(self._write(name + "/out/v.mkv", b"v" * 50))
        return self.own.record_id(name), srcs, out

    def _fake(self, name, rel, ino):
        return {"path": self._path(name + "/" + rel), "size": 1, "mtime_ns": 1, "ino": ino, "dev": 1}

    def test_add_extracted_records_outputs_inside_root_only(self):
        other = self._ident(self._write("Other/x.mkv"))
        root_itself = self._ident(self._path("Pack"))
        self.assertEqual(1, self._add([self.out, other, root_itself]))
        self.assertEqual({"out/v.mkv": self._stored(self.out)}, self._extracted())

    def test_add_extracted_never_creates_record(self):
        out = self._ident(self._write("Nope/v.mkv"))
        self.assertEqual(0, self.own.add_extracted("Nope", [out], sources=self.srcs,
                                                   record_id=self.rid, sources_complete=True))
        self.assertFalse(self.own.has_record("Nope"))

    def test_add_extracted_wrong_record_id_refused(self):
        with self.subTest("no record id"):
            self.assertEqual(0, self.own.add_extracted("Pack", [self.out], sources=self.srcs,
                                                       record_id=None, sources_complete=True))
            self.assertEqual({}, self._extracted())
        with self.subTest("earlier record id"):
            old = self.rid
            shutil.rmtree(self._path("Pack"))
            self._publish("Pack", ("a.rar", "e1.mkv"))
            self.assertNotEqual(old, self.own.record_id("Pack"))
            srcs = [self._ident(self._path("Pack/a.rar")), self._ident(self._path("Pack/e1.mkv"))]
            out = self._ident(self._write("Pack/out/v.mkv"))
            self.assertEqual(0, self.own.add_extracted("Pack", [out], sources=srcs,
                                                       record_id=old, sources_complete=True))
            self.assertEqual({}, self._extracted())

    def test_add_extracted_no_sources_refused(self):
        for sources in (None, []):
            with self.subTest(sources=sources):
                self.assertEqual(0, self.own.add_extracted("Pack", [self.out], sources=sources,
                                                           record_id=self.rid, sources_complete=True))
                self.assertEqual({}, self._extracted())

    def test_unowned_source_incomplete_input_report(self):
        self.assertEqual(0, self._add([self.out], sources_complete=False))
        self.assertEqual(0, self.own.add_extracted("Pack", [self.out], sources=self.srcs, record_id=self.rid))
        self.assertEqual({}, self._extracted())
        self.assertEqual(1, len([m for m in self._messages("warning") if "Pack" in m]))

    def test_unowned_source_multipart_companion_present(self):
        r00 = self._ident(self._write("Pack/a.r00"))
        self.assertEqual(0, self._add([self.out], sources=self.srcs + [r00]))
        self.assertEqual({}, self._extracted())
        warnings = [m for m in self._messages("warning") if "a.r00" in m]
        self.assertEqual(1, len(warnings))

    def test_unowned_source_multipart_companion_removed_before_result(self):
        r00_path = self._write("Pack/a.r00")
        r00 = self._ident(r00_path)
        os.remove(r00_path)
        self.assertEqual(0, self._add([self.out], sources=self.srcs + [r00]))
        self.assertEqual({}, self._extracted())

    def test_unowned_source_identity_changed(self):
        for field in ("size", "mtime_ns", "ino"):
            with self.subTest(field=field):
                changed = dict(self.srcs[0])
                changed[field] += 1
                self.assertEqual(0, self._add([self.out], sources=[changed, self.srcs[1]]))
                self.assertEqual({}, self._extracted())

    def test_unowned_source_without_identity_fields(self):
        self.assertEqual(0, self._add([self.out], sources=[{"path": self.rar}, self.srcs[1]]))
        self.assertEqual({}, self._extracted())

    def test_unowned_source_outside_root(self):
        other = self._ident(self._write("Other/a.rar"))
        self.assertEqual(0, self._add([self.out], sources=self.srcs + [other]))
        self.assertEqual({}, self._extracted())

    def test_add_extracted_source_is_output_of_same_result(self):
        self.assertEqual(1, self._add([self.out], sources=self.srcs + [self.out]))
        self.assertEqual({"out/v.mkv": self._stored(self.out)}, self._extracted())

    def test_add_extracted_source_is_earlier_output(self):
        self.assertEqual(1, self._add([self.out]))
        w = self._ident(self._write("Pack/out/w.mkv"))
        self.assertEqual(1, self._add([w], sources=self.srcs + [self.out]))
        self.assertEqual({"out/v.mkv", "out/w.mkv"}, set(self._extracted().keys()))

    def test_pending_extraction_applied_on_completion(self):
        rid, srcs, out = self._incomplete()
        self.assertEqual(0, self._add([out], sources=srcs, record_id=rid, name="Pend"))
        self.assertEqual({}, self._extracted("Pend"))
        self.assertTrue(self.own.complete_publication("Pend"))
        self.assertEqual({}, self._extracted("Pend"))
        self.assertTrue(self.own.confirm_completion("Pend"))
        self.assertEqual({"out/v.mkv": self._stored(out)}, self._extracted("Pend"))

    def test_pending_extraction_never_crosses_generations(self):
        """A result kept for one record generation is never applied to the next one."""
        rid, srcs, out = self._incomplete()
        self.assertEqual(0, self._add([out], sources=srcs, record_id=rid, name="Pend"))
        self.assertTrue(self.own.mark_unverified("Pend"))
        shutil.rmtree(self._path("Pend"))
        self._publish("Pend", ("a.rar", "e1.mkv"))
        self.assertNotEqual(rid, self.own.record_id("Pend"))
        self.assertIsNone(self.own._pending_extraction_id("Pend"))
        self.assertEqual({}, self._extracted("Pend"))

    def test_pending_extraction_kept_until_applied(self):
        rid, srcs, out = self._incomplete()
        self.assertEqual(0, self._add([out], sources=srcs, record_id=rid, name="Pend"))
        self.assertEqual(rid, self.own._pending_extraction_id("Pend"))
        original = self.own._record_extracted
        seen = {}

        def wrapper(*args, **kwargs):
            seen["complete"] = self.own.is_complete("Pend")
            seen["pending"] = self.own._pending_extraction_id("Pend")
            return original(*args, **kwargs)

        with patch.object(self.own, "_record_extracted", side_effect=wrapper):
            self.assertTrue(self.own.complete_publication("Pend"))
            self.assertTrue(self.own.confirm_completion("Pend"))
        self.assertEqual({"complete": True, "pending": rid}, seen)
        self.assertIsNone(self.own._pending_extraction_id("Pend"))
        self.assertEqual({"out/v.mkv"}, set(self._extracted("Pend").keys()))

    def test_pending_extraction_kept_until_applied_application_raises(self):
        rid, srcs, out = self._incomplete()
        self.assertEqual(0, self._add([out], sources=srcs, record_id=rid, name="Pend"))
        with patch.object(self.own, "_record_extracted", side_effect=RuntimeError("boom")):
            self.assertIs(True, self.own.complete_publication("Pend"))
            self.assertIs(False, self.own.confirm_completion("Pend"))
        self.assertTrue(self.own.is_complete("Pend"))
        warnings = [m for m in self._messages("warning") if "RuntimeError" in m]
        self.assertEqual(1, len(warnings))
        self.assertEqual({}, self._extracted("Pend"))
        self.assertIsNone(self.own._pending_extraction_id("Pend"))

    def test_pending_extraction_id_none_when_nothing_kept(self):
        self.assertIsNone(self.own._pending_extraction_id("Pack"))
        self.assertIsNone(self.own._pending_extraction_id("Unknown"))

    def test_pending_extraction_bounded_root_count(self):
        own = TransferOwnership(self.context, ControllerPersist(max_tracked_files=1000), self.logger,
                                persist_callback=MagicMock())
        self.logger.reset_mock()
        for i in range(101):
            name = "R{:03d}".format(i)
            self.assertEqual(ClaimResult.FRESH, own.claim(name, True))
            self.assertEqual(0, own.add_extracted(name, [self._fake(name, "out.mkv", 1)],
                                                  sources=[self._fake(name, "a.rar", 2)],
                                                  record_id=own.record_id(name), sources_complete=True))
        self.assertIsNone(own._pending_extraction_id("R000"))
        self.assertIsNotNone(own._pending_extraction_id("R001"))
        self.assertIsNotNone(own._pending_extraction_id("R100"))
        self.assertEqual(1, len([m for m in self._messages("warning") if "R000" in m]))
        self.assertEqual(1, len(self._messages("warning")))

    def test_pending_extraction_bounded_per_root(self):
        rid, srcs, _out = self._incomplete()
        with patch("controller.transfer_ownership._PENDING_EXTRACTION_MAX_PER_ROOT", 3):
            for i in range(4):
                self.assertEqual(0, self._add([self._fake("Pend", "out/o{}.mkv".format(i), 10 + i)],
                                              sources=[srcs[0]], record_id=rid, name="Pend"))
                entry = self.own._pending_extractions.get("Pend")
                if entry is not None:
                    self.assertLessEqual(len(entry[1]), 3)
                    self.assertLessEqual(len(entry[2]), 3)
        self.assertIsNone(self.own._pending_extraction_id("Pend"))
        self.assertEqual(1, len([m for m in self._messages("warning") if "Pend" in m]))
        self.assertFalse(self._finish_publication("Pend"))
        self.assertTrue(self.own.is_complete("Pend"))
        self.assertEqual({}, self._extracted("Pend"))

    def test_pending_extraction_bounded_total(self):
        self.logger.reset_mock()
        with patch("controller.transfer_ownership._PENDING_EXTRACTION_MAX_ENTRIES", 4):
            for name in ("A", "B", "C"):
                self.assertEqual(ClaimResult.FRESH, self.own.claim(name, True))
                self.assertEqual(0, self.own.add_extracted(
                    name, [self._fake(name, "out.mkv", 1)], sources=[self._fake(name, "a.rar", 2)],
                    record_id=self.own.record_id(name), sources_complete=True))
        self.assertIsNone(self.own._pending_extraction_id("A"))
        self.assertIsNotNone(self.own._pending_extraction_id("B"))
        self.assertIsNotNone(self.own._pending_extraction_id("C"))
        self.assertEqual(1, len(self._messages("warning")))
        self.assertIn("A", self._messages("warning")[0])

    def test_add_extracted_record_file_cap_exceeded(self):
        with patch.object(ControllerPersist, "OWNERSHIP_MAX_FILES_PER_ROOT", 2):
            self.assertEqual(0, self._add([self.out]))
        self.assertEqual({}, self._extracted())
        self.assertEqual(1, len([m for m in self._messages("warning") if "Pack" in m]))

    def test_add_extracted_malformed_outputs_never_raise(self):
        for outputs in (MagicMock(), None, "x"):
            with self.subTest(outputs=type(outputs).__name__):
                self.assertEqual(0, self._add(outputs))
        malformed = ["str", {"path": self.out["path"]}, dict(self.out, ino=0), dict(self.out, size=True),
                     dict(self.out, path=5), None]
        self.assertEqual(1, self._add(malformed + [self.out]))
        self.assertEqual({"out/v.mkv": self._stored(self.out)}, self._extracted())


class TestTransferOwnershipRetirement(BaseTransferOwnershipTestCase):
    """Revocation and retirement (D-14, D-18, D-21) and abandoned claims (D-20)."""

    def test_retire_removes_and_logs_cause(self):
        self._owned_pack()
        self.assertTrue(self.own.retire("Pack", "pruned"))
        self.assertFalse(self.own.has_record("Pack"))
        infos = [m for m in self._messages("info") if "pruned" in m and "Pack" in m]
        self.assertEqual(1, len(infos))
        self.assertFalse(self.own.retire("Pack", "pruned"))

    def test_reconcile_never_creates_record(self):
        self._write("X/e1.mkv")
        self.assertEqual([], self._reconcile({"X": 100}, 1000.0))
        self.assertFalse(self.own.has_record("X"))

    def test_local_gone_complete_no_local_copy_retired(self):
        self._owned_pack()
        self.assertEqual([("Pack", CAUSE_LOCAL_GONE)], self._reconcile({"Pack": None}, 1000.0))
        self.assertFalse(self.own.has_record("Pack"))

    def test_local_gone_left_model_retired(self):
        self._owned_pack()
        self.assertEqual([("Pack", CAUSE_LOCAL_GONE)], self._reconcile({}, 1000.0))
        self.assertFalse(self.own.has_record("Pack"))

    def test_failed_scan_local_gone_not_revoked(self):
        self._owned_pack()
        self.assertEqual([], self._reconcile({"Pack": None}, 1000.0, local_scan_ok=False))
        self.assertTrue(self.own.has_record("Pack"))

    def test_local_gone_empty_listing_not_revoked(self):
        self._owned_pack()
        for now in (1000.0, 1000.0 + THRESHOLD + 1):
            self.assertEqual([], self._reconcile({"Pack": None}, now, local_listing_nonempty=False))
        self.assertTrue(self.own.has_record("Pack"))

    def test_retire_present_clears_absent_since(self):
        self._owned_pack()
        self.persist.ownership_set_absent_since("Pack", 5.0)
        self.assertEqual([], self._reconcile({"Pack": 100}, 1000.0))
        self.assertTrue(self.own.has_record("Pack"))
        self.assertIsNone(self._absent_since())

    # Absence from both sides. A completed record absent from the model with a
    # non-empty local listing is revoked at once as "local copy gone", so the
    # absence count is observed with an empty local listing (D-21). A record
    # whose bytes are in staging is never counted absent.

    def test_retire_absence_first_call_starts_count(self):
        self._owned_pack()
        self._incomplete_with_partial("Staged")
        self.assertEqual([], self._reconcile({}, 1000.0, local_listing_nonempty=False))
        self.assertEqual(1000.0, self._absent_since())
        self.assertIsNone(self._absent_since("Staged"))

    def test_retire_absence_after_threshold(self):
        self._owned_pack()
        self._incomplete_with_partial("Staged")
        staged_id = self.own.record_id("Staged")
        self.assertEqual([], self._reconcile({}, 1000.0, local_listing_nonempty=False))
        self.assertEqual([("Pack", CAUSE_ABSENT)],
                         self._reconcile({}, 1000.0 + THRESHOLD + 1, local_listing_nonempty=False))
        self.assertFalse(self.own.has_record("Pack"))
        self.assertEqual(staged_id, self.own.record_id("Staged"))

    def test_failed_scan_remote_never_retires(self):
        self._owned_pack()
        for now in (1000.0, 1000.0 + THRESHOLD + 1, 1000.0 + 25 * HOUR):
            self.assertEqual([], self._reconcile({}, now, remote_scan_ok=False, local_listing_nonempty=False))
            self.assertIsNone(self._absent_since())
        self.assertTrue(self.own.has_record("Pack"))

    def test_failed_scan_local_never_retires(self):
        self._incomplete_with_partial()
        for k in range(26):
            self.assertEqual([], self._reconcile({}, 1000.0 + k * HOUR, local_scan_ok=False))
            self.assertIsNone(self._absent_since())
        self.assertTrue(self.own.has_record("Pack"))

    def _check_failed_scan_interval(self, failing_flag):
        self._owned_pack()
        empty = {"local_listing_nonempty": False}
        t0 = 1000.0
        self.assertEqual([], self._reconcile({}, t0, **empty))
        self.assertEqual(t0, self._absent_since())
        for k in range(1, 26):
            self.assertEqual([], self._reconcile({}, t0 + k * HOUR - 1, **dict(empty, **{failing_flag: False})))
            self.assertIsNone(self._absent_since())
        t1 = t0 + 25 * HOUR
        self.assertEqual([], self._reconcile({}, t1, **empty))
        self.assertEqual(t1, self._absent_since())
        self.assertEqual([("Pack", CAUSE_ABSENT)], self._reconcile({}, t1 + THRESHOLD + 1, **empty))

    def test_failed_scan_interval_never_counts_remote(self):
        self._check_failed_scan_interval("remote_scan_ok")

    def test_failed_scan_interval_never_counts_local(self):
        self._check_failed_scan_interval("local_scan_ok")

    def test_failed_scan_interval_restart(self):
        self._owned_pack()
        now = 1000.0 + 25 * HOUR
        self.assertTrue(self.persist.ownership_set_absent_since("Pack", now - 25 * HOUR))
        own2 = TransferOwnership(self.context, self.persist, self.logger, persist_callback=MagicMock())
        self.assertEqual([], self._reconcile({}, now, own=own2, local_listing_nonempty=False))
        self.assertTrue(own2.has_record("Pack"))
        self.assertEqual(now, self._absent_since())

    def test_retire_complete_empty_listing_both_sides_absent(self):
        self._owned_pack()
        self.assertEqual([], self._reconcile({}, 1000.0, local_listing_nonempty=False))
        self.assertEqual([("Pack", CAUSE_ABSENT)],
                         self._reconcile({}, 1000.0 + THRESHOLD + 1, local_listing_nonempty=False))

    def test_local_gone_revoked_later_copy_does_not_inherit(self):
        self._owned_pack()
        self.assertEqual([("Pack", CAUSE_LOCAL_GONE)], self._reconcile({"Pack": None}, 1000.0))
        shutil.rmtree(self._path("Pack"))
        self._write("Pack/e1.mkv")
        self.assertEqual(ClaimResult.UNOWNED, self.own.claim("Pack", True))
        self.assertFalse(self.own.has_record("Pack"))

    # Abandoned claims (D-20)

    def _ensure_staging_root(self):
        """The staging root a real installation has once a transfer was started (mode 0700)."""
        path = os.path.join(self.tmp, Constants.TRANSFER_STAGING_DIR_NAME)
        if not os.path.lexists(path):
            os.mkdir(path, 0o700)
            os.chmod(path, 0o700)

    def _abandoned(self):
        self._ensure_staging_root()
        self.assertEqual(ClaimResult.FRESH, self.own.claim("Pack", True))

    def test_abandoned_claim_first_check_kept(self):
        self._abandoned()
        self.assertEqual([], self._reconcile({"Pack": None}, 1000.0))
        self.assertTrue(self.own.has_record("Pack"))

    def test_abandoned_claim_second_check_voided(self):
        self._abandoned()
        self.assertEqual([], self._reconcile({"Pack": None}, 1000.0))
        self.assertEqual([("Pack", CAUSE_ABANDONED)], self._reconcile({"Pack": None}, 1001.0))
        self.assertFalse(self.own.has_record("Pack"))

    def test_abandoned_claim_lftp_status_unavailable_kept(self):
        self._abandoned()
        for k in range(3):
            self.assertEqual([], self._reconcile({"Pack": None}, 1000.0 + k, in_flight=None))
        self.assertTrue(self.own.has_record("Pack"))

    def test_abandoned_claim_in_flight_kept(self):
        self._abandoned()
        for k in range(3):
            self.assertEqual([], self._reconcile({"Pack": None}, 1000.0 + k, in_flight={"Pack"}))
        self.assertTrue(self.own.has_record("Pack"))

    def test_abandoned_claim_local_scan_failing_kept(self):
        self._abandoned()
        for k in range(3):
            self.assertEqual([], self._reconcile({"Pack": None}, 1000.0 + k, local_scan_ok=False))
        self.assertTrue(self.own.has_record("Pack"))

    def test_abandoned_claim_partial_in_staging_kept(self):
        record_id = self._incomplete_with_partial()
        for k in range(3):
            self.assertEqual([], self._reconcile({"Pack": None}, 1000.0 + k))
        self.assertEqual(record_id, self.own.record_id("Pack"))
        self.assertEqual("transferring", self.own.phase("Pack"))

    def test_abandoned_claim_count_starts_again(self):
        self._abandoned()
        self.assertEqual([], self._reconcile({"Pack": None}, 1000.0))
        self.assertEqual([], self._reconcile({"Pack": None}, 1001.0, in_flight={"Pack"}))
        self.assertEqual([], self._reconcile({"Pack": None}, 1002.0))
        self.assertTrue(self.own.has_record("Pack"))

    def test_abandoned_claim_hand_placed(self):
        self._ensure_staging_root()
        self.assertEqual(ClaimResult.FRESH, self.own.claim("a.mkv", False))
        self.assertEqual([], self._reconcile({"a.mkv": None}, 1000.0))
        self.assertEqual([("a.mkv", CAUSE_ABANDONED)], self._reconcile({"a.mkv": None}, 1001.0))
        path = self._write("a.mkv")
        identity = {field: self._ident(path)[field] for field in IDENT_FIELDS}
        self.assertEqual(ClaimResult.UNOWNED, self.own.claim("a.mkv", False))
        self.assertFalse(self.own.begin_publication("a.mkv", {"a.mkv": identity}))
        self.assertFalse(self.own.has_record("a.mkv"))
        self.assertEqual(REASON_NO_RECORD, self.own.content_reason("a.mkv"))

    # A copy placed by hand at the destination of a claim is never recorded

    def test_hand_placed_copy_under_abandoned_claim_never_recorded(self):
        """With nothing staged, a copy that appears at the destination turns the claim into
        an unverified notice: no files, no delete authority, the copy left untouched."""
        for kind in ("file_in_folder", "empty_folder"):
            with self.subTest(kind=kind):
                name = "Pack-" + kind
                record_id = self._claim_staging(name)
                if kind == "file_in_folder":
                    copy_path = self._write(name + "/e1.mkv")
                    size = 10
                else:
                    copy_path = self._path(name)
                    os.mkdir(copy_path)
                    size = 0
                self.assertEqual([], self._reconcile({name: size}, 1000.0))
                self.assertEqual([(name, CAUSE_UNVERIFIED)], self._reconcile({name: size}, 1001.0))
                record = self.persist.ownership_get(name)
                self.assertEqual(record_id, record["id"])
                self.assertEqual("unverified", record["phase"])
                self.assertEqual({}, record["files"])
                self.assertFalse(record["complete"])
                self.assertEqual(REASON_NO_RECORD, self.own.record_reason(name))
                self.assertIsNotNone(self.own.content_reason(name))
                self.assertTrue(os.path.lexists(copy_path))
                identity = {"size": 10, "mtime_ns": 1, "ino": 1, "dev": 1}
                self.assertFalse(self.own.begin_publication(name, {"e1.mkv": identity}))

    def test_hand_placed_copy_under_partial_claim_never_recorded(self):
        """With a partial transfer staged, a copy at the destination keeps the claim but is
        never recorded: the partial cannot be captured, and once the staged release is
        complete the no-replace move refuses the occupied destination."""
        record_id = self._incomplete_with_partial()
        hand_copy = self._write("Pack/e1.mkv", b"h" * 10)
        for k in range(3):
            self.assertEqual([], self._reconcile({"Pack": 10}, 1000.0 + k))
        self.assertEqual(record_id, self.own.record_id("Pack"))
        self.assertEqual("transferring", self.own.phase("Pack"))
        self.assertEqual(REASON_INCOMPLETE, self.own.content_reason("Pack"))
        self.assertEqual("leftover", self._capture("Pack").problem)

        os.rename(self._staging_path("Pack", "Pack", "e1.mkv.lftp"), self._staging_path("Pack", "Pack", "e1.mkv"))
        tree = self._capture("Pack")
        self.assertTrue(tree.ok)
        self.assertTrue(self.own.begin_publication("Pack", tree.files))
        with self._chain("Pack") as (dl_fd, rec_fd):
            with self.assertRaises(OSError) as raised:
                staged_publish.no_replace_rename(rec_fd, "Pack", dl_fd, "Pack")
        self.assertEqual("collision", staged_publish.classify_rename_error(raised.exception))
        self.assertTrue(self.own.abort_publication("Pack", "collision"))
        record = self.persist.ownership_get("Pack")
        self.assertEqual("transferring", record["phase"])
        self.assertEqual({}, record["files"])
        self.assertEqual(REASON_INCOMPLETE, self.own.content_reason("Pack"))
        with open(hand_copy, "rb") as f:
            self.assertEqual(b"h" * 10, f.read())
        self.assertTrue(os.path.isfile(self._staging_path("Pack", "Pack", "e1.mkv")))

    # Startup recovery of claims left by the previous run

    def _restarted_publisher(self):
        """A new ownership object over the same records and a publisher on it, as at process start."""
        saver = MagicMock()
        own = TransferOwnership(self.context, self.persist, self.logger,
                                persist_callback=saver, strict_persist_callback=saver)
        return own, StagedPublisher(self.context, own, self.persist, MagicMock(), self.logger)

    def test_recover_at_startup_retires_abandoned_claim_only(self):
        self._claim_staging("Empty")
        self._incomplete_with_partial("Partial")
        self._owned_pack("Done")
        shutil.rmtree(self._path("Done"))
        own, publisher = self._restarted_publisher()
        self.assertEqual(["Empty"], publisher.recover_at_startup())
        self.assertFalse(own.has_record("Empty"))
        self.assertTrue(own.has_record("Partial"))
        self.assertTrue(own.has_record("Done"))

    def test_recover_at_startup_bad_local_path_keeps_claim(self):
        self._claim_staging("Empty")
        not_a_dir = os.path.join(self.parent, "file")
        with open(not_a_dir, "wb") as f:
            f.write(b"x")
        for local_path in (os.path.join(self.parent, "missing"), not_a_dir, 5, None):
            with self.subTest(local_path=local_path):
                self.context.config.lftp.local_path = local_path
                own, publisher = self._restarted_publisher()
                self.assertEqual([], publisher.recover_at_startup())
                self.assertTrue(own.has_record("Empty"))
                self.assertEqual("transferring", own.phase("Empty"))

    # Leftover lftp files of a stopped single-file transfer (owner ruling 2026-11-29)

    def test_reconcile_leftover_temp_empty_voided(self):
        """The local scanner shows an empty temp file as a local copy of size 0."""
        self._ensure_staging_root()
        self.assertEqual(ClaimResult.FRESH, self.own.claim("a.mkv", False))
        self._write("a.mkv.lftp", data=b"")
        self.assertEqual([], self._reconcile({"a.mkv": 0}, 1000.0))
        self.assertEqual([("a.mkv", CAUSE_ABANDONED)], self._reconcile({"a.mkv": 0}, 1001.0))
        self.assertFalse(self.own.has_record("a.mkv"))

    def _stage_single_partial(self, name="a.mkv", data=b"x" * 4, status=None):
        """A single-file claim whose staging folder holds the lftp temp file (and its status file)."""
        self._claim_staging(name, is_dir=False)
        self._write_at(self._staging_path(name, name + ".lftp"), data)
        if status is not None:
            self._write_at(self._staging_path(name, name + ".lftp.lftp-pget-status"), status)

    def test_reconcile_staged_partial_leftover_kept(self):
        self._stage_single_partial()
        record_id = self.own.record_id("a.mkv")
        for k in range(3):
            self.assertEqual([], self._reconcile({"a.mkv": 4}, 1000.0 + k))
        self.assertEqual(record_id, self.own.record_id("a.mkv"))

    def test_recover_at_startup_leftover_temp_empty_only(self):
        """An empty lftp temp file left in the downloads folder by an older version does not
        keep a claim with nothing staged; a partial in staging does."""
        self._claim_staging("e.mkv", is_dir=False)
        self._write("e.mkv.lftp", data=b"")
        self._stage_single_partial("p.mkv")
        own, publisher = self._restarted_publisher()
        self.assertEqual(["e.mkv"], publisher.recover_at_startup())
        self.assertFalse(own.has_record("e.mkv"))
        self.assertTrue(own.has_record("p.mkv"))
        self.assertTrue(os.path.isfile(self._path("e.mkv.lftp")))

    # Claims whose staging folder holds no file

    def _empty_folder_claim(self, name="Pack", own=None):
        """A FRESH claim of name, made before its folder exists, as lftp's queueing does."""
        self.assertEqual(ClaimResult.FRESH, (own or self.own).claim(name, True))

    def _assert_kept_three_calls(self, name="Pack", own=None, **overrides):
        own = own or self.own
        record_id = own.record_id(name)
        for k in range(3):
            self.assertEqual([], self._reconcile({name: 0}, 1000.0 + k, own=own, **overrides))
        self.assertEqual(record_id, own.record_id(name))

    def _assert_retired_at_second_call(self, name="Pack", present_size=0):
        self.assertEqual([], self._reconcile({name: present_size}, 1000.0))
        self.assertTrue(self.own.has_record(name))
        self.assertEqual([(name, CAUSE_ABANDONED)], self._reconcile({name: present_size}, 1001.0))
        self.assertFalse(self.own.has_record(name))

    # A staged release folder that holds no file can never be published

    def test_reconcile_staged_sub_folders_and_empty_leftover_kept(self):
        """Any file in staging keeps the claim, an empty lftp leftover included; once only
        empty folders are left the claim ends after two idle checks."""
        self._stage_folders("Pack", "a/b", files={"e1.mkv.lftp": b""})
        self._assert_kept_three_calls()
        os.remove(self._staging_path("Pack", "Pack", "e1.mkv.lftp"))
        self._assert_retired_at_second_call()

    def test_reconcile_staged_folders_only_model_shows_no_local_copy_retired(self):
        self._stage_folders("Pack", "a")
        self._assert_retired_at_second_call(present_size=None)

    def test_reconcile_staged_bytes_are_authority_kept(self):
        """The model's size says nothing about a staged transfer: bytes in staging keep it."""
        self._stage("Pack", {"e1.mkv": b"x" * 4})
        for size in (0, None):
            with self.subTest(size=size):
                record_id = self.own.record_id("Pack")
                for k in range(3):
                    self.assertEqual([], self._reconcile({"Pack": size}, 1000.0 + k))
                self.assertEqual(record_id, self.own.record_id("Pack"))

    def test_reconcile_staged_content_kept(self):
        cases = ("partial_leftover", "empty_ordinary_file", "symlink", "fifo")
        for kind in cases:
            with self.subTest(kind=kind):
                root = "Pack_" + kind
                self._stage(root, {})
                if kind == "partial_leftover":
                    self._write_at(self._staging_path(root, root, "e1.mkv.lftp"), b"x" * 4)
                elif kind == "empty_ordinary_file":
                    self._write_at(self._staging_path(root, root, "e1.mkv"), b"")
                elif kind == "symlink":
                    target = os.path.join(self.parent, "target-" + kind)
                    os.mkdir(target)
                    os.symlink(target, self._staging_path(root, root, "link"))
                else:
                    os.mkfifo(self._staging_path(root, root, "pipe"))
                self._assert_kept_three_calls(root)

    def test_reconcile_staging_probe_error_kept(self):
        """A staging folder that cannot be listed is never read as vacant or as holding no file."""
        for kind in ("vacant", "folders_only"):
            with self.subTest(kind=kind):
                name = "Pack-" + kind
                if kind == "vacant":
                    self._claim_staging(name)
                else:
                    self._stage_folders(name, "a")
                with patch("controller.transfer_ownership.os.scandir", side_effect=OSError("boom")):
                    self._assert_kept_three_calls(name)
                self.assertEqual("transferring", self.own.phase(name))

    def test_reconcile_empty_folder_in_flight_kept(self):
        self._empty_folder_claim()
        os.mkdir(self._path("Pack"))
        self._assert_kept_three_calls(in_flight={"Pack"})

    def test_reconcile_empty_folder_no_lftp_status_kept(self):
        self._empty_folder_claim()
        os.mkdir(self._path("Pack"))
        self._assert_kept_three_calls(in_flight=None)

    def test_reconcile_empty_folder_local_scan_failed_kept(self):
        self._empty_folder_claim()
        os.mkdir(self._path("Pack"))
        self._assert_kept_three_calls(local_scan_ok=False)

    def test_reconcile_vacant_staging_checks_must_be_consecutive(self):
        self._claim_staging("Pack")
        self.assertEqual([], self._reconcile({"Pack": None}, 1000.0))
        self.assertEqual([], self._reconcile({"Pack": None}, 1001.0, in_flight={"Pack"}))
        self.assertEqual([], self._reconcile({"Pack": None}, 1002.0))
        self.assertTrue(self.own.has_record("Pack"))
        self.assertEqual([("Pack", CAUSE_ABANDONED)], self._reconcile({"Pack": None}, 1003.0))
        self.assertFalse(self.own.has_record("Pack"))

    def test_reconcile_staging_bytes_arrive_between_checks_kept(self):
        """The model still shows no local copy; bytes arriving in staging keep the claim."""
        record_id = self._claim_staging("Pack")
        self.assertEqual([], self._reconcile({"Pack": None}, 1000.0))
        self._write_at(self._staging_path("Pack", "Pack", "x.bin"), b"x")
        self.assertEqual([], self._reconcile({"Pack": None}, 1001.0))
        self.assertEqual([], self._reconcile({"Pack": None}, 1002.0))
        self.assertEqual(record_id, self.own.record_id("Pack"))

    def test_reconcile_empty_folder_complete_record_untouched(self):
        self._owned_pack("Pack")
        os.remove(self._path("Pack/e1.mkv"))
        for k in range(3):
            self.assertEqual([], self._reconcile({"Pack": 0}, 1000.0 + k))
        self.assertTrue(self.own.has_record("Pack"))
        self.assertTrue(self.persist.ownership_get("Pack")["complete"])

    def test_recover_at_startup_keeps_any_staged_release(self):
        """At startup only a claim with nothing staged and nothing at its destination is
        retired; a staged release, whatever it holds, is left to the idle rule."""
        self._claim_staging("Vacant")
        self._stage_folders("Empty", "a/b", files={"e1.mkv.lftp": b""})
        self._stage_folders("Partial", files={"sub/e1.mkv.lftp": b"x" * 4})
        self._stage_folders("Linked")
        target = os.path.join(self.parent, "linked-target")
        os.mkdir(target)
        os.symlink(target, self._staging_path("Linked", "Linked", "link"))
        own, publisher = self._restarted_publisher()
        self.assertEqual(["Vacant"], publisher.recover_at_startup())
        self.assertFalse(own.has_record("Vacant"))
        for name in ("Empty", "Partial", "Linked"):
            self.assertEqual("transferring", own.phase(name))

    def test_recover_at_startup_hand_copy_folder_unverified(self):
        """A folder found at the destination of a claim with nothing staged, however large,
        is never recorded: startup turns the claim into an unverified notice."""
        record_id = self._claim_staging("Pack")
        for sub in ("a", "b", "c", "d"):
            os.makedirs(self._path("Pack/" + sub))
        own, publisher = self._restarted_publisher()
        self.assertEqual(["Pack"], publisher.recover_at_startup())
        record = self.persist.ownership_get("Pack")
        self.assertEqual(record_id, record["id"])
        self.assertEqual("unverified", record["phase"])
        self.assertEqual({}, record["files"])
        self.assertEqual(REASON_NO_RECORD, own.record_reason("Pack"))
        self.assertEqual(["a", "b", "c", "d"], sorted(os.listdir(self._path("Pack"))))

    # A leftover next to the final file while lftp has no job (owner decision 2026-11-30)

    def _beside_final(self, name="a.mkv", suffix=".lftp", data=b"x" * 4):
        self._ensure_staging_root()
        self.assertEqual(ClaimResult.FRESH, self.own.claim(name, False))
        self._write(name)
        self._write(name + suffix, data=data)

    def _all_log_texts(self):
        return [str(c.args[0]) for c in self.logger.method_calls if c.args]

    def test_hand_placed_copy_beside_leftover_never_recorded(self):
        """A final file with an lftp leftover next to it in the downloads folder, under a
        claim with nothing staged, is not SeedSyncarr's: the claim becomes an unverified
        notice and neither file is touched."""
        cases = list(itertools.product(LEFTOVER_SUFFIXES, LEFTOVER_SIZES))
        for i, (suffix, (size_label, data)) in enumerate(cases):
            with self.subTest(suffix=suffix, size=size_label):
                name = "a{}.mkv".format(i)
                self._beside_final(name, suffix, data)
                self.assertEqual([], self._reconcile({name: 10}, 1000.0))
                self.assertEqual("transferring", self.own.phase(name))
                self.assertEqual([(name, CAUSE_UNVERIFIED)], self._reconcile({name: 10}, 1001.0))
                self.assertEqual("unverified", self.own.phase(name))
                self.assertEqual({}, self.persist.ownership_get(name)["files"])
                self.assertEqual(REASON_NO_RECORD, self.own.record_reason(name))
                self.assertTrue(os.path.isfile(self._path(name)))
                self.assertTrue(os.path.isfile(self._path(name + suffix)))
                self.assertEqual([], [m for m in self._all_log_texts() if "remov" in m.lower()])

    def test_reconcile_leftover_temp_beside_final_in_flight_kept(self):
        self._beside_final()
        for k in range(3):
            self.assertEqual([], self._reconcile({"a.mkv": 10}, 1000.0 + k, in_flight={"a.mkv"}))
        self.assertTrue(self.own.has_record("a.mkv"))

    def test_reconcile_leftover_temp_beside_final_no_status_kept(self):
        self._beside_final()
        for k in range(3):
            self.assertEqual([], self._reconcile({"a.mkv": 10}, 1000.0 + k, in_flight=None))
        self.assertTrue(self.own.has_record("a.mkv"))

    def test_reconcile_leftover_temp_beside_final_local_scan_failed_kept(self):
        self._beside_final()
        for k in range(3):
            self.assertEqual([], self._reconcile({"a.mkv": 10}, 1000.0 + k, local_scan_ok=False))
        self.assertTrue(self.own.has_record("a.mkv"))

    def test_reconcile_leftover_temp_beside_final_checks_must_be_consecutive(self):
        self._beside_final()
        self.assertEqual([], self._reconcile({"a.mkv": 10}, 1000.0))
        self.assertEqual([], self._reconcile({"a.mkv": 10}, 1001.0, in_flight={"a.mkv"}))
        self.assertEqual([], self._reconcile({"a.mkv": 10}, 1002.0))
        self.assertTrue(self.own.has_record("a.mkv"))

    def _staged_beside_final(self, name="a.mkv", suffix=".lftp", data=b"x" * 4):
        """A staged single-file release with an lftp leftover beside it in its staging folder."""
        self._stage(name, (name,), is_dir=False)
        return self._write_at(self._staging_path(name, name + suffix), data)

    def test_reconcile_staged_leftover_gone_at_second_check_publishes(self):
        """lftp finished in staging between the two checks (rename and cleanup done)."""
        leftover = self._staged_beside_final()
        self.assertEqual([], self._reconcile({"a.mkv": None}, 1000.0))
        os.remove(leftover)
        self.assertEqual([], self._reconcile({"a.mkv": None}, 1001.0))
        self.assertTrue(self.own.has_record("a.mkv"))
        self._move_staged("a.mkv")
        self._finish_publication("a.mkv")
        self.assertTrue(self.own.is_complete("a.mkv"))
        self.assertIsNone(self.own.content_reason("a.mkv"))

    def test_reconcile_staged_leftover_probe_error_kept(self):
        self._staged_beside_final()
        record_id = self.own.record_id("a.mkv")
        with patch("controller.transfer_ownership.os.scandir", side_effect=OSError("boom")):
            for k in range(3):
                self.assertEqual([], self._reconcile({"a.mkv": None}, 1000.0 + k))
            self.assertEqual("unreadable", self._capture("a.mkv").problem)
        self.assertEqual(record_id, self.own.record_id("a.mkv"))
        self.assertFalse(self.own.is_complete("a.mkv"))

    def test_reconcile_leftover_temp_beside_final_complete_record_kept(self):
        """A complete record is protected by the identity check at prune time."""
        self._publish("a.mkv", ("a.mkv",), is_dir=False)
        self._write("a.mkv.lftp", data=b"x" * 4)
        for k in range(3):
            self.assertEqual([], self._reconcile({"a.mkv": 10}, 1000.0 + k))
        self.assertTrue(self.own.has_record("a.mkv"))
        self.assertIsNone(self.own.content_reason("a.mkv"))

    def test_reconcile_staged_leftover_in_folder_kept(self):
        self._stage("Pack", {"e1.mkv": b"x" * 10, "e1.mkv.lftp": b"x" * 4})
        for k in range(3):
            self.assertEqual([], self._reconcile({"Pack": None}, 1000.0 + k))
        self.assertTrue(self.own.has_record("Pack"))
        self.assertEqual("leftover", self._capture("Pack").problem)

    # Scanner-backed: the size reconcile sees is the one the local scanner reports

    def _scanned_size(self, name="a.mkv", folder=None):
        scanner = SystemScanner(folder or self.tmp)
        scanner.set_lftp_temp_suffix(Constants.LFTP_TEMP_FILE_SUFFIX)
        sizes = [f.size for f in scanner.scan() if f.name == name]
        self.assertEqual(1, len(sizes))
        return sizes[0]

    def test_reconcile_leftover_temp_scanner_empty_temp_voided(self):
        self._ensure_staging_root()
        self.assertEqual(ClaimResult.FRESH, self.own.claim("a.mkv", False))
        self._write("a.mkv.lftp", data=b"")
        size = self._scanned_size()
        self.assertEqual(0, size)
        self.assertEqual([], self._reconcile({"a.mkv": size}, 1000.0))
        self.assertEqual([("a.mkv", CAUSE_ABANDONED)], self._reconcile({"a.mkv": size}, 1001.0))

    def test_reconcile_leftover_temp_scanner_empty_temp_and_status_voided(self):
        """Two empty leftovers are still nothing written."""
        self._ensure_staging_root()
        self.assertEqual(ClaimResult.FRESH, self.own.claim("a.mkv", False))
        self._write("a.mkv.lftp", data=b"")
        self._write("a.mkv.lftp.lftp-pget-status", data=b"")
        size = self._scanned_size()
        self.assertEqual(0, size)
        self.assertEqual([], self._reconcile({"a.mkv": size}, 1000.0))
        self.assertEqual([("a.mkv", CAUSE_ABANDONED)], self._reconcile({"a.mkv": size}, 1001.0))

    def test_reconcile_staged_scanner_status_says_nothing_done_kept(self):
        """A non-empty status file in staging is content even when it parses to 0 bytes done."""
        self._stage_single_partial(data=b"", status=b"size=10\n0.pos=0\n0.limit=10\n")
        size = self._scanned_size(folder=self._staging_path("a.mkv"))
        self.assertEqual(0, size)
        for k in range(3):
            self.assertEqual([], self._reconcile({"a.mkv": size}, 1000.0 + k))
        self.assertTrue(self.own.has_record("a.mkv"))
        self.assertEqual("transferring", self.own.phase("a.mkv"))

    def test_reconcile_staged_scanner_partial_with_status_kept(self):
        self._stage_single_partial(data=b"x" * 4, status=b"size=10\n0.pos=7\n0.limit=10\n")
        size = self._scanned_size(folder=self._staging_path("a.mkv"))
        self.assertEqual(7, size)
        for k in range(3):
            self.assertEqual([], self._reconcile({"a.mkv": size}, 1000.0 + k))
        self.assertTrue(self.own.has_record("a.mkv"))
        self.assertEqual("transferring", self.own.phase("a.mkv"))


class TestStagedReleaseWalk(BaseTransferOwnershipTestCase):
    """
    The bounded walk that decides whether a staged release folder holds no
    file at all (such a release can never be published, so its claim ends).
    The walk never follows a link and answers "holds something" whenever it
    cannot finish.
    """

    def test_staged_release_walk_entry_limit(self):
        self._stage_folders("Three", "a", "b", "c")
        self._stage_folders("Four", "a", "b", "c", "d")
        with _entry_limit(3):
            self.assertTrue(self.own.staged_release_has_no_files("Three"))
            self.assertFalse(self.own.staged_release_has_no_files("Four"))
        self.assertTrue(self.own.staged_release_has_no_files("Four"))

    def test_staged_release_walk_depth_limit(self):
        self._stage_folders("Within", "a/b")
        self._stage_folders("Over", "a/b/c")
        with _depth_limit(2):
            self.assertTrue(self.own.staged_release_has_no_files("Within"))
            self.assertFalse(self.own.staged_release_has_no_files("Over"))
        self.assertTrue(self.own.staged_release_has_no_files("Over"))

    def test_staged_release_walk_over_limits_kept(self):
        """A staged folder too wide or too deep to walk to the end keeps its claim; with the
        default limits the same folder holds no file and the claim ends."""
        cases = (
            ("entries", lambda: _entry_limit(3), ("a", "b", "c", "d"), "Wide"),
            ("depth", lambda: _depth_limit(2), ("a/b/c",), "Deep"),
        )
        for label, limit, folders, root in cases:
            with self.subTest(limit=label):
                self._stage_folders(root, *folders)
                record_id = self.own.record_id(root)
                with limit():
                    for k in range(3):
                        self.assertEqual([], self._reconcile({root: None}, 1000.0 + k))
                self.assertEqual(record_id, self.own.record_id(root))
                self.assertEqual([], self._reconcile({root: None}, 2000.0))
                self.assertEqual([(root, CAUSE_ABANDONED)], self._reconcile({root: None}, 2001.0))

    def test_staged_release_walk_over_limit_content_seen_kept(self):
        """Content in a folder's own listing is seen before the walk goes deeper."""
        self._stage_folders("Pack", "a/b/c", files={"x.bin": b"x" * 4})
        record_id = self.own.record_id("Pack")
        with _depth_limit(2):
            self.assertFalse(self.own.staged_release_has_no_files("Pack"))
            for k in range(3):
                self.assertEqual([], self._reconcile({"Pack": None}, 1000.0 + k))
        self.assertEqual(record_id, self.own.record_id("Pack"))

    def test_staged_release_walk_symlink_swap_kept(self):
        """A walk that followed a link swapped in for a sub-folder would count an empty
        folder twice in a row and end the claim."""
        self._stage_folders("Pack", "sub")
        sub = self._staging_path("Pack", "Pack", "sub")
        target = os.path.join(self.parent, "target")
        os.mkdir(target)
        record_id = self.own.record_id("Pack")
        for k in range(3):
            if os.path.islink(sub):
                os.remove(sub)
            os.makedirs(sub, exist_ok=True)
            with patch("controller.transfer_ownership.os.open", side_effect=_open_swapping(sub, target)):
                self.assertEqual([], self._reconcile({"Pack": None}, 1000.0 + k))
            self.assertTrue(os.path.islink(sub))
        self.assertEqual(record_id, self.own.record_id("Pack"))
        self.assertEqual([], os.listdir(target))

    def test_staged_release_walk_closes_descriptors(self):
        """Every descriptor the walk opens is closed once, whatever the outcome."""
        target = os.path.join(self.parent, "swap-target")
        os.mkdir(target)

        def empty_tree(root):
            self._stage_folders(root, "a/b")

        def bytes_deep(root):
            self._stage_folders(root, files={"a/x.bin": b"x"})

        def symlink_deep(root):
            self._stage_folders(root, "a")
            os.symlink(target, self._staging_path(root, root, "a", "link"))

        def wide(root):
            self._stage_folders(root, "a", "b", "c", "d")

        def deep(root):
            self._stage_folders(root, "a/b/c")

        def nested(root):
            self._stage_folders(root, "sub")

        cases = (
            ("empty_tree", empty_tree, None, None),
            ("bytes_at_depth_2", bytes_deep, None, None),
            ("symlink_at_depth_2", symlink_deep, None, None),
            ("entry_limit", wide, "entries", None),
            ("depth_limit", deep, "depth", None),
            ("scandir_raises_for_sub_folder", nested, None, "scandir"),
            ("symlink_swap", nested, None, "swap"),
        )
        for label, build, limit, fault in cases:
            with self.subTest(case=label):
                root = "Fd_" + label
                build(root)
                log = _DescriptorLog(
                    _open_swapping(self._staging_path(root, root, "sub"), target) if fault == "swap" else None)
                patches = [patch("controller.transfer_ownership.os.open", side_effect=log.open),
                           patch("controller.transfer_ownership.os.close", side_effect=log.close)]
                if fault == "scandir":
                    patches.append(patch("controller.transfer_ownership.os.scandir",
                                         side_effect=_scandir_failing_after_first()))
                if limit == "entries":
                    patches.append(_entry_limit(3))
                elif limit == "depth":
                    patches.append(_depth_limit(2))
                with contextlib.ExitStack() as stack:
                    for p in patches:
                        stack.enter_context(p)
                    self.own.staged_release_has_no_files(root)
                if label == "empty_tree":
                    self.assertGreaterEqual(len(log.opened), 2)
                opened = collections.Counter(log.opened)
                closed = collections.Counter(fd for fd in log.closed if fd in opened)
                self.assertEqual(opened, closed)


class TestTransferOwnershipEligibility(BaseTransferOwnershipTestCase):
    """Prune eligibility: every file on disk owned and unchanged (D-03, D-04, D-17, D-19, D-21, D-23)."""

    # Helpers

    def _owned_pack(self, name="Pack", files=("e1.mkv", "sub/e2.mkv")):
        super()._owned_pack(name, files)

    def _owned_file(self, name="a.mkv"):
        self._publish(name, (name,), is_dir=False)

    def _files_on_disk(self):
        found = set()
        for dirpath, dirnames, filenames in os.walk(self.parent):
            for entry in dirnames + filenames:
                found.add(os.path.join(dirpath, entry))
        return found

    def _rewrite_same_size(self, rel, mtime_delta_ns=5_000_000_000):
        path = self._path(rel)
        st = os.lstat(path)
        with open(path, "wb") as f:
            f.write(b"q" * st.st_size)
        os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + mtime_delta_ns))
        return path

    def _patch_dev(self, own, target_path):
        real = own._stat_identity

        def fake(path):
            identity = real(path)
            if identity is not None and path == target_path:
                identity = dict(identity, dev=identity["dev"] + 1)
            return identity

        return patch.object(own, "_stat_identity", side_effect=fake)

    def _extract_pack(self):
        """Complete Pack holding a.rar and e1.mkv; returns (sources, record id)."""
        super()._owned_pack("Pack", ("a.rar", "e1.mkv"))
        sources = [self._ident(self._path("Pack/a.rar")), self._ident(self._path("Pack/e1.mkv"))]
        return sources, self.own.record_id("Pack")

    def _add(self, outputs, sources, record_id):
        return self.own.add_extracted("Pack", outputs, sources=sources, record_id=record_id,
                                      sources_complete=True)

    def _extracted(self):
        return self.persist.ownership_get("Pack")["extracted"]

    # Eligible items

    def test_eligible_owned_pack(self):
        self._owned_pack()
        self.assertIsNone(self.own.record_reason("Pack"))
        self.assertIsNone(self.own.content_reason("Pack"))

    def test_eligible_owned_file_root(self):
        self._owned_file()
        self.assertIsNone(self.own.record_reason("a.mkv"))
        self.assertIsNone(self.own.content_reason("a.mkv"))

    # PRUNE-07: a release completed by publication is prunable

    def test_owned_pruned_content_reason_none_after_publication(self):
        for name, is_dir in (("Pack", True), ("a.mkv", False)):
            with self.subTest(name=name):
                files = ("e1.mkv", "sub/e2.mkv") if is_dir else (name,)
                self._stage(name, files, is_dir)
                self.assertEqual(REASON_INCOMPLETE, self.own.content_reason(name))
                self._move_staged(name)
                self.assertEqual(REASON_INCOMPLETE, self.own.content_reason(name))
                self._finish_publication(name)
                self.assertEqual("published", self.own.phase(name))
                self.assertIsNone(self.own.record_reason(name))
                self.assertIsNone(self.own.content_reason(name))

    def test_owned_pruned_survives_restart_with_new_device_number(self):
        """After a restart the device number is not compared (D-23), so a remount that
        renumbers the device leaves a published release prunable."""
        self._owned_pack()
        persist2 = ControllerPersist.from_str(self.persist.to_str())
        own2 = TransferOwnership(self.context, persist2, self.logger, persist_callback=MagicMock())
        self.assertNotEqual(self.own._run_id, own2._run_id)
        self.assertEqual("published", own2.phase("Pack"))
        with self._patch_dev(own2, self._path("Pack/e1.mkv")), \
                self._patch_dev(own2, self._path("Pack/sub/e2.mkv")):
            self.assertIsNone(own2.record_reason("Pack"))
            self.assertIsNone(own2.content_reason("Pack"))
        with self._patch_dev(self.own, self._path("Pack/e1.mkv")):
            self.assertTrue(self.own.content_reason("Pack").startswith(REASON_CHANGED_PREFIX))

    def test_legacy_complete_record_still_prunable(self):
        """A completed record from before staging (no staging keys) keeps working: its
        recorded files are prunable and the existing lifetime rules still retire it."""
        for name, is_dir in (("Leg", True), ("leg.mkv", False)):
            with self.subTest(name=name):
                rel = "e1.mkv" if is_dir else name
                path = self._write(name + "/" + rel if is_dir else name)
                files = {rel: dict(self._stored(self._ident(path)), run="f" * 32)}
                seed_legacy_owned(self.persist, name, is_dir, files)
                self.assertEqual("legacy", self.own.phase(name))
                self.assertTrue(self.own.is_complete(name))
                self.assertIsNone(self.own.record_reason(name))
                self.assertIsNone(self.own.content_reason(name))
        extra = self._write("Leg/extra.nfo")
        self.assertEqual(REASON_UNOWNED_PREFIX + "extra.nfo", self.own.content_reason("Leg"))
        os.remove(extra)
        self.assertIsNone(self.own.content_reason("Leg"))
        result = self._reconcile({"Leg": None, "leg.mkv": 10, "Other": 5}, 1000.0)
        self.assertEqual([("Leg", CAUSE_LOCAL_GONE)], result)
        self.assertFalse(self.own.has_record("Leg"))
        self.assertTrue(self.own.has_record("leg.mkv"))

    def test_legacy_upgrade_no_record(self):
        self.persist.downloaded_file_names.add("Legacy")
        self.persist.imported_file_names.add("Legacy")
        self._write("Legacy/e1.mkv")
        self.assertEqual(REASON_NO_RECORD, self.own.record_reason("Legacy"))
        self.assertEqual(REASON_NO_RECORD, self.own.content_reason("Legacy"))

    def test_claimed_not_completed_incomplete(self):
        self.assertEqual(ClaimResult.FRESH, self.own.claim("Pack", True))
        self._write("Pack/e1.mkv")
        self.assertIsNone(self.own.record_reason("Pack"))
        self.assertEqual(REASON_INCOMPLETE, self.own.content_reason("Pack"))
        self.assertIn(REASON_INCOMPLETE, TRANSIENT_REASONS)

    # Content outside the record (D-04, D-17)

    def test_extra_file_subtitle_after_completion(self):
        self._owned_pack()
        self._write("Pack/e1.en.srt")
        reason = self.own.content_reason("Pack")
        self.assertTrue(reason.startswith(REASON_UNOWNED_PREFIX), reason)
        self.assertIn("e1.en.srt", reason)

    def test_late_disk_file_unknown_to_record(self):
        self._owned_pack()
        self._write("Pack/sub/deeper/late.nfo")
        self.assertEqual(REASON_UNOWNED_PREFIX + "sub/deeper/late.nfo", self.own.content_reason("Pack"))

    def test_metadata_files_block_and_are_named(self):
        self._owned_pack()
        self.assertIsNone(self.own.content_reason("Pack"))
        for rel in (".DS_Store", "@eaDir/e1.mkv/SYNOVIDEO_VIDEO_SCREENSHOT.jpg", "Thumbs.db"):
            with self.subTest(rel=rel):
                path = self._write("Pack/" + rel)
                try:
                    self.assertEqual(REASON_UNOWNED_PREFIX + rel, self.own.content_reason("Pack"))
                finally:
                    os.remove(path)
                    if rel.startswith("@eaDir/"):
                        shutil.rmtree(self._path("Pack/@eaDir"))

    def test_extra_file_listing_capped_at_five(self):
        self._owned_pack()
        extras = ["x{}.nfo".format(i) for i in range(7)]
        for rel in extras:
            self._write("Pack/" + rel)
        reason = self.own.content_reason("Pack")
        self.assertEqual(REASON_UNOWNED_PREFIX + ", ".join(sorted(extras)[:5]) + " (+2 more)", reason)

    def test_extra_file_name_with_crlf_sanitized(self):
        self._owned_pack()
        self._write("Pack/x\r\nINFO forged.mkv")
        reason = self.own.content_reason("Pack")
        self.assertTrue(reason.startswith(REASON_UNOWNED_PREFIX), reason)
        self.assertNotIn("\r", reason)
        self.assertNotIn("\n", reason)

    def test_extra_file_check_never_mutates_or_deletes(self):
        self._owned_pack()
        self._write("Pack/e1.en.srt")
        record_before = self.persist.ownership_get("Pack")
        files_before = self._files_on_disk()
        reason = self.own.content_reason("Pack")
        self.assertTrue(reason.startswith(REASON_UNOWNED_PREFIX), reason)
        self.assertEqual(record_before, self.persist.ownership_get("Pack"))
        self.assertEqual(files_before, self._files_on_disk())

    def test_import_moved_transferred_file_still_eligible(self):
        self._owned_pack()
        os.remove(self._path("Pack/e1.mkv"))
        self.assertIsNone(self.own.content_reason("Pack"))

    # Replaced files (D-19)

    def test_identity_mismatch_same_size_different_mtime(self):
        self._owned_pack()
        self._rewrite_same_size("Pack/e1.mkv")
        reason = self.own.content_reason("Pack")
        self.assertTrue(reason.startswith(REASON_CHANGED_PREFIX), reason)
        self.assertIn("e1.mkv", reason)

    def test_identity_mismatch_different_size(self):
        self._owned_pack()
        self._write("Pack/e1.mkv", b"z" * 99)
        reason = self.own.content_reason("Pack")
        self.assertTrue(reason.startswith(REASON_CHANGED_PREFIX), reason)
        self.assertIn("e1.mkv", reason)

    def test_identity_mismatch_new_inode_same_size_and_times(self):
        self._owned_pack()
        path = self._path("Pack/e1.mkv")
        st = os.lstat(path)
        replacement = self._write("Pack/e1.mkv.new", b"r" * st.st_size)
        os.replace(replacement, path)
        os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))
        st2 = os.lstat(path)
        if st2.st_ino == st.st_ino:
            self.skipTest("filesystem reused the inode number for the replacement file")
        self.assertEqual((st.st_size, st.st_mtime_ns), (st2.st_size, st2.st_mtime_ns))
        reason = self.own.content_reason("Pack")
        self.assertTrue(reason.startswith(REASON_CHANGED_PREFIX), reason)
        self.assertIn("e1.mkv", reason)

    # Device policy (D-23)

    def _restart_record(self, ino_delta=0):
        """A published Pack whose identity was captured in another run on another device number."""
        self._publish("Pack", ("e1.mkv",))
        st = os.lstat(self._path("Pack/e1.mkv"))
        record = self.persist.ownership_get("Pack")
        self.assertTrue(record["complete"])
        record["files"] = {"e1.mkv": {"size": st.st_size, "mtime_ns": st.st_mtime_ns,
                                      "ino": st.st_ino + ino_delta, "dev": st.st_dev + 1,
                                      "run": "f" * 32}}
        self.assertNotEqual("f" * 32, self.own._run_id)
        self.persist.ownership_put("Pack", record)

    def test_identity_device_policy_other_run_device_not_compared(self):
        self._restart_record()
        self.assertIsNone(self.own.content_reason("Pack"))

    def test_identity_device_policy_other_run_inode_always_compared(self):
        self._restart_record(ino_delta=1)
        reason = self.own.content_reason("Pack")
        self.assertTrue(reason.startswith(REASON_CHANGED_PREFIX), reason)

    def test_identity_device_policy_same_run_device_compared(self):
        self._owned_pack()
        with self._patch_dev(self.own, self._path("Pack/e1.mkv")):
            reason = self.own.content_reason("Pack")
        self.assertTrue(reason.startswith(REASON_CHANGED_PREFIX), reason)
        self.assertIn("e1.mkv", reason)

    def test_identity_device_policy_run_boundary_never_evicted(self):
        self._owned_pack()
        for i in range(20):
            self._owned_file("f{:02d}.mkv".format(i))
        with self._patch_dev(self.own, self._path("Pack/e1.mkv")):
            reason = self.own.content_reason("Pack")
        self.assertTrue(reason.startswith(REASON_CHANGED_PREFIX), reason)

    def test_identity_device_policy_restart_untouched_still_eligible(self):
        self._owned_pack()
        own2 = TransferOwnership(self.context, self.persist, self.logger, persist_callback=MagicMock())
        self.assertNotEqual(self.own._run_id, own2._run_id)
        self.assertIsNone(own2.content_reason("Pack"))

    # Fail closed (D-21 condition a)

    def test_identity_fail_closed_bad_recorded_identity(self):
        self._owned_pack()
        self.assertIsNone(self.own.content_reason("Pack"))
        original = copy.deepcopy(self.persist.ownership["Pack"]["files"]["e1.mkv"])
        no_mtime = dict(original)
        del no_mtime["mtime_ns"]
        no_run = dict(original)
        del no_run["run"]
        bad_identities = {"empty": {}, "no_mtime": no_mtime, "str_size": dict(original, size="10"),
                          "no_run": no_run, "zero_ino": dict(original, ino=0)}
        for label, bad in bad_identities.items():
            with self.subTest(bad=label):
                self.persist.ownership["Pack"]["files"]["e1.mkv"] = bad
                try:
                    reason = self.own.content_reason("Pack")
                    self.assertIsNotNone(reason)
                    self.assertTrue(reason.startswith(REASON_CHANGED_PREFIX), reason)
                    self.assertIn("e1.mkv", reason)
                finally:
                    self.persist.ownership["Pack"]["files"]["e1.mkv"] = copy.deepcopy(original)

    def test_identity_fail_closed_unreadable_file(self):
        self._owned_pack()
        target = self._path("Pack/e1.mkv")
        real = self.own._stat_identity
        with patch.object(self.own, "_stat_identity",
                          side_effect=lambda path: None if path == target else real(path)):
            reason = self.own.content_reason("Pack")
        self.assertEqual(REASON_UNOWNED_PREFIX + "e1.mkv", reason)

    def test_identity_fail_closed_scan_raises(self):
        self._owned_pack()
        self.logger.reset_mock()
        with patch.object(self.own, "_scan_disk", side_effect=RuntimeError("secret")):
            self.assertEqual(REASON_UNREADABLE, self.own.content_reason("Pack"))
        warnings = self._messages("warning")
        self.assertEqual(1, len(warnings))
        self.assertIn("RuntimeError", warnings[0])
        self.assertNotIn("secret", warnings[0])

    def test_identity_fail_closed_unknown_scan_status(self):
        self._owned_pack()
        with patch.object(self.own, "_scan_disk", return_value=("bogus", {})):
            self.assertEqual(REASON_UNREADABLE, self.own.content_reason("Pack"))

    # Extraction outputs (D-03)

    def test_extracted_recorded_output_eligible(self):
        sources, rid = self._extract_pack()
        out = self._ident(self._write("Pack/out/v.mkv", b"v" * 50))
        self.assertEqual(1, self._add([out], sources, rid))
        self.assertEqual({"out/v.mkv"}, set(self._extracted().keys()))
        self.assertIsNone(self.own.content_reason("Pack"))

    def test_extracted_unrecorded_output_blocks(self):
        self._extract_pack()
        self._write("Pack/out/other.mkv")
        self.assertEqual(REASON_UNOWNED_PREFIX + "out/other.mkv", self.own.content_reason("Pack"))

    def test_unowned_source_foreign_file_in_folder_refuses_outputs(self):
        sources, rid = self._extract_pack()
        self._write("Pack/part2.rar")
        out = self._ident(self._write("Pack/out/v.mkv", b"v" * 50))
        self.logger.reset_mock()
        self.assertEqual(0, self._add([out], sources, rid))
        self.assertEqual({}, self._extracted())
        warnings = [m for m in self._messages("warning") if "part2.rar" in m]
        self.assertEqual(1, len(warnings))

    def test_unowned_source_transferred_file_rewritten_refuses_outputs(self):
        sources, rid = self._extract_pack()
        out = self._ident(self._write("Pack/out/v.mkv", b"v" * 50))
        self._rewrite_same_size("Pack/e1.mkv")
        self.assertEqual(0, self._add([out], sources, rid))
        self.assertEqual({}, self._extracted())

    def test_extracted_output_identity_differs_from_disk_refused(self):
        sources, rid = self._extract_pack()
        out = self._ident(self._write("Pack/out/v.mkv", b"v" * 50))
        self._write("Pack/out/v.mkv", b"w" * 70)
        self.assertEqual(0, self._add([out], sources, rid))
        self.assertEqual({}, self._extracted())

    def test_extracted_output_no_longer_on_disk_skipped(self):
        sources, rid = self._extract_pack()
        out_v = self._ident(self._write("Pack/out/v.mkv", b"v" * 50))
        w_path = self._write("Pack/out/w.mkv", b"w" * 60)
        out_w = self._ident(w_path)
        os.remove(w_path)
        self.assertEqual(1, self._add([out_v, out_w], sources, rid))
        self.assertEqual({"out/v.mkv"}, set(self._extracted().keys()))

    def test_extracted_scan_unreadable_refused(self):
        sources, rid = self._extract_pack()
        out = self._ident(self._write("Pack/out/v.mkv", b"v" * 50))
        with patch.object(self.own, "_scan_disk", return_value=("unreadable", {})):
            self.assertEqual(0, self._add([out], sources, rid))
        self.assertEqual({}, self._extracted())

    # Completion and kept outputs

    def test_completion_race_pending_outputs(self):
        """Between completion and the application of kept extraction outputs the record
        is complete and the outputs are not on it yet: the answer is the retriable one."""
        own = self.own
        self._stage("Pack", ("a.rar", "e1.mkv"))
        self._move_staged("Pack")
        sources = [self._ident(self._path("Pack/a.rar")), self._ident(self._path("Pack/e1.mkv"))]
        out = self._ident(self._write("Pack/out/v.mkv", b"v" * 50))
        rid = own.record_id("Pack")
        self.assertEqual(0, own.add_extracted("Pack", [out], sources=sources, record_id=rid,
                                              sources_complete=True))
        self.assertEqual(rid, own._pending_extraction_id("Pack"))

        reached = threading.Event()
        release = threading.Event()
        original = own._record_extracted
        results = []

        def wrapper(*args, **kwargs):
            reached.set()
            release.wait(10)
            return original(*args, **kwargs)

        def run():
            try:
                results.append((own.complete_publication("Pack"), own.confirm_completion("Pack")))
            except BaseException as e:  # noqa: BLE001 - reported to the main thread
                results.append(e)

        with patch.object(own, "_record_extracted", side_effect=wrapper):
            thread = threading.Thread(target=run, daemon=True)
            thread.start()
            try:
                self.assertTrue(reached.wait(10))
                self.assertTrue(own.is_complete("Pack"))
                reason = own.content_reason("Pack")
                self.assertEqual(REASON_INCOMPLETE, reason)
                self.assertIn(reason, TRANSIENT_REASONS)
            finally:
                release.set()
                thread.join(10)
        self.assertFalse(thread.is_alive())
        self.assertEqual([(True, True)], results)
        self.assertIsNone(own.content_reason("Pack"))
        self.assertIn("out/v.mkv", self._extracted())

    def test_completion_race_no_pending_is_final(self):
        self._owned_pack()
        self._write("Pack/out/other.mkv")
        self.assertIsNone(self.own._pending_extraction_id("Pack"))
        self.assertEqual(REASON_UNOWNED_PREFIX + "out/other.mkv", self.own.content_reason("Pack"))

    def test_completion_race_other_generation_ignored(self):
        self._owned_pack()
        self.own._pending_extractions["Pack"] = ("f" * 32, {}, [])
        self.assertIsNone(self.own.content_reason("Pack"))
        self._write("Pack/out/other.mkv")
        self.assertEqual(REASON_UNOWNED_PREFIX + "out/other.mkv", self.own.content_reason("Pack"))

    # Links, replaced roots and unreadable folders

    def test_symlinks_inside_folder_unowned(self):
        self._owned_pack()
        self.assertIsNone(self.own.content_reason("Pack"))
        target_dir = os.path.join(self.parent, "elsewhere")
        os.mkdir(target_dir)
        for rel, target in (("link.mkv", self._path("Pack/e1.mkv")), ("ld", target_dir)):
            with self.subTest(rel=rel):
                link = self._path("Pack/" + rel)
                os.symlink(target, link)
                try:
                    self.assertEqual(REASON_UNOWNED_PREFIX + rel, self.own.content_reason("Pack"))
                finally:
                    os.remove(link)

    def test_replaced_dir_root_by_symlink(self):
        self._owned_pack()
        shutil.rmtree(self._path("Pack"))
        target_dir = os.path.join(self.parent, "elsewhere")
        os.mkdir(target_dir)
        os.symlink(target_dir, self._path("Pack"))
        self.assertEqual(REASON_REPLACED, self.own.content_reason("Pack"))

    def test_replaced_file_root_by_directory_or_symlink(self):
        self._owned_file()
        self.assertIsNone(self.own.content_reason("a.mkv"))
        path = self._path("a.mkv")
        os.remove(path)
        os.mkdir(path)
        self.assertEqual(REASON_REPLACED, self.own.content_reason("a.mkv"))
        os.rmdir(path)
        target = self._write("elsewhere.mkv")
        os.symlink(target, path)
        self.assertEqual(REASON_REPLACED, self.own.content_reason("a.mkv"))

    def test_local_copy_missing(self):
        self._owned_pack()
        shutil.rmtree(self._path("Pack"))
        self.assertEqual(REASON_LOCAL_MISSING, self.own.content_reason("Pack"))

    def test_walk_error_unreadable(self):
        self._owned_pack()

        def fake_walk(top, topdown=True, onerror=None, followlinks=False):
            if onerror is not None:
                onerror(OSError("denied"))
            return iter(())

        with patch("controller.transfer_ownership.os.walk", side_effect=fake_walk):
            reason = self.own.content_reason("Pack")
        self.assertEqual(REASON_UNREADABLE, reason)
        self.assertIn(reason, TRANSIENT_REASONS)

    def test_local_path_not_str_unreadable(self):
        self._owned_pack()
        self.context.config.lftp.local_path = 5
        self.assertEqual(REASON_UNREADABLE, self.own.content_reason("Pack"))

    def test_node_limit_too_many(self):
        self._owned_pack(files=("e1.mkv", "e2.mkv", "e3.mkv", "e4.mkv", "e5.mkv"))
        with patch("controller.transfer_ownership._AUTO_DELETE_BFS_NODE_LIMIT", 3):
            self.assertEqual(REASON_TOO_MANY, self.own.content_reason("Pack"))


class TestTransferOwnershipSkipLog(BaseTransferOwnershipTestCase):
    """Skipped-prune log: INFO once per item and reason, DEBUG on repeat (D-11, D-13)."""

    R1 = "transfer not verified complete"
    R2 = "unowned content in the folder: e1.en.srt"

    def _skips(self, level):
        return [m for m in self._messages(level) if m.startswith("Auto-delete skipped for ")]

    def test_skip_log_dedup_first_info_exact_text(self):
        self.own.log_skip("Pack", self.R1)
        self.assertEqual(["Auto-delete skipped for 'Pack': {}; local copy left in place".format(self.R1)],
                         self._skips("info"))

    def test_skip_log_dedup_repeat_is_debug(self):
        self.own.log_skip("Pack", self.R1)
        self.own.log_skip("Pack", self.R1)
        self.assertEqual(1, len(self._skips("info")))
        self.assertEqual(1, len(self._skips("debug")))

    def test_skip_log_dedup_changed_reason_info_again(self):
        self.own.log_skip("Pack", self.R1)
        self.own.log_skip("Pack", self.R1)
        self.own.log_skip("Pack", self.R2)
        infos = self._skips("info")
        self.assertEqual(2, len(infos))
        self.assertIn(self.R2, infos[1])

    def test_skip_log_dedup_per_item(self):
        self.own.log_skip("Pack", self.R1)
        self.own.log_skip("Other", self.R1)
        infos = self._skips("info")
        self.assertEqual(2, len(infos))
        self.assertIn("'Other'", infos[1])

    def test_skip_log_dedup_cleared_by_retire(self):
        self._owned_pack()
        self.own.log_skip("Pack", self.R1)
        self.assertTrue(self.own.retire("Pack", "pruned"))
        self.own.log_skip("Pack", self.R1)
        self.own.log_skip("Pack", self.R2)
        self.assertEqual(3, len(self._skips("info")))

    def test_skip_log_dedup_cleared_by_fresh_claim(self):
        self.own.log_skip("Fresh", self.R1)
        self.assertEqual(ClaimResult.FRESH, self.own.claim("Fresh", True))
        self.own.log_skip("Fresh", self.R1)
        self.assertEqual(2, len(self._skips("info")))

    def test_skip_log_dedup_name_with_crlf_sanitized(self):
        self.own.log_skip("Pack\r\nINFO forged", self.R1)
        infos = self._skips("info")
        self.assertEqual(1, len(infos))
        self.assertNotIn("\r", infos[0])
        self.assertNotIn("\n", infos[0])

    def test_skip_log_dedup_bounded_map_evicts(self):
        self.own.log_skip("R0000", self.R1)
        for i in range(1, 1001):
            self.own.log_skip("R{:04d}".format(i), self.R1)
        self.assertEqual(1001, len(self._skips("info")))
        self.own.log_skip("R0000", self.R1)
        self.assertEqual(1002, len(self._skips("info")))
        self.assertLessEqual(len(self.own._last_logged), 1000)


if __name__ == "__main__":
    unittest.main()
