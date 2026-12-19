"""Temporarily lower CPU and I/O priority for a Windows worker thread."""

import logging
from collections.abc import Iterator
from contextlib import contextmanager

import pywintypes
import win32api
import win32con
import win32process

logger = logging.getLogger(__name__)


@contextmanager
def background_thread() -> Iterator[None]:
    """Restore the pooled worker's priority only if this call entered background mode."""
    thread = win32api.GetCurrentThread()
    try:
        win32process.SetThreadPriority(thread, win32con.THREAD_MODE_BACKGROUND_BEGIN)
    except pywintypes.error as exc:
        logger.warning("Cannot enter thread background mode: %s", exc)
        yield
        return
    try:
        yield
    finally:
        try:
            win32process.SetThreadPriority(thread, win32con.THREAD_MODE_BACKGROUND_END)
        except pywintypes.error as exc:
            logger.warning("Cannot leave thread background mode: %s", exc)
