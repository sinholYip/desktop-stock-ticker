from __future__ import annotations

import ctypes
import sys
from ctypes import wintypes
from typing import Callable

from PySide6.QtCore import QAbstractNativeEventFilter, Qt

WM_HOTKEY = 0x0312
MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000

_MOD_NAME_MAP = {
    "CTRL": MOD_CONTROL,
    "CONTROL": MOD_CONTROL,
    "ALT": MOD_ALT,
    "SHIFT": MOD_SHIFT,
    "WIN": MOD_WIN,
    "META": MOD_WIN,
}

_SPECIAL_VK_MAP: dict[str, int] = {
    "SPACE": 0x20,
    "TAB": 0x09,
    "ENTER": 0x0D,
    "RETURN": 0x0D,
    "ESC": 0x1B,
    "ESCAPE": 0x1B,
    "BACKSPACE": 0x08,
    "INSERT": 0x2D,
    "DELETE": 0x2E,
    "HOME": 0x24,
    "END": 0x23,
    "PAGEUP": 0x21,
    "PAGEDOWN": 0x22,
    "UP": 0x26,
    "DOWN": 0x28,
    "LEFT": 0x25,
    "RIGHT": 0x27,
    "`": 0xC0,
    "-": 0xBD,
    "=": 0xBB,
    "[": 0xDB,
    "]": 0xDD,
    "\\": 0xDC,
    ";": 0xBA,
    "'": 0xDE,
    ",": 0xBC,
    ".": 0xBE,
    "/": 0xBF,
}
for _i in range(1, 13):
    _SPECIAL_VK_MAP[f"F{_i}"] = 0x6F + _i  # F1=0x70 .. F12=0x7B

_QT_KEY_TO_NAME: dict[int, str] = {
    Qt.Key_Space: "Space",
    Qt.Key_Tab: "Tab",
    Qt.Key_Return: "Enter",
    Qt.Key_Enter: "Enter",
    Qt.Key_Insert: "Insert",
    Qt.Key_Delete: "Delete",
    Qt.Key_Home: "Home",
    Qt.Key_End: "End",
    Qt.Key_PageUp: "PageUp",
    Qt.Key_PageDown: "PageDown",
    Qt.Key_Up: "Up",
    Qt.Key_Down: "Down",
    Qt.Key_Left: "Left",
    Qt.Key_Right: "Right",
    Qt.Key_QuoteLeft: "`",
    Qt.Key_Minus: "-",
    Qt.Key_Equal: "=",
    Qt.Key_BracketLeft: "[",
    Qt.Key_BracketRight: "]",
    Qt.Key_Backslash: "\\",
    Qt.Key_Semicolon: ";",
    Qt.Key_Apostrophe: "'",
    Qt.Key_Comma: ",",
    Qt.Key_Period: ".",
    Qt.Key_Slash: "/",
}
for _i in range(1, 13):
    _QT_KEY_TO_NAME[getattr(Qt, f"Key_F{_i}")] = f"F{_i}"


def parse_hotkey(shortcut: str) -> tuple[int, int] | None:
    """将 'Ctrl+Alt+Q' / 'Alt+P' / 'F9' 解析为 Windows (modifiers, vk)，无效返回 None"""
    text = shortcut.strip()
    if not text:
        return None
    parts = [p.strip() for p in text.split("+") if p.strip()]
    if not parts:
        return None

    mods = 0
    main_key = ""
    for p in parts:
        up = p.upper()
        if up in _MOD_NAME_MAP:
            mods |= _MOD_NAME_MAP[up]
        else:
            if main_key:
                return None  # 不允许多个主键
            main_key = up

    if not main_key:
        return None

    vk: int | None = None
    if len(main_key) == 1 and ("A" <= main_key <= "Z" or "0" <= main_key <= "9"):
        vk = ord(main_key)
    elif main_key in _SPECIAL_VK_MAP:
        vk = _SPECIAL_VK_MAP[main_key]

    if vk is None:
        return None

    # 防止单独绑定字母/数字误拦截正常打字：无修饰键时仅允许 F1-F12
    is_fn_key = 0x70 <= vk <= 0x7B
    if mods == 0 and not is_fn_key:
        return None

    return mods, vk


def format_qt_key_event(key: int, modifiers: Qt.KeyboardModifiers) -> str | None:
    """将 Qt KeyEvent 转为规范快捷键字符串（如 'Alt+Q'、'Ctrl+Shift+H'、'F9'）"""
    if key in (Qt.Key_Control, Qt.Key_Shift, Qt.Key_Alt, Qt.Key_Meta, Qt.Key_unknown):
        return None

    key_name: str | None = None
    if Qt.Key_A <= key <= Qt.Key_Z:
        key_name = chr(key)
    elif Qt.Key_0 <= key <= Qt.Key_9:
        key_name = chr(key)
    elif key in _QT_KEY_TO_NAME:
        key_name = _QT_KEY_TO_NAME[key]

    if not key_name:
        return None

    parts: list[str] = []
    if modifiers & Qt.ControlModifier:
        parts.append("Ctrl")
    if modifiers & Qt.AltModifier:
        parts.append("Alt")
    if modifiers & Qt.ShiftModifier:
        parts.append("Shift")
    if modifiers & Qt.MetaModifier:
        parts.append("Win")

    is_fn = key_name.startswith("F") and key_name[1:].isdigit()
    if not parts and not is_fn:
        return None

    parts.append(key_name)
    return "+".join(parts)


class WindowsHotkeyFilter(QAbstractNativeEventFilter):
    """监听并支持热更新多个 Windows 原生全局热键，以及单实例唤起消息"""

    def __init__(self) -> None:
        super().__init__()
        self._callbacks: dict[int, Callable[[], None]] = {}
        self._custom_msgs: dict[int, Callable[[], None]] = {}

    def register_custom_message(self, msg_name: str, callback: Callable[[], None]) -> int:
        if sys.platform != "win32":
            return 0
        try:
            msg_id = int(ctypes.windll.user32.RegisterWindowMessageW(msg_name))
            if msg_id:
                self._custom_msgs[msg_id] = callback
            return msg_id
        except Exception:
            return 0

    def register_shortcut(self, hotkey_id: int, shortcut: str, callback: Callable[[], None]) -> bool:
        if sys.platform != "win32":
            return False
        parsed = parse_hotkey(shortcut)
        if parsed is None:
            return False
        mods, vk = parsed
        try:
            ok = ctypes.windll.user32.RegisterHotKey(None, hotkey_id, mods | MOD_NOREPEAT, vk)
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
                if msg.message in self._custom_msgs:
                    self._custom_msgs[msg.message]()
                    return True, 0
            except Exception:
                pass
        return False, 0
