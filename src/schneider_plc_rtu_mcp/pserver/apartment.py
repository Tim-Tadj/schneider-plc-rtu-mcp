"""Single-thread COM apartment that runs every vendor call."""

from __future__ import annotations

import logging
import queue
import threading
from concurrent.futures import Future
from typing import Callable

from .errors import CEError, _format_com_error

log = logging.getLogger(__name__)


class _COMWorker:
    """One daemon apartment, with balanced COM lifetime on its own thread.

    Python cannot interrupt a vendor COM call safely. A daemon worker prevents
    a permanently blocked call from also blocking interpreter shutdown.
    """

    def __init__(self, initialise: Callable, finalise: Callable) -> None:
        self._initialise = initialise
        self._finalise = finalise
        self._queue: queue.Queue = queue.Queue()
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._closed = False
        self._initialisation_error: str | None = None
        self.thread_id: int | None = None

    def submit(self, fn: Callable, *args, **kwargs) -> Future:
        future: Future = Future()
        with self._lock:
            if self._closed:
                raise RuntimeError("The COM worker has shut down.")
            if self._initialisation_error is not None:
                raise CEError(self._initialisation_error)
            self._queue.put((future, fn, args, kwargs))
            if self._thread is None:
                self._thread = threading.Thread(
                    target=self._work, name=f"ce-com-{id(self):x}", daemon=True
                )
                self._thread.start()
        return future

    def _work(self) -> None:
        self.thread_id = threading.get_ident()
        initialised = False
        try:
            try:
                self._initialise()
                initialised = True
            except Exception as exc:
                self._initialisation_error = _format_com_error(exc)
            while True:
                item = self._queue.get()
                if item is None:
                    break
                future, fn, args, kwargs = item
                if not future.set_running_or_notify_cancel():
                    continue
                if self._initialisation_error is not None:
                    future.set_exception(CEError(self._initialisation_error))
                    continue
                try:
                    future.set_result(fn(*args, **kwargs))
                except BaseException as exc:
                    # Public calls use _invoke, which removes vendor traceback
                    # frames inside this apartment before returning an error.
                    future.set_exception(exc)
                finally:
                    del item, fn, args, kwargs, future
        finally:
            try:
                if initialised:
                    self._finalise()
            except Exception as exc:
                log.warning("COM apartment finalisation failed: %s", _format_com_error(exc))
            finally:
                self.thread_id = None

    def shutdown(self, wait: bool = False) -> None:
        with self._lock:
            if not self._closed:
                self._closed = True
                self._queue.put(None)
            worker = self._thread
        if wait and worker is not None and worker.ident != threading.get_ident():
            worker.join()
