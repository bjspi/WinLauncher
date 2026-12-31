"""Test window helpers."""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
import unittest
import weakref
from pathlib import Path
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
)

import winlauncher
from winlauncher.actions import ExplorerTarget
from winlauncher.ui.dialogs import bring_to_front
from winlauncher.ui.tasks import TaskCategory


class WindowHelpersTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    root = Path("C:/Library")

    def test_matched_characters_are_highlighted(self):
        from winlauncher.ui.highlight import matched_positions

        self.assertEqual(matched_positions("tomato_salad", ("tom",)), {0, 1, 2})
        self.assertEqual(matched_positions("tabulator_map", ("tom",)), {0, 7, 10})
        self.assertEqual(matched_positions("Löhne.pdf", ("lohn",)), {0, 1, 2, 3})
        self.assertEqual(matched_positions("Straße", ("xyz",)), set())

    def test_background_results_are_delivered_after_submit_returns(self):
        from winlauncher.ui.tasks import BackgroundTasks

        tasks = BackgroundTasks()
        self.addCleanup(tasks.close)
        events = []
        tasks.submit(TaskCategory.ACTION, lambda: "done", events.append, events.append)
        events.append("submitted")
        for _ in range(100):
            if len(events) == 2:
                break
            QTest.qWait(20)
        self.assertEqual(events, ["submitted", "done"])

    def test_work_that_never_returns_neither_blocks_the_pool_nor_quitting(self):
        """A plugin hanging on the network must not keep WinLauncher's process alive.

        Otherwise the window would be gone while the next start waits for the
        instance lock. Checked in a process of its own, since only interpreter
        shutdown shows it.
        """
        from winlauncher.ui.tasks import WorkerPool

        pool = WorkerPool(2, "test")
        self.addCleanup(pool.close)
        hanging = threading.Event()
        pool.submit(hanging.wait)
        self.addCleanup(hanging.set)
        self.assertEqual(pool.submit(lambda: 21 * 2).result(timeout=5), 42)
        checkout = Path(winlauncher.__file__).resolve().parent.parent
        script = (
            f"import sys, threading; sys.path.insert(0, {str(checkout)!r});"
            "from winlauncher.ui.tasks import WorkerPool;"
            "pool = WorkerPool(1, 'test'); pool.submit(threading.Event().wait);"
            "threading.Event().wait(0.3); pool.close()"
        )
        finished = subprocess.run(  # noqa: S603 - this interpreter, a literal script.
            [sys.executable, "-I", "-c", script], timeout=60, capture_output=True
        )
        self.assertEqual((finished.returncode, finished.stderr), (0, b""))

    def test_an_idle_worker_keeps_nothing_of_its_last_job(self):
        from winlauncher.ui.tasks import WorkerPool

        class Entries(list):
            """Can be watched by a weak reference."""

        pool = WorkerPool(1, "test")
        self.addCleanup(pool.close)
        entries = Entries()
        released = threading.Event()
        weakref.finalize(entries, released.set)
        pool.submit(entries.copy).result(timeout=5)
        del entries
        self.assertTrue(released.wait(timeout=5))

    def test_explorer_target_selects_the_entry_that_contains_a_result(self):
        explorer = ExplorerTarget(11, 22, self.root)
        self.assertEqual(explorer.entry_for(self.root / "a" / "b" / "c.txt"), self.root / "a")
        self.assertEqual(explorer.entry_for(self.root / "a.txt"), self.root / "a.txt")
        self.assertIsNone(explorer.entry_for(self.root))
        self.assertIsNone(explorer.entry_for(self.root.parent / "elsewhere.txt"))

    def test_a_second_start_opens_settings_or_restarts_the_running_instance(self):
        from argparse import Namespace

        from PySide6.QtNetwork import QLocalServer

        from winlauncher.__main__ import _owner_request, _serve_requests

        def request(**options) -> bytes:
            defaults = {"restart": False, "settings": None, "background": False}
            return _owner_request(Namespace(**(defaults | options)))

        server = QLocalServer()
        self.addCleanup(server.close)
        name = f"winlauncher-test-{os.getpid()}"
        QLocalServer.removeServer(name)
        self.assertTrue(server.listen(name))
        controller = Mock()
        _serve_requests(server, controller)
        # A second process, as a second start is: a thread of this one would hold
        # Python's lock while it waits, and the owner could not answer meanwhile.
        second_start = subprocess.Popen(
            [
                sys.executable,
                "-c",
                "import sys\n"
                "from PySide6.QtCore import QCoreApplication\n"
                "from winlauncher.__main__ import _hand_over_to_owner\n"
                "app = QCoreApplication([])\n"
                "sent = [_hand_over_to_owner(sys.argv[1], wish.encode()) for wish in sys.argv[2:]]\n"
                "sys.exit(0 if all(sent) else 1)\n",
                name,
                request(settings="telegram").decode(),
                request(restart=True).decode(),
            ],
            cwd=Path(__file__).resolve().parents[1],
        )
        deadline = time.monotonic() + 20
        while second_start.poll() is None and time.monotonic() < deadline:
            QApplication.processEvents()
        for _ in range(10):  # The restart is queued after the request was read.
            QApplication.processEvents()
        self.assertEqual(second_start.wait(1), 0)
        controller.edit_settings.assert_called_once_with("telegram")
        controller.restart.assert_called_once()
        controller.window.present.assert_not_called()

    def test_native_picker_wrapper_does_not_receive_the_windows_focus_request(self):
        wrapper = QDialog()
        wrapper.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        self.addCleanup(wrapper.deleteLater)
        self.addCleanup(wrapper.reject)
        with (
            patch("winlauncher.ui.dialogs.QApplication.platformName", return_value="windows"),
            patch("winlauncher.platform.windows.activate_window") as activate,
        ):
            bring_to_front(wrapper)
        activate.assert_not_called()
