"""Settings dialog. Values are validated by `Settings`; this module only reads widgets.

Every change is saved by itself: a switch or choice at once, typed text after a
pause in typing. Edits that are not valid yet are not saved; the footer names
the problem until they are. Autostart changes the Startup shortcut, which is the
source of truth shared with the tray, not the settings file.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from dataclasses import replace
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import QSize, Qt, QTimer
from PySide6.QtGui import QIcon, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractButton,
    QAbstractItemView,
    QApplication,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidgetItem,
    QPlainTextEdit,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)
from shiboken6 import isValid

from winlauncher import __version__
from winlauncher.catalog.analysis import Suggestion, SuggestionKind, analyze
from winlauncher.catalog.store import CatalogStore
from winlauncher.platform.windows_tools import display_languages
from winlauncher.plugins.api import Choice
from winlauncher.settings import (
    AUTO_HIDE_RANGE_SECONDS,
    AUTO_HIDE_TYPED_RANGE_SECONDS,
    CONTENT_SEARCH_THREADS_RANGE,
    DOUBLE_CTRL_RANGE_MS,
    RESCAN_RANGE_SECONDS,
    RESULT_LIMIT_RANGE,
    Appearance,
    Settings,
    SettingsFile,
    WindowsSettingsDetail,
    read_exported_settings,
)
from winlauncher.ui.about import open_data_folder, show_log_file
from winlauncher.ui.bar_placement import BarPlacement
from winlauncher.ui.commands import CommandList
from winlauncher.ui.folder_list import PathList, SearchFolderList
from winlauncher.ui.messages import ERROR, INFO, WARNING, ask, message
from winlauncher.ui.plugin_dialogs import choose_items
from winlauncher.ui.plugin_sources import SourceWatcher
from winlauncher.ui.plugins import PluginScheduler
from winlauncher.ui.ranking_settings import RankingPages
from winlauncher.ui.settings_search import SettingEntry, SettingsSearch
from winlauncher.ui.settings_widgets import (
    NavDelegate,
    PageList,
    PageSpec,
    SaveStatus,
    engine_chip,
    reveal_setting,
    settings_button,
    settings_page,
    shortcuts_page,
    split_commas,
    split_lines,
    with_unit,
)
from winlauncher.ui.tasks import BackgroundTasks, TaskCategory
from winlauncher.ui.theme import app_icon, colors, theme
from winlauncher.ui.website_icons import WebsiteIcons
from winlauncher.ui.websites import WebsiteList
from winlauncher.ui.widgets import (
    Card,
    NumberField,
    ToggleSwitch,
    line_icon,
    pick_path,
    pick_save_path,
    section_title,
    sized_number,
)

if TYPE_CHECKING:
    from winlauncher.ui.plugin_settings import PluginPages

logger = logging.getLogger(__name__)

CHANGE_SAVE_MS = 300  # A switch, choice or list edit is saved this soon.
TYPING_SAVE_MS = 1000  # Typed text is saved once typing paused this long.
EXPORT_FILE_NAME = "WinLauncher settings.json"
SETTINGS_FILE_FILTER = "WinLauncher settings (*.json)"
# The opening size until the user resizes the window, lower on a small screen;
# longer pages scroll.
DIALOG_SIZE = QSize(920, 780)
SCREEN_MARGIN = 40  # Kept free above and below the dialog.
SIDEBAR_WIDTH = 228
NAV_ICON_SIZE = 18
PLUGINS = "Plugins"
BRAND_ICON_SIZE = 32
APPEARANCE_CHOICES = (
    ("Match Windows", Appearance.SYSTEM),
    ("Light", Appearance.LIGHT),
    ("Dark", Appearance.DARK),
)
WINDOWS_SETTINGS_DETAIL_CHOICES = (
    ("Every setting", WindowsSettingsDetail.EVERY_SETTING),
    ("Pages only", WindowsSettingsDetail.PAGES),
)
PATTERNS_HEIGHT = 150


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
        self.original = settings
        self.ranking = RankingPages(settings)
        self.result_settings = settings
        self.persist = save
        # Applies imported settings and shows them in a new dialog; None hides Import.
        self.replace_all = replace_all
        # Counts entries per search folder and feeds Analyze catalog…; None hides both.
        self.catalog = catalog
        self.tasks = tasks  # Runs the analysis off the GUI thread; None runs it inline.
        self.analyzing = False
        self.set_startup = set_startup
        self.startup_state = startup_state
        self.restart_app = restart
        # Applies at once, like Start with Windows; None hides the switch.
        self.placement = placement
        self.setObjectName("settings")
        self.setWindowTitle("WinLauncher settings")
        self.resize(_remembered_size(size_file))
        self.startup_enabled = startup_enabled
        self.website_icons = website_icons
        # Built with the first plugin page shown; see `plugin_pages`.
        self._plugin_pages: PluginPages | None = None
        self._plugin_arguments = (
            (plugins, plugin_folder, plugin_sources, restart) if plugins is not None else None
        )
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
        for spec in self._specs:
            item = QListWidgetItem(spec.title)
            if isinstance(spec.icon, QIcon):
                item.setIcon(spec.icon)
            self.nav.addItem(item)
            self.pages.addWidget(QWidget())
        # Saves the edits a moment after the last one; see `_save_soon`.
        self.save_timer = QTimer(self)
        self.save_timer.setSingleShot(True)
        self.save_timer.timeout.connect(self._save_edits)
        # Why the edits shown are not valid, so not saved; empty once they are.
        self.invalid_edits = ""
        self._use_theme_icons()
        theme().changed.connect(self._use_theme_icons)
        self.nav.currentRowChanged.connect(self._show_row)
        self.nav.setCurrentRow(0)
        self.search = SettingsSearch(self._searchable, self)
        self.search.active_changed.connect(lambda active: self.nav.setVisible(not active))
        self.search.chosen.connect(self._open_setting)
        QShortcut(QKeySequence.StandardKey.Find, self, self.search.focus)
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        self.buttons.rejected.connect(self.reject)
        # Enter in a field must not close the window; Esc and the button do.
        close = self.buttons.button(QDialogButtonBox.StandardButton.Close)
        close.setAutoDefault(False)
        close.setDefault(False)
        self.save_status = SaveStatus()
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
        # The pages, not the search field, take the focus: it would light up at once.
        self.nav.setFocus()
        self._fit_screen()
        self._opened_size = self.size()

    def done(self, result: int) -> None:
        """Save what is still waiting; edits that are not valid are dropped only when asked."""
        if self.save_timer.isActive():
            self.save_timer.stop()
            self._save_edits()
        if self.invalid_edits and not ask(
            self,
            "Close without these changes?",
            f"{self.invalid_edits} Changes are saved only once they are valid.",
            "Close anyway",
            kind=WARNING,
        ):
            return
        self.invalid_edits = ""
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
                    lambda: self.plugin_pages.sections,
                ),
                *self._plugin_specs(),
            ]
            if self._plugin_arguments is not None
            else []
        )
        return [
            PageSpec(
                "sliders",
                "General",
                "Startup and how the search bar behaves.",
                self._general_page,
                self._read_general,
            ),
            PageSpec(
                "folder",
                "Search folders",
                "What WinLauncher indexes. Names and paths stay on this computer.",
                self._folders_page,
                self._read_folders,
            ),
            PageSpec(
                "window",
                "Explorer & dialogs",
                "Search right where you already are.",
                self._explorer_page,
                self._read_explorer,
            ),
            PageSpec(
                "ban",
                "Exclusions",
                "Keep folders and files out of the catalog.",
                self._exclusions_page,
                self._read_exclusions,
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
                "Context menu",
                "Your own entries in a result's right-click menu, such as Open in Terminal. "
                "Drag them to change their order.",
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

    def _plugin_specs(self) -> list[PageSpec]:
        """A page per loaded plugin, holding its card."""
        from winlauncher.ui.plugin_settings import plugin_icon  # It builds on this module.

        host = self._plugin_arguments[0].host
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
        return self._plugin_arguments[0].host.config(plugin_id, self.original.plugins).enabled

    def _click_ended(self) -> None:
        if self._plugin_rows_waiting and (row := self.nav.currentRow()) >= 0:
            self._show_plugin_rows(row)

    def _plugin_card(self, plugin_id: str) -> list[QWidget]:
        return [self.plugin_pages.card(plugin_id)]

    def _show_row(self, row: int) -> None:
        if row >= 0:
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
        self._watch(page)

    def _watch(self, page: QWidget) -> None:
        """Save soon after a field of `page` changes, typed text once typing paused."""

        def typed(*_) -> None:
            self._save_soon(TYPING_SAVE_MS)

        def changed(*_) -> None:
            self._save_soon(CHANGE_SAVE_MS)

        for widget in page.findChildren(QWidget):
            if isinstance(widget, QLineEdit | QPlainTextEdit):
                widget.textChanged.connect(typed)
            elif isinstance(widget, QComboBox):
                widget.currentIndexChanged.connect(changed)
            elif isinstance(widget, QAbstractButton) and widget.isCheckable():
                widget.toggled.connect(changed)
            elif isinstance(widget, QAbstractItemView) and (model := widget.model()) is not None:
                # Lists such as search folders, websites and menu commands.
                model.rowsInserted.connect(changed)
                model.rowsRemoved.connect(changed)
                model.rowsMoved.connect(changed)
                model.dataChanged.connect(changed)
                model.modelReset.connect(changed)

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

    def __getattr__(self, name: str):
        """A field of a page not built yet: build the pages, then look again.

        Only reached when normal lookup fails, so built fields cost nothing.
        """
        pending = self.__dict__.get("_specs") is not None and len(
            self.__dict__.get("_built", ())
        ) < len(self.__dict__["_specs"])
        if name.startswith("__") or not pending:
            raise AttributeError(name)
        self.build_all_pages()
        return super().__getattribute__(name)

    @property
    def plugin_pages(self) -> PluginPages | None:
        """The plugin pages' widgets, built at first use; None without plugins."""
        if self._plugin_pages is None and self._plugin_arguments is not None:
            from winlauncher.ui.plugin_settings import PluginPages  # It builds on this module.

            plugins, folder, sources, restart = self._plugin_arguments
            self._plugin_pages = PluginPages(
                self.original,
                plugins,
                self._settings_without_plugins,
                folder,
                self,
                sources,
                self.save_and_restart if restart is not None else None,
            )
            self._plugin_pages.copies_changed.connect(self._copies_changed)
            for card in self._plugin_pages.cards:
                card.enabled.toggled.connect(self.nav.viewport().update)
        return self._plugin_pages

    def _copies_changed(self) -> None:
        self._save_soon(CHANGE_SAVE_MS)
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
        layout.addWidget(self.save_status, 1)
        layout.addWidget(self.buttons)
        return footer

    # Pages ----------------------------------------------------------------------

    def _general_page(self) -> list[QWidget]:
        self.autostart = ToggleSwitch("Start WinLauncher when I sign in to Windows")
        self.autostart.setEnabled(self.set_startup is not None)
        self.autostart.setChecked(bool(self.startup_enabled))
        self.autostart.clicked.connect(self._toggle_startup)
        startup = Card()
        startup.add_row(
            "Start with Windows",
            "Launch WinLauncher in the tray when you sign in. Applies immediately.",
            self.autostart,
        )
        settings = self.original
        self.ctrl_interval = sized_number(
            NumberField(DOUBLE_CTRL_RANGE_MS, settings.double_ctrl_ms, "ms")
        )
        self.ctrl_interval.setAccessibleName("Double-Ctrl interval in milliseconds")
        self.auto_hide_delay = sized_number(
            NumberField(AUTO_HIDE_RANGE_SECONDS, settings.auto_hide_seconds, "seconds", decimals=1)
        )
        self.auto_hide_delay.setAccessibleName(
            "Seconds until the empty bar closes in another window; 0 never"
        )
        self.auto_hide_typed_delay = sized_number(
            NumberField(
                AUTO_HIDE_TYPED_RANGE_SECONDS,
                settings.auto_hide_typed_seconds,
                "seconds",
                decimals=1,
            )
        )
        self.auto_hide_typed_delay.setAccessibleName(
            "Seconds until a bar with a search closes in another window; 0 never"
        )
        self.limit = sized_number(NumberField(RESULT_LIMIT_RANGE, settings.max_results))
        self.limit.setAccessibleName("Maximum results")
        bar = Card()
        bar.add_row(
            "Double-Ctrl speed",
            "How quickly the second Ctrl press must follow the first.",
            with_unit(self.ctrl_interval, "ms"),
        )
        bar.add_row(
            "Close search bar after switching windows",
            "Seconds the empty bar stays open once another window has the focus. 0 keeps it open.",
            with_unit(self.auto_hide_delay, "s"),
        )
        bar.add_row(
            "Close search bar with text after switching",
            "The same with text typed in the bar, so a search you still need lasts longer. "
            "0 keeps it open.",
            with_unit(self.auto_hide_typed_delay, "s"),
        )
        bar.add_row(
            "Maximum results", "How many results a search lists.", with_unit(self.limit, "")
        )
        self.file_preview = ToggleSwitch("Preview the selected file with Alt+P")
        self.file_preview.setChecked(settings.file_preview)
        bar.add_row(
            "File preview",
            "Alt+P (or F3) shows images, PDF pages, text and folder contents beside the results. "
            "The bar opens with it as you left it.",
            self.file_preview,
        )
        if self.placement is not None:
            self.centered = ToggleSwitch("Open the search bar centered")
            self.centered.setChecked(self.placement.centered)
            self.centered.clicked.connect(self.placement.set_centered)
            self.placement.centered_changed.connect(self.centered.setChecked)
            bar.add_row(
                "Center search bar",
                "Open it centered on the screen. Dragging the bar elsewhere turns this off; "
                "drag its left or right edge to change its width. Applies immediately.",
                self.centered,
            )
        self.appearance = QComboBox()
        self.appearance.setAccessibleName("Appearance")
        for label, appearance in APPEARANCE_CHOICES:
            self.appearance.addItem(label, appearance.value)
        self.appearance.setCurrentIndex(self.appearance.findData(settings.appearance))
        looks = Card()
        looks.add_row(
            "Theme",
            "Light or dark colors; Match Windows follows your Windows setting.",
            self.appearance,
        )
        transfer = Card()
        transfer.add_row(
            "Export settings",
            "Save all settings to a file, for another computer or as a backup. "
            "Plugin sign-ins are not included.",
            settings_button("Export…", self.export_settings),
        )
        if self.replace_all is not None:
            transfer.add_row(
                "Import settings",
                "Replace all settings with exported ones. Search folders that do not exist on "
                "this computer are kept, but find nothing.",
                settings_button("Import…", self.import_settings),
            )
        return [
            section_title("Startup"),
            startup,
            section_title("Appearance"),
            looks,
            section_title("Search bar"),
            bar,
            section_title("Settings file"),
            transfer,
        ]

    def export_settings(self) -> None:
        """Write the settings as shown to a file the user picks."""
        try:
            settings = self.read_settings()
        except ValueError as exc:
            message(self, "Check your settings", str(exc), WARNING)
            return
        path = pick_save_path(self, "Export settings", EXPORT_FILE_NAME, SETTINGS_FILE_FILTER)
        if path is None:
            return
        try:
            SettingsFile(path).save(settings)
        except OSError as exc:
            message(self, "Settings not exported", str(exc), ERROR)
            return
        message(self, "Settings exported", str(path), INFO)

    def import_settings(self) -> None:
        """Replace every setting with an exported file's, after the user confirmed it."""
        path = pick_path(self, "Import settings", SETTINGS_FILE_FILTER)
        if path is None or self.replace_all is None:
            return
        try:
            settings = read_exported_settings(path)
        except (OSError, ValueError) as exc:
            message(self, "Settings not imported", str(exc), ERROR)
            return
        if ask(
            self,
            "Replace all settings?",
            f"Every setting is replaced by those in {path.name}. Export the current ones "
            "first to keep them.",
            "Replace",
            kind=WARNING,
        ):
            # This window closes over the replaced settings: its fields must not win.
            self.save_timer.stop()
            self.invalid_edits = ""
            self.replace_all(settings)

    def analyze_catalog(self) -> None:
        """Suggest how to thin out the catalog; ticked suggestions fill in the fields."""
        if self.catalog is None:
            return
        try:
            settings = self.read_settings()
        except ValueError as exc:
            message(self, "Check your settings", str(exc), WARNING)
            return
        if self.analyzing:
            return
        catalog = self.catalog

        def work() -> list[Suggestion]:
            return analyze(settings, catalog.catalog_paths(), catalog.opened_keys())

        self.analyzing = True
        self.analyze_button.setEnabled(False)
        self.analyze_button.setText("Analyzing…")
        if self.tasks is None:
            self._analyzed(work())
        else:
            self.tasks.submit(TaskCategory.PREFETCH, work, self._analyzed, self._analysis_failed)

    def _analysis_failed(self, failure: str) -> None:
        if not self._analysis_done():
            return
        message(self, "Analysis failed", failure, ERROR)

    def _analysis_done(self) -> bool:
        """Re-enable Analyze; False once closing Settings deleted the dialog meanwhile."""
        if not isValid(self):
            return False
        self.analyzing = False
        self.analyze_button.setEnabled(True)
        self.analyze_button.setText("Analyze…")
        return True

    def _analyzed(self, suggestions: list[Suggestion]) -> None:
        """Offer the suggestions, unless the dialog went away meanwhile."""
        if not self._analysis_done() or not self.isVisible():
            return
        if not suggestions:
            message(
                self,
                "Nothing to thin out",
                "No large folder piles up entries you never open.",
                INFO,
            )
            return
        choices = [
            Choice(str(index), suggestion.title, suggestion.detail, checked=not suggestion.opened)
            for index, suggestion in enumerate(suggestions)
        ]
        ticked = choose_items(
            self,
            "Analyze catalog",
            "Ticked suggestions fill in the settings. Nothing changes before you save; "
            "the next scan applies them.",
            choices,
        )
        if not ticked:
            return
        for index, suggestion in enumerate(suggestions):
            if str(index) in ticked:
                self._apply_suggestion(suggestion)

    def _apply_suggestion(self, suggestion: Suggestion) -> None:
        if suggestion.kind == SuggestionKind.DEPTH:
            self.roots.set_depth(suggestion.path, suggestion.levels)
        elif suggestion.kind == SuggestionKind.PROJECTS:
            self.code_projects.setChecked(True)
        else:
            self._build_page(self._row("Ranking"))
            self.ranking.lower_folder(suggestion.path)

    def current_page(self) -> str:
        """The title of the page shown, such as Plugins or a plugin's name."""
        item = self.nav.currentItem()
        return item.text() if item is not None else ""

    def show_page(self, title: str) -> None:
        """Open the page with this title, such as Search folders, in any case."""
        for row in range(self.nav.count()):
            if self.nav.item(row).text().casefold() == title.casefold():
                self.nav.setCurrentRow(row)
                return

    def _folders_page(self) -> list[QWidget]:
        settings = self.original
        self.roots = SearchFolderList(settings.roots, settings.folder_depths, self.catalog)
        self.analyze_button = settings_button("Analyze…", self.analyze_catalog)
        self.code_projects = ToggleSwitch("List code projects with their top level only")
        self.code_projects.setChecked(settings.code_projects_top_level)
        self.apps = ToggleSwitch("Include Start menu, Store and registered applications")
        self.apps.setChecked(settings.index_apps)
        self.windows_tools = ToggleSwitch("Include Windows tools and settings")
        self.windows_tools.setChecked(settings.index_windows_tools)
        self.windows_settings_detail = QComboBox()
        self.windows_settings_detail.setAccessibleName("Windows settings detail")
        for label, detail in WINDOWS_SETTINGS_DETAIL_CHOICES:
            self.windows_settings_detail.addItem(label, detail.value)
        self.windows_settings_detail.setCurrentIndex(
            self.windows_settings_detail.findData(settings.windows_settings_detail)
        )
        self.windows_settings_detail.setEnabled(settings.index_windows_tools)
        self.windows_tools.toggled.connect(self.windows_settings_detail.setEnabled)
        self.windows_tools_english = ToggleSwitch("Also add their English names")
        self.windows_tools_english.setChecked(settings.windows_tools_english)
        # English names would only repeat the names of a Windows shown in English.
        languages = display_languages()
        english_windows = not languages or languages[0].startswith("en")
        self.windows_tools_english.setEnabled(settings.index_windows_tools and not english_windows)
        if not english_windows:
            self.windows_tools.toggled.connect(self.windows_tools_english.setEnabled)
        self.scan_interval = sized_number(
            NumberField(RESCAN_RANGE_SECONDS, settings.rescan_seconds, "seconds")
        )
        self.scan_interval.setAccessibleName("Full refresh interval in seconds")
        self.content_threads = sized_number(
            NumberField(CONTENT_SEARCH_THREADS_RANGE, settings.content_search_threads)
        )
        self.content_threads.setAccessibleName("Content search threads")
        self.content_threads.setToolTip(
            "1–16 parallel file scans for contains:, content: and rg: (Rust only). "
            "More threads can increase disk activity and memory use."
        )
        folders = Card()
        folders.add_block(
            "Folders",
            "Drag folders here from Explorer, or add them. Depth limits how far below a "
            "folder is searched; a folder inside it may reach deeper.",
            self.roots,
        )
        folders.add_row(
            "Code projects: top level only",
            "A folder with .git, pyproject.toml, package.json or the like lists only what "
            "lies directly in it, wherever it is. A project chosen as search folder is "
            "listed in full.",
            self.code_projects,
        )
        if self.catalog is not None:
            folders.add_row(
                "Analyze catalog",
                "Where many entries pile up that you never open, and what would thin them "
                "out. Ticked suggestions fill in the settings.",
                self.analyze_button,
            )
        folders.add_row(
            "Include applications",
            "Start menu shortcuts, Microsoft Store apps and registered programs.",
            self.apps,
        )
        folders.add_row(
            "Include Windows tools and settings",
            "Control Panel tasks, Settings pages, consoles such as services.msc "
            "and system tools such as Task Manager, named in your Windows language.",
            self.windows_tools,
        )
        folders.add_row(
            "Settings detail",
            "Every setting, such as Change mouse pointer size, or only whole pages "
            "of Settings and Control Panel.",
            self.windows_settings_detail,
        )
        folders.add_row(
            "Also in English",
            "Adds the English names, such as Device Manager or Power Options, "
            "which guides on the web use. For Windows in another language.",
            self.windows_tools_english,
        )
        catalog = Card()
        catalog.add_row(
            "Full refresh every",
            "Complete rescans. Folder watching applies changes live in between.",
            with_unit(self.scan_interval, "s"),
        )
        catalog.add_row(
            "Content search threads",
            "Parallel file scans for contains:. More can mean more disk activity.",
            with_unit(self.content_threads, ""),
        )
        return [folders, section_title("Catalog"), catalog]

    def _explorer_page(self) -> list[QWidget]:
        settings = self.original
        self.explorer = ToggleSwitch("Search when typing in Explorer's file view")
        self.explorer.setChecked(settings.explorer_typing)
        self.explorer_tool_order = QComboBox()
        self.explorer_tool_order.setAccessibleName("Explorer tool order")
        self.explorer_tool_order.addItem("Tools first", True)
        self.explorer_tool_order.addItem("Files first", False)
        self.explorer_tool_order.setCurrentIndex(
            self.explorer_tool_order.findData(settings.explorer_tools_first)
        )
        self.explorer_tools_fuzzy = ToggleSwitch("Fuzzy matching for tools")
        self.explorer_tools_fuzzy.setChecked(settings.explorer_tools_fuzzy)
        self.explorer_scan_network = ToggleSwitch("Search subfolders of network folders")
        self.explorer_scan_network.setChecked(settings.explorer_scan_network)
        self.quick_switch = ToggleSwitch("Quick Switch in Open and Save dialogs")
        self.quick_switch.setChecked(settings.quick_switch)
        self.quick_switch.setToolTip(
            "Choosing a folder opens it in the dialog; choosing a file enters its name "
            "without confirming."
        )
        card = Card()
        card.add_row(
            "Type to search in Explorer",
            "Typing in a folder's file list opens a compact bar for that folder; Explorer "
            "follows the result you pick.",
            self.explorer,
        )
        card.add_row(
            "Quick Switch",
            "Type in an Open or Save dialog to search everywhere. Ctrl+G jumps the dialog "
            "to the folder open in Explorer.",
            self.quick_switch,
        )
        card.add_row(
            "Explorer tool order",
            "Commands enabled under Context menu can appear before or after direct folder "
            "entries. Matches in subfolders follow both groups.",
            self.explorer_tool_order,
        )
        card.add_row(
            "Fuzzy matching for tools",
            "Allow loose letter matches in Explorer tool titles and keywords. Off: Cla "
            "matches Claude, cud does not. File matching is independent.",
            self.explorer_tools_fuzzy,
        )
        card.add_row(
            "Subfolders on network drives",
            "In a share or mapped drive outside your search folders, also find matches in "
            "subfolders. Scanning a large share loads the network; its folder's own "
            "entries are always listed.",
            self.explorer_scan_network,
        )
        return [card]

    def _exclusions_page(self) -> list[QWidget]:
        settings = self.original
        self.excluded = PathList(settings.excluded_paths, "Excluded directories")
        self.patterns = QPlainTextEdit("\n".join(settings.excluded_patterns))
        self.patterns.setAccessibleName("Excluded file and folder patterns, one per line")
        self.patterns.setMinimumHeight(PATTERNS_HEIGHT)
        self.patterns.setToolTip(
            "Names such as node_modules or *.lnk, or folder paths such as\n"
            "Projects\\Android\\*\\build (* = one folder) or Android/**/build (** = any depth)."
        )
        self.markers = QLineEdit(", ".join(settings.marker_files))
        self.markers.setAccessibleName("Marker file names, comma-separated")
        self.keep_marked = ToggleSwitch("Keep marked folders themselves findable")
        self.keep_marked.setChecked(settings.keep_marked_folders)
        card = Card()
        card.add_block(
            "Excluded folders and entries",
            "Skipped with everything inside them; single entries come from a result's menu.",
            self.excluded,
        )
        card.add_block(
            "Patterns",
            "One per line: names such as node_modules or *.lnk, or paths such as Android/**/build.",
            self.patterns,
        )
        card.add_block(
            "Marker files",
            "A folder that contains one of these files is skipped entirely. Separate "
            "names with commas.",
            self.markers,
        )
        card.add_row(
            "Keep marked folders findable",
            "The marked folder itself still shows up in results; only what is inside "
            "it is skipped.",
            self.keep_marked,
        )
        return [card]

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

    def _toggle_startup(self, enabled: bool) -> None:
        try:
            self.set_startup(enabled)
        except OSError as exc:
            message(self, "Autostart not changed", str(exc), ERROR)
        # Show what the Startup folder actually contains, after success or failure.
        actual = self.startup_state() if self.startup_state else not enabled
        self.autostart.setChecked(actual)

    def _use_theme_icons(self) -> None:
        for row, spec in enumerate(self._specs):
            if isinstance(spec.icon, str):  # A plugin's own icon keeps its colors.
                self.nav.item(row).setIcon(line_icon(spec.icon, colors().faint, colors().accent))

    def add_exclusion(self, *, folder: Path | None = None, pattern: str | None = None) -> None:
        """An exclusion saved elsewhere meanwhile, such as from a result's menu.

        It joins the fields, so saving them later keeps it instead of dropping it.
        """
        if self._row("Exclusions") not in self._built:
            # Its fields read `original` when they are built.
            original = self.original
            if folder is not None and str(folder) not in original.excluded_paths:
                original = replace(original, excluded_paths=(*original.excluded_paths, str(folder)))
            if pattern and pattern not in original.excluded_patterns:
                original = replace(
                    original, excluded_patterns=(*original.excluded_patterns, pattern)
                )
            self.original = original
            return
        if folder is not None:
            self.excluded.add_folders([folder])
        if pattern and pattern not in split_lines(self.patterns.toPlainText()):
            self.patterns.appendPlainText(pattern)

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

    def _read_general(self, settings: Settings) -> Settings:
        return replace(
            settings,
            double_ctrl_ms=self.ctrl_interval.value(),
            file_preview=self.file_preview.isChecked(),
            auto_hide_seconds=self.auto_hide_delay.value(),
            auto_hide_typed_seconds=self.auto_hide_typed_delay.value(),
            max_results=self.limit.value(),
            appearance=self.appearance.currentData(),
        )

    def _read_folders(self, settings: Settings) -> Settings:
        return replace(
            settings,
            roots=self.roots.paths(),
            folder_depths=self.roots.depths(),
            code_projects_top_level=self.code_projects.isChecked(),
            index_apps=self.apps.isChecked(),
            index_windows_tools=self.windows_tools.isChecked(),
            windows_tools_english=self.windows_tools_english.isChecked(),
            windows_settings_detail=self.windows_settings_detail.currentData(),
            rescan_seconds=self.scan_interval.value(),
            content_search_threads=self.content_threads.value(),
        )

    def _read_explorer(self, settings: Settings) -> Settings:
        return replace(
            settings,
            explorer_typing=self.explorer.isChecked(),
            explorer_tools_first=self.explorer_tool_order.currentData(),
            explorer_tools_fuzzy=self.explorer_tools_fuzzy.isChecked(),
            explorer_scan_network=self.explorer_scan_network.isChecked(),
            quick_switch=self.quick_switch.isChecked(),
        )

    def _read_exclusions(self, settings: Settings) -> Settings:
        return replace(
            settings,
            excluded_paths=self.excluded.paths(),
            excluded_patterns=split_lines(self.patterns.toPlainText()),
            marker_files=split_commas(self.markers.text()),
            keep_marked_folders=self.keep_marked.isChecked(),
        )

    def close_at_quit(self) -> None:
        """Close as WinLauncher quits: save valid edits still waiting, drop others unasked."""
        if self.save_timer.isActive():
            self.save_timer.stop()
            self._save_edits()
        self.invalid_edits = ""
        self.reject()

    def _save_soon(self, delay_ms: int) -> None:
        """Save the edits after `delay_ms`, unless another edit comes first."""
        if not isValid(self.save_timer):  # Fields still report while the window is deleted.
            return
        self.save_timer.start(delay_ms)
        if self._has_edits():
            self.save_status.saving()

    def _has_edits(self) -> bool:
        """Whether the fields differ from what is saved; edits not valid yet count."""
        try:
            return self.read_settings() != self.original
        except ValueError:
            return True

    def _save_edits(self) -> None:
        """Save the edits if they changed anything; the footer tells what came of it."""
        try:
            settings = self.read_settings()
        except ValueError as exc:
            self._show_problem(str(exc), invalid=True)
            return
        if settings == self.original:
            self._show_problem("")
            return
        try:
            self._store(settings)
        except OSError as exc:
            self._show_problem(f"Not saved: {exc}")

    def save(self) -> bool:
        """Validate and store the edits now, such as before a restart; a problem is told."""
        self.save_timer.stop()
        try:
            settings = self.read_settings()
        except ValueError as exc:
            self._show_problem(str(exc), invalid=True)
            message(self, "Check your settings", str(exc), WARNING)
            return False
        try:
            self._store(settings)
        except OSError as exc:
            message(self, "Settings not saved", str(exc), ERROR)
            return False
        return True

    def _store(self, settings: Settings) -> None:
        """Raise OSError when the settings file cannot be written."""
        if self.persist:
            self.persist(settings)
        self.result_settings = settings
        self.original = settings
        self.invalid_edits = ""
        self.save_status.saved()
        if self._plugin_pages is not None:
            self._plugin_pages.show_status()  # Refresh now follows the saved switch.

    def _show_problem(self, problem: str, *, invalid: bool = False) -> None:
        """Name why the edits are not saved in the footer, until it is cleared.

        Only `invalid` edits make closing ask: typing fixes them, not a full disk.
        """
        self.invalid_edits = problem if invalid else ""
        if problem:
            self.save_status.problem(problem)
        else:
            self.save_status.clear()

    def save_and_restart(self) -> None:
        """Keep the edits, then restart WinLauncher, such as to load a new plugin."""
        if self.save() and self.restart_app is not None:
            self.restart_app()
