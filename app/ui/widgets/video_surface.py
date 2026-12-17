"""离屏和远程桌面视频帧表面：暂停时也随窗口等比缩放。"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QLabel, QSizePolicy, QWidget


class VideoFrameLabel(QLabel):
    def __init__(self, text: str = "", parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self._source_frame: QPixmap | None = None
        # 解码帧不参与最小尺寸计算，否则缩小窗口会被上一帧撑开。
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)

    def setPixmap(self, pixmap: QPixmap) -> None:  # noqa: N802
        self._source_frame = pixmap
        self._fit_frame()

    def setText(self, text: str) -> None:  # noqa: N802
        self._source_frame = None
        super().setText(text)

    def _fit_frame(self) -> None:
        if self._source_frame is not None and not self._source_frame.isNull():
            super().setPixmap(self._source_frame.scaled(
                self.size(), Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            ))

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._fit_frame()
