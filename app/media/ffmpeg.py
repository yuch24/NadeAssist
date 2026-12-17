"""FFmpeg / FFprobe 定位与调用。

安全与稳健性要求（文档 7.4 / 11 / 13.1）：
* 使用参数数组调用，绝不拼接 shell 字符串。
* 支持取消：置位后终止子进程；进程注册到全局守卫，应用退出时统一清理，
  避免残留 ffmpeg 进程（P5 验收项）。
* 输出先写临时文件，校验通过后原子替换。
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Sequence

from ..domain.errors import CancelledError, DependencyMissingError, MediaFormatError


# ---------------------------------------------------------------------------
# 进程守卫：Windows Job Object（KILL_ON_JOB_CLOSE）+ atexit 兜底
# ---------------------------------------------------------------------------
class ProcessGuard:
    """跟踪所有子进程，退出时确保它们被终止。"""

    def __init__(self) -> None:
        self._procs: set[subprocess.Popen] = set()
        self._lock = threading.Lock()
        self._job = None
        self._installed = sys.platform == "win32"
        if sys.platform == "win32":
            self._job = self._create_job()

    @staticmethod
    def _create_job():
        try:
            import ctypes
            from ctypes import wintypes

            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            job = kernel32.CreateJobObjectW(None, None)
            if not job:
                return None

            class IO_COUNTERS(ctypes.Structure):
                _fields_ = [
                    ("ReadOperationCount", ctypes.c_uint64),
                    ("WriteOperationCount", ctypes.c_uint64),
                    ("OtherOperationCount", ctypes.c_uint64),
                    ("ReadTransferCount", ctypes.c_uint64),
                    ("WriteTransferCount", ctypes.c_uint64),
                    ("OtherTransferCount", ctypes.c_uint64),
                ]

            class JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
                _fields_ = [
                    ("PerProcessUserTimeLimit", ctypes.c_int64),
                    ("PerJobUserTimeLimit", ctypes.c_int64),
                    ("LimitFlags", wintypes.DWORD),
                    ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t),
                    ("ActiveProcessLimit", wintypes.DWORD),
                    ("Affinity", ctypes.c_size_t),
                    ("PriorityClass", wintypes.DWORD),
                    ("SchedulingClass", wintypes.DWORD),
                ]

            class JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
                _fields_ = [
                    ("BasicLimitInformation", JOBOBJECT_BASIC_LIMIT_INFORMATION),
                    ("IoInfo", IO_COUNTERS),
                    ("ProcessMemoryLimit", ctypes.c_size_t),
                    ("JobMemoryLimit", ctypes.c_size_t),
                    ("PeakProcessMemoryUsed", ctypes.c_size_t),
                    ("PeakJobMemoryUsed", ctypes.c_size_t),
                ]

            info = JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
            info.BasicLimitInformation.LimitFlags = 0x2000  # KILL_ON_JOB_CLOSE
            kernel32.SetInformationJobObject(
                job, 9, ctypes.byref(info), ctypes.sizeof(info)  # ExtendedLimitInformation
            )
            return job
        except Exception:
            return None

    def register(self, proc: subprocess.Popen) -> None:
        with self._lock:
            self._procs.add(proc)
        if self._job:
            try:
                import ctypes

                ctypes.WinDLL("kernel32", use_last_error=True).AssignProcessToJobObject(
                    self._job, int(proc._handle)  # type: ignore[attr-defined]
                )
            except Exception:
                pass

    def unregister(self, proc: subprocess.Popen) -> None:
        with self._lock:
            self._procs.discard(proc)

    def terminate_all(self) -> None:
        with self._lock:
            procs = list(self._procs)
            self._procs.clear()
        for proc in procs:
            try:
                if proc.poll() is None:
                    proc.kill()
            except Exception:
                pass

    def active_count(self) -> int:
        with self._lock:
            return len([p for p in self._procs if p.poll() is None])


_GUARD = ProcessGuard()


def process_guard() -> ProcessGuard:
    return _GUARD


# ---------------------------------------------------------------------------
# 工具定位
# ---------------------------------------------------------------------------
def _bundled_candidates(name: str) -> list[Path]:
    """便携版与 PyInstaller 均优先选用 EXE 旁的独立工具，不从工作目录加载。"""
    root = Path(sys.executable).parent
    bases = dict.fromkeys((root, Path(getattr(sys, "_MEIPASS", root))))
    return [base / folder / f"{name}.exe" for base in bases for folder in ("ffmpeg", "", "bin")]


def find_tool(name: str, override: str | None = None) -> str | None:
    if override:
        candidate = Path(override)
        if candidate.is_file():
            return str(candidate)
    for candidate in _bundled_candidates(name):
        if candidate.is_file():
            return str(candidate)
    found = shutil.which(name)
    if found:
        return found
    for guess in (
        Path("C:/ffmpeg/bin") / f"{name}.exe",
        Path(os.environ.get("LOCALAPPDATA", "")) / "NadeAssist" / "bin" / f"{name}.exe",
    ):
        if guess.is_file():
            return str(guess)
    return None


@dataclass(slots=True)
class Toolchain:
    ffmpeg: str | None
    ffprobe: str | None

    @property
    def complete(self) -> bool:
        return bool(self.ffmpeg and self.ffprobe)

    def require(self) -> tuple[str, str]:
        if not self.ffmpeg or not self.ffprobe:
            raise DependencyMissingError(
                "未找到 FFmpeg / FFprobe，无法处理视频。请在设置里指定路径或安装 FFmpeg。"
            )
        return self.ffmpeg, self.ffprobe


def detect_toolchain(ffmpeg_path: str | None = None, ffprobe_path: str | None = None) -> Toolchain:
    return Toolchain(
        ffmpeg=find_tool("ffmpeg", ffmpeg_path),
        ffprobe=find_tool("ffprobe", ffprobe_path),
    )


# ---------------------------------------------------------------------------
# 运行器
# ---------------------------------------------------------------------------
def _no_window_flags() -> int:
    if sys.platform == "win32":
        return 0x08000000  # CREATE_NO_WINDOW
    return 0


class Cancellation:
    """跨线程取消令牌。"""

    def __init__(self) -> None:
        self._event = threading.Event()

    def cancel(self) -> None:
        self._event.set()

    @property
    def cancelled(self) -> bool:
        return self._event.is_set()

    def raise_if_cancelled(self) -> None:
        if self._event.is_set():
            raise CancelledError()


ProgressCallback = Callable[[float], None]


class FFmpegRunner:
    """受管 FFmpeg 调用。返回 (returncode, stderr_tail)。"""

    def __init__(self, toolchain: Toolchain, *, total_duration_ms: int = 0) -> None:
        self.toolchain = toolchain
        self.total_duration_ms = max(0, total_duration_ms)

    def _run(
        self,
        tool: str,
        args: Sequence[str],
        *,
        cancel: Cancellation | None = None,
        on_progress: ProgressCallback | None = None,
    ) -> tuple[int, str]:
        cmd = [tool, *args]
        try:
            proc = subprocess.Popen(
                cmd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                creationflags=_no_window_flags(),
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
            )
        except FileNotFoundError as exc:
            raise DependencyMissingError("无法启动 FFmpeg 可执行文件", detail=str(exc)) from exc
        _GUARD.register(proc)
        collected: list[str] = []
        try:
            assert proc.stdout is not None
            for raw_line in proc.stdout:
                line = raw_line.rstrip("\r\n")
                if line:
                    collected.append(line)
                    if len(collected) > 400:
                        del collected[:200]
                    if on_progress and "time=" in line:
                        self._report_progress(line, on_progress)
                if cancel is not None and cancel.cancelled:
                    proc.kill()
                    raise CancelledError()
            code = proc.wait()
        finally:
            _GUARD.unregister(proc)
            if proc.poll() is None:
                proc.kill()
        return code, "\n".join(collected[-40:])

    def _report_progress(self, line: str, callback: ProgressCallback) -> None:
        if not self.total_duration_ms:
            return
        marker = "time="
        index = line.rfind(marker)
        if index < 0:
            return
        stamp = line[index + len(marker) :].split(" ")[0].strip()
        try:
            hours, minutes, seconds = stamp.split(":")
            elapsed_ms = (
                int(hours) * 3600 + int(minutes) * 60 + float(seconds)
            ) * 1000
        except (ValueError, IndexError):
            return
        callback(min(1.0, elapsed_ms / self.total_duration_ms))

    # ------------------------------------------------------------------ 命令
    def run_ffmpeg(
        self,
        args: Sequence[str],
        *,
        cancel: Cancellation | None = None,
        on_progress: ProgressCallback | None = None,
    ) -> None:
        ffmpeg, _ = self.toolchain.require()
        code, tail = self._run(ffmpeg, list(args), cancel=cancel, on_progress=on_progress)
        if code != 0:
            if cancel is not None and cancel.cancelled:
                raise CancelledError()
            raise MediaFormatError("FFmpeg 处理失败", detail=_short(tail))

    def run_ffprobe(self, args: Sequence[str], *, timeout: float = 120.0) -> str:
        """调用 ffprobe 并返回 **纯 stdout**。

        不能与 stderr 合并：ffprobe 的警告会污染 JSON 输出（必须分开捕获）。
        ffprobe 很快，用 subprocess.run + 超时即可，不需要进度回调。
        """
        _, ffprobe = self.toolchain.require()
        cmd = [ffprobe, *args]
        try:
            completed = subprocess.run(
                cmd,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
                creationflags=_no_window_flags(),
            )
        except FileNotFoundError as exc:
            raise DependencyMissingError("无法启动 FFprobe 可执行文件", detail=str(exc)) from exc
        except subprocess.TimeoutExpired as exc:
            raise MediaFormatError("读取媒体信息超时", detail=str(exc)) from exc
        if completed.returncode != 0:
            raise MediaFormatError(
                "无法读取媒体信息（文件可能损坏或格式不支持）",
                detail=_short(completed.stderr or completed.stdout),
            )
        output = (completed.stdout or "").strip()
        if not output:
            raise MediaFormatError("ffprobe 没有输出", detail=_short(completed.stderr))
        return output

    def version_string(self, which: str = "ffmpeg") -> str:
        tool = self.toolchain.ffmpeg if which == "ffmpeg" else self.toolchain.ffprobe
        if not tool:
            return ""
        try:
            out = subprocess.run(
                [tool, "-version"],
                capture_output=True,
                text=True,
                timeout=15,
                creationflags=_no_window_flags(),
            )
            return (out.stdout or "").splitlines()[0] if out.stdout else ""
        except (OSError, subprocess.SubprocessError):
            return ""

    def encoders(self) -> set[str]:
        if not self.toolchain.ffmpeg:
            return set()
        try:
            out = subprocess.run(
                [self.toolchain.ffmpeg, "-hide_banner", "-encoders"],
                capture_output=True,
                text=True,
                timeout=20,
                creationflags=_no_window_flags(),
            )
            names: set[str] = set()
            for line in (out.stdout or "").splitlines():
                parts = line.split()
                if len(parts) >= 2 and parts[0].startswith("V") or (parts and parts[0].startswith("A")):
                    names.add(parts[1])
            return names
        except (OSError, subprocess.SubprocessError):
            return set()


def _short(text: str, limit: int = 400) -> str:
    text = (text or "").strip()
    return text[-limit:] if len(text) > limit else text
