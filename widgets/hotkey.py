from __future__ import annotations

import ctypes
import sys
from ctypes import wintypes
from typing import Callable

from PySide6.QtCore import QAbstractNativeEventFilter

WM_HOTKEY = 0x0312
MOD_ALT = 0x0001
MOD_NOREPEAT = 0x4000
VK_Q = 0x51
VK_P = 0x50


class WindowsHotkeyFilter(QAbstractNativeEventFilter):
    """监听多个 Windows 原生全局热键（如 Alt+Q 老板键、Alt+P 解除/切换鼠标穿透）"""

    def __init__(self) -> None:
        super().__init__()
        self._callbacks: dict[int, Callable[[], None]] = {}

    def register(self, hotkey_id: int, modifiers: int, vk: int, callback: Callable[[], None]) -> bool:
        if sys.platform != "win32":
            return False
        try:
            ok = ctypes.windll.user32.RegisterHotKey(None, hotkey_id, modifiers | MOD_NOREPEAT, vk)
            if ok:
                self._callbacks[hotkey_id] = callback
                return True
        except Exception:
            pass
        return False

    def unregister_all(self) -> None:
        if sys.platform != "win32":
            return
        for hid in list(self._callbacks.keys()):
            try:
                ctypes.windll.user32.UnregisterHotKey(None, hid)
            except Exception:
                pass
        self._callbacks.clear()

    def nativeEventFilter(self, eventType, message):  # noqa: N802
        if sys.platform == "win32" and eventType in (b"windows_generic_MSG", b"windows_dispatcher_MSG"):
            try:
                msg = wintypes.MSG.from_address(int(message))
                if msg.message == WM_HOTKEY and msg.wParam in self._callbacks:
                    self._callbacks[msg.wParam]()
                    return True, 0
            except Exception:
                pass
        return False, 0
