"""手动切换 Edge 休息窗口。只用系统窗口接口，不发送按键或读取游戏状态。"""
from __future__ import annotations

import ctypes
import os
import sys
from ctypes import wintypes
from pathlib import Path

from PySide6.QtCore import QObject, QProcess, QTimer, Signal

from ..context import AppContext
from ..services.map_resource_service import MapResourceService
from .hotkey import HotkeyManager, parse_hotkey

SITES = {"抖音": "https://www.douyin.com/", "哔哩哔哩": "https://www.bilibili.com/"}


def _api():
    user = ctypes.windll.user32
    user.GetForegroundWindow.restype = wintypes.HWND
    return user


def foreground() -> int:
    return int(_api().GetForegroundWindow() or 0) if sys.platform == "win32" else 0


def restore(handle: int) -> bool:
    if not handle or sys.platform != "win32":
        return False
    user = _api()
    hwnd = wintypes.HWND(handle)
    if not user.IsWindow(hwnd):
        return False
    if user.IsIconic(hwnd):
        user.ShowWindowAsync(hwnd, 9)
    return bool(user.SetForegroundWindow(hwnd))


def _edge_path() -> Path | None:
    for key in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA"):
        if base := os.getenv(key):
            path = Path(base) / "Microsoft/Edge/Application/msedge.exe"
            if path.is_file():
                return path
    return None


def _browser_window(handle: int, site: str) -> bool:
    if not handle:
        return False
    user, hwnd = _api(), wintypes.HWND(handle)
    cls = ctypes.create_unicode_buffer(96)
    title = ctypes.create_unicode_buffer(512)
    user.GetClassNameW(hwnd, cls, len(cls))
    user.GetWindowTextW(hwnd, title, len(title))
    return cls.value == "Chrome_WidgetWin_1" and site in title.value


class BreakPlugin(QObject):
    notice = Signal(str)

    def __init__(self, ctx: AppContext, parent=None) -> None:
        super().__init__(parent)
        self.prefs = MapResourceService(ctx)
        self.key = HotkeyManager(self)
        self.key.activated.connect(self.toggle)
        self.site = self.prefs.get_ui("break.site", "抖音")
        self.shortcut = self.prefs.get_ui("break.hotkey", "F9")
        self.enabled = self.prefs.get_ui("break.enabled") == "1"
        self.browser = self.previous = self.ticks = 0
        self.wait = QTimer(self)
        self.wait.setInterval(200)
        self.wait.timeout.connect(self.capture)

    def configure(self, enabled: bool, shortcut: str, site: str, quick: str) -> str:
        if enabled:
            if site not in SITES or not parse_hotkey(shortcut):
                return "请检查网站和快捷键。"
            if parse_hotkey(shortcut) == parse_hotkey(quick):
                return "与道具库快捷键冲突，请换一个快捷键。"
            if not _edge_path():
                return "没有找到 Microsoft Edge，请检查安装位置。"
            if not self.key.register(shortcut, hotkey_id=2):
                return self.key.last_error
        else:
            self.shutdown()
        if site != self.site:
            self.wait.stop()
            self.browser = self.previous = 0
        self.enabled, self.shortcut, self.site = enabled, shortcut, site
        self.prefs.set_ui("break.site", site)
        self.prefs.set_ui("break.hotkey", shortcut)
        self.prefs.set_ui("break.enabled", str(int(enabled)))
        return ""

    def toggle(self) -> None:
        if not self.enabled or self.wait.isActive() or self.site not in SITES:
            return
        current = foreground()
        if self.browser and not _api().IsWindow(wintypes.HWND(self.browser)):
            self.browser = 0
        if current and current == self.browser:
            _api().ShowWindowAsync(wintypes.HWND(self.browser), 6)
            if not restore(self.previous):
                self.notice.emit("已收起休息页，如未返回请手动切回游戏。")
            return
        self.previous = current
        if self.browser:
            if not restore(self.browser):
                self.notice.emit("系统未允许切换，请从任务栏打开休息页。")
            return
        path = _edge_path()
        if not path:
            self.notice.emit("未找到 Edge。")
            return
        # 只认本次启动后新出现的窗口，避免把已有浏览器窗口最小化。
        self.before = set()
        callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def remember(hwnd: int, _: int) -> bool:
            self.before.add(hwnd)
            return True
        _api().EnumWindows(callback_type(remember), 0)
        ok, _pid = QProcess.startDetached(str(path), ["--app=" + SITES[self.site] + "#nadeassist-break"])
        if not ok:
            self.notice.emit("Edge 启动失败，请检查安装。")
            return
        self.ticks = 0
        self.wait.start()

    def capture(self) -> None:
        self.ticks += 1
        active = foreground()
        if active not in self.before and _browser_window(active, self.site):
            self.browser = active
            self.wait.stop()
        elif self.ticks >= 45:
            self.wait.stop()
            self.notice.emit("未识别到新的休息窗口，请手动切换。")

    def shutdown(self) -> None:
        self.wait.stop()
        self.key.unregister()
        self.browser = self.previous = 0
