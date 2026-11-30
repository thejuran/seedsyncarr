import logging
import os
import re
import stat
from typing import List, Optional, Tuple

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
    """
    def __init__(self, local_path: str):
        self.__staging_root = os.path.join(local_path, Constants.TRANSFER_STAGING_DIR_NAME)
        self.logger = logging.getLogger("StagedScanner")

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
            return [], None, None
        except OSError:
            self.logger.exception("Could not stat the transfer staging folder")
            raise ScannerError(Localization.Error.LOCAL_SERVER_SCAN, recoverable=False)
        if not stat.S_ISDIR(root_stat.st_mode):
            return [], None, None

        result: List[SystemFile] = []
        try:
            with os.scandir(self.__staging_root) as entries:
                record_dirs = [
                    (entry.name, entry.path) for entry in entries
                    if is_record_id(entry.name) and entry.is_dir(follow_symlinks=False)
                ]
            record_dirs.sort()
            for record_id, record_path in record_dirs:
                scanner = SystemScanner(record_path)
                scanner.set_lftp_temp_suffix(Constants.LFTP_TEMP_FILE_SUFFIX)
                try:
                    children = scanner.scan()
                except SystemScannerError:
                    if not os.path.lexists(record_path):
                        # Published or deleted between listing and scanning
                        continue
                    raise
                root = SystemFile(record_id, sum(child.size for child in children), True)
                for child in children:
                    root.add_child(child)
                result.append(root)
        except (SystemScannerError, OSError):
            self.logger.exception("Caught error scanning the transfer staging folder")
            raise ScannerError(Localization.Error.LOCAL_SERVER_SCAN, recoverable=False)

        return result, None, None
