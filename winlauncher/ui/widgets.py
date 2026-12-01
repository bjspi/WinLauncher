"""Building blocks of WinLauncher's settings look: line icons, switches, cards and rows.

The search bar has its own painter; these pieces serve dialogs and menus, so they
share one visual language: white cards on a soft gray canvas, one accent color,
and quiet descriptions under every setting.
"""

from __future__ import annotations

from functools import cache
from pathlib import Path

from PySide6.QtCore import (
    Property,
    QByteArray,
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
    QPixmap,
    QRegularExpressionValidator,
    QResizeEvent,
    QShowEvent,
)
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QFileDialog,
    QFrame,
    QGridLayout,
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

from winlauncher.ui.dialogs import run_modal
from winlauncher.ui.theme import colors

KEY_SPACING = 4
LARGE_KEY_SPACING = 6
NUMBER_FIELD_WIDTH = 88
ICONS = Path(__file__).with_name("assets") / "icons"
ICON_TINT_PLACEHOLDER = "#000000"  # The stroke color the SVG files are drawn with.
ICON_SIZES = (16, 18, 20, 24, 32)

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
INFO_ICON_SIZE = 40
INFO_DIALOG_WIDTH = 480
INFO_DIALOG_MARGIN = 24
INFO_HEADER_SPACING = 16  # Between the icon and the texts.
HERO_ICON_SIZE = 72  # A welcome's icon, centered above its texts.
ROW_SPACING = 16  # Between a row's text and its control.
BUTTON_SPACING = 8  # Between the buttons of a row of them.
# A dialog's buttons are at least this wide, so a short "OK" is still easy to hit.
DIALOG_BUTTON_MIN_WIDTH = 100
ENTRY_ICON_SIZE = QSize(28, 28)
HEADER_ICON_SIZE = 28  # The icon before a plugin card's title.
ENTRY_ROW_HEIGHT = 44  # Two lines, such as a name and its state.
# Room for a plugin's name and version; wider when the row has room, longer text is cut short.
ENTRY_TILE_MIN_WIDTH = 180
ENTRY_TILE_SPACING = 2  # Around each tile, so selected ones stay apart.


def pick_path(parent: QWidget, title: str, filters: str | None = None) -> Path | None:
    """A file matching `filters`, or a folder without them; None if cancelled.

    The picker is modal only to `parent`'s window. QFileDialog's static functions
    make it modal to the whole application, which blocks the search bar, so Quick
    Switch could not search for the file while the picker is open.
    """
    dialog = QFileDialog(parent, title)
    if filters is None:
        dialog.setFileMode(QFileDialog.FileMode.Directory)
        dialog.setOption(QFileDialog.Option.ShowDirsOnly)
    else:
        dialog.setFileMode(QFileDialog.FileMode.ExistingFile)
        dialog.setNameFilters(filters.split(";;"))
    chosen = dialog.selectedFiles() if run_modal(dialog) else []
    dialog.deleteLater()
    return Path(chosen[0]) if chosen else None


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


def pick_save_path(parent: QWidget, title: str, name: str, filters: str) -> Path | None:
    """Where to save a new file, suggesting `name`; None if cancelled. Modal like `pick_path`."""
    dialog = QFileDialog(parent, title)
    dialog.setAcceptMode(QFileDialog.AcceptMode.AcceptSave)
    dialog.setNameFilters(filters.split(";;"))
    dialog.selectFile(name)
    chosen = dialog.selectedFiles() if run_modal(dialog) else []
    dialog.deleteLater()
    return Path(chosen[0]) if chosen else None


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


class ToggleSwitch(QCheckBox):
    """A checkbox drawn as an animated on/off switch; it keeps QCheckBox's API.

    The label belongs to the setting row beside it, so the switch draws no text;
    give it an accessible name instead.
    """

    def __init__(self, accessible_name: str = "", parent: QWidget | None = None):
        super().__init__(parent)
        self.setAccessibleName(accessible_name)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedSize(SWITCH_SIZE)
        self._position = 0.0  # 0 is off, 1 is on; animated in between.
        self._animation = QPropertyAnimation(self, b"position", self)
        self._animation.setDuration(SWITCH_ANIMATION_MS)
        self._animation.setEasingCurve(QEasingCurve.Type.OutCubic)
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


class Card(QFrame):
    """A rounded group of settings; rows are separated by hairlines.

    `add_row` puts a control beside its title and description; `add_block` puts
    a larger widget, such as a list or an editor, below them. `rows` keeps each
    row's title, description and widget, so Settings can search them.
    """

    def __init__(self, title: str = "", parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("card")
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(CARD_PADDING, 6, CARD_PADDING, 6)
        self._layout.setSpacing(0)
        self.title = title
        self.rows: list[tuple[str, str, QWidget]] = []
        self.heading = ""  # The header's title, once `add_header` added one.

    def add_row(self, title: str, description: str, control: QWidget) -> QWidget:
        row = QWidget()
        layout = QHBoxLayout(row)
        layout.setContentsMargins(0, 10, 0, 10)
        layout.setSpacing(ROW_SPACING)
        layout.addLayout(_texts(title, description), 1)
        layout.addWidget(control, 0, Qt.AlignmentFlag.AlignVCenter)
        self._append(row)
        self.rows.append((title, description, row))
        return row

    def add_block(self, title: str, description: str, content: QWidget) -> QWidget:
        block = QWidget()
        layout = QVBoxLayout(block)
        layout.setContentsMargins(0, 12, 0, 12)
        layout.setSpacing(8)
        if title or description:
            layout.addLayout(_texts(title, description))
        layout.addWidget(content)
        self._append(block)
        self.rows.append((title, description, block))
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
        self.rows.append((title, description, header))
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
    """A number within `bounds`; arrow keys and the wheel step by one.

    Whole by default; with `decimals` a float, typed with a point or a comma.
    Not a `QSpinBox`: Qt 6.12 collapses the text area of style-sheet spin boxes
    without buttons, which leaves them empty and impossible to type into.
    """

    def __init__(self, bounds: tuple[int, int], value: float, unit: str = "", *, decimals: int = 0):
        super().__init__()
        self.bounds = bounds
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
        try:
            if self.decimals:
                number = round(float(self.text().replace(",", ".")), self.decimals)
            else:
                number = int(self.text())
        except ValueError:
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
            self.setValue(self.value() + steps)

    def wheelEvent(self, event) -> None:  # noqa: N802 - Qt override.
        if self.hasFocus() and event.angleDelta().y():
            self.setValue(self.value() + (1 if event.angleDelta().y() > 0 else -1))
        else:
            super().wheelEvent(event)


def sized_number(field: NumberField) -> NumberField:
    """A number field as wide as the others in Settings, its digits at the right."""
    field.setFixedWidth(NUMBER_FIELD_WIDTH)
    field.setAlignment(Qt.AlignmentFlag.AlignRight)
    return field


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


def breakable_path(path: object) -> str:
    """`path` for a label that wraps: a long path then breaks after a backslash.

    Qt wraps only at spaces and hyphens, so a long path would otherwise widen the
    whole page. The zero-width spaces are invisible.
    """
    return str(path).replace("\\", "\\\u200b")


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


def tint_links(text: str) -> str:
    """Links in the accent color; Qt's default link blue is unreadable on the dark theme."""
    return text.replace("<a ", f'<a style="color: {colors().accent}; text-decoration: none;" ')
