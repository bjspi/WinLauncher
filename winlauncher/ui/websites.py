"""Website settings: a keyword, title and URL for each, with the site's icon."""

from __future__ import annotations

from dataclasses import replace
from typing import NamedTuple

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QListWidgetItem

from winlauncher.settings import Settings
from winlauncher.ui.entry_editor import EntryEditor, draft_of
from winlauncher.ui.settings_widgets import note_label
from winlauncher.ui.website_icons import WebsiteIcons
from winlauncher.websites import WebsiteShortcut

# Favicons follow URL edits once typing pauses, not on every keystroke.
ICON_PREVIEW_DELAY_MS = 500
HINT = (
    "Use %s where the search text belongs.\n\n"
    "az headphones → searches Amazon\n"
    "az → opens the website\n\n"
    "YouTube example:\nhttps://www.youtube.com/results?search_query=%s"
)
PRIVACY_NOTE = (
    "Favicons load directly from each website. Search text is sent only when you open a result."
)


class WebsiteDraft(NamedTuple):
    """A list entry as typed; it becomes a `WebsiteShortcut` when validated on save."""

    keyword: str = ""
    title: str = ""
    url: str = ""

    def label(self) -> str:
        title = self.title.strip() or "New website"
        return f"{title}\n{self.keyword.strip() or 'Choose a keyword'}"

    def entry(self) -> WebsiteShortcut:
        return WebsiteShortcut(self.keyword.strip(), self.title.strip(), self.url.strip())


class WebsiteList(EntryEditor):
    def __init__(self, websites: tuple[WebsiteShortcut, ...], icons: WebsiteIcons, parent=None):
        super().__init__("website", "Website shortcuts", WebsiteDraft(), parent)
        self.icons = icons
        self.keyword = self._text_field("Website keyword", "az")
        self.title = self._text_field("Website title", "Amazon")
        self.url = self._text_field("Website URL", "https://www.amazon.de/s?k=%s")
        self.url.setToolTip("Use %s for the search text, or a fixed URL to open a page.")
        self.form_layout.addRow("Keyword", self.keyword)
        self.form_layout.addRow("Title", self.title)
        self.form_layout.addRow("URL", self.url)
        self._finish(HINT)
        self.layout().addWidget(note_label(PRIVACY_NOTE))
        self.preview_timer = QTimer(self)
        self.preview_timer.setSingleShot(True)
        self.preview_timer.setInterval(ICON_PREVIEW_DELAY_MS)
        self.preview_timer.timeout.connect(self._refresh_icons)
        self.icons.changed.connect(self._refresh_icons)
        self._show_entries(WebsiteDraft(site.keyword, site.title, site.url) for site in websites)

    def read(self, settings: Settings) -> Settings:
        with self.note.covers():
            return replace(settings, websites=self.entries())

    def _show_draft(self, draft: WebsiteDraft) -> None:
        self.keyword.setText(draft.keyword)
        self.title.setText(draft.title)
        self.url.setText(draft.url)

    def _typed_draft(self) -> WebsiteDraft:
        return WebsiteDraft(self.keyword.text(), self.title.text(), self.url.text())

    def _store(self, item: QListWidgetItem, draft: WebsiteDraft) -> None:
        super()._store(item, draft)
        if item.icon().isNull():
            item.setIcon(self.icons.fallback)
        self.preview_timer.start()

    def _refresh_icons(self) -> None:
        if not self.isVisible():
            return
        for item in self._items():
            item.setIcon(self.icons.icon_for(draft_of(item).url.strip()))

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._refresh_icons()
