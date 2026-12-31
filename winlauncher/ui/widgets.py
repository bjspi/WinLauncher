"""Building blocks of WinLauncher's settings look: line icons, switches, cards and rows.

The search bar has its own painter; these pieces serve dialogs and menus, so they
share one visual language: white cards on a soft gray canvas, one accent color,
and quiet descriptions under every setting.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from PySide6.QtCore import (
    Property,
    QEasingCurve,
    QPoint,
    QPointF,
    QPropertyAnimation,
    QRect,
    QRectF,
    QRegularExpression,
    QSize,
    Qt,
    QTimer,
)
from PySide6.QtGui import (
    QColor,
    QHideEvent,
    QIcon,
    QIntValidator,
    QPainter,
    QPen,
    QRegularExpressionValidator,
    QResizeEvent,
    QShowEvent,
)
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLayout,
    QLayoutItem,
    QLineEdit,
    QListView,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QStyledItemDelegate,
    QVBoxLayout,
    QWidget,
)

from winlauncher.ui.theme import colors

KEY_SPACING = 4
LARGE_KEY_SPACING = 6
NUMBER_FIELD_WIDTH = 88

SWITCH_SIZE = QSize(38, 22)
SWITCH_KNOB_MARGIN = 3  # Between the knob and the track's edge.
SWITCH_ANIMATION_MS = 140
SPINNER_SIZE = 16
SPINNER_LINE_WIDTH = 2.0
SPINNER_ARC_DEGREES = 270
SPINNER_FRAME_MS = 16  # About 60 frames a second.
SPINNER_STEP_DEGREES = 6  # One turn a second.
QT_ARC_UNITS = 16  # QPainter measures arcs in sixteenths of a degree.
CARD_PADDING = 16
ROW_SPACING = 16  # Between a row's text and its control.
BUTTON_SPACING = 8  # Between the buttons of a row of them.
ENTRY_ICON_SIZE = QSize(28, 28)
HEADER_ICON_SIZE = 28  # The icon before a plugin card's title.
ENTRY_ROW_HEIGHT = 44  # Two lines, such as a name and its state.
# Room for a plugin's name and version; wider when the row has room, longer text is cut short.
ENTRY_TILE_MIN_WIDTH = 180
ENTRY_TILE_SPACING = 2  # Around each tile, so selected ones stay apart.


def key_caps(*combinations: tuple[str, ...], large: bool = False) -> QWidget:
    """Key caps for one or more key combinations, separated by "or".

    Large ones introduce a shortcut, as on the first start; small ones list them.
    """
    spacing = LARGE_KEY_SPACING if large else KEY_SPACING
    keys = QWidget()
    # Small ones list shortcuts beside their action: in a narrow window a combination
    # wraps onto the next line as a whole, its "or" leading it.
    layout = FlowLayout(keys, spacing) if not large else QHBoxLayout(keys)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(spacing)
    for index, combination in enumerate(combinations):
        group = QWidget()
        caps = QHBoxLayout(group)
        caps.setContentsMargins(0, 0, 0, 0)
        caps.setSpacing(spacing)
        if index:
            separator = QLabel("or")
            separator.setObjectName("keysOr" if large else "unit")
            caps.addWidget(separator)
        for key in combination:
            cap = QLabel(key)
            cap.setObjectName("kbdLarge" if large else "kbd")
            caps.addWidget(cap)
        layout.addWidget(group)
    return keys


class ToggleSwitch(QCheckBox):
    """A checkbox drawn as an animated on/off switch; it keeps QCheckBox's API.

    The label belongs to the setting row beside it, so the switch draws no text;
    give it an accessible name instead.
    """

    def __init__(
        self, accessible_name: str = "", *, checked: bool = False, parent: QWidget | None = None
    ):
        super().__init__(parent)
        self.setAccessibleName(accessible_name)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedSize(SWITCH_SIZE)
        self._position = 0.0  # 0 is off, 1 is on; animated in between.
        self._animation = QPropertyAnimation(self, b"position", self)
        self._animation.setDuration(SWITCH_ANIMATION_MS)
        self._animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.setChecked(checked)
        self.toggled.connect(self._animate)

    def _get_position(self) -> float:
        return self._position

    def _set_position(self, value: float) -> None:
        self._position = value
        self.update()

    position = Property(float, _get_position, _set_position)

    def setChecked(self, checked: bool) -> None:  # noqa: N802 - Qt override.
        super().setChecked(checked)
        if not self.isVisible() or self.signalsBlocked():
            self._animation.stop()
            # Loading a visible form blocks signals, including the one that
            # normally starts our animation. Snap to the loaded state instead.
            self._set_position(1.0 if checked else 0.0)

    def _animate(self, checked: bool) -> None:
        if not self.isVisible():
            self._position = 1.0 if checked else 0.0
            return
        self._animation.stop()
        self._animation.setStartValue(self._position)
        self._animation.setEndValue(1.0 if checked else 0.0)
        self._animation.start()

    def hitButton(self, position) -> bool:  # noqa: N802 - Qt override.
        return self.rect().contains(position)

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt override.
        return SWITCH_SIZE

    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt override.
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        track = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        radius = track.height() / 2
        off, on = QColor(colors().switch_off), QColor(colors().accent)
        mixed = QColor(
            *(
                round(a + (b - a) * self._position)
                for a, b in zip(off.getRgb()[:3], on.getRgb()[:3], strict=True)
            )
        )
        if not self.isEnabled():
            mixed.setAlpha(110)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(mixed)
        painter.drawRoundedRect(track, radius, radius)
        if self.hasFocus():
            painter.setPen(QColor(colors().accent_strong))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(track, radius, radius)
        knob = track.height() - 2 * SWITCH_KNOB_MARGIN
        travel = track.width() - knob - 2 * SWITCH_KNOB_MARGIN
        center = QPointF(
            track.left() + SWITCH_KNOB_MARGIN + knob / 2 + travel * self._position,
            track.center().y(),
        )
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(colors().on_accent))
        painter.drawEllipse(center, knob / 2, knob / 2)


class Spinner(QWidget):
    """A small turning arc for work running in the background; it turns only while shown."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setFixedSize(SPINNER_SIZE, SPINNER_SIZE)
        self._angle = 0
        self._timer = QTimer(self)
        self._timer.setInterval(SPINNER_FRAME_MS)
        self._timer.timeout.connect(self._turn)

    def showEvent(self, event: QShowEvent) -> None:  # noqa: N802 - Qt override.
        super().showEvent(event)
        self._timer.start()

    def hideEvent(self, event: QHideEvent) -> None:  # noqa: N802 - Qt override.
        self._timer.stop()
        super().hideEvent(event)

    def _turn(self) -> None:
        self._angle = (self._angle + SPINNER_STEP_DEGREES) % 360
        self.update()

    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt override.
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        pen = QPen(QColor(colors().accent), SPINNER_LINE_WIDTH)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        inset = SPINNER_LINE_WIDTH
        arc = QRectF(self.rect()).adjusted(inset, inset, -inset, -inset)
        painter.drawArc(arc, -self._angle * QT_ARC_UNITS, SPINNER_ARC_DEGREES * QT_ARC_UNITS)


class PageHeader(QWidget):
    """A page's title and a one-line explanation."""

    def __init__(self, title: str, subtitle: str, parent: QWidget | None = None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 4)
        layout.setSpacing(2)
        heading = QLabel(title)
        heading.setObjectName("pageTitle")
        explanation = QLabel(subtitle)
        explanation.setObjectName("pageSubtitle")
        explanation.setWordWrap(True)
        layout.addWidget(heading)
        layout.addWidget(explanation)


@dataclass(frozen=True)
class CardRow:
    """What a card's row says, so Settings can search it, and the row itself."""

    title: str
    description: str
    search_words: tuple[str, ...]
    widget: QWidget


class Card(QFrame):
    """A rounded group of settings; rows are separated by hairlines.

    `add_row` puts a control beside its title and description; `add_block` puts
    a larger widget, such as a list or an editor, below them. A `note` below the
    texts or the larger widget says what is wrong with the edit.

    `search_words` are other words people look for the setting by, also in other
    languages: hotkey or Tastenkürzel for a shortcut. They are never shown.
    """

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("card")
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(CARD_PADDING, 6, CARD_PADDING, 6)
        self._layout.setSpacing(0)
        self.rows: list[CardRow] = []
        self.heading = ""  # The header's title, once `add_header` added one.

    def add_row(
        self,
        title: str,
        description: str,
        control: QWidget,
        note: QLabel | None = None,
        *,
        search_words: tuple[str, ...] = (),
    ) -> QWidget:
        row = QWidget()
        layout = QHBoxLayout(row)
        layout.setContentsMargins(0, 10, 0, 10)
        layout.setSpacing(ROW_SPACING)
        texts = _texts(title, description)
        if note is not None:
            texts.addWidget(note)
        layout.addLayout(texts, 1)
        layout.addWidget(control, 0, Qt.AlignmentFlag.AlignVCenter)
        self._append(row)
        self.rows.append(CardRow(title, description, search_words, row))
        return row

    def add_block(
        self,
        title: str,
        description: str,
        content: QWidget,
        note: QLabel | None = None,
        *,
        search_words: tuple[str, ...] = (),
    ) -> QWidget:
        block = QWidget()
        layout = QVBoxLayout(block)
        layout.setContentsMargins(0, 12, 0, 12)
        layout.setSpacing(8)
        if title or description:
            layout.addLayout(_texts(title, description))
        layout.addWidget(content)
        if note is not None:
            layout.addWidget(note)
        self._append(block)
        self.rows.append(CardRow(title, description, search_words, block))
        return block

    def add_header(self, icon: QIcon, title: str, description: str, control: QWidget) -> None:
        """The first row of a card: icon, texts, then `control`.

        The rows added after it are the card's details; `show_details` shows or
        hides them.
        """
        header = QWidget()
        layout = QHBoxLayout(header)
        layout.setContentsMargins(0, 10, 0, 10)
        layout.setSpacing(ROW_SPACING)
        picture = QLabel()
        picture.setPixmap(icon.pixmap(HEADER_ICON_SIZE, HEADER_ICON_SIZE))
        layout.addWidget(picture, 0, Qt.AlignmentFlag.AlignVCenter)
        layout.addLayout(_texts(title, description), 1)
        layout.addWidget(control, 0, Qt.AlignmentFlag.AlignVCenter)
        self._append(header)
        self.rows.append(CardRow(title, description, (), header))
        self.heading = title  # Names the card's details, such as in a search result.

    def show_details(self, visible: bool) -> None:
        """Show or hide every row below the header."""
        for index in range(1, self._layout.count()):
            self._layout.itemAt(index).widget().setVisible(visible)

    def _append(self, widget: QWidget) -> None:
        if self._layout.count():
            divider = QFrame()
            divider.setObjectName("rowDivider")
            divider.setFixedHeight(1)
            self._layout.addWidget(divider)
        self._layout.addWidget(widget)


class _TileDelegate(QStyledItemDelegate):
    """Gives every tile the width its grid chose, so the tiles fill each row."""

    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.width = ENTRY_TILE_MIN_WIDTH

    def sizeHint(self, option, index) -> QSize:  # noqa: N802 - Qt override.
        return QSize(self.width, ENTRY_ROW_HEIGHT)


class EntryTiles(QListWidget):
    """Two-line entries with an icon, such as plugins, as tiles that wrap into rows.

    Side by side they take far less room than a list of the same entries. As many
    tiles as fit their minimum width share a row and stretch to fill it. The
    widget is as tall as its rows, so it never scrolls; the rows are known only
    once Qt has laid out the tiles for the current width, which `updateGeometries`
    follows.
    """

    def __init__(self, accessible_name: str, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("itemList")
        self.setAccessibleName(accessible_name)
        self.setIconSize(ENTRY_ICON_SIZE)
        self.setViewMode(QListView.ViewMode.ListMode)  # The text beside the icon.
        self.setFlow(QListView.Flow.LeftToRight)
        self.setWrapping(True)
        self.setResizeMode(QListView.ResizeMode.Adjust)
        self.setMovement(QListView.Movement.Static)
        self.setUniformItemSizes(True)
        self.setSpacing(ENTRY_TILE_SPACING)
        self.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        # Sized by the delegate, not by item size hints: changing those would
        # report a data change, which Settings takes for an edit.
        self.tiles = _TileDelegate(self)
        self.setItemDelegate(self.tiles)
        self._fit_height()

    def add_entry(self, icon: QIcon, text: str, tooltip: str = "") -> None:
        item = QListWidgetItem(icon, text)
        item.setToolTip(tooltip)
        self.addItem(item)

    def resizeEvent(self, event: QResizeEvent) -> None:  # noqa: N802 - Qt override.
        """Share each row's width among as many tiles as fit their minimum width."""
        room = event.size().width() - 2 * self.frameWidth() - ENTRY_TILE_SPACING
        cell = ENTRY_TILE_MIN_WIDTH + 2 * ENTRY_TILE_SPACING
        columns = max(1, room // cell)
        width = max(ENTRY_TILE_MIN_WIDTH, room // columns - 2 * ENTRY_TILE_SPACING)
        if width != self.tiles.width:
            self.tiles.width = width
            self.scheduleDelayedItemsLayout()
        super().resizeEvent(event)

    def updateGeometries(self) -> None:  # noqa: N802 - Qt override.
        super().updateGeometries()
        self._fit_height()

    def _fit_height(self) -> None:
        """Room for every row of tiles; an empty grid keeps the height of one."""
        content = (
            self.contentsSize().height()
            if self.count()
            else ENTRY_ROW_HEIGHT + 2 * ENTRY_TILE_SPACING
        )
        self.setFixedHeight(content + 2 * self.frameWidth())


def section_title(text: str) -> QLabel:
    """A small heading above a card."""
    label = QLabel(text)
    label.setObjectName("cardTitle")
    return label


def _texts(title: str, description: str) -> QVBoxLayout:
    layout = QVBoxLayout()
    layout.setSpacing(2)
    if title:
        heading = QLabel(title)
        heading.setObjectName("rowTitle")
        heading.setWordWrap(True)  # A long title wraps in a narrow window.
        layout.addWidget(heading)
    if description:
        detail = QLabel(description)
        detail.setObjectName("rowDescription")
        detail.setWordWrap(True)
        layout.addWidget(detail)
    return layout


class NumberField(QLineEdit):
    """A number within `bounds`; arrow keys and the wheel change it by `step`.

    Whole by default; with `decimals` a float, typed with a point or a comma.
    Not a `QSpinBox`: Qt 6.12 collapses the text area of style-sheet spin boxes
    without buttons, which leaves them empty and impossible to type into.
    """

    def __init__(
        self,
        bounds: tuple[int, int],
        value: float,
        unit: str = "",
        *,
        decimals: int = 0,
        step: int = 1,
    ):
        super().__init__()
        self.bounds = bounds
        self.step = step
        self.decimals = decimals
        if decimals:
            pattern = QRegularExpression(rf"\d*([.,]\d{{0,{decimals}}})?")
            self.setValidator(QRegularExpressionValidator(pattern, self))
        else:
            self.setValidator(QIntValidator(*bounds, self))
        self.setValue(value)
        unit_text = f" {unit}" if unit else ""
        self.setToolTip(f"{bounds[0]}–{bounds[1]}{unit_text}; type a value or use the arrow keys")

    def value(self) -> float:
        """The typed number clamped to `bounds`; the last valid value while empty."""
        if self.decimals:
            try:
                number = round(float(self.text().replace(",", ".")), self.decimals)
            except ValueError:
                return self._last_valid
        else:
            # As the validator reads it, which lets digits be grouped, as in 350.000.
            number, valid = self.locale().toInt(self.text())
            if not valid:
                return self._last_valid
        return min(max(number, self.bounds[0]), self.bounds[1])

    def setValue(self, value: float) -> None:  # noqa: N802 - mirrors QSpinBox.
        value = min(max(value, self.bounds[0]), self.bounds[1])
        self._last_valid = round(float(value), self.decimals) if self.decimals else value
        self.setText(f"{self._last_valid:g}" if self.decimals else str(value))

    def keyPressEvent(self, event) -> None:  # noqa: N802 - Qt override.
        steps = {Qt.Key.Key_Up: 1, Qt.Key.Key_Down: -1}.get(event.key())
        if steps is None:
            super().keyPressEvent(event)
        else:
            self.setValue(self.value() + steps * self.step)

    def wheelEvent(self, event) -> None:  # noqa: N802 - Qt override.
        if self.hasFocus() and event.angleDelta().y():
            up = event.angleDelta().y() > 0
            self.setValue(self.value() + (self.step if up else -self.step))
        else:
            super().wheelEvent(event)


def number_field(
    accessible_name: str,
    bounds: tuple[int, int],
    value: float,
    unit: str = "",
    *,
    decimals: int = 0,
    step: int = 1,
) -> NumberField:
    """A number field as wide as the others in Settings, its digits at the right."""
    field = NumberField(bounds, value, unit, decimals=decimals, step=step)
    field.setAccessibleName(accessible_name)
    field.setFixedWidth(NUMBER_FIELD_WIDTH)
    field.setAlignment(Qt.AlignmentFlag.AlignRight)
    return field


def choice_box(
    accessible_name: str, choices: Iterable[tuple[str, object]], chosen: object = None
) -> QComboBox:
    """A box offering labels with a value each; `currentData` is the chosen value."""
    box = QComboBox()
    box.setAccessibleName(accessible_name)
    for label, value in choices:
        box.addItem(label, value)
    box.setCurrentIndex(max(0, box.findData(chosen)))
    return box


def breakable_path(path: object) -> str:
    """`path` for a label that wraps: a long path then breaks after a backslash.

    Qt wraps only at spaces and hyphens, so a long path would otherwise widen the
    whole page. The zero-width spaces are invisible.
    """
    return str(path).replace("\\", "\\\u200b")


class ButtonRow(QWidget):
    """Buttons side by side that wrap onto further lines when the row is too narrow."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.flow = FlowLayout(self, BUTTON_SPACING)

    def add(self, button: QPushButton) -> QPushButton:
        self.flow.addWidget(button)
        return button


class FlowLayout(QLayout):
    """Lays widgets out left to right, starting a new line where the next one does not fit."""

    def __init__(self, parent: QWidget | None = None, spacing: int = BUTTON_SPACING):
        super().__init__(parent)
        self.setContentsMargins(0, 0, 0, 0)
        self.setSpacing(spacing)
        self._items: list[QLayoutItem] = []

    def addItem(self, item: QLayoutItem) -> None:
        self._items.append(item)

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index: int) -> QLayoutItem | None:
        return self._items[index] if 0 <= index < len(self._items) else None

    def takeAt(self, index: int) -> QLayoutItem | None:
        return self._items.pop(index) if 0 <= index < len(self._items) else None

    def expandingDirections(self) -> Qt.Orientation:
        return Qt.Orientation(0)

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        return self._arrange(QRect(0, 0, width, 0), move=False)

    def setGeometry(self, rect: QRect) -> None:
        super().setGeometry(rect)
        self._arrange(rect, move=True)

    def sizeHint(self) -> QSize:
        """Everything on one line."""
        visible = [item.sizeHint() for item in self._items if not item.isEmpty()]
        if not visible:
            return QSize(0, 0)
        width = sum(size.width() for size in visible) + self.spacing() * (len(visible) - 1)
        return QSize(width, max(size.height() for size in visible))

    def minimumSize(self) -> QSize:
        """The widest item: wider rows wrap."""
        size = QSize(0, 0)
        for item in self._items:
            if not item.isEmpty():
                size = size.expandedTo(item.minimumSize())
        return size

    def _arrange(self, rect: QRect, *, move: bool) -> int:
        """Place the items within `rect`, or only measure; the height they take."""
        x, y, line_height = rect.x(), rect.y(), 0
        for item in self._items:
            if item.isEmpty():
                continue
            size = item.sizeHint()
            if x > rect.x() and x + size.width() > rect.right() + 1:
                x, y, line_height = rect.x(), y + line_height + self.spacing(), 0
            if move:
                item.setGeometry(QRect(QPoint(x, y), size))
            x += size.width() + self.spacing()
            line_height = max(line_height, size.height())
        return y + line_height - rect.y()
