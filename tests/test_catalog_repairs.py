"""Test catalog repairs."""

from __future__ import annotations

import os
import threading
import unittest
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from catalog_support import CatalogTest

from winlauncher.catalog import long_paths
from winlauncher.catalog.exclusions import ExclusionPolicy
from winlauncher.catalog.indexer import CatalogIndexer
from winlauncher.catalog.model import (
    PROJECT_ATTRIBUTE,
    CatalogSource,
    FolderDepth,
    is_within,
    path_key,
)
from winlauncher.catalog.priority import NamePriority
from winlauncher.catalog.store import CatalogStore
from winlauncher.search.service import SearchService
from winlauncher.settings import PROJECT_RANKING


class CatalogRepairTest(CatalogTest):
    def test_marker_prunes_directory_and_subtree_from_storage(self):
        visible = self.file("visible.txt")
        self.file("private/.nobackup", "")
        self.file("private/nested/secret.txt")
        self.file("other/.no-backup", "")
        self.file("other/secret.txt")
        self.scan()
        with self.store.connect() as connection:
            paths = [row[0] for row in connection.execute("SELECT path FROM entries")]
        # The configured folder itself is an entry, too.
        self.assertEqual(paths, [str(self.root), str(visible)])

    def test_a_kept_marked_folder_is_found_but_its_contents_are_not(self):
        settings = replace(self.settings, keep_marked_folders=True)
        self.file("private/.nobackup", "")
        self.file("private/secret.txt")
        self.file("private/nested/hidden.txt")
        self.indexer.scan(settings)
        with self.store.connect() as connection:
            paths = {row[0] for row in connection.execute("SELECT path FROM entries")}
        self.assertEqual(paths, {str(self.root), str(self.root / "private")})
        self.assertEqual(
            [hit.item.path for hit in self.hits("private", settings)], [self.root / "private"]
        )
        self.assertFalse(self.hits("secret", settings))
        # The marker appears after the scan: the folder's refresh keeps the folder itself.
        self.file("public/report.txt")
        self.indexer.scan(settings)
        self.file("public/.nobackup", "")
        self.indexer.scan(settings, scope=self.root / "public")
        self.assertEqual(
            [hit.item.path for hit in self.hits("public", settings)], [self.root / "public"]
        )
        self.assertFalse(self.hits("report", settings))

    def test_new_marker_hides_old_results_and_subtree_refresh_removes_them(self):
        self.file("private/secret.txt")
        self.file("public.txt")
        self.scan()
        self.assertTrue(self.hits("secret"))
        self.file("private/.nobackup", "")
        self.assertFalse(self.hits("secret"))
        self.scan(scope=self.root / "private")
        with self.store.connect() as connection:
            paths = [row[0] for row in connection.execute("SELECT path FROM entries")]
        self.assertFalse(any("private" in path for path in paths))
        self.assertTrue(self.hits("public"))

    def test_default_exclusions_skip_caches_builds_and_environments(self):
        for generated in (
            ".ruff_cache/report.txt",
            ".mypy_cache/report.txt",
            "app/__pycache__/report.pyc",
            "app/build/report.txt",
            "app/dist/report.txt",
            "android/.gradle/report.txt",
            "pkg/winlauncher.egg-info/report.txt",
            "env/Lib/report.txt",
            "conda-env/Lib/report.txt",
        ):
            self.file(generated)
        self.file("env/pyvenv.cfg")
        (self.root / "conda-env/conda-meta").mkdir()
        kept = {self.file("buildings/report.txt"), self.file("Build Notes/report.txt")}
        self.scan()
        self.assertEqual({hit.item.path for hit in self.hits("report ext:txt")}, kept)

    def test_exclusion_uses_path_boundaries_and_markers_above_scan_root(self):
        policy = ExclusionPolicy(paths=(str(self.root / "cache"),))
        self.assertFalse(policy.allows(self.root / "cache/file.txt"))
        self.assertTrue(policy.allows(self.root / "cache-copy/file.txt"))
        self.assertFalse(is_within(self.root / "cache-copy", self.root / "cache"))
        (self.base / ".nobackup").write_text("")
        self.assertFalse(ExclusionPolicy().allows(self.root / "anything.txt"))

    def test_path_patterns_match_folder_levels_with_either_separator(self):
        def allows(pattern: str, path: str) -> bool:
            return ExclusionPolicy(patterns=(pattern,), markers=()).allows(Path(path))

        one_level = r"Projects\Android\*\build"
        self.assertFalse(allows(one_level, r"D:\Projects\Android\App\build\out\a.txt"))
        self.assertFalse(allows(one_level, r"E:\Work\projects\android\App\BUILD\a.txt"))
        self.assertTrue(allows(one_level, r"D:\Projects\Android\App\sub\build\a.txt"))
        self.assertTrue(allows(one_level, r"D:\Projects\Android\build\a.txt"))
        self.assertTrue(allows(one_level, r"D:\MyProjects\Android\App\build\a.txt"))
        any_depth = "Android/**/build"
        self.assertFalse(allows(any_depth, r"E:\Android\build\a.txt"))
        self.assertFalse(allows(any_depth, r"E:\Android\a\b\c\build\a.txt"))
        self.assertTrue(allows(any_depth, r"E:\Android\a\build2\a.txt"))
        anchored = "D:/Tools/x?z"
        self.assertFalse(allows(anchored, r"D:\Tools\xyz\a.txt"))
        self.assertTrue(allows(anchored, r"E:\Tools\xyz\a.txt"))
        self.assertTrue(allows(anchored, r"D:\Other\Tools\xyz\a.txt"))
        self.assertFalse(allows(r"\\server\share\[!a]*", r"\\server\share\bcd\a.txt"))
        self.assertTrue(allows(r"\\server\share\[!a]*", r"\\server\share\abc\a.txt"))
        # Like fnmatch, a reversed range matches nothing instead of breaking the scan.
        self.assertTrue(allows("Work/[z-a]", r"D:\Work\m\a.txt"))
        self.assertFalse(allows("Work/[!z-a]", r"D:\Work\m\a.txt"))
        self.assertFalse(allows("Work/[]x]", r"D:\Work\]\a.txt"))

    def test_progress_counts_excluded_entries_independently_of_staging(self):
        for number in range(5):
            self.file(f"{number}.skip")
        settings = replace(self.settings, excluded_patterns=("*.skip",))
        updates = []
        scandir = long_paths.scandir

        with patch("winlauncher.catalog.indexer.time") as clock:
            clock.perf_counter.return_value = 0.0
            clock.thread_time.return_value = 0.0

            @contextmanager
            def timed_listing(folder):
                with scandir(folder) as entries:
                    yield timed_entries(entries)

            def timed_entries(entries):
                for elapsed, entry in zip((0.05, 0.21, 0.25, 0.39, 0.42), entries, strict=True):
                    clock.perf_counter.return_value = elapsed
                    yield entry

            with patch.object(long_paths, "scandir", timed_listing):
                report = self.indexer.scan(settings, progress=updates.append)

        self.assertEqual(updates, [2, 5])
        self.assertEqual((report.entries, report.skipped), (1, 5))

    def test_full_scan_counts_disk_waits_towards_its_cpu_budget(self) -> None:
        for number in range(3):
            self.file(f"{number}.skip")
        settings = replace(self.settings, excluded_patterns=("*.skip",))
        cancel = threading.Event()

        with (
            patch("winlauncher.catalog.indexer.time") as clock,
            patch("winlauncher.catalog.indexer.PROGRESS_INTERVAL_SECONDS", 0),
            patch.object(cancel, "wait") as pause,
        ):
            clock.perf_counter.return_value = clock.thread_time.return_value = 0.0

            def advance_clock(visited: int) -> None:
                if visited == 1:
                    # Most of this interval went to disk I/O.
                    clock.perf_counter.return_value = 0.20
                    clock.thread_time.return_value = 0.03
                elif visited == 2:
                    pause.assert_not_called()
                    # The next 60 ms were all CPU work, even with no rows staged.
                    clock.perf_counter.return_value = 0.26
                    clock.thread_time.return_value = 0.09

            report = self.indexer.scan(settings, cancel=cancel, progress=advance_clock)

        self.assertEqual(report.skipped, 3)
        pause.assert_called_once()
        self.assertAlmostEqual(pause.call_args.args[0], 0.04)

    def test_cancellation_during_cpu_pause_preserves_catalog(self) -> None:
        self.file("original.txt")
        self.scan()
        self.file("new.txt")
        cancel = threading.Event()
        with (
            patch("winlauncher.catalog.indexer.time") as clock,
            patch("winlauncher.catalog.indexer.PROGRESS_INTERVAL_SECONDS", 0),
            patch.object(cancel, "wait", side_effect=lambda timeout: cancel.set()) as pause,
        ):
            clock.perf_counter.return_value = clock.thread_time.return_value = 0.0

            def advance_clock(visited: int) -> None:
                self.assertEqual(visited, 1)
                clock.perf_counter.return_value = clock.thread_time.return_value = 0.10

            report = self.indexer.scan(self.settings, cancel=cancel, progress=advance_clock)

        pause.assert_called_once()
        self.assertTrue(report.cancelled)
        self.assertEqual(set(self.indexed()), {".", "original.txt"})

    def test_listing_filters_patterns_before_building_paths_and_keeps_project_markers(self):
        self.file("Photos/Café/IMAGE.JPG")
        self.file("Photos/Café/keep.txt")
        self.file("Photos/Café/pyproject.toml")
        hidden = self.file("Photos/Café/explicit.txt")
        self.settings = replace(
            self.settings,
            excluded_patterns=("photos/**/cafe/*.jpg", "pyproject.toml"),
            excluded_paths=(str(hidden),),
        )
        with patch.object(long_paths, "ordinary_path", wraps=long_paths.ordinary_path) as paths:
            report = self.scan()
        self.assertEqual(report.skipped, 3)
        self.assertEqual(paths.call_count, 4)  # Two folders, keep.txt and the explicit exclusion.
        self.assertEqual(
            set(self.indexed()), {".", "Photos", "Photos/Café", "Photos/Café/keep.txt"}
        )
        with self.store.connect() as connection:
            marked = connection.execute(
                "SELECT path FROM entries WHERE attributes & ?", (PROJECT_ATTRIBUTE,)
            ).fetchall()
        self.assertEqual([row[0] for row in marked], [str(hidden.parent)])

    def test_cancelled_scan_preserves_entire_previous_snapshot(self):
        self.file("original.txt")
        self.scan()
        previous = self.store.count()
        for index in range(510):
            self.file(f"new-{index}.txt")
        cancel = threading.Event()

        def stop_after_batch(count):
            if count == 500:
                self.assertEqual(self.store.count(), previous)
                cancel.set()

        with patch("winlauncher.catalog.indexer.PROGRESS_INTERVAL_SECONDS", 0):
            report = self.indexer.scan(self.settings, cancel=cancel, progress=stop_after_batch)
        self.assertTrue(report.cancelled)
        self.assertEqual(self.store.count(), previous)
        self.assertFalse(self.hits("new-"))
        self.assertTrue(self.hits("original"))

    def test_cancellation_during_final_staging_prevents_publication(self):
        self.file("new.txt")
        cancel = threading.Event()
        stage = self.store.stage

        def cancel_after_write(connection, rows):
            stage(connection, rows)
            cancel.set()

        with patch.object(self.store, "stage", cancel_after_write):
            report = self.indexer.scan(self.settings, cancel=cancel)
        self.assertTrue(report.cancelled)
        self.assertEqual(self.store.count(), 0)

    def test_pre_cancelled_empty_scan_cannot_erase_catalog(self):
        self.file("original.txt")
        self.scan()
        cancel = threading.Event()
        cancel.set()
        report = self.indexer.scan(replace(self.settings, roots=()), cancel=cancel)
        self.assertTrue(report.cancelled)
        self.assertEqual(self.store.count(), 2)  # The configured folder and its file.

    def test_unavailable_root_preserves_previous_snapshot(self):
        self.file("original.txt")
        self.scan()
        with patch(
            "winlauncher.catalog.indexer.os.scandir", side_effect=PermissionError("unavailable")
        ):
            report = self.indexer.scan(self.settings)
        self.assertTrue(report.errors)
        self.assertEqual(self.store.count(), 2)  # The configured folder and its file.

    def test_renames_and_deletions_reconcile_without_losing_usage(self):
        path = self.file("project/report.txt")
        keep = self.file("other/keep.txt")
        self.scan()
        self.store.record_launch(keep, "keep")
        path.rename(path.with_name("renamed.txt"))
        self.scan(scope=path.parent)
        self.assertFalse(self.hits("name:report type:file"))
        self.assertTrue(self.hits("name:renamed"))
        self.assertEqual(self.hits("keep")[0].item.launches, 1)

    def test_default_link_and_office_exclusions_hide_old_rows_and_prune_on_refresh(self):
        links = {
            self.file("Report Tool.lnk"),
            self.file("work/Report.LNK"),
            self.file("~$Report.docx"),
        }
        kept = self.file("Report.txt")
        self.settings = replace(
            self.settings,
            excluded_patterns=tuple(
                p for p in self.settings.excluded_patterns if p not in ("*.lnk", "~$*")
            ),
        )
        self.scan()
        self.assertEqual({hit.item.path for hit in self.hits("report")}, links | {kept})
        self.settings = replace(
            self.settings, excluded_patterns=(*self.settings.excluded_patterns, "*.lnk", "~$*")
        )
        self.assertEqual([hit.item.path for hit in self.hits("report")], [kept])
        self.scan()
        with self.store.connect() as connection:
            paths = {Path(row[0]) for row in connection.execute("SELECT path FROM entries")}
        self.assertTrue(links.isdisjoint(paths))
        self.assertIn(kept, paths)

    def test_scoped_refresh_retains_owner_when_full_root_later_fails(self):
        self.file("nested/report.txt")
        self.scan()
        self.scan(scope=self.root / "nested")
        with self.store.connect() as connection:
            owners = {row[0] for row in connection.execute("SELECT root FROM entries")}
        self.assertEqual(owners, {CatalogSource(self.root).id})
        previous = self.store.count()
        with patch(
            "winlauncher.catalog.indexer.os.scandir", side_effect=PermissionError("offline")
        ):
            report = self.indexer.scan(self.settings)
        self.assertTrue(report.errors)
        self.assertEqual(self.store.count(), previous)
        self.assertTrue(self.hits("report"))

    def test_unreadable_subtree_preserves_only_failed_paths(self):
        locked = self.file("locked/keep.txt")
        removed = self.file("remove.txt")
        self.scan()
        removed.unlink()
        scan = os.scandir

        def readable_only(path):
            if Path(path) == locked.parent:
                raise PermissionError("locked fixture")
            return scan(path)

        with patch("winlauncher.catalog.indexer.os.scandir", side_effect=readable_only):
            report = self.indexer.scan(self.settings)
        self.assertTrue(report.errors)
        self.assertTrue(self.hits("keep"))
        self.assertFalse(self.hits("remove"))

    def test_marker_probe_failure_preserves_catalog_but_search_fails_closed(self):
        self.file("report.txt")
        self.scan()
        previous = self.store.count()
        stat = long_paths.stat

        def available_only(path):
            if Path(path) == self.root / ".nobackup":
                raise PermissionError("marker unavailable")
            return stat(path)

        with patch.object(long_paths, "stat", available_only):
            report = self.indexer.scan(self.settings)
            self.assertTrue(report.errors)
            self.assertEqual(self.store.count(), previous)
            self.assertFalse(self.hits("report"))
        self.assertTrue(self.hits("report"))

    def test_scoped_scan_cannot_resurrect_ignored_ancestor(self):
        self.file("build/obj/output.txt")
        self.settings = replace(
            self.settings, name_priorities=(NamePriority("^build$", 0, "ignored", files=False),)
        )
        self.scan()
        self.scan(scope=self.root / "build/obj")
        self.assertFalse(self.hits("output"))

    def test_scoped_application_repair_keeps_apps_only_mode(self):
        app = self.file("Programs/Nested/Editor.exe")
        self.file("Programs/Nested/desktop.ini")
        settings = replace(self.settings, roots=(), index_apps=True)
        self.indexer.scan(settings, application_roots=(self.root / "Programs",))
        self.indexer.scan(settings, scope=app.parent, application_roots=(self.root / "Programs",))
        self.assertEqual(self.store.count(), 1)
        self.assertEqual(self.hits("editor", settings)[0].item.path, app)

    def indexed(self) -> dict[str, str]:
        """Each catalog path, relative to the test library, with its source."""
        with self.store.connect() as connection:
            rows = connection.execute("SELECT path, root FROM entries").fetchall()
        return {Path(path).relative_to(self.root).as_posix(): source for path, source in rows}

    def limited(self, levels: int, *inner: str) -> None:
        """The library listed `levels` deep, and `inner` folders as search folders in full."""
        roots = (str(self.root), *(str(self.root / folder) for folder in inner))
        depths = (FolderDepth(str(self.root), levels),)
        self.settings = replace(self.settings, roots=roots, folder_depths=depths)

    def test_a_search_folder_is_listed_only_as_deep_as_its_depth(self):
        self.file("Python/tinder_cli/README.md")
        self.file("Python/tinder_cli/src/tinder/api.py")
        self.limited(3)
        self.scan()
        self.assertEqual(
            sorted(self.indexed()),
            [".", "Python", "Python/tinder_cli", "Python/tinder_cli/README.md",
             "Python/tinder_cli/src"],
        )  # fmt: skip

    def test_a_folder_inside_reaches_deeper_and_keeps_its_own_rows(self):
        theme = self.file("TFB/DupProFiles/site/wp-content/themes/child/style.css")
        self.file("TFB/DupProFiles/site/wp-content/plugins/big/plugin.php")
        self.limited(2, "TFB/DupProFiles/site/wp-content/themes/child")
        self.scan()
        indexed = self.indexed()
        self.assertIn("TFB/DupProFiles", indexed)
        self.assertNotIn("TFB/DupProFiles/site", indexed)
        relative = theme.relative_to(self.root).as_posix()
        self.assertTrue(indexed[relative].endswith("THEMES/CHILD/"))
        self.assertNotIn("TFB/DupProFiles/site/wp-content/plugins/big/plugin.php", indexed)
        self.scan()  # A second full scan keeps the inner rows with their own source.
        self.assertEqual(self.indexed(), indexed)
        for folder in (self.root, self.root / "TFB/DupProFiles"):
            self.scan(scope=folder)
            self.assertEqual(self.indexed(), indexed)

    def test_changes_below_the_depth_stay_out(self):
        self.limited(2)
        self.file("Python/tinder_cli/README.md")
        self.scan()
        deep = self.file("Python/tinder_cli/src/new.py")
        self.indexer.refresh_files(self.settings, [deep])
        self.scan(scope=self.root / "Python/tinder_cli/src")
        self.scan(scope=self.root / "Python")
        self.assertEqual(sorted(self.indexed()), [".", "Python", "Python/tinder_cli"])

    def test_a_smaller_depth_removes_what_was_listed_deeper(self):
        self.file("Python/tinder_cli/src/api.py")
        self.scan()
        self.assertIn("Python/tinder_cli/src/api.py", self.indexed())
        self.limited(1)
        self.scan()
        self.assertEqual(sorted(self.indexed()), [".", "Python"])

    def test_a_limited_folder_still_covers_folders_it_reaches(self):
        outer = CatalogSource(self.root, depth=3)
        self.assertTrue(outer.covers(CatalogSource(self.root / "a", depth=2)))
        self.assertFalse(outer.covers(CatalogSource(self.root / "a", depth=3)))
        self.assertFalse(outer.covers(CatalogSource(self.root / "a")))
        self.assertTrue(CatalogSource(self.root).covers(CatalogSource(self.root / "a", depth=1)))

    def project(self) -> None:
        """A code project in the library, with a source folder and a top-level readme."""
        self.file("Python/tinder_cli/pyproject.toml")
        self.file("Python/tinder_cli/README.md")
        self.file("Python/tinder_cli/src/tinder/api.py")
        self.file("Notes/ideas/deep/plan.txt")  # No project: listed in full.

    def test_projects_are_listed_in_full_unless_switched_to_their_top_level(self):
        self.project()
        self.scan()
        self.assertIn("Python/tinder_cli/src/tinder/api.py", self.indexed())
        self.settings = replace(self.settings, code_projects_top_level=True)
        self.scan()
        indexed = self.indexed()
        self.assertIn("Python/tinder_cli/README.md", indexed)
        self.assertIn("Python/tinder_cli/src", indexed)
        self.assertNotIn("Python/tinder_cli/src/tinder", indexed)
        self.assertIn("Notes/ideas/deep/plan.txt", indexed)

    def test_a_project_chosen_as_search_folder_is_listed_in_full(self):
        self.project()
        project = self.root / "Python/tinder_cli"
        self.settings = replace(self.settings, roots=(str(project),), code_projects_top_level=True)
        self.scan()
        with self.store.connect() as connection:
            paths = {Path(row[0]) for row in connection.execute("SELECT path FROM entries")}
        self.assertIn(project / "src/tinder/api.py", paths)

    def test_changes_inside_a_projects_subfolders_stay_out(self):
        self.project()
        self.settings = replace(self.settings, code_projects_top_level=True)
        self.scan()
        deep = self.file("Python/tinder_cli/src/new.py")
        top = self.file("Python/tinder_cli/CHANGELOG.md")
        self.indexer.refresh_files(self.settings, [deep, top])
        self.scan(scope=self.root / "Python/tinder_cli/src")
        self.scan(scope=self.root / "Python/tinder_cli/src/tinder")
        indexed = self.indexed()
        self.assertIn("Python/tinder_cli/CHANGELOG.md", indexed)
        self.assertIn("Python/tinder_cli/src", indexed)
        self.assertNotIn("Python/tinder_cli/src/new.py", indexed)
        self.assertNotIn("Python/tinder_cli/src/tinder", indexed)

    def test_projects_are_marked_and_may_rank_first(self):
        self.project()
        self.file("Python/tinder_notes/readme.txt")  # Same name, but no project.
        self.scan()
        with self.store.connect() as connection:
            marked = {
                Path(row[0]).relative_to(self.root).as_posix()
                for row in connection.execute("SELECT path, attributes FROM entries")
                if row[1] & PROJECT_ATTRIBUTE
            }
        self.assertEqual(marked, {"Python/tinder_cli"})
        ranked = replace(self.settings, rank_code_projects=True)
        first = self.hits("tinder", ranked)[0].item.path
        self.assertEqual(first, self.root / "Python/tinder_cli")
        self.assertIn(PROJECT_RANKING, ranked.priorities().attributes)
        self.assertNotIn(PROJECT_RANKING, self.settings.priorities().attributes)

    def test_parent_scope_preserves_ownership_and_mode_of_nested_sources(self):
        path = self.file("docs/report.txt")
        app = self.file("Programs/Editor.exe")
        self.file("Programs/desktop.ini")
        settings = replace(self.settings, roots=(str(path.parent),), index_apps=True)
        apps = (app.parent,)
        self.indexer.scan(settings, application_roots=apps)
        with self.store.connect() as connection:
            previous = {
                row["path"]: row["root"]
                for row in connection.execute("SELECT path,root FROM entries")
            }
        self.indexer.scan(settings, scope=self.root, application_roots=apps)
        with self.store.connect() as connection:
            current = {
                row["path"]: row["root"]
                for row in connection.execute("SELECT path,root FROM entries")
            }
        self.assertEqual(current, previous)

    def test_an_explorer_folder_outside_the_sources_is_scanned_only_so_far(self):
        for index in range(30):
            self.file(f"outside/{index:02d}/report-{index:02d}.txt")
        docs = self.file("outside/docs/kept.txt")
        settings = replace(self.settings, roots=(str(docs.parent),))
        self.indexer.scan(settings)
        with patch("winlauncher.catalog.indexer.OUTSIDE_SCOPE_ENTRY_LIMIT", 10):
            report = self.indexer.scan(settings, scope=self.root / "outside")
        self.assertFalse(report.cancelled)
        self.assertEqual(report.entries + report.skipped, 10)
        # The search folder inside, which the scan may not have reached, keeps its rows.
        self.assertEqual([hit.item.path for hit in self.hits("kept", settings)], [docs])

    def test_excluded_entries_consume_the_explorer_scan_budget(self):
        for number in range(5):
            self.file(f"outside/{number}.skip")
        settings = replace(self.settings, roots=(), excluded_patterns=("*.skip",))
        with patch("winlauncher.catalog.indexer.OUTSIDE_SCOPE_ENTRY_LIMIT", 2):
            report = self.indexer.scan(settings, scope=self.root / "outside")
        self.assertEqual((report.entries, report.skipped), (0, 2))

    def test_an_explorer_folder_on_the_network_is_not_scanned_unless_allowed(self):
        self.file("share/sub/report.txt")
        scope = self.root / "share"
        settings = replace(self.settings, roots=())
        with patch("winlauncher.catalog.storage.is_network_path", return_value=True):
            self.indexer.scan(settings, scope=scope)
            self.assertFalse(self.hits("report", settings))
            self.indexer.scan(replace(settings, explorer_scan_network=True), scope=scope)
            self.assertTrue(self.hits("report", settings))

    def test_a_search_folder_on_the_network_is_still_repaired(self):
        self.file("sub/report.txt")
        self.scan()
        self.file("sub/later.txt")
        with patch("winlauncher.catalog.storage.is_network_path", return_value=True):
            self.scan(scope=self.root / "sub")
        self.assertTrue(self.hits("later"))

    @unittest.skipUnless(os.name == "nt", "Windows directory junctions")
    def test_explicit_junction_root_is_followed_but_nested_junctions_are_not(self):
        import _winapi

        self.file("sub/report.txt")
        linked = self.base / "linked"
        _winapi.CreateJunction(str(self.root), str(linked))
        self.addCleanup(linked.rmdir)
        self.settings = replace(self.settings, roots=(str(linked),))
        self.scan()
        self.assertEqual(self.hits("report")[0].item.path, linked / "sub/report.txt")
        # The configured folder itself is an entry, besides sub and report.txt.
        self.assertEqual(self.hits("linked")[0].item.path, linked)
        self.scan(scope=linked / "sub")
        self.assertEqual(self.store.count(), 3)
        nested = self.root / "sub/loop"
        _winapi.CreateJunction(str(self.root), str(nested))
        self.addCleanup(nested.rmdir)
        self.scan()
        self.assertEqual(self.store.count(), 3)
        self.scan(scope=linked)  # A repair of the root itself keeps exactly one row for it.
        self.assertEqual(self.store.count(), 3)

    def test_windows_path_spelling_preserves_usage_without_unicode_aliasing(self):
        path = self.file("Mixed/Report.txt")
        self.settings = replace(self.settings, roots=(str(self.root), str(path.parent).upper()))
        self.scan()
        self.store.set_favorite(Path(str(path).upper()), True)
        self.store.record_launch(Path(str(path).upper()), "report")
        self.scan(scope=Path(str(path.parent).upper()))
        hits = self.hits("report")
        self.assertEqual(len(hits), 1)
        self.assertTrue(hits[0].item.pinned)
        self.assertEqual(hits[0].item.query_launches, 1)
        self.assertNotEqual(path_key(self.root / "Straße"), path_key(self.root / "Strasse"))
        self.assertNotEqual(path_key(self.root / "Café"), path_key(self.root / "Cafe\u0301"))

    def test_legacy_identity_migration_keeps_usage_favorites_and_search_index(self):
        for version in (1, 2):
            with self.subTest(version=version):
                self._assert_legacy_migration(version)

    def _assert_legacy_migration(self, version):
        self.store = CatalogStore(self.base / f"legacy-{version}.sqlite3")
        self.indexer = CatalogIndexer(self.store)
        path = self.file("Report.txt")
        self.scan()
        with self.store.connect() as connection:
            for table in ("usage", "query_usage", "favorites"):
                connection.execute(f"ALTER TABLE {table} RENAME COLUMN path_key TO path")
            connection.execute("INSERT INTO usage VALUES(?,2,100)", (str(path),))
            connection.execute("INSERT INTO usage VALUES(?,3,200)", (str(path).upper(),))
            connection.execute("INSERT INTO query_usage VALUES('report',?,2)", (str(path),))
            connection.execute("INSERT INTO favorites VALUES(?)", (str(path).upper(),))
            connection.execute("DROP INDEX entries_scope")
            connection.execute("CREATE INDEX entries_scope ON entries(path_key)")
            connection.execute(
                "UPDATE entries SET root=?,path_key=?",
                ("files:" + str(self.root).lower().replace("\\", "/") + "/", str(path).lower()),
            )
            if version == 1:
                connection.execute("ALTER TABLE entries DROP COLUMN attributes")
            connection.execute(f"PRAGMA user_version={version}")
        self.store = CatalogStore(self.store.path)
        self.search = SearchService(self.store)
        hit = self.hits("report")[0]
        self.assertEqual(hit.item.launches, 5)
        self.assertEqual(hit.item.query_launches, 2)
        self.assertTrue(hit.item.pinned)
        self.scan()
        self.assertEqual(self.store.count(), 2)  # The configured folder and the report.

    def test_file_refresh_updates_metadata_without_scanning_neighbors(self):
        changed = self.file("nested/report.txt", "old")
        untouched = self.file("other/keep.txt")
        self.scan()
        changed.write_text("updated content", encoding="utf8")
        with patch(
            "winlauncher.catalog.indexer.os.scandir", side_effect=AssertionError("Recursive scan")
        ):
            report = self.indexer.refresh_files(self.settings, (changed,))
        self.assertFalse(report.errors)
        self.assertEqual(self.hits("report")[0].item.size, len("updated content"))
        self.assertEqual(self.hits("keep")[0].item.path, untouched)
        self.store.set_favorite(changed, True)
        changed.unlink()
        self.indexer.refresh_files(self.settings, (changed,))
        self.assertFalse(self.hits("report"))
        self.assertTrue(self.hits("keep"))

    def test_file_refresh_preserves_failed_path_and_honors_ancestor_rules(self):
        path = self.file("private/report.txt")
        self.scan()
        lstat = long_paths.lstat

        def unavailable(candidate):
            if Path(candidate) == path:
                raise PermissionError("fixture")
            return lstat(candidate)

        with patch.object(long_paths, "lstat", unavailable):
            report = self.indexer.refresh_files(self.settings, (path,))
        self.assertTrue(report.errors)
        self.assertTrue(self.hits("report"))
        settings = replace(
            self.settings,
            name_priorities=(
                NamePriority("private", search_priority="ignored", files=False, folders=True),
            ),
        )
        report = self.indexer.refresh_files(settings, (path,))
        self.assertFalse(report.errors)
        self.assertFalse(self.hits("report"))
