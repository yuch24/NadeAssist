"""逐帧定位走线程池，主线程仅接收整数毫秒位置。"""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QObject, QRunnable, Signal

from ...domain.errors import to_app_error
from ...services.frame_step_service import FrameStepService


class StepSignals(QObject):
    ready = Signal(int, int)
    failed = Signal(int, str)


class StepJob(QRunnable):
    def __init__(self, toolchain, path: Path, ms: int, direction: int, request: int) -> None:
        super().__init__()
        self.service = FrameStepService(toolchain)
        self.path, self.ms, self.direction, self.request = path, ms, direction, request
        self.signals = StepSignals()

    def run(self) -> None:
        try:
            ms = self.service.neighbor(self.path, self.ms, self.direction)
        except Exception as exc:
            self.signals.failed.emit(self.request, str(to_app_error(exc)))
        else:
            self.signals.ready.emit(self.request, ms)
