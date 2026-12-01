import collections
import copy
import time
from datetime import datetime
from typing import Callable, Dict, List, Optional, Set, Tuple

from common import Context, sanitize_log_value
from model import ModelError, ModelFile, Model, ModelDiff, ModelDiffUtil
from lftp import LftpJobStatus
from system import SystemFile
from .auto_delete_manager import _AUTO_DELETE_BFS_NODE_LIMIT
from .extract import ExtractStatusResult, ExtractCompletedResult
from .model_builder import (StagedInfo, STAGED_KIND_RECORD, STAGED_KIND_MARKER, STAGED_KIND_NOTICE,
                            STAGED_KIND_BRIDGE)
from .scan import ScannerResult, UNREAD_ROOT_NAME
from .staged_publish import PublishEvidence, PUBLISHED, REASON_SAFE_PUBLISH_UNAVAILABLE


# Minimum continuous absence (from both local and remote) before a re-appearing
# remote file is treated as a NEW lifecycle (Sonarr/Radarr re-grab) and its stale
# downloaded/imported tracking is cleared. Long enough that a transient empty
# remote scan (seedbox-side mount flap) cannot mass-clear tracking and trigger a
# re-download storm; short enough that a re-grabbed release syncs automatically
# by the next day instead of being blacklisted forever.
_LIFECYCLE_ABSENCE_THRESHOLD_SECONDS = 24 * 3600

# The monotonic clock the automatic-queue gate of staged transfers reads
# (staged_listing_fresh); kept in one place so tests can replace it.
_monotonic = time.monotonic

# Phases of an ownership record whose transfer lives in the staging folder.
_STAGED_TRANSFER_PHASES = ("transferring", "publishing")
# Phases whose item is not downloaded, whatever an import notification says.
_NOT_DOWNLOADED_PHASES = ("transferring", "publishing", "unverified")


class ModelPipeline:
    """
    Orchestrates the scan->build->diff->apply model update pipeline.

    Responsible for collecting scan/LFTP/extract results, feeding the model
    builder, building and applying model diffs, and tracking file state in persist.

    Thread-safety: build_and_apply_model acquires model_lock (the SAME Lock object
    owned by Controller, stored as self._model_lock — single-underscore to preserve
    identity, D-03 / Pitfall 3). No other lock is acquired by this collaborator.
    """

    def __init__(self,
                 context: Context,
                 persist,
                 model: Model,
                 model_lock,
                 model_builder,
                 scan_manager,
                 lftp_manager,
                 file_op_manager,
                 logger,
                 completion_gate=None,
                 on_lifecycle_reset: Optional[Callable[[str, str], None]] = None,
                 ownership=None,
                 publisher=None,
                 root_reservations=None):
        """
        Receive already-constructed manager instances from Controller.__init__ (D-05).
        Do NOT construct any manager class here; that would break mock.patch binding.
        model_lock must be the SAME threading.Lock held by Controller (D-03).

        completion_gate (already constructed, D-05) supplies the current holds
        that are fed to the model builder every cycle. on_lifecycle_reset is
        called with (root_name, cause) when a root starts a new download
        lifecycle or leaves the model; it runs with the model lock held and
        must not acquire it.

        ownership is the TransferOwnership collaborator (the same instance
        the Controller holds). This class only reports observations to it:
        which owned roots are in the model, scan health and in-flight names.
        It never creates a record (D-06) and never completes one: completion
        is the publication of a staged release, which the publisher does.

        publisher is the StagedPublisher and root_reservations the
        RootReservations the Controller holds. With both ownership and
        publisher given, staged data is fed to the model builder and finished
        staged releases are published from here; without them nothing of
        that runs and the pipeline behaves as it did before staging.
        """
        self._context = context
        self._persist = persist
        self._model = model
        # Single-underscore: preserves identity with Controller._Controller__model_lock (D-03).
        self._model_lock = model_lock
        self._model_builder = model_builder
        self._scan_manager = scan_manager
        self._lftp_manager = lftp_manager
        self._file_op_manager = file_op_manager
        self._completion_gate = completion_gate
        self._on_lifecycle_reset = on_lifecycle_reset
        self._ownership = ownership
        # Latest known scan health of each side; None until a result of that
        # kind was seen in this process run.
        self._remote_scan_ok: Optional[bool] = None
        self._local_scan_ok: Optional[bool] = None
        self._local_listing_nonempty = False
        # Evidence for verifying a completion, in memory only: a new process
        # run starts with none, so every incomplete record is sealed only from
        # scans of this run. _clock_high is the highest wall-clock value seen
        # in this run (own readings and scan start times); the *_started
        # values are the start times of the latest good scan of each side;
        # _active_scan_started maps a root to the start time of an
        # active-scan result that has overwritten its local listing since the
        # last local result; _release_marks maps a root to the value of
        # _clock_high when it was first seen with status available and no job.
        self._clock_high: Optional[datetime] = None
        self._remote_scan_started: Optional[datetime] = None
        self._local_scan_started: Optional[datetime] = None
        self._active_scan_started: Dict[str, Optional[datetime]] = {}
        self._release_marks: Dict[str, datetime] = {}
        self._publisher = publisher
        self._root_reservations = root_reservations
        # Staged listing of the latest good staged scan: record id ->
        # (the record folder's root SystemFile, scan start time).
        self._staged_listing: Dict[str, Tuple[SystemFile, Optional[datetime]]] = {}
        # Active-scan snapshots of running staged transfers: name ->
        # (record id, SystemFile, scan start time). Dropped when the name is
        # no longer staged, its record id changes or lftp no longer lists it.
        self._staged_active: Dict[str, Tuple[str, SystemFile, Optional[datetime]]] = {}
        # Whether the staged listing is fresh enough for the automatic queue
        # to submit a transfer recorded in staging (review WR-01). A good
        # staged scan qualifies for a name only when it started after the
        # last failed staged scan was read, after lftp was first seen without
        # a job for the name (and after the record was first seen in this
        # run), and could read the name's record folder. All values are
        # time.monotonic() readings: the scanner process stamps each result
        # at scan start, and the marks are taken here on the controller
        # thread. The wall clock (_clock_high) is not used, because a wall
        # clock that steps back must not hold back a resume.
        # _staged_listing_mono: scan start of the listing in use (None when
        # no stamped good scan was read); _staged_failed_mono: when the last
        # failed staged scan was read; _staged_unread: record ids the listing
        # could not read; _staged_idle_marks: name of a transferring record ->
        # (record id, monotonic mark, busy), see _feed_staged.
        self._staged_listing_mono: Optional[float] = None
        self._staged_failed_mono: Optional[float] = None
        self._staged_unread: Set[str] = set()
        self._staged_idle_marks: Dict[str, Tuple[str, float, bool]] = {}
        # Published releases no downloads-folder scan that started after
        # their publication has been fed for yet: name -> (is_dir, clock
        # value at publication). Bounded by the ownership records.
        self._published_bridge: Dict[str, Tuple[bool, Optional[datetime]]] = {}
        self.logger = logger.getChild("ModelPipeline")

    @staticmethod
    def _wall_clock_now() -> datetime:
        """The current wall-clock time.

        The same call the scanner processes use for a scan's start time
        (scanner_process.py), on the same host, so the two can be compared.
        Kept in one place so tests can replace it.
        """
        return datetime.now()

    def note_transfer_submitted(self, name: str) -> None:
        """A transfer of the root was handed to lftp.

        A short job can start and end between two status polls without ever
        being listed, so the evidence for its completion must start after the
        next release: the root's release mark is dropped. For the same reason
        the root's staged-listing gate state is reset as if lftp listed a job,
        so a staged scan from before the submission no longer qualifies.
        """
        self._release_marks.pop(name, None)
        entry = self._staged_idle_marks.get(name)
        if entry is not None:
            self._staged_idle_marks[name] = (entry[0], _monotonic(), True)

    def note_published(self, name: str, is_dir: bool) -> None:
        """A staged release was published into the downloads folder just now.

        Until a successful downloads-folder scan that started after this
        moment has been fed, the row is shown as syncing (bridge entry) and
        the ownership record is exempt from the rules that read a missing
        local size as a missing copy. Called by the publish hook and, for a
        publication completed by startup recovery, by the Controller.
        """
        self._raise_clock_high(self._wall_clock_now())
        self._published_bridge[name] = (bool(is_dir), self._clock_high)

    def _staging_active(self) -> bool:
        return self._ownership is not None and self._publisher is not None

    def _notify_lifecycle_reset(self, name: str, cause: str) -> None:
        """Tell the owner that per-root caches for `name` belong to a finished
        download lifecycle. Called with the model lock held."""
        if self._on_lifecycle_reset is not None:
            self._on_lifecycle_reset(name, cause)
        else:
            self.logger.debug("Lifecycle reset for '{}' ({}) with no listener".format(
                sanitize_log_value(name), cause))

    # =========================================================================
    # Public pipeline entry point
    # =========================================================================

    def update_model(self) -> Tuple[
        Optional[ScannerResult],
        Optional[ScannerResult],
        Optional[List[LftpJobStatus]],
        Optional[ExtractStatusResult],
    ]:
        """
        Run collect->feed->build pipeline stages that live in this collaborator.

        Returns (latest_remote_scan, latest_local_scan, lftp_statuses, latest_extract_statuses)
        so the coordinator can pass them to the retained stages
        (_update_active_file_tracking, _update_controller_status) without calling
        back into ModelPipeline.

        Stages _update_active_file_tracking, _update_controller_status, and
        __check_webhook_imports remain on Controller and are called by the
        coordinator after this method returns.
        """
        latest_remote_scan, latest_local_scan, latest_active_scan = self.collect_scan_results()
        lftp_statuses = self.collect_lftp_status()
        latest_extract_statuses, latest_extracted_results = self.collect_extract_results()

        self.feed_model_builder(
            latest_remote_scan,
            latest_local_scan,
            latest_active_scan,
            lftp_statuses,
            latest_extract_statuses,
            latest_extracted_results,
        )
        self.build_and_apply_model(latest_remote_scan, latest_local_scan, lftp_statuses, latest_active_scan)

        return latest_remote_scan, latest_local_scan, lftp_statuses, latest_extract_statuses

    # =========================================================================
    # Collection stage methods
    # =========================================================================

    def collect_scan_results(self) -> Tuple[Optional[ScannerResult], Optional[ScannerResult], Optional[ScannerResult]]:
        """Collect the latest scan results from all scanner processes.
        Returns (remote_scan, local_scan, active_scan); None if no new result."""
        return self._scan_manager.pop_latest_results()

    def collect_lftp_status(self) -> Optional[List[LftpJobStatus]]:
        """Collect current LFTP job statuses. Returns None if an error occurred."""
        return self._lftp_manager.status()

    def collect_extract_results(self) -> Tuple[Optional[ExtractStatusResult], List[ExtractCompletedResult]]:
        """Collect extract process status and completed extractions.
        Returns (extract_statuses, completed_extractions)."""
        latest_extract_statuses = self._file_op_manager.pop_extract_statuses()
        latest_extracted_results = self._file_op_manager.pop_completed_extractions()
        return latest_extract_statuses, latest_extracted_results

    # =========================================================================
    # Import-status helper (used internally and by Controller.__check_webhook_imports)
    # =========================================================================

    def _set_import_status(self, model: Model, file_name: str) -> None:
        """Set import_status to IMPORTED on a model file if not already set.
        Creates a mutable copy, updates status, and writes back to model."""
        try:
            file = model.get_file(file_name)
        except ModelError:
            return
        if file.import_status != ModelFile.ImportStatus.IMPORTED:
            new_file = copy.copy(file)
            new_file._unfreeze()  # intentional protected access: controller owns the freeze lifecycle
            # Deep-copy children so we don't mutate frozen objects shared with other threads
            new_children = []
            for child in new_file.get_children():
                new_child = copy.copy(child)
                new_child._unfreeze()
                new_child._set_parent(new_file)
                new_child.freeze()
                new_children.append(new_child)
            new_file._replace_children(new_children)
            new_file.import_status = ModelFile.ImportStatus.IMPORTED
            model.update_file(new_file)

    # =========================================================================
    # Feed stage
    # =========================================================================

    def feed_model_builder(self,
                           remote_scan: Optional[ScannerResult],
                           local_scan: Optional[ScannerResult],
                           active_scan: Optional[ScannerResult],
                           lftp_statuses: Optional[List[LftpJobStatus]],
                           extract_statuses: Optional[ExtractStatusResult],
                           extracted_results: List) -> None:
        """Feed the model builder with all collected data.
        Updates builder state with scan results, LFTP statuses, and extract info.
        Also updates persist state for completed extractions.
        Syncs the LftpManager's submitted-but-unobserved names every cycle so
        those transfers build as QUEUED until their first successful status."""
        if remote_scan is not None and not remote_scan.failed:
            self._model_builder.set_remote_files(remote_scan.files)
        if local_scan is not None and not local_scan.failed:
            self._model_builder.set_local_files(local_scan.files)
        staged = self._ownership.staged_view() if self._staging_active() else None
        if active_scan is not None and not active_scan.failed:
            active_files = active_scan.files
            if staged is not None and any(r.phase in _STAGED_TRANSFER_PHASES for r in staged.values()):
                # Staged files never reach set_local_files or
                # set_active_files: through those inputs a finished but
                # unpublished transfer would be built as Downloaded.
                active_files = self._split_staged_active(active_scan, staged)
            self._model_builder.set_active_files(active_files)
        if lftp_statuses is not None:
            self._model_builder.set_lftp_statuses(lftp_statuses)
        # Synced every cycle; LftpManager has already cleared the set if this
        # cycle's status was a list, so only names still awaiting their first
        # successful status are marked QUEUED (XFER-02).
        self._model_builder.set_submitted_files(self._lftp_manager.submitted_unobserved_file_names())
        # Synced every cycle; the gate clears a hold when its verdict flips or
        # the name leaves the candidate set, so a stale reason never lingers.
        if self._completion_gate is not None:
            self._model_builder.set_hold_reasons(self._completion_gate.holds)
        if extract_statuses is not None:
            self._model_builder.set_extract_statuses(extract_statuses.statuses)
        if extracted_results:
            recorded = 0
            for result in extracted_results:
                self._persist.extracted_file_names.add(result.name)
                if self._ownership is not None:
                    # add_extracted applies every rule itself (matching record
                    # id, a complete report of owned and unchanged input
                    # files, everything else in the folder owned, paths
                    # strictly inside the item's folder, malformed input
                    # ignored) and keeps a result that arrives before
                    # the release is published until the publication's
                    # completion applies it, so this stage only forwards; it
                    # never creates a record (D-06). Outputs applied at
                    # completion are saved by the publisher.
                    count = self._ownership.add_extracted(
                        result.name,
                        getattr(result, "outputs", None),
                        sources=getattr(result, "sources", None),
                        record_id=getattr(result, "ownership_id", None),
                        sources_complete=getattr(result, "sources_complete", False) is True,
                    )
                    if isinstance(count, int):
                        recorded += count
            if recorded > 0:
                self._ownership.persist_now()
            # The outputs have now been handed to the ownership record
            # (recorded, kept for the completion pass, or refused); only from
            # here on may the auto-delete Timer look at the folder again.
            # Outputs kept for the completion pass are not on the record yet;
            # TransferOwnership's content check answers "transfer not
            # verified complete" (retriable) for as long as it holds kept
            # outputs for the record, so closing the request here does not
            # expose them.
            self._file_op_manager.mark_extraction_results_applied(extracted_results)
            self._model_builder.set_extracted_files(self._persist.extracted_file_names)
        if staged is not None:
            self._feed_staged(staged, local_scan, lftp_statuses)

    # =========================================================================
    # Staged feed
    # =========================================================================

    def _split_staged_active(self, active_scan: ScannerResult, staged) -> List[SystemFile]:
        """Keep the active-scan files of running staged transfers as snapshots; return the rest."""
        started = self._scan_start(active_scan)
        rest: List[SystemFile] = []
        for entry in active_scan.files:
            record = staged.get(entry.name)
            if record is not None and record.phase in _STAGED_TRANSFER_PHASES:
                self._staged_active[entry.name] = (record.id, entry, started)
            else:
                rest.append(entry)
        return rest

    def _staged_snapshot(self, name: str, record_id: str) -> Optional[SystemFile]:
        """The freshest staged snapshot of name's release for record_id, or None.

        Candidates are the active-scan snapshot of the same record id and the
        release in the latest staged listing of the record's folder; the one
        from the later scan wins (the staged listing on a tie).
        """
        candidates: List[Tuple[Optional[datetime], SystemFile]] = []
        active = self._staged_active.get(name)
        if active is not None and active[0] == record_id:
            candidates.append((active[2], active[1]))
        listed = self._staged_listing.get(record_id)
        if listed is not None:
            root, started = listed
            child = next((c for c in root.children if c.name == name), None)
            if child is not None:
                candidates.append((started, child))
        if not candidates:
            return None
        if len(candidates) == 1:
            return candidates[0][1]
        (active_at, active_file), (staged_at, staged_file) = candidates
        if active_at is None:
            return staged_file
        if staged_at is None:
            return active_file
        return active_file if active_at > staged_at else staged_file

    def _feed_staged(self, staged, local_scan: Optional[ScannerResult],
                     lftp_statuses: Optional[List[LftpJobStatus]]) -> None:
        """Feed the model builder with one staged entry per ownership kind.

        A name with a staging record is fed as such whether or not a scan
        listed it: the ownership record decides what the row is, sizes do
        not, so a same-named item in the downloads folder never stands in
        for a staged transfer.
        """
        now = _monotonic()
        staged_result = self._scan_manager.pop_latest_staged_result()
        if staged_result is not None:
            if staged_result.failed:
                # The staging root is missing or unreadable: the listing says
                # nothing new and is kept, and no earlier good scan qualifies.
                self._staged_failed_mono = now
            else:
                started = self._scan_start(staged_result)
                unread: Set[str] = set()
                listing: Dict[str, Tuple[SystemFile, Optional[datetime]]] = {}
                for root in staged_result.files:
                    if root.name == UNREAD_ROOT_NAME:
                        unread.update(child.name for child in root.children)
                    else:
                        listing[root.name] = (root, started)
                # A record folder that could not be read keeps its last
                # listing with the time of the scan that made it, so a newer
                # active snapshot still wins over it.
                for record_id in unread:
                    previous = self._staged_listing.get(record_id)
                    if previous is not None:
                        listing[record_id] = previous
                self._staged_listing = listing
                self._staged_unread = unread
                stamp = getattr(staged_result, "monotonic_start", None)
                self._staged_listing_mono = stamp if isinstance(stamp, (int, float)) else None

        transfers = {name: record for name, record in staged.items() if record.phase in _STAGED_TRANSFER_PHASES}
        jobs = None if lftp_statuses is None else {status.name for status in lftp_statuses}

        # Gate marks of transferring records (see staged_listing_fresh). A
        # name is busy while lftp's status is unavailable, lists a job for
        # it, or a submission of it is not yet observed. The mark is taken
        # when the record is first seen (or replaced), in every busy cycle,
        # and once more in the first cycle seen not busy, so it is never
        # earlier than the end of the job.
        submitted = set(self._lftp_manager.submitted_unobserved_file_names())
        for name in [n for n in self._staged_idle_marks
                     if n not in transfers or transfers[n].phase != "transferring"]:
            del self._staged_idle_marks[name]
        for name, record in transfers.items():
            if record.phase != "transferring":
                continue
            busy = jobs is None or name in jobs or name in submitted
            entry = self._staged_idle_marks.get(name)
            if entry is None or entry[0] != record.id or busy or entry[2]:
                self._staged_idle_marks[name] = (record.id, now, busy)

        # An old partial snapshot must not outlive the transfer: an active
        # snapshot is dropped when its record is gone or replaced, and when
        # lftp no longer lists the job (the staged listing is then refreshed
        # at once).
        job_ended = False
        for name in list(self._staged_active):
            record = transfers.get(name)
            if record is None or record.id != self._staged_active[name][0]:
                del self._staged_active[name]
            elif jobs is not None and name not in jobs:
                del self._staged_active[name]
                job_ended = True
        if job_ended:
            self._scan_manager.force_local_scan()

        # The bridge exists so that a published release is never shown as
        # missing and queued again before a downloads scan lists it. It ends
        # with the first successful downloads scan that started after the
        # publication, in the cycle that feeds that scan, so the model built
        # in this cycle already comes from it.
        if local_scan is not None and not local_scan.failed:
            local_started = self._scan_start(local_scan)
            if local_started is not None:
                for name in [n for n, (_, at) in self._published_bridge.items()
                             if at is not None and at < local_started]:
                    del self._published_bridge[name]
        for name in [n for n in self._published_bridge if n in staged or not self._ownership.has_record(n)]:
            del self._published_bridge[name]

        unavailable = self._ownership.safe_publish_status == "unavailable"
        stopped_names = self._persist.stopped_file_names
        entries: Dict[str, StagedInfo] = {}
        for name, record in staged.items():
            if record.phase in _STAGED_TRANSFER_PHASES:
                snapshot = self._staged_snapshot(name, record.id)
                stopped = name in stopped_names
                reason = record.held_reason
                if reason is None and unavailable and not stopped and snapshot is not None:
                    reason = REASON_SAFE_PUBLISH_UNAVAILABLE
                entries[name] = StagedInfo(STAGED_KIND_RECORD, record.is_dir, snapshot, reason, stopped)
            elif record.phase == "unverified":
                entries[name] = StagedInfo(STAGED_KIND_NOTICE, record.is_dir, None, "unverified", False)
        for name, is_dir in self._ownership.collision_markers().items():
            if name not in staged:
                entries[name] = StagedInfo(STAGED_KIND_MARKER, is_dir, None, "collision", False)
        for name, (is_dir, _) in self._published_bridge.items():
            entries[name] = StagedInfo(STAGED_KIND_BRIDGE, is_dir, None, None, False)
        self._model_builder.set_staged(entries)

    def staged_listing_fresh(self, name: str) -> bool:
        """Whether the automatic queue may submit name with what the staged listing shows.

        Review WR-01: a finished release waiting to be moved must not be
        submitted to lftp again on a staged listing that is missing, old or
        incomplete. True for a name without a record in phase transferring.
        For such a record True only when the listing comes from a good staged
        scan that started after the last failed staged scan was read and
        after lftp was first seen without a job for the name, and that could
        read the record's folder. A scan does not qualify when a failed scan
        was read later, when the job was seen later or is still listed, while
        lftp's status is unknown, while the folder is unread, or when the
        result carries no monotonic stamp. A record whose folder is confirmed
        absent qualifies. Reads memory only, on the controller thread.
        """
        if not self._staging_active():
            return True
        record = self._ownership.staged_view().get(name)
        if record is None or record.phase != "transferring":
            return True
        listed = self._staged_listing_mono
        if listed is None:
            return False
        if self._staged_failed_mono is not None and not listed > self._staged_failed_mono:
            return False
        mark = self._staged_idle_marks.get(name)
        if mark is None or mark[0] != record.id or mark[2] or not listed > mark[1]:
            return False
        return record.id not in self._staged_unread

    # =========================================================================
    # Tracking helpers (called from apply_model_diff and build_and_apply_model)
    # =========================================================================

    def detect_and_track_download(self, diff: ModelDiff) -> None:
        """Detect if a file was just downloaded and update persist state.

        "Just downloaded" = added in DOWNLOADED state, or updated TO DOWNLOADED
        from a non-DOWNLOADED state.

        Only COMPLETED downloads are tracked. Files that merely started
        downloading must stay untracked: an interrupted transfer whose partial
        file later disappears would otherwise be marked DELETED and permanently
        skipped by auto-queue instead of being re-queued (GH incident 2026-07-23,
        "Eyes Wide Shut" 73.7GB never re-synced).
        """
        downloaded = False
        if diff.change == ModelDiff.Change.ADDED and \
                diff.new_file.state == ModelFile.State.DOWNLOADED:
            downloaded = True
        elif diff.change == ModelDiff.Change.UPDATED and \
                diff.new_file.state == ModelFile.State.DOWNLOADED and \
                diff.old_file.state != ModelFile.State.DOWNLOADED:
            downloaded = True

        if downloaded:
            self._persist.downloaded_file_names.add(diff.new_file.name)
            self._model_builder.set_downloaded_files(self._persist.downloaded_file_names)

    def prune_extracted_files(self) -> None:
        """Remove DELETED files from the extracted files tracking list.
        Prevents re-downloaded files from going to EXTRACTED state.
        Must be called while holding the model lock."""
        remove_extracted_file_names = set()
        existing_file_names = self._model.get_file_names()

        for extracted_file_name in self._persist.extracted_file_names:
            if extracted_file_name in existing_file_names:
                file = self._model.get_file(extracted_file_name)
                if file.state == ModelFile.State.DELETED:
                    remove_extracted_file_names.add(extracted_file_name)
            # Note: Files not in model could be because scans aren't available yet

        if remove_extracted_file_names:
            self.logger.info("Removing from extracted list: {}".format(remove_extracted_file_names))
            self._persist.extracted_file_names.difference_update(remove_extracted_file_names)
            self._model_builder.set_extracted_files(self._persist.extracted_file_names)

    def _prune_downloaded_files(self, latest_remote_scan: Optional[ScannerResult]) -> None:
        """Track absence of downloaded files and reset tracking on a new lifecycle.

        Files in downloaded_file_names are intentionally kept when they disappear
        from both local and remote, preventing re-downloads of files moved by
        external tools (e.g., Sonarr) while the torrent still seeds remotely.

        However, when a file has been absent from the model for longer than
        _LIFECYCLE_ABSENCE_THRESHOLD_SECONDS and then RE-APPEARS remotely, that
        is a new lifecycle: Sonarr/Radarr re-grabbed a release it had previously
        imported (the torrent was re-added to the seedbox). The stale downloaded/
        imported entries from the previous lifecycle would otherwise mark the file
        DELETED and blacklist it from auto-queue forever (incident 2026-07-23:
        re-grabbed release silently never synced). On re-appearance the stale
        entries are cleared so the file syncs fresh.

        The absence clock only advances on cycles with a successful remote scan,
        so a seedbox outage (no successful scans) does not accrue absence. The
        threshold guards against transient empty-scan flaps mass-clearing
        tracking and causing a re-download storm.

        Must be called while holding the model lock.
        """
        if latest_remote_scan is None or latest_remote_scan.failed:
            return

        now = time.time()
        model_file_names = self._model.get_file_names()
        absent_since = self._persist.absent_since

        for file_name in list(self._persist.downloaded_file_names):
            if file_name in model_file_names:
                first_absent = absent_since.pop(file_name, None)
                if first_absent is None:
                    continue
                file = self._model.get_file(file_name)
                absence_duration = now - first_absent
                if file.remote_size is not None and \
                        absence_duration > _LIFECYCLE_ABSENCE_THRESHOLD_SECONDS:
                    self.logger.info(
                        "New lifecycle detected for '{}' (absent for {:.1f}h): "
                        "clearing downloaded/imported tracking so it can sync".format(
                            file_name, absence_duration / 3600.0
                        )
                    )
                    self._persist.downloaded_file_names.discard(file_name)
                    self._persist.imported_file_names.discard(file_name)
                    self._persist.imported_children.pop(file_name, None)
                    self._notify_lifecycle_reset(file_name, "new lifecycle after long absence")
                    self._model_builder.set_downloaded_files(self._persist.downloaded_file_names)
            else:
                absent_since.setdefault(file_name, now)

        # Drop absence records for names no longer tracked (evicted or cleared)
        for file_name in list(absent_since.keys()):
            if file_name not in self._persist.downloaded_file_names:
                del absent_since[file_name]

    def _commit_downloaded_membership(self) -> None:
        """Ensure downloaded_file_names reflects the evidence in the current model.

        Level-triggered complement to detect_and_track_download (which is
        edge-triggered on an observed diff transition into DOWNLOADED and
        misses completions that happen across a restart, while duplicate lftp
        jobs pin the state, or when the local copy is deleted before the
        transition is observed — incident 2026-08-22, releases stuck in
        'imported' and re-queued at every restart burst).

        Two evidence rules, both idempotent:
        - A file whose current state is DOWNLOADED or EXTRACTED is complete;
          commit it. (DOWNLOADING/QUEUED stay untracked so an interrupted
          transfer can re-queue — incident 2026-07-23.)
        - A file in imported_file_names with a remote copy was really imported
          by an arr from our staging area; commit it even if the local copy is
          already gone, so the next restart burst cannot re-queue it. A file
          with no remote copy (e.g. a foreign local-only dir matched by a
          webhook) is never committed.

        Must be called while holding the model lock.
        """
        changed = False
        downloaded = self._persist.downloaded_file_names
        for name in self._model.get_file_names():
            if name in downloaded:
                continue
            # A staged or unverified item is not downloaded, whatever an
            # import notification says. Without this the import-evidence
            # rule below would add the name, and the downloaded-list guard
            # of auto-queue would then stop the genuine partial from being
            # resumed.
            if self._ownership is not None and self._ownership.phase(name) in _NOT_DOWNLOADED_PHASES:
                continue
            file = self._model.get_file(name)
            if file.state in (ModelFile.State.DOWNLOADED, ModelFile.State.EXTRACTED):
                self.logger.info(
                    "Committing completed download '{}' to downloaded list".format(sanitize_log_value(name))
                )
                downloaded.add(name)
                changed = True
            elif name in self._persist.imported_file_names and \
                    file.remote_size is not None:
                self.logger.info(
                    "Committing imported release '{}' to downloaded list "
                    "(import is download evidence; local copy {})".format(
                        sanitize_log_value(name),
                        "absent" if file.local_size is None else "present"
                    )
                )
                downloaded.add(name)
                changed = True
        if changed:
            self._model_builder.set_downloaded_files(downloaded)

    # =========================================================================
    # Diff application stage
    # =========================================================================

    def apply_model_diff(self, model_diff: List[ModelDiff]) -> None:
        """Apply model differences: ADDED->add_file, REMOVED->remove_file, UPDATED->update_file.
        Also tracks newly queued/downloaded files. Must be called holding the model lock."""
        for diff in model_diff:
            if diff.change == ModelDiff.Change.ADDED:
                self._model.add_file(diff.new_file)
            elif diff.change == ModelDiff.Change.REMOVED:
                self._model.remove_file(diff.old_file.name)
                self._notify_lifecycle_reset(diff.old_file.name, "root removed from model")
            elif diff.change == ModelDiff.Change.UPDATED:
                self._model.update_file(diff.new_file)

            self.detect_and_track_download(diff)

    # =========================================================================
    # Build and apply stage
    # =========================================================================

    def build_and_apply_model(self,
                              latest_remote_scan: Optional[ScannerResult],
                              latest_local_scan: Optional[ScannerResult] = None,
                              lftp_statuses: Optional[List[LftpJobStatus]] = None,
                              latest_active_scan: Optional[ScannerResult] = None) -> None:
        """Build a new model and apply changes if the model builder has updates,
        then report ownership observations.

        latest_active_scan is the active scanner's result; the completion
        check uses it to learn which roots' local listings it has overwritten.

        Steps: note scan health -> if the builder has changes: build model ->
        apply import_status from persist -> acquire model_lock -> diff ->
        apply_model_diff -> prune_extracted_files -> _prune_downloaded_files ->
        _commit_downloaded_membership -> collect ownership observations ->
        release the lock. If the builder has no changes but a scan result
        arrived, collect ownership observations under the lock only. Then,
        with no lock held: publish finished staged releases, reconcile
        records, save.

        All model mutations are performed while holding self._model_lock — the
        SAME Lock object as Controller.__model_lock (D-03, single-underscore storage).
        """
        self._note_scan_health(latest_remote_scan, latest_local_scan, latest_active_scan)

        if self._model_builder.has_changes():
            new_model = self._model_builder.build_model()

            # Apply import_status from persisted set BEFORE diffing.
            # Model builder creates files with default import_status=NONE.
            # Without this, every rebuild cycle produces spurious SSE events:
            #   update(NONE) then update(IMPORTED), causing repeated frontend toasts.
            for file_name in new_model.get_file_names():
                if file_name in self._persist.imported_file_names:
                    self._set_import_status(new_model, file_name)

            # Lock the model for all modifications
            with self._model_lock:
                model_diff = ModelDiffUtil.diff_models(self._model, new_model)
                self.apply_model_diff(model_diff)
                self.prune_extracted_files()
                self._prune_downloaded_files(latest_remote_scan)
                # Runs after the lifecycle reset so a detected re-grab starts the
                # new lifecycle untracked instead of being immediately re-committed.
                self._commit_downloaded_membership()
                present, staged_evidence = self._collect_ownership_observations()
        else:
            # The builder reports no changes whenever a scan equals the
            # previous one, yet a publication that could not be made must be
            # retried and absence must keep being counted on every cycle that
            # brings a scan result. With no result at all nothing new was
            # learned, so nothing is done.
            if self._ownership is None or (latest_remote_scan is None and latest_local_scan is None):
                return
            with self._model_lock:
                present, staged_evidence = self._collect_ownership_observations()

        self._apply_ownership_observations(present, lftp_statuses, staged_evidence)

    # =========================================================================
    # Ownership observations
    # =========================================================================

    def _note_scan_health(self,
                          latest_remote_scan: Optional[ScannerResult],
                          latest_local_scan: Optional[ScannerResult],
                          latest_active_scan: Optional[ScannerResult] = None) -> None:
        """Remember the health of the latest scan of each side, and when it started.

        The two scanners report on different cycles, so health is the latest
        known state of each side, not "arrived in this cycle"; a side never
        seen in this process run counts as not ok.

        Besides health this records when each side's latest good scan
        started, which is what a completion is checked against. Results are
        taken in the order feed_model_builder applies them: remote, local
        (which replaces the whole local listing), active (which overwrites
        the local listing of the roots it lists). A start time that is not a
        datetime counts as no evidence.
        """
        self._raise_clock_high(self._wall_clock_now())
        if latest_remote_scan is not None and not latest_remote_scan.failed:
            self._remote_scan_started = self._scan_start(latest_remote_scan)
        if latest_local_scan is not None and not latest_local_scan.failed:
            self._local_scan_started = self._scan_start(latest_local_scan)
            self._active_scan_started.clear()
        if latest_active_scan is not None and not latest_active_scan.failed:
            started = self._scan_start(latest_active_scan)
            for entry in latest_active_scan.files:
                self._active_scan_started[entry.name] = started

        if latest_remote_scan is not None:
            self._remote_scan_ok = not latest_remote_scan.failed
        if latest_local_scan is not None:
            self._local_scan_ok = not latest_local_scan.failed
            self._local_listing_nonempty = self._local_scan_ok and len(latest_local_scan.files) > 0

    def _raise_clock_high(self, value: datetime) -> None:
        if self._clock_high is None or value > self._clock_high:
            self._clock_high = value

    def _scan_start(self, result: ScannerResult) -> Optional[datetime]:
        """The start time of a scan result, or None when it carries none."""
        started = result.timestamp
        if not isinstance(started, datetime):
            return None
        self._raise_clock_high(started)
        return started

    def _evidence_after_release(self, name: str) -> bool:
        """Whether the remote and the local listing of a root come from scans
        that started strictly after its release mark."""
        mark = self._release_marks.get(name)
        if mark is None:
            return False
        remote = self._remote_scan_started
        if remote is None or not remote > mark:
            return False
        if name in self._active_scan_started:
            local = self._active_scan_started[name]
        else:
            local = self._local_scan_started
        return local is not None and local > mark

    def _update_release_marks(self, in_flight: Optional[set]) -> None:
        """Keep a release mark for every incomplete owned root lftp has let go of.

        A mark is set when the root is first seen with status available and
        no job, and dropped when the root is seen in flight again, when a
        transfer of it is submitted, or when it is no longer an incomplete
        owned root. With status unavailable the marks are left as they are:
        a job can only start through a submission, which drops the mark.
        """
        incomplete = {name for name, complete in self._ownership.owned_roots().items() if not complete}
        for name in [n for n in self._release_marks if n not in incomplete]:
            del self._release_marks[name]
        if in_flight is None:
            return
        for name in in_flight:
            self._release_marks.pop(name, None)
        for name in incomplete:
            if name not in in_flight and name not in self._release_marks and self._clock_high is not None:
                self._release_marks[name] = self._clock_high

    def _collect_ownership_observations(self) -> Tuple[Dict[str, Optional[int]],
                                                       Dict[str, Tuple[Optional[Dict[str, int]], bool]]]:
        """Read what the model says about owned roots.

        Must be called while holding the model lock. Reads only: no disk
        access and no ownership mutation.

        :return: (present, staged_evidence). present maps every owned root
                 in the model to its local_size; staged_evidence maps every
                 record in phase transferring or publishing to
                 (remote_files, too_many), see _remote_evidence (empty
                 without a publisher).
        """
        if self._ownership is None:
            return {}, {}
        owned = self._ownership.owned_roots()
        staged = self._ownership.staged_view()
        model_names = self._model.get_file_names()
        present: Dict[str, Optional[int]] = {}
        for name in owned:
            if name in model_names:
                present[name] = self._model.get_file(name).local_size
        staged_evidence: Dict[str, Tuple[Optional[Dict[str, int]], bool]] = {}
        if self._staging_active():
            for name, record in staged.items():
                if record.phase in _STAGED_TRANSFER_PHASES:
                    staged_evidence[name] = self._remote_evidence(name, model_names)
        return present, staged_evidence

    def _remote_evidence(self, name: str, model_names) -> Tuple[Optional[Dict[str, int]], bool]:
        """(remote_files, too_many) of a staged release from the model's seedbox tree.

        remote_files maps the path of every file of the release that has a
        seedbox size to that size (the release name itself for a single
        file, paths below the release joined with "/" for a folder); None
        when the release has no seedbox copy in the model. too_many is True,
        with remote_files None, when the release has more entries than can be
        verified. Must be called while holding the model lock.
        """
        if name not in model_names:
            return None, False
        file = self._model.get_file(name)
        if file.remote_size is None:
            return None, False
        if not file.is_dir:
            return {name: file.remote_size}, False
        remote_files: Dict[str, int] = {}
        frontier = collections.deque((c, c.name) for c in file.get_children())
        nodes_visited = 0
        while frontier:
            nodes_visited += 1
            if nodes_visited > _AUTO_DELETE_BFS_NODE_LIMIT:
                return None, True
            child, rel_path = frontier.popleft()
            if child.is_dir:
                frontier.extend((g, rel_path + "/" + g.name) for g in child.get_children())
                continue
            if child.remote_size is not None:
                remote_files[rel_path] = child.remote_size
        return remote_files, False

    def _apply_ownership_observations(self,
                                      present: Dict[str, Optional[int]],
                                      lftp_statuses: Optional[List[LftpJobStatus]],
                                      staged_evidence: Optional[Dict[str, Tuple[Optional[Dict[str, int]], bool]]] = None
                                      ) -> None:
        """Publish finished staged releases, reconcile records and save.

        Publication is the only way a record becomes complete; nothing found
        in the downloads folder completes one. No lock held.
        """
        if self._ownership is None:
            return
        if lftp_statuses is None:
            # Status unavailable this cycle: no evidence either way.
            in_flight = None
        else:
            in_flight = {status.name for status in lftp_statuses}
            in_flight.update(self._lftp_manager.submitted_unobserved_file_names())
        self._update_release_marks(in_flight)

        if self._staging_active():
            # Publication runs here with no model lock held; the publisher
            # does its disk work under the name's root reservation
            # ("publish") and saves its own record changes. A published
            # release gets its bridge entry before reconcile runs below.
            view = self._ownership.staged_view()
            remote_started = self._remote_scan_started if self._remote_scan_ok is True else None
            for name, (remote_files, too_many) in (staged_evidence or {}).items():
                record = view.get(name)
                if record is None or record.phase not in _STAGED_TRANSFER_PHASES:
                    continue
                mark = self._release_marks.get(name)
                evidence = PublishEvidence(
                    idle=in_flight is not None and name not in in_flight,
                    remote_ok=remote_started is not None and mark is not None and remote_started > mark,
                    remote_files=remote_files,
                    too_many=too_many,
                    remote_scan_id=self._remote_scan_started,
                )
                if self._publisher.try_publish(name, evidence) == PUBLISHED:
                    self._release_marks.pop(name, None)
                    self._staged_active.pop(name, None)
                    self.note_published(name, record.is_dir)
                    self._scan_manager.force_local_scan()
            self._ownership.refresh_collision_markers()

        # reconcile owns the rules; this method only supplies evidence. A
        # successful empty local listing counts as a successful scan for the
        # both-sides absence rule and the abandoned-claim rule, but never
        # revokes a completed record at once, because it is also what an
        # unmounted downloads folder looks like (D-21); the identity check at
        # prune time (D-19) is what protects a later same-named file then.
        retired = self._ownership.reconcile(
            present,
            self._remote_scan_ok is True,
            self._local_scan_ok is True,
            self._local_listing_nonempty,
            in_flight,
            time.time(),
            _LIFECYCLE_ABSENCE_THRESHOLD_SECONDS,
            busy=self._reserved_staged_names(),
            # present was collected under the model lock before any
            # publication of this cycle, and until a downloads scan that
            # started after a publication has been fed its row has no local
            # size; without this a release published moments ago would lose
            # its record whenever anything else is in the downloads folder.
            fresh_published=set(self._published_bridge),
        )
        if retired:
            # A False result is already logged by persist_now; the next
            # successful write saves the retirement.
            self._ownership.persist_now()

    def _reserved_staged_names(self) -> set:
        """Staged names whose root reservation is held right now (a staged delete or a publication)."""
        if self._root_reservations is None or self._ownership is None:
            return set()
        return {name for name in self._ownership.staged_view()
                if self._root_reservations.holder_of(name) is not None}
