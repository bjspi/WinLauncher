"""Popup menus that look native on Windows 11."""

from __future__ import annotations

import os
import time

from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QAction, QCursor
from PySide6.QtWidgets import QMenu

#: How long a click on an entry is ignored once the menu is visible, in seconds;
#: longer while the pointer still rests where the menu opened.
CLICK_GUARD_S = 0.4
STILL_CLICK_GUARD_S = 1.0
#: Pointer travel since opening that counts as moved, in pixels.
_MOVED_PX = 6


class Menu(QMenu):
    """A QMenu with Windows 11 rounded corners and shadow.

    The window stays opaque, so text keeps ClearType rendering; DWM rounds it.

    Only a deliberate click triggers an entry: a menu opened from the tray opens
    upwards with its last entry (Quit) under the pointer, and a bouncing button or a
    touchpad tap just after the right-click would trigger it by accident.
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._keys: dict[str, QAction] = {}
        self._visible_since: float | None = None
        self._opened_pos = QPoint()
        self._pressed = False

    def set_key(self, action: QAction, key: str) -> None:
        """Pressing `key` while the menu is open triggers `action`.

        The letter is shown right-aligned beside the entry, where Qt puts the text
        after a tab; `set_text` keeps it there when the entry is renamed.
        """
        self._keys[key.lower()] = action
        action.setData(key.upper())
        self.set_text(action, action.text())

    @staticmethod
    def set_text(action: QAction, text: str) -> None:
        key = action.data()
        action.setText(f"{text}\t{key}" if isinstance(key, str) and key else text)

    def keyPressEvent(self, event) -> None:
        # Spelled out: in PySide6, ~ShiftModifier is a mask without Ctrl.
        held = event.modifiers() & (
            Qt.KeyboardModifier.ControlModifier
            | Qt.KeyboardModifier.AltModifier
            | Qt.KeyboardModifier.MetaModifier
        )
        action = None if held else self._keys.get(event.text().lower())
        if action is not None and action.isEnabled() and action.isVisible():
            self.close()
            action.trigger()
            return
        super().keyPressEvent(event)

    def mousePressEvent(self, event) -> None:
        inside = self.rect().contains(event.position().toPoint())
        self._pressed = inside and self._deliberate(event)
        if self._pressed or not inside:  # a press outside closes the menu
            super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        inside = self.rect().contains(event.position().toPoint())
        pressed, self._pressed = self._pressed, False
        if pressed or not inside:
            super().mouseReleaseEvent(event)

    def _deliberate(self, event) -> bool:
        """A left press, well after the menu became visible, preferably with a moved pointer."""
        if event.button() != Qt.MouseButton.LeftButton or self._visible_since is None:
            return False
        travel = event.globalPosition().toPoint() - self._opened_pos
        guard = CLICK_GUARD_S if travel.manhattanLength() >= _MOVED_PX else STILL_CLICK_GUARD_S
        return time.monotonic() - self._visible_since >= guard

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        if self._visible_since is None:
            self._visible_since = time.monotonic()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._visible_since = None  # set by the first paint: opening can take a moment
        self._opened_pos = QCursor.pos()
        self._pressed = False
        if os.name == "nt":
            from winlauncher.platform.windows import round_corners

            round_corners(int(self.winId()))
