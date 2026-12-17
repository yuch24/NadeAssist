"""按地图展示练习进度。卡包只是一种视图，封面取自本机缓存。"""
from __future__ import annotations

from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import QColor, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import (
    QAbstractButton, QGridLayout, QHBoxLayout, QLabel, QPushButton, QScrollArea,
    QSizePolicy, QVBoxLayout, QWidget,
)

from ..services.map_resource_service import MapResourceService
from ..services.practice_service import MapPractice, PracticeService
from . import theme
from .widgets.visuals import cover_image, draw_cover, icon

MINT = "#43e3ac"
AMBER = "#f5b94d"
SLATE = "#68778b"
COLORS = {"已掌握": MINT, "还不熟": AMBER, "未练习": "#96a4b5"}


def label(p: QPainter, rect: QRectF, text: str, size: int, color: str = theme.TEXT,
          bold: bool = False, align: Qt.AlignmentFlag = Qt.AlignLeft) -> None:
    font = p.font()
    font.setPixelSize(size)
    font.setBold(bold)
    p.setFont(font)
    p.setPen(QColor(color))
    p.drawText(rect, align | Qt.AlignVCenter,
               p.fontMetrics().elidedText(text, Qt.ElideRight, max(0, int(rect.width()))))


def progress(p: QPainter, rect: QRectF, group: MapPractice, split: bool = False) -> None:
    total = len(group.cards)
    done = group.learned
    p.save()
    clip = QPainterPath()
    clip.addRoundedRect(rect, 5, 5)
    p.setClipPath(clip)
    p.fillRect(rect, QColor(SLATE if split else "#374558"))
    if total:
        if split:
            attempted = sum(group.state(c.id) != "未练习" for c in group.cards)
            p.fillRect(QRectF(rect.x(), rect.y(), rect.width()*attempted/total, rect.height()), QColor(AMBER))
        p.fillRect(QRectF(rect.x(), rect.y(), rect.width()*done/total, rect.height()), QColor(MINT))
    p.restore()


def backdrop(p: QPainter, rect: QRectF, cover: QPixmap, badge: QPixmap, mid: int) -> None:
    if not cover.isNull():
        draw_cover(p, rect, cover, 0)
        return
    # 无封面时保留地图辨识度，不联网、不伪造地图截图。
    gradient = QLinearGradient(rect.topLeft(), rect.bottomRight())
    gradient.setColorAt(0, QColor.fromHsv((mid * 47 + 160) % 360, 115, 112))
    gradient.setColorAt(1, QColor("#121c2a"))
    p.fillRect(rect, gradient)
    p.save()
    p.translate(rect.center())
    p.setPen(QPen(QColor(255, 255, 255, 22), 1))
    for radius in (54, 77, 106, 141):
        p.drawEllipse(QRectF(-radius, -radius, radius*2, radius*2))
    mark = badge if not badge.isNull() else icon("map", "#c9dbef", 72).pixmap(72, 72)
    mark = mark.scaled(96, 84, Qt.KeepAspectRatio, Qt.SmoothTransformation)
    p.drawPixmap(-mark.width()//2, -mark.height()//2, mark)
    p.restore()


class MapTile(QAbstractButton):
    def __init__(self, group: MapPractice, maps: MapResourceService, last: bool) -> None:
        super().__init__()
        self.group, self.last = group, last
        self.cover = cover_image(maps.manager.thumb_path(group.map_id), 900)
        self.badge = cover_image(maps.manager.icon_path(group.map_id), 160)
        self.setAccessibleName(f"{group.name}，已掌握 {group.learned} / {len(group.cards)}")
        self.setFocusPolicy(Qt.StrongFocus)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.setCursor(Qt.PointingHandCursor)
        self.setAttribute(Qt.WA_Hover)

    def paintEvent(self, event) -> None:
        w, h = self.width(), self.height()
        area = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        with QPainter(self) as p:
            p.setRenderHint(QPainter.Antialiasing)
            path = QPainterPath()
            path.addRoundedRect(area, 12, 12)
            p.setClipPath(path)
            p.fillRect(area, QColor("#192638" if self.underMouse() else "#131d2a"))
            y = h - 105
            backdrop(p, QRectF(0, 0, w, y), self.cover, self.badge, self.group.map_id)
            if self.last:
                chip = QRectF(14, 14, 84, 28)
                p.setPen(Qt.NoPen)
                p.setBrush(QColor(10, 25, 46, 215))
                p.drawRoundedRect(chip, 7, 7)
                label(p, chip, "上次练习", 13, bold=True, align=Qt.AlignHCenter)
            done, total = self.group.learned, len(self.group.cards)
            label(p, QRectF(16, y+8, w-165, 32), self.group.name, 20, bold=True)
            label(p, QRectF(w-153, y+9, 136, 32), f"已掌握  {done} / {total}", 14,
                  theme.TEXT_DIM, align=Qt.AlignRight)
            progress(p, QRectF(16, y+49, w-32, 8), self.group)
            text = f"还差 {total-done} 个" if total > done else "全部掌握"
            if total == done:
                icon("verified", MINT, 17).paint(p, 16, y+72, 17, 17)
            label(p, QRectF(16 if total > done else 40, y+64, w-68, 32), text, 14,
                  theme.TEXT_DIM if total > done else MINT)
            label(p, QRectF(w-36, y+61, 20, 34), "›", 25, align=Qt.AlignRight)
            p.setClipping(False)
            active = self.last or self.underMouse() or self.hasFocus()
            p.setPen(QPen(QColor(theme.ACCENT if active else theme.BORDER), 2 if active else 1))
            p.setBrush(Qt.NoBrush)
            p.drawPath(path)


class PracticeHome(QWidget):
    opened = Signal(int)
    resume = Signal()

    def __init__(self, practice: PracticeService) -> None:
        super().__init__()
        self.practice = practice
        self.maps = MapResourceService(practice.ctx)
        self.tiles: list[MapTile] = []
        body = QVBoxLayout(self)
        body.setContentsMargins(6, 4, 6, 0)
        body.setSpacing(16)
        head = QHBoxLayout()
        title = QLabel("练习")
        title.setStyleSheet("font-size:26px;font-weight:700")
        head.addWidget(title)
        self.count = QLabel()
        self.count.setStyleSheet("font-size:15px;color:#aebacc;padding-left:8px")
        head.addWidget(self.count)
        head.addStretch()
        self.start_button = QPushButton("继续练习")
        self.start_button.setObjectName("Primary")
        self.start_button.setIcon(icon("start"))
        self.start_button.setFixedSize(138, 38)
        self.start_button.clicked.connect(self.resume)
        head.addWidget(self.start_button)
        body.addLayout(head)
        self.empty = QLabel("还没有可练习的道具\n\n在道具库添加道具后，这里会自动按地图分组。")
        self.empty.setAlignment(Qt.AlignCenter)
        self.empty.setObjectName("Hint")
        body.addWidget(self.empty, 1)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QScrollArea.NoFrame)
        content = QWidget()
        self.grid = QGridLayout(content)
        self.grid.setContentsMargins(0, 0, 4, 0)
        self.grid.setSpacing(16)
        self.grid.setAlignment(Qt.AlignTop)
        self.scroll.setWidget(content)
        body.addWidget(self.scroll, 1)

    def refresh(self) -> None:
        groups = self.practice.maps()
        last = self.maps.get_ui("practice.last_card")
        groups.sort(key=lambda g: not any(c.id == last for c in g.cards))
        self.count.setText(f"{len(groups)} 张地图")
        self.empty.setVisible(not groups)
        self.scroll.setVisible(bool(groups))
        for tile in self.tiles:
            self.grid.removeWidget(tile)
            tile.hide()
            tile.deleteLater()
        self.tiles.clear()
        for group in groups:
            tile = MapTile(group, self.maps, any(c.id == last for c in group.cards))
            tile.clicked.connect(lambda _, mid=group.map_id: self.opened.emit(mid))
            self.tiles.append(tile)
        self.start_button.setVisible(bool(self.tiles and self.tiles[0].last))
        self._layout_tiles()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._layout_tiles()

    def _layout_tiles(self) -> None:
        width = max(240, self.width()-32)
        columns = max(1, min(3 if len(self.tiles) <= 6 else 4, width//322))
        height = min(390, max(226, (width//columns)*9//16+100))
        if len(self.tiles) <= columns*2:
            height = min(height, max(226, (self.height()-84)//2))
        for tile in self.tiles:
            self.grid.removeWidget(tile)
        for index, tile in enumerate(self.tiles):
            tile.setFixedHeight(height)
            self.grid.addWidget(tile, index//columns, index%columns)
        for column in range(4):
            self.grid.setColumnStretch(column, int(column < columns))
