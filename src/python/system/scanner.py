import os
import re
import stat
from typing import List
from datetime import datetime

from common import AppError
from .file import SystemFile

class SystemScannerError(AppError):
    """
    Exception indicating a bad config value
    """
    pass

class PseudoDirEntry:
    def __init__(self, name: str, path: str, is_dir: bool, stat):
        self.name = name
        self.path = path
        self._is_dir = is_dir
        self._stat = stat

    def is_dir(self):
        return self._is_dir

    def stat(self):
        return self._stat

class SystemScanner:
    """
    Scans system to generate list of files and sizes
    Children are returned in alphabetical order
    """
    __LFTP_STATUS_FILE_SUFFIX = ".lftp-pget-status"

    def __init__(self, path_to_scan: str):
        """
        :param path_to_scan: path to file or directory to scan
        """
        self.path_to_scan = path_to_scan
        self.exclude_prefixes = []
        self.exclude_suffixes = [SystemScanner.__LFTP_STATUS_FILE_SUFFIX]
        self.__lftp_temp_file_suffix = None
        self.__follow_symlinks = True

    def add_exclude_prefix(self, prefix: str):
        """
        Exclude files that begin with the given prefix
        """
        self.exclude_prefixes.append(prefix)

    def add_exclude_suffix(self, suffix: str):
        """
        Exclude files that end with the given suffix
        """
        self.exclude_suffixes.append(suffix)

    def set_lftp_temp_suffix(self, suffix: str):
        """
        Set the suffix used by LFTP temp files
        Scanner will ignore the suffix and show these files with their
        original name
        """
        self.__lftp_temp_file_suffix = suffix

    def set_follow_symlinks(self, follow: bool):
        """
        Set whether symbolic links are followed (the default is True)
        With False, a symbolic link is reported as one entry that is not a
        directory, with the size and times of the link itself; nothing behind
        it is listed, stat-ed or opened. The staging scans turn following off
        (D-59); the downloads-folder scan and the seedbox scan script keep the
        default.
        """
        self.__follow_symlinks = follow

    def scan(self) -> List[SystemFile]:
        """Scan the path and return a list of SystemFile objects.

        Raises:
            SystemScannerError: If the path does not exist or is not a directory.
        """
        if not self.__follow_symlinks:
            path_stat = SystemScanner.__lstat_or_none(self.path_to_scan)
            if path_stat is None:
                raise SystemScannerError("Path does not exist: {}".format(self.path_to_scan))
            if not stat.S_ISDIR(path_stat.st_mode):
                raise SystemScannerError("Path is not a directory: {}".format(self.path_to_scan))
            return self.__create_children(self.path_to_scan)
        if not os.path.exists(self.path_to_scan):
            raise SystemScannerError("Path does not exist: {}".format(self.path_to_scan))
        elif not os.path.isdir(self.path_to_scan):
            raise SystemScannerError("Path is not a directory: {}".format(self.path_to_scan))
        return self.__create_children(self.path_to_scan)

    def scan_single(self, name: str) -> SystemFile:
        """
        Scan a single file/dir
        """
        path = os.path.join(self.path_to_scan, name)
        temp_path = (path + self.__lftp_temp_file_suffix) if self.__lftp_temp_file_suffix else None

        if not self.__follow_symlinks:
            return self.__scan_single_no_follow(name, path, temp_path)

        if os.path.exists(path):
            # We're good to go
            pass
        elif temp_path and os.path.isfile(temp_path):
            # There's a temp file, use that
            path = temp_path
        else:
            raise SystemScannerError("Path does not exist: {}".format(path))

        return self.__create_system_file(
            PseudoDirEntry(
                name=name,
                path=path,
                is_dir=os.path.isdir(path),
                stat=os.stat(path)
            )
        )

    def __scan_single_no_follow(self, name: str, path: str, temp_path) -> SystemFile:
        path_stat = SystemScanner.__lstat_or_none(path)
        if path_stat is None and temp_path:
            temp_stat = SystemScanner.__lstat_or_none(temp_path)
            if temp_stat is not None and stat.S_ISREG(temp_stat.st_mode):
                path, path_stat = temp_path, temp_stat
        if path_stat is None:
            raise SystemScannerError("Path does not exist: {}".format(path))
        return self.__create_system_file(
            PseudoDirEntry(
                name=name,
                path=path,
                is_dir=stat.S_ISDIR(path_stat.st_mode),
                stat=path_stat
            )
        )

    @staticmethod
    def __lstat_or_none(path: str):
        # Like os.path.exists, an error while reading the path counts as absent
        try:
            return os.lstat(path)
        except (OSError, ValueError):
            return None

    def __entry_is_dir(self, entry) -> bool:
        if self.__follow_symlinks or isinstance(entry, PseudoDirEntry):
            return entry.is_dir()
        return entry.is_dir(follow_symlinks=False)

    def __entry_stat(self, entry):
        if self.__follow_symlinks or isinstance(entry, PseudoDirEntry):
            return entry.stat()
        return entry.stat(follow_symlinks=False)

    def __read_lftp_status(self, status_path: str):
        """
        The content of the lftp status file at status_path, or None when there
        is none. Without link following, only a regular file is read, and it
        is opened so that a link put in its place is refused as well.
        """
        if self.__follow_symlinks:
            if not os.path.isfile(status_path):
                return None
            with open(status_path, "r") as f:
                return f.read()
        status_stat = SystemScanner.__lstat_or_none(status_path)
        if status_stat is None or not stat.S_ISREG(status_stat.st_mode):
            return None
        fd = os.open(status_path, os.O_RDONLY | os.O_NOFOLLOW)
        try:
            f = os.fdopen(fd, "r")
        except BaseException:
            os.close(fd)
            raise
        with f:
            return f.read()

    def __create_system_file(self, entry) -> SystemFile:
        """
        Creates a system file from a DirEntry.

        Note:
             Strips out any characters not-supported in utf-8. This prevents problems
             in other systems.

        Args:
            entry: DirEntry object

        Returns:
            The SystemFile object
        """
        if self.__entry_is_dir(entry):
            sub_children = self.__create_children(entry.path)
            name = entry.name.encode('utf-8', 'surrogateescape').decode('utf-8', 'replace')
            size = sum(sub_child.size for sub_child in sub_children)
            time_created = None
            try:
                time_created = datetime.fromtimestamp(self.__entry_stat(entry).st_birthtime)
            except AttributeError:
                time_created = datetime.fromtimestamp(self.__entry_stat(entry).st_ctime)
            time_modified = datetime.fromtimestamp(self.__entry_stat(entry).st_mtime)
            sys_file = SystemFile(name,
                                  size,
                                  True,
                                  time_created=time_created,
                                  time_modified=time_modified)
            for sub_child in sub_children:
                sys_file.add_child(sub_child)
        else:
            file_size = self.__entry_stat(entry).st_size
            # Check if it's a partial lftp file, and if so, use the lftp
            # status to get the real file size
            lftp_status_file_path = entry.path + SystemScanner.__LFTP_STATUS_FILE_SUFFIX
            status = self.__read_lftp_status(lftp_status_file_path)
            if status is not None:
                file_size = SystemScanner._lftp_status_file_size(status)
            # Check to see if this is a lftp temp file, and if so, use the real name
            file_name = entry.name.encode('utf-8', 'surrogateescape').decode('utf-8', 'replace')
            if self.__lftp_temp_file_suffix is not None and \
                    file_name != self.__lftp_temp_file_suffix and \
                    file_name.endswith(self.__lftp_temp_file_suffix):
                file_name = file_name[:-len(self.__lftp_temp_file_suffix)]
            time_created = None
            try:
                time_created = datetime.fromtimestamp(self.__entry_stat(entry).st_birthtime)
            except AttributeError:
                time_created = datetime.fromtimestamp(self.__entry_stat(entry).st_ctime)
            time_modified = datetime.fromtimestamp(self.__entry_stat(entry).st_mtime)
            sys_file = SystemFile(file_name,
                                  file_size,
                                  False,
                                  time_created=time_created,
                                  time_modified=time_modified)
        return sys_file

    def __create_children(self, path: str) -> List[SystemFile]:
        children = []
        # Files may get deleted while scanning, ignore the error
        for entry in os.scandir(path):
            # Skip excluded entries
            skip = False
            for prefix in self.exclude_prefixes:
                if entry.name.startswith(prefix):
                    skip = True
            for suffix in self.exclude_suffixes:
                if entry.name.endswith(suffix):
                    skip = True
            if skip:
                continue

            try:
                sys_file = self.__create_system_file(entry)
            except FileNotFoundError:
                continue
            children.append(sys_file)
        children.sort(key=lambda fl: fl.name)
        return children

    @staticmethod
    def _lftp_status_file_size(status: str) -> int:
        """
        Returns the real file size as indicated by an lftp status content
        """
        size_pattern_m = re.compile(r"^size=(\d+)$")
        pos_pattern_m = re.compile(r"^\d+\.pos=(\d+)$")
        limit_pattern_m = re.compile(r"^\d+\.limit=(\d+)$")
        lines = [s.strip() for s in status.splitlines()]
        lines = list(filter(None, lines))  # remove blank lines
        if not lines:
            return 0

        empty_size = 0
        # First line should be a size
        result = size_pattern_m.search(lines[0])
        if not result:
            return 0
        total_size = int(result.group(1))
        lines.pop(0)
        while lines:
            # There should be pairs of lines
            if len(lines) < 2:
                return 0
            result_pos = pos_pattern_m.search(lines[0])
            result_limit = limit_pattern_m.search(lines[1])
            if not result_pos or not result_limit:
                return 0
            pos = int(result_pos.group(1))
            limit = int(result_limit.group(1))
            empty_size += limit - pos
            lines.pop(0)
            lines.pop(0)

        return total_size-empty_size
