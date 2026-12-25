"""A window's size as the user left it, kept from one opening to the next."""

from __future__ import annotations

import json
import logging
from pathlib import Path

from PySide6.QtCore import QSize
from PySide6.QtWidgets import QWidget

logger = logging.getLogger(__name__)

SCREEN_MARGIN = 40  # Kept free beside and below the window.


class RememberedSize:
    """The size of one window, in a file of its own.

    It is no setting, so it is written when the window closes, like the launcher
    bar's width.
    """

    def __init__(self, path: Path | None, default: QSize):
        """`default` applies until the user resizes the window; without `path`, always."""
        self.path = path
        self.default = default
        self._opened = QSize()

    def restore(self, window: QWidget) -> None:
        """Give `window` its size, never larger than the screen leaves room for.

        After a taller monitor the remembered size stays as it is: only the user
        changes it.
        """
        size = self._stored() or self.default
        if (screen := window.screen()) is not None:
            size = size.boundedTo(
                screen.availableGeometry().size() - QSize(SCREEN_MARGIN, SCREEN_MARGIN)
            )
        window.resize(size)
        self._opened = window.size()

    def remember(self, window: QWidget) -> None:
        """Keep the size of the closing `window` if the user changed it."""
        if self.path is None or window.size() == self._opened:
            return
        size = {"width": window.width(), "height": window.height()}
        try:
            self.path.write_text(json.dumps(size), encoding="utf-8")
        except OSError as exc:
            logger.warning("Window size could not be saved: %s", exc)

    def _stored(self) -> QSize | None:
        if self.path is None or not self.path.is_file():
            return None
        try:
            stored = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            logger.warning("Window size could not be read: %s", exc)
            return None
        if not isinstance(stored, dict):
            return None
        width, height = stored.get("width"), stored.get("height")
        if not all(type(value) is int and value > 0 for value in (width, height)):
            return None
        return QSize(width, height)
