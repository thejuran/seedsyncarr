import unittest
from datetime import datetime

from model import ModelFile


class TestModelFile(unittest.TestCase):
    def test_name(self):
        file = ModelFile("test", False)
        self.assertEqual("test", file.name)

    def test_is_dir(self):
        file = ModelFile("test", False)
        self.assertEqual(False, file.is_dir)
        file = ModelFile("test", True)
        self.assertEqual(True, file.is_dir)

    def test_state(self):
        file = ModelFile("test", False)

        file.state = ModelFile.State.DOWNLOADING
        self.assertEqual(ModelFile.State.DOWNLOADING, file.state)

        with self.assertRaises(TypeError):
            file.state = "BadState"

    def test_local_size(self):
        file = ModelFile("test", False)

        file.local_size = 100
        self.assertEqual(100, file.local_size)
        file.local_size = None
        self.assertEqual(None, file.local_size)

        with self.assertRaises(TypeError):
            file.local_size = "BadValue"
        with self.assertRaises(ValueError):
            file.local_size = -100

    def test_remote_size(self):
        file = ModelFile("test", False)

        file.remote_size = 100
        self.assertEqual(100, file.remote_size)
        file.remote_size = None
        self.assertEqual(None, file.remote_size)

        with self.assertRaises(TypeError):
            file.remote_size = "BadValue"
        with self.assertRaises(ValueError):
            file.remote_size = -100

    def test_transferred_size(self):
        file = ModelFile("test", False)

        file.transferred_size = 100
        self.assertEqual(100, file.transferred_size)
        file.transferred_size = None
        self.assertEqual(None, file.transferred_size)

        with self.assertRaises(TypeError):
            file.transferred_size = "BadValue"
        with self.assertRaises(ValueError):
            file.transferred_size = -100

    def test_downloading_speed(self):
        file = ModelFile("test", False)

        file.downloading_speed = 100
        self.assertEqual(100, file.downloading_speed)
        file.downloading_speed = None
        self.assertEqual(None, file.downloading_speed)

        with self.assertRaises(TypeError):
            file.downloading_speed = "BadValue"
        with self.assertRaises(ValueError):
            file.downloading_speed = -100

    def test_update_timestamp(self):
        file = ModelFile("test", False)

        now = datetime.now()
        file.update_timestamp = now
        self.assertEqual(now, file.update_timestamp)

        with self.assertRaises(TypeError):
            file.update_timestamp = 100

    def test_eta(self):
        file = ModelFile("test", False)

        file.eta = 100
        self.assertEqual(100, file.eta)
        file.eta = None
        self.assertEqual(None, file.eta)

        with self.assertRaises(TypeError):
            file.eta = "BadValue"
        with self.assertRaises(ValueError):
            file.eta = -100

    def test_is_extractable(self):
        file = ModelFile("test", True)
        file.is_extractable = True
        self.assertTrue(file.is_extractable)
        file.is_extractable = False
        self.assertFalse(file.is_extractable)

    def test_local_created_timestamp(self):
        file = ModelFile("test", False)
        self.assertIsNone(file.local_created_timestamp)

        now = datetime.now()
        file.local_created_timestamp = now
        self.assertEqual(now, file.local_created_timestamp)

        with self.assertRaises(TypeError):
            file.local_created_timestamp = 100

    def test_local_modified_timestamp(self):
        file = ModelFile("test", False)
        self.assertIsNone(file.local_modified_timestamp)

        now = datetime.now()
        file.local_modified_timestamp = now
        self.assertEqual(now, file.local_modified_timestamp)

        with self.assertRaises(TypeError):
            file.local_modified_timestamp = 100

    def test_remote_created_timestamp(self):
        file = ModelFile("test", False)
        self.assertIsNone(file.remote_created_timestamp)

        now = datetime.now()
        file.remote_created_timestamp = now
        self.assertEqual(now, file.remote_created_timestamp)

        with self.assertRaises(TypeError):
            file.remote_created_timestamp = 100

    def test_remote_modified_timestamp(self):
        file = ModelFile("test", False)
        self.assertIsNone(file.remote_modified_timestamp)

        now = datetime.now()
        file.remote_modified_timestamp = now
        self.assertEqual(now, file.remote_modified_timestamp)

        with self.assertRaises(TypeError):
            file.remote_modified_timestamp = 100

    def test_equality_operator(self):
        # check that timestamp does not affect equality
        now = datetime.now()
        file1 = ModelFile("test", False)
        file1.local_size = 100
        file1.update_timestamp = now
        file2 = ModelFile("test", False)
        file2.local_size = 200
        file2.update_timestamp = now
        self.assertFalse(file1 == file2)

        file2.local_size = 100
        file2.update_timestamp = datetime.now()
        self.assertTrue(file1 == file2)

    def test_child(self):
        file_parent = ModelFile("parent", True)
        file_child1 = ModelFile("child1", True)
        file_child2 = ModelFile("child2", False)
        self.assertEqual(0, len(file_parent.get_children()))
        file_parent.add_child(file_child1)
        self.assertEqual([file_child1], file_parent.get_children())
        file_parent.add_child(file_child2)
        self.assertEqual([file_child1, file_child2], file_parent.get_children())

    def test_child_equality(self):
        l_a = ModelFile("a", True)
        l_a.remote_size = 3+1+2
        l_aa = ModelFile("aa", True)
        l_aa.remote_size = 3+1
        l_a.add_child(l_aa)
        l_aaa = ModelFile("aaa", False)
        l_aaa.remote_size = 1
        l_aa.add_child(l_aaa)
        l_aab = ModelFile("aab", False)
        l_aab.remote_size = 3
        l_aa.add_child(l_aab)
        l_ab = ModelFile("ab", False)
        l_ab.remote_size = 2
        l_a.add_child(l_ab)

        r_a = ModelFile("a", True)
        r_a.remote_size = 3+1+2
        r_aa = ModelFile("aa", True)
        r_aa.remote_size = 3+1
        r_a.add_child(r_aa)
        r_aaa = ModelFile("aaa", False)
        r_aaa.remote_size = 1
        r_aa.add_child(r_aaa)
        r_aab = ModelFile("aab", False)
        r_aab.remote_size = 3
        r_aa.add_child(r_aab)
        r_ab = ModelFile("ab", False)
        r_ab.remote_size = 2
        r_a.add_child(r_ab)

        self.assertEqual(l_a, r_a)

        r_aaa.remote_size = 2
        self.assertNotEqual(l_a, r_a)

    def test_fail_add_child_to_nondir(self):
        file_parent = ModelFile("parent", False)
        file_child1 = ModelFile("child1", True)
        with self.assertRaises(TypeError) as context:
            file_parent.add_child(file_child1)
        self.assertTrue(str(context.exception).startswith("Cannot add child to a non-directory"))

    def test_fail_add_child_twice(self):
        file_parent = ModelFile("parent", True)
        file_parent.add_child(ModelFile("child1", True))
        file_parent.add_child(ModelFile("child2", True))
        with self.assertRaises(ValueError) as context:
            file_parent.add_child(ModelFile("child1", True))
        self.assertTrue(str(context.exception).startswith("Cannot add child more than once"))
        with self.assertRaises(ValueError) as context:
            file_parent.add_child(ModelFile("child2", True))
        self.assertTrue(str(context.exception).startswith("Cannot add child more than once"))

    def test_full_path(self):
        file_a = ModelFile("a", True)
        file_aa = ModelFile("aa", True)
        file_a.add_child(file_aa)
        file_aaa = ModelFile("aaa", True)
        file_aa.add_child(file_aaa)
        file_ab = ModelFile("ab", True)
        file_a.add_child(file_ab)
        self.assertEqual("a", file_a.full_path)
        self.assertEqual("a/aa", file_aa.full_path)
        self.assertEqual("a/aa/aaa", file_aaa.full_path)
        self.assertEqual("a/ab", file_ab.full_path)

    def test_parent(self):
        a = ModelFile("a", True)
        aa = ModelFile("aa", True)
        a.add_child(aa)
        aaa = ModelFile("aaa", False)
        aa.add_child(aaa)
        self.assertIsNone(a.parent)
        self.assertEqual(a, aa.parent)
        self.assertEqual(aa, aaa.parent)

    def test_hold_reason(self):
        file = ModelFile("test", False)
        self.assertIsNone(file.hold_reason)

        file.hold_reason = "still_downloading"
        self.assertEqual("still_downloading", file.hold_reason)
        file.hold_reason = None
        self.assertIsNone(file.hold_reason)

        with self.assertRaises(TypeError):
            file.hold_reason = 5

    def test_hold_reason_frozen(self):
        file = ModelFile("test", False)
        file.freeze()
        with self.assertRaises(ValueError):
            file.hold_reason = "ambiguous_match"

    def test_hold_reason_participates_in_equality(self):
        file1 = ModelFile("test", False)
        file2 = ModelFile("test", False)
        self.assertTrue(file1 == file2)
        file2.hold_reason = "no_queue_entry"
        self.assertFalse(file1 == file2)
        file1.hold_reason = "still_downloading"
        self.assertFalse(file1 == file2)
        file1.hold_reason = "no_queue_entry"
        self.assertTrue(file1 == file2)

    def test_held_state(self):
        self.assertEqual(7, ModelFile.State.HELD.value)
        file = ModelFile("test", False)
        file.state = ModelFile.State.HELD
        self.assertEqual(ModelFile.State.HELD, file.state)

    def test_staged_fields_default(self):
        file = ModelFile("test", False)
        self.assertIsNone(file.staged_reason)
        self.assertIsNone(file.staged_size)
        self.assertIsNone(file.staged_stopped)
        self.assertIs(False, file.has_staged_copy)

    def test_staged_reason_and_size(self):
        file = ModelFile("test", False)
        file.staged_reason = "collision"
        file.staged_size = 1400
        self.assertEqual("collision", file.staged_reason)
        self.assertEqual(1400, file.staged_size)
        file.staged_size = 0
        self.assertEqual(0, file.staged_size)
        file.staged_reason = None
        file.staged_size = None
        self.assertIsNone(file.staged_reason)
        self.assertIsNone(file.staged_size)

    def test_staged_reason_and_size_type_checks(self):
        file = ModelFile("test", False)
        with self.assertRaises(TypeError):
            file.staged_reason = 5
        with self.assertRaises(TypeError):
            file.staged_size = "1"
        with self.assertRaises(TypeError):
            file.staged_size = True
        with self.assertRaises(ValueError):
            file.staged_size = -1

    def test_staged_stopped(self):
        file = ModelFile("test", False)
        file.staged_stopped = True
        self.assertIs(True, file.staged_stopped)
        file.staged_stopped = False
        self.assertIs(False, file.staged_stopped)
        file.staged_stopped = None
        self.assertIsNone(file.staged_stopped)
        with self.assertRaises(TypeError):
            file.staged_stopped = 1
        with self.assertRaises(TypeError):
            file.staged_stopped = "yes"

    def test_has_staged_copy(self):
        file = ModelFile("test", False)
        file.has_staged_copy = True
        self.assertIs(True, file.has_staged_copy)
        # A staged copy whose size is unknown is a valid combination
        self.assertIsNone(file.staged_size)
        with self.assertRaises(TypeError):
            file.has_staged_copy = 1
        with self.assertRaises(TypeError):
            file.has_staged_copy = None

    def test_staged_fields_frozen(self):
        file = ModelFile("test", False)
        file.freeze()
        with self.assertRaises(ValueError):
            file.staged_reason = "collision"
        with self.assertRaises(ValueError):
            file.staged_size = 10
        with self.assertRaises(ValueError):
            file.staged_stopped = True
        with self.assertRaises(ValueError):
            file.has_staged_copy = True

    def test_staged_fields_participate_in_equality(self):
        for attr, value in (("staged_reason", "collision"),
                            ("staged_size", 1400),
                            ("staged_stopped", False),
                            ("has_staged_copy", True)):
            file1 = ModelFile("test", False)
            file2 = ModelFile("test", False)
            self.assertTrue(file1 == file2)
            setattr(file2, attr, value)
            self.assertFalse(file1 == file2, attr)
            setattr(file1, attr, value)
            self.assertTrue(file1 == file2, attr)
