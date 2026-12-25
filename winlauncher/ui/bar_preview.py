"""Manage the optional preview pane as the selection and launcher mode change."""

from __future__ import annotations

from typing import TYPE_CHECKING

from PySide6.QtCore import QObject, Qt

from winlauncher.plugins.search import PluginHit
from winlauncher.ui.preview import Preview, PreviewPane, PreviewSubject
from winlauncher.ui.result_rows import ResultRow

if TYPE_CHECKING:
    from winlauncher.ui.window import LauncherWindow


PREVIEW_OFF = "File preview is off. Turn it on in Settings → General."


def _preview_subject(row: ResultRow | None) -> PreviewSubject | None:
    """What the preview pane shows for `row`: its file or folder, or its plugin item."""
    if row is None:
        return None
    if isinstance(row.hit, PluginHit):
        return row.hit
    return row.file_hit.item if row.file_hit is not None else None


class BarPreview(QObject):
    """The remembered preference survives temporary suppression in Explorer."""

    def __init__(self, bar: LauncherWindow) -> None:
        super().__init__(bar)
        self.bar = bar
        self.enabled = False
        self.open = False
        self.pane: PreviewPane | None = None

    def attach(self) -> None:
        self.bar.results.currentItemChanged.connect(self._update)

    def show_for_results(self, has_results: bool) -> None:
        if self.pane is not None:
            self.pane.setVisible(has_results and self.open)

    def close_icons(self) -> None:
        if self.pane is not None:
            self.pane.icons.close()

    def set_enabled(self, enabled: bool) -> None:
        self.enabled = enabled
        if self.apply() and self.bar.isVisible():
            self.bar.sizing.resize_around_center()

    def toggle(self) -> None:
        """Alt+P or F3: show the selected result beside the results, or close the preview.

        The bar remembers it, also across starts, and opens the same way next time.
        The launcher bar only; the Explorer bar stays a narrow strip.
        """
        if self.bar.explorer_mode:
            return
        if not self.enabled:
            self.bar.messages.show_status(PREVIEW_OFF)
            return
        self.bar.placement.remember_preview(not self.open)
        self.apply()
        self.bar.sizing.resize_around_center()

    def apply(self) -> bool:
        """Show the preview as the user left it, where it is allowed; True if that changed."""
        shown = self.enabled and self.bar.placement.preview_open and not self.bar.explorer_mode
        if shown == self.open:
            return False
        self.open = shown
        if self.pane is None:
            self.pane = PreviewPane()
            self.pane.requested.connect(self.bar.preview_requested)
            self.bar.results_row.addWidget(self.pane, 0, Qt.AlignmentFlag.AlignTop)
        self._update()
        self.bar.show_results_area(self.bar.results.count() > 0)
        return True

    def show_preview(self, preview: Preview) -> None:
        if self.pane is not None:
            self.pane.show_preview(preview)

    def _update(self, *_items) -> None:
        if self.pane is None:
            return
        row = self.bar.selected_row() if self.open else None
        self.pane.show_item(_preview_subject(row))
