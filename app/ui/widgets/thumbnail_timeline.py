"""带真实缩略帧的时间轴：刻度、播放指针、入/出点、选区、关键阶段标记、缩放。

缩略帧通过后台线程池异步抽取（ffmpeg 管道输出 PNG），失败时退化为纯色条带，
不阻塞界面；同一时间点只请求一次，结果按源文件路径缓存。
"""

from __future__ import annotations

import math
from pathlib import Path

from PySide6.QtCore import QObject, QRectF, QRunnable, QThreadPool, QTimer, Qt, Signal
from PySide6.QtGui import QColor, QImage, QPainter, QPen, QPixmap
from PySide6.QtWidgets import QWidget

from ...media.thumbnails import grab_frame_png, audio_waveform_png
from .. import theme

PHASE_COLORS = {
    "stand": "#42b883",
    "aim": "#4aa3ff",
    "throw": "#e0a03a",
    "result": "#c678dd",
}
PHASE_LABELS = {"stand": "站", "aim": "瞄", "throw": "投", "result": "落"}


class _ThumbSignals(QObject):
    ready = Signal(int, int, bytes)


class _ThumbJob(QRunnable):
    def __init__(self, slot: int, path: Path, time_ms: int, toolchain, width: int) -> None:
        super().__init__()
        self.slot = slot
        self.path = path
        self.time_ms = time_ms
        self.toolchain = toolchain
        self.width = width
        self.signals = _ThumbSignals()
        self.obsolete = False

    def run(self) -> None:  # pragma: no cover - 线程内执行
        if self.obsolete:
            self.signals.ready.emit(self.generation, self.slot, b"")
            return
        if self.slot == -1:
            data = audio_waveform_png(self.toolchain, self.path, self.time_ms)
        else:
            data = grab_frame_png(self.toolchain, self.path, self.time_ms, width=self.width)
        self.signals.ready.emit(self.generation, self.slot, data or b"")


class ThumbnailTimeline(QWidget):
    seek = Signal(int)
    range_changed = Signal(int, int)
    zoom_changed = Signal(float)
    segment_edited = Signal(int, int, int)
    segment_deleted = Signal(int)
    range_finished = Signal()


    SLOTS = 28
    THUMB_HEIGHT = 68
    TICK_HEIGHT = 24

    def __init__(self, loader, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.loader = loader
        self.duration = 0
        self.position = 0
        self.start = 0
        self.end = 0
        self.offset = 0
        self.zoom = 1.0
        self.segments: list = []
        self.markers: dict[str, int] = {}
        self._path: Path | None = None
        self._thumbs: dict[int, QPixmap] = {}
        self._inflight: set[int] = set()
        self._jobs: list[_ThumbJob] = []
        self._drag: str | None = None
        self._wave = QPixmap()
        self._source_id = 0
        self._generation = 0
        self.selected_segment = -1
        self._moving = None
        self._anchor = 0
        self._pan_x = 0.0
        self._pan_offset = 0
        self._debounce = QTimer(self)
        self._debounce.setSingleShot(True)
        self._debounce.setInterval(80)
        self._debounce.timeout.connect(self._request_missing)
        self.setMinimumHeight(self.TICK_HEIGHT + self.THUMB_HEIGHT + 4)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setToolTip(
            "拖动定位 · Shift 拖选区间 · 拖动 I/O 边界 · 滚轮缩放 · 中键平移 · 双击重置"
        )

    # ================================================================ 数据
    def shutdown(self) -> None:
        # 关闭窗口后不再由延迟计时器启动新解码任务。
        self._debounce.stop()
        self._path = None
        for job in self._jobs:
            job.obsolete = True

    def set_source(self, path: Path | None, duration_ms: int, *, reset: bool = True, has_audio: bool = False) -> None:
        new_path = Path(path) if path else None
        self.selected_segment = -1
        self._moving = self._drag = None
        self._invalidate_frames()
        for job in self._jobs:
            job.obsolete = True
        self._path = new_path
        self._source_id += 1
        self._wave = QPixmap()
        if new_path and has_audio:
            job = _ThumbJob(-1, new_path, duration_ms, self.loader.toolchain, 0)
            job.generation = self._source_id
            job.signals.ready.connect(self._on_thumb)
            self._jobs.append(job)
            self.loader.pool.start(job)
        self.duration = max(0, int(duration_ms))
        if reset:
            self.position = self.start = self.end = self.offset = 0
            self.zoom = 1.0
            self.zoom_changed.emit(self.zoom)
        self.update()
        self._debounce.start()

    def _invalidate_frames(self) -> None:
        # 缩放或平移后，无需继续为已经离开视口的帧启动解码进程。
        for job in self._jobs:
            if job.slot >= 0:
                job.obsolete = True
        self._generation += 1
        self._thumbs.clear()
        self._inflight.clear()
        self._debounce.start()

    def set_position(self, ms: int) -> None:
        ms = max(0, min(int(ms), self.duration))
        if ms != self.position:
            self.position = ms
            self.update()

    def set_range(self, start: int, end: int) -> None:
        self.start = max(0, min(int(start), self.duration))
        self.end = max(0, min(int(end), self.duration))
        self.update()

    def set_segments(self, segments) -> None:
        self.segments = list(segments or [])
        self.update()

    def set_markers(self, markers: dict[str, int]) -> None:
        self.markers = dict(markers or {})
        self.update()

    def set_zoom(self, zoom: float, anchor_ms: int | None = None) -> None:
        zoom = max(1.0, min(100.0, float(zoom)))
        anchor = self.position if anchor_ms is None else anchor_ms
        ratio = max(0, min(1, (anchor-self.offset)/self.span))
        self.zoom = zoom
        self.offset = max(0, min(max(0, self.duration - self.span), int(anchor - ratio * self.span)))
        self._invalidate_frames()
        self.zoom_changed.emit(self.zoom)
        self.update()

    def position_ratio(self) -> float:
        return (self.position - self.offset) / max(1, self.span)

    # ================================================================ 几何
    @property
    def span(self) -> int:
        return max(1, int(self.duration / max(1.0, self.zoom)))

    def time_at(self, x: float) -> int:
        return max(0, min(self.duration, self.offset + int(x / max(1, self.width()) * self.span)))

    def x_at(self, ms: int) -> int:
        return int((ms - self.offset) / self.span * self.width())

    def _visible(self, ms: int) -> bool:
        return self.offset <= ms <= self.offset + self.span

    # ================================================================ 缩略帧
    def _slot_time(self, slot: int) -> int:
        if self.duration <= 0:
            return 0
        return self.offset + int((slot + 0.5) / self.SLOTS * self.span)

    def _request_missing(self) -> None:
        if self._path is None or self.duration <= 0:
            return
        toolchain = self.loader.toolchain
        if not toolchain.complete:
            return
        width = max(96, int(self.width() / max(1, self.SLOTS)) + 24)
        for slot in range(self.SLOTS):
            if slot in self._thumbs or slot in self._inflight:
                continue
            self._inflight.add(slot)
            job = _ThumbJob(slot, self._path, self._slot_time(slot), toolchain, width)
            job.generation = self._generation
            job.signals.ready.connect(self._on_thumb)
            self._jobs.append(job)
            self.loader.pool.start(job)

    def _on_thumb(self, generation: int, slot: int, data: bytes) -> None:
        self._jobs = [j for j in self._jobs if (j.generation, j.slot) != (generation, slot)]
        if slot == -1:
            if generation == self._source_id and data:
                self._wave.loadFromData(data)
                self.update()
            return
        if generation != self._generation:
            return
        self._inflight.discard(slot)
        if not data:
            return
        image = QImage()
        if image.loadFromData(data):
            self._thumbs[slot] = QPixmap.fromImage(image)
            self.update()

    # ================================================================ 绘制
    def paintEvent(self, event) -> None:  # noqa: N802 - Qt 覆写
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = self.rect()
        painter.fillRect(rect, QColor(theme.BG_ALT))
        band_top = self.TICK_HEIGHT
        band_height = self.THUMB_HEIGHT
        if not self._wave.isNull() and self.duration:
            band_height -= 16
            painter.drawPixmap(
                QRectF(0, band_top+band_height, rect.width(), 16), self._wave,
                QRectF(self.offset/self.duration*self._wave.width(), 0,
                       self.span/self.duration*self._wave.width(), self._wave.height()))
        painter.fillRect(0, band_top, rect.width(), band_height, QColor("#0d1014"))

        # 缩略帧
        if self._thumbs and self.duration > 0:
            for slot, pixmap in self._thumbs.items():
                left = int(slot / self.SLOTS * rect.width())
                width = int(rect.width() / self.SLOTS) + 1
                painter.save()
                painter.setClipRect(left, band_top, width, band_height)
                scaled = pixmap.scaled(
                    width, band_height,
                    Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                    Qt.TransformationMode.SmoothTransformation,
                )
                painter.drawPixmap(left+(width-scaled.width())//2, band_top+(band_height-scaled.height())//2, scaled)
                painter.restore()
        elif self.duration > 0:
            painter.setPen(QColor(theme.TEXT_FAINT))
            painter.drawText(
                QRectF(0, band_top, rect.width(), band_height),
                Qt.AlignmentFlag.AlignCenter,
                "正在生成缩略帧…",
            )
        else:
            painter.setPen(QColor(theme.TEXT_FAINT))
            painter.drawText(
                QRectF(0, band_top, rect.width(), band_height),
                Qt.AlignmentFlag.AlignCenter,
                "未载入视频",
            )

        # 刻度
        painter.setPen(QColor(theme.TEXT_DIM))
        ticks = 8
        for index in range(ticks + 1):
            x = int(index * rect.width() / ticks)
            ms = self.time_at(x)
            painter.drawLine(x, self.TICK_HEIGHT - 6, x, self.TICK_HEIGHT)
            for minor in range(1,5):
                tx = x + int(minor*rect.width()/(5*ticks))
                painter.drawLine(tx, self.TICK_HEIGHT-3, tx, self.TICK_HEIGHT)
            painter.drawText(x + 3, 12, f"{ms // 60000:02}:{ms // 1000 % 60:02}")

        # 保留区间
        if self.duration and self.end > self.start:
            left = self.x_at(self.start)
            right = self.x_at(self.end)
            painter.fillRect(left, band_top, max(1, right - left), band_height, QColor(74, 163, 255, 60))
        boxes = []
        for i, segment in enumerate(self.segments):
            start, end = segment.start_ms, segment.end_ms
            if self._moving and self._moving[0] == i:
                _, start, end = self._moving
            if end < self.offset or start > self.offset + self.span:
                continue
            boxes.append((self.x_at(start), self.x_at(end), i))
        cursor = 0
        for left, right, _ in sorted(boxes):
            if left > cursor:
                painter.fillRect(cursor, band_top, left-cursor, band_height, QColor(3, 9, 18, 142))
            cursor = max(cursor, right)
        if self.segments and cursor < rect.width():
            painter.fillRect(cursor, band_top, rect.width()-cursor, band_height, QColor(3, 9, 18, 142))
        for left, right, i in boxes:
            color = QColor(theme.WARN if i == self.selected_segment else theme.ACCENT)
            painter.setPen(QPen(color, 2))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(QRectF(left, band_top+1, max(1, right-left), band_height-2), 4, 4)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(color)
            for x in (left, right):
                painter.drawRoundedRect(QRectF(x-4, band_top+23, 8, 22), 3, 3)
            if right-left > 22:
                badge = QRectF(left+1, band_top, 20, 17)
                painter.drawRoundedRect(badge, 3, 3)
                painter.setPen(QColor("#07121c"))
                painter.drawText(badge, Qt.AlignmentFlag.AlignCenter, str(i+1))

        # 关键阶段标记
        for role, ms in self.markers.items():
            if not self._visible(ms):
                continue
            x = self.x_at(ms)
            colour = QColor(PHASE_COLORS.get(role, theme.TEXT_FAINT))
            painter.setPen(QPen(colour, 2))
            painter.drawLine(x, band_top - 2, x, band_top + 14)
            painter.setBrush(colour)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawEllipse(QRectF(x - 7, band_top + 14, 14, 14))
            painter.setPen(QColor("#101216"))
            font = painter.font()
            font.setPointSize(7)
            painter.setFont(font)
            painter.drawText(
                QRectF(x - 7, band_top + 14, 14, 14),
                Qt.AlignmentFlag.AlignCenter,
                PHASE_LABELS.get(role, "?"),
            )

        # I/O 边界
        if self.duration and (self.start or self.end):
            for ms, label, colour in (
                (self.start, "I", QColor(theme.OK)),
                (self.end, "O", QColor(theme.WARN)),
            ):
                if not self._visible(ms):
                    continue
                x = self.x_at(ms)
                painter.setPen(QPen(colour, 2))
                painter.drawLine(x, band_top, x, band_top + band_height)
                painter.setBrush(colour)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.drawRoundedRect(QRectF(x - 9, band_top - 1, 18, 14), 3, 3)
                painter.setPen(QColor("#101216"))
                painter.drawText(
                    QRectF(x - 9, band_top - 1, 18, 14),
                    Qt.AlignmentFlag.AlignCenter,
                    label,
                )

        # 播放指针
        if self.duration:
            x = self.x_at(self.position)
            painter.setPen(QPen(QColor(theme.WARN), 2))
            painter.drawLine(x, 0, x, band_top + self.THUMB_HEIGHT)
            painter.setBrush(QColor(theme.WARN))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawEllipse(QRectF(x - 4, 0, 8, 8))

        painter.setPen(QColor(theme.BORDER))
        # 关键：必须清空画刷，否则继承上一次的画刷会把整块区域填成高亮色
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRect(rect.adjusted(0, 0, -1, -1))

    # ================================================================ 交互
    def mousePressEvent(self, event) -> None:  # noqa: N802 - Qt 覆写
        self.setFocus()
        x = event.position().x()
        self._anchor = self.time_at(x)
        self._pan_x, self._pan_offset = x, self.offset
        if event.button() == Qt.MouseButton.MiddleButton:
            self._drag = "pan"
        elif event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
            self._drag = "range"
            self.start = self._anchor
            self.end = self._anchor
        elif event.position().y() >= self.TICK_HEIGHT and self._pick_segment(x):
            self.update()
            return
        elif (self.start or self.end) and abs(x - self.x_at(self.start)) < 7:
            self._drag = "start"
        elif self.end and abs(x - self.x_at(self.end)) < 7:
            self._drag = "end"
        else:
            self._drag = "seek"
            self.seek.emit(self._anchor)
        self.update()

    def _pick_segment(self, x: float) -> bool:
        self.selected_segment = -1
        for i, seg in enumerate(self.segments):
            a, b = self.x_at(seg.start_ms), self.x_at(seg.end_ms)
            if min(abs(x-a), abs(x-b)) <= 7:
                self.selected_segment = i
                self._moving = (i, seg.start_ms, seg.end_ms)
                self._drag = "left" if abs(x-a) <= abs(x-b) else "right"
                return True
            if a <= x <= b:
                self.selected_segment = i
        return False

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Delete and self.selected_segment >= 0:
            self.segment_deleted.emit(self.selected_segment)
            self.selected_segment = -1
            return
        super().keyPressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802 - Qt 覆写
        x = event.position().x()
        ms = self.time_at(x)
        if self._moving:
            i, a, b = self._moving
            if self._drag == "left":
                a = min(ms, b-1)
            else:
                b = max(ms, a+1)
            self._moving = (i, a, b)
        elif self._drag == "pan":
            delta = int((x - self._pan_x) / max(1, self.width()) * self.span)
            self.offset = max(0, min(max(0, self.duration - self.span), self._pan_offset - delta))
            self._invalidate_frames()
        elif self._drag == "range":
            self.start, self.end = sorted((ms, self._anchor))
            self.range_changed.emit(self.start, self.end)
        elif self._drag == "start":
            self.start = min(ms, self.end)
            self.range_changed.emit(self.start, self.end)
        elif self._drag == "end":
            self.end = max(ms, self.start)
            self.range_changed.emit(self.start, self.end)
        elif self._drag == "seek":
            self.seek.emit(ms)
        self.update()

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 - Qt 覆写
        self.mouseMoveEvent(event)
        if self._moving:
            move, self._moving = self._moving, None
            self.segment_edited.emit(*move)
        if self._drag in ("range", "start", "end"):
            self.range_finished.emit()
        self._drag = None

    def wheelEvent(self, event) -> None:  # noqa: N802 - Qt 覆写
        anchor = self.time_at(event.position().x())
        factor = 1.3 if event.angleDelta().y() > 0 else 1 / 1.3
        self.set_zoom(self.zoom * factor, anchor_ms=anchor)
        event.accept()

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802 - Qt 覆写
        self.zoom, self.offset = 1.0, 0
        self._invalidate_frames()
        self.zoom_changed.emit(self.zoom)
        self.update()

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt 覆写
        super().resizeEvent(event)
        self._debounce.start()
