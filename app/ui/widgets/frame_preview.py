"""帧预览与时间轴：拖动即取帧，异步加载不阻塞界面。

实现说明：
* 抽帧走后台线程池（ffmpeg 管道输出 PNG），主线程只做 QPixmap 转换。
* 同一 (路径, 时间) 只发一次请求；内存缓存上限 96 张，避免拖动时爆内存。
* 界面上的时间轴只用整数毫秒，和数据库存储一致（文档 7.2）。
"""

from __future__ import annotations

from collections import OrderedDict
from pathlib import Path

from PySide6.QtCore import QObject, QRunnable, QThreadPool, QTimer, Qt, Signal
from PySide6.QtWidgets import (
    QLineEdit,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSlider,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from ...media.ffmpeg import Toolchain
from ...media.thumbnails import grab_frame_png
from .. import theme
from .common import ImageView


def format_ms(ms: int) -> str:
    ms = max(0, int(ms))
    seconds, milli = divmod(ms, 1000)
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{seconds:02d}.{milli:03d}"
    return f"{minutes:02d}:{seconds:02d}.{milli:03d}"


def parse_timecode(text: str) -> int | None:
    """解析 ``mm:ss.mmm`` / ``hh:mm:ss.mmm`` / 纯秒。"""
    raw = (text or "").strip()
    if not raw:
        return None
    parts = raw.split(":")
    try:
        if len(parts) == 1:
            return int(round(float(parts[0]) * 1000))
        if len(parts) == 2:
            minutes, rest = parts
            return int(minutes) * 60_000 + int(round(float(rest) * 1000))
        if len(parts) == 3:
            hours, minutes, rest = parts
            return int(hours) * 3_600_000 + int(minutes) * 60_000 + int(round(float(rest) * 1000))
    except ValueError:
        return None
    return None


class _FrameSignals(QObject):
    ready = Signal(str, bytes)
    failed = Signal(str)


class _FrameJob(QRunnable):
    def __init__(self, key: str, path: Path, time_ms: int, toolchain: Toolchain, width: int) -> None:
        super().__init__()
        self.key = key
        self.path = path
        self.time_ms = time_ms
        self.toolchain = toolchain
        self.width = width
        self.signals = _FrameSignals()

    def run(self) -> None:  # pragma: no cover - 线程内执行
        data = grab_frame_png(self.toolchain, self.path, self.time_ms, width=self.width)
        if data:
            self.signals.ready.emit(self.key, data)
        else:
            self.signals.failed.emit(self.key)


class FrameLoader(QObject):
    """抽帧请求去重 + 缓存。"""

    frame_ready = Signal(str, bytes)
    frame_failed = Signal(str)

    def __init__(self, toolchain: Toolchain, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.toolchain = toolchain
        self.pool = QThreadPool(self)
        self.pool.setMaxThreadCount(2)
        self._cache: "OrderedDict[str, bytes]" = OrderedDict()
        self._inflight: set[str] = set()
        self._jobs: list[_FrameJob] = []

    def update_toolchain(self, toolchain: Toolchain) -> None:
        self.toolchain = toolchain

    @staticmethod
    def make_key(path: Path, time_ms: int, width: int = 640) -> str:
        try:
            stamp = Path(path).stat().st_mtime_ns
        except OSError:
            stamp = 0
        return f"{path}|{stamp}|{int(time_ms)}|{width}"

    def cached(self, path: Path, time_ms: int, width: int = 640) -> bytes | None:
        return self._cache.get(self.make_key(path, time_ms, width))

    def request(self, path: Path, time_ms: int, *, width: int = 640) -> bytes | None:
        key = self.make_key(path, time_ms, width)
        if key in self._cache:
            self._cache.move_to_end(key)
            return self._cache[key]
        if key in self._inflight:
            return None
        if not self.toolchain.complete:
            return None
        self._inflight.add(key)
        job = _FrameJob(key, Path(path), int(time_ms), self.toolchain, width)
        job.signals.ready.connect(self._on_ready)
        job.signals.failed.connect(self._on_failed)
        self._jobs.append(job)
        self.pool.start(job, 1)
        return None

    def _on_ready(self, key: str, data: bytes) -> None:
        self._inflight.discard(key)
        self._jobs = [job for job in self._jobs if job.key != key]
        self._cache[key] = data
        while len(self._cache) > 96:
            self._cache.popitem(last=False)
        self.frame_ready.emit(key, data)

    def _on_failed(self, key: str) -> None:
        self._inflight.discard(key)
        self._jobs = [job for job in self._jobs if job.key != key]
        self.frame_failed.emit(key)


class Timeline(QWidget):
    """时间轴：滑块 + 精确时间显示 + 入点/出点快捷标记。"""

    position_changed = Signal(int)
    in_marked = Signal(int)
    out_marked = Signal(int)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.duration_ms = 0
        self._position = 0
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)

        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setRange(0, 0)
        self.slider.setSingleStep(100)
        self.slider.setPageStep(1000)
        self.slider.valueChanged.connect(self._on_slider)
        layout.addWidget(self.slider)

        row = QHBoxLayout()
        row.setSpacing(6)
        self.time_label = QLabel("00:00.000 / 00:00.000")
        self.time_label.setStyleSheet(f"color: {theme.TEXT_DIM}; font-family: Consolas;")
        row.addWidget(self.time_label)
        row.addStretch(1)
        self.jump_edit = QLineEdit()
        self.jump_edit.setPlaceholderText("跳转 mm:ss.mmm")
        self.jump_edit.setMaximumWidth(120)
        self.jump_edit.returnPressed.connect(self._jump_to_time)
        row.addWidget(self.jump_edit)
        self.jump = QSpinBox()
        self.jump.setRange(1, 120)
        self.jump.setValue(1)
        row.addWidget(self.jump)
        for label, delta in (("-10s", -10_000), ("-1s", -1_000), ("+1s", 1_000), ("+10s", 10_000)):
            button = QPushButton(label)
            button.setFixedWidth(52)
            button.clicked.connect(lambda _=False, d=delta: self.step(d))
            row.addWidget(button)
        layout.addLayout(row)

        mark_row = QHBoxLayout()
        mark_row.setSpacing(6)
        for text, signal in (("标记入点 (I)", self.in_marked), ("标记出点 (O)", self.out_marked)):
            button = QPushButton(text)
            button.clicked.connect(lambda _=False, s=signal: s.emit(self._position))
            mark_row.addWidget(button)
        mark_row.addStretch(1)
        self.frame_label = QLabel("逐帧：← / →")
        self.frame_label.setObjectName("Faint")
        mark_row.addWidget(self.frame_label)
        layout.addLayout(mark_row)

    def _jump_to_time(self) -> None:
        ms = parse_timecode(self.jump_edit.text())
        if ms is None or not 0 <= ms <= self.duration_ms:
            self.time_label.setText("时间无效或超出素材范围")
            return
        self.set_position(ms)

    # ------------------------------------------------------------------ 状态
    def set_duration(self, duration_ms: int) -> None:
        self.duration_ms = max(0, int(duration_ms))
        self.slider.setRange(0, self.duration_ms)
        self._update_label()

    def position(self) -> int:
        return self._position

    def set_position(self, ms: int) -> None:
        ms = max(0, min(int(ms), self.duration_ms))
        self._position = ms
        block = self.slider.blockSignals(True)
        self.slider.setValue(ms)
        self.slider.blockSignals(block)
        self._update_label()
        self.position_changed.emit(ms)

    def step(self, delta_ms: int) -> None:
        self.set_position(self._position + delta_ms)

    def step_frame(self, frames: int, fps: float) -> None:
        frame_ms = int(1000 / fps) if fps > 0 else 40
        self.set_position(self._position + frames * frame_ms)

    def _on_slider(self, value: int) -> None:
        self._position = value
        self._update_label()
        self.position_changed.emit(value)

    def _update_label(self) -> None:
        self.time_label.setText(
            f"{format_ms(self._position)} / {format_ms(self.duration_ms)}"
        )


class FramePreview(QWidget):
    """预览面板：图片 + 时间轴。"""

    position_changed = Signal(int)

    def __init__(self, loader: FrameLoader, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.loader = loader
        self._path: Path | None = None
        self._pending_ms = 0
        self._debounce = QTimer(self)
        self._debounce.setSingleShot(True)
        self._debounce.setInterval(120)
        self._debounce.timeout.connect(self._load_now)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        self.image = ImageView("选择素材后显示画面")
        layout.addWidget(self.image, 1)
        self.timeline = Timeline()
        layout.addWidget(self.timeline)
        self.timeline.position_changed.connect(self._on_position)
        loader.frame_ready.connect(self._on_frame)
        loader.frame_failed.connect(self._on_frame_failed)

    # ------------------------------------------------------------------ API
    def set_source(self, path: Path | None, duration_ms: int) -> None:
        self._path = Path(path) if path else None
        self.timeline.set_duration(duration_ms)
        if self._path is None:
            self.image.clear_image()
            return
        self._pending_ms = 0
        self._debounce.start()

    def position(self) -> int:
        return self.timeline.position()

    def set_position(self, ms: int) -> None:
        self.timeline.set_position(ms)

    def refresh(self) -> None:
        self._debounce.start()

    # ------------------------------------------------------------------ 内部
    def _on_position(self, ms: int) -> None:
        self._pending_ms = ms
        self.position_changed.emit(ms)
        self._debounce.start()

    def _load_now(self) -> None:
        if self._path is None:
            return
        cached = self.loader.cached(self._path, self._pending_ms)
        if cached:
            self.image.set_image_bytes(cached)
            return
        self.loader.request(self._path, self._pending_ms)

    def _on_frame(self, key: str, data: bytes) -> None:
        if self._path is None:
            return
        expected = self.loader.make_key(self._path, self._pending_ms)
        if key == expected:
            self.image.set_image_bytes(data)

    def _on_frame_failed(self, key: str) -> None:
        if self._path and key == self.loader.make_key(self._path, self._pending_ms):
            self.image.clear_image()
            self.image.setText("画面读取失败，请尝试其它时间点或检查源文件")
