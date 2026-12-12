"""Catalog support."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from winlauncher.catalog.indexer import CatalogIndexer
from winlauncher.catalog.store import CatalogStore
from winlauncher.search.query_parser import parse_query
from winlauncher.search.service import SearchService
from winlauncher.settings import Settings


class CatalogTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="winlauncher-tests-")
        self.addCleanup(self.temporary.cleanup)
        self.base = Path(self.temporary.name).resolve()
        self.root = self.base / "library"
        self.root.mkdir()
        self.store = CatalogStore(self.base / "state/catalog.sqlite3")
        self.indexer = CatalogIndexer(self.store)
        self.settings = Settings(
            roots=(str(self.root),), index_apps=False, index_windows_tools=False
        )
        self.search = SearchService(self.store)

    def file(self, relative: str, text: str = "test") -> Path:
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def scan(self, **kwargs):
        report = self.indexer.scan(self.settings, **kwargs)
        self.assertFalse(report.cancelled)
        self.assertFalse(report.errors, report.errors)
        return report

    def hits(self, text: str, settings: Settings | None = None):
        return self.search.search(parse_query(text), settings or self.settings)
