"""Test window actions."""

from __future__ import annotations

import os
import struct
import unittest
from dataclasses import replace
from functools import partial
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, QPoint, Qt, QTimer
from PySide6.QtGui import QAction, QKeyEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QApplication,
    QMenu,
)
from ui_support import LauncherTest

from winlauncher.catalog.model import CatalogItem, ItemKind
from winlauncher.commands import MenuCommand
from winlauncher.plugins.api import PluginAction, PluginItem
from winlauncher.plugins.host import ItemMenu
from winlauncher.plugins.search import PluginHit
from winlauncher.search.ranking import SearchHit
from winlauncher.ui.bar_placement import COMPACT_WIDTH, EXPANDED_WIDTH, BarPlacement
from winlauncher.ui.controller import BAR_PLACEMENT_FILE
from winlauncher.ui.file_transfer import DROPEFFECT_COPY, DROPEFFECT_MOVE, PREFERRED_DROP_EFFECT
from winlauncher.ui.tasks import TaskCategory
from winlauncher.ui.window import SHADOW_MARGIN
from winlauncher.websites import WebsiteTarget


class WindowActionTest(LauncherTest):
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
