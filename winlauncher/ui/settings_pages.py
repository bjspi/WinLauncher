"""General, Explorer and exclusion controls, built only when their page is needed."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace

from PySide6.QtWidgets import QLineEdit, QPlainTextEdit, QWidget

from winlauncher.settings import (
    AUTO_HIDE_RANGE_SECONDS,
    AUTO_HIDE_TYPED_RANGE_SECONDS,
    DOUBLE_CTRL_RANGE_MS,
    RESULT_LIMIT_RANGE,
    Appearance,
    Settings,
)
from winlauncher.ui.bar_placement import BarPlacement
from winlauncher.ui.folder_list import PathList
from winlauncher.ui.messages import ERROR, message
from winlauncher.ui.settings_edits import SettingsEdits
from winlauncher.ui.settings_widgets import (
    FieldNote,
    settings_button,
    split_commas,
    split_lines,
    with_unit,
)
from winlauncher.ui.widgets import (
    Card,
    ToggleSwitch,
    choice_box,
    number_field,
    section_title,
)

APPEARANCE_CHOICES = (
    ("Match Windows", Appearance.SYSTEM),
    ("Light", Appearance.LIGHT),
    ("Dark", Appearance.DARK),
)
TOOL_ORDER_CHOICES = (("Tools first", True), ("Files first", False))
PATTERNS_HEIGHT = 150


class GeneralPage:
    def __init__(
        self,
        parent: QWidget,
        edits: SettingsEdits,
        placement: BarPlacement | None,
        startup_enabled: bool | None,
        set_startup: Callable[[bool], None] | None,
        startup_state: Callable[[], bool] | None,
    ) -> None:
        self.parent = parent
        self.edits = edits
        self.placement = placement
        self.startup_enabled = startup_enabled
        self.set_startup = set_startup
        self.startup_state = startup_state

    def build(self, settings: Settings) -> list[QWidget]:
        return [
            section_title("Startup"),
            self._startup_card(),
            section_title("Appearance"),
            self._looks_card(settings),
            section_title("Search bar"),
            self._search_bar_card(settings),
            section_title("Settings file"),
            self._transfer_card(),
        ]

    def _startup_card(self) -> Card:
        self.autostart = ToggleSwitch(
            "Start WinLauncher when I sign in to Windows", checked=bool(self.startup_enabled)
        )
        self.autostart.setEnabled(self.set_startup is not None)
        self.autostart.clicked.connect(self._toggle_startup)
        card = Card()
        card.add_row(
            "Start with Windows",
            "Launch WinLauncher in the tray when you sign in. Applies immediately.",
            self.autostart,
            search_words=("autostart", "startup", "boot", "login", "logon", "Anmeldung"),
        )
        return card

    def _looks_card(self, settings: Settings) -> Card:
        self.appearance = choice_box("Appearance", APPEARANCE_CHOICES, settings.appearance)
        card = Card()
        card.add_row(
            "Theme",
            "Light or dark colors; Match Windows follows your Windows setting.",
            self.appearance,
            search_words=("appearance", "colour", "design", "Aussehen", "Farben", "dunkel", "hell"),
        )
        return card

    def _transfer_card(self) -> Card:
        card = Card()
        card.add_row(
            "Export settings",
            "Save all settings to a file, for another computer or as a backup. "
            "Plugin sign-ins are not included.",
            settings_button("Export…", self.edits.export_settings),
            search_words=("sync", "sichern", "Sicherung", "exportieren", "Einstellungen"),
        )
        if self.edits.replace_all is not None:
            card.add_row(
                "Import settings",
                "Replace all settings with exported ones. Search folders that do not exist on "
                "this computer are kept, but find nothing.",
                settings_button("Import…", self.edits.import_settings),
                search_words=("restore", "wiederherstellen", "importieren", "Einstellungen"),
            )
        return card

    def read(self, settings: Settings) -> Settings:
        return replace(
            settings,
            double_ctrl_ms=self.ctrl_interval.value(),
            file_preview=self.file_preview.isChecked(),
            auto_hide_seconds=self.auto_hide_delay.value(),
            auto_hide_typed_seconds=self.auto_hide_typed_delay.value(),
            max_results=self.limit.value(),
            appearance=self.appearance.currentData(),
        )

    def _search_bar_card(self, settings: Settings) -> Card:
        self.ctrl_interval = number_field(
            "Double-Ctrl interval in milliseconds",
            DOUBLE_CTRL_RANGE_MS,
            settings.double_ctrl_ms,
            "ms",
        )
        self.auto_hide_delay = number_field(
            "Seconds until the empty bar closes in another window; 0 never",
            AUTO_HIDE_RANGE_SECONDS,
            settings.auto_hide_seconds,
            "seconds",
            decimals=1,
        )
        self.auto_hide_typed_delay = number_field(
            "Seconds until a bar with a search closes in another window; 0 never",
            AUTO_HIDE_TYPED_RANGE_SECONDS,
            settings.auto_hide_typed_seconds,
            "seconds",
            decimals=1,
        )
        self.limit = number_field("Maximum results", RESULT_LIMIT_RANGE, settings.max_results)
        self.file_preview = ToggleSwitch(
            "Preview the selected file with Alt+P", checked=settings.file_preview
        )
        card = Card()
        card.add_row(
            "Double-Ctrl speed",
            "How quickly the second Ctrl press must follow the first.",
            with_unit(self.ctrl_interval, "ms"),
            search_words=("hotkey", "shortcut", "keybinding", "Tastenkürzel", "Strg", "Tempo"),
        )
        card.add_row(
            "Close search bar after switching windows",
            "Seconds the empty bar stays open once another window has the focus. 0 keeps it open.",
            with_unit(self.auto_hide_delay, "s"),
            search_words=("hide", "delay", "timeout", "ausblenden", "schließen", "Verzögerung"),
        )
        card.add_row(
            "Close search bar with text after switching",
            "The same with text typed in the bar, so a search you still need lasts longer. "
            "0 keeps it open.",
            with_unit(self.auto_hide_typed_delay, "s"),
            search_words=("hide", "delay", "timeout", "ausblenden", "schließen", "Verzögerung"),
        )
        card.add_row(
            "Maximum results",
            "How many results a search lists.",
            with_unit(self.limit, ""),
            search_words=("limit", "count", "Anzahl", "Treffer", "Ergebnisse"),
        )
        card.add_row(
            "File preview",
            "Alt+P (or F3) shows images, PDF pages, text and folder contents beside the results. "
            "The bar opens with it as you left it.",
            self.file_preview,
            search_words=("quick look", "thumbnail", "Vorschau", "Bilder"),
        )
        if self.placement is not None:
            self.centered = ToggleSwitch(
                "Open the search bar centered", checked=self.placement.centered
            )
            self.centered.clicked.connect(self.placement.set_centered)
            self.placement.centered_changed.connect(self.centered.setChecked)
            card.add_row(
                "Center search bar",
                "Open it centered on the screen. Dragging the bar elsewhere turns this off; "
                "drag its left or right edge to change its width. Applies immediately.",
                self.centered,
                search_words=("position", "location", "monitor", "zentrieren", "Mitte", "Breite"),
            )
        return card

    def _toggle_startup(self, enabled: bool) -> None:
        if self.set_startup is None:
            return
        try:
            self.set_startup(enabled)
        except OSError as exc:
            message(self.parent, "Autostart not changed", str(exc), ERROR)
        # Show what the Startup folder actually contains, after success or failure.
        actual = self.startup_state() if self.startup_state else not enabled
        self.autostart.setChecked(actual)


class ExplorerPage:
    def build(self, settings: Settings) -> list[QWidget]:
        self.explorer = ToggleSwitch(
            "Search when typing in Explorer's file view", checked=settings.explorer_typing
        )
        self.explorer_tool_order = choice_box(
            "Explorer tool order", TOOL_ORDER_CHOICES, settings.explorer_tools_first
        )
        self.explorer_tools_fuzzy = ToggleSwitch(
            "Fuzzy matching for tools", checked=settings.explorer_tools_fuzzy
        )
        self.explorer_scan_network = ToggleSwitch(
            "Search subfolders of network folders", checked=settings.explorer_scan_network
        )
        self.quick_switch = ToggleSwitch(
            "Quick Switch in Open and Save dialogs", checked=settings.quick_switch
        )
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
            search_words=("filter", "file manager", "tippen", "Dateimanager"),
        )
        card.add_row(
            "Quick Switch",
            "Type in an Open or Save dialog to search everywhere. Ctrl+G jumps the dialog "
            "to the folder open in Explorer.",
            self.quick_switch,
            search_words=("file picker", "Dateidialog", "öffnen", "speichern"),
        )
        card.add_row(
            "Explorer tool order",
            "Tools enabled under Commands can appear before or after direct folder "
            "entries. Matches in subfolders follow both groups.",
            self.explorer_tool_order,
            search_words=("sort", "Reihenfolge", "Werkzeuge"),
        )
        card.add_row(
            "Fuzzy matching for tools",
            "Allow loose letter matches in Explorer tool titles and keywords. Off: Cla "
            "matches Claude, cud does not. File matching is independent.",
            self.explorer_tools_fuzzy,
            search_words=("typo", "unscharf", "Tippfehler", "Werkzeuge"),
        )
        card.add_row(
            "Subfolders on network drives",
            "In a share or mapped drive outside your search folders, also find matches in "
            "subfolders. Scanning a large share loads the network; its folder's own "
            "entries are always listed.",
            self.explorer_scan_network,
            search_words=("nas", "smb", "Netzwerk", "Netzlaufwerk", "Freigabe", "Unterordner"),
        )
        return [card]

    def read(self, settings: Settings) -> Settings:
        return replace(
            settings,
            explorer_typing=self.explorer.isChecked(),
            explorer_tools_first=self.explorer_tool_order.currentData(),
            explorer_tools_fuzzy=self.explorer_tools_fuzzy.isChecked(),
            explorer_scan_network=self.explorer_scan_network.isChecked(),
            quick_switch=self.quick_switch.isChecked(),
        )


class ExclusionsPage:
    def build(self, settings: Settings) -> list[QWidget]:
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
        self.markers_note = FieldNote()
        self.keep_marked = ToggleSwitch(
            "Keep marked folders themselves findable", checked=settings.keep_marked_folders
        )
        card = Card()
        card.add_block(
            "Excluded folders and entries",
            "Skipped with everything inside them; single entries come from a result's menu.",
            self.excluded,
            search_words=("ignore", "hide", "ausschließen", "ausblenden", "Ordner"),
        )
        card.add_block(
            "Patterns",
            "One per line: names such as node_modules or *.lnk, or paths such as Android/**/build.",
            self.patterns,
            search_words=("wildcard", "glob", "ignore", "Muster", "Platzhalter"),
        )
        card.add_block(
            "Marker files",
            "A folder that contains one of these files is skipped entirely. Separate "
            "names with commas.",
            self.markers,
            self.markers_note,
            search_words=("nobackup", "ignore", "Markierung", "Markerdatei"),
        )
        card.add_row(
            "Keep marked folders findable",
            "The marked folder itself still shows up in results; only what is inside "
            "it is skipped.",
            self.keep_marked,
            search_words=("nobackup", "Markierung", "markierte Ordner"),
        )
        return [card]

    def read(self, settings: Settings) -> Settings:
        return replace(
            settings,
            excluded_paths=self.excluded.paths(),
            excluded_patterns=split_lines(self.patterns.toPlainText()),
            keep_marked_folders=self.keep_marked.isChecked(),
        )

    def read_markers(self, settings: Settings) -> Settings:
        with self.markers_note.covers():
            return replace(settings, marker_files=split_commas(self.markers.text()))
