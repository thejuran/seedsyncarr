import logging
import os
import re
import stat
from typing import List, NoReturn, Optional, Set, Tuple

from .scanner_process import IScanner, ScannerError
from common import overrides, Localization, Constants
from system import SystemScanner, SystemFile, SystemScannerError

# A transfer record id: exactly 32 lowercase hex characters. Anything else in
# the staging folder (probe folders, stray files) is not a staged transfer.
RECORD_ID_PATTERN = re.compile(r"^[0-9a-f]{32}$")


def is_record_id(value) -> bool:
    return isinstance(value, str) and RECORD_ID_PATTERN.fullmatch(value) is not None


class StagedScanner(IScanner):
    """
    Scanner for the transfer staging folder
    (<local_path>/.seedsyncarr-transferring/<record id>/).

    Each returned root SystemFile is named by a record id; its children are
    what that record's staging folder holds (normally one child: the release).
    lftp temp and status files are resolved to the real names and sizes.

    Staged data is reported only through this scanner and never mixes with
    the local listing, so it can drive progress without ever looking like a
    file in the downloads folder.

    A record folder that vanished between listing and scanning is skipped, and
    one that cannot be read is left out of that scan and reported once per
    folder and kind of error. The scanner never stops the service: its data is
    for display only, and the publisher and the ownership rules read staging
    through their own trusted chain, so an unreadable staging root is a failed
    scan that is tried again at the next interval.
    """
    def __init__(self, local_path: str):
        self.__staging_root = os.path.join(local_path, Constants.TRANSFER_STAGING_DIR_NAME)
        self.logger = logging.getLogger("StagedScanner")
        # (record id, exception type name) pairs already reported at WARNING
        self.__reported_folder_errors: Set[Tuple[str, str]] = set()
        # Exception type name of the root failure already reported at ERROR
        self.__reported_root_error: Optional[str] = None

    @overrides(IScanner)
    def set_base_logger(self, base_logger: logging.Logger):
        self.logger = base_logger.getChild("StagedScanner")

    @overrides(IScanner)
    def scan(self) -> Tuple[List[SystemFile], Optional[int], Optional[int]]:
        # A missing staging root (or one replaced by a symbolic link) means
        # nothing is staged; it is not a scan failure.
        try:
            root_stat = os.lstat(self.__staging_root)
        except FileNotFoundError:
            self.__reported_root_error = None
            return [], None, None
        except OSError as e:
            self.__root_failed(e)
        if not stat.S_ISDIR(root_stat.st_mode):
            self.__reported_root_error = None
            return [], None, None

        # Collect the record folders first; the per-folder scans run after the
        # root listing is closed, so an error there never fails the listing.
        record_dirs: List[Tuple[str, str]] = []
        try:
            with os.scandir(self.__staging_root) as entries:
                for entry in entries:
                    if not is_record_id(entry.name):
                        continue
                    try:
                        is_dir = entry.is_dir(follow_symlinks=False)
                    except OSError as e:
                        self.__folder_failed(entry.name, e)
                        continue
                    if is_dir:
                        record_dirs.append((entry.name, entry.path))
        except FileNotFoundError:
            # Removed between the first check and the listing
            self.__reported_root_error = None
            return [], None, None
        except OSError as e:
            self.__root_failed(e)
        self.__reported_root_error = None

        record_dirs.sort()
        result: List[SystemFile] = []
        for record_id, record_path in record_dirs:
            try:
                scanner = SystemScanner(record_path)
                scanner.set_lftp_temp_suffix(Constants.LFTP_TEMP_FILE_SUFFIX)
                children = scanner.scan()
                root = SystemFile(record_id, sum(child.size for child in children), True)
                for child in children:
                    root.add_child(child)
            except (SystemScannerError, FileNotFoundError, NotADirectoryError) as e:
                if not os.path.lexists(record_path):
                    # Published or deleted between listing and scanning
                    self.logger.debug("Staging folder {} is gone; skipped".format(record_id))
                    continue
                self.__folder_failed(record_id, e)
                continue
            except OSError as e:
                self.__folder_failed(record_id, e)
                continue
            self.__folder_recovered(record_id)
            result.append(root)

        return result, None, None

    def __folder_failed(self, record_id: str, error: Exception):
        # The exception text carries the full path, so only its type is logged
        key = (record_id, type(error).__name__)
        message = "Staging folder {} could not be read ({}); left out of the scan".format(*key)
        if key in self.__reported_folder_errors:
            self.logger.debug(message)
        else:
            self.__reported_folder_errors.add(key)
            self.logger.warning(message)

    def __folder_recovered(self, record_id: str):
        self.__reported_folder_errors = {
            key for key in self.__reported_folder_errors if key[0] != record_id
        }

    def __root_failed(self, error: Exception) -> NoReturn:
        error_type = type(error).__name__
        message = "The transfer staging folder could not be read ({}); " \
                  "the staged scan failed and is tried again".format(error_type)
        if self.__reported_root_error == error_type:
            self.logger.debug(message)
        else:
            self.__reported_root_error = error_type
            self.logger.error(message)
        raise ScannerError(Localization.Error.LOCAL_SERVER_SCAN, recoverable=True)
