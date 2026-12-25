"""The left side of the Settings dialog: brand, search, page list and links to its files."""

from __future__ import annotations

from collections.abc import Callable
from functools import partial
from pathlib import Path

from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QVBoxLayout

from winlauncher import __version__
from winlauncher.search.native_engine import ENGINE_VARIABLE, native_availability, requested_engine
from winlauncher.ui.about import open_data_folder, show_log_file
from winlauncher.ui.line_icons import line_icon
from winlauncher.ui.settings_navigation import SettingsNavigation
from winlauncher.ui.theme import app_icon

SIDEBAR_WIDTH = 228
BRAND_ICON_SIZE = 32


class SettingsSidebar(QFrame):
    def __init__(self, navigation: SettingsNavigation, data_dir: Path | None):
        """`data_dir` offers its folder and log file; None leaves them out."""
        super().__init__()
        self.setObjectName("sidebar")
        self.setFixedWidth(SIDEBAR_WIDTH)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 18, 12, 14)
        layout.setSpacing(14)
        layout.addLayout(_brand())
        layout.addWidget(navigation.search.field)
        layout.addWidget(navigation.list, 1)
        layout.addWidget(navigation.search.results, 1)
        if data_dir is not None:
            layout.addLayout(_file_links(data_dir))
        hint = QLabel("Changes are saved as you make them.")
        hint.setObjectName("sidebarHint")
        hint.setWordWrap(True)
        layout.addWidget(hint)


def _brand() -> QHBoxLayout:
    """The logo beside the name, version and search engine."""
    logo = QLabel()
    logo.setPixmap(app_icon().pixmap(BRAND_ICON_SIZE, BRAND_ICON_SIZE))
    product = QLabel("WinLauncher")
    product.setObjectName("brandName")
    version = QLabel(f"Version {__version__}")
    version.setObjectName("brandVersion")
    details = QHBoxLayout()
    details.setSpacing(6)
    details.addWidget(version)
    details.addWidget(engine_chip())
    details.addStretch(1)
    names = QVBoxLayout()
    names.setSpacing(0)
    names.addWidget(product)
    names.addLayout(details)
    brand = QHBoxLayout()
    brand.setContentsMargins(8, 0, 0, 0)
    brand.setSpacing(10)
    brand.addWidget(logo)
    brand.addLayout(names, 1)
    return brand


def _file_links(data_dir: Path) -> QVBoxLayout:
    links = QVBoxLayout()
    links.setSpacing(0)
    links.addWidget(
        _link(
            "folder",
            "Open settings folder",
            "The settings, the log and the catalog.",
            partial(open_data_folder, data_dir),
        )
    )
    links.addWidget(
        _link(
            "file",
            "Show log file",
            "The log in Explorer, to attach to a bug report.",
            partial(show_log_file, data_dir),
        )
    )
    return links


def _link(icon: str, text: str, tooltip: str, open_target: Callable[[], None]) -> QPushButton:
    button = QPushButton(line_icon(icon), text)
    button.setObjectName("sidebarLink")
    button.setAutoDefault(False)  # Like the buttons of the pages.
    button.setToolTip(tooltip)
    button.clicked.connect(lambda: open_target())
    return button


def engine_chip() -> QLabel:
    """Which engine searches: Rust, or Python with the reason in the tooltip."""
    try:
        python_requested = requested_engine() == "python"
    except ValueError:
        python_requested = False  # The search itself reports the invalid setting.
    availability = native_availability()
    rust = availability.module is not None and not python_requested
    chip = QLabel("Rust" if rust else "Python")
    chip.setObjectName("rustChip" if rust else "engineChip")
    chip.setToolTip(
        "Searches with the fast Rust engine."
        if rust
        else "Searches with the slower Python engine. "
        + (availability.reason or f"{ENGINE_VARIABLE}=python is set.")
    )
    chip.setAccessibleName(f"Search engine: {chip.text()}")
    return chip
