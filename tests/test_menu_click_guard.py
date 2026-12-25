"""Menus: a click right after a menu opens does not trigger the entry under the pointer."""

from __future__ import annotations

import unittest
from unittest.mock import patch

from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from winlauncher.ui.menus import CLICK_GUARD_S, STILL_CLICK_GUARD_S, Menu


class MenuClickGuardTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def test_a_stray_click_right_after_opening_does_not_quit(self) -> None:
        menu = Menu()
        self.addCleanup(menu.deleteLater)
        quits: list[bool] = []
        quit_action = menu.addAction("Quit")
        quit_action.triggered.connect(lambda: quits.append(True))
        clock = self.enterContext(patch("winlauncher.ui.menus.time"))
        clock.monotonic.return_value = 10.0
        # Pending focus changes of a window an earlier test closed would close the menu.
        self.app.processEvents()
        menu.popup(QPoint(200, 200))
        QTest.qWaitForWindowExposed(menu)
        menu.repaint()  # the guard counts from the first paint
        center = menu.actionGeometry(quit_action).center()
        opened_at_entry = menu.mapToGlobal(center)
        menu._opened_pos = opened_at_entry

        # A press that came too early does not count when it is released later.
        QTest.mousePress(menu, Qt.MouseButton.LeftButton, pos=center)
        clock.monotonic.return_value += CLICK_GUARD_S + 0.1
        QTest.mouseRelease(menu, Qt.MouseButton.LeftButton, pos=center)
        self.assertFalse(quits)

        menu._opened_pos = opened_at_entry + QPoint(0, 60)  # moved to the entry
        QTest.mouseClick(menu, Qt.MouseButton.RightButton, pos=center)
        self.assertFalse(quits)
        menu._opened_pos = opened_at_entry  # not moved: only the longer wait counts
        clock.monotonic.return_value += STILL_CLICK_GUARD_S
        QTest.mouseClick(menu, Qt.MouseButton.LeftButton, pos=center)
        self.assertEqual(quits, [True])


if __name__ == "__main__":
    unittest.main()
