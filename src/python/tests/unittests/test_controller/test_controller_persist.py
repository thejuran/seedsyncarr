import json
import os
import tempfile
import threading
import unittest
from unittest.mock import MagicMock, patch

from common import PersistError
from controller import ControllerPersist


class TestControllerPersist(unittest.TestCase):
    def test_from_str(self):
        content = """
        {
            "downloaded": ["one", "two", "th ree", "fo.ur"],
            "extracted": ["fi\\"ve", "si@x", "se\\\\ven", "ei-ght"]
        }
        """
        persist = ControllerPersist.from_str(content)
        golden_downloaded = {"one", "two", "th ree", "fo.ur"}
        golden_extracted = {"fi\"ve", "si@x", "se\\ven", "ei-ght"}
        self.assertEqual(golden_downloaded, persist.downloaded_file_names)
        self.assertEqual(golden_extracted, persist.extracted_file_names)

    def test_to_str(self):
        persist = ControllerPersist()
        persist.downloaded_file_names.add("one")
        persist.downloaded_file_names.add("two")
        persist.downloaded_file_names.add("th ree")
        persist.downloaded_file_names.add("fo.ur")
        persist.extracted_file_names.add("fi\"ve")
        persist.extracted_file_names.add("si@x")
        persist.extracted_file_names.add("se\\ven")
        persist.extracted_file_names.add("ei-ght")
        dct = json.loads(persist.to_str())
        self.assertTrue("downloaded" in dct)
        self.assertEqual({"one", "two", "th ree", "fo.ur"}, set(dct["downloaded"]))
        self.assertTrue("extracted" in dct)
        self.assertEqual({"fi\"ve", "si@x", "se\\ven", "ei-ght"}, set(dct["extracted"]))
        self.assertTrue("imported" in dct)
        self.assertEqual([], dct["imported"])

    def test_to_and_from_str(self):
        persist = ControllerPersist()
        persist.downloaded_file_names.add("one")
        persist.downloaded_file_names.add("two")
        persist.downloaded_file_names.add("th ree")
        persist.downloaded_file_names.add("fo.ur")
        persist.extracted_file_names.add("fi\"ve")
        persist.extracted_file_names.add("si@x")
        persist.extracted_file_names.add("se\\ven")
        persist.extracted_file_names.add("ei-ght")
        persist.imported_file_names.add("imp_one")
        persist.imported_file_names.add("imp_two")

        persist_actual = ControllerPersist.from_str(persist.to_str())
        self.assertEqual(
            persist.downloaded_file_names,
            persist_actual.downloaded_file_names
        )
        self.assertEqual(
            persist.extracted_file_names,
            persist_actual.extracted_file_names
        )
        self.assertEqual(
            persist.imported_file_names,
            persist_actual.imported_file_names
        )

    def test_persist_read_error(self):
        # bad pattern
        content = """
        {
            "downloaded": [bad string],
            "extracted": []
        }
        """
        with self.assertRaises(PersistError):
            ControllerPersist.from_str(content)
        content = """
        {
            "downloaded": [],
            "extracted": [bad string]
        }
        """
        with self.assertRaises(PersistError):
            ControllerPersist.from_str(content)

        # empty json
        content = ""
        with self.assertRaises(PersistError):
            ControllerPersist.from_str(content)

        # missing keys
        content = """
        {
            "downloaded": []
        }
        """
        with self.assertRaises(PersistError):
            ControllerPersist.from_str(content)
        content = """
        {
            "extracted": []
        }
        """
        with self.assertRaises(PersistError):
            ControllerPersist.from_str(content)

        # malformed
        content = "{"
        with self.assertRaises(PersistError):
            ControllerPersist.from_str(content)

    def test_max_tracked_files_default(self):
        """Test that default max_tracked_files is used."""
        persist = ControllerPersist()
        self.assertEqual(
            ControllerPersist.DEFAULT_MAX_TRACKED_FILES,
            persist.max_tracked_files
        )

    def test_max_tracked_files_custom(self):
        """Test custom max_tracked_files value."""
        persist = ControllerPersist(max_tracked_files=100)
        self.assertEqual(100, persist.max_tracked_files)

    def test_eviction_on_add(self):
        """Test that oldest items are evicted when limit is reached."""
        persist = ControllerPersist(max_tracked_files=3)
        persist.downloaded_file_names.add("file1")
        persist.downloaded_file_names.add("file2")
        persist.downloaded_file_names.add("file3")
        persist.downloaded_file_names.add("file4")  # file1 should be evicted

        self.assertNotIn("file1", persist.downloaded_file_names)
        self.assertIn("file2", persist.downloaded_file_names)
        self.assertIn("file3", persist.downloaded_file_names)
        self.assertIn("file4", persist.downloaded_file_names)

    def test_eviction_stats(self):
        """Test that eviction stats are tracked."""
        persist = ControllerPersist(max_tracked_files=2)
        persist.downloaded_file_names.add("file1")
        persist.downloaded_file_names.add("file2")
        persist.downloaded_file_names.add("file3")  # file1 evicted
        persist.extracted_file_names.add("ext1")
        persist.extracted_file_names.add("ext2")
        persist.extracted_file_names.add("ext3")  # ext1 evicted

        stats = persist.get_eviction_stats()
        self.assertEqual(1, stats['downloaded_evictions'])
        self.assertEqual(1, stats['extracted_evictions'])
        self.assertEqual(2, stats['max_tracked_files'])

    def test_from_str_with_max_tracked_files(self):
        """Test from_str respects max_tracked_files and evicts oldest."""
        content = """
        {
            "downloaded": ["file1", "file2", "file3", "file4", "file5"],
            "extracted": []
        }
        """
        persist = ControllerPersist.from_str(content, max_tracked_files=3)

        # Only last 3 files should be kept
        self.assertEqual(3, len(persist.downloaded_file_names))
        self.assertNotIn("file1", persist.downloaded_file_names)
        self.assertNotIn("file2", persist.downloaded_file_names)
        self.assertIn("file3", persist.downloaded_file_names)
        self.assertIn("file4", persist.downloaded_file_names)
        self.assertIn("file5", persist.downloaded_file_names)

    def test_serialization_preserves_order(self):
        """Test that serialization preserves insertion order."""
        persist = ControllerPersist(max_tracked_files=10)
        persist.downloaded_file_names.add("third")
        persist.downloaded_file_names.add("first")
        persist.downloaded_file_names.add("second")

        dct = json.loads(persist.to_str())
        # Order should be preserved
        self.assertEqual(["third", "first", "second"], dct["downloaded"])

    def test_difference_update(self):
        """Test that difference_update works correctly."""
        persist = ControllerPersist(max_tracked_files=10)
        persist.downloaded_file_names.add("file1")
        persist.downloaded_file_names.add("file2")
        persist.downloaded_file_names.add("file3")

        persist.downloaded_file_names.difference_update({"file2", "nonexistent"})

        self.assertIn("file1", persist.downloaded_file_names)
        self.assertNotIn("file2", persist.downloaded_file_names)
        self.assertIn("file3", persist.downloaded_file_names)

    def test_imported_file_names_roundtrip(self):
        """Test imported_file_names serialization roundtrip."""
        persist = ControllerPersist()
        persist.imported_file_names.add("import1")
        persist.imported_file_names.add("import2")
        persist.imported_file_names.add("import3")

        persist_actual = ControllerPersist.from_str(persist.to_str())
        self.assertEqual(persist.imported_file_names, persist_actual.imported_file_names)

    def test_imported_file_names_in_to_str(self):
        """Test imported key appears in serialized output."""
        persist = ControllerPersist()
        persist.imported_file_names.add("file_a")
        persist.imported_file_names.add("file_b")
        dct = json.loads(persist.to_str())
        self.assertIn("imported", dct)
        self.assertEqual(["file_a", "file_b"], dct["imported"])

    def test_backward_compatibility_no_imported_key(self):
        """Test old persist files without imported key load successfully."""
        content = json.dumps({"downloaded": ["a"], "extracted": ["b"]})
        persist = ControllerPersist.from_str(content)
        self.assertEqual(0, len(persist.imported_file_names))

    def test_imported_eviction_stats(self):
        """Test imported eviction stats are tracked."""
        persist = ControllerPersist(max_tracked_files=2)
        persist.imported_file_names.add("imp1")
        persist.imported_file_names.add("imp2")
        persist.imported_file_names.add("imp3")  # imp1 evicted

        stats = persist.get_eviction_stats()
        self.assertIn('imported_evictions', stats)
        self.assertEqual(1, stats['imported_evictions'])

    def test_imported_children_roundtrip(self):
        """Test imported_children serialization roundtrip."""
        persist = ControllerPersist()
        persist.add_imported_child("Pack.S01", "ep01.mkv")
        persist.add_imported_child("Pack.S01", "ep02.mkv")
        persist.add_imported_child("Other.S02", "ep01.mkv")

        persist_actual = ControllerPersist.from_str(persist.to_str())

        self.assertEqual(
            {root: bset.as_list() for root, bset in persist.imported_children.items()},
            {root: bset.as_list() for root, bset in persist_actual.imported_children.items()},
        )

    def test_imported_children_in_to_str(self):
        """Test imported_children key appears in serialized output with correct nested shape."""
        persist = ControllerPersist()
        persist.add_imported_child("Pack.S01", "ep01.mkv")
        persist.add_imported_child("Pack.S01", "ep02.mkv")

        dct = json.loads(persist.to_str())

        self.assertIn("imported_children", dct)
        self.assertEqual({"Pack.S01": ["ep01.mkv", "ep02.mkv"]}, dct["imported_children"])

    def test_backward_compatibility_no_imported_children_key(self):
        """Test old persist files without imported_children key load successfully."""
        content = json.dumps({
            "downloaded": ["a"],
            "extracted": ["b"],
            "stopped": [],
            "imported": ["c"],
        })
        persist = ControllerPersist.from_str(content)
        self.assertEqual(0, len(persist.imported_children))

    def test_imported_children_eviction_per_root(self):
        """Test per-root bounded set evicts oldest child when cap exceeded."""
        persist = ControllerPersist()
        # Fill one root past DEFAULT_MAX_CHILDREN_PER_ROOT (500)
        for i in range(persist.DEFAULT_MAX_CHILDREN_PER_ROOT + 1):
            persist.add_imported_child("Pack.S01", "ep{:04d}.mkv".format(i))

        bset = persist.imported_children["Pack.S01"]
        self.assertEqual(persist.DEFAULT_MAX_CHILDREN_PER_ROOT, len(bset))
        # Oldest (ep0000) should be evicted, newest (ep500) retained
        self.assertNotIn("ep0000.mkv", bset)
        self.assertIn("ep0500.mkv", bset)
        # Eviction stats reflect it
        stats = persist.get_eviction_stats()
        self.assertEqual(1, stats['imported_children_evictions'])

    def test_absent_since_roundtrip(self):
        """Test absent_since serialization roundtrip."""
        persist = ControllerPersist()
        persist.absent_since["file_a"] = 1750000000.0
        persist.absent_since["file_b"] = 1750001234.5

        persist_actual = ControllerPersist.from_str(persist.to_str())
        self.assertEqual(persist.absent_since, persist_actual.absent_since)

    def test_absent_since_in_to_str(self):
        """Test absent_since key appears in serialized output."""
        persist = ControllerPersist()
        persist.absent_since["file_a"] = 1750000000.0
        dct = json.loads(persist.to_str())
        self.assertIn("absent_since", dct)
        self.assertEqual({"file_a": 1750000000.0}, dct["absent_since"])

    def test_backward_compatibility_no_absent_since_key(self):
        """Test old persist files without absent_since key load successfully."""
        content = json.dumps({
            "downloaded": ["a"],
            "extracted": ["b"],
            "stopped": [],
            "imported": ["c"],
        })
        persist = ControllerPersist.from_str(content)
        self.assertEqual({}, persist.absent_since)

    def test_absent_since_malformed_entries_skipped(self):
        """Test malformed absent_since entries are skipped, valid ones kept."""
        content = json.dumps({
            "downloaded": [],
            "extracted": [],
            "absent_since": {"good": 1750000000, "bad": "not-a-number"},
        })
        persist = ControllerPersist.from_str(content)
        self.assertEqual({"good": 1750000000.0}, persist.absent_since)


def _ident(size=10, mtime_ns=1_700_000_000_000_000_000, ino=42, dev=7, run="r" * 32):
    """Build one valid per-file identity for an ownership record."""
    return {"size": size, "mtime_ns": mtime_ns, "ino": ino, "dev": dev, "run": run}


def _record(**overrides):
    """Build one valid ownership record, with optional field overrides."""
    record = {
        "id": "a" * 32,
        "claimed_at": 1000.0,
        "is_dir": True,
        "complete": False,
        "files": {},
        "extracted": {},
        "absent_since": None,
    }
    record.update(overrides)
    return record


class TestControllerPersistOwnership(unittest.TestCase):
    def _content(self, ownership=None, **extra):
        dct = {"downloaded": [], "extracted": []}
        if ownership is not None:
            dct["ownership"] = ownership
        dct.update(extra)
        return json.dumps(dct)

    def test_ownership_round_trip(self):
        p = ControllerPersist(max_tracked_files=2)
        rec = _record(files={"ep01.mkv": _ident()})
        p.ownership_put("a", rec)
        loaded = ControllerPersist.from_str(p.to_str())
        self.assertEqual(rec, loaded.ownership_get("a"))

    def test_ownership_key_written_when_empty(self):
        dct = json.loads(ControllerPersist().to_str())
        self.assertEqual({}, dct["ownership"])

    def test_legacy_upgrade_true_when_key_absent(self):
        content = json.dumps({"downloaded": ["old"], "extracted": ["older"]})
        persist = ControllerPersist.from_str(content)
        self.assertTrue(persist.legacy_upgrade)
        self.assertEqual([], persist.ownership_roots())

    def test_legacy_upgrade_false_when_key_present(self):
        persist = ControllerPersist.from_str(self._content(ownership={}))
        self.assertFalse(persist.legacy_upgrade)

    def test_legacy_upgrade_false_on_fresh_and_missing_file(self):
        self.assertFalse(ControllerPersist().legacy_upgrade)
        with tempfile.TemporaryDirectory() as tmp:
            missing = os.path.join(tmp, "does-not-exist.persist")
            self.assertFalse(ControllerPersist.from_file_with_limit(missing).legacy_upgrade)

    def test_legacy_lists_never_create_ownership(self):
        content = json.dumps({
            "downloaded": ["Show.S01", "Movie.2020"],
            "extracted": [],
            "imported": ["Show.S01"],
            "imported_children": {"Show.S01": ["ep01.mkv"]},
            "absent_since": {"Movie.2020": 1750000000.0},
        })
        persist = ControllerPersist.from_str(content)
        self.assertEqual([], persist.ownership_roots())
        for name in ("Show.S01", "Movie.2020", "ep01.mkv"):
            self.assertIsNone(persist.ownership_get(name))

    def test_ownership_non_dict_raises(self):
        with self.assertRaises(PersistError) as ctx:
            ControllerPersist.from_str(self._content(ownership=[]))
        self.assertIn("'ownership'", str(ctx.exception))

    def test_ownership_malformed_records_skipped(self):
        cap = ControllerPersist.OWNERSHIP_MAX_FILES_PER_ROOT
        no_mtime = _ident()
        del no_mtime["mtime_ns"]
        no_run = _ident()
        del no_run["run"]
        extra_key = _ident()
        extra_key["extra"] = 1
        bad_id = _record()
        del bad_id["id"]
        ownership = {
            "good": _record(files={"ep01.mkv": _ident()}),
            "is_list": [1, 2],
            "no_id": bad_id,
            "complete_str": _record(complete="true"),
            "is_dir_int": _record(is_dir=1),
            "claimed_str": _record(claimed_at="1000"),
            "files_list": _record(files=[]),
            "abs_key": _record(files={"/etc/passwd": _ident()}),
            "dotdot_key": _record(files={"a/../b": _ident()}),
            "empty_key": _record(files={"": _ident()}),
            "no_mtime": _record(files={"x": no_mtime}),
            "neg_size": _record(files={"x": _ident(size=-1)}),
            "bool_ino": _record(files={"x": _ident(ino=True)}),
            "zero_ino": _record(files={"x": _ident(ino=0)}),
            "no_run": _record(files={"x": no_run}),
            "int_run": _record(files={"x": _ident(run=5)}),
            "extra_key": _record(files={"x": extra_key}),
            "absent_str": _record(absent_since="yesterday"),
            "too_many": _record(
                files={"f": _ident()},
                extracted={"e{}".format(i): _ident() for i in range(cap)},
            ),
        }
        persist = ControllerPersist.from_str(self._content(ownership=ownership))
        self.assertEqual(["good"], persist.ownership_roots())

    def test_ownership_eviction_warns_and_names_root(self):
        base = MagicMock()
        p = ControllerPersist(max_tracked_files=2)
        p.set_base_logger(base)
        logger = base.getChild.return_value
        self.assertIsNone(p.ownership_put("a", _record()))
        self.assertIsNone(p.ownership_put("b", _record()))
        self.assertEqual("a", p.ownership_put("c", _record()))
        self.assertIsNone(p.ownership_get("a"))
        logger.warning.assert_called_once()
        text = logger.warning.call_args[0][0]
        self.assertIn("'a'", text)
        self.assertIn("2", text)
        for call in logger.debug.call_args_list:
            self.assertNotIn("ownership", str(call))
        stats = p.get_eviction_stats()
        self.assertEqual(1, stats["ownership_evictions"])
        self.assertEqual(2, stats["ownership_root_count"])

    def test_ownership_eviction_on_load(self):
        ownership = {"first": _record(), "second": _record(), "third": _record()}
        with self.assertLogs("ControllerPersist", level="WARNING") as logs:
            persist = ControllerPersist.from_str(self._content(ownership=ownership),
                                                 max_tracked_files=2)
        self.assertEqual(["second", "third"], persist.ownership_roots())
        self.assertEqual(1, len(logs.records))
        self.assertIn("first", logs.records[0].getMessage())

    def test_ownership_replace_moves_to_newest(self):
        p = ControllerPersist(max_tracked_files=2)
        p.ownership_put("a", _record())
        p.ownership_put("b", _record())
        self.assertIsNone(p.ownership_put("a", _record(complete=True)))
        self.assertEqual(["b", "a"], p.ownership_roots())
        self.assertEqual(0, p.get_eviction_stats()["ownership_evictions"])

    def test_ownership_get_returns_copy(self):
        p = ControllerPersist()
        p.ownership_put("a", _record(files={"x": _ident()}))
        rec = p.ownership_get("a")
        rec["files"]["x"]["size"] = 999
        rec["files"]["y"] = _ident()
        self.assertEqual({"x": _ident()}, p.ownership_get("a")["files"])

    def test_ownership_mark_complete_once(self):
        p = ControllerPersist()
        p.ownership_put("a", _record())
        first = {"ep01.mkv": _ident()}
        self.assertTrue(p.ownership_mark_complete("a", first))
        self.assertFalse(p.ownership_mark_complete("a", {"other.mkv": _ident(ino=43)}))
        rec = p.ownership_get("a")
        self.assertTrue(rec["complete"])
        self.assertEqual(first, rec["files"])

    def test_ownership_add_extracted_requires_complete(self):
        p = ControllerPersist()
        p.ownership_put("a", _record())
        self.assertFalse(p.ownership_add_extracted("a", {"out.mkv": _ident(ino=50)}))
        self.assertEqual({}, p.ownership_get("a")["extracted"])
        self.assertTrue(p.ownership_mark_complete("a", {"a.rar": _ident()}))
        self.assertTrue(p.ownership_add_extracted("a", {"out.mkv": _ident(ino=50)}))
        self.assertTrue(p.ownership_add_extracted("a", {"out.mkv": _ident(ino=51),
                                                        "out2.mkv": _ident(ino=52)}))
        self.assertEqual({"out.mkv": _ident(ino=51), "out2.mkv": _ident(ino=52)},
                         p.ownership_get("a")["extracted"])

    def test_ownership_mutators_false_for_unknown_root(self):
        p = ControllerPersist()
        self.assertFalse(p.ownership_mark_complete("zz", {"x": _ident()}))
        self.assertFalse(p.ownership_add_extracted("zz", {"x": _ident()}))
        self.assertFalse(p.ownership_set_absent_since("zz", 1000.0))
        self.assertFalse(p.ownership_remove("zz"))

    def test_ownership_eviction_log_sanitized(self):
        base = MagicMock()
        p = ControllerPersist(max_tracked_files=1)
        p.set_base_logger(base)
        p.ownership_put("evil\r\nINFO forged", _record())
        p.ownership_put("b", _record())
        logger = base.getChild.return_value
        logger.warning.assert_called_once()
        text = logger.warning.call_args[0][0]
        self.assertNotIn("\r", text)
        self.assertNotIn("\n", text)
        self.assertIn("forged", text)

    def test_ownership_concurrent_put_and_save(self):
        p = ControllerPersist(max_tracked_files=5000)
        errors = []

        def worker():
            try:
                for i in range(2000):
                    p.ownership_put("root{}".format(i), _record(files={"f": _ident()}))
            except Exception as e:
                errors.append(e)

        thread = threading.Thread(target=worker)
        thread.start()
        try:
            while thread.is_alive():
                try:
                    p.to_str()
                except Exception as e:
                    errors.append(e)
                    break
        finally:
            thread.join(timeout=30)
        self.assertFalse(thread.is_alive())
        self.assertEqual([], errors)
        self.assertEqual(2000, len(p.ownership_roots()))

    def test_ownership_add_extracted_enforces_file_cap(self):
        with patch.object(ControllerPersist, "OWNERSHIP_MAX_FILES_PER_ROOT", 3):
            p = ControllerPersist()
            p.ownership_put("a", _record())
            self.assertTrue(p.ownership_mark_complete("a", {"f1": _ident(ino=1),
                                                            "f2": _ident(ino=2)}))
            self.assertFalse(p.ownership_add_extracted("a", {"o1": _ident(ino=3),
                                                             "o2": _ident(ino=4)}))
            self.assertEqual({}, p.ownership_get("a")["extracted"])
            self.assertTrue(p.ownership_add_extracted("a", {"o1": _ident(ino=3)}))
            self.assertEqual(p.ownership_get("a"),
                             ControllerPersist.from_str(p.to_str()).ownership_get("a"))

    def test_ownership_mark_complete_enforces_file_cap(self):
        with patch.object(ControllerPersist, "OWNERSHIP_MAX_FILES_PER_ROOT", 2):
            p = ControllerPersist()
            p.ownership_put("a", _record())
            files = {"f{}".format(i): _ident(ino=i + 1) for i in range(3)}
            self.assertFalse(p.ownership_mark_complete("a", files))
            rec = p.ownership_get("a")
            self.assertFalse(rec["complete"])
            self.assertEqual({}, rec["files"])

    def test_ownership_total_file_budget_evicts_oldest(self):
        two = {"f1": _ident(ino=1), "f2": _ident(ino=2)}
        with patch.object(ControllerPersist, "OWNERSHIP_MAX_TOTAL_FILES", 4):
            base = MagicMock()
            p = ControllerPersist()
            p.set_base_logger(base)
            logger = base.getChild.return_value
            p.ownership_put("a", _record(complete=True, files=two))
            p.ownership_put("b", _record(complete=True, files=two))
            p.ownership_put("c", _record())
            logger.warning.assert_not_called()
            self.assertTrue(p.ownership_mark_complete("c", two))
            self.assertEqual(["b", "c"], p.ownership_roots())
            logger.warning.assert_called_once()
            text = logger.warning.call_args[0][0]
            self.assertIn("'a'", text)
            self.assertIn("file budget", text)
            self.assertEqual(4, p.get_eviction_stats()["ownership_file_count"])

            ownership = {
                "a": _record(complete=True, files=two),
                "b": _record(complete=True, files=two),
                "c": _record(complete=True, files=two),
            }
            with self.assertLogs("ControllerPersist", level="WARNING") as logs:
                loaded = ControllerPersist.from_str(self._content(ownership=ownership))
            self.assertEqual(["b", "c"], loaded.ownership_roots())
            self.assertEqual(1, len(logs.records))
            self.assertIn("'a'", logs.records[0].getMessage())
            self.assertIn("file budget", logs.records[0].getMessage())
            self.assertEqual(4, loaded.get_eviction_stats()["ownership_file_count"])

    def test_ownership_states_and_id(self):
        p = ControllerPersist()
        p.ownership_put("a", _record(id="1" * 32))
        p.ownership_put("b", _record(id="2" * 32, complete=True))
        states = p.ownership_states()
        self.assertEqual({"a": False, "b": True}, states)
        self.assertEqual(["a", "b"], list(states))
        states["a"] = True
        states["zz"] = False
        self.assertEqual({"a": False, "b": True}, p.ownership_states())
        self.assertEqual("1" * 32, p.ownership_id("a"))
        self.assertIsNone(p.ownership_id("zz"))

    def test_ownership_put_rejects_invalid_record(self):
        p = ControllerPersist()
        p.ownership_put("ok", _record())
        no_run = _ident()
        del no_run["run"]
        bad_cases = [
            ("a", _record(files={"x": no_run})),
            ("b", _record(complete="true")),
            (5, _record()),
        ]
        for root, record in bad_cases:
            with self.assertRaises(ValueError):
                p.ownership_put(root, record)
            self.assertEqual(["ok"], p.ownership_roots())
            self.assertEqual(["ok"], ControllerPersist.from_str(p.to_str()).ownership_roots())

    def test_ownership_mutators_reject_invalid_entries(self):
        no_run = _ident()
        del no_run["run"]
        bad_entries = [
            {"../x": _ident()},
            {"x": _ident(ino=0)},
            {"x": no_run},
        ]
        p = ControllerPersist()
        p.ownership_put("a", _record())
        p.ownership_put("done", _record())
        self.assertTrue(p.ownership_mark_complete("done", {"f": _ident()}))
        for entries in bad_entries:
            before_a = p.ownership_get("a")
            before_done = p.ownership_get("done")
            self.assertFalse(p.ownership_mark_complete("a", entries))
            self.assertFalse(p.ownership_add_extracted("done", entries))
            self.assertEqual(before_a, p.ownership_get("a"))
            self.assertEqual(before_done, p.ownership_get("done"))


def _staged_record(phase="transferring", pending=None, held_reason=None, complete=False, files=None):
    """Build one valid ownership record carrying the staging fields."""
    return _record(
        id="0123456789abcdef0123456789abcdef",
        phase=phase,
        pending_files={} if pending is None else pending,
        held_reason=held_reason,
        complete=complete,
        files={} if files is None else files,
    )


class TestControllerPersistStagingFields(unittest.TestCase):
    def _content(self, ownership):
        return json.dumps({"downloaded": [], "extracted": [], "ownership": ownership})

    def _invalid_records(self):
        cap = ControllerPersist.OWNERSHIP_MAX_FILES_PER_ROOT
        no_ino = _ident()
        del no_ino["ino"]
        too_many = _staged_record(
            phase="publishing",
            pending={"p{}".format(i): _ident(ino=i + 1) for i in range(cap)},
        )
        too_many["extracted"] = {"e": _ident()}
        return {
            "unknown_phase": _staged_record(phase="moving"),
            "unknown_reason": _staged_record(held_reason="busy"),
            "display_only_reason": _staged_record(held_reason="safe_publish_unavailable"),
            "complete_transferring": _staged_record(phase="transferring", complete=True),
            "published_not_complete": _staged_record(phase="published", complete=False),
            "pending_in_transferring": _staged_record(phase="transferring", pending={"x": _ident()}),
            "pending_not_dict": _staged_record(phase="publishing", pending=[]),
            "pending_bad_identity": _staged_record(phase="publishing", pending={"x": no_ino}),
            "unverified_no_reason": _staged_record(phase="unverified", held_reason=None),
            "reason_unverified_transferring": _staged_record(phase="transferring", held_reason="unverified"),
            "only_phase": _record(phase="transferring"),
            "too_many": too_many,
        }

    def _valid_records(self):
        return {
            "transferring": _staged_record(),
            "collision": _staged_record(held_reason="collision"),
            "source_gone": _staged_record(held_reason="source_gone"),
            "publish_failed": _staged_record(held_reason="publish_failed"),
            "staged_invalid": _staged_record(held_reason="staged_invalid"),
            "publishing": _staged_record(phase="publishing", pending={"ep01.mkv": _ident()}),
            "published": _staged_record(phase="published", complete=True, files={"ep01.mkv": _ident()}),
            "unverified": _staged_record(phase="unverified", held_reason="unverified"),
            "legacy": _record(),
        }

    # --- validation ---

    def test_invalid_records_refused_on_put(self):
        p = ControllerPersist()
        for name, record in self._invalid_records().items():
            with self.subTest(name=name):
                with self.assertRaises(ValueError):
                    p.ownership_put(name, record)
        self.assertEqual([], p.ownership_roots())

    def test_invalid_records_skipped_on_load(self):
        ownership = {"good": _staged_record()}
        ownership.update(self._invalid_records())
        persist = ControllerPersist.from_str(self._content(ownership))
        self.assertEqual(["good"], persist.ownership_roots())

    def test_valid_records_accepted(self):
        p = ControllerPersist()
        for name, record in self._valid_records().items():
            with self.subTest(name=name):
                p.ownership_put(name, record)
        self.assertEqual(list(self._valid_records()), p.ownership_roots())

    def test_round_trip_keeps_staging_fields(self):
        p = ControllerPersist()
        records = self._valid_records()
        for name, record in records.items():
            p.ownership_put(name, record)
        loaded = ControllerPersist.from_str(p.to_str())
        for name, record in records.items():
            with self.subTest(name=name):
                self.assertEqual(record, loaded.ownership_get(name))
        self.assertEqual({"ep01.mkv": _ident()}, loaded.ownership_get("publishing")["pending_files"])
        self.assertEqual("publishing", loaded.ownership_phase("publishing"))
        self.assertEqual("collision", loaded.ownership_get("collision")["held_reason"])

    # --- accessors and mutators ---

    def test_ownership_phase(self):
        p = ControllerPersist()
        p.ownership_put("legacy", _record())
        p.ownership_put("t", _staged_record())
        p.ownership_put("u", _staged_record(phase="unverified", held_reason="unverified"))
        self.assertIsNone(p.ownership_phase("missing"))
        self.assertEqual("legacy", p.ownership_phase("legacy"))
        self.assertEqual("transferring", p.ownership_phase("t"))
        self.assertEqual("unverified", p.ownership_phase("u"))

    def test_set_phase_publishing_stores_copy(self):
        p = ControllerPersist()
        p.ownership_put("a", _staged_record())
        pending = {"ep01.mkv": _ident()}
        self.assertTrue(p.ownership_set_phase("a", "publishing", pending_files=pending))
        pending["ep01.mkv"]["size"] = 999
        pending["ep02.mkv"] = _ident()
        rec = p.ownership_get("a")
        self.assertEqual("publishing", rec["phase"])
        self.assertEqual({"ep01.mkv": _ident()}, rec["pending_files"])
        self.assertEqual(1, p.get_eviction_stats()["ownership_file_count"])

    def test_set_phase_invalid_identity_changes_nothing(self):
        p = ControllerPersist()
        p.ownership_put("a", _staged_record())
        before = p.ownership_get("a")
        no_ino = _ident()
        del no_ino["ino"]
        self.assertFalse(p.ownership_set_phase("a", "publishing", pending_files={"x": no_ino}))
        self.assertEqual(before, p.ownership_get("a"))

    def test_set_phase_refusals(self):
        p = ControllerPersist()
        p.ownership_put("a", _staged_record())
        p.ownership_put("legacy", _record())
        before = p.ownership_get("a")
        self.assertFalse(p.ownership_set_phase("a", "published"))
        self.assertFalse(p.ownership_set_phase("a", "moving"))
        self.assertFalse(p.ownership_set_phase("a", "transferring", held_reason="busy"))
        self.assertFalse(p.ownership_set_phase("missing", "transferring"))
        self.assertFalse(p.ownership_set_phase("legacy", "transferring"))
        self.assertEqual(before, p.ownership_get("a"))
        self.assertEqual(_record(), p.ownership_get("legacy"))

    def test_set_phase_transferring_clears_pending(self):
        p = ControllerPersist()
        p.ownership_put("a", _staged_record(phase="publishing", pending={"x": _ident()}))
        self.assertTrue(p.ownership_set_phase("a", "transferring", held_reason="collision"))
        rec = p.ownership_get("a")
        self.assertEqual("transferring", rec["phase"])
        self.assertEqual({}, rec["pending_files"])
        self.assertEqual("collision", rec["held_reason"])
        self.assertEqual(0, p.get_eviction_stats()["ownership_file_count"])

    def test_set_phase_unverified_clears_pending_and_files(self):
        p = ControllerPersist()
        p.ownership_put("a", _staged_record(phase="publishing", pending={"x": _ident()}))
        self.assertTrue(p.ownership_set_phase("a", "unverified", held_reason="unverified"))
        rec = p.ownership_get("a")
        self.assertEqual("unverified", rec["phase"])
        self.assertEqual({}, rec["pending_files"])
        self.assertEqual({}, rec["files"])
        self.assertFalse(rec["complete"])
        self.assertEqual("unverified", rec["held_reason"])
        p.ownership_put("b", _staged_record(phase="published", complete=True, files={"f": _ident()}))
        self.assertTrue(p.ownership_set_phase("b", "unverified", held_reason="unverified"))
        rec = p.ownership_get("b")
        self.assertEqual({}, rec["files"])
        self.assertFalse(rec["complete"])
        self.assertEqual(0, p.get_eviction_stats()["ownership_file_count"])
        p.ownership_put("c", _staged_record())
        self.assertFalse(p.ownership_set_phase("c", "unverified", held_reason=None))
        self.assertEqual("transferring", p.ownership_phase("c"))

    def test_set_held_reason(self):
        p = ControllerPersist()
        p.ownership_put("t", _staged_record())
        p.ownership_put("pub", _staged_record(phase="published", complete=True))
        p.ownership_put("legacy", _record())
        self.assertTrue(p.ownership_set_held_reason("t", "source_gone"))
        self.assertEqual("source_gone", p.ownership_get("t")["held_reason"])
        self.assertTrue(p.ownership_set_held_reason("t", None))
        self.assertIsNone(p.ownership_get("t")["held_reason"])
        self.assertFalse(p.ownership_set_held_reason("t", "unverified"))
        self.assertFalse(p.ownership_set_held_reason("t", "busy"))
        self.assertFalse(p.ownership_set_held_reason("t", "safe_publish_unavailable"))
        self.assertIsNone(p.ownership_get("t")["held_reason"])
        self.assertFalse(p.ownership_set_held_reason("pub", "collision"))
        self.assertFalse(p.ownership_set_held_reason("legacy", "collision"))
        self.assertFalse(p.ownership_set_held_reason("missing", "collision"))
        self.assertNotIn("held_reason", p.ownership_get("legacy"))

    def test_mark_complete_publishes(self):
        p = ControllerPersist()
        p.ownership_put("a", _staged_record(phase="publishing", pending={"x": _ident()},
                                            held_reason="publish_failed"))
        self.assertTrue(p.ownership_mark_complete("a", {"x": _ident()}))
        rec = p.ownership_get("a")
        self.assertTrue(rec["complete"])
        self.assertEqual("published", rec["phase"])
        self.assertEqual({}, rec["pending_files"])
        self.assertIsNone(rec["held_reason"])
        self.assertEqual({"x": _ident()}, rec["files"])
        self.assertEqual(1, p.get_eviction_stats()["ownership_file_count"])
        self.assertEqual(rec, ControllerPersist.from_str(p.to_str()).ownership_get("a"))

    def test_mark_complete_legacy_adds_no_keys(self):
        p = ControllerPersist()
        p.ownership_put("a", _record())
        self.assertTrue(p.ownership_mark_complete("a", {"x": _ident()}))
        rec = p.ownership_get("a")
        self.assertTrue(rec["complete"])
        for key in ("phase", "pending_files", "held_reason"):
            self.assertNotIn(key, rec)
        self.assertEqual("legacy", p.ownership_phase("a"))

    def test_ownership_staged(self):
        p = ControllerPersist()
        p.ownership_put("legacy", _record())
        p.ownership_put("t", _staged_record(held_reason="collision"))
        p.ownership_put("pub", _staged_record(phase="publishing", pending={"x": _ident()}))
        p.ownership_put("done", _staged_record(phase="published", complete=True))
        p.ownership_put("u", _staged_record(phase="unverified", held_reason="unverified"))
        staged = p.ownership_staged()
        self.assertEqual(["t", "pub", "u"], list(staged))
        self.assertEqual(
            {"id": "0123456789abcdef0123456789abcdef", "is_dir": True,
             "phase": "transferring", "held_reason": "collision"},
            staged["t"],
        )
        self.assertEqual({"id", "is_dir", "phase", "held_reason"}, set(staged["pub"]))
        staged["t"]["phase"] = "published"
        staged["zz"] = {}
        self.assertEqual("transferring", p.ownership_staged()["t"]["phase"])
        self.assertNotIn("zz", p.ownership_staged())

    # --- eviction (D-36) ---

    def test_staged_record_not_evicted_at_cap(self):
        p = ControllerPersist(max_tracked_files=2)
        p.ownership_put("staged", _staged_record())
        p.ownership_put("done", _staged_record(phase="published", complete=True))
        self.assertEqual("done", p.ownership_put("new", _staged_record()))
        self.assertEqual(["staged", "new"], p.ownership_roots())

    def test_put_refused_when_only_staged_records_remain(self):
        p = ControllerPersist(max_tracked_files=2)
        p.ownership_put("a", _staged_record())
        p.ownership_put("b", _staged_record())
        with self.assertRaises(ValueError):
            p.ownership_put("c", _staged_record())
        with self.assertRaises(ValueError):
            p.ownership_put("d", _record())
        self.assertEqual(["a", "b"], p.ownership_roots())
        self.assertEqual(0, p.get_eviction_stats()["ownership_evictions"])
        # Replacing an existing root at the cap is still allowed
        p.ownership_put("a", _staged_record(held_reason="collision"))
        self.assertEqual(["b", "a"], p.ownership_roots())

    def test_load_skips_record_refused_at_cap(self):
        ownership = {"a": _staged_record(), "b": _staged_record(), "c": _record()}
        with self.assertLogs("ControllerPersist", level="WARNING") as logs:
            persist = ControllerPersist.from_str(self._content(ownership), max_tracked_files=2)
        self.assertEqual(["a", "b"], persist.ownership_roots())
        self.assertEqual(1, len(logs.records))
        self.assertIn("'c'", logs.records[0].getMessage())

    def test_file_budget_skips_staged_records(self):
        two = {"f1": _ident(ino=1), "f2": _ident(ino=2)}
        with patch.object(ControllerPersist, "OWNERSHIP_MAX_TOTAL_FILES", 4):
            p = ControllerPersist()
            p.ownership_put("pub1", _staged_record(phase="published", complete=True, files=two))
            p.ownership_put("pend", _staged_record(phase="publishing", pending=two))
            self.assertEqual(4, p.get_eviction_stats()["ownership_file_count"])
            self.assertEqual("pub1", p.ownership_put(
                "pub2", _staged_record(phase="published", complete=True, files=two)))
            self.assertEqual(["pend", "pub2"], p.ownership_roots())
            self.assertEqual(4, p.get_eviction_stats()["ownership_file_count"])
            self.assertEqual("pub2", p.ownership_put(
                "c", _staged_record(phase="published", complete=True, files=two)))
            self.assertEqual(["pend", "c"], p.ownership_roots())
            # c is the only evictable record left besides the one just written
            self.assertEqual("c", p.ownership_put("d", _staged_record(phase="publishing", pending=two)))
            self.assertEqual(["pend", "d"], p.ownership_roots())
            # Nothing evictable remains: the budget pass stops instead of evicting staged data
            self.assertIsNone(p.ownership_put("e", _staged_record(phase="publishing", pending=two)))
            self.assertEqual(["pend", "d", "e"], p.ownership_roots())

    def test_unverified_record_not_evicted(self):
        p = ControllerPersist(max_tracked_files=2)
        p.ownership_put("u", _staged_record(phase="unverified", held_reason="unverified"))
        p.ownership_put("legacy", _record())
        self.assertEqual("legacy", p.ownership_put("new", _record()))
        self.assertEqual(["u", "new"], p.ownership_roots())
        two = {"a": _ident(), "b": _ident(ino=2)}
        with patch.object(ControllerPersist, "OWNERSHIP_MAX_TOTAL_FILES", 1):
            q = ControllerPersist()
            q.ownership_put("u", _staged_record(phase="unverified", held_reason="unverified"))
            q.ownership_put("big", _record(complete=True, files=two))
            q.ownership_put("big2", _record(complete=True, files=two))
            self.assertEqual(["u", "big2"], q.ownership_roots())


# A valid saved post-transfer check: count, two 64-character lowercase hex
# digests and the run that made it.
_VERIFIED = {"count": 2, "digest": "a" * 64, "digest_dev": "b" * 64, "run": "run-a"}


def _verified(**overrides):
    """A copy of the valid saved check, with optional field overrides."""
    marker = dict(_VERIFIED)
    marker.update(overrides)
    return marker


class TestOwnershipVerifiedMarker(unittest.TestCase):
    """The saved post-transfer check on a staged ownership record (D-58)."""

    def _content(self, ownership):
        return json.dumps({"downloaded": [], "extracted": [], "ownership": ownership})

    def test_marker_is_stored_and_returned_as_a_copy(self):
        p = ControllerPersist()
        p.ownership_put("a", _staged_record())
        self.assertTrue(p.ownership_set_verified("a", _verified()))
        got = p.ownership_verified("a")
        self.assertEqual(_VERIFIED, got)
        got["count"] = 99
        self.assertEqual(_VERIFIED, p.ownership_verified("a"))
        self.assertFalse(p.ownership_set_verified("a", _verified()))
        self.assertEqual(_VERIFIED, p.ownership_get("a")["verified"])

    def test_marker_is_refused_outside_phase_transferring(self):
        p = ControllerPersist()
        p.ownership_put("publishing", _staged_record(phase="publishing", pending={"x": _ident()}))
        p.ownership_put("published", _staged_record(phase="published", complete=True, files={"x": _ident()}))
        p.ownership_put("unverified", _staged_record(phase="unverified", held_reason="unverified"))
        p.ownership_put("legacy", _record())
        for name in ("publishing", "published", "unverified", "legacy", "missing"):
            with self.subTest(name=name):
                self.assertFalse(p.ownership_set_verified(name, _verified()))
                self.assertIsNone(p.ownership_verified(name))
                record = p.ownership_get(name)
                if record is not None:
                    self.assertNotIn("verified", record)

    def test_malformed_marker_is_refused(self):
        cap = ControllerPersist.OWNERSHIP_MAX_FILES_PER_ROOT
        missing = _verified()
        del missing["run"]
        cases = {
            "missing_key": missing,
            "extra_key": _verified(extra=1),
            "count_zero": _verified(count=0),
            "count_bool": _verified(count=True),
            "count_above_cap": _verified(count=cap + 1),
            "digest_63": _verified(digest="a" * 63),
            "digest_upper": _verified(digest="A" + "a" * 63),
            "digest_not_str": _verified(digest_dev=5),
            "empty_run": _verified(run=""),
            "not_a_dict": ["count", 2],
        }
        p = ControllerPersist()
        p.ownership_put("a", _staged_record())
        for case, marker in cases.items():
            with self.subTest(case=case):
                self.assertFalse(p.ownership_set_verified("a", marker))
                self.assertIsNone(p.ownership_verified("a"))
                self.assertNotIn("verified", p.ownership_get("a"))

    def test_none_removes_the_marker(self):
        p = ControllerPersist()
        p.ownership_put("a", _staged_record())
        self.assertTrue(p.ownership_set_verified("a", _verified()))
        self.assertTrue(p.ownership_set_verified("a", None))
        self.assertIsNone(p.ownership_verified("a"))
        self.assertNotIn("verified", p.ownership_get("a"))
        self.assertFalse(p.ownership_set_verified("a", None))

    def test_marker_survives_publishing_and_back(self):
        p = ControllerPersist()
        p.ownership_put("a", _staged_record())
        self.assertTrue(p.ownership_set_verified("a", _verified()))
        self.assertTrue(p.ownership_set_phase("a", "publishing", pending_files={"x": _ident()}))
        self.assertEqual(_VERIFIED, p.ownership_verified("a"))
        self.assertTrue(p.ownership_set_phase("a", "transferring", held_reason="collision"))
        self.assertEqual(_VERIFIED, p.ownership_verified("a"))

    def test_marker_is_removed_when_the_record_is_published(self):
        p = ControllerPersist()
        p.ownership_put("a", _staged_record())
        self.assertTrue(p.ownership_set_verified("a", _verified()))
        self.assertTrue(p.ownership_set_phase("a", "publishing", pending_files={"x": _ident()}))
        self.assertTrue(p.ownership_mark_complete("a", {"x": _ident()}))
        self.assertNotIn("verified", p.ownership_get("a"))
        self.assertIsNone(p.ownership_verified("a"))

    def test_marker_is_removed_when_the_record_becomes_an_unverified_notice(self):
        p = ControllerPersist()
        p.ownership_put("a", _staged_record())
        self.assertTrue(p.ownership_set_verified("a", _verified()))
        self.assertTrue(p.ownership_set_phase("a", "unverified", held_reason="unverified"))
        self.assertNotIn("verified", p.ownership_get("a"))
        self.assertIsNone(p.ownership_verified("a"))

    def test_marker_round_trips_through_the_state_file(self):
        p = ControllerPersist()
        p.ownership_put("a", _staged_record(held_reason="collision"))
        self.assertTrue(p.ownership_set_verified("a", _verified()))
        loaded = ControllerPersist.from_str(p.to_str())
        self.assertEqual(_VERIFIED, loaded.ownership_verified("a"))
        self.assertEqual(p.ownership_get("a"), loaded.ownership_get("a"))

    def test_marker_does_not_count_as_files(self):
        p = ControllerPersist()
        p.ownership_put("a", _staged_record())
        p.ownership_put("b", _staged_record(phase="published", complete=True, files={"x": _ident()}))
        before = p.get_eviction_stats()["ownership_file_count"]
        cap = ControllerPersist.OWNERSHIP_MAX_FILES_PER_ROOT
        self.assertTrue(p.ownership_set_verified("a", _verified(count=cap)))
        self.assertEqual(before, p.get_eviction_stats()["ownership_file_count"])

    def test_record_validation_rejects_a_marker_in_the_wrong_place(self):
        p = ControllerPersist()
        published = _staged_record(phase="published", complete=True, files={"x": _ident()})
        published["verified"] = _verified()
        malformed = _staged_record()
        malformed["verified"] = _verified(count=0)
        for name, record in (("published", published), ("malformed", malformed)):
            with self.subTest(name=name):
                with self.assertRaises(ValueError):
                    p.ownership_put(name, record)
        self.assertEqual([], p.ownership_roots())

    def test_load_drops_only_a_malformed_marker(self):
        broken = _staged_record()
        broken["verified"] = {"count": 1}
        good = _staged_record(held_reason="collision")
        good["verified"] = _verified()
        ownership = {"SecretAlpha": broken, "SecretBeta": good}
        with self.assertLogs("ControllerPersist", level="WARNING") as logs:
            persist = ControllerPersist.from_str(self._content(ownership))
        self.assertEqual(["SecretAlpha", "SecretBeta"], persist.ownership_roots())
        self.assertNotIn("verified", persist.ownership_get("SecretAlpha"))
        self.assertEqual("transferring", persist.ownership_phase("SecretAlpha"))
        self.assertEqual(_VERIFIED, persist.ownership_verified("SecretBeta"))
        self.assertEqual(1, len(logs.records))
        message = logs.records[0].getMessage()
        self.assertIn("Dropped the saved seedbox check of 1 transfer record(s)", message)
        self.assertNotIn("SecretAlpha", message)
        self.assertNotIn("SecretBeta", message)

    def test_load_drops_a_marker_on_a_published_record(self):
        published = _staged_record(phase="published", complete=True, files={"x": _ident()})
        published["verified"] = _verified()
        persist = ControllerPersist.from_str(self._content({"a": published}))
        record = persist.ownership_get("a")
        self.assertIsNotNone(record)
        self.assertTrue(record["complete"])
        self.assertEqual("published", record["phase"])
        self.assertNotIn("verified", record)

    def test_state_file_without_markers_loads_unchanged(self):
        ownership = {
            "t": _staged_record(held_reason="collision"),
            "pub": _staged_record(phase="publishing", pending={"x": _ident()}),
            "done": _staged_record(phase="published", complete=True, files={"x": _ident()}),
            "u": _staged_record(phase="unverified", held_reason="unverified"),
        }
        with self.assertNoLogs("ControllerPersist", level="WARNING"):
            persist = ControllerPersist.from_str(self._content(ownership))
        for name, record in ownership.items():
            with self.subTest(name=name):
                self.assertEqual(record, persist.ownership_get(name))
                self.assertNotIn("verified", persist.ownership_get(name))
