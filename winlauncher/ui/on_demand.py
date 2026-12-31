"""Runs the on-demand search below the folder the bar searches in, one folder at a time."""

from __future__ import annotations

from functools import partial
from pathlib import Path

from PySide6.QtCore import QObject, QTimer, Signal

from winlauncher.search.folder_only import FolderOnly
from winlauncher.search.on_demand import FolderWalk
from winlauncher.settings import Settings
from winlauncher.ui.tasks import BackgroundTasks, TaskCategory

# How often the bar shows how far the walk got and searches what it has found.
PROGRESS_INTERVAL_MS = 500


class OnDemandSearch(QObject):
    """Holds the walk of one folder: read once, then used until the search leaves it.

    With `Settings.on_demand_keep`, finished walks stay for the next search in their
    folder, which shows them at once while it reads the folder again.
    """

    progressed = Signal()  # At intervals while the folder is being read, and at the end.

    def __init__(self, tasks: BackgroundTasks, parent: QObject | None = None):
        super().__init__(parent)
        self.tasks = tasks
        self.walk: FolderWalk | None = None
        self.kept: dict[Path, FolderWalk] = {}  # Finished walks by folder, newest last.
        self._timer = QTimer(self)
        self._timer.setInterval(PROGRESS_INTERVAL_MS)
        self._timer.timeout.connect(self.progressed)

    def reads(self, folder: Path | None) -> bool:
        """Whether the walk is that of `folder`, still going on or done."""
        return self.walk is not None and self.walk.folder == folder

    def start(self, only: FolderOnly, settings: Settings) -> None:
        """Read the subfolders of `only.folder`, unless its walk is there already."""
        if self.reads(only.folder):
            return
        self.stop()
        walk = self.walk = FolderWalk(only, settings, self.kept.get(only.folder))
        ended = partial(self._ended, walk, settings)
        self.tasks.submit(TaskCategory.WALK, walk.run, ended, ended)
        self._timer.start()

    def known(self, folder: Path | None) -> FolderWalk | None:
        """The walk of `folder` or, until that starts, the one kept of it."""
        if folder is None:
            return None
        return self.walk if self.reads(folder) else self.kept.get(folder)

    def forget(self) -> None:
        """Drop the kept walks too, such as when the rules they followed changed."""
        self.stop()
        self.kept.clear()

    def stop(self) -> None:
        """End the walk; unless it is kept, what it found is dropped."""
        self._timer.stop()
        if self.walk is not None:
            self.walk.cancel()
            self.walk = None

    def _ended(self, walk: FolderWalk, settings: Settings, _outcome: object) -> None:
        if walk is not self.walk:
            return
        self._timer.stop()
        if settings.on_demand_keep:
            self._keep(walk, settings.on_demand_max_entries)
        self.progressed.emit()

    def _keep(self, walk: FolderWalk, max_entries: int) -> None:
        """Keep the walk, and older ones as long as all together stay within one's limit.

        One that found nothing is not worth keeping: the next shows its hits as they come.
        """
        self.kept.pop(walk.folder, None)
        if walk.progress.found:
            self.kept[walk.folder] = walk
        while sum(kept.progress.found for kept in self.kept.values()) > max_entries:
            del self.kept[next(iter(self.kept))]
