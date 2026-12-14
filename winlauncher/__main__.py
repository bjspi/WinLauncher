"""Application entry point and single-instance ownership.

One process per data directory owns the lock file and a local server. A second
start asks that owner to show its launcher and exits.
"""

from __future__ import annotations

import argparse
import hashlib
import logging
import os
import queue
import subprocess
import sys
import threading
import time
from functools import partial
from logging.handlers import QueueHandler, QueueListener, RotatingFileHandler
from pathlib import Path

import truststore
from PySide6.QtCore import QEventLoop, QLockFile, QProcess, Qt, QTimer
from PySide6.QtGui import QFont
from PySide6.QtNetwork import QLocalServer, QLocalSocket, QSslSocket
from PySide6.QtWidgets import QApplication, QProgressDialog, QSystemTrayIcon

from winlauncher import __version__
from winlauncher.catalog.model import path_key
from winlauncher.crash_report import LOG_FILE, CrashRecorder
from winlauncher.install import (
    REINSTALL_TIMEOUT_MS,
    finish_reinstall,
    reinstall_arguments,
    reinstall_command,
    take_engine_repair,
    take_pending_reinstall,
)
from winlauncher.platform.git import checkout_root
from winlauncher.platform.launcher import (
    NO_CONSOLE,
    PACKAGE_PARENT,
    application_command,
    install_launcher,
    running_in_host,
)
from winlauncher.platform.startup import StartupShortcut, install_start_menu_shortcut
from winlauncher.platform.startup_timing import StartupTimings
from winlauncher.settings import Appearance
from winlauncher.ui.controller import LauncherController
from winlauncher.ui.garbage import GuiThreadCollector
from winlauncher.ui.messages import ERROR, PRIMARY, WARNING, message, show_message
from winlauncher.ui.theme import app_icon, theme

SHOW_REQUEST = b"show"
PING_REQUEST = b"ping"  # A second background start only confirms the owner.
RESTART_REQUEST = b"restart"  # `--restart`: the owner restarts as its tray's Restart does.
SETTINGS_REQUEST = b"settings:"  # Followed by the page's title, UTF-8; may be empty.
HANDOVER_TIMEOUT_SECONDS = 8
REPLACE_WAIT_MS = 15_000  # A restarting instance releases the lock while quitting.
CONNECT_TIMEOUT_MS = 200
WRITE_TIMEOUT_MS = 500
RETRY_PAUSE_SECONDS = 0.05
LOG_BYTES = 5_000_000
LOG_BACKUPS = 5
WINDOWS_TLS_BACKEND = "schannel"


def _default_data_directory() -> Path:
    return Path.home() / ".WinLauncher"


def _parse_arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="WinLauncher — local Windows search")
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=_default_data_directory(),
        help="Directory for settings, catalog and logs",
    )
    parser.add_argument(
        "--show", action="store_true", help="Open the search bar right after starting"
    )
    parser.add_argument(
        "--background",
        action="store_true",
        help="Start in the tray (the default); a second start then leaves WinLauncher alone",
    )
    parser.add_argument(
        "--no-hooks", action="store_true", help="Disable global shortcuts and Explorer typing"
    )
    parser.add_argument(
        "--restart",
        action="store_true",
        help="Restart the running instance like its tray's Restart; start one if none runs",
    )
    parser.add_argument(
        "--replace",
        action="store_true",
        help="Wait for the running instance to exit and take over (used by Restart)",
    )
    parser.add_argument(
        "--settings",
        metavar="PAGE",
        help="Open Settings at this page, such as Plugins or a plugin's name; also in the "
        "running instance",
    )
    parser.add_argument("--version", action="version", version=f"WinLauncher {__version__}")
    return parser.parse_args()


def _create_application() -> QApplication:
    _load_pdf_support()
    app = QApplication(sys.argv[:1])
    app.setApplicationName("WinLauncher")
    app.setApplicationVersion(__version__)
    app.setQuitOnLastWindowClosed(False)  # The tray keeps WinLauncher running.
    app.setStyle("Fusion")
    # Give Qt the symbol fonts directly. Measuring every hint in every size
    # before the first event can stall keyboard dispatch for several seconds.
    for family in {"Segoe UI", app.font().family()}:
        QFont.insertSubstitutions(family, ["Segoe UI Symbol", "Segoe UI Emoji"])
    # Qt adopts Windows' tooltip slide and fade; tooltips appear at once instead.
    app.setEffectEnabled(Qt.UIEffect.UI_AnimateTooltip, False)
    app.setEffectEnabled(Qt.UIEffect.UI_FadeTooltip, False)
    theme().use(Appearance.SYSTEM)  # Until the controller applies the user's choice.
    app.setWindowIcon(app_icon())
    _use_windows_tls()
    return app


def _load_pdf_support() -> None:
    """Let Qt's PDF image plugin load, so the file preview can show PDF pages.

    WinLauncher's own process looks for DLLs only in its default directories (see
    `loader/`), where the plugin cannot find its `Qt6Pdf.dll`. Loaded beforehand,
    that DLL is already there. Qt remembers a plugin that failed, so this must
    happen before Qt first looks at image plugins.
    """
    import PySide6.QtPdf  # noqa: F401


def _use_windows_tls() -> None:
    """Fetch website icons over Windows' own TLS (Schannel) rather than OpenSSL.

    Qt loads whichever OpenSSL DLL comes first on PATH; another program's copy,
    such as Git's, lacks functions Qt needs and crashes the process. Listing the
    available backends would already load it, so this only asks for Schannel.
    """
    if not QSslSocket.setActiveBackend(WINDOWS_TLS_BACKEND):
        logging.warning("Windows TLS is unavailable; using %s", QSslSocket.activeBackend())


def _use_windows_certificates() -> None:
    """Let Python's HTTPS, in WinLauncher and its plugins, verify servers with Windows.

    Python otherwise reads only part of Windows' certificate stores and misses root
    certificates a company distributes by group policy, so every HTTPS request
    through such a company's inspecting proxy fails certificate verification.
    """
    truststore.inject_into_ssl()


def _configure_logging(data_dir: Path) -> QueueListener:
    data_dir.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(
        data_dir / LOG_FILE, maxBytes=LOG_BYTES, backupCount=LOG_BACKUPS, encoding="utf-8"
    )
    messages = queue.SimpleQueue()
    handler.setFormatter(
        logging.Formatter(
            "%(asctime)s %(levelname)s [%(process)d:%(threadName)s] %(name)s: %(message)s"
        )
    )
    logging.basicConfig(
        level=logging.INFO,
        handlers=[QueueHandler(messages)],
        # The queue carries the bare message; the file handler formats it once.
        format="%(message)s",
        force=True,
    )
    listener = QueueListener(messages, handler)
    listener.start()
    return listener


def _log_uncaught_exceptions() -> None:
    """Under pythonw there is no console; unhandled errors must reach the log file."""

    def log_exception(kind, value, traceback) -> None:
        logging.critical("Unhandled exception", exc_info=(kind, value, traceback))

    def log_thread_exception(args: threading.ExceptHookArgs) -> None:
        name = args.thread.name if args.thread else "unknown thread"
        error = (args.exc_type, args.exc_value, args.exc_traceback)
        logging.critical("Unhandled exception in %s", name, exc_info=error)

    sys.excepthook = log_exception
    threading.excepthook = log_thread_exception


def _finish_update(root: Path, data_dir: Path, *, update: bool = True) -> None:
    """Reinstall the checkout before anything loads the old Rust engine.

    After an update, or for a missing or unfit engine (`update` False). A failure
    is tried again at the next start.
    """
    text = "Finishing the WinLauncher update…" if update else "Installing the Rust search engine…"
    progress = QProgressDialog(text, None, 0, 0)
    progress.setWindowTitle("WinLauncher")
    progress.setMinimumDuration(0)
    progress.show()
    process = QProcess()
    process.setWorkingDirectory(str(root))
    process.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
    waiting = QEventLoop()
    process.finished.connect(waiting.quit)
    process.errorOccurred.connect(waiting.quit)  # A failed start emits no `finished`.
    QTimer.singleShot(REINSTALL_TIMEOUT_MS, process.kill)
    process.start(sys.executable, reinstall_arguments())
    # FailedToStart can be emitted synchronously, before the event loop begins.
    if process.state() != QProcess.ProcessState.NotRunning:
        waiting.exec()
    progress.close()
    output = bytes(process.readAll().data()).decode("utf-8", errors="replace").strip()
    succeeded = (
        process.error() != QProcess.ProcessError.FailedToStart
        and process.exitStatus() == QProcess.ExitStatus.NormalExit
        and process.exitCode() == 0
    )
    logging.info("Update reinstall finished: succeeded=%s output=%s", succeeded, output)
    if succeeded:
        finish_reinstall(data_dir)
        return
    if update:
        title = "Update incomplete"
        summary = (
            "The new version runs, but its packages could not be reinstalled, so the Rust "
            "search engine may be unavailable."
        )
    else:
        title = "Rust search engine not installed"
        summary = "The Rust search engine is missing or does not fit this WinLauncher."
    show_message(
        None,
        title,
        f"{summary} WinLauncher tries again at its next start. "
        f"To finish it now, run:\n{reinstall_command(root)}",
        [("OK", PRIMARY)],
        WARNING,
        details=output or process.errorString(),
    )


def _instance_name(data_dir: Path) -> str:
    return "winlauncher-" + hashlib.sha256(path_key(data_dir).encode()).hexdigest()[:20]


def _hand_over_to_owner(instance: str, request: bytes) -> bool:
    """Retry while a starting owner has the lock but no server yet."""
    deadline = time.monotonic() + HANDOVER_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        if _send_request(instance, request):
            return True
        time.sleep(RETRY_PAUSE_SECONDS)
    return False


def _send_request(instance: str, request: bytes) -> bool:
    socket = QLocalSocket()
    socket.connectToServer(instance)
    if socket.waitForConnected(CONNECT_TIMEOUT_MS):
        socket.write(request)
        if socket.waitForBytesWritten(WRITE_TIMEOUT_MS):
            socket.disconnectFromServer()
            return True
    socket.abort()
    return False


def _owner_request(args: argparse.Namespace) -> bytes:
    """What a second start asks of the running instance."""
    if args.restart:
        return RESTART_REQUEST
    if args.settings is not None:
        return SETTINGS_REQUEST + args.settings.encode("utf-8")
    return PING_REQUEST if args.background else SHOW_REQUEST


def _serve_requests(server: QLocalServer, controller: LauncherController) -> None:
    """Answer second starts: show the search bar or Settings, or restart."""

    def receive(client: QLocalSocket) -> None:
        request = bytes(client.readAll())
        client.disconnectFromServer()
        if request == SHOW_REQUEST:
            logging.info("Show requested by a second process")
            controller.window.present()
        elif request.startswith(SETTINGS_REQUEST):
            logging.info("Settings requested by a second process")
            page = request.removeprefix(SETTINGS_REQUEST).decode("utf-8", "replace")
            controller.edit_settings(page)
        elif request == RESTART_REQUEST:
            logging.info("Restart requested by a second process")
            QTimer.singleShot(0, controller.restart)  # After this client is let go.

    def accept_clients() -> None:
        while server.hasPendingConnections():
            client = server.nextPendingConnection()
            client.readyRead.connect(lambda client=client: receive(client))
            client.disconnected.connect(client.deleteLater)
            if client.bytesAvailable():
                receive(client)

    server.newConnection.connect(accept_clients)


def _migrate_launcher(data_dir: Path) -> bool:
    """Repair PATH and shortcuts, then hand a legacy Python start to the branded host."""
    try:
        host = install_launcher()
    except FileExistsError as exc:  # Another command owns the name; its message says which.
        logging.warning("Windows host not installed; continuing with Python: %s", exc)
        host = None
    except OSError:
        logging.exception("Could not install the Windows host; continuing with Python")
        host = None
    if os.name == "nt":
        # Also without the host: the shortcut then starts Python until the host is installed.
        try:
            install_start_menu_shortcut()
        except OSError:
            logging.exception("Could not install the Start-menu shortcut; keeping the original")
    if host is None:
        return False
    try:
        try:
            StartupShortcut(data_dir).migrate()
        except OSError:
            logging.exception("Could not migrate the Startup shortcut; keeping the original")
        if running_in_host(host):
            return False
        arguments = list(sys.argv[1:])
        if "--replace" not in arguments:
            arguments.append("--replace")
        subprocess.Popen(
            application_command(arguments), cwd=PACKAGE_PARENT, creationflags=NO_CONSOLE
        )
        logging.info("Handing the application to its Windows host: %s", host)
        return True
    except OSError:
        logging.exception("Could not start the Windows host; continuing with Python")
        return False


def main() -> int:
    timings = StartupTimings()
    args = _parse_arguments()
    _use_windows_certificates()
    app = _create_application()
    GuiThreadCollector(app)  # Owned by the application; see its module.
    data_dir = args.data_dir.expanduser().resolve()
    try:
        data_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        message(None, "WinLauncher cannot start", str(exc), ERROR)
        return 1
    instance = _instance_name(data_dir)
    ownership = QLockFile(str(data_dir / "instance.lock"))
    ownership.setStaleLockTime(0)  # Only a dead owner process releases the lock.
    if not ownership.tryLock(REPLACE_WAIT_MS if args.replace else 0):
        if args.replace:
            message(
                None,
                "WinLauncher cannot restart",
                "The previous instance did not exit in time.",
                ERROR,
            )
            return 1
        if _hand_over_to_owner(instance, _owner_request(args)):
            return 0
        message(
            None,
            "WinLauncher is already starting",
            f"The primary instance did not respond within {HANDOVER_TIMEOUT_SECONDS} seconds.",
            ERROR,
        )
        return 1

    server = QLocalServer()
    listener = None
    crashes = CrashRecorder(data_dir)
    try:
        # Only the elected owner writes logs, so a second start cannot race rotation.
        listener = _configure_logging(data_dir)
        _log_uncaught_exceptions()
        logging.info(
            "WinLauncher %s starting: Python=%s data_dir=%s hooks=%s",
            __version__,
            sys.version.split()[0],
            data_dir,
            not args.no_hooks,
        )
        crashes.start()
        timings.mark("application")
        pending = take_pending_reinstall(data_dir)
        root = checkout_root()
        if root is not None and (pending or take_engine_repair(data_dir)):
            _finish_update(root, data_dir, update=pending)
        if _migrate_launcher(data_dir):
            return 0
        timings.mark("launcher_repair")
        server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
        if not server.listen(instance):
            raise OSError(server.errorString())
        controller = LauncherController(data_dir, hooks=not args.no_hooks, timings=timings)
        _serve_requests(server, controller)
        app.aboutToQuit.connect(controller.close)
        # WinLauncher starts quietly in the tray; without a tray it would be unreachable.
        # The very first start introduces it instead.
        if controller.first_start:
            QTimer.singleShot(0, controller.welcome)
        elif args.show or not QSystemTrayIcon.isSystemTrayAvailable():
            controller.window.present()
        if args.settings is not None:
            QTimer.singleShot(0, partial(controller.edit_settings, args.settings))
        QTimer.singleShot(0, timings.report)  # After the work the controller queued.
        return app.exec()
    except Exception as exc:
        logging.exception("Startup failed")
        settings_path = data_dir / "settings.json"
        message(None, "WinLauncher cannot start", f"{exc}\n\nSettings: {settings_path}", ERROR)
        return 1
    finally:
        server.close()
        crashes.stop()
        if listener is not None:
            logging.info("WinLauncher stopping")
            listener.stop()
            for handler in listener.handlers:
                handler.close()
        ownership.unlock()


if __name__ == "__main__":
    raise SystemExit(main())
