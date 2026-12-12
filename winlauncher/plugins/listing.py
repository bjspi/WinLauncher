"""Cache, validate and publish one plugin listing at a time."""

from __future__ import annotations

import logging
import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path

from winlauncher.connectivity import InternetState, InternetStatus
from winlauncher.plugins import cache
from winlauncher.plugins.api import (
    Ask,
    Choose,
    Form,
    Plugin,
    PluginContext,
    PluginError,
    PluginItem,
    SetupRequired,
    no_choices,
    no_form,
    no_questions,
)
from winlauncher.plugins.budget import SearchBudget
from winlauncher.plugins.config import PluginConfig
from winlauncher.plugins.search import SearchableItem, searchable_items

logger = logging.getLogger("winlauncher.plugins.host")


@dataclass(frozen=True, slots=True)
class CommandDialogs:
    """The dialogs a settings button's command may show; refreshes and opening get none."""

    ask: Ask = no_questions
    choose: Choose = no_choices
    form: Form = no_form


@dataclass(frozen=True, slots=True)
class PluginState:
    items: tuple[PluginItem, ...] = ()
    refreshed: float | None = None  # When the items were listed; None before the first time.
    error: str = ""  # Why the last refresh failed; empty after a successful one.
    needs_setup: bool = False
    refreshing: bool = False
    # The cached items come from another version of the plugin, which may list more
    # (new chips or data); they are shown until a refresh replaces them soon.
    outdated: bool = False


@dataclass(slots=True, eq=False)
class PluginEntry:
    """One plugin's runtime state. Refresh and commands serialize on the same lock."""

    plugin: Plugin
    folder: Path
    version: str
    internet_state: Callable[[], InternetState]
    budget: SearchBudget
    # The plugin's compiled `literal_terms`; the loader checked that they compile.
    literal: tuple[re.Pattern[str], ...] = ()
    state: PluginState = field(default_factory=PluginState, repr=False)
    # `state.items` prepared for matching; rebuilt only when the items themselves change.
    searchable: tuple[SearchableItem, ...] = field(default=(), repr=False)
    lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def context(
        self,
        config: PluginConfig,
        cancel: threading.Event | None = None,
        dialogs: CommandDialogs | None = None,
    ) -> PluginContext:
        plugin = self.plugin
        folder = self.folder
        folder.mkdir(parents=True, exist_ok=True)
        options = {
            option.key: option.value(config.options.get(option.key)) for option in plugin.options
        }
        dialogs = dialogs or CommandDialogs()
        return PluginContext(
            data_dir=folder,
            options=options,
            cancel=cancel or threading.Event(),
            ask=dialogs.ask,
            choose=dialogs.choose,
            form=dialogs.form,
            log=logging.getLogger(f"winlauncher.plugins.{plugin.id}"),
            internet=self.internet_state,
        )

    def load_cached(self) -> bool:
        """Load the last successful listing, deferring fuzzy matching work."""
        plugin_id = self.plugin.id
        started = time.perf_counter()
        listing = cache.load(self.folder)
        if listing is None:
            return False
        items, refreshed, listed_by = listing.items, listing.refreshed, listing.version
        version = self.version
        outdated = listed_by != version
        if outdated:
            logger.info("Plugin %s updated from %r to %r", plugin_id, listed_by, version)
        cached = replace(self.state, items=items, refreshed=refreshed, outdated=outdated)
        self._set(cached, prepare=False)
        logger.info(
            "Plugin %s cached items loaded: items=%d elapsed_ms=%.0f",
            plugin_id,
            len(items),
            (time.perf_counter() - started) * 1000,
        )
        return bool(items)

    def refresh(
        self,
        config: PluginConfig,
        cancel: threading.Event | None = None,
        *,
        pause_when_offline: bool = False,
    ) -> PluginState:
        """List the plugin's items now; runs on a worker. A busy plugin is skipped,
        and one that only searches lists nothing."""
        plugin_id = self.plugin.id
        if not self.plugin.lists():
            return self.state
        if pause_when_offline and self.internet_state().status == InternetStatus.OFFLINE:
            return self.state
        if not self.lock.acquire(blocking=False):
            return self.state
        try:
            self._set(replace(self.state, refreshing=True))
            logger.info("Plugin %s refresh started", plugin_id)
            started = time.perf_counter()
            context = self.context(config, cancel)
            try:
                listed = self.plugin.refresh(context)
                listed_at = time.perf_counter()
                items = validated_items(listed)
            except SetupRequired as exc:
                # Signed out or never set up: what it listed before is no longer the user's.
                logger.info("Plugin %s needs setup: %s", plugin_id, exc)
                cache.forget(self.folder)
                return self._set(PluginState(error=str(exc), needs_setup=True))
            except PluginError as exc:
                logger.info("Plugin %s refresh failed: %s", plugin_id, exc)
                failed = replace(self.state, error=str(exc), refreshing=False)
                return self._set(failed)
            except Exception as exc:
                logger.exception("Plugin %s refresh failed", plugin_id)
                failed = replace(self.state, error=f"{type(exc).__name__}: {exc}", refreshing=False)
                return self._set(failed)
            if context.cancel.is_set():
                logger.info("Plugin %s refresh cancelled", plugin_id)
                return self._set(replace(self.state, refreshing=False))
            return self._publish(items, started, listed_at)
        finally:
            if self.state.refreshing:
                # Even a plugin that raised SystemExit leaves no plugin marked busy.
                self._set(replace(self.state, refreshing=False))
            self.lock.release()

    def _publish(
        self, items: tuple[PluginItem, ...], started: float, listed_at: float
    ) -> PluginState:
        """Keep freshly listed items: cache them, prepare them for matching, log the times.

        The plugin's own code ran until `listed_at`; what follows is WinLauncher's
        work, so the log tells a slow plugin from slow preparation.
        """
        validated_at = time.perf_counter()
        refreshed = time.time()
        self._write_cache(items, refreshed)
        cached_at = time.perf_counter()
        state = self._set(PluginState(items, refreshed))
        done = time.perf_counter()
        logger.info(
            "Plugin %s refreshed: items=%d plugin_ms=%.0f validate_ms=%.0f cache_ms=%.0f "
            "prepare_ms=%.0f total_ms=%.0f",
            self.plugin.id,
            len(items),
            (listed_at - started) * 1000,
            (validated_at - listed_at) * 1000,
            (cached_at - validated_at) * 1000,
            (done - cached_at) * 1000,
            (done - started) * 1000,
        )
        return state

    def forget(self) -> None:
        """Drop the plugin's items, such as after signing out."""
        cache.forget(self.folder)
        self._set(PluginState())

    def _set(self, state: PluginState, *, prepare: bool = True) -> PluginState:
        """Publish a plugin's new state, preparing its items when they are new ones."""
        searchable = self.searchable
        if state.items is not self.state.items:
            searchable = searchable_items(state.items, prepare=prepare)
            self.budget.forget(self.plugin.id)
        # Writers serialize on lock after startup. Readers take one complete tuple
        # for ranking or one immutable state for status, never a pair of fields.
        self.searchable = searchable
        self.state = state
        return state

    def _write_cache(self, items: tuple[PluginItem, ...], refreshed: float) -> None:
        """Keep the items for the next start, with the plugin version that listed them."""
        listing = cache.CachedItems(items, refreshed, self.version)
        cache.save(self.folder, listing)

    def drop(self, key: str) -> None:
        """Remove one item from the listed and cached items."""
        state = self.state
        items = tuple(item for item in state.items if item.key != key)
        if len(items) == len(state.items):
            return
        if state.refreshed is not None:
            self._write_cache(items, state.refreshed)
        self._set(replace(state, items=items))


def validated_items(items: object) -> tuple[PluginItem, ...]:
    if items is None:
        raise PluginError("The plugin listed nothing.")
    result = []
    seen = set()
    for item in items:
        if not isinstance(item, PluginItem):
            raise PluginError(f"The plugin listed {type(item).__name__}, not PluginItem.")
        if item.key in seen:
            continue
        seen.add(item.key)
        result.append(item)
        if len(result) >= cache.MAX_ITEMS:
            break
    return tuple(result)
