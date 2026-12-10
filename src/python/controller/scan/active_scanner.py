import logging
import os
import stat
from typing import Dict, Hashable, List, Optional, Tuple, Union
import multiprocessing
import queue

from .scanner_process import IScanner
from .staged_scanner import is_record_id
from common import overrides, Constants
from system import SystemScanner, SystemScannerError, SystemFile

# An active entry is either a plain name, scanned in the downloads folder
# (e.g. an extraction), or a (name, record_id) pair for a running transfer,
# scanned in that transfer's staging folder.
ActiveEntry = Union[str, Tuple[str, str]]

class ActiveScanner(IScanner):
    """
    Scanner implementation to scan the active files only
    A caller sets the names of the active files that need to be scanned.
    A multiprocessing.Queue is used to store the names because the set and scan
    methods are called by different processes.

    A (name, record_id) entry is scanned at
    <local_path>/.seedsyncarr-transferring/<record_id>/<name> and reported
    under <name>. A same-named item in the downloads folder is never reported
    as the progress of a staged transfer. Symbolic links are never followed
    in a staging folder, and a staging root or record folder that is a link
    is a miss (D-59).
    """
    def __init__(self, local_path: str, use_temp_file: bool = False):
        self.__local_path = local_path
        self.__use_temp_file = use_temp_file
        self.__scanner = SystemScanner(local_path)
        if use_temp_file:
            # Resolve '<name>.lftp' to '<name>' like the local scanner does.
            # Without this, every temp-file download misses its final name on
            # every scan and warns at 1 Hz for the whole transfer (incident
            # 2026-08-22: ~172k 'Path does not exist' lines/day).
            self.__scanner.set_lftp_temp_suffix(Constants.LFTP_TEMP_FILE_SUFFIX)
        self.__active_files_queue = multiprocessing.Queue()
        self.__active_files = []  # latest state
        # Consecutive scan misses per active file name. First miss warns,
        # further misses log at debug so a transiently- or never-resolvable
        # entry cannot spam the log once per scan interval.
        self.__miss_counts: Dict[Hashable, int] = {}
        self.logger = logging.getLogger(self.__class__.__name__)

    @overrides(IScanner)
    def set_base_logger(self, base_logger: logging.Logger):
        self.logger = base_logger.getChild(self.__class__.__name__)

    def set_active_files(self, file_names: List[ActiveEntry]):
        """
        Set the list of active entries. Only these files will be scanned.
        Each entry is a name (scanned in the downloads folder) or a
        (name, record_id) pair (scanned in the record's staging folder).
        """
        self.__active_files_queue.put(file_names)

    @overrides(IScanner)
    def scan(self) -> Tuple[List[SystemFile], Optional[int], Optional[int]]:
        # Grab the latest list of active files, if any
        try:
            while True:
                self.__active_files = self.__active_files_queue.get(block=False)
        except queue.Empty:
            pass

        # Drop miss counters for entries no longer active so the backoff state
        # cannot grow unbounded and a re-activated entry warns afresh
        active_set = {self.__entry_key(entry) for entry in self.__active_files}
        for key in list(self.__miss_counts.keys()):
            if key not in active_set:
                del self.__miss_counts[key]

        # Do the scan
        result = []
        for entry in self.__active_files:
            key = self.__entry_key(entry)
            try:
                if isinstance(entry, str):
                    result.append(self.__scanner.scan_single(entry))
                else:
                    result.append(self.__scan_staged(entry))
                self.__miss_counts.pop(key, None)
            except SystemScannerError as ex:
                # File may have been deleted, or (with temp files) not exist
                # under its final name yet. Warn once per entry, then back off
                # to debug until it resolves or leaves the active list.
                misses = self.__miss_counts.get(key, 0)
                if misses == 0:
                    self.logger.warning(str(ex))
                else:
                    self.logger.debug(str(ex))
                self.__miss_counts[key] = misses + 1
        # Capacity is irrelevant for the active scanner; return None per IScanner contract.
        return result, None, None

    @staticmethod
    def __entry_key(entry: ActiveEntry) -> Hashable:
        return entry if isinstance(entry, str) else tuple(entry)

    def __scan_staged(self, entry: Tuple[str, str]) -> SystemFile:
        """
        Scan a running transfer inside its staging folder and report it under
        its root name. Raises SystemScannerError for an invalid entry or a
        missing path; there is no fallback to the downloads folder.
        """
        if not isinstance(entry, (tuple, list)) or len(entry) != 2:
            raise SystemScannerError("Invalid active entry {!r}".format(entry))
        name, record_id = entry
        if not is_record_id(record_id):
            raise SystemScannerError("Invalid transfer record id for {!r}".format(name))
        if not isinstance(name, str) or not name or name in (".", "..") \
                or os.sep in name or (os.altsep and os.altsep in name):
            raise SystemScannerError("Invalid staged entry name {!r}".format(name))
        staging_root = os.path.join(self.__local_path, Constants.TRANSFER_STAGING_DIR_NAME)
        staging_dir = os.path.join(staging_root, record_id)
        # A link in a parent folder would still be followed by the operating
        # system, so both parents must be real directories (os.lstat does not
        # follow a link, and a link is not a directory for it).
        for folder in (staging_root, staging_dir):
            try:
                folder_stat = os.lstat(folder)
            except OSError:
                raise SystemScannerError("Staging folder of {!r} does not exist".format(name))
            if not stat.S_ISDIR(folder_stat.st_mode):
                raise SystemScannerError("Staging folder of {!r} is not a directory".format(name))
        scanner = SystemScanner(staging_dir)
        scanner.set_follow_symlinks(False)
        if self.__use_temp_file:
            scanner.set_lftp_temp_suffix(Constants.LFTP_TEMP_FILE_SUFFIX)
        found = scanner.scan_single(name)
        if found.name == name:
            return found
        renamed = SystemFile(name, found.size, found.is_dir,
                             time_created=found.timestamp_created,
                             time_modified=found.timestamp_modified)
        for child in found.children:
            renamed.add_child(child)
        return renamed
