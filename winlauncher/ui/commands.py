"""Context-menu command settings: a title and command line each, and where it is offered."""

from __future__ import annotations

import os
from dataclasses import replace
from pathlib import Path
from typing import NamedTuple

from PySide6.QtCore import QFileInfo, Qt
from PySide6.QtGui import QIcon, QImage, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QFileIconProvider,
    QHBoxLayout,
    QListWidgetItem,
    QPushButton,
)

from winlauncher.commands import NUMBERED_MODIFIERS, SHORTCUT_MODIFIERS, MenuCommand, shortcut_clash
from winlauncher.platform.shell import alias_target
from winlauncher.settings import Settings
from winlauncher.ui.entry_editor import EntryEditor, draft_of
from winlauncher.ui.file_pickers import pick_path
from winlauncher.ui.settings_widgets import split_commas
from winlauncher.ui.widgets import ToggleSwitch, choice_box

COMBO_MIN_CHARACTERS = 12  # A choice box shows at least this much of its entry.
ICON_FILES = "Icons (*.ico *.png *.svg *.webp);;Programs and libraries (*.exe *.dll);;All files (*)"
IMAGE_SUFFIXES = (".ico", ".png", ".svg", ".webp")
HINT = (
    "{folder} is the folder, or a file's folder\n"
    "{path} is the folder or file itself\n"
    "{name} is its name\n"
    "%USERPROFILE% and other variables work, too.\n\n"
    "Programs start in {folder}.\n\n"
    "Claude Code in Windows Terminal:\n"
    'wt.exe -d "{folder}" cmd /k claude'
)


class ShowFor(NamedTuple):
    """The results a command is offered for."""

    folders: bool
    files: bool


SHOW_FOR = (
    ("Folders", ShowFor(folders=True, files=False)),
    ("Files", ShowFor(folders=False, files=True)),
    ("Folders and files", ShowFor(folders=True, files=True)),
)


class CommandDraft(NamedTuple):
    """A list entry as typed; it becomes a `MenuCommand` when validated on save."""

    title: str = ""
    command: str = ""
    folders: bool = True
    files: bool = False
    icon: str = ""
    shortcut: str = ""
    explorer_search: bool = False
    search_keywords: str = ""

    @classmethod
    def of(cls, command: MenuCommand) -> CommandDraft:
        return cls(
            command.title,
            command.command,
            command.folders,
            command.files,
            command.icon,
            command.shortcut,
            command.explorer_search,
            ", ".join(command.search_keywords),
        )

    def label(self) -> str:
        title = self.title.strip() or "New command"
        return f"{title}\n{self.command.strip() or 'Enter a command line'}"

    def entry(self) -> MenuCommand:
        return MenuCommand(
            self.title.strip(),
            self.command.strip(),
            self.folders,
            self.files,
            self.icon.strip(),
            self.shortcut,
            self.explorer_search,
            split_commas(self.search_keywords),
        )


def command_icon(command: MenuCommand) -> QIcon:
    """The command's icon: its chosen file, or else its program's; null if neither exists."""
    file = command.icon_file()
    if file is None or not file.exists():
        return QIcon()
    if file.suffix.lower() in IMAGE_SUFFIXES:
        return QIcon(str(file))
    if os.name != "nt":
        return QFileIconProvider().icon(QFileInfo(str(file)))
    return _program_icon(alias_target(file))


def _program_icon(file: Path) -> QIcon:
    """The first icon of a program or library, in its small and large size."""
    import pywintypes
    import win32gui

    try:
        large, small = win32gui.ExtractIconEx(str(file), 0, 1)
    except pywintypes.error:
        return QIcon()
    icon = QIcon()
    for handle in (*small, *large):
        icon.addPixmap(QPixmap.fromImage(QImage.fromHICON(handle)))
        win32gui.DestroyIcon(handle)
    return icon


class CommandList(EntryEditor):
    def __init__(self, commands: tuple[MenuCommand, ...], parent=None):
        super().__init__("command", "Commands", CommandDraft(), parent)
        # The list order is the menu order; dragging an entry moves it.
        self.list.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.list.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.title = self._text_field("Command title", "Open in Windows Terminal")
        self.command = self._text_field("Command line", 'wt.exe -d "{folder}"')
        self.form_layout.addRow("Title", self.title)
        self.form_layout.addRow("Command line", self.command)
        self._add_search_fields()
        self._add_shortcut_field()
        self._add_icon_field()
        self.duplicate = QPushButton("Duplicate")
        self.duplicate.clicked.connect(self.duplicate_selected)
        self.entry_controls.append(self.duplicate)
        self._finish(HINT, self.duplicate)
        self._show_entries(CommandDraft.of(command) for command in commands)

    def _add_search_fields(self) -> None:
        """What the command is offered for, and how the Explorer search finds it."""
        self.show_for = self._choice_field("Show the command for", SHOW_FOR)
        self.explorer_search = ToggleSwitch("Show in Explorer search")
        self.explorer_search.setToolTip("Offer this command for the folder open in Explorer.")
        self.explorer_search.toggled.connect(self._edited)
        self.fields.append(self.explorer_search)
        self.search_keywords = self._text_field("Search keywords", "wt, terminal")
        self.search_keywords.setToolTip(
            "Optional aliases, separated by commas; the title always matches."
        )
        self.form_layout.addRow("Show for", self.show_for)
        self.form_layout.addRow("Show in Explorer search", self.explorer_search)
        self.form_layout.addRow("Search keywords", self.search_keywords)

    def _add_shortcut_field(self) -> None:
        self.shortcut = self._choice_field(
            "Shortcut",
            (
                ("None", ""),
                *((_shortcut_label(modifier), modifier) for modifier in SHORTCUT_MODIFIERS),
            ),
        )
        self.shortcut.setToolTip(
            "Hold the chosen keys and press Enter or click a file or folder. "
            "For shortcuts without Ctrl, add Ctrl and press 1–9 to choose a result by number. "
            "Ctrl+Shift+Enter still runs apps as administrator. "
            "On many keyboards AltGr also acts as Ctrl+Alt."
        )
        self.form_layout.addRow("Shortcut", self.shortcut)

    def _add_icon_field(self) -> None:
        self.icon = self._text_field("Command icon file", "Automatic: the program's icon")
        self.icon.setToolTip(
            "An .ico, .png, .svg, .webp, .exe or .dll file; leave empty for the program's icon."
        )
        browse = QPushButton("Browse…")
        browse.clicked.connect(self.choose_icon)
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(self.icon, 1)
        row.addWidget(browse)
        self.form_layout.addRow("Icon", row)

    def _choice_field(self, name: str, choices: tuple[tuple[str, object], ...]) -> QComboBox:
        box = choice_box(name, choices)
        # Its long entries would otherwise set the form's width; the open list shows them.
        box.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        box.setMinimumContentsLength(COMBO_MIN_CHARACTERS)
        box.currentIndexChanged.connect(self._edited)
        self.fields.append(box)
        return box

    def read(self, settings: Settings) -> Settings:
        with self.note.covers():
            return replace(settings, menu_commands=self.commands())

    def commands(self) -> tuple[MenuCommand, ...]:
        """The validated list; on an invalid entry or a shared shortcut, raise ValueError."""
        commands = self.entries()
        if clash := shortcut_clash(commands):
            raise ValueError(f"{clash} Give one of them another shortcut.")
        return commands

    def duplicate_selected(self) -> None:
        """A copy below the selected entry, for a variant such as Codex beside Claude."""
        item = self.list.currentItem()
        if item is None:
            return
        draft = draft_of(item)
        # A shortcut runs one command only, so the copy starts without one.
        copy = draft._replace(title=f"{draft.title.strip()} (copy)", shortcut="")
        row = self.list.currentRow() + 1
        self._add_draft(copy, row)
        self.list.setCurrentRow(row)
        self.title.setFocus()
        self.title.selectAll()

    def choose_icon(self) -> None:
        if file := pick_path(self, "Choose icon", ICON_FILES):
            self.icon.setText(str(file))

    def _show_draft(self, draft: CommandDraft) -> None:
        self.title.setText(draft.title)
        self.command.setText(draft.command)
        self.icon.setText(draft.icon)
        self.show_for.setCurrentIndex(self._show_for_index(draft))
        self.shortcut.setCurrentIndex(max(0, self.shortcut.findData(draft.shortcut)))
        self.explorer_search.setChecked(draft.explorer_search)
        self.search_keywords.setText(draft.search_keywords)
        self._update_search_fields(draft.folders)

    @staticmethod
    def _show_for_index(draft: CommandDraft) -> int:
        chosen = ShowFor(draft.folders, draft.files)
        return next((i for i, (_label, choice) in enumerate(SHOW_FOR) if choice == chosen), 0)

    def _typed_draft(self) -> CommandDraft:
        _label, show_for = SHOW_FOR[self.show_for.currentIndex()]
        self._update_search_fields(show_for.folders)
        return CommandDraft(
            self.title.text(),
            self.command.text(),
            show_for.folders,
            show_for.files,
            self.icon.text(),
            self.shortcut.currentData(),
            self.explorer_search.isChecked(),
            self.search_keywords.text(),
        )

    def _store(self, item: QListWidgetItem, draft: CommandDraft) -> None:
        super()._store(item, draft)
        try:
            item.setIcon(command_icon(draft.entry()))
        except ValueError:
            item.setIcon(QIcon())  # Not a valid command yet, such as a new entry.

    def _update_search_fields(self, folders: bool) -> None:
        """File-only commands cannot become actions on the open Explorer folder."""
        self.explorer_search.setEnabled(folders)
        if not folders:
            self.explorer_search.blockSignals(True)
            self.explorer_search.setChecked(False)
            self.explorer_search.blockSignals(False)
        self.search_keywords.setEnabled(folders and self.explorer_search.isChecked())


def _shortcut_label(modifier: str) -> str:
    label = f"{modifier}+Enter, {modifier}+click"
    return f"{label}, Ctrl+{modifier}+1–9" if modifier in NUMBERED_MODIFIERS else label
