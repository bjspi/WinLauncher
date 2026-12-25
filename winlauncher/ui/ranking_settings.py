"""The Ranking page: folders with a priority of their own and the advanced rules as JSON."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, replace
from pathlib import Path

from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtWidgets import QListWidgetItem, QPlainTextEdit, QWidget

from winlauncher.catalog.analysis import LOW_WEIGHT
from winlauncher.catalog.model import path_key
from winlauncher.catalog.priority import (
    AttributePriority,
    ExtensionPriority,
    FolderPriority,
    NamePriority,
    SearchPriority,
)
from winlauncher.settings import BOOST_RANGE, Settings, priority_rules
from winlauncher.ui.folder_list import PathList, labelled
from winlauncher.ui.settings_widgets import FieldNote, note_label, settings_button
from winlauncher.ui.widgets import Card, ToggleSwitch, choice_box, number_field

ADVANCED_RULE_FIELDS = ("name_priorities", "extension_priorities", "attribute_priorities")
RULES_HEIGHT = 300
SHOW_RULES = "Show rules"
HIDE_RULES = "Hide rules"
RULE_ROLE = Qt.ItemDataRole.UserRole + 1  # A row's FolderPriority.
LEVEL_CHOICES = (
    ("High", SearchPriority.HIGH),
    ("Normal", SearchPriority.NORMAL),
    ("Low", SearchPriority.LOW),
    ("Hidden", SearchPriority.IGNORED),
)
LEVEL_LABELS = {level: label for label, level in LEVEL_CHOICES}


@dataclass(frozen=True)
class AdvancedRules:
    names: tuple[NamePriority, ...]
    extensions: tuple[ExtensionPriority, ...]
    attributes: tuple[AttributePriority, ...]


def format_advanced_rules(settings: Settings) -> str:
    rules = {
        name: [asdict(rule) for rule in getattr(settings, name)] for name in ADVANCED_RULE_FIELDS
    }
    return json.dumps(rules, indent=2)


def parse_advanced_rules(text: str) -> AdvancedRules:
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"Advanced rules are not valid JSON: {exc}") from None
    if not isinstance(data, dict):
        raise ValueError("Advanced rules must be a JSON object.")
    unknown = data.keys() - set(ADVANCED_RULE_FIELDS)
    if unknown:
        raise ValueError("Unknown advanced rule keys: " + ", ".join(sorted(unknown)))
    return AdvancedRules(
        names=priority_rules("name_priorities", data.get("name_priorities", [])),
        extensions=priority_rules("extension_priorities", data.get("extension_priorities", [])),
        attributes=priority_rules("attribute_priorities", data.get("attribute_priorities", [])),
    )


class PriorityFolderList(PathList):
    """Folders ranked apart from the others.

    The level and boost of the selected folders are chosen beside the buttons; a row
    shows its own, such as D:\\Projects · High · +25.
    """

    def __init__(self, rules: tuple[FolderPriority, ...], parent: QWidget | None = None):
        super().__init__((), "Folder priorities", parent)
        self.level = choice_box("Level of the selected folders", LEVEL_CHOICES)
        self.boost = number_field("Boost of the selected folders", BOOST_RANGE, 0)
        self.buttons.addWidget(labelled("Level", self.level))
        self.buttons.addWidget(labelled("Boost", self.boost))
        self.level.activated.connect(self._level_chosen)
        self.boost.textChanged.connect(self._boost_changed)
        self.list.itemSelectionChanged.connect(self._show_selected)
        for rule in rules:
            self._set_rule(self._add_row(rule.path), rule)
        self._show_selected()

    def rules(self) -> tuple[FolderPriority, ...]:
        return tuple(item.data(RULE_ROLE) for item in self._items())

    def add_folders(self, folders: list[Path]) -> None:
        """Select what was added, so its level and boost can be chosen at once."""
        known = self.list.count()
        super().add_folders(folders)
        added = self._items()[known:]
        if added:
            self.list.setCurrentItem(added[0])
            self.list.clearSelection()
        for item in added:
            item.setSelected(True)

    def set_rule(self, rule: FolderPriority) -> None:
        """Rank a folder as `rule` says, listed already or not."""
        listed = (item for item in self._items() if path_key(_path(item)) == path_key(rule.path))
        self._set_rule(next(listed, None) or self._add_row(rule.path), rule)
        self._show_selected()

    def _new_row(self, path: str) -> QListWidgetItem:
        item = super()._new_row(path)
        self._set_rule(item, FolderPriority(path))
        return item

    def _set_rule(self, item: QListWidgetItem, rule: FolderPriority) -> None:
        item.setData(RULE_ROLE, rule)
        boost = (f"{rule.weight:+d}",) if rule.weight else ()
        self._show_details(item, LEVEL_LABELS[SearchPriority(rule.search_priority)], *boost)

    def _level_chosen(self, index: int) -> None:
        level = self.level.itemData(index)
        for item in self.list.selectedItems():
            self._set_rule(item, replace(item.data(RULE_ROLE), search_priority=level))

    def _boost_changed(self, _text: str) -> None:
        for item in self.list.selectedItems():
            self._set_rule(item, replace(item.data(RULE_ROLE), weight=self.boost.value()))

    def _show_selected(self) -> None:
        selected = self.list.selectedItems()
        self.level.setEnabled(bool(selected))
        self.boost.setEnabled(bool(selected))
        if not selected:
            return
        rule = selected[0].data(RULE_ROLE)
        self.level.setCurrentIndex(self.level.findData(rule.search_priority))
        with QSignalBlocker(self.boost):  # Shown, not typed: the other folders keep theirs.
            self.boost.setValue(rule.weight)


def _path(item: QListWidgetItem) -> str:
    return item.data(Qt.ItemDataRole.UserRole)


class RankingPage:
    """Folder priorities, with the rules only few people need folded below them."""

    def build(self, settings: Settings) -> list[QWidget]:
        self.rank_projects = ToggleSwitch(
            "Rank code projects first", checked=settings.rank_code_projects
        )
        projects = Card()
        projects.add_row(
            "Code projects first",
            "Lift the folders of code projects, such as git checkouts, in the results; "
            "typing a project's name finds its folder first.",
            self.rank_projects,
            search_words=("repository", "development", "Projekte", "Entwicklung"),
        )
        self.folders = PriorityFolderList(settings.folder_priorities)
        folders = Card()
        folders.add_block(
            "Folder priorities",
            "For what lies in these folders. High comes before everything else, Low only when "
            "nothing else matches, Hidden never. The boost, -100 to 100, lifts or lowers "
            "within a level. The most specific folder wins.",
            self.folders,
            search_words=("priority", "sort", "weight", "Priorität", "Gewichtung", "Ordner"),
        )
        note = note_label(
            "Favorites and what you open also lift results. Exact names and name prefixes "
            "score highest."
        )
        return [projects, folders, note, self._advanced_card(settings)]

    def lower_folder(self, path: str) -> None:
        """Rank `path` low, such as a suggestion of the analysis."""
        self.folders.set_rule(FolderPriority(path, LOW_WEIGHT, SearchPriority.LOW))

    def read_folders(self, settings: Settings) -> Settings:
        return replace(
            settings,
            rank_code_projects=self.rank_projects.isChecked(),
            folder_priorities=self.folders.rules(),
        )

    def read_advanced(self, settings: Settings) -> Settings:
        with self.rules_note.covers():
            advanced = parse_advanced_rules(self.rule_json.toPlainText())
            return replace(
                settings,
                name_priorities=advanced.names,
                extension_priorities=advanced.extensions,
                attribute_priorities=advanced.attributes,
            )

    def _advanced_card(self, settings: Settings) -> Card:
        self.rule_json = QPlainTextEdit(format_advanced_rules(settings))
        self.rule_json.setAccessibleName("Advanced priority rules as JSON")
        self.rule_json.setObjectName("code")
        self.rule_json.setMinimumHeight(RULES_HEIGHT)
        self.rules_note = FieldNote()
        self.fold_button = settings_button(SHOW_RULES, self._toggle_rules)
        self.advanced = Card()
        self.advanced.add_row(
            "Advanced rules",
            "Rank by file name, extension or Windows attribute, written as JSON.",
            self.fold_button,
            search_words=("regex", "file type", "Regeln", "erweitert", "Dateiendung"),
        )
        self.rules_block = self.advanced.add_block(
            "Rules",
            "Each has a search_priority (ignored, low, normal, high) and a weight from -100 to "
            '100, such as {"extension": "bak", "weight": -10, "search_priority": "low"}. '
            "Names are regular expressions.",
            self.rule_json,
            self.rules_note,
        )
        self.advanced.show_details(False)
        return self.advanced

    def _toggle_rules(self) -> None:
        shown = self.rules_block.isHidden()
        self.advanced.show_details(shown)
        self.fold_button.setText(HIDE_RULES if shown else SHOW_RULES)
