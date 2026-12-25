"""The pages of the Settings dialog: their list, building them when needed, and finding them."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import NamedTuple

from PySide6.QtCore import QObject, QSignalBlocker, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QIcon, QMouseEvent
from PySide6.QtWidgets import (
    QApplication,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QScrollArea,
    QStackedWidget,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QWidget,
)

from winlauncher.ui.line_icons import line_icon
from winlauncher.ui.settings_edits import FieldReader
from winlauncher.ui.settings_search import SettingEntry, SettingsSearch
from winlauncher.ui.settings_widgets import settings_page
from winlauncher.ui.theme import colors, theme
from winlauncher.ui.widgets import Card

PLUGINS = "Plugins"  # The page the plugins' own pages are listed below.
NAV_ICON_SIZE = 18
NAV_INDENT = 18  # A plugin's page below Plugins in the page list.
FOUND_MS = 1600  # How long a setting chosen from search stays lit.
REVEAL_MARGIN = 60  # Room above and below a setting scrolled into view.


class PageSpec(NamedTuple):
    icon: str | QIcon  # A line icon's name, tinted by the theme, or the icon itself.
    title: str
    subtitle: str
    build: Callable[[], list[QWidget]]
    # Each is saved on its own, so an invalid edit holds back only the fields read with it.
    readers: tuple[FieldReader, ...] = ()
    # The plugin of a page listed below Plugins, shown while that is chosen.
    plugin_id: str = ""
    search_words: tuple[str, ...] = ()  # Other words for the page, as on a card's row.


class PageList(QListWidget):
    """The page list; it tells when a click ends, after it selected its row."""

    released = Signal()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # noqa: N802 - Qt override.
        super().mouseReleaseEvent(event)
        self.released.emit()


class NavDelegate(QStyledItemDelegate):
    """Indents the plugins' pages below Plugins and fades those turned off."""

    def __init__(self, specs: list[PageSpec], plugin_on: Callable[[str], bool], parent: QWidget):
        super().__init__(parent)
        self.specs = specs
        self.plugin_on = plugin_on

    def paint(self, painter, option: QStyleOptionViewItem, index) -> None:
        if plugin_id := self.specs[index.row()].plugin_id:
            option = QStyleOptionViewItem(option)
            option.rect.adjust(NAV_INDENT, 0, 0, 0)
            if not self.plugin_on(plugin_id):
                # Drawn like a disabled entry, yet still chosen with a click.
                option.state &= ~QStyle.StateFlag.State_Enabled
        super().paint(painter, option, index)


class UnbuiltPage(QWidget):
    """Holds a page's place in the stack until it is first shown."""


class SettingsNavigation(QObject):
    """The page list, the pages it opens and the search over all of them.

    A page is built when it is first shown: building all of them took most of a
    second. The plugins' pages are listed while Plugins or one of them is shown.
    """

    page_built = Signal(QWidget)

    def __init__(
        self,
        specs: Iterable[PageSpec],
        plugin_on: Callable[[str], bool],
        parent: QObject,
        *,
        plugins_loading: bool = False,
    ):
        """`plugin_on` tells whether a plugin's switch is on. While `plugins_loading`,
        a page asked for in vain may be a plugin's; `add_plugin_pages` opens it."""
        super().__init__(parent)
        self.plugins_loading = plugins_loading
        self._requested_page = ""  # Asked for while the plugins were loading.
        self._plugin_rows_waiting = False
        self._removed_plugins: set[str] = set()
        self._specs = list(specs)
        self.pages = QStackedWidget()
        self.list = PageList()
        self.list.setObjectName("nav")
        self.list.setAccessibleName("Settings pages")
        self.list.setIconSize(QSize(NAV_ICON_SIZE, NAV_ICON_SIZE))
        self.list.setItemDelegate(NavDelegate(self._specs, plugin_on, self.list))
        for row, spec in enumerate(self._specs):
            self._insert_page(row, spec)
        self._use_theme_icons()
        theme().changed.connect(self._use_theme_icons)
        self.list.released.connect(self._click_ended)
        self.list.currentRowChanged.connect(self._show_row)
        self.search = SettingsSearch(self.entries, self)
        self.search.active_changed.connect(lambda active: self.list.setVisible(not active))
        self.search.chosen.connect(self._open_setting)

    def _insert_page(self, row: int, spec: PageSpec) -> None:
        item = QListWidgetItem(spec.title)
        if isinstance(spec.icon, QIcon):
            item.setIcon(spec.icon)
        self.list.insertItem(row, item)
        self.pages.insertWidget(row, UnbuiltPage())

    def _use_theme_icons(self) -> None:
        for row, spec in enumerate(self._specs):
            if isinstance(spec.icon, str):  # A plugin's own icon keeps its colors.
                self.list.item(row).setIcon(line_icon(spec.icon, colors().faint, colors().accent))

    # Pages ------------------------------------------------------------------------

    def current_page(self) -> str:
        """The title of the page shown, such as Plugins or a plugin's name."""
        item = self.list.currentItem()
        return item.text() if item is not None else ""

    def show_page(self, title: str) -> None:
        """Open the page with this title, such as Search folders, in any case."""
        self._requested_page = ""
        for row, spec in enumerate(self._specs):
            if spec.title.casefold() == title.casefold():
                self.list.setCurrentRow(row)
                return
        if self.plugins_loading:
            self.show_page(PLUGINS)
            self._requested_page = title

    def built_pages(self) -> list[PageSpec]:
        """The pages built so far; the others show nothing that could have been edited."""
        return [spec for row, spec in enumerate(self._specs) if self._is_built(row)]

    def build_page(self, title: str) -> None:
        """Build the page with this title unless it is, such as to fill in its fields."""
        self._build_page(self._row(title))

    def build_all_pages(self) -> None:
        for row in range(len(self._specs)):
            self._build_page(row)

    def _row(self, title: str) -> int:
        return next(row for row, spec in enumerate(self._specs) if spec.title == title)

    def _is_built(self, row: int) -> bool:
        return not isinstance(self.pages.widget(row), UnbuiltPage)

    def _build_page(self, row: int) -> None:
        if self._is_built(row):
            return
        spec = self._specs[row]
        page = settings_page(spec.title, spec.subtitle, spec.build())
        self._replace_page(row, page)
        for button in page.findChildren(QPushButton):
            # A clicked button of a dialog would turn into its default one: bold and
            # filled, wider than its row left room for, and Enter would press it.
            button.setAutoDefault(False)
        self.page_built.emit(page)

    def _replace_page(self, row: int, page: QWidget) -> None:
        old = self.pages.widget(row)
        self.pages.insertWidget(row, page)
        self.pages.removeWidget(old)
        old.deleteLater()

    def _show_row(self, row: int) -> None:
        if row >= 0:
            self._requested_page = ""
            self._build_page(row)
            self.pages.setCurrentIndex(row)
            self._show_plugin_rows()

    # Plugins ------------------------------------------------------------------------

    def add_plugin_pages(self, specs: list[PageSpec]) -> None:
        """List the pages of the plugins just loaded, keeping what is open and edited."""
        requested = self._requested_page
        self.plugins_loading = False
        row = self._row(PLUGINS)
        self._specs[row + 1 : row + 1] = specs
        with QSignalBlocker(self.list):
            for index, spec in enumerate(specs, start=row + 1):
                self._insert_page(index, spec)
        self._replace_page(row, UnbuiltPage())  # It said that the plugins are loading.
        self._show_row(self.list.currentRow())
        if requested:
            self.show_page(requested)
        self.search.refresh()

    def remove_plugin_pages(self, plugin_ids: set[str]) -> None:
        """No longer list the pages of plugin copies the user removed."""
        self._removed_plugins = set(plugin_ids)
        self._show_plugin_rows()
        if self.list.currentItem().isHidden():
            self.show_page(PLUGINS)

    def _click_ended(self) -> None:
        if self._plugin_rows_waiting:
            self._show_plugin_rows()

    def _show_plugin_rows(self) -> None:
        """List the plugins' pages while Plugins or one of them is shown.

        During a click this waits until the button is released: rows hidden at
        the press would move the clicked row away, and the release would select
        the row that slid under the pointer instead.
        """
        self._plugin_rows_waiting = QApplication.mouseButtons() != Qt.MouseButton.NoButton
        if self._plugin_rows_waiting:
            return
        current = self._specs[self.list.currentRow()]
        shown = bool(current.plugin_id) or current.title == PLUGINS
        for row, spec in enumerate(self._specs):
            if spec.plugin_id:
                self.list.item(row).setHidden(not shown or spec.plugin_id in self._removed_plugins)

    # Search -----------------------------------------------------------------------------

    def entries(self) -> list[SettingEntry]:
        """Every page and its cards' titled rows; searching builds the pages not shown yet."""
        self.build_all_pages()
        entries = []
        for row, spec in enumerate(self._specs):
            entries += self._page_entries(row, spec)
        return entries

    def _page_entries(self, page_row: int, spec: PageSpec) -> list[SettingEntry]:
        # A plugin's page is found by its card's header, named like the page.
        place = PLUGINS if spec.plugin_id else spec.title
        entries = []
        if not spec.plugin_id:
            entries.append(
                SettingEntry(page_row, place, spec.title, spec.subtitle, spec.search_words)
            )
        for card in self.pages.widget(page_row).widget().findChildren(Card):
            # Plugin cards' rows share titles; the card's header names whose they are.
            details = f"{place} › {card.heading}" if card.heading else place
            for index, row in enumerate(card.rows):
                if row.title:
                    page = details if index else place  # The header is the first row.
                    entries.append(
                        SettingEntry(
                            page_row, page, row.title, row.description, row.search_words, row.widget
                        )
                    )
        return entries

    def _open_setting(self, entry: SettingEntry) -> None:
        """Show the entry's page, scrolled to its row, which lights up for a moment."""
        self.list.setCurrentRow(entry.page_row)
        scroll = self.pages.widget(entry.page_row)
        target = entry.widget
        if target is None:
            scroll.verticalScrollBar().setValue(0)
            return
        content = scroll.widget()
        while not target.isVisibleTo(content) and target.parentWidget() is not content:
            target = target.parentWidget()  # A folded detail: show its card instead.
        # After the page's layout, so the row's position is known.
        QTimer.singleShot(0, scroll, lambda: reveal_setting(scroll, target))


def reveal_setting(scroll: QScrollArea, row: QWidget) -> None:
    """Scroll `row` into view and light it up until `FOUND_MS` passed."""
    scroll.ensureWidgetVisible(row, 0, REVEAL_MARGIN)
    row.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
    _set_found(row, True)
    QTimer.singleShot(FOUND_MS, row, lambda: _set_found(row, False))


def _set_found(row: QWidget, found: bool) -> None:
    row.setProperty("found", found)
    row.style().unpolish(row)
    row.style().polish(row)
