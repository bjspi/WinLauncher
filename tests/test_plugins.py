"""Search plugins: ranking, merging, refresh and cache, discovery, settings and the UI."""

from __future__ import annotations

import json
import os
import random
import re
import tempfile
import threading
import unittest
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt
from PySide6.QtGui import QIcon
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel

from winlauncher.calculator import Calculation
from winlauncher.catalog.model import CatalogItem, ItemKind
from winlauncher.connectivity import OFFLINE_VARIABLE, InternetState, InternetStatus
from winlauncher.plugins.api import (
    FEATURES,
    MAX_CHIPS,
    Answer,
    Chip,
    ChipTone,
    Choice,
    Plugin,
    PluginAction,
    PluginCommand,
    PluginError,
    PluginItem,
    PluginOption,
    PluginRoute,
    PluginTip,
    SearchRequest,
    SetupRequired,
)
from winlauncher.plugins.budget import SLOW_SEARCHES_IN_A_ROW
from winlauncher.plugins.config import PluginConfig, PluginCopy
from winlauncher.plugins.host import CACHE_FILE, CommandDialogs, ItemMenu, PluginHost
from winlauncher.plugins.registry import Discovery, PluginSource, discover_plugins
from winlauncher.plugins.search import (
    CHECKPOINT_INTERVAL_S,
    CHECKPOINT_PAUSE_S,
    KeywordTarget,
    PluginHit,
    PluginQuery,
    literal_patterns,
    merge_hits,
    plugin_query,
    plugins_answer,
    rank_items,
    searchable_items,
)
from winlauncher.search.query import SortOrder
from winlauncher.search.query_parser import parse_query
from winlauncher.search.ranking import SearchHit
from winlauncher.search.syntax_help import SyntaxTip
from winlauncher.settings import Settings, SettingsFile, settings_from_json
from winlauncher.ui.result_rows import result_row, shortened_breadcrumbs, wrapped_tooltip
from winlauncher.ui.updater import ReleaseUpdater
from winlauncher.websites import WebsiteShortcut

ANNA = PluginItem("u1", "Anna Schmidt", target="tg://resolve?domain=anna", keywords=("annas",))
BERND = PluginItem("u2", "Bernd Weber", target="tg://resolve?domain=bernd")
TEAM = PluginItem(
    "g1",
    "Team Annahme",
    target="tg://privatepost?channel=5",
    breadcrumbs=("Contoso", "Teams", "Annahme"),
    chips=(Chip("Active", ChipTone.SUCCESS), Chip("Group")),
)


class FakePlugin(Plugin):
    id = "fake"
    label = "Fake"
    keyword = "fk"
    options = (PluginOption("count", "Count", 3, bounds=(1, 10)),)

    def __init__(self):
        # A BaseException too, so SystemExit from a plugin can be exercised.
        self.items: list[PluginItem] | BaseException = [ANNA, BERND, TEAM]
        self.opened: list[PluginItem] = []
        self.contexts = []

    def refresh(self, context):
        self.contexts.append(context)
        if isinstance(self.items, BaseException):
            raise self.items
        return self.items

    def open(self, item, context):
        self.opened.append(item)


def query(text: str):
    return parse_query(text)


class PluginFeaturesTest(unittest.TestCase):
    def test_every_feature_is_documented_for_plugin_authors(self):
        guide = Path(__file__).parents[1].joinpath("docs", "plugins.md").read_text(encoding="utf-8")
        documented = set(re.findall(r"^\| `([a-z_]+)` \| [0-9.]+ \|", guide, re.MULTILINE))
        self.assertEqual(documented, set(FEATURES))
        self.assertIn("action_icons", FEATURES)


class PluginRankingTest(unittest.TestCase):
    def test_names_rank_like_file_names_and_keywords_a_little_lower(self):
        hits = rank_items(
            "fake", "Fake", searchable_items([ANNA, BERND, TEAM]), query("anna"), limit=10
        )
        self.assertEqual([hit.item for hit in hits], [ANNA, TEAM])
        self.assertEqual(hits[0].reason, "Name prefix")
        keyword = rank_items("fake", "Fake", searchable_items([ANNA]), query("annas"), limit=10)[0]
        self.assertEqual(keyword.reason, "Keyword matches")
        self.assertEqual(hits[0].title, "Fake: Anna Schmidt")
        self.assertEqual(
            rank_items("fake", "Fake", searchable_items([ANNA]), query("anna -schmidt"), limit=5),
            [],
        )
        # Without a term the plugin's list is shown, still without the excluded items.
        listed = rank_items(
            "fake", "Fake", searchable_items([ANNA, BERND]), query("-schmidt"), limit=5
        )
        self.assertEqual([hit.item for hit in listed], [BERND])

    def test_earlier_items_win_ties_and_no_terms_keep_the_plugins_order(self):
        first = PluginItem("a", "Max Mustermann")
        second = PluginItem("b", "Max Mustermann ")
        hits = rank_items("fake", "Fake", searchable_items([second, first]), query("max"), limit=10)
        self.assertEqual(hits[0].item, second)
        listed = rank_items(
            "fake", "Fake", searchable_items([BERND, ANNA, TEAM]), query(""), limit=2
        )
        self.assertEqual([hit.item for hit in listed], [BERND, ANNA])
        plain = rank_items("fake", "Fake", searchable_items([ANNA]), query("anna"), limit=1)[0]
        boosted = rank_items(
            "fake", "Fake", searchable_items([ANNA]), query("anna"), boost=30, limit=1
        )[0]
        self.assertEqual(boosted.score - plain.score, 30)

    def test_only_plain_word_searches_include_plugins(self):
        self.assertTrue(plugins_answer(query("anna")))
        self.assertTrue(plugins_answer(query('"anna s" -bernd')))
        for text in ("", "anna type:folder", "anna ext:pdf", "anna in:C:\\Temp", "path:x anna"):
            self.assertFalse(plugins_answer(query(text)), text)

    def test_keywords_select_one_plugin_without_taking_the_word_away(self):
        keywords = {"fk": KeywordTarget("fake")}
        found = plugin_query("FK anna", keywords)
        self.assertEqual(found, PluginQuery("fake", query("anna"), query("FK anna")))
        self.assertEqual(plugin_query("fk", keywords).files, query("fk"))
        self.assertEqual(plugin_query("fk", keywords).search.terms, ())
        self.assertIsNone(plugin_query("fkx anna", keywords))
        self.assertIsNone(plugin_query("", keywords))
        self.assertEqual(plugin_query('fk "anna', keywords).search.terms, ('"anna',))

    def test_the_prefix_asks_for_that_plugin_alone(self):
        keywords = {"fk": KeywordTarget("fake")}
        found = plugin_query("@fk anna", keywords)
        self.assertEqual(found, PluginQuery("fake", query("anna")))
        self.assertIsNone(found.files)  # No catalog search beside it.
        self.assertEqual(plugin_query("@fk", keywords).search.terms, ())
        self.assertIsNone(plugin_query("@nope anna", keywords))  # Searched as typed.
        self.assertIsNone(plugin_query("@", keywords))

    def test_plugin_hits_join_file_hits_by_score(self):
        item = CatalogItem(Path("C:/a.txt"), ItemKind.FILE, 0, 0)
        files = [SearchHit(item, 150, "x"), SearchHit(item, 60, "y")]
        plugins = [
            PluginHit("fake", "Fake", ANNA, 100, "z"),
            PluginHit("fake", "Fake", BERND, 10, ""),
        ]
        merged = merge_hits(files, plugins, 3)
        self.assertEqual([hit.score for hit in merged], [150, 100, 60])


def at(text: str) -> float:
    return datetime.fromisoformat(text).timestamp()


class PluginDatesTest(unittest.TestCase):
    """Items that tell when they changed answer date filters and sort among files."""

    OLD = replace(ANNA, key="old", name="Anna 2025", modified=at("2025-03-01T10:00"))
    NEW = replace(ANNA, key="new", name="Anna 2026", modified=at("2026-07-15T10:00"))
    UNDATED = replace(ANNA, key="undated", name="Anna undated")

    def ranked(self, text: str, limit: int = 10) -> list[str]:
        items = searchable_items([self.UNDATED, self.OLD, self.NEW])
        return [hit.item.key for hit in rank_items("fake", "Fake", items, query(text), limit=limit)]

    def test_an_item_tells_when_it_changed_as_a_timestamp_or_a_datetime(self):
        changed = datetime(2026, 7, 15, 10, 0)
        self.assertEqual(PluginItem("a", "A", modified=changed).modified, changed.timestamp())
        self.assertEqual(PluginItem("a", "A", modified=5).modified, 5.0)
        self.assertIsNone(PluginItem("a", "A").modified)
        for wrong in (True, "2026-07-15", float("nan"), float("inf")):
            with self.subTest(wrong=wrong), self.assertRaises(ValueError):
                PluginItem("a", "A", modified=wrong)

    def test_date_filters_keep_the_items_of_their_period(self):
        self.assertEqual(self.ranked("anna after:2026-01-01"), ["new"])
        self.assertEqual(self.ranked("anna before:2026-01-01"), ["old"])
        self.assertEqual(self.ranked("anna date:2026-07-15"), ["new"])
        self.assertEqual(self.ranked("anna date:2024"), [])
        # Without words, the period alone lists them in the plugin's order.
        self.assertEqual(self.ranked("date:2025..2026"), ["old", "new"])
        self.assertEqual(len(self.ranked("anna")), 3)  # No filter: undated items too.

    def test_dates_and_sort_orders_let_plugins_answer_but_other_filters_do_not(self):
        for text in ("anna date:week", "date:week", "after:2026-01", "anna sort:modified"):
            self.assertTrue(plugins_answer(query(text)), text)
        for text in ("sort:modified", "date:week ext:pdf", "anna size:>1kb", "date:week type:file"):
            self.assertFalse(plugins_answer(query(text)), text)

    def test_sorting_by_date_or_name_picks_and_orders_the_items(self):
        self.assertEqual(self.ranked("anna sort:modified"), ["new", "old", "undated"])
        self.assertEqual(self.ranked("anna sort:modified", limit=1), ["new"])
        self.assertEqual(self.ranked("sort:modified date:2025..2026"), ["new", "old"])
        self.assertEqual(self.ranked("anna sort:name"), ["old", "new", "undated"])

    def test_plugin_hits_join_file_hits_by_date_or_name_when_sorted_so(self):
        def file(name: str, modified: str) -> SearchHit:
            item = CatalogItem(Path(f"C:/{name}"), ItemKind.FILE, 0, at(modified))
            return SearchHit(item, 1, "")

        files = [file("b.txt", "2026-08-01T00:00"), file("d.txt", "2026-01-01T00:00")]
        plugins = [
            PluginHit("fake", "Fake", self.NEW, 99, ""),
            PluginHit("fake", "Fake", self.UNDATED, 99, ""),
        ]
        newest = merge_hits(files, plugins, 10, SortOrder.MODIFIED)
        self.assertEqual(
            [hit.item.name for hit in newest], ["b.txt", "Anna 2026", "d.txt", "Anna undated"]
        )
        named = merge_hits(files, plugins, 10, SortOrder.NAME)
        self.assertEqual(
            [hit.item.name for hit in named], ["Anna 2026", "Anna undated", "b.txt", "d.txt"]
        )

    def test_a_dated_row_shows_when_it_changed_while_a_date_filter_is_typed(self):
        hit = PluginHit("fake", "Fake", self.NEW, 1, "")
        row = result_row(hit, query("anna date:2026"), None)
        self.assertEqual(row.metadata, "Modified 2026-07-15 10:00")
        self.assertIn("Modified 2026-07-15 10:00", row.accessible_text)
        self.assertEqual(result_row(hit, query("anna"), None).metadata, "")
        undated = PluginHit("fake", "Fake", self.UNDATED, 1, "")
        self.assertEqual(result_row(undated, query("anna date:2026"), None).metadata, "")

    def test_the_date_survives_the_item_cache(self):
        with tempfile.TemporaryDirectory(prefix="winlauncher-plugins-") as folder:
            plugin = FakePlugin()
            plugin.items = [self.NEW, self.UNDATED]
            PluginHost(Discovery([plugin]), Path(folder)).refresh("fake", PluginConfig("fake"))
            restarted = PluginHost(Discovery([FakePlugin()]), Path(folder))
            self.assertTrue(restarted.load_cached())
            self.assertEqual(restarted.state("fake").items, (self.NEW, self.UNDATED))
            self.assertEqual(restarted.state("fake").items[0].modified, self.NEW.modified)


class CandidatePrePassTest(unittest.TestCase):
    """The cheap test before matching must only skip items that could not score.

    It mirrors the catalog's candidate SQL, so the same risk applies: a test that is
    not a superset of the matcher would silently drop hits.
    """

    CORPUS = (
        "Anna Schmidt",
        "anna.schmidt@example.com",
        "ABC-1234 Login fails on Windows",
        "Löschen bricht ab",
        "MyFileName",
        "team_annahme",
        "Visual Studio Code",
        "straße 12",
        "ÄÖÜ Test",
        "a-b-c",
        "12345",
        "Bernd",
        "a\nb\nc",
        "StraßeCode",
    )

    def items(self) -> list[PluginItem]:
        return [
            PluginItem(f"k{index}", name, keywords=("alias", name.split()[0]))
            for index, name in enumerate(self.CORPUS)
        ]

    def ranked(self, items, text: str, *, skip_pre_pass: bool = False):
        """Rank `text`; without the pre-pass every item reaches the matcher."""
        prepared = searchable_items(items)
        if not skip_pre_pass:
            return rank_items("p", "P", prepared, query(text), limit=50)
        with patch(
            "winlauncher.plugins.search._candidates", side_effect=lambda items, q, f, c: items
        ):
            return rank_items("p", "P", prepared, query(text), limit=50)

    def test_the_pre_pass_never_changes_a_result(self):
        items = self.items()
        words = [word for name in self.CORPUS for word in re.split(r"\W+", name.lower()) if word]
        random.seed(11)
        queries = [
            "anna",
            "ansch",
            "vsc",
            "löschen",
            "loschen",
            "abc-1234",
            "1234",
            "anna -bernd",
            '"anna schmidt"',
            "my name",
            "a",
            "straße",
            "ä",
            "*code",
            "ann*",
            "abc",
            "sscd",
            "*code alias",
        ]
        queries += ["".join(random.sample(word, len(word))) for word in words[:20]]
        queries += [random.choice(words)[:2] + random.choice("xyz") for _ in range(20)]
        for text in queries:
            for suffix in ("", " match:keyword"):
                with self.subTest(text=text + suffix):
                    fast = self.ranked(items, text + suffix)
                    every = self.ranked(items, text + suffix, skip_pre_pass=True)
                    self.assertEqual(
                        [(h.item.key, round(h.score, 6), h.reason) for h in fast],
                        [(h.item.key, round(h.score, 6), h.reason) for h in every],
                    )

    def test_filtering_stops_when_cancelled_even_without_candidates(self):
        prepared = searchable_items([ANNA, BERND, TEAM])
        cancel = threading.Event()
        checked = []

        def reject_and_cancel(text: str) -> bool:
            checked.append(text)
            cancel.set()
            return False

        with patch("winlauncher.plugins.search._candidate_test", return_value=reject_and_cancel):
            with patch("winlauncher.plugins.search._text_relevance") as match:
                self.assertEqual(
                    rank_items("p", "P", prepared, query("zz"), limit=10, cancel=cancel), []
                )
                match.assert_not_called()
                self.assertEqual(len(checked), 1)

    def test_cancellation_discards_hits_already_ranked(self):
        prepared = searchable_items([ANNA, TEAM])
        cancel = threading.Event()

        def match_and_cancel(*args: object) -> tuple[float, str]:
            cancel.set()
            return 100, "Match"

        with patch(
            "winlauncher.plugins.search._text_relevance", side_effect=match_and_cancel
        ) as match:
            self.assertEqual(
                rank_items("p", "P", prepared, query("anna"), limit=10, cancel=cancel), []
            )
            self.assertEqual(match.call_count, 1)

    def test_filtering_and_matching_share_timed_checkpoints(self):
        prepared = searchable_items([ANNA, BERND])
        # Matching the first item spends the budget; the next candidate yields,
        # including when every item is rejected by the filter.
        for text in ("anna", "zz"):
            with self.subTest(text=text):
                with (
                    patch(
                        "winlauncher.plugins.search.time.perf_counter",
                        side_effect=[0, 0, CHECKPOINT_INTERVAL_S, CHECKPOINT_INTERVAL_S],
                    ),
                    patch("winlauncher.plugins.search.time.sleep") as sleep,
                ):
                    rank_items("p", "P", prepared, query(text), limit=10)
                    sleep.assert_called_once_with(CHECKPOINT_PAUSE_S)

    def test_a_plugin_declares_which_terms_name_its_items(self):
        """`TKT` has no digit, so only the plugin knows it is a ticket prefix."""
        tickets = [
            PluginItem("1", "TKT-1234 Sensor calibration drifts"),
            PluginItem("2", "Test Kit Tracker for the gateway"),
        ]
        prepared = searchable_items(tickets)
        loosely = rank_items("p", "P", prepared, query("tkt"), limit=10)
        self.assertEqual([hit.item.key for hit in loosely], ["1", "2"])  # Also the initials.
        literally = rank_items(
            "p", "P", prepared, query("tkt"), limit=10, literal=literal_patterns((r"TKT-?\w*",))
        )
        self.assertEqual([hit.item.key for hit in literally], ["1"])
        # Only terms the pattern describes entirely; the others stay loose.
        both = rank_items(
            "p",
            "P",
            prepared,
            query("tkt gatewy"),
            limit=10,
            literal=literal_patterns((r"TKT-?\w*",)),
        )
        self.assertEqual([hit.item.key for hit in both], [])
        self.assertEqual(
            [
                hit.item.key
                for hit in rank_items(
                    "p",
                    "P",
                    prepared,
                    query("tkt calibratio"),
                    limit=10,
                    literal=literal_patterns((r"TKT-?\w*",)),
                )
            ],
            ["1"],
        )

    def test_numbers_are_matched_in_one_piece_while_words_stay_loose(self):
        tickets = [
            PluginItem("1", "ABC-12345 Login fails on Windows"),
            PluginItem("2", "ABC-52314 uC on halt when exported"),
            PluginItem("3", "ABC-777 Timeout in the gateway"),
        ]
        # The same digits in another order are a different ticket, not a fuzzy match.
        self.assertEqual([h.item.key for h in self.ranked(tickets, "12345")], ["1"])
        self.assertEqual([h.item.key for h in self.ranked(tickets, "52314")], ["2"])
        self.assertEqual(self.ranked(tickets, "1234567"), [])
        # Words in the very same query still match loosely, typos included.
        self.assertEqual([h.item.key for h in self.ranked(tickets, "uC halted")], ["2"])
        self.assertEqual([h.item.key for h in self.ranked(tickets, "gatewy")], ["3"])
        self.assertEqual([h.item.key for h in self.ranked(tickets, "12345 login")], ["1"])


class PluginHostTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="winlauncher-plugins-")
        self.addCleanup(self.temporary.cleanup)
        self.data = Path(self.temporary.name)
        self.plugin = FakePlugin()
        self.host = PluginHost(Discovery([self.plugin]), self.data)
        self.config = PluginConfig("fake", enabled=True, keywords=("fk",), options={"count": 99})

    def test_refresh_keeps_items_in_a_cache_that_the_next_start_reads(self):
        state = self.host.refresh("fake", self.config)
        self.assertEqual(state.items, (ANNA, BERND, TEAM))
        context = self.plugin.contexts[0]
        self.assertEqual(context.options, {"count": 3})  # Out of bounds: the default.
        self.assertEqual(context.data_dir, self.data / "plugin-data" / "fake")
        restarted = PluginHost(Discovery([FakePlugin()]), self.data)
        self.assertTrue(restarted.load_cached())
        self.assertEqual(restarted.state("fake").items, (ANNA, BERND, TEAM))
        hits = restarted.search(query("bernd"), (self.config,), 10).hits
        self.assertEqual([hit.item for hit in hits], [BERND])
        # Cached items wait for a worker to prepare their fuzzy forms; until then
        # searching computes them itself, with the same hits either way.
        fuzzy = restarted.search(query("brnd"), (self.config,), 10).hits
        restarted.prepare_cached()
        self.assertEqual(restarted.search(query("brnd"), (self.config,), 10).hits, fuzzy)
        self.assertEqual([hit.item for hit in fuzzy], [BERND])
        self.assertFalse(PluginHost(Discovery([FakePlugin()]), self.data / "none").load_cached())

    def test_items_cached_by_another_plugin_version_are_shown_but_outdated(self):
        def started(version: str) -> PluginHost:
            found = Discovery([FakePlugin()], sources={"fake": PluginSource("fake", None, version)})
            host = PluginHost(found, self.data)
            host.load_cached()
            return host

        started("1.5.0").refresh("fake", self.config)
        self.assertFalse(started("1.5.0").state("fake").outdated)
        updated = started("1.6.0")
        self.assertEqual(updated.state("fake").items, (ANNA, BERND, TEAM))
        self.assertTrue(updated.state("fake").outdated)
        self.assertFalse(updated.refresh("fake", self.config).outdated)
        self.assertFalse(started("1.6.0").state("fake").outdated)

    def test_failures_keep_the_last_items_but_setup_problems_drop_them(self):
        self.host.refresh("fake", self.config)
        self.plugin.items = PluginError("Offline")
        state = self.host.refresh("fake", self.config)
        self.assertEqual((len(state.items), state.error), (3, "Offline"))
        self.plugin.items = RuntimeError("bug")
        with self.assertLogs("winlauncher.plugins.host", "ERROR"):
            self.assertEqual(self.host.refresh("fake", self.config).error, "RuntimeError: bug")
        self.plugin.items = SetupRequired("Sign in first.")
        state = self.host.refresh("fake", self.config)
        self.assertEqual((state.items, state.needs_setup), ((), True))
        self.assertFalse((self.data / "plugin-data" / "fake" / CACHE_FILE).exists())

    def test_context_reads_live_internet_status_and_offline_pause_preserves_items(self):
        state = self.host.refresh("fake", self.config)
        context = self.plugin.contexts[-1]
        self.assertEqual(context.internet().status, InternetStatus.UNKNOWN)
        self.host.internet = InternetState(False, False, 42)
        self.assertEqual(context.internet().status, InternetStatus.OFFLINE)
        self.plugin.items = PluginError("Must not run while paused")
        self.assertEqual(self.host.refresh("fake", self.config, pause_when_offline=True), state)
        self.assertEqual(len(self.plugin.contexts), 1)
        self.assertEqual(len(self.host.state("fake").items), 3)
        # Explicit refreshes still run, so local/VPN plugins remain usable.
        self.assertEqual(self.host.refresh("fake", self.config).error, str(self.plugin.items))

    def test_disabled_plugins_and_file_queries_stay_silent(self):
        self.host.refresh("fake", self.config)
        off = PluginConfig("fake", enabled=False, keywords=("fk",))
        self.assertEqual(self.host.search(query("anna"), (off,), 10).hits, [])
        self.assertEqual(self.host.search(PluginQuery("fake", query("")), (off,), 10).hits, [])
        self.assertEqual(self.host.search(query("anna type:file"), (self.config,), 10).hits, [])
        hidden = PluginConfig("fake", enabled=True, in_search=False)
        self.assertEqual(self.host.search(query("anna"), (hidden,), 10).hits, [])
        listed = self.host.search(PluginQuery("fake", query("")), (hidden,), 10)
        self.assertEqual(len(listed.hits), 3)

    def test_a_plugin_too_slow_for_ordinary_searches_keeps_its_keyword(self):
        self.host.refresh("fake", self.config)
        clock = iter(float(tick) for tick in range(0, 1000, 1))  # Every reading 1 s later.
        with patch("winlauncher.plugins.host.time.perf_counter", lambda: next(clock)):
            for _ in range(SLOW_SEARCHES_IN_A_ROW - 1):
                found = self.host.search(query("anna"), (self.config,), 10, time_limit_ms=30)
                self.assertEqual(found.left_out, ())
            with self.assertLogs("winlauncher.plugins.budget", "WARNING"):
                self.host.search(query("anna"), (self.config,), 10, time_limit_ms=30)
            found = self.host.search(query("anna"), (self.config,), 10, time_limit_ms=30)
            self.assertEqual((found.hits, found.left_out), ([], ("fake",)))
            self.assertEqual(found.summary(), "fake=left-out")
            by_keyword = self.host.search(
                PluginQuery("fake", query("anna")), (self.config,), 10, time_limit_ms=30
            )
            self.assertEqual(len(by_keyword.hits), 2)
            no_limit = self.host.search(query("anna"), (self.config,), 10, time_limit_ms=0)
            self.assertEqual(len(no_limit.hits), 2)
        self.assertTrue(self.host.search_record("fake").left_out)
        self.plugin.items = [ANNA]  # New items: it is measured afresh.
        self.host.refresh("fake", self.config)
        self.assertFalse(self.host.search_record("fake").left_out)
        found = self.host.search(query("anna"), (self.config,), 10, time_limit_ms=30)
        self.assertEqual([hit.item for hit in found.hits], [ANNA])
        self.assertRegex(found.summary(), r"^fake=[\d.]+ms/1items/1hits$")

    def test_a_search_typed_over_stops_and_keeps_no_hits(self):
        self.host.refresh("fake", self.config)
        cancel = threading.Event()
        cancel.set()
        found = self.host.search(query("anna"), (self.config,), 10, cancel=cancel)
        self.assertEqual((found.hits, found.timings), ([], ()))

    def test_a_refresh_logs_the_plugins_time_apart_from_winlaunchers(self):
        with self.assertLogs("winlauncher.plugins.host", "INFO") as logs:
            self.host.refresh("fake", self.config)
        self.assertRegex(
            logs.output[-1],
            r"Plugin fake refreshed: items=3 plugin_ms=\d+ validate_ms=\d+ cache_ms=\d+ "
            r"prepare_ms=\d+ total_ms=\d+",
        )
        self.assertEqual(self.host.keywords((self.config,)), {"fk": KeywordTarget("fake")})
        # A loaded plugin was installed or activated on purpose, so it starts out on.
        self.assertEqual(self.host.keywords(()), {"fk": KeywordTarget("fake")})

    def test_a_busy_plugin_is_not_refreshed_twice_and_duplicates_are_dropped(self):
        self.plugin.items = [ANNA, ANNA, BERND]
        self.assertEqual(len(self.host.refresh("fake", self.config).items), 2)
        entry = self.host._entries["fake"]
        with entry.lock:
            self.plugin.items = []
            self.assertEqual(len(self.host.refresh("fake", self.config).items), 2)
        self.plugin.items = ["not an item"]
        self.assertIn("not PluginItem", self.host.refresh("fake", self.config).error)

    def test_cancelled_refresh_keeps_the_items(self):
        self.host.refresh("fake", self.config)
        cancel = threading.Event()
        cancel.set()
        self.plugin.items = []
        self.assertEqual(len(self.host.refresh("fake", self.config, cancel).items), 3)


class PluginDiscoveryTest(unittest.TestCase):
    def test_plugin_files_load_and_broken_ones_are_reported(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            (folder / "notes.py").write_text(
                "from winlauncher.plugins.api import Plugin, PluginItem\n"
                "class Notes(Plugin):\n"
                "    id = 'notes'\n"
                "    label = 'Note'\n"
                "    def refresh(self, context):\n"
                "        return [PluginItem('1', 'Shopping')]\n",
                encoding="utf-8",
            )
            (folder / "broken.py").write_text("raise ValueError('oops')\n", encoding="utf-8")
            (folder / "empty.py").write_text("X = 1\n", encoding="utf-8")
            # Sorts after notes.py, so it is the one that finds the id taken.
            (folder / "takeover.py").write_text(
                "from winlauncher.plugins.api import Plugin\n"
                "class Again(Plugin):\n    id = 'notes'\n"
                "class Bad(Plugin):\n    id = 'Bad Id'\n",
                encoding="utf-8",
            )
            with (
                patch("winlauncher.plugins.registry.entry_points", return_value=()),
                self.assertLogs("winlauncher.plugins.registry", "ERROR"),
            ):
                found = discover_plugins([folder])
        self.assertEqual([plugin.id for plugin in found.plugins], ["notes"])
        self.assertEqual(found.sources["notes"].path, folder / "notes.py")
        problems = " ".join(found.problems)
        for text in (
            "broken.py: ValueError: oops",
            "empty.py: defines no Plugin subclass",
            "takeover.py Again: the id notes is already used by notes.py",
            "takeover.py Bad: the id must use",
        ):
            self.assertIn(text, problems)
        with (
            patch("winlauncher.plugins.registry.entry_points", return_value=()),
            self.assertLogs("winlauncher.plugins.registry", "ERROR"),
        ):
            missing = discover_plugins(built_in=("nowhere:Nothing",))
        self.assertEqual((missing.plugins, len(missing.problems)), ([], 1))

    def test_plugin_folders_of_several_paths_load_in_order_with_their_version(self):
        with tempfile.TemporaryDirectory() as directory:
            repository, private = Path(directory) / "repo", Path(directory) / "private"
            write_plugin_folder(repository / "chats", "chats", version="2.1.0")
            write_plugin_folder(repository / "records", "records")
            (repository / ".git").mkdir()  # Not a plugin folder; no problem to report.
            write_plugin_folder(repository / "_template", "template")  # Never loaded.
            (repository / "half" / "plugin.toml").parent.mkdir()
            (repository / "half" / "plugin.toml").write_text('version = "1"', encoding="utf-8")
            write_plugin_folder(private / "chats", "chats")  # The repository already has it.
            write_plugin_folder(private / "mine", "mine", version=["1.0"])
            with patch("winlauncher.plugins.registry.entry_points", return_value=()):
                found = discover_plugins([repository, private, Path(directory) / "gone"])
            self.assertEqual([plugin.id for plugin in found.plugins], ["chats", "records", "mine"])
            chats = found.sources["chats"]
            self.assertEqual((chats.version, chats.folder), ("2.1.0", repository / "chats"))
            self.assertEqual(found.sources["records"].version, "")  # No manifest.
            problems = " ".join(found.problems)
            self.assertIn("the id chats is already used by chats", problems)
            self.assertIn("half: has no plugin.py", problems)
            self.assertIn("mine: the version must be text", problems)
            self.assertNotIn(".git", problems)
            self.assertNotIn("template", problems)


class PluginLoaderRobustnessTest(unittest.TestCase):
    """A plugin author who breaks the contract must never break WinLauncher.

    Everything a plugin declares is painted into result rows and the settings page,
    where an exception would take the window down, so the loader checks it once.
    """

    @staticmethod
    def declared(**attributes) -> type[Plugin]:
        return type("Declared", (Plugin,), {"id": "p", "label": "P", **attributes})

    def test_unusable_declarations_are_rejected_with_a_message_for_their_author(self):
        option = PluginOption("a", "A", 5, bounds=(10, 20))
        for attributes, expected in (
            ({"refresh": None}, "not implement refresh"),
            ({"label": "  "}, "needs a label"),
            ({"description": 7}, "description must be text"),
            ({"icon": Path("x.svg")}, "icon must be text"),
            ({"keyword": "two words"}, "keyword may contain"),
            ({"keywords": "jira"}, "keywords must be a tuple"),
            ({"keywords": ("two words",)}, "keywords must be a tuple"),
            ({"keyword": "a", "keywords": ("b",)}, "not both"),
            ({"routes": [PluginRoute("bugs", "Bugs")]}, "tuple of PluginRoute"),
            ({"routes": (PluginRoute("Bugs", "Bugs"),)}, "route id must use"),
            ({"routes": (PluginRoute("bugs", "Bugs"), PluginRoute("bugs", "B"))}, "declared twice"),
            ({"routes": (PluginRoute("bugs", " "),)}, "route bugs needs a label"),
            ({"routes": (PluginRoute("bugs", "Bugs", ("a b",)),)}, "keywords of route bugs"),
            ({"round_icons": 1}, "True or False"),
            ({"refresh_minutes": 0}, "whole number from 1 to 1440"),
            ({"refresh_minutes": True}, "whole number from 1 to 1440"),
            ({"options": [option]}, "tuple of PluginOption"),
            ({"options": (option,)}, "bounds that its default misses"),
            ({"options": (PluginOption("a", "A", 1.5),)}, "whole number or text default"),
            ({"options": (PluginOption("a", "A", "", multiline=1),)}, "True or False"),
            ({"options": (PluginOption("a", "A", 1, multiline=True),)}, "text default"),
            ({"options": (PluginOption("a", "A", False, multiline=True),)}, "text default"),
            ({"options": (PluginOption("a", "A", 1), PluginOption("a", "B", 2))}, "twice"),
            ({"literal_terms": [r"TKT-\w*"]}, "tuple of regular expressions"),
            ({"literal_terms": (r"TKT-[",)}, "unterminated character set"),
        ):
            declaration = dict(attributes)
            if declaration.get("refresh") is None and "refresh" in declaration:
                declaration.pop("refresh")  # Leaves Plugin.refresh unimplemented.
            else:
                declaration["refresh"] = lambda self, context: []
            with self.subTest(expected=expected):
                found = Discovery()
                found.add(self.declared(**declaration), PluginSource("mine.py"))
                self.assertEqual(found.plugins, [])
                self.assertIn(expected, " ".join(found.problems))

    def test_a_second_copy_is_skipped_and_remembered_for_its_card(self):
        first = PluginSource("private", Path("C:/mine/fake/plugin.py"), "1.0.0")
        second = PluginSource("clone", Path("D:/clone/fake/plugin.py"), "1.1.0")
        found = Discovery()
        found.add(FakePlugin, first)
        found.add(FakePlugin, second)
        self.assertEqual([plugin.id for plugin in found.plugins], ["fake"])
        self.assertEqual(found.shadowed, {"fake": [second]})
        self.assertIn("already used by private", found.problems[0])
        with tempfile.TemporaryDirectory() as directory:
            host = PluginHost(found, Path(directory))
            self.assertEqual((host.source("fake"), host.shadowed("fake")), (first, (second,)))
            self.assertEqual(host.shadowed("other"), ())

    def test_a_copy_loads_as_a_plugin_of_its_own(self):
        source = PluginSource("fake", Path("C:/mine/fake/plugin.py"), "1.0.0")

        class Routed(FakePlugin):
            routes = (PluginRoute("bugs", "Bugs", ("bug",)),)

        found = Discovery()
        found.add(Routed, source)
        found.add_copy(PluginCopy("fake~2", "fake", "Fake Bosch"))
        found.add_copy(PluginCopy("gone~2", "gone", "Gone 2"))
        base, copy = found.plugins
        self.assertEqual((copy.id, copy.label), ("fake~2", "Fake Bosch"))
        self.assertIsInstance(copy, Routed)
        # Its keywords carry its number, so it claims none of the original's words.
        self.assertEqual(copy.suggested_keywords(), ("fk2",))
        self.assertEqual(copy.routes[0].keywords, ("bug2",))
        self.assertEqual(
            (base.id, base.label, base.suggested_keywords()), ("fake", "Fake", ("fk",))
        )
        self.assertEqual(found.sources["fake~2"], source)
        self.assertEqual(list(found.copies), ["fake~2"])
        self.assertEqual(found.problems, ["Gone 2: a copy of gone, which is not loaded."])
        with tempfile.TemporaryDirectory() as directory:
            host = PluginHost(found, Path(directory))
            self.assertEqual(host.copy("fake~2").label, "Fake Bosch")
            self.assertIsNone(host.copy("fake"))
            host.refresh("fake~2", host.config("fake~2", ()))
            self.assertEqual(copy.contexts[0].data_dir.name, "fake~2")
            self.assertEqual(host.state("fake").items, ())  # The original lists on its own.

    def test_the_data_of_removed_copies_is_deleted(self):
        found = Discovery()
        found.add(FakePlugin, PluginSource("fake.py"))
        with tempfile.TemporaryDirectory() as directory:
            host = PluginHost(found, Path(directory))
            host.forget_removed_copies(())  # No plugin data yet.
            for name in ("fake", "fake~2", "fake~3"):
                (host.data_dir / name).mkdir(parents=True)
            with self.assertLogs("winlauncher.plugins.host", "INFO"):
                host.forget_removed_copies((PluginCopy("fake~3", "fake", "Fake 3"),))
            self.assertEqual(
                sorted(folder.name for folder in host.data_dir.iterdir()), ["fake", "fake~3"]
            )

    def test_a_correct_declaration_is_accepted(self):
        found = Discovery()
        found.add(
            self.declared(refresh=lambda self, context: [], keyword="k-1", refresh_minutes=1440),
            PluginSource("mine.py"),
        )
        self.assertEqual((found.problems, [p.id for p in found.plugins]), ([], ["p"]))

    def test_items_the_launcher_could_not_show_are_refused(self):
        for fields, expected in (
            ({"key": ""}, "need a key"),
            ({"name": " "}, "need a name"),
            ({"target": 5}, "target must be text"),
            ({"subtitle": None}, "subtitle must be text"),
            ({"icon": Path("a.jpg")}, "icon must be text"),
            ({"keywords": (1,)}, "keywords must be text"),
            ({"breadcrumbs": ("Site", " ")}, "breadcrumbs must be non-empty text"),
            ({"breadcrumbs": ("Site", 3)}, "breadcrumbs must be non-empty text"),
            ({"chips": ("Done",)}, "chips must be Chip values"),
            ({"data": [("a", 1)]}, "data must map names"),
        ):
            with self.subTest(expected=expected), self.assertRaises(ValueError) as caught:
                PluginItem(**{"key": "1", "name": "Anna", **fields})
            self.assertIn(expected, str(caught.exception))

    def test_chips_choices_tips_and_answers_refuse_what_could_not_be_shown(self):
        self.assertIs(Chip("Done", "success").tone, ChipTone.SUCCESS)
        for make, expected in (
            (lambda: Chip(" ", ChipTone.NEUTRAL), "needs text"),
            (lambda: Chip("Done", "green"), "tone must be one of"),
            (lambda: Choice("", "A"), "needs a key"),
            (lambda: Choice("a", " "), "needs a label"),
            (lambda: Choice("a", "A", None), "detail must be text"),
            (lambda: PluginTip(" ", "Units"), "needs an example"),
            (lambda: PluginTip("5 km", "Units", None), "must be text"),
            (lambda: Answer(" "), "needs a result"),
            (lambda: Answer("1", None), "detail must be text"),
        ):
            with self.subTest(expected=expected), self.assertRaises(ValueError) as caught:
                make()
            self.assertIn(expected, str(caught.exception))

    def test_unusable_settings_buttons_are_ignored(self):
        class Buttons(FakePlugin):
            def commands(self):
                return (PluginCommand("Sign in", lambda context: None), ("Sign out", None), None)

        with tempfile.TemporaryDirectory() as directory:
            host = PluginHost(Discovery([Buttons()]), Path(directory))
            with self.assertLogs("winlauncher.plugins.host", "WARNING"):
                commands = host.commands("fake")
        self.assertEqual([command.label for command in commands], ["Sign in"])

    def test_commands_show_checklists_and_refreshes_cannot(self):
        shown = []

        def choose(title, text, choices):
            shown.append((title, [choice.key for choice in choices]))
            return frozenset({"b"})

        def pick(context):
            ticked = context.choose("Pick", "", [Choice("a", "A"), Choice("b", "B")])
            return f"ticked {sorted(ticked)}"

        command = PluginCommand("Pick…", pick)
        with tempfile.TemporaryDirectory() as directory:
            host = PluginHost(Discovery([FakePlugin()]), Path(directory))
            config = PluginConfig("fake", enabled=True)
            message = host.run_command("fake", command, config, CommandDialogs(choose=choose))
            with self.assertRaises(SetupRequired):
                host.context("fake", config).choose("Pick", "", [])
        self.assertEqual((message, shown), ("ticked ['b']", [("Pick", ["a", "b"])]))

    def test_items_offer_the_plugins_actions_and_exclude(self):
        class Excludes(FakePlugin):
            def __init__(self, answer: bool):
                super().__init__()
                self.items = [ANNA]
                self.answer, self.asked = answer, []

            def actions(self, item):
                copy = PluginAction("Copy name", lambda item, context: item.name, icon="file")
                return (copy, "junk", PluginAction("Bad icon", lambda item, context: None, icon=5))

            def exclude(self, item, context):
                self.asked.append(context.choose("Exclude", "", [Choice(item.key, item.name)]))
                return self.answer

        hit = PluginHit("fake", "Fake", ANNA, 1.0, "fixture")
        for answer, remaining in ((False, ["u1"]), (True, [])):
            plugin = Excludes(answer)
            with tempfile.TemporaryDirectory() as directory:
                host = PluginHost(Discovery([plugin]), Path(directory))
                config = PluginConfig("fake", enabled=True)
                host.refresh("fake", config)
                with self.assertLogs("winlauncher.plugins.host", "WARNING"):
                    offered = host.item_menu(hit)
                self.assertTrue(offered.can_exclude)
                self.assertEqual([action.label for action in offered.actions], ["Copy name"])
                ran = host.run_item_action(hit, offered.actions[0], config, CommandDialogs())
                self.assertEqual(ran, "Anna Schmidt")
                dialogs = CommandDialogs(choose=lambda title, text, choices: frozenset({"u1"}))
                self.assertIs(host.exclude(hit, config, dialogs), answer)
                self.assertEqual(plugin.asked, [frozenset({"u1"})])
                self.assertEqual([item.key for item in host.state("fake").items], remaining)
                cached = json.loads(host.data_dir.joinpath("fake", CACHE_FILE).read_text())
                self.assertEqual([item["key"] for item in cached["items"]], remaining)
        with tempfile.TemporaryDirectory() as directory:  # Without actions or exclude: none.
            host = PluginHost(Discovery([FakePlugin()]), Path(directory))
            self.assertEqual(host.item_menu(hit), ItemMenu())

    def test_the_first_enabled_plugin_that_answers_wins(self):
        class Converts(FakePlugin):
            def answer(self, text, context):
                if text == "boom":
                    raise RuntimeError("broken")
                if text == "odd":
                    return "not an Answer"
                count = context.options["count"]
                return Answer(f"{count} km", "detail") if text.startswith("km") else None

        with tempfile.TemporaryDirectory() as directory:
            host = PluginHost(Discovery([Converts()]), Path(directory))
            on = (PluginConfig("fake", enabled=True, options={"count": 4}),)
            off = (PluginConfig("fake", enabled=False),)
            self.assertTrue(host.answering(on))
            self.assertFalse(host.answering(off))
            self.assertEqual(host.answer(" km ", on), Calculation("km", "4 km", "detail"))
            self.assertIsNone(host.answer("km", off))
            self.assertIsNone(host.answer("files", on))
            with self.assertLogs("winlauncher.plugins.host", "ERROR"):
                self.assertIsNone(host.answer("boom", on))
            with self.assertLogs("winlauncher.plugins.host", "WARNING"):
                self.assertIsNone(host.answer("odd", on))
        with tempfile.TemporaryDirectory() as directory:
            self.assertFalse(PluginHost(Discovery([FakePlugin()]), Path(directory)).answering(on))

    def test_plugins_add_rows_to_the_question_mark_help(self):
        class Tips(FakePlugin):
            def tips(self, context):
                if context.options["count"] == 9:
                    raise RuntimeError("broken")
                return (PluginTip("5 km in mi", "Units"), PluginTip("kw", "Week", "kw "), "junk")

        with tempfile.TemporaryDirectory() as directory:
            host = PluginHost(Discovery([Tips()]), Path(directory))
            on = (PluginConfig("fake", enabled=True),)
            with self.assertLogs("winlauncher.plugins.host", "WARNING"):
                rows = host.tips(on)
            self.assertEqual(
                rows,
                [
                    SyntaxTip("5 km in mi", "Fake: Units", "5 km in mi"),
                    SyntaxTip("kw", "Fake: Week", "kw "),
                ],
            )
            self.assertEqual(host.tips((PluginConfig("fake", enabled=False),)), [])
            broken = (PluginConfig("fake", enabled=True, options={"count": 9}),)
            with self.assertLogs("winlauncher.plugins.host", "ERROR"):
                self.assertEqual(host.tips(broken), [])

    def test_sys_exit_while_loading_a_plugin_only_skips_that_plugin(self):
        at_import = "import sys; sys.exit(3)"
        in_init = """
import sys
from winlauncher.plugins.api import Plugin

class Exits(Plugin):
    id = "exits"
    label = "Exits"

    def __init__(self):
        sys.exit(3)

    def refresh(self, context):
        return []
"""
        for source in (at_import, in_init):
            with self.subTest(source), tempfile.TemporaryDirectory() as directory:
                (Path(directory) / "exits.py").write_text(source, encoding="utf-8")
                with self.assertLogs("winlauncher.plugins.registry", "ERROR"):
                    found = discover_plugins([Path(directory)], built_in=())
                self.assertEqual(found.plugins, [])
                self.assertIn("SystemExit", found.problems[0])

    def test_sys_exit_while_listing_settings_buttons_keeps_the_settings_page(self):
        class Exits(FakePlugin):
            def commands(self):
                raise SystemExit(3)

        with tempfile.TemporaryDirectory() as directory:
            host = PluginHost(Discovery([Exits()]), Path(directory))
            with self.assertLogs("winlauncher.plugins.host", "ERROR"):
                self.assertEqual(host.commands("fake"), ())

    def test_a_plugin_that_exits_the_interpreter_leaves_nothing_marked_busy(self):
        with tempfile.TemporaryDirectory() as directory:
            plugin = FakePlugin()
            plugin.items = SystemExit("plugin called sys.exit")
            host = PluginHost(Discovery([plugin]), Path(directory))
            # The worker pool turns it into a failed task; the host must not stay busy.
            with self.assertRaises(SystemExit):
                host.refresh("fake", PluginConfig("fake", enabled=True))
            self.assertFalse(host.state("fake").refreshing)


def write_plugin_folder(folder: Path, plugin_id: str, *, version: object = None) -> None:
    """A plugin folder as the plugin repository has it: plugin.py and a manifest."""
    (folder / "assets").mkdir(parents=True)
    (folder / "plugin.py").write_text(
        "from winlauncher.plugins.api import Plugin, PluginItem\n"
        f"class Listed(Plugin):\n    id = {plugin_id!r}\n    label = {plugin_id.title()!r}\n"
        "    def refresh(self, context):\n        return [PluginItem('1', 'Only item')]\n",
        encoding="utf-8",
    )
    if version is not None:
        (folder / "plugin.toml").write_text(f"version = {json.dumps(version)}", encoding="utf-8")


class PluginSettingsTest(unittest.TestCase):
    def test_plugin_configs_roundtrip_and_validate(self):
        config = PluginConfig("chats", enabled=True, keywords=("tg",), options={"bots": False})
        settings = Settings(roots=(), plugins=(config,), plugins_pause_offline=True)
        with tempfile.TemporaryDirectory() as directory:
            file = SettingsFile(Path(directory) / "settings.json")
            file.save(settings)
            self.assertEqual(file.load(), settings)
            stored = json.loads(file.path.read_text(encoding="utf-8"))
        self.assertEqual(stored["plugins"][0]["options"], {"bots": False})
        self.assertEqual(settings_from_json({"roots": []}).plugins, ())
        self.assertFalse(settings_from_json({"roots": []}).plugins_pause_offline)
        with self.assertRaises(ValueError):
            settings_from_json({"roots": [], "plugins_pause_offline": "false"})
        hash(settings)
        invalid = (
            {"id": "x", "refresh_minutes": 0},
            {"id": "x", "keyword": "a b"},
            {"id": "x", "options": {"a": [1]}},
            {"id": "x", "enabled": 1},
            {"id": "x", "boost": 500},
        )
        for entry in invalid:
            with self.subTest(entry=entry), self.assertRaises(ValueError):
                settings_from_json({"roots": [], "plugins": [entry]})
        with self.assertRaisesRegex(ValueError, "already used"):
            Settings(
                roots=(),
                websites=(WebsiteShortcut("tg", "Site", "https://example.org/?q=%s"),),
                plugins=(config,),
            )
        with self.assertRaisesRegex(ValueError, "twice"):
            Settings(roots=(), plugins=(config, config))
        # A disabled plugin's keyword does not claim the word.
        Settings(roots=(), plugins=(PluginConfig("a", enabled=False, keywords=("g",)),))
        self.assertTrue(PluginConfig("x").enabled)  # A plugin without settings is on.

    def test_plugin_copies_roundtrip_and_validate(self):
        copy = PluginCopy("jira~2", "jira", "Jira Bosch")
        settings = Settings(roots=(), plugin_copies=(copy,))
        with tempfile.TemporaryDirectory() as directory:
            file = SettingsFile(Path(directory) / "settings.json")
            file.save(settings)
            self.assertEqual(file.load().plugin_copies, (copy,))
        for entry in (
            {"id": "jira-2", "of": "jira", "label": "Jira 2"},
            {"id": "jira~2", "of": "other", "label": "Jira 2"},
            {"id": "jira~two", "of": "jira", "label": "Jira 2"},
            {"id": "jira~2", "of": "jira", "label": " "},
            {"id": "jira~2", "of": "jira"},
        ):
            with self.subTest(entry=entry), self.assertRaises(ValueError):
                settings_from_json({"roots": [], "plugin_copies": [entry]})
        with self.assertRaisesRegex(ValueError, "twice"):
            Settings(roots=(), plugin_copies=(copy, copy))


class PluginUiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        from test_ui_flow import DeferredTasks

        from winlauncher.ui.controller import LauncherController

        # A virus scanner or the search indexer may still hold the fresh catalog for a
        # moment; a folder left in %TEMP% then is no failure of the test.
        self.temporary = tempfile.TemporaryDirectory(
            prefix="winlauncher-plugin-ui-", ignore_cleanup_errors=True
        )
        self.addCleanup(self.temporary.cleanup)
        root = self.root = Path(self.temporary.name) / "library"
        root.mkdir()
        (root / "Anna notes.txt").write_text("x", encoding="utf-8")
        (root / "fk notes.txt").write_text("x", encoding="utf-8")
        data = root.parent / "state"
        config = PluginConfig("fake", enabled=True, keywords=("fk",))
        SettingsFile(data / "settings.json").save(
            Settings(
                roots=(str(root),), index_apps=False, index_windows_tools=False, plugins=(config,)
            )
        )
        self.plugin = FakePlugin()
        found = Discovery([self.plugin])
        with (
            patch("winlauncher.ui.controller.BackgroundTasks", DeferredTasks),
            patch("winlauncher.ui.controller.discover_plugins", return_value=found),
            patch.object(LauncherController, "_start_monitor"),
            patch("winlauncher.ui.tray.QSystemTrayIcon.isSystemTrayAvailable", return_value=False),
        ):
            self.controller = LauncherController(data, hooks=False)
        self.addCleanup(self.controller.close)
        self.controller.keyboard_timer.stop()
        self.controller.watch_timer.stop()
        self.app.processEvents()
        self.tasks = self.controller.tasks
        self.tasks.finish(self._category("INDEX"))
        self.controller.plugins.refresh("fake", config)
        self.window = self.controller.window
        self.window.show()

    @staticmethod
    def _category(name):
        from winlauncher.ui.tasks import TaskCategory

        return TaskCategory[name]

    def search(self, text: str):
        self.window.query.setText(text)
        self.controller.search.run()
        self.tasks.finish(self._category("SEARCH"))
        return [self.window.results.item(i).data(256) for i in range(self.window.results.count())]

    def test_plugin_items_join_file_results_and_open_through_the_plugin(self):
        rows = self.search("anna")
        names = [row.name for row in rows]
        self.assertIn("Fake: Anna Schmidt", names)
        self.assertIn("Anna notes.txt", names)
        row = next(row for row in rows if row.name == "Fake: Anna Schmidt")
        self.assertEqual((row.location, row.target, row.opens_in), ("", ANNA.target, "Fake"))
        self.assertFalse(self.window.delegate._icon(row.hit).isNull())
        self.controller.open_item(row.hit, "")
        # On a pool of its own, so a plugin that hangs here never blocks opening files.
        self.assertEqual(self.tasks.count(self._category("ACTION")), 0)
        self.tasks.finish(self._category("PLUGIN_OPEN"))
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
        with patch.object(self.window, "show_preview", side_effect=shown.append):
            self.controller.load_preview(request)
            # A plugin waiting on the network never holds up the next file's preview.
            self.assertEqual(self.tasks.count(self._category("PREVIEW")), 0)
            self.tasks.finish(self._category("PLUGIN_PREVIEW"))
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
            self.tasks.finish(self._category("PLUGIN"))
        self.assertFalse(self.controller.search_paused)
        self.assertNotIn(ANNA, self.controller.plugins.state("fake").items)
        names = [row.name for row in self.search("anna")]
        self.assertNotIn("Fake: Anna Schmidt", names)
        self.assertIn("Anna notes.txt", names)

    def test_a_plugin_action_runs_on_the_plugin_pool_and_shows_its_message(self):
        hit = next(row for row in self.search("anna") if row.name == "Fake: Anna Schmidt").hit
        action = PluginAction("Greet", lambda item, context: f"Hello {item.name}")
        with patch("winlauncher.ui.controller.messages.message") as shown:
            self.controller.run_plugin_action(hit, action)
            shown.assert_not_called()
            self.tasks.finish(self._category("PLUGIN"))
        self.assertEqual(shown.call_args.args[1:3], ("Greet", "Hello Anna Schmidt"))

    def test_refresh_catalog_also_refreshes_enabled_plugins(self):
        self.controller.rescan()
        self.assertEqual(self.tasks.count(self._category("PLUGIN")), 1)

    def save_plugin(self, **changes):
        settings = self.controller.settings
        config = replace(settings.plugins[0], **changes)
        self.controller.apply_settings(replace(settings, plugins=(config,)))

    def test_saving_changed_options_refreshes_the_plugin_at_once(self):
        plugin_tasks = self._category("PLUGIN")
        count = self.tasks.count(plugin_tasks)
        self.save_plugin(keywords=("fake",))  # Keywords change no list.
        self.assertEqual(self.tasks.count(plugin_tasks), count)
        self.save_plugin(options={"count": 5})
        self.assertEqual(self.tasks.count(plugin_tasks), count + 1)
        self.tasks.finish(plugin_tasks)
        self.assertEqual(self.plugin.contexts[-1].options["count"], 5)

    def test_options_changed_during_a_refresh_refresh_again_after_it(self):
        plugin_tasks = self._category("PLUGIN")
        scheduler = self.controller.plugin_refresh
        scheduler.refresh("fake")
        count = self.tasks.count(plugin_tasks)
        self.save_plugin(options={"count": 7})
        self.assertEqual(self.tasks.count(plugin_tasks), count)  # One refresh at a time.
        self.tasks.finish(plugin_tasks)
        self.tasks.finish(plugin_tasks)
        self.assertEqual(self.plugin.contexts[-1].options["count"], 7)
        self.assertFalse(scheduler.is_refreshing("fake"))

    def test_cached_forms_are_prepared_on_the_plugin_worker(self):
        from winlauncher.ui.plugins import PluginScheduler

        host = self.controller.plugins
        scheduler = PluginScheduler(host, self.tasks, lambda: self.controller.settings)
        self.addCleanup(scheduler.close)
        with patch.object(host, "prepare_cached") as prepare:
            scheduler.start()
            prepare.assert_not_called()
            self.tasks.finish(self._category("PLUGIN"))
            prepare.assert_called_once_with()

    def test_offline_pause_skips_automatic_refresh_but_allows_manual_and_resumes(self):
        scheduler = self.controller.plugin_refresh
        self.controller.settings = replace(self.controller.settings, plugins_pause_offline=True)
        original = self.controller.plugins.state("fake")
        offline = InternetState(False, False, 42)
        scheduler._internet_checked(offline)
        count = self.tasks.count(self._category("PLUGIN"))
        scheduler.refresh("fake", automatic=True)
        self.assertEqual(self.tasks.count(self._category("PLUGIN")), count)
        self.assertEqual(self.controller.plugins.state("fake"), original)
        scheduler.refresh_all()
        self.assertEqual(self.tasks.count(self._category("PLUGIN")), count + 1)
        self.tasks.finish(self._category("PLUGIN"))
        # An inconclusive probe between offline and online must not lose the recovery.
        scheduler._internet_checked(InternetState(checked_at=43))
        scheduler._internet_checked(InternetState(True, False, 44))
        self.assertEqual(self.tasks.count(self._category("PLUGIN")), count + 2)
        self.tasks.finish(self._category("PLUGIN"))
        scheduler._internet_checked(InternetState(True, True, 45))
        self.assertEqual(self.tasks.count(self._category("PLUGIN")), count + 2)
        # Default policy lets plugins decide for themselves even when offline.
        self.controller.settings = replace(self.controller.settings, plugins_pause_offline=False)
        scheduler._internet_checked(offline)
        scheduler.refresh("fake", automatic=True)
        self.assertEqual(self.tasks.count(self._category("PLUGIN")), count + 3)

    def test_queued_refresh_rechecks_connectivity_before_calling_plugin(self):
        scheduler = self.controller.plugin_refresh
        self.controller.settings = replace(self.controller.settings, plugins_pause_offline=True)
        scheduler._internet_checked(InternetState(True, True, 42))
        scheduler.refresh("fake", automatic=True)
        calls = len(self.plugin.contexts)
        scheduler._internet_checked(InternetState(False, False, 43))
        self.tasks.finish(self._category("PLUGIN"))
        self.assertEqual(len(self.plugin.contexts), calls)
        self.assertFalse(scheduler.is_refreshing("fake"))

    def test_an_offline_instance_contacts_nothing_on_its_own(self):
        network = self._category("NETWORK")
        sources = self._category("PLUGIN_SOURCE")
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
        network = self._category("NETWORK")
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

    def test_the_keyword_lists_the_plugins_items_without_hiding_files(self):
        """A short keyword must not take its word away from the ordinary search."""
        self.assertEqual(
            [row.name for row in self.search("fk")],
            [
                "Fake: Anna Schmidt",
                "Fake: Bernd Weber",
                "Fake: Team Annahme",
                "fk notes.txt",  # The file is still found beside the plugin's items.
            ],
        )
        self.assertEqual([row.name for row in self.search("fk bernd")], ["Fake: Bernd Weber"])

    def test_the_prefix_leaves_the_catalog_out(self):
        self.assertEqual(
            [row.name for row in self.search("@fk")],
            ["Fake: Anna Schmidt", "Fake: Bernd Weber", "Fake: Team Annahme"],
        )
        # "Team Annahme" contains "anna" too; what must be absent is the file.
        self.assertEqual(
            [row.name for row in self.search("@fk anna")],
            ["Fake: Anna Schmidt", "Fake: Team Annahme"],
        )

    def test_a_narrow_settings_window_cuts_no_button_and_wraps_instead(self):
        from PySide6.QtWidgets import QAbstractButton, QPushButton

        from winlauncher.ui.settings import SettingsDialog

        dialog = SettingsDialog(
            self.controller.settings,
            website_icons=self.controller.website_icons,
            plugins=self.controller.plugin_refresh,
            plugin_folder=str(self.root / "a folder whose path is rather long" / "plugins"),
        )
        self.addCleanup(dialog.deleteLater)
        dialog.build_all_pages()
        dialog.show()
        self.addCleanup(dialog.hide)
        # The Websites page would ask the network for favicons.
        no_favicons = patch.object(self.controller.website_icons, "icon_for", return_value=QIcon())
        self.enterContext(no_favicons)
        for width in (760, 640):
            dialog.resize(width, 800)
            for row in range(dialog.nav.count()):
                dialog.nav.setCurrentRow(row)
                self.app.processEvents()
                page, name = dialog.pages.currentWidget(), dialog.nav.item(row).text()
                with self.subTest(page=name, width=width):
                    # Fonts differ between machines; the plugin pages have room to spare.
                    if name.startswith("Plugin") and width == 760:
                        self.assertEqual(page.horizontalScrollBar().maximum(), 0)
                    for button in page.findChildren(QAbstractButton):
                        if button.isVisibleTo(dialog) and button.text():
                            self.assertGreaterEqual(button.width(), button.sizeHint().width())
                            if isinstance(button, QPushButton):
                                # Clicked, it never turns bold and wider than its room.
                                self.assertFalse(button.autoDefault(), button.text())

    def test_the_card_names_a_skipped_copy(self):
        from winlauncher.ui.settings import SettingsDialog

        skipped = PluginSource("clone", Path("D:/clone/fake/plugin.py"), "1.1.0")
        self.controller.plugins._shadowed = {"fake": (skipped,)}
        dialog = SettingsDialog(
            self.controller.settings,
            website_icons=self.controller.website_icons,
            plugins=self.controller.plugin_refresh,
        )
        self.addCleanup(dialog.deleteLater)
        texts = [label.text() for label in dialog.plugin_pages.cards[0].findChildren(QLabel)]
        self.assertIn("Skipped copy", texts)
        self.assertIn("Version 1.1.0", texts)
        self.assertTrue(
            any(str(Path("D:/clone/fake")) in text.replace("\u200b", "") for text in texts)
        )

    def test_a_plugin_setting_found_by_search_names_its_plugin(self):
        from winlauncher.ui.settings import SettingsDialog

        dialog = SettingsDialog(
            self.controller.settings,
            website_icons=self.controller.website_icons,
            plugins=self.controller.plugin_refresh,
        )
        self.addCleanup(dialog.deleteLater)
        name = dialog.plugin_pages.cards[0].heading
        dialog.search.field.setText(name)
        results = [
            dialog.search.results.item(row).text() for row in range(dialog.search.results.count())
        ]
        self.assertIn(f"{name}\nPlugins", results)  # The card's header.
        # Its rows, found by the plugin's name, name the plugin as their place.
        self.assertTrue(any(text.endswith(f"\nPlugins › {name}") for text in results))

    def test_settings_page_edits_the_plugin(self):
        from winlauncher.ui.settings import SettingsDialog

        dialog = SettingsDialog(
            self.controller.settings,
            website_icons=self.controller.website_icons,
            plugins=self.controller.plugin_refresh,
        )
        self.addCleanup(dialog.deleteLater)
        card = dialog.plugin_pages.cards[0]
        self.assertIn("3 items", card.status.text())
        self.assertFalse(card.spinner.isVisibleTo(card))
        self.controller.plugin_refresh.refresh("fake")  # Refresh now turns the spinner.
        self.assertTrue(card.spinner.isVisibleTo(card))
        self.assertFalse(card.refresh_button.isEnabled())
        self.tasks.finish(self._category("PLUGIN"))
        self.assertFalse(card.spinner.isVisibleTo(card))
        self.assertTrue(card.refresh_button.isEnabled())
        self.assertTrue(card.keywords.isVisibleTo(card))
        card.enabled.setChecked(False)  # Turned off, the card shows its header only.
        self.assertFalse(card.keywords.isVisibleTo(card))
        self.assertTrue(card.enabled.isVisibleTo(card))
        card.enabled.setChecked(True)
        self.assertTrue(card.keywords.isVisibleTo(card))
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

        from winlauncher.ui.settings import SettingsDialog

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
        dialog = SettingsDialog(
            self.controller.settings,
            website_icons=self.controller.website_icons,
            plugins=self.controller.plugin_refresh,
        )
        self.addCleanup(dialog.deleteLater)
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
            self.tasks.finish(self._category("PLUGIN"))
        self.assertEqual(shown(), ["Sign out", "Help", "Broken", "Refresh now", "Add copy"])

    def test_refresh_now_waits_while_the_plugin_must_be_set_up(self):
        from winlauncher.ui.settings import SettingsDialog

        self.plugin.items = SetupRequired("Sign in first.")
        self.controller.plugins.refresh("fake", self.controller.settings.plugins[0])
        dialog = SettingsDialog(
            self.controller.settings,
            website_icons=self.controller.website_icons,
            plugins=self.controller.plugin_refresh,
        )
        self.addCleanup(dialog.deleteLater)
        card = dialog.plugin_pages.cards[0]
        self.assertIn("Sign in first.", card.status.text())
        self.assertFalse(card.refresh_button.isEnabled())

    def test_multiline_options_keep_line_breaks_through_settings_and_plugin_context(self):
        from PySide6.QtWidgets import QLineEdit, QPlainTextEdit

        from winlauncher.ui.settings import SettingsDialog

        initial = "https://example.org/first;https://example.org/second\nhttps://example.org/third"
        self.plugin.options = (
            *self.plugin.options,
            PluginOption("folders", "Source folders", "", multiline=True),
            PluginOption("name", "Name", "Plain text"),
        )
        config = replace(self.controller.settings.plugins[0], options={"folders": initial})
        settings = replace(self.controller.settings, plugins=(config,))

        def open_dialog(current: Settings) -> SettingsDialog:
            dialog = SettingsDialog(
                current,
                website_icons=self.controller.website_icons,
                plugins=self.controller.plugin_refresh,
            )
            self.addCleanup(dialog.deleteLater)
            return dialog

        dialog = open_dialog(settings)
        card = dialog.plugin_pages.cards[0]
        box = card.findChild(QPlainTextEdit)
        self.assertIsNotNone(box)
        self.assertEqual(box.toPlainText(), initial)
        self.assertEqual(box.accessibleName(), "Source folders")
        self.assertEqual(box.lineWrapMode(), QPlainTextEdit.LineWrapMode.NoWrap)
        self.assertTrue(
            any(line.accessibleName() == "Name" for line in card.findChildren(QLineEdit))
        )
        changed = "https://example.org/überblick\n\nhttps://example.org/next;legacy\n"
        box.setPlainText(changed)
        path = SettingsFile(self.root.parent / "multiline-settings.json")
        path.save(dialog.read_settings())
        restored = path.load()
        self.assertEqual(restored.plugins[0].options["folders"], changed)
        self.assertEqual(
            open_dialog(restored).plugin_pages.cards[0].findChild(QPlainTextEdit).toPlainText(),
            changed,
        )
        context = self.controller.plugins.context("fake", restored.plugins[0])
        self.assertEqual(context.options["folders"], changed)
        box.clear()
        self.assertEqual(dialog.read_settings().plugins[0].options["folders"], "")

    def test_the_card_shows_the_manifests_icon(self):
        from winlauncher.ui.plugin_settings import plugin_icon
        from winlauncher.ui.widgets import line_icon

        folder = self.root.parent / "jira"
        (folder / "assets").mkdir(parents=True)
        (folder / "plugin.py").write_text("", encoding="utf-8")
        (folder / "plugin.toml").write_text('icon = "assets/jira.svg"', encoding="utf-8")
        (folder / "assets" / "jira.svg").write_text(
            '<svg xmlns="http://www.w3.org/2000/svg" width="8" height="8"><rect width="8" '
            'height="8"/></svg>',
            encoding="utf-8",
        )
        plug = line_icon("plug").cacheKey()
        source = PluginSource("jira", folder / "plugin.py")
        self.assertNotEqual(plugin_icon(self.plugin, source).cacheKey(), plug)
        self.assertEqual(plugin_icon(self.plugin, PluginSource("fake")).cacheKey(), plug)

    def test_each_plugin_has_a_page_listed_below_plugins_while_it_is_chosen(self):
        from winlauncher.ui.settings import PLUGINS, SettingsDialog

        dialog = SettingsDialog(
            self.controller.settings,
            website_icons=self.controller.website_icons,
            plugins=self.controller.plugin_refresh,
        )
        self.addCleanup(dialog.deleteLater)
        titles = [dialog.nav.item(row).text() for row in range(dialog.nav.count())]
        self.assertNotIn("Plugin settings", titles)  # Its settings are on Plugins.
        parent = titles.index(PLUGINS)
        row = parent + 1
        self.assertEqual(titles[row], self.plugin.label)
        self.assertTrue(dialog.nav.item(row).isHidden())  # Only below Plugins.
        dialog.nav.setCurrentRow(parent)
        self.assertFalse(dialog.nav.item(row).isHidden())
        dialog.nav.setCurrentRow(row)
        card = dialog.plugin_pages.cards[0]
        self.assertTrue(card.isVisibleTo(dialog.pages.currentWidget()))
        self.assertNotIn(card, dialog.plugin_pages.sections)
        dialog.nav.setCurrentRow(0)
        self.assertTrue(dialog.nav.item(row).isHidden())
        dialog.show_page(self.plugin.label)  # Opened from search, it lists them again.
        self.assertFalse(dialog.nav.item(row).isHidden())
        # A click below them selects its own row, though the plugin rows fold away.
        dialog.show()
        self.addCleanup(dialog.hide)
        ranking = titles.index("Ranking")
        center = dialog.nav.visualItemRect(dialog.nav.item(ranking)).center()
        QTest.mouseClick(dialog.nav.viewport(), Qt.MouseButton.LeftButton, pos=center)
        self.assertEqual([item.text() for item in dialog.nav.selectedItems()], ["Ranking"])
        self.assertTrue(dialog.nav.item(row).isHidden())
        self.assertTrue(dialog._plugin_on(self.plugin.id))
        card.enabled.setChecked(False)  # Its entry fades until it is turned on again.
        self.assertFalse(dialog._plugin_on(self.plugin.id))


class PluginCopyPagesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def pages(self, settings: Settings):
        from test_ui_flow import DeferredTasks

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
        self.assertEqual(card.pending_copies.text(), "Fake 2, Fake 3 load from the next start.")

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

    def test_long_tooltip_lines_break_after_separators(self):
        url = "https://contoso.sharepoint.com/sites/Finance/Shared%20Documents/" + "x" * 60
        lines = wrapped_tooltip(f"{url}\nRelevance: 64.8").split("\n")
        self.assertEqual(
            lines[0], "https://contoso.sharepoint.com/sites/Finance/Shared%20Documents/"
        )
        self.assertEqual(lines[1:], ["x" * 60, "Relevance: 64.8"])
        self.assertEqual(wrapped_tooltip("y" * 100).split("\n"), ["y" * 90, "y" * 10])
        self.assertEqual(wrapped_tooltip("short\ntext"), "short\ntext")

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


class LiveSearchUiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        from test_ui_flow import DeferredTasks

        from winlauncher.ui.controller import LauncherController
        from winlauncher.ui.tasks import TaskCategory

        self.temporary = tempfile.TemporaryDirectory(
            prefix="winlauncher-live-ui-", ignore_cleanup_errors=True
        )
        self.addCleanup(self.temporary.cleanup)
        root = Path(self.temporary.name) / "library"
        root.mkdir()
        (root / "Anna notes.txt").write_text("x", encoding="utf-8")
        data = root.parent / "state"
        configs = (PluginConfig("live", enabled=True, keywords=("lv",)),)
        SettingsFile(data / "settings.json").save(
            Settings(
                roots=(str(root),), index_apps=False, index_windows_tools=False, plugins=configs
            )
        )
        self.plugin = LivePlugin()
        with (
            patch("winlauncher.ui.controller.BackgroundTasks", DeferredTasks),
            patch(
                "winlauncher.ui.controller.discover_plugins",
                return_value=Discovery([self.plugin]),
            ),
            patch.object(LauncherController, "_start_monitor"),
            patch("winlauncher.ui.tray.QSystemTrayIcon.isSystemTrayAvailable", return_value=False),
        ):
            self.controller = LauncherController(data, hooks=False)
        self.addCleanup(self.controller.close)
        self.controller.keyboard_timer.stop()
        self.controller.watch_timer.stop()
        self.app.processEvents()
        self.tasks = self.controller.tasks
        self.tasks.finish(TaskCategory.INDEX)
        self.live = TaskCategory.LIVE_SEARCH
        self.window = self.controller.window
        self.window.show()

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
        self.assertEqual(self.window.empty.text(), "Searching Live…")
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
        self.assertIn("Sign in to Live first.", self.window.empty.text())
        self.type("lv bernd")
        self.controller.search.live_timeout.timeout.emit()
        self.assertIn("Live did not answer within 2 s.", self.window.empty.text())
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
        titles = [title for title, _, _ in card.rows]
        self.assertNotIn("In every search", titles)
        self.assertNotIn("Refresh every", titles)
        self.assertFalse(card.refresh_button.isVisibleTo(card))
        self.assertIn("Searches live", card.status.text())
        config = dialog.read_settings().plugins[0]  # The hidden fields keep their values.
        saved = self.controller.settings.plugins[0]
        self.assertEqual(
            (config.in_search, config.refresh_minutes), (saved.in_search, saved.refresh_minutes)
        )


if __name__ == "__main__":
    unittest.main()
