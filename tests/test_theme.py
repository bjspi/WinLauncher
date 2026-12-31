"""Light, dark and Windows-following appearance."""

from __future__ import annotations

import os
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QApplication

from winlauncher.settings import Appearance, Settings, settings_from_json
from winlauncher.ui import theme as theme_module
from winlauncher.ui.settings import SettingsDialog
from winlauncher.ui.theme import DARK, LIGHT, colors, stylesheet, theme
from winlauncher.ui.website_icons import WebsiteIcons

READABLE_CONTRAST = 4.5  # WCAG AA for small text.


def contrast(first: str, second: str) -> float:
    def luminance(name: str) -> float:
        color = QColor(name)
        red, green, blue = (
            part / 12.92 if part <= 0.04045 else ((part + 0.055) / 1.055) ** 2.4
            for part in (color.redF(), color.greenF(), color.blueF())
        )
        return 0.2126 * red + 0.7152 * green + 0.0722 * blue

    darker, lighter = sorted((luminance(first), luminance(second)))
    return (lighter + 0.05) / (darker + 0.05)


class ThemeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        # Repainting dialogs left over from earlier tests dominates theme changes.
        cls.app.sendPostedEvents(None, QEvent.Type.DeferredDelete)

    def setUp(self):
        self.addCleanup(theme().use, Appearance.LIGHT)

    def test_choosing_dark_restyles_the_application_and_tells_painters(self):
        changes = []
        connection = theme().changed.connect(lambda: changes.append(colors()))
        self.addCleanup(theme().changed.disconnect, connection)
        theme().use(Appearance.LIGHT)
        changes.clear()

        theme().use(Appearance.DARK)

        self.assertIs(colors(), DARK)
        self.assertEqual(changes, [DARK])
        self.assertIn(DARK.surface, self.app.styleSheet())
        theme().use(Appearance.DARK)
        self.assertEqual(changes, [DARK])  # The same colors change nothing.

    def test_matching_windows_follows_the_reported_color_scheme(self):
        with patch.object(self.app.styleHints(), "colorScheme", return_value=Qt.ColorScheme.Dark):
            theme().use(Appearance.SYSTEM)
            self.assertIs(colors(), DARK)

    def test_both_themes_fill_every_stylesheet_color(self):
        for theme_colors in (LIGHT, DARK):
            with self.subTest(theme=theme_colors.menu_check):
                sheet = stylesheet(theme_colors)
                self.assertNotIn("$", sheet)
                self.assertIn((theme_module.ASSETS / theme_colors.combo_arrow).as_posix(), sheet)

    def test_small_text_in_the_bar_is_readable(self):
        for palette in (LIGHT, DARK):
            for text, background in (
                (palette.hint, palette.surface),
                (palette.status, palette.surface),
                (palette.faint, palette.surface),
                (palette.muted, palette.selected),  # Ctrl+N on the selected row.
                (palette.exclusion, palette.exclusion_background),  # An excluded scope.
            ):
                with self.subTest(text=text, background=background):
                    self.assertGreaterEqual(contrast(text, background), READABLE_CONTRAST)

    def test_settings_store_the_appearance_the_dialog_offers(self):
        self.assertEqual(Settings().appearance, Appearance.SYSTEM)
        self.assertEqual(settings_from_json({"appearance": "dark"}).appearance, "dark")
        with self.assertRaisesRegex(ValueError, "Appearance"):
            settings_from_json({"appearance": "sepia"})
        dialog = SettingsDialog(
            Settings(roots=(), appearance="light"),
            startup_enabled=False,
            set_startup=None,
            website_icons=WebsiteIcons(),
        )
        self.addCleanup(dialog.deleteLater)
        self.assertEqual(dialog.general.appearance.currentData(), "light")
        dialog.general.appearance.setCurrentIndex(dialog.general.appearance.findData("dark"))
        self.assertEqual(dialog.read_settings().appearance, "dark")

    def test_tray_entries_name_and_answer_their_letter(self):
        from PySide6.QtCore import QObject
        from PySide6.QtTest import QTest

        from winlauncher.ui.tray import TrayMenu

        owner = QObject()
        tray = TrayMenu(owner, autostart_available=False)
        texts = [action.text() for action in tray.menu.actions() if action.text()]
        letters = [text.rpartition("	")[2] for text in texts]
        self.assertEqual(len(letters), len(set(letters)))  # Every letter triggers one entry.
        opened = []
        tray.settings_requested.connect(lambda: opened.append("settings"))
        tray.autostart_toggled.connect(lambda _checked: opened.append("autostart"))
        QTest.keyClick(tray.menu, Qt.Key.Key_K)
        QTest.keyClick(tray.menu, Qt.Key.Key_W)  # Disabled: nothing happens.
        QTest.keyClick(tray.menu, Qt.Key.Key_K, Qt.KeyboardModifier.ControlModifier)
        self.assertEqual(opened, ["settings"])


if __name__ == "__main__":
    unittest.main()
