"""Cancellable, bounded-memory filesystem scans with atomic publication.

Responsibilities are split along the life of one scan:

- `_EntryRules` decides whether an entry belongs in the catalog (policy).
- `_ScanSession` walks directories and applies the rules (acquisition).
- `_StagedRows` writes accepted items into the private snapshot (persistence).
- `_ScanOutcome` records skips, failures and old rows that must survive (reporting).
- `CatalogIndexer` decides what a completed scan replaces (publication).

A cancelled scan publishes nothing. A path that cannot be read keeps its previous
snapshot while readable siblings are still refreshed.
"""

from __future__ import annotations

import logging
import os
import sqlite3
import stat
import threading
import time
from collections.abc import Callable, Iterable, Iterator
from dataclasses import replace
from pathlib import Path

from winlauncher.catalog import long_paths, storage
from winlauncher.catalog.model import (
    PROJECT_ATTRIBUTE,
    REGISTRY_SOURCE,
    CatalogItem,
    CatalogSource,
    ItemKind,
    ScanReport,
    is_project_marker,
    is_within,
    path_key,
)
from winlauncher.catalog.priority import PriorityPolicy
from winlauncher.catalog.sources import catalog_sources, owning_source
from winlauncher.catalog.store import CatalogStore
from winlauncher.settings import Settings

APP_SUFFIXES = frozenset({".exe", ".lnk", ".url", ".appref-ms"})
IO_REPARSE_TAG_MOUNT_POINT = 0xA0000003  # Junctions.
IO_REPARSE_TAG_SYMLINK = 0xA000000C
SCAN_BATCH_SIZE = 500
PROGRESS_INTERVAL_SECONDS = 0.2
FULL_SCAN_CPU_SHARE = 0.60  # Fraction of one logical processor during traversal.
CPU_SAMPLE_SECONDS = 0.05
# An Explorer folder outside every search folder, such as C:\\ or a large share, is
# scanned for matches in its subfolders up to this many entries, then left as it is.
OUTSIDE_SCOPE_ENTRY_LIMIT = 20_000

logger = logging.getLogger(__name__)

ProgressCallback = Callable[[int], None]


def is_link_or_offline(info: os.stat_result, directory: bool) -> bool:
    if stat.S_ISLNK(info.st_mode):
        return True
    if getattr(info, "st_reparse_tag", 0) in (IO_REPARSE_TAG_MOUNT_POINT, IO_REPARSE_TAG_SYMLINK):
        return True
    return directory and bool(
        getattr(info, "st_file_attributes", 0) & storage.FILE_ATTRIBUTE_OFFLINE
    )


def classify_kind(path: Path, directory: bool) -> ItemKind:
    if directory:
        return ItemKind.FOLDER
    if path.suffix.lower() in APP_SUFFIXES:
        return ItemKind.APP
    return ItemKind.FILE


def catalog_item(path: Path, info: os.stat_result, kind: ItemKind) -> CatalogItem:
    attributes = getattr(info, "st_file_attributes", 0)
    return CatalogItem(path, kind, info.st_size, info.st_mtime, attributes=attributes)


def _folders_up_to(folder: Path, root: Path) -> Iterator[Path]:
    """`folder` and each parent up to and including `root`; nothing if outside `root`."""
    while is_within(folder, root):
        yield folder
        if folder == root:
            return
        folder = folder.parent


class _EntryRules:
    """Whether an entry belongs in the catalog. Disk errors propagate as OSError."""

    def __init__(self, settings: Settings):
        self.exclusions = settings.exclusions(raise_marker_errors=True)
        self.priorities: PriorityPolicy = settings.priorities()

    def entry_item(self, path: Path, info: os.stat_result, directory: bool) -> CatalogItem | None:
        """The caller has checked file patterns and the parent folder already."""
        if is_link_or_offline(info, directory):
            return None
        if directory and not self.exclusions.allows(path, directory=True):
            return None
        if not directory and self.exclusions.excludes_path(path):
            return None
        return self._unless_ignored(catalog_item(path, info, classify_kind(path, directory)))

    def application_item(self, path: Path) -> CatalogItem | None:
        try:
            info = long_paths.stat(path)
        except OSError:
            return None
        if not stat.S_ISREG(info.st_mode) or not self.exclusions.allows(path, application=True):
            return None
        return self._unless_ignored(catalog_item(path, info, ItemKind.APP))

    def allows_contents(self, folder: Path) -> bool:
        """Whether a listed folder is scanned; a marked folder may be listed but not scanned."""
        return self.exclusions.allows_contents(folder)

    def allows_scope(self, folder: Path, source_root: Path) -> bool:
        """A scoped scan inherits every pruning decision of the folders above it.

        The source root may be a junction the user chose explicitly; folders below
        it are never followed through links.
        """
        return all(
            self._allows_folder(ancestor, explicit_root=ancestor == source_root, contents=True)
            for ancestor in _folders_up_to(folder, source_root)
        )

    def allows_folder_entry(self, folder: Path, source_root: Path) -> bool:
        """Whether a scan root is listed itself, even when its contents are not scanned."""
        return self.allows_scope(folder.parent, source_root) and self._allows_folder(
            folder, explicit_root=folder == source_root, contents=False
        )

    def _allows_folder(self, folder: Path, *, explicit_root: bool, contents: bool) -> bool:
        info = long_paths.stat(folder) if explicit_root else long_paths.lstat(folder)
        if not stat.S_ISDIR(info.st_mode):
            return False
        if not explicit_root and is_link_or_offline(info, directory=True):
            return False
        if not self.exclusions.allows(folder, directory=True):
            return False
        if contents and not self.exclusions.allows_contents(folder):
            return False
        return self._unless_ignored(catalog_item(folder, info, ItemKind.FOLDER)) is not None

    def _unless_ignored(self, item: CatalogItem) -> CatalogItem | None:
        if self.priorities.ignores(item):
            return None
        return item


class _StagedRows:
    """Batches accepted items into one snapshot connection."""

    def __init__(self, store: CatalogStore, connection: sqlite3.Connection):
        self.store, self.connection = store, connection
        self.count = 0
        self._batch: list[tuple[CatalogItem, str]] = []
        self._marks: dict[str, int] = {}  # Bits for rows staged in earlier batches.

    def add(self, item: CatalogItem, source_id: str) -> None:
        self._batch.append((item, source_id))
        self.count += 1
        if len(self._batch) < SCAN_BATCH_SIZE:
            return
        self.flush()

    def flush(self) -> None:
        self.store.stage(self.connection, self._batch)
        self._batch.clear()
        if self._marks:
            self.store.mark_staged(self.connection, self._marks)
            self._marks.clear()

    def mark(self, path: Path, bits: int) -> None:
        """Add attribute bits to an item staged before: in this batch at once, in an
        earlier one with the next flush, so a scan with many projects commits once per
        batch instead of once per project."""
        key = path_key(path)
        for index, (item, source_id) in enumerate(self._batch):
            if item.identity == key:
                marked = replace(item, attributes=item.attributes | bits)
                self._batch[index] = (marked, source_id)
                return
        self._marks[key] = self._marks.get(key, 0) | bits

    def retain_previous(self, paths: Iterable[Path]) -> None:
        """Copy the previous rows of unreadable or untouched subtrees into the snapshot."""
        for path in paths:
            self.store.preserve_subtree(self.connection, path)


class _ScanOutcome:
    """What a scan skipped, what failed, and which previous rows must survive."""

    def __init__(self):
        self.started = time.perf_counter()
        self.skipped = 0
        self.errors: list[str] = []
        self.retained_paths: set[Path] = set()
        self.unavailable_sources: set[str] = set()

    def skip(self) -> None:
        self.skipped += 1

    def retain(self, path: Path) -> None:
        self.retained_paths.add(path)

    def failure(self, path: Path, action: str, error: OSError) -> None:
        self.errors.append(f"{action}: {path}: {error}")
        self.retain(path)

    def source_unavailable(self, source: CatalogSource, root: Path, error: OSError) -> None:
        self.unavailable_sources.add(source.id)
        self.failure(root, "Search root unavailable", error)

    def report(self, entries: int, *, cancelled: bool) -> ScanReport:
        elapsed = time.perf_counter() - self.started
        return ScanReport(entries, self.skipped, tuple(self.errors), elapsed, cancelled)


class ScanPacer:
    """Give other work CPU time without adding pauses to an already slow listing."""

    def __init__(self, cancel: threading.Event, cpu_share: float = FULL_SCAN_CPU_SHARE):
        self.cancel = cancel
        self.cpu_share = cpu_share
        self._started = time.perf_counter()
        self._cpu = time.thread_time()

    def pace(self) -> float:
        """Return the time after any pause. Disk waits already count as time off."""
        now = time.perf_counter()
        elapsed = now - self._started
        if elapsed < CPU_SAMPLE_SECONDS:
            return now
        cpu = time.thread_time()
        delay = (cpu - self._cpu) / self.cpu_share - elapsed
        if delay > 0:
            self.cancel.wait(min(delay, CPU_SAMPLE_SECONDS))
            now = time.perf_counter()
        self._started = now
        self._cpu = cpu
        return now


class _ScanSession:
    """Walks directories, applies the entry rules, and stages accepted items.

    `nested_source_keys` names configured sources that a broad Explorer scope may
    contain. They keep their own catalog rows and indexing mode. A full scan stops
    at the sources inside another one, such as a folder listed in full inside a
    source limited in depth, without keeping their rows: they are scanned too.
    """

    def __init__(
        self,
        settings: Settings,
        rows: _StagedRows,
        cancel: threading.Event,
        nested_source_keys: frozenset[str] = frozenset(),
        *,
        entry_limit: int | None = None,
        progress: ProgressCallback | None = None,
        pacer: ScanPacer | None = None,
    ):
        self.rules = _EntryRules(settings)
        self.rows = rows
        self.entry_limit = entry_limit
        self.visited = 0
        self.outcome = _ScanOutcome()
        self.progress = progress
        self.pacer = pacer
        self._next_progress = self.outcome.started + PROGRESS_INTERVAL_SECONDS
        self.cancel = cancel
        self.nested_source_keys = nested_source_keys
        # Code projects listed with their top level only; see `_inside_project`.
        self.project_top_level = settings.code_projects_top_level
        self._projects: dict[str, bool] = {}  # Folder key: holds a project marker.

    @property
    def cancelled(self) -> bool:
        return self.cancel.is_set()

    @property
    def full(self) -> bool:
        """Whether the scan exhausted its visit budget, including excluded entries."""
        return self.entry_limit is not None and self.visited >= self.entry_limit

    def report(self, *, cancelled: bool) -> ScanReport:
        return self.outcome.report(self.rows.count, cancelled=cancelled)

    def _begin_visit(self) -> bool:
        """Count work even when a long run of exclusions stages no rows."""
        now = self.pacer.pace() if self.pacer is not None else time.perf_counter()
        if self.cancelled or self.full:
            return False
        self.visited += 1
        if self.progress is not None and now >= self._next_progress:
            self.progress(self.visited)
            self._next_progress = now + PROGRESS_INTERVAL_SECONDS
        return True

    def finish_staging(self) -> bool:
        """Write the last partial batch, then keep old rows the scan could not replace."""
        if self.cancelled:
            return False
        self.rows.flush()
        self.rows.retain_previous(self.outcome.retained_paths)
        return not self.cancelled

    def scan_source(self, source: CatalogSource) -> None:
        """Time each full-scan root, including batches flushed during its walk."""
        started = time.perf_counter()
        visited = self.visited
        skipped = self.outcome.skipped
        self.scan_tree(source.root, source, configured=True)
        logger.info(
            "Full scan root: path=%s visited=%d skipped=%d elapsed_ms=%.0f",
            source.root,
            self.visited - visited,
            self.outcome.skipped - skipped,
            (time.perf_counter() - started) * 1000,
        )

    def scan_tree(self, root: Path, source: CatalogSource, *, configured: bool) -> None:
        """Scan `root` below `source`; `configured` says the user chose the source."""
        if not source.lists(root) or self._inside_project(root.parent, source):
            return  # Deeper than the source lists, such as a change far down a project.
        if self.cancelled or not self._enter_root(root, source, configured=configured):
            return
        if self._inside_project(root, source):
            return  # A folder of a project's top level: listed, its contents are not.
        pending = [root]
        while pending and not self.cancelled and not self.full:
            folder = pending.pop()
            if source.descends_into(folder):
                pending.extend(self._scan_folder(folder, source))

    def scan_applications(self, paths: Iterable[Path]) -> None:
        for path in paths:
            if not self._begin_visit():
                return
            try:
                item = self.rules.application_item(path)
            except OSError as exc:
                self.outcome.failure(path, "Cannot read application", exc)
                continue
            self._stage_or_skip(item, REGISTRY_SOURCE)

    def refresh_file(self, path: Path, source: CatalogSource) -> None:
        try:
            item = self._file_item(path, source)
        except FileNotFoundError:
            return  # Deleted files disappear when the file set is published.
        except OSError as exc:
            self.outcome.failure(path, "Cannot refresh", exc)
            return
        self._stage_or_skip(item, source.id)

    def _enter_root(self, root: Path, source: CatalogSource, *, configured: bool) -> bool:
        try:
            # A configured folder such as D:\Projects is an entry itself, so it can be
            # found by name, and a scoped root stays an entry of its parent. An Explorer
            # folder outside every source only lends its scope; a drive root has no
            # name to find; application sources list only applications. A marked
            # folder that stays findable is listed without its contents.
            listed = configured or root != source.root
            if (
                listed
                and not source.apps_only
                and root.parent != root
                and self.rules.allows_folder_entry(root, source.root)
            ):
                info = long_paths.stat(root)
                self.rows.add(catalog_item(root, info, ItemKind.FOLDER), source.id)
            if not self.rules.allows_scope(root, source.root):
                self.outcome.skip()
                return False
        except OSError as exc:
            self.outcome.source_unavailable(source, root, exc)
            return False
        return True

    def _scan_folder(self, folder: Path, source: CatalogSource) -> list[Path]:
        """Stage the folder's entries and return the subfolders still to visit.

        Entries stream from the directory, so memory stays bounded and a listing
        error keeps everything already staged (the folder's old rows are retained).
        """
        subfolders = []
        project = False
        excluded = None if source.apps_only else self.rules.exclusions.excluded_names(folder)
        try:
            with long_paths.scandir(folder) as entries:
                for entry in entries:
                    if not self._begin_visit():
                        break
                    project = project or is_project_marker(entry.name)
                    if excluded and excluded(entry.name):
                        self.outcome.skip()
                        continue
                    subfolder = self._visit(entry, source)
                    if subfolder is not None:
                        subfolders.append(subfolder)
        except OSError as exc:
            self.outcome.failure(folder, "Cannot scan", exc)
        self._projects[path_key(folder)] = project
        if not project:
            return subfolders
        self.rows.mark(folder, PROJECT_ATTRIBUTE)
        # A search folder the user chose is listed in full, even if it is a project.
        if self.project_top_level and path_key(folder) != path_key(source.root):
            return []
        return subfolders

    def _visit(self, entry: os.DirEntry, source: CatalogSource) -> Path | None:
        path = long_paths.ordinary_path(entry.path)
        if self.nested_source_keys and path_key(path) in self.nested_source_keys:
            self.outcome.skip()
            return None
        try:
            directory = entry.is_dir(follow_symlinks=False)
            info = entry.stat(follow_symlinks=False)
            item = self.rules.entry_item(path, info, directory)
        except OSError as exc:
            self.outcome.failure(path, "Cannot read", exc)
            return None
        if item is None:
            self.outcome.skip()
            return None
        if source.accepts(item):
            self.rows.add(item, source.id)
        try:
            scanned = directory and self.rules.allows_contents(path)
        except OSError as exc:
            self.outcome.failure(path, "Cannot read", exc)
            return None
        return path if scanned else None

    def _inside_project(self, folder: Path, source: CatalogSource) -> bool:
        """Whether `folder` lies inside a code project below the search folder, so that
        its contents are not listed when projects are listed with their top level only.

        The project's own folder lists its contents; its subfolders do not.
        """
        if not self.project_top_level or not is_within(folder, source.root):
            return False
        root_key = path_key(source.root)
        return any(
            self._is_project(ancestor)
            for ancestor in folder.parents
            if is_within(ancestor, source.root) and path_key(ancestor) != root_key
        )

    def _is_project(self, folder: Path) -> bool:
        key = path_key(folder)
        if key not in self._projects:
            try:
                with long_paths.scandir(folder) as entries:
                    self._projects[key] = any(is_project_marker(e.name) for e in entries)
            except OSError:
                self._projects[key] = False
        return self._projects[key]

    def _file_item(self, path: Path, source: CatalogSource) -> CatalogItem | None:
        if not source.lists(path) or self._inside_project(path.parent, source):
            return None
        if not self.rules.allows_scope(path.parent, source.root):
            return None
        info = long_paths.lstat(path)
        if not stat.S_ISREG(info.st_mode):
            return None
        if not self.rules.exclusions.allows(path, application=source.apps_only):
            return None
        item = self.rules.entry_item(path, info, directory=False)
        if item is None or not source.accepts(item):
            return None
        return item

    def _stage_or_skip(self, item: CatalogItem | None, source_id: str) -> None:
        if item is None:
            self.outcome.skip()
        else:
            self.rows.add(item, source_id)


class CatalogIndexer:
    def __init__(self, store: CatalogStore):
        self.store = store

    def scan(
        self,
        settings: Settings,
        *,
        application_roots: Iterable[Path] = (),
        applications: Iterable[Path] = (),
        scope: Path | None = None,
        cancel: threading.Event | None = None,
        progress: ProgressCallback | None = None,
    ) -> ScanReport:
        """Rescan every source, or only `scope` when an Explorer folder needs repair."""
        cancel = cancel or threading.Event()
        sources = catalog_sources(settings, application_roots)
        if scope is None:
            return self._scan_all(settings, sources, applications, cancel, progress)
        return self._scan_scope(settings, scope, sources, cancel, progress)

    def refresh_files(
        self,
        settings: Settings,
        paths: tuple[Path, ...],
        *,
        application_roots: Iterable[Path] = (),
        cancel: threading.Event | None = None,
    ) -> ScanReport:
        """Refresh changed file metadata without traversing neighboring directories."""
        cancel = cancel or threading.Event()
        sources = catalog_sources(settings, application_roots)
        with self.store.snapshot() as connection:
            session = _ScanSession(settings, _StagedRows(self.store, connection), cancel)
            for path in paths:
                if session.cancelled:
                    break
                session.refresh_file(path, owning_source(path.parent, sources))
            if not session.finish_staging():
                return session.report(cancelled=True)
            self.store.publish_files(connection, paths)
        return session.report(cancelled=False)

    def _scan_all(
        self,
        settings: Settings,
        sources: list[CatalogSource],
        applications: Iterable[Path],
        cancel: threading.Event,
        progress: ProgressCallback | None,
    ) -> ScanReport:
        # Sources inside another one, which then reaches less deep, scan themselves.
        nested = frozenset(
            path_key(inner.root)
            for inner in sources
            if any(outer != inner and is_within(inner.root, outer.root) for outer in sources)
        )
        with self.store.snapshot() as connection:
            rows = _StagedRows(self.store, connection)
            session = _ScanSession(
                settings, rows, cancel, nested, progress=progress, pacer=ScanPacer(cancel)
            )
            for source in sources:
                if session.cancelled:
                    break
                session.scan_source(source)
            active = {source.id for source in sources}
            if settings.index_apps:
                session.scan_applications(applications)
                active.add(REGISTRY_SOURCE)
            if not session.finish_staging():
                return session.report(cancelled=True)
            # Unavailable sources keep their previous snapshot instead of being emptied.
            unavailable = session.outcome.unavailable_sources
            self.store.publish(
                connection, active_roots=active - unavailable, preserved_roots=unavailable
            )
        return session.report(cancelled=False)

    def _scan_scope(
        self,
        settings: Settings,
        scope: Path,
        sources: list[CatalogSource],
        cancel: threading.Event,
        progress: ProgressCallback | None,
    ) -> ScanReport:
        """Repair `scope` inside a source, or look into an Explorer folder outside them.

        Outside every source only so much is scanned: a share or mapped drive not at
        all unless `explorer_scan_network` allows it, any other folder up to
        `OUTSIDE_SCOPE_ENTRY_LIMIT` entries. The next full scan drops those rows.
        """
        owner = owning_source(scope, sources)
        configured = owner in sources
        if not configured and not settings.explorer_scan_network and storage.is_network_path(scope):
            logger.info("Explorer folder on the network not scanned: %s", scope)
            return ScanReport(entries=0, skipped=0, errors=(), elapsed=0.0)
        nested_source_keys = frozenset(path_key(source.root) for source in sources)
        limit = None if configured else OUTSIDE_SCOPE_ENTRY_LIMIT
        with self.store.snapshot() as connection:
            rows = _StagedRows(self.store, connection)
            session = _ScanSession(
                settings, rows, cancel, nested_source_keys, entry_limit=limit, progress=progress
            )
            session.scan_tree(scope, owner, configured=configured)
            if session.full:
                logger.info("Explorer folder scan stopped after %d entries: %s", limit, scope)
            # Depth, project pruning or the entry budget may hide a nested source
            # from traversal. Its rows belong to that source's own repair.
            for source in sources:
                if source != owner and is_within(source.root, scope):
                    session.outcome.retain(source.root)
            if not session.finish_staging():
                return session.report(cancelled=True)
            self.store.publish_subtree(connection, scope)
        return session.report(cancelled=False)
