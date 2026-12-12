"""Test explorer flow."""

from __future__ import annotations

import os
from dataclasses import replace
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QLabel,
    QMenu,
)
from ui_support import LauncherTest

from winlauncher.actions import ExplorerTarget
from winlauncher.catalog.model import CatalogItem, ItemKind
from winlauncher.commands import MenuCommand
from winlauncher.platform.gesture import (
    ExplorerTyping,
    FolderJumpRequested,
    ViewKind,
)
from winlauncher.search.commands import CommandHit
from winlauncher.search.query_parser import parse_query
from winlauncher.search.ranking import SearchHit
from winlauncher.ui.search_session import PendingAction
from winlauncher.ui.tasks import TaskCategory
from winlauncher.ui.window import EXPLORER_RIGHT_GAP, EXPLORER_WIDTH, SHADOW_MARGIN

DIALOG = ViewKind.FILE_DIALOG
EXPLORER_TERMINAL = MenuCommand(
    "Windows Terminal",
    'wt.exe -d "{folder}"',
    explorer_search=True,
    search_keywords=("wt", "terminal"),
)


class ExplorerFlowTest(LauncherTest):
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
        self.window.present(
            text="rep", scope=self.root, near=(0, 0, 1000, 800), explorer_view=(1, 2)
        )
        self.window.set_results(hits, 3)
        self.app.processEvents()
        self.assertEqual(self.window.width(), EXPLORER_WIDTH + 2 * SHADOW_MARGIN)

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
        for path in (folder, file):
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
