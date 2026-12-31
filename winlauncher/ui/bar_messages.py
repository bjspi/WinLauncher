"""What the launcher bar says besides its results: messages, their summary and its status."""

from __future__ import annotations

from html import escape
from typing import TYPE_CHECKING

from PySide6.QtCore import QObject, Qt
from PySide6.QtWidgets import QLabel

from winlauncher.search.folder_only import FolderOnly, FolderOnlyReason

if TYPE_CHECKING:
    from winlauncher.ui.window import LauncherWindow

NO_MATCHES = "No matches. Try a shorter name, another spelling or fewer filters."


def folder_only_explanation(only: FolderOnly) -> str:
    """Why the search leaves out the subfolders of its folder, and what to do about it."""
    match only.reason:
        case FolderOnlyReason.EXCLUDED:
            return "The folder is excluded, so its subfolders are not searched."
        case FolderOnlyReason.NOT_INDEXED:
            return "Nothing below this folder is indexed."
        case FolderOnlyReason.TYPED_PATH:
            return f'A typed path lists one folder. in:"{only.folder}" adds indexed subfolders.'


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
        only = self.bar.folder_only
        self._say_no_matches(only)
        # An empty query without history stays a bare search bar.
        self.empty.setVisible(
            not count
            and bool(self.bar.query.text().strip())
            and self.bar.calculation_row.calculation is None
        )
        noun = "result" if count == 1 else "results"
        status = f"{count} {noun}  ·  {elapsed_ms:.0f} ms"
        if searched := self._searched(only):
            status += f"  ·  {searched}"
        self.status.setText(status if count else "")
        self.status.setToolTip(folder_only_explanation(only) if only is not None else "")
        self.status.setVisible(bool(count))
        self.bar.show_results_area(bool(count))

    def _say_no_matches(self, only: FolderOnly | None) -> None:
        place = f" directly in {only.folder.name or only.folder}" if only is not None else ""
        reason = folder_only_explanation(only) if only is not None else ""
        if self.content_search is not None:
            self.empty.setTextFormat(Qt.TextFormat.RichText)
            offer = (
                f'No matching names{escape(place)}. <a href="contents">Search inside files</a>'
                f" (Enter): {escape(self.content_search)}"
            )
            self.empty.setText(f"{offer}<br>{escape(reason)}" if reason else offer)
            return
        self.empty.setTextFormat(Qt.TextFormat.PlainText)
        self.empty.setText(f"No matches{place}. {reason}" if reason else NO_MATCHES)

    def _searched(self, only: FolderOnly | None) -> str:
        """What the results come from: the whole catalog or a single folder.

        The Explorer bar's narrow footer leaves it out where its chip tells already.
        """
        if self.bar.explorer_mode and (only is None or only.folder == self.bar.scope):
            return ""
        if only is None:
            return f"{self.catalog_count:,} indexed"
        return "this folder only (excluded)" if only.excluded else "this folder only"

    def search_contents(self, *_link) -> None:
        """Replace the query with the offered content search, which runs at once."""
        if self.content_search is not None:
            self.bar.query.setText(self.content_search)

    def show_status(self, text: str) -> None:
        self.status.setText(text)
        self.status.show()
        self.bar.sizing.fit_height()

    def report_missing(self, name: str) -> None:
        self.show_status(f"{name} no longer exists; WinLauncher refreshes its folder.")

    def set_activity(self, text: str) -> None:
        """Indexing activity and persistent problems, shown only while there are any."""
        self.activity.setText(text)
        self.activity.setVisible(bool(text))
        self.bar.sizing.fit_height()
