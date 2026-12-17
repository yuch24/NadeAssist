"""桌面端共用的矢量图标和等比裁切。所有路径按 24 × 24 逻辑像素绘制。"""
from __future__ import annotations

from PySide6.QtCore import Qt, QRectF, QSize, Signal
from PySide6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPixmap, QImageReader
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QButtonGroup, QToolButton, QVBoxLayout, QWidget
from .. import theme

_PATHS = {
    "trash": "M3 6H21M9 6V3H15V6M5 6L6 21H18L19 6M10 10V17M14 10V17",
    "loop": "M4 11V8Q4 5 7 5H20L17 2M20 5L17 8M20 13V16Q20 19 17 19H4L7 22M4 19L7 16",
    "phone": "M6 2H18V22H6Z M10 18H14",
    "n": "M3 20 L8 6 Q9 4 10 6 L15 18 Q16 20 17 17 L22 3",
    "library": "M2 8L12 3L22 8L12 13Z M2 12L12 17L22 12M2 16L12 21L22 16",
    "film": "M3 3H21V21H3Z M7 3V21M17 3V21M3 8H7M17 8H21M3 16H7M17 16H21M3 12H21",
    "practice": "M21 12A9 9 0 1 0 3 12A9 9 0 1 0 21 12 M1 12H6M18 12H23M12 1V6M12 18V23M14 12A2 2 0 1 0 10 12A2 2 0 1 0 14 12",
    "settings": "M10 2H14L15 5L18 6L21 6L23 10L20 12L21 15L22 17L19 20L16 19L14 22H10L8 19L5 20L2 17L3 14L4 12L1 10L3 6L6 6L9 5Z M16 12A4 4 0 1 0 8 12A4 4 0 1 0 16 12",
    "search": "M17 10A7 7 0 1 0 3 10A7 7 0 1 0 17 10M15 15L22 22",
    "map": "M2 5L9 2L15 5L22 2V19L15 22L9 19L2 22Z M9 2V19M15 5V22",
    "grid": "M3 3H10V10H3Z M14 3H21V10H14Z M3 14H10V21H3Z M14 14H21V21H14Z",
    "link": "M10 14L14 10M8 10L5 13A4.2 4.2 0 0 0 11 19L14 16M10 8L13 5A4.2 4.2 0 0 1 19 11L16 14",
    "folder": "M2 6Q2 4 4 4H10L13 7H20Q22 7 22 9V18Q22 20 20 20H4Q2 20 2 18Z",
    "start": "M5 2L22 12L5 22Z",
    "pause": "M5 3H10V21H5Z M14 3H19V21H14Z",
    "previous": "M3 4H5V20H3Z M20 4L6 12L20 20Z",
    "next": "M19 4H21V20H19Z M4 4L18 12L4 20Z",
    "sound": "M2 9H6L11 5V19L6 15H2Z M15 8Q19 12 15 16 M18 5Q25 12 18 19",
    "muted": "M2 9H6L11 5V19L6 15H2Z M16 9L22 15M16 15L22 9",
    "expand": "M3 9V3H9 M15 3H21V9 M21 15V21H15 M9 21H3V15",
    "shrink": "M9 3V9H3 M15 3V9H21 M21 15H15V21 M9 21V15H3",
    "play": "M6 3L21 12L6 21Z",
    "edit": "M3 21L4 16L17 3L21 7L8 20Z M14 6L18 10",
    "undo": "M8 4L2 10L8 16M2 10H15Q22 10 22 16Q22 21 15 21H11",
    "redo": "M16 4L22 10L16 16M22 10H9Q2 10 2 16Q2 21 9 21H13",
    "clock": "M22 12A10 10 0 1 0 2 12A10 10 0 1 0 22 12M12 6V12L16 14",
    "list": "M3 5H5M9 5H21M3 12H5M9 12H21M3 19H5M9 19H21",
    "star_on": "M12 2L15 9L22 9L17 14L18 21L12 18L6 21L7 14L2 9L9 9Z",
    "verified": "M22 12A10 10 0 1 1 2 12A10 10 0 0 1 22 12 M7 12L10.5 15.5L17 9",
    "cloud": "M7 19H6A4.5 4.5 0 0 1 5 10A7 7 0 0 1 18.5 9A5 5 0 0 1 18 19H16Q13 23 10 19Z",
    "sun": "M17 12A5 5 0 1 1 7 12A5 5 0 1 1 17 12 M12 1V4M12 20V23M1 12H4M20 12H23M4 4L6 6 M18 18L20 20 M4 20L6 18 M18 6L20 4",
    "star": "M12 2L15 9L22 9L17 14L18 21L12 18L6 21L7 14L2 9L9 9Z",
    "down": "M5 9L12 16L19 9",
    "check": "M4 12L10 18L20 6",
}


def icon(key: str, color: str = theme.TEXT, size: int = 20) -> QIcon:
    result = QIcon()
    for state, value in [(QIcon.State.Off, color), (QIcon.State.On, theme.ACCENT)]:
        weight = 4 if key == "n" else 1.7
        solid = key in {"start", "pause", "previous", "next", "star_on"}
        fill, stroke = (value, "none") if solid else ("none", value)
        svg = (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24">'
               f'<path fill="{fill}" stroke="{stroke}" stroke-width="{weight}" '
               f'stroke-linecap="round" stroke-linejoin="round" d="{_PATHS[key]}"/></svg>')
        pix = QPixmap(size * 3, size * 3)
        pix.fill(Qt.GlobalColor.transparent)
        with QPainter(pix) as painter:
            QSvgRenderer(svg.encode()).render(painter)
        pix.setDevicePixelRatio(3)
        result.addPixmap(pix, QIcon.Mode.Normal, state)
    return result


def cover_image(path, width: int = 360) -> QPixmap:
    if not path:
        return QPixmap()
    reader = QImageReader(str(path))
    if reader.size().width() > width:
        reader.setScaledSize(reader.size().scaled(width, width, Qt.AspectRatioMode.KeepAspectRatio))
    return QPixmap.fromImage(reader.read())


def draw_cover(p: QPainter, rect: QRectF, pix: QPixmap, radius: int = 7) -> None:
    p.save()
    clip = QPainterPath()
    clip.addRoundedRect(rect, radius, radius)
    p.setClipPath(clip, Qt.ClipOperation.IntersectClip)
    p.fillRect(rect, QColor(theme.BG_ALT))
    if not pix.isNull():
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        factor = max(rect.width()/pix.width(), rect.height()/pix.height())
        source = QRectF(0, 0, rect.width()/factor, rect.height()/factor)
        source.moveCenter(QRectF(pix.rect()).center())
        p.drawPixmap(rect, pix, source)
    p.restore()


class Navigation(QWidget):
    """保留原页码接口，导航只负责页面选择。"""
    currentRowChanged = Signal(int)

    def __init__(self, items) -> None:
        super().__init__()
        self.group = QButtonGroup(self)
        self.items = items
        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 6, 6, 12)
        layout.setSpacing(8)
        for row, ((name, tip), key) in enumerate(zip(items, ("library", "film", "practice", "settings"))):
            if row == 3:
                layout.addStretch()
            button = QToolButton()
            button.setObjectName("Rail")
            button.setIcon(icon(key, theme.TEXT, 26))
            button.setIconSize(QSize(23, 23))
            button.setCheckable(True)
            button.setToolTip(name + " · " + tip)
            button.setAccessibleName(name)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            layout.addWidget(button)
            self.group.addButton(button, row)
        self.group.idToggled.connect(self._changed)
        self.setCurrentRow(0)

    def _changed(self, row: int, checked: bool) -> None:
        if checked:
            self.currentRowChanged.emit(row)

    def set_compact(self, compact: bool) -> None:
        for row, (name, _) in enumerate(self.items):
            button = self.group.button(row)
            button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextUnderIcon if compact
                                      else Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
            button.setText(("道具库", "工作台", "练习", "设置")[row] if compact else name)
            button.setFixedSize(57 if compact else 155, 64 if compact else 46)

    def count(self) -> int:
        return len(self.items)

    def setCurrentRow(self, row: int) -> None:
        if button := self.group.button(row):
            button.setChecked(True)

    def currentRow(self) -> int:
        return self.group.checkedId()
