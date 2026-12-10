from abc import ABC, abstractmethod
import collections
import os
import threading
import time
from typing import Callable, Dict, List, Mapping, NamedTuple, Optional, Set, Tuple
from threading import Lock
from queue import Queue
from enum import Enum

from .scan_manager import ScanManager
from .lftp_manager import LftpManager
from .file_operation_manager import FileOperationManager
from .command_processor import CommandProcessor
from .root_reservation import RootReservations
from .arr_queue import ArrQueueClient
from .completion_gate import CompletionGate, Verdict
from .transfer_ownership import TRANSIENT_REASONS, TransferOwnership
from .auto_delete_manager import AutoDeleteManager
from .model_pipeline import ModelPipeline
from .staged_publish import StagedPublisher
from .webhook_manager import WebhookManager
from .extract import ExtractStatusResult, ExtractCompletedResult
from .model_builder import ModelBuilder
from .scan import ScannerResult
from .memory_monitor import MemoryMonitor
from common import Context, AppError, MultiprocessingLogger, sanitize_log_value
from model import ModelError, ModelFile, Model, ModelDiff, IModelListener
from lftp import LftpJobStatus
from .controller_persist import ControllerPersist
from .webhook_manager import _format_capped

# Upper bound on consecutive re-arms of one root's auto-delete Timer after a
# retriable skip (root or a child still mid-lifecycle, pack not fully imported
# yet). At the default 60 s delay this waits ~24 min for an extraction or the
# rest of a pack's imports before giving up with a WARNING. Terminal skips
# never re-arm. Incident 2026-09-16: the Timer fired once while the root was
# EXTRACTING, was skipped, and nothing ever re-armed it -- a 77 GB local copy
# was stranded for good.
_AUTO_DELETE_MAX_REARMS = 24

# Bound on the roots kept for rescheduling after their re-arm budget ran out
# while an extraction that can write into their folder held them back; beyond
# it a root is given up as before.
_AUTO_DELETE_MAX_EXTRACTION_WAITERS = 1000

# The text the extraction guard of the auto-delete Timer reports; nothing
# compares against it.
_AUTO_DELETE_REASON_EXTRACTION = "extraction submitted or in progress"

# One-time notice on the first start after upgrading a state file that
# predates ownership records (D-08/D-09). The same text is in the CHANGELOG.
_PRUNING_UPGRADE_NOTICE = (
    "Pruning safety upgrade: existing files without a SeedSyncarr ownership record will no longer be automatically deleted"
    ", including partial downloads started before this upgrade."
    " Review and clean up these files manually when appropriate."
    " New transfers recorded by SeedSyncarr remain eligible for pruning after import."
)

# D-45: logged with the D-09 notice above on the same first start after an
# upgrade of existing state; the D-09 wording is the owner's and must not
# change.
_STAGING_UPGRADE_NOTICE = (
    "Transfer staging upgrade: downloads are now written to a hidden staging folder and moved into the downloads"
    " folder when complete. Finish active transfers before upgrading. A partial download left in the downloads"
    " folder by an earlier version is not resumed, adopted or deleted: inspect it, move it aside or delete it, then"
    " queue the download again."
)

# Human-readable deferral reasons for AutoDeleteManager's retriable skip codes
# (its own log line already carries the child name / missing basenames).
_AUTO_DELETE_DEFER_REASONS = {
    "unsafe_child": "a child is still in an active state",
    "partial_coverage": "not every on-disk video child has been imported yet",
}

# AutoDeleteManager skip codes that never re-arm. The per-child
# imported_children entry is popped so a stale or poisoned record is not
# stranded; safety does not depend on that record because the guard runs
# before coverage on every firing.
_AUTO_DELETE_TERMINAL_SKIPS = frozenset({"bfs_limit", "duplicate_basename"})

# Webhook import notices that cannot be credited yet (the root is still
# transferring and the named child is not yet visible as fully transferred,
# usually scan lag) are kept in memory and re-evaluated every cycle. Bounded
# in count and age so repeated or bogus webhooks cannot grow it without limit.
_PENDING_NOTICE_MAX = 1000
_PENDING_NOTICE_TTL_SECS = 6 * 3600

# Longest time after a root was last seen DOWNLOADING/QUEUED during which an
# already-pending notice may still be kept or credited (122-10 D-06c,
# narrowed by 122-13 WR-02). Evidence: a 2.5 s observed transfer-end-to-commit
# span in the 122-05 live log, 62 s and 104 s full post-to-accept spans in
# the 122-12 live log, and the 10 s default local scan interval
# (seedsyncarr.py: interval_ms_local_scan).
_POST_TRANSFER_GRACE_SECS = 120


class _PendingNotice(NamedTuple):
    """A webhook import notice waiting for its child to finish transferring.

    path is the single case-preserving model path the name resolved to when
    the notice arrived ("Root/sub/child.mkv", or the root name itself for a
    root-level match). generation is the root's transfer-lifecycle generation
    at insertion; a notice from an older generation is never replayed.
    """
    root_name: str
    matched_name: str
    path: str
    generation: int
    inserted_at: float


class ControllerError(AppError):
    """
    Exception indicating a controller error
    """
    pass

class Controller:
    """
    Top-level class that controls the behaviour of the app
    """
    class Command:
        """
        Class by which clients of Controller can request Actions to be executed
        Supports callbacks by which clients can be notified of action success/failure
        Note: callbacks will be executed in Controller thread, so any heavy computation
              should be moved out of the callback
        """
        class Action(Enum):
            QUEUE = 0
            STOP = 1
            EXTRACT = 2
            DELETE_LOCAL = 3
            DELETE_REMOTE = 4
            DELETE_STAGED = 5  # delete an item's staged copy
            DISMISS_NOTICE = 6  # dismiss an unverified-ownership notice

        class Origin(Enum):
            """Who requested the command. AUTO commands re-check the
            stopped/downloaded guards at execution time and never clear them;
            USER commands clear tracking to start a fresh lifecycle."""
            USER = 0
            AUTO = 1

        class ICallback(ABC):
            """Command callback interface"""
            @abstractmethod
            def on_success(self):
                """Called on successful completion of action"""
                pass

            @abstractmethod
            def on_failure(self, error: str, error_code: int = 400):
                """
                Called on action failure.

                Args:
                    error: Human-readable error message
                    error_code: HTTP status code for the error (default 400)
                        - 400: Bad request (invalid state, validation error)
                        - 404: Resource not found
                        - 409: Conflict (resource in wrong state)
                        - 428: Precondition required (completion could not be
                               verified; resend with release_unverified)
                        - 500: Internal server error
                """
                pass

        def __init__(self, action: Action, filename: str,
                     origin: "Controller.Command.Origin" = None,
                     release_unverified: bool = False,
                     quiet: bool = False):
            self.action = action
            self.filename = filename
            self.origin = origin if origin is not None else Controller.Command.Origin.USER
            # One-shot user confirmation to transfer a root whose completion
            # could not be verified. Lives only on this command and is never
            # persisted, so the approval is never remembered (D-08). Honored
            # for USER queue commands only.
            self.release_unverified = bool(release_unverified)
            # Set by AutoQueue on a repeat of an automatic extraction that was
            # refused. The controller then logs the receipt and a refusal of
            # this command at DEBUG, so a retry that stays refused does not
            # fill the log. It changes log levels only.
            self.quiet = bool(quiet)
            # Set by the command processor when it refuses the command for a
            # reason the UI must tell apart (see command_processor
            # REFUSAL_KINDS). Never persisted; read by the web handler after
            # the callbacks fired.
            self.refusal_kind = None
            self.callbacks = []

        def add_callback(self, callback: ICallback):
            self.callbacks.append(callback)

    def __init__(self,
                 context: Context,
                 persist: ControllerPersist,
                 webhook_manager: WebhookManager,
                 persist_callback: Optional[Callable[[], None]] = None,
                 strict_persist_callback: Optional[Callable[[], None]] = None):
        self.__context = context
        self.__persist = persist
        self.__webhook_manager = webhook_manager
        # Writes the controller persist to disk right away. Called after an
        # early import credit so a crash before the periodic save cannot lose
        # it. Invoked on the controller thread with no controller lock held.
        self.__persist_callback = persist_callback
        # Writes the controller persist with a required sync of the state
        # folder. Only the ownership object calls it, for the two saves that
        # gate a publication; without it nothing is ever published.
        self.__strict_persist_callback = strict_persist_callback
        # Pending webhook import notices keyed (root_name, matched_name);
        # controller thread only.
        self.__pending_child_notices: "collections.OrderedDict[Tuple[str, str], _PendingNotice]" = \
            collections.OrderedDict()
        # Per-root transfer-lifecycle generation, bumped whenever the root's
        # lifecycle resets (USER requeue, re-grab, removal) so a pending
        # notice from the previous lifecycle can never be replayed.
        self.__root_lifecycle_generation: Dict[str, int] = collections.defaultdict(int)
        # Monotonic time of the last cycle that saw the root DOWNLOADING or
        # QUEUED with a remote copy; controller thread only.
        self.__last_transferring_at: Dict[str, float] = {}
        # Monotonic time of the latest fresh ownership claim per root; passed
        # to the webhook pass so import events queued before the claim are
        # rejected, and bounded by the model there.
        self.__fresh_claim_at: Dict[str, float] = {}
        self.logger = context.logger.getChild("Controller")
        # Set logger for persist to enable eviction logging
        self.__persist.set_base_logger(self.logger)
        # The saved state file now carries the ownership section, which is the
        # marker (D-08); if this save fails the notice may appear once more on
        # the next start, which is harmless. A fresh install and a state file
        # reset after corruption never set the flag: the notice describes an
        # upgrade of existing state, and a reset is announced by the existing
        # corruption log and backup.
        if self.__persist.legacy_upgrade:
            self.logger.warning(_PRUNING_UPGRADE_NOTICE)
            self.logger.warning(_STAGING_UPGRADE_NOTICE)
            self.__persist.legacy_upgrade = False
            if self.__persist_callback is not None:
                try:
                    self.__persist_callback()
                except Exception as e:
                    self.logger.warning(
                        "Saving the pruning-upgrade marker failed: {}".format(type(e).__name__))

        # The command queue
        self.__command_queue = Queue()

        # The model
        self.__model = Model()
        self.__model.set_base_logger(self.logger)
        # Lock for the model
        # Note: While the scanners are in a separate process, the rest of the application
        #       is threaded in a single process. (The webserver is bottle+paste which is
        #       multi-threaded). Therefore it is safe to use a threading Lock for the model
        #       (the scanner processes never try to access the model)
        self.__model_lock = Lock()

        # Model builder
        self.__model_builder = ModelBuilder()
        self.__model_builder.set_base_logger(self.logger)
        self.__model_builder.set_downloaded_files(self.__persist.downloaded_file_names)
        self.__model_builder.set_extracted_files(self.__persist.extracted_file_names)

        # Setup multiprocess logging (needed by managers)
        self.__mp_logger = MultiprocessingLogger(self.logger)

        # Setup the LFTP manager
        self.__lftp_manager = LftpManager(context=self.__context)

        # Completion gate: decides from Sonarr/Radarr queue evidence whether a
        # remote root has finished downloading before any transfer may start.
        # Constructed here (D-05) so patch('controller.controller.CompletionGate')
        # and patch('controller.controller.ArrQueueClient') bind in tests.
        self.__arr_queue_client = ArrQueueClient(context=self.__context)
        self.__completion_gate = CompletionGate(context=self.__context, client=self.__arr_queue_client)

        # Setup the scan manager
        self.__scan_manager = ScanManager(
            context=self.__context,
            mp_logger=self.__mp_logger
        )

        # Setup the file operation manager
        self.__file_op_manager = FileOperationManager(
            context=self.__context,
            mp_logger=self.__mp_logger,
            force_local_scan_callback=self.__scan_manager.force_local_scan,
            force_remote_scan_callback=self.__scan_manager.force_remote_scan
        )

        # Keep track of active downloading files
        self.__active_downloading_file_names = []

        # Memory monitor for detecting leaks
        self.__memory_monitor = MemoryMonitor()
        self.__memory_monitor.set_base_logger(self.logger)
        self.__memory_monitor.register_data_source(
            'downloaded_files',
            lambda: len(self.__persist.downloaded_file_names)
        )
        self.__memory_monitor.register_data_source(
            'extracted_files',
            lambda: len(self.__persist.extracted_file_names)
        )
        self.__memory_monitor.register_data_source(
            'stopped_files',
            lambda: len(self.__persist.stopped_file_names)
        )
        self.__memory_monitor.register_data_source(
            'model_files',
            lambda: len(self.__model.get_file_names())
        )
        # Register eviction stats for bounded collections
        self.__memory_monitor.register_data_source(
            'downloaded_evictions',
            lambda: self.__persist.downloaded_file_names.total_evictions
        )
        self.__memory_monitor.register_data_source(
            'extracted_evictions',
            lambda: self.__persist.extracted_file_names.total_evictions
        )
        self.__memory_monitor.register_data_source(
            'stopped_evictions',
            lambda: self.__persist.stopped_file_names.total_evictions
        )
        self.__memory_monitor.register_data_source(
            'imported_files',
            lambda: len(self.__persist.imported_file_names)
        )
        self.__memory_monitor.register_data_source(
            'imported_evictions',
            lambda: self.__persist.imported_file_names.total_evictions
        )

        # Pending auto-delete timers: file_name -> Timer
        self.__pending_auto_deletes: Dict[str, threading.Timer] = {}
        # Consecutive deferrals per root (see __defer_auto_delete); guarded by
        # __auto_delete_lock like the Timer dict it shadows.
        self.__auto_delete_rearms: Dict[str, int] = {}
        # Roots whose re-arm budget ran out while an extraction that can
        # write into their folder was open (or held them back earlier in that
        # budget), each with its auto-delete epoch at that moment; re-armed
        # by __resume_extraction_blocked_auto_deletes once no open extraction
        # marks them. Guarded by __auto_delete_lock; in memory only (no
        # extraction survives a restart, and after a restart the next import
        # arms the root as it always has).
        self.__auto_delete_extraction_waiters: Dict[str, int] = {}
        # Roots that an open extraction held back at a deferral of the
        # current re-arm budget (seen by the Timer's guards or in the request
        # table when the deferral was recorded). Guarded by
        # __auto_delete_lock; always a subset of the keys of
        # __auto_delete_rearms and emptied for a root wherever its counter
        # is, so it is bounded by that table and never outlives the budget.
        self.__auto_delete_extraction_seen: Set[str] = set()
        # Per-root auto-delete epoch, guarded by __auto_delete_lock. Every
        # Timer is stamped with the epoch current when it was armed; a USER
        # requeue or a lifecycle reset bumps it (see _cancel_auto_delete), so
        # a Timer from the previous lifecycle that is already running can
        # neither delete nor re-arm itself.
        self.__auto_delete_epochs: Dict[str, int] = collections.defaultdict(int)
        self.__auto_delete_lock = threading.Lock()
        # BUG-03 criterion #2: dedicated shutdown signal for the auto-delete path.
        # exit() sets this UNDER __auto_delete_lock (same lock window as the
        # timer-cancel loop) so the set() is strictly ordered against the
        # callback's lock-serialized final-commit step.  Do NOT reuse __started
        # (it is set False at the END of exit(), too late to block a mid-callback
        # dispatch; see D-03).
        self.__shutdown_event = threading.Event()

        # Command dispatch collaborator — receives already-constructed manager instances
        # (D-05: mock.patch targets resolve against controller.controller where they are
        # constructed; CommandProcessor constructs none of them)
        # Per-root reservation shared by queue submission (CommandProcessor) and
        # both deletion paths (auto-delete Timer, manual Delete Local) so a
        # deletion and a submission for the same root can never overlap.
        # Ownership collaborator (D-05 style): constructed once here and
        # injected; the same instance goes to CommandProcessor now and to the
        # model pipeline and the auto-delete path. It is the only writer of
        # ownership records.
        self.__ownership = TransferOwnership(
            context=self.__context,
            persist=self.__persist,
            logger=self.logger,
            persist_callback=self.__persist_callback,
            strict_persist_callback=self.__strict_persist_callback,
        )
        self.__root_reservations = RootReservations()
        # Publishes finished staged transfers into the downloads folder
        # (D-05: constructed here so tests can patch it in this module).
        self.__publisher = StagedPublisher(
            context=self.__context,
            ownership=self.__ownership,
            persist=self.__persist,
            root_reservations=self.__root_reservations,
            logger=self.logger,
        )
        # Before any command: check that the downloads folder's filesystem
        # can move without replacing (only when the folder is there; safe
        # publication is never assumed, so without it the status stays
        # unknown, nothing is owed and nothing is scheduled, and a check can
        # run on demand (a Queue, or a finished transfer ready to be moved)
        # or at the next start if the folder is there then), then resolve
        # publications a crash interrupted and retire incomplete records from
        # before transfer staging (with or without the downloads folder).
        # Recovery saves its own changes.
        recovered: List[str] = []
        try:
            downloads = self.__ownership.downloads_dir()
            if isinstance(downloads, str) and os.path.isdir(downloads):
                self.__publisher.probe()
            else:
                self.logger.info(
                    "The safe-move check of the downloads folder was not run because the folder is missing or "
                    "is not a folder; new transfers do not start until a check passes. A check can run when a "
                    "transfer is queued, when a finished transfer is ready to be moved, and at the next start "
                    "if the folder is there then; no check is scheduled on a timer")
            recovered = self.__publisher.recover_at_startup()
        except Exception:
            self.logger.exception("Startup check of staged transfers failed")
            self.__ownership.set_safe_publish_available(False)
        self.__context.status.controller.safe_publish_available = self.__ownership.safe_publish_available
        self.__command_processor = CommandProcessor(
            lftp_manager=self.__lftp_manager,
            file_op_manager=self.__file_op_manager,
            persist=self.__persist,
            logger=self.logger,
            root_reservations=self.__root_reservations,
            completion_gate=self.__completion_gate,
            ownership=self.__ownership,
            publisher=self.__publisher,
        )

        # Auto-delete BFS+coverage collaborator — receives already-constructed instances
        # (D-05: no manager constructed here; injected objects are the same instances
        # Controller holds so mock.patch targets remain bound in controller.controller).
        # No lock injected: Controller.__execute_auto_delete owns all lock acquisition
        # and release; AutoDeleteManager.run_bfs_and_coverage acquires no lock (D-03).
        self.__auto_delete_mgr = AutoDeleteManager(
            context=self.__context,
            persist=self.__persist,
            file_op_manager=self.__file_op_manager,
            logger=self.logger,
        )

        # Model-update pipeline collaborator — receives already-constructed manager instances
        # (D-05: no manager constructed here; injected objects are the same instances
        # Controller holds so mock.patch targets remain bound in controller.controller).
        # model_lock is the SAME Lock object (D-03); stored as _model_lock in the
        # collaborator (single-underscore, identity preserved — Pitfall 3 avoidance).
        self.__model_pipeline = ModelPipeline(
            context=self.__context,
            persist=self.__persist,
            model=self.__model,
            model_lock=self.__model_lock,
            model_builder=self.__model_builder,
            scan_manager=self.__scan_manager,
            lftp_manager=self.__lftp_manager,
            file_op_manager=self.__file_op_manager,
            logger=self.logger,
            completion_gate=self.__completion_gate,
            on_lifecycle_reset=self._on_root_lifecycle_reset,
            ownership=self.__ownership,
            publisher=self.__publisher,
            root_reservations=self.__root_reservations,
        )
        # A publication completed by startup recovery is as fresh as one
        # made in a cycle: its record must not be retired before the first
        # downloads scan of this run lists the copy.
        for name in recovered:
            record = self.__persist.ownership_get(name) if self.__ownership.is_complete(name) else None
            if record is not None:
                self.__model_pipeline.note_published(name, record["is_dir"])
        # An actual submission to lftp restarts the wait for scans that
        # started after the transfer ended before its record can be sealed.
        self.__command_processor.set_transfer_submitted_listener(self.__model_pipeline.note_transfer_submitted)

        self.__started = False

    def start(self):
        """
        Start the controller
        Must be called after ctor and before process()
        """
        self.logger.debug("Starting controller")
        # Mirrors exit()'s per-component isolation below: track which
        # components actually started and, on a later failure, stop lftp
        # plus every already-started component independently before
        # re-raising. lftp is included even though it is not in this
        # tuple because its pty process is spawned eagerly in __init__,
        # before start() ever runs, and would otherwise leak. The
        # original failure then surfaces unchanged to the caller
        # (ControllerJob's bounded auto-restart).
        started = []
        for component, start, stop in (
                ("scanner", self.__scan_manager.start, self.__scan_manager.stop),
                ("file operations", self.__file_op_manager.start, self.__file_op_manager.stop),
                ("multiprocessing logger", self.__mp_logger.start, self.__mp_logger.stop)):
            try:
                start()
            except Exception:
                self.logger.error(
                    "Controller start failed at {}; stopping lftp and {} already-started "
                    "component(s)".format(component, len(started))
                )
                for name, component_stop in [("lftp", self.__lftp_manager.exit)] + started:
                    try:
                        component_stop()
                    except Exception:
                        self.logger.exception(
                            "Error stopping {} after a failed controller start".format(name)
                        )
                raise
            started.append((component, stop))
        self.__started = True

    def note_shutdown_requested(self):
        """
        Record that the main thread's SIGTERM/SIGINT handler has run.

        Called from the signal handler (Seedsyncarr.signal()) before it
        raises ServiceExit. Marks shutdown on the scan manager so scanners
        killed directly by the container's process-group SIGTERM are
        reported as an expected stop instead of an unexpected death (D-01).
        Takes no lock and does not touch __shutdown_event -- the auto-delete
        shutdown guard and its lock ordering are unchanged (success
        criterion 3).
        """
        self.__scan_manager.note_shutdown_requested()

    def process(self):
        """
        Advance the controller state
        This method should return relatively quickly as the heavy lifting is done by concurrent tasks
        """
        if not self.__started:
            raise ControllerError("Cannot process, controller is not started")
        self.__propagate_exceptions()
        self.__file_op_manager.cleanup_completed_processes()
        # Finished deletions have just released their reservations;
        # extractions that were held back because they can write into other
        # release folders are sent now if nothing is reserved.
        self.__file_op_manager.submit_parked_extractions(self.__root_reservations.any_held)
        self.__process_commands()
        self.__update_model()
        # The model update is where finished extraction requests are closed
        # (results applied in the pipeline, closed numbers read in
        # _update_active_file_tracking), so this is the first point at which
        # a parked root can be free.
        self.__resume_extraction_blocked_auto_deletes()
        # Periodically log memory statistics
        self.__memory_monitor.log_stats_if_due()
        # Process webhook imports
        self.__check_webhook_imports()

    def exit(self):
        self.logger.debug("Exiting controller")
        if self.__started:
            # Signal shutdown and cancel all pending auto-delete timers.
            # __shutdown_event.set() runs FIRST, inside the SAME lock as the
            # cancel loop.  This orders the signal against the callback's
            # lock-serialized final-commit step (D-02, D-04): a callback that
            # has not yet entered its final __auto_delete_lock block will see
            # the event set and return without popping imported_children or
            # dispatching delete_local.  No thread join/drain is required
            # because the lock — not a join — serializes shutdown vs dispatch.
            # Lock ordering note: exit() takes ONLY __auto_delete_lock (never
            # __model_lock).  The callback releases __model_lock before
            # re-acquiring __auto_delete_lock for the final commit, so there
            # is no circular wait and no deadlock risk.
            with self.__auto_delete_lock:
                self.__shutdown_event.set()
                for file_name, timer in list(self.__pending_auto_deletes.items()):
                    timer.cancel()
                    self.logger.debug("Canceled pending auto-delete for '{}'".format(sanitize_log_value(file_name)))
                self.__pending_auto_deletes.clear()
                self.__auto_delete_rearms.clear()
                self.__auto_delete_extraction_seen.clear()
                self.__auto_delete_extraction_waiters.clear()

            # Each cleanup runs independently: a failure in one (e.g. lftp's
            # graceful exit failing on an unsynchronized command stream) must
            # never leave the remaining child processes running.
            for component, stop in (("lftp", self.__lftp_manager.exit),
                                    ("scanner", self.__scan_manager.stop),
                                    ("file operations", self.__file_op_manager.stop),
                                    ("multiprocessing logger", self.__mp_logger.stop)):
                try:
                    stop()
                except Exception:
                    self.logger.exception("Error stopping {} during controller exit".format(component))
            self.__started = False
            self.logger.info("Exited controller")

    def get_model_files(self) -> List[ModelFile]:
        """
        Returns a copy of all the model files
        """
        with self.__model_lock:
            model_files = self.__get_model_files()
        return model_files

    def is_file_stopped(self, filename: str) -> bool:
        """
        Check if a file was explicitly stopped by the user.
        Used by AutoQueue to avoid re-queuing files that were stopped.

        :param filename: Name of the file to check
        :return: True if the file is in the stopped files set
        """
        return filename in self.__persist.stopped_file_names

    def is_staging_unavailable(self) -> bool:
        """
        Check whether new transfers must not start because the staging folder is missing.

        Owner decision D-55: True while at least one transfer is recorded in
        the staging folder (phase transferring or publishing) and that folder
        is missing from an existing downloads folder, as with an unmounted or
        locked share. The AutoQueue uses it to send nothing while the staging
        folder is unavailable.

        :return: True exactly when the D-55 condition holds
        """
        return self.__ownership.staging_unavailable() is True

    def is_staged_listing_fresh(self, filename: str) -> bool:
        """
        Check whether the staged listing is fresh enough to queue a transfer recorded in staging.

        Review WR-01: a transfer recorded in the staging folder is resumed or
        queued again only on a staged scan that is newer than the last
        outage of the staging folder and the last lftp job of that name, and
        that could read its staging folder. The AutoQueue uses it to wait for
        such a scan, so a finished release waiting to be moved is never
        submitted to lftp again on a missing, old or incomplete listing.

        :param filename: Name of the file to check
        :return: True when the name has no transfer recorded in staging, or
                 when the staged listing qualifies for it
        """
        return self.__model_pipeline.staged_listing_fresh(filename)

    def is_file_downloaded(self, filename: str) -> bool:
        """
        Check if a file was previously downloaded successfully.
        Used by AutoQueue to avoid re-queuing files that were already
        downloaded but may have been moved/deleted by external tools (e.g., Sonarr).

        :param filename: Name of the file to check
        :return: True if the file is in the downloaded files set
        """
        result = filename in self.__persist.downloaded_file_names
        if not result:
            self.logger.debug(
                "File '{}' not in downloaded list (size={}, evictions={})".format(
                    filename,
                    len(self.__persist.downloaded_file_names),
                    self.__persist.downloaded_file_names.total_evictions
                )
            )
        return result

    def evaluate_completion(self, candidates: Mapping[str, Optional[int]]) -> Dict[str, Verdict]:
        """
        Completion verdicts for every auto-queue candidate (name -> remote size).

        Runs on the controller thread (AutoQueue shares it) and never waits on
        an arr: the gate starts queue fetches on daemon workers and decides
        from the latest completed snapshots, so a first or forced fetch still
        in flight yields a hold for this cycle and a verdict on a later one.
        The gate owns refresh and backoff, so calling this every cycle is safe.
        Names absent from `candidates` leave the hold registry.
        """
        return self.__completion_gate.evaluate(candidates)

    def completion_verdict(self, name: str, remote_size: Optional[int]) -> Verdict:
        """
        Completion verdict for one root, with the same thread and non-blocking
        guarantees as evaluate_completion(). Other roots' holds are untouched.
        """
        return self.__completion_gate.verdict(name, remote_size)

    def add_model_listener(self, listener: IModelListener):
        """
        Adds a listener to the controller's model
        """
        with self.__model_lock:
            self.__model.add_listener(listener)

    def remove_model_listener(self, listener: IModelListener):
        """
        Removes a listener from the controller's model
        """
        with self.__model_lock:
            self.__model.remove_listener(listener)

    def get_model_files_and_add_listener(self, listener: IModelListener):
        """
        Adds a listener and returns the current state of model files in one atomic operation
        This guarantees that model update events are not missed or duplicated for the clients
        Without an atomic operation, the following scenarios can happen:
            1. get_model() -> model updated -> add_listener()
               The model update never propagates to client
            2. add_listener() -> model updated -> get_model()
               The model update is duplicated on client side (once through listener, and once
               through the model).
        """
        with self.__model_lock:
            self.__model.add_listener(listener)
            model_files = self.__get_model_files()
        return model_files

    def resync_model_files(self, discard_backlog: Callable[[], None]) -> List[ModelFile]:
        """
        Atomically discards a listener's queued backlog and returns a fresh
        snapshot of the current model files (Phase 124 D-03). `discard_backlog`
        runs while __model_lock is held, so no model mutation -- and therefore
        no new listener event -- can happen between the discard and the
        snapshot: events produced after the snapshot are delivered, events
        already reflected in it are never re-delivered.

        The caller must already be registered as a listener; this method does
        not add or remove listeners. `discard_backlog` must not take
        __model_lock itself (it would deadlock).
        """
        with self.__model_lock:
            discard_backlog()
            return self.__get_model_files()

    def queue_command(self, command: Command):
        self.__command_queue.put(command)

    def __get_model_files(self) -> List[ModelFile]:
        # Files are frozen (immutable) after being added to the model,
        # so we can safely return direct references without deep copying.
        # This significantly reduces memory churn on API requests.
        model_files = []
        for filename in self.__model.get_file_names():
            model_files.append(self.__model.get_file(filename))
        return model_files

    # =========================================================================
    # __update_model() helper methods
    # =========================================================================

    def _collect_scan_results(self) -> Tuple[Optional[ScannerResult], Optional[ScannerResult], Optional[ScannerResult]]:
        """Forwarding wrapper — logic lives in ModelPipeline.collect_scan_results (D-06/109-03)."""
        return self.__model_pipeline.collect_scan_results()

    def _collect_lftp_status(self) -> Optional[List[LftpJobStatus]]:
        """Forwarding wrapper — logic lives in ModelPipeline.collect_lftp_status (D-06/109-03)."""
        return self.__model_pipeline.collect_lftp_status()

    def _collect_extract_results(self) -> Tuple[Optional[ExtractStatusResult], List[ExtractCompletedResult]]:
        """Forwarding wrapper — logic lives in ModelPipeline.collect_extract_results (D-06/109-03)."""
        return self.__model_pipeline.collect_extract_results()

    def _set_import_status(self, model: Model, file_name: str) -> None:
        """Forwarding wrapper — logic lives in ModelPipeline._set_import_status (D-06/109-03).
        Kept on Controller (no leading-underscore guard in plan grep) because
        test_controller.py:212,240 assigns c._set_import_status = MagicMock() to intercept
        the __check_webhook_imports call path, which requires this name to be a method on
        Controller that Controller's own code calls via self._set_import_status(...).
        """
        return self.__model_pipeline._set_import_status(model, file_name)

    def _update_active_file_tracking(self,
                                     lftp_statuses: Optional[List[LftpJobStatus]],
                                     extract_statuses: Optional[ExtractStatusResult]) -> None:
        """
        Update the lists of actively downloading and extracting files.

        Also updates the active scanner with the combined list of active files.

        Args:
            lftp_statuses: Current LFTP job statuses, or None.
            extract_statuses: Current extract statuses, or None.
        """
        if lftp_statuses is not None:
            # A running transfer with a staging record is followed inside its
            # staging folder, as a (name, record id) pair; everything else,
            # extractions included, is followed in the downloads folder.
            staged = self.__ownership.staged_view()
            entries: List = []
            for s in lftp_statuses:
                if s.state != LftpJobStatus.State.RUNNING:
                    continue
                record = staged.get(s.name)
                if record is not None and record.phase == "transferring":
                    entries.append((s.name, record.id))
                else:
                    entries.append(s.name)
            self.__active_downloading_file_names = entries

        # Update the file operation manager's tracking of active extractions
        self.__file_op_manager.update_active_extracting_files(extract_statuses)

        # Update the active scanner's state via the scan manager
        self.__scan_manager.update_active_files(
            self.__active_downloading_file_names +
            self.__file_op_manager.get_active_extracting_file_names()
        )

    def _feed_model_builder(self,
                            remote_scan: Optional[ScannerResult],
                            local_scan: Optional[ScannerResult],
                            active_scan: Optional[ScannerResult],
                            lftp_statuses: Optional[List[LftpJobStatus]],
                            extract_statuses: Optional[ExtractStatusResult],
                            extracted_results: List) -> None:
        """Forwarding wrapper — logic lives in ModelPipeline.feed_model_builder (D-06/109-03)."""
        return self.__model_pipeline.feed_model_builder(
            remote_scan, local_scan, active_scan, lftp_statuses, extract_statuses, extracted_results
        )

    def _detect_and_track_download(self, diff: ModelDiff) -> None:
        """Forwarding wrapper — logic lives in ModelPipeline.detect_and_track_download (D-06/109-03)."""
        return self.__model_pipeline.detect_and_track_download(diff)

    def _prune_extracted_files(self) -> None:
        """Forwarding wrapper — logic lives in ModelPipeline.prune_extracted_files (D-06/109-03)."""
        return self.__model_pipeline.prune_extracted_files()

    def _apply_model_diff(self, diffs: List[ModelDiff]) -> None:
        """Forwarding wrapper — logic lives in ModelPipeline.apply_model_diff (D-06/109-03)."""
        return self.__model_pipeline.apply_model_diff(diffs)

    def _build_and_apply_model(self,
                               latest_remote_scan: Optional[ScannerResult],
                               latest_local_scan: Optional[ScannerResult] = None,
                               lftp_statuses: Optional[List[LftpJobStatus]] = None,
                               latest_active_scan: Optional[ScannerResult] = None) -> None:
        """Forwarding wrapper — logic lives in ModelPipeline.build_and_apply_model (D-06/109-03)."""
        return self.__model_pipeline.build_and_apply_model(
            latest_remote_scan, latest_local_scan, lftp_statuses, latest_active_scan)

    @staticmethod
    def _should_update_capacity(old: Optional[int], new: Optional[int]) -> bool:
        """
        >1% change gate (D-12/D-13). Returns True when the new value should be
        written to Status.storage.
        """
        if new is None:
            return False
        if old is None:
            return True
        if old == 0:
            return new != 0
        return abs(new - old) / abs(old) > 0.01

    def _update_controller_status(self,
                                  remote_scan: Optional[ScannerResult],
                                  local_scan: Optional[ScannerResult]) -> None:
        """
        Update the controller status with latest scan information.

        Writes storage capacity (Phase 74) gated by the >1% change rule
        (D-12/D-13) per-side independently (D-15). A None total/used pair
        leaves that side untouched (silent fallback per D-16).

        The UI scan fields are written from every scan; the successful-scan
        clocks (latest_successful_*_scan_time) only advance when the scan did
        not fail, so AutoQueue stability is never measured across a failed scan.
        """
        if remote_scan is not None:
            self.__context.status.controller.latest_remote_scan_time = remote_scan.timestamp
            self.__context.status.controller.latest_remote_scan_failed = remote_scan.failed
            self.__context.status.controller.latest_remote_scan_error = remote_scan.error_message
            if not remote_scan.failed:
                self.__context.status.controller.latest_successful_remote_scan_time = \
                    remote_scan.timestamp
            if remote_scan.total_bytes is not None and remote_scan.used_bytes is not None:
                # Per-field gate: total and used are independent under D-12/D-15 so
                # a sub-1% change on one must not drag the other into a write.
                if Controller._should_update_capacity(
                        self.__context.status.storage.remote_total, remote_scan.total_bytes):
                    self.__context.status.storage.remote_total = remote_scan.total_bytes
                if Controller._should_update_capacity(
                        self.__context.status.storage.remote_used, remote_scan.used_bytes):
                    self.__context.status.storage.remote_used = remote_scan.used_bytes
        if local_scan is not None:
            self.__context.status.controller.latest_local_scan_time = local_scan.timestamp
            if not local_scan.failed:
                self.__context.status.controller.latest_successful_local_scan_time = \
                    local_scan.timestamp
            if local_scan.total_bytes is not None and local_scan.used_bytes is not None:
                if Controller._should_update_capacity(
                        self.__context.status.storage.local_total, local_scan.total_bytes):
                    self.__context.status.storage.local_total = local_scan.total_bytes
                if Controller._should_update_capacity(
                        self.__context.status.storage.local_used, local_scan.used_bytes):
                    self.__context.status.storage.local_used = local_scan.used_bytes

    # =========================================================================
    # End of __update_model() helper methods
    # =========================================================================

    def __update_model(self):
        """
        Advance the model state. Delegates collect->feed->build pipeline to ModelPipeline;
        retains _update_active_file_tracking and _update_controller_status on the coordinator
        (circular-import avoidance + __active_downloading_file_names ownership, D-06/109-03).
        """
        # Pipeline runs collect, feed, and build stages; returns collected values
        # needed by the retained coordinator stages.
        latest_remote_scan, latest_local_scan, lftp_statuses, latest_extract_statuses = \
            self.__model_pipeline.update_model()

        # Retained coordinator stage: writes __active_downloading_file_names (test-pinned field)
        self._update_active_file_tracking(lftp_statuses, latest_extract_statuses)

        # Retained coordinator stage: calls Controller._should_update_capacity (circular-import guard)
        self._update_controller_status(latest_remote_scan, latest_local_scan)

        # True only after a support check passed (D-50); written every cycle,
        # next to the scan status, because a failed move or a later re-check
        # can change it. A check that was postponed while the staging folder
        # was missing is repeated here once the folder is back, so the status
        # clears without a Queue (D-75).
        self.__publisher.recheck_postponed()
        self.__context.status.controller.safe_publish_available = self.__ownership.safe_publish_available

        # The D-55 pause: False while a transfer is recorded in staging and the
        # staging folder is missing from the downloads folder. Written every
        # cycle like the line above, because the folder can go away and come
        # back at any time; the check reads the disk only while a transfer is
        # recorded in staging.
        self.__context.status.controller.staging_available = not self.is_staging_unavailable()

    def __check_webhook_imports(self):
        """
        Process webhook import events and update persist state.
        Also sets import_status on model files for UI badge display.

        Builds a comprehensive name lookup that includes both root-level
        model file names and child file names (mapped back to their root
        parent). This allows matching when Sonarr/Radarr reports a child
        file name (e.g., an episode file inside a downloaded directory).

        Thread safety: model reads and mutations are protected by __model_lock.
        Two lock windows are used to keep critical sections minimal:
          Window 1 (read): build name_to_paths (lowercased basename ->
            {case-preserving path -> root})
          Window 2 (mutate): update model import_status per imported file
        webhook_manager.process() returns only unambiguous matches: a name
        that resolves to two or more distinct model paths is rejected there,
        so nothing in Window 2 can record, badge or arm auto-delete for it.
        The webhook_manager.process() call and auto-delete scheduling run
        outside the lock (thread-safe Queue and Timer operations respectively).

        Early child credit (IMP-03): when the root is not yet committed but is
        a remote release SeedSyncarr is transferring (QUEUED/DOWNLOADING), a
        child-level notice whose child is the unique file of that name and is
        DOWNLOADED with local_size == remote_size is credited to
        imported_children[root] and persisted immediately via the persist
        callback. A notice whose child is not complete yet is kept pending
        (bounded by _PENDING_NOTICE_MAX and _PENDING_NOTICE_TTL_SECS), bound
        to its resolved model path and the root's lifecycle generation, and
        revalidated every cycle before either acceptance path: it must still
        resolve to exactly one path, equal to its stored path under its stored
        root, in the current generation. Pending notices are discarded on a
        USER requeue, a lifecycle reset or root removal (_discard_pending_notices).
        A pending notice already being tracked is also credited or kept after
        the root's transfer ends, but only within _POST_TRANSFER_GRACE_SECS
        of the root last being seen transferring and only while a local copy
        still exists (122-10, 122-13, WR-02); a FRESH notice never gets this
        treatment and still requires transfer evidence. A successful STOP or
        DELETE_LOCAL discards the root's pending notices at once (122-13,
        WR-02). Credit alone never authorizes deletion (D-14): it never
        commits the root or marks it imported. When a credited root later
        commits to downloaded, the arm-on-commit pass marks it imported and
        arms auto-delete, whose coverage guard then decides.
        """
        now = time.monotonic()
        # Window 1: Build the basename lookup under lock
        # lowercased basename -> {case-preserving relative path -> root model file name}
        # Includes both root names and all child file names. Keeping every
        # path per basename (instead of last-writer-wins) lets process()
        # detect a name that is ambiguous across or within releases. Only
        # the key is lowercased, so case-distinct paths stay distinct.
        name_to_paths: Dict[str, Dict[str, str]] = {}
        with self.__model_lock:
            for root_name in self.__model.get_file_names():
                name_to_paths.setdefault(root_name.lower(), {})[root_name] = root_name
                try:
                    root_file = self.__model.get_file(root_name)
                    if root_file.remote_size is not None and root_file.state in (
                            ModelFile.State.DOWNLOADING, ModelFile.State.QUEUED):
                        self.__last_transferring_at[root_name] = now
                    if root_file.is_dir:
                        # BFS over children carrying each child's parent path.
                        # Paths are '/'-joined identity keys built from names,
                        # not filesystem paths.
                        frontier = collections.deque(
                            (c, root_name) for c in root_file.get_children()
                        )
                        while frontier:
                            child, parent_path = frontier.popleft()
                            child_path = parent_path + "/" + child.name
                            name_to_paths.setdefault(child.name.lower(), {})[child_path] = root_name
                            frontier.extend((g, child_path) for g in child.get_children())
                except ModelError:
                    self.logger.debug("ModelError looking up '{}' for webhook mapping".format(sanitize_log_value(root_name)))
            # Bound __last_transferring_at by the model so it cannot grow
            # without limit (T-122-62): drop any root that has left the model.
            model_names_now = set(self.__model.get_file_names())
            for stale_root in set(self.__last_transferring_at) - model_names_now:
                del self.__last_transferring_at[stale_root]
            # The fresh-claim times are bounded the same way.
            for stale_root in set(self.__fresh_claim_at) - model_names_now:
                del self.__fresh_claim_at[stale_root]

        # Revalidate every pending notice against the CURRENT lookup before it
        # can reach either acceptance path below. A replayed notice must pass
        # the same exactly-one-path rule WebhookManager.process applies to a
        # fresh event, still resolve to the path it was bound to, and belong
        # to the root's current transfer lifecycle.
        for key, notice in list(self.__pending_child_notices.items()):
            if self._revalidate_pending_notice(notice, name_to_paths, now) is not None:
                self.__pending_child_notices.pop(key, None)

        # Process outside lock -- webhook_manager only touches its own thread-safe Queue.
        # Commands run before this pass in process(), so an import queued
        # before a re-grab command would otherwise be credited to the new
        # transfer (D-16). The stored time is the moment the claim was
        # created (claim() reads it, not a clock read after the command), so
        # an import that arrives during the lftp submission is newer than it
        # and passes.
        fresh = self.__webhook_manager.process(name_to_paths, not_before=dict(self.__fresh_claim_at))

        # Pending notices first, then fresh events; one entry per
        # (root, matched) key. Value = the resolved model path, or None when
        # the name has no single path under the root (only possible for an
        # injected event); a None path is never kept pending.
        events: "collections.OrderedDict[Tuple[str, str], Optional[str]]" = collections.OrderedDict()
        for key, notice in self.__pending_child_notices.items():
            events[key] = notice.path
        for root_name, matched_name in fresh:
            key = (root_name, matched_name)
            if key not in events:
                events[key] = self.__resolve_path(name_to_paths, root_name, matched_name)

        # Roots that passed the evidence gate (or committed holding credits);
        # only these are recorded as imported and scheduled for auto-delete.
        accepted_roots = set()
        persist_changed = False
        transferring_states = (ModelFile.State.DOWNLOADING, ModelFile.State.QUEUED)
        # Window 2: credit / record imports under a single lock
        with self.__model_lock:
            for (root_name, matched_name), path in events.items():
                key = (root_name, matched_name)
                # Evidence gate: only record imports for releases with
                # download evidence — already committed to downloaded, or a
                # complete local copy of a remote release (committed here,
                # covering the race where the arr imports before the next
                # model build runs the commit pass). A match with no
                # evidence (incident 2026-08-21: a foreign local-only dir
                # like 'iplayer' matched via a child basename) is logged
                # and ignored so it can never arm auto-delete.
                if root_name not in self.__persist.downloaded_file_names:
                    try:
                        root_file = self.__model.get_file(root_name)
                    except ModelError:
                        root_file = None
                    # A staged or unverified item is not downloaded whatever
                    # its sizes say: a staged size is not a copy in the
                    # downloads folder, and an unverified copy was not
                    # confirmed as SeedSyncarr's. Committing it here would
                    # stop auto-queue from resuming the genuine partial.
                    has_evidence = (
                        root_file is not None and
                        root_file.remote_size is not None and
                        root_file.local_size is not None and
                        root_file.local_size >= root_file.remote_size and
                        self.__ownership.phase(root_name) not in ("transferring", "publishing", "unverified")
                    )
                    if not has_evidence:
                        # The root may still be transferring (incident
                        # 2026-10-09, Days of Hope: three episode notices
                        # arrived ~1 min before the pack committed and were
                        # lost). Credit a fully transferred child now; keep a
                        # notice whose child is not visible as complete yet.
                        # A credit writes imported_children ONLY: it never
                        # commits the root, never marks it imported and never
                        # arms auto-delete, so whole-folder deletion still
                        # needs the root committed plus full coverage.
                        transferring = (
                            root_file is not None and
                            root_file.remote_size is not None and
                            root_file.state in transferring_states
                        )
                        # Post-transfer window (122-10, D-06c; narrowed
                        # 122-13, WR-02): the root's lftp job can end (no
                        # LftpJobStatus leaves it DEFAULT) with the local scan
                        # still lagging, or -- only reachable when a test
                        # injects the model directly and skips the commit
                        # pass -- the root can already show DOWNLOADED with a
                        # stale size aggregate, in both cases before the
                        # commit pass has run (2026-10-22 sandbox:
                        # SSA122.Alpha2.S01). A key still present in
                        # __pending_child_notices here has, this very cycle,
                        # passed _revalidate_pending_notice (same lifecycle
                        # generation, unique path, not expired) and could
                        # only have been kept while this root was
                        # DOWNLOADING/QUEUED -- a stronger known-tracked-root
                        # signal than a fresh notice ever gets. Such a notice
                        # is still credited or kept here only within
                        # _POST_TRANSFER_GRACE_SECS of the root last being
                        # seen transferring and only while it still has both
                        # a remote and a local copy -- a stopped or failed
                        # transfer, or a deleted local copy, must not be
                        # covered. A FRESH notice (never pending) for a root
                        # that is not transferring still needs transfer
                        # evidence, unchanged (incident 2026-08-21: a foreign
                        # local-only dir matched via a child basename).
                        post_transfer_pending = (
                            key in self.__pending_child_notices and
                            root_file is not None and
                            root_file.remote_size is not None and
                            root_file.local_size is not None and
                            root_name in self.__last_transferring_at and
                            now - self.__last_transferring_at[root_name] <
                            _POST_TRANSFER_GRACE_SECS
                        )
                        # A root-level notice for a directory root carries
                        # no per-child information: replayed at commit it
                        # would mark the pack imported with no
                        # imported_children entry, and the coverage guard
                        # would grandfather the whole pack for deletion.
                        # Only child-level notices are credited or kept.
                        root_level_dir = (
                            (transferring or post_transfer_pending) and root_file.is_dir and
                            matched_name.lower() == root_name.lower()
                        )
                        # A notice that was kept while this root transferred,
                        # but whose root has since dropped out of the grace
                        # window or lost its local copy, must not be revived
                        # (122-13, WR-02): a stopped, failed or re-transferred
                        # attempt must not be credited from the old notice.
                        # This runs before the unconditional drop below so
                        # its own, more specific reason is logged and no
                        # import credit is ever recorded for it.
                        if key in self.__pending_child_notices and not transferring and \
                                not post_transfer_pending and root_file is not None and \
                                root_file.remote_size is not None and path is not None:
                            self.__pending_child_notices.pop(key, None)
                            reason = (
                                "local copy gone" if root_file.local_size is None
                                else "no transfer seen for over {} s without commit".format(
                                    _POST_TRANSFER_GRACE_SECS
                                )
                            )
                            self.logger.warning(
                                "Discarding pending webhook import '{}' for '{}': {}; "
                                "no import credit recorded".format(
                                    sanitize_log_value(matched_name), sanitize_log_value(root_name),
                                    reason
                                )
                            )
                            continue
                        if (not transferring and not post_transfer_pending) or \
                                path is None or root_level_dir:
                            self.__pending_child_notices.pop(key, None)
                            self.logger.warning(
                                "Ignoring webhook import for '{}': not downloaded "
                                "by SeedSyncarr (no transfer evidence)".format(
                                    sanitize_log_value(root_name)
                                )
                            )
                            continue
                        post_transfer_only = post_transfer_pending and not transferring
                        if post_transfer_only:
                            self.logger.debug(
                                "Keeping webhook notice '{}' for '{}': transfer "
                                "finished, awaiting commit".format(
                                    sanitize_log_value(matched_name), sanitize_log_value(root_name)
                                )
                            )
                        credit_reason = "transfer finished, awaiting commit" if post_transfer_only \
                            else "root still transferring"
                        if matched_name.lower() != root_name.lower() and \
                                self.__credit_early_child(root_file, root_name, matched_name,
                                                          reason=credit_reason):
                            self.__pending_child_notices.pop(key, None)
                            persist_changed = True
                            continue
                        self.__keep_pending_notice(
                            root_name, matched_name, path, now,
                            reason=credit_reason,
                        )
                        continue
                    self.logger.info(
                        "Committing '{}' to downloaded list on import evidence".format(
                            sanitize_log_value(root_name)
                        )
                    )
                    self.__persist.downloaded_file_names.add(root_name)
                # Accepted. A replayed notice only gets here after passing
                # revalidation this cycle, so it is consumed now.
                self.__pending_child_notices.pop(key, None)
                accepted_roots.add(root_name)
                persist_changed = True
                # Backward-compat root tracking (D-05) -- drives UI badge + existing dedup
                self.__persist.imported_file_names.add(root_name)
                # Per-child tracking (D-07) -- lowercased basename for case-insensitive
                # comparison in the coverage guard. See matched_name comment in
                # WebhookManager.process docstring.
                #
                # WR-01 guard: skip add_imported_child when the webhook's matched_name
                # is the root itself (e.g. Sonarr's releaseTitle/series.title fallback
                # chain when episodeFile.sourcePath is absent from the payload). A
                # root-level match carries no per-child information; recording the
                # root name as a "child" would poison imported_children[root] with a
                # useless value and block auto-delete indefinitely on real packs.
                # Leaving the key absent lets D-14 grandfather the root as fully
                # imported, preserving pre-phase-75 auto-delete behavior for the
                # releaseTitle/series.title fallback paths.
                if matched_name.lower() != root_name.lower():
                    self.__persist.add_imported_child(root_name, matched_name.lower())
                # Sanitize webhook-supplied matched_name and remote-scanner-sourced
                # root_name before logging to prevent log-injection (CWE-117).
                safe_matched = sanitize_log_value(matched_name)
                self.logger.info(
                    "Recorded webhook import: '{}' (child: '{}')".format(
                        sanitize_log_value(root_name), safe_matched
                    )
                )
                self._set_import_status(self.__model, root_name)

            # Arm on commit (level-triggered every cycle, so it also covers a
            # restart): a root holding early credits that has since committed
            # to downloaded is marked imported and scheduled like a webhook
            # accept. Coverage still decides whether the Timer deletes.
            model_names = self.__model.get_file_names()
            for root_name in list(self.__persist.imported_children.keys()):
                if root_name not in self.__persist.downloaded_file_names or \
                        root_name in self.__persist.imported_file_names or \
                        root_name not in model_names:
                    continue
                self.__persist.imported_file_names.add(root_name)
                self._set_import_status(self.__model, root_name)
                self.logger.info(
                    "Import credit for '{}' applied on commit".format(sanitize_log_value(root_name))
                )
                accepted_roots.add(root_name)
                persist_changed = True

        # Persist outside every controller lock (the callback takes only the
        # persist-file lock). A failure is logged; the periodic save retries.
        if persist_changed and self.__persist_callback is not None:
            try:
                self.__persist_callback()
            except Exception as e:
                self.logger.warning(
                    "Immediate persist after import credit failed: {}".format(type(e).__name__)
                )

        # Schedule auto-deletes outside lock -- Timer operations only.
        # Only roots that passed the evidence gate are scheduled; the set
        # also de-duplicates roots (two child webhooks in one cycle would
        # otherwise re-arm the same root's timer -- benign but wasteful).
        # An import alone never arms deletion (PRUNE-03): the root must also
        # have SeedSyncarr's own ownership record (PRUNE-02, PRUNE-04). The
        # evidence gate and the import-evidence commit above only record
        # imports and feed the downloaded list; they never write ownership.
        # The content check runs when the Timer fires.
        if accepted_roots and self.__context.config.autodelete.enabled:
            for root_name in accepted_roots:
                reason = self.__ownership.record_reason(root_name)
                if reason is not None:
                    self.__ownership.log_skip(root_name, reason)
                    continue
                self.__schedule_auto_delete(root_name)

    @staticmethod
    def __resolve_path(name_to_paths: Dict[str, Dict[str, str]],
                       root_name: str, matched_name: str) -> Optional[str]:
        """The single model path matched_name resolves to under root_name, or None."""
        candidates = name_to_paths.get(matched_name.lower()) or {}
        if len(candidates) != 1:
            return None
        path, owner = next(iter(candidates.items()))
        return path if owner == root_name else None

    def __credit_early_child(self, root_file: ModelFile, root_name: str, matched_name: str,
                             reason: str = "root still transferring") -> bool:
        """Credit matched_name to imported_children[root_name] if that child is
        fully transferred. Caller holds __model_lock and has checked that
        either the root is a remote release SeedSyncarr is transferring, or
        it holds a revalidated pending notice for this child within the
        post-transfer grace window (122-10, D-06c; 122-13, WR-02).

        The child must be the unique non-directory descendant with that name,
        in state DOWNLOADED with local_size == remote_size. reason documents
        why the credit applies, for the INFO line below: the root is still
        transferring, or (122-13, WR-03) its transfer has ended but it has
        not yet committed.
        """
        target = matched_name.lower()
        matches = []
        frontier = collections.deque(root_file.get_children())
        while frontier:
            node = frontier.popleft()
            if not node.is_dir and node.name.lower() == target:
                matches.append(node)
            frontier.extend(node.get_children())
        if len(matches) != 1:
            return False
        child = matches[0]
        if child.state != ModelFile.State.DOWNLOADED or child.remote_size is None or \
                child.local_size != child.remote_size:
            return False
        self.__persist.add_imported_child(root_name, target)
        self.logger.info(
            "Credited early import of '{}' in '{}' ({})".format(
                sanitize_log_value(matched_name), sanitize_log_value(root_name), reason
            )
        )
        return True

    def __keep_pending_notice(self, root_name: str, matched_name: str, path: str, now: float,
                              reason: str = "root still transferring") -> None:
        """Hold a notice that cannot be credited yet (controller thread only).

        reason documents why it is being kept, for the DEBUG line below: the
        root is still transferring, or (122-10, D-06c) its transfer has
        ended but it has not yet committed and this notice was already
        pending in the current lifecycle.
        """
        key = (root_name, matched_name)
        if key not in self.__pending_child_notices:
            self.__pending_child_notices[key] = _PendingNotice(
                root_name, matched_name, path,
                self.__root_lifecycle_generation[root_name], now,
            )
            while len(self.__pending_child_notices) > _PENDING_NOTICE_MAX:
                (old_root, old_matched), _ = self.__pending_child_notices.popitem(last=False)
                self.logger.warning(
                    "Dropping oldest pending webhook import '{}' for '{}': more than {} "
                    "pending notices".format(
                        sanitize_log_value(old_matched), sanitize_log_value(old_root),
                        _PENDING_NOTICE_MAX
                    )
                )
        self.logger.debug(
            "Deferring webhook notice '{}' for '{}': {}".format(
                sanitize_log_value(matched_name), sanitize_log_value(root_name), reason
            )
        )

    def _revalidate_pending_notice(self, notice: _PendingNotice,
                                   name_to_paths: Dict[str, Dict[str, str]],
                                   now: float) -> Optional[str]:
        """Check a pending notice against the current model lookup.

        Returns None if the notice may be replayed this cycle, otherwise the
        reason it must be discarded (already logged). Applies the same
        exactly-one-path rule WebhookManager.process uses for fresh events,
        then requires that path to be the one the notice was bound to, under
        the same root, in the root's current lifecycle generation. Controller
        thread only.
        """
        safe_child = sanitize_log_value(notice.matched_name)
        safe_root = sanitize_log_value(notice.root_name)
        if notice.generation != self.__root_lifecycle_generation[notice.root_name]:
            self.logger.debug(
                "Discarding pending webhook import '{}' for '{}': lifecycle generation "
                "changed".format(safe_child, safe_root)
            )
            return "lifecycle generation changed"
        candidates = name_to_paths.get(notice.matched_name.lower()) or {}
        if len(candidates) > 1:
            self.logger.warning(
                "Pending webhook import '{}' is ambiguous: matches {} distinct SeedSyncarr "
                "paths in release(s) {} ({}); "
                "no import credit or automatic cleanup authorized".format(
                    safe_child, len(candidates),
                    _format_capped(sorted(set(candidates.values()))),
                    _format_capped(sorted(candidates)),
                )
            )
            return "ambiguous"
        if candidates.get(notice.path) != notice.root_name:
            self.logger.warning(
                "Discarding pending webhook import '{}': it no longer resolves to '{}' in "
                "'{}' (no import credit or automatic cleanup authorized)".format(
                    safe_child, sanitize_log_value(notice.path), safe_root
                )
            )
            return "path gone"
        if now - notice.inserted_at >= _PENDING_NOTICE_TTL_SECS:
            self.logger.warning(
                "Pending webhook import '{}' for '{}' expired after {} s without the "
                "file being seen fully transferred; no import credit recorded".format(
                    safe_child, safe_root, _PENDING_NOTICE_TTL_SECS
                )
            )
            return "expired"
        return None

    def _on_root_lifecycle_reset(self, name: str, cause: str) -> None:
        """Single reset entry point for the per-root caches that must not
        survive into a new download lifecycle: the completion gate's cached
        proof (dropped and fenced) and the root's pending import notices.

        Called by ModelPipeline on the same-name re-grab reset and when a root
        leaves the model. Runs on the controller thread with __model_lock
        already held, so it must not acquire that lock.
        """
        self.__completion_gate.invalidate(name, cause)
        self._discard_pending_notices(name, cause)
        self._cancel_auto_delete(name, cause)

    def _cancel_auto_delete(self, root_name: str, cause: str) -> None:
        """Cancel root_name's pending auto-delete and forget its deferrals.

        Called on a USER requeue and on a root lifecycle reset: a Timer armed
        for the previous lifecycle must never fire against the new copy (it
        would see no per-child tracking and grandfather the root as fully
        imported). Bumping the epoch also neutralizes a Timer that has
        already started running. Takes only __auto_delete_lock, so it is safe
        under __model_lock (lock order __model_lock -> __auto_delete_lock).
        """
        with self.__auto_delete_lock:
            self.__auto_delete_epochs[root_name] += 1
            timer = self.__pending_auto_deletes.pop(root_name, None)
            if timer is not None:
                timer.cancel()
            self.__auto_delete_rearms.pop(root_name, None)
            self.__auto_delete_extraction_seen.discard(root_name)
            # The lifecycle a parked attempt belonged to is over.
            self.__auto_delete_extraction_waiters.pop(root_name, None)
        if timer is not None:
            self.logger.info(
                "Cancelled pending auto-delete of '{}': {}".format(
                    sanitize_log_value(root_name), cause
                )
            )

    def __auto_delete_stale(self, file_name: str, epoch: Optional[int]) -> bool:
        """True if a Timer stamped with epoch belongs to a cancelled lifecycle.

        Caller MUST hold __auto_delete_lock. epoch None (a direct call, not a
        Timer firing) is never stale.
        """
        return epoch is not None and epoch != self.__auto_delete_epochs[file_name]

    def _discard_pending_notices(self, root_name: str, cause: str) -> int:
        """Drop every pending import notice for root_name and start a new
        transfer-lifecycle generation for it. Returns the number dropped.

        Controller thread only. Called after a USER QUEUE (an explicit
        transfer reset that clears the root's import tracking), on the
        same-name re-grab lifecycle reset and root removal, and on a
        successful STOP or DELETE_LOCAL (122-13, WR-02). The generation is
        bumped even when nothing was pending, so no notice recorded under the
        previous lifecycle can ever be credited to the new one.
        """
        keys = [k for k, n in self.__pending_child_notices.items() if n.root_name == root_name]
        for key in keys:
            del self.__pending_child_notices[key]
        self.__last_transferring_at.pop(root_name, None)
        self.__root_lifecycle_generation[root_name] += 1
        if keys:
            self.logger.info(
                "Discarded {} pending import notice(s) for '{}': {}".format(
                    len(keys), sanitize_log_value(root_name), cause
                )
            )
        else:
            self.logger.debug(
                "No pending import notices to discard for '{}': {}".format(
                    sanitize_log_value(root_name), cause
                )
            )
        return len(keys)

    def __schedule_auto_delete(self, file_name: str):
        """Schedule auto-delete of local file after safety delay.

        This is the fresh arm from a webhook import: it resets the deferral
        counter so a new import cycle gets a full retry budget.
        """
        with self.__auto_delete_lock:
            self.__auto_delete_rearms.pop(file_name, None)
            self.__auto_delete_extraction_seen.discard(file_name)
            # A fresh arm from a new import supersedes a parked attempt.
            self.__auto_delete_extraction_waiters.pop(file_name, None)
            delay = self.__arm_auto_delete_timer(file_name)
            self.logger.info(
                "Scheduled auto-delete of '{}' in {} seconds".format(sanitize_log_value(file_name), delay)
            )

    def __arm_auto_delete_timer(self, file_name: str) -> int:
        """Start (or restart) the auto-delete Timer for file_name; returns the delay.

        Caller MUST hold __auto_delete_lock.
        """
        # Cancel existing timer if file was re-detected
        if file_name in self.__pending_auto_deletes:
            self.__pending_auto_deletes[file_name].cancel()
            del self.__pending_auto_deletes[file_name]

        delay = self.__context.config.autodelete.delay_seconds
        timer = threading.Timer(delay, self.__execute_auto_delete,
                                args=[file_name, self.__auto_delete_epochs[file_name]])
        timer.daemon = True  # Don't prevent process exit
        self.__pending_auto_deletes[file_name] = timer
        timer.start()
        return delay

    def __defer_auto_delete(self, file_name: str, reason: str, epoch: Optional[int] = None,
                            extraction_seen: bool = False):
        """Re-arm the auto-delete Timer after a retriable skip.

        Bounded by _AUTO_DELETE_MAX_REARMS consecutive deferrals per root. On
        exhaustion the root is dropped with one WARNING (a later webhook
        import arms it afresh), unless an extraction that can write into its
        folder is open at that moment (its own or another root's), whatever
        reason the last deferral gave, or such an extraction held the root
        back at an earlier deferral of this budget. Then it is parked in
        __auto_delete_extraction_waiters and rescheduled once no open
        extraction marks it, because an extraction or a backlog of them can
        legitimately outlast the budget and the arm-on-commit loop never arms
        an already imported root again.

        extraction_seen is the Timer guards' own reading that an open
        extraction held this firing back; it is passed because the request
        can close between that reading and the re-read below.

        Called OUTSIDE __model_lock, same pattern as the webhook path. Runs
        under __auto_delete_lock so it is ordered against exit(): once the
        shutdown event is set no new Timer is ever armed (BUG-03 criterion #1
        holds for re-armed timers too).
        """
        # The manager's request table says whether an extraction that can
        # write into this root's folder is open; it takes only its own leaf
        # lock. `is True` so a bare mock never counts as an open extraction.
        extraction_open = self.__file_op_manager.is_extraction_pending(file_name) is True
        with self.__auto_delete_lock:
            if self.__shutdown_event.is_set():
                return
            if self.__auto_delete_stale(file_name, epoch):
                return  # lifecycle cancelled while this Timer ran: never re-arm
            if extraction_open or extraction_seen is True:
                self.__auto_delete_extraction_seen.add(file_name)
            attempt = self.__auto_delete_rearms.get(file_name, 0) + 1
            if attempt > _AUTO_DELETE_MAX_REARMS:
                self.__auto_delete_rearms.pop(file_name, None)
                seen = file_name in self.__auto_delete_extraction_seen
                self.__auto_delete_extraction_seen.discard(file_name)
                blocked = extraction_open or seen
                waiters = self.__auto_delete_extraction_waiters
                if blocked and (file_name in waiters or len(waiters) < _AUTO_DELETE_MAX_EXTRACTION_WAITERS):
                    waiters[file_name] = self.__auto_delete_epochs[file_name]
                    self.logger.info(
                        "Auto-delete of '{}' paused after {} deferrals: {}; "
                        "it will be rescheduled when the extraction ends".format(
                            sanitize_log_value(file_name), _AUTO_DELETE_MAX_REARMS, reason
                        )
                    )
                    return
                self.logger.warning(
                    "Auto-delete given up for '{}' after {} deferrals; last reason: {}. "
                    "Local copy left in place".format(
                        sanitize_log_value(file_name), _AUTO_DELETE_MAX_REARMS, reason
                    )
                )
                return
            self.__auto_delete_rearms[file_name] = attempt
            delay = self.__arm_auto_delete_timer(file_name)
            self.logger.info(
                "Auto-delete deferred for '{}' (attempt {}/{}): {}; retrying in {} s".format(
                    sanitize_log_value(file_name), attempt, _AUTO_DELETE_MAX_REARMS, reason, delay
                )
            )

    def __clear_auto_delete_rearms(self, file_name: str):
        """Forget the deferral counter for file_name (success or terminal skip).

        Safe to call while holding __model_lock: the lock order is __model_lock
        THEN __auto_delete_lock, and exit() never takes __model_lock.

        The per-root reservation (__root_reservations) is the OUTERMOST lock:
        __execute_auto_delete takes it before __model_lock, so the full order
        is reservation -> __model_lock -> __auto_delete_lock. exit() never
        takes it. __defer_auto_delete may run while it is held (it only takes
        __auto_delete_lock). On the delete path the reservation outlives
        __execute_auto_delete: it is handed to delete_local and released by
        FileOperationManager.cleanup_completed_processes from process() once
        the deletion child has exited.
        """
        with self.__auto_delete_lock:
            self.__auto_delete_rearms.pop(file_name, None)
            self.__auto_delete_extraction_seen.discard(file_name)

    def __resume_extraction_blocked_auto_deletes(self) -> None:
        """Re-arm parked roots that no open extraction marks any more.

        Controller thread, called with no lock held. This arms an ordinary
        Timer and decides nothing about deletion. When it fires after the
        safety delay, __execute_auto_delete runs every gate again from the
        top: feature enabled, epoch, reservation, the item still in the
        model, the ownership record, dry-run, the state guard, the
        submitted-unobserved guard, the extraction guard, the pack and
        import-coverage guard, and the ownership content check. A
        root that became ineligible while it was parked is skipped or deferred
        there exactly as if a new import had armed it. No import webhook is
        needed and none is simulated: the import this root already has is
        still on record, which is checked here before re-arming.

        Lock order is kept: __model_lock and __auto_delete_lock are taken one
        after the other, never nested here, and no reservation is taken.
        """
        with self.__auto_delete_lock:
            if self.__shutdown_event.is_set() or not self.__auto_delete_extraction_waiters:
                return
            parked = list(self.__auto_delete_extraction_waiters.items())
        for name, epoch in parked:
            if self.__file_op_manager.is_extraction_pending(name) is not False:
                continue  # still blocked: stays parked
            with self.__model_lock:
                still_imported = name in self.__persist.imported_file_names
            with self.__auto_delete_lock:
                if self.__shutdown_event.is_set():
                    return
                if self.__auto_delete_extraction_waiters.get(name) != epoch:
                    continue  # removed or replaced meanwhile
                del self.__auto_delete_extraction_waiters[name]
                if epoch != self.__auto_delete_epochs[name]:
                    why = "its auto-delete lifecycle was cancelled"
                elif not still_imported:
                    why = "it is no longer recorded as imported"
                elif name in self.__pending_auto_deletes:
                    why = "a newer auto-delete is already scheduled"
                else:
                    why = None
                if why is None:
                    self.__auto_delete_rearms.pop(name, None)
                    self.__auto_delete_extraction_seen.discard(name)
                    delay = self.__arm_auto_delete_timer(name)
            if why is not None:
                self.logger.debug("Parked auto-delete of '{}' dropped: {}".format(
                    sanitize_log_value(name), why
                ))
            else:
                self.logger.info(
                    "Auto-delete of '{}' rescheduled in {} seconds: "
                    "the extraction that held it back has ended".format(sanitize_log_value(name), delay)
                )

    def __execute_auto_delete(self, file_name: str, epoch: Optional[int] = None):
        """Execute auto-delete of local file (called by Timer after delay).

        Thread safety: the model.get_file() call is protected by __model_lock.
        delete_local() runs OUTSIDE the lock -- it spawns a subprocess, and
        holding the lock across a blocking subprocess call would starve model
        updates on the controller thread.

        ModelFile is frozen (immutable) after being added to the model, so
        the `file` reference is safe to use after releasing the lock.

        Skip semantics: a skip for a retriable reason (root or a child still
        mid-lifecycle, pack not fully imported yet, extraction pending,
        completion not verified yet, folder briefly unreadable) re-arms the
        Timer through __defer_auto_delete, bounded by _AUTO_DELETE_MAX_REARMS.
        Terminal skips (feature disabled, dry-run, file gone from the model,
        no ownership record, content not owned or changed since the
        transfer, BFS node limit, duplicate video basenames) never re-arm and
        clear the deferral counter. Dry-run is evaluated after the record
        gate and always runs the content check before it reports.

        epoch is the root's auto-delete epoch when the Timer was armed; a
        Timer whose lifecycle was cancelled (_cancel_auto_delete) is a no-op.
        """
        # Remove from tracking dict; entry guard for shutdown (BUG-03 criterion #2).
        # Checking __shutdown_event inside __auto_delete_lock is the fast-path:
        # if exit() has already set the event under the same lock, we can return
        # immediately without doing any model read — the callback is a no-op.
        with self.__auto_delete_lock:
            if self.__auto_delete_stale(file_name, epoch):
                # Cancelled lifecycle: leave any newer Timer and counter alone.
                return
            self.__pending_auto_deletes.pop(file_name, None)
            if self.__shutdown_event.is_set():
                return

        # Re-check config -- user might have disabled auto-delete after timer was scheduled
        if not self.__context.config.autodelete.enabled:
            self.logger.info(
                "Auto-delete skipped for '{}': feature was disabled".format(sanitize_log_value(file_name))
            )
            self.__clear_auto_delete_rearms(file_name)
            return

        # Per-root reservation, taken BEFORE __model_lock (outermost lock). It
        # serializes this decision-to-deletion window against a QUEUE
        # submission for the same root: both this method and
        # __process_commands release __model_lock before acting, so the model
        # lock alone cannot stop a QUEUE landing between the guards below and
        # delete_local. Non-blocking: a held root defers (retriable, bounded
        # by the re-arm budget).
        reservation = self.__root_reservations.acquire(file_name, "auto-delete")
        if reservation is None:
            self.__defer_auto_delete(file_name, "root operation in progress", epoch)
            return
        # Set once the reservation is handed to delete_local, which then owns
        # it until the deletion child exits. Every other path releases it in
        # the finally below.
        handed_off = False
        try:
            # Get file from model under lock -- ensures file still exists in model
            # at the moment we read it, preventing use of a stale reference.
            # State guards also run under the lock so we check against a consistent
            # snapshot of the model (states can flip as scanners update).
            deletable_states = (
                ModelFile.State.DEFAULT,
                ModelFile.State.DOWNLOADED,
                ModelFile.State.EXTRACTED,
            )
            # Set to a human-readable reason when the delete must be retried later;
            # the re-arm itself happens after __model_lock is released.
            defer_reason = None
            # True when an open extraction held this firing back, as the
            # guards saw it (passed on to __defer_auto_delete, D-25).
            extraction_seen = False
            with self.__model_lock:
                try:
                    file = self.__model.get_file(file_name)
                except ModelError:
                    self.logger.debug(
                        "File '{}' no longer in model, skipping auto-delete".format(sanitize_log_value(file_name))
                    )
                    self.__clear_auto_delete_rearms(file_name)
                    return

                # Record gate: deletion needs SeedSyncarr's own ownership
                # record, created only when a transfer starts into an empty
                # destination. Membership in the downloaded list is not
                # evidence of a transfer (it is also filled by name/size
                # matching and by import webhooks) and is no longer consulted
                # here (PRUNE-04). Terminal: logged once per reason, the import
                # credits are kept.
                reason = self.__ownership.record_reason(file_name)
                if reason is not None:
                    self.__ownership.log_skip(file_name, reason)
                    self.__clear_auto_delete_rearms(file_name)
                    return

                # Dry-run: a final answer for this firing that never defers on
                # lifecycle state, coverage or a transient ownership reason,
                # and that reports ownership truthfully. The content check
                # therefore always runs, whatever the state, so dry-run never
                # says "would delete" for an item the ownership rule would
                # refuse. Because this sits below the reservation, a dry-run
                # firing is deferred like a real one while another operation
                # holds the item: the content check must not read a folder a
                # queue submission or a deletion is working on.
                if self.__context.config.autodelete.dry_run:
                    content = self.__ownership.content_reason(file_name)
                    if content is not None:
                        self.__ownership.log_skip(file_name, content)
                    else:
                        self.logger.info(
                            "DRY-RUN: Would delete local file '{}'".format(sanitize_log_value(file_name))
                        )
                    self.__clear_auto_delete_rearms(file_name)
                    return

                # State guard: do not delete a file that is mid-lifecycle. Mirrors
                # __handle_delete_command so the Timer path cannot race an in-flight
                # sync, queue, or extract when a re-download arrives between
                # scheduling and firing (e.g., Deluge re-seed triggers a re-sync).
                # Retriable: the root will become deletable once the transfer or
                # extraction finishes (incident 2026-09-16: webhook accepted while
                # the root was EXTRACTING; the one-shot skip stranded the copy).
                if file.state not in deletable_states:
                    defer_reason = "file is in state {}".format(str(file.state))
                    # The root's own extraction is running and its request is
                    # open: this deferral was held back by an extraction.
                    extraction_seen = file.state == ModelFile.State.EXTRACTING and \
                        self.__file_op_manager.is_extraction_pending(file_name) is True

                # Submitted-but-unobserved guard (DEL-01): lftp accepted a
                # QUEUE for this root but no successful status has observed
                # the job yet, so the model may still show the stale-retained
                # DOWNLOADED state (XFER-02). Never delete a copy lftp is about
                # to overwrite. Retriable through __defer_auto_delete: once a
                # successful status (even an empty one) clears the set, the
                # next firing proceeds if the other guards pass -- the job
                # need not appear active. Runs before the pack/coverage scan so
                # a submitted directory root defers without walking children.
                elif file_name in self.__lftp_manager.submitted_unobserved_file_names():
                    defer_reason = "transfer submitted, awaiting lftp status"

                # Extraction guard: the model shows EXTRACTING only after a
                # status from the extract process has been built into it, and
                # stops showing it before the outputs are on record. The
                # manager's request table is the synchronous evidence, filled
                # inside a root reservation when an EXTRACT is accepted and
                # cleared only when the request's outcome has been applied, so
                # pruning is kept away from every folder an open extraction is
                # set up to write to, and this method never judges a folder
                # whose extraction outputs are still on their way to the
                # ownership record. The mark is true for every item while an
                # extraction that can publish outside its own folder is open.
                # What a symbolic link swapped in during an extraction, or
                # mounts invisible on the configured paths, can still do is the
                # accepted remainder T-131-84 (D-26). Retriable through
                # __defer_auto_delete like the guard above it.
                elif self.__file_op_manager.is_extraction_pending(file_name):
                    defer_reason = _AUTO_DELETE_REASON_EXTRACTION
                    extraction_seen = True

                # Pack guard + coverage-basename collection: delegated to AutoDeleteManager.
                # run_bfs_and_coverage performs BFS over descendants in a single pass:
                # (a) Pack guard: skip if ANY child is in an active state. Prevents wiping
                #     a season pack while a sibling is still being downloaded or extracted
                #     (Sonarr's per-episode webhook schedules the pack root).
                # (b) Coverage collection: gather lowercased basenames of all on-disk
                #     video children for the coverage guard (D-08, D-09).
                # Caller holds __model_lock; AutoDeleteManager acquires NO lock (D-03).
                elif file.is_dir:
                    skip, reason, _on_disk_videos = self.__auto_delete_mgr.run_bfs_and_coverage(
                        file, file_name, deletable_states
                    )
                    if skip:
                        if reason in _AUTO_DELETE_TERMINAL_SKIPS:
                            # Terminal skip: Timer does not re-arm. Clear the
                            # per-child entry so imported_children isn't stranded
                            # on a permanently-oversized pack or a pack with
                            # duplicate video basenames. All other skip paths are
                            # retriable and leave the entry intact.
                            self.__persist.imported_children.pop(file_name, None)
                            self.__clear_auto_delete_rearms(file_name)
                            return
                        defer_reason = _AUTO_DELETE_DEFER_REASONS.get(reason, reason)

                # Content gate: every file on disk under the root must be one
                # SeedSyncarr transferred or extracted, unchanged since. It
                # runs after the retriable guards on purpose, so a release
                # that is still extracting defers instead of being skipped for
                # outputs not on record yet. A reason that can clear by itself
                # (completion not verified yet, folder briefly unreadable)
                # defers within the bounded re-arm budget; giving up at once
                # would strand SeedSyncarr's own transfer until another import
                # arrives. Every other reason is a terminal skip that
                # deliberately leaves imported_children alone: an ownership
                # skip is not a reason to discard import credits.
                # The check reads the disk under the root reservation, which
                # excludes SeedSyncarr's own writers (lftp through the
                # reservation and the submitted-unobserved guard, the
                # extractor through the extraction-pending guard above, for
                # every folder it is set up to write to; the remainder is
                # T-131-84, D-26), immediately before the decision is
                # committed. A writer outside SeedSyncarr is not excluded and
                # the time until the deletion child removes the folder is not
                # bounded; that is an accepted, documented residual. The check
                # only compares: what is deleted is still local_path/root
                # through delete_local, never a path built from the record.
                if defer_reason is None:
                    content = self.__ownership.content_reason(file_name)
                    if content is not None:
                        if content in TRANSIENT_REASONS:
                            defer_reason = "ownership not verifiable yet: " + content
                        else:
                            self.__ownership.log_skip(file_name, content)
                            self.__clear_auto_delete_rearms(file_name)
                            return

                # Final commit: serialize BOTH against exit()'s shutdown signal AND the
                # webhook path's add_imported_child. Lock order is __model_lock THEN
                # __auto_delete_lock (exit() takes ONLY __auto_delete_lock and never
                # __model_lock, so this ordering cannot deadlock). The pop runs under
                # __model_lock so it is mutually exclusive with add_imported_child
                # (controller.py:804), which also mutates imported_children under
                # __model_lock. The shutdown re-check stays under __auto_delete_lock so
                # it remains ordered against exit()'s __shutdown_event.set() (both use
                # the same lock — set() cannot interleave between check and pop).
                #
                # WR-02 semantics: the coverage guard above already committed the "delete
                # is final" decision. Any child added by a concurrent webhook between the
                # coverage guard and the pop is for a future import cycle. The pop here
                # is inside __model_lock so add_imported_child (also under __model_lock)
                # cannot race it — no TOCTOU window between guard and pop.
                if defer_reason is None:
                    with self.__auto_delete_lock:
                        if self.__shutdown_event.is_set():
                            return  # no pop, no dispatch (D-02: shutdown has committed)
                        if self.__auto_delete_stale(file_name, epoch):
                            # USER requeue / lifecycle reset since this Timer
                            # was armed: the copy belongs to a new lifecycle.
                            return
                        # WR-02: clear the per-child entry before dispatching delete_local.
                        self.__persist.imported_children.pop(file_name, None)
                        # Success: forget any deferrals from earlier firings.
                        self.__auto_delete_rearms.pop(file_name, None)
                        self.__auto_delete_extraction_seen.discard(file_name)

            if defer_reason is not None:
                # Retriable skip: re-arm OUTSIDE __model_lock (Timer operations only,
                # same pattern as the webhook path) so a later firing can retry.
                self.__defer_auto_delete(file_name, defer_reason, epoch, extraction_seen=extraction_seen)
                return

            # delete_local is safe outside lock -- it spawns a subprocess; holding
            # __model_lock across a blocking subprocess call would starve model updates.
            # `file` is captured above; ModelFile is frozen/immutable after add.
            # Ownership of the reservation transfers at entry: delete_local
            # releases it when the child is observed dead, on launch failure,
            # or on stop(), so it outlives this method.
            handed_off = True
            self.__file_op_manager.delete_local(file, reservation=reservation)
            self.logger.info("Auto-deleted local file '{}'".format(sanitize_log_value(file_name)))
            # D-14: the pruned item's record is retired. Not saved here (this
            # is the Timer thread); the periodic save covers it, and a record
            # left over by a stop before that save is revoked by the next
            # local scan (D-18) or replaced by the next fresh claim.
            self.__ownership.retire(file_name, "pruned")
        finally:
            if not handed_off:
                reservation.release()

    def __process_commands(self):
        def _notify_failure(_command: Controller.Command, _msg: str, _code: int = 400):
            # Sanitize _msg for log output only — _msg is built from command.filename
            # (user-supplied via URL path / bulk JSON) and could otherwise forge log entries.
            _log = self.logger.debug if getattr(_command, "quiet", False) is True else self.logger.warning
            _log("Command failed. {}".format(sanitize_log_value(_msg)))
            for _callback in _command.callbacks:
                _callback.on_failure(_msg, _code)

        while not self.__command_queue.empty():
            command = self.__command_queue.get()
            log = self.logger.debug if getattr(command, "quiet", False) is True else self.logger.info
            log("Received command {} for file {}".format(str(command.action), sanitize_log_value(command.filename)))
            with self.__model_lock:
                try:
                    file = self.__model.get_file(command.filename)
                except ModelError:
                    _notify_failure(command, "File '{}' not found".format(command.filename), 404)
                    continue

            # __model_lock is now released. Delegate to CommandProcessor — no lock held here.
            # delete_local (DELETE_LOCAL/DELETE_REMOTE) spawns a subprocess; it MUST run
            # outside the lock to avoid starving model updates.
            success, error_msg, error_code = self.__command_processor.handle(file, command)
            # claim() read the clock when it created the claim, before the save
            # and before lftp.queue. A time taken here, after handle() has
            # returned, would be later than a legitimate import that arrived
            # while a small transfer was being submitted, and that import would
            # be discarded as belonging to the previous transfer. A withdrawn
            # claim is not in the result (rollback_claim removed it).
            fresh = self.__ownership.pop_fresh_claims()
            for claimed_name, claimed_at in fresh.items():
                self.__fresh_claim_at[claimed_name] = claimed_at

            if not success:
                _notify_failure(command, error_msg, error_code)
                continue

            # A USER QUEUE is an explicit transfer reset: CommandProcessor has
            # just cleared the root's downloaded/imported/per-child tracking.
            # Pending import notices from the previous attempt must not
            # outlive that reset, or a scan-lag notice could credit the
            # replacement copy without a new import webhook. Same thread, and
            # __check_webhook_imports runs later in this process() call, so
            # nothing can replay a notice in between. A fresh ownership claim
            # means the destination was empty, so it is a new transfer
            # lifecycle whatever the origin; a resumed AUTO queue (resume or
            # retry of the same attempt) keeps its notices.
            if command.action == Controller.Command.Action.QUEUE:
                if getattr(command, "origin", None) is None or command.origin.name != 'AUTO':
                    self._discard_pending_notices(command.filename, "user requeue")
                    # The previous lifecycle's auto-delete Timer must not fire
                    # against the re-queued copy (its tracking was just cleared).
                    self._cancel_auto_delete(command.filename, "user requeue")
                elif command.filename in fresh:
                    self._discard_pending_notices(command.filename, "new transfer claimed")
                    self._cancel_auto_delete(command.filename, "new transfer claimed")

            # A stopped transfer or a deleted local copy ends the attempt, so
            # a notice kept for it must not be credited later (122-13,
            # WR-02). DELETE_LOCAL also adds the root to downloaded_file_names
            # (CommandProcessor._handle_delete), and a surviving notice would
            # then be accepted as committed.
            if command.action == Controller.Command.Action.STOP:
                self._discard_pending_notices(command.filename, "user stop")
            elif command.action == Controller.Command.Action.DELETE_LOCAL:
                self._discard_pending_notices(command.filename, "local copy deleted")

            # If we get here, it was a success
            for callback in command.callbacks:
                callback.on_success()

    def __propagate_exceptions(self):
        """
        Propagate any exceptions from child processes/threads to this thread
        """
        self.__lftp_manager.raise_pending_error()
        self.__scan_manager.propagate_exceptions()
        self.__mp_logger.propagate_exception()
        self.__file_op_manager.propagate_exception()
