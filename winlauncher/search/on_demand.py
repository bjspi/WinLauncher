"""On-demand search below a folder the catalog cannot answer for.

A `FolderWalk` reads an excluded or unindexed folder once, the nearest levels first,
and keeps what it found in memory while the bar searches that folder. Searches rank
what has been read so far, so hits appear while the walk goes on. Nothing enters the
catalog, and the entries are dropped with the walk. If the user has them kept, the next
walk of the folder starts out from them and replaces them once it is done.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from collections import deque
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

from winlauncher.catalog import long_paths, storage
from winlauncher.catalog.indexer import (
    ScanPacer,
    catalog_item,
    classify_kind,
    is_link_or_offline,
)
from winlauncher.catalog.model import ItemKind
from winlauncher.search.candidates import Candidate, CandidateRow
from winlauncher.search.folder_only import FolderOnly
from winlauncher.settings import Settings

# The user waits for this walk, so it may use more than a background scan; the rest
# keeps typing smooth meanwhile.
WALK_CPU_SHARE = 0.85
logger = logging.getLogger(__name__)


class WalkState(Enum):
    READING = "reading"
    UPDATING = "updating"  # Reading again, while searches see what the last walk found.
    COMPLETE = "complete"
    ENTRY_LIMIT = "entry limit"
    TIME_LIMIT = "time limit"


@dataclass(frozen=True, slots=True)
class WalkProgress:
    """How far the on-demand search of a folder got."""

    scanned: int = 0
    found: int = 0  # Rows to search; excluded entries and unfinished folders are missing.
    state: WalkState = WalkState.READING

    @property
    def reading(self) -> bool:
        return self.state in (WalkState.READING, WalkState.UPDATING)


def may_walk(only: FolderOnly, settings: Settings) -> bool:
    """Whether the user lets the folder's subfolders be read on demand; those on a network
    drive also need searching subfolders there turned on."""
    return settings.on_demand_search and (
        settings.explorer_scan_network or not storage.is_network_path(only.folder)
    )


class FolderWalk:
    """One breadth-first reading of a folder's subfolders, run once on a worker.

    What excludes the folder itself or one above it does not count, since the user
    asked for it. Below it the catalog's rules apply: excluded names and paths, the
    contents of marked folders, ignored priorities and links are left out. A marked
    folder itself shows, as in every live listing, so the user can go on inside it.
    """

    def __init__(self, only: FolderOnly, settings: Settings, earlier: FolderWalk | None = None):
        """Searches see what the `earlier` walk of the folder found until this one is done."""
        self.only = only
        self.folder = only.folder
        self.max_seconds = settings.on_demand_max_seconds
        self._max_entries = settings.on_demand_max_entries
        self._exclusions = settings.exclusions()
        self._priorities = settings.priorities()
        self._cancel = threading.Event()
        self._rows: list[CandidateRow] = []  # Only grows, so readers need no lock.
        self._shown = self._rows if earlier is None else earlier._shown  # What searches see.
        self._scanned = 0
        self._end = WalkState.COMPLETE  # How the walk will have ended.
        # Becomes `_end` once the last rows are there.
        self._state = WalkState.READING if earlier is None else WalkState.UPDATING
        self._pacer = ScanPacer(self._cancel, WALK_CPU_SHARE)
        self._deadline = 0.0

    @property
    def progress(self) -> WalkProgress:
        state = self._state  # Read first: once it has ended, the counts are final.
        return WalkProgress(self._scanned, len(self._shown), state)

    def rows(self) -> list[CandidateRow]:
        """What the subfolders hold, as far as they have been read. The folder's direct
        entries are missing: searches list those live."""
        return self._shown.copy()

    def cancel(self) -> None:
        self._cancel.set()

    def run(self) -> None:
        started = time.perf_counter()
        self._deadline = started + self.max_seconds  # One slow disk access may exceed it.
        pending = deque([self.folder])
        while pending and self._may_read_on():
            pending.extend(self._read_folder(pending.popleft()))
        if not self._cancel.is_set():
            self._shown = self._rows
            self._state = self._end
        logger.info(
            "On-demand walk: folder=%s scanned=%d found=%d state=%s cancelled=%s elapsed_ms=%.0f",
            self.folder,
            self._scanned,
            len(self._rows),
            self._end.value,
            self._cancel.is_set(),
            (time.perf_counter() - started) * 1000,
        )

    def _may_read_on(self) -> bool:
        now = self._pacer.pace()
        if self._scanned >= self._max_entries:
            self._end = WalkState.ENTRY_LIMIT
        elif now >= self._deadline:
            self._end = WalkState.TIME_LIMIT
        return self._end is WalkState.COMPLETE and not self._cancel.is_set()

    def _read_folder(self, folder: Path) -> list[Path]:
        """Keep the folder's entries and return its subfolders; an unreadable one has none."""
        is_top = folder == self.folder
        excluded = self._exclusions.excluded_names(folder)
        found: list[Candidate] = []
        complete = False
        try:
            with long_paths.scandir(folder) as entries:
                for entry in entries:
                    if not self._may_read_on():
                        break
                    self._scanned += 1
                    if not is_top and self._exclusions.is_marker(entry.name):
                        return []
                    if excluded(entry.name):
                        continue
                    if (candidate := self._candidate(entry)) is not None:
                        found.append(candidate)
                else:
                    complete = True
        except OSError:
            logger.debug("On-demand walk cannot read: %s", folder, exc_info=True)
        if self._cancel.is_set():
            return []
        # A listing that broke off may not have come to the folder's marker yet.
        if not is_top and not complete and self._exclusions.has_marker(folder):
            return []
        if not is_top:
            self._rows.extend(entry.to_row() for entry in found)
        return [Path(entry.path_text) for entry in found if entry.kind is ItemKind.FOLDER]

    def _candidate(self, entry: os.DirEntry[str]) -> Candidate | None:
        """The entry, unless a rule leaves it out or it vanished meanwhile."""
        path = long_paths.ordinary_path(entry.path)
        try:
            directory = entry.is_dir(follow_symlinks=False)
            info = entry.stat(follow_symlinks=False)
        except OSError:
            return None
        if is_link_or_offline(info, directory):
            return None
        item = catalog_item(path, info, classify_kind(path, directory))
        if self._priorities.ignores(item):
            return None
        candidate = Candidate.from_item(item)
        return None if self._exclusions.excludes_exactly(candidate.identity) else candidate
