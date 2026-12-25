"""Context actions bound to the clicked result, even during asynchronous updates."""

from __future__ import annotations

from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication, QMenu

from winlauncher.catalog.model import ItemKind
from winlauncher.commands import MenuCommand
from winlauncher.plugins.search import PluginHit
from winlauncher.search.commands import CommandHit
from winlauncher.search.ranking import SearchHit
from winlauncher.search.syntax_help import SyntaxTip
from winlauncher.ui.line_icons import line_icon, line_icon_names
from winlauncher.ui.menus import Menu
from winlauncher.ui.result_rows import ResultRow
from winlauncher.ui.theme import colors

if TYPE_CHECKING:
    from winlauncher.ui.window import LauncherWindow


def commands_for(commands: tuple[MenuCommand, ...], kind: ItemKind) -> list[MenuCommand]:
    """The commands shown for a result of `kind`; applications have none."""
    if kind == ItemKind.FOLDER:
        return [command for command in commands if command.folders]
    if kind == ItemKind.FILE:
        return [command for command in commands if command.files]
    return []


def _plugin_action_icon(icon: str) -> QIcon:
    """The icon a plugin gave its menu entry: a line icon by name, or an image file.

    Anything else, such as a relative path or a missing file, is a null icon, so
    the entry shows its label alone.
    """
    if icon in line_icon_names():
        return line_icon(icon, colors().muted)
    if icon and Path(icon).is_absolute() and Path(icon).is_file():
        return QIcon(icon)
    return QIcon()


def show_result_menu(window: LauncherWindow, point: QPoint) -> None:
    """Every action is bound to the clicked hit, even if results refresh meanwhile."""
    item = window.results.itemAt(point)
    if item is None:
        return
    window.results.setCurrentItem(item)
    row: ResultRow = item.data(Qt.ItemDataRole.UserRole)
    shift = QApplication.keyboardModifiers() & Qt.KeyboardModifier.ShiftModifier
    if shift and (hit := row.file_hit) is not None:
        # As in Explorer, Shift asks for Windows' full menu with its extended entries.
        window.shell_menu_requested.emit(hit, True)
        return
    menu = Menu(window)
    if (hit := row.file_hit) is not None:
        _add_file_actions(window, menu, row, hit)
    elif isinstance(row.hit, PluginHit):
        _add_plugin_actions(window, menu, row, row.hit)
    elif isinstance(row.hit, SyntaxTip):
        menu.addAction("Type this filter", lambda: window.open_requested.emit(row.hit))
        menu.addAction("Copy filter", lambda: window.copy_target(row))
    elif isinstance(row.hit, CommandHit):
        menu.addAction("Run here", lambda: window.open_requested.emit(row.hit))
        menu.addAction("Copy command", lambda: window.copy_target(row))
        menu.addSeparator()
        menu.addAction("Settings…", window.settings_requested.emit)
    else:
        _add_website_actions(window, menu, row)
    menu.exec(window.results.viewport().mapToGlobal(point))
    menu.deleteLater()


def _add_website_actions(window: LauncherWindow, menu: QMenu, row: ResultRow) -> None:
    menu.addAction(f"Open in {row.opens_in}", lambda: window.open_requested.emit(row.hit))
    menu.addAction(f"Copy {row.target_noun}", lambda: window.copy_target(row))
    menu.addSeparator()
    menu.addAction("Settings…", window.settings_requested.emit)


def _add_plugin_actions(
    window: LauncherWindow, menu: QMenu, row: ResultRow, hit: PluginHit
) -> None:
    """Open and copy as for websites, the plugin's own entries, and Exclude…."""
    offered = window.plugin_menu(hit)
    menu.addAction(f"Open in {row.opens_in}", lambda: window.open_requested.emit(hit))
    for action in offered.actions:
        entry = menu.addAction(
            action.label, partial(window.plugin_action_requested.emit, hit, action)
        )
        if not (icon := _plugin_action_icon(action.icon)).isNull():
            entry.setIcon(icon)
            menu.setObjectName("withIcons")
    menu.addAction(f"Copy {row.target_noun}", lambda: window.copy_target(row))
    menu.addSeparator()
    if offered.can_exclude:
        menu.addAction("Exclude…", partial(window.plugin_exclude_requested.emit, hit))
    menu.addAction("Settings…", window.settings_requested.emit)


def _add_file_actions(window: LauncherWindow, menu: QMenu, row: ResultRow, hit: SearchHit) -> None:
    clipboard = QApplication.clipboard()
    menu.addAction("Open", lambda: window.open_requested.emit(hit))
    if hit.item.kind == ItemKind.APP:
        menu.addAction(
            "Run as administrator\tCtrl+Shift+Enter",
            lambda: window.run_as_administrator_requested.emit(hit),
        )
    if hit.item.kind == ItemKind.FILE:
        menu.addAction("Open with…", lambda: window.open_with_requested.emit(hit))
    menu.addAction("Show in containing folder", lambda: window.reveal_requested.emit(hit))
    menu.addSeparator()
    if commands := commands_for(window.menu_commands, hit.item.kind):
        menu.setObjectName("withIcons")
        for command in commands:
            keys = f"	{command.shortcut}+Enter" if command.shortcut else ""
            menu.addAction(
                window._command_icon(command),
                command.title + keys,
                partial(window.command_requested.emit, hit, command),
            )
        menu.addSeparator()
    menu.addAction("Copy\tCtrl+C", lambda: window.copy_selected(row))
    menu.addAction("Cut\tCtrl+X", lambda: window.copy_selected(row, cut=True))
    menu.addAction("Copy path\tCtrl+Shift+C", lambda: window.copy_target(row))
    menu.addAction("Copy file name", lambda: clipboard.setText(hit.item.path.name))
    menu.addAction("Copy parent folder path", lambda: clipboard.setText(str(hit.item.path.parent)))
    menu.addSeparator()
    favorite_label = "Remove favorite" if hit.item.pinned else "Add to favorites"
    menu.addAction(favorite_label, lambda: window.favorite_requested.emit(hit))
    menu.addAction(
        "Exclude this or a parent folder…",
        lambda: window.exclude_requested.emit(hit.item.path, hit.item.kind == ItemKind.FOLDER),
    )
    menu.addSeparator()
    menu.addAction(
        "More options…\tShift+Right-click",
        lambda: window.shell_menu_requested.emit(hit, False),
    )
