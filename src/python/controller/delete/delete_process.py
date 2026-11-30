import os
import re
import shlex
import stat
import shutil
from typing import Optional

from common import AppOneShotProcess, sanitize_log_value
from ssh import Sshcp, SshcpError

# A transfer record id: exactly 32 lowercase hex characters (uuid4().hex).
STAGED_RECORD_ID_PATTERN = re.compile(r"[0-9a-f]{32}")


def is_valid_staged_record_id(record_id) -> bool:
    return isinstance(record_id, str) and STAGED_RECORD_ID_PATTERN.fullmatch(record_id) is not None


class DeleteLocalProcess(AppOneShotProcess):
    def __init__(self, local_path: str, file_name: str):
        super().__init__(name=self.__class__.__name__)
        self.__local_path = local_path
        self.__file_name = file_name

    def run_once(self):
        file_path = os.path.join(self.__local_path, self.__file_name)
        self.logger.debug("Deleting local file {}".format(self.__file_name))
        if not os.path.exists(file_path):
            self.logger.error("Failed to delete non-existing file: {}".format(file_path))
        else:
            if os.path.isfile(file_path):
                os.remove(file_path)
            else:
                try:
                    shutil.rmtree(file_path)
                except OSError:
                    self.logger.exception(
                        "Failed to delete local directory: %s",
                        sanitize_log_value(self.__file_name)
                    )

class DeleteRemoteProcess(AppOneShotProcess):
    def __init__(self,
                 remote_address: str,
                 remote_username: str,
                 remote_password: Optional[str],
                 remote_port: int,
                 remote_path: str,
                 file_name: str):
        super().__init__(name=self.__class__.__name__)
        self.__remote_path = remote_path
        self.__file_name = file_name
        self.__ssh = Sshcp(host=remote_address,
                           port=remote_port,
                           user=remote_username,
                           password=remote_password)

    def run_once(self):
        self.__ssh.set_base_logger(self.logger)
        file_path = os.path.join(self.__remote_path, self.__file_name)
        self.logger.debug("Deleting remote file {}".format(self.__file_name))
        try:
            out = self.__ssh.shell("rm -rf {}".format(shlex.quote(file_path)))
            self.logger.debug("Remote delete output: {}".format(out.decode()))
        except SshcpError:
            self.logger.exception("Exception while deleting remote file")


class DeleteStagedProcess(AppOneShotProcess):
    """
    Deletes one transfer's staging folder, <staging_root>/<record_id>, and
    nothing else.

    The path is built from the staging root and a validated record id only;
    a file name never enters it, so a same-named item in the downloads folder
    (a collision destination) is out of reach. Do not merge this class with
    DeleteLocalProcess, which joins the downloads folder and a file name.

    The removal runs relative to an open descriptor of the staging root
    (opened without following a link), so swapping the root for a link after
    the check cannot redirect it, and links inside the staged tree are
    removed as links, never followed.
    """
    def __init__(self, staging_root: str, record_id: str):
        super().__init__(name=self.__class__.__name__)
        self.__staging_root = staging_root
        self.__record_id = record_id

    def run_once(self):
        record_id = self.__record_id
        if not is_valid_staged_record_id(record_id):
            self.logger.error("Refusing to delete staged copy: invalid record id")
            return

        try:
            root_fd = os.open(self.__staging_root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        except OSError:
            self.logger.error("Refusing to delete staged copy %s: staging folder unavailable", record_id)
            return

        try:
            try:
                record_stat = os.lstat(record_id, dir_fd=root_fd)
            except FileNotFoundError:
                self.logger.info("Staged copy %s already gone", record_id)
                return
            except OSError:
                self.logger.exception("Failed to inspect staged copy %s", record_id)
                return
            if not stat.S_ISDIR(record_stat.st_mode):
                self.logger.error("Refusing to delete staged copy %s: not a folder", record_id)
                return

            real_root = os.path.realpath(self.__staging_root)
            real_record = os.path.realpath(os.path.join(self.__staging_root, record_id))
            if os.path.commonpath([real_root, real_record]) != real_root or real_record == real_root:
                self.logger.error("Refusing to delete staged copy %s: outside the staging folder", record_id)
                return

            self.logger.debug("Deleting staged copy %s", record_id)
            try:
                shutil.rmtree(record_id, dir_fd=root_fd)
            except OSError:
                self.logger.exception("Failed to delete staged copy %s", record_id)
        finally:
            os.close(root_fd)
