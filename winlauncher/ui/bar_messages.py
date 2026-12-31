"""What the launcher bar says besides its results: messages, their summary and its status."""

from __future__ import annotations

from html import escape
from typing import TYPE_CHECKING

from PySide6.QtCore import QObject, Qt
from PySide6.QtWidgets import QLabel

from winlauncher.search.folder_only import FolderOnly, FolderOnlyReason
from winlauncher.search.on_demand import FolderWalk, WalkProgress, WalkState

if TYPE_CHECKING:
    from winlauncher.ui.window import LauncherWindow

NO_MATCHES = "No matches. Try a shorter name, another spelling or fewer filters."


def subfolder_explanation(only: FolderOnly, *, on_demand: bool) -> str:
    """Why the subfolders of the searched folder are left out, or searched on demand."""
    if on_demand:
        why = "The folder is excluded" if only.excluded else "Nothing below this folder is indexed"
        return f"{why}, so its subfolders are read on demand, which is slower."
    match only.reason:
        case FolderOnlyReason.EXCLUDED:
            return "The folder is excluded, so its subfolders are not searched."
        case FolderOnlyReason.NOT_INDEXED:
            return "Nothing below this folder is indexed."
        case FolderOnlyReason.TYPED_PATH:
            return f'A typed path lists one folder. in:"{only.folder}" adds indexed subfolders.'


def walk_status(progress: WalkProgress, max_seconds: int) -> str:
    """How far the on-demand search got, for the footer."""
    scanned = f"{progress.scanned:,}"
    match progress.state:
        case WalkState.READING:
            return f"Slow on-demand search  ·  {scanned} scanned…"
        case WalkState.UPDATING:
            return f"On-demand search  ·  {progress.found:,} kept, updating…"
        case WalkState.COMPLETE:
            return f"On-demand search  ·  {scanned} scanned"
        case WalkState.ENTRY_LIMIT:
            return f"On-demand search  ·  stopped at {scanned}"
        case WalkState.TIME_LIMIT:
            return f"On-demand search  ·  stopped at {scanned} ({max_seconds} s)"


def bar_label(name: str) -> QLabel:
    """A line of text in the bar, hidden while there is nothing to say."""
    label = QLabel()
    label.setObjectName(name)
    label.setWordWrap(True)
    label.hide()
    return label


class BarMessages(QObject):
    """The labels in place of missing results, below the results and at the bar's end."""

    def __init__(self, bar: LauncherWindow) -> None:
        super().__init__(bar)
        self.bar = bar
        self.catalog_count = 0
        self.content_search: str | None = None  # Offered while no name matches.
        self.empty = bar_label("message")
        self.empty.linkActivated.connect(self.search_contents)
        self.status = bar_label("status")
        self.status.setWordWrap(False)
        self.on_demand = bar_label("onDemand")
        self.on_demand.setWordWrap(False)
        self.activity = bar_label("activity")

    def show_searching(self) -> None:
        """Keep shown results until new ones replace them; clearing them per key flickers.

        Enter still opens a result of the typed query: the search session waits for it.
        """
        if self.bar.results.count() == 0:
            self.show("Searching…")

    def show_live_searching(self, label: str) -> None:
        """A plugin searches by itself, which may take a moment: no older results meanwhile."""
        self.show(f"Searching {label}…")

    def show_loading_plugins(self) -> None:
        self.show("Loading plugins…")

    def show_search_error(self, message: str) -> None:
        self.show(f"The search could not be completed: {message}")

    def show(self, message: str) -> None:
        """Say `message` instead of showing results."""
        self.bar.clear_results()
        self.content_search = None
        self.empty.setTextFormat(Qt.TextFormat.PlainText)
        self.empty.setText(message)
        self.empty.show()
        self.status.hide()
        self.bar.show_results_area(False)

    def show_summary(self, count: int, elapsed_ms: float, content_search: str | None) -> None:
        """How many results there are; without any, `content_search` is offered.

        Both say so if the search left out its folder's subfolders.
        """
        self.content_search = None if count else content_search
        only, walk = self.bar.folder_only, self.bar.walk
        self._say_no_matches(only, walk)
        # An empty query without history stays a bare search bar.
        self.empty.setVisible(
            not count
            and bool(self.bar.query.text().strip())
            and self.bar.calculation_row.calculation is None
        )
        noun = "result" if count == 1 else "results"
        status = f"{count} {noun}"
        # An on-demand search tells beside it what it covers (`show_walk`), and its time
        # is that of the reading, not of this pass.
        if walk is None:
            status += f"  ·  {elapsed_ms:.0f} ms"
            if searched := self._searched(only):
                status += f"  ·  {searched}"
        self.status.setText(status if count else "")
        left_out = only is not None and walk is None
        self.status.setToolTip(subfolder_explanation(only, on_demand=False) if left_out else "")
        self.status.setVisible(bool(count))
        self.bar.show_results_area(bool(count))

    def _say_no_matches(self, only: FolderOnly | None, walk: WalkProgress | None) -> None:
        place, note = _searched_place(only, walk) if only is not None else ("", "")
        if self.content_search is not None:
            self.empty.setTextFormat(Qt.TextFormat.RichText)
            offer = (
                f'No matching names{escape(place)}. <a href="contents">Search inside files</a>'
                f" (Enter): {escape(self.content_search)}"
            )
            self.empty.setText(f"{offer}<br>{escape(note)}" if note else offer)
            return
        self.empty.setTextFormat(Qt.TextFormat.PlainText)
        if walk is not None and walk.reading:
            self.empty.setText(f"Nothing found{place} yet. Still searching…")
        else:
            self.empty.setText(f"No matches{place}. {note}".rstrip() if place else NO_MATCHES)

    def _searched(self, only: FolderOnly | None) -> str:
        """What the results come from: the whole catalog or a single folder.

        The Explorer bar's narrow footer leaves it out where its chip tells already.
        """
        if self.bar.explorer_mode and (only is None or only.folder == self.bar.scope):
            return ""
        if only is None:
            return f"{self.catalog_count:,} indexed"
        return "this folder only (excluded)" if only.excluded else "this folder only"

    def show_walk(self, walk: FolderWalk | None) -> None:
        """How far the on-demand search below the folder got, or None without one."""
        if walk is not None:
            progress = walk.progress
            self.on_demand.setText(walk_status(progress, walk.max_seconds))
            explanation = subfolder_explanation(walk.only, on_demand=True)
            self.on_demand.setToolTip(f"{explanation} {_unread_part(progress)}".rstrip())
        self.on_demand.setVisible(walk is not None)

    def search_contents(self, *_link) -> None:
        """Replace the query with the offered content search, which runs at once."""
        if self.content_search is not None:
            self.bar.query.setText(self.content_search)

    def show_status(self, text: str) -> None:
        self.status.setText(text)
        self.status.show()
        self.bar.sizing.fit_height()

    def report_missing(self, name: str, *, refreshing: bool) -> None:
        note = "; WinLauncher refreshes its folder" if refreshing else ""
        self.show_status(f"{name} no longer exists{note}.")

    def set_activity(self, text: str) -> None:
        """Indexing activity and persistent problems, shown only while there are any."""
        self.activity.setText(text)
        self.activity.setVisible(bool(text))
        self.bar.sizing.fit_height()


def _searched_place(only: FolderOnly, walk: WalkProgress | None) -> tuple[str, str]:
    """Where a search in one folder looked, and what it left out."""
    name = only.folder.name or str(only.folder)
    if walk is None:
        return f" directly in {name}", subfolder_explanation(only, on_demand=False)
    return f" in {name} or its subfolders", _unread_part(walk)


def _unread_part(walk: WalkProgress) -> str:
    """What an on-demand search that hit a limit left unread, and how to search it."""
    if walk.state not in (WalkState.ENTRY_LIMIT, WalkState.TIME_LIMIT):
        return ""
    return f"Only the first {walk.scanned:,} entries were read; Tab into a subfolder for the rest."
