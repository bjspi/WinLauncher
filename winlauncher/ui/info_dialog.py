"""The dialog behind WinLauncher's messages, facts and small forms."""

from __future__ import annotations

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import (
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLayout,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from winlauncher.ui.theme import colors

INFO_ICON_SIZE = 40
INFO_DIALOG_WIDTH = 480
INFO_DIALOG_MARGIN = 24
INFO_HEADER_SPACING = 16  # Between the icon and the texts.
HERO_ICON_SIZE = 72  # A welcome's icon, centered above its texts.
# A dialog's buttons are at least this wide, so a short "OK" is still easy to hit.
DIALOG_BUTTON_MIN_WIDTH = 100


class _DialogButton(QPushButton):
    """A dialog's button: never narrower than `DIALOG_BUTTON_MIN_WIDTH`, nor than its text.

    A minimum width in the style sheet would become an explicit minimum, below the
    text's width, to which a crowded layout then squeezes a long label.
    """

    def sizeHint(self) -> QSize:
        hint = super().sizeHint()
        if self.objectName() != "linkButton":
            hint.setWidth(max(hint.width(), DIALOG_BUTTON_MIN_WIDTH))
        return hint


class InfoDialog(QDialog):
    """A small dialog with WinLauncher's look: header, cards of facts, a button bar.

    For status, information and message windows that a stock message box would
    render as a big system icon above a block of text. The body holds a 40 px
    icon, a heading and a text above any cards; the bar below carries the
    buttons, with link-style or plain helper buttons at its left.
    """

    def __init__(
        self,
        title: str,
        subtitle: str,
        icon: QIcon,
        parent: QWidget | None = None,
        *,
        width: int = INFO_DIALOG_WIDTH,
        hero: bool = False,
    ):
        """`hero` centers a large icon above the texts, for a welcome; otherwise the
        icon stands small beside them."""
        super().__init__(parent)
        self.setObjectName("infoDialog")
        self.setWindowTitle(title)
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        root.setSizeConstraint(QLayout.SizeConstraint.SetFixedSize)
        body = QWidget()
        body.setObjectName("infoBody")
        self._layout = QVBoxLayout(body)
        self._layout.setContentsMargins(INFO_DIALOG_MARGIN, 22, INFO_DIALOG_MARGIN, 20)
        self._layout.setSpacing(16)
        heading = QLabel(title)
        heading.setObjectName("heroTitle" if hero else "infoTitle")
        heading.setWordWrap(True)
        self.subtitle = QLabel(subtitle)
        self.subtitle.setObjectName("infoText")
        self.subtitle.setWordWrap(True)
        self.subtitle.setOpenExternalLinks(True)
        self.subtitle.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)
        # Wrapping labels beside the icon are narrower by it; centered ones are not.
        self._text_inset = 0 if hero else INFO_ICON_SIZE + INFO_HEADER_SPACING
        header = (_hero_header if hero else _side_header)(icon, heading, self.subtitle)
        self._layout.addLayout(header)
        # Wrapping labels get an explicit width: nested layouts misjudge their height otherwise.
        self._wrapped = [heading, self.subtitle]
        self._content: list[QWidget] = []
        root.addWidget(body)
        footer = QWidget()
        footer.setObjectName("infoFooter")
        self._buttons = QHBoxLayout(footer)
        self._buttons.setContentsMargins(INFO_DIALOG_MARGIN, 12, INFO_DIALOG_MARGIN, 12)
        self._buttons.setSpacing(8)
        self._buttons.addStretch(1)
        self._left = 0  # Helper buttons before the stretch.
        root.addWidget(footer)
        self.set_width(width)

    def set_width(self, width: int) -> None:
        """Fix the dialog, its texts and its content to `width`; the height follows."""
        self.content_width = width - 2 * INFO_DIALOG_MARGIN
        for label in self._wrapped:
            if label is not None:
                label.setFixedWidth(self.content_width - self._text_inset)
        for widget in self._content:
            widget.setFixedWidth(self.content_width)
        self.setFixedWidth(width)
        self.adjustSize()

    def add_facts(self, facts: list[tuple[str, str]]) -> QFrame:
        """A card of label/value rows; values are selectable rich text (links open)."""
        card = QFrame()
        card.setObjectName("factCard")
        grid = QGridLayout(card)
        grid.setContentsMargins(16, 12, 16, 12)
        grid.setHorizontalSpacing(18)
        grid.setVerticalSpacing(8)
        for row, (label, value) in enumerate(facts):
            name = QLabel(label)
            name.setObjectName("factLabel")
            grid.addWidget(name, row, 0, Qt.AlignmentFlag.AlignTop)
            text = QLabel(tint_links(value))
            text.setObjectName("factValue")
            text.setTextFormat(Qt.TextFormat.RichText)
            text.setOpenExternalLinks(True)
            text.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)
            text.setWordWrap(True)
            grid.addWidget(text, row, 1)
        grid.setColumnStretch(1, 1)
        self.add_widget(card)
        return card

    def add_widget(self, widget: QWidget) -> None:
        widget.setFixedWidth(self.content_width)  # The dialog is as wide as its content.
        self._content.append(widget)
        self._layout.addWidget(widget)

    def add_button(self, text: str, slot, *, primary: bool = False) -> QPushButton:
        """A button at the right of the bar; the primary one is filled and answers Enter."""
        button = self._button(text, slot)
        if primary:
            button.setObjectName("primary")
            button.setDefault(True)
        self._buttons.addWidget(button)
        return button

    def add_helper(self, text: str, slot, *, link: bool = False) -> QPushButton:
        """A button at the left of the bar, such as "Open data folder" or a details toggle."""
        button = self._button(text, slot)
        if link:
            button.setObjectName("linkButton")
        self._buttons.insertWidget(self._left, button)
        self._left += 1
        return button

    @staticmethod
    def _button(text: str, slot) -> QPushButton:
        button = _DialogButton(text)
        button.clicked.connect(slot)
        # Only the primary button is the default, however the focus moves.
        button.setAutoDefault(False)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        return button

    def finish(self) -> None:
        """Fit the height to the wrapped text."""
        self.adjustSize()

    def exec(self) -> int:
        self.finish()
        return super().exec()


def _side_header(icon: QIcon, heading: QLabel, subtitle: QLabel) -> QHBoxLayout:
    """A small icon at the left, the heading and the text beside it."""
    header = QHBoxLayout()
    header.setSpacing(INFO_HEADER_SPACING)
    logo = QLabel()
    logo.setFixedSize(INFO_ICON_SIZE, INFO_ICON_SIZE)
    logo.setPixmap(icon.pixmap(INFO_ICON_SIZE, INFO_ICON_SIZE))
    header.addWidget(logo, 0, Qt.AlignmentFlag.AlignTop)
    texts = QVBoxLayout()
    texts.setSpacing(6)
    texts.addWidget(heading)
    texts.addWidget(subtitle)
    texts.addStretch(1)
    header.addLayout(texts, 1)
    return header


def _hero_header(icon: QIcon, heading: QLabel, subtitle: QLabel) -> QVBoxLayout:
    """A large icon centered above the centered heading and text."""
    header = QVBoxLayout()
    header.setSpacing(8)
    logo = QLabel()
    logo.setFixedSize(HERO_ICON_SIZE, HERO_ICON_SIZE)
    logo.setPixmap(icon.pixmap(HERO_ICON_SIZE, HERO_ICON_SIZE))
    header.addWidget(logo, 0, Qt.AlignmentFlag.AlignHCenter)
    header.addSpacing(4)
    for label in (heading, subtitle):
        label.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        header.addWidget(label, 0, Qt.AlignmentFlag.AlignHCenter)
    return header


def tint_links(text: str) -> str:
    """Links in the accent color; Qt's default link blue is unreadable on the dark theme."""
    return text.replace("<a ", f'<a style="color: {colors().accent}; text-decoration: none;" ')
