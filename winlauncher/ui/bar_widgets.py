"""Result filters, one-line shortcut hints and the selectable answer row."""

from __future__ import annotations

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtGui import QAction, QActionGroup, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QMenu,
    QSizePolicy,
    QToolButton,
    QWidget,
)

from winlauncher.calculator import Calculation, calculate
from winlauncher.catalog.model import ItemKind
from winlauncher.ui.line_icons import line_icon
from winlauncher.ui.theme import colors

KIND_ICONS = {ItemKind.FILE: "file", ItemKind.FOLDER: "folder", ItemKind.APP: "apps"}


class ElidedLabel(QLabel):
    """One right-aligned line that shortens its text with … instead of widening the window.

    It reports no width of its own, so it takes only the space the layout has left. It
    keeps that space while hidden: otherwise the buttons beside it would spread over it.
    """

    def __init__(self):
        super().__init__()
        self._full_text = ""
        policy = QSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        policy.setRetainSizeWhenHidden(True)
        self.setSizePolicy(policy)
        self.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

    def text(self) -> str:
        return self._full_text

    def setText(self, text: str) -> None:  # noqa: N802 - Qt override.
        self._full_text = text
        self.setToolTip(text)
        self._elide()

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt override.
        super().resizeEvent(event)
        self._elide()

    def _elide(self) -> None:
        metrics = self.fontMetrics()
        super().setText(
            metrics.elidedText(self._full_text, Qt.TextElideMode.ElideRight, self.width())
        )


class CalculationRow(QFrame):
    """The calculator's result above the search results; a click copies it."""

    clicked = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.calculation: Calculation | None = None
        # A plugin's answer and the text it answers; it arrives after that text.
        self.plugin_answer: tuple[str, Calculation] | None = None
        # The calculation, not a result, receives Enter while it is selected.
        self.selected = False
        self.setObjectName("calculation")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        row = QHBoxLayout(self)
        row.setContentsMargins(22, 8, 16, 8)
        row.setSpacing(12)
        self.result = QLabel()
        self.result.setObjectName("calculationResult")
        self.result.setTextInteractionFlags(Qt.TextInteractionFlag.NoTextInteraction)
        self.detail = QLabel()  # What was converted, a rate's date, a place.
        self.detail.setObjectName("calculationHint")
        self.hint = QLabel()
        self.hint.setObjectName("calculationHint")
        row.addWidget(self.result)
        row.addWidget(self.detail, 1)
        row.addWidget(self.hint)
        self.setAccessibleName("Calculation result")
        self.hide()

    def refresh(self, text: str, explorer: bool) -> None:
        """Prefer arithmetic and ignore delayed plugin answers for older queries."""
        previous = self.calculation
        self.calculation = None if explorer else self._answer(text)
        if self.calculation is None:
            self.selected = False
            self.hide()
        else:
            self.select(previous is None or self.selected)

    def _answer(self, text: str) -> Calculation | None:
        if (calculation := calculate(text)) is not None:
            return calculation
        if self.plugin_answer is not None and self.plugin_answer[0] == text:
            return self.plugin_answer[1]
        return None

    def select(self, selected: bool) -> None:
        self.selected = selected and self.calculation is not None
        if self.calculation is not None:
            self.show_result(self.calculation, self.selected)

    def show_result(self, calculation: Calculation, selected: bool) -> None:
        metrics = self.result.fontMetrics()
        text = f"= {calculation.result}"
        self.result.setText(metrics.elidedText(text, Qt.TextElideMode.ElideRight, 480))
        self.result.setToolTip(f"{calculation.expression} = {calculation.result}")
        detail_metrics = self.detail.fontMetrics()
        self.detail.setText(
            detail_metrics.elidedText(calculation.detail, Qt.TextElideMode.ElideRight, 420)
        )
        self.detail.setToolTip(calculation.detail)
        self.hint.setText("Enter copies" if selected else "")
        self.setAccessibleDescription(text)
        self.setProperty("selected", selected)
        self.style().unpolish(self)
        self.style().polish(self)
        self.show()

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()
        event.accept()


FILTERS = (
    ("All", None),
    ("Apps", ItemKind.APP),
    ("Files", ItemKind.FILE),
    ("Folders", ItemKind.FOLDER),
)


class KindFilters(QObject):
    """Keep the menu, footer buttons and shortcuts on the same effective file type."""

    chosen = Signal(object)

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.actions: dict[ItemKind | None, QAction] = {}
        self.buttons: dict[ItemKind, QToolButton] = {}

    def add_menu_actions(self, menu: QMenu) -> None:
        group = QActionGroup(self)
        for label, kind in FILTERS:
            action = menu.addAction(label)
            action.setCheckable(True)
            action.setChecked(kind is None)
            action.triggered.connect(lambda _checked=False, kind=kind: self.chosen.emit(kind))
            group.addAction(action)
            self.actions[kind] = action

    def add_buttons(self, row: QHBoxLayout, window: QWidget) -> None:
        for number, (kind, label) in enumerate(
            ((ItemKind.FILE, "Files"), (ItemKind.FOLDER, "Folders"), (ItemKind.APP, "Apps")), 1
        ):
            button = QToolButton()
            button.setObjectName("kindFilter")
            button.setCheckable(True)
            button.setAccessibleName(f"{label} only")
            button.setToolTip(f"{label} only (Alt+{number}); click again for All")
            button.clicked.connect(
                lambda checked, kind=kind: self.chosen.emit(kind if checked else None)
            )
            row.addWidget(button)
            self.buttons[kind] = button
            QShortcut(QKeySequence(f"Alt+{number}"), window).activated.connect(button.click)
        QShortcut(QKeySequence("Alt+0"), window).activated.connect(lambda: self.chosen.emit(None))
        self.use_theme_icons()

    def use_theme_icons(self) -> None:
        for kind, button in self.buttons.items():
            button.setIcon(line_icon(KIND_ICONS[kind], colors().muted))

    def reflect(self, kind: ItemKind | None) -> None:
        self.actions[kind].setChecked(True)
        for button_kind, button in self.buttons.items():
            button.setChecked(button_kind == kind)
