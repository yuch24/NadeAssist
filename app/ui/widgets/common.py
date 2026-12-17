"""通用小部件：卡片容器、状态徽标、等比图片、空状态。"""

from __future__ import annotations

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QColor, QPainter, QPixmap
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from .. import theme


class Card(QFrame):
    """带边框圆角的内容面板。"""

    def __init__(self, title: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("Card")
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(14, 12, 14, 12)
        self._layout.setSpacing(8)
        self.title_label: QLabel | None = None
        if title:
            header = QHBoxLayout()
            header.setSpacing(8)
            self.title_label = QLabel(title)
            self.title_label.setObjectName("SectionTitle")
            header.addWidget(self.title_label)
            header.addStretch(1)
            self.header = header
            self._layout.addLayout(header)
        else:
            self.header = None

    def body(self) -> QVBoxLayout:
        return self._layout

    def add(self, widget: QWidget) -> None:
        self._layout.addWidget(widget)

    def add_layout(self, layout) -> None:
        self._layout.addLayout(layout)

    def add_header_widget(self, widget: QWidget) -> None:
        if self.header is not None:
            self.header.addWidget(widget)


class Badge(QLabel):
    """状态徽标：verified / unverified / stale / draft / warn。"""

    COLORS = {
        "verified": theme.OK,
        "unverified": theme.TEXT_DIM,
        "stale": theme.WARN,
        "doubt": theme.DANGER,
        "draft": theme.TEXT_FAINT,
        "published": theme.ACCENT,
        "warn": theme.WARN,
        "error": theme.DANGER,
        "ok": theme.OK,
    }

    def __init__(self, text: str = "", kind: str = "draft", parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.set_state(kind, text)

    def set_state(self, kind: str, text: str | None = None) -> None:
        colour = self.COLORS.get(kind, theme.TEXT_DIM)
        if text is not None:
            self.setText(text)
        self.setStyleSheet(
            f"color: {colour}; border: 1px solid {colour}; border-radius: 8px;"
            f"padding: 1px 7px; font-size: 10px;"
        )
        self.setFixedHeight(18)


class ElidedLabel(QLabel):
    """自动省略的标签（长标题不会把布局撑破）。"""

    def __init__(self, text: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._full = text
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.setText(text)
        self.setToolTip(text)

    def setText(self, text: str) -> None:  # noqa: N802 - Qt 覆写
        self._full = text or ""
        self.setToolTip(self._full)
        metrics = self.fontMetrics()
        elided = metrics.elidedText(self._full, Qt.TextElideMode.ElideRight, max(40, self.width()))
        super().setText(elided)

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt 覆写
        super().resizeEvent(event)
        self.setText(self._full)


class ImageView(QLabel):
    """等比显示图片，不拉伸（文档第 4 节要求原比例显示）。"""

    def __init__(
        self,
        placeholder: str = "暂无图片",
        *,
        min_height: int = 160,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.placeholder = placeholder
        self._pixmap: QPixmap | None = None
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setMinimumHeight(min_height)
        self.setToolTip("双击放大 · 滚轮缩放图片")
        policy = QSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)
        self.setStyleSheet(
            f"background-color: {theme.BG_ALT}; border: 1px dashed {theme.BORDER};"
            f"border-radius: 6px; color: {theme.TEXT_FAINT}; font-size: 11px;"
        )
        self.setText(placeholder)

    def minimumSizeHint(self) -> QSize:
        return QSize(80, self.minimumHeight())

    def sizeHint(self) -> QSize:
        return QSize(320, 180)

    def heightForWidth(self, width: int) -> int:
        return max(self.minimumHeight(), int(width*9/16))

    def mouseDoubleClickEvent(self, event) -> None:
        if self._pixmap is None:
            return
        from PySide6.QtWidgets import QDialog, QGraphicsView, QGraphicsScene
        dialog = QDialog(self)
        dialog.setWindowTitle("图片查看 · 滚轮缩放 / 拖动平移")
        layout = QVBoxLayout(dialog)
        class ZoomView(QGraphicsView):
            def wheelEvent(self, event) -> None:
                factor = 1.2 if event.angleDelta().y() > 0 else 1/1.2
                if 0.02 <= self.transform().m11()*factor <= 30:
                    self.scale(factor, factor)
        scene = QGraphicsScene(dialog)
        scene.addPixmap(self._pixmap)
        view = ZoomView(scene)
        view.setDragMode(QGraphicsView.DragMode.ScrollHandDrag)
        layout.addWidget(view)
        dialog.resize(960, 600)
        dialog.show()
        view.fitInView(scene.sceneRect(), Qt.AspectRatioMode.KeepAspectRatio)
        dialog.exec()

    def set_image(self, pixmap: QPixmap | None) -> None:
        self._pixmap = pixmap if pixmap and not pixmap.isNull() else None
        if self._pixmap is None:
            self.setPixmap(QPixmap())
            self.setText(self.placeholder)
        else:
            self.setText("")
            self._rescale()

    def set_image_bytes(self, data: bytes) -> bool:
        pixmap = QPixmap()
        if not data or not pixmap.loadFromData(data):
            self.set_image(None)
            return False
        self.set_image(pixmap)
        return True

    def clear_image(self) -> None:
        self.set_image(None)

    def _rescale(self) -> None:
        if not self._pixmap:
            return
        size = self.size() - QSize(10, 10)
        if size.width() <= 10 or size.height() <= 10:
            return
        super().setPixmap(
            self._pixmap.scaled(
                size,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
        )

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt 覆写
        super().resizeEvent(event)
        if self._pixmap is not None:
            self._rescale()


class EmptyState(QWidget):
    """空状态：给下一步动作，而不是一片空白。"""

    def __init__(
        self,
        title: str,
        detail: str = "",
        action_text: str = "",
        on_action=None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.setSpacing(8)
        title_label = QLabel(title)
        title_label.setObjectName("SectionTitle")
        title_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(title_label)
        if detail:
            detail_label = QLabel(detail)
            detail_label.setObjectName("Hint")
            detail_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            detail_label.setWordWrap(True)
            layout.addWidget(detail_label)
        if action_text and on_action:
            from PySide6.QtWidgets import QPushButton

            button = QPushButton(action_text)
            button.setObjectName("Primary")
            button.setMaximumWidth(220)
            button.clicked.connect(on_action)
            layout.addWidget(button, alignment=Qt.AlignmentFlag.AlignCenter)


class PaintDivider(QFrame):
    """1px 分隔线。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedHeight(1)
        self.setStyleSheet(f"background-color: {theme.BORDER};")


def key_value_row(label: str, value: str, parent: QWidget | None = None) -> QWidget:
    widget = QWidget(parent)
    layout = QHBoxLayout(widget)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(8)
    name = QLabel(label)
    name.setObjectName("Hint")
    name.setFixedWidth(72)
    val = QLabel(value)
    val.setWordWrap(True)
    layout.addWidget(name)
    layout.addWidget(val, 1)
    return widget


class RingGauge(QWidget):
    """小型环形仪表：用于在地图上表示验证覆盖率。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._ratio = 0.0
        self._caption = ""
        self.setMinimumSize(96, 96)

    def set_value(self, ratio: float, caption: str = "") -> None:
        self._ratio = max(0.0, min(1.0, float(ratio)))
        self._caption = caption
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt 覆写
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = self.rect().adjusted(8, 8, -8, -8)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(theme.BG_ALT))
        painter.drawEllipse(rect)
        pen = painter.pen()
        pen.setWidth(6)
        pen.setColor(QColor(theme.ACCENT))
        painter.setPen(pen)
        painter.drawArc(rect, 90 * 16, -int(360 * 16 * self._ratio))
        painter.setPen(QColor(theme.TEXT))
        font = painter.font()
        font.setPointSize(11)
        font.setBold(True)
        painter.setFont(font)
        painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, f"{int(self._ratio * 100)}%")
        if self._caption:
            painter.setPen(QColor(theme.TEXT_FAINT))
            font.setPointSize(7)
            font.setBold(False)
            painter.setFont(font)
            painter.drawText(rect.adjusted(0, 26, 0, 0), Qt.AlignmentFlag.AlignCenter, self._caption)
