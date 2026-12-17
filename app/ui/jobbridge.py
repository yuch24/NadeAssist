"""后台任务事件的 Qt 桥接。

任务队列在后台线程回调，这里转成 Qt 信号，自动排队到界面线程，
避免任何跨线程直接操作控件。
"""

from __future__ import annotations

from PySide6.QtCore import QObject, Signal

from ..jobs.queue import JobEvent, JobQueue


class JobBridge(QObject):
    event = Signal(object)  # JobEvent

    def __init__(self, queue: JobQueue, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.queue = queue
        queue.add_listener(self._on_event)

    def _on_event(self, event: JobEvent) -> None:
        self.event.emit(event)
