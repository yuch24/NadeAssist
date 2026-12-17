"""全局快捷键（Windows RegisterHotKey）。

只用于呼出本应用的查询窗口，**不发送任何游戏按键、不注入进程**（文档 3.2）。
注册失败时返回明确原因（如被其它程序占用），界面回退到窗口内快捷键。
"""

from __future__ import annotations

import ctypes
import sys
from ctypes import wintypes

from PySide6.QtCore import QAbstractNativeEventFilter, QObject, Signal

WM_HOTKEY = 0x0312
MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000

_MODIFIERS = {
    "ctrl": MOD_CONTROL,
    "control": MOD_CONTROL,
    "alt": MOD_ALT,
    "shift": MOD_SHIFT,
    "win": MOD_WIN,
    "meta": MOD_WIN,
}

_VK = {
    **{f"f{i}": 0x6F + i for i in range(1, 25)},
    "insert": 0x2D,
    "delete": 0x2E,
    "home": 0x24,
    "end": 0x23,
    "pageup": 0x21,
    "pagedown": 0x22,
    "space": 0x20,
    "tab": 0x09,
    **{chr(code).lower(): 0x41 + (code - ord("A")) for code in range(ord("A"), ord("Z") + 1)},
    **{str(digit): 0x30 + digit for digit in range(10)},
}


def parse_hotkey(text: str) -> tuple[int, int] | None:
    """把 ``Ctrl+Alt+F8`` 解析为 (modifiers, vk)。"""
    if not text:
        return None
    parts = [p.strip().lower() for p in str(text).replace("-", "+").split("+") if p.strip()]
    if not parts:
        return None
    key = parts[-1]
    vk = _VK.get(key)
    if vk is None:
        return None
    modifiers = 0
    for part in parts[:-1]:
        value = _MODIFIERS.get(part)
        if value is None:
            return None
        modifiers |= value
    return modifiers | MOD_NOREPEAT, vk


class HotkeyManager(QObject, QAbstractNativeEventFilter):
    activated = Signal()

    def __init__(self, parent: QObject | None = None) -> None:
        QObject.__init__(self, parent)
        QAbstractNativeEventFilter.__init__(self)
        self._registered: list[int] = []
        self._installed = False
        self._last_error = ""

    # ------------------------------------------------------------------ API
    @property
    def last_error(self) -> str:
        return self._last_error

    def supported(self) -> bool:
        return sys.platform == "win32"

    def register(self, hotkey: str, hotkey_id: int = 1) -> bool:
        if not self.supported():
            self._last_error = "当前平台不支持全局快捷键，已改用窗口内快捷键"
            return False
        parsed = parse_hotkey(hotkey)
        if parsed is None:
            self._last_error = f"无法识别快捷键：{hotkey}"
            return False
        # 新键成功注册后再释放旧键，冲突时原来的快捷键仍然可用。
        if self._registered and getattr(self, "_binding", None) == parsed:
            self._last_error = ""
            return True
        if hotkey_id in self._registered:
            hotkey_id += 100
        modifiers, vk = parsed
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        ok = user32.RegisterHotKey(None, hotkey_id, modifiers, vk)
        if not ok:
            error = ctypes.get_last_error()
            self._last_error = (
                f"快捷键 {hotkey} 注册失败（Windows 错误 {error}），可能被其它程序占用"
            )
            return False
        self.unregister()
        self._binding = parsed
        self._registered.append(hotkey_id)
        self._install_filter()
        self._last_error = ""
        return True

    def unregister(self) -> None:
        if self._installed:
            from PySide6.QtCore import QCoreApplication
            app = QCoreApplication.instance()
            if app is not None:
                app.removeNativeEventFilter(self)
            self._installed = False
        if not self.supported():
            return
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        for hotkey_id in self._registered:
            user32.UnregisterHotKey(None, hotkey_id)
        self._registered.clear()

    def nativeEventFilter(self, event_type, message):  # noqa: N802 - Qt 覆写
        try:
            name = bytes(event_type) if not isinstance(event_type, str) else event_type.encode()
        except (TypeError, ValueError):
            return False, 0
        if name in (b"windows_generic_MSG", b"windows_dispatcher_MSG"):
            try:
                msg = wintypes.MSG.from_address(int(message))
            except (TypeError, ValueError):
                return False, 0
            if msg.message == WM_HOTKEY and msg.wParam in self._registered:
                self.activated.emit()
                return True, 0
        return False, 0

    # ------------------------------------------------------------------ 内部
    def _install_filter(self) -> None:
        if self._installed or not self.supported():
            return
        try:
            from PySide6.QtWidgets import QApplication

            app = QApplication.instance()
            if app is not None:
                app.installNativeEventFilter(self)
                self._installed = True
        except Exception:  # pragma: no cover - 非 GUI 环境
            pass
