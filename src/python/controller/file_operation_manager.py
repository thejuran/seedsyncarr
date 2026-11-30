import os
import threading
from typing import Callable, Dict, List, Optional, Set, Tuple

from common import Constants, Context, MultiprocessingLogger, AppOneShotProcess, sanitize_log_value
from model import ModelFile
from .extract import ExtractProcess, ExtractStatus
from .delete import DeleteLocalProcess, DeleteRemoteProcess, DeleteStagedProcess, is_valid_staged_record_id
from .root_reservation import RootReservation

# Bound on the extraction request table; a further request is refused, not
# tracked.
_MAX_OPEN_EXTRACTIONS = 1000

# Extraction scope: where SeedSyncarr's extractor can write relative to the
# release folders in the downloads folder (see
# FileOperationManager._extraction_scope).
_SCOPE_SAME = "same"
_SCOPE_DISJOINT = "disjoint"
_SCOPE_OVERLAP = "overlap"


class CommandProcessWrapper:
    """
    Wraps any one-shot command processes launched by the file operation manager.

    ``reservation`` is the per-root reservation the wrapper owns while its
    child runs (local deletions only); it is released once the child is
    observed dead, on launch failure, or on stop().
    """
    def __init__(self,
                 process: AppOneShotProcess,
                 post_callback: Callable,
                 reservation: Optional[RootReservation] = None):
        self.process = process
        self.post_callback = post_callback
        self.reservation = reservation

class FileOperationManager:
    """
    Manages file operations (extract, delete) and their processes.

    Responsible for:
    - Extract process lifecycle and operations
    - Delete process creation and tracking (local and remote)
    - Command process cleanup
    - Active extracting file tracking

    Thread-safety: The ExtractProcess uses multiprocessing queues which are
    inherently thread-safe. Delete processes are one-shot and tracked in a
    list guarded by __processes_lock: delete_local is called from the
    auto-delete Timer thread as well as the controller thread, while
    cleanup_completed_processes sweeps the list on the controller thread.
    The lock is a leaf: it is held only to append to or swap the list, never
    while starting a process, running a callback, releasing a reservation or
    propagating an exception.

    Root reservations: delete_local may be handed the per-root reservation
    (see root_reservation.py). The wrapper owns it for the child's whole
    lifetime, because delete_local returns as soon as the child has started
    and the deletion itself runs afterwards.

    Leak bound: a reservation handed to delete_local is released at the
    latest on the first Controller.process() cycle after the child dies, on
    launch failure, or by stop(); the registry is process-local, so a restart
    starts empty. One residual: a stop() that runs while another thread is
    between start() returning and the append in __launch_and_track does not
    see that wrapper; its token then stays in the registry until the app
    exits, which is harmless because Controller.exit() is terminal (no
    further QUEUE is processed) and the registry does not persist.
    """

    def __init__(self,
                 context: Context,
                 mp_logger: MultiprocessingLogger,
                 force_local_scan_callback: Callable,
                 force_remote_scan_callback: Callable):
        """
        Create the file operation manager.

        Args:
            context: Application context with config and logger
            mp_logger: Multiprocessing logger for child processes
            force_local_scan_callback: Callback to trigger a local scan after delete
            force_remote_scan_callback: Callback to trigger a remote scan after delete
        """
        self.__context = context
        self.__mp_logger = mp_logger
        self.logger = context.logger.getChild("FileOperationManager")
        self.__force_local_scan = force_local_scan_callback
        self.__force_remote_scan = force_remote_scan_callback

        # Decide the password for remote operations
        self.__password = (
            context.config.lftp.remote_password
            if not context.config.lftp.use_ssh_key
            else None
        )

        # Setup extract process
        if context.config.controller.use_local_path_as_extract_path:
            out_dir_path = context.config.lftp.local_path
        else:
            out_dir_path = context.config.controller.extract_path
        self.__extract_process = ExtractProcess(
            out_dir_path=out_dir_path,
            local_path=context.config.lftp.local_path
        )
        self.__extract_process.set_multiprocessing_logger(mp_logger)

        # Extraction requests, read by the auto-delete Timer thread through
        # is_extraction_pending. In-process only, never persisted: the extract
        # process is a child of this process, so no extraction survives a
        # restart. __extract_lock is a leaf: no logging, callback or other
        # lock while it is held.
        self.__extract_lock = threading.Lock()
        self.__extract_seq = 0
        # request number -> (root name, can publish outside its own folder)
        self.__extract_open: Dict[int, Tuple[str, bool]] = {}
        # requests accepted but held back until no other root is reserved
        self.__extract_parked: List[Tuple[int, ModelFile, Optional[str]]] = []
        # Items whose "extractions are already pending" refusal was already
        # written at WARNING; guarded by __extract_lock. An automatic
        # extraction that stays refused is retried, and without this every
        # retry would write the same warning.
        self.__extract_refusal_logged: Set[str] = set()
        # True while refusals of items beyond the remembered set are being
        # logged at DEBUG; one aggregate WARNING was written when it became
        # True. Guarded by __extract_lock.
        self.__extract_refusal_overflow = False
        self.__extract_scope, scope_unknown = FileOperationManager._extraction_scope(context.config)
        if scope_unknown:
            self.logger.warning(
                "The relation between the extraction folder and the downloads folder could not be "
                "established; pruning waits while any extraction is queued or running"
            )

        # Track active extracting files
        self.__active_extracting_file_names: List[str] = []

        # Track active command processes (delete operations); guarded by
        # __processes_lock because the auto-delete Timer thread appends too
        self.__active_command_processes: List[CommandProcessWrapper] = []
        self.__processes_lock = threading.Lock()

        self.__started = False

    @staticmethod
    def _extraction_scope(config) -> Tuple[str, bool]:
        """
        Decide where the extractor can write relative to the release folders.

        Returns (scope, unknown): scope is _SCOPE_SAME, _SCOPE_DISJOINT or
        _SCOPE_OVERLAP; unknown is True when the scope is OVERLAP because the
        relation of the two folders could not be established (as opposed to
        one folder lying inside the other by path). Never raises.

        Everything the extractor writes, its staging tree included, is under
        the extraction folder (see ExtractDispatch). SAME: a directory item's
        extraction stays inside its own release folder; a single-file archive
        is published into the downloads folder root and can merge into
        another release's folder. DISJOINT: nothing it writes is under the
        downloads folder, so no other release needs to wait for it. OVERLAP:
        one folder contains the other, or the relation could not be
        established; every extraction is treated as able to write into every
        release folder (fail closed).

        The comparison is made at start-up, the same moment the extract
        process is given its output folder, on the resolved configured paths
        and on their device and inode (D-26). Equal device and inode means the
        same directory under two names and is treated as one folder. It does
        not prove the opposite: two different directories can still share
        part of their trees through nested mounts that are not visible on
        either path's chain of parents, and that case is not detected
        (T-131-84, documented in SECURITY.md). A symlink placed inside a
        separate extraction folder that points into the downloads folder is
        not this function's concern: the extractor refuses a task whose
        staging or output directory resolves outside the extraction folder,
        before it reads the archive and again before it publishes. What is
        left there is a link swapped in between the extractor's check and its
        write. Neither DISJOINT nor the pending mark closes that: pausing
        pruning does not stop an extraction from writing outside its intended
        destination.
        """
        try:
            flag = config.controller.use_local_path_as_extract_path
            if flag is True:
                return _SCOPE_SAME, False
            if flag is not False:
                return _SCOPE_OVERLAP, True
            extract_path = config.controller.extract_path
            local_path = config.lftp.local_path
            if not isinstance(extract_path, str) or not extract_path:
                return _SCOPE_OVERLAP, True
            if not isinstance(local_path, str) or not local_path:
                return _SCOPE_OVERLAP, True
            a = os.path.realpath(extract_path)
            b = os.path.realpath(local_path)
            if a == b:
                return _SCOPE_SAME, False
            if not os.path.isdir(a) or not os.path.isdir(b):
                return _SCOPE_OVERLAP, True
            if os.path.samefile(a, b):
                return _SCOPE_SAME, False
            if os.path.commonpath([a, b]) in (a, b):
                return _SCOPE_OVERLAP, False
            if FileOperationManager._ancestor_is(a, b) or FileOperationManager._ancestor_is(b, a):
                return _SCOPE_OVERLAP, True
            return _SCOPE_DISJOINT, False
        except Exception:
            return _SCOPE_OVERLAP, True

    @staticmethod
    def _ancestor_is(path: str, other: str) -> bool:
        """True when a strict ancestor directory of ``path`` is the same directory as ``other``."""
        current = path
        while True:
            parent = os.path.dirname(current)
            if parent == current:
                return False
            if os.path.samefile(parent, other):
                return True
            current = parent

    def start(self) -> None:
        """
        Start the extract process.

        Must be called after construction and before using extract operations.
        """
        self.logger.debug("Starting file operation manager")
        self.__extract_process.start()
        self.__started = True

    def stop(self) -> None:
        """
        Stop the extract process and wait for it to terminate.

        Safe to call multiple times or if not started. Releases every root
        reservation still owned by a tracked delete process (the children are
        not joined); this runs even when the manager was never started.
        """
        with self.__processes_lock:
            wrappers = list(self.__active_command_processes)
        for wrapper in wrappers:
            if wrapper.reservation is not None:
                try:
                    wrapper.reservation.release()
                    self.logger.debug("Released root reservation for '{}' on stop".format(
                        sanitize_log_value(wrapper.reservation.name)
                    ))
                except Exception:
                    self.logger.exception("Error releasing root reservation for '{}' on stop".format(
                        sanitize_log_value(wrapper.reservation.name)
                    ))

        if not self.__started:
            return

        self.logger.debug("Stopping file operation manager")
        self.__extract_process.terminate()
        self.__extract_process.join()
        with self.__extract_lock:
            self.__extract_open.clear()
            self.__extract_parked.clear()
            self.__extract_refusal_logged.clear()
            self.__extract_refusal_overflow = False
        self.__started = False
        self.logger.debug("File operation manager stopped")

    def extract(self,
                file: ModelFile,
                ownership_id: Optional[str] = None,
                others_busy: Optional[Callable[[], bool]] = None) -> bool:
        """
        Queue a file for extraction and register the request.

        The caller holds the item's root reservation. The request is
        registered (step 1) before the probe is evaluated (step 2); the
        auto-delete Timer takes its reservation before it reads
        is_extraction_pending. Each side sets its own mark first and looks at
        the other's second, so a deletion decision and an extraction that
        could write into the same folder cannot both go ahead.

        A single-file archive extracted into the downloads folder is
        published into that folder's root and can merge into another
        release's folder, which is why it blocks every Timer and waits for
        every other reservation; so does every extraction when the
        extraction folder overlaps the downloads folder or its relation to it
        is unknown. With a separate extraction tree nothing is written into
        any release folder, so only the item's own mark is set and nothing is
        held back: a blanket hold would pause every release for as long as
        any extraction is queued.

        Args:
            file: The model file to extract
            ownership_id: The item's ownership record id, bound to the outputs
            others_busy: Probe returning True while another root is reserved;
                an extraction that can publish outside its own folder is held
                back while it is True and sent by submit_parked_extractions

        Returns:
            True when the request was accepted (sent or held back), False when
            the request table is full and nothing was stored.

        Raises:
            Whatever the extract process raises when the request is sent; the
            request is then removed from the table.
        """
        # Step 1: register the request
        refusal = None
        with self.__extract_lock:
            full = len(self.__extract_open) >= _MAX_OPEN_EXTRACTIONS
            if full:
                # Memory stays bounded by not remembering more than the cap;
                # the price is that items beyond the cap get one shared
                # warning instead of one each, and AutoQueue still writes its
                # own "was refused ... will be retried" line for every item.
                # The set is never emptied here: that would let every waiting
                # item warn again on each retry.
                if file.name in self.__extract_refusal_logged:
                    refusal = "repeat"
                elif len(self.__extract_refusal_logged) < _MAX_OPEN_EXTRACTIONS:
                    self.__extract_refusal_logged.add(file.name)
                    refusal = "first"
                elif not self.__extract_refusal_overflow:
                    self.__extract_refusal_overflow = True
                    refusal = "aggregate"
                else:
                    refusal = "repeat"
            else:
                self.__extract_refusal_logged.discard(file.name)
                if len(self.__extract_refusal_logged) < _MAX_OPEN_EXTRACTIONS:
                    self.__extract_refusal_overflow = False
                self.__extract_seq += 1
                seq = self.__extract_seq
                if self.__extract_scope == _SCOPE_SAME:
                    outside = not file.is_dir
                elif self.__extract_scope == _SCOPE_DISJOINT:
                    outside = False
                else:
                    outside = True
                self.__extract_open[seq] = (file.name, outside)
        if full:
            line = "Extraction of '{}' refused: {} extractions are already pending".format(
                sanitize_log_value(file.name), _MAX_OPEN_EXTRACTIONS
            )
            if refusal == "first":
                self.logger.warning(line)
            else:
                self.logger.debug(line)
            if refusal == "aggregate":
                self.logger.warning(
                    "Extractions refused for further items: {} extractions are already pending. "
                    "Refusals of items not named in an earlier warning are logged at debug level "
                    "until some of the named ones have been accepted.".format(_MAX_OPEN_EXTRACTIONS)
                )
            return False

        # Step 2: hold back an extraction that can reach other release
        # folders while any other root is reserved
        if outside and others_busy is not None and others_busy():
            with self.__extract_lock:
                self.__extract_parked.append((seq, file, ownership_id))
            self.logger.info(
                "Extraction of '{}' held back until no other item is being queued or deleted".format(
                    sanitize_log_value(file.name)
                )
            )
            return True

        # Step 3: send
        try:
            self.__extract_process.extract(file, ownership_id=ownership_id, seq=seq)
        except Exception:
            with self.__extract_lock:
                self.__extract_open.pop(seq, None)
            raise
        return True

    def submit_parked_extractions(self, others_busy: Callable[[], bool]) -> int:
        """
        Send the extractions that were held back, once no other root is reserved.

        Called once per controller cycle, right after finished deletions have
        released their reservations. The requests were registered when they
        were accepted, so every Timer has been deferring since then and none
        can start between this probe and the send.

        Returns:
            How many held-back extractions were sent.
        """
        with self.__extract_lock:
            if not self.__extract_parked:
                return 0
        if others_busy():
            return 0
        with self.__extract_lock:
            parked = self.__extract_parked
            self.__extract_parked = []
        sent = 0
        for seq, file, ownership_id in parked:
            try:
                self.__extract_process.extract(file, ownership_id=ownership_id, seq=seq)
                sent += 1
            except Exception as e:
                with self.__extract_lock:
                    self.__extract_open.pop(seq, None)
                self.logger.warning(
                    "Held-back extraction of '{}' could not be sent: {}".format(
                        sanitize_log_value(file.name), type(e).__name__
                    )
                )
        return sent

    def mark_extraction_results_applied(self, results) -> None:
        """
        Close the requests whose completions have been handed to the ownership record.

        Called by the model pipeline after it has handed the results to the
        ownership record. This, and not the status listing, is what ends a
        completed request: the extract process drops a task from its listing
        before it reports the completion, and the two travel on separate
        queues, so "no longer listed" can arrive first.
        """
        if not isinstance(results, list):
            return
        with self.__extract_lock:
            for result in results:
                seq = getattr(result, "seq", None)
                if isinstance(seq, int) and not isinstance(seq, bool):
                    self.__extract_open.pop(seq, None)

    def is_extraction_pending(self, name: str) -> bool:
        """
        True while an open extraction request can write into ``name``'s folder.

        True from the moment an EXTRACT command was accepted until that
        request's outcome has been received and, for a completion, applied to
        the ownership record; for an extraction that can publish outside its
        own folder, True for every name. Does not depend on the model or on
        the status listing. If the extract process stops reporting, the
        affected items stay pending; pruning of them defers until its re-arm
        budget is used up and is then parked by the controller until the
        request closes or the app stops, which leaves the files in place (the
        safe direction).
        """
        with self.__extract_lock:
            return any(open_name == name or outside
                       for open_name, outside in self.__extract_open.values())

    def pop_extract_statuses(self) -> Optional[object]:
        """
        Get the latest extract statuses.

        Returns:
            Extract statuses object, or None if no new statuses available.
        """
        return self.__extract_process.pop_latest_statuses()

    def pop_completed_extractions(self) -> List:
        """
        Get completed extraction results.

        Returns:
            List of completed extraction results.
        """
        return self.__extract_process.pop_completed()

    def get_active_extracting_file_names(self) -> List[str]:
        """
        Get the list of files currently being extracted.

        Returns:
            List of file names being extracted.
        """
        return self.__active_extracting_file_names

    def update_active_extracting_files(self, extract_statuses: Optional[object]) -> None:
        """
        Update the list of actively extracting files based on extract statuses.

        Args:
            extract_statuses: Current extract statuses, or None.
        """
        if extract_statuses is not None:
            self.__active_extracting_file_names = [
                s.name for s in extract_statuses.statuses
                if s.state == ExtractStatus.State.EXTRACTING
            ]
        # Requests that will never produce a completion (failed, rejected,
        # ignored as a duplicate of a queued task).
        closed = self.__extract_process.pop_closed()
        if isinstance(closed, list):
            with self.__extract_lock:
                for seq in closed:
                    if isinstance(seq, int) and not isinstance(seq, bool):
                        self.__extract_open.pop(seq, None)

    def __launch_and_track(self, wrapper: CommandProcessWrapper) -> None:
        """
        Start the wrapper's process, then register it for cleanup.

        Start, then register -- deliberately; do not reorder to
        append-then-start. multiprocessing.Process.is_alive() is False until
        start() has run, and cleanup_completed_processes keys on is_alive()
        alone. A wrapper registered before start() could be reaped as
        "finished" by a concurrent Controller.process() cycle and its
        reservation released before the deletion even began. Registering only
        after start() returned makes that interleaving impossible without any
        launch-state bookkeeping. This is the only place a wrapper is ever
        appended.

        On start() failure nothing is registered, the reservation (if any) is
        released inline and the exception propagates.
        """
        try:
            wrapper.process.start()
        except Exception:
            if wrapper.reservation is not None:
                wrapper.reservation.release()
            raise
        with self.__processes_lock:
            self.__active_command_processes.append(wrapper)

    def delete_local(self, file: ModelFile, reservation: Optional[RootReservation] = None) -> bool:
        """
        Start a local file deletion process.

        Returns as soon as the child has started; the deletion itself runs in
        the child afterwards.

        Args:
            file: The model file to delete locally
            reservation: Optional per-root reservation. From entry the manager
                owns it and releases it when the child is observed dead, on
                launch failure, or on stop(); the caller must not release it
                afterwards.

        Returns:
            True if delete process was started successfully
        """
        try:
            process = DeleteLocalProcess(
                local_path=self.__context.config.lftp.local_path,
                file_name=file.name
            )
            process.set_multiprocessing_logger(self.__mp_logger)
        except Exception:
            if reservation is not None:
                reservation.release()
            raise
        wrapper = CommandProcessWrapper(
            process=process,
            post_callback=self.__force_local_scan,
            reservation=reservation
        )
        self.__launch_and_track(wrapper)
        return True

    def delete_staged(self,
                      record_id: str,
                      reservation: Optional[RootReservation] = None,
                      on_done: Optional[Callable[[], None]] = None) -> bool:
        """
        Start deleting one transfer's staged copy,
        <local_path>/.seedsyncarr-transferring/<record_id>, and nothing else.

        Returns as soon as the child has started; the deletion itself runs in
        the child afterwards.

        Args:
            record_id: The transfer record id (32 lowercase hex characters).
            reservation: Optional per-root reservation. From entry the manager
                owns it and releases it when the child is observed dead, on
                launch failure, or on stop(); the caller must not release it
                afterwards.
            on_done: Optional callback run on the controller thread once the
                child has exited, after the forced local scan and before the
                reservation is released. An exception from it is logged.

        Returns:
            True if the delete process was started successfully

        Raises:
            ValueError: the record id is malformed (nothing is launched).
        """
        if not is_valid_staged_record_id(record_id):
            if reservation is not None:
                reservation.release()
            raise ValueError("Invalid transfer record id")
        try:
            process = DeleteStagedProcess(
                staging_root=os.path.join(
                    self.__context.config.lftp.local_path,
                    Constants.TRANSFER_STAGING_DIR_NAME
                ),
                record_id=record_id
            )
            process.set_multiprocessing_logger(self.__mp_logger)
        except Exception:
            if reservation is not None:
                reservation.release()
            raise

        def post_callback() -> None:
            self.__force_local_scan()
            if on_done is not None:
                try:
                    on_done()
                except Exception:
                    self.logger.exception("Completion callback failed for staged copy %s", record_id)

        wrapper = CommandProcessWrapper(
            process=process,
            post_callback=post_callback,
            reservation=reservation
        )
        self.__launch_and_track(wrapper)
        return True

    def delete_remote(self, file: ModelFile) -> bool:
        """
        Start a remote file deletion process.

        Args:
            file: The model file to delete remotely

        Returns:
            True if delete process was started successfully
        """
        process = DeleteRemoteProcess(
            remote_address=self.__context.config.lftp.remote_address,
            remote_username=self.__context.config.lftp.remote_username,
            remote_password=self.__password,
            remote_port=self.__context.config.lftp.remote_port,
            remote_path=self.__context.config.lftp.remote_path,
            file_name=file.name
        )
        process.set_multiprocessing_logger(self.__mp_logger)
        wrapper = CommandProcessWrapper(
            process=process,
            post_callback=self.__force_remote_scan
        )
        self.__launch_and_track(wrapper)
        return True

    def cleanup_completed_processes(self) -> None:
        """
        Cleanup completed command processes and execute their callbacks.

        Should be called periodically to clean up finished delete operations
        and trigger any post-operation callbacks (like forcing a scan).

        A finished wrapper's root reservation is released whatever the
        child's exit status, before its exception is propagated, so a crashed
        child can never pin the root. Keying on is_alive() alone is sound
        because only started children are ever registered (__launch_and_track).
        """
        with self.__processes_lock:
            snapshot = list(self.__active_command_processes)
        still_active = []
        finished = []
        for wrapper in snapshot:
            if wrapper.process.is_alive():
                still_active.append(wrapper)
            else:
                finished.append(wrapper)

        # Swap the list first; wrappers appended by another thread during the
        # sweep are kept.
        with self.__processes_lock:
            snapshot_ids = {id(w) for w in snapshot}
            appended = [w for w in self.__active_command_processes if id(w) not in snapshot_ids]
            self.__active_command_processes = still_active + appended

        for index, wrapper in enumerate(finished):
            try:
                try:
                    # Do the post callback
                    wrapper.post_callback()
                finally:
                    if wrapper.reservation is not None:
                        wrapper.reservation.release()
                # Propagate any exception
                wrapper.process.propagate_exception()
            except Exception:
                # Keep the not-yet-handled finished wrappers tracked so the
                # next sweep (or stop()) still runs their callbacks and
                # releases their reservations.
                with self.__processes_lock:
                    self.__active_command_processes.extend(finished[index + 1:])
                raise

    def propagate_exception(self) -> None:
        """
        Propagate any exceptions from the extract process.

        Should be called periodically to detect and re-raise any errors.

        Raises:
            Any exception that occurred in the extract process.
        """
        self.__extract_process.propagate_exception()
