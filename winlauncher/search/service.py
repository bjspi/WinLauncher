"""Search use case: stream candidates, rank them, keep the best, apply exclusions.

Three things keep broad searches cheap without changing their results:

- Candidates are plain catalog rows; `Path` objects and `SearchHit`s are built
  only for the hits that are finally displayed.
- Text is compared in the normalized form the catalog stores.
- Once the result list is full, a candidate whose best possible sort key cannot
  beat the weakest kept hit is skipped before any text matching.
"""

from __future__ import annotations

import heapq
import itertools
import logging
import threading
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from pathlib import Path
from types import ModuleType

from winlauncher.catalog import storage
from winlauncher.catalog.exclusions import ExclusionPolicy
from winlauncher.catalog.model import ItemKind
from winlauncher.catalog.priority import PriorityDecision, SearchPriority
from winlauncher.catalog.store import CatalogStore
from winlauncher.search.candidates import (
    Candidate,
    CandidateRow,
    candidate_from_row,
    read_candidates,
)
from winlauncher.search.explorer import ExplorerDirectory
from winlauncher.search.folder_only import FolderOnly, folder_only
from winlauncher.search.native_engine import (
    log_native_failure,
    native_availability,
    native_required,
    rank_with_native,
    select_native,
)
from winlauncher.search.navigation import FolderNames, search_paths
from winlauncher.search.on_demand import FolderWalk, WalkProgress
from winlauncher.search.query import SearchQuery, SortOrder
from winlauncher.search.ranking import (
    PriorityBand,
    Ranker,
    Ranking,
    SearchHit,
    hide_fallbacks_unless_needed,
)
from winlauncher.settings import Settings

SortKey = tuple  # Compared lexicographically; smaller keys rank first.
logger = logging.getLogger(__name__)


class ResultOrder:
    """Sort keys for one query. Low-priority hits always follow the others.

    In a folder scope (an Explorer search), the folder's direct entries come
    before deeper matches; relevance orders hits within each group.
    """

    def __init__(self, query: SearchQuery, ranker: Ranker):
        self.order = query.sort
        self.ranker = ranker
        self.scope_key = ranker.filters.scope_key
        self.explorer = query.explorer

    def key(self, candidate: Candidate, ranking: Ranking) -> SortKey:
        if self.order == SortOrder.SCORE:
            return (*self._groups(candidate, ranking.band), -ranking.score, *_ties(candidate))
        return self._unscored_key(candidate, ranking.band)

    def best_possible_key(self, candidate: Candidate, priority: PriorityDecision) -> SortKey:
        """A key no worse than the candidate's real key, computed without matching text."""
        band = self.ranker.band(priority)
        if self.order == SortOrder.SCORE:
            bound = self.ranker.best_possible_score(candidate, priority)
            return (*self._groups(candidate, band), -bound)
        return self._unscored_key(candidate, band)

    def _groups(self, candidate: Candidate, band: PriorityBand) -> tuple:
        folder = (candidate.kind != ItemKind.FOLDER,) if self.explorer else ()
        return (*folder, band, 0 if self._is_direct_entry(candidate) else 1)

    def _unscored_key(self, candidate: Candidate, band: PriorityBand) -> SortKey:
        low = band == PriorityBand.FALLBACK
        folder = (candidate.kind != ItemKind.FOLDER,) if self.explorer else ()
        if self.order == SortOrder.NAME:
            return *folder, low, *_ties(candidate)
        return *folder, low, -candidate.modified, candidate.path_text

    def _is_direct_entry(self, candidate: Candidate) -> bool:
        if self.scope_key is None:
            return True
        parent_key = candidate.identity[:-1].rpartition("/")[0] + "/"
        return parent_key == self.scope_key


def _ties(candidate: Candidate) -> tuple[str, str]:
    return candidate.name.casefold(), candidate.path_text


@dataclass(slots=True)
class _Kept:
    key: SortKey
    candidate: Candidate
    ranking: Ranking

    def __lt__(self, other: _Kept) -> bool:
        # Reversed, so the heap root is the weakest kept hit.
        return self.key > other.key


class _BestHits:
    """Keeps the best `limit` candidates in O(limit) memory while they stream in."""

    def __init__(self, limit: int):
        self.limit = limit
        self._heap: list[_Kept] = []

    def could_keep(self, best_possible_key: SortKey) -> bool:
        """False only if even the best possible key loses to the weakest kept one."""
        return len(self._heap) < self.limit or not best_possible_key > self._heap[0].key

    def would_keep(self, key: SortKey) -> bool:
        return len(self._heap) < self.limit or key < self._heap[0].key

    def add(self, key: SortKey, candidate: Candidate, ranking: Ranking) -> None:
        kept = _Kept(key, candidate, ranking)
        if len(self._heap) < self.limit:
            heapq.heappush(self._heap, kept)
        else:
            heapq.heapreplace(self._heap, kept)

    def hits(self) -> list[SearchHit]:
        ordered = sorted(self._heap, key=lambda kept: kept.key)
        return [kept.ranking.hit(kept.candidate.to_item()) for kept in ordered]


class _ExclusionCheck:
    """Exclusions for hits that would be kept; the check may probe the disk.

    Entries read live from a folder the user opened follow the rule of all live
    listings, `ExclusionPolicy.allows_listed`.
    """

    def __init__(self, exclusions: ExclusionPolicy, live_entries: bool, skip_parent: Path | None):
        self.exclusions = exclusions
        self.live_entries = live_entries
        self.skip_parent = skip_parent

    def __call__(self, path_text: str, directory: bool, application: bool) -> bool:
        path = Path(path_text)
        if self.live_entries:
            return self.exclusions.allows_listed(path, directory=directory)
        if self.skip_parent is not None and path.parent == self.skip_parent:
            return False  # Do not let stale direct rows take a place in the subfolder heap.
        return self.exclusions.allows(path, directory=directory, application=application)

    def allows(self, candidate: Candidate) -> bool:
        directory = candidate.kind == ItemKind.FOLDER
        return self(candidate.path_text, directory, candidate.application_source)


@dataclass(frozen=True, slots=True)
class SearchOutcome:
    """The hits of one search, and the folder whose subfolders the catalog left out, if any.

    `walk` tells how much of those subfolders the hits include from an on-demand search.
    """

    hits: list[SearchHit]
    folder_only: FolderOnly | None = None
    walk: WalkProgress | None = None


class SearchService:
    def __init__(
        self,
        store: CatalogStore,
        folder_names: Callable[[], FolderNames] = FolderNames,
    ):
        """`folder_names` names what `%NAME%` and `shell:` reach beside environment
        variables, such as the Windows known folders; the platform layer supplies them."""
        self.store = store
        self.folder_names = folder_names
        self.explorer = ExplorerDirectory()

    def search(
        self, query: SearchQuery, settings: Settings, *, cancel: threading.Event | None = None
    ) -> list[SearchHit]:
        """The hits alone; `outcome` also tells what the search left out."""
        return self.outcome(query, settings, cancel=cancel).hits

    def outcome(
        self,
        query: SearchQuery,
        settings: Settings,
        *,
        cancel: threading.Event | None = None,
        walk: FolderWalk | None = None,
    ) -> SearchOutcome:
        """`walk` stands in for the catalog below its folder where that cannot answer."""
        if _cancelled(cancel):
            return SearchOutcome([])
        # One policy per search: it remembers which folders hold a marker.
        exclusions = settings.exclusions()
        if query.navigation is not None:
            return self._navigate(query, settings, exclusions, cancel)
        if query.scope is not None:
            return self._search_scope(query, query.scope, settings, exclusions, cancel, walk)
        return SearchOutcome(self._catalog_hits(query, settings, exclusions, cancel))

    def _navigate(
        self,
        query: SearchQuery,
        settings: Settings,
        exclusions: ExclusionPolicy,
        cancel: threading.Event | None,
    ) -> SearchOutcome:
        logger.info("Search started: engine=path_navigation")
        names = self.folder_names()
        found = search_paths(query, settings, exclusions, cancel, self.store, names)
        if found.folder is None:
            return SearchOutcome(found.hits)
        only = folder_only(found.folder, exclusions, self.store, typed_path=True)
        return SearchOutcome(found.hits, only)

    def _search_scope(
        self,
        query: SearchQuery,
        folder: Path,
        settings: Settings,
        exclusions: ExclusionPolicy,
        cancel: threading.Event | None,
        walk: FolderWalk | None,
    ) -> SearchOutcome:
        """Explorer and the scope chip list `folder` live. `in:` filters the catalog, with
        its learned order; it reads the folder live only if the catalog cannot answer.

        A disconnected drive still has its catalog entries for `in:`.
        """
        state = storage.drive_state(folder)
        if state is storage.DriveState.UNRESPONSIVE or (
            query.explorer and state is storage.DriveState.MISSING
        ):
            raise storage.DriveUnavailable(storage.unavailable_message(folder, state))
        if _cancelled(cancel):
            return SearchOutcome([])
        only = None
        if state is storage.DriveState.PRESENT and storage.is_folder(folder):
            only = folder_only(folder, exclusions, self.store)
        if only is None and not query.explorer:
            return SearchOutcome(self._catalog_hits(query, settings, exclusions, cancel))
        live = replace(query, explorer=True)
        below: list[CandidateRow] | None = None if only is None else []
        progress = None
        if only is not None and walk is not None and walk.folder == folder:
            progress = walk.progress  # Read first, so it never claims more than was searched.
            # Without anything to search for, the chip lists the folder as its path does.
            if not query.browses_folder:
                below = walk.rows()
        hits = self._search_live_folder(live, folder, settings, exclusions, cancel, below)
        return SearchOutcome(hits, only, progress)

    def _catalog_hits(
        self,
        query: SearchQuery,
        settings: Settings,
        exclusions: ExclusionPolicy,
        cancel: threading.Event | None,
    ) -> list[SearchHit]:
        hits = self._rank(query, settings, exclusions, cancel)
        return hide_fallbacks_unless_needed(hits, query)

    def _search_live_folder(
        self,
        query: SearchQuery,
        folder: Path,
        settings: Settings,
        exclusions: ExclusionPolicy,
        cancel: threading.Event | None,
        below: list[CandidateRow] | None,
    ) -> list[SearchHit]:
        """The folder's direct entries first, then those of its subfolders.

        Direct entries are listed live, so they are current even before indexing.
        Subfolder matches always rank below every direct entry. They come from `below`,
        or with None from the catalog, whose copies of direct entries are left out.
        """
        listing = self.explorer.rows(folder, query, cancel)
        if _cancelled(cancel):
            return []
        direct = self._explorer_hits(query, settings, exclusions, cancel, listing)
        if _cancelled(cancel):
            return []
        nothing_below = below is not None and not below
        if nothing_below or (
            len(direct) == settings.max_results
            and (query.include_low_priority or not direct[0].low_priority)
        ):
            return direct
        deeper = self._explorer_hits(query, settings, exclusions, cancel, below)
        if _cancelled(cancel):
            return []
        logger.info(
            "Explorer search: entries=%d direct_hits=%d deeper_hits=%d",
            len(listing),
            len(direct),
            len(deeper),
        )
        return hide_fallbacks_unless_needed([*direct, *deeper], query)[: settings.max_results]

    def _explorer_hits(
        self,
        query: SearchQuery,
        settings: Settings,
        exclusions: ExclusionPolicy,
        cancel: threading.Event | None,
        live_rows: list[CandidateRow] | None,
    ) -> list[SearchHit]:
        hits = self._rank(query, settings, exclusions, cancel, live_rows)
        if query.include_low_priority:
            return hits
        # Folders sort first. A full heap containing fallback folders can hide
        # regular files. Only then repeat the pass with low rules excluded.
        if len(hits) == settings.max_results and any(
            hit.low_priority and hit.item.kind == ItemKind.FOLDER for hit in hits
        ):
            ordinary = _without_low_priority(settings)
            preferred = self._rank(query, ordinary, exclusions, cancel, live_rows)
            if preferred:
                return preferred
        return hide_fallbacks_unless_needed(hits, query)

    def _rank(
        self,
        query: SearchQuery,
        settings: Settings,
        exclusions: ExclusionPolicy,
        cancel: threading.Event | None,
        live_rows: list[CandidateRow] | None = None,
    ) -> list[SearchHit]:
        """Rank with the Rust engine; Python only when Rust is unavailable or failed."""
        native = select_native()
        content_search = query.content_text is not None
        if content_search and native is None:
            reason = native_availability().reason or "It is turned off for this run."
            raise ValueError(f"contains: needs the Rust search engine. {reason}")
        logger.info(
            "Search started: engine=%s content_filter=%s",
            "rust" if native is not None else "python",
            content_search,
        )
        live_entries = query.explorer and live_rows is not None
        skip_parent = query.scope if query.explorer and live_rows is None else None
        check = _ExclusionCheck(exclusions, live_entries, skip_parent)
        if native is not None:
            try:
                return self._rank_native(native, query, settings, cancel, live_rows, check)
            except Exception as exc:
                if content_search:
                    logger.exception("Rust content search failed")
                    raise RuntimeError(f"contains: the content search failed: {exc}") from exc
                if native_required():
                    raise
                log_native_failure(exc)
        return self._rank_python(query, settings, cancel, live_rows, check)

    def _rank_native(
        self,
        native: ModuleType,
        query: SearchQuery,
        settings: Settings,
        cancel: threading.Event | None,
        live_rows: list[CandidateRow] | None,
        check: _ExclusionCheck,
    ) -> list[SearchHit]:
        kept = rank_with_native(
            native,
            self.store,
            query,
            settings.priorities(),
            Ranker(query),
            settings.max_results,
            check,
            cancel=cancel,
            content_search_threads=settings.content_search_threads,
            live_rows=live_rows,
        )
        if _cancelled(cancel):
            return []
        return [ranking.hit(candidate.to_item()) for candidate, ranking in kept]

    def _rank_python(
        self,
        query: SearchQuery,
        settings: Settings,
        cancel: threading.Event | None,
        live_rows: list[CandidateRow] | None,
        check: _ExclusionCheck,
    ) -> list[SearchHit]:
        priorities = settings.priorities()
        ranker = Ranker(query)
        order = ResultOrder(query, ranker)
        best = _BestHits(settings.max_results)
        stream = (
            map(candidate_from_row, live_rows)
            if live_rows is not None
            else self._candidates(query, cancel)
        )
        for candidate in stream:
            if _cancelled(cancel):
                return []
            priority = priorities.evaluate(candidate)
            if not ranker.eligible(candidate, priority):
                continue
            if not best.could_keep(order.best_possible_key(candidate, priority)):
                continue
            ranking = ranker.rank(candidate, priority)
            if ranking is None:
                continue
            key = order.key(candidate, ranking)
            # Marker probes touch the disk, so only hits that would be kept pay for them.
            if best.would_keep(key) and check.allows(candidate):
                best.add(key, candidate, ranking)
        if _cancelled(cancel):
            return []
        return best.hits()

    def _candidates(
        self, query: SearchQuery, cancel: threading.Event | None
    ) -> Iterator[Candidate]:
        literal = read_candidates(self.store, query, cancel=cancel)
        if not query.uses_fuzzy_pass:
            return literal
        fuzzy = read_candidates(self.store, query, fuzzy=True, cancel=cancel)
        return itertools.chain(literal, fuzzy)


def _cancelled(cancel: threading.Event | None) -> bool:
    return cancel is not None and cancel.is_set()


def _without_low_priority(settings: Settings) -> Settings:
    def exclude_low(rules: tuple) -> tuple:
        return tuple(
            replace(rule, search_priority=SearchPriority.IGNORED)
            if rule.search_priority == SearchPriority.LOW
            else rule
            for rule in rules
        )

    return replace(
        settings,
        folder_priorities=exclude_low(settings.folder_priorities),
        name_priorities=exclude_low(settings.name_priorities),
        extension_priorities=exclude_low(settings.extension_priorities),
        attribute_priorities=exclude_low(settings.attribute_priorities),
    )
