"""Validate and persist edits, including delayed saves and settings file transfers."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import (
    QAbstractButton,
    QAbstractItemView,
    QComboBox,
    QLineEdit,
    QPlainTextEdit,
    QWidget,
)
from shiboken6 import isValid

from winlauncher.settings import Settings, SettingsFile, read_exported_settings
from winlauncher.ui.messages import ERROR, INFO, WARNING, ask, message
from winlauncher.ui.settings_widgets import SaveStatus
from winlauncher.ui.widgets import pick_path, pick_save_path

CHANGE_SAVE_MS = 300  # A switch, choice or list edit is saved this soon.
TYPING_SAVE_MS = 1000  # Typed text is saved once typing paused this long.
EXPORT_FILE_NAME = "WinLauncher settings.json"
SETTINGS_FILE_FILTER = "WinLauncher settings (*.json)"


class SettingsEdits:
    """Track the last saved state and flush pending changes when the dialog closes."""

    def __init__(
        self,
        parent: QWidget,
        settings: Settings,
        read_settings: Callable[[], Settings],
        persist: Callable[[Settings], None] | None,
        replace_all: Callable[[Settings], None] | None,
        after_save: Callable[[], None],
    ) -> None:
        self.parent = parent
        self.original = settings
        self.result_settings = settings
        self.read_settings = read_settings
        self.persist = persist
        self.replace_all = replace_all
        self.after_save = after_save
        self.save_timer = QTimer(parent)
        self.save_timer.setSingleShot(True)
        self.save_timer.timeout.connect(self._save_edits)
        self.save_status = SaveStatus()
        self.invalid_edits = ""

    def include_saved_exclusion(self, folder: Path | None, pattern: str | None) -> None:
        """Keep exclusions saved elsewhere until the dialog builds its Exclusions page."""
        original = self.original
        if folder is not None and str(folder) not in original.excluded_paths:
            original = replace(original, excluded_paths=(*original.excluded_paths, str(folder)))
        if pattern and pattern not in original.excluded_patterns:
            original = replace(original, excluded_patterns=(*original.excluded_patterns, pattern))
        self.original = original

    def finish(self, *, quitting: bool = False) -> bool:
        """Flush delayed saves and confirm discarding invalid edits on normal close."""
        if self.save_timer.isActive():
            self.save_timer.stop()
            self._save_edits()
        if (
            self.invalid_edits
            and not quitting
            and not ask(
                self.parent,
                "Close without these changes?",
                f"{self.invalid_edits} Changes are saved only once they are valid.",
                "Close anyway",
                kind=WARNING,
            )
        ):
            return False
        self.invalid_edits = ""
        return True

    def changed(self) -> None:
        self._save_soon(CHANGE_SAVE_MS)

    def watch(self, page: QWidget) -> None:
        """Save soon after a field of `page` changes, typed text once typing paused."""

        def typed(*_) -> None:
            self._save_soon(TYPING_SAVE_MS)

        def changed(*_) -> None:
            self.changed()

        for widget in page.findChildren(QWidget):
            if isinstance(widget, QLineEdit | QPlainTextEdit):
                widget.textChanged.connect(typed)
            elif isinstance(widget, QComboBox):
                widget.currentIndexChanged.connect(changed)
            elif isinstance(widget, QAbstractButton) and widget.isCheckable():
                widget.toggled.connect(changed)
            elif isinstance(widget, QAbstractItemView) and (model := widget.model()) is not None:
                # Lists such as search folders, websites and menu commands.
                model.rowsInserted.connect(changed)
                model.rowsRemoved.connect(changed)
                model.rowsMoved.connect(changed)
                model.dataChanged.connect(changed)
                model.modelReset.connect(changed)

    def export_settings(self) -> None:
        """Write the settings as shown to a file the user picks."""
        try:
            settings = self.read_settings()
        except ValueError as exc:
            message(self.parent, "Check your settings", str(exc), WARNING)
            return
        path = pick_save_path(
            self.parent, "Export settings", EXPORT_FILE_NAME, SETTINGS_FILE_FILTER
        )
        if path is None:
            return
        try:
            SettingsFile(path).save(settings)
        except OSError as exc:
            message(self.parent, "Settings not exported", str(exc), ERROR)
            return
        message(self.parent, "Settings exported", str(path), INFO)

    def import_settings(self) -> None:
        """Replace every setting with an exported file's, after the user confirmed it."""
        path = pick_path(self.parent, "Import settings", SETTINGS_FILE_FILTER)
        if path is None or self.replace_all is None:
            return
        try:
            settings = read_exported_settings(path)
        except (OSError, ValueError) as exc:
            message(self.parent, "Settings not imported", str(exc), ERROR)
            return
        if ask(
            self.parent,
            "Replace all settings?",
            f"Every setting is replaced by those in {path.name}. Export the current ones "
            "first to keep them.",
            "Replace",
            kind=WARNING,
        ):
            # This window closes over the replaced settings: its fields must not win.
            self.save_timer.stop()
            self.invalid_edits = ""
            self.replace_all(settings)

    def _save_soon(self, delay_ms: int) -> None:
        """Save the edits after `delay_ms`, unless another edit comes first."""
        if not isValid(self.save_timer):  # Fields still report while the window is deleted.
            return
        self.save_timer.start(delay_ms)
        if self._has_edits():
            self.save_status.saving()

    def _has_edits(self) -> bool:
        """Whether the fields differ from what is saved; edits not valid yet count."""
        try:
            return self.read_settings() != self.original
        except ValueError:
            return True

    def _save_edits(self) -> None:
        """Save the edits if they changed anything; the footer tells what came of it."""
        try:
            settings = self.read_settings()
        except ValueError as exc:
            self._show_problem(str(exc), invalid=True)
            return
        if settings == self.original:
            self._show_problem("")
            return
        try:
            self._store(settings)
        except OSError as exc:
            self._show_problem(f"Not saved: {exc}")

    def save(self) -> bool:
        """Validate and store the edits now, such as before a restart; a problem is told."""
        self.save_timer.stop()
        try:
            settings = self.read_settings()
        except ValueError as exc:
            self._show_problem(str(exc), invalid=True)
            message(self.parent, "Check your settings", str(exc), WARNING)
            return False
        try:
            self._store(settings)
        except OSError as exc:
            message(self.parent, "Settings not saved", str(exc), ERROR)
            return False
        return True

    def _store(self, settings: Settings) -> None:
        """Raise OSError when the settings file cannot be written."""
        if self.persist:
            self.persist(settings)
        self.result_settings = settings
        self.original = settings
        self.invalid_edits = ""
        self.save_status.saved()
        self.after_save()

    def _show_problem(self, problem: str, *, invalid: bool = False) -> None:
        """Name why the edits are not saved in the footer, until it is cleared.

        Only `invalid` edits make closing ask: typing fixes them, not a full disk.
        """
        self.invalid_edits = problem if invalid else ""
        if problem:
            self.save_status.problem(problem)
        else:
            self.save_status.clear()
