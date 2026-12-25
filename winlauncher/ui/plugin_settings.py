"""The plugin pages of Settings: getting plugins, and one page per plugin to set it up."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime
from functools import partial
from pathlib import Path

from PySide6.QtCore import QObject, Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QIcon
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QWidget,
)

from winlauncher.catalog.model import path_key
from winlauncher.plugins.api import OptionValue, Plugin, PluginCommand, PluginOption
from winlauncher.plugins.budget import SLOW_SEARCHES_IN_A_ROW
from winlauncher.plugins.config import REFRESH_RANGE_MINUTES, PluginConfig, PluginCopy, copy_id
from winlauncher.plugins.folders import ManifestError, OfferedPlugin, read_manifest
from winlauncher.plugins.registry import PluginSource
from winlauncher.settings import BOOST_RANGE, PLUGIN_TIME_LIMIT_RANGE_MS, Settings
from winlauncher.ui.line_icons import line_icon
from winlauncher.ui.messages import (
    ERROR,
    INFO,
    PRIMARY,
    SECONDARY,
    SUCCESS,
    WARNING,
    ask,
    message,
    show_message,
)
from winlauncher.ui.option_editors import option_editor
from winlauncher.ui.plugin_sources import SourceWatcher
from winlauncher.ui.plugins import PluginScheduler
from winlauncher.ui.settings_widgets import FieldNote, note_label, split_commas, with_unit
from winlauncher.ui.source_settings import SourceSection
from winlauncher.ui.widgets import (
    ButtonRow,
    Card,
    Spinner,
    ToggleSwitch,
    breakable_path,
    number_field,
    section_title,
)

KEYWORD_FIELD_WIDTH = 160  # Room for a few keywords, separated by commas.
KEYWORD_SEARCH_WORDS = ("prefix", "trigger", "Schlüsselwort", "Kürzel")
RESTART_NOW = "Restart now"


class PluginCard(Card):
    """The settings of one plugin; `config` reads them back."""

    def __init__(
        self,
        plugin: Plugin,
        config: PluginConfig,
        scheduler: PluginScheduler,
        edited_settings: Callable[[], Settings],
        add_copy: Callable[[], None],
        remove_copy: Callable[[], None],
    ):
        """`add_copy` adds another instance of the plugin; `remove_copy` removes this copy."""
        super().__init__()
        self.plugin, self.scheduler = plugin, scheduler
        self.edited_settings = edited_settings  # Raises ValueError for invalid edits.
        self.original = config
        self.copy = scheduler.host.copy(plugin.id)  # None unless it copies another plugin.
        self.enabled = ToggleSwitch(f"Use the {plugin.label} plugin", checked=config.enabled)
        source = scheduler.host.source(plugin.id)
        self.add_header(plugin_icon(plugin, source), plugin.label, plugin.description, self.enabled)
        self._add_origin(source)
        self._add_keywords()
        self._add_listing()
        self.options: dict[str, Callable[[], object]] = {}
        for option in plugin.options:
            self._add_option(option, option.value(config.options.get(option.key)))
        self._add_status(add_copy if self.copy is None else remove_copy)
        self.enabled.toggled.connect(self._show_details)
        self._show_details()
        self.show_status()

    def _add_origin(self, source: PluginSource) -> None:
        """Where the plugin came from, and its copies."""
        self.add_row(
            "Installed from",
            _source_location(source),
            _version_label(source),
            search_words=("location", "Herkunft", "Speicherort"),
        )
        self.name: QLineEdit | None = None
        if self.copy is not None:
            base = self.scheduler.host.plugin(self.copy.of)
            self.name = QLineEdit(self.copy.label)
            self.name.setFixedWidth(KEYWORD_FIELD_WIDTH)
            self.name.setAccessibleName(f"Name of the copy {self.plugin.label}")
            self.add_row(
                "Name",
                f"A copy of {base.label if base else self.copy.of} with settings and items of "
                "its own. Its name shows before each item; a new one from the next start.",
                self.name,
                search_words=("rename", "umbenennen"),
            )
        self.pending_copies = _status_label()
        self.pending_row = self.add_row("Copies", "", self.pending_copies)
        for other in self.scheduler.host.shadowed(self.plugin.id):
            self.add_row(
                "Skipped copy",
                f"{_source_location(other)} is not loaded: the copy above comes first. "
                "Remove one of them to use the other.",
                _version_label(other),
            )

    def _add_keywords(self) -> None:
        plugin, words = self.plugin, self.original.keywords
        self.keywords = _keywords_field(words, f"{plugin.label} keywords")
        example = words[0] if words else "kw"
        explanation = (
            f"Typed first, one has {plugin.label} search by itself, such as “{example} anna”, "
            "and lists only what it finds. Separate several with commas."
            if plugin.live_search
            else f"Typed first, one puts {plugin.label} on top, such as “{example} anna”; your "
            f"files are still searched. “@{example} anna” answers from {plugin.label} alone, "
            "and a keyword by itself lists the most recent items. Separate several with commas."
        )
        self.keywords_note = FieldNote()
        self.add_row(
            "Keywords",
            explanation,
            self.keywords,
            self.keywords_note,
            search_words=KEYWORD_SEARCH_WORDS,
        )
        self.route_keywords: dict[str, QLineEdit] = {}
        for route in plugin.routes:
            field = _keywords_field(
                self.original.routes.get(route.id, route.keywords), f"{route.label} keywords"
            )
            self.route_keywords[route.id] = field
            self.add_row(
                f"Keywords for {route.label}",
                route.description or f"Typed first, it searches only “{route.label}”.",
                field,
                search_words=KEYWORD_SEARCH_WORDS,
            )

    def _add_listing(self) -> None:
        """Where the plugin's items show, how often they are listed and how they rank."""
        label, config = self.plugin.label, self.original
        self.in_search = ToggleSwitch(f"{label} items in every search", checked=config.in_search)
        self.refresh_minutes = number_field(
            f"{label} refresh interval in minutes",
            REFRESH_RANGE_MINUTES,
            config.refresh_minutes,
            "minutes",
        )
        if self.plugin.lists():  # One that only searches, behind its keyword, lists nothing.
            self.add_row(
                "In every search",
                "Matching items also appear among files and apps.",
                self.in_search,
                search_words=("global", "always", "immer", "jede Suche"),
            )
            self.add_row(
                "Refresh every",
                "Runs in the background; searches use the last list meanwhile.",
                with_unit(self.refresh_minutes, "min"),
                search_words=("interval", "update", "Intervall", "aktualisieren"),
            )
        self.boost = number_field(f"{label} ranking boost", BOOST_RANGE, config.boost)
        self.add_row(
            "Boost",
            "Lifts (up to 100) or lowers its items against files.",
            self.boost,
            search_words=("priority", "weight", "Rangfolge", "Priorität", "Gewichtung"),
        )

    def _add_status(self, change_copies: Callable[[], None]) -> None:
        """The plugin's buttons, and below them what it is doing.

        `change_copies` adds a copy of the plugin, or removes this one.
        """
        plugin = self.plugin
        # They wrap, so a plugin with many commands fits a narrow window. The plugin's
        # own come first, such as Sign in, then what WinLauncher adds.
        buttons = ButtonRow()
        self.commands: list[tuple[PluginCommand, QPushButton]] = []
        for command in self.scheduler.host.commands(plugin.id):
            button = buttons.add(QPushButton(command.label))
            button.clicked.connect(partial(self._run, command))
            self.commands.append((command, button))
        self.refresh_button = buttons.add(QPushButton("Refresh now"))
        self.refresh_button.clicked.connect(lambda: self.scheduler.refresh(plugin.id))
        self.refresh_button.setVisible(plugin.lists())
        self.copy_button = buttons.add(
            QPushButton("Add copy" if self.copy is None else "Remove copy")
        )
        if self.copy is None:
            self.copy_button.setToolTip(
                f"Another {plugin.label} with its own keywords and settings, such as for a "
                "second account or server."
            )
        self.copy_button.clicked.connect(lambda: change_copies())
        self.add_block("Status", "", buttons)
        self.spinner = Spinner()  # Turns while the plugin lists its items.
        self.spinner.hide()
        self.status = _status_label()
        status = QWidget()
        status_layout = QHBoxLayout(status)
        status_layout.setContentsMargins(0, 0, 0, 0)
        status_layout.addWidget(self.spinner, 0, Qt.AlignmentFlag.AlignTop)
        status_layout.addWidget(self.status, 1)
        self.add_block("", "", status)

    def _show_details(self) -> None:
        """A plugin that is off shows its header only."""
        self.show_details(self.enabled.isChecked())
        if not self.pending_copies.text():
            self.pending_row.setVisible(False)

    def show_pending_copies(self, labels: list[str]) -> None:
        """Name the copies that load from the next start."""
        self.pending_copies.setText(
            f"{', '.join(labels)} {'loads' if len(labels) == 1 else 'load'} from the next start."
            if labels
            else ""
        )
        self._show_details()

    def edited_copy(self) -> PluginCopy | None:
        """This copy with the edited name; None for a plugin that is no copy."""
        if self.copy is None or self.name is None:
            return None
        return replace(self.copy, label=self.name.text().strip())

    def _add_option(self, option: PluginOption, value: OptionValue) -> None:
        editor = option_editor(option, value)
        self.options[option.key] = editor.read
        self.add_row(
            option.label, option.description, editor.control, search_words=option.search_words
        )

    def config(self) -> PluginConfig:
        options = dict(self.original.options)
        options.update({key: read() for key, read in self.options.items()})
        with self.keywords_note.covers():  # The other fields take only valid values.
            return PluginConfig(
                self.plugin.id,
                enabled=self.enabled.isChecked(),
                keywords=split_commas(self.keywords.text()),
                routes={
                    route: split_commas(field.text())
                    for route, field in self.route_keywords.items()
                },
                in_search=self.in_search.isChecked(),
                refresh_minutes=self.refresh_minutes.value(),
                boost=self.boost.value(),
                options=options,
            )

    def _show_commands(self) -> None:
        """Show each of the plugin's buttons that fits now, such as Sign in or Sign out."""
        config = self.scheduler.host.config(self.plugin.id, self.scheduler.settings().plugins)
        for command, button in self.commands:
            button.setVisible(self.scheduler.host.command_shown(self.plugin.id, command, config))

    def show_status(self) -> None:
        self._show_commands()
        if not self.plugin.lists():
            self.status.setText("Searches live when one of its keywords is typed.")
            return
        state = self.scheduler.host.state(self.plugin.id)
        refreshing = self.scheduler.is_refreshing(self.plugin.id)
        parts = []
        if state.refreshed is not None:
            when = datetime.fromtimestamp(state.refreshed).strftime("%H:%M")
            day = (
                ""
                if time.time() - state.refreshed < 86400
                else " on " + datetime.fromtimestamp(state.refreshed).strftime("%Y-%m-%d")
            )
            parts.append(f"{len(state.items):,} items, listed at {when}{day}.")
        if refreshing:
            parts.append("Refreshing…")
        elif self.scheduler.paused_offline:
            parts.append("Automatic refreshes paused: no internet. Refresh now still works.")
        elif state.error:
            parts.append(state.error)
        elif state.refreshed is None:
            parts.append("Not listed yet. Turn it on, then use Refresh now.")
        parts.extend(self._search_status())
        self.status.setText(" ".join(parts))
        self.spinner.setVisible(refreshing)
        saved = self.scheduler.host.config(self.plugin.id, self.scheduler.settings().plugins)
        # A plugin that must be set up first, such as signed in, has nothing to list.
        enabled = not refreshing and saved.enabled and not state.needs_setup
        if not enabled and self.refresh_button.hasFocus():
            # A disabled button hands its focus to the next one, such as Sign in…,
            # which would look as if the refresh had to do with it.
            self.setFocus(Qt.FocusReason.OtherFocusReason)
        self.refresh_button.setEnabled(enabled)

    def _search_status(self) -> list[str]:
        """How long its last search took, and whether it is too slow for every search."""
        record = self.scheduler.host.search_record(self.plugin.id)
        parts = []
        if record.last_ms is not None:
            parts.append(f"Its last search took {record.last_ms:.0f} ms.")
        if record.left_out:
            parts.append(
                "Too slow for every search, so only its keywords search it until it lists "
                "new items."
            )
        return parts

    def _run(self, command: PluginCommand) -> None:
        try:
            settings = self.edited_settings()
        except ValueError as exc:
            message(self.window(), "Check your settings", str(exc), ERROR)
            return
        for _command, button in self.commands:
            button.setEnabled(False)
        self.scheduler.run_command(
            self.plugin.id, command, settings, self.window(), self._command_done
        )

    def _command_done(self, text: str | None, failed: bool) -> None:
        for _command, button in self.commands:
            button.setEnabled(True)
        if text:
            title = "That did not work" if failed else self.plugin.label
            message(self.window(), title, text, ERROR if failed else INFO)
        self.show_status()


class PluginPages(QObject):
    """The plugin pages of the Settings dialog.

    `sections` make up the Plugins page: the plugins the sources offer, what all
    plugins share, and where they come from. Each card of `cards` gets a page of
    its own, listed below it.
    """

    # Copies were added or removed: an edit no widget reports.
    copies_changed = Signal()

    def __init__(
        self,
        settings: Settings,
        scheduler: PluginScheduler,
        current: Callable[[], Settings],
        data_folder: str,
        parent: QObject,
        sources: SourceWatcher | None = None,
        restart: Callable[[], None] | None = None,
    ):
        super().__init__(parent)  # Ends the status connection with the dialog.
        self.original = settings
        self.current = current  # The dialog's other edits, for commands run before saving.
        host = self.host = scheduler.host
        self.restart = restart
        self.copies = list(settings.plugin_copies)  # Edited with the other settings.
        self.removed: set[str] = set()  # Ids of copies removed in this dialog.
        self.cards = [
            PluginCard(
                plugin,
                host.config(plugin.id, settings.plugins),
                scheduler,
                self.edited_settings,
                partial(self.add_copy, plugin),
                partial(self.remove_copy, plugin.id),
            )
            for plugin in host.plugins
        ]
        self._show_pending_copies()
        self.data_folder = Path(data_folder) if data_folder else None
        self.source_section = (
            SourceSection(settings, sources, self.loaded_folders, self.turn_on, restart, self)
            if sources is not None
            else None
        )
        self.sections = self._sections(self._shared_card(settings))
        scheduler.status_changed.connect(self.show_status)
        self.show_status()

    def _shared_card(self, settings: Settings) -> Card:
        """What all plugins share."""
        self.time_limit = number_field(
            "Plugin time limit per search in milliseconds",
            PLUGIN_TIME_LIMIT_RANGE_MS,
            settings.plugin_time_limit_ms,
            "ms",
        )
        self.pause_offline = ToggleSwitch(
            "Pause automatic plugin refreshes without internet",
            checked=settings.plugins_pause_offline,
        )
        shared = Card()
        shared.add_row(
            "Pause plugins without internet",
            "Pauses automatic refreshes and resumes when internet returns. Cached items and "
            "manual actions stay available. Leave off for local or VPN-only services.",
            self.pause_offline,
            search_words=("offline", "pausieren", "Verbindung"),
        )
        self.internet_status = _status_label()
        shared.add_row(
            "Internet connection",
            "Checked every 15 seconds.",
            self.internet_status,
            search_words=("offline", "network", "Netzwerk", "Internetverbindung"),
        )
        shared.add_row(
            "Time limit per search",
            "Plugins search in the background, yet a slow one still makes typing lag. A "
            f"plugin over this limit in {SLOW_SEARCHES_IN_A_ROW} searches in a row is left "
            "out of ordinary searches until it lists new items; its keywords still search "
            "it. 0 turns the limit off.",
            with_unit(self.time_limit, "ms"),
            search_words=("timeout", "performance", "Zeitlimit", "langsam"),
        )
        return shared

    def _sections(self, shared: Card) -> list[QWidget]:
        """The Plugins page: getting plugins, what they all share, and where they come from."""
        sections: list[QWidget] = []
        if self.source_section is not None:
            sections.extend(self.source_section.sections)
        if self.host.problems:
            sections.append(note_label("Not loaded: " + " ".join(self.host.problems)))
        sections.append(section_title("All plugins"))
        sections.append(shared)
        if self.source_section is not None:
            sections.append(section_title("Where plugins come from"))
            sections.append(self.source_section.sources_card)
        if self.data_folder is not None:
            # Below the long path, which would otherwise leave the button no room.
            buttons = ButtonRow()
            buttons.add(QPushButton("Open plugin folder")).clicked.connect(self.open_folder)
            folder = Card()
            folder.add_block(
                "Plugin folder",
                f"{breakable_path(self.data_folder)}\nInstalled plugins lie here; a plugin folder you copy in "
                "loads as well.",
                buttons,
                search_words=("location", "Speicherort", "Pluginordner", "Verzeichnis"),
            )
            sections.append(folder)
        pages = (
            "Each loaded plugin has a page of its own, listed below Plugins at the left."
            if self.cards
            else "No plugin is loaded yet."
        )
        sections.append(
            note_label(
                f"{pages} Plugins are loaded once at start, so installing, activating or "
                "removing one takes effect after a restart. Writing your own is documented in "
                "docs/plugins.md."
            )
        )
        return sections

    def add_copy(self, plugin: Plugin) -> None:
        """Add another instance of `plugin`, which loads from the next start."""
        taken = {copy.id for copy in self.copies} | {loaded.id for loaded in self.host.plugins}
        number = 2
        while copy_id(plugin.id, number) in taken:
            number += 1
        copy = PluginCopy(copy_id(plugin.id, number), plugin.id, f"{plugin.label} {number}")
        self.copies.append(copy)
        self._show_pending_copies()
        self.copies_changed.emit()
        text = (
            f"{copy.label} is added and is on from the next start, with keywords and settings "
            "of its own."
        )
        window = self.cards[0].window()
        if self.restart is None:
            message(window, "Plugin copy added", text, SUCCESS)
            return
        answer = show_message(
            window,
            "Plugin copy added",
            f"{text} Restart now? Your settings are saved first.",
            [("Later", SECONDARY), (RESTART_NOW, PRIMARY)],
            SUCCESS,
        )
        if answer == RESTART_NOW:
            self.restart()

    def remove_copy(self, plugin_id: str) -> None:
        """Remove the copy `plugin_id` with its settings; it stays loaded until a restart."""
        card = next(card for card in self.cards if card.plugin.id == plugin_id)
        if not ask(
            card.window(),
            "Remove plugin copy",
            f"Remove {card.plugin.label} with its settings and items? It stays loaded until "
            "the next start.",
            "Remove",
            kind=WARNING,
        ):
            return
        self.copies = [copy for copy in self.copies if copy.id != plugin_id]
        self.removed.add(plugin_id)
        card.hide()
        self.copies_changed.emit()

    def _show_pending_copies(self) -> None:
        for card in self.cards:
            card.show_pending_copies(
                [
                    copy.label
                    for copy in self.copies
                    if copy.of == card.plugin.id and self.host.plugin(copy.id) is None
                ]
            )

    def edited_copies(self) -> tuple[PluginCopy, ...]:
        """The configured copies, with the names edited on their cards."""
        edited = {
            copy.id: copy
            for card in self.cards
            if card.plugin.id not in self.removed and (copy := card.edited_copy()) is not None
        }
        return tuple(edited.get(copy.id, copy) for copy in self.copies)

    def loaded_folders(self) -> set[str]:
        """Path keys of the folders the loaded plugins came from."""
        folders = (self.host.source(card.plugin.id).folder for card in self.cards)
        return {path_key(folder) for folder in folders if folder is not None}

    def turn_on(self, folder: Path) -> None:
        """Turn on the loaded plugins of `folder`, which was just installed or activated."""
        for card in self.cards:
            loaded_from = self.host.source(card.plugin.id).folder
            if loaded_from is not None and path_key(loaded_from) == path_key(folder):
                card.enabled.setChecked(True)

    def open_folder(self) -> None:
        self.data_folder.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.data_folder)))

    def show_status(self) -> None:
        state = self.host.internet
        self.internet_status.setText(f"Internet: {state.status.value}.")
        for card in self.cards:
            card.show_status()

    def configs(self) -> tuple[PluginConfig, ...]:
        """The edited plugins, plus configured plugins that are not installed now.

        A removed copy's settings go with it.
        """
        shown = {card.plugin.id for card in self.cards}
        kept = tuple(config for config in self.original.plugins if config.id not in shown)
        edited = (card.config() for card in self.cards if card.plugin.id not in self.removed)
        return (*edited, *kept)

    def apply_to(self, settings: Settings) -> Settings:
        """`settings` with the edits of these pages: plugins, sources and activations."""
        edited = replace(
            settings,
            plugins=self.configs(),
            plugin_copies=self.edited_copies(),
            plugin_time_limit_ms=self.time_limit.value(),
            plugins_pause_offline=self.pause_offline.isChecked(),
        )
        if self.source_section is None:
            return edited
        return replace(
            edited,
            plugin_sources=self.source_section.source_locations(),
            active_plugins=self.source_section.active_plugins(),
        )

    def card(self, plugin_id: str) -> PluginCard:
        return next(card for card in self.cards if card.plugin.id == plugin_id)

    def edited_settings(self) -> Settings:
        return self.apply_to(self.current())


def _keywords_field(words: tuple[str, ...], accessible_name: str) -> QLineEdit:
    field = QLineEdit(", ".join(words))
    field.setFixedWidth(KEYWORD_FIELD_WIDTH)
    field.setAccessibleName(accessible_name)
    return field


def _status_label() -> QLabel:
    label = QLabel()
    label.setObjectName("rowDescription")
    label.setWordWrap(True)
    return label


def _version_label(source: PluginSource) -> QLabel:
    label = QLabel(f"Version {source.version}" if source.version else "No version")
    label.setObjectName("unit")
    return label


def _source_location(source: PluginSource) -> str:
    """Where the plugin's code sits, for its settings card."""
    if source.folder is not None:
        return breakable_path(source.folder)
    if source.path is not None:
        return breakable_path(source.path)
    return f"Installed package {source.origin}"


def plugin_icon(plugin: Plugin, source: PluginSource) -> QIcon:
    """The manifest's icon, as under Available plugins; else the plugin's own, else a plug."""
    for path in (_manifest_icon(source), plugin.icon):
        if path and not (icon := QIcon(str(path))).isNull():
            return icon
    return line_icon("plug")


def _manifest_icon(source: PluginSource) -> Path | None:
    if source.folder is None:
        return None
    try:
        return OfferedPlugin(source.folder, read_manifest(source.folder)).icon
    except ManifestError:
        return None
