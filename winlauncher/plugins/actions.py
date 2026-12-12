"""Open and preview plugin items and run validated menu actions and commands."""

from __future__ import annotations

import logging
import threading
from collections.abc import Mapping
from dataclasses import dataclass

from winlauncher.plugins.api import (
    PLUGIN_FAILURES,
    PluginAction,
    PluginCommand,
    PluginError,
    PluginPreview,
)
from winlauncher.plugins.config import PluginConfig
from winlauncher.plugins.listing import CommandDialogs, PluginEntry
from winlauncher.plugins.search import PluginHit

logger = logging.getLogger("winlauncher.plugins.host")


@dataclass(frozen=True, slots=True)
class ItemMenu:
    """What a plugin item's menu offers besides opening and copying it."""

    actions: tuple[PluginAction, ...] = ()  # The plugin's own entries.
    can_exclude: bool = False


class PluginActions:
    def __init__(self, entries: Mapping[str, PluginEntry]) -> None:
        self.entries = entries

    def open(self, hit: PluginHit, config: PluginConfig) -> None:
        """Let the plugin open its item; runs on the action worker."""
        plugin = self.entries[hit.plugin_id].plugin
        plugin.open(hit.item, self.entries[hit.plugin_id].context(config))

    def preview(
        self, hit: PluginHit, config: PluginConfig, cancel: threading.Event
    ) -> PluginPreview | None:
        """What the plugin shows for its item in the preview pane; runs on a preview worker.

        No lock, as for answers: a refresh of the same plugin may run meanwhile, and
        a slow preview must not hold it up. Every failure becomes a PluginError, whose
        message the pane shows instead.
        """
        plugin = self.entries[hit.plugin_id].plugin
        try:
            found = plugin.preview(hit.item, self.entries[hit.plugin_id].context(config, cancel))
        except PluginError:
            raise
        except PLUGIN_FAILURES as exc:
            logger.exception("Plugin %s preview failed", hit.plugin_id)
            raise PluginError(f"The plugin failed to show a preview: {exc}") from exc
        if found is None or isinstance(found, PluginPreview):
            return found
        logger.warning("Plugin %s previewed with %s, not PluginPreview", hit.plugin_id, type(found))
        raise PluginError("The plugin's preview is no PluginPreview.")

    def item_menu(self, hit: PluginHit) -> ItemMenu:
        """What the item's menu offers besides opening and copying it.

        Runs on the GUI thread while the menu opens, so a failing plugin only loses
        its entries.
        """
        plugin = self.entries[hit.plugin_id].plugin
        return ItemMenu(self._item_actions(hit), plugin.can_exclude())

    def _item_actions(self, hit: PluginHit) -> tuple[PluginAction, ...]:
        """The plugin's own entries for the item's menu; anything unusable is ignored."""
        try:
            declared = tuple(self.entries[hit.plugin_id].plugin.actions(hit.item))
        except PLUGIN_FAILURES:
            logger.exception("Plugin %s item actions unavailable", hit.plugin_id)
            return ()
        usable = tuple(
            action
            for action in declared
            if isinstance(action, PluginAction)
            and isinstance(action.label, str)
            and action.label.strip()
            and callable(action.run)
            and isinstance(action.icon, str)
        )
        if len(usable) != len(declared):
            logger.warning("Plugin %s declared unusable item actions", hit.plugin_id)
        return usable

    def run_item_action(
        self, hit: PluginHit, action: PluginAction, config: PluginConfig, dialogs: CommandDialogs
    ) -> str | None:
        """Run one of the item's own menu entries; it may show dialogs. Runs on a worker."""
        entry = self.entries[hit.plugin_id]
        with entry.lock:
            return action.run(hit.item, entry.context(config, dialogs=dialogs))

    def exclude(self, hit: PluginHit, config: PluginConfig, dialogs: CommandDialogs) -> bool:
        """Let the plugin exclude the item, and drop it at once; runs on a worker.

        The plugin may exclude more than this item, such as its whole folder; the
        refresh that follows removes those.
        """
        entry = self.entries[hit.plugin_id]
        with entry.lock:
            excluded = entry.plugin.exclude(hit.item, entry.context(config, dialogs=dialogs))
            if excluded:
                entry.drop(hit.item.key)
        return bool(excluded)

    def commands(self, plugin_id: str) -> tuple[PluginCommand, ...]:
        """The plugin's settings buttons; anything else it returns is ignored.

        The settings page paints these, so a plugin must not be able to break it.
        """
        try:
            declared = tuple(self.entries[plugin_id].plugin.commands())
        except PLUGIN_FAILURES:
            logger.exception("Plugin %s commands unavailable", plugin_id)
            return ()
        usable = tuple(
            command
            for command in declared
            if isinstance(command, PluginCommand)
            and isinstance(command.label, str)
            and command.label.strip()
            and callable(command.run)
            and (command.shown is None or callable(command.shown))
        )
        if len(usable) != len(declared):
            logger.warning("Plugin %s declared unusable settings buttons", plugin_id)
        return usable

    def command_shown(self, plugin_id: str, command: PluginCommand, config: PluginConfig) -> bool:
        """Whether the settings card shows `command` now; asked on the GUI thread.

        A command without `shown` always shows. A check that fails is logged and
        shows the button, so a broken plugin never hides how to set it up.
        """
        if command.shown is None:
            return True
        try:
            return bool(command.shown(self.entries[plugin_id].context(config)))
        except PLUGIN_FAILURES:
            logger.exception(
                "Plugin %s could not tell whether to show %s", plugin_id, command.label
            )
            return True

    def run_command(
        self,
        plugin_id: str,
        command: PluginCommand,
        config: PluginConfig,
        dialogs: CommandDialogs,
    ) -> str | None:
        """Run a settings button's command; it may show dialogs. Runs on a worker."""
        entry = self.entries[plugin_id]
        with entry.lock:
            message = command.run(entry.context(config, dialogs=dialogs))
            # Keep refreshes out until both the on-disk and in-memory listings are gone.
            if command.forgets_items:
                entry.forget()
        return message
