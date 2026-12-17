"""真实雷达底图视图：缩放、平移、楼层切换、双向标记。

坐标约定（两个来源，绝不混用）：
* **手工标记**：归一化图像坐标 0..1，只表示「在这张图上大概这个位置」，
  绝不解释为游戏世界坐标（``source='manual'``）。
* **真实坐标**：道具录入过 getpos 的 ``x/y/z`` 时，用 overview 参数换算成图像坐标
  （``source='world'``），换算公式见 :mod:`app.game.radar_geometry`。

底图按地图比例显示，永远等比缩放（KeepAspectRatio），不拉伸、不裁切关键区域。
"""

from __future__ import annotations

import math
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QFont, QPainter, QPen, QPixmap, QPolygonF
from PySide6.QtWidgets import QGraphicsScene, QGraphicsView

from ...domain.models import Area
from .. import theme
from .radar_marker import MARKER_START, MARKER_TARGET, RadarMarker


class RadarView(QGraphicsView):
    """地图画布。"""

    area_clicked = Signal(int)
    cleared = Signal()
    lineup_clicked = Signal(str)
    point_selected = Signal(list)  # 一次选择这个图标代表的所有实际标记
    marker_activated = Signal(str, str)  # lineup_id, role
    marker_dragged = Signal(str, float, float)  # role, x, y（归一化）
    map_clicked = Signal(float, float)  # 浏览模式下点击空白地图的归一化坐标
    point_marked = Signal(float, float)
    polygon_marked = Signal(list)
    zoom_changed = Signal(float)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setScene(QGraphicsScene(self))
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setMinimumSize(260, 240)
        self.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        self.setDragMode(QGraphicsView.DragMode.ScrollHandDrag)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.setResizeAnchor(QGraphicsView.ViewportAnchor.AnchorViewCenter)
        self.setFrameShape(QGraphicsView.Shape.NoFrame)
        self.setStyleSheet("background: transparent;")

        self._pixmaps: dict[str, QPixmap] = {}
        self._pixmap = QPixmap()
        self._section = "default"
        self._areas: list[Area] = []
        self._area_counts: dict[int, int] = {}
        self._marks: list[dict] = []
        self._selected = None
        self._current = None
        self._mode = "browse"
        self._auto_fit = True
        self._polygon: list[list[float]] = []
        self._fitted_scale = 1.0
        self._press: QPointF | None = None
        self._drag_role: str | None = None
        self._connection: tuple[tuple[float, float], tuple[float, float]] | None = None
        self._connections = []
        self._highlight_ids = set()
        self._picked_ids: set[str] = set()
        self._hovered: RadarMarker | None = None
        self._pinned: RadarMarker | None = None
        self.setMouseTracking(True)
        self.preferred_role = "start"
        self.editable_roles: set[str] = set()
        self.map_name = ""
        self.map_display = ""
        self._redraw()

    # ================================================================ 数据
    def set_map(self, game_name: str, display_name: str) -> None:
        self.map_name, self.map_display = game_name, display_name
        self._redraw()

    def set_image(self, path: Path | str | None) -> None:
        """兼容旧接口：单张底图。"""
        if path:
            pixmap = QPixmap(str(path))
            self.set_sections({"default": pixmap}, "default")
            return
        self.set_sections({}, "default")

    def set_sections(self, pixmaps: dict[str, QPixmap] | dict[str, Path], section: str = "default") -> None:
        resolved: dict[str, QPixmap] = {}
        for key, value in (pixmaps or {}).items():
            pixmap = value if isinstance(value, QPixmap) else QPixmap(str(value))
            if not pixmap.isNull():
                resolved[key] = pixmap
        changed = set(resolved) != set(self._pixmaps) or any(
            resolved[key].cacheKey() != self._pixmaps[key].cacheKey() for key in resolved
        )
        self._pixmaps = resolved
        if section not in resolved:
            section = next(iter(resolved), "default")
        self._section = section
        self._pixmap = resolved.get(section, QPixmap())
        self._redraw()
        if changed:
            self.reset_view()

    def set_section(self, section: str) -> None:
        if section == self._section or section not in self._pixmaps:
            return
        self._section = section
        self._pixmap = self._pixmaps[section]
        self._redraw()

    def current_section(self) -> str:
        return self._section

    def sections(self) -> list[str]:
        return list(self._pixmaps)

    def has_map(self) -> bool:
        return not self._pixmap.isNull()

    def set_areas(self, areas: list[Area], counts: dict[int, int] | None = None) -> None:
        self._areas = list(areas)
        self._area_counts = dict(counts or {})
        self._redraw()

    def set_selected(self, area_id: int | None) -> None:
        self._selected = area_id
        self._redraw()

    def set_marks(self, marks: list[dict], current: str | None = None, *,
                  routes: set[str] | None = None, picked: set[str] | None = None) -> None:
        """常驻点位与当前需强调的线路分开保存，点选不改变其他点的可见性。"""
        self._marks = list(marks)
        self._current = current
        self._highlight_ids = set(routes or ())
        self._picked_ids = set(picked or ())
        positions = {}
        for mark in marks:
            lid = mark.get("lineup_id")
            if lid in self._highlight_ids and mark.get("section", "default") == self._section:
                positions.setdefault(lid, {})[mark["role"]] = (mark["x"], mark["y"])
        self._connections = list(dict.fromkeys(
            (pair["start"], pair["target"]) for pair in positions.values()
            if "start" in pair and "target" in pair
        ))
        self._connection = self._connections[0] if self._connections else None
        self._redraw()

    def set_mode(self, mode: str) -> None:
        self._mode = mode
        self._polygon = []
        self.setDragMode(
            QGraphicsView.DragMode.ScrollHandDrag
            if mode == "browse"
            else QGraphicsView.DragMode.NoDrag
        )
        self.setCursor(
            Qt.CursorShape.CrossCursor if mode != "browse" else Qt.CursorShape.ArrowCursor
        )
        self._redraw()

    def set_connection(
        self, start: tuple[float, float] | None, end: tuple[float, float] | None
    ) -> None:
        """在起点与落点之间画一条虚线（只用于当前选中道具）。"""
        self._connection = (start, end) if start and end else None
        self._connections = [self._connection] if self._connection else []
        self._redraw()

    def set_editable_roles(self, roles: set[str]) -> None:
        self.editable_roles = set(roles)

    # ================================================================ 视图
    def _content_rect(self) -> QRectF:
        """雷达贴图里真正有内容的矩形。

        CS2 的雷达纹理是 1024×1024 的整幅世界范围，地图本身只占其中一部分，
        直接 fit 整张图会留下大片空白。这里按 alpha 计算内容包围盒，
        只影响「适合窗口」的取景，不改变世界坐标 ↔ 像素的换算。
        """
        if hasattr(self, "_content_cache_key") and self._content_cache_key == id(self._pixmap):
            return self._content_rect_cache
        pixmap = self._pixmap
        rect = QRectF(0, 0, pixmap.width(), pixmap.height())
        if pixmap.isNull():
            # 没有底图时给一个有效的矩形，避免 fitInView(空矩形) 卡死
            viewport = self.viewport().rect()
            rect = QRectF(0, 0, max(1, viewport.width()), max(1, viewport.height()))
        elif True:
            image = pixmap.toImage().scaled(
                512, 512,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.FastTransformation,
            )
            if image.hasAlphaChannel():
                left, top, right, bottom = image.width(), image.height(), -1, -1
                for y in range(image.height()):
                    for x in range(image.width()):
                        # 阈值取 40：多楼层贴图会把另一层画成很淡的底，太低的阈值会把包围盒撑满整张图
                        if image.pixelColor(x, y).alpha() > 40:
                            if x < left:
                                left = x
                            if x > right:
                                right = x
                            if y < top:
                                top = y
                            if y > bottom:
                                bottom = y
                if right > left and bottom > top:
                    scale_x = pixmap.width() / image.width()
                    scale_y = pixmap.height() / image.height()
                    # 留一点边距，避免墙贴边被裁
                    pad = 12
                    rect = QRectF(
                        max(0, left * scale_x - pad),
                        max(0, top * scale_y - pad),
                        min(pixmap.width(), (right - left + 1) * scale_x + pad * 2),
                        min(pixmap.height(), (bottom - top + 1) * scale_y + pad * 2),
                    )
        self._content_rect_cache = rect
        self._content_cache_key = id(self._pixmap)
        return rect

    def reset_view(self) -> None:
        self._auto_fit = True
        self.fitInView(self._content_rect(), Qt.AspectRatioMode.KeepAspectRatio)
        self._fitted_scale = max(0.0001, self.transform().m11())
        self.zoom_changed.emit(1.0)
        if self._marks:
            self._redraw()

    def zoom_ratio(self) -> float:
        if not self._fitted_scale:
            return 1.0
        return self.transform().m11() / self._fitted_scale

    def zoom_by(self, factor: float) -> None:
        ratio = self.zoom_ratio() * factor
        if not (0.5 <= ratio <= 12.0):
            return
        self._auto_fit = False
        self.scale(factor, factor)
        self.zoom_changed.emit(self.zoom_ratio())
        self._redraw()

    def zoom_in(self) -> None:
        self.zoom_by(1.25)

    def zoom_out(self) -> None:
        self.zoom_by(1 / 1.25)

    def center_on(self, x: float, y: float) -> None:
        """把归一化坐标点移到视口中心（缩放不变）。"""
        if self._pixmap.isNull():
            return
        point = QPointF(x * self._pixmap.width(), y * self._pixmap.height())
        self.centerOn(point)

    # ================================================================ 绘制
    def drawBackground(self, painter, rect) -> None:
        painter.save()
        painter.resetTransform()
        painter.setPen(QColor("#233141"))
        for y in range(12, self.viewport().height(), 24):
            for x in range(12, self.viewport().width(), 24):
                painter.drawPoint(x, y)
        painter.restore()

    def _marker_groups(self, width: int, height: int) -> list:
        groups = []
        cells = {}
        # 按屏幕像素聚合；缩放只改变分组，绝不改变原始归一化位置。
        scale = self.transform().m11()
        distance = 31
        for mark in self._marks:
            section = mark.get("section", "default")
            if section not in ("", self._section) and self._section not in mark.get("sections", ()):
                continue
            if self.editable_roles or not mark.get("lineup_id"):
                groups.append([mark])
                continue
            x, y = mark["x"]*width*scale, mark["y"]*height*scale
            a, b = int(x // distance), int(y // distance)
            found = next((group for i in range(a-1, a+2) for j in range(b-1, b+2)
                          for px, py, group in cells.get((i,j), [])
                          if math.hypot(x-px, y-py) < distance
                          and group[0].get("role") == mark.get("role")
                          and group[0]["lineup_id"] != mark["lineup_id"]), None)
            if found is None:
                found = []
                cells.setdefault((a,b), []).append((x, y, found))
                groups.append(found)
            found.append(mark)
        return groups

    def _redraw(self) -> None:
        scene = self.scene()
        self._hovered = self._pinned = None
        scene.clear()
        self.viewport().update()
        view_rect = self.viewport().rect()
        if self._pixmap.isNull():
            scene.setSceneRect(0, 0, max(200, view_rect.width()), max(200, view_rect.height()))
            title = "尚未配置地图底图" if not self.map_name else f"{self.map_display} · 尚无底图"
            hint = (
                "到「设置 → 地图资源」下载或从本地导入\n"
                "（资源来自 CS2 游戏本体，个人使用需自行缓存）"
            )
            label = scene.addText(f"{title}\n\n{hint}")
            label.setDefaultTextColor(QColor(theme.TEXT_DIM))
            label.setFont(QFont("Microsoft YaHei UI", 10))
            label.setTextWidth(max(200, view_rect.width() - 60))
            label.setPos(30, max(24, view_rect.height() / 3))
            self.resetTransform()
            return

        scene.addPixmap(self._pixmap)
        width, height = self._pixmap.width(), self._pixmap.height()
        scene.setSceneRect(0, 0, width, height)

        # 区域边界（若有）：淡填充 + 可点击
        for area in self._areas:
            points = area.polygon()
            if len(points) < 3:
                continue
            polygon = QPolygonF([QPointF(px * width, py * height) for px, py in points])
            selected = area.id == self._selected
            item = scene.addPolygon(
                polygon,
                QPen(QColor(theme.ACCENT if selected else theme.ACCENT_DIM), 2),
                QBrush(QColor(74, 163, 255, 90 if selected else 32)),
            )
            item.setData(0, ("area", area.id))
            item.setToolTip(f"{area.label} · {area.aliases}")

        for (sx, sy), (tx, ty) in self._connections:
            pen = QPen(QColor(MARKER_START), 2, Qt.PenStyle.DashLine)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            pen.setDashPattern([3.0, 3.0])
            pen.setCosmetic(True)
            line = scene.addLine(sx * width, sy * height, tx * width, ty * height, pen)
            line.setZValue(1)

        for group in self._marker_groups(width, height):
            mark = group[0]
            role = mark.get("role", "start")
            ids = {m.get("lineup_id") for m in group}
            picked = bool(self._picked_ids & ids)
            active = picked or bool(ids & self._highlight_ids) or bool(self.editable_roles)
            reference = mark.get("reference", False)
            item = RadarMarker(group, selected=active and not reference, priority=role == self.preferred_role)
            item.setPos(mark["x"] * width, mark["y"] * height)
            scene.addItem(item)
            if reference:
                item.setOpacity(.62)
                item.setZValue(1.5)
            elif self._highlight_ids and not active:
                item.setOpacity(.58)
            # 缩放拆分或并入其他点后，原筛选仍然生效，不能用新的聚合总数冒充已选数量。
            if picked and ids == self._picked_ids:
                self._pinned = item

        if self._polygon:
            scene.addPolygon(
                QPolygonF([QPointF(px * width, py * height) for px, py in self._polygon]),
                QPen(QColor(theme.WARN), 2),
                QBrush(QColor(224, 160, 58, 40)),
            )

    # ================================================================ 交互
    def drawForeground(self, painter: QPainter, rect: QRectF) -> None:
        item = self._hovered or self._pinned
        if item is None or self.editable_roles or self._mode != "browse":
            return
        center = self.viewportTransform().map(item.scenePos())
        bounds = QRectF(self.viewport().rect())
        if bounds.contains(center):
            painter.save()
            painter.resetTransform()
            item.draw_caption(painter, center, bounds)
            painter.restore()

    def _hover(self, item: RadarMarker | None) -> None:
        if self._hovered is item:
            return
        if self._hovered is not None:
            self._hovered.hover = False
            self._hovered.update()
        self._hovered = item
        if item is not None:
            item.hover = True
            item.update()
        self.viewport().update()

    def leaveEvent(self, event) -> None:
        self._hover(None)
        super().leaveEvent(event)

    def scrollContentsBy(self, dx: int, dy: int) -> None:
        super().scrollContentsBy(dx, dy)
        if getattr(self, "_pinned", None) or getattr(self, "_hovered", None):
            self.viewport().update()

    def wheelEvent(self, event) -> None:  # noqa: N802 - Qt 覆写
        if self._pixmap.isNull():
            return
        factor = 1.2 if event.angleDelta().y() > 0 else 1 / 1.2
        self._auto_fit = False
        ratio = self.zoom_ratio() * factor
        if 0.5 <= ratio <= 12.0:
            self.scale(factor, factor)
            self.zoom_changed.emit(self.zoom_ratio())
            self._redraw()
        event.accept()

    def mousePressEvent(self, event) -> None:  # noqa: N802 - Qt 覆写
        self._press = event.position()
        if not self._pixmap.isNull() and self._mode == "browse" and self.editable_roles:
            item = self.itemAt(event.position().toPoint())
            marker = item.data(1) if item is not None else None
            if marker and marker[0] == "marker" and marker[2] in self.editable_roles:
                self._drag_role = marker[2]
                self.setDragMode(QGraphicsView.DragMode.NoDrag)
                event.accept()
                return
        if not self._pixmap.isNull() and self._mode != "browse":
            point = self.mapToScene(event.position().toPoint())
            x, y = point.x() / self._pixmap.width(), point.y() / self._pixmap.height()
            if 0 <= x <= 1 and 0 <= y <= 1:
                if event.button() == Qt.MouseButton.RightButton and self._mode == "area":
                    self.finish_polygon()
                elif event.button() == Qt.MouseButton.LeftButton:
                    if self._mode == "area":
                        self._polygon.append([x, y])
                        self._redraw()
                    else:
                        self.point_marked.emit(x, y)
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802 - Qt 覆写
        if self._drag_role and not self._pixmap.isNull():
            point = self.mapToScene(event.position().toPoint())
            nx = min(1.0, max(0.0, point.x() / self._pixmap.width()))
            ny = min(1.0, max(0.0, point.y() / self._pixmap.height()))
            self.marker_dragged.emit(self._drag_role, nx, ny)
            event.accept()
            return
        if self._mode == "browse" and not self.editable_roles and not event.buttons():
            item = self.itemAt(event.position().toPoint())
            self._hover(item if isinstance(item, RadarMarker) else None)
        else:
            self._hover(None)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 - Qt 覆写
        if self._drag_role:
            self._drag_role = None
            self.setDragMode(QGraphicsView.DragMode.ScrollHandDrag)
            self._press = None
            event.accept()
            return
        if self._mode == "browse" and self._press is not None:
            moved = (event.position() - self._press).manhattanLength()
            if moved < 6 and event.button() == Qt.MouseButton.LeftButton:
                item = self.itemAt(event.position().toPoint())
                data = item.data(0) if item else None
                if data and data[0] == "point":
                    group = data[1]
                    self.point_selected.emit(group)
                    if len(group) == 1:
                        self.marker_activated.emit(group[0]["lineup_id"], group[0]["role"])
                elif data and data[0] == "area" and not self.editable_roles:
                    self.area_clicked.emit(data[1])
                else:
                    point = self.mapToScene(event.position().toPoint())
                    pos = self.scene_point_to_norm(point)
                    if pos is not None:
                        self.map_clicked.emit(*pos)
                    elif not self.editable_roles:
                        self.cleared.emit()
        self._press = None
        super().mouseReleaseEvent(event)

    def finish_polygon(self) -> None:
        if len(self._polygon) >= 3:
            self.polygon_marked.emit(list(self._polygon))
            self._polygon = []
            self._redraw()

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt 覆写
        super().resizeEvent(event)
        if not hasattr(self, "_pixmap"):
            return
        if self._pixmap.isNull():
            self._redraw()
        elif self._auto_fit:
            self.reset_view()

    # ================================================================ 辅助
    @staticmethod
    def floor_label(section: str, labels: dict[str, str] | None = None) -> str:
        if labels and section in labels:
            return labels[section]
        return {"default": "主层", "lower": "下层", "higher1": "上层"}.get(section, section)

    def scene_point_to_norm(self, point: QPointF) -> tuple[float, float] | None:
        if self._pixmap.isNull():
            return None
        x = point.x() / self._pixmap.width()
        y = point.y() / self._pixmap.height()
        if 0 <= x <= 1 and 0 <= y <= 1:
            return x, y
        return None

    def marker_screen_position(self, x: float, y: float) -> QPointF:
        point = QPointF(x * self._pixmap.width(), y * self._pixmap.height())
        return self.mapFromScene(point)

    def centroid(self) -> tuple[float, float] | None:
        if not self._marks:
            return None
        xs = [float(m["x"]) for m in self._marks]
        ys = [float(m["y"]) for m in self._marks]
        if not xs:
            return None
        return sum(xs) / len(xs), sum(ys) / len(ys)

    def fit_sections_badge(self) -> str:
        if self._pixmap.isNull():
            return ""
        return f"{self._pixmap.width()}×{self._pixmap.height()} · {int(math.ceil(self.zoom_ratio()*100))}%"
