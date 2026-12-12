"""Apply saved settings to running services and keep the Startup shortcut in sync."""

from __future__ import annotations

from winlauncher.platform.startup import StartupShortcut
from winlauncher.settings import Appearance, Settings
from winlauncher.ui import messages
from winlauncher.ui.indexing import IndexScheduler
from winlauncher.ui.platform_events import FolderWatch, KeyboardInput
from winlauncher.ui.plugin_sources import SourceWatcher
from winlauncher.ui.plugins import PluginScheduler
from winlauncher.ui.status import ProblemTopic, StatusBoard
from winlauncher.ui.theme import theme
from winlauncher.ui.tray import TrayMenu
from winlauncher.ui.window import LauncherWindow


class SettingsChanges:
    """Restart only the services whose inputs changed."""

    def __init__(
        self,
        window: LauncherWindow,
        keyboard: KeyboardInput,
        folders: FolderWatch,
        indexing: IndexScheduler,
        plugin_refresh: PluginScheduler,
        plugin_sources: SourceWatcher,
    ) -> None:
        self.window, self.keyboard, self.folders = window, keyboard, folders
        self.indexing, self.plugin_refresh, self.plugin_sources = (
            indexing,
            plugin_refresh,
            plugin_sources,
        )

    def apply(self, previous: Settings, settings: Settings, *, search_paused: bool) -> None:
        self.apply_window(settings)
        if previous.input_key != settings.input_key:
            self.keyboard.stop()
            self.keyboard.start(settings)
        if previous.indexing_key != settings.indexing_key:
            self._restart_indexing(search_paused)
        elif previous.rescan_seconds != settings.rescan_seconds:
            self.indexing.restart_periodic_timer()
        if previous.plugins != settings.plugins:
            self.plugin_refresh.apply()
        if previous.plugin_sources != settings.plugin_sources:
            self.plugin_sources.apply()

    def apply_window(self, settings: Settings) -> None:
        theme().use(Appearance(settings.appearance))
        self.window.focus_watch.set_auto_hide(
            settings.auto_hide_seconds, settings.auto_hide_typed_seconds
        )
        self.window.set_menu_commands(settings.menu_commands)
        self.window.preview.set_enabled(settings.file_preview)

    def _restart_indexing(self, search_paused: bool) -> None:
        self.folders.restart()
        if not search_paused:  # A continuing search keeps its folder chip.
            self.window.set_scope(None)
        self.indexing.restart()


class Autostart:
    """The tray and Settings share the state of the Windows Startup shortcut."""

    def __init__(
        self, shortcut: StartupShortcut, tray: TrayMenu, window: LauncherWindow, status: StatusBoard
    ) -> None:
        self.shortcut, self.tray, self.window, self.status = shortcut, tray, window, status
        tray.autostart_toggled.connect(self.toggle)
        tray.opening.connect(self.sync)

    def sync(self) -> None:
        """Show the actual Startup shortcut state; it is the only source of truth."""
        try:
            self.tray.autostart.setChecked(self.shortcut.is_enabled())
        except OSError as exc:
            self.status.show_problem(ProblemTopic.AUTOSTART, str(exc))
            return
        self.status.clear_problem(ProblemTopic.AUTOSTART)

    def set_enabled(self, enabled: bool) -> None:
        try:
            self.shortcut.set_enabled(enabled)
        finally:
            self.sync()

    def toggle(self, enabled: bool) -> None:
        try:
            self.set_enabled(enabled)
        except OSError as exc:
            messages.message(self.window, "Autostart not changed", str(exc), messages.ERROR)
