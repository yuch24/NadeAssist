"""连续视频与精确抽帧共用预览；无多媒体模块时保留既有抽帧功能。"""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QUrl, Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QComboBox, QHBoxLayout, QLabel, QPushButton

from .frame_preview import FramePreview
from .range_timeline import RangeTimeline

try:
    from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer, QVideoSink
except ImportError:
    QMediaPlayer = None


class VideoPreview(FramePreview):
    def __init__(self, loader, parent=None) -> None:
        super().__init__(loader, parent)
        self.player = None
        self.fps = 25.0
        self._from_player = False
        self._ranges = []
        self._range_index = 0
        self._step_request = 0
        self._step_jobs = {}
        self.timeline.slider.hide()
        self.timeline.jump.hide()
        self.range_bar = RangeTimeline()
        self.layout().insertWidget(1, self.range_bar)
        self.range_bar.seek.connect(self.set_position)
        self.range_bar.range_selected.connect(self._selected_range)
        self.timeline.in_marked.connect(self._set_in)
        self.timeline.out_marked.connect(self._set_out)
        controls = QHBoxLayout()
        self.play_button = QPushButton("播放")
        self.play_button.clicked.connect(self.toggle_play)
        controls.addWidget(self.play_button)
        self.rate = QComboBox()
        for rate in (0.25, 0.5, 0.75, 1.0, 1.25, 1.5, 2.0):
            self.rate.addItem(f"{rate:g}×", rate)
        self.rate.setCurrentIndex(3)
        self.rate.currentIndexChanged.connect(self._set_rate)
        controls.addWidget(self.rate)
        for label, direction in (("上一帧", -1), ("下一帧", 1)):
            button = QPushButton(label)
            button.clicked.connect(lambda _=False, d=direction: self.step_frame(d))
            controls.addWidget(button)
        self.play_status = QLabel("未载入视频")
        self.play_status.setObjectName("Hint")
        self.play_status.setWordWrap(True)
        controls.addWidget(self.play_status, 1)
        self.layout().insertLayout(1, controls)
        if QMediaPlayer is not None:
            self.player = QMediaPlayer(self)
            self.audio = QAudioOutput(self)
            self.audio.setVolume(0.6)
            self.sink = QVideoSink(self)
            self.player.setAudioOutput(self.audio)
            self.player.setVideoSink(self.sink)
            self.sink.videoFrameChanged.connect(self._video_frame)
            self.player.positionChanged.connect(self._player_position)
            self.player.playbackStateChanged.connect(self._state_changed)
            self.player.errorOccurred.connect(self._error)
        else:
            from .silent_player import SilentPlayer
            self.player = SilentPlayer(loader.toolchain, self.image, self)
            self.player.positionChanged.connect(self._player_position)
            self.player.playbackStateChanged.connect(self._state_changed)
            self.player.errorOccurred.connect(self._error)
            self.play_status.setText("静音连续预览 · 可安装同版本 PySide6-Addons 启用音轨")

    def set_source(self, path: Path | None, duration_ms: int) -> None:
        self._step_request += 1
        self._ranges = []
        if self.player:
            self.player.stop()
            if hasattr(self.player, "service"):
                self.player.service.toolchain = self.loader.toolchain
            self.player.setSource(QUrl.fromLocalFile(str(path.resolve())) if path else QUrl())
            self.play_button.setEnabled(bool(path))
            self.play_status.setText("就绪 · Shift 拖选区间" if QMediaPlayer else "静音连续预览 · Shift 拖选区间")
        self.range_bar.duration = duration_ms
        self.range_bar.start = self.range_bar.end = self.range_bar.position = self.range_bar.offset = 0
        self.range_bar.zoom = 1.0
        super().set_source(path, duration_ms)
        self.timeline.set_position(0)

    def _set_in(self, ms: int) -> None:
        self.range_bar.start = ms
        self.range_bar.update()

    def _set_out(self, ms: int) -> None:
        self.range_bar.end = ms
        self.range_bar.update()

    def _selected_range(self, start: int, end: int) -> None:
        self.timeline.in_marked.emit(start)
        self.timeline.out_marked.emit(end)

    def _on_position(self, ms: int) -> None:
        self.range_bar.position = ms
        self.range_bar.update()
        if self._from_player:
            self._pending_ms = ms
            self.position_changed.emit(ms)
            return
        if self.player:
            self.player.setPosition(ms)
        super()._on_position(ms)

    def _player_position(self, ms: int) -> None:
        if self._ranges and self.player and self.player.isPlaying():
            start, end = self._ranges[self._range_index]
            if ms >= end:
                self._range_index += 1
                if self._range_index >= len(self._ranges):
                    self.player.pause()
                    self._range_index = 0
                    self.player.setPosition(self._ranges[0][0])
                    return
                self.player.setPosition(self._ranges[self._range_index][0])
                return
        self._from_player = True
        self.timeline.set_position(ms)
        self._from_player = False

    def toggle_play(self) -> None:
        if self.player and self._path:
            self._debounce.stop()
            if self.player.isPlaying():
                self.player.pause()
            else:
                if self._ranges:
                    start, end = self._ranges[self._range_index]
                    if not start <= self.player.position() < end:
                        self.player.setPosition(start)
                self.player.play()

    def set_play_ranges(self, ranges: list[tuple[int, int]]) -> None:
        self._ranges = ranges
        self._range_index = 0
        if ranges:
            self.set_position(ranges[0][0])

    def step_frame(self, direction: int) -> None:
        if self.player:
            self.player.pause()
        if self._path is None:
            return
        from .frame_stepper import StepJob
        self._step_request += 1
        job = StepJob(self.loader.toolchain, self._path, self.position(), direction, self._step_request)
        job.signals.ready.connect(self._step_ready)
        job.signals.failed.connect(self._step_failed)
        self._step_jobs[self._step_request] = job
        self.loader.pool.start(job)

    def _step_ready(self, request: int, ms: int) -> None:
        self._step_jobs.pop(request, None)
        if request == self._step_request:
            self.set_position(ms)

    def _step_failed(self, request: int, message: str) -> None:
        self._step_jobs.pop(request, None)
        if request == self._step_request:
            from ...safety.redaction import redact
            self.play_status.setText(redact(message))

    def _set_rate(self) -> None:
        if self.player:
            self.player.setPlaybackRate(self.rate.currentData())

    def _video_frame(self, frame) -> None:
        if self.player and self.player.isPlaying():
            image = frame.toImage()
            if not image.isNull():
                self.image.set_image(QPixmap.fromImage(image))

    def _state_changed(self, state) -> None:
        self.play_button.setText("暂停" if self.player.isPlaying() else "播放")

    def _error(self, error, message: str) -> None:
        from ...safety.redaction import redact
        self.play_status.setText("播放失败，可逐帧查看或尝试代理文件：" + redact(message))

    def _on_frame(self, key: str, data: bytes) -> None:
        if not self.player or not self.player.isPlaying():
            super()._on_frame(key, data)

    def hideEvent(self, event) -> None:
        if self.player:
            self.player.pause()
        super().hideEvent(event)

    def shutdown(self) -> None:
        self._step_request += 1
        self._debounce.stop()
        if self.player:
            self.player.stop()
            self.player.setSource(QUrl())
