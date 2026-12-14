"""Deliver keyboard and directory events to the Qt thread and own the Windows listeners."""

from __future__ import annotations

import logging
import os
import queue
import time
from collections.abc import Callable, Iterator
from functools import partial
from pathlib import Path
from typing import TypeVar

from PySide6.QtCore import QObject, QTimer

from winlauncher.actions import ItemActions
from winlauncher.catalog.model import is_within
from winlauncher.catalog.sources import catalog_sources
from winlauncher.platform.changes import (
    FileChange,
    FolderChange,
    WatchEvent,
    WatchFailed,
    WatchRestored,
)
from winlauncher.platform.gesture import (
    ExplorerTyping,
    FolderJumpRequested,
    InputUnavailable,
    KeyboardIntent,
    ShowRequested,
    ViewKind,
)
from winlauncher.platform.shell import application_root_paths
from winlauncher.search.explorer import ExplorerDirectory
from winlauncher.settings import Settings
from winlauncher.ui.indexing import IndexScheduler
from winlauncher.ui.status import ProblemTopic, StatusBoard
from winlauncher.ui.tasks import BackgroundTasks, TaskCategory
from winlauncher.ui.window import LauncherWindow

logger = logging.getLogger(__name__)

KEYBOARD_POLL_MS = 20
WATCH_POLL_MS = 500
_Event = TypeVar("_Event")


def _watch_failure(event: WatchFailed) -> str:
    return (
        f"Folder watch unavailable for {event.root} ({event.message}); "
        "periodic refresh remains active."
    )


def _drain(events: queue.SimpleQueue[_Event]) -> Iterator[_Event]:
    while not events.empty():
        yield events.get()


class KeyboardCapture:
    """Queue shortcuts from the moment settings are known, even before Qt has a bar."""

    def __init__(self, hooks: bool) -> None:
        self.enabled = hooks and os.name == "nt"
        self.events: queue.SimpleQueue[KeyboardIntent] = queue.SimpleQueue()
        self.listener = None

    def start(self, settings: Settings) -> None:
        if not self.enabled:
            return
        from winlauncher.platform.keyboard import KeyboardListener

        self.listener = KeyboardListener(
            self.events,
            interval_ms=settings.double_ctrl_ms,
            explorer_typing=settings.explorer_typing,
            quick_switch=settings.quick_switch,
        )
        self.listener.start()

    def stop(self) -> None:
        if self.listener is not None:
            self.listener.stop()
            self.listener.join(timeout=1)
            self.listener = None


class KeyboardInput(QObject):
    """Dispatch hotkeys and typing in Explorer and file dialogs."""

    def __init__(
        self,
        capture: KeyboardCapture,
        window: LauncherWindow,
        status: StatusBoard,
        indexing: IndexScheduler,
        tasks: BackgroundTasks,
        actions: ItemActions,
        parent: QObject,
    ) -> None:
        super().__init__(parent)
        self.capture = capture
        self.window, self.status, self.indexing = window, status, indexing
        self.tasks, self.actions = tasks, actions
        self.events = capture.events
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.drain)
        self.timer.start(KEYBOARD_POLL_MS)

    def start(self, settings: Settings) -> None:
        self.status.clear_topic(ProblemTopic.KEYBOARD)
        self.capture.start(settings)

    def stop(self) -> None:
        self.capture.stop()

    def drain(self) -> None:
        for intent in _drain(self.events):
            if isinstance(intent, ShowRequested):
                logger.info(
                    "Show requested: source=%s dispatch_ms=%.1f visible=%s active=%s",
                    intent.source,
                    (time.monotonic() - intent.requested_at) * 1000,
                    self.window.isVisible(),
                    self.window.isActiveWindow(),
                )
                self.toggle_launcher()
            elif isinstance(intent, ExplorerTyping):
                self.search_from_explorer(intent)
            elif isinstance(intent, FolderJumpRequested):
                self._jump_in_dialog(intent)
            elif isinstance(intent, InputUnavailable):
                self.status.show_problem(ProblemTopic.KEYBOARD, intent.message, intent.message)

    def toggle_launcher(self) -> None:
        if self.window.isVisible() and self.window.isActiveWindow():
            self.window.hide()
        else:
            self.window.present()

    def search_from_explorer(self, typing: ExplorerTyping) -> None:
        # Explorer searches its folder; a file dialog searches everywhere, so the
        # user can reach any folder, such as the desktop, from wherever it opened.
        scope = typing.folder if typing.kind is ViewKind.EXPLORER else None
        if (
            self.window.isVisible()
            and self.window.explorer_mode
            and self.window.result_scope == scope
            and self.window.explorer_view == typing.view
            and self.window.view_kind is typing.kind
        ):
            self.window.query.insert(typing.text)
            return
        self.window.present(
            text=typing.text,
            scope=scope,
            near=typing.window,
            explorer_view=typing.view,
            view_kind=typing.kind,
        )
        if scope is not None:
            self.indexing.request_folder(scope)

    def _jump_in_dialog(self, jump: FolderJumpRequested) -> None:
        """Ctrl+G in a file dialog; a dialog that closed meanwhile is no error to show."""
        self.tasks.submit(
            TaskCategory.ACTION,
            partial(self.actions.show_in_dialog, jump.folder, jump.dialog),
            lambda _result: None,
            lambda message: logger.info("Quick Switch jump skipped: %s", message),
        )


class FolderWatch(QObject):
    """Queue repairs from the current monitor and discard events from older settings."""

    def __init__(
        self,
        effective_settings: Callable[[], Settings],
        explorer: ExplorerDirectory,
        indexing: IndexScheduler,
        status: StatusBoard,
        parent: QObject,
    ) -> None:
        super().__init__(parent)
        self.effective_settings = effective_settings
        self.explorer, self.indexing, self.status = explorer, indexing, status
        self.monitor = None
        self.events: queue.SimpleQueue[WatchEvent] = queue.SimpleQueue()
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.drain)
        self.timer.start(WATCH_POLL_MS)

    def restart(self) -> None:
        self.stop()
        self.events = queue.SimpleQueue()
        self.status.clear_topic(ProblemTopic.FOLDER_WATCH)
        self.start()

    def configured_roots(self) -> list[Path]:
        settings = self.effective_settings()
        roots = application_root_paths(
            apps=settings.index_apps, windows_tools=settings.index_windows_tools
        )
        return [source.root for source in catalog_sources(settings, roots)]

    def start(self) -> None:
        if os.name != "nt":
            return
        from winlauncher.platform.watcher import ChangeMonitor

        settings = self.effective_settings()
        self.monitor = ChangeMonitor(
            tuple(self.configured_roots()),
            self.events,
            exclusions=settings.exclusions(),
            configured=tuple(map(Path, settings.roots)),
        )
        self.monitor.start()

    def stop(self) -> None:
        if self.monitor is not None:
            self.monitor.stop()
            self.monitor = None

    def drain(self) -> None:
        for event in _drain(self.events):
            if isinstance(event, FileChange) and self._is_catalog_path(event.path):
                self.explorer.clear(event.path.parent)
                self.indexing.mark_file_dirty(event.path)
            elif isinstance(event, FolderChange) and self._is_catalog_path(event.folder):
                self.explorer.clear(event.folder)
                self.indexing.mark_folder_dirty(event.folder)
            elif isinstance(event, WatchFailed):
                self.status.show_problem(
                    ProblemTopic.FOLDER_WATCH, _watch_failure(event), event.root
                )
            elif isinstance(event, WatchRestored):
                self.status.clear_problem(ProblemTopic.FOLDER_WATCH, event.root)
                # Changes during the outage were never reported.
                self.explorer.clear()
                self.indexing.mark_folder_dirty(event.root)
        self.indexing.run_pending()

    def _is_catalog_path(self, path: Path) -> bool:
        """WinLauncher's own catalog and log writes must not trigger repairs."""
        return not is_within(path, self.indexing.store.path.parent)
