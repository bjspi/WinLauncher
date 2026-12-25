"""Shared plugin fixtures."""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


from winlauncher.plugins.api import (
    Chip,
    ChipTone,
    Plugin,
    PluginItem,
    PluginOption,
)
from winlauncher.search.query_parser import parse_query

ANNA = PluginItem("u1", "Anna Schmidt", target="tg://resolve?domain=anna", keywords=("annas",))
BERND = PluginItem("u2", "Bernd Weber", target="tg://resolve?domain=bernd")
TEAM = PluginItem(
    "g1",
    "Team Annahme",
    target="tg://privatepost?channel=5",
    breadcrumbs=("Contoso", "Teams", "Annahme"),
    chips=(Chip("Active", ChipTone.SUCCESS), Chip("Group")),
)


class FakePlugin(Plugin):
    id = "fake"
    label = "Fake"
    keyword = "fk"
    options = (PluginOption("count", "Count", 3, bounds=(1, 10), search_words=("Anzahl",)),)

    def __init__(self):
        # A BaseException too, so SystemExit from a plugin can be exercised.
        self.items: list[PluginItem] | BaseException = [ANNA, BERND, TEAM]
        self.opened: list[PluginItem] = []
        self.contexts = []

    def refresh(self, context):
        self.contexts.append(context)
        if isinstance(self.items, BaseException):
            raise self.items
        return self.items

    def open(self, item, context):
        self.opened.append(item)


def query(text: str):
    return parse_query(text)
