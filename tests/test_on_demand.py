"""On-demand search below folders the catalog cannot answer for."""

from __future__ import annotations

import os
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt
from ui_support import LauncherTest

from winlauncher.catalog import storage
from winlauncher.catalog.priority import ExtensionPriority
from winlauncher.catalog.store import CatalogStore
from winlauncher.search.folder_only import FolderOnly, FolderOnlyReason
from winlauncher.search.native_engine import native_availability
from winlauncher.search.on_demand import FolderWalk, WalkProgress, WalkState
from winlauncher.search.query_parser import parse_query
from winlauncher.search.service import SearchService
from winlauncher.settings import Settings
from winlauncher.ui.tasks import TaskCategory


def make_files(folder: Path, *names: str) -> None:
    for name in names:
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()


def allow_low_limits(test: unittest.TestCase) -> None:
    """Let a test reach the limits with a few files; the user cannot choose so little."""
    for name in ("ON_DEMAND_MAX_ENTRIES_RANGE", "ON_DEMAND_MAX_SECONDS_RANGE"):
        low = patch(f"winlauncher.settings.{name}", (0, 1_000_000))
        low.start()
        test.addCleanup(low.stop)


class FolderWalkTest(unittest.TestCase):
    def setUp(self) -> None:
        allow_low_limits(self)
        temporary = tempfile.TemporaryDirectory(prefix="winlauncher-on-demand-")
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name).resolve()
        self.folder = self.base / "project"
        self.folder.mkdir()
        (self.folder / ".nobackup").touch()
        self.settings = Settings(roots=(), index_apps=False, index_windows_tools=False)

    def walk(self, settings: Settings | None = None) -> FolderWalk:
        only = FolderOnly(self.folder, FolderOnlyReason.EXCLUDED)
        return FolderWalk(only, settings or self.settings)

    def found(self, walk: FolderWalk) -> list[str]:
        return [Path(row[0]).relative_to(self.folder).as_posix() for row in walk.rows()]

    def test_subfolders_are_read_nearest_first_and_by_the_catalogs_rules(self) -> None:
        make_files(
            self.folder,
            "direct.txt",
            "a/deep/last.txt",
            "a/marked/.nobackup",
            "a/marked/hidden.txt",
            "a/node_modules/hidden.js",
            "a/private/hidden.txt",
            "b/note.txt",
            "b/scratch.tmp",
        )
        settings = replace(
            self.settings,
            excluded_patterns=("node_modules",),
            # The folder is excluded itself as well, which must not matter here.
            excluded_paths=(str(self.base), str(self.folder / "a" / "private")),
            extension_priorities=(ExtensionPriority("tmp", 0, "ignored"),),
        )
        walk = self.walk(settings)
        self.assertEqual(walk.progress, WalkProgress())
        walk.run()
        self.assertEqual(self.found(walk), ["a/deep", "a/marked", "b/note.txt", "a/deep/last.txt"])
        self.assertIs(walk.progress.state, WalkState.COMPLETE)

    def test_a_walk_stops_at_its_limits_and_when_it_is_cancelled(self) -> None:
        make_files(self.folder, "a/1.txt", "a/2.txt", "a/3.txt")
        walk = self.walk(replace(self.settings, on_demand_max_entries=4))
        walk.run()
        self.assertEqual(walk.progress, WalkProgress(4, 2, WalkState.ENTRY_LIMIT))
        self.assertEqual(self.found(walk), ["a/1.txt", "a/2.txt"])
        walk = self.walk(replace(self.settings, on_demand_max_seconds=0))
        walk.run()
        self.assertEqual(walk.progress, WalkProgress(state=WalkState.TIME_LIMIT))
        walk = self.walk()
        walk.cancel()
        walk.run()
        self.assertEqual(walk.progress, WalkProgress())  # Never passes for a whole one.

    def test_a_walk_ends_only_after_its_last_entries_are_there(self) -> None:
        make_files(self.folder, "a/1.txt", "a/2.txt")
        seen: list[WalkProgress] = []
        walk = self.walk(replace(self.settings, on_demand_max_entries=3))
        # The last step before the entries of the broken off folder are taken over.
        with patch(
            "winlauncher.catalog.exclusions.ExclusionPolicy.has_marker",
            side_effect=lambda _folder: seen.append(walk.progress),
        ):
            walk.run()
        self.assertEqual(seen, [WalkProgress(3, 0)])
        self.assertEqual(walk.progress, WalkProgress(3, 1, WalkState.ENTRY_LIMIT))

    def test_a_listing_that_breaks_off_before_the_marker_shows_nothing_of_the_folder(self) -> None:
        make_files(self.folder, "a/1.txt", "a/2.txt", "a/zz.mark", "b/1.txt", "b/2.txt")
        settings = replace(self.settings, marker_files=("zz.mark",))
        walk = self.walk(replace(settings, on_demand_max_entries=5))  # Ends within `a`.
        walk.run()
        self.assertEqual((walk.progress.scanned, self.found(walk)), (5, []))

    def test_markers_are_recognized_by_name_as_windows_compares_it(self) -> None:
        make_files(self.folder, "a/RESUME.txt", "a/hidden.txt", "b/r\u00e9sum\u00e9.txt")
        walk = self.walk(replace(self.settings, marker_files=("resume.txt",)))
        walk.run()
        self.assertEqual(self.found(walk), ["b/r\u00e9sum\u00e9.txt"])

    def test_a_walk_shows_what_the_earlier_one_found_until_it_is_done(self) -> None:
        make_files(self.folder, "a/old.txt")
        earlier = self.walk()
        earlier.run()
        (self.folder / "a" / "old.txt").unlink()
        make_files(self.folder, "a/new.txt", "b/new.txt")
        only = FolderOnly(self.folder, FolderOnlyReason.EXCLUDED)
        walk = FolderWalk(only, self.settings, earlier)
        self.assertEqual(walk.progress, WalkProgress(0, 1, WalkState.UPDATING))
        self.assertTrue(walk.progress.reading)
        self.assertEqual(self.found(walk), ["a/old.txt"])
        walk.run()
        self.assertEqual(self.found(walk), ["a/new.txt", "b/new.txt"])
        self.assertIs(walk.progress.state, WalkState.COMPLETE)

    def test_searches_in_the_folder_include_what_the_walk_found(self) -> None:
        make_files(self.folder, "plan.txt", "2026/plan b.txt", "2026/q1/plan.txt", "2026/other.txt")
        service = SearchService(CatalogStore(self.base / "state" / "catalog.sqlite3"))
        walk = self.walk()
        walk.run()

        def paths(text: str, scope: Path | None = None) -> list[str]:
            query = parse_query(text, scope)
            query = replace(query, explorer=True) if scope is not None else query
            outcome = service.outcome(query, self.settings, walk=walk)
            self.assertEqual(outcome.folder_only.folder, scope or query.scope or self.folder)
            self.assertEqual(outcome.walk is not None, outcome.folder_only.folder == self.folder)
            return [
                hit.item.path.relative_to(self.folder).as_posix()
                for hit in outcome.hits
                if hit.item.path != self.folder
            ]

        found = ["plan.txt", "2026/q1/plan.txt", "2026/plan b.txt"]
        self.assertEqual(paths("plan", self.folder), found)
        self.assertEqual(paths(f'plan in:"{self.folder}"'), found)
        self.assertEqual(paths("type:folder", self.folder), ["2026", "2026/q1"])
        # Without text the chip shows the folder itself, as its typed path does; `in:` filters.
        self.assertEqual(paths("", self.folder), ["2026", ".nobackup", "plan.txt"])
        self.assertEqual(len(paths(f'in:"{self.folder}"')), 7)
        self.assertEqual(paths("plan", self.folder / "2026"), ["2026/plan b.txt"])
        typed = service.outcome(parse_query(f"{self.folder}\\"), self.settings, walk=walk)
        self.assertEqual(len(typed.hits), 4)
        self.assertIsNone(typed.walk)


class OnDemandFlowTest(LauncherTest):
    def setUp(self) -> None:
        super().setUp()
        allow_low_limits(self)
        self.folder = self.root / "oa-26"
        make_files(self.folder, "build.log", "out/berlin.jpg", "out/old/berlin old.jpg")
        (self.folder / ".nobackup").touch()
        self.messages = self.window.messages
        self.session = self.controller.search

    def search(self, text: str, category: TaskCategory = TaskCategory.EXPLORER) -> list[str]:
        self.window.query.setText(text)
        self.session.run()
        return self.finish(category)

    def finish(self, category: TaskCategory) -> list[str]:
        self.tasks.finish(category)
        results = self.window.results
        rows = (results.item(row) for row in range(results.count()))
        return [row.data(Qt.ItemDataRole.UserRole).hit.item.path.name for row in rows]

    def test_the_chip_searches_an_excluded_folder_on_demand_and_says_so(self) -> None:
        self.window.set_scope(self.folder)
        self.assertEqual(self.search(""), ["out", ".nobackup", "build.log"])
        self.assertIn(" · excluded", self.window.clear_scope.text())
        self.assertIn("read on demand", self.window.clear_scope.toolTip())
        self.assertEqual(self.search("berlin"), [])
        self.assertEqual(
            self.messages.empty.text(),
            "Nothing found in oa-26 or its subfolders yet. Still searching…",
        )
        self.assertIn("Slow on-demand search", self.messages.on_demand.text())
        self.assertIsNone(self.messages.content_search)

        # The end of the walk searches again, although the text has not changed.
        self.finish(TaskCategory.WALK)
        self.assertEqual(self.messages.on_demand.text(), "On-demand search  ·  6 scanned")
        self.assertEqual(self.finish(TaskCategory.EXPLORER), ["berlin.jpg", "berlin old.jpg"])
        self.assertEqual(self.messages.status.text(), "2 results")
        self.assertEqual(self.search("zzz"), [])
        self.assertIn("in oa-26 or its subfolders", self.messages.empty.text())
        self.assertNotIn("yet", self.messages.empty.text())

        # Read once: typing on and `in:` for the same folder use the same walk.
        self.window.set_scope(None)
        self.assertEqual(self.search(f'in:"{self.folder}" old jpg'), ["berlin old.jpg"])
        self.assertEqual(self.tasks.count(TaskCategory.WALK), 1)
        self.search("berlin", TaskCategory.SEARCH)
        self.assertIsNone(self.session.on_demand.walk)
        self.assertFalse(self.messages.on_demand.isVisible())

    def test_only_folder_searches_in_the_launcher_read_on_demand(self) -> None:
        self.search(f"{self.folder}\\", TaskCategory.NAVIGATION)
        self.assertIn("this folder only (excluded)", self.messages.status.text())
        self.window.present(scope=self.folder, near=(0, 0, 1000, 800), explorer_view=(11, 22))
        self.search("build")
        self.assertIn("not searched", self.window.clear_scope.toolTip())
        self.window.present(scope=self.folder)
        with patch("winlauncher.catalog.storage.is_network_path", return_value=True):
            self.search("build")
        self.assertIn("this folder only (excluded)", self.messages.status.text())
        self.assertEqual(self.tasks.count(TaskCategory.WALK), 0)
        self.search("build")
        self.assertEqual(self.tasks.count(TaskCategory.WALK), 1)

    def test_a_walk_ends_with_the_bar_and_starts_over_with_new_settings(self) -> None:
        self.window.set_scope(self.folder)
        self.search("berlin")
        first = self.session.on_demand.walk
        self.session.refresh()
        self.finish(TaskCategory.EXPLORER)
        self.assertIs(self.session.on_demand.walk, first)
        self.session.refresh(settings_changed=True)
        self.finish(TaskCategory.EXPLORER)
        second = self.session.on_demand.walk
        self.assertIsNot(second, first)
        first.run()
        self.assertEqual(first.progress.scanned, 0)  # Cancelled.
        self.window.hide()
        self.assertIsNone(self.session.on_demand.walk)
        self.assertFalse(self.messages.on_demand.isVisible())

    def test_results_grow_while_the_folder_is_read(self) -> None:
        make_files(self.folder, "berlin z.txt")
        self.window.set_scope(self.folder)
        self.assertEqual(self.search("berlin"), ["berlin z.txt"])
        found = ["berlin z.txt", "berlin.jpg", "berlin old.jpg"]
        searches = self.tasks.count(TaskCategory.EXPLORER)
        with patch.object(FolderWalk, "progress", WalkProgress(7, 3)):  # Never at its end.
            self.session.on_demand.walk.run()
            self.session.next_walk_search = float("inf")
            self.session.on_demand.progressed.emit()  # Still resting from the last pass.
            self.assertEqual(self.tasks.count(TaskCategory.EXPLORER), searches)
            self.session.next_walk_search = 0.0
            self.session.on_demand.progressed.emit()
            self.assertEqual(self.finish(TaskCategory.EXPLORER), found)
            self.session.next_walk_search = 0.0
            self.session.on_demand.progressed.emit()  # Nothing new since then.
            self.assertIsNone(self.session.running)
        with patch.object(FolderWalk, "progress", WalkProgress(9, 4)):
            # A content search reads files, so it waits for all of them.
            shown, contents = self.session.displayed_query, parse_query("contains:berlin")
            self.session.displayed_query = contents
            self.session.on_demand.progressed.emit()
            self.assertIsNone(self.session.running)
            self.session.displayed_query = shown
            self.session.on_demand.progressed.emit()
            self.assertIsNotNone(self.session.running)

    def test_a_search_is_repeated_after_the_walk_only_if_it_missed_something(self) -> None:
        self.window.set_scope(self.folder)
        self.search("berlin")
        self.session.run()
        early = self.tasks.jobs[-1]
        found = early.work()
        self.finish(TaskCategory.WALK)
        early.done = True
        early.on_success(found)
        self.assertIsNotNone(self.session.running)
        self.assertEqual(self.finish(TaskCategory.EXPLORER), ["berlin.jpg", "berlin old.jpg"])
        self.assertIsNone(self.session.running)

        # A search that starts after the walk has everything, even if it was asked before.
        self.session.refresh(settings_changed=True)
        self.finish(TaskCategory.EXPLORER)
        self.session.run()
        self.finish(TaskCategory.WALK)
        self.assertEqual(self.finish(TaskCategory.EXPLORER), ["berlin.jpg", "berlin old.jpg"])
        self.assertIsNone(self.session.running)

    def test_enter_waits_for_what_the_walk_finds(self) -> None:
        opened: list[str] = []
        self.session.open_requested.connect(lambda hit, _key: opened.append(hit.item.path.name))
        for early in (True, False):  # Before the first results, or while none are shown yet.
            with self.subTest(before_results=early):
                self.window.present(scope=self.folder)
                self.window.query.setText("berlin old")
                self.session.run()
                if early:
                    self.window.open_selected()
                self.assertEqual(self.finish(TaskCategory.EXPLORER), [])
                if not early:
                    self.window.open_selected()
                self.finish(TaskCategory.WALK)
                self.finish(TaskCategory.EXPLORER)
                self.assertEqual(opened, ["berlin old.jpg"])
                opened.clear()
                self.window.hide()
                self.session.on_demand.forget()  # Kept results would show at once.
        self.window.present(scope=self.folder)
        self.search("zzz")
        self.window.open_selected()
        self.finish(TaskCategory.WALK)
        self.finish(TaskCategory.EXPLORER)
        self.assertIsNone(self.session.pending)  # Nothing came: a later hit must not open.

    def test_enter_waits_for_nothing_in_an_empty_folder(self) -> None:
        empty = self.root / "empty"
        empty.mkdir()
        self.window.set_scope(empty)
        self.assertEqual(self.search(""), [])
        self.window.open_selected()
        self.assertIsNone(self.session.pending)
        self.finish(TaskCategory.WALK)
        self.window.open_selected()
        self.assertIsNone(self.session.pending)

    def test_the_chip_and_in_for_its_folder_keep_their_meanings(self) -> None:
        text = f'in:"{self.folder}"'
        self.window.set_scope(self.folder)
        self.search(text)
        self.finish(TaskCategory.WALK)
        with_chip = self.finish(TaskCategory.EXPLORER)
        self.window.set_scope(None)
        self.assertEqual(self.search(text), with_chip)
        self.assertIn("berlin old.jpg", with_chip)
        self.window.set_scope(self.folder)
        self.assertNotIn("berlin old.jpg", self.search(""))

    def test_the_explorer_bar_takes_over_no_walk_from_a_pinned_launcher(self) -> None:
        self.window.set_scope(self.folder)
        self.search("berlin")
        self.finish(TaskCategory.WALK)
        self.finish(TaskCategory.EXPLORER)
        self.assertEqual(self.search("*.jpg"), ["berlin old.jpg", "berlin.jpg"])
        self.window.present(
            text="*.jpg", scope=self.folder, near=(0, 0, 1000, 800), explorer_view=(11, 22)
        )
        opened: list = []
        self.session.open_requested.connect(lambda hit, _key: opened.append(hit))
        self.window.open_selected()  # Still shows the launcher's results, which must not open.
        self.assertEqual(self.finish(TaskCategory.EXPLORER), [])
        self.assertEqual(opened, [])
        self.assertIsNone(self.session.pending)

    def test_a_message_in_place_of_results_hides_the_walk_and_pauses_its_searches(self) -> None:
        self.window.set_scope(self.folder)
        self.search("berlin")
        self.window.query.setText('berlin in:"')
        self.session.run()
        self.assertFalse(self.messages.on_demand.isVisible())
        with patch.object(self.session, "run") as run:
            self.finish(TaskCategory.WALK)
        run.assert_not_called()
        self.assertFalse(self.messages.on_demand.isVisible())
        self.assertEqual(self.search("berlin"), ["berlin.jpg", "berlin old.jpg"])
        self.assertEqual(self.tasks.count(TaskCategory.WALK), 1)

    def test_opening_a_vanished_result_adds_nothing_to_the_catalog(self) -> None:
        self.window.set_scope(self.folder)
        self.search("berlin old")
        self.finish(TaskCategory.WALK)
        (self.folder / "out" / "old" / "berlin old.jpg").unlink()
        self.finish(TaskCategory.EXPLORER)
        with patch.object(self.indexing, "request_folder") as scan:
            self.window.open_selected()
        scan.assert_not_called()
        self.launch.assert_not_called()
        self.assertEqual(self.messages.status.text(), "berlin old.jpg no longer exists.")

    def test_the_best_match_stays_selected_until_the_user_moves_on(self) -> None:
        only = FolderOnly(self.folder, FolderOnlyReason.EXCLUDED)
        self.show_file_result("b.txt")
        hit = self.window.selected_hit()
        better = replace(hit, item=replace(hit.item, path=self.root / "a.txt"))

        def show(hits: list, scanned: int) -> Path:
            walk = WalkProgress(scanned)
            self.window.set_results(hits, 1, folder_only=only, walk=walk)
            return self.window.selected_hit().item.path

        show([hit], 1)
        self.assertEqual(show([better, hit], 2), better.item.path)
        self.window.results.setCurrentRow(1)
        self.assertEqual(show([better, better, hit], 3), hit.item.path)

    def test_the_bar_tells_what_a_limited_walk_left_unread(self) -> None:
        self.controller.settings = replace(self.controller.settings, on_demand_max_entries=4)
        self.window.set_scope(self.folder)
        self.search("zzz")
        self.finish(TaskCategory.WALK)
        self.assertEqual(self.messages.on_demand.text(), "On-demand search  ·  stopped at 4")
        self.finish(TaskCategory.EXPLORER)
        for text in (self.messages.empty.text(), self.messages.on_demand.toolTip()):
            self.assertIn("Only the first 4 entries were read", text)

    def test_kept_results_show_at_once_while_the_folder_is_read_again(self) -> None:
        self.assertTrue(self.controller.settings.on_demand_keep)
        self.window.set_scope(self.folder)
        self.search("berlin")
        self.finish(TaskCategory.WALK)
        self.finish(TaskCategory.EXPLORER)
        self.window.hide()
        self.assertIsNone(self.session.on_demand.walk)

        make_files(self.folder, "out/berlin new.jpg")
        self.window.present(scope=self.folder)
        self.assertEqual(self.search("berlin"), ["berlin.jpg", "berlin old.jpg"])
        self.assertEqual(self.messages.on_demand.text(), "On-demand search  ·  3 kept, updating…")
        self.finish(TaskCategory.WALK)
        self.assertEqual(len(self.finish(TaskCategory.EXPLORER)), 3)
        self.assertEqual(self.messages.on_demand.text(), "On-demand search  ·  7 scanned")

        # Closing the bar meanwhile keeps the last whole reading.
        self.window.hide()
        self.window.present(scope=self.folder)
        self.assertEqual(len(self.search("berlin")), 3)
        self.window.hide()
        self.assertEqual(self.session.on_demand.kept[self.folder].progress.found, 4)
        self.session.refresh(settings_changed=True)
        self.assertEqual(self.session.on_demand.kept, {})

    def test_a_content_search_reads_no_files_of_kept_entries(self) -> None:
        if native_availability().module is None:
            self.skipTest("Content searches need the Rust engine")
        engine = patch.dict(os.environ, WINLAUNCHER_SEARCH_ENGINE="native")
        engine.start()
        self.addCleanup(engine.stop)
        for name in ("trip.txt", "old/trip old.txt"):
            (self.folder / "out" / name).write_text("harbour", encoding="utf-8")
        self.window.set_scope(self.folder)
        self.search("contains:harbour")
        self.finish(TaskCategory.WALK)
        self.assertEqual(len(self.finish(TaskCategory.EXPLORER)), 2)
        self.window.hide()

        (self.folder / "out" / "old" / ".nobackup").touch()
        self.window.present(scope=self.folder)
        for _ in ("before the folder is read again", "meanwhile"):
            self.assertEqual(self.search("contains:harbour"), [])
        self.finish(TaskCategory.WALK)
        self.assertEqual(self.finish(TaskCategory.EXPLORER), ["trip.txt"])

    def test_an_unreachable_folder_is_not_read_again_and_stays_kept(self) -> None:
        self.window.set_scope(self.folder)
        self.search("berlin")
        self.finish(TaskCategory.WALK)
        self.finish(TaskCategory.EXPLORER)
        self.window.hide()
        walks = self.tasks.count(TaskCategory.WALK)
        with patch(
            "winlauncher.search.service.storage.drive_state",
            return_value=storage.DriveState.UNRESPONSIVE,
        ):
            self.window.present(scope=self.folder)
            with self.assertRaises(storage.DriveUnavailable):
                self.search("berlin")
        self.assertEqual(self.tasks.count(TaskCategory.WALK), walks)
        self.assertEqual(self.session.on_demand.kept[self.folder].progress.found, 3)

    def test_the_footer_explains_why_the_folder_is_read_now(self) -> None:
        self.window.set_scope(self.folder)
        self.search("berlin")
        self.finish(TaskCategory.WALK)
        self.window.hide()
        (self.folder / ".nobackup").unlink()
        self.window.present(scope=self.folder)
        self.assertEqual(len(self.search("berlin")), 2)
        self.assertNotIn("excluded", self.messages.on_demand.toolTip())

    def test_nothing_is_kept_of_a_folder_without_entries_below(self) -> None:
        self.window.set_scope(self.folder / "out" / "old")
        self.search("berlin")
        self.finish(TaskCategory.WALK)
        self.assertEqual(self.session.on_demand.kept, {})

    def test_all_that_is_kept_stays_within_one_searchs_limit(self) -> None:
        settings = replace(self.controller.settings, on_demand_keep=True, on_demand_max_entries=6)
        folders = [self.folder, self.root / "second", self.root / "third"]
        for folder in folders[1:]:
            make_files(folder, "a/1.txt", "a/2.txt")
        on_demand = self.session.on_demand
        kept = []
        for folder in folders:  # They hold 3, 2 and 2 entries in subfolders.
            on_demand.start(FolderOnly(folder, FolderOnlyReason.NOT_INDEXED), settings)
            self.tasks.finish(TaskCategory.WALK)
            kept.append(list(on_demand.kept))
        self.assertEqual(kept, [folders[:1], folders[:2], folders[1:]])

    def test_without_keeping_a_closed_bar_forgets_what_was_read(self) -> None:
        self.controller.settings = replace(self.controller.settings, on_demand_keep=False)
        self.window.set_scope(self.folder)
        self.search("berlin")
        self.finish(TaskCategory.WALK)
        self.assertEqual(len(self.finish(TaskCategory.EXPLORER)), 2)
        self.window.hide()
        self.assertEqual(self.session.on_demand.kept, {})
        self.window.present(scope=self.folder)
        self.assertEqual(self.search("berlin"), [])

    def test_turned_off_the_folder_alone_is_searched(self) -> None:
        self.controller.settings = replace(self.controller.settings, on_demand_search=False)
        self.window.set_scope(self.folder)
        self.assertEqual(self.search("berlin"), [])
        self.assertIn("subfolders are not searched", self.messages.empty.text())
        self.assertEqual(self.tasks.count(TaskCategory.WALK), 0)
        self.assertFalse(self.messages.on_demand.isVisible())


if __name__ == "__main__":
    unittest.main()
