"""A list of entries beside the form of the selected one: the Websites and Commands pages."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Protocol

from PySide6.QtCore import QSize, Qt
from PySide6.QtWidgets import (
    QFormLayout,
    QHBoxLayout,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from winlauncher.ui.settings_widgets import FieldNote, note_label
from winlauncher.ui.undo_remove import UndoRemove
from winlauncher.ui.widgets import FlowLayout

LIST_WIDTH = 200
ROW_SIZE = QSize(LIST_WIDTH, 42)  # Two text lines.
LIST_ICON_SIZE = QSize(24, 24)
FORM_SPACING = 20


class Draft(Protocol):
    """An entry as typed, valid or not; the empty one stands for an entry just added."""

    def label(self) -> str:
        """Its two lines in the list."""

    def entry(self) -> object:
        """The entry itself; raise ValueError when it is not valid yet."""


class EntryEditor(QWidget):
    """Entries that are added, edited, removed and brought back; settings pages build on it.

    A subclass adds its form's fields, calls `_finish` and then `_add_draft` for each
    entry. It fills the fields in `_show_draft` and reads them in `_typed_draft`.
    """

    def __init__(self, kind: str, accessible_name: str, empty: Draft, parent: QWidget | None):
        """`kind` names one entry, such as website."""
        super().__init__(parent)
        self.kind = kind
        self.empty = empty
        self.list = QListWidget()
        self.list.setObjectName("itemList")
        self.list.setAccessibleName(accessible_name)
        self.list.setIconSize(LIST_ICON_SIZE)
        self.list.setMinimumWidth(LIST_WIDTH)
        self.list.setSpacing(1)
        # Long lines are cut off; the form shows them in full.
        self.list.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.form = QWidget()
        self.form_layout = QFormLayout(self.form)
        self.form_layout.setContentsMargins(0, 0, 0, 0)
        self.form_layout.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapAllRows)
        self.fields: list[QWidget] = []
        self.note = FieldNote()
        self.remove = QPushButton("Remove selected")
        self.remove.clicked.connect(self.remove_selected)
        self.undo = UndoRemove(self.list)
        # Usable only while an entry is selected.
        self.entry_controls: list[QWidget] = [self.form, self.remove]

    def _text_field(self, accessible_name: str, placeholder: str) -> QLineEdit:
        field = QLineEdit()
        field.setAccessibleName(accessible_name)
        field.setPlaceholderText(placeholder)
        field.textChanged.connect(self._edited)
        self.fields.append(field)
        return field

    def _finish(self, hint: str, *more_buttons: QPushButton) -> None:
        """Lay everything out: `hint` below the fields, `more_buttons` beside Add."""
        self.form_layout.addRow(self.note)
        help_text = note_label(hint)
        help_text.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.form_layout.addRow(help_text)
        add = QPushButton(f"Add {self.kind}")
        add.clicked.connect(self.add_entry)
        buttons = FlowLayout()  # Wraps in a narrow window instead of cutting labels.
        for button in (add, *more_buttons, self.remove, self.undo):
            buttons.addWidget(button)
        content = QHBoxLayout()
        content.setSpacing(FORM_SPACING)
        content.addWidget(self.list, 1)
        content.addWidget(self.form, 2)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)  # The settings page provides title and frame.
        layout.addLayout(content, 1)
        layout.addLayout(buttons)
        self.list.currentRowChanged.connect(self._show_selected)

    def _show_draft(self, draft: Draft) -> None:
        """Fill the fields; their signals are blocked meanwhile."""
        raise NotImplementedError

    def _typed_draft(self) -> Draft:
        """The draft as the fields show it."""
        raise NotImplementedError

    # Entries ------------------------------------------------------------------------

    def _show_entries(self, drafts: Iterable[Draft]) -> None:
        for draft in drafts:
            self._add_draft(draft)
        self.list.setCurrentRow(0 if self.list.count() else -1)
        self._show_selected()

    def _add_draft(self, draft: Draft, row: int | None = None) -> None:
        item = QListWidgetItem()
        item.setSizeHint(ROW_SIZE)
        self._store(item, draft)
        self.list.insertItem(self.list.count() if row is None else row, item)

    def _store(self, item: QListWidgetItem, draft: Draft) -> None:
        item.setData(Qt.ItemDataRole.UserRole, draft)
        item.setText(draft.label())

    def _items(self) -> list[QListWidgetItem]:
        return [self.list.item(row) for row in range(self.list.count())]

    def add_entry(self) -> None:
        self._add_draft(self.empty)
        self.list.setCurrentRow(self.list.count() - 1)
        self.fields[0].setFocus()

    def remove_selected(self) -> None:
        row = self.list.currentRow()
        if row >= 0:
            self.undo.take([row])
        self._show_selected()

    def _show_selected(self, *_args) -> None:
        item = self.list.currentItem()
        for control in self.entry_controls:
            control.setEnabled(item is not None)
        for field in self.fields:
            field.blockSignals(True)  # Shown, not typed.
        self._show_draft(draft_of(item) if item else self.empty)
        for field in self.fields:
            field.blockSignals(False)

    def _edited(self, *_args) -> None:
        if item := self.list.currentItem():
            self._store(item, self._typed_draft())

    def entries(self) -> tuple:
        """The validated entries; raise ValueError naming an invalid one.

        One just added, with nothing typed yet, does not count. The selection
        stays: this runs on every edit, also while another entry is typed.
        """
        entries = []
        for number, item in enumerate(self._items(), start=1):
            draft = draft_of(item)
            if draft == self.empty:
                continue
            try:
                entries.append(draft.entry())
            except ValueError as exc:
                raise ValueError(f"{self.kind.capitalize()} {number}: {exc}") from None
        return tuple(entries)


def draft_of(item: QListWidgetItem) -> Draft:
    return item.data(Qt.ItemDataRole.UserRole)
