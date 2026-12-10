import collections
from enum import Enum
from typing import List, Optional
import queue
import logging
import os
import shutil
import stat
import threading
import time
from abc import ABC, abstractmethod
import re

from .extract import Extract, ExtractError
from model import ModelFile
from common import AppError, Constants, sanitize_log_value

# The most input files one task reports (same size as the auto-delete node
# limit); a folder with more is reported as incompletely listed.
_SOURCES_LIMIT = 10_000


class ExtractDispatchError(AppError):
    pass

class ExtractListener(ABC):
    @abstractmethod
    def extract_completed(self, name: str, is_dir: bool,
                          outputs: Optional[List[dict]] = None,
                          sources: Optional[List[dict]] = None,
                          ownership_id: Optional[str] = None,
                          seq: int = 0,
                          sources_complete: bool = False):
        pass

    @abstractmethod
    def extract_failed(self, name: str, is_dir: bool):
        pass

    def extract_request_closed(self, seq: int) -> None:
        """
        Called once for every request that will never produce a completion:
        rejected, ignored as a duplicate of a queued task, or failed.
        """
        pass

class ExtractStatus:
    """
    Represents the status of a single extraction request
    """

    class State(Enum):
        EXTRACTING = 0

    def __init__(self, name: str, is_dir: bool, state: State):
        self.__name = name
        self.__is_dir = is_dir
        self.__state = state

    @property
    def name(self) -> str: return self.__name

    @property
    def is_dir(self) -> bool: return self.__is_dir

    @property
    def state(self) -> State: return self.__state

    def __eq__(self, other):
        return self.__dict__ == other.__dict__

class ExtractDispatch:
    """
    Queues extraction tasks and runs them one at a time on a worker thread.

    Output is never written straight into the release folder. Each archive is
    unpacked into a staging directory on the same filesystem,
    <out_dir_path>/.seedsyncarr-extracting/<root>/<relative dir>/, and only
    after patool returns successfully is the output moved into its final
    directory with os.rename (atomic on one filesystem). Sonarr/Radarr
    completed-download handling scans the release folder, so it can only ever
    see complete files (incident 2026-09-16: a 6 GB partial of a 38.5 GB mkv
    was imported ~90 s into a 12-minute in-place unrar). A task stays in the
    queue -- and the root stays EXTRACTING -- until every archive of the task
    has been extracted AND moved.
    """

    __WORKER_SLEEP_INTERVAL_IN_SECS = 0.5

    class _Task:
        def __init__(self, root_name: str, root_is_dir: bool):
            self.root_name = root_name
            self.root_is_dir = root_is_dir
            self.archive_paths = []  # list of (archive path, out path, staging path) triples
            # One dict per regular file this task published into the output
            # directory, {"path", "size", "mtime_ns", "ino", "dev"}; the
            # controller records these as extraction outputs of items it owns
            # (D-03, D-19).
            self.outputs = []
            # One dict per file that was in the item's folder before an archive
            # of this task was read: the same keys when its identity could be
            # read, the path alone when it could not.
            self.sources = []
            self.sources_complete = True
            # path -> identity tuple it was last listed with
            self.source_seen = {}
            # The ownership record id the extraction was submitted under; the
            # controller records outputs only for that generation.
            self.ownership_id = None
            # The request number; the controller matches the outcome to its
            # request with it.
            self.seq = 0

        def add_archive(self, archive_path: str, out_dir_path: str, staging_dir_path: str):
            self.archive_paths.append((archive_path, out_dir_path, staging_dir_path))

    def __init__(self, out_dir_path: str, local_path: str):
        self.__out_dir_path = out_dir_path
        self.__local_path = local_path
        self.__staging_root_path = os.path.join(out_dir_path, Constants.EXTRACT_STAGING_DIR_NAME)

        self.__task_queue = queue.Queue()
        self.__worker = threading.Thread(name="ExtractWorker",
                                         target=self.__worker)
        self.__worker_shutdown = threading.Event()

        self.__listeners = []
        self.__listeners_lock = threading.Lock()

        self.logger = logging.getLogger(self.__class__.__name__)

    def set_base_logger(self, base_logger: logging.Logger):
        self.logger = base_logger.getChild(self.__class__.__name__)

    def start(self):
        self.__remove_stale_staging()
        self.__worker.start()

    def stop(self):
        self.__worker_shutdown.set()
        self.__worker.join()

    def add_listener(self, listener: ExtractListener):
        with self.__listeners_lock:
            self.__listeners.append(listener)

    def status(self) -> List[ExtractStatus]:
        with self.__task_queue.mutex:
            tasks = list(self.__task_queue.queue)
        statuses = []
        for task in tasks:
            status = ExtractStatus(name=task.root_name,
                                   is_dir=task.root_is_dir,
                                   state=ExtractStatus.State.EXTRACTING)
            statuses.append(status)
        return statuses

    def extract(self, model_file: ModelFile, ownership_id: Optional[str] = None, seq: int = 0) -> bool:
        """
        Queue an extraction. Returns True when the task was queued, False when
        a task for the same root is already queued. A request that is not
        queued (rejected with ExtractDispatchError, or ignored as a duplicate)
        is reported through extract_request_closed(seq).
        """
        try:
            queued = self.__queue_task(model_file, ownership_id, seq)
        except ExtractDispatchError:
            self.__notify_request_closed(seq)
            raise
        if not queued:
            self.__notify_request_closed(seq)
        return queued

    def __notify_request_closed(self, seq: int):
        with self.__listeners_lock:
            listeners_snapshot = list(self.__listeners)
        for listener in listeners_snapshot:
            listener.extract_request_closed(seq)

    def __queue_task(self, model_file: ModelFile, ownership_id: Optional[str], seq: int) -> bool:
        self.logger.debug("Received extract for {}".format(model_file.name))

        # Build the task BEFORE acquiring mutex (no shared state access needed)
        task = ExtractDispatch._Task(model_file.name, model_file.is_dir)
        task.ownership_id = ownership_id
        task.seq = seq

        if model_file.is_dir:
            # For a directory, try and find all archives
            # Loop through all directories using BFS
            frontier = collections.deque([model_file])
            while frontier:
                curr_file = frontier.popleft()
                if curr_file.is_dir:
                    frontier += curr_file.get_children()
                else:
                    archive_full_path = os.path.join(self.__local_path, curr_file.full_path)
                    # Relative dir starts with the root name, so the staging
                    # tree for the task lives under <staging root>/<root name>/
                    relative_dir = os.path.dirname(curr_file.full_path)
                    out_dir_path = os.path.join(self.__out_dir_path, relative_dir)
                    staging_dir_path = os.path.join(self.__staging_root_path, relative_dir)
                    if curr_file.local_size is not None \
                            and curr_file.local_size > 0 \
                            and Extract.is_archive(archive_full_path):
                        task.add_archive(archive_path=archive_full_path,
                                         out_dir_path=out_dir_path,
                                         staging_dir_path=staging_dir_path)

            # Coalesce extractions
            ExtractDispatch.__coalesce_extractions(task)

            # Verify that there was at least one archive file (before acquiring mutex)
            if len(task.archive_paths) == 0:
                raise ExtractDispatchError(
                    "Directory does not contain any archives: {}".format(model_file.name)
                )
        else:
            # For a single file, it must exist locally and must be an archive
            if model_file.local_size in (None, 0):
                raise ExtractDispatchError("File does not exist locally: {}".format(model_file.name))
            archive_full_path = os.path.join(self.__local_path, model_file.name)
            if not Extract.is_archive(archive_full_path):
                raise ExtractDispatchError("File is not an archive: {}".format(model_file.name))
            task.add_archive(archive_path=archive_full_path,
                             out_dir_path=self.__out_dir_path,
                             staging_dir_path=os.path.join(self.__staging_root_path, model_file.name))

        # Atomic: duplicate check + insertion under one mutex acquisition.
        # Use queue.append + not_empty.notify instead of queue.put() to avoid
        # deadlock (put() would try to re-acquire the mutex we already hold).
        with self.__task_queue.mutex:
            for queued_task in self.__task_queue.queue:
                if queued_task.root_name == model_file.name:
                    self.logger.info("Ignoring extract for {}, already exists".format(model_file.name))
                    return False
            self.__task_queue.queue.append(task)
            self.__task_queue.not_empty.notify()
        return True

    def __worker(self):
        self.logger.debug("Started worker thread")

        while not self.__worker_shutdown.is_set():
            # Copy queue snapshot under mutex to check for work
            with self.__task_queue.mutex:
                has_tasks = len(self.__task_queue.queue) > 0

            while has_tasks and not self.__worker_shutdown.is_set():
                # Peek at first task under mutex
                with self.__task_queue.mutex:
                    if len(self.__task_queue.queue) == 0:
                        break
                    task = self.__task_queue.queue[0]

                # We have a task, extract archives one by one
                completed = True

                try:
                    for archive_path, out_dir_path, staging_dir_path in task.archive_paths:
                        if self.__worker_shutdown.is_set():
                            # exit early
                            self.logger.warning("Extraction failed, shutdown requested")
                            completed = False
                            break

                        # First containment checkpoint (D-26): nothing has
                        # been read or written for this archive yet
                        self.__require_contained(staging_dir_path, "staging directory")
                        self.__require_contained(out_dir_path, "output directory")
                        # Last step before the archive tool reads anything
                        self.__snapshot_inputs(task, archive_path)

                        self.logger.debug("Extracting {} into staging dir {}".format(
                            archive_path, staging_dir_path
                        ))
                        try:
                            Extract.extract_archive(
                                archive_path=archive_path,
                                out_dir_path=staging_dir_path
                            )
                        except Exception:
                            # Leave nothing behind: the final out dir was never
                            # touched, so only the staging output needs removing.
                            # This also covers errors the archive tool did not
                            # wrap, such as a permission error creating the
                            # staging folder.
                            self.__discard_staged_output(archive_path, staging_dir_path)
                            raise
                        self.__publish_staged_output(archive_path, staging_dir_path, out_dir_path,
                                                     task.outputs)

                except ExtractError:
                    self.logger.exception("Caught an extraction error")
                    completed = False
                # Any other error while extracting a task also ends that task
                # as failed, so its request is always closed. A request that
                # never closes keeps pruning paused (for an extraction that can
                # write into other release folders, for every item) until the
                # app restarts.
                except Exception:
                    self.logger.exception("Unexpected error during extraction")
                    completed = False
                finally:
                    # Drop the task's (now empty) staging tree BEFORE popping so
                    # the root stays EXTRACTING until nothing is left in staging.
                    self.__remove_task_staging(task)
                    # Pop the task (thread-safe Queue.get).
                    # Guard against queue.Empty in case of a race between peek and get.
                    try:
                        self.__task_queue.get(block=False)
                    except queue.Empty:
                        pass

                # Send notification to listeners (copy-under-lock)
                with self.__listeners_lock:
                    listeners_snapshot = list(self.__listeners)
                for listener in listeners_snapshot:
                    if completed:
                        listener.extract_completed(
                            task.root_name, task.root_is_dir,
                            outputs=task.outputs, sources=task.sources, ownership_id=task.ownership_id,
                            seq=task.seq, sources_complete=task.sources_complete
                        )
                    else:
                        # A failed extraction reports no outputs: files it
                        # left behind stay unowned
                        listener.extract_failed(task.root_name, task.root_is_dir)
                        listener.extract_request_closed(task.seq)

                # Re-check queue under mutex for next iteration
                with self.__task_queue.mutex:
                    has_tasks = len(self.__task_queue.queue) > 0

            time.sleep(ExtractDispatch.__WORKER_SLEEP_INTERVAL_IN_SECS)

        self.logger.debug("Stopped worker thread")

    def __is_contained(self, path: str) -> bool:
        """
        True when path, symbolic links followed, lies inside the configured
        extraction folder (also resolved, so a configured folder that is
        itself a link is fine). Resolved at every call, never cached: the
        point is to see a link that appeared since the last look. False on
        any error.
        """
        try:
            root = os.path.realpath(self.__out_dir_path)
            resolved = os.path.realpath(path)
            return resolved == root or os.path.commonpath([root, resolved]) == root
        except Exception:
            return False

    def __require_contained(self, path: str, what: str) -> None:
        """
        Refuse the task (ExtractError) when path resolves outside the
        extraction folder (D-26).

        This narrows the exposure and does not remove it. A link swapped in
        after the second check (before publishing), or put in place of a
        directory below the checked one while __move_tree runs, is not caught
        (__move_tree already refuses to follow a symlinked destination entry,
        which is unchanged); that needs someone with write access to the
        extraction folder placing a link deliberately while an extraction
        runs. Pausing pruning does not stop an extraction from writing outside
        its intended destination, so neither this check nor the controller's
        pending mark closes that gap (T-131-84, accepted remainder; SECURITY.md).
        """
        if self.__is_contained(path):
            return
        self.logger.warning(
            "Refusing extraction: the {} '{}' resolves outside the extraction folder".format(what, sanitize_log_value(path))
        )
        raise ExtractError("The {} is not inside the extraction folder".format(what))

    def __snapshot_inputs(self, task: "_Task", archive_path: str):
        """
        List every file in the item's folder, with its identity, immediately
        before archive_path is read (for a single-file task, the archive alone).

        The archive tool reads companion volumes that the task's archive list
        leaves out (__coalesce_extractions drops .rNN), and other multi-volume
        formats have companions the list never contained, so the only complete
        statement of what an extraction could have read is the folder itself
        at the moment before the read. The controller attributes the outputs
        only when every listed file is one it transferred and still has the
        recorded identity, and only when the listing is complete (D-03). The
        staging directory is outside the folder, so nothing of this extraction
        is listed before it is published; outputs published by an earlier
        archive of the same task are listed and are matched by the controller
        against this result's own outputs.

        Never raises and never fails the extraction; any problem marks the
        listing incomplete.
        """
        try:
            if task.root_is_dir:
                root = os.path.join(self.__local_path, task.root_name)
                walk_errors = []
                candidates = []
                for dirpath, dirnames, filenames in os.walk(root, followlinks=False,
                                                            onerror=walk_errors.append):
                    for name in filenames:
                        candidates.append(os.path.join(dirpath, name))
                    for name in dirnames:
                        path = os.path.join(dirpath, name)
                        if os.path.islink(path):
                            candidates.append(path)
                if walk_errors:
                    task.sources_complete = False
            else:
                candidates = [archive_path]
            if archive_path not in candidates:
                task.sources_complete = False
            for path in candidates:
                identity = None
                try:
                    st = os.lstat(path)
                    if stat.S_ISREG(st.st_mode):
                        identity = (st.st_size, st.st_mtime_ns, st.st_ino, st.st_dev)
                except OSError:
                    # Listed with its path alone; the controller never trusts it
                    identity = None
                if path in task.source_seen and task.source_seen[path] == identity:
                    continue
                if len(task.sources) >= _SOURCES_LIMIT:
                    task.sources_complete = False
                    break
                entry = {"path": path}
                if identity is not None:
                    entry["size"], entry["mtime_ns"], entry["ino"], entry["dev"] = identity
                task.sources.append(entry)
                task.source_seen[path] = identity
        except Exception as e:
            self.logger.warning(
                "Could not list the files of {} before extraction ({}); its extraction outputs will not be "
                "recorded as owned".format(sanitize_log_value(task.root_name), type(e).__name__)
            )
            task.sources_complete = False

    def __record_published(self, path: str, outputs: list):
        """
        Append the identity of every regular file published at path (a file,
        or a directory moved whole) to outputs. Never raises: an unrecorded
        file is simply unowned, the safe direction, and a bookkeeping failure
        must not turn a successful extraction into a failed one.
        """
        if os.path.isdir(path) and not os.path.islink(path):
            def _walk_error(e):
                self.logger.warning(
                    "Could not list published directory '{}' ({}); some of its files are not recorded as "
                    "extraction outputs".format(sanitize_log_value(path), type(e).__name__)
                )
            try:
                for dirpath, _dirnames, filenames in os.walk(path, followlinks=False, onerror=_walk_error):
                    for name in filenames:
                        self.__record_published_file(os.path.join(dirpath, name), outputs)
            except OSError as e:
                _walk_error(e)
        else:
            self.__record_published_file(path, outputs)

    def __record_published_file(self, path: str, outputs: list):
        try:
            st = os.lstat(path)
        except OSError:
            self.logger.warning(
                "Could not read the identity of published file '{}'; it is not recorded as an extraction "
                "output".format(sanitize_log_value(path))
            )
            return
        if not stat.S_ISREG(st.st_mode):
            return
        outputs.append({"path": path, "size": st.st_size, "mtime_ns": st.st_mtime_ns,
                        "ino": st.st_ino, "dev": st.st_dev})

    def __publish_staged_output(self, archive_path: str, staging_dir_path: str, out_dir_path: str,
                                outputs: list):
        """
        Move everything patool wrote under staging_dir_path into out_dir_path.

        Each top-level entry is moved with a single os.rename (atomic on one
        filesystem, so a whole extracted directory appears at once). An entry
        whose target already exists is replaced -- the newly extracted copy is
        authoritative -- and an extracted directory whose target directory
        already exists is merged into it, file by file. Raises ExtractError if
        the move fails so the task is reported as failed.
        """
        if not os.path.isdir(staging_dir_path):
            # Archive produced no output; nothing to publish
            return
        # Second containment checkpoint (D-26): covers a link put in place
        # while the archive tool ran. Raised outside the OSError handler
        # below, so nothing is listed or published through an escaping path.
        self.__require_contained(staging_dir_path, "staging directory")
        self.__require_contained(out_dir_path, "output directory")
        try:
            self.__strip_symlinks(staging_dir_path)
            self.__move_tree(staging_dir_path, out_dir_path, outputs)
            shutil.rmtree(staging_dir_path)
        except OSError as e:
            # Whatever is still staged never reached out_dir_path and is about
            # to be removed by the task cleanup; say what it was (it can be
            # regenerated from the archive)
            self.__warn_unpublished_output(archive_path, staging_dir_path, out_dir_path)
            raise ExtractError("Failed to move extracted output of {} into {}: {}".format(
                archive_path, out_dir_path, str(e)
            ))
        self.logger.debug("Moved extracted output of {} into {}".format(archive_path, out_dir_path))

    def __strip_symlinks(self, staging_dir_path: str):
        """
        Remove every symlink from the staged output before it is published.

        An archive can carry a symlink pointing anywhere on the filesystem;
        publishing it would expose that target inside the arr-visible release
        folder. Symlinks are never part of a media release, so each one is
        dropped with a warning naming its target.
        """
        for dirpath, dirnames, filenames in os.walk(staging_dir_path):
            for name in dirnames + filenames:
                path = os.path.join(dirpath, name)
                if os.path.islink(path):
                    self.logger.warning(
                        "Skipping symlink '{}' -> '{}' in extracted output; "
                        "symlinks are never published into the release folder".format(
                            path, os.readlink(path)
                        )
                    )
                    os.remove(path)
            # Do not descend into (now removed) symlinked directories
            dirnames[:] = [d for d in dirnames if os.path.isdir(os.path.join(dirpath, d))]

    def __move_tree(self, src_dir: str, dst_dir: str, outputs: list):
        os.makedirs(dst_dir, exist_ok=True)
        for entry in list(os.scandir(src_dir)):
            src = entry.path
            dst = os.path.join(dst_dir, entry.name)
            if entry.is_dir(follow_symlinks=False) \
                    and os.path.isdir(dst) and not os.path.islink(dst):
                # Both are real directories: merge, then drop the emptied
                # staging dir. Files already in the target are not outputs of
                # this extraction; the recursion records the ones it moves.
                self.__move_tree(src, dst, outputs)
                os.rmdir(src)
            elif os.path.lexists(dst):
                self.logger.warning(
                    "Replacing existing '{}' with the newly extracted copy".format(dst)
                )
                if os.path.isdir(dst) and not os.path.islink(dst):
                    # Type mismatch (extracted file over an existing directory);
                    # os.replace cannot overwrite a directory with a file
                    shutil.rmtree(dst)
                elif entry.is_dir(follow_symlinks=False):
                    # Type mismatch (extracted directory over an existing file
                    # or symlink); os.replace cannot overwrite a non-directory
                    # with a directory
                    os.remove(dst)
                os.replace(src, dst)
                self.__record_published(dst, outputs)
            else:
                os.rename(src, dst)
                self.__record_published(dst, outputs)

    def __warn_unpublished_output(self, archive_path: str, staging_dir_path: str, out_dir_path: str):
        """
        A move into out_dir_path failed partway. Log what is still in the
        staging dir -- it never reached the release folder and will be
        discarded by __remove_task_staging. Never raises: this runs inside an
        OSError handler and must not mask the original failure.
        """
        if not os.path.isdir(staging_dir_path):
            return
        try:
            file_count, entries = ExtractDispatch.__list_staged_output(staging_dir_path)
        except OSError:
            self.logger.exception("Failed to list staging dir {}".format(staging_dir_path))
            return
        self.logger.warning(
            "Discarding unpublished extraction output of {}: {} file(s) {} in staging dir {} "
            "never reached {} and will be removed".format(
                archive_path, file_count, entries, staging_dir_path, out_dir_path
            )
        )

    def __discard_staged_output(self, archive_path: str, staging_dir_path: str):
        """
        Remove whatever a failed extraction left in its staging dir, logging what was removed
        """
        if not os.path.isdir(staging_dir_path):
            return
        if not self.__is_contained(staging_dir_path):
            self.__warn_left_in_place(staging_dir_path)
            return
        file_count, entries = ExtractDispatch.__list_staged_output(staging_dir_path)
        try:
            shutil.rmtree(staging_dir_path)
        except OSError:
            self.logger.exception("Failed to remove staging dir {}".format(staging_dir_path))
            return
        self.logger.warning(
            "Discarded partial extraction output of {}: removed {} file(s) {} from staging dir {}".format(
                archive_path, file_count, entries, staging_dir_path
            )
        )

    @staticmethod
    def __list_staged_output(staging_dir_path: str):
        """
        (file count, sorted top-level entry names) of what is under staging_dir_path
        """
        entries = sorted(entry.name for entry in os.scandir(staging_dir_path))
        file_count = sum(len(files) for _, _, files in os.walk(staging_dir_path))
        return file_count, entries

    def __remove_task_staging(self, task: "_Task"):
        """
        Remove the task's staging tree (<staging root>/<root name>) and the
        staging root itself once it is empty. Called after every task, whether
        it completed or failed; anything still in there is partial by definition.
        """
        task_staging_path = os.path.join(self.__staging_root_path, task.root_name)
        try:
            # shutil.rmtree refuses a path that is itself a symlink but follows
            # a symlinked parent, so each path is tested first (D-26)
            if os.path.isdir(task_staging_path):
                if self.__is_contained(task_staging_path):
                    shutil.rmtree(task_staging_path)
                else:
                    self.__warn_left_in_place(task_staging_path)
            if os.path.isdir(self.__staging_root_path) and not os.listdir(self.__staging_root_path):
                if self.__is_contained(self.__staging_root_path):
                    os.rmdir(self.__staging_root_path)
                else:
                    self.__warn_left_in_place(self.__staging_root_path)
        except OSError:
            self.logger.exception("Failed to clean up staging dir {}".format(task_staging_path))

    def __warn_left_in_place(self, path: str):
        # Whatever the archive tool wrote through a link stays where it is;
        # nothing outside the extraction folder is deleted to tidy up
        self.logger.warning(
            "Leaving '{}' in place: it resolves outside the extraction folder".format(sanitize_log_value(path))
        )

    def __remove_stale_staging(self):
        """
        Startup hygiene: a staging root that survived a restart means an
        extraction was interrupted mid-write. Its contents are partial by
        definition and the archives are still in place, so delete it.
        """
        if not os.path.isdir(self.__staging_root_path):
            return
        self.logger.warning(
            "Removing stale extraction staging dir {} left by an interrupted extraction; "
            "its contents are partial and the archives remain in place to be re-extracted".format(
                self.__staging_root_path
            )
        )
        try:
            shutil.rmtree(self.__staging_root_path)
        except OSError:
            self.logger.exception("Failed to remove stale staging dir {}".format(self.__staging_root_path))

    @staticmethod
    def __coalesce_extractions(task: _Task):
        """
        Remove duplicate extractions due to split files
        """
        # Filter out any rxx files for a split rar
        filtered_paths = []
        for archive_path, out_path, staging_path in task.archive_paths:
            file_ext = os.path.splitext(os.path.basename(archive_path))[1]
            if not re.match(r"^\.r\d{2,}$", file_ext):
                filtered_paths.append((archive_path, out_path, staging_path))
        task.archive_paths = filtered_paths
