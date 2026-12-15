"""Coordinate a cancellation request with the decision to finalize a run."""

import threading

from qa_bot.core.status import RunStatus


class RunCancellation(threading.Event):
    """An event for workers, with an atomic cutoff for dashboard cancellation."""

    def __init__(self) -> None:
        super().__init__()
        self._lock = threading.Lock()
        self._final_status: RunStatus | None = None

    def request(self) -> bool:
        with self._lock:
            if self._final_status is not None:
                return False
            self.set()
            return True

    def finalize(self, status: RunStatus) -> RunStatus:
        with self._lock:
            if self._final_status is None:
                self._final_status = RunStatus.CANCELLED if self.is_set() else status
            return self._final_status
