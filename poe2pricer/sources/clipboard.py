"""Watch the clipboard for item text copied from PoE2 (hover an item, press Ctrl+C).

Windows uses the Win32 API through ctypes (no extra dependency) and the
clipboard sequence number, so we only read when the clipboard actually changes.
Other platforms fall back to polling with pyperclip.
"""

from __future__ import annotations

import logging
import sys
import threading
import time
from typing import Callable

log = logging.getLogger(__name__)


class _WinClipboard:
    CF_UNICODETEXT = 13

    def __init__(self) -> None:
        import ctypes
        from ctypes import wintypes

        self.ctypes = ctypes
        self.user32 = ctypes.WinDLL("user32", use_last_error=True)
        self.kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self.user32.OpenClipboard.argtypes = [wintypes.HWND]
        self.user32.OpenClipboard.restype = wintypes.BOOL
        self.user32.GetClipboardData.argtypes = [wintypes.UINT]
        self.user32.GetClipboardData.restype = ctypes.c_void_p
        self.user32.CloseClipboard.restype = wintypes.BOOL
        self.user32.GetClipboardSequenceNumber.restype = wintypes.DWORD
        self.kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
        self.kernel32.GlobalLock.restype = ctypes.c_void_p
        self.kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]

    def sequence(self) -> int:
        return int(self.user32.GetClipboardSequenceNumber())

    def read(self) -> str | None:
        for _ in range(10):  # another program may hold the clipboard for a moment
            if self.user32.OpenClipboard(None):
                break
            time.sleep(0.02)
        else:
            return None
        try:
            handle = self.user32.GetClipboardData(self.CF_UNICODETEXT)
            if not handle:
                return None
            ptr = self.kernel32.GlobalLock(handle)
            if not ptr:
                return None
            try:
                return self.ctypes.wstring_at(ptr)
            finally:
                self.kernel32.GlobalUnlock(handle)
        finally:
            self.user32.CloseClipboard()


class _PyperclipClipboard:
    def __init__(self) -> None:
        try:
            import pyperclip
        except ImportError as exc:
            raise RuntimeError("clipboard watching on this OS needs: pip install pyperclip") from exc
        self.pyperclip = pyperclip

    def sequence(self) -> int:
        text = self.read()
        return hash(text)

    def read(self) -> str | None:
        try:
            return self.pyperclip.paste()
        except Exception:  # pyperclip raises various platform errors
            return None


def make_clipboard():
    return _WinClipboard() if sys.platform == "win32" else _PyperclipClipboard()


def watch_clipboard(on_text: Callable[[str], None], stop: threading.Event, interval: float = 0.15) -> None:
    clip = make_clipboard()
    last_seq = clip.sequence()
    log.info("watching the clipboard - hover items in game and press Ctrl+C")
    while not stop.is_set():
        try:
            seq = clip.sequence()
            if seq != last_seq:
                last_seq = seq
                text = clip.read()
                if text and text.lstrip().startswith("Item Class:"):
                    on_text(text)
        except Exception:  # never let a clipboard hiccup kill the watcher
            log.exception("clipboard read failed")
        stop.wait(interval)
