import json
import threading
import time
from abc import ABC, abstractmethod
from datetime import datetime
from typing import Callable, Dict, List, Optional, Set, Tuple
import fnmatch

from common import overrides, Constants, Context, Persist, PersistError, Serializable, sanitize_log_value
from model import IModelListener, ModelFile
from .controller import Controller

class AutoQueuePattern(Serializable):
    # Keys
    __KEY_PATTERN = "pattern"

    def __init__(self, pattern: str):
        self.__pattern = pattern

    @property
    def pattern(self) -> str:
        return self.__pattern

    def __eq__(self, other: "AutoQueuePattern") -> bool:
        return self.__pattern == other.__pattern

    def __hash__(self) -> int:
        return hash(self.__pattern)

    def to_str(self) -> str:
        dct = dict()
        dct[AutoQueuePattern.__KEY_PATTERN] = self.__pattern
        return json.dumps(dct)

    @classmethod
    def from_str(cls, content: str) -> "AutoQueuePattern":
        dct = json.loads(content)
        return AutoQueuePattern(pattern=dct[AutoQueuePattern.__KEY_PATTERN])

class IAutoQueuePersistListener(ABC):
    """Listener for receiving AutoQueuePersist events"""

    @abstractmethod
    def pattern_added(self, pattern: AutoQueuePattern):
        pass

    @abstractmethod
    def pattern_removed(self, pattern: AutoQueuePattern):
        pass

class AutoQueuePersist(Persist):
    """
    Persisting state for auto-queue

    Thread-safety: Listener operations are protected by __listeners_lock.
    The copy-under-lock pattern is used when notifying listeners to prevent
    race conditions with concurrent add/remove operations.
    """

    # Keys
    __KEY_PATTERNS = "patterns"

    def __init__(self):
        self.__patterns = []
        self.__listeners = []
        self.__listeners_lock = threading.Lock()

    @property
    def patterns(self) -> Set[AutoQueuePattern]:
        return set(self.__patterns)

    def add_pattern(self, pattern: AutoQueuePattern):
        # Check values
        if not pattern.pattern.strip():
            raise ValueError("Cannot add blank pattern")

        if pattern not in self.__patterns:
            self.__patterns.append(pattern)
            # Copy-under-lock: copy listeners while holding lock, then iterate outside lock
            with self.__listeners_lock:
                listeners = list(self.__listeners)
            for listener in listeners:
                listener.pattern_added(pattern)

    def remove_pattern(self, pattern: AutoQueuePattern):
        if pattern in self.__patterns:
            self.__patterns.remove(pattern)
            # Copy-under-lock: copy listeners while holding lock, then iterate outside lock
            with self.__listeners_lock:
                listeners = list(self.__listeners)
            for listener in listeners:
                listener.pattern_removed(pattern)

    def add_listener(self, listener: IAutoQueuePersistListener):
        with self.__listeners_lock:
            self.__listeners.append(listener)

    @classmethod
    @overrides(Persist)
    def from_str(cls: "AutoQueuePersist", content: str) -> "AutoQueuePersist":
        persist = AutoQueuePersist()
        try:
            dct = json.loads(content)
            pattern_list = dct[AutoQueuePersist.__KEY_PATTERNS]
            for pattern in pattern_list:
                persist.add_pattern(AutoQueuePattern.from_str(pattern))
            return persist
        except (json.decoder.JSONDecodeError, KeyError) as e:
            raise PersistError("Error parsing AutoQueuePersist - {}: {}".format(
                type(e).__name__, str(e))
            )

    @overrides(Persist)
    def to_str(self) -> str:
        dct = dict()
        dct[AutoQueuePersist.__KEY_PATTERNS] = list(p.to_str() for p in self.__patterns)
        return json.dumps(dct, indent=Constants.JSON_PRETTY_PRINT_INDENT)

class AutoQueueModelListener(IModelListener):
    """Keeps track of added and modified files"""
    def __init__(self):
        self.new_files = []  # list of new files
        self.modified_files = []  # list of pairs (old_file, new_file)

    @overrides(IModelListener)
    def file_added(self, file: ModelFile):
        self.new_files.append(file)

    @overrides(IModelListener)
    def file_updated(self, old_file: ModelFile, new_file: ModelFile):
        self.modified_files.append((old_file, new_file))

    @overrides(IModelListener)
    def file_removed(self, file: ModelFile):
        pass

class AutoQueuePersistListener(IAutoQueuePersistListener):
    """Keeps track of newly added patterns"""
    def __init__(self):
        self.new_patterns = set()

    @overrides(IAutoQueuePersistListener)
    def pattern_added(self, pattern: AutoQueuePattern):
        self.new_patterns.add(pattern)

    @overrides(IAutoQueuePersistListener)
    def pattern_removed(self, pattern: AutoQueuePattern):
        if pattern in self.new_patterns:
            self.new_patterns.remove(pattern)

class AutoQueue:
    """
    Implements auto-queue functionality by sending commands to controller
    as matching files are discovered
    AutoQueue is in the same thread as Controller, so no synchronization is
    needed for now

    Queueing is a level-triggered sweep over the current model, not an
    edge-triggered reaction to model events (postmortem v1.7.0 001-postmortem:
    a partial file whose remote finished growing across a restart or missed
    event window was never re-queued, and in-progress seedbox torrents were
    grabbed at a truncated snapshot size). Every cycle, any DEFAULT file whose
    remote copy is bigger than its local copy (or has no local copy) is a
    queue candidate once its remote size has been stable for
    remote_stability_seconds of the remote-scan clock. Stability is measured
    against latest_successful_remote_scan_time, never wall-clock and never the
    clock of a failed scan, so a paused or failing scanner cannot fake
    stability: failed scans neither advance nor reset a stability window, and
    because model sizes only change on successful scans, a size that changed
    during an outage is re-stamped at the first successful scan after it.

    A second, local-side gate guards the sweep against its own input skew
    (incident 2026-09-05, Road to Perdition): lftp job status is polled
    synchronously each cycle while local scan results arrive asynchronously,
    so the first cycle after a transfer completes can pair "no lftp job" with
    a stale scan that still shows the partial temp-file size -- which reads
    exactly like a stranded partial. A file is therefore only a candidate
    once it has been continuously DEFAULT with an unchanged local size for
    local_stability_seconds of the successful LOCAL scan clock
    (latest_successful_local_scan_time; same failed-scan rule as the remote
    side). Leaving DEFAULT restarts that window
    regardless of size history (a sparse pget temp file can sit at an
    unchanged apparent size for minutes), so a completed transfer is always
    re-read by a fresh scan -- as DOWNLOADED -- before the sweep may act.

    Size and mtime stability are prerequisites only, never proof that the
    seedbox finished the download (incident 2026-10-13, Obsession: a sparse
    preallocated file sat at its full size, unchanged, while still
    downloading). Every cycle the surviving candidates go to the completion
    gate in one batch (Controller.evaluate_completion): a root is queued only
    when the Sonarr/Radarr queue proves it completed (D-03), or when no arr
    integration is enabled and the gate does not apply (D-16). A held root is
    not cooldown-stamped, so it queues on the first cycle after it is proven.

    Automatic extraction is sent once, when an item becomes DOWNLOADED. If
    the controller refuses it because the item is busy (another operation
    holds it, or its transfer is not yet observed) or because too many
    extractions are pending, it is sent again, with a wait that grows from 5
    seconds to 5 minutes, until it is accepted or the item is no longer a
    candidate for automatic extraction. Other refusals are not retried.
    Repeats are logged at DEBUG, and the controller logs their receipt and
    refusal at DEBUG too.

    Owner decision D-55: while the staging folder is missing from the
    downloads folder and transfers are recorded in it
    (Controller.is_staging_unavailable), the sweep sends no queue command at
    all. The pause is logged once at WARNING and its end once at INFO. The
    pause itself starts no retry wait, so an item it held back is queued
    after the folder is back and a qualifying successful staged scan,
    started after that, has been read. An item whose command was sent
    just before the pause keeps the retry wait it already had; that wait is
    not cleared on recovery. The controller is asked only when there is
    something to queue.

    Review WR-01: a name with a transfer recorded in staging is queued
    automatically only when the staged listing is fresh for it
    (Controller.is_staged_listing_fresh): read from a good staged scan that
    started after the last failed staged scan and after lftp let go of the
    name, and that could read the name's staging folder. After a restart,
    after the staging folder is back, or after a job ended, such a name is
    therefore queued only after a qualifying successful staged scan has been
    read, subject to the existing retry rules. While staged scans keep
    failing or lftp's job list is unavailable it waits. A name that waits is
    not stamped with a retry wait. A name without such a record is never
    delayed.
    """

    PAUSE_MESSAGE = ("Auto-queue is paused: the staging folder is missing from the downloads "
                     "folder while transfers are recorded in it. Nothing is started until it is back.")
    RESUME_MESSAGE = "Auto-queue resumed: the staging folder is back."

    # Minimum remote-scan-clock seconds between repeated sweep attempts for the
    # same file, so a file stuck in DEFAULT (e.g. lftp errors) is retried
    # instead of spammed every cycle.
    REQUEUE_COOLDOWN_SECONDS = 300

    # Wait before re-sending a refused automatic extraction. The wait doubles
    # after each further refusal up to the cap, so a busy item is retried
    # soon and an item that stays refused costs one attempt per five minutes.
    EXTRACT_RETRY_INTERVAL_SECONDS = 5
    EXTRACT_RETRY_MAX_INTERVAL_SECONDS = 300
    # Refusals that clear by themselves: 409, an operation on the item is in
    # progress or its transfer is not yet observed; 503, too many extractions
    # are pending.
    _EXTRACT_RETRY_CODES = (409, 503)

    def __init__(self,
                 context: Context,
                 persist: AutoQueuePersist,
                 controller: Controller):
        self.logger = context.logger.getChild("AutoQueue")
        self.__context = context
        self.__persist = persist
        self.__controller = controller
        self.__model_listener = AutoQueueModelListener()
        self.__persist_listener = AutoQueuePersistListener()
        self.__enabled = context.config.autoqueue.enabled
        self.__patterns_only = context.config.autoqueue.patterns_only
        self.__auto_extract_enabled = context.config.autoqueue.auto_extract
        # None (unset, e.g. bare Config()) behaves as 0: no stability gating,
        # no cooldown -- the sweep queues eligible files immediately.
        self.__stability_seconds = context.config.autoqueue.remote_stability_seconds or 0
        self.__local_stability_seconds = context.config.autoqueue.local_stability_seconds or 0
        # name -> (remote_size, remote scan time when this size was first seen)
        self.__remote_size_history = {}
        # name -> (local_size, local scan time when the file was first seen
        # DEFAULT at this size); entries exist only while the file is DEFAULT
        self.__local_idle_history = {}
        # name -> remote scan time of the last sweep queue attempt
        self.__last_queue_attempt = {}
        # Refused automatic extractions. All three hold only names that are in
        # the model and are emptied for a name on acceptance and when the
        # name is dropped. Callbacks run on the controller thread, like
        # process(), so no lock is needed.
        # names whose automatic extraction was refused and has to be sent again
        self.__extract_retry: Set[str] = set()
        # name -> time.monotonic() of the last automatic extraction sent
        self.__extract_last_attempt: Dict[str, float] = {}
        # name -> consecutive refusals; presence also means the "will be
        # retried" line was already written
        self.__extract_refusals: Dict[str, int] = {}
        # True once the pause line was written for the current staging pause
        self.__staging_pause_logged = False

        if self.__enabled:
            persist.add_listener(self.__persist_listener)

            initial_model_files = self.__controller.get_model_files_and_add_listener(self.__model_listener)
            # pass the initial model files through to our listener
            for file in initial_model_files:
                self.__model_listener.file_added(file)

            # Print the initial persist state
            self.logger.debug("Auto-Queue Patterns:")
            for pattern in self.__persist.patterns:
                self.logger.debug("    {}".format(pattern.pattern))

    def process(self):
        """
        Advance the auto queue state
        """
        if not self.__enabled:
            return

        # Log new/modified file counts entering process (debug-level: fires every
        # ~0.5s while downloads progress, since in-flight files emit file_updated
        # events on each scan — keep at debug to avoid steady INFO log spam)
        new_count = len(self.__model_listener.new_files)
        modified_count = len(self.__model_listener.modified_files)
        if new_count > 0 or modified_count > 0:
            self.logger.debug(
                "Process cycle: {} new files, {} modified files".format(
                    new_count, modified_count
                )
            )

        ###
        # Queue
        ###
        # Level-triggered sweep over the whole model. A file is a candidate
        # when it is DEFAULT with a remote copy bigger than its local copy (or
        # no local copy at all), and its remote size has been stable for the
        # configured window of the successful-remote-scan clock. This covers new files,
        # remote updates, AND partials stranded by any missed-event window
        # (restart, scanner outage) with one rule -- the same edge-vs-level
        # lesson as ModelPipeline._commit_downloaded_membership.
        model_files = self.__controller.get_model_files()
        # Scan clocks are datetimes in production
        # (Controller._update_controller_status stores ScannerResult.timestamp);
        # tests may inject raw epoch numbers.
        #
        # scan_time is the UI remote clock (advances on every scan, failed or
        # not). It drives only the requeue cooldown below, which is a retry
        # throttle rather than a safety gate, and is fetched regardless of the
        # stability gate because the cooldown needs it even when stability
        # gating is disabled.
        #
        # Stability is measured exclusively on the successful-scan clocks:
        # failed scans leave model sizes stale, so they must neither advance
        # nor reset a stability window.
        scan_time = AutoQueue.__scan_clock(
            self.__context.status.controller.latest_remote_scan_time)
        remote_stable_time = AutoQueue.__scan_clock(
            self.__context.status.controller.latest_successful_remote_scan_time)
        local_stable_time = AutoQueue.__scan_clock(
            self.__context.status.controller.latest_successful_local_scan_time)
        if self.__stability_seconds > 0 and remote_stable_time is not None:
            self.__update_remote_size_history(model_files, remote_stable_time)
        if self.__local_stability_seconds > 0 and local_stable_time is not None:
            self.__update_local_idle_history(model_files, local_stable_time)

        def sweep_accept(f: ModelFile) -> bool:
            if f.remote_size is None or f.state != ModelFile.State.DEFAULT:
                return False
            if f.local_size is not None and f.local_size >= f.remote_size:
                return False
            if self.__stability_seconds > 0:
                if remote_stable_time is None:
                    # No successful remote scan yet -- stability cannot be established
                    return False
                entry = self.__remote_size_history.get(f.name)
                if entry is None or \
                        remote_stable_time - entry[1] < self.__stability_seconds:
                    return False
            if self.__local_stability_seconds > 0:
                if local_stable_time is None:
                    # No successful local scan yet -- the local copy has not been read
                    return False
                entry = self.__local_idle_history.get(f.name)
                if entry is None or \
                        local_stable_time - entry[1] < self.__local_stability_seconds:
                    return False
            return True

        sweep_matches = self.__filter_candidates(
            candidates=model_files,
            accept=sweep_accept
        )

        # Filter out files that were explicitly stopped by user, files already
        # downloaded previously (prevents re-queueing files that were
        # moved/deleted by external tools like Sonarr), and files attempted
        # within the cooldown window.
        remote_sizes = {f.name: f.remote_size for f in model_files}
        survivors = []
        for name, pattern in sweep_matches:
            is_stopped = self.__controller.is_file_stopped(name)
            is_downloaded = self.__controller.is_file_downloaded(name)
            self.logger.debug(
                "Filter check '{}': stopped={}, downloaded={}".format(
                    name, is_stopped, is_downloaded
                )
            )
            if is_stopped or is_downloaded:
                continue
            survivors.append((name, pattern))

        # Completion gate: one batched verdict per cycle, called even with no
        # candidates so the gate can drop holds of roots that left the sweep.
        # A held root is skipped BEFORE the cooldown stamp, so the first cycle
        # after the arr reports completion queues it without a cooldown wait.
        gate_candidates: Dict[str, Optional[int]] = {
            name: remote_sizes.get(name) for name, _ in survivors
        }
        verdicts = self.__controller.evaluate_completion(gate_candidates)

        # D-55 pause: nothing is stamped and nothing is sent while the staging
        # folder is unavailable. Asked only when there is something to queue.
        if survivors:
            if self.__controller.is_staging_unavailable() is True:
                if not self.__staging_pause_logged:
                    self.logger.warning(AutoQueue.PAUSE_MESSAGE)
                    self.__staging_pause_logged = True
                survivors = []
            elif self.__staging_pause_logged:
                self.logger.info(AutoQueue.RESUME_MESSAGE)
                self.__staging_pause_logged = False

        # Review WR-01: a transfer recorded in staging waits for a fresh
        # staged listing; nothing is stamped for a name that waits.
        waiting = []
        for name, pattern in survivors:
            if self.__controller.is_staged_listing_fresh(name) is False:
                self.logger.debug("Staged listing not fresh for '{}'; not queueing yet".format(
                    sanitize_log_value(name)))
                continue
            waiting.append((name, pattern))
        survivors = waiting

        files_to_queue = []
        for name, pattern in survivors:
            verdict = verdicts.get(name)
            if verdict is not None and verdict.held:
                self.logger.debug(
                    "Completion not verified for '{}' ({}); not queueing yet".format(
                        sanitize_log_value(name), verdict.reason
                    )
                )
                continue
            # Cooldown applies whenever a scan clock exists, INDEPENDENT of the
            # stability gate: with the gate disabled the sweep would otherwise
            # re-queue the same DEFAULT file every process cycle until lftp
            # status is observed, stacking duplicate lftp jobs (the incident
            # class the class docstring warns about).
            if scan_time is not None:
                last_attempt = self.__last_queue_attempt.get(name)
                if last_attempt is not None and \
                        scan_time - last_attempt < AutoQueue.REQUEUE_COOLDOWN_SECONDS:
                    continue
                self.__last_queue_attempt[name] = scan_time
            files_to_queue.append((name, pattern))

        ###
        # Extract
        ###
        files_to_extract = []
        extract_retries_now: Set[str] = set()

        if self.__auto_extract_enabled:
            extract_candidate_files = []

            def extract_accept(f: ModelFile) -> bool:
                return f.state == ModelFile.State.DOWNLOADED and \
                    f.local_size is not None and \
                    f.local_size > 0 and \
                    f.is_extractable

            # Candidate all new files
            extract_candidate_files += self.__model_listener.new_files

            # Candidate modified files that just became DOWNLOADED
            # But not files that went EXTRACTING -> DOWNLOADED (failed extraction)
            for old_file, new_file in self.__model_listener.modified_files:
                if old_file.state != ModelFile.State.DOWNLOADED and \
                        old_file.state != ModelFile.State.EXTRACTING and \
                        new_file.state == ModelFile.State.DOWNLOADED:
                    extract_candidate_files.append(new_file)

            # Refused extractions whose wait has passed. An item that is no
            # longer what automatic extraction would pick is forgotten.
            if self.__extract_retry:
                files_by_name = {f.name: f for f in model_files}
                now = time.monotonic()
                for name in list(self.__extract_retry):
                    file = files_by_name.get(name)
                    if file is None or not extract_accept(file):
                        self.__forget_extract_retry(name)
                        continue
                    last_attempt = self.__extract_last_attempt.get(name)
                    if last_attempt is not None and \
                            now - last_attempt < self.__extract_retry_wait(name):
                        continue
                    extract_candidate_files.append(file)
                    extract_retries_now.add(name)

            files_to_extract = self.__filter_candidates(
                candidates=extract_candidate_files,
                accept=extract_accept
            )

            # A retry the patterns no longer pick (patterns-only mode) is dropped
            extracting_names = {name for name, _ in files_to_extract}
            for name in extract_retries_now - extracting_names:
                self.__forget_extract_retry(name)

        ###
        # Send commands
        ###

        # Send the queue commands
        for filename, pattern in files_to_queue:
            self.logger.info(
                "Auto queueing '{}'".format(filename) +
                (" for pattern '{}'".format(pattern.pattern) if pattern else "")
            )
            command = Controller.Command(
                Controller.Command.Action.QUEUE, filename,
                origin=Controller.Command.Origin.AUTO
            )
            self.__controller.queue_command(command)

        # Send the extract commands
        for filename, pattern in files_to_extract:
            retry = filename in extract_retries_now
            if retry:
                self.logger.debug(
                    "Retrying automatic extraction of '{}'".format(sanitize_log_value(filename))
                )
            else:
                self.logger.info(
                    "Auto extracting '{}'".format(filename) +
                    (" for pattern '{}'".format(pattern.pattern) if pattern else "")
                )
            command = Controller.Command(Controller.Command.Action.EXTRACT, filename, quiet=retry)
            command.add_callback(_AutoExtractCallback(
                filename, self.__on_extract_accepted, self.__on_extract_refused
            ))
            self.__extract_last_attempt[filename] = time.monotonic()
            # A new refusal puts the name back; the refusal count stays until
            # the extraction is accepted or the name is dropped
            self.__extract_retry.discard(filename)
            self.__controller.queue_command(command)

        # Clear the processed files
        self.__model_listener.new_files.clear()
        self.__model_listener.modified_files.clear()
        # Clear the new patterns
        self.__persist_listener.new_patterns.clear()

    def __on_extract_accepted(self, name: str) -> None:
        """An automatic EXTRACT command was accepted (controller thread)."""
        refusals = self.__extract_refusals.get(name)
        if refusals is not None:
            self.logger.info(
                "Automatic extraction of '{}' accepted after {} refused attempt(s)".format(
                    sanitize_log_value(name), refusals
                )
            )
        self.__forget_extract_retry(name)

    def __on_extract_refused(self, name: str, error_code: int) -> None:
        """An automatic EXTRACT command was refused (controller thread)."""
        if error_code not in AutoQueue._EXTRACT_RETRY_CODES:
            self.__forget_extract_retry(name)
            return
        self.__extract_retry.add(name)
        refusals = self.__extract_refusals.get(name, 0) + 1
        self.__extract_refusals[name] = refusals
        if refusals == 1:
            self.logger.info(
                "Automatic extraction of '{}' was refused (code {}); it will be retried".format(
                    sanitize_log_value(name), error_code
                )
            )
        else:
            self.logger.debug(
                "Automatic extraction of '{}' refused again (code {}, {} refusals)".format(
                    sanitize_log_value(name), error_code, refusals
                )
            )

    def __forget_extract_retry(self, name: str) -> None:
        self.__extract_retry.discard(name)
        self.__extract_last_attempt.pop(name, None)
        self.__extract_refusals.pop(name, None)

    def __extract_retry_wait(self, name: str) -> float:
        """Seconds to wait after the last send before re-sending a refused extraction."""
        refusals = max(1, self.__extract_refusals.get(name, 1))
        # The exponent is bounded so the number cannot grow without limit
        exponent = min(refusals - 1, 16)
        return min(AutoQueue.EXTRACT_RETRY_INTERVAL_SECONDS * 2 ** exponent,
                   AutoQueue.EXTRACT_RETRY_MAX_INTERVAL_SECONDS)

    @staticmethod
    def __scan_clock(scan_time) -> Optional[float]:
        """
        Normalise a controller-status scan timestamp to epoch seconds.
        Production stores datetimes (Controller._update_controller_status
        stores ScannerResult.timestamp); tests may inject raw epoch numbers.
        """
        if scan_time is None:
            return None
        return scan_time.timestamp() \
            if isinstance(scan_time, datetime) else float(scan_time)

    def __update_local_idle_history(self,
                                    model_files: List[ModelFile],
                                    local_scan_time: float) -> None:
        """
        Track, on the local-scan clock, how long each file has been
        continuously DEFAULT at an unchanged local size. Any non-DEFAULT
        sighting drops the entry so the window restarts from the next DEFAULT
        sighting; a local size change re-stamps it. Entries for files gone
        from the model are pruned.
        """
        current_names = set()
        for f in model_files:
            current_names.add(f.name)
            if f.state != ModelFile.State.DEFAULT:
                self.__local_idle_history.pop(f.name, None)
                continue
            entry = self.__local_idle_history.get(f.name)
            if entry is None or entry[0] != f.local_size:
                self.__local_idle_history[f.name] = (f.local_size, local_scan_time)
        for name in list(self.__local_idle_history.keys()):
            if name not in current_names:
                del self.__local_idle_history[name]

    def __update_remote_size_history(self,
                                     model_files: List[ModelFile],
                                     scan_time: float) -> None:
        """
        Track when each file's remote size was last observed to change, on the
        remote-scan clock. A size change (or first sighting) resets the file's
        stability window. Entries for files gone from the model are pruned.
        """
        current_names = set()
        for f in model_files:
            current_names.add(f.name)
            if f.remote_size is None:
                self.__remote_size_history.pop(f.name, None)
                continue
            entry = self.__remote_size_history.get(f.name)
            if entry is None or entry[0] != f.remote_size:
                self.__remote_size_history[f.name] = (f.remote_size, scan_time)
        for name in list(self.__remote_size_history.keys()):
            if name not in current_names:
                del self.__remote_size_history[name]
                self.__last_queue_attempt.pop(name, None)

    def __filter_candidates(self,
                            candidates: List[ModelFile],
                            accept: Callable[[ModelFile], bool]) -> List[Tuple[str, AutoQueuePattern]]:
        """
        Given a list of candidate files, filter out those that match the accept criteria
        Also takes into consideration new patterns that were added
        The accept criteria is applied to candidates AND all existing files in case of
        new patterns
        :return: list of (filename, pattern) pairs
        """
        # Files accepted and matched, filename -> pattern map
        # Filename key prevents a file from being accepted twice
        files_matched = dict()

        # Step 1: run candidates through all the patterns if they are enabled
        #         otherwise accept all files
        for file in candidates:
            if self.__patterns_only:
                for pattern in self.__persist.patterns:
                    if accept(file) and self.__match(pattern, file):
                        files_matched[file.name] = pattern
                        break
            elif accept(file):
                files_matched[file.name] = None

        # Step 2: run new pattern through all the files
        if self.__persist_listener.new_patterns:
            model_files = self.__controller.get_model_files()
            for new_pattern in self.__persist_listener.new_patterns:
                for file in model_files:
                    if accept(file) and self.__match(new_pattern, file):
                        files_matched[file.name] = new_pattern

        return list(files_matched.items())

    @staticmethod
    def __match(pattern: AutoQueuePattern, file: ModelFile) -> bool:
        """
        Returns true is file matches the pattern
        """
        # make the search case insensitive
        pattern = pattern.pattern.lower()
        filename = file.name.lower()
        # 1. pattern match
        # 2. wildcard match
        return pattern in filename or \
            fnmatch.fnmatch(filename, pattern)


class _AutoExtractCallback(Controller.Command.ICallback):
    """Reports the outcome of an automatic EXTRACT command back to AutoQueue.

    Runs on the controller thread, the same thread as AutoQueue.process().
    """

    def __init__(self,
                 name: str,
                 on_accepted: Callable[[str], None],
                 on_refused: Callable[[str, int], None]):
        self.__name = name
        self.__on_accepted = on_accepted
        self.__on_refused = on_refused

    @overrides(Controller.Command.ICallback)
    def on_success(self):
        self.__on_accepted(self.__name)

    @overrides(Controller.Command.ICallback)
    def on_failure(self, error: str, error_code: int = 400):
        self.__on_refused(self.__name, error_code)
