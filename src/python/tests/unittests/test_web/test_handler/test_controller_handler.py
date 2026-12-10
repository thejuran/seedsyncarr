import unittest
from unittest.mock import MagicMock, patch
import json

from controller import Controller
from web.handler.controller import ControllerHandler, WebResponseActionCallback
from web.rate_limit import rate_limit


class TestWebResponseActionCallback(unittest.TestCase):
    def test_on_success_sets_success_and_signals(self):
        callback = WebResponseActionCallback()
        self.assertIsNone(callback.success)

        callback.on_success()

        self.assertTrue(callback.success)

    def test_on_failure_sets_error_and_signals(self):
        callback = WebResponseActionCallback()
        self.assertIsNone(callback.success)
        self.assertIsNone(callback.error)

        callback.on_failure("Test error", 404)

        self.assertFalse(callback.success)
        self.assertEqual("Test error", callback.error)
        self.assertEqual(404, callback.error_code)

    def test_on_failure_default_error_code(self):
        callback = WebResponseActionCallback()

        callback.on_failure("Test error")

        self.assertEqual(400, callback.error_code)


class TestControllerHandlerSingleAction(unittest.TestCase):
    def setUp(self):
        self.mock_controller = MagicMock(spec=Controller)
        self.mock_context = MagicMock()
        self.handler = ControllerHandler(self.mock_controller, self.mock_context)

    def test_constructor_creates_child_logger(self):
        self.mock_context.logger.getChild.assert_called_once_with("ControllerHandler")

    def _call_queue_handler(self, file_name: str, query=None):
        """Call the queue action handler directly with an optional query string dict."""
        with patch('web.handler.controller.request') as mock_request:
            mock_request.query = dict(query or {})
            return self.handler._ControllerHandler__handle_action_queue(file_name)

    def _capture_commands(self, error=None, error_code=400):
        captured = []

        def side_effect(command):
            captured.append(command)
            for callback in command.callbacks:
                if error is None:
                    callback.on_success()
                else:
                    callback.on_failure(error, error_code)

        self.mock_controller.queue_command.side_effect = side_effect
        return captured

    def test_single_queue_release_unverified_query_sets_flag(self):
        captured = self._capture_commands()
        response = self._call_queue_handler("test_file.mkv", {"release_unverified": "true"})
        self.assertEqual(200, response.status_code)
        self.assertEqual(1, len(captured))
        self.assertIs(True, captured[0].release_unverified)

    def test_single_queue_without_query_leaves_flag_false(self):
        captured = self._capture_commands()
        self._call_queue_handler("test_file.mkv")
        self.assertIs(False, captured[0].release_unverified)

    def test_single_queue_non_true_query_leaves_flag_false(self):
        captured = self._capture_commands()
        self._call_queue_handler("test_file.mkv", {"release_unverified": "yes"})
        self.assertIs(False, captured[0].release_unverified)

    def test_single_queue_428_reaches_client(self):
        self._capture_commands("Completion could not be verified: Still downloading", 428)
        response = self._call_queue_handler("test_file.mkv")
        self.assertEqual(428, response.status_code)
        self.assertEqual("Completion could not be verified: Still downloading", response.body)

    def test_action_timeout_returns_504(self):
        """Mock the controller to NOT call any callback (simulating a stuck controller).
        The action handler should return 504 when the callback times out."""
        def stuck_side_effect(command):
            # Never call the callback — simulates a controller that never processes the command
            pass

        self.mock_controller.queue_command.side_effect = stuck_side_effect

        # Override the timeout to a very short value so the test doesn't wait 30 seconds
        original_timeout = ControllerHandler._ACTION_TIMEOUT
        ControllerHandler._ACTION_TIMEOUT = 0.1

        try:
            response = self._call_queue_handler("test_file.mkv")

            self.assertEqual(504, response.status_code)
            self.assertIn("timed out", response.body)
        finally:
            ControllerHandler._ACTION_TIMEOUT = original_timeout

    def test_action_success_returns_200(self):
        """Mock the controller to call on_success() synchronously.
        The action handler should return 200 with the expected body."""
        def success_side_effect(command):
            for callback in command.callbacks:
                callback.on_success()

        self.mock_controller.queue_command.side_effect = success_side_effect

        response = self._call_queue_handler("test_file.mkv")

        self.assertEqual(200, response.status_code)
        self.assertIn("test_file.mkv", response.body)

    def test_single_action_timeout_body_is_exact(self):
        """Assert the 504 response body is exactly 'Operation timed out' (F4 — exact-equality pin)."""
        def stuck_side_effect(command):
            pass  # Never call the callback — simulates a stuck controller

        self.mock_controller.queue_command.side_effect = stuck_side_effect

        original_timeout = ControllerHandler._ACTION_TIMEOUT
        ControllerHandler._ACTION_TIMEOUT = 0.1

        try:
            response = self._call_queue_handler("test_file.mkv")

            self.assertEqual(504, response.status_code)
            self.assertEqual("Operation timed out", response.body)
        finally:
            ControllerHandler._ACTION_TIMEOUT = original_timeout

    def test_single_action_failure_returns_callback_error_and_code_404(self):
        """F4: single-action FAILURE with explicit error_code (404) — asserts EXACT body and status."""
        def failure_side_effect(command):
            for callback in command.callbacks:
                callback.on_failure("File not found", 404)

        self.mock_controller.queue_command.side_effect = failure_side_effect

        response = self._call_queue_handler("test_file.mkv")

        self.assertEqual(404, response.status_code)
        self.assertEqual("File not found", response.body)

    def test_single_action_failure_default_error_code_returns_400(self):
        """F4: single-action FAILURE using the default error_code (400) — asserts EXACT body and status."""
        def failure_side_effect(command):
            for callback in command.callbacks:
                callback.on_failure("Internal error")  # no explicit code → default 400

        self.mock_controller.queue_command.side_effect = failure_side_effect

        response = self._call_queue_handler("test_file.mkv")

        self.assertEqual(400, response.status_code)
        self.assertEqual("Internal error", response.body)

    def test_single_action_guarded_delete_local_success(self):
        """Pin the guard=True success path via delete_local (optional coverage for guarded delegate)."""
        def success_side_effect(command):
            for callback in command.callbacks:
                callback.on_success()

        self.mock_controller.queue_command.side_effect = success_side_effect

        response = self.handler._ControllerHandler__handle_action_delete_local("movie.mkv")

        self.assertEqual(200, response.status_code)
        self.assertEqual("Requested local delete for file 'movie.mkv'", response.body)


class TestControllerHandlerBulkCommand(unittest.TestCase):
    def setUp(self):
        self.mock_controller = MagicMock(spec=Controller)
        self.handler = ControllerHandler(self.mock_controller, MagicMock())

    def _mock_request(self, json_body):
        """Helper to mock the request object with a JSON body."""
        mock_request = MagicMock()
        mock_request.json = json_body
        return mock_request

    def _call_bulk_handler(self, json_body):
        """Helper to call the bulk handler with a mocked request."""
        with patch('web.handler.controller.request') as mock_request:
            mock_request.json = json_body
            # Access the private method via name mangling
            return self.handler._ControllerHandler__handle_bulk_command()

    def _setup_command_callback(self, success=True, error=None, error_code=400):
        """Setup mock controller to capture and respond to commands."""
        def side_effect(command):
            for callback in command.callbacks:
                if success:
                    callback.on_success()
                else:
                    callback.on_failure(error, error_code)

        self.mock_controller.queue_command.side_effect = side_effect

    # =========================================================================
    # Validation Tests
    # =========================================================================

    def test_missing_body_returns_400(self):
        response = self._call_bulk_handler(None)

        self.assertEqual(400, response.status_code)
        body = json.loads(response.body)
        self.assertIn("error", body)
        self.assertIn("body is required", body["error"])

    def test_invalid_json_returns_400(self):
        with patch('web.handler.controller.request') as mock_request:
            # Simulate JSON parsing error
            type(mock_request).json = property(
                lambda self: (_ for _ in ()).throw(ValueError("Invalid JSON"))
            )
            response = self.handler._ControllerHandler__handle_bulk_command()

        self.assertEqual(400, response.status_code)
        body = json.loads(response.body)
        self.assertIn("error", body)
        self.assertIn("Invalid JSON", body["error"])

    def test_missing_action_returns_400(self):
        response = self._call_bulk_handler({"files": ["file1"]})

        self.assertEqual(400, response.status_code)
        body = json.loads(response.body)
        self.assertIn("error", body)
        self.assertIn("Invalid action", body["error"])

    def test_invalid_action_returns_400(self):
        response = self._call_bulk_handler({
            "action": "invalid_action",
            "files": ["file1"]
        })

        self.assertEqual(400, response.status_code)
        body = json.loads(response.body)
        self.assertIn("error", body)
        self.assertIn("Invalid action", body["error"])
        # Should list valid actions
        self.assertIn("queue", body["error"])

    def test_missing_files_returns_400(self):
        response = self._call_bulk_handler({"action": "queue"})

        self.assertEqual(400, response.status_code)
        body = json.loads(response.body)
        self.assertIn("error", body)
        self.assertIn("files", body["error"])

    def test_empty_files_returns_400(self):
        response = self._call_bulk_handler({
            "action": "queue",
            "files": []
        })

        self.assertEqual(400, response.status_code)
        body = json.loads(response.body)
        self.assertIn("error", body)
        self.assertIn("files", body["error"])

    def test_files_not_array_returns_400(self):
        response = self._call_bulk_handler({
            "action": "queue",
            "files": "not_an_array"
        })

        self.assertEqual(400, response.status_code)
        body = json.loads(response.body)
        self.assertIn("error", body)
        self.assertIn("files must be an array", body["error"])

    def test_files_with_non_string_returns_400(self):
        response = self._call_bulk_handler({
            "action": "queue",
            "files": ["file1", 123, "file2"]
        })

        self.assertEqual(400, response.status_code)
        body = json.loads(response.body)
        self.assertIn("error", body)
        self.assertIn("strings", body["error"])

    def test_files_with_empty_string_returns_400(self):
        """Empty string file names should be rejected."""
        response = self._call_bulk_handler({
            "action": "queue",
            "files": ["file1", "", "file2"]
        })

        self.assertEqual(400, response.status_code)
        body = json.loads(response.body)
        self.assertIn("error", body)
        self.assertIn("non-empty", body["error"])

    def test_files_with_whitespace_only_returns_400(self):
        """Whitespace-only file names should be rejected."""
        response = self._call_bulk_handler({
            "action": "queue",
            "files": ["file1", "   ", "file2"]
        })

        self.assertEqual(400, response.status_code)
        body = json.loads(response.body)
        self.assertIn("error", body)
        self.assertIn("non-empty", body["error"])

    def test_too_many_files_returns_400(self):
        """Requests with more than MAX_BULK_FILES should be rejected."""
        max_files = ControllerHandler._MAX_BULK_FILES
        files = ["file{}".format(i) for i in range(max_files + 1)]

        response = self._call_bulk_handler({
            "action": "queue",
            "files": files
        })

        self.assertEqual(400, response.status_code)
        body = json.loads(response.body)
        self.assertIn("error", body)
        self.assertIn("Too many files", body["error"])
        self.assertIn(str(max_files), body["error"])

    def test_duplicate_files_are_deduplicated(self):
        """Duplicate file names should be processed only once."""
        self._setup_command_callback(success=True)

        response = self._call_bulk_handler({
            "action": "queue",
            "files": ["file1", "file2", "file1", "file3", "file2"]
        })

        self.assertEqual(200, response.status_code)
        body = json.loads(response.body)

        # Should only have 3 unique files
        self.assertEqual(3, len(body["results"]))
        self.assertEqual(3, body["summary"]["total"])
        self.assertEqual(3, body["summary"]["succeeded"])

        # Order should be preserved (first occurrence)
        result_files = [r["file"] for r in body["results"]]
        self.assertEqual(["file1", "file2", "file3"], result_files)

        # Controller should only receive 3 commands
        self.assertEqual(3, self.mock_controller.queue_command.call_count)

    def test_max_files_exactly_at_limit_succeeds(self):
        """Requests with exactly MAX_BULK_FILES should succeed."""
        self._setup_command_callback(success=True)
        max_files = ControllerHandler._MAX_BULK_FILES
        files = ["file{}".format(i) for i in range(max_files)]

        response = self._call_bulk_handler({
            "action": "queue",
            "files": files
        })

        self.assertEqual(200, response.status_code)
        body = json.loads(response.body)
        self.assertEqual(max_files, body["summary"]["total"])

    # =========================================================================
    # Success Tests
    # =========================================================================

    def test_queue_action_success(self):
        self._setup_command_callback(success=True)

        response = self._call_bulk_handler({
            "action": "queue",
            "files": ["file1", "file2"]
        })

        self.assertEqual(200, response.status_code)
        body = json.loads(response.body)

        # Check results
        self.assertEqual(2, len(body["results"]))
        self.assertEqual("file1", body["results"][0]["file"])
        self.assertTrue(body["results"][0]["success"])
        self.assertEqual("file2", body["results"][1]["file"])
        self.assertTrue(body["results"][1]["success"])

        # Check summary
        self.assertEqual(2, body["summary"]["total"])
        self.assertEqual(2, body["summary"]["succeeded"])
        self.assertEqual(0, body["summary"]["failed"])

        # Verify commands were queued
        self.assertEqual(2, self.mock_controller.queue_command.call_count)

    def test_stop_action_success(self):
        self._setup_command_callback(success=True)

        response = self._call_bulk_handler({
            "action": "stop",
            "files": ["file1"]
        })

        self.assertEqual(200, response.status_code)
        body = json.loads(response.body)
        self.assertEqual(1, body["summary"]["succeeded"])

        # Verify the command action is STOP
        command = self.mock_controller.queue_command.call_args[0][0]
        self.assertEqual(Controller.Command.Action.STOP, command.action)

    def test_extract_action_success(self):
        self._setup_command_callback(success=True)

        response = self._call_bulk_handler({
            "action": "extract",
            "files": ["file1"]
        })

        self.assertEqual(200, response.status_code)

        command = self.mock_controller.queue_command.call_args[0][0]
        self.assertEqual(Controller.Command.Action.EXTRACT, command.action)

    def test_delete_local_action_success(self):
        self._setup_command_callback(success=True)

        response = self._call_bulk_handler({
            "action": "delete_local",
            "files": ["file1"]
        })

        self.assertEqual(200, response.status_code)

        command = self.mock_controller.queue_command.call_args[0][0]
        self.assertEqual(Controller.Command.Action.DELETE_LOCAL, command.action)

    def test_delete_remote_action_success(self):
        self._setup_command_callback(success=True)

        response = self._call_bulk_handler({
            "action": "delete_remote",
            "files": ["file1"]
        })

        self.assertEqual(200, response.status_code)

        command = self.mock_controller.queue_command.call_args[0][0]
        self.assertEqual(Controller.Command.Action.DELETE_REMOTE, command.action)

    # =========================================================================
    # Failure Tests
    # =========================================================================

    def test_single_file_failure(self):
        self._setup_command_callback(success=False, error="File not found", error_code=404)

        response = self._call_bulk_handler({
            "action": "queue",
            "files": ["file1"]
        })

        self.assertEqual(200, response.status_code)
        body = json.loads(response.body)

        self.assertEqual(1, len(body["results"]))
        self.assertFalse(body["results"][0]["success"])
        self.assertEqual("File not found", body["results"][0]["error"])
        self.assertEqual(404, body["results"][0]["error_code"])

        self.assertEqual(1, body["summary"]["total"])
        self.assertEqual(0, body["summary"]["succeeded"])
        self.assertEqual(1, body["summary"]["failed"])

    def test_partial_failure(self):
        """Test that partial failures don't stop processing other files."""
        call_count = [0]

        def side_effect(command):
            call_count[0] += 1
            for callback in command.callbacks:
                if call_count[0] == 2:  # Second file fails
                    callback.on_failure("File not found", 404)
                else:
                    callback.on_success()

        self.mock_controller.queue_command.side_effect = side_effect

        response = self._call_bulk_handler({
            "action": "queue",
            "files": ["file1", "file2", "file3"]
        })

        self.assertEqual(200, response.status_code)
        body = json.loads(response.body)

        # All files should be processed
        self.assertEqual(3, len(body["results"]))

        # file1 succeeds
        self.assertTrue(body["results"][0]["success"])

        # file2 fails
        self.assertFalse(body["results"][1]["success"])
        self.assertEqual("File not found", body["results"][1]["error"])

        # file3 succeeds (continues despite file2 failure)
        self.assertTrue(body["results"][2]["success"])

        # Summary reflects partial failure
        self.assertEqual(3, body["summary"]["total"])
        self.assertEqual(2, body["summary"]["succeeded"])
        self.assertEqual(1, body["summary"]["failed"])

    def test_all_files_fail(self):
        self._setup_command_callback(success=False, error="Error", error_code=500)

        response = self._call_bulk_handler({
            "action": "queue",
            "files": ["file1", "file2"]
        })

        self.assertEqual(200, response.status_code)
        body = json.loads(response.body)

        self.assertEqual(2, body["summary"]["total"])
        self.assertEqual(0, body["summary"]["succeeded"])
        self.assertEqual(2, body["summary"]["failed"])

    # =========================================================================
    # Response Format Tests
    # =========================================================================

    def test_response_content_type_is_json(self):
        self._setup_command_callback(success=True)

        response = self._call_bulk_handler({
            "action": "queue",
            "files": ["file1"]
        })

        self.assertEqual("application/json", response.content_type)

    def test_results_preserve_file_order(self):
        self._setup_command_callback(success=True)

        files = ["zebra", "alpha", "middle"]
        response = self._call_bulk_handler({
            "action": "queue",
            "files": files
        })

        body = json.loads(response.body)
        result_files = [r["file"] for r in body["results"]]
        self.assertEqual(files, result_files)

    # =========================================================================
    # Timeout Tests
    # =========================================================================

    def test_timeout_returns_504_error(self):
        """Test that commands that don't complete in time return 504 timeout error."""
        def slow_side_effect(command):
            # Don't call the callback - simulate a timeout
            pass

        self.mock_controller.queue_command.side_effect = slow_side_effect

        # Override the timeout to a very short value for testing
        original_timeout = ControllerHandler._BULK_TIMEOUT_PER_FILE
        ControllerHandler._BULK_TIMEOUT_PER_FILE = 0.1

        try:
            response = self._call_bulk_handler({
                "action": "queue",
                "files": ["file1"]
            })

            self.assertEqual(200, response.status_code)
            body = json.loads(response.body)

            self.assertEqual(1, len(body["results"]))
            self.assertFalse(body["results"][0]["success"])
            self.assertEqual(504, body["results"][0]["error_code"])
            self.assertIn("timed out", body["results"][0]["error"])

            self.assertEqual(1, body["summary"]["failed"])
            self.assertEqual(0, body["summary"]["succeeded"])
        finally:
            ControllerHandler._BULK_TIMEOUT_PER_FILE = original_timeout

    def test_wait_with_timeout_returns_true_on_completion(self):
        """Test that wait() returns True when the event is set within timeout."""
        callback = WebResponseActionCallback()
        callback.on_success()

        result = callback.wait(timeout=1.0)

        self.assertTrue(result)

    def test_wait_with_timeout_returns_false_on_timeout(self):
        """Test that wait() returns False when timeout expires."""
        callback = WebResponseActionCallback()
        # Don't set the event

        result = callback.wait(timeout=0.01)

        self.assertFalse(result)

    # =========================================================================
    # Performance Tests
    # =========================================================================

    def test_bulk_100_files_performance(self):
        """Test that 100 files can be processed efficiently."""
        import time

        self._setup_command_callback(success=True)

        files = ["file{}".format(i) for i in range(100)]

        start = time.time()
        response = self._call_bulk_handler({
            "action": "queue",
            "files": files
        })
        elapsed = time.time() - start

        self.assertEqual(200, response.status_code)
        body = json.loads(response.body)

        self.assertEqual(100, body["summary"]["total"])
        self.assertEqual(100, body["summary"]["succeeded"])

        # Should complete in under 1 second (mocked controller is instant)
        self.assertLess(elapsed, 1.0, "100 files should process in under 1 second")

    def test_bulk_500_files_performance(self):
        """Test that 500 files can be processed efficiently."""
        import time

        self._setup_command_callback(success=True)

        files = ["file{}".format(i) for i in range(500)]

        start = time.time()
        response = self._call_bulk_handler({
            "action": "queue",
            "files": files
        })
        elapsed = time.time() - start

        self.assertEqual(200, response.status_code)
        body = json.loads(response.body)

        self.assertEqual(500, body["summary"]["total"])
        self.assertEqual(500, body["summary"]["succeeded"])

        # Should complete in under 2 seconds (mocked controller is instant)
        self.assertLess(elapsed, 2.0, "500 files should process in under 2 seconds")

    def test_parallel_queuing_batches_commands(self):
        """Test that all commands are queued before waiting for callbacks."""
        queued_times = []
        callback_times = []

        def side_effect(command):
            import time
            queued_times.append(time.time())
            # Small delay to simulate controller processing
            time.sleep(0.001)
            for callback in command.callbacks:
                callback.on_success()
            callback_times.append(time.time())

        self.mock_controller.queue_command.side_effect = side_effect

        files = ["file1", "file2", "file3"]
        self._call_bulk_handler({
            "action": "queue",
            "files": files
        })

        # All files should have been queued
        self.assertEqual(3, len(queued_times))

        # With parallel queuing, all commands are queued first,
        # then callbacks are waited on. In the mocked scenario,
        # the callbacks are triggered immediately, so the order
        # should still show all commands were processed.
        self.assertEqual(3, self.mock_controller.queue_command.call_count)


    def _capture_bulk_commands(self, error=None, error_code=400):
        captured = []

        def side_effect(command):
            captured.append(command)
            for callback in command.callbacks:
                if error is None:
                    callback.on_success()
                else:
                    callback.on_failure(error, error_code)

        self.mock_controller.queue_command.side_effect = side_effect
        return captured

    def test_bulk_queue_release_unverified_sets_flag_on_each_command(self):
        captured = self._capture_bulk_commands()
        response = self._call_bulk_handler({
            "action": "queue", "files": ["file1", "file2"], "release_unverified": True
        })
        self.assertEqual(200, response.status_code)
        self.assertEqual(2, len(captured))
        self.assertTrue(all(c.release_unverified is True for c in captured))

    def test_bulk_queue_without_release_unverified_defaults_false(self):
        captured = self._capture_bulk_commands()
        self._call_bulk_handler({"action": "queue", "files": ["file1"]})
        self.assertIs(False, captured[0].release_unverified)

    def test_bulk_release_unverified_must_be_boolean(self):
        self._capture_bulk_commands()
        response = self._call_bulk_handler({
            "action": "queue", "files": ["file1"], "release_unverified": "yes"
        })
        self.assertEqual(400, response.status_code)
        self.assertEqual({"error": "release_unverified must be a boolean"}, json.loads(response.body))
        self.mock_controller.queue_command.assert_not_called()

    def test_bulk_release_unverified_only_valid_for_queue(self):
        self._capture_bulk_commands()
        response = self._call_bulk_handler({
            "action": "stop", "files": ["file1"], "release_unverified": True
        })
        self.assertEqual(400, response.status_code)
        self.assertEqual({"error": "release_unverified is only valid for action queue"},
                         json.loads(response.body))
        self.mock_controller.queue_command.assert_not_called()

    def test_bulk_per_file_428_reaches_client(self):
        self._capture_bulk_commands("Completion could not be verified: Sonarr unavailable", 428)
        response = self._call_bulk_handler({"action": "queue", "files": ["file1"]})
        body = json.loads(response.body)
        self.assertEqual(428, body["results"][0]["error_code"])
        self.assertEqual("Completion could not be verified: Sonarr unavailable", body["results"][0]["error"])
        self.assertFalse(body["results"][0]["success"])

    # =========================================================================
    # Refusal kind (error_kind) Tests
    # =========================================================================

    def _refuse_with_kind(self, kind, error, error_code):
        """The controller sets refusal_kind on the command before its callback fails."""
        def side_effect(command):
            command.refusal_kind = kind
            for callback in command.callbacks:
                callback.on_failure(error, error_code)

        self.mock_controller.queue_command.side_effect = side_effect
        response = self._call_bulk_handler({"action": "queue", "files": ["file1"]})
        self.assertEqual(200, response.status_code)
        return json.loads(response.body)["results"][0]

    def test_bulk_collision_refusal_carries_error_kind(self):
        error = "file1 already exists in the downloads folder; move or delete it to download again"
        result = self._refuse_with_kind("collision", error, 409)
        self.assertEqual({"file": "file1", "success": False, "error": error,
                          "error_code": 409, "error_kind": "collision"}, result)

    def test_bulk_busy_refusal_carries_error_kind(self):
        error = "File 'file1' has an operation in progress (delete); retry shortly"
        result = self._refuse_with_kind("busy", error, 409)
        self.assertEqual({"file": "file1", "success": False, "error": error,
                          "error_code": 409, "error_kind": "busy"}, result)

    def test_bulk_staging_unavailable_refusal_carries_error_kind(self):
        result = self._refuse_with_kind("staging_unavailable", "paused", 503)
        self.assertEqual({"file": "file1", "success": False, "error": "paused",
                          "error_code": 503, "error_kind": "staging_unavailable"}, result)

    def test_bulk_completion_pending_refusal_carries_error_kind(self):
        error = "Completion not verified yet: Still checking Sonarr's queue. Try again in a moment."
        result = self._refuse_with_kind("completion_pending", error, 428)
        self.assertEqual({"file": "file1", "success": False, "error": error,
                          "error_code": 428, "error_kind": "completion_pending"}, result)

    def test_bulk_refusal_without_kind_has_no_error_kind(self):
        result = self._refuse_with_kind(None, "conflict", 409)
        self.assertEqual({"file": "file1", "success": False, "error": "conflict",
                          "error_code": 409}, result)

    def test_bulk_refusal_unknown_kind_is_dropped(self):
        for kind in ("x<script>", 409, ["collision"], object()):
            with self.subTest(kind=repr(kind)):
                result = self._refuse_with_kind(kind, "conflict", 409)
                self.assertNotIn("error_kind", result)
                self.assertEqual(409, result["error_code"])


class TestControllerHandlerRateLimit(unittest.TestCase):
    """Rate limit integration tests for bulk endpoint using the decorator pattern."""

    def setUp(self):
        self.mock_controller = MagicMock(spec=Controller)
        self.handler = ControllerHandler(self.mock_controller, MagicMock())
        self._setup_command_callback(success=True)
        self._time_patcher = patch('web.rate_limit.time')
        self._mock_time = self._time_patcher.start()
        self._mock_time.time.return_value = 1000.0
        # Create a rate-limited wrapper matching add_routes() config
        self._rate_limited_bulk = rate_limit(
            max_requests=10, window_seconds=60.0, logger=MagicMock()
        )(self.handler._ControllerHandler__handle_bulk_command)

    def tearDown(self):
        self._time_patcher.stop()

    def _setup_command_callback(self, success=True, error=None, error_code=400):
        """Setup mock controller to capture and respond to commands."""
        def side_effect(command):
            for callback in command.callbacks:
                if success:
                    callback.on_success()
                else:
                    callback.on_failure(error, error_code)
        self.mock_controller.queue_command.side_effect = side_effect

    def _call_bulk_handler(self, body):
        with patch('web.handler.controller.request') as mock_req:
            mock_req.json = body
            return self._rate_limited_bulk()

    def test_rate_limit_allows_requests_under_limit(self):
        """Requests under the rate limit should succeed."""
        # Make requests up to the limit (10)
        for i in range(10):
            response = self._call_bulk_handler({
                "action": "queue",
                "files": ["file{}".format(i)]
            })
            self.assertEqual(200, response.status_code)

    def test_rate_limit_blocks_requests_over_limit(self):
        """Requests exceeding the rate limit should return 429."""
        # Make requests up to the limit
        for i in range(10):
            response = self._call_bulk_handler({
                "action": "queue",
                "files": ["file{}".format(i)]
            })
            self.assertEqual(200, response.status_code)

        # Next request should be rate limited
        response = self._call_bulk_handler({
            "action": "queue",
            "files": ["one_more_file"]
        })

        self.assertEqual(429, response.status_code)
        body = json.loads(response.body)
        self.assertIn("error", body)
        self.assertIn("Rate limit", body["error"])

    def test_rate_limit_resets_after_window(self):
        """Rate limit should reset after the time window expires."""
        self._setup_command_callback(success=True)

        # Exhaust the rate limit (setUp already freezes time at 1000.0)
        for i in range(10):
            response = self._call_bulk_handler({
                "action": "queue", "files": ["file{}".format(i)]
            })
            self.assertEqual(200, response.status_code)

        # Verify rate limited
        response = self._call_bulk_handler({
            "action": "queue", "files": ["blocked"]
        })
        self.assertEqual(429, response.status_code)

        # Advance past the window
        self._mock_time.time.return_value = 1061.0

        # Should work again
        response = self._call_bulk_handler({
            "action": "queue", "files": ["allowed"]
        })
        self.assertEqual(200, response.status_code)

    def test_rate_limit_response_content_type_is_json(self):
        """Rate limit error response should have JSON content type."""
        # Exhaust the rate limit
        for i in range(10):
            self._call_bulk_handler({
                "action": "queue",
                "files": ["file{}".format(i)]
            })

        # Rate limited response
        response = self._call_bulk_handler({
            "action": "queue",
            "files": ["blocked"]
        })

        self.assertEqual(429, response.status_code)
        self.assertEqual("application/json", response.content_type)


class TestControllerHandlerPathTraversal(unittest.TestCase):
    """Tests for path traversal guard on file-destructive endpoints."""

    def setUp(self):
        self.mock_controller = MagicMock(spec=Controller)
        self.handler = ControllerHandler(self.mock_controller, MagicMock(), local_path="/tmp/test_downloads")

    def _setup_success_callback(self):
        """Setup mock controller to call on_success synchronously."""
        def side_effect(command):
            for callback in command.callbacks:
                callback.on_success()
        self.mock_controller.queue_command.side_effect = side_effect

    def _call_bulk_handler(self, json_body):
        """Helper to call the bulk handler with a mocked request."""
        with patch('web.handler.controller.request') as mock_request:
            mock_request.json = json_body
            return self.handler._ControllerHandler__handle_bulk_command()

    def test_delete_local_traversal_returns_400(self):
        """Path traversal in delete_local should return 400 before queuing."""
        response = self.handler._ControllerHandler__handle_action_delete_local("../../etc/passwd")

        self.assertEqual(400, response.status_code)
        self.assertIn("Invalid file path", response.body)
        self.mock_controller.queue_command.assert_not_called()

    def test_delete_remote_traversal_returns_400(self):
        """Path traversal in delete_remote should return 400 before queuing."""
        response = self.handler._ControllerHandler__handle_action_delete_remote("../../etc/passwd")

        self.assertEqual(400, response.status_code)
        self.assertIn("Invalid file path", response.body)
        self.mock_controller.queue_command.assert_not_called()

    def test_extract_traversal_returns_400(self):
        """Path traversal in extract should return 400 before queuing."""
        response = self.handler._ControllerHandler__handle_action_extract("../../etc/passwd")

        self.assertEqual(400, response.status_code)
        self.assertIn("Invalid file path", response.body)
        self.mock_controller.queue_command.assert_not_called()

    def test_traversal_response_contains_no_path_details(self):
        """400 response body must not leak any filesystem path information."""
        response = self.handler._ControllerHandler__handle_action_delete_local("../../etc/passwd")

        body = response.body
        self.assertNotIn("/etc", body)
        self.assertNotIn("/passwd", body)
        self.assertNotIn("/tmp", body)
        self.assertNotIn("/downloads", body)
        self.assertNotIn("test_downloads", body)

    def test_normal_filename_passes_through(self):
        """Normal filename should pass through to existing logic."""
        self._setup_success_callback()

        response = self.handler._ControllerHandler__handle_action_delete_local("movie.mkv")

        self.assertEqual(200, response.status_code)
        self.mock_controller.queue_command.assert_called_once()

    def test_subdirectory_filename_passes_through(self):
        """Filename with safe subdirectory should pass through."""
        self._setup_success_callback()

        response = self.handler._ControllerHandler__handle_action_delete_local("subdir/movie.mkv")

        self.assertEqual(200, response.status_code)
        self.mock_controller.queue_command.assert_called_once()

    def test_bulk_delete_local_traversal_rejected(self):
        """Bulk delete_local with traversal filename should get per-file error."""
        self._setup_success_callback()

        response = self._call_bulk_handler({
            "action": "delete_local",
            "files": ["../../etc/passwd", "good.mkv"]
        })

        self.assertEqual(200, response.status_code)
        body = json.loads(response.body)

        # First file (traversal) should fail
        self.assertFalse(body["results"][0]["success"])
        self.assertIn("Invalid file path", body["results"][0]["error"])

        # Second file (normal) should succeed
        self.assertTrue(body["results"][1]["success"])

        # Controller should only have been called for the good file
        self.assertEqual(1, self.mock_controller.queue_command.call_count)

    def test_bulk_extract_traversal_rejected(self):
        """Bulk extract with traversal filename should get per-file error."""
        self._setup_success_callback()

        response = self._call_bulk_handler({
            "action": "extract",
            "files": ["../../etc/passwd", "good.mkv"]
        })

        self.assertEqual(200, response.status_code)
        body = json.loads(response.body)

        # First file (traversal) should fail
        self.assertFalse(body["results"][0]["success"])
        self.assertIn("Invalid file path", body["results"][0]["error"])

        # Second file (normal) should succeed
        self.assertTrue(body["results"][1]["success"])

    def test_bulk_queue_traversal_not_rejected(self):
        """Bulk queue with traversal filename should NOT be rejected (not path-destructive)."""
        self._setup_success_callback()

        response = self._call_bulk_handler({
            "action": "queue",
            "files": ["../../etc/passwd"]
        })

        self.assertEqual(200, response.status_code)
        body = json.loads(response.body)

        # queue is not path-guarded — should succeed
        self.assertTrue(body["results"][0]["success"])
        self.mock_controller.queue_command.assert_called_once()


class TestControllerHandlerStagedActions(unittest.TestCase):
    """Delete staged copy and Dismiss notice routes and bulk actions."""

    def setUp(self):
        self.mock_controller = MagicMock(spec=Controller)
        self.handler = ControllerHandler(self.mock_controller, MagicMock(), local_path="/tmp/test_downloads")

    def _capture(self, error=None, error_code=400):
        captured = []

        def side_effect(command):
            captured.append(command)
            for callback in command.callbacks:
                if error is None:
                    callback.on_success()
                else:
                    callback.on_failure(error, error_code)

        self.mock_controller.queue_command.side_effect = side_effect
        return captured

    def _call_bulk_handler(self, json_body):
        with patch('web.handler.controller.request') as mock_request:
            mock_request.json = json_body
            return self.handler._ControllerHandler__handle_bulk_command()

    def test_routes_registered(self):
        web_app = MagicMock()
        self.handler.add_routes(web_app)
        delete_paths = [c.args[0] for c in web_app.add_delete_handler.call_args_list]
        post_paths = [c.args[0] for c in web_app.add_post_handler.call_args_list]
        self.assertIn("/server/command/delete_staged/<file_name>", delete_paths)
        self.assertIn("/server/command/dismiss_notice/<file_name>", post_paths)

    def test_delete_staged_queues_action_for_unquoted_name(self):
        captured = self._capture()
        response = self.handler._ControllerHandler__handle_action_delete_staged("My%20Show")
        self.assertEqual(200, response.status_code)
        self.assertEqual(1, len(captured))
        self.assertEqual(Controller.Command.Action.DELETE_STAGED, captured[0].action)
        self.assertEqual("My Show", captured[0].filename)

    def test_delete_staged_failure_returns_callback_code(self):
        self._capture("File 'Show' has an operation in progress (publish); retry shortly", 409)
        response = self.handler._ControllerHandler__handle_action_delete_staged("Show")
        self.assertEqual(409, response.status_code)

    def test_delete_staged_traversal_returns_400(self):
        response = self.handler._ControllerHandler__handle_action_delete_staged("../../etc/passwd")
        self.assertEqual(400, response.status_code)
        self.mock_controller.queue_command.assert_not_called()

    def test_dismiss_notice_queues_action(self):
        captured = self._capture()
        response = self.handler._ControllerHandler__handle_action_dismiss_notice("Movie.mkv")
        self.assertEqual(200, response.status_code)
        self.assertEqual(Controller.Command.Action.DISMISS_NOTICE, captured[0].action)
        self.assertEqual("Movie.mkv", captured[0].filename)

    def test_bulk_delete_staged_and_dismiss_notice(self):
        for action_name, action in (("delete_staged", Controller.Command.Action.DELETE_STAGED),
                                    ("dismiss_notice", Controller.Command.Action.DISMISS_NOTICE)):
            with self.subTest(action_name):
                captured = self._capture()
                response = self._call_bulk_handler({"action": action_name, "files": ["a", "b"]})
                self.assertEqual(200, response.status_code)
                self.assertEqual(2, len(captured))
                self.assertTrue(all(c.action == action for c in captured))

    def test_bulk_unknown_action_still_refused(self):
        response = self._call_bulk_handler({"action": "delete_everything", "files": ["a"]})
        self.assertEqual(400, response.status_code)

    def test_delete_staged_is_guarded(self):
        self.assertIn(Controller.Command.Action.DELETE_STAGED, ControllerHandler._GUARDED_ACTIONS)

    def test_bulk_delete_staged_traversal_rejected(self):
        self._capture()
        response = self._call_bulk_handler({"action": "delete_staged", "files": ["../../etc/passwd", "good"]})
        body = json.loads(response.body)
        self.assertFalse(body["results"][0]["success"])
        self.assertEqual(400, body["results"][0]["error_code"])
        self.assertTrue(body["results"][1]["success"])
        self.assertEqual(1, self.mock_controller.queue_command.call_count)
