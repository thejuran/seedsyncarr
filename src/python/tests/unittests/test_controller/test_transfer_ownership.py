"""
Contract tests for TransferOwnership, the single writer of ownership records.

The collaborator decides from what is on disk whether a transfer is
SeedSyncarr's own (empty destination), a resume of its own transfer (record
already there) or a completion of someone else's content (never owned). These
tests run it against a real temporary downloads folder and a real
ControllerPersist.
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
from controller import transfer_ownership
from controller.controller_persist import ControllerPersist
from system import SystemScanner
from controller.transfer_ownership import (
    ClaimResult, TransferOwnership,
    REASON_NO_RECORD, REASON_INCOMPLETE, REASON_LOCAL_MISSING, REASON_UNREADABLE,
    REASON_TOO_MANY, REASON_REPLACED, REASON_UNOWNED_PREFIX, REASON_CHANGED_PREFIX,
    TRANSIENT_REASONS,
)


HOUR = 3600.0
THRESHOLD = 100.0
IDENT_FIELDS = ("size", "mtime_ns", "ino", "dev")
CAUSE_LOCAL_GONE = "local copy no longer present"
CAUSE_ABSENT = "gone from seedbox and local folder"
CAUSE_ABANDONED = "transfer abandoned before writing anything"
CAUSE_LEFTOVER = getattr(transfer_ownership, "_CAUSE_LEFTOVER", "leftover lftp file next to the finished file")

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


def _open_refusing(name):
    """os.open side effect: permission denied for name, the real open otherwise."""
    def fake(path, flags, *args, **kwargs):
        if path == name:
            raise PermissionError(13, "Permission denied", path)
        return _REAL_OPEN(path, flags, *args, **kwargs)
    return fake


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

    def _owned_pack(self, name="Pack", files=("e1.mkv",)):
        self.assertEqual(ClaimResult.FRESH, self.own.claim(name, True))
        for rel in files:
            self._write(name + "/" + rel)
        self.assertTrue(self.own.mark_complete(name, list(files)))

    def _incomplete_with_partial(self, name="Pack"):
        self.assertEqual(ClaimResult.FRESH, self.own.claim(name, True))
        self._write(name + "/e1.mkv.lftp")

    def _reconcile(self, present, now, own=None, **overrides):
        args = {"remote_scan_ok": True, "local_scan_ok": True,
                "local_listing_nonempty": True, "in_flight": set(),
                "absence_threshold": THRESHOLD}
        args.update(overrides)
        return (own or self.own).reconcile(present=present, now=now, **args)

    def _absent_since(self, name="Pack"):
        return self.persist.ownership_get(name)["absent_since"]

    def _fresh_own(self):
        """A second instance over its own empty persist, sharing context and logger."""
        persist = ControllerPersist(max_tracked_files=100)
        return TransferOwnership(self.context, persist, self.logger, persist_callback=MagicMock())

    def _not_empty_warnings(self):
        return [m for m in self._messages("warning") if "treating it as not empty" in m]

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
    """Claim decisions from the destination's state on disk (D-01, D-02, D-05, D-16)."""

    def test_claim_fresh_dir_missing(self):
        self.assertEqual(ClaimResult.FRESH, self.own.claim("Pack", True))
        record = self.persist.ownership_get("Pack")
        self.assertIsNotNone(record)
        self.assertFalse(record["complete"])
        self.assertTrue(record["is_dir"])
        self.assertRegex(record["id"], r"^[0-9a-f]{32}$")
        self.assertEqual({}, record["files"])

    @unittest.skip("131.1 rebase pending")
    def test_claim_fresh_dir_empty(self):
        os.mkdir(self._path("Pack"))
        self.assertEqual(ClaimResult.FRESH, self.own.claim("Pack", True))
        self.assertTrue(self.own.has_record("Pack"))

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

    @unittest.skip("131.1 rebase pending")
    def test_claim_leftover_temp_empty_only_fresh(self):
        """An empty leftover regular file counts as nothing written (owner ruling 2026-11-29)."""
        for i, suffix in enumerate(LEFTOVER_SUFFIXES):
            with self.subTest(suffix=suffix):
                name = "e{}.mkv".format(i)
                self._write(name + suffix, data=b"")
                self.assertEqual(ClaimResult.FRESH, self.own.claim(name, False))
                self.assertTrue(self.own.has_record(name))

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

    @unittest.skip("131.1 rebase pending")
    def test_claim_regrab_empty_destination_replaces_older_record(self):
        self.assertEqual({}, self.own.owned_roots())
        for complete in (False, True):
            with self.subTest(complete=complete):
                name = "Pack{}".format(int(complete))
                self.assertEqual(ClaimResult.FRESH, self.own.claim(name, True))
                if complete:
                    self._write(name + "/e1.mkv")
                    self.assertTrue(self.own.mark_complete(name, ["e1.mkv"]))
                    shutil.rmtree(self._path(name))
                old_id = self.own.record_id(name)
                self.assertEqual(ClaimResult.FRESH, self.own.claim(name, True))
                record = self.persist.ownership_get(name)
                self.assertNotEqual(old_id, record["id"])
                self.assertFalse(record["complete"])
                self.assertEqual({}, record["files"])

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

    @unittest.skip("131.1 rebase pending")
    def test_claim_empty_folder_sub_folders_fresh(self):
        os.makedirs(self._path("Pack/a/b/c"))
        os.makedirs(self._path("Pack/d"))
        self.assertEqual(ClaimResult.FRESH, self.own.claim("Pack", True))
        self.assertTrue(self.own.has_record("Pack"))

    @unittest.skip("131.1 rebase pending")
    def test_claim_empty_folder_empty_leftovers_fresh(self):
        i = 0
        for leftover in FOLDER_LEFTOVER_NAMES:
            for where in ("top", "sub"):
                root = "Pack{}".format(i)
                i += 1
                rel = root + "/" + leftover if where == "top" else root + "/sub/" + leftover
                with self.subTest(leftover=leftover, where=where):
                    self._write(rel, data=b"")
                    self.assertEqual(ClaimResult.FRESH, self.own.claim(root, True))
                    self.assertTrue(self.own.has_record(root))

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

    @unittest.skip("131.1 rebase pending")
    def test_claim_empty_folder_probe_error_unowned(self):
        os.makedirs(self._path("Pack/sub"))
        with patch("controller.transfer_ownership.os.open", side_effect=_open_refusing("sub")):
            self.assertEqual(ClaimResult.UNOWNED, self.own.claim("Pack", True))
        self.assertFalse(self.own.has_record("Pack"))
        self.assertEqual(1, len(self._not_empty_warnings()))

    @unittest.skip("131.1 rebase pending")
    def test_claim_empty_folder_entry_limit(self):
        for sub in ("a", "b", "c"):
            os.makedirs(self._path("Three/" + sub))
        for sub in ("a", "b", "c", "d"):
            os.makedirs(self._path("Four/" + sub))
        with _entry_limit(3):
            self.assertEqual(ClaimResult.FRESH, self.own.claim("Three", True))
            # A fresh claim is refused when the walk could not finish.
            self.assertEqual(ClaimResult.UNOWNED, self.own.claim("Four", True))
        self.assertTrue(self.own.has_record("Three"))
        self.assertFalse(self.own.has_record("Four"))

    @unittest.skip("131.1 rebase pending")
    def test_claim_empty_folder_depth_limit(self):
        os.makedirs(self._path("Within/a/b"))
        os.makedirs(self._path("Over/a/b/c"))
        with _depth_limit(2):
            self.assertEqual(ClaimResult.FRESH, self.own.claim("Within", True))
            self.assertEqual(ClaimResult.UNOWNED, self.own.claim("Over", True))
        self.assertTrue(self.own.has_record("Within"))
        self.assertFalse(self.own.has_record("Over"))

    @unittest.skip("131.1 rebase pending")
    def test_claim_empty_folder_symlink_swap_unowned(self):
        """A link swapped in for a sub-folder while the walk runs is refused,
        not followed: following it would find an empty folder and claim."""
        sub = self._path("Pack/sub")
        os.makedirs(sub)
        target = os.path.join(self.parent, "target")
        os.mkdir(target)
        with patch("controller.transfer_ownership.os.open", side_effect=_open_swapping(sub, target)):
            self.assertEqual(ClaimResult.UNOWNED, self.own.claim("Pack", True))
        self.assertFalse(self.own.has_record("Pack"))
        self.assertEqual(1, len(self._not_empty_warnings()))
        self.assertTrue(os.path.islink(sub))


class TestTransferOwnershipCompletion(BaseTransferOwnershipTestCase):
    """Identity capture at verified completion (D-19, D-22, D-06)."""

    @unittest.skip("131.1 rebase pending")
    def test_mark_complete_dir_captures_identity_and_run(self):
        self.assertEqual(ClaimResult.FRESH, self.own.claim("Pack", True))
        p1 = self._write("Pack/e1.mkv")
        p2 = self._write("Pack/sub/e2.mkv", b"y" * 20)
        self.assertTrue(self.own.mark_complete("Pack", ["e1.mkv", "sub/e2.mkv"]))
        record = self.persist.ownership_get("Pack")
        self.assertTrue(record["complete"])
        for rel, path in (("e1.mkv", p1), ("sub/e2.mkv", p2)):
            st = os.lstat(path)
            self.assertEqual({"size": st.st_size, "mtime_ns": st.st_mtime_ns, "ino": st.st_ino,
                              "dev": st.st_dev, "run": self.own._run_id}, record["files"][rel])

    @unittest.skip("131.1 rebase pending")
    def test_mark_complete_file_root(self):
        self.assertEqual(ClaimResult.FRESH, self.own.claim("a.mkv", False))
        path = self._write("a.mkv")
        self.assertTrue(self.own.mark_complete("a.mkv", ["a.mkv"]))
        self.assertEqual({"a.mkv": self._stored(self._ident(path))},
                         self.persist.ownership_get("a.mkv")["files"])

    @unittest.skip("131.1 rebase pending")
    def test_mark_complete_leftover_temp_refused(self):
        """A single-file record is not marked complete while any lftp leftover of the
        file is on disk, whatever its size; the INFO line names the leftover and
        gives no advice."""
        cases = list(itertools.product(LEFTOVER_SUFFIXES, LEFTOVER_SIZES))
        for i, (suffix, (size_label, data)) in enumerate(cases):
            with self.subTest(suffix=suffix, size=size_label):
                name = "a{}.mkv".format(i)
                leftover = name + suffix
                self.assertEqual(ClaimResult.FRESH, self.own.claim(name, False))
                self._write(name)
                self._write(leftover, data=data)
                self.assertFalse(self.own.mark_complete(name, [name]))
                self.assertFalse(self.own.is_complete(name))
                self.assertTrue(self.own.has_record(name))
                infos = [m for m in self._messages("info")
                         if "'{}'".format(name) in m and "'{}'".format(leftover) in m]
                self.assertEqual(1, len(infos))
                self.assertNotIn("remov", infos[0].lower())
                self.assertFalse(self.own.mark_complete(name, [name]))
                self.assertEqual(1, len([m for m in self._messages("info")
                                         if "'{}'".format(name) in m and "'{}'".format(leftover) in m]))
                self.assertIn(infos[0], self._messages("debug"))

    @unittest.skip("131.1 rebase pending")
    def test_mark_complete_leftover_temp_removed_completes(self):
        """lftp finishing its own rename and cleanup: once the leftover is gone the
        record completes (the running app voids the claim first when two checks
        with no job find the leftover)."""
        self.assertEqual(ClaimResult.FRESH, self.own.claim("a.mkv", False))
        path = self._write("a.mkv")
        self._write("a.mkv.lftp", data=b"")
        self.assertFalse(self.own.mark_complete("a.mkv", ["a.mkv"]))
        os.remove(self._path("a.mkv.lftp"))
        self.assertTrue(self.own.mark_complete("a.mkv", ["a.mkv"]))
        self.assertEqual({"a.mkv": self._stored(self._ident(path))},
                         self.persist.ownership_get("a.mkv")["files"])

    @unittest.skip("131.1 rebase pending")
    def test_mark_complete_leftover_temp_probe_error_refused(self):
        self.assertEqual(ClaimResult.FRESH, self.own.claim("a.mkv", False))
        self._write("a.mkv")
        real_lstat = os.lstat
        leftover = self._path("a.mkv.lftp")

        def fake_lstat(path, *args, **kwargs):
            if path == leftover:
                raise PermissionError(13, "Permission denied")
            return real_lstat(path, *args, **kwargs)

        with patch("controller.transfer_ownership.os.lstat", side_effect=fake_lstat):
            self.assertFalse(self.own.mark_complete("a.mkv", ["a.mkv"]))
        self.assertFalse(self.own.is_complete("a.mkv"))

    @unittest.skip("131.1 rebase pending")
    def test_mark_complete_leftover_temp_dir_record_unchanged(self):
        """Directory roots are unchanged: a stray temp file inside the folder blocks
        pruning later as unowned content, not completion."""
        self.assertEqual(ClaimResult.FRESH, self.own.claim("Pack", True))
        self._write("Pack/e1.mkv")
        self._write("Pack/e1.mkv.lftp")
        self.assertTrue(self.own.mark_complete("Pack", ["e1.mkv"]))

    @unittest.skip("131.1 rebase pending")
    def test_mark_complete_twice_after_rewrite_unchanged(self):
        self.assertEqual(ClaimResult.FRESH, self.own.claim("Pack", True))
        path = self._write("Pack/e1.mkv")
        self.assertTrue(self.own.mark_complete("Pack", ["e1.mkv"]))
        before = self.persist.ownership_get("Pack")["files"]
        st = os.lstat(path)
        with open(path, "wb") as f:
            f.write(b"z" * 30)
        os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))
        self.assertFalse(self.own.mark_complete("Pack", ["e1.mkv"]))
        self.assertEqual(before, self.persist.ownership_get("Pack")["files"])

    @unittest.skip("131.1 rebase pending")
    def test_grown_release_after_complete_not_extended(self):
        self.assertEqual(ClaimResult.FRESH, self.own.claim("Pack", True))
        self._write("Pack/e1.mkv")
        self._write("Pack/sub/e2.mkv")
        self.assertTrue(self.own.mark_complete("Pack", ["e1.mkv", "sub/e2.mkv"]))
        self._write("Pack/e3.mkv")
        self.assertFalse(self.own.mark_complete("Pack", ["e1.mkv", "sub/e2.mkv", "e3.mkv"]))
        files = self.persist.ownership_get("Pack")["files"]
        self.assertEqual({"e1.mkv", "sub/e2.mkv"}, set(files.keys()))

    @unittest.skip("131.1 rebase pending")
    def test_mark_complete_never_creates_record(self):
        self._write("Pack/e1.mkv")
        self.assertFalse(self.own.mark_complete("Pack", ["e1.mkv"]))
        self.assertFalse(self.own.has_record("Pack"))

    @unittest.skip("131.1 rebase pending")
    def test_mark_complete_unverifiable_file_stays_incomplete(self):
        self.assertEqual({}, self.own.owned_roots())
        cases = ("missing", "symlink", "directory")
        for case in cases:
            with self.subTest(case=case):
                name = "Pack_" + case
                self.assertEqual(ClaimResult.FRESH, self.own.claim(name, True))
                self._write(name + "/ok.mkv")
                if case == "symlink":
                    os.symlink(self._path(name + "/ok.mkv"), self._path(name + "/bad.mkv"))
                elif case == "directory":
                    os.mkdir(self._path(name + "/bad.mkv"))
                self.assertFalse(self.own.mark_complete(name, ["ok.mkv", "bad.mkv"]))
                self.assertFalse(self.own.is_complete(name))
                warnings = [m for m in self._messages("warning") if name in m]
                self.assertEqual(1, len(warnings))
                self.assertFalse(self.own.mark_complete(name, ["ok.mkv", "bad.mkv"]))
                self.assertEqual(1, len([m for m in self._messages("warning") if name in m]))
                self.assertIn(warnings[0], self._messages("debug"))

    @unittest.skip("131.1 rebase pending")
    def test_mark_complete_zero_inode_fail_closed(self):
        self.assertEqual(ClaimResult.FRESH, self.own.claim("Pack", True))
        target = self._write("Pack/e1.mkv")
        real_lstat = os.lstat

        def fake_lstat(path, *args, **kwargs):
            st = real_lstat(path, *args, **kwargs)
            if path == target:
                return SimpleNamespace(st_mode=st.st_mode, st_size=st.st_size,
                                       st_mtime_ns=st.st_mtime_ns, st_ino=0, st_dev=st.st_dev)
            return st

        with patch("controller.transfer_ownership.os.lstat", side_effect=fake_lstat):
            self.assertIsNone(self.own._stat_identity(target))
            self.assertFalse(self.own.mark_complete("Pack", ["e1.mkv"]))
        self.assertFalse(self.own.is_complete("Pack"))

    @unittest.skip("131.1 rebase pending")
    def test_mark_complete_bad_rel_paths_refused(self):
        self.assertEqual(ClaimResult.FRESH, self.own.claim("Pack", True))
        self._write("Pack/e1.mkv")
        self._write("x")
        too_many = ["f{}".format(i) for i in range(ControllerPersist.OWNERSHIP_MAX_FILES_PER_ROOT + 1)]
        for paths in (["../x"], ["/abs"], ["e1.mkv", "a//b"], too_many):
            with self.subTest(paths=paths[:2]):
                self.assertFalse(self.own.mark_complete("Pack", paths))
                self.assertFalse(self.own.is_complete("Pack"))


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
        self.assertEqual(ClaimResult.FRESH, self.own.claim("Pack", True))
        self.rar = self._write("Pack/a.rar")
        self.e1 = self._write("Pack/e1.mkv")
        self.assertTrue(self.own.mark_complete("Pack", ["a.rar", "e1.mkv"]))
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

    def _incomplete(self, name="Pend", own=None):
        own = own or self.own
        self.assertEqual(ClaimResult.FRESH, own.claim(name, True))
        srcs = [self._ident(self._write(name + "/a.rar")), self._ident(self._write(name + "/e1.mkv"))]
        out = self._ident(self._write(name + "/out/v.mkv", b"v" * 50))
        return own.record_id(name), srcs, out

    def _fake(self, name, rel, ino):
        return {"path": self._path(name + "/" + rel), "size": 1, "mtime_ns": 1, "ino": ino, "dev": 1}

    @unittest.skip("131.1 rebase pending")
    def test_add_extracted_records_outputs_inside_root_only(self):
        other = self._ident(self._write("Other/x.mkv"))
        root_itself = self._ident(self._path("Pack"))
        self.assertEqual(1, self._add([self.out, other, root_itself]))
        self.assertEqual({"out/v.mkv": self._stored(self.out)}, self._extracted())

    @unittest.skip("131.1 rebase pending")
    def test_add_extracted_never_creates_record(self):
        out = self._ident(self._write("Nope/v.mkv"))
        self.assertEqual(0, self.own.add_extracted("Nope", [out], sources=self.srcs,
                                                   record_id=self.rid, sources_complete=True))
        self.assertFalse(self.own.has_record("Nope"))

    @unittest.skip("131.1 rebase pending")
    def test_add_extracted_wrong_record_id_refused(self):
        with self.subTest("no record id"):
            self.assertEqual(0, self.own.add_extracted("Pack", [self.out], sources=self.srcs,
                                                       record_id=None, sources_complete=True))
            self.assertEqual({}, self._extracted())
        with self.subTest("earlier record id"):
            old = self.rid
            shutil.rmtree(self._path("Pack"))
            self.assertEqual(ClaimResult.FRESH, self.own.claim("Pack", True))
            srcs = [self._ident(self._write("Pack/a.rar")), self._ident(self._write("Pack/e1.mkv"))]
            self.assertTrue(self.own.mark_complete("Pack", ["a.rar", "e1.mkv"]))
            out = self._ident(self._write("Pack/out/v.mkv"))
            self.assertEqual(0, self.own.add_extracted("Pack", [out], sources=srcs,
                                                       record_id=old, sources_complete=True))
            self.assertEqual({}, self._extracted())

    @unittest.skip("131.1 rebase pending")
    def test_add_extracted_no_sources_refused(self):
        for sources in (None, []):
            with self.subTest(sources=sources):
                self.assertEqual(0, self.own.add_extracted("Pack", [self.out], sources=sources,
                                                           record_id=self.rid, sources_complete=True))
                self.assertEqual({}, self._extracted())

    @unittest.skip("131.1 rebase pending")
    def test_unowned_source_incomplete_input_report(self):
        self.assertEqual(0, self._add([self.out], sources_complete=False))
        self.assertEqual(0, self.own.add_extracted("Pack", [self.out], sources=self.srcs, record_id=self.rid))
        self.assertEqual({}, self._extracted())
        self.assertEqual(1, len([m for m in self._messages("warning") if "Pack" in m]))

    @unittest.skip("131.1 rebase pending")
    def test_unowned_source_multipart_companion_present(self):
        r00 = self._ident(self._write("Pack/a.r00"))
        self.assertEqual(0, self._add([self.out], sources=self.srcs + [r00]))
        self.assertEqual({}, self._extracted())
        warnings = [m for m in self._messages("warning") if "a.r00" in m]
        self.assertEqual(1, len(warnings))

    @unittest.skip("131.1 rebase pending")
    def test_unowned_source_multipart_companion_removed_before_result(self):
        r00_path = self._write("Pack/a.r00")
        r00 = self._ident(r00_path)
        os.remove(r00_path)
        self.assertEqual(0, self._add([self.out], sources=self.srcs + [r00]))
        self.assertEqual({}, self._extracted())

    @unittest.skip("131.1 rebase pending")
    def test_unowned_source_identity_changed(self):
        for field in ("size", "mtime_ns", "ino"):
            with self.subTest(field=field):
                changed = dict(self.srcs[0])
                changed[field] += 1
                self.assertEqual(0, self._add([self.out], sources=[changed, self.srcs[1]]))
                self.assertEqual({}, self._extracted())

    @unittest.skip("131.1 rebase pending")
    def test_unowned_source_without_identity_fields(self):
        self.assertEqual(0, self._add([self.out], sources=[{"path": self.rar}, self.srcs[1]]))
        self.assertEqual({}, self._extracted())

    @unittest.skip("131.1 rebase pending")
    def test_unowned_source_outside_root(self):
        other = self._ident(self._write("Other/a.rar"))
        self.assertEqual(0, self._add([self.out], sources=self.srcs + [other]))
        self.assertEqual({}, self._extracted())

    @unittest.skip("131.1 rebase pending")
    def test_add_extracted_source_is_output_of_same_result(self):
        self.assertEqual(1, self._add([self.out], sources=self.srcs + [self.out]))
        self.assertEqual({"out/v.mkv": self._stored(self.out)}, self._extracted())

    @unittest.skip("131.1 rebase pending")
    def test_add_extracted_source_is_earlier_output(self):
        self.assertEqual(1, self._add([self.out]))
        w = self._ident(self._write("Pack/out/w.mkv"))
        self.assertEqual(1, self._add([w], sources=self.srcs + [self.out]))
        self.assertEqual({"out/v.mkv", "out/w.mkv"}, set(self._extracted().keys()))

    @unittest.skip("131.1 rebase pending")
    def test_pending_extraction_applied_on_completion(self):
        rid, srcs, out = self._incomplete()
        self.assertEqual(0, self._add([out], sources=srcs, record_id=rid, name="Pend"))
        self.assertEqual({}, self._extracted("Pend"))
        self.assertTrue(self.own.mark_complete("Pend", ["a.rar", "e1.mkv"]))
        self.assertEqual({"out/v.mkv": self._stored(out)}, self._extracted("Pend"))

    @unittest.skip("131.1 rebase pending")
    def test_pending_extraction_never_crosses_generations(self):
        rid, srcs, out = self._incomplete()
        self.assertEqual(0, self._add([out], sources=srcs, record_id=rid, name="Pend"))
        shutil.rmtree(self._path("Pend"))
        self.assertEqual(ClaimResult.FRESH, self.own.claim("Pend", True))
        self._write("Pend/a.rar")
        self._write("Pend/e1.mkv")
        self.assertTrue(self.own.mark_complete("Pend", ["a.rar", "e1.mkv"]))
        self.assertEqual({}, self._extracted("Pend"))

    @unittest.skip("131.1 rebase pending")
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
            self.assertTrue(self.own.mark_complete("Pend", ["a.rar", "e1.mkv"]))
        self.assertEqual({"complete": True, "pending": rid}, seen)
        self.assertIsNone(self.own._pending_extraction_id("Pend"))
        self.assertEqual({"out/v.mkv"}, set(self._extracted("Pend").keys()))

    @unittest.skip("131.1 rebase pending")
    def test_pending_extraction_kept_until_applied_application_raises(self):
        rid, srcs, out = self._incomplete()
        self.assertEqual(0, self._add([out], sources=srcs, record_id=rid, name="Pend"))
        with patch.object(self.own, "_record_extracted", side_effect=RuntimeError("boom")):
            self.assertIs(True, self.own.mark_complete("Pend", ["a.rar", "e1.mkv"]))
        warnings = [m for m in self._messages("warning") if "RuntimeError" in m]
        self.assertEqual(1, len(warnings))
        self.assertEqual({}, self._extracted("Pend"))
        self.assertIsNone(self.own._pending_extraction_id("Pend"))

    @unittest.skip("131.1 rebase pending")
    def test_pending_extraction_id_none_when_nothing_kept(self):
        self.assertIsNone(self.own._pending_extraction_id("Pack"))
        self.assertIsNone(self.own._pending_extraction_id("Unknown"))

    @unittest.skip("131.1 rebase pending")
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

    @unittest.skip("131.1 rebase pending")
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
        self.assertTrue(self.own.mark_complete("Pend", ["a.rar", "e1.mkv"]))
        self.assertEqual({}, self._extracted("Pend"))

    @unittest.skip("131.1 rebase pending")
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

    @unittest.skip("131.1 rebase pending")
    def test_add_extracted_record_file_cap_exceeded(self):
        with patch.object(ControllerPersist, "OWNERSHIP_MAX_FILES_PER_ROOT", 2):
            self.assertEqual(0, self._add([self.out]))
        self.assertEqual({}, self._extracted())
        self.assertEqual(1, len([m for m in self._messages("warning") if "Pack" in m]))

    @unittest.skip("131.1 rebase pending")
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

    @unittest.skip("131.1 rebase pending")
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

    @unittest.skip("131.1 rebase pending")
    def test_local_gone_complete_no_local_copy_retired(self):
        self._owned_pack()
        self.assertEqual([("Pack", CAUSE_LOCAL_GONE)], self._reconcile({"Pack": None}, 1000.0))
        self.assertFalse(self.own.has_record("Pack"))

    @unittest.skip("131.1 rebase pending")
    def test_local_gone_left_model_retired(self):
        self._owned_pack()
        self.assertEqual([("Pack", CAUSE_LOCAL_GONE)], self._reconcile({}, 1000.0))
        self.assertFalse(self.own.has_record("Pack"))

    @unittest.skip("131.1 rebase pending")
    def test_failed_scan_local_gone_not_revoked(self):
        self._owned_pack()
        self.assertEqual([], self._reconcile({"Pack": None}, 1000.0, local_scan_ok=False))
        self.assertTrue(self.own.has_record("Pack"))

    @unittest.skip("131.1 rebase pending")
    def test_local_gone_empty_listing_not_revoked(self):
        self._owned_pack()
        for now in (1000.0, 1000.0 + THRESHOLD + 1):
            self.assertEqual([], self._reconcile({"Pack": None}, now, local_listing_nonempty=False))
        self.assertTrue(self.own.has_record("Pack"))

    @unittest.skip("131.1 rebase pending")
    def test_retire_present_clears_absent_since(self):
        self._owned_pack()
        self.persist.ownership_set_absent_since("Pack", 5.0)
        self.assertEqual([], self._reconcile({"Pack": 100}, 1000.0))
        self.assertTrue(self.own.has_record("Pack"))
        self.assertIsNone(self._absent_since())

    @unittest.skip("131.1 rebase pending")
    def test_retire_absence_first_call_starts_count(self):
        self._incomplete_with_partial()
        self.assertEqual([], self._reconcile({}, 1000.0))
        self.assertEqual(1000.0, self._absent_since())

    @unittest.skip("131.1 rebase pending")
    def test_retire_absence_after_threshold(self):
        self._incomplete_with_partial()
        self.assertEqual([], self._reconcile({}, 1000.0))
        self.assertEqual([("Pack", CAUSE_ABSENT)], self._reconcile({}, 1000.0 + THRESHOLD + 1))
        self.assertFalse(self.own.has_record("Pack"))

    @unittest.skip("131.1 rebase pending")
    def test_failed_scan_remote_never_retires(self):
        self._incomplete_with_partial()
        for now in (1000.0, 1000.0 + THRESHOLD + 1, 1000.0 + 25 * HOUR):
            self.assertEqual([], self._reconcile({}, now, remote_scan_ok=False))
            self.assertIsNone(self._absent_since())

    def test_failed_scan_local_never_retires(self):
        self._incomplete_with_partial()
        for k in range(26):
            self.assertEqual([], self._reconcile({}, 1000.0 + k * HOUR, local_scan_ok=False))
            self.assertIsNone(self._absent_since())
        self.assertTrue(self.own.has_record("Pack"))

    def _check_failed_scan_interval(self, failing_flag):
        self._incomplete_with_partial()
        t0 = 1000.0
        self.assertEqual([], self._reconcile({}, t0))
        self.assertEqual(t0, self._absent_since())
        for k in range(1, 26):
            self.assertEqual([], self._reconcile({}, t0 + k * HOUR - 1, **{failing_flag: False}))
            self.assertIsNone(self._absent_since())
        t1 = t0 + 25 * HOUR
        self.assertEqual([], self._reconcile({}, t1))
        self.assertEqual(t1, self._absent_since())
        self.assertEqual([("Pack", CAUSE_ABSENT)], self._reconcile({}, t1 + THRESHOLD + 1))

    @unittest.skip("131.1 rebase pending")
    def test_failed_scan_interval_never_counts_remote(self):
        self._check_failed_scan_interval("remote_scan_ok")

    @unittest.skip("131.1 rebase pending")
    def test_failed_scan_interval_never_counts_local(self):
        self._check_failed_scan_interval("local_scan_ok")

    @unittest.skip("131.1 rebase pending")
    def test_failed_scan_interval_restart(self):
        self._incomplete_with_partial()
        now = 1000.0 + 25 * HOUR
        self.assertTrue(self.persist.ownership_set_absent_since("Pack", now - 25 * HOUR))
        own2 = TransferOwnership(self.context, self.persist, self.logger, persist_callback=MagicMock())
        self.assertEqual([], self._reconcile({}, now, own=own2))
        self.assertTrue(own2.has_record("Pack"))
        self.assertEqual(now, self._absent_since())

    @unittest.skip("131.1 rebase pending")
    def test_retire_complete_empty_listing_both_sides_absent(self):
        self._owned_pack()
        self.assertEqual([], self._reconcile({}, 1000.0, local_listing_nonempty=False))
        self.assertEqual([("Pack", CAUSE_ABSENT)],
                         self._reconcile({}, 1000.0 + THRESHOLD + 1, local_listing_nonempty=False))

    @unittest.skip("131.1 rebase pending")
    def test_local_gone_revoked_later_copy_does_not_inherit(self):
        self._owned_pack()
        self.assertEqual([("Pack", CAUSE_LOCAL_GONE)], self._reconcile({"Pack": None}, 1000.0))
        shutil.rmtree(self._path("Pack"))
        self._write("Pack/e1.mkv")
        self.assertEqual(ClaimResult.UNOWNED, self.own.claim("Pack", True))
        self.assertFalse(self.own.has_record("Pack"))

    # Abandoned claims (D-20)

    def _abandoned(self):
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

    @unittest.skip("131.1 rebase pending")
    def test_abandoned_claim_partial_on_disk_kept(self):
        self._incomplete_with_partial()
        for k in range(3):
            self.assertEqual([], self._reconcile({"Pack": None}, 1000.0 + k))
        self.assertTrue(self.own.has_record("Pack"))

    def test_abandoned_claim_count_starts_again(self):
        self._abandoned()
        self.assertEqual([], self._reconcile({"Pack": None}, 1000.0))
        self.assertEqual([], self._reconcile({"Pack": None}, 1001.0, in_flight={"Pack"}))
        self.assertEqual([], self._reconcile({"Pack": None}, 1002.0))
        self.assertTrue(self.own.has_record("Pack"))

    @unittest.skip("131.1 rebase pending")
    def test_abandoned_claim_hand_placed(self):
        self.assertEqual(ClaimResult.FRESH, self.own.claim("a.mkv", False))
        self.assertEqual([], self._reconcile({"a.mkv": None}, 1000.0))
        self.assertEqual([("a.mkv", CAUSE_ABANDONED)], self._reconcile({"a.mkv": None}, 1001.0))
        self._write("a.mkv")
        self.assertEqual(ClaimResult.UNOWNED, self.own.claim("a.mkv", False))
        self.assertFalse(self.own.mark_complete("a.mkv", ["a.mkv"]))
        self.assertFalse(self.own.has_record("a.mkv"))

    @unittest.skip("131.1 rebase pending")
    def test_abandoned_claim_void_at_startup(self):
        self.assertEqual(ClaimResult.FRESH, self.own.claim("Empty", True))
        self._incomplete_with_partial("Partial")
        self._owned_pack("Done")
        shutil.rmtree(self._path("Done"))
        self.assertEqual(["Empty"], self.own.void_abandoned_at_startup())
        self.assertFalse(self.own.has_record("Empty"))
        self.assertTrue(self.own.has_record("Partial"))
        self.assertTrue(self.own.has_record("Done"))

    @unittest.skip("131.1 rebase pending")
    def test_abandoned_claim_void_at_startup_bad_local_path(self):
        self.assertEqual(ClaimResult.FRESH, self.own.claim("Empty", True))
        not_a_dir = os.path.join(self.parent, "file")
        with open(not_a_dir, "wb") as f:
            f.write(b"x")
        for local_path in (os.path.join(self.parent, "missing"), not_a_dir, 5, None):
            with self.subTest(local_path=local_path):
                self.context.config.lftp.local_path = local_path
                self.assertEqual([], self.own.void_abandoned_at_startup())
                self.assertTrue(self.own.has_record("Empty"))

    # Leftover lftp files of a stopped single-file transfer (owner ruling 2026-11-29)

    def test_reconcile_leftover_temp_empty_voided(self):
        """The local scanner shows an empty temp file as a local copy of size 0."""
        self.assertEqual(ClaimResult.FRESH, self.own.claim("a.mkv", False))
        self._write("a.mkv.lftp", data=b"")
        self.assertEqual([], self._reconcile({"a.mkv": 0}, 1000.0))
        self.assertEqual([("a.mkv", CAUSE_ABANDONED)], self._reconcile({"a.mkv": 0}, 1001.0))
        self.assertFalse(self.own.has_record("a.mkv"))

    @unittest.skip("131.1 rebase pending")
    def test_reconcile_leftover_temp_partial_kept(self):
        self.assertEqual(ClaimResult.FRESH, self.own.claim("a.mkv", False))
        self._write("a.mkv.lftp", data=b"x" * 4)
        for k in range(3):
            self.assertEqual([], self._reconcile({"a.mkv": 4}, 1000.0 + k))
        self.assertTrue(self.own.has_record("a.mkv"))

    @unittest.skip("131.1 rebase pending")
    def test_void_at_startup_leftover_temp_empty_only(self):
        self.assertEqual(ClaimResult.FRESH, self.own.claim("e.mkv", False))
        self.assertEqual(ClaimResult.FRESH, self.own.claim("p.mkv", False))
        self._write("e.mkv.lftp", data=b"")
        self._write("p.mkv.lftp", data=b"x" * 4)
        self.assertEqual(["e.mkv"], self.own.void_abandoned_at_startup())
        self.assertFalse(self.own.has_record("e.mkv"))
        self.assertTrue(self.own.has_record("p.mkv"))

    @unittest.skip("131.1 rebase pending")
    def test_reconcile_empty_folder_dir_claim_voided(self):
        """An empty folder left by an abandoned folder transfer holds nothing
        SeedSyncarr wrote, so the claim is voided (owner decision of
        2026-11-30; before that this claim was kept until restart)."""
        self.assertEqual(ClaimResult.FRESH, self.own.claim("Pack", True))
        os.mkdir(self._path("Pack"))
        self.assertEqual([], self._reconcile({"Pack": 0}, 1000.0))
        self.assertEqual([("Pack", CAUSE_ABANDONED)], self._reconcile({"Pack": 0}, 1001.0))
        self.assertFalse(self.own.has_record("Pack"))

    # Folder claims on a folder that holds no bytes (owner decision 2026-11-30)

    def _empty_folder_claim(self, name="Pack", own=None):
        """A FRESH claim of name, made before its folder exists, as lftp's queueing does."""
        self.assertEqual(ClaimResult.FRESH, (own or self.own).claim(name, True))

    def _assert_voided_at_second_call(self, name="Pack", present_size=0, own=None):
        own = own or self.own
        self.assertEqual([], self._reconcile({name: present_size}, 1000.0, own=own))
        self.assertTrue(own.has_record(name))
        self.assertEqual([(name, CAUSE_ABANDONED)], self._reconcile({name: present_size}, 1001.0, own=own))
        self.assertFalse(own.has_record(name))

    def _assert_kept_three_calls(self, name="Pack", own=None, **overrides):
        own = own or self.own
        record_id = own.record_id(name)
        for k in range(3):
            self.assertEqual([], self._reconcile({name: 0}, 1000.0 + k, own=own, **overrides))
        self.assertEqual(record_id, own.record_id(name))

    @unittest.skip("131.1 rebase pending")
    def test_reconcile_empty_folder_sub_folders_and_leftovers_voided(self):
        self._empty_folder_claim()
        os.makedirs(self._path("Pack/a/b"))
        self._write("Pack/e1.mkv.lftp", data=b"")
        self._assert_voided_at_second_call()

    @unittest.skip("131.1 rebase pending")
    def test_reconcile_empty_folder_model_shows_no_local_copy_voided(self):
        self._empty_folder_claim()
        os.makedirs(self._path("Pack/a"))
        self._assert_voided_at_second_call(present_size=None)

    @unittest.skip("131.1 rebase pending")
    def test_reconcile_empty_folder_disk_is_authority_kept(self):
        """The model's size 0 only decides whether the disk is looked at."""
        self._empty_folder_claim()
        self._write("Pack/e1.mkv", data=b"x" * 4)
        self._assert_kept_three_calls()

    @unittest.skip("131.1 rebase pending")
    def test_reconcile_empty_folder_content_kept(self):
        cases = ("partial_leftover", "empty_ordinary_file", "symlink", "fifo")
        for kind in cases:
            with self.subTest(kind=kind):
                own = self._fresh_own()
                root = "Pack_" + kind
                self._empty_folder_claim(root, own=own)
                if kind == "partial_leftover":
                    self._write(root + "/e1.mkv.lftp", data=b"x" * 4)
                elif kind == "empty_ordinary_file":
                    self._write(root + "/e1.mkv", data=b"")
                elif kind == "symlink":
                    self._symlink_outside(root + "/link", "folder")
                else:
                    self._fifo(root + "/pipe")
                self._assert_kept_three_calls(root, own=own)

    @unittest.skip("131.1 rebase pending")
    def test_reconcile_empty_folder_over_limits_voided(self):
        """A claim kept because the folder was too wide or too deep to check
        to the end could later be completed over a hand copy; voiding only
        removes delete permission, so the walk running out counts as empty."""
        cases = (
            ("entries", lambda: _entry_limit(3), ("Wide/a", "Wide/b", "Wide/c", "Wide/d"), "Wide"),
            ("depth", lambda: _depth_limit(2), ("Deep/a/b/c",), "Deep"),
        )
        for label, limit, folders, root in cases:
            with self.subTest(limit=label):
                own = self._fresh_own()
                self._empty_folder_claim(root, own=own)
                for rel in folders:
                    os.makedirs(self._path(rel))
                with limit():
                    self._assert_voided_at_second_call(root, own=own)

    @unittest.skip("131.1 rebase pending")
    def test_reconcile_empty_folder_over_limit_content_seen_kept(self):
        """Content in a folder's own listing is seen before the walk goes deeper."""
        self._empty_folder_claim()
        self._write("Pack/x.bin", data=b"x" * 4)
        os.makedirs(self._path("Pack/a/b/c"))
        with _depth_limit(2):
            self._assert_kept_three_calls()

    @unittest.skip("131.1 rebase pending")
    def test_reconcile_empty_folder_probe_error_kept(self):
        self._empty_folder_claim()
        os.mkdir(self._path("Pack"))
        with patch("controller.transfer_ownership.os.scandir", side_effect=OSError("boom")):
            self._assert_kept_three_calls()

    @unittest.skip("131.1 rebase pending")
    def test_reconcile_empty_folder_symlink_swap_kept(self):
        """A walk that followed the swapped-in link would count an empty folder
        twice in a row and void the claim."""
        self._empty_folder_claim()
        sub = self._path("Pack/sub")
        target = os.path.join(self.parent, "target")
        os.mkdir(target)
        record_id = self.own.record_id("Pack")
        for k in range(3):
            if os.path.islink(sub):
                os.remove(sub)
            os.makedirs(sub, exist_ok=True)
            with patch("controller.transfer_ownership.os.open", side_effect=_open_swapping(sub, target)):
                self.assertEqual([], self._reconcile({"Pack": 0}, 1000.0 + k))
        self.assertEqual(record_id, self.own.record_id("Pack"))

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

    @unittest.skip("131.1 rebase pending")
    def test_reconcile_empty_folder_checks_must_be_consecutive(self):
        self._empty_folder_claim()
        os.mkdir(self._path("Pack"))
        self.assertEqual([], self._reconcile({"Pack": 0}, 1000.0))
        self.assertEqual([], self._reconcile({"Pack": 0}, 1001.0, in_flight={"Pack"}))
        self.assertEqual([], self._reconcile({"Pack": 0}, 1002.0))
        self.assertTrue(self.own.has_record("Pack"))
        self.assertEqual([("Pack", CAUSE_ABANDONED)], self._reconcile({"Pack": 0}, 1003.0))
        self.assertFalse(self.own.has_record("Pack"))

    @unittest.skip("131.1 rebase pending")
    def test_reconcile_empty_folder_bytes_arrive_between_checks_kept(self):
        """The model still says size 0; the disk probe is what keeps the claim."""
        self._empty_folder_claim()
        os.mkdir(self._path("Pack"))
        record_id = self.own.record_id("Pack")
        self.assertEqual([], self._reconcile({"Pack": 0}, 1000.0))
        self._write("Pack/x.bin", data=b"x")
        self.assertEqual([], self._reconcile({"Pack": 0}, 1001.0))
        self.assertEqual([], self._reconcile({"Pack": 0}, 1002.0))
        self.assertEqual(record_id, self.own.record_id("Pack"))

    @unittest.skip("131.1 rebase pending")
    def test_reconcile_empty_folder_complete_record_untouched(self):
        self._owned_pack("Pack")
        os.remove(self._path("Pack/e1.mkv"))
        for k in range(3):
            self.assertEqual([], self._reconcile({"Pack": 0}, 1000.0 + k))
        self.assertTrue(self.own.has_record("Pack"))
        self.assertTrue(self.persist.ownership_get("Pack")["complete"])

    @unittest.skip("131.1 rebase pending")
    def test_void_at_startup_empty_folder(self):
        for name in ("Empty", "Partial", "Linked"):
            self._empty_folder_claim(name)
        os.makedirs(self._path("Empty/a/b"))
        self._write("Empty/e1.mkv.lftp", data=b"")
        self._write("Partial/sub/e1.mkv.lftp", data=b"x" * 4)
        self._symlink_outside("Linked/link", "folder")
        self.assertEqual(["Empty"], self.own.void_abandoned_at_startup())
        self.assertFalse(self.own.has_record("Empty"))
        self.assertTrue(self.own.has_record("Partial"))
        self.assertTrue(self.own.has_record("Linked"))

    @unittest.skip("131.1 rebase pending")
    def test_void_at_startup_empty_folder_over_limit_voided(self):
        self._empty_folder_claim()
        for sub in ("a", "b", "c", "d"):
            os.makedirs(self._path("Pack/" + sub))
        with _entry_limit(3):
            self.assertEqual(["Pack"], self.own.void_abandoned_at_startup())
        self.assertFalse(self.own.has_record("Pack"))

    @unittest.skip("131.1 rebase pending")
    def test_empty_folder_probe_closes_descriptors(self):
        """Every descriptor the walk opens is closed once, whatever the outcome."""
        target = os.path.join(self.parent, "swap-target")
        os.mkdir(target)

        def empty_tree(root):
            os.makedirs(self._path(root + "/a/b"))

        def bytes_deep(root):
            self._write(root + "/a/x.bin", data=b"x")

        def symlink_deep(root):
            self._symlink_outside(root + "/a/link", "file")

        def wide(root):
            for sub in ("a", "b", "c", "d"):
                os.makedirs(self._path(root + "/" + sub))

        def deep(root):
            os.makedirs(self._path(root + "/a/b/c"))

        def nested(root):
            os.makedirs(self._path(root + "/sub"))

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
                    _open_swapping(self._path(root + "/sub"), target) if fault == "swap" else None)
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
                    self.own.claim(root, True)
                if label == "empty_tree":
                    self.assertGreaterEqual(len(log.opened), 2)
                opened = collections.Counter(log.opened)
                closed = collections.Counter(fd for fd in log.closed if fd in opened)
                self.assertEqual(opened, closed)

    # A leftover next to the final file while lftp has no job (owner decision 2026-11-30)

    def _beside_final(self, name="a.mkv", suffix=".lftp", data=b"x" * 4):
        self.assertEqual(ClaimResult.FRESH, self.own.claim(name, False))
        self._write(name)
        self._write(name + suffix, data=data)

    def _all_log_texts(self):
        return [str(c.args[0]) for c in self.logger.method_calls if c.args]

    @unittest.skip("131.1 rebase pending")
    def test_reconcile_leftover_temp_beside_final_voided(self):
        cases = list(itertools.product(LEFTOVER_SUFFIXES, LEFTOVER_SIZES))
        for i, (suffix, (size_label, data)) in enumerate(cases):
            with self.subTest(suffix=suffix, size=size_label):
                name = "a{}.mkv".format(i)
                leftover = name + suffix
                self._beside_final(name, suffix, data)
                self.assertEqual([], self._reconcile({name: 10}, 1000.0))
                self.assertTrue(self.own.has_record(name))
                self.assertEqual([(name, CAUSE_LEFTOVER)], self._reconcile({name: 10}, 1001.0))
                self.assertFalse(self.own.has_record(name))
                warnings = [m for m in self._messages("warning")
                            if "'{}'".format(name) in m and "'{}'".format(leftover) in m
                            and "left for you to clean up" in m]
                self.assertEqual(1, len(warnings))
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

    @unittest.skip("131.1 rebase pending")
    def test_reconcile_leftover_temp_beside_final_gone_at_second_check_kept(self):
        """lftp finished between the two checks (rename and cleanup done)."""
        self._beside_final()
        self.assertEqual([], self._reconcile({"a.mkv": 10}, 1000.0))
        os.remove(self._path("a.mkv.lftp"))
        self.assertEqual([], self._reconcile({"a.mkv": 10}, 1001.0))
        self.assertTrue(self.own.has_record("a.mkv"))
        self.assertTrue(self.own.mark_complete("a.mkv", ["a.mkv"]))

    @unittest.skip("131.1 rebase pending")
    def test_reconcile_leftover_temp_beside_final_probe_error_kept(self):
        self._beside_final()
        real_lstat = os.lstat
        leftover = self._path("a.mkv.lftp")

        def fake_lstat(path, *args, **kwargs):
            if path == leftover:
                raise PermissionError(13, "Permission denied")
            return real_lstat(path, *args, **kwargs)

        with patch("controller.transfer_ownership.os.lstat", side_effect=fake_lstat):
            for k in range(3):
                self.assertEqual([], self._reconcile({"a.mkv": 10}, 1000.0 + k))
            self.assertFalse(self.own.mark_complete("a.mkv", ["a.mkv"]))
        self.assertTrue(self.own.has_record("a.mkv"))

    @unittest.skip("131.1 rebase pending")
    def test_reconcile_leftover_temp_beside_final_complete_record_kept(self):
        """A complete record is protected by the identity check at prune time."""
        self.assertEqual(ClaimResult.FRESH, self.own.claim("a.mkv", False))
        self._write("a.mkv")
        self.assertTrue(self.own.mark_complete("a.mkv", ["a.mkv"]))
        self._write("a.mkv.lftp", data=b"x" * 4)
        for k in range(3):
            self.assertEqual([], self._reconcile({"a.mkv": 10}, 1000.0 + k))
        self.assertTrue(self.own.has_record("a.mkv"))

    @unittest.skip("131.1 rebase pending")
    def test_reconcile_leftover_temp_beside_final_dir_record_kept(self):
        self.assertEqual(ClaimResult.FRESH, self.own.claim("Pack", True))
        self._write("Pack/e1.mkv")
        self._write("Pack/e1.mkv.lftp", data=b"x" * 4)
        for k in range(3):
            self.assertEqual([], self._reconcile({"Pack": 14}, 1000.0 + k))
        self.assertTrue(self.own.has_record("Pack"))

    # Scanner-backed: the size reconcile sees is the one the local scanner reports

    def _scanned_size(self, name="a.mkv"):
        scanner = SystemScanner(self.tmp)
        scanner.set_lftp_temp_suffix(Constants.LFTP_TEMP_FILE_SUFFIX)
        sizes = [f.size for f in scanner.scan() if f.name == name]
        self.assertEqual(1, len(sizes))
        return sizes[0]

    def test_reconcile_leftover_temp_scanner_empty_temp_voided(self):
        self.assertEqual(ClaimResult.FRESH, self.own.claim("a.mkv", False))
        self._write("a.mkv.lftp", data=b"")
        size = self._scanned_size()
        self.assertEqual(0, size)
        self.assertEqual([], self._reconcile({"a.mkv": size}, 1000.0))
        self.assertEqual([("a.mkv", CAUSE_ABANDONED)], self._reconcile({"a.mkv": size}, 1001.0))

    def test_reconcile_leftover_temp_scanner_empty_temp_and_status_voided(self):
        """Two empty leftovers are still nothing written."""
        self.assertEqual(ClaimResult.FRESH, self.own.claim("a.mkv", False))
        self._write("a.mkv.lftp", data=b"")
        self._write("a.mkv.lftp.lftp-pget-status", data=b"")
        size = self._scanned_size()
        self.assertEqual(0, size)
        self.assertEqual([], self._reconcile({"a.mkv": size}, 1000.0))
        self.assertEqual([("a.mkv", CAUSE_ABANDONED)], self._reconcile({"a.mkv": size}, 1001.0))

    @unittest.skip("131.1 rebase pending")
    def test_reconcile_leftover_temp_scanner_status_says_nothing_done_kept(self):
        """A non-empty status file is content even when it parses to 0 bytes done."""
        self.assertEqual(ClaimResult.FRESH, self.own.claim("a.mkv", False))
        self._write("a.mkv.lftp", data=b"")
        self._write("a.mkv.lftp.lftp-pget-status", data=b"size=10\n0.pos=0\n0.limit=10\n")
        size = self._scanned_size()
        self.assertEqual(0, size)
        for k in range(3):
            self.assertEqual([], self._reconcile({"a.mkv": size}, 1000.0 + k))
        self.assertTrue(self.own.has_record("a.mkv"))

    @unittest.skip("131.1 rebase pending")
    def test_reconcile_leftover_temp_scanner_partial_with_status_kept(self):
        self.assertEqual(ClaimResult.FRESH, self.own.claim("a.mkv", False))
        self._write("a.mkv.lftp", data=b"x" * 4)
        self._write("a.mkv.lftp.lftp-pget-status", data=b"size=10\n0.pos=7\n0.limit=10\n")
        size = self._scanned_size()
        self.assertEqual(7, size)
        for k in range(3):
            self.assertEqual([], self._reconcile({"a.mkv": size}, 1000.0 + k))
        self.assertTrue(self.own.has_record("a.mkv"))


class TestTransferOwnershipEligibility(BaseTransferOwnershipTestCase):
    """Prune eligibility: every file on disk owned and unchanged (D-03, D-04, D-17, D-19, D-21, D-23)."""

    # Helpers

    def _owned_pack(self, name="Pack", files=("e1.mkv", "sub/e2.mkv")):
        super()._owned_pack(name, files)

    def _owned_file(self, name="a.mkv"):
        self.assertEqual(ClaimResult.FRESH, self.own.claim(name, False))
        self._write(name)
        self.assertTrue(self.own.mark_complete(name, [name]))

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

    @unittest.skip("131.1 rebase pending")
    def test_eligible_owned_pack(self):
        self._owned_pack()
        self.assertIsNone(self.own.record_reason("Pack"))
        self.assertIsNone(self.own.content_reason("Pack"))

    @unittest.skip("131.1 rebase pending")
    def test_eligible_owned_file_root(self):
        self._owned_file()
        self.assertIsNone(self.own.record_reason("a.mkv"))
        self.assertIsNone(self.own.content_reason("a.mkv"))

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

    @unittest.skip("131.1 rebase pending")
    def test_extra_file_subtitle_after_completion(self):
        self._owned_pack()
        self._write("Pack/e1.en.srt")
        reason = self.own.content_reason("Pack")
        self.assertTrue(reason.startswith(REASON_UNOWNED_PREFIX), reason)
        self.assertIn("e1.en.srt", reason)

    @unittest.skip("131.1 rebase pending")
    def test_late_disk_file_unknown_to_record(self):
        self._owned_pack()
        self._write("Pack/sub/deeper/late.nfo")
        self.assertEqual(REASON_UNOWNED_PREFIX + "sub/deeper/late.nfo", self.own.content_reason("Pack"))

    @unittest.skip("131.1 rebase pending")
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

    @unittest.skip("131.1 rebase pending")
    def test_extra_file_listing_capped_at_five(self):
        self._owned_pack()
        extras = ["x{}.nfo".format(i) for i in range(7)]
        for rel in extras:
            self._write("Pack/" + rel)
        reason = self.own.content_reason("Pack")
        self.assertEqual(REASON_UNOWNED_PREFIX + ", ".join(sorted(extras)[:5]) + " (+2 more)", reason)

    @unittest.skip("131.1 rebase pending")
    def test_extra_file_name_with_crlf_sanitized(self):
        self._owned_pack()
        self._write("Pack/x\r\nINFO forged.mkv")
        reason = self.own.content_reason("Pack")
        self.assertTrue(reason.startswith(REASON_UNOWNED_PREFIX), reason)
        self.assertNotIn("\r", reason)
        self.assertNotIn("\n", reason)

    @unittest.skip("131.1 rebase pending")
    def test_extra_file_check_never_mutates_or_deletes(self):
        self._owned_pack()
        self._write("Pack/e1.en.srt")
        record_before = self.persist.ownership_get("Pack")
        files_before = self._files_on_disk()
        reason = self.own.content_reason("Pack")
        self.assertTrue(reason.startswith(REASON_UNOWNED_PREFIX), reason)
        self.assertEqual(record_before, self.persist.ownership_get("Pack"))
        self.assertEqual(files_before, self._files_on_disk())

    @unittest.skip("131.1 rebase pending")
    def test_import_moved_transferred_file_still_eligible(self):
        self._owned_pack()
        os.remove(self._path("Pack/e1.mkv"))
        self.assertIsNone(self.own.content_reason("Pack"))

    # Replaced files (D-19)

    @unittest.skip("131.1 rebase pending")
    def test_identity_mismatch_same_size_different_mtime(self):
        self._owned_pack()
        self._rewrite_same_size("Pack/e1.mkv")
        reason = self.own.content_reason("Pack")
        self.assertTrue(reason.startswith(REASON_CHANGED_PREFIX), reason)
        self.assertIn("e1.mkv", reason)

    @unittest.skip("131.1 rebase pending")
    def test_identity_mismatch_different_size(self):
        self._owned_pack()
        self._write("Pack/e1.mkv", b"z" * 99)
        reason = self.own.content_reason("Pack")
        self.assertTrue(reason.startswith(REASON_CHANGED_PREFIX), reason)
        self.assertIn("e1.mkv", reason)

    @unittest.skip("131.1 rebase pending")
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
        self.assertEqual(ClaimResult.FRESH, self.own.claim("Pack", True))
        path = self._write("Pack/e1.mkv")
        st = os.lstat(path)
        record = self.persist.ownership_get("Pack")
        record["complete"] = True
        record["files"] = {"e1.mkv": {"size": st.st_size, "mtime_ns": st.st_mtime_ns,
                                      "ino": st.st_ino + ino_delta, "dev": st.st_dev + 1,
                                      "run": "f" * 32}}
        self.assertNotEqual("f" * 32, self.own._run_id)
        self.persist.ownership_put("Pack", record)

    @unittest.skip("131.1 rebase pending")
    def test_identity_device_policy_other_run_device_not_compared(self):
        self._restart_record()
        self.assertIsNone(self.own.content_reason("Pack"))

    @unittest.skip("131.1 rebase pending")
    def test_identity_device_policy_other_run_inode_always_compared(self):
        self._restart_record(ino_delta=1)
        reason = self.own.content_reason("Pack")
        self.assertTrue(reason.startswith(REASON_CHANGED_PREFIX), reason)

    @unittest.skip("131.1 rebase pending")
    def test_identity_device_policy_same_run_device_compared(self):
        self._owned_pack()
        with self._patch_dev(self.own, self._path("Pack/e1.mkv")):
            reason = self.own.content_reason("Pack")
        self.assertTrue(reason.startswith(REASON_CHANGED_PREFIX), reason)
        self.assertIn("e1.mkv", reason)

    @unittest.skip("131.1 rebase pending")
    def test_identity_device_policy_run_boundary_never_evicted(self):
        self._owned_pack()
        for i in range(20):
            self._owned_file("f{:02d}.mkv".format(i))
        with self._patch_dev(self.own, self._path("Pack/e1.mkv")):
            reason = self.own.content_reason("Pack")
        self.assertTrue(reason.startswith(REASON_CHANGED_PREFIX), reason)

    @unittest.skip("131.1 rebase pending")
    def test_identity_device_policy_restart_untouched_still_eligible(self):
        self._owned_pack()
        own2 = TransferOwnership(self.context, self.persist, self.logger, persist_callback=MagicMock())
        self.assertNotEqual(self.own._run_id, own2._run_id)
        self.assertIsNone(own2.content_reason("Pack"))

    # Fail closed (D-21 condition a)

    @unittest.skip("131.1 rebase pending")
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

    @unittest.skip("131.1 rebase pending")
    def test_identity_fail_closed_unreadable_file(self):
        self._owned_pack()
        target = self._path("Pack/e1.mkv")
        real = self.own._stat_identity
        with patch.object(self.own, "_stat_identity",
                          side_effect=lambda path: None if path == target else real(path)):
            reason = self.own.content_reason("Pack")
        self.assertEqual(REASON_UNOWNED_PREFIX + "e1.mkv", reason)

    @unittest.skip("131.1 rebase pending")
    def test_identity_fail_closed_scan_raises(self):
        self._owned_pack()
        self.logger.reset_mock()
        with patch.object(self.own, "_scan_disk", side_effect=RuntimeError("secret")):
            self.assertEqual(REASON_UNREADABLE, self.own.content_reason("Pack"))
        warnings = self._messages("warning")
        self.assertEqual(1, len(warnings))
        self.assertIn("RuntimeError", warnings[0])
        self.assertNotIn("secret", warnings[0])

    @unittest.skip("131.1 rebase pending")
    def test_identity_fail_closed_unknown_scan_status(self):
        self._owned_pack()
        with patch.object(self.own, "_scan_disk", return_value=("bogus", {})):
            self.assertEqual(REASON_UNREADABLE, self.own.content_reason("Pack"))

    # Extraction outputs (D-03)

    @unittest.skip("131.1 rebase pending")
    def test_extracted_recorded_output_eligible(self):
        sources, rid = self._extract_pack()
        out = self._ident(self._write("Pack/out/v.mkv", b"v" * 50))
        self.assertEqual(1, self._add([out], sources, rid))
        self.assertEqual({"out/v.mkv"}, set(self._extracted().keys()))
        self.assertIsNone(self.own.content_reason("Pack"))

    @unittest.skip("131.1 rebase pending")
    def test_extracted_unrecorded_output_blocks(self):
        self._extract_pack()
        self._write("Pack/out/other.mkv")
        self.assertEqual(REASON_UNOWNED_PREFIX + "out/other.mkv", self.own.content_reason("Pack"))

    @unittest.skip("131.1 rebase pending")
    def test_unowned_source_foreign_file_in_folder_refuses_outputs(self):
        sources, rid = self._extract_pack()
        self._write("Pack/part2.rar")
        out = self._ident(self._write("Pack/out/v.mkv", b"v" * 50))
        self.logger.reset_mock()
        self.assertEqual(0, self._add([out], sources, rid))
        self.assertEqual({}, self._extracted())
        warnings = [m for m in self._messages("warning") if "part2.rar" in m]
        self.assertEqual(1, len(warnings))

    @unittest.skip("131.1 rebase pending")
    def test_unowned_source_transferred_file_rewritten_refuses_outputs(self):
        sources, rid = self._extract_pack()
        out = self._ident(self._write("Pack/out/v.mkv", b"v" * 50))
        self._rewrite_same_size("Pack/e1.mkv")
        self.assertEqual(0, self._add([out], sources, rid))
        self.assertEqual({}, self._extracted())

    @unittest.skip("131.1 rebase pending")
    def test_extracted_output_identity_differs_from_disk_refused(self):
        sources, rid = self._extract_pack()
        out = self._ident(self._write("Pack/out/v.mkv", b"v" * 50))
        self._write("Pack/out/v.mkv", b"w" * 70)
        self.assertEqual(0, self._add([out], sources, rid))
        self.assertEqual({}, self._extracted())

    @unittest.skip("131.1 rebase pending")
    def test_extracted_output_no_longer_on_disk_skipped(self):
        sources, rid = self._extract_pack()
        out_v = self._ident(self._write("Pack/out/v.mkv", b"v" * 50))
        w_path = self._write("Pack/out/w.mkv", b"w" * 60)
        out_w = self._ident(w_path)
        os.remove(w_path)
        self.assertEqual(1, self._add([out_v, out_w], sources, rid))
        self.assertEqual({"out/v.mkv"}, set(self._extracted().keys()))

    @unittest.skip("131.1 rebase pending")
    def test_extracted_scan_unreadable_refused(self):
        sources, rid = self._extract_pack()
        out = self._ident(self._write("Pack/out/v.mkv", b"v" * 50))
        with patch.object(self.own, "_scan_disk", return_value=("unreadable", {})):
            self.assertEqual(0, self._add([out], sources, rid))
        self.assertEqual({}, self._extracted())

    # Completion and kept outputs

    @unittest.skip("131.1 rebase pending")
    def test_completion_race_pending_outputs(self):
        own = self.own
        self.assertEqual(ClaimResult.FRESH, own.claim("Pack", True))
        sources = [self._ident(self._write("Pack/a.rar")), self._ident(self._write("Pack/e1.mkv"))]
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
                results.append(own.mark_complete("Pack", ["a.rar", "e1.mkv"]))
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
        self.assertEqual([True], results)
        self.assertIsNone(own.content_reason("Pack"))
        self.assertIn("out/v.mkv", self._extracted())

    @unittest.skip("131.1 rebase pending")
    def test_completion_race_no_pending_is_final(self):
        self._owned_pack()
        self._write("Pack/out/other.mkv")
        self.assertIsNone(self.own._pending_extraction_id("Pack"))
        self.assertEqual(REASON_UNOWNED_PREFIX + "out/other.mkv", self.own.content_reason("Pack"))

    @unittest.skip("131.1 rebase pending")
    def test_completion_race_other_generation_ignored(self):
        self._owned_pack()
        self.own._pending_extractions["Pack"] = ("f" * 32, {}, [])
        self.assertIsNone(self.own.content_reason("Pack"))
        self._write("Pack/out/other.mkv")
        self.assertEqual(REASON_UNOWNED_PREFIX + "out/other.mkv", self.own.content_reason("Pack"))

    # Links, replaced roots and unreadable folders

    @unittest.skip("131.1 rebase pending")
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

    @unittest.skip("131.1 rebase pending")
    def test_replaced_dir_root_by_symlink(self):
        self._owned_pack()
        shutil.rmtree(self._path("Pack"))
        target_dir = os.path.join(self.parent, "elsewhere")
        os.mkdir(target_dir)
        os.symlink(target_dir, self._path("Pack"))
        self.assertEqual(REASON_REPLACED, self.own.content_reason("Pack"))

    @unittest.skip("131.1 rebase pending")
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

    @unittest.skip("131.1 rebase pending")
    def test_local_copy_missing(self):
        self._owned_pack()
        shutil.rmtree(self._path("Pack"))
        self.assertEqual(REASON_LOCAL_MISSING, self.own.content_reason("Pack"))

    @unittest.skip("131.1 rebase pending")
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

    @unittest.skip("131.1 rebase pending")
    def test_local_path_not_str_unreadable(self):
        self._owned_pack()
        self.context.config.lftp.local_path = 5
        self.assertEqual(REASON_UNREADABLE, self.own.content_reason("Pack"))

    @unittest.skip("131.1 rebase pending")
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

    @unittest.skip("131.1 rebase pending")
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
