"""Folder drop targets, search depth selection and catalog counts."""

from __future__ import annotations

from pathlib import Path
from typing import NamedTuple

from PySide6.QtCore import QMimeData, Qt, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from winlauncher.catalog.model import CatalogSource, FolderDepth, path_key
from winlauncher.catalog.store import CatalogStore
from winlauncher.ui.widgets import FlowLayout, pick_path

PATH_LIST_HEIGHT = 132
DEPTH_CHOICES = 10  # Levels offered for a search folder; the file allows more.
DEPTH_ROLE = Qt.ItemDataRole.UserRole + 1  # A search folder row's depth, None for all.


class RemovedRow(NamedTuple):
    row: int
    item: QListWidgetItem  # It keeps the folder's path and depth.


def dropped_folders(mime: QMimeData) -> list[Path]:
    """Local folders in a drag; dropped files and remote URLs are ignored."""
    folders = []
    for url in mime.urls():
        if url.isLocalFile():
            path = Path(url.toLocalFile())
            if path.is_dir():
                folders.append(path)
    return folders


class FolderDropList(QListWidget):
    """A list that accepts folders dragged from Explorer, several at a time."""

    folders_dropped = Signal(list)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAcceptDrops(True)
        self.setDragDropMode(QListWidget.DragDropMode.DropOnly)
        self.setSelectionMode(QListWidget.SelectionMode.ExtendedSelection)

    def dragEnterEvent(self, event) -> None:
        if dropped_folders(event.mimeData()):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragMoveEvent(self, event) -> None:
        self.dragEnterEvent(event)

    def dropEvent(self, event) -> None:
        folders = dropped_folders(event.mimeData())
        if not folders:
            event.ignore()
            return
        event.acceptProposedAction()
        self.folders_dropped.emit(folders)


class PathList(QWidget):
    """An editable list of folders, without duplicate Windows path identities.

    Folders can be added with the button or dragged in from Explorer. Each row keeps
    its path apart from its text, which subclasses may extend. Edits are saved at once,
    so a removal can be undone until folders are added or the list is closed.
    """

    def __init__(self, paths: tuple[str, ...], accessible_name: str, parent=None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.list = FolderDropList()
        self.list.setObjectName("itemList")
        self.list.setFixedHeight(PATH_LIST_HEIGHT)
        self.list.setAccessibleName(accessible_name)
        self.list.setToolTip("Drag folders here from Explorer, or use Add folder…")
        # A long path is shortened in its middle, keeping its drive and the row's details.
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        self.list.folders_dropped.connect(self.add_folders)
        layout.addWidget(self.list)
        self.buttons = FlowLayout()  # Wraps in a narrow window instead of cutting labels.
        add = QPushButton("Add folder…")
        self.remove = QPushButton("Remove selected")
        self.undo = QPushButton("Undo remove")
        add.clicked.connect(self.add_folder)
        self.remove.clicked.connect(self.remove_selected)
        self.undo.clicked.connect(self.undo_remove)
        for button in (add, self.remove, self.undo):
            self.buttons.addWidget(button)
        self._removals: list[list[RemovedRow]] = []  # The latest last.
        self.list.itemSelectionChanged.connect(self._update_buttons)
        self._update_buttons()
        layout.addLayout(self.buttons)
        for path in paths:
            self._add_row(path)

    def _add_row(self, path: str) -> QListWidgetItem:
        item = QListWidgetItem(path)
        item.setData(Qt.ItemDataRole.UserRole, path)
        item.setToolTip(path)
        self.list.addItem(item)
        return item

    def add_folder(self) -> None:
        if folder := pick_path(self, "Choose folder"):
            self.add_folders([folder])

    def add_folders(self, folders: list[Path]) -> None:
        known = {path_key(path) for path in self.paths()}
        for folder in folders:
            if path_key(folder) not in known:
                known.add(path_key(folder))
                self._add_row(str(folder))
                self._removals.clear()  # Undoing could now list a folder twice.
        self._update_buttons()

    def remove_selected(self) -> None:
        rows = sorted(self.list.row(item) for item in self.list.selectedItems())
        if not rows:
            return
        removed = [RemovedRow(row, self.list.takeItem(row)) for row in reversed(rows)]
        self._removals.append(removed[::-1])
        self._update_buttons()

    def undo_remove(self) -> None:
        """Put the folders removed last back in their places, selected."""
        self.list.clearSelection()
        for row, item in self._removals.pop():
            self.list.insertItem(row, item)
            item.setSelected(True)
        self._update_buttons()

    def _update_buttons(self) -> None:
        self.remove.setEnabled(bool(self.list.selectedItems()))
        self.undo.setVisible(bool(self._removals))

    def paths(self) -> tuple[str, ...]:
        return tuple(item.data(Qt.ItemDataRole.UserRole) for item in self._items())

    def _items(self) -> list[QListWidgetItem]:
        return [self.list.item(row) for row in range(self.list.count())]


class SearchFolderList(PathList):
    """Search folders, each with how many levels below it are listed.

    The depth of the selected folders is chosen beside the buttons; a row shows
    its own, such as D:\\Projects · 3 levels.
    """

    def __init__(
        self,
        paths: tuple[str, ...],
        depths: tuple[FolderDepth, ...],
        catalog: CatalogStore | None = None,
        parent=None,
    ):
        self._depths = {path_key(rule.path): rule.levels for rule in depths}
        self.catalog = catalog  # Counts each folder's entries; None shows no counts.
        super().__init__(paths, "Search folders", parent)
        self.depth = QComboBox()
        self.depth.setAccessibleName("Depth of the selected search folders")
        self.depth.setToolTip(
            "How many levels below the folder are searched, such as 3 for D:\\Projects: "
            "its groups, their projects and what lies directly in them."
        )
        self.depth.addItem("All levels", None)
        for levels in range(1, DEPTH_CHOICES + 1):
            self.depth.addItem(_levels_text(levels), levels)
        label = QLabel("Depth")
        label.setObjectName("unit")
        depth = QWidget()  # The label stays with its list when the buttons wrap.
        depth_layout = QHBoxLayout(depth)
        depth_layout.setContentsMargins(0, 0, 0, 0)
        depth_layout.addWidget(label)
        depth_layout.addWidget(self.depth)
        self.buttons.addWidget(depth)
        self.depth.activated.connect(self._depth_chosen)
        self.list.itemSelectionChanged.connect(self._show_selected_depth)
        self.effect = QLabel()  # What the selected folder's depth leaves out.
        self.effect.setObjectName("unit")
        self.effect.setWordWrap(True)
        self.layout().addWidget(self.effect)
        self._show_selected_depth()

    def depths(self) -> tuple[FolderDepth, ...]:
        """The limited folders among the listed ones."""
        limited = []
        for item in self._items():
            levels = item.data(DEPTH_ROLE)
            if levels is not None:
                limited.append(FolderDepth(item.data(Qt.ItemDataRole.UserRole), levels))
        return tuple(limited)

    def _add_row(self, path: str) -> QListWidgetItem:
        item = super()._add_row(path)
        self._set_depth(item, self._depths.get(path_key(path)))
        return item

    def set_depth(self, path: str, levels: int | None) -> None:
        """Give the listed folder `path` a depth, such as a suggestion of the analysis."""
        for item in self._items():
            if path_key(item.data(Qt.ItemDataRole.UserRole)) == path_key(path):
                self._set_depth(item, levels)
        self._show_selected_depth()

    def _set_depth(self, item: QListWidgetItem, levels: int | None) -> None:
        path = item.data(Qt.ItemDataRole.UserRole)
        item.setData(DEPTH_ROLE, levels)
        parts = [path]
        if levels is not None:
            parts.append(_levels_text(levels))
        if (count := self._listed(path)) is not None:
            parts.append(f"{count:,} entries")
        item.setText("   ·   ".join(parts))

    def _listed(self, path: str) -> int | None:
        """Entries the catalog lists for the folder now; None without the catalog."""
        if self.catalog is None:
            return None
        return self.catalog.count_listed(CatalogSource(Path(path)).id)

    def _depth_chosen(self, index: int) -> None:
        levels = self.depth.itemData(index)
        for item in self.list.selectedItems():
            self._set_depth(item, levels)
        self._show_effect()

    def _show_selected_depth(self) -> None:
        selected = self.list.selectedItems()
        self.depth.setEnabled(bool(selected))
        if selected:
            levels = selected[0].data(DEPTH_ROLE)
            if self.depth.findData(levels) < 0:  # Set in the settings file beyond the choices.
                self.depth.addItem(_levels_text(levels), levels)
            self.depth.setCurrentIndex(self.depth.findData(levels))
        self._show_effect()

    def _show_effect(self) -> None:
        """For the selected folder with a depth: what of its entries listed now goes."""
        selected = self.list.selectedItems()
        levels = selected[0].data(DEPTH_ROLE) if selected else None
        if self.catalog is None or levels is None:
            self.effect.hide()
            return
        path = selected[0].data(Qt.ItemDataRole.UserRole)
        source = CatalogSource(Path(path)).id
        deeper = self.catalog.count_deeper(source, Path(path), levels)
        listed = self.catalog.count_listed(source)
        self.effect.setText(
            f"At {_levels_text(levels)}, {deeper:,} of the {listed:,} entries listed now "
            "go at the next scan."
            if deeper
            else f"At {_levels_text(levels)}, all {listed:,} entries listed now stay."
        )
        self.effect.show()


def _levels_text(levels: int) -> str:
    return "1 level" if levels == 1 else f"{levels} levels"
