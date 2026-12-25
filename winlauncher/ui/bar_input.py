"""Shortcuts, folder navigation and selection behavior in the launcher bar."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import QEvent, QObject, Qt
from PySide6.QtGui import QKeyEvent, QKeySequence, QShortcut
from PySide6.QtWidgets import QApplication, QListWidgetItem

from winlauncher.catalog.model import ItemKind
from winlauncher.commands import CtrlShortcut
from winlauncher.ui.result_list import NUMBERED_ROWS
from winlauncher.ui.result_menu import commands_for
from winlauncher.ui.result_rows import ResultRow

if TYPE_CHECKING:
    from winlauncher.ui.window import LauncherWindow


logger = logging.getLogger(__name__)


def _shortcut_modifier(modifiers: Qt.KeyboardModifier, *, numbered: bool = False) -> str | None:
    """The command shortcut `modifiers` stand for, such as "Alt"; None for others.

    For a numbered result Ctrl belongs to the digit, so Ctrl+Alt+1 runs Alt.
    Test each bit on its own: in PySide6, `m & ~ControlModifier` also clears Alt.
    """
    keys = Qt.KeyboardModifier
    ctrl = bool(modifiers & keys.ControlModifier)
    if modifiers & keys.MetaModifier or (numbered and not ctrl):
        return None
    alt, shift = bool(modifiers & keys.AltModifier), bool(modifiers & keys.ShiftModifier)
    if ctrl and not numbered:
        if alt == shift:
            return None
        return CtrlShortcut.CTRL_ALT if alt else CtrlShortcut.CTRL_SHIFT
    return {(True, False): "Alt", (False, True): "Shift", (True, True): "Alt+Shift"}.get(
        (alt, shift)
    )


def _row_number(event: QKeyEvent) -> int | None:
    """The digit 1–9 pressed, read from the virtual key where the platform gives one.

    With Shift or AltGr (Ctrl+Alt) the layout turns digits into other characters,
    such as `!` or `²`, but the virtual key stays VK_1 … VK_9.
    """
    virtual_key = event.nativeVirtualKey()
    if ord("1") <= virtual_key <= ord("9"):
        return virtual_key - ord("0")
    if Qt.Key.Key_1.value <= event.key() <= Qt.Key.Key_9.value:
        return event.key() - Qt.Key.Key_0.value
    return None


class BarInput(QObject):
    """Handle keystrokes and clicks and keep Explorer in sync with user selection."""

    def __init__(self, bar: LauncherWindow) -> None:
        super().__init__(bar)
        self.bar = bar
        self._refreshing_results = False

    def attach(self) -> None:
        bar = self.bar
        bar.query.installEventFilter(self)
        bar.results.installEventFilter(self)
        bar.results.itemDoubleClicked.connect(self._double_clicked)
        bar.results.itemClicked.connect(self._clicked)
        bar.results.currentItemChanged.connect(self._selection_moved)
        self._install_shortcuts()

    def _install_shortcuts(self) -> None:
        for sequence, action in (
            ("Escape", self.bar.dismiss),
            ("Ctrl+L", self.bar.focus_query),
            ("Ctrl+Return", self.bar.reveal_selected),
            ("Ctrl+Enter", self.bar.reveal_selected),  # Keypad Enter.
            ("Ctrl+Shift+C", self.bar.copy_target),
            ("Ctrl+D", self.bar.favorite_selected),
            ("Ctrl+P", self.bar.pin_button.toggle),
            ("Alt+P", self.bar.preview.toggle),
            ("F3", self.bar.preview.toggle),  # Where F keys need no Fn key.
            ("Ctrl+,", self.bar.settings_requested),
            ("Shift+F10", self.bar.keyboard_context_menu),
        ):
            QShortcut(QKeySequence(sequence), self.bar).activated.connect(action)
        for modifier in CtrlShortcut:
            for key in ("Return", "Enter"):
                shortcut = QShortcut(QKeySequence(f"{modifier}+{key}"), self.bar)
                shortcut.activated.connect(partial(self._ctrl_enter, modifier))
        for row in range(NUMBERED_ROWS):
            shortcut = QShortcut(QKeySequence(f"Ctrl+{row + 1}"), self.bar)
            shortcut.activated.connect(lambda row=row: self.bar.open_row(row))

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if event.type() == QEvent.Type.KeyPress and self._handle_key(watched, event):
            return True
        return super().eventFilter(watched, event)

    def _handle_key(self, watched: QObject, event: QKeyEvent) -> bool:
        modifiers = event.modifiers() & ~Qt.KeyboardModifier.KeypadModifier
        if self._command_key(event):
            return True
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and not modifiers:
            if self.bar.calculation_row.selected:
                self.bar.copy_calculation()
            elif self.bar.messages.content_search is not None and not self.bar.results.count():
                self.bar.messages.search_contents()
            else:
                self.bar.open_selected()
            return True
        # Without selected query text, copying and cutting act on the selected result.
        typed_selection = watched is self.bar.query and self.bar.query.hasSelectedText()
        if not typed_selection and not self.bar.calculation_row.selected:
            if event.matches(QKeySequence.StandardKey.Copy):
                return self.bar.copy_selected()
            if event.matches(QKeySequence.StandardKey.Cut):
                return self.bar.copy_selected(cut=True)
        if watched is self.bar.query and event.key() in (Qt.Key.Key_Up, Qt.Key.Key_Down):
            self._move_selection(1 if event.key() == Qt.Key.Key_Down else -1)
            return True
        return watched is self.bar.query and self._folder_search_key(event)

    def _folder_search_key(self, event: QKeyEvent) -> bool:
        """Tab searches inside the selected folder, Shift+Tab inside the chip's parent
        and Backspace in the empty field everywhere again.

        The Explorer bar's chip is its Explorer folder: Tab never moves the focus to
        it, and Shift+Tab and Backspace return no further than that folder. Elsewhere,
        without a folder to act on, the keys keep their usual meaning.
        """
        key = event.key()
        modifiers = event.modifiers() & ~Qt.KeyboardModifier.KeypadModifier
        if key == Qt.Key.Key_Tab and modifiers == Qt.KeyboardModifier.NoModifier:
            return self.search_inside(self._selected_folder()) or self.bar.explorer_mode
        if self.bar.explorer_mode:
            return self._explorer_folder_key(key)
        if self.bar.scope is None:
            return False
        if key == Qt.Key.Key_Backtab:
            return self.search_inside(self.bar.scope.parent)
        if key == Qt.Key.Key_Backspace and not self.bar.query.text():
            self.bar.set_scope(None)
            return True
        return False

    def _explorer_folder_key(self, key: int) -> bool:
        """Shift+Tab moves a Tab scope up and Backspace in the empty field ends it,
        both stopping at the Explorer folder (none for a file dialog's bar)."""
        home = self.bar.result_scope
        if key == Qt.Key.Key_Backtab:
            if self.bar.scope is not None and self.bar.scope != home:
                parent = self.bar.scope.parent
                inside = home is None or (parent != home and parent.is_relative_to(home))
                self.bar.replace_query("")
                self._show_explorer_scope(parent if inside else home)
            return True  # The chip of the Explorer folder takes no focus either.
        if key == Qt.Key.Key_Backspace and not self.bar.query.text() and self.bar.scope != home:
            self._show_explorer_scope(home)
            return True
        return False

    def _show_explorer_scope(self, folder: Path | None) -> None:
        """Search the Explorer bar in `folder` without leaving the Explorer folder's session."""
        logger.info(
            "Explorer bar searches inside: %s explorer_folder=%s", folder, self.bar.result_scope
        )
        self.bar.show_scope(folder)
        self.bar.query_changed.emit()
        self.bar.query.setFocus()

    def _selected_folder(self) -> Path | None:
        row = self.bar.selected_row()
        hit = row.file_hit if row is not None else None
        if hit is None or row.missing or hit.item.kind != ItemKind.FOLDER:
            return None
        return hit.item.path

    def search_inside(self, folder: Path | None) -> bool:
        """Make `folder` the scope chip and start over with an empty query."""
        if folder is None:
            return False
        self.bar.replace_query("")
        self.bar.set_scope(folder)
        if self.bar.explorer_mode:
            logger.info(
                "Explorer bar searches inside: %s explorer_folder=%s", folder, self.bar.result_scope
            )
        return True

    def _ctrl_enter(self, modifier: CtrlShortcut) -> None:
        """Resolve the action only after the typed query's results arrive."""
        if modifier is CtrlShortcut.CTRL_SHIFT or self._command_uses(modifier):
            self.bar.ctrl_shortcut_requested.emit(modifier)

    def _command_key(self, event: QKeyEvent) -> bool:
        """Modifier+Enter or Ctrl+Modifier+1–9: run the command with that shortcut."""
        if self.bar.calculation_row.selected:
            return False
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            modifier = _shortcut_modifier(event.modifiers())
            if isinstance(modifier, CtrlShortcut):
                self._ctrl_enter(modifier)
                return True
            return modifier is not None and self.run_shortcut(self.bar.selected_row(), modifier)
        number = _row_number(event)
        modifier = _shortcut_modifier(event.modifiers(), numbered=True)
        if (
            number is None
            or modifier is None
            or (item := self.bar.results.item(number - 1)) is None
        ):
            return False
        self.bar.results.setCurrentItem(item)
        return self.run_shortcut(item.data(Qt.ItemDataRole.UserRole), modifier)

    def _clicked(self, item: QListWidgetItem) -> None:
        """Modifier+click runs that command; the Explorer bar opens on a single click."""
        modifier = _shortcut_modifier(QApplication.keyboardModifiers())
        if modifier is not None and self.run_shortcut(
            item.data(Qt.ItemDataRole.UserRole), modifier
        ):
            return
        if self.bar.explorer_mode:
            self.bar.open_selected()

    def _double_clicked(self, _item: QListWidgetItem) -> None:
        modifier = _shortcut_modifier(QApplication.keyboardModifiers())
        if self.bar.explorer_mode or (modifier is not None and self._command_uses(modifier)):
            return  # The first click acted already.
        self.bar.open_selected()

    def _command_uses(self, modifier: str) -> bool:
        return any(command.shortcut == modifier for command in self.bar.menu_commands)

    def run_shortcut(self, row: ResultRow | None, modifier: str) -> bool:
        """Run the command whose shortcut is `modifier` on `row`.

        Returns False when no command uses `modifier`, so the keys act as before.
        """
        if not self._command_uses(modifier):
            return False
        hit = row.file_hit if row is not None else None
        commands = commands_for(self.bar.menu_commands, hit.item.kind) if hit else []
        command = next((c for c in commands if c.shortcut == modifier), None)
        if command is None:
            if row is not None:
                self.bar.messages.show_status(f"No command uses {modifier} for {row.name}")
            return True
        self.bar.command_requested.emit(hit, command)
        return True

    def _move_selection(self, step: int) -> None:
        """The calculation, when shown, sits above the first result."""
        if self.bar.calculation_row.calculation is not None:
            if self.bar.calculation_row.selected and step > 0 and self.bar.results.count():
                self.bar.select_calculation(False)
                self.bar.results.setCurrentRow(0)
                return
            if (
                not self.bar.calculation_row.selected
                and step < 0
                and self.bar.results.currentRow() <= 0
            ):
                self.bar.select_calculation(True)
                return
            if self.bar.calculation_row.selected:
                return
        last = self.bar.results.count() - 1
        self.bar.results.setCurrentRow(max(0, min(last, self.bar.results.currentRow() + step)))

    @contextmanager
    def replacing_results(self) -> Iterator[None]:
        """While WinLauncher itself fills or clears the list, Explorer does not follow.

        Clearing moves the current row through the remaining rows first.
        """
        self._refreshing_results = True
        try:
            yield
        finally:
            self._refreshing_results = False

    def _selection_moved(self, *_items) -> None:
        if not self._refreshing_results:
            self.follow_in_explorer(direct_only=False)

    def follow_in_explorer(self, *, direct_only: bool) -> None:
        """In the Explorer bar, Explorer selects the selected result.

        New results move Explorer only to a direct entry of the folder, replacing
        whatever Explorer's own type-ahead picked; arrow keys move it to any result.
        A file dialog does not follow.
        """
        if not self.bar.explorer_mode or self.bar.serves_file_dialog:
            return
        row = self.bar.selected_row()
        hit = row.file_hit if row is not None and (row.direct or not direct_only) else None
        self.bar.explorer_selection.emit(hit)
