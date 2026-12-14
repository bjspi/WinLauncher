"""Offscreen launcher fixture with explicit delivery of background results."""

from __future__ import annotations

import gc
import os
import tempfile
import unittest
from concurrent.futures import Future
from dataclasses import dataclass
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtGui import QAction
from PySide6.QtWidgets import QApplication

from winlauncher.catalog.model import CatalogItem, ItemKind
from winlauncher.plugins.registry import Discovery
from winlauncher.search.ranking import SearchHit
from winlauncher.settings import Settings, SettingsFile
from winlauncher.ui.controller import LauncherController
from winlauncher.ui.garbage import GuiThreadCollector
from winlauncher.ui.settings import SettingsDialog
from winlauncher.ui.tasks import TaskCategory


@dataclass
class DeferredJob:
    category: TaskCategory
    work: object
    on_success: object
    on_failure: object
    done: bool = False


class DeferredTasks:
    """Runs submitted work only when a test calls `finish`, on the test thread."""

    def __init__(self, parent=None):
        self.jobs: list[DeferredJob] = []

    def submit(self, category, work, on_success, on_failure) -> Future:
        self.jobs.append(DeferredJob(category, work, on_success, on_failure))
        return Future()

    def count(self, category: TaskCategory) -> int:
        return sum(job.category == category for job in self.jobs)

    def finish(self, category: TaskCategory) -> None:
        """Complete the newest unfinished job of `category`."""
        job = next(j for j in reversed(self.jobs) if j.category == category and not j.done)
        job.done = True
        job.on_success(job.work())

    def close(self):
        pass


class LauncherTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)
        # As in the application: a controller left behind must never be freed on a
        # worker thread, where destroying its widgets crashes Qt.
        if cls.app.findChild(GuiThreadCollector) is None:
            GuiThreadCollector(cls.app)

    def setUp(self):
        self.start_launcher()

    def start_launcher(self, *, files=(), plugins=(), configs=(), load_plugins=True):
        self.addCleanup(gc.collect)  # Runs last: frees this test's Qt objects right here.
        # A virus scanner or the search indexer may still hold the fresh catalog for a
        # moment; a folder left in %TEMP% then is no failure of the test.
        self.temporary = tempfile.TemporaryDirectory(
            prefix="winlauncher-flow-", ignore_cleanup_errors=True
        )
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name) / "library"
        self.root.mkdir()
        for name in files:
            (self.root / name).touch()
        self.data = self.root.parent / "state"
        SettingsFile(self.data / "settings.json").save(
            Settings(
                roots=(str(self.root),),
                index_apps=False,
                index_windows_tools=False,
                plugins=configs,
            )
        )
        with (
            patch("winlauncher.ui.controller.BackgroundTasks", DeferredTasks),
            patch("winlauncher.ui.updater.ReleaseUpdater.start_watching"),
            patch("winlauncher.ui.platform_events.FolderWatch.start"),
            patch("winlauncher.ui.tray.QSystemTrayIcon.isSystemTrayAvailable", return_value=False),
        ):
            self.controller = LauncherController(self.data, hooks=False)
        self.addCleanup(self.controller.close)
        # Never launch real files or Explorer windows from tests.
        self.launch = patch.object(self.controller.actions, "open").start()
        self.reveal = patch.object(self.controller.actions, "reveal").start()
        self.addCleanup(patch.stopall)
        self.app.processEvents()
        self.controller.keyboard.timer.stop()
        self.controller.folders.timer.stop()
        self.controller.window.show()
        self.tasks: DeferredTasks = self.controller.tasks
        self.discover = patch(
            "winlauncher.ui.plugins.discover_plugins", return_value=Discovery(list(plugins))
        ).start()
        if load_plugins:
            self.tasks.finish(TaskCategory.PLUGIN)
        self.tasks.finish(TaskCategory.INDEX)
        self.tasks.finish(TaskCategory.SEARCH)
        self.window = self.controller.window
        self.indexing = self.controller.indexing
        # Never fetch favicons from the network in tests.
        websites = self.controller.website_icons
        patch.object(websites, "icon_for", return_value=websites.fallback).start()

    def settings_dialog(self, settings: Settings, **options) -> SettingsDialog:
        return SettingsDialog(settings, website_icons=self.controller.website_icons, **options)

    def show_file_result(self, name: str = "report.txt") -> SearchHit:
        path = self.root / name
        path.touch()
        hit = SearchHit(CatalogItem(path, ItemKind.FILE), 100, "Fixture")
        self.window.set_results([hit], 1)
        return hit

    def menu_titles(self, row: int = 0) -> dict[str, QAction]:
        """The entries of the row's own menu by title, without the shown shortcut."""
        shown = {}

        def collect(menu, _point):
            shown.update(
                {
                    action.text().partition("\t")[0]: action
                    for action in menu.actions()
                    if not action.isSeparator()
                }
            )

        with patch("winlauncher.ui.result_menu.Menu.exec", collect):
            self.window.context_menu(
                self.window.results.visualItemRect(self.window.results.item(row)).center()
            )
        return shown
