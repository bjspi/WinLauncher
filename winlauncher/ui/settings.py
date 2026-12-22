"""Build the settings dialog and read edits from pages the user has opened.

SettingsEdits handles delayed saves, validation feedback and file transfers.
Autostart changes the Startup shortcut shared with the tray.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from dataclasses import replace
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import QSignalBlocker, QSize, Qt, QTimer
from PySide6.QtGui import QIcon, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QDialogButtonBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidgetItem,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from winlauncher import __version__
from winlauncher.catalog.store import CatalogStore
from winlauncher.settings import Settings
from winlauncher.ui.about import open_data_folder, show_log_file
from winlauncher.ui.bar_placement import BarPlacement
from winlauncher.ui.commands import CommandList
from winlauncher.ui.folder_settings import FolderPage
from winlauncher.ui.plugin_sources import SourceWatcher
from winlauncher.ui.plugins import PluginScheduler
from winlauncher.ui.ranking_settings import RankingPages
from winlauncher.ui.settings_edits import SettingsEdits
from winlauncher.ui.settings_pages import ExclusionsPage, ExplorerPage, GeneralPage
from winlauncher.ui.settings_search import SettingEntry, SettingsSearch
from winlauncher.ui.settings_widgets import (
    NavDelegate,
    PageList,
    PageSpec,
    engine_chip,
    reveal_setting,
    settings_page,
    shortcuts_page,
    split_lines,
)
from winlauncher.ui.tasks import BackgroundTasks
from winlauncher.ui.theme import app_icon, colors, theme
from winlauncher.ui.website_icons import WebsiteIcons
from winlauncher.ui.websites import WebsiteList
from winlauncher.ui.widgets import Card, line_icon

if TYPE_CHECKING:
    from winlauncher.ui.plugin_settings import PluginPages

logger = logging.getLogger(__name__)

# The opening size until the user resizes the window, lower on a small screen;
# longer pages scroll.
DIALOG_SIZE = QSize(920, 780)
SCREEN_MARGIN = 40  # Kept free above and below the dialog.
SIDEBAR_WIDTH = 228
NAV_ICON_SIZE = 18
PLUGINS = "Plugins"
BRAND_ICON_SIZE = 32


def _remembered_size(path: Path | None) -> QSize:
    """The size the user last gave the Settings window; `DIALOG_SIZE` until then."""
    if path is None or not path.is_file():
        return DIALOG_SIZE
    try:
        stored = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        logger.warning("Settings window size could not be read: %s", exc)
        return DIALOG_SIZE
    if not isinstance(stored, dict):
        return DIALOG_SIZE
    width, height = stored.get("width"), stored.get("height")
    if not all(type(value) is int and value > 0 for value in (width, height)):
        return DIALOG_SIZE
    return QSize(width, height)


class SettingsDialog(QDialog):
    """Build pages on demand and combine edits from the pages the user opened."""

    def __init__(
        self,
        settings: Settings,
        parent=None,
        *,
        save: Callable[[Settings], None] | None = None,
        startup_enabled: bool | None = None,
        set_startup: Callable[[bool], None] | None = None,
        startup_state: Callable[[], bool] | None = None,
        website_icons: WebsiteIcons,
        plugins: PluginScheduler | None = None,
        plugin_folder: str = "",
        plugin_sources: SourceWatcher | None = None,
        placement: BarPlacement | None = None,
        restart: Callable[[], None] | None = None,
        replace_all: Callable[[Settings], None] | None = None,
        catalog: CatalogStore | None = None,
        tasks: BackgroundTasks | None = None,
        size_file: Path | None = None,
        data_dir: Path | None = None,
    ):
        super().__init__(parent)
        # The window's size as the user left it, like the launcher bar's width: not
        # a setting, so written on closing. None forgets it.
        self.size_file = size_file
        self.data_dir = data_dir  # Offers its folder and log file; None leaves them out.
        self.restart_app = restart
        self.ranking = RankingPages(settings)
        self.edits = SettingsEdits(
            self, settings, self.read_settings, save, replace_all, self._after_save
        )
        self.general = GeneralPage(
            self, self.edits, placement, startup_enabled, set_startup, startup_state
        )
        self.folders = FolderPage(self, catalog, tasks, self.read_settings, self._lower_folder)
        self.explorer = ExplorerPage()
        self.exclusions = ExclusionsPage()
        self.setObjectName("settings")
        self.setWindowTitle("WinLauncher settings")
        self.resize(_remembered_size(size_file))
        self.website_icons = website_icons
        # Built with the first plugin page shown; see `plugin_pages`.
        self._plugin_pages: PluginPages | None = None
        self.plugins = plugins
        self._requested_plugin_page = ""
        if plugins is not None and plugins.loading:
            plugins.loaded.connect(self._plugins_loaded)
        self.plugin_folder = plugin_folder
        self.plugin_sources = plugin_sources
        self._build_navigation()
        self._build_frame()
        self.nav.setFocus()
        self._fit_screen()
        self._opened_size = self.size()

    def _build_navigation(self) -> None:
        self.pages = QStackedWidget()
        self.nav = PageList()
        self.nav.released.connect(self._click_ended)
        self._plugin_rows_waiting = False
        self.nav.setObjectName("nav")
        self.nav.setAccessibleName("Settings pages")
        self.nav.setIconSize(QSize(NAV_ICON_SIZE, NAV_ICON_SIZE))
        self._specs = self._page_specs()
        self.nav.setItemDelegate(NavDelegate(self._specs, self._plugin_on, self.nav))
        # A page is built when it is first shown: building all of them took most
        # of a second. Saving reads only built pages; the others keep `original`.
        self._built: set[int] = set()
        for row, spec in enumerate(self._specs):
            self._insert_page(row, spec)
        self._use_theme_icons()
        theme().changed.connect(self._use_theme_icons)
        self.nav.currentRowChanged.connect(self._show_row)
        self.nav.setCurrentRow(0)
        self.search = SettingsSearch(self._searchable, self)
        self.search.active_changed.connect(lambda active: self.nav.setVisible(not active))
        self.search.chosen.connect(self._open_setting)
        QShortcut(QKeySequence.StandardKey.Find, self, self.search.focus)

    def _insert_page(self, row: int, spec: PageSpec) -> None:
        item = QListWidgetItem(spec.title)
        if isinstance(spec.icon, QIcon):
            item.setIcon(spec.icon)
        self.nav.insertItem(row, item)
        self.pages.insertWidget(row, QWidget())

    def _build_frame(self) -> None:
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        self.buttons.rejected.connect(self.reject)
        # Enter in a field must not close the window; Esc and the button do.
        close = self.buttons.button(QDialogButtonBox.StandardButton.Close)
        close.setAutoDefault(False)
        close.setDefault(False)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self._sidebar())
        content = QVBoxLayout()
        content.setContentsMargins(0, 0, 0, 0)
        content.setSpacing(0)
        content.addWidget(self.pages, 1)
        footer = self._footer()
        content.addWidget(footer)
        layout.addLayout(content, 1)

    @property
    def original(self) -> Settings:
        return self.edits.original

    @property
    def result_settings(self) -> Settings:
        return self.edits.result_settings

    def _lower_folder(self, path: str) -> None:
        self._build_page(self._row("Ranking"))
        self.ranking.lower_folder(path)

    def _after_save(self) -> None:
        if self._plugin_pages is not None:
            self._plugin_pages.show_status()

    def save(self) -> bool:
        return self.edits.save()

    def done(self, result: int) -> None:
        """Save what is still waiting; edits that are not valid are dropped only when asked."""
        if not self.edits.finish():
            return
        if self.size_file is not None and self.size() != self._opened_size:
            size = {"width": self.width(), "height": self.height()}
            try:
                self.size_file.write_text(json.dumps(size), encoding="utf-8")
            except OSError as exc:
                logger.warning("Settings window size could not be saved: %s", exc)
        super().done(result)

    # Pages ----------------------------------------------------------------------

    def _page_specs(self) -> list[PageSpec]:
        plugins = (
            [
                PageSpec(
                    "plug",
                    PLUGINS,
                    "Chats and contacts from other programs as results: install them here. "
                    "Each plugin's switch, keywords and options are on its own page below.",
                    self._plugin_sections,
                ),
                *self._plugin_specs(),
            ]
            if self.plugins is not None
            else []
        )
        return [
            PageSpec(
                "sliders",
                "General",
                "Startup and how the search bar behaves.",
                lambda: self.general.build(self.original),
                self.general.read,
            ),
            PageSpec(
                "folder",
                "Search folders",
                "What WinLauncher indexes. Names and paths stay on this computer.",
                lambda: self.folders.build(self.original),
                self.folders.read,
            ),
            PageSpec(
                "window",
                "Explorer & dialogs",
                "Search right where you already are.",
                lambda: self.explorer.build(self.original),
                self.explorer.read,
            ),
            PageSpec(
                "ban",
                "Exclusions",
                "Keep folders and files out of the catalog.",
                lambda: self.exclusions.build(self.original),
                self.exclusions.read,
            ),
            PageSpec(
                "globe",
                "Websites",
                "Type a keyword to search a website, such as az headphones.",
                self._websites_page,
                lambda settings: replace(settings, websites=self.websites.websites()),
            ),
            PageSpec(
                "terminal",
                "Commands",
                "Your own entries in a result's context menu, such as Open in Terminal; they can "
                "also have a shortcut or appear in the Explorer search. Drag them to change "
                "their order.",
                self._menu_commands_page,
                lambda settings: replace(settings, menu_commands=self.menu_commands.commands()),
            ),
            *plugins,
            PageSpec(
                "chart",
                "Ranking",
                "Lift or lower folders in the results.",
                self.ranking.ranking_page,
                self.ranking.read_ranking,
            ),
            PageSpec(
                "code",
                "Advanced rules",
                "Name, extension and attribute rules as JSON.",
                self.ranking.advanced_page,
                self.ranking.read_advanced,
            ),
            PageSpec(
                "keyboard",
                "Shortcuts",
                "Everything WinLauncher does from the keyboard.",
                shortcuts_page,
            ),
        ]

    def _plugin_sections(self) -> list[QWidget]:
        if self.plugins.loading:
            return [QLabel("Loading plugins…")]
        return self.plugin_pages.sections

    def _plugins_loaded(self) -> None:
        """Insert plugin pages without losing edits on pages already open."""
        requested = self._requested_plugin_page
        row = self._row(PLUGINS)
        specs = self._plugin_specs()
        self._specs[row + 1 : row + 1] = specs
        self._built = {i if i <= row else i + len(specs) for i in self._built}
        with QSignalBlocker(self.nav):
            for index, spec in enumerate(specs, start=row + 1):
                self._insert_page(index, spec)
        self._built.discard(row)  # Replace the loading message on first use.
        self._show_row(self.nav.currentRow())
        if requested:
            self.show_page(requested)
        self.search.refresh()

    def _plugin_specs(self) -> list[PageSpec]:
        """A page per loaded plugin, holding its card."""
        from winlauncher.ui.plugin_settings import plugin_icon  # It builds on this module.

        if self.plugins is None:
            return []
        host = self.plugins.host
        return [
            PageSpec(
                plugin_icon(plugin, host.source(plugin.id)),
                plugin.label,
                "A keyword puts the plugin on top, @keyword answers from it alone.",
                partial(self._plugin_card, plugin.id),
                plugin_id=plugin.id,
            )
            for plugin in host.plugins
        ]

    def _plugin_on(self, plugin_id: str) -> bool:
        """Whether the plugin's switch is on, as shown, or as saved before its page is built."""
        if self._plugin_pages is not None:
            return self._plugin_pages.card(plugin_id).enabled.isChecked()
        return (
            self.plugins is not None
            and self.plugins.host.config(plugin_id, self.original.plugins).enabled
        )

    def _click_ended(self) -> None:
        if self._plugin_rows_waiting and (row := self.nav.currentRow()) >= 0:
            self._show_plugin_rows(row)

    def _plugin_card(self, plugin_id: str) -> list[QWidget]:
        return [self.plugin_pages.card(plugin_id)]

    def _show_row(self, row: int) -> None:
        if row >= 0:
            self._requested_plugin_page = ""
            self._build_page(row)
            self.pages.setCurrentIndex(row)
            self._show_plugin_rows(row)

    def _show_plugin_rows(self, row: int) -> None:
        """List the plugins' pages while Plugins or one of them is shown.

        During a click this waits until the button is released: rows hidden at
        the press would move the clicked row away, and the release would select
        the row that slid under the pointer instead.
        """
        if QApplication.mouseButtons() != Qt.MouseButton.NoButton:
            self._plugin_rows_waiting = True
            return
        self._plugin_rows_waiting = False
        spec = self._specs[row]
        shown = bool(spec.plugin_id) or spec.title == PLUGINS
        removed = self._plugin_pages.removed if self._plugin_pages is not None else set()
        for index, other in enumerate(self._specs):
            if other.plugin_id:
                hidden = not shown or other.plugin_id in removed
                self.nav.item(index).setHidden(hidden)

    def _build_page(self, row: int) -> None:
        if row in self._built:
            return
        self._built.add(row)
        spec = self._specs[row]
        page = settings_page(spec.title, spec.subtitle, spec.build())
        placeholder = self.pages.widget(row)
        self.pages.insertWidget(row, page)
        self.pages.removeWidget(placeholder)
        placeholder.deleteLater()
        for button in page.findChildren(QPushButton):
            # A clicked button of a dialog would turn into its default one: bold and
            # filled, wider than its row left room for, and Enter would press it.
            button.setAutoDefault(False)
        self.edits.watch(page)

    def _searchable(self) -> list[SettingEntry]:
        """Every page and its cards' titled rows; searching builds the pages not shown yet."""
        self.build_all_pages()
        entries = []
        for row, spec in enumerate(self._specs):
            # A plugin's page is found by its card's header, named like the page.
            place = PLUGINS if spec.plugin_id else spec.title
            if not spec.plugin_id:
                entries.append(SettingEntry(row, place, spec.title, spec.subtitle))
            content = self.pages.widget(row).widget()
            for card in content.findChildren(Card):
                # Plugin cards' rows share titles; the card's header names whose they are.
                details = f"{place} › {card.heading}" if card.heading else place
                for index, (title, description, widget) in enumerate(card.rows):
                    if title:
                        page = details if index else place  # The header is the first row.
                        entries.append(SettingEntry(row, page, title, description, widget))
        return entries

    def _open_setting(self, entry: SettingEntry) -> None:
        """Show the entry's page, scrolled to its row, which lights up for a moment."""
        self.nav.setCurrentRow(entry.page_row)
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

    def build_all_pages(self) -> None:
        """Build the pages not shown yet, such as for code that reads their fields."""
        for row in range(len(self._specs)):
            self._build_page(row)

    @property
    def plugin_pages(self) -> PluginPages | None:
        """The plugin pages' widgets, built at first use; None without plugins."""
        if self.plugins is not None and self.plugins.loading:
            return None
        if self._plugin_pages is None and self.plugins is not None:
            from winlauncher.ui.plugin_settings import PluginPages  # It builds on this module.

            self._plugin_pages = PluginPages(
                self.original,
                self.plugins,
                self._settings_without_plugins,
                self.plugin_folder,
                self,
                self.plugin_sources,
                self.save_and_restart if self.restart_app is not None else None,
            )
            self._plugin_pages.copies_changed.connect(self._copies_changed)
            for card in self._plugin_pages.cards:
                card.enabled.toggled.connect(self.nav.viewport().update)
        return self._plugin_pages

    def _copies_changed(self) -> None:
        self.edits.changed()
        row = self.nav.currentRow()
        self._show_plugin_rows(row)
        if self.nav.item(row).isHidden():  # The copy shown was removed.
            self.nav.setCurrentRow(self._row(PLUGINS))

    # Frame ----------------------------------------------------------------------

    def _fit_screen(self) -> None:
        """Never larger than the screen leaves room for, as after a taller monitor.

        The remembered size stays: it changes only when the user resizes the window.
        """
        if (screen := self.screen()) is not None:
            area = screen.availableGeometry()
            self.resize(
                min(self.width(), area.width() - SCREEN_MARGIN),
                min(self.height(), area.height() - SCREEN_MARGIN),
            )

    def _sidebar(self) -> QFrame:
        sidebar = QFrame()
        sidebar.setObjectName("sidebar")
        sidebar.setFixedWidth(SIDEBAR_WIDTH)
        layout = QVBoxLayout(sidebar)
        layout.setContentsMargins(12, 18, 12, 14)
        layout.setSpacing(14)
        brand = QHBoxLayout()
        brand.setContentsMargins(8, 0, 0, 0)
        brand.setSpacing(10)
        logo = QLabel()
        logo.setPixmap(app_icon().pixmap(BRAND_ICON_SIZE, BRAND_ICON_SIZE))
        names = QVBoxLayout()
        names.setSpacing(0)
        product = QLabel("WinLauncher")
        product.setObjectName("brandName")
        version = QLabel(f"Version {__version__}")
        version.setObjectName("brandVersion")
        details = QHBoxLayout()
        details.setSpacing(6)
        details.addWidget(version)
        details.addWidget(engine_chip())
        details.addStretch(1)
        names.addWidget(product)
        names.addLayout(details)
        brand.addWidget(logo)
        brand.addLayout(names, 1)
        layout.addLayout(brand)
        layout.addWidget(self.search.field)
        layout.addWidget(self.nav, 1)
        layout.addWidget(self.search.results, 1)
        if self.data_dir is not None:
            data_dir = self.data_dir
            links = QVBoxLayout()
            links.setSpacing(0)
            for icon, text, tip, run in (
                (
                    "folder",
                    "Open settings folder",
                    "The settings, the log and the catalog.",
                    open_data_folder,
                ),
                (
                    "file",
                    "Show log file",
                    "The log in Explorer, to attach to a bug report.",
                    show_log_file,
                ),
            ):
                button = QPushButton(line_icon(icon), text)
                button.setObjectName("sidebarLink")
                button.setAutoDefault(False)  # Like the pages' buttons, see `_build_page`.
                button.setToolTip(tip)
                button.clicked.connect(partial(run, data_dir))
                links.addWidget(button)
            layout.addLayout(links)
        hint = QLabel("Changes are saved as you make them.")
        hint.setObjectName("sidebarHint")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        return sidebar

    def _footer(self) -> QFrame:
        footer = QFrame()
        footer.setObjectName("footer")
        layout = QHBoxLayout(footer)
        layout.setContentsMargins(24, 12, 20, 12)
        layout.addWidget(self.edits.save_status, 1)
        layout.addWidget(self.buttons)
        return footer

    def current_page(self) -> str:
        """The title of the page shown, such as Plugins or a plugin's name."""
        item = self.nav.currentItem()
        return item.text() if item is not None else ""

    def show_page(self, title: str) -> None:
        """Open the page with this title, such as Search folders, in any case."""
        self._requested_plugin_page = ""
        for row in range(self.nav.count()):
            if self.nav.item(row).text().casefold() == title.casefold():
                self.nav.setCurrentRow(row)
                return
        if self.plugins is not None and self.plugins.loading:
            self.nav.setCurrentRow(self._row(PLUGINS))
            self._requested_plugin_page = title

    def _websites_page(self) -> list[QWidget]:
        self.websites = WebsiteList(self.original.websites, self.website_icons)
        card = Card()
        card.add_block("", "", self.websites)
        return [card]

    def _menu_commands_page(self) -> list[QWidget]:
        self.menu_commands = CommandList(self.original.menu_commands)
        card = Card()
        card.add_block("", "", self.menu_commands)
        return [card]

    # Behavior -----------------------------------------------------------------

    def _use_theme_icons(self) -> None:
        for row, spec in enumerate(self._specs):
            if isinstance(spec.icon, str):  # A plugin's own icon keeps its colors.
                self.nav.item(row).setIcon(line_icon(spec.icon, colors().faint, colors().accent))

    def add_exclusion(self, *, folder: Path | None = None, pattern: str | None = None) -> None:
        """An exclusion saved elsewhere meanwhile, such as from a result's menu.

        It joins the fields, so saving them later keeps it instead of dropping it.
        """
        if self._row("Exclusions") not in self._built:
            self.edits.include_saved_exclusion(folder, pattern)
            return
        if folder is not None:
            self.exclusions.excluded.add_folders([folder])
        if pattern and pattern not in split_lines(self.exclusions.patterns.toPlainText()):
            self.exclusions.patterns.appendPlainText(pattern)

    def _row(self, title: str) -> int:
        return next(row for row, spec in enumerate(self._specs) if spec.title == title)

    def read_settings(self) -> Settings:
        """Raise ValueError with a user-facing message for invalid input."""
        settings = self._settings_without_plugins()
        if self._plugin_pages is None:
            return settings  # No plugin page was built, so nothing there changed.
        return self._plugin_pages.apply_to(settings)

    def _settings_without_plugins(self) -> Settings:
        """The built pages' fields over `original`; pages not built changed nothing."""
        settings = self.original
        for row in sorted(self._built):
            if (read := self._specs[row].read) is not None:
                settings = read(settings)
        return settings

    def close_at_quit(self) -> None:
        """Close as WinLauncher quits: save valid edits still waiting, drop others unasked."""
        self.edits.finish(quitting=True)
        self.reject()

    def save_and_restart(self) -> None:
        """Keep the edits, then restart WinLauncher, such as to load a new plugin."""
        if self.save() and self.restart_app is not None:
            self.restart_app()
