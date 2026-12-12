"""Rank cached plugin items and collect live hits, answers and syntax help."""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace

from winlauncher.calculator import Calculation
from winlauncher.plugins.api import (
    PLUGIN_FAILURES,
    Answer,
    PluginError,
    PluginTip,
    SearchRequest,
)
from winlauncher.plugins.budget import SearchBudget
from winlauncher.plugins.config import PluginConfig
from winlauncher.plugins.listing import PluginEntry, validated_items
from winlauncher.plugins.search import PluginHit, PluginQuery, SearchableItem, rank_items
from winlauncher.search.query import SearchQuery
from winlauncher.search.syntax_help import SyntaxTip

logger = logging.getLogger("winlauncher.plugins.host")


@dataclass(frozen=True, slots=True)
class PluginTiming:
    """How long one plugin's ranking took in one search, for the log."""

    plugin_id: str
    elapsed_ms: float
    items: int  # Its items the search looked at.
    hits: int

    def __str__(self) -> str:
        return f"{self.plugin_id}={self.elapsed_ms:.1f}ms/{self.items}items/{self.hits}hits"


@dataclass(frozen=True, slots=True)
class PluginSearch:
    """The plugin hits of one search, how long each plugin took and who was left out."""

    hits: list[PluginHit] = field(default_factory=list)
    timings: tuple[PluginTiming, ...] = ()
    left_out: tuple[str, ...] = ()  # Too slow for ordinary searches (`SearchBudget`).

    def summary(self) -> str:
        """One log field: each plugin's time, item and hit count, then those left out."""
        parts = [str(timing) for timing in self.timings]
        parts.extend(f"{plugin_id}=left-out" for plugin_id in self.left_out)
        return ",".join(parts) or "-"


class PluginQueries:
    def __init__(self, entries: Mapping[str, PluginEntry], budget: SearchBudget) -> None:
        self.entries = entries
        self.budget = budget

    def targeted(
        self,
        query: PluginQuery,
        config: PluginConfig,
        limit: int,
        cancel: threading.Event | None,
        time_limit_ms: int,
    ) -> PluginSearch:
        """A keyword explicitly requests this plugin even when over budget."""
        if not config.enabled:
            return PluginSearch()
        return self._search_each(
            [config],
            query.search,
            limit,
            cancel,
            time_limit_ms,
            ordinary=False,
            route=query.route,
        )

    def ordinary(
        self,
        query: SearchQuery,
        configs: Sequence[PluginConfig],
        limit: int,
        *,
        cancel: threading.Event | None = None,
        time_limit_ms: int = 0,
    ) -> PluginSearch:
        """Skip plugins that exceeded the budget on earlier searches."""
        searched, left_out = [], []
        for config in configs:
            if not config.in_search:
                continue
            if self.budget.allows(config.id, time_limit_ms):
                searched.append(config)
            else:
                left_out.append(config.id)
        found = self._search_each(searched, query, limit, cancel, time_limit_ms, ordinary=True)
        return replace(found, left_out=tuple(left_out))

    def _search_each(
        self,
        configs: Sequence[PluginConfig],
        query: SearchQuery,
        limit: int,
        cancel: threading.Event | None,
        time_limit_ms: int,
        *,
        ordinary: bool,
        route: str | None = None,
    ) -> PluginSearch:
        """Rank each plugin in turn, timing it; a cancelled search keeps no hits."""
        hits: list[PluginHit] = []
        timings = []
        for config in configs:
            started = time.perf_counter()
            items = self._items(config.id, route)
            ranked = self._rank(config, items, query, limit, cancel)
            if cancel is not None and cancel.is_set():
                return PluginSearch()
            elapsed_ms = (time.perf_counter() - started) * 1000
            self.budget.note(config.id, elapsed_ms, time_limit_ms, ordinary=ordinary)
            timings.append(PluginTiming(config.id, elapsed_ms, len(items), len(ranked)))
            hits.extend(ranked)
        return PluginSearch(hits, tuple(timings))

    def live_search(
        self,
        query: PluginQuery,
        config: PluginConfig,
        limit: int,
        cancel: threading.Event,
    ) -> PluginSearch:
        """What a live plugin finds for the text behind its keyword; runs on a live worker.

        The plugin's own order is kept. Every failure becomes a PluginError, whose
        message the results show instead; a cancelled search keeps no hits.
        """
        if not config.enabled:
            return PluginSearch()
        plugin = self.entries[query.plugin_id].plugin
        request = SearchRequest(query.text, query.route or "", limit)
        started = time.perf_counter()
        try:
            found = plugin.search(request, self.entries[query.plugin_id].context(config, cancel))
            items = validated_items(found)[:limit]
        except PluginError:
            raise
        except PLUGIN_FAILURES as exc:
            logger.exception("Plugin %s search failed", query.plugin_id)
            raise PluginError(f"{plugin.label} failed to search: {exc}") from exc
        if cancel.is_set():
            return PluginSearch()
        elapsed_ms = (time.perf_counter() - started) * 1000
        reason = f"Found by {plugin.label}"
        hits = [
            PluginHit(query.plugin_id, plugin.label, item, float(len(items) - index), reason)
            for index, item in enumerate(items)
        ]
        timing = PluginTiming(query.plugin_id, elapsed_ms, len(items), len(hits))
        return PluginSearch(hits, (timing,))

    def _items(self, plugin_id: str, route: str | None) -> tuple[SearchableItem, ...]:
        """The plugin's items as prepared for matching; with a route, only its items."""
        items = self.entries[plugin_id].searchable
        if route is None:
            return items
        return tuple(searchable for searchable in items if route in searchable.item.routes)

    def _rank(
        self,
        config: PluginConfig,
        items: Sequence[SearchableItem],
        query: SearchQuery,
        limit: int,
        cancel: threading.Event | None,
    ) -> list[PluginHit]:
        entry = self.entries[config.id]
        return rank_items(
            config.id,
            entry.plugin.label,
            items,
            query,
            boost=config.boost,
            limit=limit,
            literal=entry.literal,
            cancel=cancel,
        )

    def tips(self, configs: Sequence[PluginConfig]) -> list[SyntaxTip]:
        """The `?` help rows of the enabled plugins, each meaning named after its plugin.

        A plugin that fails or returns something else loses its rows only.
        """
        rows: list[SyntaxTip] = []
        for config in configs:
            plugin = self.entries[config.id].plugin
            try:
                declared = tuple(plugin.tips(self.entries[config.id].context(config)))
            except PLUGIN_FAILURES:
                logger.exception("Plugin %s tips unavailable", config.id)
                continue
            for tip in declared:
                if not isinstance(tip, PluginTip):
                    logger.warning("Plugin %s declared a tip that is no PluginTip", config.id)
                    continue
                meaning = f"{plugin.label}: {tip.meaning}"
                rows.append(SyntaxTip(tip.example, meaning, tip.insert or tip.example))
        return rows

    def answering(self, configs: Sequence[PluginConfig]) -> bool:
        """Whether any enabled plugin answers typed text."""
        return any(self.entries[c.id].plugin.answers() for c in configs)

    def answer(self, text: str, configs: Sequence[PluginConfig]) -> Calculation | None:
        """The first enabled plugin's answer to `text`; runs on the answer worker.

        A plugin that fails is logged and skipped, so another one may still answer.
        No lock: a refresh of the same plugin may run meanwhile. Plugins get the
        text without surrounding spaces.
        """
        text = text.strip()
        for config in configs:
            plugin = self.entries[config.id].plugin
            if not plugin.answers():
                continue
            try:
                found = plugin.answer(text, self.entries[config.id].context(config))
            except PLUGIN_FAILURES:
                logger.exception("Plugin %s failed to answer", config.id)
                continue
            if isinstance(found, Answer):
                return Calculation(text, found.result, found.detail)
            if found is not None:
                logger.warning("Plugin %s answered with %s, not Answer", config.id, type(found))
        return None
