"""Page layout, navigation and save status shared by the settings editors."""

from __future__ import annotations

from collections.abc import Callable
from typing import NamedTuple

from PySide6.QtCore import QPropertyAnimation, Qt, QTimer, Signal
from PySide6.QtGui import QIcon, QMouseEvent, QWheelEvent
from PySide6.QtWidgets import (
    QAbstractScrollArea,
    QFrame,
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QPushButton,
    QScrollArea,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QVBoxLayout,
    QWidget,
)

from winlauncher.search.native_engine import ENGINE_VARIABLE, native_availability, requested_engine
from winlauncher.settings import Settings
from winlauncher.ui.widgets import Card, PageHeader, Spinner, key_caps, section_title

SAVED_MESSAGE_MS = 2500  # How long the footer confirms a save before it fades.
SAVED_FADE_MS = 500  # How long the confirmation takes to fade out.
FOUND_MS = 1600  # How long a setting chosen from search stays lit.
REVEAL_MARGIN = 60  # Room above and below a setting scrolled into view.
NAV_INDENT = 18  # A plugin's page below Plugins in the page list.
PAGE_MARGINS = (32, 26, 32, 24)  # Left, top, right, bottom around a page's cards.
PAGE_SPACING = 10


def split_lines(text: str) -> tuple[str, ...]:
    return tuple(line.strip() for line in text.splitlines() if line.strip())


def split_commas(text: str) -> tuple[str, ...]:
    return tuple(part.strip() for part in text.split(",") if part.strip())


def settings_button(text: str, slot: Callable[[], None]) -> QPushButton:
    button = QPushButton(text)
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    button.clicked.connect(slot)
    return button


class _PageScroll(QScrollArea):
    """A settings page's scroll area that leaves the wheel to a scrolling list below it.

    Qt hands the wheel to the page once a list reached its end, so one turn of the
    wheel would scroll the list and then the page. Over a list or text box that
    scrolls itself, the page therefore stays put.
    """

    def wheelEvent(self, event: QWheelEvent) -> None:  # noqa: N802 - Qt override.
        under = self.viewport().childAt(event.position().toPoint())
        if _inside_scrolling_box(under, self.viewport()):
            event.accept()
        else:
            super().wheelEvent(event)


def _inside_scrolling_box(widget: QWidget | None, page: QWidget) -> bool:
    """Whether `widget` lies in a list or text box of `page` that has more to scroll."""
    while widget is not None and widget is not page:
        if isinstance(widget, QAbstractScrollArea) and widget.verticalScrollBar().maximum() > 0:
            return True
        widget = widget.parentWidget()
    return False


def settings_page(title: str, subtitle: str, sections: list[QWidget]) -> QScrollArea:
    """A scrolling settings page: its header, then its cards and notes."""
    content = QWidget()
    content.setObjectName("page")
    layout = QVBoxLayout(content)
    layout.setContentsMargins(*PAGE_MARGINS)
    layout.setSpacing(PAGE_SPACING)
    layout.addWidget(PageHeader(title, subtitle))
    for section in sections:
        layout.addWidget(section)
    layout.addStretch(1)
    scroll = _PageScroll()
    scroll.setObjectName("pageScroll")
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(QFrame.Shape.NoFrame)
    scroll.setWidget(content)
    return scroll


# (What it does, keys); each key is drawn as a key cap, alternatives separated by "or".
SHORTCUTS = (
    (
        "Search bar",
        (
            ("Open the search bar", ("Ctrl", "Ctrl"), ("Ctrl", "Alt", "Space")),
            ("Open the selected result", ("Enter",)),
            ("Open result 1 to 9", ("Ctrl", "1…9")),
            ("Show it in its folder", ("Ctrl", "Enter")),
            ("Search inside the selected folder", ("Tab",)),
            ("Search in the parent folder", ("Shift", "Tab")),
            ("Search everywhere again, from the empty field", ("Backspace",)),
            ("Run the app as administrator", ("Ctrl", "Shift", "Enter")),
            (
                "Run an assigned file or folder command",
                ("Ctrl", "Shift", "Enter"),
                ("Ctrl", "Alt", "Enter"),
            ),
            (
                "Run the command assigned to Alt",
                ("Alt", "Enter"),
                ("Ctrl", "Alt", "1…9"),
            ),
            ("Copy or cut the file for Explorer", ("Ctrl", "C"), ("Ctrl", "X")),
            ("Copy its path", ("Ctrl", "Shift", "C")),
            ("Add or remove a favorite", ("Ctrl", "D")),
            ("Preview the selected file, if turned on", ("Alt", "P"), ("F3",)),
            ("Only files, folders or apps", ("Alt", "1…3")),
            ("All kinds again", ("Alt", "0")),
            ("More actions for the result", ("Shift", "F10")),
            ("Windows' own menu for the result", ("Shift", "Right-click")),
            ("Select the search text", ("Ctrl", "L")),
            ("Keep the bar open", ("Ctrl", "P")),
            ("Settings", ("Ctrl", ",")),
            ("Close the bar", ("Esc",)),
        ),
    ),
    (
        "Explorer and dialogs",
        (
            ("Search the open Explorer folder", ("Type",)),
            ("Jump a dialog to the Explorer folder", ("Ctrl", "G")),
            ("Give typed text back to the dialog", ("Esc",)),
        ),
    ),
)


def shortcuts_page() -> list[QWidget]:
    sections: list[QWidget] = []
    for title, rows in SHORTCUTS:
        card = Card()
        for action, *combinations in rows:
            card.add_row(action, "", key_caps(*combinations))
        sections += [section_title(title), card]
    return sections


def with_unit(field: QWidget, unit: str) -> QWidget:
    """A row control: the field with its unit beside it."""
    control = QWidget()
    layout = QHBoxLayout(control)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(8)
    layout.addWidget(field)
    label = QLabel(unit)
    label.setObjectName("unit")
    layout.addWidget(label)
    return control


def note_label(text: str) -> QLabel:
    label = QLabel(text)
    label.setWordWrap(True)
    label.setObjectName("muted")
    return label


class PageSpec(NamedTuple):
    icon: str | QIcon  # A line icon's name, tinted by the theme, or the icon itself.
    title: str
    subtitle: str
    build: Callable[[], list[QWidget]]
    # Copies the page's fields into the settings; None for pages without fields.
    read: Callable[[Settings], Settings] | None = None
    # The plugin of a page listed below Plugins, shown while that is chosen.
    plugin_id: str = ""


class PageList(QListWidget):
    """The page list; it tells when a click ends, after it selected its row."""

    released = Signal()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # noqa: N802 - Qt override.
        super().mouseReleaseEvent(event)
        self.released.emit()


class NavDelegate(QStyledItemDelegate):
    """Indents the plugins' pages below Plugins and fades those turned off."""

    def __init__(self, specs: list[PageSpec], plugin_on: Callable[[str], bool], parent: QWidget):
        super().__init__(parent)
        self.specs = specs
        self.plugin_on = plugin_on

    def paint(self, painter, option: QStyleOptionViewItem, index) -> None:
        if plugin_id := self.specs[index.row()].plugin_id:
            option = QStyleOptionViewItem(option)
            option.rect.adjust(NAV_INDENT, 0, 0, 0)
            if not self.plugin_on(plugin_id):
                # Drawn like a disabled entry, yet still chosen with a click.
                option.state &= ~QStyle.StateFlag.State_Enabled
        super().paint(painter, option, index)


class SaveStatus(QWidget):
    """The footer's word on saving: a spinner while edits wait, then a fading confirmation.

    A problem stays until it is cleared.
    """

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        self.spinner = Spinner()
        self.spinner.hide()
        self.label = QLabel()
        self.label.setObjectName("savedMessage")
        self.label.setWordWrap(True)
        layout.addWidget(self.spinner, 0, Qt.AlignmentFlag.AlignVCenter)
        layout.addWidget(self.label, 1)
        self.opacity = QGraphicsOpacityEffect(self)
        self.setGraphicsEffect(self.opacity)
        self.fade = QPropertyAnimation(self.opacity, b"opacity", self)
        self.fade.setDuration(SAVED_FADE_MS)
        self.fade.setStartValue(1.0)
        self.fade.setEndValue(0.0)
        self.fade.finished.connect(self.clear)
        self.fade_timer = QTimer(self)
        self.fade_timer.setSingleShot(True)
        self.fade_timer.setInterval(SAVED_MESSAGE_MS)
        self.fade_timer.timeout.connect(self.fade.start)

    def text(self) -> str:
        return self.label.text()

    def saving(self) -> None:
        self._show("Saving…", "saving", spinning=True)

    def saved(self) -> None:
        self._show("Settings saved.", "saved")
        self.fade_timer.start()

    def problem(self, text: str) -> None:
        self._show(text, "problem")

    def clear(self) -> None:
        self._show("", "")

    def _show(self, text: str, state: str, *, spinning: bool = False) -> None:
        self.fade_timer.stop()
        self.fade.stop()
        self.opacity.setOpacity(1.0)
        self.spinner.setVisible(spinning)
        self.label.setText(text)
        self.label.setProperty("state", state)
        self.label.style().unpolish(self.label)
        self.label.style().polish(self.label)


def reveal_setting(scroll: QScrollArea, row: QWidget) -> None:
    """Scroll `row` into view and light it up until `FOUND_MS` passed."""
    scroll.ensureWidgetVisible(row, 0, REVEAL_MARGIN)
    row.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
    _set_found(row, True)
    QTimer.singleShot(FOUND_MS, row, lambda: _set_found(row, False))


def _set_found(row: QWidget, found: bool) -> None:
    row.setProperty("found", found)
    row.style().unpolish(row)
    row.style().polish(row)


def engine_chip() -> QLabel:
    """Which engine searches: Rust, or Python with the reason in the tooltip."""
    try:
        python_requested = requested_engine() == "python"
    except ValueError:
        python_requested = False  # The search itself reports the invalid setting.
    availability = native_availability()
    rust = availability.module is not None and not python_requested
    chip = QLabel("Rust" if rust else "Python")
    chip.setObjectName("rustChip" if rust else "engineChip")
    chip.setToolTip(
        "Searches with the fast Rust engine."
        if rust
        else "Searches with the slower Python engine. "
        + (availability.reason or f"{ENGINE_VARIABLE}=python is set.")
    )
    chip.setAccessibleName(f"Search engine: {chip.text()}")
    return chip
