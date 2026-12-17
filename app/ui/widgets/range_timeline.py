"""整数毫秒时间轴：拖动定位、Shift 拖选，滚轮缩放，中键平移。"""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QWidget

from .. import theme


class RangeTimeline(QWidget):
    seek = Signal(int)
    range_selected = Signal(int, int)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.duration = self.position = self.start = self.end = self.offset = 0
        self.zoom = 1.0
        self.segments = []
        self._drag = None
        self.setMinimumHeight(72)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setToolTip("拖动定位 · Shift 拖动选择区间 · 拖动 I/O 边界 · 滚轮缩放 · 中键平移 · 双击重置缩放")

    @property
    def span(self) -> int:
        return max(1, int(self.duration / self.zoom))

    def time_at(self, x: float) -> int:
        return max(0, min(self.duration, self.offset + int(x / max(1, self.width()) * self.span)))

    def x_at(self, ms: int) -> int:
        return int((ms-self.offset) / self.span * self.width())

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(theme.BG_ALT))
        p.setPen(QColor(theme.TEXT_DIM))
        for i in range(9):
            x = int(i*self.width()/8)
            ms = self.time_at(x)
            p.drawLine(x, 23, x, 30)
            p.drawText(x+3, 16, f"{ms//60000:02}:{ms//1000%60:02}")
        for s in self.segments:
            p.fillRect(self.x_at(s.start_ms), 36, max(1, self.x_at(s.end_ms)-self.x_at(s.start_ms)), 20, QColor(theme.ACCENT_DIM))
        p.fillRect(self.x_at(self.start), 30, max(0, self.x_at(self.end)-self.x_at(self.start)), 34, QColor(74,163,255,55))
        for ms, text in ((self.start, "I"), (self.end, "O")):
            p.setPen(QPen(QColor(theme.OK), 2))
            p.drawLine(self.x_at(ms), 28, self.x_at(ms), 64)
            p.drawText(self.x_at(ms)+3, 69, text)
        p.setPen(QPen(QColor(theme.WARN), 2))
        p.drawLine(self.x_at(self.position), 20, self.x_at(self.position), 60)

    def mousePressEvent(self, event) -> None:
        self.setFocus()
        x = event.position().x()
        self._anchor = self.time_at(x)
        self._pan_x, self._pan_offset = x, self.offset
        if event.button() == Qt.MouseButton.MiddleButton:
            self._drag = "pan"
        elif event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
            self._drag = "range"
        elif abs(x-self.x_at(self.start)) < 8:
            self._drag = "start"
        elif abs(x-self.x_at(self.end)) < 8:
            self._drag = "end"
        else:
            self._drag = "seek"
            self.seek.emit(self._anchor)

    def mouseMoveEvent(self, event) -> None:
        ms = self.time_at(event.position().x())
        if self._drag == "pan":
            self.offset = max(0, min(max(0,self.duration-self.span), self._pan_offset-int((event.position().x()-self._pan_x)/max(1,self.width())*self.span)))
        elif self._drag == "range":
            self.start, self.end = sorted((ms, self._anchor))
            self.range_selected.emit(self.start, self.end)
        elif self._drag == "start":
            self.start = min(ms, self.end)
            self.range_selected.emit(self.start, self.end)
        elif self._drag == "end":
            self.end = max(ms, self.start)
            self.range_selected.emit(self.start, self.end)
        elif self._drag == "seek":
            self.seek.emit(ms)
        self.update()

    def mouseReleaseEvent(self, event) -> None:
        self.mouseMoveEvent(event)
        self._drag = None

    def wheelEvent(self, event) -> None:
        anchor = self.time_at(event.position().x())
        self.zoom = max(1.0, min(100.0, self.zoom*(1.3 if event.angleDelta().y() > 0 else 1/1.3)))
        self.offset = max(0, min(max(0,self.duration-self.span), anchor-int(event.position().x()/max(1,self.width())*self.span)))
        self.update()
        event.accept()

    def mouseDoubleClickEvent(self, event) -> None:
        self.zoom, self.offset = 1.0, 0
        self.update()
