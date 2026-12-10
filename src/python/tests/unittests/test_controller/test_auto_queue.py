import unittest
from unittest.mock import MagicMock, ANY, patch
import logging
import sys
import json

from common import overrides, PersistError, Config
from controller import AutoQueue, AutoQueuePersist, IAutoQueuePersistListener, AutoQueuePattern
from controller import Controller
from controller.completion_gate import Verdict
from model import IModelListener, ModelFile


class TestAutoQueuePattern(unittest.TestCase):
    def test_pattern(self):
        aqp = AutoQueuePattern(pattern="file.one")
        self.assertEqual(aqp.pattern, "file.one")
        aqp = AutoQueuePattern(pattern="file.two")
        self.assertEqual(aqp.pattern, "file.two")

    def test_equality(self):
        aqp_1 = AutoQueuePattern(pattern="file.one")
        aqp_2 = AutoQueuePattern(pattern="file.two")
        aqp_1b = AutoQueuePattern(pattern="file.one")
        self.assertEqual(aqp_1, aqp_1b)
        self.assertNotEqual(aqp_1, aqp_2)

    def test_to_str(self):
        self.assertEqual(
            "{\"pattern\": \"file.one\"}",
            AutoQueuePattern(pattern="file.one").to_str()
        )
        self.assertEqual(
            "{\"pattern\": \"file'one\"}",
            AutoQueuePattern(pattern="file'one").to_str()
        )
        self.assertEqual(
            "{\"pattern\": \"file\\\"one\"}",
            AutoQueuePattern(pattern="file\"one").to_str()
        )
        self.assertEqual(
            "{\"pattern\": \"fil(eo)ne\"}",
            AutoQueuePattern(pattern="fil(eo)ne").to_str()
        )

    def test_from_str(self):
        self.assertEqual(
            AutoQueuePattern(pattern="file.one"),
            AutoQueuePattern.from_str("{\"pattern\": \"file.one\"}"),
        )
        self.assertEqual(
            AutoQueuePattern(pattern="file'one"),
            AutoQueuePattern.from_str("{\"pattern\": \"file'one\"}"),
        )
        self.assertEqual(
            AutoQueuePattern(pattern="file\"one"),
            AutoQueuePattern.from_str("{\"pattern\": \"file\\\"one\"}"),
        )
        self.assertEqual(
            AutoQueuePattern(pattern="fil(eo)ne"),
            AutoQueuePattern.from_str("{\"pattern\": \"fil(eo)ne\"}"),
        )

    def test_to_and_from_str(self):
        self.assertEqual(
            AutoQueuePattern(pattern="file.one"),
            AutoQueuePattern.from_str(AutoQueuePattern(pattern="file.one").to_str())
        )
        self.assertEqual(
            AutoQueuePattern(pattern="file'one"),
            AutoQueuePattern.from_str(AutoQueuePattern(pattern="file'one").to_str())
        )
        self.assertEqual(
            AutoQueuePattern(pattern="file\"one"),
            AutoQueuePattern.from_str(AutoQueuePattern(pattern="file\"one").to_str())
        )
        self.assertEqual(
            AutoQueuePattern(pattern="fil(eo)ne"),
            AutoQueuePattern.from_str(AutoQueuePattern(pattern="fil(eo)ne").to_str())
        )


class TestAutoQueuePersistListener(IAutoQueuePersistListener):
    @overrides(IAutoQueuePersistListener)
    def pattern_added(self, pattern: AutoQueuePattern):
        pass

    @overrides(IAutoQueuePersistListener)
    def pattern_removed(self, pattern: AutoQueuePattern):
        pass


class TestAutoQueuePersist(unittest.TestCase):
    def test_add_pattern(self):
        persist = AutoQueuePersist()
        persist.add_pattern(AutoQueuePattern(pattern="one"))
        persist.add_pattern(AutoQueuePattern(pattern="two"))
        self.assertEqual({
            AutoQueuePattern(pattern="one"),
            AutoQueuePattern(pattern="two")
        }, persist.patterns)
        persist.add_pattern(AutoQueuePattern(pattern="one"))
        persist.add_pattern(AutoQueuePattern(pattern="three"))
        self.assertEqual({
            AutoQueuePattern(pattern="one"),
            AutoQueuePattern(pattern="two"),
            AutoQueuePattern(pattern="three")
        }, persist.patterns)

    def test_add_blank_pattern_fails(self):
        persist = AutoQueuePersist()
        with self.assertRaises(ValueError):
            persist.add_pattern(AutoQueuePattern(pattern=""))
        with self.assertRaises(ValueError):
            persist.add_pattern(AutoQueuePattern(pattern=" "))
        with self.assertRaises(ValueError):
            persist.add_pattern(AutoQueuePattern(pattern="   "))

    def test_remove_pattern(self):
        persist = AutoQueuePersist()
        persist.add_pattern(AutoQueuePattern(pattern="one"))
        persist.add_pattern(AutoQueuePattern(pattern="two"))
        persist.remove_pattern(AutoQueuePattern(pattern="one"))
        self.assertEqual({AutoQueuePattern(pattern="two")}, persist.patterns)
        persist.add_pattern(AutoQueuePattern(pattern="one"))
        persist.add_pattern(AutoQueuePattern(pattern="three"))
        persist.remove_pattern(AutoQueuePattern(pattern="two"))
        self.assertEqual({
            AutoQueuePattern(pattern="one"),
            AutoQueuePattern(pattern="three")
        }, persist.patterns)

    def test_listener_pattern_added(self):
        listener = TestAutoQueuePersistListener()
        listener.pattern_added = MagicMock()
        persist = AutoQueuePersist()
        persist.add_listener(listener)
        persist.add_pattern(AutoQueuePattern(pattern="one"))
        listener.pattern_added.assert_called_once_with(AutoQueuePattern(pattern="one"))
        listener.pattern_added.reset_mock()
        persist.add_pattern(AutoQueuePattern(pattern="two"))
        listener.pattern_added.assert_called_once_with(AutoQueuePattern(pattern="two"))
        listener.pattern_added.reset_mock()

    def test_listener_pattern_added_duplicate(self):
        listener = TestAutoQueuePersistListener()
        listener.pattern_added = MagicMock()
        persist = AutoQueuePersist()
        persist.add_listener(listener)
        persist.add_pattern(AutoQueuePattern(pattern="one"))
        listener.pattern_added.assert_called_once_with(AutoQueuePattern(pattern="one"))
        listener.pattern_added.reset_mock()
        persist.add_pattern(AutoQueuePattern(pattern="one"))
        listener.pattern_added.assert_not_called()

    def test_listener_pattern_removed(self):
        listener = TestAutoQueuePersistListener()
        listener.pattern_removed = MagicMock()
        persist = AutoQueuePersist()
        persist.add_pattern(AutoQueuePattern(pattern="one"))
        persist.add_pattern(AutoQueuePattern(pattern="two"))
        persist.add_pattern(AutoQueuePattern(pattern="three"))
        persist.add_listener(listener)
        persist.remove_pattern(AutoQueuePattern(pattern="one"))
        listener.pattern_removed.assert_called_once_with(AutoQueuePattern(pattern="one"))
        listener.pattern_removed.reset_mock()
        persist.remove_pattern(AutoQueuePattern(pattern="two"))
        listener.pattern_removed.assert_called_once_with(AutoQueuePattern(pattern="two"))
        listener.pattern_removed.reset_mock()

    def test_listener_pattern_removed_non_existing(self):
        listener = TestAutoQueuePersistListener()
        listener.pattern_removed = MagicMock()
        persist = AutoQueuePersist()
        persist.add_pattern(AutoQueuePattern(pattern="one"))
        persist.add_pattern(AutoQueuePattern(pattern="two"))
        persist.add_pattern(AutoQueuePattern(pattern="three"))
        persist.add_listener(listener)
        persist.remove_pattern(AutoQueuePattern(pattern="four"))
        listener.pattern_removed.assert_not_called()

    def test_from_str(self):
        content = """
        {{
            "patterns": [
                "{}",
                "{}",
                "{}",
                "{}",
                "{}",
                "{}"
            ]
        }}
        """.format(
            AutoQueuePattern(pattern="one").to_str().replace("\\", "\\\\").replace("\"", "\\\""),
            AutoQueuePattern(pattern="two").to_str().replace("\\", "\\\\").replace("\"", "\\\""),
            AutoQueuePattern(pattern="th ree").to_str().replace("\\", "\\\\").replace("\"", "\\\""),
            AutoQueuePattern(pattern="fo.ur").to_str().replace("\\", "\\\\").replace("\"", "\\\""),
            AutoQueuePattern(pattern="fi\"ve").to_str().replace("\\", "\\\\").replace("\"", "\\\""),
            AutoQueuePattern(pattern="si'x").to_str().replace("\\", "\\\\").replace("\"", "\\\"")
        )
        print(content)
        print(AutoQueuePattern(pattern="fi\"ve").to_str())
        persist = AutoQueuePersist.from_str(content)
        golden_patterns = {
            AutoQueuePattern(pattern="one"),
            AutoQueuePattern(pattern="two"),
            AutoQueuePattern(pattern="th ree"),
            AutoQueuePattern(pattern="fo.ur"),
            AutoQueuePattern(pattern="fi\"ve"),
            AutoQueuePattern(pattern="si'x")
        }
        self.assertEqual(golden_patterns, persist.patterns)

    def test_to_str(self):
        persist = AutoQueuePersist()
        persist.add_pattern(AutoQueuePattern(pattern="one"))
        persist.add_pattern(AutoQueuePattern(pattern="two"))
        persist.add_pattern(AutoQueuePattern(pattern="th ree"))
        persist.add_pattern(AutoQueuePattern(pattern="fo.ur"))
        persist.add_pattern(AutoQueuePattern(pattern="fi\"ve"))
        persist.add_pattern(AutoQueuePattern(pattern="si'x"))
        print(persist.to_str())
        dct = json.loads(persist.to_str())
        self.assertTrue("patterns" in dct)
        self.assertEqual(
            [
                AutoQueuePattern(pattern="one").to_str(),
                AutoQueuePattern(pattern="two").to_str(),
                AutoQueuePattern(pattern="th ree").to_str(),
                AutoQueuePattern(pattern="fo.ur").to_str(),
                AutoQueuePattern(pattern="fi\"ve").to_str(),
                AutoQueuePattern(pattern="si'x").to_str()
            ],
            dct["patterns"]
        )

    def test_to_and_from_str(self):
        persist = AutoQueuePersist()
        persist.add_pattern(AutoQueuePattern(pattern="one"))
        persist.add_pattern(AutoQueuePattern(pattern="two"))
        persist.add_pattern(AutoQueuePattern(pattern="th ree"))
        persist.add_pattern(AutoQueuePattern(pattern="fo.ur"))
        persist.add_pattern(AutoQueuePattern(pattern="fi\"ve"))
        persist.add_pattern(AutoQueuePattern(pattern="si'x"))

        persist_actual = AutoQueuePersist.from_str(persist.to_str())
        self.assertEqual(
            persist.patterns,
            persist_actual.patterns
        )

    def test_persist_read_error(self):
        # bad pattern
        content = """
        {
            "patterns": [
                "bad string"
            ]
        }
        """
        with self.assertRaises(PersistError):
            AutoQueuePersist.from_str(content)

        # empty json
        content = ""
        with self.assertRaises(PersistError):
            AutoQueuePersist.from_str(content)

        # missing keys
        content = "{}"
        with self.assertRaises(PersistError):
            AutoQueuePersist.from_str(content)

        # malformed
        content = "{"
        with self.assertRaises(PersistError):
            AutoQueuePersist.from_str(content)


class TestAutoQueue(unittest.TestCase):
    def setUp(self):
        self.logger = logging.getLogger(TestAutoQueue.__name__)
        self._log_handler = logging.StreamHandler(sys.stdout)
        self.logger.addHandler(self._log_handler)
        self.logger.setLevel(logging.DEBUG)
        formatter = logging.Formatter("%(asctime)s - %(levelname)s - %(name)s - %(message)s")
        self._log_handler.setFormatter(formatter)

        self.context = MagicMock()

        self.context.config = Config()
        self.context.config.autoqueue.enabled = True
        self.context.config.autoqueue.patterns_only = True
        self.context.config.autoqueue.auto_extract = True
        self.context.logger = self.logger
        # No scan clock in this harness: sweep cooldown stays inactive
        self.context.status.controller.latest_remote_scan_time = None
        self.context.status.controller.latest_local_scan_time = None
        self.context.status.controller.latest_successful_remote_scan_time = None
        self.context.status.controller.latest_successful_local_scan_time = None
        self.controller = MagicMock()
        self.controller.evaluate_completion = MagicMock(side_effect=lambda c: {n: Verdict.proven() for n in c})
        self.controller.completion_verdict = MagicMock(return_value=Verdict.proven())
        self.controller.get_model_files_and_add_listener = MagicMock()
        self.controller.queue_command = MagicMock()
        self.model_listener = None
        self.initial_model = []
        # Track which files are "stopped" for testing
        self.stopped_files = set()
        # Track which files are "downloaded" for testing
        self.downloaded_files = set()

        def get_model():
            return self.initial_model

        harness = self

        class ModelSyncingListener:
            """
            Wraps AutoQueue's model listener so that listener events fired by
            tests also update the harness model list, mirroring the real
            system where the Model is updated first and listeners notified
            after. The level-triggered sweep reads the model via
            get_model_files(), so the two must stay in sync.
            """
            def __init__(self, inner: IModelListener):
                self.__inner = inner

            def file_added(self, file: ModelFile):
                harness.initial_model = \
                    [f for f in harness.initial_model if f.name != file.name] + [file]
                self.__inner.file_added(file)

            def file_updated(self, old_file: ModelFile, new_file: ModelFile):
                harness.initial_model = \
                    [f for f in harness.initial_model if f.name != new_file.name] + [new_file]
                self.__inner.file_updated(old_file, new_file)

            def file_removed(self, file: ModelFile):
                harness.initial_model = \
                    [f for f in harness.initial_model if f.name != file.name]
                self.__inner.file_removed(file)

        def get_model_and_capture_listener(listener: IModelListener):
            self.model_listener = ModelSyncingListener(listener)
            return get_model()

        def is_file_stopped(filename: str) -> bool:
            return filename in self.stopped_files

        def is_file_downloaded(filename: str) -> bool:
            return filename in self.downloaded_files

        self.controller.get_model_files.side_effect = get_model
        self.controller.get_model_files_and_add_listener.side_effect = get_model_and_capture_listener
        self.controller.is_file_stopped.side_effect = is_file_stopped
        self.controller.is_file_downloaded.side_effect = is_file_downloaded

    def tearDown(self):
        self.logger.removeHandler(self._log_handler)

    def _mark_queued(self, name):
        """Simulate the real state transition after a QUEUE command is
        processed (DEFAULT -> QUEUED), so the level-triggered sweep stops
        seeing the file as a candidate -- as it would in the real system."""
        for i, f in enumerate(self.initial_model):
            if f.name == name:
                nf = ModelFile(name, f.is_dir)
                nf.remote_size = f.remote_size
                nf.local_size = f.local_size
                nf.state = ModelFile.State.QUEUED
                self.initial_model[i] = nf

    def test_matching_new_files_are_queued(self):
        persist = AutoQueuePersist()
        persist.add_pattern(AutoQueuePattern(pattern="File.One"))
        persist.add_pattern(AutoQueuePattern(pattern="File.Two"))
        persist.add_pattern(AutoQueuePattern(pattern="File.Three"))

        auto_queue = AutoQueue(self.context, persist, self.controller)

        file_one = ModelFile("File.One", True)
        file_one.remote_size = 100
        file_two = ModelFile("File.Two", True)
        file_two.remote_size = 200
        file_three = ModelFile("File.Three", True)
        file_three.remote_size = 300

        self.model_listener.file_added(file_one)
        auto_queue.process()
        command = self.controller.queue_command.call_args[0][0]
        self.assertEqual(Controller.Command.Action.QUEUE, command.action)
        self.assertEqual("File.One", command.filename)

        self.model_listener.file_added(file_two)
        auto_queue.process()
        command = self.controller.queue_command.call_args[0][0]
        self.assertEqual(Controller.Command.Action.QUEUE, command.action)
        self.assertEqual("File.Two", command.filename)

        self.model_listener.file_added(file_three)
        auto_queue.process()
        command = self.controller.queue_command.call_args[0][0]
        self.assertEqual(Controller.Command.Action.QUEUE, command.action)
        self.assertEqual("File.Three", command.filename)

        # All at once
        self.model_listener.file_added(file_one)
        self.model_listener.file_added(file_two)
        self.model_listener.file_added(file_three)
        auto_queue.process()
        calls = self.controller.queue_command.call_args_list[-3:]
        commands = [calls[i][0][0] for i in range(3)]
        self.assertEqual(set([Controller.Command.Action.QUEUE]*3), {c.action for c in commands})
        self.assertEqual({"File.One", "File.Two", "File.Three"}, {c.filename for c in commands})

    def test_matching_initial_files_are_queued(self):
        persist = AutoQueuePersist()
        persist.add_pattern(AutoQueuePattern(pattern="File.One"))
        persist.add_pattern(AutoQueuePattern(pattern="File.Two"))
        persist.add_pattern(AutoQueuePattern(pattern="File.Three"))

        file_one = ModelFile("File.One", True)
        file_one.remote_size = 100
        file_two = ModelFile("File.Two", True)
        file_two.remote_size = 200
        file_three = ModelFile("File.Three", True)
        file_three.remote_size = 300
        file_four = ModelFile("File.Four", True)
        file_four.remote_size = 400
        file_five = ModelFile("File.Five", True)
        file_five.remote_size = 500

        self.initial_model = [file_one, file_two, file_three, file_four, file_five]

        auto_queue = AutoQueue(self.context, persist, self.controller)

        auto_queue.process()

        calls = self.controller.queue_command.call_args_list
        self.assertEqual(3, len(calls))
        commands = [calls[i][0][0] for i in range(3)]
        self.assertEqual(set([Controller.Command.Action.QUEUE]*3), {c.action for c in commands})
        self.assertEqual({"File.One", "File.Two", "File.Three"}, {c.filename for c in commands})

    def test_non_matches(self):
        persist = AutoQueuePersist()
        persist.add_pattern(AutoQueuePattern(pattern="One"))
        auto_queue = AutoQueue(self.context, persist, self.controller)
        file_one = ModelFile("Two", True)
        file_one.remote_size = 100
        self.model_listener.file_added(file_one)
        auto_queue.process()
        self.controller.queue_command.assert_not_called()

    def test_matching_is_case_insensitive(self):
        persist = AutoQueuePersist()
        persist.add_pattern(AutoQueuePattern(pattern="FiLe.oNe"))

        auto_queue = AutoQueue(self.context, persist, self.controller)
        file_one = ModelFile("File.One", True)
        file_one.remote_size = 100
        self.model_listener.file_added(file_one)
        auto_queue.process()
        command = self.controller.queue_command.call_args[0][0]
        self.assertEqual(Controller.Command.Action.QUEUE, command.action)
        self.assertEqual("File.One", command.filename)

        persist = AutoQueuePersist()
        persist.add_pattern(AutoQueuePattern(pattern="File.One"))
        auto_queue = AutoQueue(self.context, persist, self.controller)
        file_one = ModelFile("FiLe.oNe", True)
        file_one.remote_size = 100
        self.model_listener.file_added(file_one)
        auto_queue.process()
        command = self.controller.queue_command.call_args[0][0]
        self.assertEqual(Controller.Command.Action.QUEUE, command.action)
        self.assertEqual("FiLe.oNe", command.filename)

    def test_partial_matches(self):
        persist = AutoQueuePersist()
        persist.add_pattern(AutoQueuePattern(pattern="file"))
        auto_queue = AutoQueue(self.context, persist, self.controller)
        file_one = ModelFile("fileone", True)  # at start
        file_one.remote_size = 100
        file_two = ModelFile("twofile", True)  # at end
        file_two.remote_size = 100
        file_three = ModelFile("onefiletwo", True)  # in middle
        file_three.remote_size = 100
        file_four = ModelFile("fionele", True)  # no match
        file_four.remote_size = 100
        self.model_listener.file_added(file_one)
        self.model_listener.file_added(file_two)
        self.model_listener.file_added(file_three)
        self.model_listener.file_added(file_four)
        auto_queue.process()
        self.assertEqual(3, self.controller.queue_command.call_count)
        commands = [call[0][0] for call in self.controller.queue_command.call_args_list]
        commands_dict = {command.filename: command for command in commands}
        self.assertTrue("fileone" in commands_dict)
        self.assertEqual(Controller.Command.Action.QUEUE, commands_dict["fileone"].action)
        self.assertTrue("twofile" in commands_dict)
        self.assertEqual(Controller.Command.Action.QUEUE, commands_dict["twofile"].action)
        self.assertTrue("onefiletwo" in commands_dict)
        self.assertEqual(Controller.Command.Action.QUEUE, commands_dict["onefiletwo"].action)

    def test_wildcard_at_start_matches(self):
        persist = AutoQueuePersist()
        persist.add_pattern(AutoQueuePattern(pattern="*.mkv"))
        auto_queue = AutoQueue(self.context, persist, self.controller)
        file_one = ModelFile("File.One.mkv", True)
        file_one.remote_size = 100
        file_two = ModelFile("File.Two.jpg", True)
        file_two.remote_size = 100
        file_three = ModelFile(".mkvFile.Three", True)
        file_three.remote_size = 100
        file_four = ModelFile("FileFour.mkv", True)
        file_four.remote_size = 100
        file_five = ModelFile("FileFive.mkv.more", True)
        file_five.remote_size = 100
        self.model_listener.file_added(file_one)
        self.model_listener.file_added(file_two)
        self.model_listener.file_added(file_three)
        self.model_listener.file_added(file_four)
        self.model_listener.file_added(file_five)
        auto_queue.process()
        self.assertEqual(2, self.controller.queue_command.call_count)
        commands = [call[0][0] for call in self.controller.queue_command.call_args_list]
        commands_dict = {command.filename: command for command in commands}
        self.assertTrue("File.One.mkv" in commands_dict)
        self.assertEqual(Controller.Command.Action.QUEUE, commands_dict["File.One.mkv"].action)
        self.assertTrue("FileFour.mkv" in commands_dict)
        self.assertEqual(Controller.Command.Action.QUEUE, commands_dict["FileFour.mkv"].action)

    def test_wildcard_at_end_matches(self):
        persist = AutoQueuePersist()
        persist.add_pattern(AutoQueuePattern(pattern="File*"))
        auto_queue = AutoQueue(self.context, persist, self.controller)
        file_one = ModelFile("File.One.mkv", True)
        file_one.remote_size = 100
        file_two = ModelFile("File.Two.jpg", True)
        file_two.remote_size = 100
        file_three = ModelFile(".mkvFile.Three", True)
        file_three.remote_size = 100
        file_four = ModelFile("FileFour.mkv", True)
        file_four.remote_size = 100
        file_five = ModelFile("FileFive.mkv.more", True)
        file_five.remote_size = 100
        self.model_listener.file_added(file_one)
        self.model_listener.file_added(file_two)
        self.model_listener.file_added(file_three)
        self.model_listener.file_added(file_four)
        self.model_listener.file_added(file_five)
        auto_queue.process()
        self.assertEqual(4, self.controller.queue_command.call_count)
        commands = [call[0][0] for call in self.controller.queue_command.call_args_list]
        commands_dict = {command.filename: command for command in commands}
        self.assertTrue("File.One.mkv" in commands_dict)
        self.assertEqual(Controller.Command.Action.QUEUE, commands_dict["File.One.mkv"].action)
        self.assertTrue("File.Two.jpg" in commands_dict)
        self.assertEqual(Controller.Command.Action.QUEUE, commands_dict["File.Two.jpg"].action)
        self.assertTrue("FileFour.mkv" in commands_dict)
        self.assertEqual(Controller.Command.Action.QUEUE, commands_dict["FileFour.mkv"].action)
        self.assertTrue("FileFive.mkv.more" in commands_dict)
        self.assertEqual(Controller.Command.Action.QUEUE, commands_dict["FileFive.mkv.more"].action)

    def test_wildcard_in_middle_matches(self):
        persist = AutoQueuePersist()
        persist.add_pattern(AutoQueuePattern(pattern="*mkv*"))
        auto_queue = AutoQueue(self.context, persist, self.controller)
        file_one = ModelFile("File.One.mkv", True)
        file_one.remote_size = 100
        file_two = ModelFile("File.Two.jpg", True)
        file_two.remote_size = 100
        file_three = ModelFile(".mkvFile.Three", True)
        file_three.remote_size = 100
        file_four = ModelFile("FileFour.mkv", True)
        file_four.remote_size = 100
        file_five = ModelFile("FileFive.mkv.more", True)
        file_five.remote_size = 100
        self.model_listener.file_added(file_one)
        self.model_listener.file_added(file_two)
        self.model_listener.file_added(file_three)
        self.model_listener.file_added(file_four)
        self.model_listener.file_added(file_five)
        auto_queue.process()
        self.assertEqual(4, self.controller.queue_command.call_count)
        commands = [call[0][0] for call in self.controller.queue_command.call_args_list]
        commands_dict = {command.filename: command for command in commands}
        self.assertTrue("File.One.mkv" in commands_dict)
        self.assertEqual(Controller.Command.Action.QUEUE, commands_dict["File.One.mkv"].action)
        self.assertTrue(".mkvFile.Three" in commands_dict)
        self.assertEqual(Controller.Command.Action.QUEUE, commands_dict[".mkvFile.Three"].action)
        self.assertTrue("FileFour.mkv" in commands_dict)
        self.assertEqual(Controller.Command.Action.QUEUE, commands_dict["FileFour.mkv"].action)
        self.assertTrue("FileFive.mkv.more" in commands_dict)
        self.assertEqual(Controller.Command.Action.QUEUE, commands_dict["FileFive.mkv.more"].action)

    def test_wildcard_matches_are_case_insensitive(self):
        persist = AutoQueuePersist()
        persist.add_pattern(AutoQueuePattern(pattern="*.mkv"))
        auto_queue = AutoQueue(self.context, persist, self.controller)
        file_one = ModelFile("File.One.mKV", True)
        file_one.remote_size = 100
        file_two = ModelFile("File.Two.jpg", True)
        file_two.remote_size = 100
        file_three = ModelFile(".mkvFile.Three", True)
        file_three.remote_size = 100
        file_four = ModelFile("FileFour.MKV", True)
        file_four.remote_size = 100
        file_five = ModelFile("FileFive.mkv.more", True)
        file_five.remote_size = 100
        self.model_listener.file_added(file_one)
        self.model_listener.file_added(file_two)
        self.model_listener.file_added(file_three)
        self.model_listener.file_added(file_four)
        self.model_listener.file_added(file_five)
        auto_queue.process()
        self.assertEqual(2, self.controller.queue_command.call_count)
        commands = [call[0][0] for call in self.controller.queue_command.call_args_list]
        commands_dict = {command.filename: command for command in commands}
        self.assertTrue("File.One.mKV" in commands_dict)
        self.assertEqual(Controller.Command.Action.QUEUE, commands_dict["File.One.mKV"].action)
        self.assertTrue("FileFour.MKV" in commands_dict)
        self.assertEqual(Controller.Command.Action.QUEUE, commands_dict["FileFour.MKV"].action)

    def test_matching_local_files_are_not_queued(self):
        persist = AutoQueuePersist()
        persist.add_pattern(AutoQueuePattern(pattern="File.One"))
        auto_queue = AutoQueue(self.context, persist, self.controller)
        file_one = ModelFile("File.One", True)
        file_one.remote_size = None
        file_one.local_size = 100
        self.model_listener.file_added(file_one)
        auto_queue.process()
        self.controller.queue_command.assert_not_called()

    def test_matching_deleted_files_are_not_queued(self):
        persist = AutoQueuePersist()
        persist.add_pattern(AutoQueuePattern(pattern="File.One"))
        auto_queue = AutoQueue(self.context, persist, self.controller)
        file_one = ModelFile("File.One", True)
        file_one.remote_size = 100
        file_one.local_size = None
        file_one.state = ModelFile.State.DELETED
        self.model_listener.file_added(file_one)
        auto_queue.process()
        self.controller.queue_command.assert_not_called()

    def test_matching_downloading_files_are_not_queued(self):
        persist = AutoQueuePersist()
        persist.add_pattern(AutoQueuePattern(pattern="File.One"))
        auto_queue = AutoQueue(self.context, persist, self.controller)
        file_one = ModelFile("File.One", True)
        file_one.remote_size = 100
        file_one.local_size = 0
        file_one.state = ModelFile.State.DOWNLOADING
        self.model_listener.file_added(file_one)
        auto_queue.process()
        self.controller.queue_command.assert_not_called()
        file_one_new = ModelFile("File.One", True)
        file_one_new.remote_size = 100
        file_one_new.local_size = 50
        file_one_new.state = ModelFile.State.DOWNLOADING
        self.model_listener.file_updated(file_one, file_one_new)
        auto_queue.process()
        self.controller.queue_command.assert_not_called()

    def test_matching_queued_files_are_not_queued(self):
        persist = AutoQueuePersist()
        persist.add_pattern(AutoQueuePattern(pattern="File.One"))
        auto_queue = AutoQueue(self.context, persist, self.controller)
        file_one = ModelFile("File.One", True)
        file_one.remote_size = 100
        file_one.state = ModelFile.State.QUEUED
        self.model_listener.file_added(file_one)
        auto_queue.process()
        self.controller.queue_command.assert_not_called()

    def test_matching_downloaded_files_are_not_queued(self):
        # Disable auto-extract
        self.context.config.autoqueue.auto_extract = False

        persist = AutoQueuePersist()
        persist.add_pattern(AutoQueuePattern(pattern="File.One"))
        auto_queue = AutoQueue(self.context, persist, self.controller)
        file_one = ModelFile("File.One", True)
        file_one.remote_size = 100
        file_one.state = ModelFile.State.DOWNLOADED
        self.model_listener.file_added(file_one)
        auto_queue.process()
        self.controller.queue_command.assert_not_called()

    def test_auto_queued_file_not_re_queued_after_stopping(self):
        persist = AutoQueuePersist()
        persist.add_pattern(AutoQueuePattern(pattern="File.One"))
        auto_queue = AutoQueue(self.context, persist, self.controller)
        file_one = ModelFile("File.One", True)
        file_one.remote_size = 100
        self.model_listener.file_added(file_one)
        auto_queue.process()
        self.controller.queue_command.assert_called_once_with(ANY)
        command = self.controller.queue_command.call_args[0][0]
        self.assertEqual(Controller.Command.Action.QUEUE, command.action)
        self.assertEqual("File.One", command.filename)

        # User stops the download: the real STOP command records the name in
        # stopped_file_names (command_processor._handle_stop) -- simulate that
        self.stopped_files.add("File.One")
        file_one_updated = ModelFile("File.One", True)
        file_one_updated.remote_size = 100
        file_one_updated.local_size = 50
        self.model_listener.file_updated(file_one, file_one_updated)
        auto_queue.process()
        self.controller.queue_command.assert_called_once_with(ANY)

    def test_stopped_files_are_not_queued_on_startup(self):
        """
        Test that STOPPED files (partially downloaded files with local_size > 0)
        are NOT auto-queued on startup. These files were explicitly stopped by the
        user and should not be automatically restarted.
        """
        persist = AutoQueuePersist()
        persist.add_pattern(AutoQueuePattern(pattern="File"))

        # File.One is a STOPPED file (partially downloaded)
        file_one = ModelFile("File.One", True)
        file_one.remote_size = 100
        file_one.local_size = 50  # Partially downloaded = STOPPED
        file_one.state = ModelFile.State.DEFAULT

        # File.Two is a new file (not started)
        file_two = ModelFile("File.Two", True)
        file_two.remote_size = 200
        file_two.local_size = None  # Not started = should be queued

        # File.Three is a STOPPED file (partially downloaded)
        file_three = ModelFile("File.Three", True)
        file_three.remote_size = 300
        file_three.local_size = 100  # Partially downloaded = STOPPED
        file_three.state = ModelFile.State.DEFAULT

        self.initial_model = [file_one, file_two, file_three]

        # The real STOP command records names in stopped_file_names; partial
        # local content alone no longer blocks the sweep (postmortem v1.7.0)
        self.stopped_files.update({"File.One", "File.Three"})

        auto_queue = AutoQueue(self.context, persist, self.controller)
        auto_queue.process()

        # Only File.Two should be queued (File.One/Three are user-stopped)
        calls = self.controller.queue_command.call_args_list
        self.assertEqual(1, len(calls))
        command = calls[0][0][0]
        self.assertEqual(Controller.Command.Action.QUEUE, command.action)
        self.assertEqual("File.Two", command.filename)

    def test_stopped_files_are_not_queued_when_patterns_only_disabled(self):
        """
        Test that STOPPED files are NOT auto-queued even when patterns_only is disabled.
        When patterns_only=False, all new remote files should be queued, but not STOPPED files.
        """
        self.context.config.autoqueue.patterns_only = False

        persist = AutoQueuePersist()

        # File.One is a STOPPED file
        file_one = ModelFile("File.One", True)
        file_one.remote_size = 100
        file_one.local_size = 50  # Partially downloaded = STOPPED
        file_one.state = ModelFile.State.DEFAULT

        # File.Two is a new file (not started)
        file_two = ModelFile("File.Two", True)
        file_two.remote_size = 200
        file_two.local_size = None  # Not started

        # File.Three is a new file with local_size = 0 (just started, no data yet)
        file_three = ModelFile("File.Three", True)
        file_three.remote_size = 300
        file_three.local_size = 0  # Just started, no data

        # File.Four is a STOPPED file
        file_four = ModelFile("File.Four", True)
        file_four.remote_size = 400
        file_four.local_size = 200  # Partially downloaded = STOPPED
        file_four.state = ModelFile.State.DEFAULT

        self.initial_model = [file_one, file_two, file_three, file_four]

        # The real STOP command records names in stopped_file_names; partial
        # local content alone no longer blocks the sweep (postmortem v1.7.0)
        self.stopped_files.update({"File.One", "File.Four"})

        auto_queue = AutoQueue(self.context, persist, self.controller)
        auto_queue.process()

        # Only File.Two and File.Three should be queued (File.One/Four are user-stopped)
        calls = self.controller.queue_command.call_args_list
        self.assertEqual(2, len(calls))
        commands = [calls[i][0][0] for i in range(2)]
        self.assertEqual(set([Controller.Command.Action.QUEUE] * 2), {c.action for c in commands})
        self.assertEqual({"File.Two", "File.Three"}, {c.filename for c in commands})

    def test_deleted_files_are_not_queued_on_startup(self):
        """
        Test that DELETED files (locally deleted but still remote) are NOT auto-queued
        on startup. These files were previously downloaded and then deleted by the user,
        so they should remain in DELETED state until manually re-queued.
        """
        persist = AutoQueuePersist()
        persist.add_pattern(AutoQueuePattern(pattern="File"))

        # File.One is a DELETED file (previously downloaded, then deleted locally)
        file_one = ModelFile("File.One", True)
        file_one.remote_size = 100
        file_one.local_size = None  # No local file
        file_one.state = ModelFile.State.DELETED

        # File.Two is a new file (never downloaded)
        file_two = ModelFile("File.Two", True)
        file_two.remote_size = 200
        file_two.local_size = None  # Not started = should be queued

        # File.Three is a DELETED file
        file_three = ModelFile("File.Three", True)
        file_three.remote_size = 300
        file_three.local_size = None  # No local file
        file_three.state = ModelFile.State.DELETED

        self.initial_model = [file_one, file_two, file_three]

        auto_queue = AutoQueue(self.context, persist, self.controller)
        auto_queue.process()

        # Only File.Two should be queued (new file, not DELETED)
        calls = self.controller.queue_command.call_args_list
        self.assertEqual(1, len(calls))
        command = calls[0][0][0]
        self.assertEqual(Controller.Command.Action.QUEUE, command.action)
        self.assertEqual("File.Two", command.filename)

    def test_partial_file_is_queued_after_remote_discovery(self):
        # Postmortem v1.7.0 spec change: a partial local file whose remote copy
        # is bigger IS queued by the sweep once the remote is discovered.
        # User-stopped files are excluded via stopped_file_names, not via the
        # mere presence of local content (which also matches stranded partials).
        persist = AutoQueuePersist()
        persist.add_pattern(AutoQueuePattern(pattern="File.One"))
        auto_queue = AutoQueue(self.context, persist, self.controller)

        # Local discovery only -- no remote copy, nothing to queue
        file_one = ModelFile("File.One", True)
        file_one.local_size = 100
        self.model_listener.file_added(file_one)
        auto_queue.process()
        self.controller.queue_command.assert_not_called()

        # Remote discovery -- partial local (100) < remote (200): queue it
        file_one_new = ModelFile("File.One", True)
        file_one_new.local_size = 100
        file_one_new.remote_size = 200
        self.model_listener.file_updated(file_one, file_one_new)
        auto_queue.process()
        self.controller.queue_command.assert_called_once_with(ANY)
        command = self.controller.queue_command.call_args[0][0]
        self.assertEqual("File.One", command.filename)

    def test_new_matching_pattern_queues_existing_files(self):
        persist = AutoQueuePersist()

        file_one = ModelFile("File.One", True)
        file_one.remote_size = 100
        file_two = ModelFile("File.Two", True)
        file_two.remote_size = 200
        file_three = ModelFile("File.Three", True)
        file_three.remote_size = 300
        file_four = ModelFile("File.Four", True)
        file_four.remote_size = 400
        file_five = ModelFile("File.Five", True)
        file_five.remote_size = 500

        self.initial_model = [file_one, file_two, file_three, file_four, file_five]

        auto_queue = AutoQueue(self.context, persist, self.controller)

        auto_queue.process()
        self.controller.queue_command.assert_not_called()

        persist.add_pattern(AutoQueuePattern(pattern="File.One"))
        auto_queue.process()
        self.controller.queue_command.assert_called_once_with(ANY)
        command = self.controller.queue_command.call_args[0][0]
        self.assertEqual(Controller.Command.Action.QUEUE, command.action)
        self.assertEqual("File.One", command.filename)
        self.controller.queue_command.reset_mock()
        self._mark_queued("File.One")

        persist.add_pattern(AutoQueuePattern(pattern="File.Two"))
        auto_queue.process()
        self.controller.queue_command.assert_called_once_with(ANY)
        command = self.controller.queue_command.call_args[0][0]
        self.assertEqual(Controller.Command.Action.QUEUE, command.action)
        self.assertEqual("File.Two", command.filename)
        self.controller.queue_command.reset_mock()
        self._mark_queued("File.Two")

        persist.add_pattern(AutoQueuePattern(pattern="File.Three"))
        auto_queue.process()
        self.controller.queue_command.assert_called_once_with(ANY)
        command = self.controller.queue_command.call_args[0][0]
        self.assertEqual(Controller.Command.Action.QUEUE, command.action)
        self.assertEqual("File.Three", command.filename)
        self.controller.queue_command.reset_mock()
        self._mark_queued("File.Three")

        auto_queue.process()
        self.controller.queue_command.assert_not_called()

    def test_new_matching_pattern_doesnt_queue_local_file(self):
        persist = AutoQueuePersist()

        file_one = ModelFile("File.One", True)
        file_one.local_size = 100

        self.initial_model = [file_one]

        auto_queue = AutoQueue(self.context, persist, self.controller)

        auto_queue.process()
        self.controller.queue_command.assert_not_called()

        persist.add_pattern(AutoQueuePattern(pattern="File.One"))
        auto_queue.process()
        self.controller.queue_command.assert_not_called()

    def test_removed_pattern_doesnt_queue_new_file(self):
        persist = AutoQueuePersist()
        persist.add_pattern(AutoQueuePattern(pattern="One"))
        persist.add_pattern(AutoQueuePattern(pattern="Two"))
        auto_queue = AutoQueue(self.context, persist, self.controller)

        file_one = ModelFile("File.One", True)
        file_one.remote_size = 100
        self.model_listener.file_added(file_one)
        auto_queue.process()
        command = self.controller.queue_command.call_args[0][0]
        self.assertEqual(Controller.Command.Action.QUEUE, command.action)
        self.assertEqual("File.One", command.filename)
        self.controller.queue_command.reset_mock()
        self._mark_queued("File.One")

        persist.remove_pattern(AutoQueuePattern(pattern="Two"))

        file_two = ModelFile("File.Two", True)
        file_two.remote_size = 100
        self.model_listener.file_added(file_two)
        auto_queue.process()
        self.controller.queue_command.assert_not_called()

    def test_adding_then_removing_pattern_doesnt_queue_existing_file(self):
        persist = AutoQueuePersist()

        file_one = ModelFile("File.One", True)
        file_one.remote_size = 100
        file_two = ModelFile("File.Two", True)
        file_two.remote_size = 200
        file_three = ModelFile("File.Three", True)
        file_three.remote_size = 300
        file_four = ModelFile("File.Four", True)
        file_four.remote_size = 400
        file_five = ModelFile("File.Five", True)
        file_five.remote_size = 500

        self.initial_model = [file_one, file_two, file_three, file_four, file_five]

        auto_queue = AutoQueue(self.context, persist, self.controller)

        auto_queue.process()
        self.controller.queue_command.assert_not_called()

        persist.add_pattern(AutoQueuePattern(pattern="File.One"))
        persist.remove_pattern(AutoQueuePattern(pattern="File.One"))
        auto_queue.process()
        self.controller.queue_command.assert_not_called()

    def test_downloaded_file_with_changed_remote_size_is_queued(self):
        # Disable auto-extract
        self.context.config.autoqueue.auto_extract = False

        persist = AutoQueuePersist()
        persist.add_pattern(AutoQueuePattern(pattern="File.One"))
        auto_queue = AutoQueue(self.context, persist, self.controller)
        file_one = ModelFile("File.One", True)
        file_one.remote_size = 100
        file_one.local_size = 100
        file_one.state = ModelFile.State.DOWNLOADED
        self.model_listener.file_added(file_one)
        auto_queue.process()
        self.controller.queue_command.assert_not_called()

        file_one_updated = ModelFile("File.One", True)
        file_one_updated.remote_size = 200
        file_one_updated.local_size = 100
        file_one_updated.state = ModelFile.State.DEFAULT
        self.model_listener.file_updated(file_one, file_one_updated)
        auto_queue.process()
        self.controller.queue_command.assert_called_once_with(ANY)
        command = self.controller.queue_command.call_args[0][0]
        self.assertEqual(Controller.Command.Action.QUEUE, command.action)
        self.assertEqual("File.One", command.filename)

    def test_no_files_are_queued_when_disabled(self):
        self.context.config.autoqueue.enabled = False

        persist = AutoQueuePersist()
        persist.add_pattern(AutoQueuePattern(pattern="File.One"))
        persist.add_pattern(AutoQueuePattern(pattern="File.Two"))
        persist.add_pattern(AutoQueuePattern(pattern="File.Three"))

        file_one = ModelFile("File.One", True)
        file_one.remote_size = 100
        file_two = ModelFile("File.Two", True)
        file_two.remote_size = 200
        file_three = ModelFile("File.Three", True)
        file_three.remote_size = 300
        file_four = ModelFile("File.Four", True)
        file_four.remote_size = 400
        file_five = ModelFile("File.Five", True)
        file_five.remote_size = 500

        self.initial_model = [file_one, file_two, file_three, file_four, file_five]

        # First with patterns_only ON
        self.context.config.autoqueue.patterns_only = True
        auto_queue = AutoQueue(self.context, persist, self.controller)
        auto_queue.process()
        self.controller.queue_command.assert_not_called()

        # Second with patterns_only OFF
        self.context.config.autoqueue.patterns_only = False
        auto_queue = AutoQueue(self.context, persist, self.controller)
        auto_queue.process()
        self.controller.queue_command.assert_not_called()

    def test_all_files_are_queued_when_patterns_only_disabled(self):
        self.context.config.autoqueue.patterns_only = False

        persist = AutoQueuePersist()
        persist.add_pattern(AutoQueuePattern(pattern="File.One"))
        persist.add_pattern(AutoQueuePattern(pattern="File.Two"))
        persist.add_pattern(AutoQueuePattern(pattern="File.Three"))

        file_one = ModelFile("File.One", True)
        file_one.remote_size = 100
        file_two = ModelFile("File.Two", True)
        file_two.remote_size = 200
        file_three = ModelFile("File.Three", True)
        file_three.remote_size = 300
        file_four = ModelFile("File.Four", True)
        file_four.remote_size = 400
        file_five = ModelFile("File.Five", True)
        file_five.remote_size = 500

        self.initial_model = [file_one, file_two, file_three, file_four, file_five]

        auto_queue = AutoQueue(self.context, persist, self.controller)
        auto_queue.process()
        calls = self.controller.queue_command.call_args_list
        self.assertEqual(5, len(calls))
        commands = [calls[i][0][0] for i in range(5)]
        self.assertEqual(set([Controller.Command.Action.QUEUE]*5), {c.action for c in commands})
        self.assertEqual({"File.One", "File.Two", "File.Three", "File.Four", "File.Five"},
                         {c.filename for c in commands})

    def test_all_files_are_queued_when_patterns_only_disabled_and_no_patterns_exist(self):
        self.context.config.autoqueue.patterns_only = False

        persist = AutoQueuePersist()

        file_one = ModelFile("File.One", True)
        file_one.remote_size = 100
        file_two = ModelFile("File.Two", True)
        file_two.remote_size = 200
        file_three = ModelFile("File.Three", True)
        file_three.remote_size = 300
        file_four = ModelFile("File.Four", True)
        file_four.remote_size = 400
        file_five = ModelFile("File.Five", True)
        file_five.remote_size = 500

        self.initial_model = [file_one, file_two, file_three, file_four, file_five]

        auto_queue = AutoQueue(self.context, persist, self.controller)
        auto_queue.process()
        calls = self.controller.queue_command.call_args_list
        self.assertEqual(5, len(calls))
        commands = [calls[i][0][0] for i in range(5)]
        self.assertEqual(set([Controller.Command.Action.QUEUE]*5), {c.action for c in commands})
        self.assertEqual({"File.One", "File.Two", "File.Three", "File.Four", "File.Five"},
                         {c.filename for c in commands})

    def test_matching_new_files_are_extracted(self):
        persist = AutoQueuePersist()
        persist.add_pattern(AutoQueuePattern(pattern="File.One"))
        persist.add_pattern(AutoQueuePattern(pattern="File.Two"))
        persist.add_pattern(AutoQueuePattern(pattern="File.Three"))

        auto_queue = AutoQueue(self.context, persist, self.controller)

        file_one = ModelFile("File.One", True)
        file_one.state = ModelFile.State.DOWNLOADED
        file_one.local_size = 100
        file_one.is_extractable = True
        file_two = ModelFile("File.Two", True)
        file_two.state = ModelFile.State.DOWNLOADED
        file_two.local_size = 200
        file_two.is_extractable = True
        file_three = ModelFile("File.Three", True)
        file_three.state = ModelFile.State.DOWNLOADED
        file_three.local_size = 300
        file_three.is_extractable = True

        self.model_listener.file_added(file_one)
        auto_queue.process()
        command = self.controller.queue_command.call_args[0][0]
        self.assertEqual(Controller.Command.Action.EXTRACT, command.action)
        self.assertEqual("File.One", command.filename)

        self.model_listener.file_added(file_two)
        auto_queue.process()
        command = self.controller.queue_command.call_args[0][0]
        self.assertEqual(Controller.Command.Action.EXTRACT, command.action)
        self.assertEqual("File.Two", command.filename)

        self.model_listener.file_added(file_three)
        auto_queue.process()
        command = self.controller.queue_command.call_args[0][0]
        self.assertEqual(Controller.Command.Action.EXTRACT, command.action)
        self.assertEqual("File.Three", command.filename)

        # All at once
        self.model_listener.file_added(file_one)
        self.model_listener.file_added(file_two)
        self.model_listener.file_added(file_three)
        auto_queue.process()
        calls = self.controller.queue_command.call_args_list[-3:]
        commands = [calls[i][0][0] for i in range(3)]
        self.assertEqual(set([Controller.Command.Action.EXTRACT]*3), {c.action for c in commands})
        self.assertEqual({"File.One", "File.Two", "File.Three"}, {c.filename for c in commands})

    def test_matching_initial_files_are_extracted(self):
        persist = AutoQueuePersist()
        persist.add_pattern(AutoQueuePattern(pattern="File.One"))
        persist.add_pattern(AutoQueuePattern(pattern="File.Two"))
        persist.add_pattern(AutoQueuePattern(pattern="File.Three"))

        file_one = ModelFile("File.One", True)
        file_one.state = ModelFile.State.DOWNLOADED
        file_one.local_size = 100
        file_one.is_extractable = True
        file_two = ModelFile("File.Two", True)
        file_two.state = ModelFile.State.DOWNLOADED
        file_two.local_size = 200
        file_two.is_extractable = True
        file_three = ModelFile("File.Three", True)
        file_three.state = ModelFile.State.DOWNLOADED
        file_three.local_size = 300
        file_three.is_extractable = True
        file_four = ModelFile("File.Four", True)
        file_four.state = ModelFile.State.DOWNLOADED
        file_four.local_size = 400
        file_four.is_extractable = True
        file_five = ModelFile("File.Five", True)
        file_five.state = ModelFile.State.DOWNLOADED
        file_five.local_size = 500
        file_five.is_extractable = True

        self.initial_model = [file_one, file_two, file_three, file_four, file_five]

        auto_queue = AutoQueue(self.context, persist, self.controller)

        auto_queue.process()

        calls = self.controller.queue_command.call_args_list
        self.assertEqual(3, len(calls))
        commands = [calls[i][0][0] for i in range(3)]
        self.assertEqual(set([Controller.Command.Action.EXTRACT]*3), {c.action for c in commands})
        self.assertEqual({"File.One", "File.Two", "File.Three"}, {c.filename for c in commands})

    def test_new_matching_pattern_extracts_existing_files(self):
        persist = AutoQueuePersist()

        file_one = ModelFile("File.One", True)
        file_one.local_size = 100
        file_one.state = ModelFile.State.DOWNLOADED
        file_one.is_extractable = True
        file_two = ModelFile("File.Two", True)
        file_two.local_size = 200
        file_two.state = ModelFile.State.DOWNLOADED
        file_two.is_extractable = True
        file_three = ModelFile("File.Three", True)
        file_three.local_size = 300
        file_three.state = ModelFile.State.DOWNLOADED
        file_three.is_extractable = True
        file_four = ModelFile("File.Four", True)
        file_four.local_size = 400
        file_four.state = ModelFile.State.DOWNLOADED
        file_four.is_extractable = True
        file_five = ModelFile("File.Five", True)
        file_five.local_size = 500
        file_five.state = ModelFile.State.DOWNLOADED
        file_five.is_extractable = True

        self.initial_model = [file_one, file_two, file_three, file_four, file_five]

        auto_queue = AutoQueue(self.context, persist, self.controller)

        auto_queue.process()
        self.controller.queue_command.assert_not_called()

        persist.add_pattern(AutoQueuePattern(pattern="File.One"))
        auto_queue.process()
        self.controller.queue_command.assert_called_once_with(ANY)
        command = self.controller.queue_command.call_args[0][0]
        self.assertEqual(Controller.Command.Action.EXTRACT, command.action)
        self.assertEqual("File.One", command.filename)
        self.controller.queue_command.reset_mock()

        persist.add_pattern(AutoQueuePattern(pattern="File.Two"))
        auto_queue.process()
        self.controller.queue_command.assert_called_once_with(ANY)
        command = self.controller.queue_command.call_args[0][0]
        self.assertEqual(Controller.Command.Action.EXTRACT, command.action)
        self.assertEqual("File.Two", command.filename)
        self.controller.queue_command.reset_mock()

        persist.add_pattern(AutoQueuePattern(pattern="File.Three"))
        auto_queue.process()
        self.controller.queue_command.assert_called_once_with(ANY)
        command = self.controller.queue_command.call_args[0][0]
        self.assertEqual(Controller.Command.Action.EXTRACT, command.action)
        self.assertEqual("File.Three", command.filename)
        self.controller.queue_command.reset_mock()

        auto_queue.process()
        self.controller.queue_command.assert_not_called()

    def test_non_extractable_files_are_not_extracted(self):
        persist = AutoQueuePersist()

        file_one = ModelFile("File.One", True)
        file_one.local_size = 100
        file_one.state = ModelFile.State.DOWNLOADED
        file_one.is_extractable = True
        file_two = ModelFile("File.Two", True)
        file_two.local_size = 200
        file_two.state = ModelFile.State.DOWNLOADED
        file_two.is_extractable = False

        self.initial_model = [file_one, file_two]

        auto_queue = AutoQueue(self.context, persist, self.controller)

        auto_queue.process()
        self.controller.queue_command.assert_not_called()

        persist.add_pattern(AutoQueuePattern(pattern="File.One"))
        auto_queue.process()
        self.controller.queue_command.assert_called_once_with(ANY)
        command = self.controller.queue_command.call_args[0][0]
        self.assertEqual(Controller.Command.Action.EXTRACT, command.action)
        self.assertEqual("File.One", command.filename)
        self.controller.queue_command.reset_mock()

        persist.add_pattern(AutoQueuePattern(pattern="File.Two"))
        auto_queue.process()
        self.controller.queue_command.assert_not_called()

    def test_no_files_are_extracted_when_disabled(self):
        self.context.config.autoqueue.enabled = False

        persist = AutoQueuePersist()
        persist.add_pattern(AutoQueuePattern(pattern="File.One"))
        persist.add_pattern(AutoQueuePattern(pattern="File.Two"))
        persist.add_pattern(AutoQueuePattern(pattern="File.Three"))

        file_one = ModelFile("File.One", True)
        file_one.local_size = 100
        file_one.state = ModelFile.State.DOWNLOADED
        file_two = ModelFile("File.Two", True)
        file_two.local_size = 200
        file_two.state = ModelFile.State.DOWNLOADED
        file_three = ModelFile("File.Three", True)
        file_three.local_size = 300
        file_three.state = ModelFile.State.DOWNLOADED
        file_four = ModelFile("File.Four", True)
        file_four.local_size = 400
        file_four.state = ModelFile.State.DOWNLOADED
        file_five = ModelFile("File.Five", True)
        file_five.local_size = 500
        file_five.state = ModelFile.State.DOWNLOADED

        self.initial_model = [file_one, file_two, file_three, file_four, file_five]

        # First with patterns_only ON
        self.context.config.autoqueue.patterns_only = True
        auto_queue = AutoQueue(self.context, persist, self.controller)
        auto_queue.process()
        self.controller.queue_command.assert_not_called()

        # Second with patterns_only OFF
        self.context.config.autoqueue.patterns_only = False
        auto_queue = AutoQueue(self.context, persist, self.controller)
        auto_queue.process()
        self.controller.queue_command.assert_not_called()

    def test_no_files_are_extracted_when_auto_extract_disabled(self):
        self.context.config.autoqueue.enabled = True
        self.context.config.autoqueue.auto_extract = False

        persist = AutoQueuePersist()
        persist.add_pattern(AutoQueuePattern(pattern="File.One"))
        persist.add_pattern(AutoQueuePattern(pattern="File.Two"))
        persist.add_pattern(AutoQueuePattern(pattern="File.Three"))

        file_one = ModelFile("File.One", True)
        file_one.local_size = 100
        file_one.state = ModelFile.State.DOWNLOADED
        file_two = ModelFile("File.Two", True)
        file_two.local_size = 200
        file_two.state = ModelFile.State.DOWNLOADED
        file_three = ModelFile("File.Three", True)
        file_three.local_size = 300
        file_three.state = ModelFile.State.DOWNLOADED
        file_four = ModelFile("File.Four", True)
        file_four.local_size = 400
        file_four.state = ModelFile.State.DOWNLOADED
        file_five = ModelFile("File.Five", True)
        file_five.local_size = 500
        file_five.state = ModelFile.State.DOWNLOADED

        self.initial_model = [file_one, file_two, file_three, file_four, file_five]

        # First with patterns_only ON
        self.context.config.autoqueue.patterns_only = True
        auto_queue = AutoQueue(self.context, persist, self.controller)
        auto_queue.process()
        self.controller.queue_command.assert_not_called()

        # Second with patterns_only OFF
        self.context.config.autoqueue.patterns_only = False
        auto_queue = AutoQueue(self.context, persist, self.controller)
        auto_queue.process()
        self.controller.queue_command.assert_not_called()

    def test_all_files_are_extracted_when_patterns_only_disabled(self):
        self.context.config.autoqueue.patterns_only = False

        persist = AutoQueuePersist()
        persist.add_pattern(AutoQueuePattern(pattern="File.One"))
        persist.add_pattern(AutoQueuePattern(pattern="File.Two"))
        persist.add_pattern(AutoQueuePattern(pattern="File.Three"))

        file_one = ModelFile("File.One", True)
        file_one.local_size = 100
        file_one.state = ModelFile.State.DOWNLOADED
        file_one.is_extractable = True
        file_two = ModelFile("File.Two", True)
        file_two.local_size = 200
        file_two.state = ModelFile.State.DOWNLOADED
        file_two.is_extractable = True
        file_three = ModelFile("File.Three", True)
        file_three.local_size = 300
        file_three.state = ModelFile.State.DOWNLOADED
        file_three.is_extractable = True
        file_four = ModelFile("File.Four", True)
        file_four.local_size = 400
        file_four.state = ModelFile.State.DOWNLOADED
        file_four.is_extractable = True
        file_five = ModelFile("File.Five", True)
        file_five.local_size = 500
        file_five.state = ModelFile.State.DOWNLOADED
        file_five.is_extractable = True

        self.initial_model = [file_one, file_two, file_three, file_four, file_five]

        auto_queue = AutoQueue(self.context, persist, self.controller)
        auto_queue.process()
        calls = self.controller.queue_command.call_args_list
        self.assertEqual(5, len(calls))
        commands = [calls[i][0][0] for i in range(5)]
        self.assertEqual(set([Controller.Command.Action.EXTRACT]*5), {c.action for c in commands})
        self.assertEqual({"File.One", "File.Two", "File.Three", "File.Four", "File.Five"},
                         {c.filename for c in commands})

    def test_all_files_are_extracted_when_patterns_only_disabled_and_no_patterns_exist(self):
        self.context.config.autoqueue.patterns_only = False

        persist = AutoQueuePersist()

        file_one = ModelFile("File.One", True)
        file_one.local_size = 100
        file_one.state = ModelFile.State.DOWNLOADED
        file_one.is_extractable = True
        file_two = ModelFile("File.Two", True)
        file_two.local_size = 200
        file_two.state = ModelFile.State.DOWNLOADED
        file_two.is_extractable = True
        file_three = ModelFile("File.Three", True)
        file_three.local_size = 300
        file_three.state = ModelFile.State.DOWNLOADED
        file_three.is_extractable = True
        file_four = ModelFile("File.Four", True)
        file_four.local_size = 400
        file_four.state = ModelFile.State.DOWNLOADED
        file_four.is_extractable = True
        file_five = ModelFile("File.Five", True)
        file_five.local_size = 500
        file_five.state = ModelFile.State.DOWNLOADED
        file_five.is_extractable = True

        self.initial_model = [file_one, file_two, file_three, file_four, file_five]

        auto_queue = AutoQueue(self.context, persist, self.controller)
        auto_queue.process()
        calls = self.controller.queue_command.call_args_list
        self.assertEqual(5, len(calls))
        commands = [calls[i][0][0] for i in range(5)]
        self.assertEqual(set([Controller.Command.Action.EXTRACT]*5), {c.action for c in commands})
        self.assertEqual({"File.One", "File.Two", "File.Three", "File.Four", "File.Five"},
                         {c.filename for c in commands})

    def test_file_is_extracted_after_finishing_download(self):
        persist = AutoQueuePersist()
        persist.add_pattern(AutoQueuePattern(pattern="File.One"))
        auto_queue = AutoQueue(self.context, persist, self.controller)

        # File exists remotely and is auto-queued
        file_one = ModelFile("File.One", True)
        file_one.remote_size = 100
        file_one.is_extractable = True
        self.model_listener.file_added(file_one)
        auto_queue.process()
        self.controller.queue_command.assert_called_once_with(ANY)
        command = self.controller.queue_command.call_args[0][0]
        self.assertEqual(Controller.Command.Action.QUEUE, command.action)
        self.assertEqual("File.One", command.filename)
        self.controller.queue_command.reset_mock()

        # File starts downloading
        file_one_new = ModelFile("File.One", True)
        file_one_new.remote_size = 100
        file_one_new.local_size = 50
        file_one_new.state = ModelFile.State.DOWNLOADING
        file_one_new.is_extractable = True
        self.model_listener.file_updated(file_one, file_one_new)
        auto_queue.process()
        self.controller.queue_command.assert_not_called()

        # File finishes downloading
        file_one = file_one_new
        file_one_new = ModelFile("File.One", True)
        file_one_new.remote_size = 100
        file_one_new.local_size = 100
        file_one_new.state = ModelFile.State.DOWNLOADED
        file_one_new.is_extractable = True
        self.model_listener.file_updated(file_one, file_one_new)
        auto_queue.process()
        self.controller.queue_command.assert_called_once_with(ANY)
        command = self.controller.queue_command.call_args[0][0]
        self.assertEqual(Controller.Command.Action.EXTRACT, command.action)
        self.assertEqual("File.One", command.filename)

    def test_downloaded_file_is_NOT_re_extracted_after_modified(self):
        persist = AutoQueuePersist()
        persist.add_pattern(AutoQueuePattern(pattern="File.One"))
        auto_queue = AutoQueue(self.context, persist, self.controller)

        # File is auto-extracted
        file_one = ModelFile("File.One", True)
        file_one.local_size = 100
        file_one.state = ModelFile.State.DOWNLOADED
        file_one.is_extractable = True
        self.model_listener.file_added(file_one)
        auto_queue.process()
        self.controller.queue_command.assert_called_once_with(ANY)
        command = self.controller.queue_command.call_args[0][0]
        self.assertEqual(Controller.Command.Action.EXTRACT, command.action)
        self.assertEqual("File.One", command.filename)
        self.controller.queue_command.reset_mock()

        # File is modified
        file_one_new = ModelFile("File.One", True)
        file_one_new.local_size = 101
        file_one_new.state = ModelFile.State.DOWNLOADED
        file_one_new.is_extractable = True
        self.model_listener.file_updated(file_one, file_one_new)
        auto_queue.process()
        self.controller.queue_command.assert_not_called()

    def test_downloaded_file_is_NOT_re_extracted_after_failed_extraction(self):
        persist = AutoQueuePersist()
        persist.add_pattern(AutoQueuePattern(pattern="File.One"))
        auto_queue = AutoQueue(self.context, persist, self.controller)

        # File is auto-extracted
        file_one = ModelFile("File.One", True)
        file_one.local_size = 100
        file_one.state = ModelFile.State.DOWNLOADED
        file_one.is_extractable = True
        self.model_listener.file_added(file_one)
        auto_queue.process()
        self.controller.queue_command.assert_called_once_with(ANY)
        command = self.controller.queue_command.call_args[0][0]
        self.assertEqual(Controller.Command.Action.EXTRACT, command.action)
        self.assertEqual("File.One", command.filename)
        self.controller.queue_command.reset_mock()

        # File is extracting
        file_one_new = ModelFile("File.One", True)
        file_one_new.local_size = 101
        file_one_new.state = ModelFile.State.EXTRACTING
        file_one_new.is_extractable = True
        self.model_listener.file_updated(file_one, file_one_new)
        auto_queue.process()
        self.controller.queue_command.assert_not_called()

        # Extraction fails and file goes back to DOWNLOADED
        file_one_newer = ModelFile("File.One", True)
        file_one_newer.local_size = 101
        file_one_newer.state = ModelFile.State.DOWNLOADED
        file_one_newer.is_extractable = True
        self.model_listener.file_updated(file_one_new, file_one_newer)
        auto_queue.process()
        self.controller.queue_command.assert_not_called()

    # --- a refused automatic extraction is retried -----------------------------

    def _extract_commands(self):
        """The EXTRACT commands queued so far, in order."""
        return [c[0][0] for c in self.controller.queue_command.call_args_list
                if c[0][0].action == Controller.Command.Action.EXTRACT]

    @staticmethod
    def _refuse(command, code):
        for callback in command.callbacks:
            callback.on_failure("refused", code)

    @staticmethod
    def _accept(command):
        for callback in command.callbacks:
            callback.on_success()

    def _zero_extract_retry_wait(self):
        patcher = patch.object(AutoQueue, "EXTRACT_RETRY_INTERVAL_SECONDS", 0, create=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _retry_clock(self, start):
        """Patch the clock AutoQueue reads; returns the mock whose monotonic value the test drives."""
        for name, value in (("EXTRACT_RETRY_INTERVAL_SECONDS", 5), ("EXTRACT_RETRY_MAX_INTERVAL_SECONDS", 300)):
            patcher = patch.object(AutoQueue, name, value, create=True)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = patch("controller.auto_queue.time", create=True)
        mock_time = patcher.start()
        self.addCleanup(patcher.stop)
        mock_time.monotonic.return_value = start
        return mock_time

    @staticmethod
    def _extract_refused_file(name="File.One", state=ModelFile.State.DOWNLOADED):
        f = ModelFile(name, True)
        f.state = state
        f.local_size = 100
        f.is_extractable = True
        return f

    def _extract_refused_start(self, name="File.One", patterns_only=True):
        """AutoQueue with a pattern for File.One; the item is added DOWNLOADED and processed once."""
        self.context.config.autoqueue.patterns_only = patterns_only
        persist = AutoQueuePersist()
        persist.add_pattern(AutoQueuePattern(pattern="File.One"))
        auto_queue = AutoQueue(self.context, persist, self.controller)
        self.model_listener.file_added(self._extract_refused_file(name))
        auto_queue.process()
        return persist, auto_queue

    def _capture_auto_queue_log(self):
        records = []

        class _Collect(logging.Handler):
            def emit(self, record):
                records.append(record)

        handler = _Collect(level=logging.DEBUG)
        aq_logger = self.logger.getChild("AutoQueue")
        aq_logger.addHandler(handler)
        self.addCleanup(aq_logger.removeHandler, handler)
        return records

    def test_extract_refused_first_command_carries_callback(self):
        """A refused automatic extraction was sent once and never again, because
        the command carried no callback that could report the refusal."""
        self._zero_extract_retry_wait()
        self._extract_refused_start()
        commands = self._extract_commands()
        self.assertEqual(1, len(commands))
        self.assertEqual("File.One", commands[0].filename)
        self.assertEqual(1, len(commands[0].callbacks))

    def test_extract_refused_409_is_retried(self):
        self._zero_extract_retry_wait()
        _, auto_queue = self._extract_refused_start()
        self._refuse(self._extract_commands()[-1], 409)
        auto_queue.process()
        commands = self._extract_commands()
        self.assertEqual(2, len(commands))
        self.assertEqual("File.One", commands[1].filename)

    def test_extract_refused_503_is_retried(self):
        self._zero_extract_retry_wait()
        _, auto_queue = self._extract_refused_start()
        self._refuse(self._extract_commands()[-1], 503)
        auto_queue.process()
        commands = self._extract_commands()
        self.assertEqual(2, len(commands))
        self.assertEqual("File.One", commands[1].filename)

    def test_extract_refused_repeatedly_is_never_given_up(self):
        self._zero_extract_retry_wait()
        _, auto_queue = self._extract_refused_start()
        for _ in range(3):
            self._refuse(self._extract_commands()[-1], 409)
            auto_queue.process()
        self.assertEqual(4, len(self._extract_commands()))

    def test_extract_refused_only_repeats_are_quiet(self):
        self._zero_extract_retry_wait()
        _, auto_queue = self._extract_refused_start()
        for _ in range(2):
            self._refuse(self._extract_commands()[-1], 409)
            auto_queue.process()
        commands = self._extract_commands()
        self.assertEqual(3, len(commands))
        self.assertFalse(getattr(commands[0], "quiet", False))
        for command in commands[1:]:
            self.assertTrue(getattr(command, "quiet", False))

    def test_extract_refused_retry_accepted_stops_retries(self):
        self._zero_extract_retry_wait()
        _, auto_queue = self._extract_refused_start()
        self._refuse(self._extract_commands()[-1], 409)
        auto_queue.process()
        self.assertEqual(2, len(self._extract_commands()))
        self._accept(self._extract_commands()[-1])
        auto_queue.process()
        auto_queue.process()
        self.assertEqual(2, len(self._extract_commands()))

    def _assert_extract_refused_code_not_retried(self, code):
        self._zero_extract_retry_wait()
        _, auto_queue = self._extract_refused_start()
        self._refuse(self._extract_commands()[-1], code)
        auto_queue.process()
        auto_queue.process()
        self.assertEqual(1, len(self._extract_commands()))

    def test_extract_refused_404_is_not_retried(self):
        self._assert_extract_refused_code_not_retried(404)

    def test_extract_refused_400_is_not_retried(self):
        self._assert_extract_refused_code_not_retried(400)

    def test_extract_refused_500_is_not_retried(self):
        self._assert_extract_refused_code_not_retried(500)

    def test_extract_refused_never_sent_again_after_acceptance(self):
        self._zero_extract_retry_wait()
        _, auto_queue = self._extract_refused_start()
        self._accept(self._extract_commands()[-1])
        auto_queue.process()
        self.assertEqual(1, len(self._extract_commands()))

    def test_extract_refused_then_extracting_then_failed_is_not_retried(self):
        self._zero_extract_retry_wait()
        _, auto_queue = self._extract_refused_start()
        self._refuse(self._extract_commands()[-1], 409)
        downloaded = self.initial_model[-1]
        extracting = self._extract_refused_file(state=ModelFile.State.EXTRACTING)
        self.model_listener.file_updated(downloaded, extracting)
        auto_queue.process()
        self.assertEqual(1, len(self._extract_commands()))
        failed = self._extract_refused_file()
        self.model_listener.file_updated(extracting, failed)
        auto_queue.process()
        auto_queue.process()
        self.assertEqual(1, len(self._extract_commands()))

    def test_extract_refused_removed_item_is_forgotten(self):
        self._zero_extract_retry_wait()
        _, auto_queue = self._extract_refused_start()
        self._refuse(self._extract_commands()[-1], 409)
        self.model_listener.file_removed(self.initial_model[-1])
        auto_queue.process()
        self.assertEqual(1, len(self._extract_commands()))
        self.model_listener.file_added(self._extract_refused_file())
        auto_queue.process()
        auto_queue.process()
        commands = self._extract_commands()
        self.assertEqual(2, len(commands))
        self.assertFalse(getattr(commands[1], "quiet", False))

    def test_extract_refused_pattern_removed_is_not_retried(self):
        self._zero_extract_retry_wait()
        persist, auto_queue = self._extract_refused_start()
        self._refuse(self._extract_commands()[-1], 409)
        persist.remove_pattern(AutoQueuePattern(pattern="File.One"))
        auto_queue.process()
        auto_queue.process()
        self.assertEqual(1, len(self._extract_commands()))

    def test_extract_refused_retry_waits_the_interval(self):
        clock = self._retry_clock(100)
        _, auto_queue = self._extract_refused_start()
        self._refuse(self._extract_commands()[-1], 409)
        clock.monotonic.return_value = 101
        auto_queue.process()
        self.assertEqual(1, len(self._extract_commands()))
        clock.monotonic.return_value = 105
        auto_queue.process()
        self.assertEqual(2, len(self._extract_commands()))

    def test_extract_refused_wait_grows(self):
        clock = self._retry_clock(100)
        _, auto_queue = self._extract_refused_start()
        self._refuse(self._extract_commands()[-1], 409)
        clock.monotonic.return_value = 105
        auto_queue.process()
        self.assertEqual(2, len(self._extract_commands()))
        self._refuse(self._extract_commands()[-1], 409)
        clock.monotonic.return_value = 110
        auto_queue.process()
        self.assertEqual(2, len(self._extract_commands()))
        clock.monotonic.return_value = 115
        auto_queue.process()
        self.assertEqual(3, len(self._extract_commands()))
        self._refuse(self._extract_commands()[-1], 409)
        clock.monotonic.return_value = 134
        auto_queue.process()
        self.assertEqual(3, len(self._extract_commands()))
        clock.monotonic.return_value = 135
        auto_queue.process()
        self.assertEqual(4, len(self._extract_commands()))

    def test_extract_refused_wait_is_capped(self):
        clock = self._retry_clock(0)
        _, auto_queue = self._extract_refused_start()
        now = 0
        for sent in range(2, 11):
            self._refuse(self._extract_commands()[-1], 409)
            now += 1000
            clock.monotonic.return_value = now
            auto_queue.process()
            self.assertEqual(sent, len(self._extract_commands()))
        # Tenth consecutive refusal: the wait is the cap, 300 s
        self._refuse(self._extract_commands()[-1], 409)
        clock.monotonic.return_value = now + 299
        auto_queue.process()
        self.assertEqual(10, len(self._extract_commands()))
        clock.monotonic.return_value = now + 300
        auto_queue.process()
        self.assertEqual(11, len(self._extract_commands()))

    def test_extract_refused_acceptance_resets_the_wait(self):
        clock = self._retry_clock(100)
        _, auto_queue = self._extract_refused_start()
        self._refuse(self._extract_commands()[-1], 409)
        clock.monotonic.return_value = 105
        auto_queue.process()
        self.assertEqual(2, len(self._extract_commands()))
        self._accept(self._extract_commands()[-1])
        # The item is sent again later through the normal path and refused once
        self.model_listener.file_removed(self.initial_model[-1])
        clock.monotonic.return_value = 200
        auto_queue.process()
        self.model_listener.file_added(self._extract_refused_file())
        auto_queue.process()
        self.assertEqual(3, len(self._extract_commands()))
        self._refuse(self._extract_commands()[-1], 409)
        clock.monotonic.return_value = 204
        auto_queue.process()
        self.assertEqual(3, len(self._extract_commands()))
        clock.monotonic.return_value = 205
        auto_queue.process()
        self.assertEqual(4, len(self._extract_commands()))

    def test_extract_refused_logs_once_at_start_and_once_on_acceptance(self):
        self._zero_extract_retry_wait()
        records = self._capture_auto_queue_log()
        _, auto_queue = self._extract_refused_start()
        del records[:]

        def loud():
            return [r for r in records if r.levelno >= logging.INFO]

        self._refuse(self._extract_commands()[-1], 409)
        self.assertEqual(1, len(loud()))
        self.assertEqual(logging.INFO, loud()[0].levelno)
        self.assertIn("File.One", loud()[0].getMessage())
        self.assertIn("will be retried", loud()[0].getMessage())

        for _ in range(3):
            auto_queue.process()
            self._refuse(self._extract_commands()[-1], 409)
        self.assertEqual(4, len(self._extract_commands()))
        self.assertEqual(1, len(loud()))

        auto_queue.process()
        self._accept(self._extract_commands()[-1])
        self.assertEqual(2, len(loud()))
        self.assertEqual(logging.INFO, loud()[1].levelno)
        self.assertIn("File.One", loud()[1].getMessage())
        self.assertIn("accepted", loud()[1].getMessage())

    def test_extract_refused_log_line_has_no_raw_crlf(self):
        self._zero_extract_retry_wait()
        records = self._capture_auto_queue_log()
        _, auto_queue = self._extract_refused_start(name="File.One\r\nFORGED")
        del records[:]
        self._refuse(self._extract_commands()[-1], 409)
        infos = [r for r in records if r.levelno == logging.INFO]
        self.assertEqual(1, len(infos))
        auto_queue.process()
        self._refuse(self._extract_commands()[-1], 409)
        for record in records:
            self.assertNotIn("\r", record.getMessage())
            self.assertNotIn("\n", record.getMessage())

    def test_extract_refused_auto_extract_disabled_sends_nothing(self):
        self._zero_extract_retry_wait()
        self.context.config.autoqueue.auto_extract = False
        _, auto_queue = self._extract_refused_start()
        auto_queue.process()
        self.assertEqual([], self._extract_commands())

    def test_stopped_file_not_queued_when_remote_discovered_via_update(self):
        """
        Test that STOPPED files are NOT re-queued when remote scan discovers them
        after local scan (remote_size goes from None to a value).

        This simulates a startup scenario where:
        1. Local scan completes first, finding a partial file (STOPPED)
        2. Remote scan completes later, updating remote_size from None to actual

        The file should NOT be queued because local_size > 0 indicates it was stopped.
        """
        persist = AutoQueuePersist()
        persist.add_pattern(AutoQueuePattern(pattern="File"))

        # The file was stopped by the user; the real STOP command records it
        self.stopped_files.add("File.One")

        auto_queue = AutoQueue(self.context, persist, self.controller)

        # Step 1: Local scan finds a partial file (STOPPED file)
        # remote_size is None because remote scan hasn't completed yet
        file_one = ModelFile("File.One", True)
        file_one.remote_size = None  # Remote scan not complete yet
        file_one.local_size = 50  # Partially downloaded = STOPPED
        file_one.state = ModelFile.State.DEFAULT
        self.model_listener.file_added(file_one)
        auto_queue.process()
        # Should not queue because no remote_size yet
        self.controller.queue_command.assert_not_called()

        # Step 2: Remote scan completes, remote_size discovered
        file_one_updated = ModelFile("File.One", True)
        file_one_updated.remote_size = 100  # Now we know the remote size
        file_one_updated.local_size = 50  # Still a STOPPED file
        file_one_updated.state = ModelFile.State.DEFAULT
        self.model_listener.file_updated(file_one, file_one_updated)
        auto_queue.process()
        # Should NOT queue because local_size > 0 indicates STOPPED file
        self.controller.queue_command.assert_not_called()

    def test_new_file_queued_when_remote_discovered_via_update(self):
        """
        Test that new files (no local content) ARE queued when remote scan
        discovers them after local scan.

        This simulates a startup scenario where:
        1. Local scan completes first (file might have local_size = 0 or None)
        2. Remote scan completes later, updating remote_size from None to actual

        The file should be queued because local_size is 0 or None (not a STOPPED file).
        """
        persist = AutoQueuePersist()
        persist.add_pattern(AutoQueuePattern(pattern="File"))

        auto_queue = AutoQueue(self.context, persist, self.controller)

        # Step 1: File seen with no remote_size yet
        file_one = ModelFile("File.One", True)
        file_one.remote_size = None
        file_one.local_size = None  # No local file
        file_one.state = ModelFile.State.DEFAULT
        self.model_listener.file_added(file_one)
        auto_queue.process()
        self.controller.queue_command.assert_not_called()

        # Step 2: Remote scan discovers the file
        file_one_updated = ModelFile("File.One", True)
        file_one_updated.remote_size = 100
        file_one_updated.local_size = None  # Still no local file
        file_one_updated.state = ModelFile.State.DEFAULT
        self.model_listener.file_updated(file_one, file_one_updated)
        auto_queue.process()
        # Should queue because local_size is None (new file, not STOPPED)
        self.controller.queue_command.assert_called_once_with(ANY)
        command = self.controller.queue_command.call_args[0][0]
        self.assertEqual(Controller.Command.Action.QUEUE, command.action)
        self.assertEqual("File.One", command.filename)

    def test_partial_file_with_bigger_remote_is_queued_by_sweep(self):
        """
        Postmortem v1.7.0 spec change: a DEFAULT file with partial local
        content and a bigger remote copy IS a queue candidate (the sweep),
        unless the user explicitly stopped it (stopped_file_names). With no
        stability window configured, it queues immediately.
        """
        # Disable auto-extract for this test
        self.context.config.autoqueue.auto_extract = False

        persist = AutoQueuePersist()
        persist.add_pattern(AutoQueuePattern(pattern="File"))

        auto_queue = AutoQueue(self.context, persist, self.controller)

        # File already exists with remote_size and partial local content
        file_one = ModelFile("File.One", True)
        file_one.remote_size = 100
        file_one.local_size = 50  # Partial content
        file_one.state = ModelFile.State.DEFAULT
        self.model_listener.file_added(file_one)
        auto_queue.process()
        # Sweep queues the partial file (remote bigger than local, not stopped)
        self.controller.queue_command.assert_called_once_with(ANY)
        command = self.controller.queue_command.call_args[0][0]
        self.assertEqual(Controller.Command.Action.QUEUE, command.action)
        self.assertEqual("File.One", command.filename)

    def test_explicitly_stopped_files_are_not_auto_queued(self):
        """
        Test that files tracked as 'stopped' by the controller are NOT auto-queued.

        This tests the fix for files that were queued but stopped before any
        content was downloaded. These files are tracked in stopped_file_names
        and should not be auto-queued on restart.
        """
        persist = AutoQueuePersist()
        persist.add_pattern(AutoQueuePattern(pattern="File"))

        # Mark "File.One" as stopped (simulates user stopping a queued file)
        self.stopped_files.add("File.One")

        auto_queue = AutoQueue(self.context, persist, self.controller)

        # New file matches pattern but is marked as stopped
        file_one = ModelFile("File.One", True)
        file_one.remote_size = 100
        file_one.local_size = None  # No local content (was never downloaded)
        file_one.state = ModelFile.State.DEFAULT
        self.model_listener.file_added(file_one)

        # Also add a file that is NOT stopped
        file_two = ModelFile("File.Two", True)
        file_two.remote_size = 100
        file_two.local_size = None
        file_two.state = ModelFile.State.DEFAULT
        self.model_listener.file_added(file_two)

        auto_queue.process()

        # Only File.Two should be queued (File.One is stopped)
        self.controller.queue_command.assert_called_once_with(ANY)
        command = self.controller.queue_command.call_args[0][0]
        self.assertEqual(Controller.Command.Action.QUEUE, command.action)
        self.assertEqual("File.Two", command.filename)

    def test_manually_queued_file_clears_stopped_status(self):
        """
        Test that when a user manually queues a file (simulated by removing from
        stopped_files), it can be auto-queued again after remote update.

        This verifies the workflow: stop file -> restart -> manually queue ->
        remote updates -> should auto-queue.
        """
        persist = AutoQueuePersist()
        persist.add_pattern(AutoQueuePattern(pattern="File"))

        # Initially mark file as stopped
        self.stopped_files.add("File.One")

        auto_queue = AutoQueue(self.context, persist, self.controller)

        # File exists but is stopped
        file_one = ModelFile("File.One", True)
        file_one.remote_size = 100
        file_one.local_size = None
        file_one.state = ModelFile.State.DEFAULT
        self.model_listener.file_added(file_one)
        auto_queue.process()

        # Should NOT queue because file is stopped
        self.controller.queue_command.assert_not_called()

        # User manually queues the file (removes from stopped)
        self.stopped_files.discard("File.One")

        # Remote file is updated
        file_one_updated = ModelFile("File.One", True)
        file_one_updated.remote_size = 200  # Size changed
        file_one_updated.local_size = None
        file_one_updated.state = ModelFile.State.DEFAULT
        self.model_listener.file_updated(file_one, file_one_updated)
        auto_queue.process()

        # Now should queue because file is no longer stopped
        self.controller.queue_command.assert_called_once_with(ANY)
        command = self.controller.queue_command.call_args[0][0]
        self.assertEqual(Controller.Command.Action.QUEUE, command.action)
        self.assertEqual("File.One", command.filename)

    def test_already_downloaded_files_are_not_re_queued(self):
        """
        Test that files tracked as 'downloaded' by the controller are NOT auto-queued,
        even if the local file no longer exists.

        This tests the fix for the Sonarr workflow where:
        1. SeedSyncarr downloads a file
        2. Sonarr moves/deletes the local file
        3. AutoQueue should NOT re-queue because file is in downloaded_file_names
        """
        persist = AutoQueuePersist()
        persist.add_pattern(AutoQueuePattern(pattern="File"))

        # Mark "File.One" as already downloaded (simulates file that was downloaded
        # but then moved/deleted by Sonarr)
        self.downloaded_files.add("File.One")

        auto_queue = AutoQueue(self.context, persist, self.controller)

        # File exists on remote but no local file (Sonarr moved it)
        file_one = ModelFile("File.One", True)
        file_one.remote_size = 100
        file_one.local_size = None  # No local file - Sonarr moved it
        file_one.state = ModelFile.State.DEFAULT
        self.model_listener.file_added(file_one)

        # Also add a file that was NOT previously downloaded
        file_two = ModelFile("File.Two", True)
        file_two.remote_size = 100
        file_two.local_size = None
        file_two.state = ModelFile.State.DEFAULT
        self.model_listener.file_added(file_two)

        auto_queue.process()

        # Only File.Two should be queued (File.One is in downloaded_files)
        self.controller.queue_command.assert_called_once_with(ANY)
        command = self.controller.queue_command.call_args[0][0]
        self.assertEqual(Controller.Command.Action.QUEUE, command.action)
        self.assertEqual("File.Two", command.filename)


class TestAutoQueueCommandOrigin(unittest.TestCase):
    """Auto-queue must mark its QUEUE commands with AUTO origin so the
    controller re-checks stopped/downloaded guards at execution time."""

    def setUp(self):
        self.context = MagicMock()
        self.context.logger = MagicMock()
        self.context.config.autoqueue.enabled = True
        self.context.config.autoqueue.patterns_only = False
        self.context.config.autoqueue.auto_extract = False
        self.context.config.autoqueue.remote_stability_seconds = 0
        self.context.config.autoqueue.local_stability_seconds = 0
        self.context.status.controller.latest_remote_scan_time = None
        self.context.status.controller.latest_local_scan_time = None
        self.context.status.controller.latest_successful_remote_scan_time = None
        self.context.status.controller.latest_successful_local_scan_time = None
        self.controller = MagicMock()
        self.controller.evaluate_completion = MagicMock(side_effect=lambda c: {n: Verdict.proven() for n in c})
        self.controller.completion_verdict = MagicMock(return_value=Verdict.proven())
        self.controller.get_model_files_and_add_listener.return_value = []
        self.controller.is_file_stopped.return_value = False
        self.controller.is_file_downloaded.return_value = False

    def test_queue_commands_have_auto_origin(self):
        from controller import AutoQueue, AutoQueuePersist
        auto_queue = AutoQueue(self.context, AutoQueuePersist(), self.controller)
        listener = self.controller.get_model_files_and_add_listener.call_args[0][0]
        f = ModelFile("file", False)
        f.remote_size = 1000
        listener.file_added(f)
        self.controller.get_model_files.return_value = [f]
        auto_queue.process()
        self.controller.queue_command.assert_called_once()
        command = self.controller.queue_command.call_args[0][0]
        self.assertEqual(Controller.Command.Origin.AUTO, command.origin)


class TestAutoQueueComposedPipeline(unittest.TestCase):
    """
    Composed repro for the 2026-09-05 postmortem (gate-log v1.7.0 001-postmortem):
    a release queued while the seedbox torrent was still writing completes its
    transfer at the snapshot size, the remote keeps growing, and the file must
    be re-queued. Drives the REAL ModelBuilder -> ModelDiffUtil -> Model ->
    listener chain instead of hand-crafted listener events, so any divergence
    between builder-produced files and the unit-test fixtures shows up here.
    """

    FILE = "File.One"

    def setUp(self):
        from model import Model, ModelDiff, ModelDiffUtil
        from controller.model_builder import ModelBuilder
        self.ModelDiff = ModelDiff
        self.ModelDiffUtil = ModelDiffUtil

        self.logger = logging.getLogger(TestAutoQueueComposedPipeline.__name__)
        self.logger.addHandler(logging.StreamHandler(sys.stdout))
        self.logger.setLevel(logging.DEBUG)

        self.context = MagicMock()
        self.context.config = Config()
        self.context.config.autoqueue.enabled = True
        self.context.config.autoqueue.patterns_only = False
        self.context.config.autoqueue.auto_extract = False
        self.context.logger = self.logger
        self.context.status.controller.latest_remote_scan_time = None
        self.context.status.controller.latest_local_scan_time = None
        self.context.status.controller.latest_successful_remote_scan_time = None
        self.context.status.controller.latest_successful_local_scan_time = None

        self.model = Model()
        self.model.set_base_logger(self.logger)

        self.builder = ModelBuilder()
        self.builder.set_base_logger(self.logger)
        self.builder.set_downloaded_files(set())

        self.controller = MagicMock()
        self.controller.evaluate_completion = MagicMock(side_effect=lambda c: {n: Verdict.proven() for n in c})
        self.controller.completion_verdict = MagicMock(return_value=Verdict.proven())
        self.controller.queue_command = MagicMock()
        self.controller.is_file_stopped.side_effect = lambda name: False
        self.controller.is_file_downloaded.side_effect = lambda name: False

        def add_listener_and_get(listener):
            self.model.add_listener(listener)
            return [self.model.get_file(n) for n in self.model.get_file_names()]

        self.controller.get_model_files_and_add_listener.side_effect = add_listener_and_get
        self.controller.get_model_files.side_effect = \
            lambda: [self.model.get_file(n) for n in self.model.get_file_names()]

    def _build_and_apply(self):
        """Mirror ModelPipeline.build_and_apply_model's gate and diff/apply stages."""
        if not self.builder.has_changes():
            return
        new_model = self.builder.build_model()
        for diff in self.ModelDiffUtil.diff_models(self.model, new_model):
            if diff.change == self.ModelDiff.Change.ADDED:
                self.model.add_file(diff.new_file)
            elif diff.change == self.ModelDiff.Change.REMOVED:
                self.model.remove_file(diff.old_file.name)
            elif diff.change == self.ModelDiff.Change.UPDATED:
                self.model.update_file(diff.new_file)

    def _queued_filenames(self):
        return [c[0][0].filename for c in self.controller.queue_command.call_args_list]

    def test_remote_growth_after_transfer_completion_requeues_file(self):
        from system import SystemFile
        from lftp import LftpJobStatus

        auto_queue = AutoQueue(self.context, AutoQueuePersist(), self.controller)

        # Frame 1: remote scan discovers the file (torrent still writing, 100 bytes so far)
        self.builder.set_remote_files([SystemFile(self.FILE, 100, False)])
        self._build_and_apply()
        auto_queue.process()
        self.assertEqual([self.FILE], self._queued_filenames(),
                         "new remote file should be auto-queued")

        # Frame 2: lftp job now queued
        self.builder.set_lftp_statuses([LftpJobStatus(
            1, LftpJobStatus.Type.PGET, LftpJobStatus.State.QUEUED, self.FILE, "")])
        self._build_and_apply()
        auto_queue.process()

        # Frame 3: transfer running; remote grew; partial local appears via active scan
        self.builder.set_remote_files([SystemFile(self.FILE, 110, False)])
        self.builder.set_active_files([SystemFile(self.FILE, 50, False)])
        self._build_and_apply()
        auto_queue.process()

        # Frame 4: transfer completed at the 100-byte snapshot; job gone from lftp;
        # local scan confirms 100 bytes; remote has moved on to 120
        self.builder.set_lftp_statuses([])
        self.builder.set_local_files([SystemFile(self.FILE, 100, False)])
        self.builder.set_remote_files([SystemFile(self.FILE, 120, False)])
        self._build_and_apply()
        auto_queue.process()

        # Frame 5: next remote scan, still growing
        self.builder.set_remote_files([SystemFile(self.FILE, 130, False)])
        self._build_and_apply()
        auto_queue.process()

        # With no stability window configured the sweep may fire on every
        # cycle while the file stays DEFAULT; the behavior under test is that
        # at least one re-queue happened after the initial queue.
        self.assertGreaterEqual(
            self.controller.queue_command.call_count, 2,
            "partial file whose remote grew after transfer completion "
            "must be re-queued (got queue commands for: {})".format(
                self._queued_filenames()))
        for filename in self._queued_filenames():
            self.assertEqual(self.FILE, filename)


class TestAutoQueueStabilityAndSweep(unittest.TestCase):
    """
    Tests for the level-triggered auto-queue sweep (postmortem v1.7.0
    001-postmortem): remote-size stability gating before the initial queue, and
    recovery of stranded partial files whose remote finished growing while no
    model events were delivered (restart / scanner outage / missed edge).

    All timing is driven by the remote scan clock
    (context.status.controller.latest_remote_scan_time), never wall-clock, so a
    paused scanner can never fake stability.
    """

    FILE = "File.One"
    STABILITY = 90

    def setUp(self):
        self.logger = logging.getLogger(TestAutoQueueStabilityAndSweep.__name__)
        self.logger.addHandler(logging.StreamHandler(sys.stdout))
        self.logger.setLevel(logging.DEBUG)

        self.context = MagicMock()
        self.context.config = Config()
        self.context.config.autoqueue.enabled = True
        self.context.config.autoqueue.patterns_only = False
        self.context.config.autoqueue.auto_extract = False
        self.context.config.autoqueue.remote_stability_seconds = self.STABILITY
        self.context.logger = self.logger

        self.scan_time = None

        class _ControllerStatus:
            pass

        self.context.status.controller = _ControllerStatus()
        self.context.status.controller.latest_remote_scan_time = None
        self.context.status.controller.latest_local_scan_time = None
        self.context.status.controller.latest_successful_remote_scan_time = None
        self.context.status.controller.latest_successful_local_scan_time = None

        self.controller = MagicMock()
        self.controller.evaluate_completion = MagicMock(side_effect=lambda c: {n: Verdict.proven() for n in c})
        self.controller.completion_verdict = MagicMock(return_value=Verdict.proven())
        self.controller.queue_command = MagicMock()
        self.model_files = []
        self.stopped_files = set()
        self.downloaded_files = set()
        self.model_listener = None

        def add_listener_and_get(listener):
            self.model_listener = listener
            return list(self.model_files)

        self.controller.get_model_files.side_effect = lambda: list(self.model_files)
        self.controller.get_model_files_and_add_listener.side_effect = add_listener_and_get
        self.controller.is_file_stopped.side_effect = lambda n: n in self.stopped_files
        self.controller.is_file_downloaded.side_effect = lambda n: n in self.downloaded_files

    def tearDown(self):
        for h in list(self.logger.handlers):
            self.logger.removeHandler(h)

    def _set_scan(self, scan_time, remote_size, local_size=None,
                  state=ModelFile.State.DEFAULT, failed=False):
        """
        Simulate a remote scan result landing at scan_time.

        A successful scan updates the model and both remote clocks (the UI
        clock latest_remote_scan_time and latest_successful_remote_scan_time).
        A failed scan advances ONLY the UI clock: the model pipeline does not
        apply failed results, so the model keeps its stale sizes and no
        listener event fires.
        """
        self.context.status.controller.latest_remote_scan_time = scan_time
        if failed:
            return
        self.context.status.controller.latest_successful_remote_scan_time = scan_time
        f = ModelFile(self.FILE, False)
        f.remote_size = remote_size
        f.local_size = local_size
        f.state = state
        old = self.model_files[0] if self.model_files else None
        self.model_files = [f]
        if self.model_listener is not None:
            if old is None:
                self.model_listener.file_added(f)
            elif old.remote_size != f.remote_size or old.local_size != f.local_size \
                    or old.state != f.state:
                self.model_listener.file_updated(old, f)

    def _queued_count(self):
        return self.controller.queue_command.call_count

    def test_new_file_not_queued_until_remote_size_stable(self):
        auto_queue = AutoQueue(self.context, AutoQueuePersist(), self.controller)

        # Torrent still writing on the seedbox: size grows scan over scan
        self._set_scan(1000, remote_size=100)
        auto_queue.process()
        self.assertEqual(0, self._queued_count(),
                         "file must not be queued on first sighting (size not yet stable)")

        self._set_scan(1030, remote_size=110)
        auto_queue.process()
        self._set_scan(1060, remote_size=120)
        auto_queue.process()
        self.assertEqual(0, self._queued_count(),
                         "file must not be queued while remote size is changing")

        # Size stops changing at t=1060; stability window not yet elapsed
        self._set_scan(1149, remote_size=120)
        auto_queue.process()
        self.assertEqual(0, self._queued_count(),
                         "file must not be queued before the stability window elapses")

        # Stability window elapsed
        self._set_scan(1150, remote_size=120)
        auto_queue.process()
        self.assertEqual(1, self._queued_count(),
                         "file must be queued once remote size is stable")
        command = self.controller.queue_command.call_args[0][0]
        self.assertEqual(Controller.Command.Action.QUEUE, command.action)
        self.assertEqual(self.FILE, command.filename)

    def test_stranded_partial_with_stable_bigger_remote_is_requeued(self):
        """
        THE incident shape: after a restart (or any missed-event window) the
        model baseline already contains the grown remote size and a partial
        local copy in DEFAULT state. No size-change event will ever fire.
        The file must still be re-queued once the remote is stable.
        """
        auto_queue = AutoQueue(self.context, AutoQueuePersist(), self.controller)

        self._set_scan(1000, remote_size=36_161_824_826, local_size=35_643_195_392)
        auto_queue.process()
        self.assertEqual(0, self._queued_count())

        # Scans keep landing; nothing about the file changes
        self._set_scan(1050, remote_size=36_161_824_826, local_size=35_643_195_392)
        auto_queue.process()
        self._set_scan(1090, remote_size=36_161_824_826, local_size=35_643_195_392)
        auto_queue.process()
        self.assertEqual(1, self._queued_count(),
                         "stranded partial file with stable bigger remote must be re-queued")
        command = self.controller.queue_command.call_args[0][0]
        self.assertEqual(self.FILE, command.filename)

    def test_user_stopped_partial_is_not_swept(self):
        self.stopped_files.add(self.FILE)
        auto_queue = AutoQueue(self.context, AutoQueuePersist(), self.controller)

        self._set_scan(1000, remote_size=200, local_size=100)
        auto_queue.process()
        self._set_scan(1200, remote_size=200, local_size=100)
        auto_queue.process()
        self.assertEqual(0, self._queued_count(),
                         "user-stopped file must never be swept back into the queue")

    def test_downloaded_file_is_not_swept(self):
        self.downloaded_files.add(self.FILE)
        auto_queue = AutoQueue(self.context, AutoQueuePersist(), self.controller)

        self._set_scan(1000, remote_size=200, local_size=100)
        auto_queue.process()
        self._set_scan(1200, remote_size=200, local_size=100)
        auto_queue.process()
        self.assertEqual(0, self._queued_count(),
                         "file tracked as downloaded must not be swept")

    def test_non_default_states_are_not_swept(self):
        auto_queue = AutoQueue(self.context, AutoQueuePersist(), self.controller)

        self._set_scan(1000, remote_size=200, local_size=100,
                       state=ModelFile.State.DOWNLOADING)
        auto_queue.process()
        self._set_scan(1200, remote_size=200, local_size=100,
                       state=ModelFile.State.DOWNLOADING)
        auto_queue.process()
        self.assertEqual(0, self._queued_count(),
                         "actively downloading file must not be swept")

    def test_scan_time_as_datetime_is_supported(self):
        """
        Production contract: latest_remote_scan_time is a datetime
        (Controller._update_controller_status stores remote_scan.timestamp,
        which ScannerProcess populates with datetime.now(); the status
        serializer calls .timestamp() on it). The sweep must accept datetime
        scan times, not just numeric epochs (review pass-3 bugs-001: float()
        on a datetime raises TypeError and kills ControllerJob).
        """
        from datetime import datetime as _dt
        auto_queue = AutoQueue(self.context, AutoQueuePersist(), self.controller)

        base = 1_700_000_000
        self._set_scan(_dt.fromtimestamp(base), remote_size=120)
        auto_queue.process()
        self.assertEqual(0, self._queued_count())

        self._set_scan(_dt.fromtimestamp(base + self.STABILITY), remote_size=120)
        auto_queue.process()
        self.assertEqual(1, self._queued_count(),
                         "datetime scan times must gate and queue exactly like epochs")

    def test_disabled_stability_gate_still_applies_cooldown(self):
        """
        With remote_stability_seconds=0 (e2e config) the stability gate is off,
        but the requeue cooldown must still apply while a scan clock exists —
        otherwise the sweep re-queues the same DEFAULT file every process
        cycle until lftp status catches up, stacking duplicate lftp jobs
        (review pass-3 bugs-002).
        """
        self.context.config.autoqueue.remote_stability_seconds = 0
        self.context.config.autoqueue.local_stability_seconds = 0
        auto_queue = AutoQueue(self.context, AutoQueuePersist(), self.controller)

        self._set_scan(1000, remote_size=200, local_size=None)
        auto_queue.process()
        self.assertEqual(1, self._queued_count(),
                         "gate disabled: first sighting queues immediately")

        # Same cycle cadence, file still DEFAULT (lftp status not yet observed)
        self._set_scan(1001, remote_size=200, local_size=None)
        auto_queue.process()
        self._set_scan(1002, remote_size=200, local_size=None)
        auto_queue.process()
        self.assertEqual(1, self._queued_count(),
                         "cooldown must suppress duplicate queue commands while DEFAULT")

    def test_sweep_cooldown_prevents_requeue_spam(self):
        auto_queue = AutoQueue(self.context, AutoQueuePersist(), self.controller)

        self._set_scan(1000, remote_size=200, local_size=100)
        auto_queue.process()
        self._set_scan(1090, remote_size=200, local_size=100)
        auto_queue.process()
        self.assertEqual(1, self._queued_count())

        # State never leaves DEFAULT (e.g. lftp error) -- scans keep landing
        self._set_scan(1120, remote_size=200, local_size=100)
        auto_queue.process()
        self._set_scan(1200, remote_size=200, local_size=100)
        auto_queue.process()
        self.assertEqual(1, self._queued_count(),
                         "sweep must not re-queue the same file within the cooldown window")

        # Cooldown elapsed (AutoQueue.REQUEUE_COOLDOWN_SECONDS past the attempt)
        self._set_scan(1090 + AutoQueue.REQUEUE_COOLDOWN_SECONDS, remote_size=200, local_size=100)
        auto_queue.process()
        self.assertEqual(2, self._queued_count(),
                         "sweep must retry after the cooldown window elapses")

    def test_failed_remote_scans_spanning_window_do_not_establish_stability(self):
        """
        XFER-04 / D-03: failed remote scans can neither advance the stability
        clock nor reset it. A run of failed scans spanning the whole window
        leaves the model holding the last successful (stale) size, so it must
        never count as an observation of a stable size.
        """
        w = self.STABILITY
        auto_queue = AutoQueue(self.context, AutoQueuePersist(), self.controller)

        self._set_scan(0, remote_size=100)
        auto_queue.process()
        self.assertEqual(0, self._queued_count(),
                         "file must not be queued on first sighting")

        for t in (w // 3, 2 * w // 3, w, 4 * w // 3, 2 * w):
            self._set_scan(t, remote_size=100, failed=True)
            auto_queue.process()
            self.assertEqual(0, self._queued_count(),
                             "failed scans must not advance the stability clock (D-03) "
                             "[t={}]".format(t))

    def test_matching_size_across_remote_outage_is_stable(self):
        """
        D-03 preservation: when the first successful scan after an outage
        reports the same size, and two successful observations are at least
        the window apart, the file is stable and queues.
        """
        w = self.STABILITY
        auto_queue = AutoQueue(self.context, AutoQueuePersist(), self.controller)

        self._set_scan(0, remote_size=100)
        auto_queue.process()
        for t in (w // 3, 2 * w // 3):
            self._set_scan(t, remote_size=100, failed=True)
            auto_queue.process()
            self.assertEqual(0, self._queued_count(),
                             "nothing may queue inside the window [t={}]".format(t))

        self._set_scan(w + 1, remote_size=100)
        auto_queue.process()
        self.assertEqual(1, self._queued_count(),
                         "matching size observed by two successful scans >= window "
                         "apart must queue")
        command = self.controller.queue_command.call_args[0][0]
        self.assertEqual(Controller.Command.Action.QUEUE, command.action)
        self.assertEqual(self.FILE, command.filename)

    def test_changed_size_after_remote_outage_restarts_window(self):
        """
        XFER-04 / D-04: failed scans can neither advance the clock nor reset
        it; a size change seen by the first successful scan after an outage
        restarts the stability window from that scan.
        """
        w = self.STABILITY
        auto_queue = AutoQueue(self.context, AutoQueuePersist(), self.controller)

        self._set_scan(0, remote_size=100)
        auto_queue.process()
        for t in (w // 2, w, 3 * w // 2):
            self._set_scan(t, remote_size=100, failed=True)
            auto_queue.process()
            self.assertEqual(0, self._queued_count(),
                             "failed scans must not establish stability during the "
                             "outage (D-03/D-04) [t={}]".format(t))

        self._set_scan(2 * w, remote_size=150)
        auto_queue.process()
        self.assertEqual(0, self._queued_count(),
                         "a size change after the outage restarts the window (D-04)")

        self._set_scan(2 * w + w // 2, remote_size=150)
        auto_queue.process()
        self.assertEqual(0, self._queued_count(),
                         "restarted window has not elapsed yet")

        self._set_scan(3 * w + 1, remote_size=150)
        auto_queue.process()
        self.assertEqual(1, self._queued_count(),
                         "file must queue once the restarted window elapses")
        command = self.controller.queue_command.call_args[0][0]
        self.assertEqual(Controller.Command.Action.QUEUE, command.action)


class TestAutoQueueLocalStabilityGate(unittest.TestCase):
    """
    Tests for the local-size stability gate (incident 2026-09-05, Road to
    Perdition): the controller polls lftp job status synchronously but local
    scan results arrive asynchronously, so the first cycle after a transfer
    completes can see "no lftp job" together with a stale scan that still
    shows the partial temp-file size. Without this gate the level-triggered
    sweep read that snapshot as a stranded partial and re-queued a file that
    had just finished -- the model never observed DOWNLOADED, the file was
    never committed to the downloaded list, and the arr import webhook that
    followed was rejected for lack of transfer evidence.

    A file is only a sweep candidate once it has been continuously DEFAULT
    with an unchanged local size for local_stability_seconds of the LOCAL
    scan clock (context.status.controller.latest_local_scan_time). Leaving
    DEFAULT (QUEUED/DOWNLOADING/...) restarts the window, so a completed
    transfer always gets a fresh scan -- which reads DOWNLOADED -- before the
    sweep may act on it. The remote gate is disabled here to isolate the
    behaviour under test.
    """

    FILE = "File.One"
    LOCAL_STABILITY = 30

    def setUp(self):
        self.logger = logging.getLogger(TestAutoQueueLocalStabilityGate.__name__)
        self.logger.addHandler(logging.StreamHandler(sys.stdout))
        self.logger.setLevel(logging.DEBUG)

        self.context = MagicMock()
        self.context.config = Config()
        self.context.config.autoqueue.enabled = True
        self.context.config.autoqueue.patterns_only = False
        self.context.config.autoqueue.auto_extract = False
        self.context.config.autoqueue.remote_stability_seconds = 0
        self.context.config.autoqueue.local_stability_seconds = self.LOCAL_STABILITY
        self.context.logger = self.logger

        class _ControllerStatus:
            pass

        self.context.status.controller = _ControllerStatus()
        self.context.status.controller.latest_remote_scan_time = None
        self.context.status.controller.latest_local_scan_time = None
        self.context.status.controller.latest_successful_remote_scan_time = None
        self.context.status.controller.latest_successful_local_scan_time = None

        self.controller = MagicMock()
        self.controller.evaluate_completion = MagicMock(side_effect=lambda c: {n: Verdict.proven() for n in c})
        self.controller.completion_verdict = MagicMock(return_value=Verdict.proven())
        self.controller.queue_command = MagicMock()
        self.model_files = []
        self.model_listener = None

        def add_listener_and_get(listener):
            self.model_listener = listener
            return list(self.model_files)

        self.controller.get_model_files.side_effect = lambda: list(self.model_files)
        self.controller.get_model_files_and_add_listener.side_effect = add_listener_and_get
        self.controller.is_file_stopped.side_effect = lambda n: False
        self.controller.is_file_downloaded.side_effect = lambda n: False

    def tearDown(self):
        for h in list(self.logger.handlers):
            self.logger.removeHandler(h)

    def _cycle(self, local_scan_time, remote_size, local_size,
               state=ModelFile.State.DEFAULT, failed=False):
        """
        One controller cycle: the model reflects the given sizes/state and the
        local scan clock reads local_scan_time (unchanged clock == the scan
        result is the same stale one as last cycle). The remote gate is
        disabled in this class so the remote side never gates anything.

        With failed=True the local scan failed: only the UI clock
        latest_local_scan_time advances (plus the remote clock lockstep the
        cooldown depends on); the model keeps its stale sizes and no listener
        event fires, because the model pipeline does not apply failed results.
        """
        self.context.status.controller.latest_local_scan_time = local_scan_time
        if not failed:
            self.context.status.controller.latest_successful_local_scan_time = local_scan_time
        # Remote clock tracks the local clock so the sweep cooldown (which
        # runs on the remote clock) elapses in step with the local window.
        if local_scan_time is None:
            self.context.status.controller.latest_remote_scan_time = \
                (self.context.status.controller.latest_remote_scan_time or 0) + 1
        else:
            self.context.status.controller.latest_remote_scan_time = local_scan_time
        if failed:
            return
        f = ModelFile(self.FILE, False)
        f.remote_size = remote_size
        f.local_size = local_size
        f.state = state
        old = self.model_files[0] if self.model_files else None
        self.model_files = [f]
        if self.model_listener is not None:
            if old is None:
                self.model_listener.file_added(f)
            elif old.remote_size != f.remote_size or old.local_size != f.local_size \
                    or old.state != f.state:
                self.model_listener.file_updated(old, f)

    def _queued_count(self):
        return self.controller.queue_command.call_count

    def test_completed_transfer_with_stale_local_scan_is_not_requeued(self):
        """
        THE incident shape (manual queue, so no sweep cooldown entry exists):
        transfer running -> lftp job gone while the local scan is still the
        pre-rename one showing the partial size -> fresh scan reads complete.
        """
        auto_queue = AutoQueue(self.context, AutoQueuePersist(), self.controller)

        # Transfer in flight; local size is the growing temp file
        self._cycle(1000, remote_size=200, local_size=150,
                    state=ModelFile.State.DOWNLOADING)
        auto_queue.process()
        self.assertEqual(0, self._queued_count())

        # lftp job finished and vanished from `jobs -v`; the local scan clock
        # has NOT advanced -- the model still carries the stale partial size
        self._cycle(1000, remote_size=200, local_size=150)
        auto_queue.process()
        self.assertEqual(0, self._queued_count(),
                         "a file that just left DOWNLOADING must not be re-queued "
                         "on a stale local scan")

        # Fresh local scan lands: the completed file is DOWNLOADED
        self._cycle(1010, remote_size=200, local_size=200,
                    state=ModelFile.State.DOWNLOADED)
        auto_queue.process()
        self._cycle(1040, remote_size=200, local_size=200,
                    state=ModelFile.State.DOWNLOADED)
        auto_queue.process()
        self.assertEqual(0, self._queued_count(),
                         "a completed transfer must never be re-queued")

    def test_interrupted_transfer_is_requeued_after_local_window(self):
        """
        The v1.7.1 recovery path must survive the gate: an lftp job that dies
        leaves a partial whose size fresh scans keep confirming. Once the
        local window elapses on the local scan clock, the sweep re-queues it.
        """
        auto_queue = AutoQueue(self.context, AutoQueuePersist(), self.controller)

        self._cycle(1000, remote_size=200, local_size=150,
                    state=ModelFile.State.DOWNLOADING)
        auto_queue.process()
        # Job gone, stale scan
        self._cycle(1000, remote_size=200, local_size=150)
        auto_queue.process()
        # Fresh scans confirm the partial is not growing
        self._cycle(1010, remote_size=200, local_size=150)
        auto_queue.process()
        self._cycle(1029, remote_size=200, local_size=150)
        auto_queue.process()
        self.assertEqual(0, self._queued_count(),
                         "partial must not be re-queued before the local window elapses")

        self._cycle(1030, remote_size=200, local_size=150)
        auto_queue.process()
        self.assertEqual(1, self._queued_count(),
                         "stranded partial must be re-queued once the local window elapses")
        command = self.controller.queue_command.call_args[0][0]
        self.assertEqual(Controller.Command.Action.QUEUE, command.action)
        self.assertEqual(self.FILE, command.filename)

    def test_leaving_default_restarts_window_even_with_unchanged_local_size(self):
        """
        pget writes a sparse temp file whose apparent size can sit unchanged
        for minutes before completion, so an unchanged local size is NOT
        evidence of idleness. The window must restart whenever the file
        leaves DEFAULT, independent of the size history and of the sweep
        cooldown (which has elapsed here).
        """
        auto_queue = AutoQueue(self.context, AutoQueuePersist(), self.controller)

        self._cycle(1000, remote_size=200, local_size=150)
        auto_queue.process()
        self._cycle(1030, remote_size=200, local_size=150)
        auto_queue.process()
        self.assertEqual(1, self._queued_count(), "sweep queues the idle partial")

        # lftp picks it up; apparent size never changes while it transfers
        self._cycle(1031, remote_size=200, local_size=150,
                    state=ModelFile.State.QUEUED)
        auto_queue.process()
        self._cycle(1040, remote_size=200, local_size=150,
                    state=ModelFile.State.DOWNLOADING)
        auto_queue.process()
        # Cooldown elapsed while it transferred
        self._cycle(1030 + AutoQueue.REQUEUE_COOLDOWN_SECONDS + 100, remote_size=200,
                    local_size=150, state=ModelFile.State.DOWNLOADING)
        auto_queue.process()

        # Job gone, stale scan still says 150
        self._cycle(1030 + AutoQueue.REQUEUE_COOLDOWN_SECONDS + 100, remote_size=200,
                    local_size=150)
        auto_queue.process()
        self.assertEqual(1, self._queued_count(),
                         "window must restart on leaving DOWNLOADING even though the "
                         "local size never changed")

        self._cycle(1030 + AutoQueue.REQUEUE_COOLDOWN_SECONDS + 110, remote_size=200,
                    local_size=200, state=ModelFile.State.DOWNLOADED)
        auto_queue.process()
        self.assertEqual(1, self._queued_count())

    def test_local_scan_time_as_datetime_is_supported(self):
        """
        Production contract: latest_local_scan_time is a datetime
        (Controller._update_controller_status stores local_scan.timestamp).
        """
        from datetime import datetime as _dt
        auto_queue = AutoQueue(self.context, AutoQueuePersist(), self.controller)

        base = 1_700_000_000
        self._cycle(_dt.fromtimestamp(base), remote_size=200, local_size=150)
        auto_queue.process()
        self.assertEqual(0, self._queued_count())

        self._cycle(_dt.fromtimestamp(base + self.LOCAL_STABILITY),
                    remote_size=200, local_size=150)
        auto_queue.process()
        self.assertEqual(1, self._queued_count(),
                         "datetime local scan times must gate and queue exactly like epochs")

    def test_no_local_scan_yet_blocks_sweep(self):
        auto_queue = AutoQueue(self.context, AutoQueuePersist(), self.controller)

        self._cycle(None, remote_size=200, local_size=None)
        auto_queue.process()
        self._cycle(None, remote_size=200, local_size=None)
        auto_queue.process()
        self.assertEqual(0, self._queued_count(),
                         "local stability cannot be established before any local scan")

    def test_disabled_local_gate_queues_immediately(self):
        """e2e config: both gates off, the sweep fires on first sighting."""
        self.context.config.autoqueue.local_stability_seconds = 0
        auto_queue = AutoQueue(self.context, AutoQueuePersist(), self.controller)

        self._cycle(1000, remote_size=200, local_size=150)
        auto_queue.process()
        self.assertEqual(1, self._queued_count(),
                         "gate disabled: idle partial queues immediately")

    def test_failed_local_scans_spanning_window_do_not_establish_local_idle(self):
        """
        XFER-05 / D-03 / D-05: failed local scans can neither advance the
        local stability clock nor reset it. The model keeps the stale partial
        size, so a run of failed scans spanning the window is not evidence
        that the partial is idle.
        """
        w = self.LOCAL_STABILITY
        auto_queue = AutoQueue(self.context, AutoQueuePersist(), self.controller)

        self._cycle(0, remote_size=1000, local_size=400)
        auto_queue.process()
        self.assertEqual(0, self._queued_count(),
                         "partial must not be swept on first sighting")

        for t in (w // 3, 2 * w // 3, w, 4 * w // 3, 2 * w):
            self._cycle(t, remote_size=1000, local_size=400, failed=True)
            auto_queue.process()
            self.assertEqual(0, self._queued_count(),
                             "failed local scans must not advance the local stability "
                             "clock (D-03/D-05) [t={}]".format(t))

    def test_matching_local_size_across_outage_is_idle(self):
        """
        D-03 / D-05 preservation: a matching local size seen by two successful
        local scans >= window apart, with failed scans in between, is idle and
        the sweep re-queues the partial.
        """
        w = self.LOCAL_STABILITY
        auto_queue = AutoQueue(self.context, AutoQueuePersist(), self.controller)

        self._cycle(0, remote_size=1000, local_size=400)
        auto_queue.process()
        for t in (w // 3, 2 * w // 3):
            self._cycle(t, remote_size=1000, local_size=400, failed=True)
            auto_queue.process()
            self.assertEqual(0, self._queued_count(),
                             "nothing may queue inside the window [t={}]".format(t))

        self._cycle(w + 1, remote_size=1000, local_size=400)
        auto_queue.process()
        self.assertEqual(1, self._queued_count(),
                         "matching local size across the outage must be idle")
        command = self.controller.queue_command.call_args[0][0]
        self.assertEqual(Controller.Command.Action.QUEUE, command.action)

    def test_changed_local_size_after_outage_restarts_window(self):
        """
        XFER-05 / D-04 / D-05: failed local scans can neither advance the
        clock nor reset it; a local size change seen by the first successful
        scan after the outage restarts the local window from that scan.
        """
        w = self.LOCAL_STABILITY
        auto_queue = AutoQueue(self.context, AutoQueuePersist(), self.controller)

        self._cycle(0, remote_size=1000, local_size=400)
        auto_queue.process()
        for t in (w // 2, w, 3 * w // 2):
            self._cycle(t, remote_size=1000, local_size=400, failed=True)
            auto_queue.process()
            self.assertEqual(0, self._queued_count(),
                             "failed local scans must not establish idleness during "
                             "the outage (D-03/D-05) [t={}]".format(t))

        self._cycle(2 * w, remote_size=1000, local_size=600)
        auto_queue.process()
        self.assertEqual(0, self._queued_count(),
                         "a local size change after the outage restarts the window (D-04)")

        self._cycle(2 * w + w // 2, remote_size=1000, local_size=600)
        auto_queue.process()
        self.assertEqual(0, self._queued_count(),
                         "restarted local window has not elapsed yet")

        self._cycle(3 * w + 1, remote_size=1000, local_size=600)
        auto_queue.process()
        self.assertEqual(1, self._queued_count(),
                         "partial must be swept once the restarted window elapses")
        command = self.controller.queue_command.call_args[0][0]
        self.assertEqual(Controller.Command.Action.QUEUE, command.action)


class TestAutoQueueCompletionGate(unittest.TestCase):
    """
    IMP-02 (incident 2026-10-13, Obsession): remote size/mtime stability is a
    prerequisite only. The sweep must ask the completion gate once per cycle
    and must neither queue a held root nor stamp its requeue cooldown, so the
    first cycle after the arr reports completed/0 queues it at once.
    """

    OBSESSION = "Obsession.2025.1080p.WEB.H264-CiNEPHiLES.mkv"
    OBSESSION_SIZE = 55477377022

    def setUp(self):
        self.context = MagicMock()
        self.context.logger = MagicMock()
        self.context.config.autoqueue.enabled = True
        self.context.config.autoqueue.patterns_only = False
        self.context.config.autoqueue.auto_extract = False
        self.context.config.autoqueue.remote_stability_seconds = 0
        self.context.config.autoqueue.local_stability_seconds = 0
        self.context.status.controller.latest_remote_scan_time = None
        self.context.status.controller.latest_local_scan_time = None
        self.context.status.controller.latest_successful_remote_scan_time = None
        self.context.status.controller.latest_successful_local_scan_time = None
        self.controller = MagicMock()
        self.controller.evaluate_completion = MagicMock(side_effect=lambda c: {n: Verdict.proven() for n in c})
        self.controller.completion_verdict = MagicMock(return_value=Verdict.proven())
        self.controller.get_model_files_and_add_listener.return_value = []
        self.controller.is_file_stopped.return_value = False
        self.controller.is_file_downloaded.return_value = False
        self.model_files = []
        self.controller.get_model_files.side_effect = lambda: list(self.model_files)

    def _add(self, name, remote_size, local_size=None):
        f = ModelFile(name, False)
        f.remote_size = remote_size
        f.local_size = local_size
        self.model_files.append(f)
        return f

    def _auto_queue(self):
        return AutoQueue(self.context, AutoQueuePersist(), self.controller)

    def _queued_names(self):
        return [c[0][0].filename for c in self.controller.queue_command.call_args_list]

    def _set_verdict(self, verdict):
        self.controller.evaluate_completion.side_effect = lambda c: {n: verdict for n in c}

    def test_obsession_sweep_holds_while_still_downloading(self):
        # Radarr reports status downloading, sizeleft 800430078: the gate holds.
        self._add(self.OBSESSION, self.OBSESSION_SIZE)
        self._set_verdict(Verdict.hold("still_downloading"))
        auto_queue = self._auto_queue()
        auto_queue.process()
        self.controller.queue_command.assert_not_called()
        self.assertNotIn(self.OBSESSION, auto_queue._AutoQueue__last_queue_attempt)

    def test_obsession_sweep_queues_once_proven(self):
        self._add(self.OBSESSION, self.OBSESSION_SIZE)
        self._set_verdict(Verdict.hold("still_downloading"))
        auto_queue = self._auto_queue()
        auto_queue.process()
        self.controller.queue_command.assert_not_called()
        # Radarr now reports completed / sizeleft 0
        self._set_verdict(Verdict.proven())
        auto_queue.process()
        self.assertEqual([self.OBSESSION], self._queued_names())
        command = self.controller.queue_command.call_args[0][0]
        self.assertEqual(Controller.Command.Action.QUEUE, command.action)
        self.assertEqual(Controller.Command.Origin.AUTO, command.origin)

    def test_gate_called_once_per_cycle_with_all_candidates(self):
        self._add("a.mkv", 100)
        self._add("b.mkv", 200)
        self._add("c.mkv", 300, local_size=10)
        auto_queue = self._auto_queue()
        auto_queue.process()
        self.controller.evaluate_completion.assert_called_once()
        candidates = self.controller.evaluate_completion.call_args[0][0]
        self.assertEqual({"a.mkv": 100, "b.mkv": 200, "c.mkv": 300}, dict(candidates))
        self.assertEqual(["a.mkv", "b.mkv", "c.mkv"], sorted(self._queued_names()))

    def test_gate_called_even_with_no_candidates(self):
        auto_queue = self._auto_queue()
        auto_queue.process()
        self.controller.evaluate_completion.assert_called_once()
        self.assertEqual({}, dict(self.controller.evaluate_completion.call_args[0][0]))

    def test_stopped_or_downloaded_files_are_not_gate_candidates(self):
        self._add("stopped.mkv", 100)
        self._add("done.mkv", 100)
        self._add("open.mkv", 100)
        self.controller.is_file_stopped.side_effect = lambda n: n == "stopped.mkv"
        self.controller.is_file_downloaded.side_effect = lambda n: n == "done.mkv"
        auto_queue = self._auto_queue()
        auto_queue.process()
        self.assertEqual({"open.mkv": 100}, dict(self.controller.evaluate_completion.call_args[0][0]))

    def test_not_required_verdict_keeps_stability_path(self):
        # D-16: no arr enabled, stability alone decides (satisfied here).
        self._add(self.OBSESSION, self.OBSESSION_SIZE)
        self._set_verdict(Verdict.not_required())
        auto_queue = self._auto_queue()
        auto_queue.process()
        self.assertEqual([self.OBSESSION], self._queued_names())

    def test_held_item_not_cooldown_stamped_then_queued_immediately_when_proven(self):
        self._add(self.OBSESSION, self.OBSESSION_SIZE)
        auto_queue = self._auto_queue()
        self.context.status.controller.latest_remote_scan_time = 1000.0
        self._set_verdict(Verdict.hold("still_downloading"))
        auto_queue.process()
        self.controller.queue_command.assert_not_called()
        # 10 s later the arr reports completed/0: no 300 s cooldown penalty.
        self.context.status.controller.latest_remote_scan_time = 1010.0
        self._set_verdict(Verdict.proven())
        auto_queue.process()
        self.assertEqual([self.OBSESSION], self._queued_names())


class TestAutoQueueStagingPause(unittest.TestCase):
    """
    D-55: while the staging folder is missing from the downloads folder and
    transfers are recorded in it, the sweep sends no queue command and logs
    one WARNING for the whole pause, then one INFO line when it resumes. The
    pause itself starts no retry wait; an item whose command was sent just
    before the pause keeps the retry wait it already had.
    """

    FILE = "File.One"
    PAUSE_LINE = ("Auto-queue is paused: the staging folder is missing from the downloads "
                  "folder while transfers are recorded in it. Nothing is started until it is back.")
    RESUME_LINE = "Auto-queue resumed: the staging folder is back."

    def setUp(self):
        self.logger = logging.getLogger(TestAutoQueueStagingPause.__name__)
        self.logger.setLevel(logging.DEBUG)

        self.context = MagicMock()
        self.context.config = Config()
        self.context.config.autoqueue.enabled = True
        self.context.config.autoqueue.patterns_only = False
        self.context.config.autoqueue.auto_extract = False
        self.context.config.autoqueue.remote_stability_seconds = 0
        self.context.config.autoqueue.local_stability_seconds = 0
        self.context.logger = self.logger

        class _ControllerStatus:
            pass

        self.context.status.controller = _ControllerStatus()
        self.context.status.controller.latest_remote_scan_time = None
        self.context.status.controller.latest_local_scan_time = None
        self.context.status.controller.latest_successful_remote_scan_time = None
        self.context.status.controller.latest_successful_local_scan_time = None

        self.controller = MagicMock()
        self.controller.evaluate_completion = MagicMock(side_effect=lambda c: {n: Verdict.proven() for n in c})
        self.controller.queue_command = MagicMock()
        f = ModelFile(self.FILE, False)
        f.remote_size = 200
        f.local_size = 100
        self.model_files = [f]
        self.controller.get_model_files.side_effect = lambda: list(self.model_files)
        self.controller.get_model_files_and_add_listener.side_effect = lambda listener: list(self.model_files)
        self.controller.is_file_stopped.side_effect = lambda n: False
        self.controller.is_file_downloaded.side_effect = lambda n: False

        self.records = []
        records = self.records

        class _Capture(logging.Handler):
            def emit(self, record):
                records.append(record)

        self.handler = _Capture(level=logging.DEBUG)
        self.logger.addHandler(self.handler)

    def tearDown(self):
        self.logger.removeHandler(self.handler)

    def _set_scan(self, scan_time):
        self.context.status.controller.latest_remote_scan_time = scan_time
        self.context.status.controller.latest_successful_remote_scan_time = scan_time

    def _lines(self, message, level):
        return [r for r in self.records if r.getMessage() == message and r.levelno == level]

    def _queued_names(self):
        return [c[0][0].filename for c in self.controller.queue_command.call_args_list
                if c[0][0].action == Controller.Command.Action.QUEUE]

    def test_sweep_sends_nothing_while_staging_unavailable(self):
        self.controller.is_staging_unavailable.return_value = True
        auto_queue = AutoQueue(self.context, AutoQueuePersist(), self.controller)
        for _ in range(3):
            auto_queue.process()
        self.controller.queue_command.assert_not_called()
        self.assertEqual(1, len(self._lines(self.PAUSE_LINE, logging.WARNING)))
        self.assertEqual(0, len(self._lines(self.RESUME_LINE, logging.INFO)))

    def test_sweep_resumes_without_a_new_retry_wait(self):
        self._set_scan(1000)
        self.controller.is_staging_unavailable.return_value = True
        auto_queue = AutoQueue(self.context, AutoQueuePersist(), self.controller)
        for _ in range(3):
            auto_queue.process()
        self.controller.queue_command.assert_not_called()

        # Folder back, remote scan clock unchanged: queued in this very call
        self.controller.is_staging_unavailable.return_value = False
        auto_queue.process()
        self.assertEqual([self.FILE], self._queued_names())
        self.assertEqual(1, len(self._lines(self.RESUME_LINE, logging.INFO)))

        auto_queue.process()
        self.assertEqual(1, len(self._lines(self.PAUSE_LINE, logging.WARNING)))
        self.assertEqual(1, len(self._lines(self.RESUME_LINE, logging.INFO)))

    def test_item_queued_just_before_the_pause_waits_out_its_retry_wait(self):
        t = 1000
        self._set_scan(t)
        self.controller.is_staging_unavailable.return_value = False
        auto_queue = AutoQueue(self.context, AutoQueuePersist(), self.controller)
        auto_queue.process()
        self.assertEqual([self.FILE], self._queued_names())

        # The command was skipped (folder gone); the file stays DEFAULT
        self.controller.is_staging_unavailable.return_value = True
        auto_queue.process()
        auto_queue.process()
        self.assertEqual([self.FILE], self._queued_names())

        # Folder back, one second later: the earlier retry wait still applies
        self.controller.is_staging_unavailable.return_value = False
        self._set_scan(t + 1)
        auto_queue.process()
        self.assertEqual([self.FILE], self._queued_names())

        self._set_scan(t + AutoQueue.REQUEUE_COOLDOWN_SECONDS)
        auto_queue.process()
        self.assertEqual([self.FILE, self.FILE], self._queued_names())
        self.assertEqual(1, len(self._lines(self.RESUME_LINE, logging.INFO)))
        self.assertEqual(1, len(self._lines(self.PAUSE_LINE, logging.WARNING)))

    def test_sweep_unaffected_by_an_unconfigured_mock(self):
        auto_queue = AutoQueue(self.context, AutoQueuePersist(), self.controller)
        auto_queue.process()
        self.assertEqual([self.FILE], self._queued_names())
        self.assertEqual(0, len(self._lines(self.PAUSE_LINE, logging.WARNING)))
        self.assertEqual(0, len(self._lines(self.RESUME_LINE, logging.INFO)))

    # Review WR-01: a transfer recorded in staging waits for a fresh staged listing

    def test_sweep_leaves_out_a_name_whose_staged_listing_is_not_fresh(self):
        files = []
        for name in ("a", "b"):
            f = ModelFile(name, False)
            f.remote_size = 200
            f.local_size = 100
            files.append(f)
        self.model_files = files
        self._set_scan(1000)
        self.controller.is_staging_unavailable.return_value = False
        fresh = {"a": False, "b": True}
        self.controller.is_staged_listing_fresh.side_effect = lambda n: fresh[n]
        auto_queue = AutoQueue(self.context, AutoQueuePersist(), self.controller)
        auto_queue.process()
        auto_queue.process()
        self.assertEqual(["b"], self._queued_names())

        # Fresh now, remote scan clock unchanged: no retry wait was stamped while it waited
        fresh["a"] = True
        auto_queue.process()
        self.assertEqual(["b", "a"], self._queued_names())

    def test_sweep_asks_about_the_staged_listing_after_the_pause_check(self):
        self.controller.is_staging_unavailable.return_value = True
        auto_queue = AutoQueue(self.context, AutoQueuePersist(), self.controller)
        auto_queue.process()
        self.controller.is_staged_listing_fresh.assert_not_called()
        self.controller.queue_command.assert_not_called()
