"""General, Explorer and exclusion controls, built only when their page is needed."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace

from PySide6.QtWidgets import QComboBox, QLineEdit, QPlainTextEdit, QWidget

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
    settings_button,
    split_commas,
    split_lines,
    with_unit,
)
from winlauncher.ui.widgets import Card, NumberField, ToggleSwitch, section_title, sized_number

APPEARANCE_CHOICES = (
    ("Match Windows", Appearance.SYSTEM),
    ("Light", Appearance.LIGHT),
    ("Dark", Appearance.DARK),
)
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
        bar = self._search_bar(settings)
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
            settings_button("Export…", self.edits.export_settings),
        )
        if self.edits.replace_all is not None:
            transfer.add_row(
                "Import settings",
                "Replace all settings with exported ones. Search folders that do not exist on "
                "this computer are kept, but find nothing.",
                settings_button("Import…", self.edits.import_settings),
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

    def _search_bar(self, settings: Settings) -> Card:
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
        return bar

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

    def read(self, settings: Settings) -> Settings:
        return replace(
            settings,
            excluded_paths=self.excluded.paths(),
            excluded_patterns=split_lines(self.patterns.toPlainText()),
            marker_files=split_commas(self.markers.text()),
            keep_marked_folders=self.keep_marked.isChecked(),
        )
