"""Actions use case: launch items and maintain personal ranking signals.

Actions run on a worker. Each first makes sure the item's drive answers, so a
dead server fails the action within moments instead of holding the worker and
every action queued behind it.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

from winlauncher.catalog import storage
from winlauncher.catalog.store import CatalogStore
from winlauncher.commands import MenuCommand
from winlauncher.platform import shell

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class ExplorerTarget:
    """The Explorer tab a folder result opens in, instead of a new window."""

    window: int
    tab: int
    folder: Path

    def entry_for(self, path: Path) -> Path | None:
        """The entry of `folder` that is or contains `path`; None outside `folder`."""
        try:
            relative = path.relative_to(self.folder)
        except ValueError:
            return None
        return self.folder / relative.parts[0] if relative.parts else None


class ItemActions:
    def __init__(self, store: CatalogStore):
        self.store = store

    def open(self, path: Path, query_key: str, *, explorer: ExplorerTarget | None = None) -> None:
        storage.require_drive(path)
        if explorer is not None and path.is_dir():
            from winlauncher.platform.explorer import navigate_to

            navigate_to(path, explorer.window, explorer.tab, explorer.folder)
            logger.info(
                "Explorer tab navigated: folder=%s explorer_folder=%s", path, explorer.folder
            )
        else:
            if not shell.open_path(path):
                return  # The user declined Windows' consent prompt.
            logger.info("Opened: path=%s", path)
        # Only successful shell invocations count as usage.
        self.store.record_launch(path, query_key)

    def choose_in_dialog(self, path: Path, query_key: str, dialog: int) -> None:
        """Quick Switch: a folder opens in the file dialog; a file becomes its file name.

        The dialog is never confirmed for a file, so a Save dialog cannot overwrite it.
        """
        from winlauncher.platform.file_dialog import FileDialog, choose_file, open_folder

        storage.require_drive(path)
        target = FileDialog(dialog)
        if path.is_dir():
            open_folder(target, path)
        else:
            choose_file(target, path)
        self.store.record_launch(path, query_key)

    def show_in_dialog(self, folder: Path, dialog: int) -> None:
        """Ctrl+G: show `folder` in the file dialog, keeping the typed file name."""
        from winlauncher.platform.file_dialog import FileDialog, open_folder

        storage.require_drive(folder)
        if folder.is_dir():  # Explorer's folder may have been removed since it was read.
            open_folder(FileDialog(dialog), folder)

    def hand_back_to_dialog(self, text: str, dialog: int) -> None:
        """Quick Switch: the user left the bar; what they typed goes into the file-name box."""
        from winlauncher.platform.file_dialog import FileDialog

        FileDialog(dialog).hand_back(text)

    def reveal(self, path: Path) -> None:
        shell.show_in_folder(path)

    def run_as_administrator(self, path: Path) -> None:
        """Start an app elevated; it counts as a launch unless the prompt was declined."""
        storage.require_drive(path)
        if shell.run_as_administrator(path):
            self.store.record_launch(path, "")

    def open_with(self, path: Path) -> None:
        """Windows' Open with dialog; the launch it makes is not WinLauncher's to count."""
        shell.open_with(path)

    def select_in_explorer(self, path: Path, explorer: ExplorerTarget) -> None:
        """Select `path`, or the subfolder that contains it, in the Explorer tab."""
        entry = explorer.entry_for(path)
        if entry is None:
            logger.info("Explorer selection: %s is outside %s", path, explorer.folder)
            return
        from winlauncher.platform.explorer import select_item

        select_item(entry, explorer.window, explorer.tab, explorer.folder)
        logger.info("Explorer selected: entry=%s result=%s", entry, path)

    def run_command(self, command: MenuCommand, path: Path) -> None:
        """Run a context-menu command in `path`, or in its folder for a file."""
        storage.require_drive(path)
        folder = path if path.is_dir() else path.parent
        shell.run_command(command.command_line(path, folder), folder)

    def run_folder_command(self, command: MenuCommand, folder: Path) -> None:
        """Run an Explorer tool in its captured folder, even if it disappeared.

        Unlike a file result, this target must never fall back to its parent.
        The shell validates the working directory and reports failures normally.
        """
        shell.run_command(command.command_line(folder, folder), folder)

    def favorite(self, path: Path, enabled: bool) -> None:
        self.store.set_favorite(path, enabled)
