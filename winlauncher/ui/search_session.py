"""Debounced, cancellable launcher searches and the "Enter opens" contract.

Enter must open a result of the query the user currently sees typed. If that
query's results are not displayed yet, opening, running an app as administrator
and the Ctrl shortcuts for menu commands wait for them.

A live plugin's keyword (`Plugin.live_search`) hands the text to the plugin's own
search: after a longer pause in typing, on workers of their own, cancelled when
the text changes or the plugin's time is up.

Below a folder the catalog cannot answer for, an on-demand search (`ui/on_demand.py`)
reads the subfolders meanwhile; the query runs again as it finds more.
"""

from __future__ import annotations

import logging
import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from enum import Enum
from functools import partial
from pathlib import Path
from typing import TypeAlias

from PySide6.QtCore import QObject, QTimer, Signal

from winlauncher.catalog import long_paths, storage
from winlauncher.catalog.model import ItemKind
from winlauncher.commands import CtrlShortcut
from winlauncher.platform.gesture import ViewKind
from winlauncher.plugins.api import Plugin, PluginError
from winlauncher.plugins.host import PluginHost, PluginSearch
from winlauncher.plugins.search import PluginQuery, configured_keyword, merge_hits, plugin_query
from winlauncher.search.commands import CommandHit, search_commands
from winlauncher.search.folder_only import FolderOnly
from winlauncher.search.native_engine import native_availability
from winlauncher.search.on_demand import FolderWalk, WalkProgress, WalkState, may_walk
from winlauncher.search.query import SearchQuery
from winlauncher.search.query_parser import parse_query
from winlauncher.search.ranking import SearchHit
from winlauncher.search.service import SearchService
from winlauncher.search.syntax_help import HelpQuery, help_query, syntax_tips
from winlauncher.settings import Settings
from winlauncher.ui.on_demand import OnDemandSearch
from winlauncher.ui.result_rows import LauncherHit
from winlauncher.ui.tasks import BackgroundTasks, TaskCategory
from winlauncher.ui.window import LauncherWindow
from winlauncher.websites import WebsiteQuery, website_query

DEBOUNCE_MS = 40
# A live plugin may ask a server for each search: wait until typing really paused.
LIVE_DEBOUNCE_MS = 300
# While the bar is hidden, catalog changes renew its start list at most this often;
# opening the bar confirms the list with a fresh search anyway.
PREFETCH_INTERVAL_MS = 30_000
# Searching what an on-demand search has found so far takes longer the more that is.
# Rest this many times as long before the next pass, so that typing stays smooth.
WALK_SEARCH_REST = 3
# Words only: no filters, exclusions, quotes, wildcards, paths or navigation.
_PLAIN_WORDS = re.compile(r"[^:!*?\[\]\"\\/%~]+")
# What the typed text asks for: a file search, a website plus its file search, or
# one plugin's items.
# `?` asks for the search syntax instead.
LauncherQuery: TypeAlias = SearchQuery | WebsiteQuery | PluginQuery | HelpQuery
logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class SearchResults:
    hits: list[LauncherHit]
    elapsed_ms: float
    # Catalog hits whose file is gone; the catalog has not noticed yet.
    missing: frozenset[Path] = field(default_factory=frozenset)
    command_folder: Path | None = None
    problem: str = ""  # Why a live plugin found nothing, such as being signed out.
    # The catalog left out this folder's subfolders; `walk` tells how far an on-demand
    # search of them got for these hits.
    folder_only: FolderOnly | None = None
    walk: WalkProgress | None = None


@dataclass(frozen=True, slots=True)
class StartList:
    """The results of the empty query: favorites and recently opened items."""

    query: SearchQuery
    results: SearchResults


class PendingAction(Enum):
    """What the user asked of the selected result before its query's results arrived."""

    OPEN = "open"
    RUN_AS_ADMINISTRATOR = "run as administrator"


class SearchSession(QObject):
    open_requested = Signal(object, str)  # LauncherHit, history key of its file query
    run_as_administrator_requested = Signal(object)  # SearchHit of an app.

    def __init__(
        self,
        window: LauncherWindow,
        service: SearchService,
        tasks: BackgroundTasks,
        settings: Callable[[], Settings],
        parent: QObject | None = None,
        plugins: PluginHost | None = None,
    ):
        super().__init__(parent)
        self.window, self.service, self.tasks, self.settings = window, service, tasks, settings
        self.plugins = plugins
        self.running: threading.Event | None = None  # Cancel flag of the search in flight.
        self.refresh_pending = False  # The catalog changed during that search.
        self.displayed_query: LauncherQuery | None = None
        self.displayed_command_folder: Path | None = None
        self.displayed_in_explorer = False  # In the Explorer bar, which reads no subfolders.
        self.pending: PendingAction | CtrlShortcut | None = None
        # Kept ready while the bar is hidden, so it opens with its list at once.
        self.start_list: StartList | None = None
        self.prefetching: threading.Event | None = None  # Cancel flag of the prefetch.
        self.closed = False
        self.debounce = QTimer(self)
        self.debounce.setSingleShot(True)
        self.debounce.setInterval(DEBOUNCE_MS)
        self.debounce.timeout.connect(self.run)
        # Ends a live plugin's search that takes longer than it allows itself.
        self.live_timeout = QTimer(self)
        self.live_timeout.setSingleShot(True)
        self.live_timeout.timeout.connect(self._live_timed_out)
        self.on_demand = OnDemandSearch(tasks, self)
        self.on_demand.progressed.connect(self._walk_progressed)
        self.next_walk_search = 0.0  # `time.monotonic` of the earliest next pass.
        self.prefetch_later = QTimer(self)
        self.prefetch_later.setSingleShot(True)
        self.prefetch_later.setInterval(PREFETCH_INTERVAL_MS)
        self.prefetch_later.timeout.connect(self.prefetch_start_list)

    def plugins_loaded(self, plugins: PluginHost) -> None:
        """Reparse early input once the plugin targets and live search modes are known."""
        waiting = self._waiting_for_keyword()
        self.plugins = plugins
        if not self.window.isVisible() or not self.window.query.text().strip():
            return
        if not self._uses_keywords():
            return
        if waiting and self.pending is not None:
            targets = plugins.keywords(self.settings().plugins)
            if plugin_query(self.window.query.text(), targets) is None:
                self.pending = None  # The requested plugin failed to load or lost this route.
        self.run()

    def _uses_keywords(self) -> bool:
        return (
            self.window.scope is None and self.window.kind is None and not self.window.explorer_mode
        )

    def current_query(self) -> LauncherQuery:
        """The query as typed, with the filter buttons applied unless `type:` was typed."""
        if (help := help_query(self.window.query.text())) is not None:
            return help
        if self._uses_keywords():
            text = self.window.query.text()
            if self.plugins is not None:
                keywords = self.plugins.keywords(self.settings().plugins)
                if (plugin := plugin_query(text, keywords)) is not None:
                    self.window.show_kind(None)
                    return plugin
            website = website_query(text, self.settings().websites)
            if website is not None:
                self.window.show_kind(None)
                return website
        query = parse_query(self.window.query.text())
        # The compact bar of a file dialog has no folder: it searches everywhere.
        # An Explorer folder and the launcher's Tab chip both list their live entries
        # first, so a folder outside the indexed roots shows its contents too. A typed
        # path or `in:` names its own folder instead.
        chip = self.window.scope
        if chip is not None and query.scope is None and query.navigation is None:
            query = replace(query, scope=chip, explorer=True)
        if query.kind is None:
            query = replace(query, kind=self.window.kind)
        self.window.show_kind(query.kind)
        return query

    def text_changed(self) -> None:
        self.pending = None
        self._abandon_running()
        if (start := self._start_list_for_typed_query()) is not None:
            # Shown at once; a fresh search confirms it, invisibly when nothing changed.
            self._show(start.query, start.results)
            self.run()
            return
        live = self._live_plugin()
        if live is not None:
            if self._shows_other_query():  # Older results would pass for its answer.
                self.window.messages.show_live_searching(live.label)
            self.debounce.start(LIVE_DEBOUNCE_MS)
            return
        if self._shows_other_query():
            self.window.messages.show_searching()
        self.debounce.start(DEBOUNCE_MS)

    def _live_plugin(self) -> Plugin | None:
        """The live plugin whose keyword is typed, if one is."""
        try:
            query = self.current_query()
        except ValueError:
            return None
        if not isinstance(query, PluginQuery) or not query.live or self.plugins is None:
            return None
        return self.plugins.plugin(query.plugin_id)

    def run(self) -> None:
        self.debounce.stop()
        self._abandon_running()
        self.refresh_pending = False
        if self._waiting_for_keyword():
            self.displayed_query = None
            self.window.messages.show_loading_plugins()
            return
        try:
            query = self.current_query()
        except ValueError as exc:
            self.pending = self.displayed_query = None
            self.window.messages.show(str(exc))
            self.window.messages.show_walk(None)
            return
        if not self.on_demand.reads(self._on_demand_folder(query)):
            self._stop_walk()
        cancel = self.running = threading.Event()
        command_folder, walk = self._command_folder(query), self._walk_to_search(query)
        self.tasks.submit(
            _task_category(query),
            partial(self._work, query, self.settings(), cancel, command_folder, walk),
            partial(self._completed, cancel, query),
            partial(self._failed, cancel),
        )
        if (live := self._live_plugin()) is not None:
            self.live_timeout.start(live.search_timeout_ms)

    def _waiting_for_keyword(self) -> bool:
        """Keep Enter for the plugin instead of opening a coincidentally named file."""
        if self.plugins is not None or not self._uses_keywords():
            return False
        return configured_keyword(self.window.query.text(), self.settings().plugins)

    def _live_timed_out(self) -> None:
        if self.running is None or (live := self._live_plugin()) is None:
            return
        self._abandon_running()  # Tells the plugin to stop.
        self.displayed_query = None
        self.pending = None
        seconds = live.search_timeout_ms / 1000
        self.window.messages.show_search_error(f"{live.label} did not answer within {seconds:g} s.")

    def refresh(self, *, settings_changed: bool = False) -> None:
        """The catalog or personal signals changed; hidden windows search on next show.

        A busy folder changes the catalog every few seconds, so a hidden bar renews
        its start list once per `PREFETCH_INTERVAL_MS` rather than for each change.
        A live plugin's results do not come from the catalog: it is not asked again.
        A running search finishes first: restarted for each change, a long content
        search would never show its results. Changed settings do restart it.
        """
        if settings_changed:
            self._stop_walk()
            self.on_demand.forget()  # The folders were read by the old rules.
        if self.window.isVisible():
            if self._live_plugin() is not None:
                return
            if self.running is not None and not settings_changed:
                self.refresh_pending = True
            else:
                self.run()
            return
        self.displayed_query = None
        if not self.prefetch_later.isActive():
            self.prefetch_later.start()

    def _command_folder(self, query: LauncherQuery) -> Path | None:
        """Capture tool eligibility on the GUI thread, before submitting search work.

        `query.explorer` alone also describes Tab-scoped launcher searches. Tools
        need the actual Explorer session and plain text, without query syntax.
        """
        if not isinstance(query, SearchQuery) or not self._searches_explorer_folder(query):
            return None
        if not _plain_search_words(self.window.query.text()) or not _is_name_search(query):
            return None
        return query.scope

    def _searches_explorer_folder(self, query: SearchQuery) -> bool:
        """Whether the bar was opened by typing in Explorer's view of `query.scope`."""
        window = self.window
        return (
            window.explorer_mode
            and window.explorer_view is not None
            and window.view_kind is ViewKind.EXPLORER
            and window.scope is not None
            and query.scope == window.scope
        )

    def _is_displayed(self, query: LauncherQuery) -> bool:
        """Whether the list shows `query`'s results, including whether it offers tools."""
        return (
            self.displayed_query == query
            and self.displayed_command_folder == self._command_folder(query)
            and self.displayed_in_explorer == self.window.explorer_mode
        )

    def prefetch_start_list(self) -> None:
        """Recompute the start list in the background while the bar is hidden."""
        if self.closed or self.window.isVisible():
            return
        query = replace(parse_query(""), kind=self.window.kind)
        if self.prefetching is not None:
            self.prefetching.set()
        cancel = self.prefetching = threading.Event()
        self.tasks.submit(
            TaskCategory.PREFETCH,
            partial(self._work, query, self.settings(), cancel),
            partial(self._prefetched, cancel, query),
            lambda message: logger.info("Start list prefetch failed: %s", message),
        )

    def _prefetched(
        self, cancel: threading.Event, query: SearchQuery, result: SearchResults
    ) -> None:
        if cancel is not self.prefetching:
            return
        self.prefetching = None
        self.start_list = StartList(query, result)

    def _start_list_for_typed_query(self) -> StartList | None:
        if self.start_list is None:
            return None
        try:
            query = self.current_query()
        except ValueError:
            return None
        return self.start_list if query == self.start_list.query else None

    def request_open(self, hit: LauncherHit | None) -> None:
        self._request_action(hit, PendingAction.OPEN)

    def request_run_as_administrator(self, hit: LauncherHit | None) -> None:
        self._request_action(hit, PendingAction.RUN_AS_ADMINISTRATOR)

    def request_ctrl_shortcut(self, modifier: CtrlShortcut) -> None:
        self._request_action(self.window.selected_hit(), modifier)

    def _request_action(
        self, hit: LauncherHit | None, action: PendingAction | CtrlShortcut
    ) -> None:
        """Wait for the typed query before deciding which action fits the result."""
        try:
            query = self.current_query()
        except ValueError:
            return
        if not self._is_displayed(query) or (hit is None and self.running is not None):
            self.pending = action
            self.run()
            return
        if hit is None:
            if self._walk_may_add(query):
                self.pending = action
            return
        if action is PendingAction.OPEN:
            files = _file_query(query)
            self.open_requested.emit(hit, files.history_key if files else "")
            return
        app = isinstance(hit, SearchHit) and hit.item.kind == ItemKind.APP
        if app and action in (PendingAction.RUN_AS_ADMINISTRATOR, CtrlShortcut.CTRL_SHIFT):
            self.run_as_administrator_requested.emit(hit)
        elif isinstance(action, CtrlShortcut) and not self.window.calculation_row.selected:
            self.window.interaction.run_shortcut(self.window.selected_row(), action)

    def window_hidden(self) -> None:
        self.pending = None
        self.debounce.stop()
        self.prefetch_later.stop()  # Renewed right below.
        self._abandon_running()
        self._stop_walk()
        self.service.explorer.clear()
        self.prefetch_start_list()

    def close(self) -> None:
        """Stop searching for good; hiding the bar while quitting starts nothing new."""
        self.closed = True
        self.debounce.stop()
        self.prefetch_later.stop()
        self._abandon_running()
        self._stop_walk()
        self.service.explorer.clear()
        if self.prefetching is not None:
            self.prefetching.set()

    def _shows_other_query(self) -> bool:
        try:
            return not self._is_displayed(self.current_query())
        except ValueError:
            return True

    def _abandon_running(self) -> None:
        self.live_timeout.stop()
        if self.running is not None:
            self.running.set()
            self.running = None

    def _stop_walk(self) -> None:
        self.on_demand.stop()
        self.window.messages.show_walk(None)

    def _on_demand_folder(self, query: LauncherQuery) -> Path | None:
        """The folder whose subfolders `query` may read on demand. A typed path lists one
        folder and the Explorer bar completes names, so neither does."""
        if self.window.explorer_mode or not isinstance(query, SearchQuery):
            return None
        return query.scope if query.navigation is None else None

    def _walk_to_search(self, query: LauncherQuery) -> FolderWalk | None:
        """What `query` can use of its folder's subfolders: their walk, or a kept one at first.

        A content search leaves out what is kept: it reads files, some of which may be
        excluded by now, and is repeated after the new walk anyway.
        """
        walk = self.on_demand.known(self._on_demand_folder(query))
        if walk is None or not isinstance(query, SearchQuery) or query.content_text is None:
            return walk
        current = walk is self.on_demand.walk and walk.progress.state is not WalkState.UPDATING
        return walk if current else None

    def _follow_walk(self, query: LauncherQuery, result: SearchResults) -> WalkProgress | None:
        """How much of the folder's subfolders `result` includes from an on-demand search,
        which starts here where the catalog cannot answer."""
        only = result.folder_only
        if (
            only is None
            or self._on_demand_folder(query) is None
            or not may_walk(only, self.settings())
        ):
            self._stop_walk()
            return None
        used_kept = result.walk is not None and not self.on_demand.reads(only.folder)
        self.on_demand.start(only, self.settings())
        self.next_walk_search = time.monotonic() + WALK_SEARCH_REST * result.elapsed_ms / 1000
        if used_kept:
            return replace(result.walk, state=WalkState.UPDATING)
        return result.walk or WalkProgress()

    def _walk_progressed(self) -> None:
        """Show how far the on-demand search got, and search again what it has found."""
        if self.displayed_query is None:
            return  # A message, such as a mistake in the query, took the results' place.
        self.window.messages.show_walk(self.on_demand.walk)
        if self.running is None and not self.debounce.isActive() and self._walk_has_more():
            self.run()

    def _walk_may_add(self, query: LauncherQuery) -> bool:
        """Whether an on-demand search was unfinished in the shown results of `query`."""
        shown = self.window.walk
        browses = isinstance(query, SearchQuery) and query.browses_folder
        return shown is not None and shown.reading and not browses

    def _walk_has_more(self) -> bool:
        """Whether to repeat the shown search, since the walk went on after it.

        While it reads, that takes new entries and a rest between passes; a content search
        reads files, so it waits for all of them.
        """
        walk, query, shown = self.on_demand.walk, self.displayed_query, self.window.walk
        if walk is None or query is None or shown is None or not self._walk_may_add(query):
            return False
        progress = walk.progress
        if not progress.reading:
            return True
        rested = time.monotonic() >= self.next_walk_search
        return rested and progress.found > shown.found and query.content_text is None

    def _work(
        self,
        query: LauncherQuery,
        settings: Settings,
        cancel: threading.Event,
        command_folder: Path | None = None,
        walk: FolderWalk | None = None,
    ) -> SearchResults:
        """Search the catalog; a website or a plugin's keyword answers above the files.

        A plugin keyword puts that plugin's items first and still searches the
        catalog for the same text, so the keyword takes no word away from it;
        `@keyword` leaves the catalog out. Plain word searches merge the items of
        every enabled plugin into the files by score. Runs on a worker, so it also
        checks which found files still exist.
        """
        started = time.perf_counter()
        hits: list[LauncherHit] = []
        limit = settings.max_results
        plugins = PluginSearch()
        only = progress = None
        if isinstance(query, HelpQuery):
            plugin_tips = self.plugins.tips(settings.plugins) if self.plugins is not None else []
            keywords = self._plugin_keywords(settings)
            hits.extend(syntax_tips(query, settings.websites, keywords, plugin_tips))
        elif isinstance(query, PluginQuery) and query.live and self.plugins is not None:
            try:
                plugins = self.plugins.live_search(query, settings.plugins, limit, cancel)
            except PluginError as exc:
                elapsed_ms = (time.perf_counter() - started) * 1000
                return SearchResults([], elapsed_ms, problem=str(exc))
            hits.extend(plugins.hits)
        elif isinstance(query, PluginQuery):
            plugins = self._search_plugins(query, settings, cancel)
            hits.extend(plugins.hits)
        elif isinstance(query, WebsiteQuery):
            hits.append(query.target())
        if (files := _file_query(query)) is not None:
            outcome = self.service.outcome(files, settings, cancel=cancel, walk=walk)
            found, only, progress = outcome.hits, outcome.folder_only, outcome.walk
            # Only a plain search adds every plugin; a keyword already named one.
            if isinstance(query, SearchQuery):
                plugins = self._search_plugins(files, settings, cancel)
                found = merge_hits(found, plugins.hits, limit, files.sort)
            hits.extend(found)
        if command_folder is not None and isinstance(query, SearchQuery) and not cancel.is_set():
            commands = search_commands(
                settings.menu_commands, query, command_folder, fuzzy=settings.explorer_tools_fuzzy
            )
            hits = _with_commands(hits, commands, settings.explorer_tools_first)
        hits = [] if cancel.is_set() else hits[:limit]
        elapsed_ms = (time.perf_counter() - started) * 1000
        logger.info(
            "Search finished: elapsed_ms=%.1f hits=%d cancelled=%s plugins=%s",
            elapsed_ms,
            len(hits),
            cancel.is_set(),
            plugins.summary(),
        )
        return SearchResults(
            hits,
            elapsed_ms,
            _missing_files(hits),
            command_folder,
            folder_only=only,
            walk=progress,
        )

    def _plugin_keywords(self, settings: Settings) -> dict[str, str]:
        """Each enabled plugin keyword and the plugin it searches, for the syntax help."""
        if self.plugins is None:
            return {}
        labels = {}
        for keyword, target in self.plugins.keywords(settings.plugins).items():
            plugin = self.plugins.plugin(target.plugin_id)
            labels[keyword] = plugin.label if plugin is not None else target.plugin_id
        return labels

    def _search_plugins(
        self, query: SearchQuery | PluginQuery, settings: Settings, cancel: threading.Event
    ) -> PluginSearch:
        if self.plugins is None:
            return PluginSearch()
        return self.plugins.search(
            query,
            settings.plugins,
            settings.max_results,
            cancel=cancel,
            time_limit_ms=settings.plugin_time_limit_ms,
        )

    def _completed(
        self,
        cancel: threading.Event,
        query: LauncherQuery,
        result: SearchResults,
    ) -> None:
        if cancel is not self.running:
            return
        self.running = None
        self.live_timeout.stop()
        if result.problem:
            self.displayed_query = query
            self.pending = None
            self.window.messages.show_search_error(result.problem)
            return
        if self.start_list is not None and query == self.start_list.query:
            self.start_list = StartList(query, result)
        if not self.window.isVisible():
            self.displayed_query = None
            return
        self._show(query, result)
        pending, self.pending = self.pending, None
        if pending is not None:
            self._request_action(self.window.selected_hit(), pending)
        if self.window.isVisible() and (self.refresh_pending or self._walk_has_more()):
            self.run()

    def _show(self, query: LauncherQuery, result: SearchResults) -> None:
        same_query = self._is_displayed(query)
        self.displayed_query = query
        self.displayed_command_folder = result.command_folder
        self.displayed_in_explorer = self.window.explorer_mode
        walk = self._follow_walk(query, result)
        files = _file_query(query)
        terms = files or (query.search if isinstance(query, PluginQuery) else None)
        names_known = walk is None or not walk.reading
        offer = (
            content_search_text(self.window.query.text())
            if not result.hits and files is not None and files.content_text is None and names_known
            else None
        )
        self.window.set_results(
            result.hits,
            result.elapsed_ms,
            preserve_selection=same_query,
            query=terms,
            missing=result.missing,
            content_search=offer,
            folder_only=result.folder_only,
            walk=walk,
        )
        self.window.messages.show_walk(self.on_demand.walk)

    def _failed(self, cancel: threading.Event, message: str) -> None:
        if cancel is not self.running:
            return
        self.running = None
        self.live_timeout.stop()
        self.displayed_query = None
        self.pending = None
        self.window.messages.show_search_error(message)
        self.window.messages.show_walk(None)


def _file_query(query: LauncherQuery) -> SearchQuery | None:
    """The catalog search behind `query`; a website or plugin query may have none."""
    if isinstance(query, HelpQuery):
        return None
    if isinstance(query, WebsiteQuery | PluginQuery):
        return query.files
    return query


def _task_category(query: LauncherQuery) -> TaskCategory:
    """Direct navigation and a search in a folder may wait for a network share, and a
    live plugin for its server, so each has its own workers."""
    if isinstance(query, PluginQuery) and query.live:
        return TaskCategory.LIVE_SEARCH
    files = _file_query(query)
    if files is not None and files.scope is not None:
        return TaskCategory.EXPLORER
    navigates = files is not None and files.navigation is not None
    return TaskCategory.NAVIGATION if navigates else TaskCategory.SEARCH


def content_search_text(text: str) -> str | None:
    """`contains:` for typed words that matched no name, if the Rust engine can run it.

    Text with any query syntax is left alone: turning it into a content search could
    change what its filters mean.
    """
    words = text.strip()
    if not _plain_search_words(words):
        return None
    if native_availability().module is None:
        return None
    return f'contains:"{words}"'


def _plain_search_words(text: str) -> bool:
    """Whether text is ordinary name-search words, without filters or exclusions."""
    return (
        bool(text.strip())
        and bool(_PLAIN_WORDS.fullmatch(text))
        and not any(word.startswith("-") for word in text.split())
    )


def _is_name_search(query: SearchQuery) -> bool:
    """Whether `query` only matches names in its Explorer folder, without any filter.

    Plain-looking text can still parse into a filter or another match mode, so the
    parsed query is compared with one that carries nothing but its terms.
    """
    name_search = SearchQuery(
        terms=query.terms, spellings=query.spellings, scope=query.scope, explorer=True
    )
    return query == name_search


def _with_commands(
    hits: list[LauncherHit], commands: list[CommandHit], tools_first: bool
) -> list[LauncherHit]:
    """Keep direct entries and deeper matches ordered, inserting a tool group."""
    if not commands:
        return hits
    if tools_first:
        return [*commands, *hits]
    folder = commands[0].folder
    direct: list[LauncherHit] = []
    deeper: list[LauncherHit] = []
    for hit in hits:
        if isinstance(hit, SearchHit) and hit.item.path.parent == folder:
            direct.append(hit)
        else:
            deeper.append(hit)
    return [*direct, *commands, *deeper]


def _missing_files(hits: list[LauncherHit]) -> frozenset[Path]:
    """Found files that no longer exist; unreadable ones count as present.

    Only files on a drive that answers are checked: a dead server reports all its
    files as not found, and asking it directly would hold the search for seconds.
    """
    answering: dict[str, bool] = {}  # Drive or share root -> it answers.
    missing = set()
    for hit in hits:
        if not isinstance(hit, SearchHit):
            continue
        path = hit.item.path
        if path.anchor not in answering:
            answering[path.anchor] = storage.drive_state(path) is storage.DriveState.PRESENT
        if answering[path.anchor] and _is_gone(path):
            missing.add(path)
    return frozenset(missing)


def _is_gone(path: Path) -> bool:
    try:
        long_paths.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return True
    except OSError:
        return False  # Denied or unreadable: it may well still be there.
    return False
