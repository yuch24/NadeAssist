"""地图、图例与位置按钮共用同一套标记，尺寸以屏幕逻辑像素计算。"""
from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (
    QBrush, QColor, QFont, QFontMetricsF, QPainter, QPainterPath, QPen, QPixmap,
    QRadialGradient, QTransform,
)
from PySide6.QtWidgets import QGraphicsItem, QHBoxLayout, QLabel, QWidget

MARKER_START = "#67d4ff"
MARKER_TARGET = "#ffb84d"


def _outline(role: str, radius: float) -> QPainterPath:
    path = QPainterPath()
    if role == "target":
        path.addEllipse(QPointF(), radius, radius)
        return path
    edge = radius / 2**0.5
    path.addRoundedRect(QRectF(-edge, -edge, 2 * edge, 2 * edge), 2.4, 2.4)
    return QTransform().rotate(45).map(path)


def _paint_badge(painter: QPainter, role: str, count: int, radius: float, *,
                 selected: bool = False, hover: bool = False) -> None:
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    start = role == "start"
    accent = QColor(MARKER_START if start else MARKER_TARGET)
    if selected or hover:
        glow = QRadialGradient(QPointF(), radius + 13)
        tint = QColor("#12adff" if start else "#ff9f2e")
        tint.setAlpha(165 if selected else 95)
        glow.setColorAt(.32, tint)
        tint.setAlpha(0)
        glow.setColorAt(1, tint)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QBrush(glow))
        painter.drawEllipse(QPointF(), radius + 13, radius + 13)
    outline = _outline(role, radius)
    painter.setPen(QPen(QColor(0, 10, 21, 165), 4))
    painter.setBrush(QColor("#0e2032"))
    painter.drawPath(outline)
    if selected and start:
        painter.setBrush(QColor("#008ddd"))
    elif hover:
        painter.setBrush(QColor("#15415e" if start else "#47351d"))
    painter.setPen(QPen(QColor("#e1f8ff") if selected and start else accent, 1.85))
    painter.drawPath(outline)
    if selected:
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(accent, 1.1))
        painter.drawPath(_outline(role, radius + 3.4))
    if count > 1:
        font = QFont("Segoe UI")
        font.setBold(True)
        font.setPixelSize(14 if count < 10 else 12 if count < 100 else 10)
        painter.setFont(font)
        painter.setPen(QColor("#f6fbff"))
        text = str(count) if count < 1000 else "999+"
        bounds = QFontMetricsF(font).tightBoundingRect(text)
        painter.drawText(-bounds.center(), text)
    else:
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#f4fcff") if start else accent)
        dot = 3.2 if selected else 2.6
        painter.drawEllipse(QPointF(), dot, dot)


def marker_icon(role: str, count: int = 1) -> QPixmap:
    pixmap = QPixmap(44, 44)
    pixmap.setDevicePixelRatio(2)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.translate(11, 11)
    painter.scale(.66, .66)
    _paint_badge(painter, role, count, 14 if count > 1 else 11)
    painter.end()
    return pixmap


class RadarLegend(QWidget):
    def __init__(self) -> None:
        super().__init__()
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        self.icons = []
        for text in ("单个道具", "多个道具"):
            if self.icons:
                layout.addSpacing(10)
            icon = QLabel()
            self.icons.append(icon)
            layout.addWidget(icon)
            label = QLabel(text)
            label.setObjectName("Faint")
            layout.addWidget(label)
        self.role = ""
        self.set_role("start")
        self.setToolTip("数字表示道具数量，放大可分开相邻位置。手工点位为二维图像标记（非世界坐标）。")

    def set_role(self, role: str) -> None:
        if self.role != role:
            self.role = role
            for count, icon in enumerate(self.icons, 1):
                icon.setPixmap(marker_icon(role, count))


class RadarMarker(QGraphicsItem):
    def __init__(self, group: list[dict], *, selected: bool, priority: bool) -> None:
        super().__init__()
        self.group = group
        first = group[0]
        self.role = first.get("role", "start")
        self.count = len({m.get("lineup_id") for m in group})
        self.caption_count = max(self.count, first.get("peers", 0))
        self.selected = selected
        self.hover = False
        self.radius = (10 if self.role == "target" else 11) if self.count == 1 else (
            15 if self.count < 10 else 17 if self.count < 100 else 20)
        if selected:
            self.radius = max(self.radius, 14)
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIgnoresTransformations)
        self.setData(0, ("point", group))
        if not first.get("reference"):
            self.setData(1, ("marker", first.get("lineup_id"), self.role))
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setZValue(2 + 2 * selected + priority)

    def boundingRect(self) -> QRectF:
        r = self.radius + 16
        return QRectF(-r, -r, 2*r, 2*r)

    def shape(self) -> QPainterPath:
        # 光晕不拦截旁边点位的点击；单点仍有足够的鼠标命中范围。
        path = QPainterPath()
        radius = max(12, self.radius)
        path.addEllipse(QPointF(), radius, radius)
        return path

    def paint(self, painter: QPainter, option, widget=None) -> None:
        painter.save()
        _paint_badge(painter, self.role, self.count, self.radius + (1.8 if self.hover else 0),
                     selected=self.selected, hover=self.hover)
        painter.restore()

    def location(self) -> str:
        names = {m.get("area", "").strip() for m in self.group}
        if len(names) == 1 and next(iter(names)):
            return next(iter(names))
        points = {(m["x"], m["y"]) for m in self.group}
        if len(points) > 1:
            return f"附近 {len(points)} 个点位"
        if self.caption_count == 1 and self.group[0].get("label"):
            return self.group[0]["label"]
        return "起点" if self.role == "start" else "落点"

    def draw_caption(self, painter: QPainter, center: QPointF, viewport: QRectF) -> None:
        # 用视口坐标绘制气泡，平移到边界时自动换边，且不阻挡点选和拖拽。
        accent = QColor(MARKER_START if self.role == "start" else MARKER_TARGET)
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        font = QFont(painter.font())
        font.setPixelSize(13)
        font.setWeight(QFont.Weight.DemiBold)
        painter.setFont(font)
        metrics = QFontMetricsF(font)
        count = f"{self.caption_count} 个道具"
        count_width = metrics.horizontalAdvance(count)
        limit = min(145, max(16, int(viewport.width() - count_width - 64)))
        name = metrics.elidedText(self.location(), Qt.TextElideMode.ElideRight, limit)
        name_width = metrics.horizontalAdvance(name)
        width = name_width + count_width + 42
        left = max(6.0, min(center.x() - width / 2, viewport.width() - width - 6))
        height = 31
        gap = self.radius + 13
        above = center.y() >= height + gap + 6
        top = center.y() - gap - height if above else center.y() + gap
        rect = QRectF(left, top, width, height)
        edge = rect.bottom() if above else rect.top()
        x = max(left + 12, min(center.x(), rect.right() - 12))
        box = QPainterPath()
        box.addRoundedRect(rect, 6, 6)
        tail = QPainterPath()
        tail.moveTo(x - 5, edge)
        tail.lineTo(x, edge + (6 if above else -6))
        tail.lineTo(x + 5, edge)
        tail.closeSubpath()
        outline = box.united(tail)
        painter.setBrush(QColor(8, 20, 33, 249))
        painter.setPen(QPen(accent, 1.1))
        painter.drawPath(outline)
        divider = left + name_width + 21
        painter.setPen(QPen(QColor("#45637a"), 1))
        painter.drawLine(QPointF(divider, top+9), QPointF(divider, top+22))
        painter.setPen(QColor("#f2f9ff"))
        painter.drawText(QRectF(left + 1, top, name_width + 20, height), Qt.AlignCenter, name)
        painter.setPen(accent)
        painter.drawText(QRectF(divider, top, count_width + 20, height), Qt.AlignCenter, count)
        painter.restore()
