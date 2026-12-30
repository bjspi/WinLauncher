"""Size and place the launcher on a monitor or dock it to an Explorer window."""

from __future__ import annotations

from typing import TYPE_CHECKING

from PySide6.QtCore import QObject, QPoint, QRect, Qt, QTimer
from PySide6.QtGui import QCursor, QGuiApplication, QScreen
from PySide6.QtWidgets import QApplication

from winlauncher.ui.preview import PANE_MIN_HEIGHT, PANE_WIDTH

if TYPE_CHECKING:
    from winlauncher.ui.window import LauncherWindow


EXPLORER_WIDTH = 396
EXPANDED_ROWS = 14
SHADOW_MARGIN = 14
EXPLORER_BOTTOM_GAP = 56  # Keep Explorer's status bar visible below the bar.
EXPLORER_RIGHT_GAP = 12  # With the shadow margin, keeps the scrollbar beside the bar visible.


def _logical_rect(native: tuple[int, int, int, int]) -> QRect | None:
    """Convert a rectangle in physical pixels to Qt's coordinates on its screen.

    Qt keeps each screen's origin and scales positions within it by the
    screen's device pixel ratio. The window's center decides which screen it is on:
    the invisible borders of maximized and snapped windows lie beyond the edges.
    """
    left, top, right, bottom = native
    center = QPoint((left + right) // 2, (top + bottom) // 2)
    for screen in QGuiApplication.screens():
        origin = screen.geometry().topLeft()
        ratio = screen.devicePixelRatio()
        native_size = screen.geometry().size() * ratio
        if QRect(origin, native_size).contains(center):
            x = origin.x() + round((left - origin.x()) / ratio)
            y = origin.y() + round((top - origin.y()) / ratio)
            return QRect(x, y, round((right - left) / ratio), round((bottom - top) / ratio))
    return None


class BarGeometry(QObject):
    """Track drags, remembered widths and deferred content sizing."""

    def __init__(self, bar: LauncherWindow) -> None:
        super().__init__(bar)
        self.bar = bar
        self._bottom_anchor: int | None = None
        self._resize_pending = False
        self._size_move_start: QRect | None = None
        bar.placement.centered_changed.connect(self._centered_changed)

    def place(self, near: tuple[int, int, int, int] | None) -> None:
        anchor = _logical_rect(near) if near is not None else None
        if anchor is not None:
            self._place_in(anchor)
        else:
            self.place_on_cursor_screen()

    def resize_edge(self, point: QPoint) -> Qt.Edge | None:
        """The launcher bar's edge whose shadow, beside the surface, is at `point`."""
        surface = self.bar.surface.geometry()
        if self.bar.explorer_mode or not surface.top() <= point.y() <= surface.bottom():
            return None
        if point.x() < surface.left():
            return Qt.Edge.LeftEdge
        if point.x() > surface.right():
            return Qt.Edge.RightEdge
        return None

    def follow_size_move(self, message: int) -> None:
        """Remember where the user dragged the bar, or how wide, once they let go.

        Windows runs the drag in its own loop between these two messages; a plain
        click on the bar runs it too, so only a changed geometry counts.
        """
        from winlauncher.platform.windows import WM_ENTERSIZEMOVE, WM_EXITSIZEMOVE, message_id

        kind = message_id(message)
        if kind == WM_ENTERSIZEMOVE:
            self._size_move_start = self.bar.geometry()
        elif kind == WM_EXITSIZEMOVE and self._size_move_start is not None:
            self.remember_placement(self._size_move_start)
            self._size_move_start = None

    def remember_placement(self, start: QRect) -> None:
        """Keep the launcher bar's new width and position; a centered bar stays centered."""
        if self.bar.explorer_mode or self.bar.geometry() == start:
            return
        resized = self.bar.width() != start.width()
        if resized:
            bar = self.bar.width() - self._preview_width() - 2 * SHADOW_MARGIN
            self.bar.placement.remember_width(bar)
        if resized and self.bar.placement.centered:
            self._place_on(self.bar.screen())
        else:
            self.bar.placement.remember_position(
                self.bar.geometry(), self.bar.screen().availableGeometry()
            )

    def fit_height(self) -> None:
        """Grow or shrink with the content, like a single search bar."""
        layout = self.bar.delegate.rows
        limit = (
            EXPANDED_ROWS
            if self.bar.placement.expanded and not self.bar.explorer_mode
            else layout.visible_rows
        )
        rows = min(self.bar.results.count(), limit)
        content = sum(
            self.bar.delegate.row_height(
                self.bar.results.item(index).data(Qt.ItemDataRole.UserRole)
            )
            for index in range(rows)
        )
        self.bar.results.setFixedHeight(content + 2 * self.bar.results.frameWidth())
        if self.bar.preview.pane is not None:
            self.bar.preview.pane.setFixedHeight(max(self.bar.results.height(), PANE_MIN_HEIGHT))
        below_bar = (
            self.bar.calculation_row,
            self.bar.messages.empty,
            self.bar.results,
            self.bar.detail,
            self.bar.footer,
            self.bar.messages.activity,
        )
        self.bar.divider.setVisible(any(not widget.isHidden() for widget in below_bar))
        if not self._resize_pending:
            # Labels are measured correctly only after Qt has polished them.
            self._resize_pending = True
            QTimer.singleShot(0, self, self._resize_to_content)

    def _resize_to_content(self) -> None:
        self._resize_pending = False
        # Content that changed after the timer started has its layout event still queued
        # behind it; without this the bar would keep the height from before the change.
        self.bar.surface.layout().activate()
        height = self.bar.layout().totalHeightForWidth(self.bar.width())
        self.bar.resize(self.bar.width(), height if height > 0 else self.bar.sizeHint().height())
        if self._bottom_anchor is not None:
            # The Explorer bar grows upwards from its fixed bottom edge.
            self.bar.move(self.bar.x(), self._bottom_anchor - self.bar.height())

    def bar_width(self) -> int:
        if self.bar.explorer_mode:
            return EXPLORER_WIDTH + 2 * SHADOW_MARGIN
        return self.bar.placement.width + self._preview_width() + 2 * SHADOW_MARGIN

    def _preview_width(self) -> int:
        """The open preview widens the bar; its remembered width stays without it."""
        return PANE_WIDTH if self.bar.preview.open else 0

    def place_on_cursor_screen(self) -> None:
        self._place_on(QApplication.screenAt(QCursor.pos()) or QApplication.primaryScreen())

    def _place_on(self, screen: QScreen) -> None:
        """Open the launcher bar with its remembered width, centered or where it was left."""
        self._bottom_anchor = None
        area = screen.availableGeometry()
        self.bar.resize(min(self.bar_width(), area.width()), self.bar.height())
        self.bar.move(self.bar.placement.top_left(self.bar.size(), area))

    def _centered_changed(self, centered: bool) -> None:
        self.bar.center_action.setChecked(centered)
        if centered and self.bar.isVisible() and not self.bar.explorer_mode:
            self._place_on(self.bar.screen())

    def _place_in(self, explorer: QRect) -> None:
        """Docked to the bottom right of the Explorer window, inside its screen.

        There it covers the date and type columns rather than the names.
        """
        screen = QApplication.screenAt(explorer.center()) or QApplication.primaryScreen()
        area = screen.availableGeometry()
        self.bar.resize(min(self.bar_width(), area.width()), self.bar.height())
        right = min(explorer.right() - EXPLORER_RIGHT_GAP, area.right())
        self.bar.move(
            max(area.left(), right - self.bar.width() + 1), self.bar.y()
        )  # right() is inclusive.
        bottom = min(explorer.bottom() - EXPLORER_BOTTOM_GAP, area.bottom())
        self._bottom_anchor = max(area.top() + self.bar.height(), bottom)
        self.bar.move(self.bar.x(), self._bottom_anchor - self.bar.height())

    def resize_around_center(self) -> None:
        """Take the bar's width for the current view, keeping its horizontal center."""
        area = self.bar.screen().availableGeometry()
        center = self.bar.geometry().center().x()
        self.bar.resize(min(self.bar_width(), area.width()), self.bar.height())
        self.bar.move(max(area.left(), center - self.bar.width() // 2), self.bar.y())
