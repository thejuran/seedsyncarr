import threading
import time
from typing import List, Optional, Set

from common import Context, Constants
from lftp import Lftp, LftpError, LftpJobStatus, LftpJobStatusParserError

class LftpManager:
    """
    Manages the LFTP process for file transfers.

    Responsible for:
    - LFTP initialization and configuration
    - Queue/stop command execution
    - Status collection
    - Lifecycle management (exit)
    - Exception propagation

    Thread-safety: The Lftp class handles its own thread safety for the
    underlying LFTP process communication. LftpManager methods can be
    called from any thread.

    Submitted-but-unobserved tracking: a name whose QUEUE lftp accepted is
    held in an in-process set until a successful status observes the job
    table. Any list-returning status() clears the whole set (the job is either
    listed, finished, or never started — all observed); an unavailable status
    (None) leaves it untouched. kill() also reconciles the killed name once
    Lftp.kill returns, because Lftp.kill polls the lftp status directly and
    never passes through status(). Consumers treat membership as "transfer
    state not yet observed" and must not re-queue, mark downloaded, extract or
    delete such a file. The set is never persisted. It is mutated on the
    controller thread and read from the auto-delete Timer thread, so every
    access goes through __submitted_lock and readers get a snapshot list
    (DEL-01). The lock is a leaf: it is never held while calling into lftp.
    """

    # Status circuit breaker: a wedged lftp makes every status() call block
    # for the full pexpect timeout (180s), starving the controller loop —
    # commands drain at minutes per cycle and the web worker pool exhausts
    # (incident 2026-08-27). A status() call that takes longer than the stall
    # threshold opens the breaker: further calls return None immediately for
    # the backoff window, keeping the controller responsive while lftp
    # recovers (None is the existing "status unavailable" contract upstream).
    STATUS_STALL_THRESHOLD_SECS = 30.0
    STATUS_BACKOFF_SECS = 60.0

    def __init__(self, context: Context):
        """
        Create the LFTP manager with configured LFTP instance.

        Args:
            context: Application context with config and logger
        """
        self.__context = context
        self.logger = context.logger.getChild("LftpManager")

        # Decide the password here
        password = context.config.lftp.remote_password if not context.config.lftp.use_ssh_key else None

        # Create and configure LFTP
        self.__lftp = Lftp(
            address=context.config.lftp.remote_address,
            port=context.config.lftp.remote_port,
            user=context.config.lftp.remote_username,
            password=password
        )
        self.__lftp.set_base_logger(self.logger)
        self.__lftp.set_base_remote_dir_path(context.config.lftp.remote_path)
        self.__lftp.set_base_local_dir_path(context.config.lftp.local_path)

        # Configure LFTP parameters
        self.__lftp.num_parallel_jobs = context.config.lftp.num_max_parallel_downloads
        self.__lftp.num_parallel_files = context.config.lftp.num_max_parallel_files_per_download
        self.__lftp.num_connections_per_root_file = context.config.lftp.num_max_connections_per_root_file
        self.__lftp.num_connections_per_dir_file = context.config.lftp.num_max_connections_per_dir_file
        self.__lftp.num_max_total_connections = context.config.lftp.num_max_total_connections
        # In-flight copies always carry the temp suffix and are renamed only
        # when lftp finishes, so a partial copy never sits at an importable
        # name. The legacy config key still loads but no longer applies.
        self.__lftp.use_temp_file = True
        if context.config.lftp.use_temp_file is False:
            self.logger.info(
                "Temp-file transfers are always on in 1.7.5; use_temp_file=False in config is ignored"
            )
        self.__lftp.temp_file_name = "*" + Constants.LFTP_TEMP_FILE_SUFFIX
        self.__lftp.set_verbose_logging(context.config.general.verbose)

        # Apply rate limit from config (0 = unlimited)
        if context.config.lftp.rate_limit is not None and context.config.lftp.rate_limit > 0:
            self.__lftp.rate_limit = context.config.lftp.rate_limit

        # Track the last-applied rate_limit so we only send the lftp command
        # when the config value actually changes at runtime.
        self.__applied_rate_limit = context.config.lftp.rate_limit

        # Status circuit breaker state (monotonic deadline; 0 = closed)
        self.__status_backoff_until = 0.0

        # Names whose QUEUE lftp accepted but which have not yet been seen by a
        # successful status. While status is unavailable these must stay
        # protected (XFER-02): an unobserved transfer is neither absent nor
        # complete. In-process only, never persisted. Guarded by
        # __submitted_lock because the auto-delete Timer thread reads it.
        self.__submitted_unobserved: Set[str] = set()
        self.__submitted_lock = threading.Lock()

    @property
    def lftp(self) -> Lftp:
        """
        Direct access to the underlying Lftp instance.

        This property is primarily intended for testing purposes where
        white-box access to Lftp parameters (like rate_limit) is needed.

        Returns:
            The underlying Lftp instance.
        """
        return self.__lftp

    def __sync_rate_limit(self) -> None:
        """
        Re-apply rate_limit from the live config if it changed since the last
        queue() call.  The config set REST API updates config.lftp.rate_limit
        in memory; this method propagates that change to the running lftp
        process so e2e tests (and users) can throttle downloads at runtime
        without restarting the app.

        A value of 0 means unlimited (lftp default).
        """
        current = self.__context.config.lftp.rate_limit
        if current != self.__applied_rate_limit:
            self.logger.info("rate_limit changed: {} -> {}".format(
                self.__applied_rate_limit, current
            ))
            self.__lftp.rate_limit = current if current is not None else 0
            self.__applied_rate_limit = current

    def queue(self, file_name: str, is_dir: bool, local_dir: Optional[str] = None) -> None:
        """
        Queue a file or directory for download.

        Syncs the rate_limit from config before issuing the lftp queue command
        so that runtime config changes (via the REST API) take effect on the
        next download without requiring an app restart.

        Args:
            file_name: Name of the file/directory to queue
            is_dir: True if the target is a directory
            local_dir: Local folder this job writes into. When omitted the
                configured downloads folder is used.

        Raises:
            LftpError: If LFTP fails to queue the file
        """
        self.__sync_rate_limit()
        # Track the name BEFORE lftp gets the job, so the auto-delete Timer
        # can never observe a window where lftp holds a job the set does not
        # (DEL-01). A rejected QUEUE was never submitted: drop it again.
        with self.__submitted_lock:
            self.__submitted_unobserved.add(file_name)
        # A call without a target folder writes into the configured downloads
        # folder. This fallback exists only while callers still omit a target.
        target_dir = local_dir if local_dir is not None else self.__context.config.lftp.local_path
        try:
            self.__lftp.queue(file_name, is_dir, target_dir)
        except LftpError:
            with self.__submitted_lock:
                self.__submitted_unobserved.discard(file_name)
            raise

    def kill(self, file_name: str) -> None:
        """
        Stop/kill a queued or downloading transfer.

        Args:
            file_name: Name of the file to stop

        Raises:
            LftpError: If LFTP fails to kill the transfer
            LftpJobStatusParserError: If status parsing fails
        """
        self.__lftp.kill(file_name)
        # Lftp.kill polls the lftp status directly, bypassing status() below,
        # so its successful observation would not clear the submitted set. A
        # Stop issued while the name is still tracked (submitted, then status
        # unavailable) would otherwise leave it tracked and turn the user's
        # next QUEUE into a silent no-op. Reached only when Lftp.kill returned
        # (True or False); if it raised, nothing was observed and the name
        # keeps its protection.
        with self.__submitted_lock:
            self.__submitted_unobserved.discard(file_name)

    def status(self) -> Optional[List[LftpJobStatus]]:
        """
        Get the current status of all LFTP jobs.

        Returns:
            List of LftpJobStatus objects, or None if an error occurred or
            the stall circuit breaker is open (see class docstring constants).
        """
        start = time.monotonic()
        if start < self.__status_backoff_until:
            return None
        try:
            statuses = self.__lftp.status()
            if statuses is not None:
                # A successful status (including a genuinely empty one) has
                # observed every submitted job: listed, finished or dropped.
                with self.__submitted_lock:
                    self.__submitted_unobserved.clear()
            return statuses
        except (LftpError, LftpJobStatusParserError) as e:
            self.logger.warning("Caught lftp error: {}".format(str(e)))
            return None
        finally:
            elapsed = time.monotonic() - start
            if elapsed > LftpManager.STATUS_STALL_THRESHOLD_SECS:
                self.__status_backoff_until = \
                    time.monotonic() + LftpManager.STATUS_BACKOFF_SECS
                self.logger.warning(
                    "Lftp status call stalled for {:.1f}s; backing off status "
                    "polling for {:.0f}s".format(
                        elapsed, LftpManager.STATUS_BACKOFF_SECS
                    )
                )

    def submitted_unobserved_file_names(self) -> List[str]:
        """
        Names submitted to lftp whose job has not yet been observed by a
        successful status.

        Cleared by any successful status, including a genuinely empty one;
        unchanged by an unavailable one. Consumers must treat membership as
        "transfer state not yet observed", never as "no job".

        Returns:
            A new sorted list; mutating it does not affect the tracked set.
        """
        with self.__submitted_lock:
            return sorted(self.__submitted_unobserved)

    def exit(self) -> None:
        """
        Exit the LFTP process.

        Safe to call multiple times.
        """
        self.__lftp.exit()

    def raise_pending_error(self) -> None:
        """
        Propagate any pending exceptions from the LFTP process.

        Should be called periodically to detect and re-raise any errors
        that occurred in the LFTP process.

        Raises:
            Any exception that occurred in the LFTP process.
        """
        self.__lftp.raise_pending_error()
