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
from winlauncher.search.candidates import Candidate, read_candidates
from winlauncher.search.explorer import ExplorerDirectory
from winlauncher.search.native_engine import (
    log_native_failure,
    native_availability,
    native_required,
    rank_with_native,
    select_native,
)
from winlauncher.search.navigation import FolderNames, search_paths
from winlauncher.search.query import SearchQuery, SortOrder
from winlauncher.search.ranking import PriorityBand, Ranker, Ranking, SearchHit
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

    In an Explorer search, folders listed directly from the open folder stay
    visible even when a marker would exclude their contents from the catalog.
    """

    def __init__(self, exclusions: ExclusionPolicy, direct_entries: bool, skip_parent: Path | None):
        self.exclusions = exclusions
        self.direct_entries = direct_entries
        self.skip_parent = skip_parent

    def __call__(self, path_text: str, directory: bool, application: bool) -> bool:
        if self.direct_entries and directory:
            return True
        path = Path(path_text)
        if self.skip_parent is not None and path.parent == self.skip_parent:
            return False  # Do not let stale direct rows take a place in the subfolder heap.
        return self.exclusions.allows(path, directory=directory, application=application)

    def allows(self, candidate: Candidate) -> bool:
        directory = candidate.kind == ItemKind.FOLDER
        return self(candidate.path_text, directory, candidate.application_source)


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
        if query.navigation is not None:
            logger.info("Search started: engine=path_navigation")
            return _hide_fallbacks_unless_needed(
                search_paths(query, settings, cancel, self.store, self.folder_names()), query
            )
        if query.explorer and query.scope is not None:
            return self._search_explorer_folder(query, query.scope, settings, cancel)
        return _hide_fallbacks_unless_needed(self._rank(query, settings, cancel), query)

    def _search_explorer_folder(
        self,
        query: SearchQuery,
        folder: Path,
        settings: Settings,
        cancel: threading.Event | None,
    ) -> list[SearchHit]:
        """The folder's direct entries first, then matches from its subfolders.

        Direct entries are listed live, so they are current even before indexing.
        Subfolder matches come from the catalog and always rank below every direct
        entry; the catalog's copies of direct entries are left out.
        """
        if cancel is not None and cancel.is_set():
            return []
        storage.require_drive(folder)
        candidates = self.explorer.candidates(folder, query, cancel)
        if cancel is not None and cancel.is_set():
            return []
        direct = self._explorer_hits(query, settings, cancel, candidates)
        if cancel is not None and cancel.is_set():
            return []
        if len(direct) == settings.max_results and (
            query.include_low_priority or not direct[0].low_priority
        ):
            return direct
        deeper = self._explorer_hits(query, settings, cancel, None)
        if cancel is not None and cancel.is_set():
            return []
        logger.info(
            "Explorer search: entries=%d direct_hits=%d deeper_hits=%d",
            len(candidates),
            len(direct),
            len(deeper),
        )
        return _hide_fallbacks_unless_needed([*direct, *deeper], query)[: settings.max_results]

    def _explorer_hits(
        self,
        query: SearchQuery,
        settings: Settings,
        cancel: threading.Event | None,
        candidates: list[Candidate] | None,
    ) -> list[SearchHit]:
        hits = self._rank(query, settings, cancel, candidates)
        if query.include_low_priority:
            return hits
        # Folders sort first. A full heap containing fallback folders can hide
        # regular files. Only then repeat the pass with low rules excluded.
        if len(hits) == settings.max_results and any(
            hit.low_priority and hit.item.kind == ItemKind.FOLDER for hit in hits
        ):
            preferred = self._rank(query, _without_low_priority(settings), cancel, candidates)
            if preferred:
                return preferred
        return _hide_fallbacks_unless_needed(hits, query)

    def _rank(
        self,
        query: SearchQuery,
        settings: Settings,
        cancel: threading.Event | None,
        candidates: list[Candidate] | None = None,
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
        direct_entries = query.explorer and candidates is not None
        skip_parent = query.scope if query.explorer and candidates is None else None
        check = _ExclusionCheck(settings.exclusions(), direct_entries, skip_parent)
        if native is not None:
            try:
                return self._rank_native(native, query, settings, cancel, candidates, check)
            except Exception as exc:
                if content_search:
                    logger.exception("Rust content search failed")
                    raise RuntimeError(f"contains: the content search failed: {exc}") from exc
                if native_required():
                    raise
                log_native_failure(exc)
        return self._rank_python(query, settings, cancel, candidates, check)

    def _rank_native(
        self,
        native: ModuleType,
        query: SearchQuery,
        settings: Settings,
        cancel: threading.Event | None,
        candidates: list[Candidate] | None,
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
            candidates=candidates,
        )
        if cancel is not None and cancel.is_set():
            return []
        return [ranking.hit(candidate.to_item()) for candidate, ranking in kept]

    def _rank_python(
        self,
        query: SearchQuery,
        settings: Settings,
        cancel: threading.Event | None,
        candidates: list[Candidate] | None,
        check: _ExclusionCheck,
    ) -> list[SearchHit]:
        priorities = settings.priorities()
        ranker = Ranker(query)
        order = ResultOrder(query, ranker)
        best = _BestHits(settings.max_results)
        stream = candidates if candidates is not None else self._candidates(query, cancel)
        for candidate in stream:
            if cancel is not None and cancel.is_set():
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
        if cancel is not None and cancel.is_set():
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


def _hide_fallbacks_unless_needed(hits: list[SearchHit], query: SearchQuery) -> list[SearchHit]:
    """Low-priority hits appear only with `low:true` or when nothing else matched."""
    if query.include_low_priority:
        return hits
    preferred = [hit for hit in hits if not hit.low_priority]
    return preferred or hits
