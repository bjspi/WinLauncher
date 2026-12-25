"""Report catalog activity, refresh the search view and show the latest scan report."""

from __future__ import annotations

import logging
from collections.abc import Callable
from functools import partial

from PySide6.QtCore import QObject
from PySide6.QtWidgets import QPlainTextEdit

from winlauncher.catalog.model import ScanReport
from winlauncher.search.native_engine import warm_search_index
from winlauncher.ui.dialogs import run_modal
from winlauncher.ui.indexing import IndexJob, IndexJobKind, IndexScheduler
from winlauncher.ui.info_dialog import InfoDialog
from winlauncher.ui.line_icons import line_icon
from winlauncher.ui.search_session import SearchSession
from winlauncher.ui.status import StatusBoard
from winlauncher.ui.tasks import TaskCategory
from winlauncher.ui.theme import colors
from winlauncher.ui.tray import TrayMenu
from winlauncher.ui.window import LauncherWindow

logger = logging.getLogger(__name__)
DETAILS_HEIGHT = 120  # Scan errors and problems in the index status dialog.


class IndexStatus(QObject):
    """Report scans to the bar and tray and warm the index after the last repair."""

    def __init__(
        self,
        indexing: IndexScheduler,
        search: SearchSession,
        status: StatusBoard,
        window: LauncherWindow,
        tray: TrayMenu,
        rescan: Callable[[], None],
        parent: QObject,
    ) -> None:
        super().__init__(parent)
        self.indexing = indexing
        self.search = search
        self.status = status
        self.window = window
        self.tray = tray
        self.rescan = rescan
        self.indexing.started.connect(self._index_started)
        self.indexing.progress.connect(self._index_progress)
        self.indexing.completed.connect(self._index_completed)
        self.indexing.failed.connect(self._index_failed)

        self._update_catalog_count()

    def _index_started(self, job: IndexJob) -> None:
        """Announce full scans only. Folder and file refreshes follow the folder watcher,
        every few seconds in a busy folder; a line shown for a few milliseconds each
        time would make the open bar jump."""
        if job.kind == IndexJobKind.FULL:
            self.status.set_activity("Refreshing local catalog…")

    def _index_progress(self, count: int) -> None:
        self.status.set_activity(f"Refreshing catalog… {count:,} entries checked")

    def _index_completed(self, report: ScanReport) -> None:
        self._update_catalog_count()
        noun = "scan error" if len(report.errors) == 1 else "scan errors"
        errors = f"Last refresh: {len(report.errors)} {noun}" if report.errors else ""
        self.status.set_activity(errors)
        if not report.cancelled:
            # The prefetch pool runs one task at a time: the start list then uses the
            # fresh index, and the next keystroke never pays for reloading it.
            if not self.indexing.has_pending_work:
                self.warm_search_index()
            self.search.refresh()

    def warm_search_index(self) -> None:
        """Load the Rust engine's memory index for the current catalog in the background."""
        self.indexing.tasks.submit(
            TaskCategory.PREFETCH,
            partial(warm_search_index, self.indexing.store),
            lambda _report: None,
            lambda message: logger.info("Search index warm-up failed: %s", message),
        )

    def _index_failed(self, message: str) -> None:
        self.status.set_activity(f"Index failed: {message}")

    def _update_catalog_count(self) -> None:
        self.status.set_catalog_count(self.indexing.catalog_count)
        self.tray.set_catalog_count(self.indexing.catalog_count)
        self.window.messages.catalog_count = self.indexing.catalog_count

    def show_dialog(self) -> None:
        report = self.indexing.last_report
        dialog = InfoDialog("Index status", "", line_icon("activity", colors().accent), self.window)
        if report is None:
            dialog.subtitle.setText("The first full scan has not finished yet.")
        else:
            dialog.subtitle.setText(
                f"The last full scan took {report.elapsed:.2f} s."
                if not report.errors
                else f"The last full scan took {report.elapsed:.2f} s and hit some errors."
            )
            dialog.add_facts(
                [
                    ("Catalog entries", f"{self.indexing.catalog_count:,}"),
                    ("Indexed in the last full scan", f"{report.entries:,}"),
                    ("Excluded or skipped", f"{report.skipped:,}"),
                    ("Errors", f"{len(report.errors):,}"),
                ]
            )
            if problems := self.status.problem_text():
                dialog.add_widget(_details("Problems", problems))
            if report.errors:
                dialog.add_widget(_details("Scan errors", "\n".join(report.errors)))
        dialog.add_helper("Refresh now", lambda: (dialog.accept(), self.rescan()))
        dialog.add_button("Close", dialog.accept, primary=True)
        run_modal(dialog)
        dialog.deleteLater()


def _details(title: str, text: str) -> QPlainTextEdit:
    """Read-only lines, such as scan errors, below a status dialog's facts."""
    box = QPlainTextEdit(text)
    box.setReadOnly(True)
    box.setAccessibleName(title)
    box.setPlaceholderText(title)
    box.setMaximumHeight(DETAILS_HEIGHT)
    return box
