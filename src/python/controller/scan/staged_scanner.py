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


# Name of the extra root that lists the record folders a scan could not read
# (its children are named by their record ids). It starts with a dot, so it
# can never be a record id and never be taken for a record's root.
UNREAD_ROOT_NAME = ".unread"

# Marker kept in place of an exception type name while the staging root is
# missing; no exception type name can equal it.
_ROOT_MISSING = "<missing>"

# How a record folder whose listing failed was found by os.lstat
_FOLDER_ABSENT = "absent"
_FOLDER_REPLACED = "replaced"
_FOLDER_UNREAD = "unread"

# What a look at the staging root during a scan found
_ROOT_SAME = "same"
_ROOT_GONE = "gone"
_ROOT_OTHER = "other"

_IDENTITY_CHANGED_TEXT = (
    "The transfer staging folder changed identity during a scan (its device or inode number is "
    "different); the staged scan is tried again and staged data is kept. If this keeps happening, "
    "the downloads folder may be on storage that does not keep stable file identities, for example "
    "a CIFS share mounted with noserverino or some FUSE filesystems; see the transfer staging notes "
    "in docs/CONFIGURATION.md"
)


def is_record_id(value) -> bool:
    return isinstance(value, str) and RECORD_ID_PATTERN.fullmatch(value) is not None


class StagedScanner(IScanner):
    """
    Scanner for the transfer staging folder
    (<local_path>/.seedsyncarr-transferring/<record id>/).

    Each returned root SystemFile is named by a record id; its children are
    what that record's staging folder holds (normally one child: the release).
    lftp temp and status files are resolved to the real names and sizes.
    Symbolic links inside a record folder are listed as entries with their
    own size and are never followed, so a link in a staged release cannot
    make the scan read outside the staging folder or loop (D-59); the
    publisher refuses such a release by its own check.

    Staged data is reported only through this scanner and never mixes with
    the local listing, so it can drive progress without ever looking like a
    file in the downloads folder.

    A missing staging root (or one that is not a directory) says nothing
    about the staged transfers: under D-55 it is the sign of an unmounted or
    locked share, so it is a failed scan that is tried again, never an empty
    listing. A record folder that vanished between listing and scanning, or
    was replaced by something that is not a directory, is left out, but its
    absence is trusted only while the staging root is still the directory the
    scan started on (same device and inode). A root that went away or was
    replaced during the scan is a failed scan like a missing one (D-55: a
    share that drops in the middle of a scan says nothing about the staged
    transfers). The root is looked at before a folder is taken as gone and
    once before a good result is returned; a root that goes away and is back
    as the same directory between two looks is not seen. A root that is
    a directory with another device or inode number is reported once per
    episode at WARNING, because on storage without stable inode numbers it is
    the only sign of why interrupted transfers do not resume (D-61); a root
    that is gone or is not a directory stays at DEBUG. A record
    folder that still exists but cannot be read is reported as unread (under
    the reserved root UNREAD_ROOT_NAME), so that its last listing is kept and
    the transfer is not queued again; each is reported once per folder and
    kind of error. The scanner never stops the service: its data is for
    display only, and the publisher and the ownership rules read staging
    through their own trusted chain, so an unreadable staging root is a failed
    scan that is tried again at the next interval.
    """
    def __init__(self, local_path: str):
        self.__staging_root = os.path.join(local_path, Constants.TRANSFER_STAGING_DIR_NAME)
        self.logger = logging.getLogger("StagedScanner")
        # (record id, exception type name) pairs already reported at WARNING
        self.__reported_folder_errors: Set[Tuple[str, str]] = set()
        # Exception type name of the root failure already reported at ERROR,
        # or _ROOT_MISSING while a missing root has been reported at DEBUG
        self.__reported_root_error: Optional[str] = None
        # Whether a root with another identity has been reported at WARNING
        # since the last scan that returned a good result
        self.__reported_identity_change = False

    @overrides(IScanner)
    def set_base_logger(self, base_logger: logging.Logger):
        self.logger = base_logger.getChild("StagedScanner")

    @overrides(IScanner)
    def scan(self) -> Tuple[List[SystemFile], Optional[int], Optional[int]]:
        # A missing staging root (or one replaced by a symbolic link or a
        # file) says nothing about the staged transfers (D-55: an unmounted or
        # locked share): the scan failed and is tried again, and the last
        # listing is kept. A record folder that cannot be read is reported as
        # unread, never left out silently.
        try:
            root_stat = os.lstat(self.__staging_root)
        except FileNotFoundError:
            self.__root_unavailable()
        except OSError as e:
            self.__root_failed(e)
        if not stat.S_ISDIR(root_stat.st_mode):
            self.__root_unavailable()
        root_identity = (root_stat.st_dev, root_stat.st_ino)

        # Collect the record folders first; the per-folder scans run after the
        # root listing is closed, so an error there never fails the listing.
        record_dirs: List[Tuple[str, str]] = []
        unread: Set[str] = set()
        try:
            with os.scandir(self.__staging_root) as entries:
                for entry in entries:
                    if not is_record_id(entry.name):
                        continue
                    try:
                        is_dir = entry.is_dir(follow_symlinks=False)
                    except OSError as e:
                        if self.__classify_failed_folder(entry.name, entry.path, e,
                                                         root_identity) == _FOLDER_UNREAD:
                            unread.add(entry.name)
                        continue
                    if is_dir:
                        record_dirs.append((entry.name, entry.path))
        except FileNotFoundError:
            # Removed between the first check and the listing
            self.__root_unavailable()
        except OSError as e:
            self.__root_failed(e)
        self.__reported_root_error = None

        record_dirs.sort()
        result: List[SystemFile] = []
        for record_id, record_path in record_dirs:
            try:
                scanner = SystemScanner(record_path)
                scanner.set_follow_symlinks(False)
                scanner.set_lftp_temp_suffix(Constants.LFTP_TEMP_FILE_SUFFIX)
                children = scanner.scan()
                root = SystemFile(record_id, sum(child.size for child in children), True)
                for child in children:
                    root.add_child(child)
            except (SystemScannerError, OSError) as e:
                if self.__classify_failed_folder(record_id, record_path, e,
                                                 root_identity) == _FOLDER_UNREAD:
                    unread.add(record_id)
                continue
            self.__folder_recovered(record_id)
            result.append(root)

        # SystemScanner skips entries that vanish while it reads a folder, so a
        # folder scan can come back empty without an error when the root went
        # away under it; only a look at the root itself shows that.
        self.__check_root(root_identity)

        if unread:
            marker = SystemFile(UNREAD_ROOT_NAME, 0, True)
            for record_id in sorted(unread):
                marker.add_child(SystemFile(record_id, 0, True))
            result.append(marker)
        self.__reported_identity_change = False
        return result, None, None

    def __classify_failed_folder(self, record_id: str, record_path: str, error: Exception,
                                 root_identity: Tuple[int, int]) -> str:
        """Tell a record folder that is gone from one that could not be read.

        Only an os.lstat that confirms the absence (FileNotFoundError or
        NotADirectoryError) means gone; a path that is no longer a directory
        was replaced and is left out; anything else, including a permission
        or traversal error, means the folder is unread. Absence is trusted
        only while the staging root is still the directory the scan started
        on: with the root gone, os.lstat of every record folder answers
        FileNotFoundError (or NotADirectoryError when the root became a
        file), which is not a sign of a published or deleted folder.
        """
        try:
            folder_stat = os.lstat(record_path)
        except (FileNotFoundError, NotADirectoryError):
            self.__check_root(root_identity)
            # Published or deleted between listing and scanning
            self.logger.debug("Staging folder {} is gone; skipped".format(record_id))
            return _FOLDER_ABSENT
        except OSError:
            self.__folder_failed(record_id, error, unread=True)
            return _FOLDER_UNREAD
        if not stat.S_ISDIR(folder_stat.st_mode):
            self.__folder_failed(record_id, error, unread=False)
            return _FOLDER_REPLACED
        self.__folder_failed(record_id, error, unread=True)
        return _FOLDER_UNREAD

    def __folder_failed(self, record_id: str, error: Exception, unread: bool):
        # The exception text carries the full path, so only its type is logged
        key = (record_id, type(error).__name__)
        outcome = "reported as unread" if unread else "left out of the scan"
        message = "Staging folder {} could not be read ({}); {}".format(key[0], key[1], outcome)
        if key in self.__reported_folder_errors:
            self.logger.debug(message)
        else:
            self.__reported_folder_errors.add(key)
            self.logger.warning(message)

    def __folder_recovered(self, record_id: str):
        self.__reported_folder_errors = {
            key for key in self.__reported_folder_errors if key[0] != record_id
        }

    def __root_state(self, root_identity: Tuple[int, int]) -> str:
        # Whether the staging root is still the directory the scan started on
        # (_ROOT_SAME), is gone or not a directory (_ROOT_GONE), or is a
        # directory with another device or inode (_ROOT_OTHER)
        try:
            root_stat = os.lstat(self.__staging_root)
        except OSError:
            return _ROOT_GONE
        if not stat.S_ISDIR(root_stat.st_mode):
            return _ROOT_GONE
        if (root_stat.st_dev, root_stat.st_ino) != root_identity:
            return _ROOT_OTHER
        return _ROOT_SAME

    def __check_root(self, root_identity: Tuple[int, int]):
        # Fails the scan unless the staging root is still the directory the
        # scan started on
        state = self.__root_state(root_identity)
        if state == _ROOT_GONE:
            self.__root_unavailable()
        if state == _ROOT_OTHER:
            self.__root_identity_changed()

    def __root_identity_changed(self) -> NoReturn:
        # Once per episode at WARNING, without the path or the numbers; an
        # episode ends with a scan that returns a good result.
        if self.__reported_identity_change:
            self.logger.debug(_IDENTITY_CHANGED_TEXT)
        else:
            self.__reported_identity_change = True
            self.logger.warning(_IDENTITY_CHANGED_TEXT)
        raise ScannerError(Localization.Error.LOCAL_SERVER_SCAN, recoverable=True)

    def __root_unavailable(self) -> NoReturn:
        # A missing root is normal on a fresh install: DEBUG only, once per
        # change of condition, and without the path.
        if self.__reported_root_error != _ROOT_MISSING:
            self.__reported_root_error = _ROOT_MISSING
            self.logger.debug("The transfer staging folder is not there; the staged scan is tried "
                              "again and the last listing is kept")
        raise ScannerError(Localization.Error.LOCAL_SERVER_SCAN, recoverable=True)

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
