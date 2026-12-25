"""Compose the launcher: windows, tray, background work and platform adapters.

Scheduling rules live in `IndexScheduler` and `SearchSession`; catalog and
search rules live in their domains. This module connects intents to them.
"""

from __future__ import annotations

import logging
import os
import time
from dataclasses import replace
from pathlib import Path

from PySide6.QtCore import QObject, QProcess, Qt, QTimer
from PySide6.QtWidgets import QApplication

from winlauncher.actions import ItemActions
from winlauncher.catalog.indexer import CatalogIndexer
from winlauncher.catalog.model import is_within
from winlauncher.catalog.store import CatalogStore
from winlauncher.crash_report import LOG_FILE
from winlauncher.platform.known_folders import variable_folders
from winlauncher.platform.launcher import PACKAGE_PARENT, application_command
from winlauncher.platform.shell import open_path, shell_folders
from winlauncher.platform.startup import StartupShortcut
from winlauncher.platform.startup_timing import StartupTimings
from winlauncher.platform.store_apps import store_app_folder
from winlauncher.platform.windows_tools import windows_tools_folder
from winlauncher.plugins.host import PluginHost
from winlauncher.plugins.registry import Discovery
from winlauncher.plugins.search import PluginHit
from winlauncher.plugins.sources import CLONES_FOLDER, Offer, PluginSources
from winlauncher.search.native_engine import native_availability
from winlauncher.search.navigation import FolderNames
from winlauncher.search.service import SearchService
from winlauncher.settings import Appearance, Settings, SettingsFile
from winlauncher.ui import messages
from winlauncher.ui.about import AboutDialog
from winlauncher.ui.answers import PluginAnswers
from winlauncher.ui.bar_placement import BarPlacement
from winlauncher.ui.dialogs import bring_to_front, run_modal
from winlauncher.ui.exclude_dialog import ExcludeFolderDialog, FolderChoice, exclusion_candidates
from winlauncher.ui.index_status import IndexStatus
from winlauncher.ui.indexing import IndexScheduler
from winlauncher.ui.platform_events import FolderWatch, KeyboardCapture, KeyboardInput
from winlauncher.ui.plugin_sources import SourceWatcher
from winlauncher.ui.plugins import PluginIcons, PluginScheduler
from winlauncher.ui.release_updates import ReleaseUpdates
from winlauncher.ui.result_actions import ResultActions
from winlauncher.ui.search_session import SearchSession
from winlauncher.ui.settings import SettingsDialog
from winlauncher.ui.settings_changes import Autostart, SettingsChanges
from winlauncher.ui.stall_tracer import StallTracer
from winlauncher.ui.status import ProblemTopic, StatusBoard
from winlauncher.ui.tasks import BackgroundTasks
from winlauncher.ui.theme import theme
from winlauncher.ui.tray import TrayMenu
from winlauncher.ui.updater import ReleaseUpdater
from winlauncher.ui.website_icons import WebsiteIcons
from winlauncher.ui.welcome import WelcomeDialog
from winlauncher.ui.window import LauncherWindow

logger = logging.getLogger(__name__)
UI_DELAY_POLL_MS = 100
UI_DELAY_WARNING_MS = 250
HIDDEN_SCOPE_CLEANUP_MS = 500
SETTINGS_WINDOW_FILE = "settings-window.json"  # The Settings window's size.
BAR_PLACEMENT_FILE = "launcher-bar.json"  # The launcher bar's widths and position.


class LauncherController(QObject):
    """Compose the launcher and manage services across settings changes and shutdown."""

    def __init__(
        self, data_dir: Path, *, hooks: bool = True, timings: StartupTimings | None = None
    ):
        super().__init__()
        timings = timings or StartupTimings()
        self.data_dir = data_dir
        self.hooks_requested = hooks
        self.settings_file = SettingsFile(data_dir / "settings.json")
        self.settings = self.settings_file.load()
        # No settings yet: WinLauncher runs for the first time; see `welcome`.
        self.first_start = not self.settings_file.path.exists()
        if self.first_start:
            self.settings_file.save(self.settings)
        capture = KeyboardCapture(hooks)
        capture.start(self.settings)
        timings.mark("settings_keyboard")
        try:
            self._initialize(capture, timings)
        except BaseException:
            capture.stop()
            raise

    def _initialize(self, capture: KeyboardCapture, timings: StartupTimings) -> None:
        """Finish building the UI while the keyboard thread queues early shortcuts."""
        theme().use(Appearance(self.settings.appearance))  # Before any window exists.
        self.store = CatalogStore(self.data_dir / "catalog.sqlite3")
        self.actions = ItemActions(self.store)
        self.settings_dialog: SettingsDialog | None = None  # While Settings is open.
        # The launcher's search, hidden only while the Exclude picker is open.
        self.search_paused = False
        self._closed = False
        timings.mark("catalog")

        self._create_window(timings)
        self._create_services()
        self._connect_services(capture)
        self._start_services()
        timings.mark("services")

    def _create_window(self, timings: StartupTimings) -> None:
        data_dir = self.data_dir
        # Shared by the result list and the Websites settings.
        self.website_icons = WebsiteIcons(self)
        self.plugins = PluginHost(Discovery(), data_dir)
        # Shared by the bar's menu, the tray and the Settings dialog.
        self.placement = BarPlacement(data_dir / BAR_PLACEMENT_FILE, self)
        self.window = LauncherWindow(
            self.website_icons, PluginIcons(self.plugins, self), self.placement
        )
        self.tasks = BackgroundTasks(self)
        self.tray = TrayMenu(self, autostart_available=os.name == "nt")
        self.tray.centered.setChecked(self.placement.centered)
        self.status = StatusBoard(self.window.messages.set_activity, self.tray.icon)
        timings.mark("window")

    def _create_services(self) -> None:
        data_dir = self.data_dir
        self.search = SearchSession(
            self.window,
            SearchService(self.store, _folder_names),
            self.tasks,
            self.effective_settings,
            self,
        )
        self.plugin_answers = PluginAnswers(
            self.plugins, self.window, self.tasks, lambda: self.settings, self
        )
        self.plugin_refresh = PluginScheduler(self.plugins, self.tasks, lambda: self.settings, self)
        self.plugin_refresh.items_changed.connect(self.search.refresh)
        self.plugin_refresh.loaded.connect(self._plugins_loaded)
        self.plugin_sources = SourceWatcher(
            PluginSources(data_dir / CLONES_FOLDER, self.own_plugin_folder),
            self.tasks,
            lambda: self.settings,
            self,
        )
        self.plugin_sources.updates_found.connect(self._plugin_updates_found)
        self.indexing = IndexScheduler(
            self.tasks,
            CatalogIndexer(self.store),
            self.store,
            self.effective_settings,
            self._explorer_session_open,
            self,
        )
        self.updater = ReleaseUpdater(self)
        self.updates = ReleaseUpdates(
            self.updater, self.window, self.tray, self.status, self.data_dir, self.restart
        )

    def _connect_services(self, capture: KeyboardCapture) -> None:
        self.keyboard = KeyboardInput(
            capture,
            self.window,
            self.status,
            self.indexing,
            self.tasks,
            self.actions,
            self,
        )
        self.folders = FolderWatch(
            self.effective_settings, self.search.service.explorer, self.indexing, self.status, self
        )
        self.results = ResultActions(
            self.window,
            self.actions,
            self.tasks,
            self.search,
            self.indexing,
            self.plugin_refresh,
            self,
        )
        self.autostart = Autostart(
            StartupShortcut(self.data_dir), self.tray, self.window, self.status
        )
        self.changes = SettingsChanges(
            self.window,
            self.keyboard,
            self.folders,
            self.indexing,
            self.plugin_refresh,
            self.plugin_sources,
        )
        self.changes.apply_window(self.settings)
        self._connect_window()
        self.index_status = IndexStatus(
            self.indexing, self.search, self.status, self.window, self.tray, self.rescan, self
        )
        self._connect_tray()
        self._ui_tick = time.monotonic()
        # Measure UI delays only while the launcher is visible.
        self.ui_timer = QTimer(self)
        self.ui_timer.setInterval(UI_DELAY_POLL_MS)
        self.ui_timer.timeout.connect(self._check_ui_delay)
        self.stall_tracer = StallTracer()  # Logs who held the GUI thread during a delay.
        self.stall_tracer.start()
        self.window.shown.connect(self._start_ui_delay_check)

    def _start_services(self) -> None:
        QTimer.singleShot(0, self.keyboard, self.keyboard.drain)
        self._report_search_engine()
        self.tray.show()
        self.folders.start()
        self.updater.start_watching()
        self.index_status.warm_search_index()
        QTimer.singleShot(0, self.indexing.request_full)
        self.plugin_refresh.start(self.own_plugin_folder)
        self.plugin_sources.start()

    def _plugins_loaded(self) -> None:
        """Reparse early input once keywords, live searches and answers are available."""
        self.search.plugins_loaded(self.plugins)
        if self.window.isVisible() and self.window.query.text().strip():
            self.plugin_answers.text_changed()

    # Wiring -------------------------------------------------------------------

    def _connect_window(self) -> None:
        window = self.window
        window.query_changed.connect(self.search.text_changed)
        window.query_changed.connect(self.plugin_answers.text_changed)
        window.open_requested.connect(self.search.request_open)
        window.ctrl_shortcut_requested.connect(self.search.request_ctrl_shortcut)
        window.run_as_administrator_requested.connect(self.search.request_run_as_administrator)
        window.plugin_exclude_requested.connect(self.exclude_plugin_item)
        window.plugin_menu = self.plugins.item_menu
        window.exclude_requested.connect(self.exclude_folder)
        window.settings_requested.connect(self.edit_settings)
        window.rescan_requested.connect(self.rescan)
        window.hidden.connect(self._after_hide)
        window.restart_requested.connect(self.restart)
        window.about_requested.connect(self.show_about)

    def _connect_tray(self) -> None:
        tray = self.tray
        tray.search_requested.connect(self.window.summon)
        tray.refresh_requested.connect(self.rescan)
        tray.settings_requested.connect(self.edit_settings)
        tray.status_requested.connect(self.index_status.show_dialog)
        tray.log_requested.connect(self.open_log)
        tray.clear_history_requested.connect(self.results.clear_history)
        tray.quit_requested.connect(QApplication.instance().quit)
        tray.centered_toggled.connect(self.placement.set_centered)
        self.placement.centered_changed.connect(tray.centered.setChecked)
        tray.restart_requested.connect(self.restart)
        tray.update_requested.connect(self.updates.check_for_updates)
        tray.about_requested.connect(self.show_about)

    @property
    def own_plugin_folder(self) -> Path:
        """Where WinLauncher looks for plugins without any configuration."""
        return self.data_dir / "plugins"

    def effective_settings(self) -> Settings:
        """The user's settings, with WinLauncher's own data directory always excluded."""
        own_data = str(self.store.path.parent)
        return replace(self.settings, excluded_paths=(*self.settings.excluded_paths, own_data))

    def _search_session_open(self) -> bool:
        return self.window.isVisible() or self.search_paused

    def _explorer_session_open(self) -> bool:
        return self._search_session_open() and self.window.scope is not None

    # UI diagnostics -----------------------------------------------------------------

    def _start_ui_delay_check(self) -> None:
        self._ui_tick = time.monotonic()
        self.stall_tracer.heartbeat()
        self.ui_timer.start()

    def _report_search_engine(self) -> None:
        """Searching without the Rust engine works, but slowly and without `contains:`."""
        reason = native_availability().reason
        if reason:
            message = f"{reason} Searches are slower and contains: is unavailable."
            self.status.show_problem(ProblemTopic.SEARCH_ENGINE, message)

    def _check_ui_delay(self) -> None:
        now = time.monotonic()
        elapsed_ms = (now - self._ui_tick) * 1000
        self._ui_tick = now
        self.stall_tracer.heartbeat()
        if elapsed_ms > UI_DELAY_WARNING_MS:
            logger.warning(
                "UI event loop delayed: %.0f ms search_running=%s indexing=%s "
                "plugins_refreshing=%s",
                elapsed_ms,
                self.search.running is not None,
                self.indexing.busy,
                ",".join(self.plugins.refreshing()) or "-",
            )

    # Indexing results -----------------------------------------------------------

    def rescan(self) -> None:
        """Refresh catalog (tray and menu): the catalog and every enabled plugin."""
        self.window.set_scope(None)
        self.indexing.request_full()
        self.plugin_refresh.refresh_all()

    def _after_hide(self) -> None:
        self.ui_timer.stop()
        self.stall_tracer.pause()
        self.search.window_hidden()
        self.results.cancel_explorer_selection()
        scope = self.window.scope
        if self._closed or scope is None or self._search_session_open():
            return
        if any(is_within(scope, root) for root in self.folders.configured_roots()):
            self.indexing.run_pending()
            return
        # An Explorer scope outside every source must not stay in the catalog.
        QTimer.singleShot(HIDDEN_SCOPE_CLEANUP_MS, self._remove_hidden_scope)

    def _remove_hidden_scope(self) -> None:
        if not self._closed and not self._search_session_open():
            self.indexing.request_full()

    def exclude_plugin_item(self, hit: PluginHit) -> None:
        """Let the plugin exclude its item, then continue the search, as for files.

        The plugin may show a dialog, which hides the bar; the search stays open
        meanwhile and runs again afterwards without the excluded items.
        """
        resume = not self.window.explorer_mode
        self.search_paused = resume

        def finished(_excluded: bool) -> None:
            self.search_paused = False
            if resume and not self._closed:
                self._resume_search()

        def failed(message: str) -> None:
            finished(False)
            self.results.action_failed(message)

        self.plugin_refresh.exclude(hit, self.window, finished, failed)

    def exclude_folder(self, path: Path, is_folder: bool) -> None:
        """Let the user exclude a result itself, or its folder or one of their parents.

        `is_folder` comes from the catalog, so the dialog never asks the disk, which
        may be a dead server. The launcher's search continues afterwards, whether a
        rule was saved or not: excluding is a quick aside, not the end of the search.
        The Explorer bar belongs to its Explorer window and stays closed, as after
        other dialogs.
        """
        generated = tuple(f for f in (store_app_folder(), windows_tools_folder()) if f)
        candidates = exclusion_candidates(path, self.folders.configured_roots(), generated)
        choices = [
            # Every candidate after the result itself is one of its parent folders.
            FolderChoice(folder, self.store.count_within(folder), folder != path or is_folder)
            for folder in candidates
        ]
        dialog = ExcludeFolderDialog(choices, self.window, store=self.store, tasks=self.tasks)
        resume = not self.window.explorer_mode
        self.search_paused = resume
        try:
            self._apply_exclusion(dialog)
        finally:
            dialog.deleteLater()
            self.search_paused = False
        if resume and not self._closed:
            self._resume_search()

    def _resume_search(self) -> None:
        """Show the bar as it was, with its query, chip and filters; run the query again."""
        bring_to_front(self.window)
        self.window.query.setFocus(Qt.FocusReason.ActiveWindowFocusReason)
        self.search.run()  # A new rule may have removed results.

    def _apply_exclusion(self, dialog: ExcludeFolderDialog) -> None:
        """Run the picker and save its rule, reporting any save error before returning."""
        accepted = run_modal(dialog)
        chosen, pattern = dialog.chosen_folder(), dialog.pattern
        if not accepted:
            return
        if pattern is not None:
            patterns = tuple(dict.fromkeys((*self.settings.excluded_patterns, pattern)))
            changed = replace(self.settings, excluded_patterns=patterns)
        elif chosen is not None:
            excluded = tuple(dict.fromkeys((*self.settings.excluded_paths, str(chosen))))
            changed = replace(self.settings, excluded_paths=excluded)
        else:
            return
        try:
            self.apply_settings(changed)
        except OSError as exc:
            messages.message(self.window, "Settings not saved", str(exc), messages.ERROR)
            return
        if self.settings_dialog is not None:  # Its next save must keep the new rule.
            self.settings_dialog.add_exclusion(
                folder=chosen if pattern is None else None, pattern=pattern
            )

    # Settings -----------------------------------------------------------------

    def welcome(self) -> None:
        """Introduce WinLauncher at its first start, then show the bar to try it."""
        self.autostart.sync()
        available = os.name == "nt"
        dialog = WelcomeDialog(self.settings.roots, autostart_available=available)
        accepted = run_modal(dialog)
        start_with_windows, wants_folders = dialog.autostart.isChecked(), dialog.wants_folders
        dialog.deleteLater()
        if available and start_with_windows != self.tray.autostart.isChecked():
            self.autostart.toggle(start_with_windows)
        if wants_folders:
            self.edit_settings("Search folders")
        elif accepted:
            self.window.present()

    def replace_settings(self, settings: Settings) -> None:
        """Apply imported settings and show them in a fresh Settings window."""
        try:
            self.apply_settings(settings)
        except OSError as exc:
            messages.message(self.window, "Settings not imported", str(exc), messages.ERROR)
            return
        if (dialog := self.settings_dialog) is not None:
            dialog.done(0)  # Its fields still show the replaced settings.
        QTimer.singleShot(0, self.edit_settings)

    def edit_settings(self, page: str = "") -> None:
        """Show Settings as a window of its own, so the search bar stays usable in front.

        A second request brings the open window forward instead of opening another,
        at `page` if one is named.
        The bar stays on top of every window, so it steps aside: what opened last
        is in front, and the bar comes back over Settings when it is called again.
        """
        self.window.hide()
        if (dialog := self.settings_dialog) is not None:
            if page:
                dialog.show_page(page)
            dialog.showNormal()
            dialog.raise_()
            dialog.activateWindow()
            return
        self.autostart.sync()
        dialog = self.settings_dialog = SettingsDialog(
            self.settings,
            save=self.apply_settings,
            startup_enabled=self.tray.autostart.isChecked(),
            set_startup=self.autostart.set_enabled if os.name == "nt" else None,
            startup_state=self.tray.autostart.isChecked,
            website_icons=self.website_icons,
            plugins=self.plugin_refresh,
            plugin_folder=str(self.own_plugin_folder),
            plugin_sources=self.plugin_sources,
            placement=self.placement,
            restart=self.restart,
            replace_all=self.replace_settings,
            catalog=self.store,
            tasks=self.tasks,
            size_file=self.data_dir / SETTINGS_WINDOW_FILE,
            data_dir=self.data_dir,
        )
        if page:
            dialog.show_page(page)
        dialog.finished.connect(self._settings_closed)
        dialog.show()
        dialog.activateWindow()

    def _settings_closed(self) -> None:
        if (dialog := self.settings_dialog) is not None:
            self.settings_dialog = None
            dialog.deleteLater()

    def apply_settings(self, settings: Settings) -> None:
        """Save first (raises OSError), then restart only what the change affects.

        Once saved, the settings stay accepted; a failing restart is reported as a
        problem instead of leaving the dialog open over a half-applied change.
        """
        self.settings_file.save(settings)
        previous, self.settings = self.settings, settings
        logger.info(
            "Settings saved: indexing_changed=%s input_changed=%s",
            previous.indexing_key != settings.indexing_key,
            previous.input_key != settings.input_key,
        )
        try:
            self.changes.apply(previous, settings, search_paused=self.search_paused)
        except Exception as exc:
            logger.exception("Saved settings could not be fully applied")
            messages.message(
                self.window,
                "Settings saved",
                f"Some changes take effect only after restarting WinLauncher: {exc}",
                messages.WARNING,
            )
        self.search.refresh(settings_changed=True)

    # About, updates and restart ----------------------------------------------

    def open_log(self) -> None:
        """The current log in the editor Windows opens .log files with."""
        log = self.data_dir / LOG_FILE
        try:
            open_path(log)
        except OSError as exc:
            messages.message(
                self.window,
                "Log file not opened",
                f"{log} could not be opened: {exc}",
                messages.WARNING,
            )

    def show_about(self) -> None:
        dialog = AboutDialog(self.data_dir, self.window)
        run_modal(dialog)
        dialog.deleteLater()

    def _plugin_updates_found(self, offers: list[Offer]) -> None:
        names = ", ".join(f"{offer.name} {offer.version}" for offer in offers)
        self.tray.icon.showMessage(
            "WinLauncher",
            f"Plugin updates: {names}. Install them in Settings → Plugins.",
        )

    def restart(self) -> None:
        """Start a replacement that waits for this process's lock, then quit."""
        arguments = ["--replace", "--data-dir", str(self.data_dir)]
        if self.window.isVisible():
            arguments.append("--show")
        if self.settings_dialog is not None:
            # Such as after installing a plugin: Settings comes back at the same page.
            arguments += ["--settings", self.settings_dialog.current_page()]
        if not self.hooks_requested:
            arguments.append("--no-hooks")
        self.keyboard.stop()  # Never run two global keyboard hooks at once.
        command = application_command(arguments)
        if not QProcess.startDetached(command[0], command[1:], str(PACKAGE_PARENT)):
            self.keyboard.start(self.settings)
            messages.message(
                self.window,
                "Restart failed",
                "WinLauncher could not be restarted. Quit it and start it again.",
                messages.ERROR,
            )
            return
        QApplication.instance().quit()

    # Shutdown -----------------------------------------------------------------

    def close(self) -> None:
        if self.settings_dialog is not None:  # Saves its last edits while all still runs.
            self.settings_dialog.close_at_quit()
        self._closed = True
        self.results.close()
        self.keyboard.timer.stop()
        self.folders.timer.stop()
        self.ui_timer.stop()
        self.stall_tracer.stop()
        self.search.close()
        self.indexing.close()
        self.plugin_refresh.close()
        self.plugin_sources.close()
        self.keyboard.stop()
        self.folders.stop()
        self.updater.stop()
        self.tasks.close()
        self.window.close_icons()
        self.window.focus_watch.close()
        self.website_icons.close()
        self.tray.hide()
        self.window.hide()


def _folder_names() -> FolderNames:
    """The known folders `%NAME%` and `shell:` reach, asked on a search worker.

    They only add to navigation: if Windows cannot list them, environment
    variables and paths still work.
    """
    try:
        return FolderNames(variable_folders(), shell_folders())
    except Exception:
        logger.warning("Could not list the Windows known folders", exc_info=True)
        return FolderNames()
