"""Keep each plugin's latest items, refresh them, search them and open them.

Thread-safe and free of Qt: refreshes run on a plugin worker, searches on the
search workers. Each plugin's items are one immutable tuple that a refresh
replaces whole, so a search never sees half a refresh. The last items are kept in
`<data>/plugin-data/<id>/items.json`, so results appear as soon as plugins load
and survive a failed refresh.
"""

from __future__ import annotations

import logging
import shutil
import threading
from collections.abc import Sequence
from pathlib import Path

from winlauncher.calculator import Calculation
from winlauncher.catalog.model import normalize
from winlauncher.connectivity import InternetState
from winlauncher.plugins.actions import ItemMenu, PluginActions
from winlauncher.plugins.api import (
    Plugin,
    PluginAction,
    PluginCommand,
    PluginContext,
    PluginPreview,
)
from winlauncher.plugins.budget import SearchBudget, SearchRecord
from winlauncher.plugins.config import COPY_MARK, PluginConfig, PluginCopy
from winlauncher.plugins.listing import CommandDialogs, PluginEntry, PluginState
from winlauncher.plugins.queries import PluginQueries, PluginSearch
from winlauncher.plugins.registry import Discovery, PluginSource
from winlauncher.plugins.search import (
    KeywordTarget,
    PluginHit,
    PluginQuery,
    literal_patterns,
    plugins_answer,
    prepare_forms,
)
from winlauncher.search.query import SearchQuery
from winlauncher.search.syntax_help import SyntaxTip

logger = logging.getLogger(__name__)


class PluginCatalog:
    """Plugin entries prepared in isolation before searches can reach them."""

    def __init__(
        self, found: Discovery, entries: dict[str, PluginEntry], budget: SearchBudget
    ) -> None:
        self.found = found
        self.entries = entries
        self.queries = PluginQueries(entries, budget)
        self.actions = PluginActions(entries)

    def load_cached(self) -> bool:
        """Read every listing, even if the first one already has items."""
        loaded = False
        for entry in self.entries.values():
            if entry.load_cached():
                loaded = True
        return loaded

    def prepare_cached(self) -> None:
        """Prepare cached items for fuzzy matching on a worker."""
        for entry in self.entries.values():
            prepare_forms(entry.searchable)


class PluginHost:
    """Resolve configuration and route UI calls to shared plugin entries."""

    def __init__(self, found: Discovery, data_dir: Path):
        """`data_dir` is WinLauncher's data directory; plugins get folders below it."""
        self.data_dir = data_dir / "plugin-data"
        self.budget = SearchBudget()
        self.internet = InternetState()
        self.catalog = self.prepare(found)

    def prepare(self, found: Discovery) -> PluginCatalog:
        """Build entries on the loader's thread without changing the current catalog."""
        entries = {
            plugin.id: PluginEntry(
                plugin,
                self.data_dir / plugin.id,
                found.sources.get(plugin.id, PluginSource(plugin.id)).version,
                self.internet_state,
                self.budget,
                literal=literal_patterns(plugin.literal_terms),
            )
            for plugin in found.plugins
        }
        return PluginCatalog(found, entries, self.budget)

    @property
    def _entries(self) -> dict[str, PluginEntry]:
        return self.catalog.entries

    @property
    def problems(self) -> tuple[str, ...]:
        return tuple(self.catalog.found.problems)

    def internet_state(self) -> InternetState:
        """An immutable snapshot; existing plugin contexts see later observations too."""
        return self.internet

    @property
    def plugins(self) -> list[Plugin]:
        return [entry.plugin for entry in self._entries.values()]

    def plugin(self, plugin_id: str) -> Plugin | None:
        entry = self._entries.get(plugin_id)
        return entry.plugin if entry else None

    def state(self, plugin_id: str) -> PluginState:
        return self._entries[plugin_id].state

    def search_record(self, plugin_id: str) -> SearchRecord:
        return self.budget.record(plugin_id)

    def refreshing(self) -> list[str]:
        """The plugins whose refresh runs now, for the log of a stalled GUI."""
        return [plugin_id for plugin_id, entry in self._entries.items() if entry.state.refreshing]

    def source(self, plugin_id: str) -> PluginSource:
        """Where the plugin was loaded from, for the settings page."""
        return self.catalog.found.sources.get(plugin_id, PluginSource(plugin_id))

    def shadowed(self, plugin_id: str) -> tuple[PluginSource, ...]:
        """Other copies of the plugin that were skipped because this one came first."""
        return tuple(self.catalog.found.shadowed.get(plugin_id, ()))

    def copy(self, plugin_id: str) -> PluginCopy | None:
        """What the plugin copies, when it is a copy of another plugin."""
        return self.catalog.found.copies.get(plugin_id)

    def forget_removed_copies(self, kept: Sequence[PluginCopy]) -> None:
        """Delete the data folders of copies that are no longer configured.

        A removed copy's sign-in and items would otherwise wait there for the next
        copy of that number. Only copies have folders named with the copy mark.
        """
        kept_ids = {copy.id for copy in kept}
        try:
            folders = [folder for folder in self.data_dir.iterdir() if COPY_MARK in folder.name]
        except OSError:
            return  # No plugin has stored anything yet.
        for folder in folders:
            if folder.name not in kept_ids and folder.is_dir():
                logger.info("Data of removed plugin copy %s deleted", folder.name)
                shutil.rmtree(folder, ignore_errors=True)

    # Configuration ----------------------------------------------------------

    @staticmethod
    def default_config(plugin: Plugin) -> PluginConfig:
        return PluginConfig(
            plugin.id,
            keywords=plugin.suggested_keywords(),
            routes={route.id: route.keywords for route in plugin.routes},
            refresh_minutes=plugin.refresh_minutes,
        )

    def config(self, plugin_id: str, configs: Sequence[PluginConfig]) -> PluginConfig:
        """The user's configuration of the plugin, or its defaults."""
        found = next((config for config in configs if config.id == plugin_id), None)
        return found or self.default_config(self._entries[plugin_id].plugin)

    def enabled(self, configs: Sequence[PluginConfig]) -> list[PluginConfig]:
        return [
            config
            for plugin_id in self._entries
            if (config := self.config(plugin_id, configs)).enabled
        ]

    def keywords(self, configs: Sequence[PluginConfig]) -> dict[str, KeywordTarget]:
        """Normalized keyword to what it searches, for every enabled plugin.

        A route the plugin no longer declares is left out, so its keyword is free.
        """
        found: dict[str, KeywordTarget] = {}
        for config in self.enabled(configs):
            plugin = self._entries[config.id].plugin
            declared = {route.id for route in plugin.routes}
            for keyword, route in config.keyword_routes().items():
                if route is None or route in declared:
                    found[normalize(keyword)] = KeywordTarget(config.id, route, plugin.live_search)
        return found

    def context(
        self,
        plugin_id: str,
        config: PluginConfig,
        cancel: threading.Event | None = None,
        dialogs: CommandDialogs | None = None,
    ) -> PluginContext:
        return self._entries[plugin_id].context(config, cancel, dialogs)

    def load_cached(self) -> bool:
        return self.catalog.load_cached()

    def prepare_cached(self) -> None:
        """Prepare cached items for fuzzy matching on a worker."""
        self.catalog.prepare_cached()

    def refresh(
        self,
        plugin_id: str,
        config: PluginConfig,
        cancel: threading.Event | None = None,
        *,
        pause_when_offline: bool = False,
    ) -> PluginState:
        return self._entries[plugin_id].refresh(
            config, cancel, pause_when_offline=pause_when_offline
        )

    def search(
        self,
        query: SearchQuery | PluginQuery,
        configs: Sequence[PluginConfig],
        limit: int,
        *,
        cancel: threading.Event | None = None,
        time_limit_ms: int = 0,
    ) -> PluginSearch:
        if isinstance(query, PluginQuery):
            config = self.config(query.plugin_id, configs)
            return self.catalog.queries.targeted(query, config, limit, cancel, time_limit_ms)
        if not plugins_answer(query):
            return PluginSearch()
        enabled = self.enabled(configs)
        return self.catalog.queries.ordinary(
            query, enabled, limit, cancel=cancel, time_limit_ms=time_limit_ms
        )

    def live_search(
        self,
        query: PluginQuery,
        configs: Sequence[PluginConfig],
        limit: int,
        cancel: threading.Event,
    ) -> PluginSearch:
        return self.catalog.queries.live_search(
            query, self.config(query.plugin_id, configs), limit, cancel
        )

    def open(self, hit: PluginHit, config: PluginConfig) -> None:
        self.catalog.actions.open(hit, config)

    def preview(
        self, hit: PluginHit, config: PluginConfig, cancel: threading.Event
    ) -> PluginPreview | None:
        return self.catalog.actions.preview(hit, config, cancel)

    def tips(self, configs: Sequence[PluginConfig]) -> list[SyntaxTip]:
        enabled = self.enabled(configs)
        return self.catalog.queries.tips(enabled)

    def answering(self, configs: Sequence[PluginConfig]) -> bool:
        return self.catalog.queries.answering(self.enabled(configs))

    def answer(self, text: str, configs: Sequence[PluginConfig]) -> Calculation | None:
        return self.catalog.queries.answer(text, self.enabled(configs))

    def item_menu(self, hit: PluginHit) -> ItemMenu:
        return self.catalog.actions.item_menu(hit)

    def run_item_action(
        self, hit: PluginHit, action: PluginAction, config: PluginConfig, dialogs: CommandDialogs
    ) -> str | None:
        return self.catalog.actions.run_item_action(hit, action, config, dialogs)

    def exclude(self, hit: PluginHit, config: PluginConfig, dialogs: CommandDialogs) -> bool:
        return self.catalog.actions.exclude(hit, config, dialogs)

    def commands(self, plugin_id: str) -> tuple[PluginCommand, ...]:
        return self.catalog.actions.commands(plugin_id)

    def command_shown(self, plugin_id: str, command: PluginCommand, config: PluginConfig) -> bool:
        return self.catalog.actions.command_shown(plugin_id, command, config)

    def run_command(
        self,
        plugin_id: str,
        command: PluginCommand,
        config: PluginConfig,
        dialogs: CommandDialogs,
    ) -> str | None:
        return self.catalog.actions.run_command(plugin_id, command, config, dialogs)
