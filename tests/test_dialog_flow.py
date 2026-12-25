"""Test dialog flow."""

from __future__ import annotations

import os
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt
from PySide6.QtTest import QSignalSpy, QTest
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFileDialog,
    QLineEdit,
)
from ui_support import LauncherTest

from winlauncher.catalog.model import ItemKind
from winlauncher.releases import Release
from winlauncher.ui.dialogs import bring_to_front, run_modal
from winlauncher.ui.exclude_dialog import ExcludeFolderDialog, FolderChoice, PatternDialog
from winlauncher.ui.file_pickers import pick_path
from winlauncher.ui.info_dialog import InfoDialog
from winlauncher.ui.messages import MessageDialog, message
from winlauncher.ui.plugins import ask_text
from winlauncher.ui.settings import SettingsDialog
from winlauncher.ui.tasks import TaskCategory


class DialogFlowTest(LauncherTest):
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
        self.controller.keyboard.toggle_launcher()
        self.app.processEvents()
        self.assertFalse(self.window.isVisible())
        self.assertIs(QApplication.activeWindow(), parent)
        QTest.keyClick(parent, Qt.Key.Key_Escape)
        self.assertFalse(parent.isVisible())
        self.controller.keyboard.toggle_launcher()
        self.app.processEvents()
        self.assertTrue(self.window.query.hasFocus())

    def open_settings(self) -> SettingsDialog:
        """Open the real independent Settings window without reading Windows Startup."""
        self.controller.autostart.shortcut = Mock()
        self.controller.autostart.shortcut.is_enabled.return_value = False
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
            settings.general.limit.setValue(41)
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
            self.assertIsNone(ask_text(settings.general.limit, "Sign in", "Enter a code"))
        with patch.object(QFileDialog, "exec", run):
            self.assertIsNone(pick_path(settings.general.limit, "Choose a folder"))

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
            patch.object(self.controller.changes, "apply", side_effect=OSError("watch failed")),
            patch.object(MessageDialog, "exec", run),
            self.assertLogs("winlauncher.ui.controller", "ERROR"),
        ):
            settings.general.limit.setValue(41)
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
            message(settings.general.limit, "Source failed", "A background settings action failed.")

    def test_hidden_bar_background_failure_is_an_independent_foreground_message(self):
        self.window.hide()

        def run(dialog: MessageDialog) -> int:
            self.app.processEvents()
            self.assertIsNone(dialog.parentWidget())
            self.assertEqual(dialog.windowModality(), Qt.WindowModality.ApplicationModal)
            self.assertTrue(dialog.isVisible())
            self.assertIs(QApplication.activeWindow(), dialog)
            self.assertIs(QApplication.focusWidget().window(), dialog)
            self.controller.keyboard.toggle_launcher()
            self.app.processEvents()
            self.assertFalse(self.window.isVisible())
            self.assertIs(QApplication.activeWindow(), dialog)
            QTest.keyClick(dialog, Qt.Key.Key_Escape)
            self.assertFalse(dialog.isVisible())
            return dialog.result()

        with patch.object(MessageDialog, "exec", run):
            self.controller.results.action_failed("A background action failed.")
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
                "winlauncher.ui.release_updates.messages.show_message", return_value="Cancel"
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

        for action in (self.controller.index_status.show_dialog, self.controller.show_about):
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
            self.controller.updates.offer_update(Release(1, 2, 3))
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
            self.window.focus_watch.focus_left()  # Losing focus to the picker must not end the search.
            self.assertFalse(self.window.focus_watch.auto_hide.isActive())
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

        with patch.object(ExcludeFolderDialog, "exec", choose), patch.object(c.folders, "start"):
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
