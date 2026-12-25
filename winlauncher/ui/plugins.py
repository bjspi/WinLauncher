"""Plugins in the GUI: periodic refreshes, questions from plugin workers, item icons.

Refreshes run on the plugin pool, so neither indexing nor searching waits for a
slow plugin. A plugin command, such as Sign in, may show dialogs from its worker
(a line of text, a checklist, a form); `Questions` shows them on the GUI thread and hands the
answer back.
"""

from __future__ import annotations

import logging
import threading
import time
import zlib
from collections.abc import Callable, Sequence
from functools import partial
from pathlib import Path

from PySide6.QtCore import QObject, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QIcon, QImage, QPainter, QPainterPath, QPixmap
from PySide6.QtWidgets import QLineEdit, QWidget

from winlauncher.connectivity import InternetState, InternetStatus, automatic_network_off
from winlauncher.platform.connectivity import probe_internet
from winlauncher.plugins.api import (
    Choice,
    OptionValue,
    PluginAction,
    PluginCommand,
    PluginOption,
)
from winlauncher.plugins.config import PluginConfig
from winlauncher.plugins.host import CommandDialogs, PluginCatalog, PluginHost
from winlauncher.plugins.registry import Discovery, discover_plugins
from winlauncher.plugins.search import PluginHit
from winlauncher.settings import Settings
from winlauncher.ui.dialogs import run_modal
from winlauncher.ui.info_dialog import InfoDialog
from winlauncher.ui.line_icons import line_icon
from winlauncher.ui.plugin_dialogs import choose_items, fill_form
from winlauncher.ui.tasks import BackgroundTasks, TaskCategory

FIRST_REFRESH_DELAY_MS = 4000  # After startup, once the first scan had its head start.
INTERNET_CHECK_INTERVAL_MS = 15_000
QUESTION_TIMEOUT_S = 600  # A forgotten question frees its worker after this.
ICON_SIZE = 64
MAX_CACHED_ICONS = 2000
# Initials backgrounds, picked per item like Telegram's own placeholder avatars.
INITIALS_COLORS = ("#e17076", "#eda86c", "#a695e7", "#7bc862", "#6ec9cb", "#65aadd", "#ee7aae")
logger = logging.getLogger(__name__)


class PluginScheduler(QObject):
    """Refreshes each enabled plugin at its interval."""

    items_changed = Signal()  # A refresh or command finished; its items may differ.
    status_changed = Signal()  # A refresh started or finished, for the Settings page.
    loaded = Signal()  # Discovery finished, including when there were no plugins.

    def __init__(
        self,
        host: PluginHost,
        tasks: BackgroundTasks,
        settings: Callable[[], Settings],
        parent: QObject | None = None,
    ):
        super().__init__(parent)
        self.host, self.tasks, self.settings = host, tasks, settings
        self.questions = Questions(self)
        self._timers: dict[str, QTimer] = {}
        self._running: dict[str, threading.Event] = {}
        self._applied: dict[str, PluginConfig] = {}  # Each plugin's settings at the last apply().
        self._changed_while_running: set[str] = set()
        self._closed = False
        self.loading = False
        self._refresh_requested = False
        self._checking_internet = False
        self._internet_was_offline = False
        self._internet_timer = QTimer(self)
        self._internet_timer.setInterval(INTERNET_CHECK_INTERVAL_MS)
        self._internet_timer.timeout.connect(self._check_internet)

    def start(self, folder: Path) -> None:
        """Let Qt handle queued startup shortcuts before submitting plugin imports."""
        self.loading = True
        QTimer.singleShot(0, self, partial(self._begin_loading, folder, self.settings()))

    def _begin_loading(self, folder: Path, settings: Settings) -> None:
        if self._closed:
            return
        self._check_internet()
        self._internet_timer.start()
        self.tasks.submit(
            TaskCategory.PLUGIN,
            partial(_load_plugins, self.host, folder, settings),
            self._loaded,
            self._load_failed,
        )

    def _load_failed(self, message: str) -> None:
        self._loaded(self.host.prepare(Discovery(problems=[f"Could not load plugins: {message}"])))

    def _loaded(self, catalog: PluginCatalog) -> None:
        if self._closed:
            return
        self.host.catalog = catalog
        self.loading = False
        self.apply()
        if self._refresh_requested:
            self.refresh_all()
        self.loaded.emit()

    @property
    def paused_offline(self) -> bool:
        """Whether automatic refreshes pause; manual actions remain available."""
        return (
            self.settings().plugins_pause_offline
            and self.host.internet.status == InternetStatus.OFFLINE
        )

    def _check_internet(self) -> None:
        if self._closed or self._checking_internet or automatic_network_off():
            return
        self._checking_internet = True
        self.tasks.submit(
            TaskCategory.NETWORK,
            probe_internet,
            self._internet_checked,
            self._internet_failed,
        )

    def _internet_failed(self, message: str) -> None:
        logger.warning("Internet check failed: %s", message)
        self._internet_checked(InternetState(checked_at=time.time()))

    def _internet_checked(self, state: InternetState) -> None:
        self._checking_internet = False
        if self._closed:
            return
        previous = self.host.internet.status
        self.host.internet = state
        if state.status == InternetStatus.OFFLINE:
            self._internet_was_offline = True
        if previous != state.status:
            logger.info("Internet status: %s -> %s", previous, state.status)
        self.status_changed.emit()
        if state.status == InternetStatus.ONLINE:
            resume = self._internet_was_offline and self.settings().plugins_pause_offline
            self._internet_was_offline = False
            if resume:
                for plugin in self.host.plugins:
                    self.refresh(plugin.id, automatic=True)

    def apply(self) -> None:
        """Follow the settings: start, stop or reschedule each plugin's refreshes.

        A running plugin whose options changed lists its items again at once: its list
        may follow them, such as an exclusion list or the folders it reads. Keywords,
        boost and the like change no list. One just turned on refreshes as usual, below.
        """
        configs = self.settings().plugins
        for plugin in self.host.plugins:
            if not plugin.lists():
                continue  # It only searches, behind its keyword.
            config = self.host.config(plugin.id, configs)
            timer = self._timers.get(plugin.id)
            previous = self._applied.get(plugin.id)
            self._applied[plugin.id] = config
            running = config.enabled and timer is not None and timer.isActive()
            if running and previous is not None and previous.options != config.options:
                self.refresh_after_change(plugin.id)
            if not config.enabled:
                if timer is not None:
                    timer.stop()
                if (cancel := self._running.pop(plugin.id, None)) is not None:
                    cancel.set()
                continue
            interval = config.refresh_minutes * 60_000
            if timer is None:
                timer = self._timers[plugin.id] = QTimer(self)
                timer.timeout.connect(partial(self.refresh, plugin.id, automatic=True))
            if timer.interval() != interval or not timer.isActive():
                timer.start(interval)
                state = self.host.state(plugin.id)
                stale = state.refreshed is None or time.time() - state.refreshed > interval / 1000
                if stale or state.outdated or state.error:
                    QTimer.singleShot(
                        FIRST_REFRESH_DELAY_MS,
                        self,
                        partial(self.refresh, plugin.id, automatic=True),
                    )

    def refresh_all(self) -> None:
        if self.loading:
            self._refresh_requested = True
            return
        for plugin in self.host.plugins:
            self.refresh(plugin.id)

    def refresh_after_change(self, plugin_id: str) -> None:
        """Refresh now, or once the running refresh, which still has the old options, ends."""
        if plugin_id in self._running:
            self._changed_while_running.add(plugin_id)
        else:
            self.refresh(plugin_id)

    def refresh(self, plugin_id: str, *, automatic: bool = False) -> None:
        if self._closed or plugin_id in self._running:
            return
        if (plugin := self.host.plugin(plugin_id)) is None or not plugin.lists():
            return
        if automatic and self.paused_offline:
            return
        config = self.host.config(plugin_id, self.settings().plugins)
        if not config.enabled:
            return
        cancel = self._running[plugin_id] = threading.Event()
        self.tasks.submit(
            TaskCategory.PLUGIN,
            partial(
                self.host.refresh,
                plugin_id,
                config,
                cancel,
                pause_when_offline=automatic and self.settings().plugins_pause_offline,
            ),
            partial(self._refreshed, plugin_id, cancel),
            partial(self._refresh_failed, plugin_id, cancel),
        )
        self.status_changed.emit()

    def _refreshed(self, plugin_id: str, cancel: threading.Event, _state) -> None:
        if self._running.get(plugin_id) is cancel:
            del self._running[plugin_id]
        self.items_changed.emit()
        self.status_changed.emit()
        if plugin_id in self._changed_while_running and plugin_id not in self._running:
            self._changed_while_running.discard(plugin_id)
            self.refresh(plugin_id)

    def _refresh_failed(self, plugin_id: str, cancel: threading.Event, message: str) -> None:
        logger.info("Plugin %s refresh failed: %s", plugin_id, message)
        self._refreshed(plugin_id, cancel, None)

    def is_refreshing(self, plugin_id: str) -> bool:
        return plugin_id in self._running

    def run_command(
        self,
        plugin_id: str,
        command: PluginCommand,
        settings: Settings,
        parent: QWidget | None,
        done: Callable[[str | None, bool], None],
    ) -> None:
        """Run `command` on the plugin pool; `done(message, failed)` follows on the GUI thread.

        `settings` may be unsaved edits of the Settings dialog, so a sign-in uses
        the options shown there.
        """
        config = self.host.config(plugin_id, settings.plugins)
        dialogs = self.questions.dialogs(parent)
        self.tasks.submit(
            TaskCategory.PLUGIN,
            partial(self.host.run_command, plugin_id, command, config, dialogs),
            lambda message: (
                done(message, False),
                self.items_changed.emit(),
                self.refresh(plugin_id),
            ),
            lambda message: done(message, True),
        )

    def run_item_action(
        self,
        hit: PluginHit,
        action: PluginAction,
        parent: QWidget | None,
        done: Callable[[str | None, bool], None],
    ) -> None:
        """Run one of an item's own menu entries; `done(message, failed)` follows."""
        config = self.host.config(hit.plugin_id, self.settings().plugins)
        dialogs = self.questions.dialogs(parent)

        def finished(message: str | None) -> None:
            done(message, False)
            if action.refreshes:
                self.refresh(hit.plugin_id)

        self.tasks.submit(
            TaskCategory.PLUGIN,
            partial(self.host.run_item_action, hit, action, config, dialogs),
            finished,
            lambda message: done(message, True),
        )

    def exclude(
        self,
        hit: PluginHit,
        parent: QWidget | None,
        done: Callable[[bool], None],
        failed: Callable[[str], None],
    ) -> None:
        """Let the plugin exclude the item; its list shrinks at once, then refreshes."""
        config = self.host.config(hit.plugin_id, self.settings().plugins)
        dialogs = self.questions.dialogs(parent)

        def finished(excluded: bool) -> None:
            if excluded:
                self.items_changed.emit()
                self.refresh(hit.plugin_id)
            done(excluded)

        self.tasks.submit(
            TaskCategory.PLUGIN,
            partial(self.host.exclude, hit, config, dialogs),
            finished,
            failed,
        )

    def close(self) -> None:
        self._closed = True
        self._internet_timer.stop()
        for timer in self._timers.values():
            timer.stop()
        for cancel in self._running.values():
            cancel.set()
        self.questions.close()


def _load_plugins(host: PluginHost, folder: Path, settings: Settings) -> PluginCatalog:
    """Keep the live host empty while third-party code and cached items load."""
    started = time.perf_counter()
    host.forget_removed_copies(settings.plugin_copies)
    active = [Path(path) for path in settings.active_plugins]
    found = discover_plugins([folder], active, copies=settings.plugin_copies)
    catalog = host.prepare(found)
    if catalog.load_cached():
        catalog.prepare_cached()
    logger.info("Plugin startup finished: total_ms=%.0f", (time.perf_counter() - started) * 1000)
    return catalog


class Questions(QObject):
    """Shows dialogs on the GUI thread for a plugin worker that waits for the answer."""

    _asked = Signal(object)

    def __init__(self, parent: QObject | None = None):
        super().__init__(parent)
        self._pending: list[_Question] = []
        self._closed = False
        self._asked.connect(self._show, Qt.ConnectionType.QueuedConnection)

    def ask(
        self, parent: QWidget | None, title: str, text: str, *, secret: bool = False
    ) -> str | None:
        """One line of text. Called on a worker thread; blocks until answered."""
        return self._wait(partial(ask_text, parent, title, text, secret=secret))

    def choose(
        self, parent: QWidget | None, title: str, text: str, choices: Sequence[Choice]
    ) -> frozenset[str] | None:
        """The ticked keys of a checklist. Called on a worker thread; blocks until answered."""
        return self._wait(partial(choose_items, parent, title, text, tuple(choices)))

    def form(
        self, parent: QWidget | None, title: str, text: str, fields: Sequence[PluginOption]
    ) -> dict[str, OptionValue] | None:
        """The saved values of a form. Called on a worker thread; blocks until answered."""
        return self._wait(partial(fill_form, parent, title, text, tuple(fields)))

    def dialogs(self, parent: QWidget | None) -> CommandDialogs:
        """Every dialog a command may show, owned by `parent`."""
        return CommandDialogs(
            ask=partial(self.ask, parent),
            choose=partial(self.choose, parent),
            form=partial(self.form, parent),
        )

    def close(self) -> None:
        self._closed = True
        for question in self._pending:
            question.answered.set()

    def _wait(self, show: Callable[[], object]):
        question = _Question(show)
        if self._closed:
            return None
        self._pending.append(question)
        self._asked.emit(question)
        question.answered.wait(QUESTION_TIMEOUT_S)
        return question.answer

    def _show(self, question: _Question) -> None:
        try:
            if not self._closed:
                question.answer = question.show()
        finally:
            if question in self._pending:
                self._pending.remove(question)
            question.answered.set()


class _Question:
    """A dialog a worker waits for; `show` runs on the GUI thread and returns the answer."""

    def __init__(self, show: Callable[[], object]):
        self.show = show
        self.answer: object = None
        self.answered = threading.Event()


def ask_text(parent: QWidget | None, title: str, text: str, *, secret: bool = False) -> str | None:
    """One line of text in WinLauncher's look; None when cancelled."""
    from winlauncher.ui.theme import colors

    dialog = InfoDialog(title, text, line_icon("help", colors().accent), parent)
    field = QLineEdit()
    field.setAccessibleName(title)
    if secret:
        field.setEchoMode(QLineEdit.EchoMode.Password)
    dialog.add_widget(field)
    dialog.add_button("Cancel", dialog.reject)
    dialog.add_button("Continue", dialog.accept, primary=True)
    field.setFocus()
    accepted = run_modal(dialog) == InfoDialog.DialogCode.Accepted
    answer = field.text().strip()
    dialog.deleteLater()
    return answer if accepted and answer else None


class PluginIcons(QObject):
    """Icons of plugin items: their image, round for avatars, else initials or the plugin's."""

    changed = Signal()  # Never emitted: icons load at once. Matches the other icon caches.

    def __init__(self, host: PluginHost | None = None, parent: QObject | None = None):
        super().__init__(parent)
        self.host = host
        self._cache: dict[tuple[str, str, str], QIcon] = {}

    def icon_for(self, hit: PluginHit) -> QIcon:
        plugin = self.host.plugin(hit.plugin_id) if self.host is not None else None
        round_icons = plugin is not None and plugin.round_icons
        key = (hit.plugin_id, hit.item.icon, hit.item.name if round_icons else "")
        if (icon := self._cache.get(key)) is not None:
            return icon
        if len(self._cache) >= MAX_CACHED_ICONS:
            self._cache.clear()
        icon = _image_icon(hit.item.icon, round_icons) if hit.item.icon else None
        if icon is None and round_icons:
            icon = _initials_icon(hit.item.name, hit.item.key)
        if icon is None and plugin is not None and plugin.icon:
            icon = _image_icon(plugin.icon, False)
        icon = self._cache[key] = icon or line_icon("search")
        return icon


def _image_icon(path: str, round_icon: bool) -> QIcon | None:
    image = QImage(path)
    if image.isNull():
        return None
    if not round_icon:
        return QIcon(QPixmap.fromImage(image))
    image = image.scaled(
        ICON_SIZE,
        ICON_SIZE,
        Qt.AspectRatioMode.KeepAspectRatioByExpanding,
        Qt.TransformationMode.SmoothTransformation,
    )
    canvas, painter = _round_canvas()
    painter.drawImage((ICON_SIZE - image.width()) // 2, (ICON_SIZE - image.height()) // 2, image)
    painter.end()
    return QIcon(canvas)


def _initials_icon(name: str, key: str) -> QIcon:
    words = [word for word in name.split() if word[:1].isalnum()]
    initials = "".join(word[0] for word in words[:2]).upper() or name[:1].upper()
    canvas, painter = _round_canvas()
    painter.fillRect(canvas.rect(), QColor(INITIALS_COLORS[zlib.crc32(key.encode()) % 7]))
    painter.setPen(QColor("white"))
    font = QFont("Segoe UI", 22)
    font.setWeight(QFont.Weight.DemiBold)
    painter.setFont(font)
    painter.drawText(canvas.rect(), Qt.AlignmentFlag.AlignCenter, initials)
    painter.end()
    return QIcon(canvas)


def _round_canvas() -> tuple[QPixmap, QPainter]:
    canvas = QPixmap(ICON_SIZE, ICON_SIZE)
    canvas.fill(Qt.GlobalColor.transparent)
    painter = QPainter(canvas)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    clip = QPainterPath()
    clip.addEllipse(QRectF(0, 0, ICON_SIZE, ICON_SIZE))
    painter.setClipPath(clip)
    return canvas, painter
