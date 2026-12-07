from typing import Optional, Tuple

from common import sanitize_log_value
from model import ModelFile
from lftp import LftpError, LftpJobStatusParserError
from .transfer_ownership import ClaimResult

# Reasons a USER queue is refused, set on the command as refusal_kind so the
# web UI can tell them apart without parsing the error text. Only values in
# REFUSAL_KINDS ever leave the server.
REFUSAL_COLLISION = "collision"
REFUSAL_BUSY = "busy"
# Owner decision D-55: no transfers while the staging folder is missing and
# transfers are recorded in it; _handle_queue sets it together with code 503.
REFUSAL_STAGING_UNAVAILABLE = "staging_unavailable"
STAGING_UNAVAILABLE_MESSAGE = ("New transfers are paused: the staging folder in the downloads folder is "
                               "unavailable. They resume automatically when it is back.")
# Owner decision D-70: a USER queue refused with 428 only because a Sonarr or
# Radarr queue fetch has not answered yet (not an outage).
REFUSAL_COMPLETION_PENDING = "completion_pending"
REFUSAL_KINDS = frozenset({REFUSAL_COLLISION, REFUSAL_BUSY, REFUSAL_STAGING_UNAVAILABLE,
                           REFUSAL_COMPLETION_PENDING})


class CommandProcessor:
    """
    Handles command dispatch for the command-handler actions:
    QUEUE, STOP, EXTRACT, DELETE_LOCAL, DELETE_REMOTE, DELETE_STAGED and
    DISMISS_NOTICE.

    Responsible for:
    - Routing a command to the correct _handle_* method via handle()
    - Executing queue/stop/extract/delete operations against the injected managers
    - Returning (success, error_msg, error_code) triples to the caller
      (error codes: 404 not found, 409 conflict / root busy, 428 completion
      could not be verified and the USER command did not carry
      release_unverified, 503 new transfers paused (safe moves unavailable,
      or the staging folder missing while transfers are recorded in it,
      D-55), 500 lftp or internal error); a QUEUE refused with 409 also sets
      command.refusal_kind (REFUSAL_COLLISION or REFUSAL_BUSY), one
      refused with 503 for D-55 sets REFUSAL_STAGING_UNAVAILABLE, and one
      refused with 428 for a pending hold sets REFUSAL_COMPLETION_PENDING

    Thread-safety: The _handle_* methods never take a Controller lock. They
    are called from Controller.__process_commands AFTER __model_lock is
    released, so subprocess-spawning operations (delete_local) run with no
    Controller lock held. QUEUE, EXTRACT and DELETE_LOCAL take the per-root
    reservation (RootReservations, shared with the auto-delete Timer) so a
    submission, an extraction request and a local deletion for the same root
    can never overlap. QUEUE holds it across the submitted-unobserved check and
    lftp.queue; EXTRACT holds it while the request is registered with
    FileOperationManager.extract; DELETE_LOCAL transfers it to
    FileOperationManager.delete_local, which keeps it until the deletion child
    exits, so it outlives the handler. DELETE_STAGED takes it ("delete_staged"),
    asks lftp for its job list inside it and hands it to
    FileOperationManager.delete_staged, which keeps it until the child exits.
    DISMISS_NOTICE holds it ("dismiss_notice") while the notice record is
    removed and saved. A held root is refused with 409 for a USER command and
    skipped quietly for an AUTO one. The injected managers are themselves
    thread-safe.

    Ordering: Controller.__process_commands drains every pending command
    against the ModelFile frozen at the last model build, before the model is
    rebuilt. A QUEUE that lftp accepted earlier in the same batch is therefore
    invisible in file.state, so extract, delete and queue also consult the
    LftpManager's submitted-but-unobserved names at execution time and refuse
    to act on a transfer whose state has not yet been observed (XFER-02).

    Construction: All manager instances (lftp_manager, file_op_manager, persist,
    ownership, publisher) are constructed in Controller.__init__ and injected here
    already-built.
    CommandProcessor constructs none of them (D-05: mock.patch binding must
    resolve against controller.controller, not this module).
    """

    def __init__(self,
                 lftp_manager,
                 file_op_manager,
                 persist,
                 logger,
                 root_reservations,
                 completion_gate,
                 ownership,
                 publisher=None):
        """
        Create the command processor.

        Args:
            lftp_manager: LftpManager instance, already constructed in Controller.__init__
            file_op_manager: FileOperationManager instance, already constructed
            persist: ControllerPersist instance, already constructed
            logger: Parent logger; a child logger named "CommandProcessor" is created
            root_reservations: RootReservations shared with the auto-delete Timer
            completion_gate: CompletionGate, already constructed; re-checked
                inside the root reservation before every queue submission
            ownership: TransferOwnership, already constructed; the only creator
                of ownership records
            publisher: StagedPublisher, already constructed; its support check
                must have passed before a transfer is started. Without one,
                safe publication counts as not available and no transfer
                starts.
        """
        self.__lftp_manager = lftp_manager
        self.__file_op_manager = file_op_manager
        self.__persist = persist
        self.__root_reservations = root_reservations
        self.__completion_gate = completion_gate
        self.__ownership = ownership
        self.__publisher = publisher
        self.__on_transfer_submitted = None
        self.logger = logger.getChild("CommandProcessor")

    def set_transfer_submitted_listener(self, listener) -> None:
        """Set a callable taking the root name, called once for every transfer
        actually handed to lftp; never for a QUEUE command that succeeds
        without submitting."""
        self.__on_transfer_submitted = listener

    def handle(self, file: ModelFile, command) -> Tuple[bool, Optional[str], Optional[int]]:
        """
        Route a command to the appropriate handler.

        This method is called by Controller.__process_commands after __model_lock
        is released. No lock is held when this method executes.

        Args:
            file: The frozen ModelFile looked up under __model_lock by the caller
            command: Duck-typed command object with .action (enum), .filename (str),
                     .callbacks (list). Controller.Command is NOT imported here to
                     avoid a circular import — action is dispatched by .name string.

        Returns:
            (success, error_msg, error_code) triple.
            On success: (True, None, None).
            On failure: (False, human-readable message, HTTP status code).
        """
        action_name = command.action.name
        if action_name == 'QUEUE':
            return self._handle_queue(file, command)
        elif action_name == 'STOP':
            return self._handle_stop(file, command)
        elif action_name == 'EXTRACT':
            return self._handle_extract(file, command)
        elif action_name in ('DELETE_LOCAL', 'DELETE_REMOTE'):
            return self._handle_delete(file, command)
        elif action_name == 'DELETE_STAGED':
            return self._handle_delete_staged(file, command)
        elif action_name == 'DISMISS_NOTICE':
            return self._handle_dismiss_notice(file, command)
        else:
            self.logger.warning(
                "Unknown action '{}' for file {}".format(
                    action_name, sanitize_log_value(command.filename)
                )
            )
            return False, "Unknown action", 500

    def _is_submitted_unobserved(self, file: ModelFile) -> bool:
        """
        True if lftp accepted a QUEUE for this file but no successful status
        has observed the job yet.

        The model state is not enough here: Controller.__process_commands
        handles every pending command against the ModelFile frozen at the last
        build and runs before the model is rebuilt, so a QUEUE accepted by lftp
        earlier in the same batch does not show in file.state. The LftpManager
        set is the only synchronous evidence of that submission (XFER-02).
        """
        return file.name in self.__lftp_manager.submitted_unobserved_file_names()

    def _restore_import_marks(self, name: str, was_imported: bool, saved_children) -> None:
        """Put back the import marks a withdrawn fresh claim cleared."""
        if was_imported:
            self.__persist.imported_file_names.add(name)
        if saved_children is not None:
            self.__persist.imported_children[name] = saved_children

    def _handle_queue(self, file: ModelFile, command) -> Tuple[bool, Optional[str], Optional[int]]:
        """
        Handle QUEUE command action.
        Returns (success, error_message, error_code) tuple.

        Origin-aware (dispatched by origin.name string, mirroring the
        action.name dispatch — Controller.Command is not imported here):
        - AUTO: re-check the stopped/downloaded guards at execution time and
          skip quietly if either holds. Auto-queue filters at enqueue time
          only; a guard added between enqueue and execution (incident
          2026-08-27: a user Delete Local racing an in-flight auto-queue
          command) must win. Guards are never cleared by AUTO commands.
        - USER: an explicit re-download; clear all tracking that would
          suppress or misrepresent the fresh lifecycle (stopped, downloaded,
          imported, per-child imports).

        Inside the root reservation, in this order (D-55, D-50, D-41):
        - while the staging folder is missing and transfers are recorded in
          it (D-55), nothing starts: 503 with REFUSAL_STAGING_UNAVAILABLE for
          USER, a skip logged once for AUTO; nothing is checked, claimed,
          saved or created, and no mark is cleared;
        - safe publication must be available (the publisher's rate-limited
          re-check runs when it is not): otherwise 503 for USER, a skip
          logged once for AUTO; nothing is claimed or created;
        - a release being published is refused with 409 (AUTO: skipped);
        - anything at the destination name in the downloads folder refuses
          the start: 409 for USER, a skip logged once for AUTO, and a
          collision marker so the row shows Held;
        - the completion gate;
        - the staging root, made (only when no transfer is recorded) and
          synced to disk, or only opened and checked otherwise; a refusal
          here claims nothing (500 for USER);
        - the claim, the save of a fresh record, the creation and
          verification of the transfer's private staging folder, and only
          then lftp, with that folder as the job's target. An unowned claim
          or an unusable staging folder never reaches lftp (500 for USER).

        Completion gate (both origins, inside the root reservation): a held
        root is skipped quietly for AUTO and refused with 428 for USER unless
        the command carries release_unverified, which submits this one
        transfer with a WARNING. Every successful submission consumes the
        root's completion proof.
        """
        if file.remote_size is None:
            return False, "File '{}' does not exist remotely".format(command.filename), 404

        is_auto = getattr(command, "origin", None) is not None and \
            command.origin.name == 'AUTO'
        if is_auto:
            if file.name in self.__persist.stopped_file_names or \
                    file.name in self.__persist.downloaded_file_names:
                self.logger.info(
                    "Skipping auto-queue of '{}': guarded at execution time".format(
                        sanitize_log_value(file.name)
                    )
                )
                return True, None, None

        # Hold the root for the whole check-and-submit so a local deletion
        # (auto-delete Timer or Delete Local) cannot start between the
        # submitted-unobserved check and lftp.queue, nor run while a deletion
        # child still owns the root. Any further pre-submit verdict (e.g. a
        # completion-gate re-check) belongs INSIDE this reservation so the
        # verdict and the submission are atomic with respect to deletion.
        reservation = self.__root_reservations.acquire(file.name, "queue")
        if reservation is None:
            holder = self.__root_reservations.holder_of(file.name)
            if is_auto:
                self.logger.info(
                    "Skipping auto-queue of '{}': root operation in progress ({})".format(
                        sanitize_log_value(file.name), holder
                    )
                )
                return True, None, None
            command.refusal_kind = REFUSAL_BUSY
            return False, "File '{}' has an operation in progress ({}); retry shortly".format(
                command.filename, holder
            ), 409

        with reservation:
            # Owner decision D-55: while the staging folder is missing and
            # transfers are recorded in it, no transfer starts. This check is
            # what tells the user why nothing starts; it stands before the
            # support check and the collision check so their messages cannot
            # be shown instead. It is not what keeps the staging root from
            # being created: ensure_staging_root, ensure_staging_dir and the
            # support check never create the root while staged records exist,
            # whatever this check saw. "is True": tests that hand this class
            # a mock ownership get a truthy mock answer.
            if self.__ownership.staging_unavailable() is True:
                if is_auto:
                    self.__ownership.log_once(
                        file.name, "staging_unavailable",
                        "Skipping auto-queue of '{}': the staging folder is unavailable".format(
                            sanitize_log_value(file.name)))
                    return True, None, None
                command.refusal_kind = REFUSAL_STAGING_UNAVAILABLE
                return False, STAGING_UNAVAILABLE_MESSAGE, 503
            # Safe publication is a precondition of every start (D-50): a
            # status that is not "available" (not checked yet, or a check or
            # a move failed) is checked again here, at most every 30 seconds.
            # Without a passed check nothing is claimed, no folder is created
            # and nothing is asked of lftp, so the item stays retryable.
            available = self.__publisher.ensure_probed() if self.__publisher is not None else False
            if not available:
                if is_auto:
                    self.__ownership.log_once(
                        file.name, "publish_unavailable",
                        "Skipping auto-queue of '{}': safe move into the downloads folder is "
                        "not available".format(sanitize_log_value(file.name)))
                    return True, None, None
                return False, ("New transfers are paused: finished downloads cannot be safely "
                               "moved into the downloads folder"), 503
            # A release that is being moved into the downloads folder is not
            # started again until the move has finished.
            if self.__ownership.phase(file.name) == "publishing":
                if is_auto:
                    return True, None, None
                command.refusal_kind = REFUSAL_BUSY
                return False, "File '{}' is being moved into the downloads folder; retry shortly".format(
                    command.filename), 409
            # Anything already at the destination name (a file, a folder, a
            # link, an lftp leftover of an earlier version) is never adopted,
            # resumed or overwritten (D-41, D-44): the start is refused and the
            # marker shows the row as Held until the name is free again.
            if self.__ownership.destination_collision(file.name):
                self.__ownership.note_collision(file.name, file.is_dir)
                if is_auto:
                    self.__ownership.log_once(
                        file.name, "collision",
                        "Skipping auto-queue of '{}': already in the downloads folder".format(
                            sanitize_log_value(file.name)))
                    return True, None, None
                command.refusal_kind = REFUSAL_COLLISION
                return False, "{} already exists in the downloads folder; move or delete it to download again".format(
                    command.filename), 409
            # Completion re-check at execution time, taken while the root is
            # reserved so no deletion can interleave between "proven" and
            # "submitted". verdict() never waits on an arr: while a fetch is in
            # flight it returns a hold at once, so a USER queue in that window
            # gets 428 immediately and succeeds on a later attempt. Such a
            # pending hold is worded as "not verified yet" and carries the
            # refusal kind completion_pending, so it is not mistaken for an
            # outage.
            verdict = self.__completion_gate.verdict(file.name, file.remote_size)
            if verdict.held:
                # "is True": tests may hand this class mock verdicts.
                pending = getattr(verdict, "pending", False) is True
                if pending:
                    label = self.__completion_gate.pending_label(verdict.reason)
                else:
                    label = self.__completion_gate.label(verdict.reason)
                if is_auto:
                    self.logger.info(
                        "Skipping auto-queue of '{}': completion not verified ({})".format(
                            sanitize_log_value(file.name), label
                        )
                    )
                    return True, None, None
                if not getattr(command, "release_unverified", False):
                    if pending:
                        command.refusal_kind = REFUSAL_COMPLETION_PENDING
                        return False, "Completion not verified yet: {}. Try again in a moment.".format(label), 428
                    return False, "Completion could not be verified: {}".format(label), 428
                self.logger.warning(
                    "Manual release of unverified '{}' ({}); source-completion check "
                    "bypassed for this transfer only".format(
                        sanitize_log_value(file.name), label
                    )
                )
            try:
                # Already submitted and awaiting its first status: do not hand lftp
                # a duplicate job. The next successful status clears the set, after
                # which a re-queue is admissible.
                if not self._is_submitted_unobserved(file):
                    # The claim sits inside the reservation so no deletion can
                    # interleave between the collision check and the
                    # submission. The record is in the state file before its
                    # staging folder is made and before lftp is told to
                    # transfer, so a crash can at worst leave a record whose
                    # staging folder is empty or absent (ended by startup
                    # recovery or the idle rule) and never a transfer without
                    # a record.
                    #
                    # The staging root exists and is synced before any record
                    # of a new transfer is saved, so neither a crash nor a
                    # power loss between the save and the creation of the
                    # record folder can leave a record without a root; it
                    # leaves a present root and an absent record folder,
                    # ended by startup recovery or the idle rule as before.
                    # With staged records the call only opens the root, so a
                    # share that went away after the D-55 check is refused
                    # here and nothing is created. "is False": see above.
                    if self.__ownership.ensure_staging_root() is False:
                        if is_auto:
                            self.__ownership.log_once(
                                file.name, "staging_root",
                                "Skipping auto-queue of '{}': its transfer could not be started".format(
                                    sanitize_log_value(file.name)))
                            return True, None, None
                        return False, "Transfer of '{}' could not be started".format(command.filename), 500
                    claim = self.__ownership.claim(file.name, file.is_dir)
                    if claim == ClaimResult.UNOWNED:
                        # A transfer SeedSyncarr cannot own is not started:
                        # lftp would write it nowhere SeedSyncarr controls.
                        if is_auto:
                            self.__ownership.log_once(
                                file.name, "unowned",
                                "Skipping auto-queue of '{}': its transfer could not be started".format(
                                    sanitize_log_value(file.name)))
                            return True, None, None
                        return False, "Transfer of '{}' could not be started".format(command.filename), 500
                    fresh = claim == ClaimResult.FRESH
                    was_imported = False
                    saved_children = None
                    if fresh:
                        # Import confirmations from an earlier lifecycle must
                        # not carry over to a new transfer (AUTO and USER
                        # alike). Cleared before the save so one write makes
                        # the new record and the cleared marks durable together.
                        was_imported = file.name in self.__persist.imported_file_names
                        saved_children = self.__persist.imported_children.pop(file.name, None)
                        self.__persist.imported_file_names.discard(file.name)
                        if not self.__ownership.persist_now():
                            # A claim that is not durable is not a claim: withdraw
                            # it, put the import state back and refuse the
                            # transfer. persist_now() has logged the details; the
                            # caller gets one generic sentence. Nothing is added
                            # to the stopped or downloaded lists and nothing is
                            # asked of lftp, so the item stays retryable.
                            self.__ownership.rollback_claim(file.name)
                            self._restore_import_marks(file.name, was_imported, saved_children)
                            self.logger.warning(
                                "Transfer of '{}' not started: its ownership record could not be saved".format(
                                    sanitize_log_value(file.name)
                                )
                            )
                            return False, "Could not save the ownership record for '{}'; transfer not started".format(
                                command.filename
                            ), 500
                    # Created when absent and verified through the descriptor
                    # chain immediately before lftp is asked, on every queue,
                    # fresh or resumed (D-53). lftp then writes by path name;
                    # a swap of the folder after this check is detected at
                    # publication, which verifies the chain again (D-54).
                    staging_dir = self.__ownership.ensure_staging_dir(file.name)
                    if staging_dir is None:
                        if fresh:
                            self.__ownership.rollback_claim(file.name)
                            self.__ownership.persist_now()
                            self._restore_import_marks(file.name, was_imported, saved_children)
                        self.logger.warning(
                            "Transfer of '{}' not started: its staging folder cannot be used".format(
                                sanitize_log_value(file.name)
                            )
                        )
                        return False, "Transfer of '{}' could not be started".format(command.filename), 500
                    try:
                        self.__lftp_manager.queue(file.name, file.is_dir, staging_dir)
                    except Exception:
                        if fresh:
                            # The in-memory record is gone whether or not this
                            # withdrawal is saved, and its empty staging folder
                            # is removed with it. If the save fails,
                            # persist_now has logged it and every later save
                            # writes the state without the record; if the
                            # process dies first, startup recovery finds the
                            # record with an empty or absent staging folder
                            # and ends it before any command runs. The cleared
                            # import marks stay cleared: they belonged to a
                            # copy that no longer exists.
                            self.__ownership.rollback_claim(file.name)
                            self.__ownership.persist_now()
                        raise
                    # A proof authorizes exactly one transfer start: a later
                    # re-queue of this root must re-prove from live evidence.
                    self.__completion_gate.invalidate(file.name, "transfer submitted")
                    if self.__on_transfer_submitted is not None:
                        self.__on_transfer_submitted(file.name)
                if not is_auto:
                    # User explicitly wants a fresh download lifecycle
                    self.__persist.stopped_file_names.discard(file.name)
                    self.__persist.downloaded_file_names.discard(file.name)
                    self.__persist.imported_file_names.discard(file.name)
                    self.__persist.imported_children.pop(file.name, None)
                return True, None, None
            except LftpError as e:
                return False, "Lftp error: {}".format(str(e)), 500

    def _handle_stop(self, file: ModelFile, command) -> Tuple[bool, Optional[str], Optional[int]]:
        """
        Handle STOP command action.
        Returns (success, error_message, error_code) tuple.
        """
        if file.state not in (ModelFile.State.DOWNLOADING, ModelFile.State.QUEUED):
            return False, "File '{}' is not Queued or Downloading".format(command.filename), 409
        try:
            self.__lftp_manager.kill(file.name)
            # Track this file as stopped so it won't be auto-queued on restart
            self.__persist.stopped_file_names.add(file.name)
            return True, None, None
        except (LftpError, LftpJobStatusParserError) as e:
            return False, "Lftp error: {}".format(str(e)), 500

    def _handle_extract(self, file: ModelFile, command) -> Tuple[bool, Optional[str], Optional[int]]:
        """
        Handle EXTRACT command action.
        Returns (success, error_message, error_code) tuple.
        """
        # Decided from the ownership record, whatever the row's state or sizes
        # show: an unverified copy is not SeedSyncarr's to extract, and a
        # transfer that lives in staging has nothing in the downloads folder.
        phase = self.__ownership.phase(file.name)
        if phase == "unverified":
            return False, ("'{}' could not be confirmed as written by SeedSyncarr and cannot be "
                           "extracted").format(command.filename), 409
        if phase in ("transferring", "publishing"):
            return False, "'{}' is not in the downloads folder yet".format(command.filename), 409
        # Note: We don't check the is_extractable flag because it's just a guess
        if file.state not in (
                ModelFile.State.DEFAULT,
                ModelFile.State.DOWNLOADED,
                ModelFile.State.EXTRACTED
        ):
            return False, "File '{}' in state {} cannot be extracted".format(
                command.filename, str(file.state)
            ), 409
        elif self._is_submitted_unobserved(file):
            return False, "File '{}' is queued (transfer submitted, awaiting lftp status) and cannot be extracted".format(
                command.filename
            ), 409
        elif file.local_size is None:
            return False, "File '{}' does not exist locally".format(command.filename), 404
        else:
            # The reservation is held only for the submission; what keeps a
            # deletion away afterwards is the request the manager registered
            # inside it, which the auto-delete Timer reads under its own
            # reservation. The probe lets the manager hold back an extraction
            # that can publish into other release folders while any other
            # item is being queued or deleted; the command's own reservation
            # is excluded from it. The record id binds the outputs to this
            # transfer generation (D-03); an item without a record passes
            # None and its outputs are never recorded.
            reservation = self.__root_reservations.acquire(file.name, "extract")
            if reservation is None:
                return False, "File '{}' has an operation in progress ({}); retry shortly".format(
                    command.filename, self.__root_reservations.holder_of(file.name)
                ), 409
            with reservation:
                accepted = self.__file_op_manager.extract(
                    file,
                    ownership_id=self.__ownership.record_id(file.name),
                    others_busy=lambda: self.__root_reservations.any_held(exclude=file.name),
                )
            if accepted is False:
                return False, "Too many extractions are pending; retry shortly", 503
            return True, None, None

    def _handle_delete(self, file: ModelFile, command) -> Tuple[bool, Optional[str], Optional[int]]:
        """
        Handle DELETE_LOCAL and DELETE_REMOTE command actions.
        Returns (success, error_message, error_code) tuple.

        Dispatched by action.name string ('DELETE_LOCAL' or 'DELETE_REMOTE') to
        avoid importing Controller.Command.Action (circular-import risk).
        """
        if command.action.name == 'DELETE_LOCAL':
            # Decided from the ownership record before the row's state: an
            # unverified copy may be someone else's, and a transfer that lives
            # in staging means anything of that name in the downloads folder
            # is not its copy (a collision destination, for instance).
            phase = self.__ownership.phase(file.name)
            if phase == "unverified":
                return False, ("'{}' could not be confirmed as written by SeedSyncarr; dismiss the notice, "
                               "then remove the copy yourself if you want it gone").format(command.filename), 409
            if phase in ("transferring", "publishing"):
                return False, "'{}' has only a staged copy; use Delete staged copy".format(
                    command.filename), 409
            if file.state not in (
                ModelFile.State.DEFAULT,
                ModelFile.State.DOWNLOADED,
                ModelFile.State.EXTRACTED
            ):
                return False, "Local file '{}' cannot be deleted in state {}".format(
                    command.filename, str(file.state)
                ), 409
            elif self._is_submitted_unobserved(file):
                return False, ("Local file '{}' cannot be deleted while its transfer is queued "
                               "(submitted, awaiting lftp status)").format(command.filename), 409
            elif file.local_size is None:
                return False, "File '{}' does not exist locally".format(command.filename), 404
            reservation = self.__root_reservations.acquire(file.name, "delete")
            if reservation is None:
                return False, "File '{}' has an operation in progress ({}); retry shortly".format(
                    command.filename, self.__root_reservations.holder_of(file.name)
                ), 409
            handed_off = False
            try:
                # Ownership transfers at entry: the manager releases the
                # reservation when the deletion child exits (or on launch
                # failure / stop()), so it outlives this handler.
                handed_off = True
                self.__file_op_manager.delete_local(file, reservation=reservation)
                self.__ownership.retire(file.name, "deleted locally")
                # Track as stopped to prevent auto-queuing on restart
                self.__persist.stopped_file_names.add(command.filename)
                # Record the deletion durably: membership in downloaded means
                # "completed and intentionally removed", which the auto-queue
                # filter honors at every restart. Without this the release
                # re-downloads at the next restart burst while its remote
                # copy persists (incident 2026-08-27).
                # Membership in downloaded is a re-download guard only and never grants pruning eligibility.
                self.__persist.downloaded_file_names.add(command.filename)
                return True, None, None
            finally:
                if not handed_off:
                    reservation.release()

        elif command.action.name == 'DELETE_REMOTE':
            if file.state not in (
                ModelFile.State.DEFAULT,
                ModelFile.State.DOWNLOADED,
                ModelFile.State.EXTRACTED,
                ModelFile.State.DELETED
            ):
                return False, "Remote file '{}' cannot be deleted in state {}".format(
                    command.filename, str(file.state)
                ), 409
            elif self._is_submitted_unobserved(file):
                return False, ("Remote file '{}' cannot be deleted while its transfer is queued "
                               "(submitted, awaiting lftp status)").format(command.filename), 409
            elif file.remote_size is None:
                return False, "File '{}' does not exist remotely".format(command.filename), 404
            else:
                self.__file_op_manager.delete_remote(file)
                return True, None, None

        return False, "Unknown delete action", 500

    def _handle_delete_staged(self, file: ModelFile, command) -> Tuple[bool, Optional[str], Optional[int]]:
        """
        Handle DELETE_STAGED: delete the staged copy of this item's own transfer.

        The file-operation manager gets the record id, never the name, so the
        path is derived from the record alone and a same-named item in the
        downloads folder is out of reach. The model row can be stale, so idle
        is proven inside the root reservation: a successful lftp status that
        does not list the item, then the submitted-unobserved check again.
        The record is retired only once the child has exited and the staging
        folder is gone (finish_staged_delete, in the completion callback).
        """
        record = self.__ownership.staged_view().get(file.name)
        if record is None:
            return False, "No staged copy of '{}'".format(command.filename), 404
        if record.phase == "unverified":
            return False, "Nothing is staged for '{}'; dismiss the notice instead".format(command.filename), 409
        if record.phase == "publishing":
            return False, ("'{}' is being moved into the downloads folder; retry shortly").format(
                command.filename), 409
        if file.state in (ModelFile.State.QUEUED, ModelFile.State.DOWNLOADING):
            return False, "'{}' is transferring; stop the transfer first".format(command.filename), 409
        if self._is_submitted_unobserved(file):
            return False, ("Staged copy of '{}' cannot be deleted while its transfer is queued "
                           "(submitted, awaiting lftp status)").format(command.filename), 409
        reservation = self.__root_reservations.acquire(file.name, "delete_staged")
        if reservation is None:
            return False, "File '{}' has an operation in progress ({}); retry shortly".format(
                command.filename, self.__root_reservations.holder_of(file.name)
            ), 409
        handed_off = False
        try:
            try:
                statuses = self.__lftp_manager.status()
            except Exception as e:
                self.logger.warning("Transfer status for the staged delete of '{}' failed: {}".format(
                    sanitize_log_value(file.name), type(e).__name__))
                statuses = None
            if statuses is None:
                return False, "Transfer status is not available right now; retry '{}' shortly".format(
                    command.filename), 409
            if any(status.name == file.name for status in statuses):
                return False, "'{}' is transferring; stop the transfer first".format(command.filename), 409
            if self._is_submitted_unobserved(file):
                return False, ("Staged copy of '{}' cannot be deleted while its transfer is queued "
                               "(submitted, awaiting lftp status)").format(command.filename), 409

            name = file.name
            record_id = record.id

            def on_done() -> None:
                if self.__ownership.finish_staged_delete(name, record_id):
                    self.__ownership.persist_now()

            try:
                # From entry the manager owns the reservation and releases it
                # when the child exits or the launch fails.
                self.__file_op_manager.delete_staged(record.id, reservation=reservation, on_done=on_done)
            except Exception as e:
                self.logger.warning("Staged copy of '{}' could not be deleted: {}".format(
                    sanitize_log_value(file.name), type(e).__name__))
                return False, "Could not start deleting the staged copy of '{}'".format(command.filename), 500
            handed_off = True
            # Track as stopped so auto-queue does not fetch it again.
            self.__persist.stopped_file_names.add(file.name)
            return True, None, None
        finally:
            if not handed_off:
                # Release is owner-checked and idempotent, so this is safe
                # also after a manager that already released it.
                reservation.release()

    def _handle_dismiss_notice(self, file: ModelFile, command) -> Tuple[bool, Optional[str], Optional[int]]:
        """
        Handle DISMISS_NOTICE: remove an unverified-ownership notice record.

        Touches no file and grants no ownership: a later queue of the name
        still goes through the collision check.
        """
        phase = self.__ownership.phase(file.name)
        if phase is None:
            return False, "No notice for '{}'".format(command.filename), 404
        if phase != "unverified":
            return False, "'{}' has no notice to dismiss".format(command.filename), 409
        reservation = self.__root_reservations.acquire(file.name, "dismiss_notice")
        if reservation is None:
            return False, "File '{}' has an operation in progress ({}); retry shortly".format(
                command.filename, self.__root_reservations.holder_of(file.name)
            ), 409
        with reservation:
            if not self.__ownership.dismiss_notice(file.name):
                return False, "'{}' has no notice to dismiss".format(command.filename), 409
            self.__ownership.persist_now()
        return True, None, None
