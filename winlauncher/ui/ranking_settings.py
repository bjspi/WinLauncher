"""Priority editors and conversion between rule text and settings."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, replace
from pathlib import Path

from PySide6.QtWidgets import QPlainTextEdit, QWidget

from winlauncher.catalog.analysis import LOW_WEIGHT
from winlauncher.catalog.priority import (
    AttributePriority,
    ExtensionPriority,
    FolderPriority,
    NamePriority,
    SearchPriority,
)
from winlauncher.settings import Settings, priority_rules
from winlauncher.ui.settings_widgets import note_label
from winlauncher.ui.widgets import Card, ToggleSwitch

ADVANCED_RULE_FIELDS = ("name_priorities", "extension_priorities", "attribute_priorities")
FOLDER_PRIORITY_FORMAT = "25 | D:\\Projects | high"
PRIORITIES_HEIGHT = 180
RULES_HEIGHT = 300


@dataclass(frozen=True)
class AdvancedRules:
    names: tuple[NamePriority, ...]
    extensions: tuple[ExtensionPriority, ...]
    attributes: tuple[AttributePriority, ...]


def format_folder_priorities(rules: tuple[FolderPriority, ...]) -> str:
    return "\n".join(f"{rule.weight} | {rule.path} | {rule.search_priority}" for rule in rules)


def parse_folder_priorities(text: str) -> tuple[FolderPriority, ...]:
    """One `weight | absolute folder | optional search priority` rule per line."""
    rules = []
    for number, line in enumerate(text.splitlines(), start=1):
        if line.strip():
            rules.append(_parse_folder_priority(number, line))
    return tuple(rules)


def _parse_folder_priority(number: int, line: str) -> FolderPriority:
    parts = [part.strip() for part in line.split("|")]
    if len(parts) not in (2, 3):
        raise ValueError(f"Ranking line {number}: use {FOLDER_PRIORITY_FORMAT}")
    weight, folder = parts[0], parts[1]
    search = parts[2] if len(parts) == 3 else SearchPriority.NORMAL
    try:
        boost = int(weight)
    except ValueError:
        raise ValueError(f"Ranking line {number}: the boost must be a whole number.") from None
    if not Path(folder).is_absolute():
        raise ValueError(f"Ranking line {number}: the folder must be an absolute path.")
    return FolderPriority(folder, boost, search)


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


class RankingPages:
    """Lazy editors for the Ranking and Advanced rules pages."""

    def __init__(self, settings: Settings):
        self.original = settings

    def lower_folder(self, path: str) -> None:
        line = f"{LOW_WEIGHT} | {path} | {SearchPriority.LOW}"
        current = self.priorities.toPlainText().rstrip("\n")
        self.priorities.setPlainText(f"{current}\n{line}" if current else line)

    def ranking_page(self) -> list[QWidget]:
        settings = self.original
        self.rank_projects = ToggleSwitch("Rank code projects first")
        self.rank_projects.setChecked(settings.rank_code_projects)
        projects = Card()
        projects.add_row(
            "Code projects first",
            "Lift the folders of code projects, such as git checkouts, in the results; "
            "typing a project's name finds its folder first.",
            self.rank_projects,
        )
        self.priorities = QPlainTextEdit(format_folder_priorities(settings.folder_priorities))
        self.priorities.setPlaceholderText(f"{FOLDER_PRIORITY_FORMAT}\n-20 | C:\\Archive | low")
        self.priorities.setAccessibleName("Folder priorities, one per line")
        self.priorities.setMinimumHeight(PRIORITIES_HEIGHT)
        card = Card()
        card.add_block(
            "Folder priorities",
            "One per line: boost from -100 to 100 | folder | optional class (high, normal, "
            "low or ignored). The most specific folder wins.",
            self.priorities,
        )
        note = note_label(
            "Favorites and what you open also lift results. Exact names and name prefixes "
            "score highest."
        )
        return [projects, card, note]

    def advanced_page(self) -> list[QWidget]:
        settings = self.original
        self.rule_json = QPlainTextEdit(format_advanced_rules(settings))
        self.rule_json.setAccessibleName("Advanced priority rules as JSON")
        self.rule_json.setObjectName("code")
        self.rule_json.setMinimumHeight(RULES_HEIGHT)
        card = Card()
        card.add_block(
            "Rules",
            "Filename regex, extension and Windows attribute rules. Each has a "
            "search_priority (ignored, low, normal, high) and a weight from -100 to 100.",
            self.rule_json,
        )
        example = note_label(
            'Example extension rule: {"extension": "bak", "weight": -10, "search_priority": "low"}'
        )
        return [card, example]

    def read_ranking(self, settings: Settings) -> Settings:
        return replace(
            settings,
            rank_code_projects=self.rank_projects.isChecked(),
            folder_priorities=parse_folder_priorities(self.priorities.toPlainText()),
        )

    def read_advanced(self, settings: Settings) -> Settings:
        advanced = parse_advanced_rules(self.rule_json.toPlainText())
        return replace(
            settings,
            name_priorities=advanced.names,
            extension_priorities=advanced.extensions,
            attribute_priorities=advanced.attributes,
        )
