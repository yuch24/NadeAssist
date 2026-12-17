"""从卡片的非破坏性 EDL 或已渲染短片观看视频；关键帧放大预览。"""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QDialog, QLabel, QMessageBox, QPushButton, QScrollArea, QVBoxLayout

from ...services.lineup_service import LineupService
from .frame_preview import FrameLoader
from .video_player import VideoPlayer


class VideoDialog(QDialog):
    """教学视频：**只播放剪辑好的短片**，短片缺失时提供重新生成，绝不回退到完整原视频。"""

    def __init__(self, ctx, lineup_id: str, parent=None) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self.lineup_id = lineup_id
        self.setWindowTitle("教学短片")
        self.resize(960, 680)
        layout = QVBoxLayout(self)
        self.loader = FrameLoader(ctx.toolchain, self)
        self.preview = VideoPlayer(self.loader, self)
        layout.addWidget(self.preview, 1)
        self.hint = QLabel("")
        self.hint.setObjectName("Hint")
        self.hint.setWordWrap(True)
        layout.addWidget(self.hint)
        self.regen_button = QPushButton("重新生成教学短片")
        self.regen_button.clicked.connect(self._regenerate)
        layout.addWidget(self.regen_button)
        self._load()
        self.finished.connect(self._shutdown)

    def _load(self) -> None:
        clip = LineupService(self.ctx).teaching_clip(self.lineup_id)
        if clip is None:
            self.preview.set_source(None, 0)
            self.hint.setText(
                "这张卡片没有可用的教学短片（可能是图文道具，或短片文件丢失）。"
                "如果保存过剪辑区间，可以点下方按钮重新生成。"
            )
            self.regen_button.setVisible(True)
            return
        path, duration = clip
        self.preview.set_source(path, duration)
        self.preview.set_play_ranges([])
        self.hint.setText(f"正在播放剪辑后的教学短片：{duration} ms（不是完整原视频）")
        self.regen_button.setVisible(False)

    def _regenerate(self) -> None:
        try:
            _path, duration = LineupService(self.ctx).regenerate_clip(self.lineup_id)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "生成失败", str(exc))
            return
        self._load()
        self.hint.setText(f"短片已重新生成：{duration} ms")

    def _shutdown(self) -> None:
        self.preview.shutdown()
        self.loader.pool.waitForDone(5000)


class ImagePreviewDialog(QDialog):
    """关键帧放大预览（保持原始比例，不拉伸）。"""

    def __init__(self, path: str, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("关键帧预览")
        self.resize(960, 640)
        layout = QVBoxLayout(self)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        label = QLabel()
        label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        pixmap = QPixmap(path)
        if pixmap.isNull():
            label.setText("图片无法读取：" + Path(path).name)
        else:
            label.setPixmap(
                pixmap.scaled(
                    920,
                    590,
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
            )
        scroll.setWidget(label)
        layout.addWidget(scroll)
        info = QLabel(f"{Path(path).name} · {pixmap.width()}×{pixmap.height()}")
        info.setObjectName("Faint")
        layout.addWidget(info)
