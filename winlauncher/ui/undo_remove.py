"""The Undo remove button shared by the lists in Settings."""

from __future__ import annotations

from collections.abc import Iterable
from typing import NamedTuple

from PySide6.QtWidgets import QListWidget, QListWidgetItem, QPushButton


class RemovedRow(NamedTuple):
    row: int
    item: QListWidgetItem  # It keeps what the entry held, such as a folder's depth.


class UndoRemove(QPushButton):
    """Takes entries out of a list and brings them back in place, the last removal first.

    Settings saves edits at once and asks nothing before it removes an entry. This
    button shows beside Remove selected while there is something to bring back.
    """

    def __init__(self, entries: QListWidget):
        super().__init__("Undo remove")
        self.entries = entries
        self._removals: list[list[RemovedRow]] = []  # The latest last.
        self.clicked.connect(self.bring_back)
        self.hide()

    def take(self, rows: Iterable[int]) -> None:
        """Remove `rows` from the list together; one click brings them back together."""
        # From the bottom, so the rows still to be taken keep their numbers.
        removed = [
            RemovedRow(row, self.entries.takeItem(row)) for row in sorted(rows, reverse=True)
        ]
        self._removals.append(removed[::-1])
        self.show()

    def bring_back(self) -> None:
        """Put the entries removed last back in their places, selected."""
        removed = self._removals.pop()
        for row, item in removed:
            self.entries.insertItem(row, item)
        self.entries.setCurrentItem(removed[0].item)
        self.entries.clearSelection()
        for _row, item in removed:
            item.setSelected(True)
        self.setVisible(bool(self._removals))

    def forget(self) -> None:
        """Bring nothing back any more, such as when that could list an entry twice."""
        self._removals.clear()
        self.hide()
