"""Regression checks for scheduling and actions while search results change."""

from __future__ import annotations

import gc
import json
import os
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import Future
from dataclasses import dataclass, replace
from datetime import datetime
from functools import partial
from pathlib import Path
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, QLocale, QPoint, Qt, QTimer
from PySide6.QtGui import QAction, QColor, QKeyEvent, QKeySequence, QShortcut
from PySide6.QtTest import QSignalSpy, QTest
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
)

import winlauncher
from winlauncher.actions import ExplorerTarget
from winlauncher.calculator import Calculation
from winlauncher.catalog import long_paths
from winlauncher.catalog.model import CatalogItem, CatalogSource, FolderDepth, ItemKind
from winlauncher.catalog.priority import FolderPriority
from winlauncher.commands import MenuCommand
from winlauncher.platform.changes import FileChange, FolderChange, WatchFailed, WatchRestored
from winlauncher.platform.gesture import (
    ExplorerTyping,
    FolderJumpRequested,
    InputUnavailable,
    ViewKind,
)
from winlauncher.plugins.api import PluginAction, PluginItem
from winlauncher.plugins.host import ItemMenu
from winlauncher.plugins.search import PluginHit
from winlauncher.releases import Release
from winlauncher.search.commands import CommandHit
from winlauncher.search.query_parser import parse_query
from winlauncher.search.ranking import SearchHit
from winlauncher.search.syntax_help import SyntaxTip
from winlauncher.settings import Settings, SettingsFile, settings_from_json
from winlauncher.ui.bar_placement import COMPACT_WIDTH, EXPANDED_WIDTH, BarPlacement
from winlauncher.ui.controller import BAR_PLACEMENT_FILE, LauncherController
from winlauncher.ui.dialogs import bring_to_front, run_modal
from winlauncher.ui.exclude_dialog import ExcludeFolderDialog, FolderChoice, PatternDialog
from winlauncher.ui.file_transfer import DROPEFFECT_COPY, DROPEFFECT_MOVE, PREFERRED_DROP_EFFECT
from winlauncher.ui.garbage import GuiThreadCollector
from winlauncher.ui.indexing import IndexJobKind
from winlauncher.ui.messages import MessageDialog, message
from winlauncher.ui.plugins import ask_text
from winlauncher.ui.search_session import PendingAction
from winlauncher.ui.settings import SearchFolderList, SettingsDialog, format_advanced_rules
from winlauncher.ui.tasks import TaskCategory
from winlauncher.ui.theme import colors
from winlauncher.ui.widgets import NUMBER_FIELD_WIDTH, InfoDialog, pick_path
from winlauncher.ui.window import EXPLORER_RIGHT_GAP, EXPLORER_WIDTH, SHADOW_MARGIN
from winlauncher.websites import WebsiteQuery, WebsiteShortcut, WebsiteTarget

DIALOG = ViewKind.FILE_DIALOG
EXPLORER_TERMINAL = MenuCommand(
    "Windows Terminal",
    'wt.exe -d "{folder}"',
    explorer_search=True,
    search_keywords=("wt", "terminal"),
)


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


class UiFlowTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)
        # As in the application: a controller left behind must never be freed on a
        # worker thread, where destroying its widgets crashes Qt.
        cls.collector = GuiThreadCollector(cls.app)

    def setUp(self):
        self.addCleanup(gc.collect)  # Runs last: frees this test's Qt objects right here.
        # A virus scanner or the search indexer may still hold the fresh catalog for a
        # moment; a folder left in %TEMP% then is no failure of the test.
        self.temporary = tempfile.TemporaryDirectory(
            prefix="winlauncher-flow-", ignore_cleanup_errors=True
        )
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name) / "library"
        self.root.mkdir()
        self.data = self.root.parent / "state"
        SettingsFile(self.data / "settings.json").save(
            Settings(roots=(str(self.root),), index_apps=False, index_windows_tools=False)
        )
        with (
            patch("winlauncher.ui.controller.BackgroundTasks", DeferredTasks),
            patch.object(LauncherController, "_start_monitor"),
            patch("winlauncher.ui.tray.QSystemTrayIcon.isSystemTrayAvailable", return_value=False),
        ):
            self.controller = LauncherController(self.data, hooks=False)
        self.addCleanup(self.controller.close)
        # Never launch real files or Explorer windows from tests.
        self.launch = patch.object(self.controller.actions, "open").start()
        self.reveal = patch.object(self.controller.actions, "reveal").start()
        self.addCleanup(patch.stopall)
        self.app.processEvents()
        self.controller.keyboard_timer.stop()
        self.controller.watch_timer.stop()
        self.controller.window.show()
        self.tasks: DeferredTasks = self.controller.tasks
        self.tasks.finish(TaskCategory.INDEX)
        self.tasks.finish(TaskCategory.SEARCH)
        self.window = self.controller.window
        self.indexing = self.controller.indexing
        # Never fetch favicons from the network in tests.
        websites = self.controller.website_icons
        patch.object(websites, "icon_for", return_value=websites.fallback).start()

    def settings_dialog(self, settings: Settings, **options) -> SettingsDialog:
        return SettingsDialog(settings, website_icons=self.controller.website_icons, **options)

    def test_a_plugin_answer_shows_in_the_calculation_row_once_it_arrives(self):
        answer = Calculation("5 km in mi", "3.10686 mi", "5 km")
        host = self.controller.plugins
        with (
            patch.object(host, "answering", return_value=True),
            patch.object(host, "answer", return_value=answer) as asked,
        ):
            self.window.query.setText("5 km in mi")
            self.assertTrue(self.window.calculation_row.isHidden())  # Asked after a pause.
            self.controller.plugin_answers.ask()
            self.tasks.finish(TaskCategory.ANSWER)
        asked.assert_called_once_with("5 km in mi", self.controller.settings.plugins)
        self.assertEqual(self.window.calculation_row.result.text(), "= 3.10686 mi")
        self.assertEqual(self.window.calculation_row.detail.text(), "5 km")
        QTest.keyClick(self.window.query, Qt.Key.Key_Return)
        self.assertEqual(self.app.clipboard().text(), "3.10686 mi")
        self.window.query.setText("5 km in m")  # Another text: the old answer goes.
        self.assertTrue(self.window.calculation_row.isHidden())

    def test_arithmetic_needs_no_plugin_and_explorer_asks_none(self):
        host = self.controller.plugins
        with patch.object(host, "answering", return_value=True):
            self.window.query.setText("2 * 21")
            self.controller.plugin_answers.ask()
            self.assertEqual(self.tasks.count(TaskCategory.ANSWER), 0)
            self.assertEqual(self.window.calculation_row.result.text(), "= 42")
            self.window._set_explorer_mode(True, self.root)
            self.window.query.setText("5 km in mi")
            self.controller.plugin_answers.ask()
            self.assertEqual(self.tasks.count(TaskCategory.ANSWER), 0)
            self.window._set_explorer_mode(False, None)

    def test_while_an_answer_runs_only_the_newest_text_is_asked_next(self):
        host = self.controller.plugins
        with (
            patch.object(host, "answering", return_value=True),
            patch.object(host, "answer", return_value=None),
        ):
            for text in ("5 km", "5 km in", "5 km in mi"):
                self.window.query.setText(text)
                self.controller.plugin_answers.ask()
            self.assertEqual(self.tasks.count(TaskCategory.ANSWER), 1)
            self.tasks.finish(TaskCategory.ANSWER)  # Then the newest text, once.
            self.assertEqual(self.tasks.count(TaskCategory.ANSWER), 2)
            self.assertEqual(self.tasks.jobs[-1].work.args[0], "5 km in mi")

    def test_the_first_start_is_only_when_no_settings_existed(self):
        self.assertFalse(self.controller.first_start)
        fresh = self.root.parent / "fresh"
        with (
            patch("winlauncher.ui.controller.BackgroundTasks", DeferredTasks),
            patch.object(LauncherController, "_start_monitor"),
            patch("winlauncher.ui.tray.QSystemTrayIcon.isSystemTrayAvailable", return_value=False),
            patch("winlauncher.settings.default_roots", return_value=()),
        ):
            first = LauncherController(fresh, hooks=False)
        self.addCleanup(first.close)
        self.assertTrue(first.first_start)
        self.assertTrue((fresh / "settings.json").is_file())

    def test_the_welcome_shows_the_bar_or_the_folder_settings(self):
        def answer(folders: bool):
            def run(dialog):
                self.assertIn(self.root.name, dialog.findChild(QLabel, "factValue").text())
                self.assertEqual(dialog.autostart.isChecked(), os.name == "nt")
                if folders:
                    dialog._choose_folders()
                else:
                    dialog.accept()
                return dialog.result()

            return patch("winlauncher.ui.controller.run_modal", run)

        self.window.hide()
        # Never the real Startup folder: the switch is on at first and would be applied.
        autostart = patch.object(self.controller, "_toggle_autostart_from_tray").start()
        patch.object(self.controller, "_sync_autostart").start()  # Not this machine's state.
        self.controller.tray.autostart.setChecked(False)
        with answer(False), patch.object(self.controller, "edit_settings") as settings:
            self.controller.welcome()
        self.assertTrue(self.window.isVisible())
        settings.assert_not_called()
        if os.name == "nt":
            autostart.assert_called_with(True)
        self.window.hide()
        with answer(True), patch.object(self.controller, "edit_settings") as settings:
            self.controller.welcome()
        settings.assert_called_once_with("Search folders")
        self.assertFalse(self.window.isVisible())

    def test_search_folders_show_and_change_their_depth(self):
        projects, docs = str(self.root / "Projects"), str(self.root / "Docs")
        settings = replace(
            self.controller.settings,
            roots=(projects, docs),
            folder_depths=(FolderDepth(projects, 3),),
        )
        dialog = self.settings_dialog(settings)
        folders = dialog.roots
        texts = [folders.list.item(row).text() for row in range(folders.list.count())]
        self.assertEqual(texts, [f"{projects}   ·   3 levels", docs])
        self.assertFalse(folders.depth.isEnabled())  # Nothing selected yet.
        folders.list.setCurrentRow(1)
        self.assertEqual(folders.depth.currentData(), None)
        folders.depth.setCurrentIndex(folders.depth.findData(2))
        folders.depth.activated.emit(folders.depth.currentIndex())
        folders.list.setCurrentRow(0)
        self.assertEqual(folders.depth.currentData(), 3)
        read = dialog.read_settings()
        self.assertEqual(read.roots, (projects, docs))
        self.assertEqual(read.folder_depths, (FolderDepth(projects, 3), FolderDepth(docs, 2)))

    def test_search_folders_count_their_entries_and_preview_a_depth(self):
        for name in ("a/b/c/one.txt", "a/b/c/two.txt", "a/top.txt"):
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("x", encoding="utf-8")
        self.indexing.request_full()
        self.tasks.finish(TaskCategory.INDEX)
        self.controller.edit_settings("Search folders")
        dialog = self.controller.settings_dialog
        self.addCleanup(dialog.reject)
        folders = dialog.roots
        listed = self.controller.store.count_listed(CatalogSource(self.root).id)
        self.assertIn(f"{listed:,} entries", folders.list.item(0).text())
        folders.list.setCurrentRow(0)
        self.assertTrue(folders.effect.isHidden())  # All levels: nothing goes.
        folders.depth.setCurrentIndex(folders.depth.findData(1))
        folders.depth.activated.emit(folders.depth.currentIndex())
        self.assertIn("1 level", folders.list.item(0).text())
        self.assertIn(f"of the {listed:,} entries listed now go", folders.effect.text())

    def test_analysis_suggestions_fill_in_the_settings_before_saving(self):
        from winlauncher.catalog.analysis import Suggestion, SuggestionKind

        low = str(self.root / "Old")
        suggestions = [
            Suggestion(SuggestionKind.DEPTH, str(self.root), 900, 0, 3),
            Suggestion(SuggestionKind.PROJECTS, "", 800, 0),
            Suggestion(SuggestionKind.LOWER, low, 700, 0),
        ]
        self.controller.edit_settings("Search folders")
        dialog = self.controller.settings_dialog
        self.addCleanup(dialog.reject)
        shown = []

        def tick_all(parent, title, text, choices):
            shown.extend(choices)
            return frozenset(choice.key for choice in choices)

        with (
            patch("winlauncher.ui.settings.analyze", return_value=suggestions),
            patch("winlauncher.ui.settings.choose_items", tick_all),
        ):
            dialog.analyze_catalog()
            self.assertFalse(dialog.analyze_button.isEnabled())  # Working on a worker.
            self.assertEqual(shown, [])
            self.tasks.finish(TaskCategory.PREFETCH)
        self.assertTrue(dialog.analyze_button.isEnabled())
        self.assertEqual([c.label for c in shown], [s.title for s in suggestions])
        read = dialog.read_settings()
        self.assertEqual(read.folder_depths, (FolderDepth(str(self.root), 3),))
        self.assertTrue(read.code_projects_top_level)
        self.assertEqual(read.folder_priorities[-1], FolderPriority(low, -20, "low"))
        self.assertEqual(self.controller.settings.folder_depths, ())  # Not saved yet.

    def test_settings_export_and_import_replace_everything_after_asking(self):
        exported = self.root.parent / "exported.json"
        self.controller.edit_settings()
        dialog = self.controller.settings_dialog
        dialog.limit.setValue(17)  # Unsaved, but exported as shown.
        with (
            patch("winlauncher.ui.settings.pick_save_path", return_value=exported),
            patch("winlauncher.ui.settings.message") as told,
        ):
            dialog.export_settings()
        self.assertEqual(told.call_args.args[1], "Settings exported")
        self.assertEqual(json.loads(exported.read_text(encoding="utf-8"))["max_results"], 17)
        self.assertNotEqual(self.controller.settings.max_results, 17)
        with (
            patch("winlauncher.ui.settings.pick_path", return_value=exported),
            patch("winlauncher.ui.settings.ask", return_value=False),
        ):
            dialog.import_settings()
        self.assertNotEqual(self.controller.settings.max_results, 17)
        with (
            patch("winlauncher.ui.settings.pick_path", return_value=exported),
            patch("winlauncher.ui.settings.ask", return_value=True),
        ):
            dialog.import_settings()
        self.assertEqual(self.controller.settings.max_results, 17)
        self.app.processEvents()  # The old window closes, a new one shows the import.
        reopened = self.controller.settings_dialog
        self.assertIsNot(reopened, dialog)
        self.assertEqual(reopened.limit.value(), 17)
        reopened.reject()

    def test_a_question_mark_lists_the_syntax_and_enter_types_the_filter(self):
        (self.root / "report.txt").touch()
        self.window.query.setText("? date")
        self.controller.search.run()
        self.tasks.finish(TaskCategory.SEARCH)
        rows = [
            self.window.results.item(i).data(Qt.ItemDataRole.UserRole)
            for i in range(self.window.results.count())
        ]
        self.assertTrue(rows)
        self.assertTrue(all(isinstance(row.hit, SyntaxTip) for row in rows))
        self.assertEqual(rows[0].name, "date:today")
        self.window.results.setCurrentRow(0)
        self.window.open_selected()
        self.assertEqual(self.window.query.text(), "date:")
        self.assertTrue(self.window.isVisible())
        self.launch.assert_not_called()

    def test_run_as_administrator_waits_for_the_typed_query_and_needs_an_app(self):
        old_app = CatalogItem(self.root / "cmd.exe", ItemKind.APP)
        new_app = CatalogItem(self.root / "regedit.exe", ItemKind.APP)
        document = CatalogItem(self.root / "notes.txt", ItemKind.FILE)
        found = {"cmd": [old_app], "regedit": [new_app], "notes": [document]}

        def search(query, *_args, **_kwargs):
            return [SearchHit(item, 900, "Exact name") for item in found[query.terms[0]]]

        patch.object(self.controller.search.service, "search", side_effect=search).start()
        elevate = patch.object(self.controller.actions, "run_as_administrator").start()
        self.window.show()
        self.window.query.setText("cmd")
        self.controller.search.run()
        self.tasks.finish(TaskCategory.SEARCH)
        self.window.query.setText("regedit")
        # The old app is still selected, but Ctrl+Shift+Enter means the typed query.
        self.window.run_selected_as_administrator()
        self.tasks.finish(TaskCategory.SEARCH)
        self.tasks.finish(TaskCategory.ACTION)
        elevate.assert_called_once_with(new_app.path)
        self.window.show()
        self.window.query.setText("notes")
        self.controller.search.run()
        self.tasks.finish(TaskCategory.SEARCH)
        actions = self.tasks.count(TaskCategory.ACTION)
        self.window.run_selected_as_administrator()
        # A document cannot run as administrator.
        self.assertEqual(self.tasks.count(TaskCategory.ACTION), actions)
        elevate.assert_called_once()

    def test_website_enter_waits_for_current_query_and_keeps_local_results(self):
        site = WebsiteShortcut("az", "Amazon", "https://www.amazon.de/s?k=%s")
        self.controller.settings = replace(self.controller.settings, websites=(site,))
        (self.root / "az Book.txt").touch()
        local = SearchHit(CatalogItem(self.root / "az Book.txt", ItemKind.FILE), 900, "Exact name")
        search = patch.object(self.controller.search.service, "search", return_value=[local])
        search = search.start()
        self.window.query.setText("az old")
        self.controller.search.run()
        self.tasks.finish(TaskCategory.SEARCH)
        stale = self.window.selected_hit()
        self.window.query.setText("az C++ Book & More")
        # The old results stay visible while the new search runs; nothing flickers.
        self.assertEqual(self.window.selected_hit(), stale)
        with patch(
            "winlauncher.ui.controller.QDesktopServices.openUrl", return_value=True
        ) as browser:
            self.controller.search.request_open(stale)
            browser.assert_not_called()
            self.tasks.finish(TaskCategory.SEARCH)
            browser.assert_called_once()
            self.assertEqual(
                bytes(browser.call_args.args[0].toEncoded()).decode(),
                "https://www.amazon.de/s?k=C%2B%2B%20Book%20%26%20More",
            )
        # The catalog search is the typed text itself, so its history and highlighting work.
        self.assertEqual(search.call_args.args[0], parse_query("az C++ Book & More"))
        first = self.window.results.item(0).data(Qt.ItemDataRole.UserRole)
        self.assertIsInstance(first.hit, WebsiteTarget)
        self.assertEqual(first.name, "Search Amazon for C++ Book & More")
        self.assertIsNone(first.file_hit)
        self.assertEqual(self.window.results.item(1).data(Qt.ItemDataRole.UserRole).hit, local)
        self.launch.assert_not_called()
        self.window.show()
        self.controller.search.run()
        self.tasks.finish(TaskCategory.SEARCH)
        self.window.results.setCurrentRow(1)
        self.window.open_selected()
        self.tasks.finish(TaskCategory.ACTION)
        self.launch.assert_called_once()
        self.assertEqual(
            self.launch.call_args.args[1], parse_query("az C++ Book & More").history_key
        )
        self.window.show()
        self.window.results.setCurrentRow(0)
        self.window.copy_target()
        self.assertEqual(self.app.clipboard().text(), first.target)
        self.assertEqual(self.window.status.text(), "URL copied to clipboard")
        self.window.reveal_selected()
        self.window.favorite_selected()
        self.reveal.assert_not_called()
        self.assertFalse(self.controller.favorite_pending)

    def test_website_keywords_respect_scope_filters_and_literal_search_text(self):
        site = WebsiteShortcut("yt", "YouTube", "https://www.youtube.com/results?search_query=%s")
        self.controller.settings = replace(self.controller.settings, websites=(site,))
        self.window.query.setText('yt "Unfinished type:unknown')
        query = self.controller.search.current_query()
        self.assertIsInstance(query, WebsiteQuery)
        hits = self.controller.search._work(query, self.controller.settings, threading.Event()).hits
        self.assertEqual(len(hits), 1)
        self.assertIn("%22Unfinished%20type%3Aunknown", hits[0].url)
        self.window.query.setText("yt tutorial")
        self.window.kind = ItemKind.FILE
        self.assertNotIsInstance(self.controller.search.current_query(), WebsiteQuery)
        self.window.kind = None
        self.window.scope = self.root
        self.assertNotIsInstance(self.controller.search.current_query(), WebsiteQuery)

    def test_website_browser_failure_is_reported(self):
        hit = WebsiteTarget("Example", "ex", "https://example.org/")
        with (
            patch("winlauncher.ui.controller.QDesktopServices.openUrl", return_value=False),
            patch("winlauncher.ui.controller.messages.message") as warning,
        ):
            self.controller.open_item(hit, "")
        warning.assert_called_once()
        self.launch.assert_not_called()

    def show_file_result(self, name: str = "report.txt") -> SearchHit:
        path = self.root / name
        path.touch()
        hit = SearchHit(CatalogItem(path, ItemKind.FILE), 100, "Fixture")
        self.window.set_results([hit], 1)
        return hit

    def test_copy_and_cut_put_the_selected_file_on_the_clipboard_for_explorer(self):
        hit = self.show_file_result()
        for key, effect in ((Qt.Key.Key_C, DROPEFFECT_COPY), (Qt.Key.Key_X, DROPEFFECT_MOVE)):
            with self.subTest(key=key):
                self.app.clipboard().clear()
                QTest.keyClick(self.window.query, key, Qt.KeyboardModifier.ControlModifier)
                data = self.app.clipboard().mimeData()
                self.assertEqual([Path(url.toLocalFile()) for url in data.urls()], [hit.item.path])
                self.assertEqual(
                    struct.unpack("<I", data.data(PREFERRED_DROP_EFFECT).data()), (effect,)
                )
        # Selected query text keeps the ordinary text copy.
        self.window.query.setText("report")
        self.window.query.selectAll()
        QTest.keyClick(self.window.query, Qt.Key.Key_C, Qt.KeyboardModifier.ControlModifier)
        self.assertEqual(self.app.clipboard().text(), "report")
        self.assertFalse(self.app.clipboard().mimeData().hasUrls())

    def test_windows_context_menu_opens_from_the_menu_or_with_shift(self):
        hit = self.show_file_result()
        point = self.window.results.visualItemRect(self.window.results.item(0)).center()
        with patch.object(self.controller, "show_shell_menu") as shell_menu:
            with patch.object(
                QApplication,
                "keyboardModifiers",
                return_value=Qt.KeyboardModifier.ShiftModifier,
            ):
                self.window.context_menu(point)  # Shift skips WinLauncher's own menu.
            shell_menu.assert_called_once_with(hit, True)

            def choose_more_options():
                for menu in self.window.findChildren(QMenu):
                    if menu.isVisible():
                        actions = {a.text().partition("\t")[0]: a for a in menu.actions()}
                        menu.close()
                        actions["More options…"].trigger()

            QTimer.singleShot(20, choose_more_options)
            self.window.context_menu(point)
            shell_menu.assert_called_with(hit, False)

    def test_windows_context_menu_opens_only_after_a_worker_asked_the_drive(self):
        hit = self.show_file_result()
        with (
            patch("winlauncher.platform.shell_menu.show_shell_menu", return_value=False) as menu,
            patch.object(self.window, "isVisible", return_value=True),
        ):
            self.controller.show_shell_menu(hit, False)
            menu.assert_not_called()  # A dead server must not freeze the GUI thread.
            self.tasks.finish(TaskCategory.ACTION)
        menu.assert_called_once_with(hit.item.path, extended=False)

    def test_own_menu_commands_show_for_their_kind_and_run(self):
        folder = self.root / "project"
        folder.mkdir()
        terminal = MenuCommand("Terminal here", "cmd.exe")
        editor = MenuCommand("Edit", 'code "{path}"', folders=False, files=True)
        c = self.controller
        c.apply_settings(replace(c.settings, menu_commands=(terminal, editor)))
        file_hit = self.show_file_result()
        folder_hit = SearchHit(CatalogItem(folder, ItemKind.FOLDER), 100, "Fixture")
        app_hit = SearchHit(CatalogItem(self.root / "Tool.lnk", ItemKind.APP), 100, "Fixture")
        shown = {}

        def choose(kind: ItemKind):
            for menu in self.window.findChildren(QMenu):
                if menu.isVisible():
                    actions = {a.text().partition("\t")[0]: a for a in menu.actions()}
                    shown[kind] = actions.keys()
                    menu.close()
                    if kind == ItemKind.FOLDER:
                        shown["icon"] = actions[terminal.title].icon()
                        actions[terminal.title].trigger()

        for hit in (file_hit, app_hit, folder_hit):
            self.window.set_results([hit], 1)
            point = self.window.results.visualItemRect(self.window.results.item(0)).center()
            QTimer.singleShot(20, partial(choose, hit.item.kind))
            self.window.context_menu(point)
        self.assertIn(editor.title, shown[ItemKind.FILE])
        self.assertNotIn(terminal.title, shown[ItemKind.FILE])
        self.assertTrue({editor.title, terminal.title}.isdisjoint(shown[ItemKind.APP]))
        self.assertIn(terminal.title, shown[ItemKind.FOLDER])
        self.assertNotIn(editor.title, shown[ItemKind.FOLDER])
        self.assertFalse(self.window.isVisible())
        with patch("winlauncher.actions.shell.run_command") as run:
            self.tasks.finish(TaskCategory.ACTION)
        run.assert_called_once_with("cmd.exe", folder)
        if os.name == "nt":  # The icon of cmd.exe, the program the command runs.
            self.assertFalse(shown["icon"].isNull())

    @unittest.skipUnless(os.name == "nt", "Windows shell context menus")
    def test_windows_context_menu_is_built_by_the_shell(self):
        from winlauncher.platform.shell_menu import menu_item_count

        hit = self.show_file_result()
        self.assertGreater(menu_item_count(hit.item.path), 0)
        self.assertGreater(menu_item_count(self.root), 0)
        with self.assertRaisesRegex(OSError, "no context menu"):
            menu_item_count(self.root / "missing.txt")

    def test_dragging_a_result_offers_its_file_or_url_without_moving_it(self):
        hit = self.show_file_result()
        data = self.window.results.mimeData([self.window.results.item(0)])
        self.assertEqual([Path(url.toLocalFile()) for url in data.urls()], [hit.item.path])
        website = WebsiteTarget("Example", "ex", "https://example.org/")
        self.window.set_results([website], 1)
        data = self.window.results.mimeData([self.window.results.item(0)])
        self.assertEqual(data.text(), "https://example.org/")
        self.assertTrue(self.window.results.dragEnabled())

    def test_footer_hint_follows_what_enter_acts_on(self):
        self.show_file_result()
        self.assertIn("Ctrl+C copy file", self.window.hint.text())
        folder = self.root / "hinted"
        folder.mkdir()
        self.window.set_results([SearchHit(CatalogItem(folder, ItemKind.FOLDER), 1, "Fixture")], 1)
        self.assertIn("Tab search inside", self.window.hint.text())
        self.window.set_results([WebsiteTarget("Example", "ex", "https://example.org/")], 1)
        self.assertIn("open in browser", self.window.hint.text())
        self.window.query.setText("2 + 2")
        self.assertEqual(self.window.hint.text(), "↵ copy result")
        self.window.query.clear()
        self.window.set_results([], 1)
        self.assertTrue(self.window.hint.isHidden())

    def test_unmatched_words_offer_a_content_search_on_enter(self):
        self.window.query.setText("tax notice")
        with patch("winlauncher.ui.search_session.native_availability") as availability:
            availability.return_value.module = object()
            self.controller.search.run()
            self.tasks.finish(TaskCategory.SEARCH)
        self.assertEqual(self.window.content_search, 'contains:"tax notice"')
        self.assertIn("Search inside files", self.window.empty.text())
        QTest.keyClick(self.window.query, Qt.Key.Key_Return)
        self.assertEqual(self.window.query.text(), 'contains:"tax notice"')
        # Query syntax is never rewritten into a content search.
        self.window.query.setText("ext:pdf tax")
        self.controller.search.run()
        self.tasks.finish(TaskCategory.SEARCH)
        self.assertIsNone(self.window.content_search)

    def test_deleted_files_are_dimmed_and_refresh_their_folder_instead_of_opening(self):
        gone = SearchHit(CatalogItem(self.root / "gone.txt", ItemKind.FILE), 100, "Fixture")
        kept = self.show_file_result("kept.txt")
        results = self.controller.search._work(
            parse_query("x"), self.controller.settings, threading.Event()
        )
        self.assertEqual(results.missing, frozenset())
        with patch.object(self.controller.search.service, "search", return_value=[gone, kept]):
            results = self.controller.search._work(
                parse_query("x"), self.controller.settings, threading.Event()
            )
        self.assertEqual(results.missing, frozenset({gone.item.path}))
        self.window.set_results(results.hits, 1, missing=results.missing)
        rows = [self.window.results.item(i).data(Qt.ItemDataRole.UserRole) for i in range(2)]
        self.assertEqual([row.missing for row in rows], [True, False])
        self.assertTrue(rows[0].location.startswith("Deleted"))
        with patch.object(self.indexing, "request_folder") as refresh:
            self.controller.open_item(gone, "x")
        refresh.assert_called_once_with(self.root)
        self.launch.assert_not_called()
        self.assertIn("no longer exists", self.window.status.text())

    def test_filtered_results_show_cached_size_and_modification_date(self):
        modified = datetime(2026, 2, 15, 12, 34).timestamp()
        hit = SearchHit(
            CatalogItem(self.root / "report.json", ItemKind.FILE, size=1536, modified=modified),
            90,
            "Name wildcard",
        )
        query = parse_query("*.json size:>1kb after:2026-02*")
        for explorer in (False, True):
            with self.subTest(explorer=explorer):
                self.window._set_explorer_mode(explorer, self.root)
                read = AssertionError("GUI filesystem read")
                with (
                    patch.object(Path, "stat", side_effect=read),
                    patch.object(long_paths, "stat", side_effect=read),
                    patch.object(long_paths, "lstat", side_effect=read),
                ):
                    self.window.set_results([hit], 1, query=query)
                    self.assertFalse(self.window.grab().isNull())
                item = self.window.results.item(0)
                metadata = item.data(Qt.ItemDataRole.UserRole).metadata
                self.assertIn(QLocale().formattedDataSize(1536), metadata)
                self.assertIn("Modified 2026-02-15 12:34", metadata)
                self.assertIn(metadata, item.text())
        self.window.set_results([hit], 1, query=parse_query("report"))
        self.assertFalse(self.window.results.item(0).data(Qt.ItemDataRole.UserRole).metadata)

    def test_scan_requests_coalesce_without_cancelling_active_scan(self):
        child = self.root / "nested"
        child.mkdir()
        self.indexing.request_full()
        active = self.indexing.running
        self.indexing.request_folder(child)
        self.indexing.request_full()
        self.assertIs(self.indexing.running, active)
        self.assertFalse(active.cancel.is_set())
        self.assertIn(child, self.indexing.dirty_folders)
        self.assertTrue(self.indexing.full_scan_pending)
        self.tasks.finish(TaskCategory.INDEX)
        self.assertEqual(self.indexing.running.kind, IndexJobKind.FULL)
        self.tasks.finish(TaskCategory.INDEX)
        self.assertEqual(self.indexing.running.kind, IndexJobKind.FOLDER)
        self.assertNotIn(child, self.indexing.dirty_folders)
        self.tasks.finish(TaskCategory.INDEX)
        self.assertIsNone(self.indexing.running)
        self.assertTrue(self.indexing.periodic.isSingleShot())
        self.assertTrue(self.indexing.periodic.isActive())

    def test_watcher_errors_do_not_schedule_scans_and_file_events_do_not_recurse(self):
        c = self.controller
        c.watch_events.put(WatchFailed(self.root, "fixture"))
        c._drain_watch_events()
        self.assertIsNone(self.indexing.running)
        path = self.root / "report.txt"
        path.write_text("fixture")
        indexer = self.indexing.indexer
        with (
            patch.object(indexer, "refresh_files", wraps=indexer.refresh_files) as refresh,
            patch.object(indexer, "scan", side_effect=AssertionError("Recursive repair")),
        ):
            c.watch_events.put(FileChange(path))
            c._drain_watch_events()
            self.tasks.finish(TaskCategory.INDEX)
        refresh.assert_called_once()
        self.assertEqual(c.store.count(), 2)  # The configured folder and the report.

    def test_restored_watch_repairs_its_root_and_clears_only_its_problem(self):
        c = self.controller
        other = self.root.parent / "other"
        c.watch_events.put(WatchFailed(self.root, "fixture"))
        c.watch_events.put(WatchFailed(other, "fixture"))
        c._drain_watch_events()
        c.watch_events.put(WatchRestored(self.root))
        c._drain_watch_events()
        self.assertEqual(self.indexing.running.folder, self.root)
        problems = c.status.problem_text()
        self.assertNotIn(str(self.root) + ";", problems)
        self.assertIn(str(other), problems)

    def test_own_data_directory_changes_are_ignored(self):
        c = self.controller
        c.watch_events.put(FolderChange(self.data))
        c.watch_events.put(FileChange(self.data / "catalog.sqlite3"))
        c._drain_watch_events()
        self.assertIsNone(self.indexing.running)
        self.assertFalse(self.indexing.dirty_files)

    def test_partial_repairs_cannot_postpone_periodic_full_scan(self):
        progress = QSignalSpy(self.indexing.progress)
        self.indexing.request_folder(self.root)
        self.assertTrue(self.indexing.periodic.isActive())
        self.indexing.periodic.stop()  # Simulate expiration while the repair is running.
        self.indexing.request_full()
        with patch("winlauncher.catalog.indexer.SCAN_BATCH_SIZE", 1):
            self.tasks.finish(TaskCategory.INDEX)
        self.assertEqual(progress.count(), 0)
        self.assertEqual(self.indexing.running.kind, IndexJobKind.FULL)
        self.assertFalse(self.indexing.full_scan_pending)
        self.tasks.finish(TaskCategory.INDEX)
        self.assertTrue(self.indexing.periodic.isActive())

    def test_restart_cancels_running_scan_and_discards_queued_repairs(self):
        self.indexing.request_folder(self.root)
        repair = self.indexing.running
        self.indexing.mark_file_dirty(self.root / "stale.txt")
        self.indexing.restart()
        self.assertTrue(repair.cancel.is_set())
        self.assertFalse(self.indexing.dirty_files)
        self.tasks.finish(TaskCategory.INDEX)
        self.assertEqual(self.indexing.running.kind, IndexJobKind.FULL)

    def test_enter_during_debounce_opens_new_result_and_records_matching_query(self):
        first, second = self.root / "first.txt", self.root / "second.txt"
        first.write_text("first")
        second.write_text("second")
        self.indexing.request_full()
        self.tasks.finish(TaskCategory.INDEX)
        self.window.query.setText("first")
        self.controller.search.run()
        self.tasks.finish(TaskCategory.SEARCH)
        self.assertEqual(self.window.selected_hit().item.path, first)
        self.window.query.setText("second")
        # The old result stays visible, but Enter waits for the typed query's results.
        self.assertEqual(self.window.selected_hit().item.path, first)
        self.window.open_selected()
        self.assertIs(self.controller.search.pending, PendingAction.OPEN)
        self.tasks.finish(TaskCategory.SEARCH)
        self.tasks.finish(TaskCategory.ACTION)
        self.launch.assert_called_once_with(second, "second", explorer=None)

    def test_keypad_enter_filter_focus_and_drive_scope_label(self):
        selected = []
        self.window.open_requested.connect(selected.append)
        event = QKeyEvent(
            QKeyEvent.Type.KeyPress, Qt.Key.Key_Enter, Qt.KeyboardModifier.KeypadModifier
        )
        self.assertTrue(self.window.eventFilter(self.window.query, event))
        self.assertEqual(selected, [None])
        self.window.show()
        self.window.kind_actions[2].trigger()
        self.app.processEvents()
        self.assertIs(self.window.focusWidget(), self.window.query)
        self.assertEqual(self.controller.search.current_query().kind, ItemKind.FILE)
        self.assertTrue(self.window.kind_actions[2].isChecked())
        self.window.set_scope(Path(self.root.anchor))
        self.assertIn(self.root.anchor, self.window.clear_scope.text())
        self.window.clear_scope.click()
        self.assertIsNone(self.window.scope)

    def test_footer_type_buttons_shortcuts_and_typed_filters_agree(self):
        window, search = self.window, self.controller.search
        window.query.setText('report type:app contains:"API key"')
        self.assertEqual(search.current_query().kind, ItemKind.APP)
        self.assertTrue(window.kind_buttons[ItemKind.APP].isChecked())
        window.kind_buttons[ItemKind.FILE].click()
        query = search.current_query()
        self.assertEqual(query.kind, ItemKind.FILE)
        self.assertEqual(query.content_text, "API key")
        self.assertEqual(query.terms, ("report",))
        self.assertNotIn("type:", window.query.text())
        self.assertIs(window.focusWidget(), window.query)
        window.kind_buttons[ItemKind.FILE].click()
        self.assertIsNone(search.current_query().kind)
        window.activateWindow()
        QTest.qWait(20)
        for key, expected in (
            (Qt.Key.Key_1, ItemKind.FILE),
            (Qt.Key.Key_2, ItemKind.FOLDER),
            (Qt.Key.Key_3, ItemKind.APP),
            (Qt.Key.Key_0, None),
        ):
            QTest.keyClick(window.query, key, Qt.KeyboardModifier.AltModifier)
            self.assertEqual(search.current_query().kind, expected)
            self.assertEqual(
                sum(b.isChecked() for b in window.kind_buttons.values()), int(expected is not None)
            )
        for text in ("report type:folder", "report type:dir", "report t:dir"):
            window.query.setText(text)
            self.assertEqual(search.current_query().kind, ItemKind.FOLDER)
            self.assertTrue(window.kind_buttons[ItemKind.FOLDER].isChecked())
            window.set_kind(None)
            self.assertIsNone(search.current_query().kind)
        self.assertFalse(window.footer.isHidden())

    def menu_titles(self, row: int) -> dict[str, QAction]:
        """The entries of the row's own menu by title, without the shown shortcut."""
        shown = {}

        def collect(menu, _point):
            shown.update({action.text().partition("\t")[0]: action for action in menu.actions()})

        with patch("winlauncher.ui.window.Menu.exec", collect):
            self.window.context_menu(
                self.window.results.visualItemRect(self.window.results.item(row)).center()
            )
        return shown

    def test_plugin_items_offer_their_actions_and_exclude(self):
        item = PluginItem("u1", "Anna Schmidt", target="tg://resolve?domain=anna")
        hit = PluginHit("telegram", "Telegram", item, 100, "fixture")
        rename = PluginAction("Rename…", lambda item, context: None, icon="pin")
        unknown = PluginAction("Tag", lambda item, context: None, icon="no-such-icon")
        requests = []
        self.window.plugin_action_requested.disconnect()
        self.window.plugin_action_requested.connect(lambda h, a: requests.append((h, a)))
        self.window.plugin_exclude_requested.disconnect()
        self.window.plugin_exclude_requested.connect(lambda h: requests.append((h, "exclude")))
        self.window.set_results([hit], 1)
        self.window.plugin_menu = lambda _hit: ItemMenu((rename, unknown), can_exclude=True)
        titles = self.menu_titles(0)
        self.assertLess(list(titles).index("Rename…"), list(titles).index("Exclude…"))
        self.assertFalse(titles["Rename…"].icon().isNull())
        self.assertTrue(titles["Tag"].icon().isNull())
        titles["Rename…"].trigger()
        titles["Exclude…"].trigger()
        self.assertEqual(requests, [(hit, rename), (hit, "exclude")])
        self.window.plugin_menu = lambda _hit: ItemMenu()
        self.assertNotIn("Exclude…", self.menu_titles(0))

    def test_only_files_offer_open_with(self):
        file = SearchHit(CatalogItem(self.root / "notes.txt", ItemKind.FILE), 100, "fixture")
        folder = SearchHit(CatalogItem(self.root / "docs", ItemKind.FOLDER), 100, "fixture")
        self.window.set_results([file, folder], 1)
        requested = []
        self.window.open_with_requested.disconnect()
        self.window.open_with_requested.connect(requested.append)
        self.menu_titles(0)["Open with…"].trigger()
        self.assertEqual(requested, [file])
        self.assertNotIn("Open with…", self.menu_titles(1))

    def test_a_refresh_of_the_same_query_keeps_selection_and_scroll_position(self):
        hits = [
            SearchHit(CatalogItem(self.root / f"file {n:02}.txt", ItemKind.FILE), 100, "fixture")
            for n in range(60)
        ]
        self.window.set_results(hits, 1)
        self.window.results.setCurrentRow(1)
        bar = self.window.results.verticalScrollBar()
        self.assertGreater(bar.maximum(), 0)
        bar.setValue(bar.maximum() // 2)  # Scrolled with the wheel; row 1 stays selected.
        scrolled = bar.value()
        self.window.set_results(hits, 1)  # A plugin refreshed the same query.
        self.assertEqual(bar.value(), scrolled)
        self.assertEqual(self.window.results.currentRow(), 1)
        self.window.set_results(hits, 1, preserve_selection=False)  # Another query.
        self.assertEqual(bar.value(), 0)
        self.assertEqual(self.window.results.currentRow(), 0)

    def test_the_bar_takes_its_focus_back_from_the_taskbar_twice_at_most(self):
        from winlauncher.platform import windows

        bar = int(self.window.winId())
        foreground = {"hwnd": bar + 1}  # The taskbar keeps taking it back.
        reclaimed = []

        def activate(hwnd):
            reclaimed.append(hwnd)
            return False

        user32 = Mock(GetForegroundWindow=lambda: foreground["hwnd"])
        with (
            patch.object(type(self.window), "_native_focus", return_value=True),
            patch.object(windows, "user32", user32),
            patch.object(windows, "foreground_details", return_value="taskbar"),
            patch.object(windows, "activate_window", activate),
            patch.object(windows, "taskbar_in_front", return_value=True),
            patch("winlauncher.ui.window.QTimer.singleShot"),
        ):
            self.window._taskbar_reclaims = 2
            for _check in range(3):
                self.window._check_activation()
            self.assertEqual(reclaimed, [bar, bar])
            self.window._taskbar_reclaims = 2
            with patch.object(windows, "taskbar_in_front", return_value=False):
                self.window._check_activation()  # Another program in front: left alone.
            foreground["hwnd"] = bar
            self.window._check_activation()  # The bar has it: nothing to do.
        self.assertEqual(reclaimed, [bar, bar])

    def test_menu_actions_reach_their_intents(self):
        requests = []
        for signal, name in (
            (self.window.settings_requested, "settings"),
            (self.window.rescan_requested, "rescan"),
        ):
            signal.disconnect()  # The controller would open a modal dialog.
            signal.connect(lambda name=name: requests.append(name))
        actions = {action.text(): action for action in self.window.menu_button.menu().actions()}
        actions["Settings…"].trigger()
        actions["Refresh catalog"].trigger()
        actions["Expanded view"].trigger()
        self.assertTrue(self.window.expanded)
        self.assertEqual(requests, ["settings", "rescan"])
        actions["Hide"].trigger()
        self.assertFalse(self.window.isVisible())

    def test_gear_opens_the_settings_outside_the_explorer_bar(self):
        requests = []
        self.window.settings_requested.disconnect()  # The controller would open a modal dialog.
        self.window.settings_requested.connect(lambda: requests.append("settings"))
        self.window.settings_button.click()
        self.assertEqual(requests, ["settings"])
        self.window._set_explorer_mode(True, self.root)
        self.assertTrue(self.window.settings_button.isHidden())
        self.window._set_explorer_mode(False, None)
        self.assertFalse(self.window.settings_button.isHidden())

    def test_numbered_shortcuts_open_their_row(self):
        hits = [
            SearchHit(CatalogItem(self.root / name, ItemKind.FILE), 100, "fixture")
            for name in ("first", "second", "third")
        ]
        opened = []
        self.window.open_requested.disconnect()
        self.window.open_requested.connect(opened.append)
        self.window.set_results(hits, 1)
        self.window.open_row(2)
        self.window.open_row(8)  # No ninth result: nothing happens.
        self.assertEqual(opened, [hits[2]])

    def test_command_shortcuts_run_their_command_instead_of_opening(self):
        claude = MenuCommand("Claude", "claude", shortcut="Alt")
        codex = MenuCommand("Codex", "codex", shortcut="Alt+Shift")
        self.window.set_menu_commands((claude, codex))
        folders = [
            SearchHit(CatalogItem(self.root / name, ItemKind.FOLDER), 100, "fixture")
            for name in ("first", "second")
        ]
        file = SearchHit(CatalogItem(self.root / "notes.txt", ItemKind.FILE), 100, "fixture")
        self.window.set_results([*folders, file], 1)
        opened, ran = [], []
        self.window.open_requested.disconnect()
        self.window.open_requested.connect(opened.append)
        self.window.command_requested.disconnect()
        self.window.command_requested.connect(lambda hit, command: ran.append((hit, command)))
        alt, shift = Qt.KeyboardModifier.AltModifier, Qt.KeyboardModifier.ShiftModifier
        ctrl = Qt.KeyboardModifier.ControlModifier
        self.window.results.setCurrentRow(0)
        QTest.keyClick(self.window.query, Qt.Key.Key_Return, alt)
        # Shift+1 types "!" and AltGr+2 "²"; the virtual key still names the digit.
        exclam = QKeyEvent(
            QEvent.Type.KeyPress, Qt.Key.Key_Exclam, ctrl | alt | shift, 0, ord("1"), 0, "!"
        )
        QApplication.sendEvent(self.window.query, exclam)
        QTest.keyClick(self.window.query, Qt.Key.Key_2, ctrl | alt)
        item = self.window.results.item(1)
        point = self.window.results.visualItemRect(item).center()
        with patch("winlauncher.ui.window.QApplication.keyboardModifiers", return_value=alt):
            QTest.mouseClick(self.window.results.viewport(), Qt.MouseButton.LeftButton, alt, point)
            QTest.mouseDClick(self.window.results.viewport(), Qt.MouseButton.LeftButton, alt, point)
        self.assertEqual(
            ran,
            [(folders[0], claude), (folders[0], codex), (folders[1], claude), (folders[1], claude)],
        )
        self.assertEqual(opened, [])
        # Files have no Alt command; unused modifiers keep their old meaning.
        QTest.keyClick(self.window.query, Qt.Key.Key_3, ctrl | alt)
        self.assertEqual(len(ran), 4)
        self.assertIn("No command uses Alt for notes.txt", self.window.status.text())
        self.assertFalse(self.window.run_shortcut(self.window.selected_row(), "Shift"))
        menu_titles = []
        with patch(
            "winlauncher.ui.window.Menu.exec",
            lambda menu, _point: menu_titles.extend(action.text() for action in menu.actions()),
        ):
            self.window.context_menu(
                self.window.results.visualItemRect(self.window.results.item(0)).center()
            )
        self.assertIn("Claude\tAlt+Enter", menu_titles)

    def test_matched_characters_are_highlighted(self):
        from winlauncher.ui.highlight import matched_positions

        self.assertEqual(matched_positions("tomato_salad", ("tom",)), {0, 1, 2})
        self.assertEqual(matched_positions("tabulator_map", ("tom",)), {0, 7, 10})
        self.assertEqual(matched_positions("Löhne.pdf", ("lohn",)), {0, 1, 2, 3})
        self.assertEqual(matched_positions("Straße", ("xyz",)), set())

    def test_unknown_advanced_rule_key_is_rejected(self):
        dialog = self.settings_dialog(self.controller.settings)
        dialog.rule_json.setPlainText('{"extension_priority": []}')
        with patch("winlauncher.ui.settings.message") as warning:
            dialog.save()
        warning.assert_called_once()
        self.assertEqual(dialog.result(), 0)
        dialog.deleteLater()

    def test_folder_priority_errors_name_the_line(self):
        dialog = self.settings_dialog(self.controller.settings)
        dialog.priorities.setPlainText(f"10 | {self.root}\nmany | {self.root}")
        with self.assertRaisesRegex(ValueError, "line 2"):
            dialog.read_settings()
        dialog.priorities.setPlainText(f"10 | {self.root} | high")
        self.assertEqual(dialog.read_settings().folder_priorities[0].weight, 10)
        dialog.deleteLater()

    def test_hiding_configured_explorer_scope_does_not_request_full_scan(self):
        sub = self.root / "sub"
        sub.mkdir()
        before = self.tasks.count(TaskCategory.INDEX)
        self.window.present(text="a", scope=sub)
        self.window.hide()
        QTest.qWait(600)
        self.assertEqual(self.tasks.count(TaskCategory.INDEX), before)
        outside = self.root.parent / "outside"
        outside.mkdir()
        self.window.present(text="a", scope=outside)
        self.window.hide()
        QTest.qWait(600)
        self.assertEqual(self.tasks.count(TaskCategory.INDEX), before + 1)

    def test_full_scan_waits_while_explorer_session_is_open(self):
        self.window.present(text="a", scope=self.root)
        self.indexing.request_full()
        self.assertIsNone(self.indexing.running)
        self.assertTrue(self.indexing.full_scan_pending)
        self.window.hide()
        self.assertEqual(self.indexing.running.kind, IndexJobKind.FULL)

    def test_context_actions_keep_clicked_item_during_async_refresh(self):
        first = SearchHit(CatalogItem(self.root / "first.txt", ItemKind.FILE), 100, "Fixture")
        second = SearchHit(CatalogItem(self.root / "second.txt", ItemKind.FILE), 99, "Fixture")
        received = []
        for signal in (
            self.window.open_requested,
            self.window.reveal_requested,
            self.window.favorite_requested,
        ):
            signal.disconnect()
            signal.connect(received.append)
        self.window.show()
        original_clipboard = self.app.clipboard().text()
        self.addCleanup(lambda: self.app.clipboard().setText(original_clipboard))

        actions = ("Open", "Show in containing folder", "Add to favorites", "Copy path", "Copy")
        for action in actions:
            with self.subTest(action=action):
                self.window.set_results([first], 1)
                received.clear()
                self.app.clipboard().clear()

                def choose(action=action):
                    self.window.set_results([second], 1)
                    for menu in self.window.findChildren(QMenu):
                        if menu.isVisible():
                            # Text after a tab is the displayed shortcut.
                            labels = {
                                item.text().partition("\t")[0]: item for item in menu.actions()
                            }
                            menu.close()  # Even if the action is missing, never block the test.
                            labels[action].trigger()

                timer = QTimer(self.window)
                timer.setSingleShot(True)
                timer.timeout.connect(choose)
                timer.start(20)
                self.window.context_menu(
                    self.window.results.visualItemRect(self.window.results.item(0)).center()
                )
                timer.stop()
                timer.deleteLater()
                if action == "Copy path":
                    self.assertEqual(self.app.clipboard().text(), str(first.item.path))
                elif action == "Copy":
                    copied = self.app.clipboard().mimeData().urls()
                    self.assertEqual([Path(url.toLocalFile()) for url in copied], [first.item.path])
                else:
                    self.assertEqual(received, [first])

    def test_same_query_refresh_does_not_delay_explicit_action(self):
        path = self.root / "report.txt"
        path.write_text("Fixture")
        self.indexing.request_full()
        self.tasks.finish(TaskCategory.INDEX)
        self.window.query.setText("report")
        self.controller.search.run()
        self.tasks.finish(TaskCategory.SEARCH)
        hit = self.window.selected_hit()
        self.controller.search.run()  # A background refresh of the query already displayed.
        self.window.open_requested.emit(hit)
        self.assertIsNone(self.controller.search.pending)
        self.tasks.finish(TaskCategory.ACTION)
        self.launch.assert_called_once_with(path, "report", explorer=None)

    def test_invalid_query_shows_validation_message_without_searching(self):
        before = self.tasks.count(TaskCategory.SEARCH)
        self.window.query.setText("type:unknown")
        self.controller.search.run()
        self.assertEqual(self.tasks.count(TaskCategory.SEARCH), before)
        self.assertIn("type:", self.window.empty.text())
        self.assertFalse(self.window.empty.isHidden())
        self.assertTrue(self.window.results.isHidden())

    def test_empty_query_is_a_bare_bar_and_unmatched_query_says_so(self):
        self.window.query.setText("")
        self.window.set_results([], 1)
        self.assertTrue(self.window.empty.isHidden())
        self.assertTrue(self.window.results.isHidden())
        self.window.query.setText("zzzz-no-such-item")
        self.window.set_results([], 1)
        self.assertFalse(self.window.empty.isHidden())
        self.assertIn("No matches", self.window.empty.text())

    def test_start_list_is_prefetched_while_hidden_and_shown_at_once(self):
        recent = SearchHit(CatalogItem(self.root / "recent.txt", ItemKind.FILE), 100, "Recent")
        (self.root / "recent.txt").touch()
        with patch.object(self.controller.search.service, "search", return_value=[recent]):
            self.window.query.setText("old query")
            self.controller.search.run()
            self.tasks.finish(TaskCategory.SEARCH)
            self.window.hide()  # Prefetches the start list in its own pool.
            self.assertIsNone(self.controller.search.start_list)
            self.tasks.finish(TaskCategory.PREFETCH)
            self.assertEqual(self.controller.search.start_list.results.hits, [recent])
            searches = self.tasks.count(TaskCategory.SEARCH)
            self.window.present()
            # Shown before any search finishes; no rows of "old query" in between.
            self.assertEqual(self.window.selected_hit(), recent)
            self.assertFalse(self.window.results.isHidden())
            # A fresh search confirms it right away, without the typing delay.
            self.assertEqual(self.tasks.count(TaskCategory.SEARCH), searches + 1)
            self.assertFalse(self.controller.search.debounce.isActive())
            self.tasks.finish(TaskCategory.SEARCH)
            self.assertEqual(self.window.selected_hit(), recent)

    def test_catalog_changes_renew_a_hidden_start_list_at_most_once_per_interval(self):
        search = self.controller.search
        self.window.hide()
        self.tasks.finish(TaskCategory.PREFETCH)
        prefetches = self.tasks.count(TaskCategory.PREFETCH)
        for _change in range(5):  # A busy folder: one catalog change after another.
            search.refresh()
        self.assertEqual(self.tasks.count(TaskCategory.PREFETCH), prefetches)
        self.assertTrue(search.prefetch_later.isActive())
        search.prefetch_later.timeout.emit()  # The interval is over.
        self.assertEqual(self.tasks.count(TaskCategory.PREFETCH), prefetches + 1)
        search.refresh()
        self.window.present()
        self.window.hide()  # Hiding renews it at once; the waiting renewal is dropped.
        self.assertFalse(search.prefetch_later.isActive())
        self.assertEqual(self.tasks.count(TaskCategory.PREFETCH), prefetches + 2)

    def test_hiding_while_quitting_prefetches_nothing(self):
        # Quitting closes the worker pools before it hides the bar.
        prefetches = self.tasks.count(TaskCategory.PREFETCH)
        self.controller.search.close()
        self.window.hide()
        self.controller.search.refresh()
        self.assertEqual(self.tasks.count(TaskCategory.PREFETCH), prefetches)

    def test_background_results_are_delivered_after_submit_returns(self):
        from winlauncher.ui.tasks import BackgroundTasks

        tasks = BackgroundTasks()
        self.addCleanup(tasks.close)
        events = []
        tasks.submit(TaskCategory.ACTION, lambda: "done", events.append, events.append)
        events.append("submitted")
        for _ in range(100):
            if len(events) == 2:
                break
            QTest.qWait(20)
        self.assertEqual(events, ["submitted", "done"])

    def test_work_that_never_returns_neither_blocks_the_pool_nor_quitting(self):
        """A plugin hanging on the network must not keep WinLauncher's process alive.

        Otherwise the window would be gone while the next start waits for the
        instance lock. Checked in a process of its own, since only interpreter
        shutdown shows it.
        """
        from winlauncher.ui.tasks import WorkerPool

        pool = WorkerPool(2, "test")
        self.addCleanup(pool.close)
        hanging = threading.Event()
        pool.submit(hanging.wait)
        self.addCleanup(hanging.set)
        self.assertEqual(pool.submit(lambda: 21 * 2).result(timeout=5), 42)
        checkout = Path(winlauncher.__file__).resolve().parent.parent
        script = (
            f"import sys, threading; sys.path.insert(0, {str(checkout)!r});"
            "from winlauncher.ui.tasks import WorkerPool;"
            "pool = WorkerPool(1, 'test'); pool.submit(threading.Event().wait);"
            "threading.Event().wait(0.3); pool.close()"
        )
        finished = subprocess.run(  # noqa: S603 - this interpreter, a literal script.
            [sys.executable, "-I", "-c", script], timeout=60, capture_output=True
        )
        self.assertEqual((finished.returncode, finished.stderr), (0, b""))

    def test_unrepresentable_modified_date_does_not_break_details(self):
        hit = SearchHit(
            CatalogItem(self.root / "old.txt", ItemKind.FILE, modified=1e30), 100, "Fixture"
        )
        self.window.set_results([hit], 1)
        self.window.update_detail()
        self.assertIn("Unknown", self.window.detail.text())

    def test_input_and_watch_diagnostics_survive_index_updates(self):
        c = self.controller
        c.keyboard_events.put(InputUnavailable("Keyboard unavailable"))
        c._drain_keyboard()
        c.watch_events.put(WatchFailed(self.root, "Watch failed"))
        c._drain_watch_events()
        self.indexing.request_full()
        self.indexing.progress.emit(500)
        self.tasks.finish(TaskCategory.INDEX)
        for text in (self.window.activity.text(), c.tray.icon.toolTip()):
            self.assertIn("Keyboard unavailable", text)
            self.assertIn("Folder watch unavailable", text)

    def test_ui_settings_preserve_scope_and_do_not_restart_index_or_monitor(self):
        c = self.controller
        self.window.set_scope(self.root)
        before = self.tasks.count(TaskCategory.INDEX)
        with patch.object(c, "_start_monitor") as monitor:
            c.apply_settings(replace(c.settings, max_results=20))
        monitor.assert_not_called()
        self.assertEqual(self.tasks.count(TaskCategory.INDEX), before)
        self.assertEqual(self.window.scope, self.root)
        self.assertEqual(c.settings_file.load().max_results, 20)

    def test_indexing_settings_restart_monitor_and_rescan(self):
        c = self.controller
        self.window.set_scope(self.root)
        before = self.tasks.count(TaskCategory.INDEX)
        with patch.object(c, "_start_monitor") as monitor:
            c.apply_settings(replace(c.settings, excluded_patterns=("build",)))
        monitor.assert_called_once()
        self.assertEqual(self.tasks.count(TaskCategory.INDEX), before + 1)
        self.assertIsNone(self.window.scope)

    def test_calculation_is_selected_copied_and_left_with_the_arrow_keys(self):
        window = self.window
        (self.root / "report.txt").write_text("Fixture")
        sum_file = self.root / "1+1.txt"
        sum_file.write_text("Fixture")
        self.indexing.request_full()
        self.tasks.finish(TaskCategory.INDEX)
        window.query.setText("report")
        self.controller.search.run()
        self.tasks.finish(TaskCategory.SEARCH)
        self.assertTrue(window.calculation_row.isHidden())
        window.query.setText("200 + 10%")
        self.assertFalse(window.calculation_row.isHidden())
        self.assertTrue(window.calculation_selected)
        self.assertIn("= 220", window.calculation_row.result.text())
        QTest.keyClick(window.query, Qt.Key.Key_Return)
        self.assertEqual(QApplication.clipboard().text(), "220")
        self.launch.assert_not_called()
        # A file whose name is also a calculation: the result row comes first.
        window.query.setText("1+1")
        self.controller.search.run()
        self.tasks.finish(TaskCategory.SEARCH)
        self.assertEqual(
            window.results.item(0).data(Qt.ItemDataRole.UserRole).hit.item.path, sum_file
        )
        self.assertTrue(window.calculation_selected)
        self.assertIsNone(window.selected_hit())
        QTest.keyClick(window.query, Qt.Key.Key_Down)
        self.assertFalse(window.calculation_selected)
        self.assertEqual(window.selected_hit().item.path, sum_file)
        QTest.keyClick(window.query, Qt.Key.Key_Up)
        self.assertTrue(window.calculation_selected)
        window.query.setText("1+1 report")
        self.assertTrue(window.calculation_row.isHidden())
        self.assertFalse(window.calculation_selected)

    def test_number_fields_show_values_and_clamp_typed_numbers(self):
        dialog = self.settings_dialog(self.controller.settings)
        dialog.show()
        QApplication.processEvents()
        field = dialog.content_threads
        self.assertEqual(field.text(), str(self.controller.settings.content_search_threads))
        # Qt 6.12 collapsed the text area of styled spin boxes to one pixel.
        self.assertEqual(field.width(), NUMBER_FIELD_WIDTH)
        field.setText("")
        self.assertEqual(field.value(), self.controller.settings.content_search_threads)
        field.setText("99")
        self.assertEqual(field.value(), 16)
        field.setValue(4)
        QTest.keyClick(field, Qt.Key.Key_Up)
        self.assertEqual(field.text(), "5")
        dialog.deleteLater()

    def test_search_settings_save_and_refresh_without_reindexing(self):
        c = self.controller
        self.window.set_scope(self.root)
        indexed = self.tasks.count(TaskCategory.INDEX)
        for threads in (1, 8):
            with self.subTest(threads=threads):
                dialog = self.settings_dialog(c.settings, save=c.apply_settings)
                dialog.show()
                dialog.content_threads.setValue(threads)
                c.search.run()
                previous_cancel = c.search.running
                with patch.object(c, "_start_monitor") as monitor:
                    dialog.save()
                self.assertTrue(dialog.isVisible())
                self.assertEqual(c.settings_file.load().content_search_threads, threads)
                self.assertTrue(previous_cancel.is_set())
                self.assertEqual(self.tasks.count(TaskCategory.INDEX), indexed)
                self.assertEqual(self.window.scope, self.root)
                monitor.assert_not_called()
                self.tasks.finish(TaskCategory.EXPLORER)
                dialog.deleteLater()

    def test_hiding_cancels_running_and_debounced_searches(self):
        self.controller.search.run()
        running = self.controller.search.running
        self.controller.search.debounce.start()
        self.window.hide()
        self.assertTrue(running.is_set())
        self.assertIsNone(self.controller.search.running)
        self.assertFalse(self.controller.search.debounce.isActive())

    def test_pinned_launcher_stays_open_after_opening_results(self):
        hit = self.show_file_result()
        self.window.activateWindow()
        self.window.query.setFocus()
        self.app.processEvents()
        QTest.keyClick(self.window.query, Qt.Key.Key_P, Qt.KeyboardModifier.ControlModifier)
        self.assertTrue(self.window.pinned)
        self.assertTrue(self.window.pin_button.isChecked())
        self.window.open_selected()
        self.tasks.finish(TaskCategory.ACTION)
        self.window.reveal_selected()
        self.tasks.finish(TaskCategory.ACTION)
        self.launch.assert_called_once()
        self.reveal.assert_called_once_with(hit.item.path)
        self.assertTrue(self.window.isVisible())
        # Focus moving to the opened program does not start the auto-hide timer either.
        self.window.set_auto_hide(1, 1)
        self.window._focus_left()
        self.assertFalse(self.window.auto_hide.isActive())
        self.window.dismiss()  # Escape still closes.
        self.assertFalse(self.window.isVisible())
        self.window.show()
        self.window.pin_button.click()
        self.assertFalse(self.window.pinned)
        self.window.open_selected()
        self.tasks.finish(TaskCategory.ACTION)
        self.assertFalse(self.window.isVisible())

    def test_home_shortcut_opens_an_unindexed_folder(self):
        folder = self.root.parent / ".toolbox"
        folder.mkdir()
        with patch.dict(os.environ, USERPROFILE=str(self.root.parent), HOME=str(self.root.parent)):
            catalog_searches = self.tasks.count(TaskCategory.SEARCH)
            self.window.query.setText("~/.toolbox")
            self.controller.search.run()
            self.assertEqual(self.tasks.count(TaskCategory.SEARCH), catalog_searches)
            self.tasks.finish(TaskCategory.NAVIGATION)
            self.assertEqual(self.window.selected_hit().item.path, folder)
            self.window.open_selected()
            self.tasks.finish(TaskCategory.ACTION)
        self.launch.assert_called_once_with(folder, "navigate:~/.toolbox", explorer=None)

    def test_absolute_unindexed_file_can_be_revealed_from_menu_and_keyboard(self) -> None:
        catalog_count = self.controller.store.count()
        folder = self.root.parent / "Shared files"
        folder.mkdir()
        document = folder / "Shared report.txt"
        document.write_text("fixture", encoding="utf-8")

        def choose_reveal(menu: QMenu, _point: object) -> None:
            action = next(a for a in menu.actions() if a.text() == "Show in containing folder")
            action.trigger()

        for action in ("menu", "keyboard", "keypad"):
            with self.subTest(action=action):
                self.reveal.reset_mock()
                self.window.show()
                self.window.activateWindow()
                self.window.query.setFocus()
                self.app.processEvents()
                # Explorer's "Copy as path" adds quotes; both forms navigate.
                text = str(document) if action == "menu" else f'"{document}"'
                self.window.query.setText(text)
                self.controller.search.run()
                with patch(
                    "winlauncher.search.service.select_native",
                    side_effect=AssertionError("An absolute file must bypass catalog search"),
                ):
                    self.tasks.finish(TaskCategory.NAVIGATION)
                self.assertEqual(self.window.results.count(), 1)
                self.assertEqual(self.window.selected_hit().item.path, document)
                if action == "menu":
                    with patch("winlauncher.ui.window.Menu.exec", choose_reveal):
                        point = self.window.results.visualItemRect(
                            self.window.results.item(0)
                        ).center()
                        self.window.context_menu(point)
                else:
                    key = Qt.Key.Key_Return if action == "keyboard" else Qt.Key.Key_Enter
                    QTest.keyClick(self.window.query, key, Qt.KeyboardModifier.ControlModifier)
                self.tasks.finish(TaskCategory.ACTION)
                self.reveal.assert_called_once_with(document)
                self.launch.assert_not_called()
                self.assertFalse(self.window.isVisible())
        self.assertEqual(self.controller.store.count(), catalog_count)

    def test_variable_rows_show_alias_and_full_path_but_actions_use_target(self) -> None:
        folder = self.root.parent / "Variable target"
        folder.mkdir()
        document = folder / "notes.txt"
        document.write_text("fixture", encoding="utf-8")
        original_clipboard = self.app.clipboard().text()
        self.addCleanup(lambda: self.app.clipboard().setText(original_clipboard))
        alias = "%WINLAUNCHER_TEST_ALIAS%"
        with patch.dict(os.environ, WINLAUNCHER_TEST_ALIAS=str(folder)):
            for text in ("%winlauncher_test_ali", alias.lower()):
                with self.subTest(text=text):
                    self.window.query.setText(text)
                    self.controller.search.run()
                    self.tasks.finish(TaskCategory.NAVIGATION)
                    row = self.window.selected_row()
                    self.assertEqual(row.name, alias)
                    self.assertEqual(row.location, str(folder))
                    self.assertEqual(row.target, str(folder))
                    self.assertEqual(row.file_hit.item.name, folder.name)
                    self.assertIn(alias, row.tooltip)
                    self.assertIn(str(folder), row.tooltip)
                    self.assertIn(alias, row.accessible_text)
                    self.assertIn(str(folder), row.accessible_text)
                    self.window.copy_target()
                    self.assertEqual(self.app.clipboard().text(), str(folder))
            self.window.open_selected()
            self.tasks.finish(TaskCategory.ACTION)
            self.launch.assert_called_once_with(
                folder, parse_query(alias).history_key, explorer=None
            )
            self.window.show()
            self.window.reveal_selected()
            self.tasks.finish(TaskCategory.ACTION)
            self.reveal.assert_called_once_with(folder)
            self.window.show()
            self.window.query.setText(alias + "\\")
            self.controller.search.run()
            self.tasks.finish(TaskCategory.NAVIGATION)
            self.assertEqual(self.window.selected_hit().item.path, folder)  # The folder leads.
            self.window.results.setCurrentRow(1)
            row = self.window.selected_row()
            self.assertEqual(row.name, document.name)
            self.assertEqual(row.location, str(folder))
            self.assertEqual(row.target, str(document))
            self.assertIsNone(row.file_hit.label)

    def test_tab_searches_inside_the_selected_folder_and_keys_leave_it_again(self):
        outside = self.root.parent / "Outside roots"
        nested = outside / "Reports"
        nested.mkdir(parents=True)
        (outside / "budget.xlsx").touch()
        (nested / "q3.pdf").touch()
        self.window.query.setText(str(outside) + "\\")
        self.controller.search.run()
        self.tasks.finish(TaskCategory.NAVIGATION)
        rows = [self.window.results.item(i).data(Qt.ItemDataRole.UserRole) for i in range(3)]
        self.assertEqual(rows[0].file_hit.item.path, outside)  # The folder itself leads,
        self.assertEqual(rows[1].file_hit.item.path, nested)  # then folders before files.
        self.window.results.setCurrentRow(1)
        QTest.keyClick(self.window.query, Qt.Key.Key_Tab)
        self.assertEqual(self.window.scope, nested)
        self.assertEqual(self.window.query.text(), "")
        self.assertIn("Reports", self.window.clear_scope.text())
        self.controller.search.run()
        self.tasks.finish(TaskCategory.EXPLORER)
        # Outside the indexed roots, the chip still lists the folder's live entries.
        self.assertEqual(self.window.selected_hit().item.path, nested / "q3.pdf")
        self.assertEqual(self.window.selected_row().location, "")
        QTest.keyClick(self.window.query, Qt.Key.Key_Tab)
        self.assertEqual(self.window.scope, nested)  # A file is no folder to enter.
        QTest.keyClick(self.window.query, Qt.Key.Key_Backtab, Qt.KeyboardModifier.ShiftModifier)
        self.assertEqual(self.window.scope, outside)
        self.window.query.setText("budget")
        QTest.keyClick(self.window.query, Qt.Key.Key_Backspace)
        self.assertEqual(self.window.scope, outside)  # Backspace edits typed text first.
        self.window.query.clear()
        QTest.keyClick(self.window.query, Qt.Key.Key_Backspace)
        self.assertIsNone(self.window.scope)
        self.assertIsNone(self.window.result_scope)
        self.assertFalse(self.window.clear_scope.isVisible())

    def test_tab_in_the_explorer_bar_searches_inside_and_returns_to_the_explorer_folder(self):
        self.window.hide()
        nested = self.root / "toolbox-cars" / "Fabia"
        nested.mkdir(parents=True)
        (nested / "contract.pdf").touch()
        intent = ExplorerTyping("toolbox", self.root, (0, 0, 1000, 800), (11, 22))
        self.controller._search_from_explorer(intent)
        self.controller.search.run()
        self.tasks.finish(TaskCategory.EXPLORER)
        self.assertEqual(self.window.selected_hit().item.path, nested.parent)
        QTest.keyClick(self.window.query, Qt.Key.Key_Tab)
        self.assertEqual((self.window.scope, self.window.query.text()), (nested.parent, ""))
        self.window.query.setText("fab")
        self.controller.search.run()
        self.tasks.finish(TaskCategory.EXPLORER)
        QTest.keyClick(self.window.query, Qt.Key.Key_Tab)
        self.assertEqual(self.window.scope, nested)
        self.controller.search.run()
        self.tasks.finish(TaskCategory.EXPLORER)
        self.assertEqual(self.window.selected_hit().item.path, nested / "contract.pdf")
        # Explorer still shows its own folder: selecting and opening act on that tab.
        self.assertEqual(self.controller._explorer_target(), ExplorerTarget(11, 22, self.root))
        QTest.keyClick(self.window.query, Qt.Key.Key_Tab)  # A file: the chip takes no focus.
        self.assertEqual(self.window.scope, nested)
        self.assertFalse(self.window.clear_scope.hasFocus())
        for expected in (nested.parent, self.root, self.root):  # Never above Explorer's folder.
            QTest.keyClick(self.window.query, Qt.Key.Key_Backtab, Qt.KeyboardModifier.ShiftModifier)
            self.assertEqual(self.window.scope, expected)
        self.window._search_inside(nested)
        QTest.keyClick(self.window.query, Qt.Key.Key_Backspace)
        self.assertEqual(self.window.scope, self.root)
        self.assertTrue(self.window.explorer_mode)
        self.assertEqual(self.window.result_scope, self.root)
        self.assertTrue(self.controller.search.current_query().explorer)

    def test_explorer_typing_opens_live_folder_in_original_window_on_one_click(self):
        self.window.hide()
        folder = self.root / "toolbox-cli"
        folder.mkdir()
        (folder / ".nobackup").touch()
        intent = ExplorerTyping("toolbox", self.root, (0, 0, 1000, 800), (11, 22))
        self.controller._search_from_explorer(intent)
        self.controller.search.run()
        self.tasks.finish(TaskCategory.EXPLORER)
        self.assertTrue(self.controller.search.current_query().explorer)
        self.assertEqual(self.window.selected_hit().item.path, folder)
        self.assertLessEqual(self.window.delegate.rows.height, 28)
        self.assertLess(self.window.width(), 520)
        self.window.results.itemClicked.emit(self.window.results.item(0))
        self.assertFalse(self.window.isVisible())
        self.tasks.finish(TaskCategory.ACTION)
        self.launch.assert_called_once_with(
            folder, "toolbox", explorer=ExplorerTarget(11, 22, self.root)
        )
        self.window.present(text="toolbox")
        self.assertFalse(self.window.explorer_mode)
        self.assertIsNone(self.window.explorer_view)
        self.assertFalse(self.controller.search.current_query().explorer)

    def test_explorer_bar_docks_bottom_right_and_explorer_follows_the_selection(self):
        self.window.hide()
        for name in ("toolbox-a", "toolbox-b"):
            (self.root / name).mkdir()
        select = patch.object(self.controller.actions, "select_in_explorer").start()
        intent = ExplorerTyping("toolbox", self.root, (0, 0, 1000, 800), (11, 22))
        self.controller._search_from_explorer(intent)
        self.controller.search.run()
        self.tasks.finish(TaskCategory.EXPLORER)
        area = self.window.screen().availableGeometry()
        self.assertEqual(
            self.window.geometry().right(), min(999 - EXPLORER_RIGHT_GAP, area.right())
        )
        explorer = ExplorerTarget(11, 22, self.root)
        # Explorer jumps to the best direct entry, replacing its own type-ahead pick.
        self.assertTrue(self.controller.explorer_select.isActive())
        self.controller.explorer_select.timeout.emit()
        self.tasks.finish(TaskCategory.ACTION)
        select.assert_called_once_with(self.root / "toolbox-a", explorer)
        QTest.keyClick(self.window.query, Qt.Key.Key_Down)
        self.assertTrue(self.controller.explorer_select.isActive())
        self.controller.explorer_select.timeout.emit()
        self.tasks.finish(TaskCategory.ACTION)
        select.assert_called_with(self.root / "toolbox-b", explorer)
        self.window.hide()
        self.assertFalse(self.controller.explorer_select.isActive())

    def test_subfolder_matches_follow_a_separator_and_never_move_explorer_alone(self):
        self.window.hide()
        direct = self.root / "toolbox-a"
        nested = self.root / "archive" / "toolbox-old.txt"
        direct.mkdir()
        nested.parent.mkdir()
        nested.touch()
        self.indexing.request_full()
        self.tasks.finish(TaskCategory.INDEX)
        select = patch.object(self.controller.actions, "select_in_explorer").start()
        intent = ExplorerTyping("toolbox", self.root, (0, 0, 1000, 800), (11, 22))
        self.controller._search_from_explorer(intent)
        self.controller.search.run()
        self.tasks.finish(TaskCategory.EXPLORER)
        rows = [self.window.results.item(i).data(Qt.ItemDataRole.UserRole) for i in range(2)]
        self.assertEqual([row.hit.item.path for row in rows], [direct, nested])
        self.assertEqual([row.direct for row in rows], [True, False])
        self.assertEqual([row.starts_subfolders for row in rows], [False, True])
        self.assertTrue(rows[1].accessible_text.startswith("In subfolders: "))
        self.assertFalse(self.window.grab().isNull())  # Paints the separator.
        # Without a direct match, new results leave Explorer's selection alone.
        self.controller.explorer_select.stop()
        self.window.query.setText("toolbox-old.txt")
        self.controller.search.run()
        self.tasks.finish(TaskCategory.EXPLORER)
        self.assertFalse(self.controller.explorer_select.isActive())
        select.assert_not_called()

    def test_explorer_target_selects_the_entry_that_contains_a_result(self):
        explorer = ExplorerTarget(11, 22, self.root)
        self.assertEqual(explorer.entry_for(self.root / "a" / "b" / "c.txt"), self.root / "a")
        self.assertEqual(explorer.entry_for(self.root / "a.txt"), self.root / "a.txt")
        self.assertIsNone(explorer.entry_for(self.root))
        self.assertIsNone(explorer.entry_for(self.root.parent / "elsewhere.txt"))

    def test_explorer_tool_groups_order_limits_and_selection_preview(self):
        direct = SearchHit(CatalogItem(self.root / "wt.txt", ItemKind.FILE), 100, "fixture")
        deeper = SearchHit(
            CatalogItem(self.root / "archive" / "wt.txt", ItemKind.FILE), 90, "fixture"
        )
        self.controller.settings = replace(
            self.controller.settings, menu_commands=(EXPLORER_TERMINAL,)
        )
        with patch.object(self.controller.search.service, "search", return_value=[direct, deeper]):
            self.window.present(text="wt", scope=self.root, explorer_view=(11, 22))
            self.controller.search.run()
            self.tasks.finish(TaskCategory.EXPLORER)
            tool = self.window.selected_hit()
            self.assertIsInstance(tool, CommandHit)
            rows = [self.window.results.item(i).data(Qt.ItemDataRole.UserRole) for i in range(3)]
            self.assertEqual([row.hit for row in rows], [tool, direct, deeper])
            self.assertEqual([row.separated for row in rows], [False, True, True])
            self.assertTrue(rows[2].starts_subfolders)
            self.assertEqual(rows[0].location, "Run here")
            self.assertIsNone(rows[0].file_hit)
            self.assertIn("run here", self.window.hint.text())
            self.assertFalse(self.window.grab().isNull())
            self.assertFalse(self.controller.explorer_select.isActive())
            # A pending file preview is cancelled as soon as a tool is selected.
            self.window.results.setCurrentRow(1)
            self.assertTrue(self.controller.explorer_select.isActive())
            self.window.results.setCurrentRow(0)
            self.assertFalse(self.controller.explorer_select.isActive())
            self.assertIsNone(self.controller.explorer_hit)
            self.controller.settings = replace(self.controller.settings, explorer_tools_first=False)
            self.controller.search.run()
            self.tasks.finish(TaskCategory.EXPLORER)
            rows = [self.window.results.item(i).data(Qt.ItemDataRole.UserRole) for i in range(3)]
            self.assertEqual([row.hit for row in rows], [direct, tool, deeper])
            self.assertEqual([row.separated for row in rows], [False, True, True])
            # The selected tool remains selected when its group moves.
            self.assertEqual(self.window.selected_hit(), tool)
            commands = (
                EXPLORER_TERMINAL,
                *(replace(EXPLORER_TERMINAL, title=f"Terminal {i}") for i in range(10)),
            )
            self.controller.settings = replace(
                self.controller.settings, max_results=10, menu_commands=commands
            )
            self.controller.search.run()
            self.tasks.finish(TaskCategory.EXPLORER)
            self.assertEqual(self.window.results.count(), 10)
            self.assertEqual(self.window.results.item(0).data(Qt.ItemDataRole.UserRole).hit, direct)
            self.controller.settings = replace(self.controller.settings, explorer_tools_first=True)
            self.controller.search.run()
            self.tasks.finish(TaskCategory.EXPLORER)
            self.assertEqual(self.window.results.count(), 10)
            self.assertIsInstance(self.window.selected_hit(), CommandHit)
            self.assertTrue(
                all(
                    isinstance(
                        self.window.results.item(i).data(Qt.ItemDataRole.UserRole).hit, CommandHit
                    )
                    for i in range(10)
                )
            )

    def test_explorer_tools_are_absent_from_other_sessions_and_search_syntax(self):
        self.controller.settings = replace(
            self.controller.settings, menu_commands=(EXPLORER_TERMINAL,)
        )
        with patch.object(self.controller.search.service, "search", return_value=[]):
            for options in (
                {},
                {"scope": self.root},
                {"explorer_view": (33, 44), "view_kind": DIALOG},
            ):
                with self.subTest(options=options):
                    self.window.present(text="wt", **options)
                    self.controller.search.run()
                    self.tasks.finish(
                        TaskCategory.EXPLORER if "scope" in options else TaskCategory.SEARCH
                    )
                    self.assertEqual(self.window.results.count(), 0)
            for text in (
                "",
                '"wt"',
                "wt*",
                "wt type:file",
                "wt ext:txt",
                "wt date:today",
                "wt size:>1kb",
                "wt !old",
                "wt -old",
                'contains:"wt"',
                f'wt in:"{self.root}"',
                str(self.root),
            ):
                with self.subTest(text=text):
                    self.window.present(text=text, scope=self.root, explorer_view=(11, 22))
                    self.controller.search.run()
                    category = (
                        TaskCategory.NAVIGATION
                        if self.controller.search.current_query().navigation is not None
                        else TaskCategory.EXPLORER
                    )
                    self.tasks.finish(category)
                    self.assertEqual(self.window.results.count(), 0)

    def test_explorer_tool_fuzzy_setting_does_not_change_the_file_query(self):
        claude = MenuCommand("Open in Claude", "claude", explorer_search=True)
        path = self.root / "cud.txt"
        path.touch()
        file = SearchHit(CatalogItem(path, ItemKind.FILE), 100, "fixture")
        self.controller.settings = replace(self.controller.settings, menu_commands=(claude,))
        with patch.object(self.controller.search.service, "search", return_value=[file]) as search:
            self.window.present(text="cud", scope=self.root, explorer_view=(11, 22))
            self.controller.search.run()
            self.tasks.finish(TaskCategory.EXPLORER)
            file_query = search.call_args.args[0]
            self.assertEqual(self.window.results.count(), 1)
            self.assertEqual(self.window.selected_hit(), file)

            self.controller.settings = replace(self.controller.settings, explorer_tools_fuzzy=True)
            self.controller.search.run()
            self.tasks.finish(TaskCategory.EXPLORER)
            self.assertEqual(self.window.results.count(), 2)
            tool = self.window.results.item(0).data(Qt.ItemDataRole.UserRole).hit
            self.assertIsInstance(tool, CommandHit)
            self.assertEqual(tool.command, claude)
            self.assertEqual(search.call_args.args[0], file_query)

            self.controller.settings = replace(self.controller.settings, explorer_tools_fuzzy=False)
            self.controller.search.run()
            self.tasks.finish(TaskCategory.EXPLORER)
            self.assertEqual(self.window.results.count(), 1)
            self.assertEqual(self.window.selected_hit(), file)

    def test_explorer_tool_search_captures_the_folder_without_worker_ui_access(self):
        self.controller.settings = replace(
            self.controller.settings, menu_commands=(EXPLORER_TERMINAL,)
        )
        with patch.object(self.controller.search.service, "search", return_value=[]):
            self.window.present(text="wt", scope=self.root, explorer_view=(11, 22))
            self.controller.search.run()
            job = self.tasks.jobs[-1]
            self.window.scope = self.root.parent
            with patch.object(
                self.window.query, "text", side_effect=AssertionError("worker UI read")
            ):
                result = job.work()
            self.assertEqual(result.command_folder, self.root)
            self.assertEqual(result.hits[0].folder, self.root)

    def test_explorer_tool_enter_waits_for_current_results_and_uses_the_open_folder(self):
        codex = replace(
            EXPLORER_TERMINAL, title="Codex", command="codex", search_keywords=("codex",)
        )
        self.controller.settings = replace(
            self.controller.settings, menu_commands=(EXPLORER_TERMINAL, codex)
        )
        with (
            patch.object(self.controller.search.service, "search", return_value=[]),
            patch.object(self.controller.actions, "run_folder_command") as run,
        ):
            self.window.present(text="wt", scope=self.root, explorer_view=(11, 22))
            self.controller.search.run()
            self.tasks.finish(TaskCategory.EXPLORER)
            stale = self.window.selected_hit()
            self.window.query.setText("codex")
            self.window.open_selected()
            self.assertIs(self.controller.search.pending, PendingAction.OPEN)
            run.assert_not_called()
            self.tasks.finish(TaskCategory.EXPLORER)
            self.assertNotEqual(self.window.selected_hit(), stale)
            self.assertFalse(self.window.isVisible())
            self.tasks.finish(TaskCategory.ACTION)
            run.assert_called_once_with(codex, self.root)
            self.launch.assert_not_called()

    def test_enter_waits_when_same_query_changes_from_tab_scope_to_explorer(self):
        file = SearchHit(CatalogItem(self.root / "wt.txt", ItemKind.FILE), 100, "fixture")
        self.controller.settings = replace(
            self.controller.settings, menu_commands=(EXPLORER_TERMINAL,)
        )
        with (
            patch.object(self.controller.search.service, "search", return_value=[file]),
            patch.object(self.controller.actions, "run_folder_command") as run,
        ):
            self.window.present(text="wt", scope=self.root)
            self.controller.search.run()
            self.tasks.finish(TaskCategory.EXPLORER)
            self.assertEqual(self.window.selected_hit(), file)
            self.window.present(text="wt", scope=self.root, explorer_view=(11, 22))
            self.window.open_selected()
            self.assertIs(self.controller.search.pending, PendingAction.OPEN)
            self.tasks.finish(TaskCategory.EXPLORER)
            self.tasks.finish(TaskCategory.ACTION)
            run.assert_called_once_with(EXPLORER_TERMINAL, self.root)
            self.launch.assert_not_called()

    def test_explorer_tool_copy_context_menu_and_file_actions(self):
        tool = CommandHit(EXPLORER_TERMINAL, self.root, 0, 100)
        self.window.present(text="wt", scope=self.root, explorer_view=(11, 22))
        self.window.set_results([tool], 1)
        command = EXPLORER_TERMINAL.command_line(self.root, self.root)
        self.window.copy_selected()
        data = self.app.clipboard().mimeData()
        self.assertEqual(data.text(), command)
        self.assertFalse(data.hasUrls())
        self.assertFalse(self.window.copy_selected(cut=True))
        dragged = self.window.results.mimeData([self.window.results.item(0)])
        self.assertEqual(dragged.text(), command)
        self.assertFalse(dragged.hasUrls())
        self.window.reveal_selected()
        self.window.favorite_selected()
        self.reveal.assert_not_called()
        self.assertFalse(self.controller.favorite_pending)
        titles = []
        with patch(
            "winlauncher.ui.window.Menu.exec",
            lambda menu, _point: titles.extend(action.text() for action in menu.actions()),
        ):
            self.window.context_menu(
                self.window.results.visualItemRect(self.window.results.item(0)).center()
            )
        self.assertEqual(titles, ["Run here", "Copy command", "", "Settings…"])

    def test_explorer_tool_identity_distinguishes_commands_with_the_same_command_line(self):
        first = CommandHit(EXPLORER_TERMINAL, self.root, 0, 100)
        second = CommandHit(replace(EXPLORER_TERMINAL, title="Other terminal"), self.root, 1, 100)
        self.window.set_results([first, second], 1)
        self.window.results.setCurrentRow(0)
        self.window.set_results([second, replace(first, score=80)], 1)
        self.assertEqual(self.window.selected_hit(), first)
        self.assertEqual(self.window.results.currentRow(), 1)

    def test_explorer_bar_keeps_its_width_after_the_expanded_launcher(self):
        # The expanded launcher's long footer hint once held the Explorer bar at its width.
        hits = [
            SearchHit(CatalogItem(self.root / f"report {i}.txt", ItemKind.FILE), 100, "x")
            for i in range(20)
        ]
        self.window.set_catalog_count(412_345)
        self.window.toggle_expanded()
        self.window.set_results(hits, 3)
        self.app.processEvents()
        self.assertIn("Ctrl+C copy file", self.window.hint.text())
        self.window.present(
            text="rep", scope=self.root, near=(0, 0, 1000, 800), explorer_view=(1, 2)
        )
        self.window.set_results(hits, 3)
        self.app.processEvents()
        self.assertEqual(self.window.width(), EXPLORER_WIDTH + 2 * SHADOW_MARGIN)
        self.assertEqual(self.window.hint.text(), "↵ open · ↑↓ select in Explorer")

    def test_clearing_explorer_scope_restores_global_launcher(self):
        self.window.present(scope=self.root, near=(0, 0, 1000, 800), explorer_view=(11, 22))
        self.window.set_scope(None)
        self.assertFalse(self.window.explorer_mode)
        self.assertIsNone(self.window.explorer_view)
        self.assertFalse(self.controller.search.current_query().explorer)

    def test_quick_switch_bar_chooses_folders_and_files_in_the_dialog(self):
        self.window.hide()
        folder = self.root / "toolbox-cli"
        folder.mkdir()
        file = self.root / "toolbox.txt"
        file.touch()
        self.indexing.request_full()
        self.tasks.finish(TaskCategory.INDEX)
        choose = patch.object(self.controller.actions, "choose_in_dialog").start()
        select = patch.object(self.controller.actions, "select_in_explorer").start()
        dialog_folder = self.root / "toolbox-cli"  # The dialog's own folder is no limit.
        dialog = ExplorerTyping("toolbox", dialog_folder, (0, 0, 900, 600), (33, 44), DIALOG)
        for path, hint in ((folder, "↵ open in the dialog"), (file, "↵ enter as file")):
            self.controller._search_from_explorer(dialog)
            self.controller.search.run()
            self.tasks.finish(TaskCategory.SEARCH)
            # The same compact bar as in Explorer, searching everywhere; no arrow-key follow.
            self.assertTrue(self.window.explorer_mode)
            query = self.controller.search.current_query()
            self.assertIsNone(query.scope)
            self.assertFalse(query.explorer)
            self.assertTrue(self.window.clear_scope.isHidden())
            paths = [
                self.window.results.item(i).data(Qt.ItemDataRole.UserRole).hit.item.path
                for i in range(self.window.results.count())
            ]
            row = paths.index(path)
            self.assertFalse(self.controller.explorer_select.isActive())
            self.window.results.setCurrentRow(row)
            self.assertFalse(self.controller.explorer_select.isActive())
            self.assertTrue(self.window.hint.text().startswith(hint))
            self.window.open_row(row)
            self.assertFalse(self.window.isVisible())
            self.tasks.finish(TaskCategory.ACTION)
            choose.assert_called_with(path, "toolbox", 33)
        self.launch.assert_not_called()
        select.assert_not_called()

    def test_dialog_on_desktop_or_this_pc_still_opens_the_bar(self):
        # Their address bar shows a name, not a path; the bar searches everywhere anyway.
        self.window.hide()
        dialog = ExplorerTyping("t", None, (0, 0, 900, 600), (33, 44), DIALOG)
        with patch.object(self.indexing, "request_folder") as refresh:
            self.controller._search_from_explorer(dialog)
        self.assertTrue(self.window.isVisible())
        self.assertTrue(self.window.serves_file_dialog)
        self.assertIsNone(self.controller.search.current_query().scope)
        refresh.assert_not_called()

    def test_escape_returns_typed_text_to_the_dialog_but_not_to_explorer(self):
        hand_back = patch.object(self.controller.actions, "hand_back_to_dialog").start()
        escape = next(
            shortcut
            for shortcut in self.window.findChildren(QShortcut)
            if shortcut.key() == QKeySequence("Escape")
        )
        self.window.hide()
        dialog = ExplorerTyping("C", self.root, (0, 0, 900, 600), (33, 44), DIALOG)
        self.controller._search_from_explorer(dialog)
        self.window.query.setText(r"C:\notes")
        escape.activated.emit()
        self.assertFalse(self.window.isVisible())
        self.tasks.finish(TaskCategory.ACTION)
        hand_back.assert_called_once_with(r"C:\notes", 33)
        self.controller._search_from_explorer(
            ExplorerTyping("x", self.root, (0, 0, 900, 600), (11, 22))
        )
        escape.activated.emit()
        self.assertFalse(self.window.isVisible())
        hand_back.assert_called_once()

    def test_ctrl_g_jump_navigates_the_dialog_in_the_background(self):
        show = patch.object(self.controller.actions, "show_in_dialog").start()
        self.controller.keyboard_events.put(FolderJumpRequested(33, self.root))
        self.controller._drain_keyboard()
        self.tasks.finish(TaskCategory.ACTION)
        show.assert_called_once_with(self.root, 33)

    def test_quick_switch_setting_is_shown_and_restarts_the_keyboard(self):
        dialog = self.settings_dialog(self.controller.settings)
        self.assertTrue(dialog.quick_switch.isChecked())
        # The switch's row explains it; the switch itself draws no text.
        descriptions = [label.text() for label in dialog.findChildren(QLabel)]
        self.assertTrue(any("Ctrl+G" in text for text in descriptions))
        self.assertEqual(
            dialog.quick_switch.accessibleName(), "Quick Switch in Open and Save dialogs"
        )
        dialog.quick_switch.setChecked(False)
        settings = dialog.read_settings()
        self.assertFalse(settings.quick_switch)
        dialog.deleteLater()
        with (
            patch.object(self.controller, "_stop_keyboard") as stop,
            patch.object(self.controller, "_start_keyboard") as start,
        ):
            self.controller.apply_settings(settings)
        stop.assert_called_once()
        start.assert_called_once()
        self.assertFalse(self.controller.settings_file.load().quick_switch)

    def test_settings_save_failure_keeps_dialog_and_edits(self):
        save = Mock(side_effect=OSError("Disk unavailable"))
        dialog = self.settings_dialog(self.controller.settings, save=save)
        dialog.show()
        dialog.limit.setValue(25)
        with patch("winlauncher.ui.settings.message") as warning:
            dialog.save()
        warning.assert_called_once()
        self.assertTrue(dialog.isVisible())
        self.assertEqual(dialog.limit.value(), 25)
        save.side_effect = None
        dialog.save()
        self.assertTrue(dialog.isVisible())
        self.assertEqual(dialog.result_settings.max_results, 25)
        dialog.deleteLater()

    def test_query_filters_are_colored_without_changing_the_text(self):
        def shows_filter_color() -> bool:
            image = self.window.query.grab().toImage()
            filter_background = QColor(colors().filter_background).rgb()
            return any(
                image.pixel(x, y) == filter_background
                for x in range(image.width())
                for y in range(image.height())
            )

        self.window.query.clear()
        QTest.keyClicks(self.window.query, "report")
        self.assertFalse(shows_filter_color())
        QTest.keyClicks(self.window.query, " size:>1kb")
        self.assertTrue(shows_filter_color())
        self.window.query.setSelection(0, 6)
        self.window.query_syntax.refresh()
        self.assertEqual(self.window.query.text(), "report size:>1kb")
        self.assertEqual(self.window.query.selectedText(), "report")
        self.assertTrue(self.window.query.isUndoAvailable())
        self.window.present(text="report", scope=self.root)
        self.assertFalse(shows_filter_color())
        self.window.present(text="ext:txt", scope=self.root)
        self.assertTrue(shows_filter_color())

    def test_invalid_filter_is_marked_only_after_the_cursor_leaves_it(self):
        def shows_invalid_color() -> bool:
            image = self.window.query.grab().toImage()
            invalid = QColor(colors().invalid).rgb()
            return any(
                image.pixel(x, y) == invalid
                for x in range(image.width())
                for y in range(image.height())
            )

        self.window.query.clear()
        QTest.keyClicks(self.window.query, "report after:2026-1")
        self.assertFalse(shows_invalid_color())
        self.window.query.setCursorPosition(0)
        self.assertTrue(shows_invalid_color())
        self.window.query.end(False)
        QTest.keyClicks(self.window.query, "2")
        self.window.query.setCursorPosition(0)
        self.assertFalse(shows_invalid_color())

    def test_launcher_hides_after_focus_left_winlauncher(self):
        def lose_focus() -> None:
            QApplication.sendEvent(self.window, QEvent(QEvent.Type.WindowDeactivate))

        with patch.object(QApplication, "activeWindow", return_value=None):
            lose_focus()
            self.assertTrue(self.window.auto_hide.isActive())
            self.assertEqual(self.window.auto_hide.interval(), 1500)
            QApplication.sendEvent(self.window, QEvent(QEvent.Type.WindowActivate))
            self.assertFalse(self.window.auto_hide.isActive())
            self.window.query.setText("report")
            lose_focus()  # A typed query waits longer, then closes too.
            self.assertEqual(self.window.auto_hide.interval(), 30000)
            self.window.auto_hide.timeout.emit()
            self.assertFalse(self.window.isVisible())
            self.window.show()
            self.window.query.clear()
            lose_focus()
            self.assertEqual(self.window.auto_hide.interval(), 1500)
            self.window.auto_hide.timeout.emit()
            self.assertFalse(self.window.isVisible())
        self.window.show()
        with patch.object(QApplication, "activeWindow", return_value=self.window):
            lose_focus()
            self.window.auto_hide.timeout.emit()
            self.assertTrue(self.window.isVisible())
        settings = self.controller.settings
        self.controller.apply_settings(replace(settings, auto_hide_seconds=2.5))
        self.assertEqual(self.window.auto_hide_ms, 2500)
        # A delay of 0 keeps the bar open, empty or with a query.
        self.controller.apply_settings(
            replace(settings, auto_hide_seconds=0.0, auto_hide_typed_seconds=0.0)
        )
        lose_focus()
        self.assertFalse(self.window.auto_hide.isActive())
        self.window.query.setText("report")
        lose_focus()
        self.assertFalse(self.window.auto_hide.isActive())
        # The Explorer bar closes right away, even with the option off and text typed.
        self.window.present(text="report", scope=self.root, near=(0, 0, 800, 600))
        self.assertTrue(self.window.explorer_mode)
        with patch.object(QApplication, "activeWindow", return_value=None):
            lose_focus()
            self.assertTrue(self.window.auto_hide.isActive())
            self.assertEqual(self.window.auto_hide.interval(), 0)
            self.app.processEvents()
        self.assertFalse(self.window.isVisible())

    def test_auto_hide_settings_are_read_from_the_dialog(self):
        dialog = self.settings_dialog(self.controller.settings)
        self.assertEqual(dialog.auto_hide_delay.text(), "1.5")
        dialog.auto_hide_delay.setText("2,5")  # A decimal comma counts as well.
        dialog.auto_hide_typed_delay.setText("0")
        settings = dialog.read_settings()
        self.assertEqual((settings.auto_hide_seconds, settings.auto_hide_typed_seconds), (2.5, 0))
        with self.assertRaisesRegex(ValueError, "Auto-close"):
            Settings(roots=(), auto_hide_seconds=-1.0)
        with self.assertRaisesRegex(ValueError, "with a query"):
            Settings(roots=(), auto_hide_typed_seconds=601.0)
        # Earlier versions wrote whole seconds and switched closing off separately.
        old = settings_from_json({"auto_hide": True, "auto_hide_seconds": 2})
        self.assertEqual((old.auto_hide_seconds, old.auto_hide_typed_seconds), (2.0, 30.0))
        off = settings_from_json({"auto_hide": False, "auto_hide_seconds": 2})
        self.assertEqual((off.auto_hide_seconds, off.auto_hide_typed_seconds), (0.0, 0.0))
        dialog.deleteLater()

    def test_settings_window_reopens_at_the_size_the_user_gave_it(self):
        size_file = Path(self.temporary.name) / "settings-window.json"
        dialog = self.settings_dialog(self.controller.settings, size_file=size_file)
        dialog.reject()
        self.assertFalse(size_file.exists())  # Unchanged: nothing to remember.
        dialog = self.settings_dialog(self.controller.settings, size_file=size_file)
        dialog.resize(700, 500)
        dialog.reject()
        dialog = self.settings_dialog(self.controller.settings, size_file=size_file)
        self.assertEqual((dialog.width(), dialog.height()), (700, 500))
        dialog.reject()
        size_file.write_text("[]", encoding="utf-8")
        dialog = self.settings_dialog(self.controller.settings, size_file=size_file)
        self.assertNotEqual((dialog.width(), dialog.height()), (700, 500))
        dialog.reject()

    def test_long_folder_rows_shorten_in_the_middle_without_scrolling_sideways(self):
        folder = r"D:\Projects\htdocs\TFB\DupProFiles\wp-content\themes\buddyboss-theme-child"
        folders = SearchFolderList((folder,), ())
        self.assertEqual(
            folders.list.horizontalScrollBarPolicy(), Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self.assertEqual(folders.list.textElideMode(), Qt.TextElideMode.ElideMiddle)
        self.assertEqual(folders.list.item(0).toolTip(), folder)
        folders.deleteLater()

    def test_settings_save_themselves_while_the_window_stays_open(self):
        dialog = self.settings_dialog(self.controller.settings, save=self.controller.apply_settings)
        dialog.show()
        self.assertEqual(dialog.buttons.standardButtons(), QDialogButtonBox.StandardButton.Close)
        close = dialog.buttons.button(QDialogButtonBox.StandardButton.Close)
        self.assertFalse(close.isDefault() or close.autoDefault())  # Enter never closes.
        for limit in (25, 30):
            dialog.limit.setValue(limit)
            self.assertTrue(dialog.save_timer.isActive())  # After a pause in typing.
            self.assertEqual(dialog.save_status.text(), "Saving…")
            self.assertTrue(dialog.save_status.spinner.isVisible())
            dialog.save_timer.timeout.emit()
            self.assertTrue(dialog.isVisible())
            self.assertEqual(self.controller.settings_file.load().max_results, limit)
            self.assertEqual(dialog.save_status.text(), "Settings saved.")
            self.assertFalse(dialog.save_status.spinner.isVisible())
            self.assertTrue(dialog.save_status.fade_timer.isActive())  # Then it fades out.
        dialog.limit.setValue(40)
        dialog.reject()  # What still waited is saved on closing.
        self.assertFalse(dialog.isVisible())
        self.assertEqual(self.controller.settings_file.load().max_results, 40)
        self.assertEqual(dialog.result_settings.max_results, 40)
        dialog.deleteLater()

    def test_settings_open_their_folder_and_show_the_log_file(self):
        folder = Path(r"C:\WinLauncher data")
        with (
            patch("winlauncher.ui.settings.open_data_folder") as opened,
            patch("winlauncher.ui.settings.show_log_file") as shown,
        ):
            dialog = self.settings_dialog(self.controller.settings, data_dir=folder)
            links = {
                button.text(): button
                for button in dialog.findChildren(QPushButton)
                if button.objectName() == "sidebarLink"
            }
            links["Open settings folder"].click()
            links["Show log file"].click()
        opened.assert_called_once_with(folder)
        shown.assert_called_once_with(folder)
        dialog.deleteLater()
        plain = self.settings_dialog(self.controller.settings)  # Without a folder: no links.
        self.assertFalse(
            [b for b in plain.findChildren(QPushButton) if b.objectName() == "sidebarLink"]
        )
        plain.deleteLater()

    def test_invalid_settings_are_not_saved_and_closing_asks_first(self):
        saved = []
        dialog = self.settings_dialog(self.controller.settings, save=saved.append)
        dialog.show()
        dialog.show_page("Advanced rules")
        dialog.rule_json.setPlainText("{")
        dialog.save_timer.timeout.emit()
        self.assertEqual(saved, [])
        self.assertIn("not valid JSON", dialog.save_status.text())
        with patch("winlauncher.ui.settings.ask", return_value=False) as asked:
            dialog.reject()
        asked.assert_called_once()
        self.assertTrue(dialog.isVisible())  # Kept open to fix the rules.
        dialog.rule_json.setPlainText(format_advanced_rules(self.controller.settings))
        dialog.save_timer.timeout.emit()
        self.assertEqual(dialog.save_status.text(), "")  # Nothing changed, nothing saved.
        self.assertEqual(saved, [])
        dialog.reject()
        self.assertFalse(dialog.isVisible())
        dialog.deleteLater()

    def test_hidden_completions_do_not_submit_searches(self):
        self.window.hide()
        self.indexing.request_full()
        before = self.tasks.count(TaskCategory.SEARCH)
        self.tasks.finish(TaskCategory.INDEX)
        with patch("winlauncher.ui.controller.messages.ask", return_value=True):
            self.controller.clear_history()
        self.tasks.finish(TaskCategory.ACTION)
        self.assertEqual(self.tasks.count(TaskCategory.SEARCH), before)
        self.assertIsNone(self.controller.search.displayed_query)

    def test_clearing_history_asks_first(self):
        before = self.tasks.count(TaskCategory.ACTION)
        with patch("winlauncher.ui.controller.messages.ask", return_value=False) as asked:
            self.controller.clear_history()
        asked.assert_called_once()
        self.assertEqual(self.tasks.count(TaskCategory.ACTION), before)
        with patch("winlauncher.ui.controller.messages.ask", return_value=True):
            self.controller.clear_history()
        self.assertEqual(self.tasks.count(TaskCategory.ACTION), before + 1)
        self.tasks.finish(TaskCategory.ACTION)

    def test_favorite_repeats_wait_for_pending_operation(self):
        c = self.controller
        hit = SearchHit(CatalogItem(self.root / "favorite.txt", ItemKind.FILE), 1, "Fixture")
        before = self.tasks.count(TaskCategory.ACTION)
        c.favorite_item(hit)
        c.favorite_item(hit)
        self.assertEqual(self.tasks.count(TaskCategory.ACTION), before + 1)
        self.tasks.finish(TaskCategory.ACTION)
        self.assertFalse(c.favorite_pending)

    def test_restart_starts_a_replacement_and_quits(self):
        c = self.controller
        with (
            patch("winlauncher.ui.controller.QProcess.startDetached", return_value=True) as start,
            patch("winlauncher.ui.controller.QApplication.instance") as application,
            patch(
                "winlauncher.ui.controller.application_command",
                side_effect=lambda arguments: ["host.exe", *arguments],
            ),
        ):
            c.restart()
        _program, arguments, _cwd = start.call_args.args
        self.assertEqual(_program, "host.exe")
        self.assertEqual(arguments[0], "--replace")
        self.assertIn(str(c.data_dir), arguments)
        self.assertIn("--no-hooks", arguments)
        self.assertIn("--show", arguments)  # The launcher was open, so it reopens.
        self.assertNotIn("--settings", arguments)  # Settings was closed.
        application.return_value.quit.assert_called_once()

    def test_a_second_start_opens_settings_or_restarts_the_running_instance(self):
        from argparse import Namespace

        from PySide6.QtNetwork import QLocalServer

        from winlauncher.__main__ import _owner_request, _serve_requests

        def request(**options) -> bytes:
            defaults = {"restart": False, "settings": None, "background": False}
            return _owner_request(Namespace(**(defaults | options)))

        server = QLocalServer()
        self.addCleanup(server.close)
        name = f"winlauncher-test-{os.getpid()}"
        QLocalServer.removeServer(name)
        self.assertTrue(server.listen(name))
        controller = Mock()
        _serve_requests(server, controller)
        # A second process, as a second start is: a thread of this one would hold
        # Python's lock while it waits, and the owner could not answer meanwhile.
        second_start = subprocess.Popen(
            [
                sys.executable,
                "-c",
                "import sys\n"
                "from PySide6.QtCore import QCoreApplication\n"
                "from winlauncher.__main__ import _hand_over_to_owner\n"
                "app = QCoreApplication([])\n"
                "sent = [_hand_over_to_owner(sys.argv[1], wish.encode()) for wish in sys.argv[2:]]\n"
                "sys.exit(0 if all(sent) else 1)\n",
                name,
                request(settings="telegram").decode(),
                request(restart=True).decode(),
            ],
            cwd=Path(__file__).resolve().parents[1],
        )
        deadline = time.monotonic() + 20
        while second_start.poll() is None and time.monotonic() < deadline:
            QApplication.processEvents()
        for _ in range(10):  # The restart is queued after the request was read.
            QApplication.processEvents()
        self.assertEqual(second_start.wait(1), 0)
        controller.edit_settings.assert_called_once_with("telegram")
        controller.restart.assert_called_once()
        controller.window.present.assert_not_called()

    def test_settings_pages_open_by_title_in_any_case_also_when_already_open(self):
        c = self.controller
        with patch.object(SettingsDialog, "show"), patch.object(SettingsDialog, "activateWindow"):
            c.edit_settings("ranking")
            self.addCleanup(c._settings_closed)
            self.assertEqual(c.settings_dialog.current_page(), "Ranking")
            c.edit_settings("Shortcuts")
        self.assertEqual(c.settings_dialog.current_page(), "Shortcuts")

    def test_restart_reopens_settings_at_the_page_shown(self):
        c = self.controller
        with patch.object(SettingsDialog, "show"), patch.object(SettingsDialog, "activateWindow"):
            c.edit_settings("Ranking")
        self.addCleanup(c._settings_closed)
        with (
            patch("winlauncher.ui.controller.QProcess.startDetached", return_value=True) as start,
            patch("winlauncher.ui.controller.QApplication.instance"),
            patch(
                "winlauncher.ui.controller.application_command",
                side_effect=lambda arguments: ["host.exe", *arguments],
            ),
        ):
            c.restart()
        _program, arguments, _cwd = start.call_args.args
        self.assertEqual(arguments[arguments.index("--settings") + 1], "Ranking")

    def test_settings_build_a_page_when_shown_and_read_only_built_pages(self):
        settings = replace(self.controller.settings, max_results=33, double_ctrl_ms=400)
        dialog = self.settings_dialog(settings)
        self.addCleanup(dialog.deleteLater)
        self.assertEqual(dialog._built, {0})  # Only General, the page shown first.
        self.assertEqual(dialog.read_settings(), settings)
        dialog.limit.setValue(44)
        dialog.show_page("Ranking")
        self.assertEqual(dialog._built, {0, dialog._row("Ranking")})
        dialog.rank_projects.setChecked(not settings.rank_code_projects)
        edited = dialog.read_settings()
        self.assertEqual(
            (edited.max_results, edited.rank_code_projects), (44, not settings.rank_code_projects)
        )
        self.assertEqual(
            replace(edited, max_results=33, rank_code_projects=settings.rank_code_projects),
            settings,
        )
        # An exclusion saved elsewhere reaches a page that is not built yet.
        dialog.add_exclusion(pattern="*.lazy-page")
        self.assertIn("*.lazy-page", dialog.read_settings().excluded_patterns)
        dialog.show_page("Exclusions")
        self.assertIn("*.lazy-page", dialog.patterns.toPlainText())
        dialog.rule_json  # noqa: B018 - reading an unbuilt page's field builds the rest.
        self.assertEqual(len(dialog._built), dialog.nav.count())

    def test_settings_is_a_window_of_its_own_that_keeps_outside_exclusions(self):
        c = self.controller
        c.startup = Mock()  # Never read the real Startup folder.
        c.startup.is_enabled.return_value = False
        self.assertTrue(self.window.isVisible())
        c.edit_settings()
        self.assertFalse(self.window.isVisible())  # Settings opened last, so it is in front.
        dialog = c.settings_dialog
        self.assertIsNotNone(dialog)
        self.assertFalse(dialog.isModal())
        self.assertIsNone(dialog.parent())  # The search bar can come in front of it.
        c.edit_settings()
        self.assertIs(c.settings_dialog, dialog)  # Brought forward, not opened twice.
        folder = self.root / "noise"
        folder.mkdir()
        with patch("winlauncher.ui.controller.ExcludeFolderDialog") as picker:
            picker.return_value.exec.return_value = True
            picker.return_value.chosen_folder.return_value = folder
            picker.return_value.pattern = None
            c.exclude_folder(folder, is_folder=True)
            picker.return_value.pattern = "**\\noise\\deep"
            c.exclude_folder(folder, is_folder=True)
        dialog.save()  # Saving the window afterwards keeps both rules.
        self.assertIn(str(folder), c.settings.excluded_paths)
        self.assertIn("**\\noise\\deep", c.settings.excluded_patterns)
        dialog.reject()
        self.assertIsNone(c.settings_dialog)

    def test_summoning_with_an_application_modal_dialog_keeps_the_bar_hidden(self):
        for visible in (False, True):
            with self.subTest(bar_visible=visible):
                self.window.setVisible(visible)
                self.window.query.setText("keep this query")
                dialog = QDialog(self.window)
                self.addCleanup(dialog.deleteLater)
                self.addCleanup(dialog.reject)
                dialog.setWindowModality(Qt.WindowModality.ApplicationModal)
                dialog.show()
                self.app.processEvents()
                self.assertIs(QApplication.activeModalWidget(), dialog)
                changed = QSignalSpy(self.window.query_changed)
                self.window.present(text="must not replace the query", scope=self.root)
                self.app.processEvents()
                self.assertFalse(self.window.isVisible())
                self.assertIs(QApplication.activeWindow(), dialog)
                self.assertEqual(self.window.query.text(), "keep this query")
                self.assertIsNone(self.window.scope)
                self.assertEqual(changed.count(), 0)
                QTest.keyClick(dialog, Qt.Key.Key_Escape)
                self.assertFalse(dialog.isVisible())

    def test_summoning_redirects_to_the_nested_child_of_an_application_modal_dialog(self):
        parent = QDialog()
        self.addCleanup(parent.deleteLater)
        self.addCleanup(parent.reject)
        parent.setWindowModality(Qt.WindowModality.ApplicationModal)
        parent.show()
        child = QDialog(parent)
        self.addCleanup(child.deleteLater)
        self.addCleanup(child.reject)
        child.setWindowModality(Qt.WindowModality.WindowModal)
        child.show()
        self.app.processEvents()
        self.assertIs(QApplication.activeModalWidget(), child)
        self.controller.tray.search_requested.emit()
        self.app.processEvents()
        self.assertFalse(self.window.isVisible())
        self.assertIs(QApplication.activeWindow(), child)
        QTest.keyClick(child, Qt.Key.Key_Escape)
        self.assertFalse(child.isVisible())
        self.assertTrue(parent.isVisible())
        self.controller._toggle_launcher()
        self.app.processEvents()
        self.assertFalse(self.window.isVisible())
        self.assertIs(QApplication.activeWindow(), parent)
        QTest.keyClick(parent, Qt.Key.Key_Escape)
        self.assertFalse(parent.isVisible())
        self.controller._toggle_launcher()
        self.app.processEvents()
        self.assertTrue(self.window.query.hasFocus())

    def open_settings(self) -> SettingsDialog:
        """Open the real independent Settings window without reading Windows Startup."""
        self.controller.startup = Mock()
        self.controller.startup.is_enabled.return_value = False
        self.controller.edit_settings()
        settings = self.controller.settings_dialog
        self.addCleanup(settings.reject)
        self.app.processEvents()
        return settings

    def test_settings_error_blocks_only_settings_and_escape_stays_with_the_focused_window(self):
        settings = self.open_settings()

        def run(dialog: MessageDialog) -> int:
            self.app.processEvents()
            self.assertIs(dialog.parentWidget(), settings)
            self.assertEqual(dialog.windowModality(), Qt.WindowModality.WindowModal)
            self.assertIs(QApplication.activeModalWidget(), dialog)
            self.controller.tray.search_requested.emit()
            self.app.processEvents()
            self.assertIs(QApplication.activeWindow(), self.window)
            self.assertTrue(self.window.query.hasFocus())
            QTest.keyClicks(self.window.query, "report")
            self.assertEqual(self.window.query.text(), "report")
            QTest.keyClick(self.window.query, Qt.Key.Key_Escape)
            self.assertFalse(self.window.isVisible())
            self.assertTrue(dialog.isVisible())
            bring_to_front(dialog)
            self.app.processEvents()
            QTest.keyClick(dialog, Qt.Key.Key_Escape)
            self.assertFalse(dialog.isVisible())
            self.assertTrue(settings.isVisible())
            return dialog.result()

        with (
            patch.object(self.controller.settings_file, "save", side_effect=OSError("denied")),
            patch.object(MessageDialog, "exec", run),
        ):
            self.assertFalse(settings.save())
        self.assertTrue(settings.isVisible())
        self.window.present()
        self.app.processEvents()
        self.assertTrue(self.window.query.hasFocus())
        QTest.keyClicks(self.window.query, "usable")
        self.assertEqual(self.window.query.text(), "usable")

    def test_settings_picker_and_plugin_question_leave_the_bar_usable(self):
        settings = self.open_settings()

        def run(dialog: QDialog) -> int:
            self.app.processEvents()
            self.assertIs(dialog.parentWidget(), settings)
            self.assertEqual(dialog.windowModality(), Qt.WindowModality.WindowModal)
            self.window.present(text="type here")
            self.app.processEvents()
            self.assertTrue(self.window.query.hasFocus())
            QTest.keyClicks(self.window.query, " too")
            self.assertEqual(self.window.query.text(), "type here too")
            self.assertTrue(dialog.isVisible())
            dialog.reject()
            return dialog.result()

        with patch.object(InfoDialog, "exec", run):
            self.assertIsNone(ask_text(settings.limit, "Sign in", "Enter a code"))
        with patch.object(QFileDialog, "exec", run):
            self.assertIsNone(pick_path(settings.limit, "Choose a folder"))

    def test_settings_apply_warning_uses_the_active_settings_window(self):
        settings = self.open_settings()

        def run(dialog: MessageDialog) -> int:
            self.app.processEvents()
            self.assertIs(dialog.parentWidget(), settings)
            self.assertEqual(dialog.windowModality(), Qt.WindowModality.WindowModal)
            self.window.present()
            self.app.processEvents()
            self.assertTrue(self.window.query.hasFocus())
            QTest.keyClick(dialog, Qt.Key.Key_Escape)
            return dialog.result()

        with (
            patch.object(self.controller, "_apply_changes", side_effect=OSError("watch failed")),
            patch.object(MessageDialog, "exec", run),
            self.assertLogs("winlauncher.ui.controller", "ERROR"),
        ):
            self.assertTrue(settings.save())
        self.assertTrue(settings.isVisible())

    def test_new_settings_prompt_steps_a_visible_bar_aside_before_it_can_be_summoned(self):
        settings = self.open_settings()
        self.window.present()
        self.app.processEvents()
        self.assertTrue(self.window.isVisible())

        def run(dialog: MessageDialog) -> int:
            self.app.processEvents()
            self.assertIs(dialog.parentWidget(), settings)
            self.assertEqual(dialog.windowModality(), Qt.WindowModality.WindowModal)
            self.assertFalse(self.window.isVisible())
            self.assertIs(QApplication.activeWindow(), dialog)
            self.window.present(text="still usable")
            self.app.processEvents()
            self.assertTrue(self.window.query.hasFocus())
            QTest.keyClick(self.window.query, Qt.Key.Key_Escape)
            self.assertTrue(dialog.isVisible())
            dialog.reject()
            return dialog.result()

        with patch.object(MessageDialog, "exec", run):
            message(settings.limit, "Source failed", "A background settings action failed.")

    def test_hidden_bar_background_failure_is_an_independent_foreground_message(self):
        self.window.hide()

        def run(dialog: MessageDialog) -> int:
            self.app.processEvents()
            self.assertIsNone(dialog.parentWidget())
            self.assertEqual(dialog.windowModality(), Qt.WindowModality.ApplicationModal)
            self.assertTrue(dialog.isVisible())
            self.assertIs(QApplication.activeWindow(), dialog)
            self.assertIs(QApplication.focusWidget().window(), dialog)
            self.controller._toggle_launcher()
            self.app.processEvents()
            self.assertFalse(self.window.isVisible())
            self.assertIs(QApplication.activeWindow(), dialog)
            QTest.keyClick(dialog, Qt.Key.Key_Escape)
            self.assertFalse(dialog.isVisible())
            return dialog.result()

        with patch.object(MessageDialog, "exec", run):
            self.controller._action_failed("A background action failed.")
        self.assertFalse(self.window.isVisible())
        self.assertIsNone(QApplication.activeModalWidget())

    def test_tray_rechecks_known_updates_and_cancel_keeps_the_offer_available(self):
        updater = self.controller.updater
        updater.root = self.root
        updater._set_latest(Release(1, 1, 0))
        with (
            patch("winlauncher.ui.updater.git_available", return_value=True),
            patch.object(updater, "check_now") as check,
            patch.object(updater, "apply") as apply,
            patch(
                "winlauncher.ui.controller.messages.show_message", return_value="Cancel"
            ) as offer,
        ):
            self.controller.tray.update.trigger()
            check.assert_called_once_with()
            offer.assert_not_called()  # Wait for the remote, even with a known update.
            updater._set_latest(Release(1, 2, 0))
            updater.checked.emit(True)
            self.assertIn("1.2.0", offer.call_args.args[1])
            self.assertEqual(updater.latest, Release(1, 2, 0))
            self.assertEqual(self.controller.tray.update_version, "1.2.0")
            apply.assert_not_called()

            self.controller.tray.update.trigger()
            self.assertEqual(check.call_count, 2)
            updater.checked.emit(True)
            self.assertEqual(offer.call_count, 2)
            self.assertIn("1.2.0", offer.call_args.args[1])
            apply.assert_not_called()

    def test_bar_dialogs_hide_even_a_pinned_bar_and_detach_its_ownership(self):
        self.window.pinned = True
        self.controller.updater.root = None  # Exercise an installed package's update dialog.

        def run(dialog: QDialog) -> int:
            self.app.processEvents()
            self.assertFalse(self.window.isVisible())
            self.assertIsNone(dialog.parentWidget())
            self.assertEqual(dialog.windowModality(), Qt.WindowModality.ApplicationModal)
            self.assertIs(QApplication.activeWindow(), dialog)
            QTest.keyClick(dialog, Qt.Key.Key_Escape)
            self.assertFalse(dialog.isVisible())
            return dialog.result()

        for action in (self.controller.show_index_status, self.controller.show_about):
            with self.subTest(action=action.__name__):
                self.window.present()
                with patch.object(InfoDialog, "exec", run):
                    action()
                self.assertFalse(self.window.isVisible())
                self.assertTrue(self.window.pinned)
        self.window.present()
        with patch.object(MessageDialog, "exec", run):
            message(None, "Background notice", "Unowned decisions also hide the bar.")
        self.window.present()
        with patch.object(InfoDialog, "exec", run):
            self.controller._offer_update(Release(1, 2, 3))
        self.window.present()
        with patch.object(ExcludeFolderDialog, "exec", run):
            self.controller.exclude_folder(self.root, is_folder=True)

    def test_exclusion_pattern_editor_is_modal_only_to_its_picker(self):
        picker = ExcludeFolderDialog([FolderChoice(self.root, 1)], self.window)
        self.addCleanup(picker.deleteLater)

        def edit(editor: PatternDialog) -> int:
            self.app.processEvents()
            self.assertIs(editor.parentWidget(), picker)
            self.assertEqual(editor.windowModality(), Qt.WindowModality.WindowModal)
            self.window.present()
            self.app.processEvents()
            self.assertFalse(self.window.isVisible())
            self.assertIs(QApplication.activeWindow(), editor)
            QTest.keyClick(editor, Qt.Key.Key_Escape)
            self.assertFalse(editor.isVisible())
            self.assertTrue(picker.isVisible())
            return editor.result()

        def choose(dialog: ExcludeFolderDialog) -> int:
            with patch.object(PatternDialog, "exec", edit):
                dialog.edit_pattern()
            self.assertIsNone(dialog.pattern)
            QTest.keyClick(dialog, Qt.Key.Key_Escape)
            self.assertFalse(dialog.isVisible())
            return dialog.result()

        with patch.object(ExcludeFolderDialog, "exec", choose):
            self.assertEqual(run_modal(picker), QDialog.DialogCode.Rejected)

    def test_foreground_activation_uses_the_dialog_window_instead_of_the_hidden_bar(self):
        dialog = QDialog()
        field = QLineEdit(dialog)
        self.addCleanup(dialog.deleteLater)
        self.addCleanup(dialog.reject)
        with (
            patch("winlauncher.ui.dialogs.QApplication.platformName", return_value="windows"),
            patch("winlauncher.platform.windows.activate_window", return_value=True) as activate,
        ):
            bring_to_front(field)
        activate.assert_called_once_with(int(dialog.winId()))
        self.assertNotEqual(int(dialog.winId()), int(self.window.winId()))

    def test_native_picker_wrapper_does_not_receive_the_windows_focus_request(self):
        wrapper = QDialog()
        wrapper.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        self.addCleanup(wrapper.deleteLater)
        self.addCleanup(wrapper.reject)
        with (
            patch("winlauncher.ui.dialogs.QApplication.platformName", return_value="windows"),
            patch("winlauncher.platform.windows.activate_window") as activate,
        ):
            bring_to_front(wrapper)
        activate.assert_not_called()

    def test_exclude_picker_adds_the_chosen_parent(self):
        c = self.controller
        folder = self.root / "project" / "node_stuff" / "deep"
        folder.mkdir(parents=True)
        with patch("winlauncher.ui.controller.ExcludeFolderDialog") as dialog:
            dialog.return_value.exec.return_value = True
            dialog.return_value.chosen_folder.return_value = folder.parent
            dialog.return_value.pattern = None
            c.exclude_folder(folder, is_folder=True)
        choices = dialog.call_args.args[0]
        self.assertEqual([choice.folder for choice in choices][-1], self.root)
        self.assertIn(str(folder.parent), c.settings.excluded_paths)
        # A custom rule becomes a pattern, not an excluded folder.
        excluded_paths = c.settings.excluded_paths
        with patch("winlauncher.ui.controller.ExcludeFolderDialog") as dialog:
            dialog.return_value.exec.return_value = True
            dialog.return_value.chosen_folder.return_value = folder
            dialog.return_value.pattern = "**\\node_stuff\\deep"
            c.exclude_folder(folder, is_folder=True)
        self.assertEqual(c.settings.excluded_paths, excluded_paths)
        self.assertEqual(c.settings.excluded_patterns[-1], "**\\node_stuff\\deep")
        self.assertFalse(c.settings.exclusions().allows(folder / "file.txt"))
        # A single entry, such as one Windows setting, is excluded by itself.
        entry = self.root / "project" / "Bluetooth.lnk"
        with patch("winlauncher.ui.controller.ExcludeFolderDialog") as dialog:
            dialog.return_value.exec.return_value = True
            dialog.return_value.chosen_folder.return_value = entry
            dialog.return_value.pattern = None
            c.exclude_folder(entry, is_folder=False)
        self.assertEqual(dialog.call_args.args[0][0].folder, entry)
        self.assertFalse(dialog.call_args.args[0][0].is_folder)
        exclusions = c.settings.exclusions()
        self.assertFalse(exclusions.allows(entry, application=True))
        self.assertTrue(exclusions.allows(entry.with_name("Bluetooth.lnk2"), application=True))

    def _search_reports_in_root(self) -> None:
        """A launcher search with a folder chip and a kind filter, ready to exclude from."""
        for name in ("report-keep.txt", "noise/report-drop.txt"):
            (self.root / name).parent.mkdir(exist_ok=True)
            (self.root / name).touch()
        self.indexing.request_full()
        self.tasks.finish(TaskCategory.INDEX)
        self.window.present(text="report", scope=self.root)
        self.window.set_kind(ItemKind.FILE)
        self.controller.search.run()
        self.tasks.finish(TaskCategory.EXPLORER)
        self.assertEqual(self.window.results.count(), 2)

    def _assert_search_continues(self) -> None:
        self.app.processEvents()
        self.assertTrue(self.window.isVisible())
        self.assertTrue(self.window.query.hasFocus())
        self.assertEqual(self.window.query.text(), "report")
        self.assertEqual(self.window.scope, self.root)
        self.assertEqual(self.window.kind, ItemKind.FILE)
        self.assertFalse(self.controller.search_paused)

    def test_cancelled_exclusion_continues_the_launcher_search(self):
        c = self.controller
        self._search_reports_in_root()
        settings = c.settings

        def cancel(dialog: ExcludeFolderDialog) -> int:
            self.assertFalse(self.window.isVisible())
            self.window._focus_left()  # Losing focus to the picker must not end the search.
            self.assertFalse(self.window.auto_hide.isActive())
            with patch.object(self.indexing, "request_full") as cleanup:
                c._remove_hidden_scope()
            cleanup.assert_not_called()
            dialog.reject()
            return dialog.result()

        with patch.object(ExcludeFolderDialog, "exec", cancel):
            c.exclude_folder(self.root / "noise", is_folder=True)
        self.tasks.finish(TaskCategory.EXPLORER)
        self._assert_search_continues()
        self.assertIs(c.settings, settings)
        self.assertEqual(self.window.results.count(), 2)

    def test_exclusion_refreshes_the_continuing_search(self):
        c = self.controller
        self._search_reports_in_root()

        def choose(dialog: ExcludeFolderDialog) -> int:
            dialog.accept()
            return dialog.result()

        with patch.object(ExcludeFolderDialog, "exec", choose), patch.object(c, "_start_monitor"):
            c.exclude_folder(self.root / "noise", is_folder=True)
        self.tasks.finish(TaskCategory.EXPLORER)
        self._assert_search_continues()
        self.assertEqual(c.settings.excluded_paths[-1], str(self.root / "noise"))
        self.assertEqual(self.window.selected_hit().item.path, self.root / "report-keep.txt")
        self.assertEqual(self.window.results.count(), 1)

    def test_exclusion_save_error_continues_the_search_after_the_message(self):
        c = self.controller
        self._search_reports_in_root()
        settings = c.settings

        def choose(dialog: ExcludeFolderDialog) -> int:
            dialog.accept()
            return dialog.result()

        def dismiss_error(dialog: MessageDialog) -> int:
            self.assertFalse(self.window.isVisible())
            dialog.reject()
            return dialog.result()

        with (
            patch.object(ExcludeFolderDialog, "exec", choose),
            patch.object(c.settings_file, "save", side_effect=OSError("Disk full")),
            patch.object(MessageDialog, "exec", autospec=True, side_effect=dismiss_error) as error,
        ):
            c.exclude_folder(self.root / "noise", is_folder=True)
        error.assert_called_once()
        self.tasks.finish(TaskCategory.EXPLORER)
        self._assert_search_continues()
        self.assertIs(c.settings, settings)

    def test_exclusion_from_the_explorer_bar_leaves_it_closed(self):
        self.window.present(
            text="report", scope=self.root, near=(0, 0, 800, 600), explorer_view=(123, 456)
        )

        def cancel(dialog: ExcludeFolderDialog) -> int:
            dialog.reject()
            return dialog.result()

        with patch.object(ExcludeFolderDialog, "exec", cancel):
            self.controller.exclude_folder(self.root, is_folder=True)
        self.assertFalse(self.window.isVisible())

    def _drag_bar(self, to: QPoint | None = None, width: int | None = None) -> None:
        """What a user's drag or edge resize leaves behind, as seen once they let go."""
        window = self.window
        start = window.geometry()
        if width is not None:
            window.resize(width, window.height())
        if to is not None:
            window.move(to)
        window._remember_placement(start)

    def test_a_dragged_bar_opens_at_the_same_relative_spot_until_centered_again(self):
        c, window = self.controller, self.window
        window.present()
        area = window.screen().availableGeometry()
        self.assertTrue(c.tray.centered.isChecked())
        self._drag_bar(to=QPoint(area.x(), area.y() + area.height() // 2))
        self.assertFalse(c.placement.centered)
        self.assertFalse(c.tray.centered.isChecked())
        self.assertFalse(window.center_action.isChecked())
        window.hide()
        window.present()
        self.assertEqual(window.x(), area.x())
        self.assertAlmostEqual(window.y(), area.y() + area.height() // 2, delta=1)
        remembered = BarPlacement(self.data / BAR_PLACEMENT_FILE)  # The next start.
        self.assertEqual(remembered.position, c.placement.position)

        c.tray.centered.trigger()
        self.assertTrue(c.placement.centered)
        self.assertTrue(window.center_action.isChecked())
        free = area.width() - window.width()
        self.assertAlmostEqual(window.x(), area.x() + free // 2, delta=1)
        self.assertTrue(BarPlacement(self.data / BAR_PLACEMENT_FILE).centered)

    def test_a_resized_bar_keeps_its_width_per_layout_and_stays_centered(self):
        c, window = self.controller, self.window
        window.present()
        self._drag_bar(width=window.width() + 100)
        self.assertEqual(c.placement.compact_width, COMPACT_WIDTH + 100)
        self.assertEqual(c.placement.expanded_width, EXPANDED_WIDTH)
        self.assertTrue(c.placement.centered)
        area = window.screen().availableGeometry()
        self.assertAlmostEqual(window.geometry().center().x(), area.center().x(), delta=1)
        window.hide()
        window.present()
        self.assertEqual(window.width(), COMPACT_WIDTH + 100 + 2 * SHADOW_MARGIN)
        window.toggle_expanded()  # Wider than the test screen, so as wide as it.
        self.assertEqual(window.width(), min(EXPANDED_WIDTH + 2 * SHADOW_MARGIN, area.width()))

    def test_the_explorer_bar_does_not_change_the_launcher_placement(self):
        c, window = self.controller, self.window
        window.present(scope=self.root, near=(0, 0, 800, 600), explorer_view=(123, 456))
        self._drag_bar(to=QPoint(0, 0), width=window.width() + 100)
        self.assertTrue(c.placement.centered)
        self.assertEqual(c.placement.compact_width, COMPACT_WIDTH)
        self.assertFalse((self.data / BAR_PLACEMENT_FILE).exists())

    def test_settings_switch_and_tray_share_the_centered_state(self):
        c = self.controller
        c.edit_settings()
        switch = c.settings_dialog.centered
        self.assertTrue(switch.isChecked())
        switch.click()
        self.assertFalse(c.placement.centered)
        self.assertFalse(c.tray.centered.isChecked())
        c.tray.centered.trigger()
        self.assertTrue(switch.isChecked())

    def test_autostart_tray_and_settings_share_state_and_restore_on_error(self):
        c = self.controller
        startup = c.startup = Mock()
        startup.is_enabled.return_value = False
        c._sync_autostart()
        self.assertFalse(c.tray.autostart.isChecked())
        startup.is_enabled.return_value = True
        c.tray.autostart.trigger()
        startup.set_enabled.assert_called_once_with(True)
        self.assertTrue(c.tray.autostart.isChecked())
        dialog = self.settings_dialog(
            c.settings, startup_enabled=True, set_startup=c._set_autostart
        )
        startup.set_enabled.side_effect = OSError("Access denied")
        with patch("winlauncher.ui.settings.message") as warning:
            dialog.autostart.click()
        warning.assert_called_once()
        self.assertTrue(dialog.autostart.isChecked())
        self.assertTrue(c.tray.autostart.isChecked())
        dialog.deleteLater()

    def test_tray_failure_restores_actual_autostart_state(self):
        c = self.controller
        startup = c.startup = Mock()
        startup.is_enabled.return_value = False
        startup.set_enabled.side_effect = OSError("Access denied")
        with patch("winlauncher.ui.controller.messages.message") as warning:
            c.tray.autostart.trigger()
        warning.assert_called_once()
        self.assertFalse(c.tray.autostart.isChecked())


if __name__ == "__main__":
    unittest.main()
