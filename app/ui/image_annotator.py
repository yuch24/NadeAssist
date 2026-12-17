"""教学图片标注编辑器：箭头 / 圆圈 / 十字 / 矩形 / 文字，支持撤销重做与合成预览。

设计约束：
* 标注坐标存**原图像素坐标**，与窗口大小/缩放无关；
* 原图不改动，标注单独存 JSON，并额外生成一张合成图供卡片与教学详情展示；
* 只用于静态教学资料，不对实时游戏画面做任何标记。
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QImage, QPainter, QPen, QPixmap, QPolygonF
from PySide6.QtWidgets import (
    QColorDialog,
    QDialog,
    QDialogButtonBox,
    QGraphicsScene,
    QGraphicsView,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QMessageBox,
    QPushButton,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from ..context import AppContext
from ..domain.enums import AssetKind
from ..domain.models import LineupMedia
from ..storage.db import utc_now
from ..storage.paths import sha256_file
from . import theme

TOOLS = (
    ("arrow", "箭头"),
    ("circle", "圆圈"),
    ("cross", "十字"),
    ("rect", "矩形"),
    ("text", "文字"),
)


@dataclass(slots=True)
class AnnotationItem:
    kind: str
    x1: float
    y1: float
    x2: float
    y2: float = 0.0
    text: str = ""
    color: str = "#ff4d4d"

    def to_dict(self) -> dict:
        return {
            "kind": self.kind,
            "x1": self.x1,
            "y1": self.y1,
            "x2": self.x2,
            "y2": self.y2,
            "text": self.text,
            "color": self.color,
        }

    @classmethod
    def from_dict(cls, raw: dict) -> "AnnotationItem":
        return cls(
            kind=str(raw.get("kind") or "rect"),
            x1=float(raw.get("x1") or 0),
            y1=float(raw.get("y1") or 0),
            x2=float(raw.get("x2") or 0),
            y2=float(raw.get("y2") or 0),
            text=str(raw.get("text") or ""),
            color=str(raw.get("color") or "#ff4d4d"),
        )


def draw_annotations(painter: QPainter, image_size, items: list[AnnotationItem]) -> None:
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    for item in items:
        colour = QColor(item.color)
        pen = QPen(colour, max(2.0, image_size[0] / 320))
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        if item.kind == "arrow":
            start = QPointF(item.x1, item.y1)
            end = QPointF(item.x2, item.y2)
            painter.drawLine(start, end)
            import math

            angle = math.atan2(end.y() - start.y(), end.x() - start.x())
            size = max(12.0, image_size[0] / 40)
            left = QPointF(
                end.x() - size * math.cos(angle - math.pi / 7),
                end.y() - size * math.sin(angle - math.pi / 7),
            )
            right = QPointF(
                end.x() - size * math.cos(angle + math.pi / 7),
                end.y() - size * math.sin(angle + math.pi / 7),
            )
            painter.setBrush(colour)
            painter.drawPolygon(QPolygonF([end, left, right]))
        elif item.kind == "circle":
            rect = QRectF(item.x1, item.y1, item.x2 - item.x1, item.y2 - item.y1).normalized()
            painter.drawEllipse(rect)
        elif item.kind == "cross":
            cx = item.x1
            cy = item.y1
            radius = max(item.x2 - item.x1, 10.0)
            painter.drawLine(QPointF(cx - radius, cy), QPointF(cx + radius, cy))
            painter.drawLine(QPointF(cx, cy - radius), QPointF(cx, cy + radius))
        elif item.kind == "rect":
            rect = QRectF(item.x1, item.y1, item.x2 - item.x1, item.y2 - item.y1).normalized()
            painter.drawRect(rect)
        elif item.kind == "text":
            font = painter.font()
            font.setPointSize(max(10, int(image_size[0] / 60)))
            painter.setFont(font)
            painter.setPen(colour)
            painter.drawText(QPointF(item.x1, item.y1), item.text)


class _Canvas(QGraphicsView):
    drawn = Signal(float, float, float, float, float)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setScene(QGraphicsScene(self))
        self.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
        self.setDragMode(QGraphicsView.DragMode.ScrollHandDrag)
        self._tool = "arrow"
        self._press: QPointF | None = None
        self._image_size = (1, 1)
        self._scale = 1.0
        self.setBackgroundBrush(QColor(theme.BG_ALT))

    def set_tool(self, tool: str) -> None:
        self._tool = tool
        self.setDragMode(
            QGraphicsView.DragMode.ScrollHandDrag if tool == "pan" else QGraphicsView.DragMode.NoDrag
        )
        self.setCursor(
            Qt.CursorShape.OpenHandCursor if tool == "pan" else Qt.CursorShape.CrossCursor
        )

    def set_image(self, pixmap: QPixmap) -> None:
        self.scene().clear()
        self._image_size = (max(1, pixmap.width()), max(1, pixmap.height()))
        self.scene().addPixmap(pixmap)
        self.scene().setSceneRect(0, 0, pixmap.width(), pixmap.height())
        self.fitInView(self.sceneRect(), Qt.AspectRatioMode.KeepAspectRatio)

    def set_view_scale(self, factor: float) -> None:
        self.resetTransform()
        self.fitInView(self.sceneRect(), Qt.AspectRatioMode.KeepAspectRatio)
        self.scale(factor, factor)

    def mousePressEvent(self, event) -> None:  # noqa: N802 - Qt 覆写
        if self._tool == "pan" or event.button() != Qt.MouseButton.LeftButton:
            super().mousePressEvent(event)
            return
        self._press = self.mapToScene(event.position().toPoint())
        event.accept()

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 - Qt 覆写
        if self._tool == "pan" or self._press is None:
            super().mouseReleaseEvent(event)
            return
        end = self.mapToScene(event.position().toPoint())
        start = self._press
        self._press = None
        kind = self._tool
        if kind == "cross":
            self.drawn.emit(self._tool, start.x(), start.y(), start.x() + 18, start.y() + 18)
        else:
            self.drawn.emit(kind, start.x(), start.y(), end.x(), end.y())
        event.accept()

    def wheelEvent(self, event) -> None:  # noqa: N802 - Qt 覆写
        factor = 1.15 if event.angleDelta().y() > 0 else 1 / 1.15
        self.scale(factor, factor)
        event.accept()


class ImageAnnotatorDialog(QDialog):
    def __init__(self, ctx: AppContext, lineup_id: str, media: LineupMedia, parent=None) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self.lineup_id = lineup_id
        self.media = media
        self.items: list[AnnotationItem] = []
        self._undo: list[list[AnnotationItem]] = []
        self._redo: list[list[AnnotationItem]] = []
        self._colour = "#ff4d4d"
        self._tool = "arrow"

        asset = ctx.assets_repo.get(media.asset_id)
        if asset is None:
            raise RuntimeError("图片资产不存在")
        self.source_path = ctx.assets.absolute(asset.relative_path)
        self.pixmap = QPixmap(str(self.source_path))
        self._load_existing()

        self.setWindowTitle(f"图片标注 · {media.role.label}图")
        self.resize(1040, 760)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(8)

        hint = QLabel("选择工具后在图上拖动绘制；文字工具点击即可输入。标注只用于静态教学资料。")
        hint.setObjectName("Hint")
        hint.setWordWrap(True)
        layout.addWidget(hint)

        bar = QHBoxLayout()
        bar.setSpacing(6)
        self.tool_buttons: list[QToolButton] = []
        for key, text in TOOLS:
            button = QToolButton()
            button.setText(text)
            button.setCheckable(True)
            button.setChecked(key == "arrow")
            button.clicked.connect(lambda _=False, k=key: self._select_tool(k))
            bar.addWidget(button)
            self.tool_buttons.append(button)
        bar.addSpacing(10)
        colour_button = QPushButton("颜色")
        colour_button.clicked.connect(self._pick_colour)
        bar.addWidget(colour_button)
        undo = QPushButton("撤销")
        undo.clicked.connect(self._do_undo)
        redo = QPushButton("重做")
        redo.clicked.connect(self._do_redo)
        delete = QPushButton("删除最后一个")
        delete.clicked.connect(self._delete_last)
        clear = QPushButton("清空")
        clear.clicked.connect(self._clear)
        for widget in (undo, redo, delete, clear):
            bar.addWidget(widget)
        bar.addStretch(1)
        zoom_in = QPushButton("＋")
        zoom_out = QPushButton("－")
        fit = QPushButton("适合")
        zoom_in.setFixedWidth(40)
        zoom_out.setFixedWidth(40)
        zoom_in.clicked.connect(lambda: self.canvas.set_view_scale(1.2))
        zoom_out.clicked.connect(lambda: self.canvas.set_view_scale(1 / 1.2))
        fit.clicked.connect(lambda: self.canvas.set_view_scale(1.0))
        for widget in (zoom_in, zoom_out, fit):
            bar.addWidget(widget)
        layout.addLayout(bar)

        self.canvas = _Canvas()
        self.canvas.drawn.connect(self._on_drawn)
        layout.addWidget(self.canvas, 1)

        self.status = QLabel("")
        self.status.setObjectName("Hint")
        layout.addWidget(self.status)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.button(QDialogButtonBox.StandardButton.Save).setText("保存标注")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        buttons.accepted.connect(self._save)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        self.canvas.set_image(self.pixmap)
        self._refresh_canvas()

    # ------------------------------------------------------------------ 数据
    def _load_existing(self) -> None:
        raw = self.media.annotation_json
        if not raw:
            return
        try:
            payload = json.loads(raw)
        except (TypeError, ValueError):
            return
        for entry in payload.get("items") or []:
            try:
                self.items.append(AnnotationItem.from_dict(entry))
            except (TypeError, ValueError):
                continue
        self.status_text = payload.get("updated_at", "")

    def _snapshot(self) -> None:
        self._undo.append([AnnotationItem.from_dict(item.to_dict()) for item in self.items])
        self._redo.clear()
        del self._undo[:-50]

    def _refresh_canvas(self) -> None:
        scene = self.canvas.scene()
        for item in list(scene.items()):
            if item is not getattr(self, "_pixmap_item", None) and item.data(0) == "annotation":
                scene.removeItem(item)
        # 简化：整体重绘（图片不重新加入）
        scene.clear()
        self._pixmap_item = scene.addPixmap(self.pixmap)
        scene.setSceneRect(0, 0, self.pixmap.width(), self.pixmap.height())
        painter_items = [
            (item.kind, item) for item in self.items
        ]
        # 用临时图片把标注画上去，保证与合成结果一致
        preview = QImage(self.pixmap.size(), QImage.Format.Format_ARGB32)
        preview.fill(Qt.GlobalColor.transparent)
        painter = QPainter(preview)
        draw_annotations(painter, (self.pixmap.width(), self.pixmap.height()), self.items)
        painter.end()
        overlay = QPixmap.fromImage(preview)
        scene.addPixmap(overlay)
        del painter_items
        self.status.setText(f"共 {len(self.items)} 个标注")

    # ------------------------------------------------------------------ 工具
    def _select_tool(self, tool: str) -> None:
        self._tool = tool
        self.canvas.set_tool(tool)
        for button, (key, _text) in zip(self.tool_buttons, TOOLS):
            button.setChecked(key == tool)

    def _pick_colour(self) -> None:
        colour = QColorDialog.getColor(QColor(self._colour), self)
        if colour.isValid():
            self._colour = colour.name()

    def _on_drawn(self, kind: str, x1: float, y1: float, x2: float, y2: float) -> None:
        self._snapshot()
        if kind == "text":
            text, ok = QInputDialog.getText(self, "文字标注", "要显示的文字：")
            if not ok or not text.strip():
                return
            self.items.append(AnnotationItem("text", x1, y1, x1, y1, text.strip(), self._colour))
        elif kind == "cross":
            self.items.append(AnnotationItem("cross", x1, y1, x2, y1, "", self._colour))
        else:
            self.items.append(AnnotationItem(kind, x1, y1, x2, y2, "", self._colour))
        self._refresh_canvas()

    def _do_undo(self) -> None:
        if not self._undo:
            return
        self._redo.append([AnnotationItem.from_dict(item.to_dict()) for item in self.items])
        self.items = self._undo.pop()
        self._refresh_canvas()

    def _do_redo(self) -> None:
        if not self._redo:
            return
        self._undo.append([AnnotationItem.from_dict(item.to_dict()) for item in self.items])
        self.items = self._redo.pop()
        self._refresh_canvas()

    def _delete_last(self) -> None:
        if not self.items:
            return
        self._snapshot()
        self.items.pop()
        self._refresh_canvas()

    def _clear(self) -> None:
        if not self.items:
            return
        self._snapshot()
        self.items.clear()
        self._refresh_canvas()

    # ------------------------------------------------------------------ 保存
    def _save(self) -> None:
        if not self.items:
            self.media.annotation_json = ""
            self._persist()
            self.accept()
            return
        composite = QImage(self.pixmap.size(), QImage.Format.Format_ARGB32)
        composite.fill(Qt.GlobalColor.transparent)
        painter = QPainter(composite)
        painter.drawPixmap(0, 0, self.pixmap)
        draw_annotations(painter, (self.pixmap.width(), self.pixmap.height()), self.items)
        painter.end()

        target = self.ctx.assets.root / "cache" / f"annot_{uuid.uuid4().hex[:10]}.png"
        target.parent.mkdir(parents=True, exist_ok=True)
        if not composite.save(str(target)):
            QMessageBox.warning(self, "保存失败", "无法生成标注合成图")
            return
        digest = sha256_file(target)
        existing = self.ctx.assets_repo.find_by_sha(digest)
        if existing:
            preview_id = existing[0].id
        else:
            from ..domain.models import Asset

            asset = Asset(
                id="",
                kind=AssetKind.IMAGE,
                relative_path=self.ctx.assets.relative(target),
                sha256=digest,
                bytes=target.stat().st_size,
                width=self.pixmap.width(),
                height=self.pixmap.height(),
                created_at=utc_now(),
            )
            preview_id = self.ctx.assets_repo.create(asset).id
        payload = {
            "format": "nadeassist-annotations/1",
            "image_size": [self.pixmap.width(), self.pixmap.height()],
            "items": [item.to_dict() for item in self.items],
            "preview_asset_id": preview_id,
            "updated_at": utc_now(),
        }
        self.media.annotation_json = json.dumps(payload, ensure_ascii=False)
        self._persist()
        self.accept()

    def _persist(self) -> None:
        # 直接更新这一条媒体记录（同一张图片可能被多张卡片引用时各自独立）
        self.ctx.db.execute(
            """
            UPDATE lineup_media SET annotation_json=?
            WHERE lineup_id=? AND asset_id=? AND role=?
            """,
            (self.media.annotation_json, self.lineup_id, self.media.asset_id, self.media.role.value),
        )
