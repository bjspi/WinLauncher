"""About dialog: version, origin, license and where WinLauncher keeps its data."""

from __future__ import annotations

import platform
from html import escape
from pathlib import Path

import PySide6
from PySide6.QtCore import QUrl, qVersion
from PySide6.QtGui import QDesktopServices

from winlauncher import __version__
from winlauncher.crash_report import LOG_FILE
from winlauncher.platform.git import checkout_root, current_head, remote_url
from winlauncher.platform.shell import show_in_folder
from winlauncher.ui.info_dialog import InfoDialog
from winlauncher.ui.theme import app_icon

TAGLINE = "Fast local search for apps, files and folders on Windows."
ABOUT_WIDTH = 540  # Room for the runtime versions on one line.


def _source_line() -> str:
    root = checkout_root()
    if root is None:
        return "Installed package"
    head = current_head(root)
    revision = f" at {head[:10]}" if head else ""
    url = remote_url(root)
    if url and url.startswith("https://"):
        return f'Source checkout{revision} · <a href="{escape(url)}">{escape(url)}</a>'
    return f"Source checkout{revision} in {escape(str(root))}"


class AboutDialog(InfoDialog):
    def __init__(self, data_dir: Path, parent=None):
        super().__init__(
            f"WinLauncher {__version__}", TAGLINE, app_icon(), parent, width=ABOUT_WIDTH
        )
        self.setWindowTitle("About WinLauncher")
        self.data_dir = data_dir
        self.add_facts(
            [
                ("Source", _source_line()),
                ("Data folder", escape(str(data_dir))),
                (
                    "Runtime",
                    f"Python {platform.python_version()} · PySide6 {PySide6.__version__}"
                    f" · Qt {qVersion()}",
                ),
                ("License", "MIT, open source"),
            ]
        )
        self.add_helper("Open data folder", self.open_data_folder)
        self.add_helper("Show log file", self.show_log_file)
        self.add_button("Close", self.accept, primary=True)

    def open_data_folder(self) -> None:
        open_data_folder(self.data_dir)

    def show_log_file(self) -> None:
        show_log_file(self.data_dir)


def open_data_folder(data_dir: Path) -> None:
    """Explorer in the folder with the settings, the log and the catalog."""
    QDesktopServices.openUrl(QUrl.fromLocalFile(str(data_dir)))


def show_log_file(data_dir: Path) -> None:
    """Explorer with the current log selected, ready to attach to a bug report."""
    log = data_dir / LOG_FILE
    if not log.exists():
        open_data_folder(data_dir)
        return
    show_in_folder(log)
