"""Test platform actions."""

from __future__ import annotations

import os
import queue
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from catalog_support import CatalogTest

from winlauncher.actions import ExplorerTarget, ItemActions
from winlauncher.platform.gesture import DoubleCtrlGesture


class PlatformActionsTest(CatalogTest):
    @unittest.skipUnless(os.name == "nt", "Windows Explorer adapter")
    def test_explorer_navigation_uses_captured_tab_and_refuses_stale_targets(self):
        from winlauncher.platform.explorer import navigate_to

        first, selected = Mock(), Mock()
        destination = self.root / "folder, with spaces"
        with (
            patch("win32com.client.Dispatch") as dispatch,
            patch("winlauncher.platform.explorer._window_folder") as folder,
            patch("winlauncher.platform.explorer.active_tab", return_value=22) as active_tab,
            patch("winlauncher.platform.explorer.activate_window") as activate,
        ):
            dispatch.return_value.Windows.return_value = [first, selected]
            folder.side_effect = [(self.root, False), (self.root, True)]
            navigate_to(destination, 11, 22, self.root)
            selected.Navigate2.assert_called_once_with(str(destination), 0)
            first.Navigate2.assert_not_called()
            activate.assert_called_once_with(11)
            selected.reset_mock()
            for matches in (
                [(self.root / "changed", True), (None, False)],
                [(self.root, False), (self.root, False)],
            ):
                folder.side_effect = matches
                with self.assertRaises(OSError):
                    navigate_to(destination, 11, 22, self.root)
                selected.Navigate2.assert_not_called()
            active_tab.return_value = 33
            with self.assertRaises(OSError):
                navigate_to(destination, 11, 22, self.root)

    @unittest.skipUnless(os.name == "nt", "Windows Explorer adapter")
    def test_an_active_tab_with_a_virtual_folder_never_resolves_another_tab(self):
        """Explorer opens on Home; an inactive tab's folder must not stand in for it."""
        from winlauncher.platform.explorer import _captured_window, resolve_folder

        def shell_window(path: str, tab: int):
            provider = Mock()
            browser = provider.QueryInterface.return_value.QueryService.return_value
            browser.GetWindow.return_value = tab
            folder = SimpleNamespace(Self=SimpleNamespace(Path=path))
            return SimpleNamespace(
                HWND=11, Document=SimpleNamespace(Folder=folder), _oleobj_=provider
            )

        inactive = shell_window(str(self.root), 22)
        home = shell_window("::{F874310E-B6B7-47DC-BC84-B9E6B38F5903}", 33)
        self.assertIsNone(resolve_folder([inactive, home], 11, 33))
        self.assertEqual(resolve_folder([inactive], 11, 33), self.root)  # No active tab.
        moved = shell_window(str(self.root / "changed"), 33)
        with (
            patch("winlauncher.platform.explorer.active_tab", return_value=33),
            patch("win32com.client.Dispatch") as dispatch,
        ):
            dispatch.return_value.Windows.return_value = [inactive, moved]
            with self.assertRaises(OSError):
                _captured_window(11, 33, self.root)

    @unittest.skipUnless(os.name == "nt", "Windows Explorer adapter")
    def test_explorer_folder_action_records_only_successful_navigation(self):
        destination = self.root / "target"
        destination.mkdir()
        action = ItemActions(self.store)
        with (
            patch("winlauncher.platform.explorer.navigate_to") as navigate,
            patch("winlauncher.platform.shell.open_path") as launch,
            patch.object(self.store, "record_launch") as record,
        ):
            action.open(destination, "target", explorer=ExplorerTarget(11, 22, self.root))
            navigate.assert_called_once_with(destination, 11, 22, self.root)
            launch.assert_not_called()
            record.assert_called_once_with(destination, "target")
            record.reset_mock()
            navigate.side_effect = OSError("Original tab closed")
            with self.assertRaises(OSError):
                action.open(destination, "target", explorer=ExplorerTarget(11, 22, self.root))
            record.assert_not_called()
            launch.assert_not_called()

    def test_only_successful_launches_are_learned(self):
        path = self.file("App.exe")
        self.scan()
        with patch("winlauncher.platform.shell.open_path", side_effect=OSError("failed")):
            with self.assertRaises(OSError):
                ItemActions(self.store).open(path, "app")
        self.assertEqual(self.hits("app")[0].item.launches, 0)

    @unittest.skipUnless(os.name == "nt", "Windows shell actions")
    def test_declining_the_consent_prompt_is_no_error_and_no_launch(self):
        path = self.file("Setup.exe")
        self.scan()
        declined = OSError(0, "The operation was canceled by the user", str(path), 1223)
        with patch("os.startfile", side_effect=declined):
            ItemActions(self.store).open(path, "setup")
        self.assertEqual(self.hits("setup")[0].item.launches, 0)

    @unittest.skipUnless(os.name == "nt", "Windows shell actions")
    def test_shell_actions_set_working_directory_and_quote_comma_paths(self):
        from winlauncher.platform.shell import open_path, show_in_folder

        path = self.file("a,b.txt")
        with patch("os.startfile") as launch, patch("subprocess.Popen") as reveal:
            open_path(path)
            show_in_folder(path)
        launch.assert_called_once_with(str(path), cwd=str(path.parent))
        explorer = Path(os.environ["WINDIR"]) / "explorer.exe"
        reveal.assert_called_once_with(f'"{explorer}" /select,"{path}"')

    def test_double_ctrl_rejects_shortcuts_repeats_and_long_holds(self):
        gesture = DoubleCtrlGesture(350)
        self.assertFalse(gesture.feed(0xA2, True, 0.00))
        self.assertFalse(gesture.feed(0xA2, True, 0.02))
        self.assertFalse(gesture.feed(0xA2, False, 0.05))
        self.assertFalse(gesture.feed(0xA2, True, 0.15))
        self.assertTrue(gesture.feed(0xA2, False, 0.19))
        gesture.feed(0xA2, True, 1)
        gesture.feed(ord("C"), True, 1.01)
        self.assertFalse(gesture.feed(0xA2, False, 1.05))
        gesture.feed(0xA2, True, 1.10)
        self.assertFalse(gesture.feed(0xA2, False, 1.15))
        gesture.feed(0xA2, True, 2)
        self.assertFalse(gesture.feed(0xA2, False, 3))
        gesture.feed(0xA2, True, 3.05)
        self.assertFalse(gesture.feed(0xA2, False, 3.10))

    @unittest.skipUnless(os.name == "nt", "Windows directory notifications")
    def test_monitor_returns_while_a_root_is_still_being_checked(self):
        from winlauncher.catalog.exclusions import ExclusionPolicy
        from winlauncher.platform.watcher import ChangeMonitor

        checking, release = threading.Event(), threading.Event()

        def probe(_folder):
            checking.set()
            return release.wait(5)

        with patch.object(ExclusionPolicy, "allows_contents", side_effect=probe):
            monitor = ChangeMonitor(
                (self.root,),
                queue.SimpleQueue(),
                exclusions=self.settings.exclusions(),
                configured=(self.root,),
            )
            (watcher,) = monitor.watchers
            monitor.start()
            try:
                self.assertTrue(checking.wait(2))
                with patch.object(watcher, "join") as join:
                    monitor.stop()
                    join.assert_not_called()
            finally:
                release.set()
                monitor.stop()
                watcher.join(timeout=2)
            self.assertFalse(watcher.is_alive())

    def test_native_watcher_reports_created_file_and_stops(self):
        from winlauncher.platform.changes import FileChange
        from winlauncher.platform.watcher import DirectoryWatcher

        events = queue.SimpleQueue()
        watcher = DirectoryWatcher(self.root, events)
        watcher.start()
        try:
            self.assertTrue(watcher.ready.wait(4), "Directory watch did not become ready")
            self.file("new.txt")
            self.assertEqual(events.get(timeout=4), FileChange(self.root / "new.txt"))
        finally:
            watcher.stop()
            watcher.join(timeout=2)
        self.assertFalse(watcher.is_alive())

    @unittest.skipUnless(os.name == "nt", "Windows Explorer adapter")
    def test_explorer_cache_survives_resolution_only_for_unchanged_view(self):
        from winlauncher.platform.explorer import ExplorerContext, ExplorerTracker

        for view, retained in (((1, 2), True), ((1, 3), False)):
            tracker = ExplorerTracker(on_failure=lambda message: None)
            original = ExplorerContext(1, 2, self.root)
            tracker.context = original
            observed = []

            def resolve(*args, tracker=tracker, original=original, retained=retained):
                self.assertEqual(tracker.context, original if retained else None)
                tracker.stop()
                return self.root

            with (
                patch("win32com.client.Dispatch"),
                patch("winlauncher.platform.explorer.explorer_file_view", return_value=view),
                patch("winlauncher.platform.explorer.resolve_folder", side_effect=resolve),
                patch(
                    "pythoncom.PumpWaitingMessages",
                    side_effect=lambda observed=observed, tracker=tracker: observed.append(
                        tracker.context
                    ),
                ),
            ):
                tracker.run()
            self.assertEqual(observed, [ExplorerContext(*view, self.root)])

    @unittest.skipUnless(os.name == "nt", "Windows Explorer adapter")
    def test_explorer_rejects_menu_and_drag_input(self):
        import ctypes

        from winlauncher.platform.windows import GuiThreadInfo, explorer_file_view, user32

        for field in ("flags", "hwndMenuOwner", "hwndCapture", "hwndMoveSize"):

            def info(thread, pointer, field=field):
                state = ctypes.cast(pointer, ctypes.POINTER(GuiThreadInfo)).contents
                state.hwndFocus = 2
                setattr(state, field, 2)
                return True

            with (
                patch.object(user32, "GetForegroundWindow", return_value=1),
                patch.object(user32, "GetGUIThreadInfo", side_effect=info),
                patch("winlauncher.platform.windows.class_name", return_value="CabinetWClass"),
            ):
                self.assertIsNone(explorer_file_view())

    @unittest.skipUnless(os.name == "nt", "Windows directory notifications")
    def test_watcher_filters_excluded_activity_but_keeps_marker_changes(self):
        from winlauncher.platform.changes import FolderChange, WatchFailed
        from winlauncher.platform.watcher import DirectoryWatcher

        self.file(".git/initial.txt")
        self.file("private/.nobackup", "")
        events = queue.SimpleQueue()
        watcher = DirectoryWatcher(self.root, events, exclusions=self.settings.exclusions())
        watcher.start()
        try:
            self.assertTrue(watcher.ready.wait(4))
            self.file(".git/ignored.txt")
            self.file("private/ignored.txt")
            self.file("private/.no-backup", "")
            folders = set()
            while self.root / "private" not in folders:
                event = events.get(timeout=4)
                self.assertNotIsInstance(event, WatchFailed)
                if isinstance(event, FolderChange):
                    folders.add(event.folder)
            self.assertNotIn(self.root / ".git", folders)
        finally:
            watcher.stop()
            watcher.join(timeout=2)
        self.assertFalse(watcher.is_alive())

    @unittest.skipUnless(os.name == "nt", "Windows directory notifications")
    def test_nested_writes_and_git_locks_do_not_queue_recursive_parent_repairs(self):
        from winlauncher.platform.changes import FileChange, FolderChange
        from winlauncher.platform.watcher import DirectoryWatcher

        self.file("a/b/initial.txt")
        self.file("project/.git/initial.txt")
        events = queue.SimpleQueue()
        watcher = DirectoryWatcher(self.root, events, exclusions=self.settings.exclusions())
        watcher.start()
        try:
            self.assertTrue(watcher.ready.wait(4))
            changed = self.file("a/b/new.txt")
            lock = self.file("project/.git/index.lock")
            lock.unlink()
            received = []
            deadline = time.monotonic() + 1
            while time.monotonic() < deadline:
                try:
                    received.append(events.get(timeout=deadline - time.monotonic()))
                except queue.Empty:
                    break
            self.assertIn(FileChange(changed), received)
            self.assertFalse(any(isinstance(event, FolderChange) for event in received), received)
        finally:
            watcher.stop()
            watcher.join(timeout=2)
