import multiprocessing
import datetime
import time
import queue
from typing import Optional, List
import logging

from .dispatch import ExtractDispatch, ExtractStatus, ExtractListener, ExtractDispatchError
from common import overrides, AppProcess
from model import ModelFile

class ExtractStatusResult:
    def __init__(self, timestamp: datetime, statuses: List[ExtractStatus]):
        self.timestamp = timestamp
        self.statuses = statuses

class ExtractCompletedResult:
    """
    A completed extraction. Plain data, pickled across the multiprocessing
    queue: outputs and sources are lists of {"path", "size", "mtime_ns",
    "ino", "dev"} dicts (a source may carry the path alone), ownership_id is
    the record generation the request was submitted under and seq its
    request number.
    """
    def __init__(self, timestamp: datetime, name: str, is_dir: bool,
                 outputs: Optional[List[dict]] = None,
                 sources: Optional[List[dict]] = None,
                 ownership_id: Optional[str] = None,
                 seq: int = 0,
                 sources_complete: bool = False):
        self.timestamp = timestamp
        self.name = name
        self.is_dir = is_dir
        self.outputs = list(outputs) if outputs else []
        self.sources = list(sources) if sources else []
        self.ownership_id = ownership_id
        self.seq = seq
        self.sources_complete = sources_complete is True

class ExtractProcess(AppProcess):
    __DEFAULT_SLEEP_INTERVAL_IN_SECS = 0.5

    class __ExtractListener(ExtractListener):
        def __init__(self, logger: logging.Logger, completed_queue: multiprocessing.Queue,
                     closed_queue: multiprocessing.Queue):
            self.logger = logger
            self.completed_queue = completed_queue
            self.closed_queue = closed_queue

        def extract_completed(self, name: str, is_dir: bool, outputs=None, sources=None,
                              ownership_id=None, seq=0, sources_complete=False):
            self.logger.info("Extraction completed for {}".format(name))
            completed_result = ExtractCompletedResult(timestamp=datetime.datetime.now(),
                                                      name=name,
                                                      is_dir=is_dir,
                                                      outputs=outputs,
                                                      sources=sources,
                                                      ownership_id=ownership_id,
                                                      seq=seq,
                                                      sources_complete=sources_complete)
            self.completed_queue.put(completed_result)

        def extract_failed(self, name: str, is_dir: bool):
            self.logger.error("Extraction failed for {}".format(name))

        def extract_request_closed(self, seq: int) -> None:
            self.closed_queue.put(seq)

    def __init__(self, out_dir_path: str, local_path: str):
        super().__init__(name=self.__class__.__name__)
        self.__out_dir_path = out_dir_path
        self.__local_path = local_path
        self.__command_queue = multiprocessing.Queue()
        self.__status_result_queue = multiprocessing.Queue()
        self.__completed_result_queue = multiprocessing.Queue()
        # Request numbers that ended without a completion result. A queue of
        # its own, not a field of the status result: pop_latest_statuses keeps
        # only the newest status and drops the ones before it, so an outcome
        # carried in a status could be lost; and the completed queue is
        # consumed by code that marks every item on it as extracted.
        self.__closed_result_queue = multiprocessing.Queue()
        self.__dispatch = None

    @overrides(AppProcess)
    def run_init(self):
        # Create dispatch inside the process
        self.__dispatch = ExtractDispatch(out_dir_path=self.__out_dir_path,
                                          local_path=self.__local_path)

        # Add extract listener
        listener = ExtractProcess.__ExtractListener(
            logger=self.logger,
            completed_queue=self.__completed_result_queue,
            closed_queue=self.__closed_result_queue
        )
        self.__dispatch.add_listener(listener)

        # Start dispatch
        self.__dispatch.start()

    @overrides(AppProcess)
    def run_cleanup(self):
        self.__dispatch.stop()

    @overrides(AppProcess)
    def run_loop(self):
        # Forward all the extract commands
        try:
            while True:
                seq, file, ownership_id = self.__command_queue.get(block=False)
                try:
                    # The dispatcher itself reports a rejected or duplicate
                    # request as closed
                    self.__dispatch.extract(file, ownership_id=ownership_id, seq=seq)
                except ExtractDispatchError as e:
                    self.logger.warning(str(e))
        except queue.Empty:
            pass

        # Queue the latest status
        statuses = self.__dispatch.status()
        status_result = ExtractStatusResult(timestamp=datetime.datetime.now(),
                                            statuses=statuses)
        self.__status_result_queue.put(status_result)

        time.sleep(ExtractProcess.__DEFAULT_SLEEP_INTERVAL_IN_SECS)

    def extract(self, file: ModelFile, ownership_id: Optional[str] = None, seq: int = 0):
        """
        Process-safe method to queue an extraction
        """
        self.__command_queue.put((seq, file, ownership_id))

    def pop_latest_statuses(self) -> Optional[ExtractStatusResult]:
        """
        Process-safe method to retrieve latest extract status
        Returns none if no new status is available since the last time
        this method was called
        """
        latest_result = None
        try:
            while True:
                latest_result = self.__status_result_queue.get(block=False)
        except queue.Empty:
            pass
        return latest_result

    def pop_completed(self) -> List[ExtractCompletedResult]:
        """
        Process-safe method to retrieve list of newly completed extractions
        Returns an empty list if no new extractions were completed since the
        last time this method was called.
        """
        completed = []
        try:
            while True:
                result = self.__completed_result_queue.get(block=False)
                completed.append(result)
        except queue.Empty:
            pass
        return completed

    def pop_closed(self) -> List[int]:
        """
        Process-safe method to retrieve the request numbers that ended without
        a completion result (rejected, ignored as a duplicate, or failed).
        Returns an empty list if none ended since the last call.
        """
        closed = []
        try:
            while True:
                closed.append(self.__closed_result_queue.get(block=False))
        except queue.Empty:
            pass
        return closed
