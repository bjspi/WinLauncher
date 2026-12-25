"""Test live plugins."""

from __future__ import annotations

import os
import tempfile
import threading
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from plugin_support import FakePlugin, query
from ui_support import LauncherTest

from winlauncher.plugins.api import (
    Plugin,
    PluginError,
    PluginItem,
    PluginRoute,
    SearchRequest,
)
from winlauncher.plugins.config import PluginConfig
from winlauncher.plugins.host import PluginHost
from winlauncher.plugins.registry import Discovery
from winlauncher.plugins.search import (
    PluginQuery,
    plugin_query,
)
from winlauncher.ui.tasks import TaskCategory


class LivePlugin(Plugin):
    """Searches by itself, as a full-text index or a ticket server would; lists nothing."""

    id = "live"
    label = "Live"
    keyword = "lv"
    live_search = True
    search_timeout_ms = 2000
    routes = (PluginRoute("bugs", "Bugs only", ("lvbug",)),)

    def __init__(self):
        self.requests: list[SearchRequest] = []
        self.found: list[PluginItem] | BaseException = [
            PluginItem("d2", "Second best", target="https://example.invalid/2"),
            PluginItem("d1", "Anna's minutes", target="https://example.invalid/1"),
        ]

    def search(self, request, context):
        self.requests.append(request)
        if isinstance(self.found, BaseException):
            raise self.found
        return self.found


class LiveSearchTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="winlauncher-live-")
        self.addCleanup(self.temporary.cleanup)
        self.plugin = LivePlugin()
        self.host = PluginHost(Discovery([FakePlugin(), self.plugin]), Path(self.temporary.name))
        self.configs = (
            PluginConfig("fake", enabled=True, keywords=("fk",)),
            PluginConfig("live", enabled=True, keywords=("lv",), routes={"bugs": ("lvbug",)}),
        )

    def query(self, text: str) -> PluginQuery:
        return plugin_query(text, self.host.keywords(self.configs))

    def test_its_keyword_asks_the_plugin_alone_and_keeps_its_order(self):
        live = self.query("lv  anna minutes ")
        self.assertTrue(live.live)
        self.assertIsNone(live.files)  # Only that source, never files as well.
        self.assertEqual(live.text, "anna minutes")
        self.assertFalse(self.query("fk anna").live)
        found = self.host.live_search(live, self.configs, 5, threading.Event())
        self.assertEqual([hit.item.key for hit in found.hits], ["d2", "d1"])
        self.assertGreater(found.hits[0].score, found.hits[1].score)
        self.assertEqual(self.plugin.requests, [SearchRequest("anna minutes", "", 5)])
        self.host.live_search(self.query("lvbug crash"), self.configs, 5, threading.Event())
        self.assertEqual(self.plugin.requests[-1], SearchRequest("crash", "bugs", 5))

    def test_ordinary_searches_and_refreshes_never_ask_it(self):
        self.host.refresh("fake", self.configs[0])
        state = self.host.refresh("live", self.configs[1])
        self.assertEqual(state.items, ())
        self.assertFalse(self.plugin.lists())
        self.assertTrue(FakePlugin.lists())
        hits = self.host.search(query("anna"), self.configs, 10).hits
        self.assertEqual({hit.plugin_id for hit in hits}, {"fake"})
        self.assertEqual(self.plugin.requests, [])

    def test_a_failing_or_cancelled_search_shows_no_hits(self):
        self.plugin.found = RuntimeError("index locked")
        with (
            self.assertLogs("winlauncher.plugins.host", "ERROR"),
            self.assertRaisesRegex(PluginError, "Live failed to search: index locked"),
        ):
            self.host.live_search(self.query("lv x"), self.configs, 5, threading.Event())
        self.plugin.found = PluginError("Sign in first.")
        with self.assertRaisesRegex(PluginError, "Sign in first."):
            self.host.live_search(self.query("lv x"), self.configs, 5, threading.Event())
        self.plugin.found = [PluginItem("d1", "One")]
        cancelled = threading.Event()
        cancelled.set()
        found = self.host.live_search(self.query("lv x"), self.configs, 5, cancelled)
        self.assertEqual(found.hits, [])


class LiveSearchUiTest(LauncherTest):
    def setUp(self):
        self.plugin = LivePlugin()
        config = PluginConfig("live", enabled=True, keywords=("lv",))
        self.start_launcher(files=("Anna notes.txt",), plugins=(self.plugin,), configs=(config,))
        self.live = TaskCategory.LIVE_SEARCH

    def type(self, text: str) -> None:
        self.window.query.setText(text)
        self.controller.search.run()

    def rows(self) -> list[str]:
        results = self.window.results
        return [results.item(i).data(256).name for i in range(results.count())]

    def test_its_keyword_lists_only_what_the_plugin_found_from_a_worker_of_its_own(self):
        from winlauncher.ui.search_session import LIVE_DEBOUNCE_MS

        self.window.query.setText("lv anna")
        self.assertEqual(self.controller.search.debounce.interval(), LIVE_DEBOUNCE_MS)
        self.assertEqual(self.window.messages.empty.text(), "Searching Live…")
        self.type("lv anna")
        self.assertTrue(self.controller.search.live_timeout.isActive())
        self.tasks.finish(self.live)
        self.assertEqual(self.rows(), ["Live: Second best", "Live: Anna's minutes"])
        self.assertFalse(self.controller.search.live_timeout.isActive())
        self.controller.search.refresh()  # The catalog changed: no reason to ask again.
        self.assertEqual(self.tasks.count(self.live), 1)
        self.type("anna")  # An ordinary search never asks it.
        self.assertEqual(self.tasks.count(self.live), 1)

    def test_a_problem_or_a_timeout_is_shown_instead_of_results(self):
        self.plugin.found = PluginError("Sign in to Live first.")
        self.type("lv anna")
        self.tasks.finish(self.live)
        self.assertIn("Sign in to Live first.", self.window.messages.empty.text())
        self.type("lv bernd")
        self.controller.search.live_timeout.timeout.emit()
        self.assertIn("Live did not answer within 2 s.", self.window.messages.empty.text())
        self.tasks.finish(self.live)  # Too late: it changes nothing.
        self.assertEqual(self.rows(), [])

    def test_its_card_offers_no_refresh_or_every_search_switch(self):
        from winlauncher.ui.settings import SettingsDialog

        dialog = SettingsDialog(
            self.controller.settings,
            website_icons=self.controller.website_icons,
            plugins=self.controller.plugin_refresh,
        )
        self.addCleanup(dialog.deleteLater)
        card = dialog.plugin_pages.cards[0]
        titles = [row.title for row in card.rows]
        self.assertNotIn("In every search", titles)
        self.assertNotIn("Refresh every", titles)
        self.assertFalse(card.refresh_button.isVisibleTo(card))
        self.assertIn("Searches live", card.status.text())
        config = dialog.read_settings().plugins[0]  # The hidden fields keep their values.
        saved = self.controller.settings.plugins[0]
        self.assertEqual(
            (config.in_search, config.refresh_minutes), (saved.in_search, saved.refresh_minutes)
        )
