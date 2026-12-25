"""Test plugin ui."""

from __future__ import annotations

import os
import tempfile
import unittest
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from plugin_support import ANNA, BERND, TEAM, FakePlugin
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from ui_support import LauncherTest

from winlauncher.connectivity import OFFLINE_VARIABLE, InternetState, InternetStatus
from winlauncher.plugins.api import (
    MAX_CHIPS,
    Chip,
    PluginAction,
    PluginCommand,
    PluginOption,
    SetupRequired,
)
from winlauncher.plugins.config import PluginConfig, PluginCopy
from winlauncher.plugins.host import PluginHost
from winlauncher.plugins.registry import Discovery, PluginSource
from winlauncher.plugins.search import PluginHit
from winlauncher.settings import Settings, SettingsFile
from winlauncher.ui.result_rows import result_row, shortened_breadcrumbs
from winlauncher.ui.tasks import TaskCategory
from winlauncher.ui.updater import ReleaseUpdater


class PluginStartupTest(LauncherTest):
    """Keep the plugin worker pending while using the bar and Settings."""

    def setUp(self):
        self.config = PluginConfig("fake", enabled=True, keywords=("fk",))
        self.start_launcher(
            files=("Anna notes.txt",),
            plugins=(FakePlugin(),),
            configs=(self.config,),
            load_plugins=False,
        )

    def test_local_search_works_before_discovery_and_cache_joins_the_typed_query(self):
        self.discover.assert_not_called()
        self.assertTrue(self.controller.plugin_refresh.loading)
        self.window.query.setText("anna")
        self.controller.search.run()
        self.tasks.finish(TaskCategory.SEARCH)
        self.assertEqual(self.window.selected_hit().item.path, self.root / "Anna notes.txt")
        previous = PluginHost(Discovery([FakePlugin()]), self.data)
        previous.refresh("fake", self.config)
        self.window.query.setText("anna notes")
        self.controller.search.run()
        self.window.query.setText("@fk bernd")
        self.controller.search.run()
        self.assertEqual(self.window.messages.empty.text(), "Loading plugins…")
        self.controller.search.request_open(None)
        with patch("winlauncher.plugins.host.prepare_forms") as prepare:
            self.tasks.finish(TaskCategory.PLUGIN)
            prepare.assert_called_once()
        self.discover.assert_called_once()
        self.assertFalse(self.controller.plugin_refresh.loading)
        self.tasks.finish(TaskCategory.SEARCH)
        self.tasks.finish(TaskCategory.PLUGIN_OPEN)
        self.assertEqual(self.controller.plugins.plugin("fake").opened, [BERND])
        self.tasks.finish(TaskCategory.SEARCH)  # The earlier file query finishes last.
        self.launch.assert_not_called()

    def test_settings_opens_the_requested_plugin_when_available(self):
        self.controller.edit_settings("Fake")
        dialog = self.controller.settings_dialog
        self.assertEqual(dialog.current_page(), "Plugins")
        self.assertIsNone(dialog.plugin_pages)
        self.assertEqual(dialog.read_settings().plugins, (self.config,))
        self.tasks.finish(TaskCategory.PLUGIN)
        self.assertEqual(dialog.current_page(), "Fake")
        self.assertEqual(dialog.plugin_pages.card("fake").heading, "Fake")

    def test_new_plugin_pages_keep_the_current_page_and_search_links(self):
        self.controller.edit_settings("Fake")
        dialog = self.controller.settings_dialog
        dialog.show_page("Ranking")
        page = dialog.navigation.pages.currentWidget()
        dialog.navigation.search.field.setText("Shortcuts")
        self.tasks.finish(TaskCategory.PLUGIN)
        self.assertEqual(dialog.current_page(), "Ranking")
        self.assertIs(dialog.navigation.pages.currentWidget(), page)
        dialog.navigation.search._open_current()
        self.assertEqual(dialog.current_page(), "Shortcuts")

    def test_manual_refresh_during_discovery_runs_after_loading(self):
        self.controller.rescan()
        self.tasks.finish(TaskCategory.PLUGIN)
        self.assertTrue(self.controller.plugin_refresh.is_refreshing("fake"))
        self.tasks.finish(TaskCategory.PLUGIN)
        self.assertIn(ANNA, self.controller.plugins.state("fake").items)

    def test_failed_discovery_never_redirects_pending_enter_to_a_file(self):
        self.show_file_result("fk.txt")
        self.window.query.setText("fk")
        self.controller.search.request_open(None)
        job = next(job for job in self.tasks.jobs if job.category == TaskCategory.PLUGIN)
        job.on_failure("broken metadata")
        self.tasks.finish(TaskCategory.SEARCH)
        self.assertIn("broken metadata", self.controller.plugins.problems[0])
        self.assertFalse(self.controller.plugin_refresh.loading)
        self.assertIsNone(self.controller.search.pending)
        self.launch.assert_not_called()

    def test_shutdown_discards_a_late_discovery(self):
        self.controller.plugin_refresh.close()
        self.tasks.finish(TaskCategory.PLUGIN)
        self.assertEqual(self.controller.plugins.plugins, [])


class PluginUiTest(LauncherTest):
    def setUp(self):
        config = PluginConfig("fake", enabled=True, keywords=("fk",))
        self.plugin = FakePlugin()
        self.start_launcher(
            files=("Anna notes.txt", "fk notes.txt"), plugins=(self.plugin,), configs=(config,)
        )
        self.controller.plugins.refresh("fake", config)

    def search(self, text: str):
        self.window.query.setText(text)
        self.controller.search.run()
        self.tasks.finish(TaskCategory.SEARCH)
        return [self.window.results.item(i).data(256) for i in range(self.window.results.count())]

    def test_plugin_items_join_file_results_and_open_through_the_plugin(self):
        rows = self.search("anna")
        names = [row.name for row in rows]
        self.assertIn("Fake: Anna Schmidt", names)
        self.assertIn("Anna notes.txt", names)
        row = next(row for row in rows if row.name == "Fake: Anna Schmidt")
        self.assertEqual((row.location, row.target, row.opens_in), ("", ANNA.target, "Fake"))
        self.assertFalse(self.window.delegate._icon(row.hit).isNull())
        self.controller.results.open_item(row.hit, "")
        # On a pool of its own, so a plugin that hangs here never blocks opening files.
        self.assertEqual(self.tasks.count(TaskCategory.ACTION), 0)
        self.tasks.finish(TaskCategory.PLUGIN_OPEN)
        self.assertEqual(self.plugin.opened, [ANNA])

    def test_dates_and_sort_orders_search_plugin_items_too(self):
        dated = replace(BERND, name="Anna Weber", modified=datetime(2026, 7, 15).timestamp())
        self.plugin.items = [ANNA, dated]
        self.controller.plugins.refresh("fake", PluginConfig("fake", enabled=True))
        names = [row.name for row in self.search("anna sort:modified")]
        self.assertIn("Fake: Anna Schmidt", names)
        rows = self.search("anna date:2026-07")
        self.assertEqual([row.name for row in rows], ["Fake: Anna Weber"])
        self.assertEqual(rows[0].metadata, "Modified 2026-07-15 00:00")

    def test_a_plugin_preview_runs_on_a_pool_of_its_own(self):
        from PySide6.QtCore import QSize

        from winlauncher.ui.preview import NO_ITEM_PREVIEW_NOTE, PluginPreviewRequest

        shown = []
        request = PluginPreviewRequest(PluginHit("fake", "Fake", ANNA, 1, ""), QSize(9, 9), False)
        with patch.object(self.window.preview, "show_preview", side_effect=shown.append):
            self.controller.results.load_preview(request)
            # A plugin waiting on the network never holds up the next file's preview.
            self.assertEqual(self.tasks.count(TaskCategory.PREVIEW), 0)
            self.tasks.finish(TaskCategory.PLUGIN_PREVIEW)
        self.assertEqual([preview.note for preview in shown], [NO_ITEM_PREVIEW_NOTE])

    def test_excluding_a_plugin_item_removes_it_and_continues_the_search(self):
        plugin = self.plugin

        def exclude(self, item, context):
            plugin.items = [listed for listed in plugin.items if listed.key != item.key]
            return True

        hit = next(row for row in self.search("anna") if row.name == "Fake: Anna Schmidt").hit
        with patch.object(FakePlugin, "exclude", exclude, create=False):
            self.assertTrue(self.controller.plugins.item_menu(hit).can_exclude)
            self.controller.exclude_plugin_item(hit)
            self.assertTrue(self.controller.search_paused)
            self.tasks.finish(TaskCategory.PLUGIN)
        self.assertFalse(self.controller.search_paused)
        self.assertNotIn(ANNA, self.controller.plugins.state("fake").items)
        names = [row.name for row in self.search("anna")]
        self.assertNotIn("Fake: Anna Schmidt", names)
        self.assertIn("Anna notes.txt", names)

    def test_a_plugin_action_runs_on_the_plugin_pool_and_shows_its_message(self):
        hit = next(row for row in self.search("anna") if row.name == "Fake: Anna Schmidt").hit
        action = PluginAction("Greet", lambda item, context: f"Hello {item.name}")
        with patch("winlauncher.ui.messages.message") as shown:
            self.controller.results.run_plugin_action(hit, action)
            shown.assert_not_called()
            self.tasks.finish(TaskCategory.PLUGIN)
        self.assertEqual(shown.call_args.args[1:3], ("Greet", "Hello Anna Schmidt"))

    def save_plugin(self, **changes):
        settings = self.controller.settings
        config = replace(settings.plugins[0], **changes)
        self.controller.apply_settings(replace(settings, plugins=(config,)))

    def test_saving_changed_options_refreshes_the_plugin_at_once(self):
        plugin_tasks = TaskCategory.PLUGIN
        count = self.tasks.count(plugin_tasks)
        self.save_plugin(keywords=("fake",))  # Keywords change no list.
        self.assertEqual(self.tasks.count(plugin_tasks), count)
        self.save_plugin(options={"count": 5})
        self.assertEqual(self.tasks.count(plugin_tasks), count + 1)
        self.tasks.finish(plugin_tasks)
        self.assertEqual(self.plugin.contexts[-1].options["count"], 5)

    def test_options_changed_during_a_refresh_refresh_again_after_it(self):
        plugin_tasks = TaskCategory.PLUGIN
        scheduler = self.controller.plugin_refresh
        self.controller.rescan()
        self.assertTrue(scheduler.is_refreshing("fake"))
        count = self.tasks.count(plugin_tasks)
        self.save_plugin(options={"count": 7})
        self.assertEqual(self.tasks.count(plugin_tasks), count)  # One refresh at a time.
        self.tasks.finish(plugin_tasks)
        self.tasks.finish(plugin_tasks)
        self.assertEqual(self.plugin.contexts[-1].options["count"], 7)
        self.assertFalse(scheduler.is_refreshing("fake"))

    def test_offline_pause_skips_automatic_refresh_but_allows_manual_and_resumes(self):
        scheduler = self.controller.plugin_refresh
        self.controller.settings = replace(self.controller.settings, plugins_pause_offline=True)
        original = self.controller.plugins.state("fake")
        offline = InternetState(False, False, 42)
        scheduler._internet_checked(offline)
        count = self.tasks.count(TaskCategory.PLUGIN)
        scheduler.refresh("fake", automatic=True)
        self.assertEqual(self.tasks.count(TaskCategory.PLUGIN), count)
        self.assertEqual(self.controller.plugins.state("fake"), original)
        scheduler.refresh_all()
        self.assertEqual(self.tasks.count(TaskCategory.PLUGIN), count + 1)
        self.tasks.finish(TaskCategory.PLUGIN)
        # An inconclusive probe between offline and online must not lose the recovery.
        scheduler._internet_checked(InternetState(checked_at=43))
        scheduler._internet_checked(InternetState(True, False, 44))
        self.assertEqual(self.tasks.count(TaskCategory.PLUGIN), count + 2)
        self.tasks.finish(TaskCategory.PLUGIN)
        scheduler._internet_checked(InternetState(True, True, 45))
        self.assertEqual(self.tasks.count(TaskCategory.PLUGIN), count + 2)
        # Default policy lets plugins decide for themselves even when offline.
        self.controller.settings = replace(self.controller.settings, plugins_pause_offline=False)
        scheduler._internet_checked(offline)
        scheduler.refresh("fake", automatic=True)
        self.assertEqual(self.tasks.count(TaskCategory.PLUGIN), count + 3)

    def test_queued_refresh_rechecks_connectivity_before_calling_plugin(self):
        scheduler = self.controller.plugin_refresh
        self.controller.settings = replace(self.controller.settings, plugins_pause_offline=True)
        scheduler._internet_checked(InternetState(True, True, 42))
        scheduler.refresh("fake", automatic=True)
        calls = len(self.plugin.contexts)
        scheduler._internet_checked(InternetState(False, False, 43))
        self.tasks.finish(TaskCategory.PLUGIN)
        self.assertEqual(len(self.plugin.contexts), calls)
        self.assertFalse(scheduler.is_refreshing("fake"))

    def test_an_offline_instance_contacts_nothing_on_its_own(self):
        network = TaskCategory.NETWORK
        sources = TaskCategory.PLUGIN_SOURCE
        scheduler, watcher = self.controller.plugin_refresh, self.controller.plugin_sources
        scheduler._checking_internet = False
        before = (self.tasks.count(network), self.tasks.count(sources))
        updater = ReleaseUpdater(self.controller)
        with patch.dict(os.environ, {OFFLINE_VARIABLE: "1"}):
            scheduler._check_internet()
            watcher._timer.stop()
            watcher.start()  # Reads the sources on disk, asks no remote.
            updater.start_watching()
        self.assertEqual(self.tasks.count(network), before[0])
        self.assertEqual(self.tasks.count(sources), before[1] + 1)
        self.assertFalse(watcher._timer.isActive())
        self.assertFalse(updater._timer.isActive())

    def test_connectivity_checks_use_their_own_worker_and_stop_with_scheduler(self):
        scheduler = self.controller.plugin_refresh
        network = TaskCategory.NETWORK
        count = self.tasks.count(network)
        scheduler._check_internet()  # Startup's check is still pending.
        self.assertEqual(self.tasks.count(network), count)
        with patch("winlauncher.ui.plugins.probe_internet", return_value=InternetState(True, True)):
            # The startup job holds its original callable; replace it without running I/O.
            job = next(j for j in self.tasks.jobs if j.category == network and not j.done)
            job.done = True
            job.on_success(InternetState(True, True))
            scheduler._check_internet()
            self.tasks.finish(network)
        self.assertEqual(self.tasks.count(network), count + 1)
        scheduler.close()
        self.assertFalse(scheduler._internet_timer.isActive())
        scheduler._check_internet()
        scheduler._internet_checked(InternetState(False, False))
        self.assertEqual(self.tasks.count(network), count + 1)
        self.assertEqual(self.controller.plugins.internet.status, InternetStatus.ONLINE)

    def test_only_the_at_prefix_hides_matching_files(self):
        names = [row.name for row in self.search("fk")]
        self.assertIn("fk notes.txt", names)
        self.assertIn("Fake: Anna Schmidt", names)
        self.assertEqual(
            [row.name for row in self.search("@fk")],
            [name for name in names if name.startswith("Fake:")],
        )

    def plugin_dialog(self, settings=None, **options):
        dialog = self.settings_dialog(
            settings or self.controller.settings, plugins=self.controller.plugin_refresh, **options
        )
        self.addCleanup(dialog.deleteLater)
        return dialog

    def test_plugin_settings_fit_a_narrow_window(self):
        dialog = self.plugin_dialog(
            plugin_folder=str(self.root / "a folder whose path is rather long" / "plugins")
        )
        dialog.show_page("Plugins")
        dialog.resize(760, 800)
        dialog.show()
        self.addCleanup(dialog.hide)
        self.app.processEvents()
        self.assertEqual(dialog.navigation.pages.currentWidget().horizontalScrollBar().maximum(), 0)

    def test_a_plugin_setting_found_by_search_names_its_plugin(self):
        dialog = self.plugin_dialog()
        name = dialog.plugin_pages.cards[0].heading
        dialog.navigation.search.field.setText(name)
        results = [
            dialog.navigation.search.results.item(row).text()
            for row in range(dialog.navigation.search.results.count())
        ]
        self.assertIn(f"{name}\nPlugins", results)  # The card's header.
        # Its rows, found by the plugin's name, name the plugin as their place.
        self.assertTrue(any(text.endswith(f"\nPlugins › {name}") for text in results))

    def test_a_plugin_option_is_found_by_the_search_words_its_plugin_declares(self):
        dialog = self.plugin_dialog()
        search = dialog.navigation.search
        search.field.setText("anzahl")
        results = [search.results.item(row).text() for row in range(search.results.count())]
        self.assertIn(f"Count\nPlugins › {self.plugin.label}", results)

    def test_settings_page_edits_the_plugin(self):
        dialog = self.plugin_dialog()
        card = dialog.plugin_pages.cards[0]
        self.controller.plugin_refresh.refresh("fake")
        self.assertFalse(card.refresh_button.isEnabled())
        self.tasks.finish(TaskCategory.PLUGIN)
        self.assertTrue(card.refresh_button.isEnabled())
        card.keywords.setText("ff, fff")
        card.boost.setValue(20)
        dialog.plugin_pages.time_limit.setValue(50)
        dialog.plugin_pages.pause_offline.setChecked(True)
        edited = dialog.read_settings()
        self.assertEqual(edited.plugin_time_limit_ms, 50)
        self.assertTrue(edited.plugins_pause_offline)
        self.controller.plugin_refresh._internet_checked(InternetState(False, False, 42))
        self.assertEqual(dialog.plugin_pages.internet_status.text(), "Internet: offline.")
        config = edited.plugins[0]
        self.assertEqual(
            (config.keywords, config.boost, config.options), (("ff", "fff"), 20, {"count": 3})
        )

    def test_the_card_shows_sign_in_or_sign_out_as_the_plugin_tells(self):
        from PySide6.QtWidgets import QPushButton

        session = self.root.parent / "session"

        def sign_in(context):
            session.write_text("x", encoding="utf-8")
            return "Signed in."

        def broken(context):
            raise RuntimeError("bug")

        self.plugin.commands = lambda: (
            PluginCommand("Sign in…", sign_in, shown=lambda context: not session.exists()),
            PluginCommand("Sign out", lambda context: None, shown=lambda context: session.exists()),
            PluginCommand("Help", lambda context: None),  # Without `shown`: always, as before.
            PluginCommand("Broken", lambda context: None, shown=broken),
        )
        dialog = self.plugin_dialog()
        with self.assertLogs("winlauncher.plugins.host", "ERROR"):  # Broken shows anyway.
            card = dialog.plugin_pages.cards[0]

        def shown() -> list[str]:
            return [
                button.text()
                for button in card.findChildren(QPushButton)
                if button.isVisibleTo(card)
            ]

        # The plugin's own buttons come first, then Refresh now and Add copy.
        self.assertEqual(shown(), ["Sign in…", "Help", "Broken", "Refresh now", "Add copy"])
        with (
            patch("winlauncher.ui.plugin_settings.message"),
            self.assertLogs("winlauncher.plugins.host", "ERROR"),
        ):
            card._run(card.commands[0][0])
            self.tasks.finish(TaskCategory.PLUGIN)
        self.assertEqual(shown(), ["Sign out", "Help", "Broken", "Refresh now", "Add copy"])

    def test_refresh_now_waits_while_the_plugin_must_be_set_up(self):
        self.plugin.items = SetupRequired("Sign in first.")
        self.controller.plugins.refresh("fake", self.controller.settings.plugins[0])
        dialog = self.plugin_dialog()
        card = dialog.plugin_pages.cards[0]
        self.assertIn("Sign in first.", card.status.text())
        self.assertFalse(card.refresh_button.isEnabled())

    def test_multiline_options_keep_line_breaks_through_settings_and_plugin_context(self):
        from PySide6.QtWidgets import QPlainTextEdit

        initial = "https://example.org/first;https://example.org/second\nhttps://example.org/third"
        self.plugin.options = (
            *self.plugin.options,
            PluginOption("folders", "Source folders", "", multiline=True),
            PluginOption("name", "Name", "Plain text"),
        )
        config = replace(self.controller.settings.plugins[0], options={"folders": initial})
        settings = replace(self.controller.settings, plugins=(config,))

        dialog = self.plugin_dialog(settings)
        card = dialog.plugin_pages.cards[0]
        box = card.findChild(QPlainTextEdit)
        self.assertIsNotNone(box)
        self.assertEqual(box.toPlainText(), initial)
        self.assertEqual(box.accessibleName(), "Source folders")
        changed = "https://example.org/überblick\n\nhttps://example.org/next;legacy\n"
        box.setPlainText(changed)
        path = SettingsFile(self.root.parent / "multiline-settings.json")
        path.save(dialog.read_settings())
        restored = path.load()
        self.assertEqual(restored.plugins[0].options["folders"], changed)
        context = self.controller.plugins.context("fake", restored.plugins[0])
        self.assertEqual(context.options["folders"], changed)
        box.clear()
        self.assertEqual(dialog.read_settings().plugins[0].options["folders"], "")

    def test_each_plugin_has_a_page_listed_below_plugins_while_it_is_chosen(self):
        from winlauncher.ui.settings_navigation import PLUGINS

        dialog = self.plugin_dialog()
        titles = [
            dialog.navigation.list.item(row).text() for row in range(dialog.navigation.list.count())
        ]
        self.assertNotIn("Plugin settings", titles)  # Its settings are on Plugins.
        parent = titles.index(PLUGINS)
        row = parent + 1
        self.assertEqual(titles[row], self.plugin.label)
        self.assertTrue(dialog.navigation.list.item(row).isHidden())  # Only below Plugins.
        dialog.navigation.list.setCurrentRow(parent)
        self.assertFalse(dialog.navigation.list.item(row).isHidden())
        dialog.navigation.list.setCurrentRow(row)
        card = dialog.plugin_pages.cards[0]
        self.assertTrue(card.isVisibleTo(dialog.navigation.pages.currentWidget()))
        self.assertNotIn(card, dialog.plugin_pages.sections)
        dialog.navigation.list.setCurrentRow(0)
        self.assertTrue(dialog.navigation.list.item(row).isHidden())
        dialog.show_page(self.plugin.label)  # Opened from search, it lists them again.
        self.assertFalse(dialog.navigation.list.item(row).isHidden())
        # A click below them selects its own row, though the plugin rows fold away.
        dialog.show()
        self.addCleanup(dialog.hide)
        ranking = titles.index("Ranking")
        center = dialog.navigation.list.visualItemRect(
            dialog.navigation.list.item(ranking)
        ).center()
        QTest.mouseClick(dialog.navigation.list.viewport(), Qt.MouseButton.LeftButton, pos=center)
        self.assertEqual(
            [item.text() for item in dialog.navigation.list.selectedItems()], ["Ranking"]
        )
        self.assertTrue(dialog.navigation.list.item(row).isHidden())
        self.assertTrue(dialog._plugin_on(self.plugin.id))
        card.enabled.setChecked(False)  # Its entry fades until it is turned on again.
        self.assertFalse(dialog._plugin_on(self.plugin.id))


class PluginCopyPagesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def pages(self, settings: Settings):
        from ui_support import DeferredTasks

        from winlauncher.ui.plugin_settings import PluginPages
        from winlauncher.ui.plugins import PluginScheduler

        found = Discovery()
        found.add(FakePlugin, PluginSource("fake.py"))
        for copy in settings.plugin_copies:
            found.add_copy(copy)
        directory = tempfile.TemporaryDirectory(prefix="winlauncher-copies-")
        self.addCleanup(directory.cleanup)
        scheduler = PluginScheduler(
            PluginHost(found, Path(directory.name)), DeferredTasks(), lambda: settings
        )
        self.addCleanup(scheduler.deleteLater)
        return PluginPages(settings, scheduler, lambda: settings, "", scheduler)

    def test_add_copy_adds_one_that_loads_from_the_next_start(self):
        settings = Settings(roots=())
        pages = self.pages(settings)
        card = pages.cards[0]
        with patch("winlauncher.ui.plugin_settings.message") as told:
            card.copy_button.click()
            card.copy_button.click()
        self.assertIn("Fake 2 is added", told.call_args_list[0].args[2])
        edited = pages.apply_to(settings)
        self.assertEqual(
            edited.plugin_copies,
            (PluginCopy("fake~2", "fake", "Fake 2"), PluginCopy("fake~3", "fake", "Fake 3")),
        )

    def test_a_copy_has_a_card_of_its_own_that_renames_and_removes_it(self):
        copy = PluginCopy("fake~2", "fake", "Fake 2")
        settings = Settings(
            roots=(),
            plugin_copies=(copy,),
            plugins=(PluginConfig("fake~2", keywords=("fk2",), boost=5),),
        )
        pages = self.pages(settings)
        base, card = pages.cards
        self.assertEqual(
            (base.copy_button.text(), card.copy_button.text()), ("Add copy", "Remove copy")
        )
        self.assertEqual(card.heading, "Fake 2")
        self.assertEqual(base.pending_copies.text(), "")  # Loaded already.
        card.name.setText(" Fake Bosch ")
        edited = pages.apply_to(settings)
        self.assertEqual(edited.plugin_copies, (replace(copy, label="Fake Bosch"),))
        self.assertEqual([config.id for config in edited.plugins], ["fake", "fake~2"])
        with patch("winlauncher.ui.plugin_settings.ask", return_value=True):
            card.copy_button.click()
        edited = pages.apply_to(settings)
        self.assertEqual(edited.plugin_copies, ())
        self.assertEqual([config.id for config in edited.plugins], ["fake"])
        # The next copy gets a new number: the removed one runs until the next start.
        with patch("winlauncher.ui.plugin_settings.message"):
            base.copy_button.click()
        self.assertEqual([c.id for c in pages.apply_to(settings).plugin_copies], ["fake~3"])


class BreadcrumbTest(unittest.TestCase):
    """Long plugin locations shorten by whole parts, keeping where and how deep."""

    PARTS = ("Contoso", "Finance", "Controlling", "2026", "Q3", "Reports")

    def shortened(self, width: int) -> str:
        return shortened_breadcrumbs(self.PARTS, lambda text: len(text) <= width)

    def test_middle_parts_go_first_then_only_the_last_part_remains(self):
        full = " › ".join(self.PARTS)
        self.assertEqual(self.shortened(len(full)), full)
        self.assertEqual(
            self.shortened(len(full) - 1), "Contoso › … › Controlling › 2026 › Q3 › Reports"
        )
        self.assertEqual(self.shortened(30), "Contoso › … › Q3 › Reports")
        self.assertEqual(self.shortened(20), "… › Reports")
        self.assertEqual(
            shortened_breadcrumbs(("Site", "Library"), lambda _text: False), "Site › Library"
        )

    def test_breadcrumbs_replace_the_subtitle_of_a_plugin_row(self):
        item = replace(TEAM, subtitle="https://contoso.sharepoint.com/sites/teams/annahme")
        row = result_row(PluginHit("fake", "Fake", item, 1, ""), None, None)
        self.assertEqual(row.location, "Contoso › Teams › Annahme")
        self.assertEqual(row.location_parts, ("Contoso", "Teams", "Annahme"))
        self.assertIn("Contoso › Teams › Annahme", row.accessible_text)
        plain = result_row(
            PluginHit("fake", "Fake", replace(item, breadcrumbs=()), 1, ""), None, None
        )
        self.assertEqual(plain.location, item.subtitle)
        self.assertEqual(plain.location_parts, ())

    def test_a_plugin_row_shows_and_reads_out_its_first_chips(self):
        chips = tuple(Chip(f"Label {number}") for number in range(MAX_CHIPS + 1))
        row = result_row(PluginHit("fake", "Fake", replace(TEAM, chips=chips), 1, ""), None, None)
        self.assertEqual(row.chips, chips[:MAX_CHIPS])
        self.assertIn("Fake, Label 0, Label 1, Label 2\n", row.accessible_text)
        self.assertNotIn(f"Label {MAX_CHIPS}", row.accessible_text)
