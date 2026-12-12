"""Update notifications, confirmation dialogs and restart offers."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from winlauncher import __version__
from winlauncher.install import mark_reinstall_pending
from winlauncher.platform.git import release_changes
from winlauncher.releases import Release, install_command
from winlauncher.ui import messages
from winlauncher.ui.dialogs import run_modal
from winlauncher.ui.status import StatusBoard
from winlauncher.ui.tray import TrayMenu
from winlauncher.ui.update_dialog import UpdateCommandDialog
from winlauncher.ui.updater import ReleaseUpdater
from winlauncher.ui.window import LauncherWindow


class ReleaseUpdates:
    def __init__(
        self,
        updater: ReleaseUpdater,
        window: LauncherWindow,
        tray: TrayMenu,
        status: StatusBoard,
        data_dir: Path,
        restart: Callable[[], None],
    ):
        self.updater, self.window, self.tray = updater, window, tray
        self.status, self.data_dir, self.restart = status, data_dir, restart
        self.update_check_requested = False  # The user asked; report the answer.
        self.update_release: Release | None = None  # The release the running update installs.
        self.updater.checked.connect(self._update_checked)
        self.updater.availability_changed.connect(self._update_available)
        self.updater.update_finished.connect(self._update_finished)

    def check_for_updates(self) -> None:
        if self.updater.updating:
            return
        if not self.updater.supported:
            messages.message(
                self.window,
                "Git not found",
                "WinLauncher looks for new releases with git. Install git to get update notices.",
                messages.WARNING,
            )
            return
        self.update_check_requested = True
        self.status.set_activity("Checking for updates…")
        self.updater.check_now()

    def _update_checked(self, reachable: bool) -> None:
        if not self.update_check_requested:
            return
        self.update_check_requested = False
        self.status.set_activity("")
        if not reachable:
            messages.message(
                self.window,
                "Update check failed",
                "The release list could not be loaded. Try again later.",
                messages.WARNING,
            )
        elif self.updater.latest is None:
            messages.message(
                self.window,
                "WinLauncher is up to date",
                f"You are running the newest release, {__version__}.",
                messages.SUCCESS,
            )
        else:
            self.offer_update(self.updater.latest)

    def offer_update(self, release: Release) -> None:
        """A checkout updates itself; other installations get the command to run."""
        if not self.updater.can_apply:
            dialog = UpdateCommandDialog(
                release, install_command(self.updater.installation, release), self.window
            )
            run_modal(dialog)
            dialog.deleteLater()
            return
        root = self.updater.root
        answer = messages.show_message(
            self.window,
            f"WinLauncher {release.version} is available",
            f"You are running {__version__}. Update now? A restart finishes the update.",
            [("Cancel", messages.SECONDARY), ("Update", messages.PRIMARY)],
            messages.UPDATE,
            details=lambda: release_changes(root, release.tag) or "No changes to show.",
            details_labels=("Show changes", "Hide changes"),
            window_title="Update WinLauncher",
        )
        if answer == "Update":
            self._start_update(release, forced=False)

    def _start_update(self, release: Release, *, forced: bool) -> None:
        self.update_release = release
        self.status.set_activity("Updating WinLauncher…")
        if forced:
            self.updater.force_apply()
        else:
            self.updater.apply()

    def _update_available(self, _available: bool) -> None:
        latest = self.updater.latest
        self.tray.set_update_version(latest.version if latest else None)
        if latest is not None and not self.update_check_requested:
            self.tray.icon.showMessage(
                "WinLauncher",
                f"WinLauncher {latest.version} is available. "
                f"Choose “Update to {latest.version}” in the tray menu to install it.",
            )

    def _update_finished(self, succeeded: bool, changed: bool, output: str) -> None:
        self.status.set_activity("")
        release, forced = self.update_release, self.updater.forced
        version = release.version if release else "the new release"
        if not succeeded:
            self._update_failed(release, version, output or "No output from git.", forced=forced)
            return
        set_aside = "Local changes were set aside (git stash). " if forced else ""
        if not changed:
            messages.message(
                self.window,
                "WinLauncher is up to date",
                f"It already runs {version}. {set_aside}".strip(),
                messages.SUCCESS,
            )
            return
        # The new release's packages, including its Rust engine, install at the next start.
        mark_reinstall_pending(self.data_dir)
        restart = messages.show_message(
            self.window,
            f"Updated to {version}",
            f"{set_aside}WinLauncher finishes the update when it starts again. Restart now?",
            [("Later", messages.SECONDARY), ("Restart now", messages.PRIMARY)],
            messages.SUCCESS,
            window_title="Update WinLauncher",
        )
        if restart == "Restart now":
            self.restart()

    def _update_failed(
        self, release: Release | None, version: str, output: str, *, forced: bool
    ) -> None:
        """Explain the failure; git's output stays behind Details. Offer a forced update once."""
        offer_force = not forced and release is not None
        buttons = [("Close", messages.SECONDARY)]
        if offer_force:
            buttons.append(("Force update…", messages.DANGER))
        answer = messages.show_message(
            self.window,
            "Update failed",
            f"The update to {version} could not be installed, usually because files in the "
            "WinLauncher folder were changed locally.",
            buttons,
            messages.ERROR,
            details=output,
            window_title="Update WinLauncher",
        )
        if answer != "Force update…" or release is None:
            return
        if messages.ask(
            self.window,
            f"Force the update to {version}?",
            "Local changes to WinLauncher's files are kept aside (git stash) and can be "
            "restored from there; your settings are not affected.",
            "Force update",
            kind=messages.WARNING,
        ):
            self._start_update(release, forced=True)
