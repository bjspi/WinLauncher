"""Search the Settings dialog: its pages and every titled row of their cards.

Typing replaces the page list with the matching settings; choosing one opens
its page, scrolls to the row and lights it up for a moment. Each setting brings
other words people look for it by, declared where the setting is.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass

from PySide6.QtCore import QEvent, QObject, Qt, Signal
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QLineEdit, QListWidget, QListWidgetItem, QWidget

from winlauncher.ui.line_icons import line_icon
from winlauncher.ui.theme import colors, theme

NO_MATCH = "No settings match"
TRAY_MENU = "In the tray menu"


@dataclass(frozen=True, eq=False)
class SettingEntry:
    """A page, or a row on it; `widget` is None for the page itself.

    Without a `page_row` it is no setting but found elsewhere, as `page` says.
    """

    page_row: int | None
    page: str
    title: str
    description: str
    search_words: tuple[str, ...] = ()  # Never shown; see `Card`.
    widget: QWidget | None = None


# People look for these in Settings; the result tells where they are.
ELSEWHERE = (
    SettingEntry(
        None,
        TRAY_MENU,
        "Check for updates…",
        "Installs a newer version.",
        ("upgrade", "Aktualisierung", "aktualisieren"),
    ),
    SettingEntry(
        None,
        TRAY_MENU,
        "Clear search history",
        "Forgets what you opened.",
        ("reset", "delete", "Verlauf", "löschen", "zurücksetzen"),
    ),
)


def find(query: str, entries: Sequence[SettingEntry]) -> list[SettingEntry]:
    """Entries matching every word, ignoring case.

    Matches in the title come first, then those in the other shown texts, then
    those of the search words.
    """
    words = query.casefold().split()
    if not words:
        return []
    found: dict[SettingEntry, None] = {}  # In the order found, each once.
    for matches in (_in_title, _in_shown_texts, _in_any_word):
        for entry in entries:
            if all(matches(entry, word) for word in words):
                found[entry] = None
    return list(found)


def _in_title(entry: SettingEntry, word: str) -> bool:
    return word in entry.title.casefold()


def _in_shown_texts(entry: SettingEntry, word: str) -> bool:
    return word in f"{entry.title} {entry.description} {entry.page}".casefold()


def _in_any_word(entry: SettingEntry, word: str) -> bool:
    """Search words match from their start: they are not shown, so a match inside one
    would look random."""
    known = " ".join(entry.search_words).casefold().split()
    return _in_shown_texts(entry, word) or any(text.startswith(word) for text in known)


class SettingsSearch(QObject):
    """The search field and its result list; the dialog places both and opens a choice."""

    chosen = Signal(object)  # The SettingEntry to open.
    active_changed = Signal(bool)  # Results replace the page list while text is typed.

    def __init__(self, entries: Callable[[], list[SettingEntry]], parent: QObject | None = None):
        """`entries` is asked at each keystroke, so rows added meanwhile are found too."""
        super().__init__(parent)
        self.entries = entries
        self.active = False
        self.field = QLineEdit()
        self.field.setObjectName("settingsSearch")
        self.field.setPlaceholderText("Search settings")
        self.field.setAccessibleName("Search settings")
        self.field.setClearButtonEnabled(True)
        self.magnifier = self.field.addAction(QIcon(), QLineEdit.ActionPosition.LeadingPosition)
        self._use_theme_icon()
        theme().changed.connect(self._use_theme_icon)
        self.field.textChanged.connect(self._search)
        self.field.installEventFilter(self)
        self.results = QListWidget()
        self.results.setObjectName("nav")
        self.results.setAccessibleName("Matching settings")
        self.results.setWordWrap(True)  # Long titles wrap instead of scrolling sideways.
        self.results.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.results.hide()
        self.results.itemClicked.connect(self._open)
        self.results.itemActivated.connect(self._open)

    def _use_theme_icon(self) -> None:
        self.magnifier.setIcon(line_icon("search", colors().faint))

    def focus(self) -> None:
        self.field.setFocus(Qt.FocusReason.ShortcutFocusReason)
        self.field.selectAll()

    def refresh(self) -> None:
        """Rebuild visible matches when new pages change navigation row numbers."""
        if self.active:
            self._search(self.field.text())

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        """In the field, Enter opens the selected match, Esc clears typed text first and
        Down moves into the results. Enter never reaches the dialog's Save button.
        """
        if watched is self.field and event.type() == QEvent.Type.KeyPress:
            if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                self._open_current()
                return True
            if event.key() == Qt.Key.Key_Escape and self.field.text():
                self.field.clear()
                return True
            if event.key() == Qt.Key.Key_Down and self.active:
                self.results.setFocus(Qt.FocusReason.OtherFocusReason)
                return True
        return super().eventFilter(watched, event)

    def _search(self, text: str) -> None:
        active = bool(text.strip())
        if active != self.active:
            self.active = active
            self.results.setVisible(active)
            self.active_changed.emit(active)
        self.results.clear()
        if not active:
            return
        for entry in (*find(text, self.entries()), *find(text, ELSEWHERE)):
            self._add_result(entry)
        if self.results.count():
            self.results.setCurrentRow(0)
        else:
            item = QListWidgetItem(NO_MATCH)
            item.setFlags(Qt.ItemFlag.NoItemFlags)
            self.results.addItem(item)

    def _add_result(self, entry: SettingEntry) -> None:
        """The setting's title with where it is on a second line; a page by its name alone."""
        text = entry.title if entry.title == entry.page else f"{entry.title}\n{entry.page}"
        item = QListWidgetItem(text)
        item.setData(Qt.ItemDataRole.UserRole, entry)
        item.setToolTip(entry.description)
        if entry.page_row is None:
            item.setFlags(Qt.ItemFlag.NoItemFlags)  # Nothing here to open.
        self.results.addItem(item)

    def _open_current(self) -> None:
        if (item := self.results.currentItem()) is not None:
            self._open(item)

    def _open(self, item: QListWidgetItem) -> None:
        entry = item.data(Qt.ItemDataRole.UserRole)
        if isinstance(entry, SettingEntry) and entry.page_row is not None:
            self.chosen.emit(entry)
