"""Test ui flow."""

from __future__ import annotations

import os
import threading
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from unittest.mock import Mock, call, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pywintypes
import win32api
import win32con
from PySide6.QtCore import QEvent, QLocale, Qt
from PySide6.QtGui import QKeyEvent
from PySide6.QtTest import QSignalSpy, QTest
from PySide6.QtWidgets import QApplication
from ui_support import DeferredTasks, LauncherTest

from winlauncher.calculator import Calculation
from winlauncher.catalog import long_paths
from winlauncher.catalog.model import CatalogItem, FolderDepth, ItemKind
from winlauncher.commands import MenuCommand
from winlauncher.platform.changes import FileChange, FolderChange, WatchFailed, WatchRestored
from winlauncher.platform.gesture import InputUnavailable, ShowRequested
from winlauncher.search.query_parser import parse_query
from winlauncher.search.ranking import SearchHit
from winlauncher.search.service import SearchOutcome
from winlauncher.search.syntax_help import SyntaxTip
from winlauncher.ui.bar_geometry import _logical_rect
from winlauncher.ui.controller import LauncherController
from winlauncher.ui.indexing import IndexJobKind
from winlauncher.ui.search_session import PendingAction
from winlauncher.ui.tasks import TaskCategory
from winlauncher.websites import WebsiteQuery, WebsiteShortcut, WebsiteTarget


class SearchFlowTest(LauncherTest):
    def test_shortcut_before_window_construction_works_before_plugins_load(self):
        order = []

        def listen(events, **options):
            listener = Mock()
            listener.start.side_effect = lambda: events.put(ShowRequested("double_ctrl"))
            order.append("keyboard")
            return listener

        def catalog(path):
            order.append("catalog")
            return self.controller.store

        with (
            patch("winlauncher.platform.keyboard.KeyboardListener", side_effect=listen),
            patch("winlauncher.ui.controller.CatalogStore", side_effect=catalog),
            patch("winlauncher.ui.controller.BackgroundTasks", DeferredTasks),
            patch("winlauncher.ui.platform_events.FolderWatch.start"),
            patch("winlauncher.ui.updater.ReleaseUpdater.start_watching"),
            patch("winlauncher.ui.tray.QSystemTrayIcon.isSystemTrayAvailable", return_value=False),
        ):
            early = LauncherController(self.data)
        self.addCleanup(early.close)
        self.assertEqual(order, ["keyboard", "catalog"])
        self.assertEqual(early.tasks.count(TaskCategory.PLUGIN), 0)
        self.app.processEvents()
        self.assertTrue(early.window.isVisible())
        self.assertTrue(early.plugin_refresh.loading)
        self.assertEqual(early.tasks.count(TaskCategory.PLUGIN), 1)

    def test_failed_start_stops_the_early_keyboard_listener(self):
        with (
            patch("winlauncher.platform.keyboard.KeyboardListener") as listener,
            patch("winlauncher.ui.controller.CatalogStore", side_effect=OSError("unavailable")),
            self.assertRaisesRegex(OSError, "unavailable"),
        ):
            LauncherController(self.data)
        listener.return_value.stop.assert_called_once_with()
        listener.return_value.join.assert_called_once()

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
            hits = [SearchHit(item, 900, "Exact name") for item in found[query.terms[0]]]
            return SearchOutcome(hits)

        patch.object(self.controller.search.service, "outcome", side_effect=search).start()
        elevate = patch.object(self.controller.actions, "run_as_administrator").start()
        keys = Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier
        self.window.set_menu_commands(
            (MenuCommand("View", "view", files=True, shortcut="Ctrl+Shift"),)
        )
        self.window.show()
        self.window.activateWindow()
        self.app.processEvents()
        self.window.query.setText("cmd")
        self.controller.search.run()
        self.tasks.finish(TaskCategory.SEARCH)
        self.window.query.setText("regedit")
        # The old app is still selected, but Ctrl+Shift+Enter means the typed query.
        QTest.keyClick(self.window.query, Qt.Key.Key_Return, keys)
        self.tasks.finish(TaskCategory.SEARCH)
        self.tasks.finish(TaskCategory.ACTION)
        elevate.assert_called_once_with(new_app.path)
        self.window.show()
        self.window.set_menu_commands(())
        self.window.query.setText("notes")
        self.controller.search.run()
        self.tasks.finish(TaskCategory.SEARCH)
        actions = self.tasks.count(TaskCategory.ACTION)
        QTest.keyClick(self.window.query, Qt.Key.Key_Return, keys)
        # A document cannot run as administrator.
        self.assertEqual(self.tasks.count(TaskCategory.ACTION), actions)
        elevate.assert_called_once()

    def test_ctrl_shortcuts_wait_for_the_file_or_folder_of_the_typed_query(self):
        ctrl = Qt.KeyboardModifier.ControlModifier
        folder = CatalogItem(self.root / "Projects", ItemKind.FOLDER)
        document = CatalogItem(self.root / "notes.txt", ItemKind.FILE)
        terminal = MenuCommand("Terminal", "wt", shortcut="Ctrl+Shift")
        viewer = MenuCommand("View", "view", folders=False, files=True, shortcut="Ctrl+Alt")
        self.window.set_menu_commands((terminal, viewer))
        search = patch.object(self.controller.search.service, "outcome").start()
        run = patch.object(self.controller.actions, "run_command").start()
        elevate = patch.object(self.controller.actions, "run_as_administrator").start()
        for item, command, modifier, key in (
            (folder, terminal, Qt.KeyboardModifier.ShiftModifier, Qt.Key.Key_Enter),
            (document, viewer, Qt.KeyboardModifier.AltModifier, Qt.Key.Key_Return),
        ):
            self.window.show()
            self.window.activateWindow()
            self.app.processEvents()
            old = CatalogItem(self.root / "old.exe", ItemKind.APP)
            self.window.set_results([SearchHit(old, 100, "Fixture")], 1)
            self.window.query.setText(item.path.name)
            search.return_value = SearchOutcome([SearchHit(item, 100, "Fixture")])
            QTest.keyClick(self.window.query, key, ctrl | modifier)
            self.assertIsNotNone(self.controller.search.pending)
            self.tasks.finish(TaskCategory.SEARCH)
            self.tasks.finish(TaskCategory.ACTION)
            run.assert_called_once_with(command, item.path)
            run.reset_mock()
        elevate.assert_not_called()
        self.launch.assert_not_called()

    def test_website_enter_waits_for_current_query_and_keeps_local_results(self):
        site = WebsiteShortcut("az", "Amazon", "https://www.amazon.de/s?k=%s")
        self.controller.settings = replace(self.controller.settings, websites=(site,))
        (self.root / "az Book.txt").touch()
        local = SearchHit(CatalogItem(self.root / "az Book.txt", ItemKind.FILE), 900, "Exact name")
        search = patch.object(
            self.controller.search.service, "outcome", return_value=SearchOutcome([local])
        )
        search = search.start()
        self.window.query.setText("az old")
        self.controller.search.run()
        self.tasks.finish(TaskCategory.SEARCH)
        stale = self.window.selected_hit()
        self.window.query.setText("az C++ Book & More")
        # The old results stay visible while the new search runs; nothing flickers.
        self.assertEqual(self.window.selected_hit(), stale)
        with patch(
            "winlauncher.ui.result_actions.QDesktopServices.openUrl", return_value=True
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
        self.assertEqual(
            self.app.clipboard().text(), "https://www.amazon.de/s?k=C%2B%2B%20Book%20%26%20More"
        )
        self.window.reveal_selected()
        self.window.favorite_selected()
        self.reveal.assert_not_called()
        self.assertFalse(self.controller.results.favorite_pending)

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
            patch("winlauncher.ui.result_actions.QDesktopServices.openUrl", return_value=False),
            patch("winlauncher.ui.messages.message") as warning,
        ):
            self.controller.results.open_item(hit, "")
        warning.assert_called_once()
        self.launch.assert_not_called()

    def test_unmatched_words_offer_a_content_search_on_enter(self):
        self.window.query.setText("tax notice")
        with patch("winlauncher.ui.search_session.native_availability") as availability:
            availability.return_value.module = object()
            self.controller.search.run()
            self.tasks.finish(TaskCategory.SEARCH)
        self.assertEqual(self.window.messages.content_search, 'contains:"tax notice"')
        self.assertIn("Search inside files", self.window.messages.empty.text())
        QTest.keyClick(self.window.query, Qt.Key.Key_Return)
        self.assertEqual(self.window.query.text(), 'contains:"tax notice"')
        # Query syntax is never rewritten into a content search.
        self.window.query.setText("ext:pdf tax")
        self.controller.search.run()
        self.tasks.finish(TaskCategory.SEARCH)
        self.assertIsNone(self.window.messages.content_search)

    def test_deleted_files_are_dimmed_and_refresh_their_folder_instead_of_opening(self):
        gone = SearchHit(CatalogItem(self.root / "gone.txt", ItemKind.FILE), 100, "Fixture")
        kept = self.show_file_result("kept.txt")
        results = self.controller.search._work(
            parse_query("x"), self.controller.settings, threading.Event()
        )
        self.assertEqual(results.missing, frozenset())
        with patch.object(
            self.controller.search.service, "outcome", return_value=SearchOutcome([gone, kept])
        ):
            results = self.controller.search._work(
                parse_query("x"), self.controller.settings, threading.Event()
            )
        self.assertEqual(results.missing, frozenset({gone.item.path}))
        self.window.set_results(results.hits, 1, missing=results.missing)
        rows = [self.window.results.item(i).data(Qt.ItemDataRole.UserRole) for i in range(2)]
        self.assertEqual([row.missing for row in rows], [True, False])
        self.assertTrue(rows[0].location.startswith("Deleted"))
        with patch.object(self.indexing, "request_folder") as refresh:
            self.controller.results.open_item(gone, "x")
        refresh.assert_called_once_with(self.root)
        self.launch.assert_not_called()
        self.assertIn("no longer exists", self.window.messages.status.text())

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

    def test_repair_batch_preserves_nested_sources_and_warms_once(self):
        child = self.root / "nested"
        child.mkdir()
        self.controller.settings = replace(
            self.controller.settings,
            roots=(str(self.root), str(child)),
            folder_depths=(FolderDepth(str(self.root), 1),),
        )
        before = self.tasks.count(TaskCategory.PREFETCH)
        for folder in (child, self.root):
            self.indexing.mark_folder_dirty(folder)
        self.indexing.run_pending()
        self.tasks.finish(TaskCategory.INDEX)
        self.assertEqual(self.indexing.running.folder, child)
        self.assertEqual(self.tasks.count(TaskCategory.PREFETCH), before)
        self.tasks.finish(TaskCategory.INDEX)
        self.assertEqual(self.tasks.count(TaskCategory.PREFETCH), before + 1)

    def test_watcher_errors_do_not_schedule_scans_and_file_events_do_not_recurse(self):
        c = self.controller
        c.folders.events.put(WatchFailed(self.root, "fixture"))
        c.folders.drain()
        self.assertIsNone(self.indexing.running)
        path = self.root / "report.txt"
        path.write_text("fixture")
        indexer = self.indexing.indexer
        with (
            patch.object(indexer, "refresh_files", wraps=indexer.refresh_files) as refresh,
            patch.object(indexer, "scan", side_effect=AssertionError("Recursive repair")),
        ):
            c.folders.events.put(FileChange(path))
            c.folders.drain()
            self.tasks.finish(TaskCategory.INDEX)
        refresh.assert_called_once()
        self.assertEqual(c.store.count(), 2)  # The configured folder and the report.

    def test_restored_watch_repairs_its_root_and_clears_only_its_problem(self):
        c = self.controller
        other = self.root.parent / "other"
        c.folders.events.put(WatchFailed(self.root, "fixture"))
        c.folders.events.put(WatchFailed(other, "fixture"))
        c.folders.drain()
        c.folders.events.put(WatchRestored(self.root))
        c.folders.drain()
        self.assertEqual(self.indexing.running.folder, self.root)
        problems = c.status.problem_text()
        self.assertNotIn(str(self.root) + ";", problems)
        self.assertIn(str(other), problems)

    def test_own_data_directory_changes_are_ignored(self):
        c = self.controller
        c.folders.events.put(FolderChange(self.data))
        c.folders.events.put(FileChange(self.data / "catalog.sqlite3"))
        c.folders.drain()
        self.assertIsNone(self.indexing.running)
        self.assertFalse(self.indexing.dirty_files)

    def test_only_full_scans_lower_worker_priority(self) -> None:
        thread = win32api.GetCurrentThread()
        with (
            patch("win32process.SetThreadPriority") as priority,
            patch("winlauncher.catalog.indexer.time.thread_time", return_value=0.0) as cpu,
        ):
            self.indexing.request_folder(self.root)
            self.tasks.finish(TaskCategory.INDEX)
            self.indexing.mark_file_dirty(self.root / "missing.txt")
            self.indexing.run_pending()
            self.tasks.finish(TaskCategory.INDEX)
            priority.assert_not_called()
            cpu.assert_not_called()

            self.indexing.request_full()
            self.tasks.finish(TaskCategory.INDEX)
        self.assertEqual(
            priority.call_args_list,
            [
                call(thread, win32con.THREAD_MODE_BACKGROUND_BEGIN),
                call(thread, win32con.THREAD_MODE_BACKGROUND_END),
            ],
        )

    def test_failed_full_scan_restores_worker_priority(self) -> None:
        self.indexing.request_full()
        with (
            patch("win32process.SetThreadPriority") as priority,
            patch.object(self.indexing.indexer, "scan", side_effect=OSError("scan failed")),
            self.assertRaisesRegex(OSError, "scan failed"),
        ):
            self.tasks.finish(TaskCategory.INDEX)
        priority.assert_called_with(
            win32api.GetCurrentThread(), win32con.THREAD_MODE_BACKGROUND_END
        )

    def test_full_scan_survives_unavailable_background_mode(self) -> None:
        (self.root / "report.txt").touch()
        self.indexing.request_full()
        with (
            patch("win32process.SetThreadPriority", side_effect=pywintypes.error) as priority,
            self.assertLogs("winlauncher.platform.background", level="WARNING"),
        ):
            self.tasks.finish(TaskCategory.INDEX)
        priority.assert_called_once_with(
            win32api.GetCurrentThread(), win32con.THREAD_MODE_BACKGROUND_BEGIN
        )
        self.assertEqual(self.indexing.catalog_count, 2)

    def test_full_scan_logs_preparation_roots_and_total_time(self):
        (self.root / "ignored.lnk").touch()
        (self.root / "report.txt").touch()
        self.indexing.request_full()
        with self.assertLogs("winlauncher", level="INFO") as logs:
            self.tasks.finish(TaskCategory.INDEX)
        messages = "\n".join(logs.output)
        self.assertIn("Full scan preparation: store_apps_ms=", messages)
        self.assertIn("windows_tools_ms=", messages)
        self.assertIn("registry_ms=", messages)
        self.assertIn(f"Full scan root: path={self.root} visited=2 skipped=1 elapsed_ms=", messages)
        self.assertIn("Full scan: entries=2 skipped=1 errors=0 cancelled=False scan_ms=", messages)
        self.assertIn("total_ms=", messages)
        self.assertNotIn("report.txt", messages)

    def test_partial_repairs_cannot_postpone_periodic_full_scan(self):
        (self.root / "report.txt").touch()
        progress = QSignalSpy(self.indexing.progress)
        self.indexing.request_folder(self.root)
        self.assertTrue(self.indexing.periodic.isActive())
        self.indexing.periodic.stop()  # Simulate expiration while the repair is running.
        self.indexing.request_full()
        with (
            patch("winlauncher.catalog.indexer.PROGRESS_INTERVAL_SECONDS", 0),
            self.assertNoLogs("winlauncher.catalog.indexer", level="INFO"),
            self.assertNoLogs("winlauncher.ui.indexing", level="INFO"),
        ):
            self.tasks.finish(TaskCategory.INDEX)
        self.assertEqual(progress.count(), 0)
        self.assertEqual(self.indexing.running.kind, IndexJobKind.FULL)
        self.assertFalse(self.indexing.full_scan_pending)
        with patch("winlauncher.catalog.indexer.PROGRESS_INTERVAL_SECONDS", 0):
            self.tasks.finish(TaskCategory.INDEX)
        self.assertEqual(progress.count(), 1)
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
        self.assertTrue(self.window.interaction.eventFilter(self.window.query, event))
        self.assertEqual(selected, [None])
        self.window.show()
        self.window.filters.actions[ItemKind.FILE].trigger()
        self.app.processEvents()
        self.assertIs(self.window.focusWidget(), self.window.query)
        self.assertEqual(self.controller.search.current_query().kind, ItemKind.FILE)
        self.assertTrue(self.window.filters.actions[ItemKind.FILE].isChecked())
        self.window.set_scope(Path(self.root.anchor))
        self.assertIn(self.root.anchor, self.window.clear_scope.text())
        self.window.clear_scope.click()
        self.assertIsNone(self.window.scope)

    def test_the_filter_buttons_stay_in_place_without_results(self):
        self.show_file_result()
        self.app.processEvents()
        buttons = self.window.filters.buttons.values()
        places = [button.x() for button in buttons]
        for text in ("no such file", ""):
            self.window.replace_query(text)
            self.window.set_results([], 1)
            self.app.processEvents()
            self.assertEqual([button.x() for button in buttons], places)

    def test_footer_type_buttons_shortcuts_and_typed_filters_agree(self):
        window, search = self.window, self.controller.search
        window.query.setText('report type:app contains:"API key"')
        self.assertEqual(search.current_query().kind, ItemKind.APP)
        self.assertTrue(window.filters.buttons[ItemKind.APP].isChecked())
        window.filters.buttons[ItemKind.FILE].click()
        query = search.current_query()
        self.assertEqual(query.kind, ItemKind.FILE)
        self.assertEqual(query.content_text, "API key")
        self.assertEqual(query.terms, ("report",))
        self.assertNotIn("type:", window.query.text())
        self.assertIs(window.focusWidget(), window.query)
        window.filters.buttons[ItemKind.FILE].click()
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
                sum(b.isChecked() for b in window.filters.buttons.values()),
                int(expected is not None),
            )
        for text in ("report type:folder", "report type:dir", "report t:dir"):
            window.query.setText(text)
            self.assertEqual(search.current_query().kind, ItemKind.FOLDER)
            self.assertTrue(window.filters.buttons[ItemKind.FOLDER].isChecked())
            window.set_kind(None)
            self.assertIsNone(search.current_query().kind)
        self.assertFalse(window.footer.isHidden())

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
            patch.object(type(self.window.focus_watch), "native_focus", return_value=True),
            patch.object(windows, "user32", user32),
            patch.object(windows, "foreground_details", return_value="taskbar"),
            patch.object(windows, "activate_window", activate),
            patch.object(windows, "taskbar_in_front", return_value=True),
            patch("winlauncher.ui.bar_focus.QTimer.singleShot"),
        ):
            self.window.focus_watch._taskbar_reclaims = 2
            for _check in range(3):
                self.window.focus_watch.check_activation()
            self.assertEqual(reclaimed, [bar, bar])
            self.window.focus_watch._taskbar_reclaims = 2
            with patch.object(windows, "taskbar_in_front", return_value=False):
                self.window.focus_watch.check_activation()  # Another program in front: left alone.
            foreground["hwnd"] = bar
            self.window.focus_watch.check_activation()  # The bar has it: nothing to do.
        self.assertEqual(reclaimed, [bar, bar])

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
        self.assertIn("type:", self.window.messages.empty.text())
        self.assertFalse(self.window.messages.empty.isHidden())
        self.assertTrue(self.window.results.isHidden())

    def test_empty_query_is_a_bare_bar_and_unmatched_query_says_so(self):
        self.window.query.setText("")
        self.window.set_results([], 1)
        self.assertTrue(self.window.messages.empty.isHidden())
        self.assertTrue(self.window.results.isHidden())
        self.window.query.setText("zzzz-no-such-item")
        self.window.set_results([], 1)
        self.assertFalse(self.window.messages.empty.isHidden())
        self.assertIn("No matches", self.window.messages.empty.text())

    def test_start_list_is_prefetched_while_hidden_and_shown_at_once(self):
        recent = SearchHit(CatalogItem(self.root / "recent.txt", ItemKind.FILE), 100, "Recent")
        (self.root / "recent.txt").touch()
        with patch.object(
            self.controller.search.service, "outcome", return_value=SearchOutcome([recent])
        ):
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

    def test_unrepresentable_modified_date_does_not_break_details(self):
        hit = SearchHit(
            CatalogItem(self.root / "old.txt", ItemKind.FILE, modified=1e30), 100, "Fixture"
        )
        self.window.set_results([hit], 1)
        self.window.update_detail()
        self.assertIn("Unknown", self.window.detail.text())

    def test_input_and_watch_diagnostics_survive_index_updates(self):
        c = self.controller
        c.keyboard.events.put(InputUnavailable("Keyboard unavailable"))
        c.keyboard.drain()
        c.folders.events.put(WatchFailed(self.root, "Watch failed"))
        c.folders.drain()
        self.indexing.request_full()
        self.indexing.progress.emit(500)
        self.tasks.finish(TaskCategory.INDEX)
        for text in (self.window.messages.activity.text(), c.tray.icon.toolTip()):
            self.assertIn("Keyboard unavailable", text)
            self.assertIn("Folder watch unavailable", text)

    def test_calculation_is_selected_copied_and_left_with_the_arrow_keys(self):
        window = self.window
        (self.root / "report.txt").write_text("Fixture")
        sum_folder = self.root / "1+1"
        sum_folder.mkdir()
        self.indexing.request_full()
        self.tasks.finish(TaskCategory.INDEX)
        window.query.setText("report")
        self.controller.search.run()
        self.tasks.finish(TaskCategory.SEARCH)
        self.assertTrue(window.calculation_row.isHidden())
        window.query.setText("200 + 10%")
        self.assertFalse(window.calculation_row.isHidden())
        self.assertTrue(window.calculation_row.selected)
        self.assertIn("= 220", window.calculation_row.result.text())
        QTest.keyClick(window.query, Qt.Key.Key_Return)
        self.assertEqual(QApplication.clipboard().text(), "220")
        self.launch.assert_not_called()
        # A folder whose name is also a calculation: the result row comes first.
        window.query.setText("1+1")
        self.controller.search.run()
        self.tasks.finish(TaskCategory.SEARCH)
        self.assertEqual(
            window.results.item(0).data(Qt.ItemDataRole.UserRole).hit.item.path, sum_folder
        )
        self.assertTrue(window.calculation_row.selected)
        self.assertIsNone(window.selected_hit())
        QTest.keyClick(window.query, Qt.Key.Key_Down)
        self.assertFalse(window.calculation_row.selected)
        self.assertEqual(window.selected_hit().item.path, sum_folder)
        QTest.keyClick(window.query, Qt.Key.Key_Up)
        self.assertTrue(window.calculation_row.selected)
        QTest.keyClick(window.query, Qt.Key.Key_Down)
        QTest.keyClick(window.query, Qt.Key.Key_Tab)
        self.assertEqual(window.scope, sum_folder)
        self.assertEqual(window.query.text(), "")
        self.assertIsNone(window.calculation_row.calculation)
        self.assertTrue(window.calculation_row.isHidden())
        self.assertFalse(window.calculation_row.selected)

    def test_hiding_cancels_running_and_debounced_searches(self):
        self.controller.search.run()
        running = self.controller.search.running
        self.controller.search.debounce.start()
        self.assertTrue(self.controller.ui_timer.isActive())
        self.window.hide()
        self.assertFalse(self.controller.ui_timer.isActive())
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
        self.window.focus_watch.set_auto_hide(1, 1)
        self.window.focus_watch.focus_left()
        self.assertFalse(self.window.focus_watch.auto_hide.isActive())
        self.window.dismiss()  # Escape still closes.
        self.assertFalse(self.window.isVisible())
        self.window.show()
        self.window.pin_button.click()
        self.assertFalse(self.window.pinned)
        self.window.open_selected()
        self.tasks.finish(TaskCategory.ACTION)
        self.assertFalse(self.window.isVisible())

    def test_summoning_an_open_launcher_keeps_its_search_for_replacing(self):
        self.window.query.setText("report")
        with patch.object(self.window, "isActiveWindow", return_value=False):
            self.controller.keyboard.toggle_launcher()
        self.assertTrue(self.window.isVisible())
        self.assertEqual(self.window.query.selectedText(), "report")
        self.window.hide()
        self.controller.keyboard.toggle_launcher()
        self.assertEqual(self.window.query.text(), "")

    def test_catalog_changes_let_a_running_search_finish(self):
        self.window.query.setText("report")
        self.controller.search.run()
        running = self.controller.search.running
        searches = self.tasks.count(TaskCategory.SEARCH)
        self.controller.search.refresh()
        self.controller.search.refresh()
        self.assertFalse(running.is_set())
        self.assertEqual(self.tasks.count(TaskCategory.SEARCH), searches)
        self.tasks.finish(TaskCategory.SEARCH)  # Then it runs once more.
        self.assertEqual(self.tasks.count(TaskCategory.SEARCH), searches + 1)
        self.tasks.finish(TaskCategory.SEARCH)
        self.assertEqual(self.tasks.count(TaskCategory.SEARCH), searches + 1)

    def test_index_status_keeps_the_last_full_scan_after_a_folder_repair(self):
        report = self.indexing.last_report
        self.assertIsNotNone(report)
        self.indexing.request_folder(self.root)
        self.tasks.finish(TaskCategory.INDEX)
        self.assertIs(self.indexing.last_report, report)

    def test_the_result_count_has_a_singular(self):
        self.show_file_result()
        self.assertTrue(self.window.messages.status.text().startswith("1 result  ·"))

    def test_explorer_bar_finds_the_screen_of_maximized_and_snapped_windows(self):
        area = self.app.primaryScreen().geometry()
        width, height = area.width(), area.height()
        for native in ((-8, -8, width + 8, height + 8), (-7, 0, width // 2 + 7, height + 7)):
            self.assertIsNotNone(_logical_rect(native), native)
        self.assertIsNone(_logical_rect((width * 9, 0, width * 10, height)))

    def test_filter_highlighting_preserves_query_selection_and_undo(self):
        query = self.window.query
        QTest.keyClicks(query, "report size:>1kb")
        query.setSelection(0, 6)
        self.window.query_syntax.refresh()
        self.assertEqual(query.text(), "report size:>1kb")
        self.assertEqual(query.selectedText(), "report")
        self.assertTrue(query.isUndoAvailable())

    def test_launcher_hides_after_focus_left_winlauncher(self):
        def lose_focus() -> None:
            QApplication.sendEvent(self.window, QEvent(QEvent.Type.WindowDeactivate))

        with patch.object(QApplication, "activeWindow", return_value=None):
            lose_focus()
            self.assertTrue(self.window.focus_watch.auto_hide.isActive())
            self.assertEqual(self.window.focus_watch.auto_hide.interval(), 1500)
            QApplication.sendEvent(self.window, QEvent(QEvent.Type.WindowActivate))
            self.assertFalse(self.window.focus_watch.auto_hide.isActive())
            self.window.query.setText("report")
            lose_focus()  # A typed query waits longer, then closes too.
            self.assertEqual(self.window.focus_watch.auto_hide.interval(), 30000)
            self.window.focus_watch.auto_hide.timeout.emit()
            self.assertFalse(self.window.isVisible())
            self.window.show()
            self.window.query.clear()
            lose_focus()
            self.assertEqual(self.window.focus_watch.auto_hide.interval(), 1500)
            self.window.focus_watch.auto_hide.timeout.emit()
            self.assertFalse(self.window.isVisible())
        self.window.show()
        with patch.object(QApplication, "activeWindow", return_value=self.window):
            lose_focus()
            self.window.focus_watch.auto_hide.timeout.emit()
            self.assertTrue(self.window.isVisible())
        settings = self.controller.settings
        self.controller.apply_settings(replace(settings, auto_hide_seconds=2.5))
        self.assertEqual(self.window.focus_watch.auto_hide_ms, 2500)
        # A delay of 0 keeps the bar open, empty or with a query.
        self.controller.apply_settings(
            replace(settings, auto_hide_seconds=0.0, auto_hide_typed_seconds=0.0)
        )
        lose_focus()
        self.assertFalse(self.window.focus_watch.auto_hide.isActive())
        self.window.query.setText("report")
        lose_focus()
        self.assertFalse(self.window.focus_watch.auto_hide.isActive())
        # The Explorer bar closes right away, even with the option off and text typed.
        self.window.present(text="report", scope=self.root, near=(0, 0, 800, 600))
        self.assertTrue(self.window.explorer_mode)
        with patch.object(QApplication, "activeWindow", return_value=None):
            lose_focus()
            self.assertTrue(self.window.focus_watch.auto_hide.isActive())
            self.assertEqual(self.window.focus_watch.auto_hide.interval(), 0)
            self.app.processEvents()
        self.assertFalse(self.window.isVisible())

    def test_hidden_completions_do_not_submit_searches(self):
        self.window.hide()
        self.indexing.request_full()
        before = self.tasks.count(TaskCategory.SEARCH)
        self.tasks.finish(TaskCategory.INDEX)
        with patch("winlauncher.ui.messages.ask", return_value=True):
            self.controller.results.clear_history()
        self.tasks.finish(TaskCategory.ACTION)
        self.assertEqual(self.tasks.count(TaskCategory.SEARCH), before)
        self.assertIsNone(self.controller.search.displayed_query)

    def test_clearing_history_asks_first(self):
        before = self.tasks.count(TaskCategory.ACTION)
        with patch("winlauncher.ui.messages.ask", return_value=False) as asked:
            self.controller.results.clear_history()
        asked.assert_called_once()
        self.assertEqual(self.tasks.count(TaskCategory.ACTION), before)
        with patch("winlauncher.ui.messages.ask", return_value=True):
            self.controller.results.clear_history()
        self.assertEqual(self.tasks.count(TaskCategory.ACTION), before + 1)
        self.tasks.finish(TaskCategory.ACTION)

    def test_favorite_repeats_wait_for_pending_operation(self):
        c = self.controller
        hit = SearchHit(CatalogItem(self.root / "favorite.txt", ItemKind.FILE), 1, "Fixture")
        before = self.tasks.count(TaskCategory.ACTION)
        c.results.favorite_item(hit)
        c.results.favorite_item(hit)
        self.assertEqual(self.tasks.count(TaskCategory.ACTION), before + 1)
        self.tasks.finish(TaskCategory.ACTION)
        self.assertFalse(c.results.favorite_pending)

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
