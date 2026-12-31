"""Run work on worker pools and deliver results to callbacks on the Qt thread."""

from __future__ import annotations

import logging
import queue
import threading
from collections.abc import Callable
from concurrent.futures import Future
from enum import StrEnum
from functools import partial
from typing import Any

from PySide6.QtCore import QObject, Qt, Signal

logger = logging.getLogger(__name__)


class TaskCategory(StrEnum):
    """Each category has its own pool, so a long scan never delays a search or launch."""

    SEARCH = "search"
    # Searches in one folder: a slow directory listing must not delay catalog queries.
    EXPLORER = "explorer"
    # Reading below a folder the catalog holds nothing of: it takes seconds, so searches
    # there rank what it has found meanwhile. An abandoned walk may still hold a worker.
    WALK = "walk"
    # Direct path navigation: a slow network share must never delay catalog searches.
    NAVIGATION = "navigation"
    PREFETCH = "prefetch"  # Results computed ahead of time, such as the start list.
    INDEX = "index"
    ACTION = "action"
    PLUGIN = "plugin"  # Plugin refreshes and commands, which may wait for the network.
    # Opening a plugin's item runs third-party code: if it hangs, files and folders
    # still open, and a stuck refresh cannot delay opening an item either.
    PLUGIN_OPEN = "plugin-open"
    # Plugins answering the typed text: never behind a refresh, nor in the search's way.
    ANSWER = "answer"
    # Plugin source checks and installs: never behind a stuck plugin, and one at a time,
    # so git never changes a source's clone twice at once.
    PLUGIN_SOURCE = "plugin-source"
    NETWORK = "network"  # Connectivity checks must not wait behind stuck plugins.
    PREVIEW = "preview"  # The selected file beside the results; a slow file delays nothing else.
    # A plugin item's preview may wait on the network: never in the way of a file's.
    PLUGIN_PREVIEW = "plugin-preview"
    # A plugin's own search behind its keyword may wait on the network or another
    # program: never in the way of a file search.
    LIVE_SEARCH = "live-search"


_POOL_SIZES = {
    TaskCategory.SEARCH: 2,
    TaskCategory.EXPLORER: 2,
    TaskCategory.WALK: 2,
    TaskCategory.NAVIGATION: 2,
    TaskCategory.PREFETCH: 1,
    TaskCategory.INDEX: 1,
    TaskCategory.ACTION: 1,
    TaskCategory.PLUGIN: 2,
    TaskCategory.PLUGIN_OPEN: 2,
    TaskCategory.ANSWER: 1,
    TaskCategory.PLUGIN_SOURCE: 1,
    TaskCategory.NETWORK: 1,
    TaskCategory.PREVIEW: 1,
    TaskCategory.PLUGIN_PREVIEW: 2,
    TaskCategory.LIVE_SEARCH: 2,
}
_Job = tuple[Future, Callable[[], Any]]


class WorkerPool:
    """A fixed set of daemon threads running submitted callables, newest last.

    `ThreadPoolExecutor` is deliberately not used: Python joins its workers while
    the interpreter shuts down, so one task that never returns — a plugin waiting
    on the network, a shell extension that hangs — would keep WinLauncher's process
    alive after the window is gone, and the next start could not take over its
    instance lock. These threads are daemons, so quitting never waits for them.
    """

    def __init__(self, workers: int, name: str):
        self._jobs: queue.SimpleQueue[_Job | None] = queue.SimpleQueue()
        self._closed = False
        self._threads = [
            threading.Thread(target=self._work, name=f"{name}_{number}", daemon=True)
            for number in range(workers)
        ]
        for thread in self._threads:
            thread.start()

    def submit(self, work: Callable[[], Any]) -> Future:
        """Queue `work`; its future carries the result or the exception it raised."""
        future: Future = Future()
        if self._closed:
            future.cancel()
            return future
        self._jobs.put((future, work))
        return future

    def close(self) -> None:
        """Stop taking work and drop what is still queued; running work is left alone."""
        self._closed = True
        while True:
            try:
                job = self._jobs.get_nowait()
            except queue.Empty:
                break
            if job is not None:
                job[0].cancel()
        for _ in self._threads:
            self._jobs.put(None)

    def _work(self) -> None:
        while (job := self._jobs.get()) is not None:
            _run_job(*job)
            del job  # An idle worker must not keep what its last job refers to.


def _run_job(future: Future, work: Callable[[], Any]) -> None:
    if not future.set_running_or_notify_cancel():
        return
    try:
        future.set_result(work())
    except BaseException as error:  # noqa: BLE001 - belongs to the future, not here.
        future.set_exception(error)


class BackgroundTasks(QObject):
    # Carries a zero-argument callable; Qt queues it to this object's (the GUI) thread.
    _deliver = Signal(object)

    def __init__(self, parent: QObject | None = None):
        super().__init__(parent)
        self._pools = {
            category: WorkerPool(size, category) for category, size in _POOL_SIZES.items()
        }
        self._closed = False
        # Queued even when the future is already done: callbacks never run inside submit().
        self._deliver.connect(self._run_delivery, Qt.ConnectionType.QueuedConnection)

    def submit(
        self,
        category: TaskCategory,
        work: Callable[[], Any],
        on_success: Callable[[Any], None],
        on_failure: Callable[[str], None],
    ) -> Future:
        future = self._pools[category].submit(work)
        future.add_done_callback(partial(self._finish, category, on_success, on_failure))
        return future

    def close(self) -> None:
        self._closed = True
        for pool in self._pools.values():
            pool.close()

    def _finish(self, category, on_success, on_failure, future: Future) -> None:
        """Runs on the worker thread; only hands a callback to the GUI thread."""
        if self._closed or future.cancelled():
            return
        error = future.exception()
        if error is None:
            self._deliver.emit(partial(on_success, future.result()))
            return
        logger.error("Background %s task failed", category, exc_info=error)
        self._deliver.emit(partial(on_failure, str(error)))

    def _run_delivery(self, callback: Callable[[], None]) -> None:
        if not self._closed:
            callback()
