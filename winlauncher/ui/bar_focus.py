"""Own foreground activation, focus recovery and auto-hide timers."""

from __future__ import annotations

import logging
import os
from typing import TYPE_CHECKING

from PySide6.QtCore import QEvent, QObject, Qt, QTimer
from PySide6.QtWidgets import QApplication

if TYPE_CHECKING:
    from winlauncher.ui.window import LauncherWindow


ACTIVATION_CHECK_MS = 100  # After opening: who has the focus now.
TASKBAR_RECLAIMS = 2  # Times the bar takes the focus back from the taskbar.
logger = logging.getLogger(__name__)


class BarFocus(QObject):
    def __init__(self, bar: LauncherWindow) -> None:
        super().__init__(bar)
        self.bar = bar
        # Started when focus leaves the launcher; see `set_auto_hide` and `focus_left`.
        self.auto_hide = QTimer(self)
        self.auto_hide.setSingleShot(True)
        self.auto_hide.timeout.connect(self._hide_unless_in_front)
        self.auto_hide_ms = 0  # 0 keeps the bar open.
        self.auto_hide_typed_ms = 0
        self._taskbar_reclaims = 0  # Set when the bar opens; see `check_activation`.
        self.foreground_watcher = None
        if self.native_focus():
            from winlauncher.platform.windows import ForegroundWatcher

            self.foreground_watcher = ForegroundWatcher(self.focus_left)

    def activate(self, scoped: bool) -> None:
        if self.native_focus():
            from winlauncher.platform.windows import activate_window

            active = activate_window(int(self.bar.winId()))
            logger.info("Launcher presented: foreground_granted=%s scoped=%s", active, scoped)
            self._taskbar_reclaims = TASKBAR_RECLAIMS
            QTimer.singleShot(ACTIVATION_CHECK_MS, self, self.check_activation)

    def activation_changed(self, event: QEvent) -> None:
        if event.type() == QEvent.Type.WindowDeactivate:
            self.focus_left()
        elif event.type() == QEvent.Type.WindowActivate:
            self.auto_hide.stop()
        if self.native_focus():
            from winlauncher.platform.windows import foreground_details

            logger.info("Launcher %s; foreground=%s", event.type().name, foreground_details())

    @staticmethod
    def native_focus() -> bool:
        return os.name == "nt" and QApplication.platformName() == "windows"

    def set_auto_hide(self, seconds: float, typed_seconds: float) -> None:
        """Hide `seconds` after focus left WinLauncher, or `typed_seconds` with a query.

        A delay of 0 keeps the bar open. Independent of these delays, the Explorer
        bar hides as soon as focus leaves WinLauncher, typed or not: it serves only
        the search started in Explorer.
        """
        self.auto_hide_ms = round(seconds * 1000)
        self.auto_hide_typed_ms = round(typed_seconds * 1000)
        self.auto_hide.stop()

    def close(self) -> None:
        if self.foreground_watcher is not None:
            self.foreground_watcher.close()
            self.foreground_watcher = None

    def focus_left(self) -> None:
        """Qt or Windows reports that focus moved away; start closing as configured."""
        if not self.bar.isVisible():
            return
        if self.bar.explorer_mode:
            # On the next event loop pass, once the new foreground window is known.
            self.auto_hide.start(0)
        elif not self.bar.pinned:
            delay = self.auto_hide_typed_ms if self.bar.query.text() else self.auto_hide_ms
            if delay:
                self.auto_hide.start(delay)

    def _hide_unless_in_front(self) -> None:
        if not self._winlauncher_in_front():
            self.bar.hide()

    def _winlauncher_in_front(self) -> bool:
        """Whether the launcher or one of WinLauncher's menus or dialogs is in front.

        On Windows the native answer counts: Qt may miss activation changes of a
        window that `activate_window` forced to the front.
        """
        if self.native_focus():
            from winlauncher.platform.windows import foreground_is_own_process

            return foreground_is_own_process()
        return QApplication.activeWindow() is not None

    def check_activation(self) -> None:
        """Shortly after opening: log who has the focus, and take it back from the taskbar.

        Windows hands the foreground over through the window that had it. When
        that was the taskbar, such as after Restart in the tray menu, the taskbar
        takes it back a moment later; the bar would then get no typing and close
        as unused. Nobody means to click the taskbar this soon, so the bar takes
        the focus back, a few times at most. Another program in front stays.
        """
        if not (self.bar.isVisible() and self.native_focus()):
            return
        from winlauncher.platform.windows import (
            activate_window,
            foreground_details,
            taskbar_in_front,
            user32,
        )

        active = user32.GetForegroundWindow() == int(self.bar.winId())
        log = logger.info if active and self.bar.query.hasFocus() else logger.warning
        log(
            "Launcher focus check: foreground=%s query_focus=%s owner=%s",
            active,
            self.bar.query.hasFocus(),
            foreground_details(),
        )
        if active or self._taskbar_reclaims <= 0 or not taskbar_in_front():
            return
        self._taskbar_reclaims -= 1
        activate_window(int(self.bar.winId()))
        self.bar.query.setFocus(Qt.FocusReason.ActiveWindowFocusReason)
        logger.info("Launcher took the focus back from the taskbar")
        QTimer.singleShot(ACTIVATION_CHECK_MS, self, self.check_activation)
