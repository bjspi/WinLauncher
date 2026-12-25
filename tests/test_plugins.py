"""Test plugins."""

from __future__ import annotations

import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


from plugin_support import ANNA, BERND, TEAM, FakePlugin, query

from winlauncher.calculator import Calculation
from winlauncher.connectivity import InternetState, InternetStatus
from winlauncher.plugins import cache
from winlauncher.plugins.api import (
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
    SetupRequired,
)
from winlauncher.plugins.budget import SLOW_SEARCHES_IN_A_ROW
from winlauncher.plugins.cache import CACHE_FILE
from winlauncher.plugins.config import PluginConfig, PluginCopy
from winlauncher.plugins.host import CommandDialogs, ItemMenu, PluginHost
from winlauncher.plugins.registry import Discovery, PluginSource, discover_plugins
from winlauncher.plugins.search import (
    KeywordTarget,
    PluginHit,
    PluginQuery,
)
from winlauncher.search.syntax_help import SyntaxTip
from winlauncher.settings import Settings, SettingsFile, settings_from_json
from winlauncher.websites import WebsiteShortcut


class PluginHostTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="winlauncher-plugins-")
        self.addCleanup(self.temporary.cleanup)
        self.data = Path(self.temporary.name)
        self.plugin = FakePlugin()
        self.host = PluginHost(Discovery([self.plugin]), self.data)
        self.config = PluginConfig("fake", enabled=True, keywords=("fk",), options={"count": 99})

    def test_refresh_keeps_items_in_a_cache_that_the_next_start_reads(self):
        sibling = self.data / "plugin-data" / "fake" / "items.tmp"
        sibling.parent.mkdir(parents=True, exist_ok=True)
        sibling.write_text("unrelated")
        state = self.host.refresh("fake", self.config)
        self.assertEqual(sibling.read_text(), "unrelated")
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
        with patch("winlauncher.plugins.queries.time.perf_counter", lambda: next(clock)):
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

    def test_refresh_cannot_recreate_the_cache_during_sign_out(self):
        self.host.refresh("fake", self.config)
        forget = cache.forget

        def refresh_during_cleanup(folder):
            forget(folder)
            # Simulate the periodic worker arriving just after the file disappeared.
            self.host.refresh("fake", self.config)

        command = PluginCommand("Sign out", lambda context: None, forgets_items=True)
        with patch.object(cache, "forget", refresh_during_cleanup):
            self.host.run_command("fake", command, self.config, CommandDialogs())
        self.assertEqual(self.host.state("fake").items, ())
        self.assertFalse(PluginHost(Discovery([FakePlugin()]), self.data).load_cached())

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
            ({"options": (PluginOption("a", "A", 1, search_words="b"),)}, "a tuple of words"),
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
