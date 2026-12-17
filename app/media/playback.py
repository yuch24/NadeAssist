"""有界内存的静音流式解码；仅处理本地文件，不修改原片。"""
from __future__ import annotations

import subprocess
import threading
import time
from pathlib import Path
from typing import Iterator

from ..domain.errors import MediaFormatError, to_app_error
from .ffmpeg import Toolchain, _no_window_flags, process_guard


class FrameStream:
    width = 640
    height = 360
    fps = 25

    def __init__(self, toolchain: Toolchain) -> None:
        self.toolchain = toolchain
        self.proc = None
        self.cancelled = threading.Event()

    def frames(self, path: Path, start_ms: int) -> Iterator[tuple[int, bytes]]:
        ffmpeg, _ = self.toolchain.require()
        args = [ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-ss", f"{start_ms/1000:.3f}", "-i", str(path), "-an", "-vf", "scale=640:360:force_original_aspect_ratio=decrease,pad=640:360:(ow-iw)/2:(oh-ih)/2,fps=25", "-pix_fmt", "rgb24", "-f", "rawvideo", "pipe:1"]
        try:
            self.proc = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, creationflags=_no_window_flags())
            process_guard().register(self.proc)
            if self.cancelled.is_set():
                self.stop()
                return
            size = self.width*self.height*3
            index = 0
            while not self.cancelled.is_set():
                data = self.proc.stdout.read(size)
                if not data:
                    break
                if len(data) != size:
                    if self.cancelled.is_set():
                        break
                    raise MediaFormatError("预览解码帧不完整")
                yield start_ms + index*40, data
                index += 1
            code = self.proc.wait(timeout=5)
            if code != 0 and not self.cancelled.is_set():
                raise MediaFormatError("视频无法连续解码，可尝试逐帧查看")
        except OSError as exc:
            raise to_app_error(exc) from exc
        finally:
            self.stop()
            if self.proc:
                process_guard().unregister(self.proc)
                if self.proc.stdout:
                    self.proc.stdout.close()

    def stop(self) -> None:
        self.cancelled.set()
        proc = self.proc
        if proc and proc.poll() is None:
            try:
                proc.kill()
                proc.wait(timeout=3)
            except (OSError, subprocess.TimeoutExpired):
                pass
