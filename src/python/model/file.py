from datetime import datetime
from enum import Enum
from typing import Optional, List
import copy
import os

class ModelFile:
    """
    Represents a file or directory

    The information in this object may be inconsistent. E.g. the size of a directory
    may not match the sum of its children. This is allowed as a source may have
    updated only certain levels in the hierarchy. Specifically for this example,
    an Lftp status provides local sizes for a downloading directory but not its
    children.

    Thread-safety: ModelFile objects become immutable once frozen via freeze().
    After freezing, all setter operations will raise an error. This allows
    safe sharing of file references across threads without deep copying.
    """
    class State(Enum):
        DEFAULT = 0
        DOWNLOADING = 1
        QUEUED = 2
        DOWNLOADED = 3
        DELETED = 4
        EXTRACTING = 5
        EXTRACTED = 6
        HELD = 7

    class ImportStatus(Enum):
        NONE = 0                    # Not tracked by *arr / no import detected
        IMPORTED = 1                # Imported by Sonarr/Radarr

    def __init__(self, name: str, is_dir: bool):
        self.__name = name  # file or folder name
        self.__is_dir = is_dir  # True if this is a dir, False if file
        self.__state = ModelFile.State.DEFAULT  # status
        self.__remote_size = None  # remote size in bytes, None if file does not exist
        self.__local_size = None  # local size in bytes, None if file does not exist
        self.__transferred_size = None  # transferred size in bytes, None if file does not exist
        self.__downloading_speed = None  # in bytes / sec, None if not downloading
        self.__eta = None  # est. time remaining in seconds, None if not available
        self.__is_extractable = False  # whether file is an archive or dir contains archives
        self.__local_created_timestamp = None
        self.__local_modified_timestamp = None
        self.__remote_created_timestamp = None
        self.__remote_modified_timestamp = None
        # timestamp of the latest update
        # Note: timestamp is not part of equality operator
        self.__update_timestamp = datetime.now()
        self.__children = []  # children files
        self.__parent = None  # direct predecessor
        self.__frozen = False  # immutability flag
        self.__import_status = ModelFile.ImportStatus.NONE
        self.__hold_reason: Optional[str] = None
        self.__staged_reason: Optional[str] = None  # why a staged transfer is held
        self.__staged_size: Optional[int] = None  # bytes of staged data, None if unknown
        self.__staged_stopped: Optional[bool] = None  # None when there is no staging record
        self.__has_staged_copy = False  # True when a staged copy is retained

    @property
    def is_frozen(self) -> bool:
        """Returns True if this file is frozen (immutable)"""
        return self.__frozen

    def freeze(self):
        """
        Freeze this file and all its children, making them immutable.
        This method is idempotent - calling it multiple times has no additional effect.
        After freezing, any attempt to modify the file will raise an error.
        """
        if self.__frozen:
            return  # Already frozen
        self.__frozen = True
        # Recursively freeze all children
        for child in self.__children:
            child.freeze()

    def _unfreeze(self):
        """Internal: unfreeze this file for copy-then-modify patterns. Not part of the public API."""
        self.__frozen = False

    def _set_parent(self, parent: Optional["ModelFile"]):
        """Internal: reparent this file after a shallow copy. Not part of the public API."""
        self.__parent = parent

    def _check_frozen(self):
        """Raises an error if the file is frozen"""
        if self.__frozen:
            raise ValueError("Cannot modify frozen ModelFile '{}'".format(self.__name))

    def __eq__(self, other):
        # disregard in comparisons:
        #   timestamp: we don't care about it
        #   parent: semantics are to check self and children only
        #   children: check these manually for easier debugging
        #   frozen: immutability flag doesn't affect equality
        ka = set(self.__dict__).difference({
            "_ModelFile__update_timestamp",
            "_ModelFile__parent",
            "_ModelFile__children",
            "_ModelFile__frozen"
        })
        kb = set(other.__dict__).difference({
            "_ModelFile__update_timestamp",
            "_ModelFile__parent",
            "_ModelFile__children",
            "_ModelFile__frozen"
        })
        # Check self properties
        if ka != kb:
            return False
        if not all(self.__dict__[k] == other.__dict__[k] for k in ka):
            return False

        # Check children's properties
        if len(self.__children) != len(other.__children):
            return False
        my_children_dict = {f.name: f for f in self.__children}
        other_children_dict = {f.name: f for f in other.__children}
        if my_children_dict.keys() != other_children_dict.keys():
            return False
        for name in my_children_dict.keys():
            if my_children_dict[name] != other_children_dict[name]:
                return False

        return True

    def __repr__(self):
        return str(self.__dict__)

    @property
    def name(self) -> str: return self.__name

    @property
    def is_dir(self) -> bool: return self.__is_dir

    @property
    def state(self) -> State: return self.__state

    @state.setter
    def state(self, state: State):
        self._check_frozen()
        if not isinstance(state, ModelFile.State):
            raise TypeError
        self.__state = state

    @property
    def remote_size(self) -> Optional[int]: return self.__remote_size

    @remote_size.setter
    def remote_size(self, remote_size: Optional[int]):
        self._check_frozen()
        if isinstance(remote_size, int):
            if remote_size < 0:
                raise ValueError
            self.__remote_size = remote_size
        elif remote_size is None:
            self.__remote_size = remote_size
        else:
            raise TypeError

    @property
    def local_size(self) -> Optional[int]: return self.__local_size

    @local_size.setter
    def local_size(self, local_size: Optional[int]):
        self._check_frozen()
        if isinstance(local_size, int):
            if local_size < 0:
                raise ValueError
            self.__local_size = local_size
        elif local_size is None:
            self.__local_size = local_size
        else:
            raise TypeError

    @property
    def transferred_size(self) -> Optional[int]: return self.__transferred_size

    @transferred_size.setter
    def transferred_size(self, transferred_size: Optional[int]):
        self._check_frozen()
        if isinstance(transferred_size, int):
            if transferred_size < 0:
                raise ValueError
            self.__transferred_size = transferred_size
        elif transferred_size is None:
            self.__transferred_size = transferred_size
        else:
            raise TypeError

    @property
    def downloading_speed(self) -> Optional[int]: return self.__downloading_speed

    @downloading_speed.setter
    def downloading_speed(self, downloading_speed: Optional[int]):
        self._check_frozen()
        if isinstance(downloading_speed, int):
            if downloading_speed < 0:
                raise ValueError
            self.__downloading_speed = downloading_speed
        elif downloading_speed is None:
            self.__downloading_speed = downloading_speed
        else:
            raise TypeError

    @property
    def update_timestamp(self) -> datetime: return self.__update_timestamp

    @update_timestamp.setter
    def update_timestamp(self, update_timestamp: datetime):
        self._check_frozen()
        if not isinstance(update_timestamp, datetime):
            raise TypeError
        self.__update_timestamp = update_timestamp

    @property
    def eta(self) -> Optional[int]: return self.__eta

    @eta.setter
    def eta(self, eta: Optional[int]):
        self._check_frozen()
        if isinstance(eta, int):
            if eta < 0:
                raise ValueError
            self.__eta = eta
        elif eta is None:
            self.__eta = eta
        else:
            raise TypeError

    @property
    def is_extractable(self) -> bool: return self.__is_extractable

    @is_extractable.setter
    def is_extractable(self, is_extractable: bool):
        self._check_frozen()
        self.__is_extractable = is_extractable

    @property
    def import_status(self) -> "ModelFile.ImportStatus":
        return self.__import_status

    @import_status.setter
    def import_status(self, import_status: "ModelFile.ImportStatus"):
        self._check_frozen()
        if not isinstance(import_status, ModelFile.ImportStatus):
            raise TypeError
        self.__import_status = import_status

    @property
    def hold_reason(self) -> Optional[str]:
        """
        Reason code set by the controller while the completion gate holds an
        automatic transfer of this root (e.g. "still_downloading"), or None.
        Not persisted.
        """
        return self.__hold_reason

    @hold_reason.setter
    def hold_reason(self, hold_reason: Optional[str]):
        self._check_frozen()
        if hold_reason is not None and not isinstance(hold_reason, str):
            raise TypeError
        self.__hold_reason = hold_reason

    @property
    def staged_reason(self) -> Optional[str]:
        """
        Reason code explaining why this item is Held with its transfer in
        staging (e.g. "collision"), or None. Separate from hold_reason.
        """
        return self.__staged_reason

    @staged_reason.setter
    def staged_reason(self, staged_reason: Optional[str]):
        self._check_frozen()
        if staged_reason is not None and not isinstance(staged_reason, str):
            raise TypeError
        self.__staged_reason = staged_reason

    @property
    def staged_size(self) -> Optional[int]:
        """Size in bytes of this item's staged data, or None if unknown or absent"""
        return self.__staged_size

    @staged_size.setter
    def staged_size(self, staged_size: Optional[int]):
        self._check_frozen()
        if staged_size is not None:
            if isinstance(staged_size, bool) or not isinstance(staged_size, int):
                raise TypeError
            if staged_size < 0:
                raise ValueError("staged_size must not be negative")
        self.__staged_size = staged_size

    @property
    def staged_stopped(self) -> Optional[bool]:
        """
        True if the user stopped this item's staged transfer, False if it has a
        staging record but was not stopped by the user, None if there is no
        staging record.
        """
        return self.__staged_stopped

    @staged_stopped.setter
    def staged_stopped(self, staged_stopped: Optional[bool]):
        self._check_frozen()
        if staged_stopped is not None and not isinstance(staged_stopped, bool):
            raise TypeError
        self.__staged_stopped = staged_stopped

    @property
    def has_staged_copy(self) -> bool:
        """
        True when this item has a retained copy in staging, whether or not its
        size is known (see staged_size).
        """
        return self.__has_staged_copy

    @has_staged_copy.setter
    def has_staged_copy(self, has_staged_copy: bool):
        self._check_frozen()
        if not isinstance(has_staged_copy, bool):
            raise TypeError
        self.__has_staged_copy = has_staged_copy

    @property
    def local_created_timestamp(self) -> datetime: return self.__local_created_timestamp

    @local_created_timestamp.setter
    def local_created_timestamp(self, local_created_timestamp: datetime):
        self._check_frozen()
        if not isinstance(local_created_timestamp, datetime):
            raise TypeError
        self.__local_created_timestamp = local_created_timestamp

    @property
    def local_modified_timestamp(self) -> datetime: return self.__local_modified_timestamp

    @local_modified_timestamp.setter
    def local_modified_timestamp(self, local_modified_timestamp: datetime):
        self._check_frozen()
        if not isinstance(local_modified_timestamp, datetime):
            raise TypeError
        self.__local_modified_timestamp = local_modified_timestamp

    @property
    def remote_created_timestamp(self) -> datetime: return self.__remote_created_timestamp

    @remote_created_timestamp.setter
    def remote_created_timestamp(self, remote_created_timestamp: datetime):
        self._check_frozen()
        if not isinstance(remote_created_timestamp, datetime):
            raise TypeError
        self.__remote_created_timestamp = remote_created_timestamp

    @property
    def remote_modified_timestamp(self) -> datetime: return self.__remote_modified_timestamp

    @remote_modified_timestamp.setter
    def remote_modified_timestamp(self, remote_modified_timestamp: datetime):
        self._check_frozen()
        if not isinstance(remote_modified_timestamp, datetime):
            raise TypeError
        self.__remote_modified_timestamp = remote_modified_timestamp

    @property
    def full_path(self) -> str:
        """Full path including all predecessors"""
        if self.__parent:
            return os.path.join(self.__parent.full_path, self.name)
        return self.name

    def add_child(self, child_file: "ModelFile"):
        self._check_frozen()
        child_file._check_frozen()
        if not self.is_dir:
            raise TypeError("Cannot add child to a non-directory")
        if child_file is self:
            raise ValueError("Cannot add parent as a child")
        if child_file.name in (f.name for f in self.__children):
            raise ValueError("Cannot add child more than once")
        self.__children.append(child_file)
        child_file._set_parent(self)

    def get_children(self) -> List["ModelFile"]:
        return copy.copy(self.__children)

    def _replace_children(self, children: List["ModelFile"]):
        """Internal: replace children list after deep-copy reparenting. Not part of the public API."""
        self._check_frozen()
        self.__children = children

    @property
    def parent(self) -> Optional["ModelFile"]:
        return self.__parent
