"""
Controller-level scenarios for staged transfers, for tests only.

StagedScenarioBase runs a real Controller with a real ModelBuilder on a
temporary downloads folder. lftp, the scan processes and the file operation
processes are mocked; every cycle is fed with real scans of the temporary
folders: the downloads listing from a LocalScanner, the staged listing from a
StagedScanner, and a seedbox listing the test declares. The harness controls
the wall clock the model pipeline reads and the monotonic clock the staged
publisher reads, so scan start times, release marks and retry spacing are
ordered exactly as a test says.

The application's two save callbacks are given as two recording callables
that write the controller state to a real file (outside the downloads
folder): persist_callback (the ordinary save) and strict_persist_callback
(the durable save that gates a publication). A test makes either fail by
setting fail_ordinary or fail_strict (True, or a callable answering per call).

Production code never imports this module.
"""

import contextlib
import os
import shutil
import tempfile
from collections import OrderedDict
from datetime import datetime, timedelta
from typing import Dict, Optional, Union
from unittest.mock import ANY, MagicMock, patch

from common import Constants, Status
from controller import Controller
from controller.controller_persist import ControllerPersist
from controller.model_builder import ModelBuilder
from controller.model_pipeline import ModelPipeline
from controller.scan import LocalScanner, ScannerError, ScannerResult, StagedScanner
from controller.webhook_manager import WebhookManager
from lftp import LftpJobStatus
from model import ModelFile
from system import SystemFile
from tests.unittests.test_controller.base import BaseControllerTestCase
from tests.unittests.test_controller.staging_support import seed_staged, staged_path

_CLOCK_START = datetime(2026, 1, 1, 12, 0, 0)
_MONO_START = 1000.0
# Each cycle moves the publisher's monotonic clock past its 10-second spacing
# between two unsuccessful checks of the same release.
_MONO_STEP = 11.0
_PRIVATE_MODE = 0o700

Files = Union[int, Dict[str, int]]


def _tree(name: str, files: Files) -> SystemFile:
    """A SystemFile for name: a file of size files, or a folder of path -> size."""
    if isinstance(files, int):
        return SystemFile(name, files, False)
    root = SystemFile(name, sum(files.values()), True)
    folders = {"": root}
    for rel in sorted(files):
        parts = rel.split("/")
        parent = root
        prefix = ""
        for part in parts[:-1]:
            prefix = prefix + part + "/"
            if prefix not in folders:
                size = sum(s for r, s in files.items() if r.startswith(prefix))
                folder = SystemFile(part, size, True)
                parent.add_child(folder)
                folders[prefix] = folder
            parent = folders[prefix]
        parent.add_child(SystemFile(parts[-1], files[rel], False))
    return root


class StagedScenarioBase(BaseControllerTestCase):
    """Real Controller, real ModelBuilder, real scans of a temporary downloads folder; lftp mocked."""

    def setUp(self):
        super().setUp()
        self.patcher_mb.stop()
        # The base tearDown stops this patcher again; give it something to stop.
        self.patcher_mb = patch("controller.controller.ModelBuilder", ModelBuilder)
        self.patcher_mb.start()

        self.tmp = tempfile.mkdtemp(prefix="staged-scenario-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.state_dir = tempfile.mkdtemp(prefix="staged-state-")
        self.addCleanup(shutil.rmtree, self.state_dir, True)
        self.state_path = os.path.join(self.state_dir, "controller.persist")
        self.dl = self.tmp
        self.mock_context.config.lftp.local_path = self.dl
        self.mock_context.config.autodelete.enabled = True
        self.mock_context.config.autodelete.dry_run = False
        # Long delay: no Timer fires by itself; every firing is driven by _fire.
        self.mock_context.config.autodelete.delay_seconds = 3600
        self.mock_context.status = Status()
        self.mock_file_op_manager.get_active_extracting_file_names.return_value = []
        self.wm = WebhookManager(self.mock_context)

        self.fail_ordinary = False
        self.fail_strict = False
        self.saves = []
        self.persist_callback = MagicMock(side_effect=self._ordinary_save)
        self.strict_persist_callback = MagicMock(side_effect=self._strict_save)

        self._clock = _CLOCK_START
        clock_patch = patch.object(ModelPipeline, "_wall_clock_now", create=True,
                                   new=MagicMock(side_effect=lambda: self._clock))
        clock_patch.start()
        self.addCleanup(clock_patch.stop)
        self._mono = _MONO_START
        mono_patch = patch("controller.staged_publish._monotonic", new=lambda: self._mono)
        mono_patch.start()
        self.addCleanup(mono_patch.stop)
        pipeline_mono_patch = patch("controller.model_pipeline._monotonic", create=True, new=lambda: self._mono)
        pipeline_mono_patch.start()
        self.addCleanup(pipeline_mono_patch.stop)

        self._remote_listing: "OrderedDict[str, SystemFile]" = OrderedDict()
        self._job_names = []
        self.staged_feeds = []
        self._build()

    def tearDown(self):
        self._cancel_timers()
        super().tearDown()

    # --- saves ---------------------------------------------------------------

    def _ordinary_save(self):
        self.saves.append("ordinary")
        fail = self.fail_ordinary() if callable(self.fail_ordinary) else self.fail_ordinary
        if fail:
            raise OSError("disk full")
        self.persist.to_file(self.state_path)

    def _strict_save(self):
        self.saves.append("strict")
        fail = self.fail_strict() if callable(self.fail_strict) else self.fail_strict
        if fail:
            raise OSError("disk full")
        self.persist.to_file(self.state_path, strict_dir_fsync=True)

    def _save_state(self):
        """Write the current state as the application would."""
        self.persist.to_file(self.state_path)

    # --- controller lifecycle ------------------------------------------------

    def _cancel_timers(self):
        controller = getattr(self, "controller", None)
        if controller is None:
            return
        pending = getattr(controller, "_Controller__pending_auto_deletes", {})
        for timer in list(pending.values()):
            timer.cancel()
        pending.clear()

    def _build(self, strict: bool = True, persist: Optional[ControllerPersist] = None):
        """Build a controller on persist (default: the current one) and mark it started."""
        self._cancel_timers()
        if persist is not None:
            self.persist = persist
        kwargs = {"persist_callback": self.persist_callback}
        if strict:
            kwargs["strict_persist_callback"] = self.strict_persist_callback
        self.controller = Controller(
            context=self.mock_context,
            persist=self.persist,
            webhook_manager=self.wm,
            **kwargs,
        )
        self.controller._Controller__started = True
        self.mock_scan_manager.pop_latest_results.return_value = (None, None, None)
        self.mock_scan_manager.pop_latest_staged_result.return_value = None
        self.mock_lftp_manager.status.side_effect = self._statuses
        self.mock_lftp_manager.submitted_unobserved_file_names.return_value = []
        self.mock_file_op_manager.pop_extract_statuses.return_value = None
        self.mock_file_op_manager.pop_completed_extractions.return_value = []
        builder = self.controller._Controller__model_builder
        original = builder.set_staged

        def _spy(entries):
            self.staged_feeds.append(dict(entries))
            return original(entries)
        builder.set_staged = _spy
        return self.controller

    def _rebuild(self, strict: bool = True):
        """A new controller on the state in memory (no crash)."""
        return self._build(strict=strict)

    def _restart(self, strict: bool = True):
        """A new process: lftp starts empty and the state is read back from the saved file."""
        self._job_names = []
        loaded = ControllerPersist.from_file(self.state_path)
        return self._build(strict=strict, persist=loaded)

    def _set_downloads(self, path: str):
        self.dl = path
        self.mock_context.config.lftp.local_path = path

    # --- seedbox, lftp and disk ----------------------------------------------

    def _remote(self, name: str, files: Files):
        """Declare name in the seedbox listing: a size for a file, a path -> size map for a folder."""
        self._remote_listing[name] = _tree(name, files)

    def _remote_gone(self, name: str):
        self._remote_listing.pop(name, None)

    def _remote_files(self):
        return list(self._remote_listing.values())

    def _jobs(self, *names: str):
        """The names lftp lists as running jobs from now on."""
        self._job_names = list(names)

    def _is_dir(self, name: str) -> bool:
        if name in self._remote_listing:
            return self._remote_listing[name].is_dir
        record = self.persist.ownership_get(name)
        return bool(record and record["is_dir"])

    def _statuses(self):
        statuses = []
        for i, name in enumerate(self._job_names):
            job_type = LftpJobStatus.Type.MIRROR if self._is_dir(name) else LftpJobStatus.Type.PGET
            statuses.append(LftpJobStatus(i + 1, job_type, LftpJobStatus.State.RUNNING, name, ""))
        return statuses

    def _path(self, rel: str) -> str:
        return os.path.join(self.dl, *rel.split("/"))

    def _write(self, path: str, data):
        if isinstance(data, int):
            data = b"x" * data
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(data)
        return path

    def _place(self, rel: str, data=b"x" * 10):
        """Write into the downloads folder by hand; data is bytes or a size."""
        return self._write(self._path(rel), data)

    def _unplace(self, rel: str):
        path = self._path(rel)
        if os.path.isdir(path) and not os.path.islink(path):
            shutil.rmtree(path)
        else:
            os.remove(path)

    def _seed(self, name: str, is_dir: Optional[bool] = None, phase: str = "transferring",
              held_reason: Optional[str] = None, pending_files: Optional[dict] = None,
              record_id: Optional[str] = None) -> str:
        """A staging record for name with an empty record folder (phases transferring and
        publishing); the state is saved. Returns the record id."""
        if is_dir is None:
            is_dir = self._is_dir(name)
        rid = seed_staged(self.persist, self.dl, name, is_dir, phase=phase, held_reason=held_reason,
                          pending_files=pending_files, record_id=record_id)
        release = staged_path(self.dl, rid, name)
        if os.path.isdir(release) and not os.path.islink(release):
            shutil.rmtree(release)
        elif os.path.lexists(release):
            os.remove(release)
        self._save_state()
        return rid

    def _record_dir(self, name: str) -> str:
        rid = self.persist.ownership_id(name)
        assert rid is not None, "no record for {}".format(name)
        return staged_path(self.dl, rid)

    def _ensure_record_dir(self, name: str) -> str:
        root = os.path.join(self.dl, Constants.TRANSFER_STAGING_DIR_NAME)
        record_dir = self._record_dir(name)
        for path in (root, record_dir):
            if not os.path.isdir(path):
                os.makedirs(path)
                os.chmod(path, _PRIVATE_MODE)
        return record_dir

    def _staged_file(self, name: str, rel: Optional[str] = None) -> str:
        """The final path of name (or of rel below it) in its staging folder."""
        record_dir = self._record_dir(name)
        if rel is None or rel == name:
            return os.path.join(record_dir, name)
        return os.path.join(record_dir, name, *rel.split("/"))

    def _stage(self, name: str, files: Files):
        """Write the release into its staging folder under final names, as lftp leaves it."""
        record_dir = self._ensure_record_dir(name)
        if isinstance(files, int):
            path = os.path.join(record_dir, name)
            self._write(path, files)
            if os.path.lexists(path + Constants.LFTP_TEMP_FILE_SUFFIX):
                os.remove(path + Constants.LFTP_TEMP_FILE_SUFFIX)
            return
        for rel, size in files.items():
            path = os.path.join(record_dir, name, *rel.split("/"))
            self._write(path, size)
            if os.path.lexists(path + Constants.LFTP_TEMP_FILE_SUFFIX):
                os.remove(path + Constants.LFTP_TEMP_FILE_SUFFIX)

    def _stage_partial(self, name: str, rel: str, size: int):
        """An lftp temp file of size bytes for rel (name itself for a single-file release)."""
        self._ensure_record_dir(name)
        return self._write(self._staged_file(name, rel) + Constants.LFTP_TEMP_FILE_SUFFIX, size)

    # --- scans and cycles ----------------------------------------------------

    def _tick(self, seconds: float = 1):
        """Move the harness wall clock forward, and the publisher's monotonic clock with it."""
        self._clock = self._clock + timedelta(seconds=seconds)
        self._mono += _MONO_STEP

    def _scan_local(self):
        files, _, _ = LocalScanner(self.dl, use_temp_file=True).scan()
        return files

    def _scan_staged(self):
        files, _, _ = StagedScanner(self.dl).scan()
        return files

    def _staged_result(self, offset: float = 0):
        """A real staged scan stamped offset seconds from the current clock, made as the scanner
        process makes it: a recoverable scanner error is a failed result, and good and failed
        results carry the harness monotonic clock as their scan start."""
        stamp = self._clock + timedelta(seconds=offset)
        try:
            files = self._scan_staged()
        except ScannerError as e:
            if not e.recoverable:
                raise
            result = ScannerResult(timestamp=stamp, files=[], failed=True, error_message=str(e))
        else:
            result = ScannerResult(timestamp=stamp, files=files)
        result.monotonic_start = self._mono
        return result

    @contextlib.contextmanager
    def _display_scan_failing_for(self, name: str, error: Optional[Exception] = None):
        """Within the block, the staged scanner's scan of name's record folder raises error
        (default PermissionError); every other scan is real. The publisher reads staging
        through its own chain and is not affected."""
        from system import SystemScanner as RealScanner
        real_scan = RealScanner.scan

        def scan(this):
            record_id = self.persist.ownership_id(name)
            if record_id is not None and os.path.basename(this.path_to_scan) == record_id:
                if error is not None:
                    raise error
                raise PermissionError(13, "Permission denied", this.path_to_scan)
            return real_scan(this)

        with patch("controller.scan.staged_scanner.SystemScanner.scan", autospec=True, side_effect=scan):
            yield

    def _result(self, spec, real_scan):
        """None for False/None, a scan stamped now for True, a result as given, files stamped now for a list,
        a {name: size} map stamped now."""
        if spec is None or spec is False:
            return None
        if spec is True:
            return ScannerResult(timestamp=self._clock, files=real_scan())
        if isinstance(spec, ScannerResult):
            return spec
        if isinstance(spec, dict):
            return ScannerResult(timestamp=self._clock,
                                 files=[SystemFile(name, size, False) for name, size in spec.items()])
        return ScannerResult(timestamp=self._clock, files=list(spec))

    def _cycle(self, staged_scan=True, active_scan=None, local_scan=True, remote_scan=True):
        """One controller cycle, fed with real scans made after a clock tick.

        local_scan False feeds no downloads-folder result (a slow scanner);
        staged_scan False feeds no staged result. active_scan is a result, a
        {name: size} map stamped now, or None.
        """
        self._tick()
        remote = self._result(remote_scan, self._remote_files)
        local = self._result(local_scan, self._scan_local)
        if staged_scan is True:
            staged = self._staged_result()
        else:
            staged = self._result(staged_scan, self._scan_staged)
        active = self._result(active_scan, list)
        self.mock_scan_manager.pop_latest_results.return_value = (remote, local, active)
        self.mock_scan_manager.pop_latest_staged_result.return_value = staged
        try:
            self.controller.process()
        finally:
            self.mock_scan_manager.pop_latest_results.return_value = (None, None, None)
            self.mock_scan_manager.pop_latest_staged_result.return_value = None

    def _cycles(self, count: int, **kwargs):
        for _ in range(count):
            self._cycle(**kwargs)

    def _until_published(self, name: str, limit: int = 8, **kwargs) -> int:
        """Cycle until name's record is complete; returns the number of cycles run."""
        for i in range(limit):
            self._cycle(**kwargs)
            if self._own().is_complete(name):
                return i + 1
        self.fail("'{}' was not published within {} cycles".format(name, limit))

    # --- model, records and commands -----------------------------------------

    def _own(self):
        return self.controller._Controller__ownership

    def _model(self):
        return self.controller._Controller__model

    def _row(self, name: str) -> ModelFile:
        return self._model().get_file(name)

    def _has_row(self, name: str) -> bool:
        return name in self._model().get_file_names()

    def _state(self, name: str):
        return self._row(name).state

    def _put_model_file(self, name: str, remote_size: int = 10, is_dir: bool = False):
        f = ModelFile(name, is_dir)
        f.remote_size = remote_size
        model = self._model()
        if name in model.get_file_names():
            model.update_file(f)
        else:
            model.add_file(f)
        return f

    def _record(self, name: str) -> Optional[dict]:
        return self.persist.ownership_get(name)

    def _fed(self, name: str):
        """The StagedInfo given to the model builder for name in the latest feed, or None."""
        if not self.staged_feeds:
            return None
        return self.staged_feeds[-1].get(name)

    def _command(self, action, name: str, origin=Controller.Command.Origin.USER):
        cmd = Controller.Command(action, name, origin=origin)
        callback = MagicMock()
        cmd.add_callback(callback)
        self.controller.queue_command(cmd)
        self.controller.process()
        return callback

    def _assert_refused(self, callback, code: int):
        callback.on_success.assert_not_called()
        callback.on_failure.assert_called_once()
        self.assertEqual(code, callback.on_failure.call_args.args[1])

    def _import(self, *names: str):
        for name in names:
            self.wm.enqueue_import("Sonarr", name, "")
        self.controller.process()

    def _fire(self, root: str):
        pending = self.controller._Controller__pending_auto_deletes
        timer = pending.pop(root, None)
        if timer is not None:
            timer.cancel()
        self.controller._Controller__execute_auto_delete(root)

    def _ident(self, rel: str) -> dict:
        """The identity of a file in the downloads folder, as an extraction result reports it."""
        path = self._path(rel)
        st = os.lstat(path)
        return {"path": path, "size": st.st_size, "mtime_ns": st.st_mtime_ns, "ino": st.st_ino, "dev": st.st_dev}

    def _identity(self, rel: str, run: str = "previous-run") -> dict:
        """The identity of a file in the downloads folder, as a pending publication records it."""
        st = os.lstat(self._path(rel))
        return {"size": st.st_size, "mtime_ns": st.st_mtime_ns, "ino": st.st_ino, "dev": st.st_dev, "run": run}

    # --- logs and assertions -------------------------------------------------

    def _messages(self, level: str):
        method = getattr(self.controller.logger, level)
        return [str(c.args[0]) for c in method.call_args_list if c.args]

    def _child_messages(self, level: str):
        """Messages of the child loggers (the publisher and the pipeline share one mock)."""
        method = getattr(self.controller.logger.getChild.return_value, level)
        return [str(c.args[0]) for c in method.call_args_list if c.args]

    def _skips(self, name: str):
        prefix = "Auto-delete skipped for '{}'".format(name)
        return [m for m in self._messages("info") if m.startswith(prefix)]

    def _assert_deleted_once(self, name: str):
        self.mock_file_op_manager.delete_local.assert_called_once_with(ANY, reservation=ANY)
        self.assertEqual(name, self.mock_file_op_manager.delete_local.call_args.args[0].name)

    def _assert_not_deleted(self, *rels: str):
        self.mock_file_op_manager.delete_local.assert_not_called()
        for rel in rels:
            self.assertTrue(os.path.lexists(self._path(rel)), rel)

    def _assert_no_queue(self, name: str):
        """Nothing would queue name again: auto-queue only queues rows in the default or deleted
        state, and no transfer was submitted to lftp."""
        self.assertNotIn(self._state(name), (ModelFile.State.DEFAULT, ModelFile.State.DELETED))
        self.mock_lftp_manager.queue.assert_not_called()
