"""Launcher presentation: one compact search bar that grows with its results.

Widgets emit intents and never access the catalog.
"""

from __future__ import annotations

from collections.abc import Callable
from html import escape
from pathlib import Path

from PySide6.QtCore import QEvent, QPoint, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QIcon, QPainter
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLayout,
    QLineEdit,
    QListWidget,
    QMenu,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from winlauncher.calculator import Calculation
from winlauncher.catalog.model import ItemKind
from winlauncher.commands import MenuCommand
from winlauncher.platform.gesture import ViewKind
from winlauncher.plugins.host import ItemMenu
from winlauncher.plugins.search import PluginHit
from winlauncher.search.commands import CommandHit
from winlauncher.search.query import SearchQuery
from winlauncher.search.query_parser import without_type_filter
from winlauncher.search.ranking import SearchHit
from winlauncher.search.syntax_help import SyntaxTip
from winlauncher.ui.bar_focus import BarFocus
from winlauncher.ui.bar_geometry import SHADOW_MARGIN, BarGeometry
from winlauncher.ui.bar_input import BarInput
from winlauncher.ui.bar_placement import MIN_WIDTH, BarPlacement
from winlauncher.ui.bar_preview import BarPreview
from winlauncher.ui.bar_widgets import CalculationRow, ElidedLabel, KindFilters
from winlauncher.ui.commands import command_icon
from winlauncher.ui.dialogs import blocking_modal, bring_to_front
from winlauncher.ui.menus import Menu
from winlauncher.ui.plugins import PluginIcons
from winlauncher.ui.query_syntax import QuerySyntax
from winlauncher.ui.result_list import (
    EXPLORER_ROWS,
    LAUNCHER_ROWS,
    ResultDelegate,
    ResultList,
    shortcut_hint,
    transfer_data,
    with_result_separators,
)
from winlauncher.ui.result_menu import show_result_menu
from winlauncher.ui.result_rows import LauncherHit, ResultRow, result_row
from winlauncher.ui.theme import app_icon, colors, theme
from winlauncher.ui.website_icons import WebsiteIcons
from winlauncher.ui.widgets import line_icon

SETTINGS_ICON_SIZE = 20  # With its padding as tall as the logo button beside it.
PIN_TOOLTIP = "Keep open after opening results (Ctrl+P)"
SHADOW_OFFSET = 4
SURFACE_RADIUS = 10  # Matches QFrame#surface in the theme.


HINT_SPACING = 8  # Between the shortcut hint and the kind filter buttons.
# Symbols the bar draws; Segoe UI lacks some, and Windows searches every installed
# font for a fallback the first time one is measured, which takes 100-300 ms.
BAR_SYMBOLS = "↵ ↑↓ ✕ ★ · … –"
BAR_FONT_POINTS = (8, 9, 10, 11, 18)  # Status and hints, rows and the query field.
NO_MATCHES = "No matches. Try a shorter name, another spelling or fewer filters."


def _paint_soft_shadow(painter: QPainter, surface: QRectF) -> None:
    """Stack faint rounded rectangles that darken towards the surface.

    A QGraphicsDropShadowEffect would look the same, but it renders the surface
    through a cache that misses partial repaints and leaves stale glyphs behind
    in the search field while typing.
    """
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(0, 0, 0, 5))
    shadow = surface.translated(0, SHADOW_OFFSET)
    for spread in range(SHADOW_MARGIN - SHADOW_OFFSET, 0, -1):
        radius = SURFACE_RADIUS + spread
        painter.drawRoundedRect(shadow.adjusted(-spread, -spread, spread, spread), radius, radius)


class LauncherWindow(QWidget):
    """Present search state and emit intents for the current result or folder."""

    query_changed = Signal()
    open_requested = Signal(object)
    reveal_requested = Signal(object)
    open_with_requested = Signal(object)  # SearchHit of a file.
    # The selected SearchHit, or None; the search session checks it is an app.
    run_as_administrator_requested = Signal(object)
    # PluginHit, and the PluginAction to run for it.
    plugin_action_requested = Signal(object, object)
    plugin_exclude_requested = Signal(object)  # PluginHit.
    favorite_requested = Signal(object)
    # SearchHit for Explorer to select; None cancels a pending selection.
    explorer_selection = Signal(object)
    # Text typed in a file dialog's bar that Escape returns to the dialog.
    dialog_text_returned = Signal(str)
    # SearchHit and whether to add the extended (Shift) entries: Windows' own menu.
    shell_menu_requested = Signal(object, bool)
    # PreviewRequest for the selected file, PluginPreviewRequest for a plugin item.
    preview_requested = Signal(object)
    exclude_requested = Signal(object, bool)  # Result path and whether it is a folder.
    # SearchHit and the MenuCommand to run for it.
    command_requested = Signal(object, object)
    settings_requested = Signal()
    rescan_requested = Signal()
    restart_requested = Signal()
    about_requested = Signal()
    hidden = Signal()
    shown = Signal()

    def __init__(
        self,
        website_icons: WebsiteIcons,
        plugin_icons: PluginIcons | None = None,
        placement: BarPlacement | None = None,
    ):
        flags = Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint
        super().__init__(None, flags | Qt.WindowType.WindowStaysOnTopHint)
        # Width and position of the launcher bar; the Explorer bar docks to its window.
        self.placement = placement or BarPlacement(parent=self)
        self.scope: Path | None = None
        self.kind: ItemKind | None = None
        self.filters = KindFilters(self)
        self.filters.chosen.connect(self.set_kind)
        self.expanded = False
        self.catalog_count = 0
        self.explorer_mode = False  # Compact bar next to the Explorer window.
        self.explorer_view: tuple[int, int] | None = None
        # Whether `explorer_view` is an Explorer tab or an Open/Save dialog (Quick Switch).
        self.view_kind = ViewKind.EXPLORER
        self.website_icons = website_icons
        self.plugin_icons = plugin_icons or PluginIcons(parent=self)
        # Result locations are relative to this folder in an Explorer search.
        self.result_scope: Path | None = None
        # Pinned, results open without closing the bar; see `set_pinned`.
        self.pinned = False
        self.menu_commands: tuple[MenuCommand, ...] = ()
        # What a plugin item's menu offers beyond opening and copying; set by the
        # controller, which knows the plugins.
        self.plugin_menu: Callable[[PluginHit], ItemMenu] = lambda _hit: ItemMenu()
        self._command_icons: dict[MenuCommand, QIcon] = {}  # Loaded when first shown.
        self.focus_watch = BarFocus(self)
        self.sizing = BarGeometry(self)
        self.preview = BarPreview(self)
        self.interaction = BarInput(self)
        self._build_frame()
        # Query and selection callbacks need the entire frame and its helpers.
        self.query.textChanged.connect(self.query_changed)
        self.query.textChanged.connect(self._update_calculation)
        self.preview.attach()
        self.interaction.attach()
        self.show_scope(None)
        self.setMinimumWidth(MIN_WIDTH + 2 * SHADOW_MARGIN)
        self.resize(self.sizing.bar_width(), 0)
        self.show_results_area(False)

    def _build_frame(self) -> None:
        self.setObjectName("launcher")
        self.setWindowTitle("WinLauncher")
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        outer = QVBoxLayout(self)
        # The window sizes itself to its content in BarGeometry.fit_height.
        outer.setSizeConstraint(QLayout.SizeConstraint.SetNoConstraint)
        outer.setContentsMargins(SHADOW_MARGIN, SHADOW_MARGIN, SHADOW_MARGIN, SHADOW_MARGIN)
        surface = self.surface = QFrame()
        surface.setObjectName("surface")
        # Only the shadow beside the surface shows the resize cursor.
        self.setMouseTracking(True)
        surface.setCursor(Qt.CursorShape.ArrowCursor)
        outer.addWidget(surface)
        layout = QVBoxLayout(surface)
        layout.setContentsMargins(0, 0, 0, 6)
        layout.setSpacing(0)
        layout.addLayout(self._build_search_bar())
        self.divider = QFrame()
        self.divider.setObjectName("divider")
        self.divider.setFixedHeight(1)
        layout.addWidget(self.divider)
        self.calculation_row = CalculationRow()
        self.calculation_row.clicked.connect(self.copy_calculation)
        layout.addWidget(self.calculation_row)
        self.empty = self._label("message")
        self.empty.linkActivated.connect(self.search_contents)
        self.content_search: str | None = None  # Offered while no name matches.
        layout.addWidget(self.empty)
        self.results_row = QHBoxLayout()
        self.results_row.setSpacing(0)
        self.results_row.addWidget(self._build_results(), 1, Qt.AlignmentFlag.AlignTop)
        layout.addLayout(self.results_row)
        self.detail = self._label("detail")
        self.status = self._label("status")
        self.status.setWordWrap(False)
        self.hint = ElidedLabel()
        self.hint.setObjectName("hint")
        self.hint.setAccessibleName("Keyboard shortcuts")
        self.hint.hide()
        self.activity = self._label("activity")
        layout.addWidget(self.detail)
        layout.addWidget(self._build_footer())
        layout.addWidget(self.activity)

    # Construction -------------------------------------------------------------

    def _build_search_bar(self) -> QHBoxLayout:
        row = self.search_bar = QHBoxLayout()
        row.setContentsMargins(22, 12, 12, 10)
        row.setSpacing(8)
        self.query = QLineEdit()
        self.query.setObjectName("query")
        self.query.setPlaceholderText("Search apps, files, %TEMP% or ~/")
        self.query.setAccessibleName("Search query")
        self.query_syntax = QuerySyntax(self.query)
        row.addWidget(self.query, 1)
        self.clear_scope = QToolButton()
        self.clear_scope.setObjectName("scope")
        self.clear_scope.setAccessibleName("Search everywhere")
        self.clear_scope.clicked.connect(lambda: self.set_scope(None))
        row.addWidget(self.clear_scope)
        self.menu_button = QToolButton()
        self.menu_button.setObjectName("menuButton")
        self.menu_button.setIcon(app_icon())
        self.menu_button.setIconSize(QSize(28, 28))
        self.menu_button.setToolTip("WinLauncher menu")
        self.menu_button.setAccessibleName("WinLauncher menu")
        self.menu_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.menu_button.setMenu(self._build_menu())
        self.settings_button = QToolButton()
        self.settings_button.setObjectName("settingsButton")
        self.settings_button.setIconSize(QSize(SETTINGS_ICON_SIZE, SETTINGS_ICON_SIZE))
        self.settings_button.setToolTip("Settings (Ctrl+,)")
        self.settings_button.setAccessibleName("Settings")
        self.settings_button.clicked.connect(self.settings_requested)
        self.pin_button = QToolButton()
        self.pin_button.setObjectName("pinButton")
        self.pin_button.setCheckable(True)
        self.pin_button.setIconSize(QSize(SETTINGS_ICON_SIZE, SETTINGS_ICON_SIZE))
        self.pin_button.setToolTip(PIN_TOOLTIP)
        self.pin_button.setAccessibleName("Keep open")
        self.pin_button.toggled.connect(self.set_pinned)
        self._use_theme_icons()
        theme().changed.connect(self._theme_changed)
        row.addWidget(self.settings_button)
        row.addWidget(self.pin_button)
        row.addWidget(self.menu_button)  # The logo stays the bar's right edge.
        return row

    def _use_theme_icons(self) -> None:
        self.settings_button.setIcon(line_icon("gear", colors().muted))
        pin_color = colors().scope_text if self.pinned else colors().muted
        self.pin_button.setIcon(line_icon("pin", pin_color))

    def _theme_changed(self) -> None:
        """Results paint with the active colors; icons keep the colors they were made with."""
        self._use_theme_icons()
        self.results.viewport().update()

    def _build_menu(self) -> QMenu:
        menu = Menu(self)
        self.filters.add_menu_actions(menu)
        menu.addSeparator()
        menu.addAction("Refresh catalog").triggered.connect(self.rescan_requested)
        self.expand_action = menu.addAction("Expanded view")
        self.expand_action.setCheckable(True)
        self.expand_action.triggered.connect(self.toggle_expanded)
        self.center_action = menu.addAction("Center search bar")
        self.center_action.setCheckable(True)
        self.center_action.setChecked(self.placement.centered)
        self.center_action.triggered.connect(self.placement.set_centered)
        menu.addAction("Settings…").triggered.connect(self.settings_requested)
        menu.addAction("About WinLauncher").triggered.connect(self.about_requested)
        menu.addSeparator()
        menu.addAction("Restart WinLauncher").triggered.connect(self.restart_requested)
        menu.addAction("Hide", self.hide)
        return menu

    def _build_results(self) -> QListWidget:
        self.results = ResultList()
        self.results.setObjectName("results")
        self.results.setAccessibleName("Search results")
        self.delegate = ResultDelegate(
            self.results, self.website_icons, self.plugin_icons, self._command_icon
        )
        self.results.setItemDelegate(self.delegate)
        self.results.setMouseTracking(True)
        self.results.setFrameShape(QFrame.Shape.NoFrame)
        self.results.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.results.setVerticalScrollMode(QListWidget.ScrollMode.ScrollPerPixel)
        self.results.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.results.customContextMenuRequested.connect(self.context_menu)
        self.results.currentItemChanged.connect(self.update_detail)
        self.results.currentItemChanged.connect(self.update_hint)
        return self.results

    def _build_footer(self) -> QFrame:
        self.footer = QFrame()
        row = QHBoxLayout(self.footer)
        row.setContentsMargins(22, 2, 14, 2)
        row.setSpacing(4)
        row.addWidget(self.status)
        row.addWidget(self.hint, 1)  # Takes the space left over, right-aligned.
        row.addSpacing(HINT_SPACING)
        self.filters.add_buttons(row, self)
        return self.footer

    @staticmethod
    def _label(name: str) -> QLabel:
        label = QLabel()
        label.setObjectName(name)
        label.setWordWrap(True)
        label.hide()
        return label

    def paintEvent(self, event) -> None:
        _paint_soft_shadow(QPainter(self), QRectF(self.surface.geometry()))

    # Input --------------------------------------------------------------------

    def mousePressEvent(self, event) -> None:
        """The frameless bar moves when dragged anywhere outside its controls.

        The launcher bar's left and right shadow resize it instead.
        """
        if event.button() == Qt.MouseButton.LeftButton and self.windowHandle():
            edge = self.sizing.resize_edge(event.position().toPoint())
            if edge is None:
                self.windowHandle().startSystemMove()
            else:
                self.windowHandle().startSystemResize(edge)
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if event.buttons() == Qt.MouseButton.NoButton:
            if self.sizing.resize_edge(event.position().toPoint()) is None:
                self.unsetCursor()
            else:
                self.setCursor(Qt.CursorShape.SizeHorCursor)
        super().mouseMoveEvent(event)

    def nativeEvent(self, event_type, message):
        if self.focus_watch.native_focus():
            self.sizing.follow_size_move(int(message))
        return super().nativeEvent(event_type, message)

    def event(self, event: QEvent) -> bool:
        handled = super().event(event)
        if event.type() in (QEvent.Type.WindowActivate, QEvent.Type.WindowDeactivate):
            self.focus_watch.activation_changed(event)
        return handled

    # Calculator ---------------------------------------------------------------

    def _update_calculation(self, *_changed) -> None:
        """Move selection back to the first result when the answer disappears."""
        row = self.calculation_row
        previous, selected = row.calculation, row.selected
        row.refresh(self.query.text(), self.explorer_mode)
        if row.selected:
            self.results.setCurrentRow(-1)
        elif selected and self.results.count():
            self.results.setCurrentRow(0)
        if previous is not None or row.calculation is not None:
            self.update_hint()
            self.empty.setVisible(self.empty.isVisible() and row.calculation is None)
            self.sizing.fit_height()

    def show_answer(self, text: str, answer: Calculation | None) -> None:
        self.calculation_row.plugin_answer = (text, answer) if answer is not None else None
        self._update_calculation()

    def select_calculation(self, selected: bool) -> None:
        self.calculation_row.select(selected)
        self.update_hint()
        if self.calculation_row.selected:
            self.results.setCurrentRow(-1)

    def copy_calculation(self) -> None:
        if self.calculation_row.calculation is None:
            return
        QApplication.clipboard().setText(self.calculation_row.calculation.result)
        self.select_calculation(True)
        self.show_status("Result copied to clipboard")

    def focus_query(self) -> None:
        self.query.setFocus()
        self.query.selectAll()

    # Result state -------------------------------------------------------------

    def selected_row(self) -> ResultRow | None:
        item = self.results.currentItem()
        return item.data(Qt.ItemDataRole.UserRole) if item else None

    def selected_hit(self) -> LauncherHit | None:
        row = self.selected_row()
        return row.hit if row else None

    def set_catalog_count(self, count: int) -> None:
        self.catalog_count = count

    def set_results(
        self,
        hits: list[LauncherHit],
        elapsed_ms: float,
        *,
        preserve_selection: bool = True,
        query: SearchQuery | None = None,
        missing: frozenset[Path] = frozenset(),
        content_search: str | None = None,
    ) -> None:
        """Show new results; keep the selected target only when the query is unchanged.

        `query` is the file search behind the catalog hits; it drives the name
        highlighting and the size and date details. `missing` files are shown
        dimmed. Without hits, `content_search` is offered as the next query.

        A refresh of the same query that shows the same rows changes nothing, not
        even the search time: a constantly changing folder refreshes the shown
        query every few seconds, and redrawing it each time would flicker.
        """
        previous = self.selected_row() if preserve_selection else None
        self.delegate.terms = query.terms if query is not None else ()
        rows = with_result_separators(
            [
                result_row(
                    hit,
                    query,
                    self.result_scope,
                    missing=isinstance(hit, SearchHit) and hit.item.path in missing,
                )
                for hit in hits
            ]
        )
        with self.interaction.replacing_results():
            if not self.results.update_rows(
                rows,
                previous,
                select=not self.calculation_row.selected,
                preserve_scroll=preserve_selection,
            ):
                return
        self.interaction.follow_in_explorer(direct_only=True)
        self._show_result_summary(len(hits), elapsed_ms, content_search)

    def _show_result_summary(
        self, count: int, elapsed_ms: float, content_search: str | None
    ) -> None:
        # An empty query without history stays a bare search bar.
        self.content_search = None if count else content_search
        if self.content_search is None:
            self.empty.setTextFormat(Qt.TextFormat.PlainText)
            self.empty.setText(NO_MATCHES)
        else:
            self.empty.setTextFormat(Qt.TextFormat.RichText)
            self.empty.setText(
                f'No matching names. <a href="contents">Search inside files</a> (Enter):'
                f" {escape(self.content_search)}"
            )
        self.empty.setVisible(
            not count
            and bool(self.query.text().strip())
            and self.calculation_row.calculation is None
        )
        status = f"{count} results  ·  {elapsed_ms:.0f} ms"
        if not self.explorer_mode:
            status += f"  ·  {self.catalog_count:,} indexed"
        self.status.setText(status if count else "")
        self.status.setVisible(bool(count))
        self.show_results_area(bool(count))

    def show_searching(self) -> None:
        """Keep shown results until new ones replace them; clearing them per key flickers.

        Enter still opens a result of the typed query: the search session waits for it.
        """
        if self.results.count() == 0:
            self._show_message("Searching…")

    def show_live_searching(self, label: str) -> None:
        """A plugin searches by itself, which may take a moment: no older results meanwhile."""
        self._show_message(f"Searching {label}…")

    def show_query_error(self, message: str) -> None:
        self._show_message(message)

    def show_search_error(self, message: str) -> None:
        self._show_message(f"The search could not be completed: {message}")

    def set_activity(self, text: str) -> None:
        """Indexing activity and persistent problems, shown only while there are any."""
        self.activity.setText(text)
        self.activity.setVisible(bool(text))
        self.sizing.fit_height()

    def _show_message(self, message: str) -> None:
        with self.interaction.replacing_results():
            self.results.clear()
        self.interaction.follow_in_explorer(direct_only=True)
        self.content_search = None
        self.empty.setTextFormat(Qt.TextFormat.PlainText)
        self.empty.setText(message)
        self.empty.show()
        self.status.hide()
        self.show_results_area(False)

    def show_results_area(self, has_results: bool) -> None:
        self.results.setVisible(has_results)
        self.preview.show_for_results(has_results)
        self.update_hint()  # Reads the list's visibility.
        self.detail.setVisible(has_results and self.expanded and not self.explorer_mode)
        self.sizing.fit_height()

    # Filters and scope ----------------------------------------------------------

    def replace_query(self, text: str) -> None:
        """Set the text without starting a search; the caller decides when to search."""
        self.query.blockSignals(True)
        self.query.setText(text)
        self.query.blockSignals(False)
        self.query_syntax.refresh()
        self._update_calculation()

    def set_kind(self, kind: ItemKind | None) -> None:
        self.kind = kind
        try:
            text = without_type_filter(self.query.text())
        except ValueError:
            text = self.query.text()  # Keep an unfinished quoted query editable.
        self.replace_query(text)
        self.show_kind(kind)
        self.query_changed.emit()
        self.query.setFocus()

    def show_kind(self, kind: ItemKind | None) -> None:
        """Reflect the effective query kind without starting another search."""
        self.filters.reflect(kind)

    def set_scope(self, folder: Path | None) -> None:
        if folder is None and self.explorer_mode:
            self.explorer_view = None
            self.view_kind = ViewKind.EXPLORER
            self._set_explorer_mode(False, None)
            self.sizing.place_on_cursor_screen()
        self.show_scope(folder)
        if not self.explorer_mode:
            self.result_scope = folder
        self.query_changed.emit()
        self.query.setFocus()

    def show_scope(self, folder: Path | None) -> None:
        self.scope = folder
        if folder is None:
            self.clear_scope.hide()
            return
        name = self.clear_scope.fontMetrics().elidedText(
            folder.name or str(folder),
            Qt.TextElideMode.ElideMiddle,
            110 if self.explorer_mode else 220,
        )
        self.clear_scope.setText(f"in {name}   ✕")
        keys = "" if self.explorer_mode else "\nShift+Tab: parent folder · Backspace: everywhere"
        self.clear_scope.setToolTip(f"Searching in {folder}. Click to search everywhere.{keys}")
        self.clear_scope.show()

    # Window placement -----------------------------------------------------------

    def present(
        self,
        *,
        text: str = "",
        scope: Path | None = None,
        near: tuple[int, int, int, int] | None = None,
        explorer_view: tuple[int, int] | None = None,
        view_kind: ViewKind = ViewKind.EXPLORER,
    ) -> None:
        """Show with `text` typed below `scope`.

        With `near` (an Explorer window or file dialog in physical pixels) the
        compact Explorer bar opens at the bottom of that window; otherwise the
        launcher opens on the cursor's screen. `view_kind` says what
        `explorer_view` belongs to.
        """
        if (modal := blocking_modal(self)) is not None:
            self.hide()
            bring_to_front(modal)
            return
        self.show_scope(scope)
        self.explorer_view = explorer_view
        self.view_kind = view_kind
        if explorer_view is not None or near is not None:
            self.kind = None  # Explorer completion always searches the whole folder.
            self.show_kind(None)
        self._set_explorer_mode(near is not None or explorer_view is not None, scope)
        self.replace_query(text)
        self.sizing.place(near)
        self.show()
        self.raise_()
        self.activateWindow()
        self.focus_watch.activate(scope is not None)
        self.query.setFocus(Qt.FocusReason.ActiveWindowFocusReason)
        self.query_changed.emit()

    def warm_up_text(self) -> None:
        """Load fonts and symbol fallbacks once while idle, not when the bar first opens."""
        for points in BAR_FONT_POINTS:
            QFontMetrics(QFont("Segoe UI", points)).horizontalAdvance(BAR_SYMBOLS)
        for label in (self.hint, self.status):
            label.ensurePolished()  # Their font comes from the style sheet.
            label.fontMetrics().horizontalAdvance(BAR_SYMBOLS)

    def type_filter(self, text: str) -> None:
        """Replace the query with a filter from the syntax help, ready to complete."""
        self.query.setText(text)
        self.query.setFocus()
        self.query.end(False)

    def set_menu_commands(self, commands: tuple[MenuCommand, ...]) -> None:
        """The user's own entries in the context menu of folder and file results."""
        self.menu_commands = commands
        self._command_icons.clear()

    def _command_icon(self, command: MenuCommand) -> QIcon:
        if (icon := self._command_icons.get(command)) is None:
            icon = self._command_icons[command] = command_icon(command)
        return icon

    def _set_explorer_mode(self, enabled: bool, scope: Path | None) -> None:
        self.explorer_mode = enabled
        self.preview.apply()  # The callers place the bar at its new width.
        self.delegate.rows = EXPLORER_ROWS if enabled else LAUNCHER_ROWS
        self.result_scope = scope if enabled else None
        self.results.doItemsLayout()
        for widget in (
            self.query,
            self.clear_scope,
            self.menu_button,
            self.empty,
            *self.filters.buttons.values(),
        ):
            widget.setProperty("explorer", enabled)
            widget.style().unpolish(widget)
            widget.style().polish(widget)
        if enabled:
            self.search_bar.setContentsMargins(10, 4, 6, 4)
            self.footer.layout().setContentsMargins(10, 0, 8, 0)
        else:
            self.search_bar.setContentsMargins(22, 12, 12, 10)
            self.footer.layout().setContentsMargins(22, 2, 14, 2)
        for button in self.filters.buttons.values():
            button.setIconSize(QSize(14, 14) if enabled else QSize(16, 16))
        self.menu_button.setIconSize(QSize(16, 16) if enabled else QSize(28, 28))
        # The Explorer bar stays narrow; its menu still offers the settings.
        self.setMinimumWidth(0 if enabled else MIN_WIDTH + 2 * SHADOW_MARGIN)
        self.center_action.setVisible(not enabled)
        self.settings_button.setVisible(not enabled)
        self.pin_button.setVisible(not enabled)
        self.show_scope(scope)

    def toggle_expanded(self, *_checked) -> None:
        self.expanded = not self.expanded
        self.expand_action.setChecked(self.expanded)
        self.sizing.resize_around_center()
        self.update_detail()
        self.show_results_area(self.results.count() > 0)

    def close_icons(self) -> None:
        """At shutdown: icons still on their way are dropped, for results and preview."""
        self.delegate.icons.close()
        self.preview.close_icons()

    def update_detail(self, *_changed) -> None:
        row = self.selected_row()
        self.detail.setText(row.detail if row else "")

    # Actions ------------------------------------------------------------------

    def search_contents(self, *_link) -> None:
        """Replace the query with the offered content search, which runs at once."""
        if self.content_search is not None:
            self.query.setText(self.content_search)

    def shows_missing(self, hit: LauncherHit) -> bool:
        """Whether `hit` is shown as a file that no longer exists."""
        rows = (
            self.results.item(index).data(Qt.ItemDataRole.UserRole)
            for index in range(self.results.count())
        )
        return any(row.missing and row.hit == hit for row in rows)

    def report_missing(self, name: str) -> None:
        self.show_status(f"{name} no longer exists; WinLauncher refreshes its folder.")

    def open_selected(self, *_clicked) -> None:
        self.open_requested.emit(self.selected_hit())

    def open_row(self, row: int) -> None:
        item = self.results.item(row)
        if item is None:
            return
        self.results.setCurrentRow(row)
        self.open_requested.emit(item.data(Qt.ItemDataRole.UserRole).hit)

    def update_hint(self, *_items) -> None:
        hint = shortcut_hint(
            None if self.results.isHidden() else self.selected_row(),
            explorer=self.explorer_mode,
            calculation=self.calculation_row.selected,
            dialog=self.serves_file_dialog,
        )
        self.hint.setText(hint)
        self.hint.setVisible(bool(hint))

    def set_pinned(self, pinned: bool) -> None:
        """Pinned, the launcher bar stays open after opening results and when focus
        leaves it, so several results can be opened in a row.

        Escape, the global shortcut and closing it from the tray still hide it. The
        Explorer bar is never pinned: it belongs to the Explorer window.
        """
        self.pinned = pinned
        self.pin_button.setChecked(pinned)
        self._use_theme_icons()
        if pinned:
            self.focus_watch.auto_hide.stop()

    def close_after_action(self) -> None:
        """A result was opened or acted on: hide, unless the launcher bar is pinned."""
        if self.pinned and not self.explorer_mode:
            return
        self.hide()

    def dismiss(self) -> None:
        """Escape: close; a file dialog gets the typed text back in its file-name box.

        Typing in an Open dialog's empty file-name box opens the bar, so leaving it
        must not lose a name or path the user meant to type there.
        """
        text = self.query.text()
        if self.serves_file_dialog and text:
            self.dialog_text_returned.emit(text)
        self.hide()

    @property
    def serves_file_dialog(self) -> bool:
        """Whether the bar was opened by typing in an Open or Save dialog."""
        return self.explorer_view is not None and self.view_kind is ViewKind.FILE_DIALOG

    def reveal_selected(self) -> None:
        if (row := self.selected_row()) and (hit := row.file_hit):
            self.reveal_requested.emit(hit)

    def run_selected_as_administrator(self) -> None:
        """Ctrl+Shift+Enter, as in the Start menu: start the selected app elevated."""
        self.run_as_administrator_requested.emit(self.selected_hit())

    def favorite_selected(self) -> None:
        if (row := self.selected_row()) and (hit := row.file_hit):
            self.favorite_requested.emit(hit)

    def copy_target(self, row: ResultRow | None = None) -> None:
        """Copy the path or URL of `row`, by default of the selected row."""
        row = row or self.selected_row()
        if row is None:
            return
        QApplication.clipboard().setText(row.target)
        self.show_status(f"{row.target_noun} copied to clipboard")

    def copy_selected(self, row: ResultRow | None = None, *, cut: bool = False) -> bool:
        """Copy a file, website URL or tool command; only files can be cut.

        `row` defaults to the selected row. Returns whether there was something to
        copy; a website cannot be cut.
        """
        row = row or self.selected_row()
        if row is None or (cut and row.file_hit is None):
            return False
        if isinstance(row.hit, CommandHit | SyntaxTip):
            self.copy_target(row)
            return True
        QApplication.clipboard().setMimeData(transfer_data(row, cut=cut))
        if row.file_hit is None:
            self.show_status(f"{row.target_noun} copied to clipboard")
        else:
            action = "Cut" if cut else "Copied"
            self.show_status(f"{action} {row.name}; paste it in Explorer")
        return True

    def show_status(self, text: str) -> None:
        self.status.setText(text)
        self.status.show()
        self.sizing.fit_height()

    def keyboard_context_menu(self) -> None:
        if item := self.results.currentItem():
            self.context_menu(self.results.visualItemRect(item).center())

    def context_menu(self, point: QPoint) -> None:
        show_result_menu(self, point)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.shown.emit()

    def hideEvent(self, event) -> None:
        super().hideEvent(event)
        self.focus_watch.auto_hide.stop()
        self.hidden.emit()

    def closeEvent(self, event) -> None:
        event.ignore()
        self.hide()
