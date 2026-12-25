"""Search folder controls and catalog analysis for the settings dialog."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace

from PySide6.QtWidgets import QWidget
from shiboken6 import isValid

from winlauncher.catalog.analysis import Suggestion, SuggestionKind, analyze
from winlauncher.catalog.store import CatalogStore
from winlauncher.platform.windows_tools import display_languages
from winlauncher.plugins.api import Choice
from winlauncher.settings import (
    CONTENT_SEARCH_THREADS_RANGE,
    RESCAN_RANGE_SECONDS,
    Settings,
    WindowsSettingsDetail,
)
from winlauncher.ui.folder_list import SearchFolderList
from winlauncher.ui.messages import ERROR, INFO, WARNING, message
from winlauncher.ui.plugin_dialogs import choose_items
from winlauncher.ui.settings_widgets import settings_button, with_unit
from winlauncher.ui.tasks import BackgroundTasks, TaskCategory
from winlauncher.ui.widgets import (
    Card,
    ToggleSwitch,
    choice_box,
    number_field,
    section_title,
)

WINDOWS_SETTINGS_DETAIL_CHOICES = (
    ("Every setting", WindowsSettingsDetail.EVERY_SETTING),
    ("Pages only", WindowsSettingsDetail.PAGES),
)
SECONDS_PER_MINUTE = 60
RESCAN_RANGE_MINUTES = (1, RESCAN_RANGE_SECONDS[1] // SECONDS_PER_MINUTE)


def _minutes(seconds: int) -> int:
    """The whole minutes shown for an interval of the settings file."""
    return max(RESCAN_RANGE_MINUTES[0], round(seconds / SECONDS_PER_MINUTE))


class FolderPage:
    def __init__(
        self,
        parent: QWidget,
        catalog: CatalogStore | None,
        tasks: BackgroundTasks | None,
        read_settings: Callable[[], Settings],
        lower_folder: Callable[[str], None],
    ) -> None:
        self.parent = parent
        self.catalog = catalog
        self.tasks = tasks
        self.read_settings = read_settings
        self.lower_folder = lower_folder
        self.analyzing = False

    def build(self, settings: Settings) -> list[QWidget]:
        return [
            self._folders_card(settings),
            section_title("Apps and Windows"),
            self._windows_card(settings),
            section_title("Catalog"),
            self._catalog_card(settings),
        ]

    def _folders_card(self, settings: Settings) -> Card:
        self.roots = SearchFolderList(settings.roots, settings.folder_depths, self.catalog)
        self.code_projects = ToggleSwitch(
            "List code projects with their top level only",
            checked=settings.code_projects_top_level,
        )
        self.analyze_button = settings_button("Analyze…", self.analyze_catalog)
        card = Card()
        card.add_block(
            "Folders",
            "Drag folders here from Explorer, or add them. Depth limits how far below a "
            "folder is searched; a folder inside it may reach deeper.",
            self.roots,
            search_words=("directory", "drive", "Ordner", "Verzeichnis", "Laufwerk", "Tiefe"),
        )
        card.add_row(
            "Code projects: top level only",
            "A folder with .git, pyproject.toml, package.json or the like lists only what "
            "lies directly in it, wherever it is. A project chosen as search folder is "
            "listed in full.",
            self.code_projects,
            search_words=("repository", "development", "Projekte", "Entwicklung"),
        )
        if self.catalog is not None:
            card.add_row(
                "Analyze catalog",
                "Where many entries pile up that you never open, and what would thin them "
                "out. Ticked suggestions fill in the settings.",
                self.analyze_button,
                search_words=("clean up", "clutter", "analysieren", "aufräumen"),
            )
        return card

    def _windows_card(self, settings: Settings) -> Card:
        self.apps = ToggleSwitch(
            "Include Start menu, Store and registered applications", checked=settings.index_apps
        )
        self.windows_tools = ToggleSwitch(
            "Include Windows tools and settings", checked=settings.index_windows_tools
        )
        self.windows_settings_detail = choice_box(
            "Windows settings detail",
            WINDOWS_SETTINGS_DETAIL_CHOICES,
            settings.windows_settings_detail,
        )
        self.windows_settings_detail.setEnabled(settings.index_windows_tools)
        self.windows_tools.toggled.connect(self.windows_settings_detail.setEnabled)
        self.windows_tools_english = ToggleSwitch(
            "Also add their English names", checked=settings.windows_tools_english
        )
        # English names would only repeat the names of a Windows shown in English.
        languages = display_languages()
        english_windows = not languages or languages[0].startswith("en")
        self.windows_tools_english.setEnabled(settings.index_windows_tools and not english_windows)
        if not english_windows:
            self.windows_tools.toggled.connect(self.windows_tools_english.setEnabled)
        card = Card()
        card.add_row(
            "Include applications",
            "Start menu shortcuts, Microsoft Store apps and registered programs.",
            self.apps,
            search_words=("software", "Programme", "Anwendungen", "Startmenü"),
        )
        card.add_row(
            "Include Windows tools and settings",
            "Control Panel tasks, Settings pages, consoles such as services.msc "
            "and system tools such as Task Manager, named in your Windows language.",
            self.windows_tools,
            search_words=("administration", "Systemsteuerung", "Verwaltung", "Systemprogramme"),
        )
        card.add_row(
            "Settings detail",
            "Every setting, such as Change mouse pointer size, or only whole pages "
            "of Settings and Control Panel.",
            self.windows_settings_detail,
            search_words=("Systemsteuerung", "Einstellungen", "Umfang"),
        )
        card.add_row(
            "Also in English",
            "Adds the English names, such as Device Manager or Power Options, "
            "which guides on the web use. For Windows in another language.",
            self.windows_tools_english,
            search_words=("translation", "Sprache", "Englisch", "Übersetzung"),
        )
        return card

    def _catalog_card(self, settings: Settings) -> Card:
        self.scan_interval = number_field(
            "Full refresh interval in minutes",
            RESCAN_RANGE_MINUTES,
            _minutes(settings.rescan_seconds),
            "minutes",
        )
        self.content_threads = number_field(
            "Content search threads", CONTENT_SEARCH_THREADS_RANGE, settings.content_search_threads
        )
        self.content_threads.setToolTip(
            "1–16 parallel file scans for contains:, content: and rg: (Rust only). "
            "More threads can increase disk activity and memory use."
        )
        card = Card()
        card.add_row(
            "Full refresh every",
            "Complete rescans. Folder watching applies changes live in between.",
            with_unit(self.scan_interval, "min"),
            search_words=("interval", "reindex", "Intervall", "aktualisieren", "neu einlesen"),
        )
        card.add_row(
            "Content search threads",
            "Parallel file scans for contains:. More can mean more disk activity.",
            with_unit(self.content_threads, ""),
            search_words=("performance", "cpu", "Inhaltssuche", "Dateiinhalt", "Leistung"),
        )
        return card

    def read(self, settings: Settings) -> Settings:
        return replace(
            settings,
            roots=self.roots.paths(),
            folder_depths=self.roots.depths(),
            code_projects_top_level=self.code_projects.isChecked(),
            index_apps=self.apps.isChecked(),
            index_windows_tools=self.windows_tools.isChecked(),
            windows_tools_english=self.windows_tools_english.isChecked(),
            windows_settings_detail=self.windows_settings_detail.currentData(),
            rescan_seconds=self._rescan_seconds(settings.rescan_seconds),
            content_search_threads=self.content_threads.value(),
        )

    def _rescan_seconds(self, saved: int) -> int:
        """The chosen interval; one of odd seconds from the settings file stays until changed."""
        minutes = self.scan_interval.value()
        return saved if minutes == _minutes(saved) else minutes * SECONDS_PER_MINUTE

    def analyze_catalog(self) -> None:
        """Suggest how to thin out the catalog; ticked suggestions fill in the fields."""
        if self.catalog is None:
            return
        try:
            settings = self.read_settings()
        except ValueError as exc:
            message(self.parent, "Check your settings", str(exc), WARNING)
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
        message(self.parent, "Analysis failed", failure, ERROR)

    def _analysis_done(self) -> bool:
        """Re-enable Analyze; False once closing Settings deleted the dialog meanwhile."""
        if not isValid(self.parent):
            return False
        self.analyzing = False
        self.analyze_button.setEnabled(True)
        self.analyze_button.setText("Analyze…")
        return True

    def _analyzed(self, suggestions: list[Suggestion]) -> None:
        """Offer the suggestions, unless the dialog went away meanwhile."""
        if not self._analysis_done() or not self.parent.isVisible():
            return
        if not suggestions:
            message(
                self.parent,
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
            self.parent,
            "Analyze catalog",
            "Ticked suggestions change the settings at once, and the catalog is scanned again.",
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
            self.lower_folder(suggestion.path)
