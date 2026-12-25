"""The settings dialog: which pages it has, and reading the edits made on them.

SettingsNavigation lists and builds the pages. SettingsEdits handles delayed saves,
validation feedback and file transfers. Autostart changes the Startup shortcut
shared with the tray.
"""

from __future__ import annotations

from collections.abc import Callable
from functools import partial
from pathlib import Path

from PySide6.QtCore import QSize
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QVBoxLayout,
    QWidget,
)

from winlauncher.catalog.store import CatalogStore
from winlauncher.settings import Settings
from winlauncher.ui.bar_placement import BarPlacement
from winlauncher.ui.commands import CommandList
from winlauncher.ui.folder_settings import FolderPage
from winlauncher.ui.plugin_settings import PluginPages, plugin_icon
from winlauncher.ui.plugin_sources import SourceWatcher
from winlauncher.ui.plugins import PluginScheduler
from winlauncher.ui.ranking_settings import RankingPage
from winlauncher.ui.remembered_size import RememberedSize
from winlauncher.ui.settings_edits import PageEdits, SettingsEdits
from winlauncher.ui.settings_navigation import PLUGINS, PageSpec, SettingsNavigation
from winlauncher.ui.settings_pages import ExclusionsPage, ExplorerPage, GeneralPage
from winlauncher.ui.settings_sidebar import SettingsSidebar
from winlauncher.ui.settings_widgets import split_lines
from winlauncher.ui.shortcuts_page import shortcuts_page
from winlauncher.ui.tasks import BackgroundTasks
from winlauncher.ui.website_icons import WebsiteIcons
from winlauncher.ui.websites import WebsiteList
from winlauncher.ui.widgets import Card

# The opening size until the user resizes the window, lower on a small screen;
# longer pages scroll.
DIALOG_SIZE = QSize(920, 780)
EXCLUSIONS = "Exclusions"
RANKING = "Ranking"


class SettingsDialog(QDialog):
    """Combine the edits from the pages the user opened into the settings to save."""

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
        """`size_file` keeps the window's size; None forgets it. `data_dir` offers its
        folder and log file; None leaves them out."""
        super().__init__(parent)
        self.setObjectName("settings")
        self.setWindowTitle("WinLauncher settings")
        self.restart_app = restart
        self.website_icons = website_icons
        self.plugins = plugins
        self.plugin_folder = plugin_folder
        self.plugin_sources = plugin_sources
        # Built with the first plugin page shown; see `plugin_pages`.
        self._plugin_pages: PluginPages | None = None
        self.edits = SettingsEdits(
            self, settings, self.read_edits, save, replace_all, self._after_save
        )
        self.general = GeneralPage(
            self, self.edits, placement, startup_enabled, set_startup, startup_state
        )
        self.folders = FolderPage(self, catalog, tasks, self.read_settings, self._lower_folder)
        self.explorer = ExplorerPage()
        self.exclusions = ExclusionsPage()
        self.ranking = RankingPage()
        self.navigation = SettingsNavigation(
            self._page_specs(),
            self._plugin_on,
            self,
            plugins_loading=plugins is not None and plugins.loading,
        )
        self.navigation.page_built.connect(self.edits.watch)
        self.navigation.show_page("General")
        if self.navigation.plugins_loading:
            plugins.loaded.connect(self._plugins_loaded)
        QShortcut(QKeySequence.StandardKey.Find, self, self.navigation.search.focus)
        self._build_frame(data_dir)
        self.navigation.list.setFocus()
        self.window_size = RememberedSize(size_file, DIALOG_SIZE)
        self.window_size.restore(self)

    def _build_frame(self, data_dir: Path | None) -> None:
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        self.buttons.rejected.connect(self.reject)
        # Enter in a field must not close the window; Esc and the button do.
        close = self.buttons.button(QDialogButtonBox.StandardButton.Close)
        close.setAutoDefault(False)
        close.setDefault(False)
        footer = QFrame()
        footer.setObjectName("footer")
        footer_layout = QHBoxLayout(footer)
        footer_layout.setContentsMargins(24, 12, 20, 12)
        footer_layout.addWidget(self.edits.save_status, 1)
        footer_layout.addWidget(self.buttons)
        content = QVBoxLayout()
        content.setContentsMargins(0, 0, 0, 0)
        content.setSpacing(0)
        content.addWidget(self.navigation.pages, 1)
        content.addWidget(footer)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(SettingsSidebar(self.navigation, data_dir))
        layout.addLayout(content, 1)

    @property
    def original(self) -> Settings:
        return self.edits.original

    @property
    def result_settings(self) -> Settings:
        return self.edits.result_settings

    def show_page(self, title: str) -> None:
        """Open the page with this title, such as Search folders, in any case."""
        self.navigation.show_page(title)

    def current_page(self) -> str:
        """The title of the page shown, such as Plugins or a plugin's name."""
        return self.navigation.current_page()

    def _after_save(self) -> None:
        if self._plugin_pages is not None:
            self._plugin_pages.show_status()

    def save(self) -> bool:
        return self.edits.save()

    def done(self, result: int) -> None:
        """Save what is still waiting; edits that are not valid are dropped only when asked."""
        if not self.edits.finish():
            return
        self.window_size.remember(self)
        super().done(result)

    # Pages ----------------------------------------------------------------------

    def _page_specs(self) -> list[PageSpec]:
        plugins = [] if self.plugins is None else [self._plugins_page(), *self._plugin_specs()]
        return [
            PageSpec(
                "sliders",
                "General",
                "Startup and how the search bar behaves.",
                lambda: self.general.build(self.original),
                (self.general.read,),
                search_words=("Allgemein",),
            ),
            PageSpec(
                "folder",
                "Search folders",
                "What WinLauncher indexes. Names and paths stay on this computer.",
                lambda: self.folders.build(self.original),
                (self.folders.read,),
                search_words=("directories", "Suchordner", "Verzeichnisse", "indizieren"),
            ),
            PageSpec(
                "window",
                "Explorer & dialogs",
                "Search right where you already are.",
                lambda: self.explorer.build(self.original),
                (self.explorer.read,),
                search_words=("file manager", "Dateimanager", "Dialoge"),
            ),
            PageSpec(
                "ban",
                EXCLUSIONS,
                "Keep folders and files out of the catalog.",
                lambda: self.exclusions.build(self.original),
                (self.exclusions.read, self.exclusions.read_markers),
                search_words=("blacklist", "ignore", "hide", "Ausschlüsse", "ausschließen"),
            ),
            PageSpec(
                "globe",
                "Websites",
                "Type a keyword to search a website, such as az headphones.",
                self._websites_page,
                (lambda settings: self.websites.read(settings),),  # Built with its page.
                search_words=("bookmark", "url", "browser", "Lesezeichen", "Suchmaschine"),
            ),
            PageSpec(
                "terminal",
                "Commands",
                "Your own entries in a result's context menu, such as Open in Terminal; they can "
                "also have a shortcut or appear in the Explorer search. Drag them to change "
                "their order.",
                self._menu_commands_page,
                (lambda settings: self.menu_commands.read(settings),),
                search_words=("right-click", "script", "Befehle", "Kontextmenü", "Rechtsklick"),
            ),
            *plugins,
            PageSpec(
                "chart",
                RANKING,
                "Lift or lower folders in the results.",
                lambda: self.ranking.build(self.original),
                (self.ranking.read_folders, self.ranking.read_advanced),
                search_words=("priority", "sort", "order", "Rangfolge", "Reihenfolge", "sortieren"),
            ),
            PageSpec(
                "keyboard",
                "Shortcuts",
                "Everything WinLauncher does from the keyboard.",
                shortcuts_page,
                search_words=("hotkey", "keybinding", "Tastenkürzel", "Tastatur"),
            ),
        ]

    def _websites_page(self) -> list[QWidget]:
        self.websites = WebsiteList(self.original.websites, self.website_icons)
        return [_card_around(self.websites)]

    def _menu_commands_page(self) -> list[QWidget]:
        self.menu_commands = CommandList(self.original.menu_commands)
        return [_card_around(self.menu_commands)]

    def _lower_folder(self, path: str) -> None:
        self.navigation.build_page(RANKING)
        self.ranking.lower_folder(path)

    def add_exclusion(self, *, folder: Path | None = None, pattern: str | None = None) -> None:
        """An exclusion saved elsewhere meanwhile, such as from a result's menu.

        It joins the fields, so saving them later keeps it instead of dropping it.
        """
        if not any(spec.title == EXCLUSIONS for spec in self.navigation.built_pages()):
            self.edits.include_saved_exclusion(folder, pattern)
            return
        if folder is not None:
            self.exclusions.excluded.add_folders([folder])
        if pattern and pattern not in split_lines(self.exclusions.patterns.toPlainText()):
            self.exclusions.patterns.appendPlainText(pattern)

    # Plugins ----------------------------------------------------------------------

    def _plugins_page(self) -> PageSpec:
        return PageSpec(
            "plug",
            PLUGINS,
            "Chats and contacts from other programs as results: install them here. "
            "Each plugin's switch, keywords and options are on its own page below.",
            self._plugin_sections,
            search_words=("addon", "add-on", "extension", "Erweiterungen"),
        )

    def _plugin_specs(self) -> list[PageSpec]:
        """A page per plugin loaded so far, holding its card."""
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

    def _plugin_sections(self) -> list[QWidget]:
        if self.plugins.loading:
            return [QLabel("Loading plugins…")]
        return self.plugin_pages.sections

    def _plugin_card(self, plugin_id: str) -> list[QWidget]:
        return [self.plugin_pages.card(plugin_id)]

    def _plugins_loaded(self) -> None:
        self.navigation.add_plugin_pages(self._plugin_specs())

    def _plugin_on(self, plugin_id: str) -> bool:
        """Whether the plugin's switch is on, as shown, or as saved before its page is built."""
        if self._plugin_pages is not None:
            return self._plugin_pages.card(plugin_id).enabled.isChecked()
        return self.plugins.host.config(plugin_id, self.original.plugins).enabled

    @property
    def plugin_pages(self) -> PluginPages | None:
        """The plugin pages' widgets, built at first use; None without plugins."""
        if self.plugins is None or self.plugins.loading:
            return None
        if self._plugin_pages is None:
            self._plugin_pages = PluginPages(
                self.original,
                self.plugins,
                lambda: self._edits_without_plugins().settings,
                self.plugin_folder,
                self,
                self.plugin_sources,
                self.save_and_restart if self.restart_app is not None else None,
            )
            self._plugin_pages.copies_changed.connect(self._copies_changed)
            for card in self._plugin_pages.cards:
                card.enabled.toggled.connect(self.navigation.list.viewport().update)
        return self._plugin_pages

    def _copies_changed(self) -> None:
        self.edits.changed()
        self.navigation.remove_plugin_pages(self._plugin_pages.removed)

    # Reading ----------------------------------------------------------------------

    def read_settings(self) -> Settings:
        """Raise ValueError with a user-facing message for invalid input."""
        edits = self.read_edits()
        if edits.problems:
            raise edits.problems[0].error
        return edits.settings

    def read_edits(self) -> PageEdits:
        """What the pages show, with the problems of the edits that are not valid yet."""
        edits = self._edits_without_plugins()
        if self._plugin_pages is None:
            return edits  # No plugin page was built, so nothing there changed.
        return edits.read(PLUGINS, self._plugin_pages.apply_to)

    def _edits_without_plugins(self) -> PageEdits:
        """The built pages' fields over `original`; pages not built changed nothing."""
        edits = PageEdits(self.original)
        for spec in self.navigation.built_pages():
            for reader in spec.readers:
                edits = edits.read(spec.title, reader)
        return edits

    def close_at_quit(self) -> None:
        """Close as WinLauncher quits: save valid edits still waiting, drop others unasked."""
        self.edits.finish(quitting=True)
        self.reject()

    def save_and_restart(self) -> None:
        """Keep the edits, then restart WinLauncher, such as to load a new plugin."""
        if self.save() and self.restart_app is not None:
            self.restart_app()


def _card_around(editor: QWidget) -> Card:
    """A page's only content, which needs no title of its own."""
    card = Card()
    card.add_block("", "", editor)
    return card
