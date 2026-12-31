"""Current directory entries for Explorer completion, without indexing their contents."""

from __future__ import annotations

import logging
import threading
import time
from pathlib import Path

from winlauncher.catalog import long_paths, storage
from winlauncher.catalog.indexer import catalog_item, classify_kind
from winlauncher.search.candidates import Candidate, CandidateRow
from winlauncher.search.query import SearchQuery, SortOrder

logger = logging.getLogger(__name__)


CACHE_SECONDS = 1.0
MAX_CACHED_ENTRIES = 20_000


class ExplorerDirectory:
    """One local listing per search session. Workers never hold the lock during I/O."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._folder: Path | None = None
        self._generation = 0
        self._expires = 0.0
        self._stamp: int | None = None
        self._entries: list[CandidateRow] = []

    def clear(self, folder: Path | None = None) -> None:
        with self._lock:
            if folder is None or self._folder == folder:
                self._generation += 1
                self._folder = None
                self._entries = []

    def rows(
        self, folder: Path, query: SearchQuery, cancel: threading.Event | None
    ) -> list[CandidateRow]:
        # A file's size and modification time can change without touching its parent.
        if (
            query.sort == SortOrder.MODIFIED
            or query.content_text is not None
            or query.modified_after is not None
            or query.modified_before is not None
            or query.min_size is not None
            or query.max_size is not None
            or storage.is_network_path(folder)
        ):
            return _read_directory(folder, cancel)[0]

        stamp = _modified(folder)
        with self._lock:
            if (
                self._folder == folder
                and stamp is not None
                and stamp == self._stamp
                and time.monotonic() < self._expires
            ):
                return self._entries
            self._generation += 1
            generation = self._generation
            self._folder = folder
            self._stamp = None
            self._entries = []

        entries, complete = _read_directory(folder, cancel)
        if (
            complete
            and len(entries) <= MAX_CACHED_ENTRIES
            and stamp is not None
            and stamp == _modified(folder)
        ):
            with self._lock:
                if generation == self._generation and not (cancel and cancel.is_set()):
                    self._entries = entries
                    self._stamp = stamp
                    self._expires = time.monotonic() + CACHE_SECONDS
        return entries


def _modified(folder: Path) -> int | None:
    try:
        return long_paths.stat(folder).st_mtime_ns
    except OSError:
        return None


def _read_directory(
    folder: Path, cancel: threading.Event | None
) -> tuple[list[CandidateRow], bool]:
    """The folder's entries, and whether every one of them could be read.

    Raises ValueError with a user-facing message if the folder cannot be listed: an
    empty result would claim that nothing in it matches.
    """
    rows = []
    complete = True
    try:
        with long_paths.scandir(folder) as entries:
            for entry in entries:
                if cancel is not None and cancel.is_set():
                    return [], False
                try:
                    path = long_paths.ordinary_path(entry.path)
                    item = catalog_item(
                        path,
                        entry.stat(follow_symlinks=False),
                        classify_kind(path, entry.is_dir()),
                    )
                    rows.append(Candidate.from_item(item).to_row())
                except OSError:
                    complete = False
                    logger.debug("Explorer entry unavailable: %s", entry.path, exc_info=True)
    except OSError as error:
        logger.warning("Explorer directory unavailable: %s", folder, exc_info=True)
        raise storage.unreadable(folder, error) from error
    return rows, complete
