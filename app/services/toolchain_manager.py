"""统一第三方工具管理：FFmpeg / FFprobe / yt-dlp / PySide6。

查找顺序（与产品约定一致）：
1. 用户在设置中指定的路径；
2. 软件内置工具（便携包 `ffmpeg/`、PyInstaller `_MEIPASS`）；
3. 系统 PATH；
4. 都没有 → 返回缺失状态，由界面提示用户配置。

所有探测都跑在调用线程里（通常为界面刷新或诊断），带超时，不执行包外任意程序；
剪辑/播放等业务模块只读取这里的结果，不各自 `which()`。
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

from ..context import AppContext

_VERSION_RE = re.compile(r"version\s+(\S+)", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class ToolStatus:
    key: str
    label: str
    available: bool
    source: str = "missing"
    path: str = ""
    version: str = ""
    detail: str = ""
    capabilities: tuple[str, ...] = field(default_factory=tuple)

    @property
    def source_label(self) -> str:
        return {
            "user": "用户指定",
            "bundled": "软件内置",
            "path": "系统 PATH",
            "module": "内置模块",
            "missing": "未找到",
        }.get(self.source, self.source)


def _no_window() -> int:
    return 0x08000000 if sys.platform == "win32" else 0


def _run(cmd: list[str], timeout: float = 8.0) -> str:
    try:
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            creationflags=_no_window(),
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return (result.stdout or "") + (result.stderr or "")


def _first_line(text: str) -> str:
    return next((line.strip() for line in text.splitlines() if line.strip()), "")


def _version_of(text: str) -> str:
    match = _VERSION_RE.search(text or "")
    return match.group(1) if match else ""


class ToolchainManager:
    """统一探测与展示第三方工具状态。结果缓存到下次 refresh。"""

    def __init__(self, ctx: AppContext) -> None:
        self.ctx = ctx
        self._statuses: dict[str, ToolStatus] | None = None
        self._encoders: set[str] | None = None

    # ------------------------------------------------------------------ 查询
    def statuses(self, *, refresh: bool = False) -> list[ToolStatus]:
        if self._statuses is None or refresh:
            self.refresh()
        assert self._statuses is not None
        order = ("ffmpeg", "ffprobe", "ytdlp", "pyside6")
        return [self._statuses[key] for key in order]

    def get(self, key: str) -> ToolStatus:
        return next((item for item in self.statuses() if item.key == key), ToolStatus(key, key, False))

    def ffmpeg(self) -> ToolStatus:
        return self.get("ffmpeg")

    def ffprobe(self) -> ToolStatus:
        return self.get("ffprobe")

    def ytdlp(self) -> ToolStatus:
        return self.get("ytdlp")

    def encoders(self, *, refresh: bool = False) -> set[str]:
        if self._encoders is None or refresh:
            status = self.ffmpeg()
            if not status.available:
                self._encoders = set()
            else:
                output = _run([status.path, "-hide_banner", "-encoders"], timeout=12)
                found: set[str] = set()
                for line in output.splitlines():
                    parts = line.split()
                    if len(parts) >= 2 and parts[0].startswith(("V", "A", "S")):
                        found.add(parts[1])
                self._encoders = found
        return self._encoders or set()

    def supports(self, encoder: str) -> bool:
        return encoder in self.encoders()

    def summary(self) -> str:
        parts = []
        for status in self.statuses():
            parts.append(f"{status.label} {'✓' if status.available else '✗'}")
        return " · ".join(parts)

    # ------------------------------------------------------------------ 探测
    def refresh(self) -> list[ToolStatus]:
        settings = self.ctx.settings
        ffmpeg = self._detect_binary(
            "ffmpeg", settings.ffmpeg_path, label="FFmpeg"
        )
        ffprobe = self._detect_binary(
            "ffprobe", settings.ffprobe_path, label="FFprobe"
        )
        self._statuses = {
            "ffmpeg": ffmpeg,
            "ffprobe": ffprobe,
            "ytdlp": self._detect_ytdlp(),
            "pyside6": self._detect_pyside6(),
        }
        self._encoders = None
        return self.statuses()

    def _detect_binary(self, name: str, user_path: str, *, label: str) -> ToolStatus:
        candidate, source = self._locate(name, user_path)
        if candidate is None:
            return ToolStatus(
                name,
                label,
                False,
                "missing",
                detail="可在设置中指定路径，或把工具放到软件目录/系统 PATH",
            )
        output = _run([candidate, "-version"])
        version = _version_of(output)
        if not version:
            return ToolStatus(
                name,
                label,
                False,
                source,
                path=candidate,
                detail="无法运行或版本输出异常",
            )
        return ToolStatus(name, label, True, source, path=candidate, version=version)

    def _locate(self, name: str, user_path: str) -> tuple[str | None, str]:
        if user_path:
            path = Path(user_path)
            if path.is_file():
                return str(path), "user"
        for candidate in self._bundled(name):
            if candidate.is_file():
                return str(candidate), "bundled"
        found = shutil.which(name)
        if found:
            return found, "path"
        # 兼容旧安装位置，但不再扫描整盘
        for guess in (
            Path("C:/ffmpeg/bin") / f"{name}.exe",
            Path(os.environ.get("LOCALAPPDATA", "")) / "NadeAssist" / "bin" / f"{name}.exe",
        ):
            if guess.is_file():
                return str(guess), "path"
        return None, "missing"

    @staticmethod
    def _bundled(name: str) -> list[Path]:
        root = Path(sys.executable).parent
        bases = dict.fromkeys((root, Path(getattr(sys, "_MEIPASS", root))))
        return [base / folder / f"{name}.exe" for base in bases for folder in ("ffmpeg", "", "bin")]

    @staticmethod
    def _detect_ytdlp() -> ToolStatus:
        try:
            import yt_dlp  # type: ignore

            version = getattr(getattr(yt_dlp, "version", None), "__version__", "")
            path = getattr(yt_dlp, "__file__", "") or ""
            return ToolStatus(
                "ytdlp", "yt-dlp", bool(version), "module", path=path, version=version or "unknown"
            )
        except Exception:  # noqa: BLE001 - 缺失时可只用本地文件
            return ToolStatus(
                "ytdlp", "yt-dlp", False, "missing", detail="未安装 yt-dlp：仅本地导入与书签可用"
            )

    @staticmethod
    def _detect_pyside6() -> ToolStatus:
        try:
            import PySide6  # type: ignore

            version = getattr(PySide6, "__version__", "")
            return ToolStatus(
                "pyside6", "PySide6", bool(version), "module",
                path=getattr(PySide6, "__file__", "") or "", version=version,
            )
        except Exception:  # noqa: BLE001
            return ToolStatus("pyside6", "PySide6", False, "missing")

    # ------------------------------------------------------------------ 操作
    def apply_paths(self, ffmpeg_path: str, ffprobe_path: str) -> list[ToolStatus]:
        """保存用户路径并刷新上下文中的运行器。"""
        self.ctx.settings.ffmpeg_path = ffmpeg_path.strip()
        self.ctx.settings.ffprobe_path = ffprobe_path.strip()
        self.ctx.settings.save(self.ctx.settings_repo)
        self.ctx.refresh_toolchain()
        return self.refresh()
