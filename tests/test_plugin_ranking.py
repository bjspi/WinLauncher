"""Test plugin ranking."""

from __future__ import annotations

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


from plugin_support import ANNA, BERND, TEAM, FakePlugin, query

from winlauncher.catalog.model import CatalogItem, ItemKind
from winlauncher.plugins.api import PluginItem
from winlauncher.plugins.config import PluginConfig
from winlauncher.plugins.host import PluginHost
from winlauncher.plugins.registry import Discovery
from winlauncher.plugins.search import (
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
from winlauncher.search.ranking import SearchHit
from winlauncher.ui.result_rows import result_row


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

    def test_the_shown_label_counts_only_beside_a_word_that_finds_the_item(self):
        own_title = replace(BERND, title="Bernd, without a label")
        items = searchable_items([ANNA, own_title, TEAM])

        def found(text: str) -> list[PluginItem]:
            hits = rank_items("telegram", "Telegram", items, query(text), limit=10)
            return [hit.item for hit in hits]

        for text in ("telegram anna", "anna telegram", "tele anna"):
            with self.subTest(text):
                self.assertEqual(found(text), found("anna"))
        for text in ("telegram", "tele", "telegram telegram", "tel zzz", "telegram bernd"):
            with self.subTest(text):
                self.assertEqual(found(text), [])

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
            return rank_items("p", "Plugin", prepared, query(text), limit=50)
        with patch("winlauncher.plugins.search._candidates", side_effect=lambda items, *_: items):
            return rank_items("p", "Plugin", prepared, query(text), limit=50)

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
            "plugin anna",
            "code plug",
            "plugin",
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

    def test_cancellation_stops_before_filters_and_discards_partial_hits(self):
        entry = searchable_items([ANNA])[0]
        cancel = threading.Event()

        def entries():
            yield entry
            cancel.set()
            yield entry
            self.fail("Kept reading a cancelled search")

        for text in ("anna", "zz", "date:today", "anna -anna", "sort:name"):
            with self.subTest(text=text):
                cancel.clear()
                self.assertEqual(
                    rank_items("p", "P", entries(), query(text), limit=10, cancel=cancel), []
                )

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
