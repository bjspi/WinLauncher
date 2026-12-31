"""Dispatch result actions and previews while keeping shell work off the UI thread."""

from __future__ import annotations

import logging
import os
from collections.abc import Callable
from functools import partial
from pathlib import Path

from PySide6.QtCore import QObject, QTimer, QUrl
from PySide6.QtGui import QDesktopServices

from winlauncher.actions import ExplorerTarget, ItemActions
from winlauncher.catalog import storage
from winlauncher.commands import MenuCommand
from winlauncher.platform.gesture import ViewKind
from winlauncher.plugins.api import PluginAction
from winlauncher.plugins.search import PluginHit
from winlauncher.search.commands import CommandHit
from winlauncher.search.ranking import SearchHit
from winlauncher.search.syntax_help import SyntaxTip
from winlauncher.ui import messages
from winlauncher.ui.indexing import IndexScheduler
from winlauncher.ui.plugins import PluginScheduler
from winlauncher.ui.preview import (
    PluginPreviewRequest,
    Preview,
    PreviewRequest,
    load_plugin_preview,
    load_preview,
)
from winlauncher.ui.result_rows import LauncherHit
from winlauncher.ui.search_session import SearchSession
from winlauncher.ui.tasks import BackgroundTasks, TaskCategory
from winlauncher.ui.window import LauncherWindow
from winlauncher.websites import WebsiteTarget

logger = logging.getLogger(__name__)

# Explorer follows the result where arrow-key repeats stop, not every row passed.
EXPLORER_SELECT_DELAY_MS = 120


class ResultActions(QObject):
    """Keep selection, previews and launches tied to the originating window."""

    def __init__(
        self,
        window: LauncherWindow,
        actions: ItemActions,
        tasks: BackgroundTasks,
        search: SearchSession,
        indexing: IndexScheduler,
        plugin_refresh: PluginScheduler,
        parent: QObject,
    ) -> None:
        super().__init__(parent)
        self.window, self.actions, self.tasks = window, actions, tasks
        self.search, self.indexing = search, indexing
        self.plugin_refresh = plugin_refresh
        self.plugins = plugin_refresh.host
        self._closed = False
        self.favorite_pending = False
        self.explorer_hit: SearchHit | None = None  # Waiting for `explorer_select`.
        self.explorer_select = QTimer(self)
        self.explorer_select.setSingleShot(True)
        self.explorer_select.setInterval(EXPLORER_SELECT_DELAY_MS)
        self.explorer_select.timeout.connect(self._select_in_explorer)
        window.reveal_requested.connect(self.reveal_item)
        window.open_with_requested.connect(self.open_with)
        window.plugin_action_requested.connect(self.run_plugin_action)
        window.favorite_requested.connect(self.favorite_item)
        window.query_changed.connect(self.cancel_explorer_selection)
        window.explorer_selection.connect(self.follow_in_explorer)
        window.dialog_text_returned.connect(self._return_text_to_dialog)
        window.shell_menu_requested.connect(self.show_shell_menu)
        window.preview_requested.connect(self.load_preview)
        window.command_requested.connect(self.run_menu_command)
        self.search.open_requested.connect(self.open_item)
        self.search.run_as_administrator_requested.connect(self.run_as_administrator)

    def close(self) -> None:
        self._closed = True
        self.cancel_explorer_selection()

    def open_item(self, hit: LauncherHit, history_key: str) -> None:
        if isinstance(hit, SyntaxTip):
            self.window.type_filter(hit.insert)  # The search continues with it.
            return
        if isinstance(hit, CommandHit):
            self.window.close_after_action()
            self._run_action(partial(self.actions.run_folder_command, hit.command, hit.folder))
            return
        if isinstance(hit, PluginHit):
            self.window.close_after_action()
            config = self.plugins.config(hit.plugin_id, self.plugin_refresh.settings().plugins)
            self._run_action(partial(self.plugins.open, hit, config), TaskCategory.PLUGIN_OPEN)
            return
        if isinstance(hit, WebsiteTarget):
            self.window.close_after_action()
            if not QDesktopServices.openUrl(QUrl(hit.url)):
                self.action_failed("The website could not be opened in your default browser.")
            return
        if self.window.shows_missing(hit):
            # Opening would fail; refreshing the folder drops the entry from the catalog.
            # One found on demand is not in there, and a scan would add its folder.
            in_catalog = self.window.walk is None
            self.window.messages.report_missing(hit.item.name, refreshing=in_catalog)
            if in_catalog:
                self.indexing.request_folder(hit.item.path.parent)
            return
        dialog, explorer = self._dialog_target(), self._explorer_target()
        self.window.close_after_action()
        if dialog is not None:
            work = partial(self.actions.choose_in_dialog, hit.item.path, history_key, dialog)
        else:
            work = partial(self.actions.open, hit.item.path, history_key, explorer=explorer)
        self._run_action(work)

    def cancel_explorer_selection(self) -> None:
        self.explorer_select.stop()
        self.explorer_hit = None

    def follow_in_explorer(self, hit: SearchHit | None) -> None:
        if hit is None:
            self.cancel_explorer_selection()
            return
        self.explorer_hit = hit
        self.explorer_select.start()

    def _select_in_explorer(self) -> None:
        hit, self.explorer_hit = self.explorer_hit, None
        explorer = self._explorer_target()
        if hit is None or explorer is None or not self.window.isVisible():
            return
        self.tasks.submit(
            TaskCategory.ACTION,
            partial(self.actions.select_in_explorer, hit.item.path, explorer),
            lambda _result: None,
            # A preview that fails, e.g. after the user switched tabs, is no error to show.
            lambda message: logger.info("Explorer selection skipped: %s", message),
        )

    def _explorer_target(self) -> ExplorerTarget | None:
        """The Explorer tab the bar belongs to, if the search started in Explorer."""
        # The Explorer folder, also while Tab searches one of its subfolders.
        view, scope = self.window.explorer_view, self.window.result_scope
        if view is None or not scope or self.window.view_kind is not ViewKind.EXPLORER:
            return None
        return ExplorerTarget(*view, scope)

    def _return_text_to_dialog(self, text: str) -> None:
        if (dialog := self._dialog_target()) is None:
            return
        self.tasks.submit(
            TaskCategory.ACTION,
            partial(self.actions.hand_back_to_dialog, text, dialog),
            lambda _result: None,
            lambda message: logger.info("Typed text not returned to the dialog: %s", message),
        )

    def _dialog_target(self) -> int | None:
        """The Open or Save dialog the bar belongs to, if the search started in one."""
        return self.window.explorer_view[0] if self.window.serves_file_dialog else None

    def show_shell_menu(self, hit: SearchHit, extended: bool) -> None:
        """Windows' own context menu for a result; the bar closes if a command ran.

        The menu must open on the GUI thread, where a dead server would freeze the
        bar for seconds, so a worker first makes sure the item's drive answers.
        """
        if os.name != "nt":
            return
        path = hit.item.path
        self.tasks.submit(
            TaskCategory.ACTION,
            partial(storage.require_drive, path),
            lambda _result: self._open_shell_menu(path, extended),
            self.action_failed,
        )

    def load_preview(self, request: PreviewRequest | PluginPreviewRequest) -> None:
        """Read the selected file, or ask its plugin, for the preview pane.

        Plugin items have workers of their own, so a plugin waiting on the network
        never holds up the preview of the next file.
        """
        if not isinstance(request, PluginPreviewRequest):
            self._submit_preview(TaskCategory.PREVIEW, partial(load_preview, request))
            return
        hit = request.hit
        config = self.plugins.config(hit.plugin_id, self.plugin_refresh.settings().plugins)
        source = partial(self.plugins.preview, hit, config, request.cancel)
        work = partial(load_plugin_preview, request, source)
        self._submit_preview(TaskCategory.PLUGIN_PREVIEW, work)

    def _submit_preview(self, category: TaskCategory, work: Callable[[], Preview]) -> None:
        self.tasks.submit(
            category,
            work,
            self.window.preview.show_preview,
            lambda message: logger.warning("Preview failed: %s", message),
        )

    def _open_shell_menu(self, path: Path, extended: bool) -> None:
        if self._closed or not self.window.isVisible():
            return  # The bar went away while the drive was asked.
        from winlauncher.platform.shell_menu import show_shell_menu

        try:
            ran = show_shell_menu(path, extended=extended)
        except OSError as exc:
            self.action_failed(str(exc))
            return
        if ran:
            self.window.close_after_action()

    def run_menu_command(self, hit: SearchHit, command: MenuCommand) -> None:
        self.window.close_after_action()
        self._run_action(partial(self.actions.run_command, command, hit.item.path))

    def reveal_item(self, hit: SearchHit) -> None:
        self.window.close_after_action()
        self._run_action(partial(self.actions.reveal, hit.item.path))

    def run_as_administrator(self, hit: SearchHit) -> None:
        self.window.close_after_action()
        self._run_action(partial(self.actions.run_as_administrator, hit.item.path))

    def open_with(self, hit: SearchHit) -> None:
        self.window.close_after_action()
        self._run_action(partial(self.actions.open_with, hit.item.path))

    def run_plugin_action(self, hit: PluginHit, action: PluginAction) -> None:
        """One of a plugin item's own menu entries; what it says is shown afterwards."""

        def done(message: str | None, failed: bool) -> None:
            if failed:
                self.action_failed(message or "The plugin failed.")
            elif message:
                messages.message(self.window, action.label, message, messages.INFO)

        self.plugin_refresh.run_item_action(hit, action, self.window, done)

    def favorite_item(self, hit: SearchHit) -> None:
        """Toggle once; repeated requests wait until the stored state is visible again."""
        if self.favorite_pending:
            return
        self.favorite_pending = True
        self.tasks.submit(
            TaskCategory.ACTION,
            partial(self.actions.favorite, hit.item.path, not hit.item.pinned),
            self._favorite_done,
            self._favorite_failed,
        )

    def _favorite_done(self, _result: None) -> None:
        self.favorite_pending = False
        self.search.refresh()

    def _favorite_failed(self, message: str) -> None:
        self.favorite_pending = False
        self.action_failed(message)

    def clear_history(self) -> None:
        """Forget all launches after the user confirmed it; favorites stay."""
        if not messages.ask(
            self.window,
            "Clear the search history?",
            "WinLauncher forgets which results you opened and for which searches, so they "
            "no longer appear first or when the bar opens. Favorites are kept. This cannot "
            "be undone.",
            "Clear history",
            kind=messages.WARNING,
        ):
            return
        logger.info("Search history cleared at the user's request")
        self._run_action(self.actions.store.clear_history, on_success=self.search.refresh)

    def _run_action(
        self,
        work: Callable[[], object],
        category: TaskCategory = TaskCategory.ACTION,
        *,
        on_success: Callable[[], None] | None = None,
    ) -> None:
        def succeeded(_result: object) -> None:
            if on_success is not None:
                on_success()

        self.tasks.submit(category, work, succeeded, self.action_failed)

    def action_failed(self, message: str) -> None:
        messages.message(self.window, "That did not work", message, messages.WARNING)
