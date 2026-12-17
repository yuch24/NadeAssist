"""关键图横排预览和可缩放的原图查看器。"""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, QSize, Signal
from PySide6.QtGui import QIcon, QKeySequence, QPixmap, QShortcut
from PySide6.QtWidgets import (
    QDialog, QGraphicsScene, QGraphicsView, QHBoxLayout, QLabel, QPushButton,
    QSizePolicy, QToolButton, QVBoxLayout, QWidget,
)

from .visuals import cover_image


class _ZoomView(QGraphicsView):
    def fit(self) -> None:
        self.resetTransform()
        self.fitInView(self.sceneRect(), Qt.AspectRatioMode.KeepAspectRatio)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.fit()

    def wheelEvent(self, event) -> None:
        factor = 1.2 if event.angleDelta().y() > 0 else 1 / 1.2
        if .01 <= self.transform().m11() * factor <= 32:
            self.scale(factor, factor)
        event.accept()


class PhotoViewer(QDialog):
    def __init__(self, photos: list[tuple[str, Path]], index: int, parent: QWidget) -> None:
        super().__init__(parent)
        self.photos = photos
        self.index = index
        self.setWindowTitle("教学图片")
        self.resize(980, 660)
        layout = QVBoxLayout(self)
        self.canvas = _ZoomView(self)
        self.canvas.setScene(QGraphicsScene(self))
        self.canvas.setDragMode(QGraphicsView.DragMode.ScrollHandDrag)
        self.canvas.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.canvas.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.canvas.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.canvas.setStyleSheet("background:#080d14; border:0;")
        layout.addWidget(self.canvas, 1)
        row = QHBoxLayout()
        self.caption = QLabel()
        row.addWidget(self.caption, 1)
        for text, step, key in (("‹  上一张", -1, "Left"), ("下一张  ›", 1, "Right")):
            button = QPushButton(text)
            button.setVisible(len(photos) > 1)
            button.clicked.connect(lambda _, delta=step: self.show_photo(self.index + delta))
            QShortcut(QKeySequence(key), self).activated.connect(
                lambda delta=step: self.show_photo(self.index + delta))
            row.addWidget(button)
        reset = QPushButton("适应窗口")
        reset.clicked.connect(self.canvas.fit)
        row.addWidget(reset)
        close = QPushButton("关闭")
        close.clicked.connect(self.accept)
        row.addWidget(close)
        layout.addLayout(row)
        self.show_photo(index)

    def show_photo(self, index: int) -> None:
        self.index = index % len(self.photos)
        name, path = self.photos[self.index]
        scene = self.canvas.scene()
        scene.clear()
        pixmap = QPixmap(str(path))
        if pixmap.isNull():
            scene.addText("图片无法读取")
        else:
            item = scene.addPixmap(pixmap)
            item.setTransformationMode(Qt.TransformationMode.SmoothTransformation)
        self.canvas.setSceneRect(scene.itemsBoundingRect())
        self.canvas.fit()
        self.caption.setText(f"{name}    {self.index + 1} / {len(self.photos)}     ·     滚轮缩放，拖动平移")


class _ThumbRow(QWidget):
    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.fit_buttons()

    def fit_buttons(self) -> None:
        buttons = self.findChildren(QToolButton)
        count = max(1, sum(not b.isHidden() for b in buttons))
        thumb = min(169, max(42, (self.width() - 8 * (count-1)) // count - 10))
        for button in buttons:
            button.setMaximumWidth(180)
            button.setFixedHeight(thumb * 9 // 16 + 28)
            button.setIconSize(QSize(thumb, thumb * 9 // 16))


class TeachingPhotos(QWidget):
    requested = Signal(int)

    def __init__(self) -> None:
        super().__init__()
        self.photos: list[tuple[str, Path]] = []
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(5)
        self.primary = QToolButton()
        self.primary.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.primary.setCursor(Qt.CursorShape.PointingHandCursor)
        self.primary.clicked.connect(lambda: self.requested.emit(0))
        self.primary.setStyleSheet("background:#080d14; border:0; border-radius:6px;")
        layout.addWidget(self.primary)
        self.row = _ThumbRow()
        horizontal = QHBoxLayout(self.row)
        horizontal.setContentsMargins(0, 0, 0, 0)
        horizontal.setSpacing(8)
        self.buttons = []
        for i in range(4):
            button = QToolButton()
            button.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
            button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setStyleSheet("QToolButton{border:1px solid #233347;background:#101924;"
                                 "color:#c5d3e5;font-size:12px;border-radius:6px;padding:3px;}"
                                 "QToolButton:hover{border-color:#3b9ffc;color:white;}")
            button.clicked.connect(lambda _, n=i: self.requested.emit(n))
            self.buttons.append(button)
            horizontal.addWidget(button, 1)
        horizontal.addStretch(0)
        layout.addWidget(self.row)

    def set_photos(self, photos: list[tuple[str, Path]], *, has_video: bool) -> None:
        self.photos = photos
        self.setVisible(bool(photos))
        self.primary.setVisible(bool(photos) and not has_video)
        self.primary.setIcon(QIcon())
        if photos and not has_video:
            self.primary.setIcon(QIcon(str(photos[0][1])))
            self.primary.setToolTip(photos[0][0] + " · 点击放大")
        self.row.setVisible(has_video or len(photos) > 1)
        for i, button in enumerate(self.buttons):
            button.setVisible(i < len(photos))
            button.setIcon(QIcon())
            if i < len(photos):
                name, path = photos[i]
                button.setText(name)
                button.setToolTip(name + " · 点击放大")
                button.setIcon(QIcon(cover_image(path, 400)))
        self.row.fit_buttons()
        self._fit()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._fit()

    def _fit(self) -> None:
        width = max(100, self.width())
        height = min(460, max(150, width * 9 // 16))
        self.primary.setFixedHeight(height)
        self.primary.setIconSize(QSize(width - 6, height - 6))
