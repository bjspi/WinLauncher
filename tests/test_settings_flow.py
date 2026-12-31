"""Test settings flow."""

from __future__ import annotations

import json
import os
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QLocale, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QApplication,
    QDialogButtonBox,
    QLabel,
    QPushButton,
)
from ui_support import DeferredTasks, LauncherTest

from winlauncher.catalog.model import CatalogSource, FolderDepth
from winlauncher.catalog.priority import FolderPriority
from winlauncher.platform.changes import FolderChange
from winlauncher.settings import Settings, settings_from_json
from winlauncher.ui.controller import LauncherController
from winlauncher.ui.ranking_settings import format_advanced_rules
from winlauncher.ui.settings import SettingsDialog
from winlauncher.ui.tasks import TaskCategory
from winlauncher.ui.widgets import NUMBER_FIELD_WIDTH, NumberField


class UnfinishedEntryTest(LauncherTest):
    def test_an_unfinished_entry_does_not_take_over_typing_in_another(self):
        dialog = self.settings_dialog(self.controller.settings, save=Mock())
        self.addCleanup(dialog.deleteLater)
        for page in ("Commands", "Websites"):
            dialog.show_page(page)
            editor = dialog.menu_commands if page == "Commands" else dialog.websites
            editor.add_entry()
            editor.title.setText("Half")
            editor.list.setCurrentRow(0)
            before = editor.title.text()
            editor.title.end(False)
            QTest.keyClicks(editor.title, "XYZ")
            self.assertEqual(editor.list.currentRow(), 0)
            self.assertEqual(editor.title.text(), f"{before}XYZ")
            with self.assertRaises(ValueError):
                dialog.read_settings()  # Still named as the reason nothing is saved.
            editor.list.takeItem(editor.list.count() - 1)

    def test_an_unfinished_entry_holds_back_only_its_own_page(self):
        saved = []
        dialog = self.settings_dialog(self.controller.settings, save=saved.append)
        self.addCleanup(dialog.deleteLater)
        dialog.show_page("Websites")
        websites, status = dialog.websites, dialog.edits.save_status
        websites.add_entry()
        dialog.edits.save_timer.timeout.emit()
        self.assertEqual((saved, status.text()), ([], ""))  # Nothing typed yet, nothing wrong.
        websites.title.setText("Half")
        dialog.general.limit.setValue(25)
        dialog.edits.save_timer.timeout.emit()
        self.assertEqual([settings.max_results for settings in saved], [25])
        self.assertEqual(saved[0].websites, self.controller.settings.websites)
        self.assertIn("Websites not saved: Website 8:", status.text())
        self.assertFalse(websites.note.isHidden())
        websites.keyword.setText("half")
        websites.url.setText("https://example.org/?q=%s")
        dialog.edits.save_timer.timeout.emit()
        self.assertEqual(saved[-1].websites[-1].keyword, "half")
        self.assertEqual(status.text(), "Settings saved.")
        self.assertTrue(websites.note.isHidden())
        websites.keyword.setText("")
        dialog.general.limit.setValue(30)
        with patch("winlauncher.ui.settings_edits.ask", return_value=True):
            dialog.reject()  # Close anyway: only the unfinished edit is dropped.
        self.assertEqual((saved[-1].max_results, saved[-1].websites[-1].keyword), (30, "half"))


class RankingTest(LauncherTest):
    def test_unknown_advanced_rules_are_refused(self):
        from winlauncher.ui.ranking_settings import parse_advanced_rules

        with self.assertRaises(ValueError):
            parse_advanced_rules('{"extension_priority": []}')

    def test_folders_get_a_level_and_a_boost_of_their_own(self):
        work, archive = str(self.root / "Work"), str(self.root / "Archive")
        rules = (FolderPriority(work, 25, "high"), FolderPriority(archive, 0, "ignored"))
        saved = []
        dialog = self.settings_dialog(
            replace(self.controller.settings, folder_priorities=rules), save=saved.append
        )
        self.addCleanup(dialog.deleteLater)
        dialog.show_page("Ranking")
        folders = dialog.ranking.folders
        texts = [folders.list.item(row).text() for row in range(folders.list.count())]
        self.assertEqual(texts, [f"{work}   ·   High   ·   +25", f"{archive}   ·   Hidden"])
        self.assertEqual(dialog.read_settings().folder_priorities, rules)
        self.assertFalse(folders.level.isEnabled() or folders.boost.isEnabled())
        folders.list.setCurrentRow(1)
        self.assertEqual((folders.level.currentText(), folders.boost.value()), ("Hidden", 0))
        self.assertEqual(folders.rules(), rules)  # Showing a rule does not change any.
        folders.add_folders([self.root / "New"])
        self.assertTrue(folders.level.isEnabled())  # Added ones are selected at once.
        folders.level.setCurrentIndex(folders.level.findText("Low"))
        folders.level.activated.emit(folders.level.currentIndex())
        folders.boost.setText("-15")
        dialog.edits.save_timer.timeout.emit()
        self.assertEqual(
            saved[-1].folder_priorities,
            (*rules, FolderPriority(str(self.root / "New"), -15, "low")),
        )
        dialog.ranking.lower_folder(work.upper())  # Listed already: its rule changes.
        self.assertEqual(len(folders.rules()), 3)
        self.assertEqual(folders.rules()[0].search_priority, "low")

    def test_advanced_rules_are_folded_and_hold_back_no_folder_priority(self):
        saved = []
        dialog = self.settings_dialog(self.controller.settings, save=saved.append)
        self.addCleanup(dialog.deleteLater)
        dialog.show_page("Ranking")
        ranking = dialog.ranking
        self.assertTrue(ranking.rules_block.isHidden())
        ranking.fold_button.click()
        self.assertFalse(ranking.rules_block.isHidden())
        ranking.rule_json.setPlainText("{")
        ranking.rank_projects.setChecked(True)
        dialog.edits.save_timer.timeout.emit()
        self.assertTrue(saved[-1].rank_code_projects)
        self.assertIn("not valid JSON", ranking.rules_note.text())
        ranking.fold_button.click()
        self.assertTrue(ranking.rules_block.isHidden())


class SettingsFlowTest(LauncherTest):
    def test_the_first_start_is_only_when_no_settings_existed(self):
        self.assertFalse(self.controller.first_start)
        fresh = self.root.parent / "fresh"
        with (
            patch("winlauncher.ui.controller.BackgroundTasks", DeferredTasks),
            patch("winlauncher.ui.platform_events.FolderWatch.start"),
            patch("winlauncher.ui.tray.QSystemTrayIcon.isSystemTrayAvailable", return_value=False),
            patch("winlauncher.settings.default_roots", return_value=()),
        ):
            first = LauncherController(fresh, hooks=False)
        self.addCleanup(first.close)
        self.assertTrue(first.first_start)
        self.assertTrue((fresh / "settings.json").is_file())

    def test_the_welcome_shows_the_bar_or_the_folder_settings(self):
        def answer(folders: bool):
            def run(dialog):
                self.assertIn(self.root.name, dialog.findChild(QLabel, "factValue").text())
                self.assertEqual(dialog.autostart.isChecked(), os.name == "nt")
                if folders:
                    dialog._choose_folders()
                else:
                    dialog.accept()
                return dialog.result()

            return patch("winlauncher.ui.controller.run_modal", run)

        self.window.hide()
        # Never the real Startup folder: the switch is on at first and would be applied.
        autostart = patch.object(self.controller.autostart, "toggle").start()
        patch.object(self.controller.autostart, "sync").start()  # Not this machine's state.
        self.controller.tray.autostart.setChecked(False)
        with answer(False), patch.object(self.controller, "edit_settings") as settings:
            self.controller.welcome()
        self.assertTrue(self.window.isVisible())
        settings.assert_not_called()
        if os.name == "nt":
            autostart.assert_called_with(True)
        self.window.hide()
        with answer(True), patch.object(self.controller, "edit_settings") as settings:
            self.controller.welcome()
        settings.assert_called_once_with("Search folders")
        self.assertFalse(self.window.isVisible())

    def test_search_folders_show_and_change_their_depth(self):
        projects, docs = str(self.root / "Projects"), str(self.root / "Docs")
        settings = replace(
            self.controller.settings,
            roots=(projects, docs),
            folder_depths=(FolderDepth(projects, 3),),
        )
        dialog = self.settings_dialog(settings)
        dialog.show_page("Search folders")
        folders = dialog.folders.roots
        texts = [folders.list.item(row).text() for row in range(folders.list.count())]
        self.assertEqual(texts, [f"{projects}   ·   3 levels", docs])
        self.assertFalse(folders.depth.isEnabled())  # Nothing selected yet.
        folders.list.setCurrentRow(1)
        self.assertEqual(folders.depth.currentData(), None)
        folders.depth.setCurrentIndex(folders.depth.findData(2))
        folders.depth.activated.emit(folders.depth.currentIndex())
        folders.list.setCurrentRow(0)
        self.assertEqual(folders.depth.currentData(), 3)
        read = dialog.read_settings()
        self.assertEqual(read.roots, (projects, docs))
        self.assertEqual(read.folder_depths, (FolderDepth(projects, 3), FolderDepth(docs, 2)))

    def test_search_folders_count_their_entries_and_preview_a_depth(self):
        for name in ("a/b/c/one.txt", "a/b/c/two.txt", "a/top.txt"):
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("x", encoding="utf-8")
        self.indexing.request_full()
        self.tasks.finish(TaskCategory.INDEX)
        self.controller.edit_settings("Search folders")
        dialog = self.controller.settings_dialog
        self.addCleanup(dialog.reject)
        folders = dialog.folders.roots
        listed = self.controller.store.count_listed(CatalogSource(self.root).id)
        self.assertIn(f"{listed:,} entries", folders.list.item(0).text())
        folders.list.setCurrentRow(0)
        self.assertTrue(folders.effect.isHidden())  # All levels: nothing goes.
        folders.depth.setCurrentIndex(folders.depth.findData(1))
        folders.depth.activated.emit(folders.depth.currentIndex())
        self.assertIn("1 level", folders.list.item(0).text())
        self.assertIn(f"of the {listed:,} entries listed now go", folders.effect.text())

    def test_analysis_suggestions_fill_in_the_settings_before_saving(self):
        from winlauncher.catalog.analysis import Suggestion, SuggestionKind

        low = str(self.root / "Old")
        suggestions = [
            Suggestion(SuggestionKind.DEPTH, str(self.root), 900, 0, 3),
            Suggestion(SuggestionKind.PROJECTS, "", 800, 0),
            Suggestion(SuggestionKind.LOWER, low, 700, 0),
        ]
        self.controller.edit_settings("Search folders")
        dialog = self.controller.settings_dialog
        self.addCleanup(dialog.reject)
        shown = []

        def tick_all(parent, title, text, choices):
            shown.extend(choices)
            return frozenset(choice.key for choice in choices)

        with (
            patch("winlauncher.ui.folder_settings.analyze", return_value=suggestions),
            patch("winlauncher.ui.folder_settings.choose_items", tick_all),
        ):
            dialog.folders.analyze_catalog()
            self.assertFalse(dialog.folders.analyze_button.isEnabled())  # Working on a worker.
            self.assertEqual(shown, [])
            self.tasks.finish(TaskCategory.PREFETCH)
        self.assertTrue(dialog.folders.analyze_button.isEnabled())
        self.assertEqual([c.label for c in shown], [s.title for s in suggestions])
        read = dialog.read_settings()
        self.assertEqual(read.folder_depths, (FolderDepth(str(self.root), 3),))
        self.assertTrue(read.code_projects_top_level)
        self.assertEqual(read.folder_priorities[-1], FolderPriority(low, -20, "low"))
        self.assertEqual(self.controller.settings.folder_depths, ())  # Not saved yet.

    def test_settings_export_and_import_replace_everything_after_asking(self):
        exported = self.root.parent / "exported.json"
        self.controller.edit_settings()
        dialog = self.controller.settings_dialog
        dialog.general.limit.setValue(17)  # Unsaved, but exported as shown.
        with (
            patch("winlauncher.ui.settings_edits.pick_save_path", return_value=exported),
            patch("winlauncher.ui.settings_edits.message") as told,
        ):
            dialog.edits.export_settings()
        self.assertEqual(told.call_args.args[1], "Settings exported")
        self.assertEqual(json.loads(exported.read_text(encoding="utf-8"))["max_results"], 17)
        self.assertNotEqual(self.controller.settings.max_results, 17)
        with (
            patch("winlauncher.ui.settings_edits.pick_path", return_value=exported),
            patch("winlauncher.ui.settings_edits.ask", return_value=False),
        ):
            dialog.edits.import_settings()
        self.assertNotEqual(self.controller.settings.max_results, 17)
        with (
            patch("winlauncher.ui.settings_edits.pick_path", return_value=exported),
            patch("winlauncher.ui.settings_edits.ask", return_value=True),
        ):
            dialog.edits.import_settings()
        self.assertEqual(self.controller.settings.max_results, 17)
        self.app.processEvents()  # The old window closes, a new one shows the import.
        reopened = self.controller.settings_dialog
        self.assertIsNot(reopened, dialog)
        self.assertEqual(reopened.general.limit.value(), 17)
        reopened.reject()

    def test_indexing_settings_restart_monitor_and_rescan(self):
        c = self.controller
        self.window.set_scope(self.root)
        before = self.tasks.count(TaskCategory.INDEX)
        stale = self.root / "old"
        c.folders.events.put(FolderChange(stale))
        with patch.object(c.folders, "start") as monitor:
            c.apply_settings(replace(c.settings, excluded_patterns=("build",)))
        monitor.assert_called_once()
        c.folders.drain()
        self.assertNotIn(stale, self.indexing.dirty_folders)
        self.assertEqual(self.tasks.count(TaskCategory.INDEX), before + 1)
        self.assertIsNone(self.window.scope)

    def test_number_fields_show_values_and_clamp_typed_numbers(self):
        dialog = self.settings_dialog(self.controller.settings)
        dialog.show()
        QApplication.processEvents()
        dialog.show_page("Search folders")
        field = dialog.folders.content_threads
        self.assertEqual(field.text(), str(self.controller.settings.content_search_threads))
        # Qt 6.12 collapsed the text area of styled spin boxes to one pixel.
        self.assertEqual(field.width(), NUMBER_FIELD_WIDTH)
        field.setText("")
        self.assertEqual(field.value(), self.controller.settings.content_search_threads)
        field.setText("99")
        self.assertEqual(field.value(), 16)
        field.setValue(4)
        QTest.keyClick(field, Qt.Key.Key_Up)
        self.assertEqual(field.text(), "5")
        dialog.deleteLater()

    def test_number_fields_read_digits_grouped_as_the_region_writes_them(self):
        for region, text in (
            (QLocale.Language.German, "350.000"),
            (QLocale.Language.English, "350,000"),
        ):
            field = NumberField((10_000, 1_000_000), 200_000)
            field.setLocale(QLocale(region))
            field.validator().setLocale(QLocale(region))
            field.clear()
            QTest.keyClicks(field, text)
            self.assertEqual((field.text(), field.value()), (text, 350_000))

    def test_the_refresh_interval_is_shown_in_minutes_and_kept_until_changed(self):
        settings = replace(self.controller.settings, rescan_seconds=90)  # From the file.
        dialog = self.settings_dialog(settings)
        self.addCleanup(dialog.deleteLater)
        dialog.show_page("Search folders")
        self.assertEqual(dialog.folders.scan_interval.text(), "2")
        self.assertEqual(dialog.read_settings(), settings)
        dialog.folders.scan_interval.setText("45")
        self.assertEqual(dialog.read_settings().rescan_seconds, 45 * 60)

    def test_the_on_demand_search_is_set_below_the_catalog(self):
        settings = replace(self.controller.settings, on_demand_search=False, on_demand_keep=False)
        dialog = self.settings_dialog(settings)
        self.addCleanup(dialog.deleteLater)
        dialog.show_page("Search folders")
        page = dialog.folders
        details = (page.on_demand_keep, page.on_demand_entries, page.on_demand_seconds)
        self.assertFalse(any(control.isEnabled() for control in details))
        self.assertEqual(dialog.read_settings(), settings)
        page.on_demand.setChecked(True)
        self.assertTrue(all(control.isEnabled() for control in details))
        page.on_demand_keep.setChecked(True)
        QTest.keyClick(page.on_demand_entries, Qt.Key.Key_Up)
        page.on_demand_seconds.setText("999")
        changed = dialog.read_settings()
        self.assertEqual((changed.on_demand_search, changed.on_demand_keep), (True, True))
        self.assertEqual(
            (changed.on_demand_max_entries, changed.on_demand_max_seconds), (210_000, 120)
        )
        for invalid in ({"on_demand_max_entries": 9_999}, {"on_demand_max_seconds": 121}):
            with self.assertRaisesRegex(ValueError, "on-demand search must stop"):
                replace(settings, **invalid)

    def test_search_settings_save_and_refresh_without_reindexing(self):
        c = self.controller
        self.window.set_scope(self.root)
        indexed = self.tasks.count(TaskCategory.INDEX)
        dialog = self.settings_dialog(c.settings, save=c.apply_settings)
        self.addCleanup(dialog.deleteLater)
        dialog.show()
        dialog.show_page("Search folders")
        dialog.folders.content_threads.setValue(8)
        dialog.general.limit.setValue(20)
        c.search.run()
        previous_cancel = c.search.running
        with patch.object(c.folders, "start") as monitor:
            dialog.save()
        self.assertEqual(c.settings_file.load().content_search_threads, 8)
        self.assertTrue(previous_cancel.is_set())
        self.assertEqual(self.tasks.count(TaskCategory.INDEX), indexed)
        self.assertEqual(self.window.scope, self.root)
        monitor.assert_not_called()
        self.tasks.finish(TaskCategory.EXPLORER)

    def test_settings_save_failure_keeps_dialog_and_edits(self):
        save = Mock(side_effect=OSError("Disk unavailable"))
        dialog = self.settings_dialog(self.controller.settings, save=save)
        dialog.show()
        dialog.general.limit.setValue(25)
        with patch("winlauncher.ui.settings_edits.message") as warning:
            dialog.save()
        warning.assert_called_once()
        self.assertTrue(dialog.isVisible())
        self.assertEqual(dialog.general.limit.value(), 25)
        save.side_effect = None
        dialog.save()
        self.assertTrue(dialog.isVisible())
        self.assertEqual(dialog.result_settings.max_results, 25)
        dialog.deleteLater()

    def test_auto_hide_settings_are_read_from_the_dialog(self):
        dialog = self.settings_dialog(self.controller.settings)
        self.assertEqual(dialog.general.auto_hide_delay.text(), "1.5")
        dialog.general.auto_hide_delay.setText("2,5")  # A decimal comma counts as well.
        dialog.general.auto_hide_typed_delay.setText("0")
        settings = dialog.read_settings()
        self.assertEqual((settings.auto_hide_seconds, settings.auto_hide_typed_seconds), (2.5, 0))
        with self.assertRaisesRegex(ValueError, "Auto-close"):
            Settings(roots=(), auto_hide_seconds=-1.0)
        with self.assertRaisesRegex(ValueError, "with a query"):
            Settings(roots=(), auto_hide_typed_seconds=601.0)
        # Earlier versions wrote whole seconds and switched closing off separately.
        old = settings_from_json({"auto_hide": True, "auto_hide_seconds": 2})
        self.assertEqual((old.auto_hide_seconds, old.auto_hide_typed_seconds), (2.0, 30.0))
        off = settings_from_json({"auto_hide": False, "auto_hide_seconds": 2})
        self.assertEqual((off.auto_hide_seconds, off.auto_hide_typed_seconds), (0.0, 0.0))
        dialog.deleteLater()

    def test_settings_window_reopens_at_the_size_the_user_gave_it(self):
        size_file = Path(self.temporary.name) / "settings-window.json"
        dialog = self.settings_dialog(self.controller.settings, size_file=size_file)
        dialog.reject()
        self.assertFalse(size_file.exists())  # Unchanged: nothing to remember.
        dialog = self.settings_dialog(self.controller.settings, size_file=size_file)
        dialog.resize(700, 500)
        dialog.reject()
        dialog = self.settings_dialog(self.controller.settings, size_file=size_file)
        self.assertEqual((dialog.width(), dialog.height()), (700, 500))
        dialog.reject()
        size_file.write_text("[]", encoding="utf-8")
        dialog = self.settings_dialog(self.controller.settings, size_file=size_file)
        self.assertNotEqual((dialog.width(), dialog.height()), (700, 500))
        dialog.reject()

    def test_settings_save_themselves_while_the_window_stays_open(self):
        dialog = self.settings_dialog(self.controller.settings, save=self.controller.apply_settings)
        dialog.show()
        self.assertEqual(dialog.buttons.standardButtons(), QDialogButtonBox.StandardButton.Close)
        close = dialog.buttons.button(QDialogButtonBox.StandardButton.Close)
        self.assertFalse(close.isDefault() or close.autoDefault())  # Enter never closes.
        for limit in (25, 30):
            dialog.general.limit.setValue(limit)
            self.assertTrue(dialog.edits.save_timer.isActive())  # After a pause in typing.
            self.assertEqual(dialog.edits.save_status.text(), "Saving…")
            self.assertTrue(dialog.edits.save_status.spinner.isVisible())
            dialog.edits.save_timer.timeout.emit()
            self.assertTrue(dialog.isVisible())
            self.assertEqual(self.controller.settings_file.load().max_results, limit)
            self.assertEqual(dialog.edits.save_status.text(), "Settings saved.")
            self.assertFalse(dialog.edits.save_status.spinner.isVisible())
            self.assertTrue(dialog.edits.save_status.fade_timer.isActive())  # Then it fades out.
        dialog.general.limit.setValue(40)
        dialog.reject()  # What still waited is saved on closing.
        self.assertFalse(dialog.isVisible())
        self.assertEqual(self.controller.settings_file.load().max_results, 40)
        self.assertEqual(dialog.result_settings.max_results, 40)
        dialog.deleteLater()

    def test_settings_open_their_folder_and_show_the_log_file(self):
        folder = Path(r"C:\WinLauncher data")
        with (
            patch("winlauncher.ui.settings_sidebar.open_data_folder") as opened,
            patch("winlauncher.ui.settings_sidebar.show_log_file") as shown,
        ):
            dialog = self.settings_dialog(self.controller.settings, data_dir=folder)
            links = {
                button.text(): button
                for button in dialog.findChildren(QPushButton)
                if button.objectName() == "sidebarLink"
            }
            links["Open settings folder"].click()
            links["Show log file"].click()
        opened.assert_called_once_with(folder)
        shown.assert_called_once_with(folder)
        dialog.deleteLater()
        plain = self.settings_dialog(self.controller.settings)  # Without a folder: no links.
        self.assertFalse(
            [b for b in plain.findChildren(QPushButton) if b.objectName() == "sidebarLink"]
        )
        plain.deleteLater()

    def test_invalid_settings_are_not_saved_and_closing_asks_first(self):
        saved = []
        dialog = self.settings_dialog(self.controller.settings, save=saved.append)
        dialog.show()
        dialog.show_page("Ranking")
        dialog.ranking.rule_json.setPlainText("{")
        dialog.edits.save_timer.timeout.emit()
        self.assertEqual(saved, [])
        self.assertIn("not valid JSON", dialog.edits.save_status.text())
        with patch("winlauncher.ui.settings_edits.ask", return_value=False) as asked:
            dialog.reject()
        asked.assert_called_once()
        self.assertTrue(dialog.isVisible())  # Kept open to fix the rules.
        dialog.ranking.rule_json.setPlainText(format_advanced_rules(self.controller.settings))
        dialog.edits.save_timer.timeout.emit()
        self.assertEqual(dialog.edits.save_status.text(), "")  # Nothing changed, nothing saved.
        self.assertEqual(saved, [])
        dialog.reject()
        self.assertFalse(dialog.isVisible())
        dialog.deleteLater()

    def test_settings_pages_open_by_title_in_any_case_also_when_already_open(self):
        c = self.controller
        with patch.object(SettingsDialog, "show"), patch.object(SettingsDialog, "activateWindow"):
            c.edit_settings("ranking")
            self.addCleanup(c._settings_closed)
            self.assertEqual(c.settings_dialog.current_page(), "Ranking")
            c.edit_settings("Shortcuts")
        self.assertEqual(c.settings_dialog.current_page(), "Shortcuts")

    def test_restart_reopens_settings_at_the_page_shown(self):
        c = self.controller
        with patch.object(SettingsDialog, "show"), patch.object(SettingsDialog, "activateWindow"):
            c.edit_settings("Ranking")
        self.addCleanup(c._settings_closed)
        with (
            patch("winlauncher.ui.controller.QProcess.startDetached", return_value=True) as start,
            patch("winlauncher.ui.controller.QApplication.instance"),
            patch(
                "winlauncher.ui.controller.application_command",
                side_effect=lambda arguments: ["host.exe", *arguments],
            ),
        ):
            c.restart()
        _program, arguments, _cwd = start.call_args.args
        self.assertEqual(arguments[arguments.index("--settings") + 1], "Ranking")

    def test_settings_build_a_page_when_shown_and_read_only_built_pages(self):
        settings = replace(self.controller.settings, max_results=33, double_ctrl_ms=400)
        dialog = self.settings_dialog(settings)
        self.addCleanup(dialog.deleteLater)

        def built() -> list[str]:
            return [spec.title for spec in dialog.navigation.built_pages()]

        self.assertEqual(built(), ["General"])  # The page shown first.
        self.assertEqual(dialog.read_settings(), settings)
        dialog.general.limit.setValue(44)
        dialog.show_page("Ranking")
        self.assertEqual(built(), ["General", "Ranking"])
        dialog.ranking.rank_projects.setChecked(not settings.rank_code_projects)
        edited = dialog.read_settings()
        self.assertEqual(
            (edited.max_results, edited.rank_code_projects), (44, not settings.rank_code_projects)
        )
        self.assertEqual(
            replace(edited, max_results=33, rank_code_projects=settings.rank_code_projects),
            settings,
        )
        # An exclusion saved elsewhere reaches a page that is not built yet.
        dialog.add_exclusion(pattern="*.lazy-page")
        self.assertIn("*.lazy-page", dialog.read_settings().excluded_patterns)
        dialog.show_page("Exclusions")
        self.assertIn("*.lazy-page", dialog.exclusions.patterns.toPlainText())
        dialog.navigation.build_all_pages()
        self.assertEqual(len(built()), dialog.navigation.list.count())

    def test_settings_is_a_window_of_its_own_that_keeps_outside_exclusions(self):
        c = self.controller
        c.autostart.shortcut = Mock()  # Never read the real Startup folder.
        c.autostart.shortcut.is_enabled.return_value = False
        self.assertTrue(self.window.isVisible())
        c.edit_settings()
        self.assertFalse(self.window.isVisible())  # Settings opened last, so it is in front.
        dialog = c.settings_dialog
        self.assertIsNotNone(dialog)
        self.assertFalse(dialog.isModal())
        self.assertIsNone(dialog.parent())  # The search bar can come in front of it.
        c.edit_settings()
        self.assertIs(c.settings_dialog, dialog)  # Brought forward, not opened twice.
        folder = self.root / "noise"
        folder.mkdir()
        with patch("winlauncher.ui.controller.ExcludeFolderDialog") as picker:
            picker.return_value.exec.return_value = True
            picker.return_value.chosen_folder.return_value = folder
            picker.return_value.pattern = None
            c.exclude_folder(folder, is_folder=True)
            picker.return_value.pattern = "**\\noise\\deep"
            c.exclude_folder(folder, is_folder=True)
        dialog.save()  # Saving the window afterwards keeps both rules.
        self.assertIn(str(folder), c.settings.excluded_paths)
        self.assertIn("**\\noise\\deep", c.settings.excluded_patterns)
        dialog.reject()
        self.assertIsNone(c.settings_dialog)

    def test_autostart_tray_and_settings_share_state_and_restore_on_error(self):
        c = self.controller
        startup = c.autostart.shortcut = Mock()
        startup.is_enabled.return_value = False
        c.autostart.sync()
        self.assertFalse(c.tray.autostart.isChecked())
        startup.is_enabled.return_value = True
        c.tray.autostart.trigger()
        startup.set_enabled.assert_called_once_with(True)
        self.assertTrue(c.tray.autostart.isChecked())
        dialog = self.settings_dialog(
            c.settings, startup_enabled=True, set_startup=c.autostart.set_enabled
        )
        startup.set_enabled.side_effect = OSError("Access denied")
        with patch("winlauncher.ui.settings_pages.message") as warning:
            dialog.general.autostart.click()
        warning.assert_called_once()
        self.assertTrue(dialog.general.autostart.isChecked())
        self.assertTrue(c.tray.autostart.isChecked())
        dialog.deleteLater()

    def test_tray_failure_restores_actual_autostart_state(self):
        c = self.controller
        startup = c.autostart.shortcut = Mock()
        startup.is_enabled.return_value = False
        startup.set_enabled.side_effect = OSError("Access denied")
        with patch("winlauncher.ui.messages.message") as warning:
            c.tray.autostart.trigger()
        warning.assert_called_once()
        self.assertFalse(c.tray.autostart.isChecked())
