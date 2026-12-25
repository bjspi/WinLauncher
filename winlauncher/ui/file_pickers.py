"""Windows' file and folder pickers, modal only to the window that asks."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtWidgets import QFileDialog, QWidget

from winlauncher.ui.dialogs import run_modal


def pick_path(parent: QWidget, title: str, filters: str | None = None) -> Path | None:
    """A file matching `filters`, or a folder without them; None if cancelled.

    The picker is modal only to `parent`'s window. QFileDialog's static functions
    make it modal to the whole application, which blocks the search bar, so Quick
    Switch could not search for the file while the picker is open.
    """
    dialog = QFileDialog(parent, title)
    if filters is None:
        dialog.setFileMode(QFileDialog.FileMode.Directory)
        dialog.setOption(QFileDialog.Option.ShowDirsOnly)
    else:
        dialog.setFileMode(QFileDialog.FileMode.ExistingFile)
        dialog.setNameFilters(filters.split(";;"))
    chosen = dialog.selectedFiles() if run_modal(dialog) else []
    dialog.deleteLater()
    return Path(chosen[0]) if chosen else None


def pick_save_path(parent: QWidget, title: str, name: str, filters: str) -> Path | None:
    """Where to save a new file, suggesting `name`; None if cancelled. Modal like `pick_path`."""
    dialog = QFileDialog(parent, title)
    dialog.setAcceptMode(QFileDialog.AcceptMode.AcceptSave)
    dialog.setNameFilters(filters.split(";;"))
    dialog.selectFile(name)
    chosen = dialog.selectedFiles() if run_modal(dialog) else []
    dialog.deleteLater()
    return Path(chosen[0]) if chosen else None
