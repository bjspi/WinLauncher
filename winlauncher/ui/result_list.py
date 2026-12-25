"""Result rows, selection, drag data and painting for both launcher layouts."""

from __future__ import annotations

import itertools
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace

from PySide6.QtCore import QMimeData, QRect, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFont, QFontMetrics, QIcon, QPainter
from PySide6.QtWidgets import (
    QAbstractItemView,
    QListWidget,
    QListWidgetItem,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
)

from winlauncher.catalog.model import ItemKind
from winlauncher.commands import MenuCommand
from winlauncher.plugins.api import Chip, ChipTone
from winlauncher.plugins.search import PluginHit
from winlauncher.search.commands import CommandHit
from winlauncher.search.syntax_help import SyntaxTip
from winlauncher.ui.file_transfer import file_mime_data, url_mime_data
from winlauncher.ui.highlight import matched_positions
from winlauncher.ui.icons import ResultIcons
from winlauncher.ui.line_icons import line_icon
from winlauncher.ui.plugins import PluginIcons
from winlauncher.ui.result_rows import (
    LauncherHit,
    ResultRow,
    shortened_breadcrumbs,
    wrapped_tooltip,
)
from winlauncher.ui.theme import colors
from winlauncher.ui.website_icons import WebsiteIcons
from winlauncher.websites import WebsiteTarget


@dataclass(frozen=True, slots=True)
class RowLayout:
    """How result rows are drawn: two-line launcher rows or one-line Explorer rows."""

    height: int
    icon: int
    name_points: int
    two_lines: bool
    visible_rows: int


LAUNCHER_ROWS = RowLayout(height=52, icon=32, name_points=11, two_lines=True, visible_rows=9)
EXPLORER_ROWS = RowLayout(height=25, icon=16, name_points=8, two_lines=False, visible_rows=6)
NUMBERED_ROWS = 9  # Ctrl+1 … Ctrl+9 open these rows.
SEPARATOR_INSET = 12  # Horizontal inset of the line before subfolder matches.
SEPARATOR_GAP = 9  # Extra height above that row; the line runs through its middle.
MISSING_OPACITY = 0.45  # Icon and text of a result whose file no longer exists.
LOCATION_POINTS = 8  # Font size of the muted location and metadata text.
CHIP_POINTS = 7.5  # A plugin item's chips, such as a ticket's status.
CHIP_PADDING = 7  # Left and right of a chip's text.
CHIP_SPACING = 4  # Between chips.
CHIP_GAP = 8  # Between the last chip and the location.
CHIP_TEXT_WIDTH = 140  # Longer chip texts are elided.
CHIP_ALPHA = 40  # Of 255: a light tint of the chip's color behind its text.


class ResultList(QListWidget):
    """The result list; dragging a row hands its file or URL to the drop target.

    Drags copy or link but never move, so dropping a result on the desktop or a
    folder of the same drive cannot relocate the user's file by accident.
    """

    def __init__(self):
        super().__init__()
        self.setDragEnabled(True)
        self.setDragDropMode(QAbstractItemView.DragDropMode.DragOnly)

    def mimeData(self, items) -> QMimeData:  # noqa: N802 - Qt override.
        return transfer_data(items[0].data(Qt.ItemDataRole.UserRole))

    def startDrag(self, _supported) -> None:  # noqa: N802 - Qt override.
        super().startDrag(Qt.DropAction.CopyAction | Qt.DropAction.LinkAction)

    def _shows(self, rows: list[ResultRow]) -> bool:
        """Whether the list shows `rows`; only their ranking scores may differ.

        The scores also appear in the tooltips, which then keep the earlier ones.
        """
        if self.count() != len(rows):
            return False
        shown = (self.item(index).data(Qt.ItemDataRole.UserRole) for index in range(len(rows)))
        return all(
            replace(old, hit=new.hit, tooltip=new.tooltip) == new
            for old, new in zip(shown, rows, strict=True)
        )

    def update_rows(
        self,
        rows: list[ResultRow],
        previous: ResultRow | None,
        *,
        select: bool,
        preserve_scroll: bool,
    ) -> bool:
        """Return whether the rows changed, restoring selection by identity."""
        if preserve_scroll and rows and self._shows(rows):
            return False
        scrolled = self.verticalScrollBar().value() if preserve_scroll else 0
        selected_index = 0
        self.clear()
        for index, row in enumerate(rows):
            item = QListWidgetItem(row.accessible_text)
            item.setData(Qt.ItemDataRole.UserRole, row)
            item.setToolTip(wrapped_tooltip(row.tooltip))
            self.addItem(item)
            if previous is not None and row.identity == previous.identity:
                selected_index = index
        if rows and select:
            self.setCurrentRow(selected_index)
        self.verticalScrollBar().setValue(scrolled)
        return True


def transfer_data(row: ResultRow, *, cut: bool = False) -> QMimeData:
    """Copy/drag data: a file, a website's URL or an Explorer tool's command text."""
    if (hit := row.file_hit) is not None:
        return file_mime_data([hit.item.path], cut=cut)
    if isinstance(row.hit, CommandHit | SyntaxTip):
        data = QMimeData()
        data.setText(row.target)
        return data
    return url_mime_data(row.target)


class ResultDelegate(QStyledItemDelegate):
    """Paints one `ResultRow`: icon, highlighted name, location, shortcut and favorite star."""

    def __init__(
        self,
        parent: QListWidget,
        website_icons: WebsiteIcons,
        plugin_icons: PluginIcons,
        command_icons: Callable[[MenuCommand], QIcon],
    ):
        super().__init__(parent)
        self.icons = ResultIcons(self)
        self.website_icons = website_icons
        self.plugin_icons = plugin_icons
        self.command_icons = command_icons
        for icons in (self.icons, website_icons, plugin_icons):
            icons.changed.connect(parent.viewport().update)
        self.terms: tuple[str, ...] = ()
        self.rows = LAUNCHER_ROWS

    def sizeHint(self, option, index) -> QSize:
        return QSize(400, self.row_height(index.data(Qt.ItemDataRole.UserRole)))

    def row_height(self, result: ResultRow | None) -> int:
        separated = result is not None and result.separated
        return self.rows.height + (SEPARATOR_GAP if separated else 0)

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index) -> None:
        result: ResultRow | None = index.data(Qt.ItemDataRole.UserRole)
        if result is None:
            super().paint(painter, option, index)
            return
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        row, size = option.rect, self.rows.icon
        if result.separated:
            # The gap stays unhighlighted, so selection never hides the line.
            line = row.top() + SEPARATOR_GAP // 2
            painter.setPen(QColor(colors().results_divider))
            painter.drawLine(
                row.left() + SEPARATOR_INSET, line, row.right() - SEPARATOR_INSET, line
            )
            row = row.adjusted(0, SEPARATOR_GAP, 0, 0)
        self._paint_background(painter, row, option.state)
        if result.missing:
            painter.setOpacity(MISSING_OPACITY)
        icon = QRect(row.left() + 16, row.center().y() - size // 2, size, size)
        self._icon(result.hit).paint(painter, icon)
        # The selected row's background needs a stronger hint to stay readable.
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        hint = colors().muted if selected else colors().hint
        shortcut_width = self._paint_shortcut(painter, row, index.row(), result.pinned, hint)
        left = icon.right() + 14
        text = QRect(left, row.top(), row.right() - left - shortcut_width - 8, row.height())
        baseline = text.top() + 41 if self.rows.two_lines else text.center().y() + 6
        metadata = result.metadata
        metadata_width = (
            min(
                text.width(),
                QFontMetrics(QFont("Segoe UI", LOCATION_POINTS)).horizontalAdvance(metadata) + 12,
            )
            if metadata
            else 0
        )
        metadata_area = text.adjusted(max(0, text.width() - metadata_width + 12), 0, 0, 0)
        self._paint_folder(painter, metadata_area, metadata, baseline=baseline)
        location_area = text.adjusted(0, 0, -metadata_width, 0)
        if self.rows.two_lines:
            self._paint_name(painter, text, result.name, baseline=text.top() + 23)
        else:
            name_end = self._paint_name(painter, location_area, result.name, baseline=baseline)
            location_area = location_area.adjusted(name_end - text.left() + 12, 0, 0, 0)
        chips_width = self._paint_chips(painter, location_area, result.chips, baseline=baseline)
        location_area = location_area.adjusted(chips_width, 0, 0, 0)
        self._paint_location(painter, location_area, result, baseline=baseline)
        painter.restore()

    def _icon(self, hit: LauncherHit) -> QIcon:
        if isinstance(hit, WebsiteTarget):
            return self.website_icons.icon_for(hit.url)
        if isinstance(hit, PluginHit):
            return self.plugin_icons.icon_for(hit)
        if isinstance(hit, CommandHit):
            icon = self.command_icons(hit.command)
            return line_icon("terminal", colors().muted) if icon.isNull() else icon
        if isinstance(hit, SyntaxTip):
            return line_icon("help", colors().muted)
        return self.icons.icon_for(hit.item)

    @staticmethod
    def _paint_background(painter: QPainter, row: QRect, state: QStyle.StateFlag) -> None:
        color = _row_color(state)
        if color is not None:
            painter.fillRect(row, QColor(color))
        if state & QStyle.StateFlag.State_HasFocus:
            painter.fillRect(QRect(row.left(), row.top(), 3, row.height()), QColor(colors().accent))

    def _paint_name(self, painter: QPainter, area: QRect, name: str, *, baseline: int) -> int:
        """Draw the name with matched characters highlighted; return where it ends."""
        font = QFont("Segoe UI", self.rows.name_points)
        painter.setFont(font)
        metrics = QFontMetrics(font)
        visible = metrics.elidedText(name, Qt.TextElideMode.ElideRight, area.width())
        highlighted = matched_positions(name, self.terms) if visible == name else set()
        x = area.left()
        for start, end, matched in _runs(visible, highlighted):
            painter.setPen(QColor(colors().accent if matched else colors().text))
            segment = visible[start:end]
            painter.drawText(x, baseline, segment)
            x += metrics.horizontalAdvance(segment)
        return x

    def _paint_chips(
        self, painter: QPainter, area: QRect, chips: tuple[Chip, ...], *, baseline: int
    ) -> int:
        """Draw the chips that fit at the left of `area`; return the width they take."""
        if not chips or area.width() <= 0:
            return 0
        font = QFont("Segoe UI")
        font.setPointSizeF(CHIP_POINTS if self.rows.two_lines else CHIP_POINTS - 0.5)
        font.setWeight(QFont.Weight.DemiBold)
        painter.setFont(font)
        metrics = QFontMetrics(font)
        padding = 2 if self.rows.two_lines else 1
        top = baseline - metrics.ascent() - padding
        height = metrics.height() + 2 * padding
        x = area.left()
        for chip in chips:
            text = metrics.elidedText(chip.text, Qt.TextElideMode.ElideRight, CHIP_TEXT_WIDTH)
            width = metrics.horizontalAdvance(text) + 2 * CHIP_PADDING
            if x + width > area.right():
                break
            color = QColor(_chip_color(chip.tone))
            tint = QColor(color)
            tint.setAlpha(CHIP_ALPHA)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(tint)
            painter.drawRoundedRect(QRectF(x, top, width, height), height / 2, height / 2)
            painter.setPen(color)
            painter.drawText(x + CHIP_PADDING, baseline, text)
            x += width + CHIP_SPACING
        return x - area.left() - CHIP_SPACING + CHIP_GAP if x > area.left() else 0

    def _paint_location(
        self, painter: QPainter, area: QRect, result: ResultRow, *, baseline: int
    ) -> None:
        """Breadcrumbs drop whole middle parts first; any text then elides in the middle."""
        location = result.location
        if result.location_parts and area.width() > 0:
            metrics = QFontMetrics(QFont("Segoe UI", LOCATION_POINTS))
            location = shortened_breadcrumbs(
                result.location_parts,
                lambda text: metrics.horizontalAdvance(text) <= area.width(),
            )
        self._paint_folder(painter, area, location, baseline=baseline)

    @staticmethod
    def _paint_folder(painter: QPainter, area: QRect, folder: str, *, baseline: int) -> None:
        if not folder or area.width() <= 0:
            return
        font = QFont("Segoe UI", LOCATION_POINTS)
        painter.setFont(font)
        painter.setPen(QColor(colors().faint))
        text = QFontMetrics(font).elidedText(folder, Qt.TextElideMode.ElideMiddle, area.width())
        painter.drawText(area.left(), baseline, text)

    def _paint_shortcut(
        self, painter: QPainter, row: QRect, number: int, pinned: bool, color: str
    ) -> int:
        """Draw `Ctrl+N` and the favorite star at the right; return the width used."""
        shortcut = f"Ctrl+{number + 1}" if number < NUMBERED_ROWS else ""
        label = f"★  {shortcut}".strip() if pinned else shortcut
        if not label:
            return 0
        font = QFont("Segoe UI", 10 if self.rows.two_lines else 8)
        painter.setFont(font)
        painter.setPen(QColor(color))
        width = QFontMetrics(font).horizontalAdvance(label) + 24
        area = QRect(row.right() - width - 4, row.top(), width, row.height())
        painter.drawText(area, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight, label)
        return width


def _chip_color(tone: ChipTone) -> str:
    theme_colors = colors()
    return {
        ChipTone.NEUTRAL: theme_colors.muted,
        ChipTone.INFO: theme_colors.accent_strong,
        ChipTone.SUCCESS: theme_colors.success,
        ChipTone.WARNING: theme_colors.warning,
        ChipTone.DANGER: theme_colors.invalid,
    }[tone]


def _row_color(state: QStyle.StateFlag) -> str | None:
    if state & QStyle.StateFlag.State_Selected:
        return colors().selected
    if state & QStyle.StateFlag.State_MouseOver:
        return colors().hover
    return None


def _runs(text: str, highlighted: set[int]) -> Iterator[tuple[int, int, bool]]:
    """Split `text` into `(start, end, highlighted)` runs of equal highlighting."""
    start = 0
    for index in range(1, len(text) + 1):
        if index == len(text) or (index in highlighted) != (start in highlighted):
            yield start, index, start in highlighted
            start = index


def shortcut_hint(
    row: ResultRow | None, *, explorer: bool, calculation: bool, dialog: bool = False
) -> str:
    """The most useful keys for what Enter would act on now."""
    if calculation:
        return "↵ copy result"
    if row is None:
        return ""
    if isinstance(row.hit, CommandHit):
        return "↵ run here · Ctrl+C copy command"
    if isinstance(row.hit, SyntaxTip):
        return "↵ type this filter"
    if row.file_hit is None:
        return f"↵ open in {row.opens_in} · Ctrl+C copy {row.target_noun}"
    if dialog:
        if row.file_hit.item.kind == ItemKind.FOLDER:
            return "↵ open in the dialog"
        return "↵ enter as file name"
    if explorer:
        return "↵ open · ↑↓ select in Explorer"
    if row.file_hit.item.kind == ItemKind.FOLDER and not row.missing:
        return "↵ open · Tab search inside · Ctrl+↵ show in folder"
    return "↵ open · Ctrl+↵ show in folder · Ctrl+C copy file · Ctrl+1–9"


def with_result_separators(rows: list[ResultRow]) -> list[ResultRow]:
    """Separate tools, direct entries and subfolder matches, in either tool order."""
    for index, (before, row) in enumerate(itertools.pairwise(rows), start=1):
        before_tool = isinstance(before.hit, CommandHit)
        row_tool = isinstance(row.hit, CommandHit)
        if row.file_hit is not None and not row.direct and (before.direct or before_tool):
            rows[index] = replace(
                row,
                starts_subfolders=True,
                accessible_text=f"In subfolders: {row.accessible_text}",
            )
        elif before_tool != row_tool:
            rows[index] = replace(row, starts_group=True)
    return rows
