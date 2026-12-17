"""播放时钟和单帧邮箱。慢界面只丢旧预览帧，不堆积内存。"""
from __future__ import annotations

import threading
import time
from pathlib import Path

from ..domain.errors import AppError, to_app_error
from ..media.ffmpeg import Toolchain
from ..media.playback import FrameStream


class PlaybackService:
    def __init__(self, toolchain: Toolchain) -> None:
        self.toolchain = toolchain
        self.stream = None
        self.thread = None
        self.latest = None
        self.error: AppError | None = None
        self.done = False
        self.lock = threading.Lock()

    def start(self, path: Path, ms: int, rate: float) -> None:
        self.stop()
        stream = FrameStream(self.toolchain)
        self.stream = stream
        self.latest, self.error, self.done = None, None, False

        def run() -> None:
            clock = None
            try:
                for timestamp, data in stream.frames(path, ms):
                    if clock is None:
                        clock = time.monotonic()
                    delay = clock + (timestamp-ms)/1000/rate - time.monotonic()
                    if stream.cancelled.wait(max(0, delay)):
                        break
                    with self.lock:
                        self.latest = (timestamp, data)
            except Exception as exc:
                self.error = to_app_error(exc)
            finally:
                self.done = True

        self.thread = threading.Thread(target=run, name="local-video-preview", daemon=True)
        self.thread.start()

    def take_frame(self) -> tuple[int, bytes] | None:
        with self.lock:
            frame, self.latest = self.latest, None
            return frame

    def stop(self) -> None:
        if self.stream:
            self.stream.stop()
        if self.thread:
            self.thread.join(timeout=3)
        self.thread = None
