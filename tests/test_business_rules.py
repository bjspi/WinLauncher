"""Test business rules."""

from __future__ import annotations

import os
import threading
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from catalog_support import CatalogTest

from winlauncher.catalog import long_paths
from winlauncher.catalog.model import (
    CatalogItem,
    CatalogSource,
    ItemKind,
)
from winlauncher.catalog.priority import (
    AttributePriority,
    ExtensionPriority,
    FolderPriority,
    NamePriority,
    PriorityPolicy,
    SearchPriority,
)
from winlauncher.search.candidates import Candidate
from winlauncher.search.matching import FuzzyLayout, fuzzy_score
from winlauncher.search.query import MatchMode
from winlauncher.search.query_parser import parse_query
from winlauncher.search.ranking import rank
from winlauncher.settings import SettingsFile


class SearchRulesTest(CatalogTest):
    def test_exact_prefix_word_and_fuzzy_match_quality(self):
        query = parse_query("report")
        items = [
            CatalogItem(self.root / name, ItemKind.FILE)
            for name in ("report.txt", "report-final.txt", "annual report.txt", "rare-export.txt")
        ]
        scores = [rank(item, query).score for item in items]
        self.assertGreater(scores[0], scores[1])
        self.assertGreater(scores[1], scores[2])
        self.assertGreater(fuzzy_score("abc", "abc.txt"), fuzzy_score("abc", "a___b___c.txt"))
        self.assertIsNone(fuzzy_score("zz", "report.txt"))

    def test_fuzzy_scores_the_same_with_a_kept_layout_and_for_any_alphabet(self):
        """Plugin items keep each name's layout; ASCII names take a faster path."""
        names = (
            "TKT5G1P-3074 sleep mode",
            "VisualStudioCode.exe",
            "a_b-c d",
            "Löhne Übersicht",
        )
        for name in names:
            layout = FuzzyLayout.of(name)
            for term in ("sl", "tkt", "vsc", "abc", "cd", "lohne", "ub", "zz"):
                self.assertEqual(fuzzy_score(term, name, layout), fuzzy_score(term, name))
        for term, name, matches in (
            ("bdg", "Budget Report.txt", True),
            ("ssc", "StraßeCode", True),
            ("ba", "ab", False),
            ("aa", "a", False),
            ("", "name", False),
        ):
            with self.subTest(term=term, name=name):
                score = fuzzy_score(term, name)
                self.assertEqual(score is not None, matches)
                self.assertEqual(fuzzy_score(term, name, FuzzyLayout.of(name)), score)

    def test_abbreviations_camel_case_and_keyword_mode(self):
        self.file("VisualStudioCode.exe")
        self.file("Visual Studio Code.url")
        self.scan()
        self.assertEqual(len(self.hits("vsc")), 2)
        self.assertFalse(self.hits("vsc match:keyword"))
        self.assertEqual(parse_query("match:keyword").match_mode, MatchMode.KEYWORD)

    def test_learning_favorites_and_folder_boost_change_order(self):
        first = self.file("a/Report.txt")
        second = self.file("b/Report.txt")
        self.scan()
        self.assertEqual(self.hits("report")[0].item.path, first)
        self.store.record_launch(second, "report")
        self.assertEqual(self.hits("report")[0].item.path, second)
        self.store.set_favorite(first, True)
        self.assertEqual(self.hits("report")[0].item.path, first)
        settings = replace(
            self.settings, folder_priorities=(FolderPriority(str(second.parent), 100),)
        )
        self.assertEqual(self.hits("report", settings)[0].item.path, second)

    def test_search_class_is_separate_from_numeric_sort_boost(self):
        self.file("Report.txt")
        self.file("Report.bak")
        self.settings = replace(
            self.settings, extension_priorities=(ExtensionPriority("bak", 100, "low"),)
        )
        self.scan()
        hits = self.hits("report")
        self.assertEqual([hit.item.path.suffix for hit in hits], [".txt"])
        hits = self.hits("report low:true")
        self.assertEqual([hit.item.path.suffix for hit in hits], [".txt", ".bak"])
        (self.root / "Report.txt").unlink()
        self.scan()
        self.assertTrue(self.hits("report")[0].low_priority)

    def test_ignored_rules_win_over_favorites_and_high_priority(self):
        path = self.file("secret.txt")
        self.scan()
        self.store.set_favorite(path, True)
        self.settings = replace(
            self.settings,
            name_priorities=(NamePriority("secret", 100, "ignored"),),
            folder_priorities=(FolderPriority(str(self.root), 100, "high"),),
        )
        self.assertFalse(self.hits("secret"))
        self.scan()
        with self.store.connect() as connection:
            paths = [row[0] for row in connection.execute("SELECT path FROM entries")]
        self.assertEqual(paths, [str(self.root)])  # Only the configured folder itself.

    def test_ignored_start_menu_folder_prunes_application_descendants(self):
        self.file("Hidden Apps/Secret.exe")
        visible = self.file("Visible.exe")
        settings = replace(
            self.settings,
            roots=(),
            index_apps=True,
            name_priorities=(NamePriority("^Hidden Apps$", 0, "ignored", files=False),),
        )
        report = self.indexer.scan(settings, application_roots=(self.root,))
        self.assertFalse(report.errors)
        hits = self.search.search(parse_query("ext:exe"), settings)
        self.assertEqual([hit.item.path for hit in hits], [visible])

    def test_start_menu_shortcuts_survive_the_default_lnk_exclusion(self):
        start_menu = self.base / "Start Menu"
        shortcut = start_menu / "Programs" / "Editor.lnk"
        shortcut.parent.mkdir(parents=True)
        shortcut.write_text("shortcut", encoding="utf-8")
        self.file("Editor notes.lnk")
        settings = replace(self.settings, index_apps=True)
        self.assertIn("*.lnk", settings.excluded_patterns)
        report = self.indexer.scan(settings, application_roots=(start_menu,))
        self.assertFalse(report.errors)
        for engine in ("python", "auto"):
            with (
                self.subTest(engine=engine),
                patch.dict(os.environ, WINLAUNCHER_SEARCH_ENGINE=engine),
            ):
                hits = self.search.search(parse_query("editor"), settings)
                self.assertEqual([hit.item.path for hit in hits], [shortcut])

    def test_attribute_priority_and_most_specific_folder_rule(self):
        item = CatalogItem(self.root / "nested/file.txt", ItemKind.FILE, attributes=2)
        policy = PriorityPolicy(
            folders=(FolderPriority(str(self.root), 30), FolderPriority(str(item.path.parent), 5)),
            attributes=(AttributePriority(2, -10, "low"),),
        )
        decision = policy.evaluate(item)
        self.assertEqual(decision.boost, -5)
        self.assertEqual(decision.search, SearchPriority.LOW)

    def test_low_rule_is_not_undone_by_a_high_rule(self):
        item = CatalogItem(self.root / "report.bak", ItemKind.FILE)
        policy = PriorityPolicy(
            folders=(FolderPriority(str(self.root), 50, "high"),),
            extensions=(ExtensionPriority("bak", 100, "low"),),
        )
        self.assertEqual(policy.evaluate(item).search, SearchPriority.LOW)

    def test_combined_and_text_only_scoring_have_distinct_order(self):
        exact = self.file("report.txt")
        boosted = self.file("preferred/Annual Report.txt")
        self.settings = replace(
            self.settings, folder_priorities=(FolderPriority(str(boosted.parent), 0, "high"),)
        )
        self.scan()
        self.assertEqual(self.hits("report")[0].item.path, boosted)
        self.assertEqual(self.hits("report score:match")[0].item.path, exact)

    def test_filename_only_search_ignores_parent_and_extension(self):
        self.file("report/document.txt")
        self.scan()
        self.assertFalse(self.hits("name:report type:file"))
        self.assertFalse(self.hits("name:txt match:keyword"))
        self.assertTrue(self.hits("name:document"))

    def test_search_cancellation_does_not_corrupt_store(self):
        self.file("report.txt")
        self.scan()
        cancel = threading.Event()
        cancel.set()
        self.assertEqual(
            self.search.search(parse_query("report"), self.settings, cancel=cancel), []
        )
        self.assertTrue(self.hits("report"))

    def test_fnmatch_patterns_use_filenames_and_combine_with_other_filters(self):
        names = (
            "report1.json",
            "reportA.json",
            "report[1].json",
            "report[.json",
            "100%_complete.json",
            "100xxcomplete.json",
            "report2.txt",
            "röport.json",
            "directory.json/other.txt",
            "deep/report3.json",
            "VisualStudioCode.exe",
        )
        paths = {name: self.file(name) for name in names}
        self.scan()
        for text, expected in (
            ('"*.json" type:file', {name for name in names if name.endswith(".json")}),
            ("report?.json", {"report1.json", "reportA.json", "report[.json", "deep/report3.json"}),
            ("report[0-9].json", {"report1.json", "deep/report3.json"}),
            ("report[!0-9].json", {"reportA.json", "report[.json"}),
            ("report[[]1].json", {"report[1].json"}),
            ("report[.json", {"report[.json"}),
            ("100%_*.json", {"100%_complete.json"}),
            ("r?port.json", {"röport.json"}),
            ("*.exe", {"VisualStudioCode.exe"}),
            (
                "*.json rpt size:>0b",
                {
                    "report1.json",
                    "reportA.json",
                    "report[1].json",
                    "report[.json",
                    "deep/report3.json",
                    "röport.json",
                },
            ),
            ("name:report[0-9]", {"report1.json", "report2.txt", "deep/report3.json"}),
            ("path:d* report[0-9].json", {"deep/report3.json"}),
            (
                "report* ![1]",
                {
                    "report1.json",
                    "reportA.json",
                    "report[.json",
                    "report2.txt",
                    "deep/report3.json",
                },
            ),
        ):
            with self.subTest(text=text):
                self.assertEqual(
                    {h.item.path for h in self.hits(text)}, {paths[name] for name in expected}
                )

    def test_extension_patterns_and_lists_match_whole_extensions(self):
        names = (
            "report.doc",
            "report.docx",
            "report.docm",
            "report.docxx",
            "report.txt",
            "image.JPG",
            "image.png",
            "image.xjpg",
            "sample.döc",
            "literal.100%_ext",
            "other.100xxext",
        )
        paths = {name: self.file(name) for name in names}
        self.scan()
        for text, expected in (
            # Extensions match with and without accents.
            ("ext:doc,docx", {"report.doc", "report.docx", "sample.döc"}),
            ("ext:(doc,docx)", {"report.doc", "report.docx", "sample.döc"}),
            ("ext:döc", {"report.doc", "sample.döc"}),
            (
                "ext:doc*",
                {"report.doc", "report.docx", "report.docm", "report.docxx", "sample.döc"},
            ),
            ("ext:doc?", {"report.docx", "report.docm"}),
            ("ext:doc[!x]", {"report.docm"}),
            ("ext:d?c", {"report.doc", "sample.döc"}),
            ("ext:(jpg, png)", {"image.JPG", "image.png"}),
            ("ext:(doc?,p*)", {"report.docx", "report.docm", "image.png"}),
            ("ext:doc ext:txt", {"report.doc", "report.txt", "sample.döc"}),
            ("ext:100%_*", {"literal.100%_ext"}),
        ):
            with self.subTest(text=text):
                self.assertEqual(
                    {hit.item.path for hit in self.hits(text)}, {paths[name] for name in expected}
                )

    def test_size_and_partial_date_filters_include_only_matching_files(self):
        paths = {}
        for name, size, modified in (
            ("empty.txt", 0, datetime(2026, 2, 1)),
            ("exact.txt", 1024, datetime(2026, 2, 1)),
            ("small.txt", 1025, datetime(2026, 2, 1)),
            ("last.exe", 2048, datetime(2026, 2, 28, 23, 59, 59)),
            ("large.txt", 2049, datetime(2026, 2, 15)),
            ("old.txt", 1500, datetime(2026, 1, 31, 23, 59, 59)),
            ("next.txt", 1500, datetime(2026, 3, 1)),
        ):
            path = self.file(name, "x" * size)
            os.utime(path, (modified.timestamp(),) * 2)
            paths[name] = path
        (self.root / "folder").mkdir()
        self.scan()
        self.assertEqual(
            {
                h.item.path
                for h in self.hits("size:>1kb size:<=2kbyte after:2026-02* before:2026-02*")
            },
            {paths["small.txt"], paths["last.exe"]},
        )
        self.assertEqual([h.item.path for h in self.hits("size:<1byte")], [paths["empty.txt"]])
        self.assertFalse(self.hits("type:folder size:<1gb"))

    def test_listary_style_syntax_filters_files_in_both_engines(self):
        paths = {}
        for relative, size, modified in (
            ("Rechnungen/2024 Strom.pdf", 2048, datetime(2024, 3, 5)),
            ("Rechnungen/2024 Strom.bak", 2048, datetime(2024, 3, 5)),
            ("Archiv/2024 Strom.pdf", 4096, datetime(2024, 9, 1)),
            ("Work/Client/Project Plan.docx", 10, datetime(2026, 1, 15)),
            ("Work/Client/Plan of Project.docx", 10, datetime(2026, 6, 30)),
            ("Work/Other/Project Plan old version.docx", 10, datetime(2026, 7, 1)),
            ("Work/Client/proposal.tmp", 10, datetime(2026, 2, 1)),
        ):
            path = self.file(relative, "x" * size)
            os.utime(path, (modified.timestamp(),) * 2)
            paths[relative] = path
        self.scan()

        def found(*relatives):
            return {paths[relative] for relative in relatives}

        work = self.root / "Work"
        for text, expected in (
            (r"rechnungen\ 2024", found("Rechnungen/2024 Strom.pdf", "Rechnungen/2024 Strom.bak")),
            (r"rechnungen\ 2024 !*.bak", found("Rechnungen/2024 Strom.pdf")),
            ("2024 -ext:bak;pdf", set()),
            ("strom -archiv", found("Rechnungen/2024 Strom.pdf", "Rechnungen/2024 Strom.bak")),
            (r"work\client\ pro", found(*(r for r in paths if r.startswith("Work/Client")))),
            (
                f'"{work}{os.sep}" plan date:2026-01..2026-06',
                found("Work/Client/Project Plan.docx", "Work/Client/Plan of Project.docx"),
            ),
            (
                '"project plan"',
                found("Work/Client/Project Plan.docx", "Work/Other/Project Plan old version.docx"),
            ),
            ('"project plan" -"old version"', found("Work/Client/Project Plan.docx")),
            ("strom size:3kb..1mb", found("Archiv/2024 Strom.pdf")),
            (
                "strom date:<=2024-03",
                found("Rechnungen/2024 Strom.pdf", "Rechnungen/2024 Strom.bak"),
            ),
        ):
            for engine in ("python", "auto"):
                with (
                    self.subTest(text=text, engine=engine),
                    patch.dict(os.environ, WINLAUNCHER_SEARCH_ENGINE=engine),
                ):
                    self.assertEqual({hit.item.path for hit in self.hits(text)}, expected)
        self.assertGreater(len(self.hits("project plan")), 2)  # Fuzzy without quotes.

    def test_query_filters_paths_dates_and_literal_sql_wildcards(self):
        path = self.file("Projects/Reports/100%_complete.txt")
        self.file("Projects/Other/100xxcomplete.txt")
        os.utime(path, (datetime(2025, 6, 15).timestamp(),) * 2)
        self.scan()
        query = parse_query(
            f'"100%_" ext:txt in:"{self.root}" after:2025-06-01 before:2025-06-30 path:projects/reports'
        )
        self.assertEqual([h.item.path for h in self.search.search(query, self.settings)], [path])
        self.assertFalse(self.hits("100%_ !reports"))
        self.assertFalse(self.hits("path:reports/projects"))
        with self.assertRaises(ValueError):
            parse_query("type:unknown")

    def test_streaming_rank_does_not_truncate_strong_late_candidate(self):
        root_id = CatalogSource(self.root).id
        special = self.root / "zzzz/Code.txt"
        settings = replace(
            self.settings, folder_priorities=(FolderPriority(str(special.parent), 100),)
        )
        items = [
            (CatalogItem(self.root / f"a/{i:04d}-Code.txt", ItemKind.FILE), root_id)
            for i in range(1800)
        ]
        items.append((CatalogItem(special, ItemKind.FILE), root_id))
        with self.store.snapshot() as connection:
            self.store.stage(connection, items)
            self.store.publish(connection, active_roots=(root_id,), preserved_roots=())
        self.assertEqual(self.hits("code", settings)[0].item.path, special)

    def test_literal_and_fuzzy_passes_never_return_the_same_item_twice(self):
        for name in ("Project Report.txt", "Prj Rpt.txt", "report-project.md", "pr.txt"):
            self.file(f"docs/{name}")
        self.scan()
        for text in ("report", "pr", "proj rep", "path:docs rpt", "name:pr", "rpt"):
            with self.subTest(text=text):
                paths = [hit.item.path for hit in self.hits(text)]
                self.assertEqual(len(paths), len(set(paths)))

    def test_apostrophes_are_literal_and_unsupported_dates_are_validation_errors(self):
        self.assertEqual(parse_query('"annual report" mom\'s').terms, ("annual report", "mom's"))
        path = self.file("mom's report.txt")
        self.scan()
        self.assertEqual(self.hits("mom's")[0].item.path, path)
        with self.assertRaises(ValueError):
            parse_query("before:9999-12-31")
        if os.name == "nt":
            with self.assertRaises(ValueError):
                parse_query("after:0001-01-01")

    def test_empty_query_uses_history_and_favorites_only(self):
        first = self.file("first.txt")
        second = self.file("second.txt")
        self.scan()
        self.assertFalse(self.hits(""))
        self.assertFalse(self.hits("type:file"))
        self.store.record_launch(first, "first")
        self.store.set_favorite(second, True)
        self.assertEqual({hit.item.path for hit in self.hits("")}, {first, second})
        self.assertEqual(len(self.hits("type:file")), 2)

    def test_scoped_search_lists_direct_entries_before_deeper_matches(self):
        deep = self.file("project/archive/2019/Report.txt")
        direct = self.file("project/Old report notes.txt")
        self.scan()
        query = parse_query("report", scope=self.root / "project")
        paths = [hit.item.path for hit in self.search.search(query, self.settings)]
        self.assertEqual(paths[0], direct)  # Despite the stronger exact-name match below.
        self.assertIn(deep, paths)
        unscoped = [hit.item.path for hit in self.hits("report")]
        self.assertEqual(unscoped[0], deep)

    def test_explorer_fallbacks_do_not_hide_normal_hits_below_the_folder(self):
        for number in range(10):
            self.file(f"report-{number}.bak")
        preferred = self.file("archive/report.txt")
        self.scan()
        settings = replace(
            self.settings,
            max_results=10,
            extension_priorities=(ExtensionPriority("bak", 0, "low"),),
        )
        query = replace(parse_query("report", self.root), explorer=True)
        self.assertEqual([h.item.path for h in self.search.search(query, settings)], [preferred])
        included = self.search.search(replace(query, include_low_priority=True), settings)
        self.assertEqual(len(included), 10)
        self.assertTrue(all(hit.low_priority for hit in included))

    def test_low_priority_folders_cannot_crowd_out_an_ordinary_file(self):
        for number in range(10):
            (self.root / f"report-{number}").mkdir()
        preferred = self.file("report.txt")
        self.scan()
        settings = replace(
            self.settings,
            max_results=10,
            name_priorities=(NamePriority("report", 0, "low", files=False),),
        )
        query = replace(parse_query("report", self.root), explorer=True)
        self.assertEqual([h.item.path for h in self.search.search(query, settings)], [preferred])

    def test_explorer_reuses_names_but_reads_size_filters_live(self):
        path = self.file("report.txt")
        self.scan()
        query = replace(parse_query("rep", self.root), explorer=True)
        with patch.object(long_paths, "scandir", wraps=long_paths.scandir) as listing:
            self.search.search(query, self.settings)
            self.search.search(replace(query, terms=("report",)), self.settings)
            self.assertEqual(listing.call_count, 1)
            path.write_bytes(b"x" * 100)
            hits = self.search.search(replace(query, min_size=90), self.settings)
            self.assertEqual([hit.item.path for hit in hits], [path])
            self.search.explorer.clear()
            self.search.search(query, self.settings)
            self.assertEqual(listing.call_count, 3)

    def test_explorer_live_folder_names_override_markers_without_indexing_contents(self):
        self.file("toolbox-cli/.nobackup", "")
        self.file("toolbox-cli/secret-document.txt")
        self.file("toolbox-second/.no-backup", "")
        direct_file = self.file("toolbox.txt")
        deep = self.file("archive/toolbox.txt")
        self.scan()
        count = self.store.count()
        for sort in ("score", "name", "modified"):
            with self.subTest(sort=sort):
                query = replace(parse_query(f"toolbox sort:{sort}", scope=self.root), explorer=True)
                hits = self.search.search(query, self.settings)
                self.assertEqual(
                    {hit.item.path for hit in hits[:2]},
                    {self.root / "toolbox-cli", self.root / "toolbox-second"},
                )
                self.assertEqual(hits[2].item.path, direct_file)
                # Subfolder matches follow every direct entry, whatever the sort order.
                self.assertEqual([hit.item.path for hit in hits[3:]], [deep])
        # A directory created after indexing also participates immediately.
        fresh = self.root / "new-folder"
        fresh.mkdir()
        query = replace(parse_query("new-folder", scope=self.root), explorer=True)
        self.assertEqual(self.search.search(query, self.settings)[0].item.path, fresh)
        self.assertEqual(self.store.count(), count)
        self.assertFalse(self.hits("toolbox-cli"))
        query = replace(parse_query("secret-document", scope=self.root), explorer=True)
        self.assertFalse(self.search.search(query, self.settings))

    def test_explorer_lists_subfolder_matches_when_no_direct_name_matches(self):
        nested = self.file("archive/unique-target.txt")
        self.file("other.txt")
        self.scan()
        query = replace(parse_query("unique-target", scope=self.root), explorer=True)
        self.assertEqual(
            [hit.item.path for hit in self.search.search(query, self.settings)], [nested]
        )
        # The common scope path must not make every direct item a name match.
        query = replace(parse_query("library", scope=self.root), explorer=True)
        self.assertFalse(self.search.search(query, self.settings))
        cancel = threading.Event()
        cancel.set()
        self.assertFalse(self.search.search(query, self.settings, cancel=cancel))

    def test_explorer_fallback_matches_paths_below_the_folder_and_program_names(self):
        receipt = self.file("invoices 2024/receipt.pdf")
        setup = self.file("tools/setup.exe")
        self.file("tools/readme.txt")
        self.scan()
        for engine in ("python", "auto"):
            for text, expected in (
                ("invoices receipt", [receipt]),
                ("2024 receipt", [receipt]),
                ("setup.exe", [setup]),
                ("*.exe", [setup]),
            ):
                with (
                    self.subTest(engine=engine, text=text),
                    patch.dict(os.environ, WINLAUNCHER_SEARCH_ENGINE=engine),
                ):
                    query = replace(parse_query(text, scope=self.root), explorer=True)
                    hits = self.search.search(query, self.settings)
                    self.assertEqual([hit.item.path for hit in hits], expected)

    def test_skipping_hopeless_candidates_never_changes_results(self):
        names = [
            "Report",
            "report-draft",
            "Quarterly Report",
            "rep notes",
            "Prepare",
            "Super Report Archive",
            "RePort.bak",
            "reporting",
            "trip report",
            "rpt",
        ]
        for index in range(60):
            folder = ("archive", "work", "deep/er/path")[index % 3]
            self.file(f"{folder}/{names[index % len(names)]} {index:02d}.txt")
        self.file("work/Report Tool.lnk")
        self.scan()
        favorite = self.root / "archive/Prepare 04.txt"
        self.store.set_favorite(favorite, True)
        self.store.record_launch(self.root / "deep/er/path/rep notes 03.txt", "rep")
        settings = replace(
            self.settings,
            folder_priorities=(FolderPriority(str(self.root / "work"), 15),),
            extension_priorities=(ExtensionPriority("bak", -5, "low"),),
            name_priorities=(NamePriority("draft", 10, "high"),),
        )
        texts = ("rep", "report", "r", "rpt sort:name", "report sort:modified", "p score:match")
        scopes = (None, self.root / "work")
        for text in texts:
            for scope in scopes:
                with self.subTest(text=text, scope=scope):
                    query = parse_query(text, scope=scope)
                    limited = self.search.search(query, replace(settings, max_results=10))
                    complete = self.search.search(query, replace(settings, max_results=200))
                    self.assertEqual(
                        [(h.item.path, round(h.score, 6)) for h in limited],
                        [(h.item.path, round(h.score, 6)) for h in complete][: len(limited)],
                    )

    def test_candidate_rows_name_items_like_catalog_items(self):
        for relative, kind, stem in (
            ("archive.tar.gz", ItemKind.FILE, "archive.tar"),
            ("file.", ItemKind.FILE, "file."),
            (".hidden", ItemKind.FILE, ".hidden"),
            ("Tool.lnk", ItemKind.APP, "Tool"),
            ("Folder.With.Dots", ItemKind.FOLDER, "Folder.With"),
        ):
            item = CatalogItem(self.root / relative, kind)
            candidate = Candidate.from_item(item)
            with self.subTest(relative=relative):
                self.assertEqual(candidate.name, item.name)
                self.assertEqual(candidate.stem, stem)
                self.assertEqual(candidate.to_item(), item)

    def test_losing_candidates_do_not_probe_every_directory(self):
        items = []
        for index in range(150):
            path = self.file(f"folder-{index:04d}/{index:04d}-Report.txt")
            items.append(CatalogItem(path, ItemKind.FILE))
        source = CatalogSource(self.root).id
        with self.store.snapshot() as connection:
            self.store.stage(connection, ((item, source) for item in items))
            self.store.publish(connection, active_roots=(source,), preserved_roots=())
        settings = replace(self.settings, max_results=10)
        stat = long_paths.stat
        calls = []

        def counted(path):
            calls.append(Path(path))
            return stat(path)

        with patch.object(long_paths, "stat", counted):
            self.assertEqual(len(self.hits("report match:keyword", settings)), 10)
        self.assertTrue(calls)  # Kept hits were probed for markers.
        candidate_folders = {path.parent for path in calls if path.parent.parent == self.root}
        self.assertLess(len(candidate_folders), 30)  # Not all 150 candidate folders.

    def test_settings_round_trip_and_validation(self):
        settings = replace(
            self.settings,
            name_priorities=(NamePriority(".*backup.*", -15, "low"),),
            plugin_time_limit_ms=0,
        )
        file = SettingsFile(self.base / "settings.json")
        file.save(settings)
        self.assertEqual(file.load(), settings)
        with self.assertRaises(ValueError):
            replace(settings, name_priorities=(NamePriority("["),))
        with self.assertRaises(ValueError):
            replace(settings, marker_files=("../marker",))
        with self.assertRaises(ValueError):
            replace(settings, name_priorities=(NamePriority("secret", files="false"),))
        with self.assertRaises(ValueError):
            replace(settings, plugin_time_limit_ms=-1)
