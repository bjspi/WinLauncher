"""Page layout, field notes and save status shared by the settings editors."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager

from PySide6.QtCore import QPropertyAnimation, Qt, QTimer
from PySide6.QtGui import QWheelEvent
from PySide6.QtWidgets import (
    QAbstractScrollArea,
    QFrame,
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from winlauncher.ui.widgets import PageHeader, Spinner

SAVED_MESSAGE_MS = 2500  # How long the footer confirms a save before it fades.
SAVED_FADE_MS = 500  # How long the confirmation takes to fade out.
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


class FieldNote(QLabel):
    """Why the edit in the field above is not saved yet; it takes no room without a reason."""

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("fieldNote")
        self.setWordWrap(True)
        self.hide()

    def explain(self, reason: str) -> None:
        self.setText(reason)
        self.setVisible(bool(reason))

    @contextmanager
    def covers(self) -> Iterator[None]:
        """An error raised while reading the field is explained here."""
        try:
            yield
        except ValueError as exc:
            raise InvalidField(str(exc), self) from None


class InvalidField(ValueError):
    """An edit that is not valid yet, and the note below its field."""

    def __init__(self, reason: str, note: FieldNote):
        super().__init__(reason)
        self.note = note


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
