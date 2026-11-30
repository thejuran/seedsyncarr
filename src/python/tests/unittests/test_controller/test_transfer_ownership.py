"""
Contract tests for TransferOwnership, the single writer of ownership records.

The collaborator decides from what is on disk whether a transfer is
SeedSyncarr's own (empty destination), a resume of its own transfer (record
already there) or a completion of someone else's content (never owned). These
tests run it against a real temporary downloads folder and a real
ControllerPersist.
"""

import itertools
import os
import shutil
import tempfile
import unittest
import uuid
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from controller.controller_persist import ControllerPersist
from controller.transfer_ownership import ClaimResult, TransferOwnership


HOUR = 3600.0
THRESHOLD = 100.0
IDENT_FIELDS = ("size", "mtime_ns", "ino", "dev")
CAUSE_LOCAL_GONE = "local copy no longer present"
CAUSE_ABSENT = "gone from seedbox and local folder"
CAUSE_ABANDONED = "transfer abandoned before writing anything"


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


class TestTransferOwnershipCompletion(BaseTransferOwnershipTestCase):
    """Identity capture at verified completion (D-19, D-22, D-06)."""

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

    def test_mark_complete_file_root(self):
        self.assertEqual(ClaimResult.FRESH, self.own.claim("a.mkv", False))
        path = self._write("a.mkv")
        self.assertTrue(self.own.mark_complete("a.mkv", ["a.mkv"]))
        self.assertEqual({"a.mkv": self._stored(self._ident(path))},
                         self.persist.ownership_get("a.mkv")["files"])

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

    def test_grown_release_after_complete_not_extended(self):
        self.assertEqual(ClaimResult.FRESH, self.own.claim("Pack", True))
        self._write("Pack/e1.mkv")
        self._write("Pack/sub/e2.mkv")
        self.assertTrue(self.own.mark_complete("Pack", ["e1.mkv", "sub/e2.mkv"]))
        self._write("Pack/e3.mkv")
        self.assertFalse(self.own.mark_complete("Pack", ["e1.mkv", "sub/e2.mkv", "e3.mkv"]))
        files = self.persist.ownership_get("Pack")["files"]
        self.assertEqual({"e1.mkv", "sub/e2.mkv"}, set(files.keys()))

    def test_mark_complete_never_creates_record(self):
        self._write("Pack/e1.mkv")
        self.assertFalse(self.own.mark_complete("Pack", ["e1.mkv"]))
        self.assertFalse(self.own.has_record("Pack"))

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
            self.assertEqual(ClaimResult.FRESH, self.own.claim("Pack", True))
            srcs = [self._ident(self._write("Pack/a.rar")), self._ident(self._write("Pack/e1.mkv"))]
            self.assertTrue(self.own.mark_complete("Pack", ["a.rar", "e1.mkv"]))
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
        self.assertTrue(self.own.mark_complete("Pend", ["a.rar", "e1.mkv"]))
        self.assertEqual({"out/v.mkv": self._stored(out)}, self._extracted("Pend"))

    def test_pending_extraction_never_crosses_generations(self):
        rid, srcs, out = self._incomplete()
        self.assertEqual(0, self._add([out], sources=srcs, record_id=rid, name="Pend"))
        shutil.rmtree(self._path("Pend"))
        self.assertEqual(ClaimResult.FRESH, self.own.claim("Pend", True))
        self._write("Pend/a.rar")
        self._write("Pend/e1.mkv")
        self.assertTrue(self.own.mark_complete("Pend", ["a.rar", "e1.mkv"]))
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
            self.assertTrue(self.own.mark_complete("Pend", ["a.rar", "e1.mkv"]))
        self.assertEqual({"complete": True, "pending": rid}, seen)
        self.assertIsNone(self.own._pending_extraction_id("Pend"))
        self.assertEqual({"out/v.mkv"}, set(self._extracted("Pend").keys()))

    def test_pending_extraction_kept_until_applied_application_raises(self):
        rid, srcs, out = self._incomplete()
        self.assertEqual(0, self._add([out], sources=srcs, record_id=rid, name="Pend"))
        with patch.object(self.own, "_record_extracted", side_effect=RuntimeError("boom")):
            self.assertIs(True, self.own.mark_complete("Pend", ["a.rar", "e1.mkv"]))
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
        self.assertTrue(self.own.mark_complete("Pend", ["a.rar", "e1.mkv"]))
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

    def test_retire_absence_first_call_starts_count(self):
        self._incomplete_with_partial()
        self.assertEqual([], self._reconcile({}, 1000.0))
        self.assertEqual(1000.0, self._absent_since())

    def test_retire_absence_after_threshold(self):
        self._incomplete_with_partial()
        self.assertEqual([], self._reconcile({}, 1000.0))
        self.assertEqual([("Pack", CAUSE_ABSENT)], self._reconcile({}, 1000.0 + THRESHOLD + 1))
        self.assertFalse(self.own.has_record("Pack"))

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

    def test_failed_scan_interval_never_counts_remote(self):
        self._check_failed_scan_interval("remote_scan_ok")

    def test_failed_scan_interval_never_counts_local(self):
        self._check_failed_scan_interval("local_scan_ok")

    def test_failed_scan_interval_restart(self):
        self._incomplete_with_partial()
        now = 1000.0 + 25 * HOUR
        self.assertTrue(self.persist.ownership_set_absent_since("Pack", now - 25 * HOUR))
        own2 = TransferOwnership(self.context, self.persist, self.logger, persist_callback=MagicMock())
        self.assertEqual([], self._reconcile({}, now, own=own2))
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

    def test_abandoned_claim_hand_placed(self):
        self.assertEqual(ClaimResult.FRESH, self.own.claim("a.mkv", False))
        self.assertEqual([], self._reconcile({"a.mkv": None}, 1000.0))
        self.assertEqual([("a.mkv", CAUSE_ABANDONED)], self._reconcile({"a.mkv": None}, 1001.0))
        self._write("a.mkv")
        self.assertEqual(ClaimResult.UNOWNED, self.own.claim("a.mkv", False))
        self.assertFalse(self.own.mark_complete("a.mkv", ["a.mkv"]))
        self.assertFalse(self.own.has_record("a.mkv"))

    def test_abandoned_claim_void_at_startup(self):
        self.assertEqual(ClaimResult.FRESH, self.own.claim("Empty", True))
        self._incomplete_with_partial("Partial")
        self._owned_pack("Done")
        shutil.rmtree(self._path("Done"))
        self.assertEqual(["Empty"], self.own.void_abandoned_at_startup())
        self.assertFalse(self.own.has_record("Empty"))
        self.assertTrue(self.own.has_record("Partial"))
        self.assertTrue(self.own.has_record("Done"))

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


if __name__ == "__main__":
    unittest.main()
