"""WinLauncher's line icons, tinted for the active theme."""

from __future__ import annotations

from functools import cache
from pathlib import Path

from PySide6.QtCore import QByteArray, QRectF, Qt
from PySide6.QtGui import QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer

from winlauncher.ui.theme import colors

ICONS = Path(__file__).with_name("assets") / "icons"
ICON_TINT_PLACEHOLDER = "#000000"  # The stroke color the SVG files are drawn with.
ICON_SIZES = (16, 18, 20, 24, 32)


def line_icon(name: str, color: str | None = None, selected_color: str | None = None) -> QIcon:
    """A tinted line icon from `assets/icons`; `selected_color` tints the selected state.

    Without a color it takes the active theme's faint text color, as it is now:
    callers that keep the icon set it again when the theme changes.
    """
    color = color or colors().faint
    return _tinted_icon(name, color, selected_color or color)


@cache
def line_icon_names() -> frozenset[str]:
    """The names `line_icon` knows, such as "folder"."""
    return frozenset(path.stem for path in ICONS.glob("*.svg"))


@cache
def _tinted_icon(name: str, color: str, selected_color: str) -> QIcon:
    icon = QIcon()
    for mode, tint in ((QIcon.Mode.Normal, color), (QIcon.Mode.Selected, selected_color)):
        svg = (
            (ICONS / f"{name}.svg").read_text(encoding="utf-8").replace(ICON_TINT_PLACEHOLDER, tint)
        )
        renderer = QSvgRenderer(QByteArray(svg.encode()))
        for size in ICON_SIZES:
            pixmap = QPixmap(size * 2, size * 2)  # Sharp on high-DPI screens.
            pixmap.setDevicePixelRatio(2)
            pixmap.fill(Qt.GlobalColor.transparent)
            painter = QPainter(pixmap)
            renderer.render(painter, QRectF(0, 0, size, size))
            painter.end()
            icon.addPixmap(pixmap, mode)
    return icon
