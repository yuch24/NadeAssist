"""教学短片播放器：默认静音、循环、自动播放，离开详情即停止。

只接受**已经生成好的教学短片**（不接原始视频），避免「教学页悄悄播整段原片」。
离屏/远程桌面环境没有原生视频表面时，用 QVideoSink 把解码帧画到 QLabel。
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, Signal, QSignalBlocker
from PySide6.QtGui import QGuiApplication, QPixmap
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QSlider,
    QToolButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from .. import theme
from .video_surface import VideoFrameLabel
from .visuals import icon

try:
    from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer, QVideoSink
    from PySide6.QtMultimediaWidgets import QVideoWidget

    MULTIMEDIA_AVAILABLE = True
except Exception:  # pragma: no cover - 缺依赖
    QMediaPlayer = None  # type: ignore
    MULTIMEDIA_AVAILABLE = False


def _clock(ms: int) -> str:
    minutes, seconds = divmod(max(0, ms) // 1000, 60)
    return f"{minutes:02}:{seconds:02}"


class _Progress(QSlider):
    """单击直接跳转，拖动期间由鼠标控制进度，松开后只定位一次。"""
    def _pick(self, event) -> None:
        ratio = min(1, max(0, (event.position().x() - 5) / max(1, self.width() - 10)))
        self.setSliderPosition(round(self.maximum() * ratio))

    def mousePressEvent(self, event) -> None:
        if event.button() != Qt.MouseButton.LeftButton:
            return
        self.setSliderDown(True)
        self._pick(event)
        event.accept()

    def mouseMoveEvent(self, event) -> None:
        if self.isSliderDown():
            self._pick(event)
            event.accept()

    def mouseReleaseEvent(self, event) -> None:
        if self.isSliderDown() and event.button() == Qt.MouseButton.LeftButton:
            self._pick(event)
            self.setSliderDown(False)
            event.accept()


class ClipPlayer(QWidget):
    failed = Signal(str)
    duration_changed = Signal(int)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._path: Path | None = None
        self._muted = True
        self._loop = True
        self._aspect_ratio = 16 / 9
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        self.stage = QFrame()
        self.stage.setStyleSheet(
            "background:#05080c; border:0;"
        )
        stage_layout = QVBoxLayout(self.stage)
        stage_layout.setContentsMargins(0, 0, 0, 0)
        self.video_widget = None
        self.frame_label = VideoFrameLabel("没有教学短片")
        self.frame_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.frame_label.setStyleSheet(f"color: {theme.TEXT_FAINT}; font-size: 12px;")
        self.frame_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        self._use_widget = MULTIMEDIA_AVAILABLE and QGuiApplication.platformName() not in {
            "offscreen",
            "minimal",
        }
        self.sink = None
        if self._use_widget:
            self.video_widget = QVideoWidget()
            self.video_widget.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
            stage_layout.addWidget(self.video_widget)
            self.video_widget.videoSink().videoFrameChanged.connect(self._on_frame)
        else:
            if MULTIMEDIA_AVAILABLE:
                self.sink = QVideoSink(self)
                self.sink.videoFrameChanged.connect(self._on_frame)
            stage_layout.addWidget(self.frame_label)
        self.stage.setMinimumHeight(150)
        root.addWidget(self.stage)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)

        controls = QFrame()
        controls.setObjectName("ClipControls")
        controls.setStyleSheet("""
            QFrame#ClipControls {background:#080e16; border:0; border-radius:0 0 7px 7px;}
            QToolButton {border:0; padding:0; background:transparent; border-radius:5px;}
            QToolButton:hover {background:#263649;}
            QSlider::groove:horizontal {height:4px; background:#405064; border:none; border-radius:2px;}
            QSlider::sub-page:horizontal {background:#2da4ff; border-radius:2px;}
            QSlider::handle:horizontal {background:#6dc2ff; width:10px; margin:-3px 0; border:none; border-radius:5px;}
        """)
        rows = QVBoxLayout(controls)
        rows.setContentsMargins(9, 0, 9, 4)
        rows.setSpacing(0)
        self.seek = _Progress(Qt.Orientation.Horizontal)
        self.seek.setAccessibleName("短片进度")
        self.seek.setRange(0, 0)
        self.seek.setEnabled(False)
        self.seek.setFixedHeight(13)
        self.seek.setTracking(False)
        self.seek.setSingleStep(1000)
        self.seek.setPageStep(5000)
        self.seek.sliderMoved.connect(self._time)
        self.seek.valueChanged.connect(self._seek)
        rows.addWidget(self.seek)
        bar = QHBoxLayout()
        bar.setSpacing(5)
        rows.addLayout(bar)
        root.addWidget(controls)
        self.play_button = QToolButton()
        self._button(self.play_button, "start", "播放")
        self.play_button.clicked.connect(self.toggle)
        bar.addWidget(self.play_button)
        self.time_label = QLabel("00:00 / 00:00")
        self.time_label.setStyleSheet("background:transparent; color:#f0f5fb; font:13px Consolas;")
        bar.addWidget(self.time_label)
        bar.addStretch(1)
        self.mute_button = QToolButton()
        self.loop_button = QToolButton()
        for button, callback in ((self.mute_button, self._on_mute), (self.loop_button, self._on_loop)):
            button.setCheckable(True)
            button.toggled.connect(callback)
            bar.addWidget(button)

        self.player = None
        self.audio = None
        self.mute_button.setChecked(True)
        self.loop_button.setChecked(True)
        if MULTIMEDIA_AVAILABLE:
            self.player = QMediaPlayer(self)
            self.audio = QAudioOutput(self)
            self.audio.setMuted(True)
            self.player.setAudioOutput(self.audio)
            if self.video_widget is not None:
                self.player.setVideoOutput(self.video_widget)
            elif self.sink is not None:
                self.player.setVideoSink(self.sink)
            self.player.positionChanged.connect(self._on_position)
            self.player.durationChanged.connect(self._on_duration)
            self.player.playbackStateChanged.connect(self._on_state)
            self.player.errorOccurred.connect(self._on_error)
            self.player.mediaStatusChanged.connect(self._on_media_status)
            if hasattr(QMediaPlayer, "Loops"):
                self.player.setLoops(QMediaPlayer.Loops.Infinite)
        else:
            self.play_button.setEnabled(False)
            self.frame_label.setText("缺少 QtMultimedia，无法播放短片")

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        # 由可用宽度决定画面高度，避免播放器被上下伸缩布局压成横条。
        height = max(150, min(560, round(self.width() / self._aspect_ratio)))
        if self.stage.height() != height:
            self.stage.setFixedHeight(height)

    # ------------------------------------------------------------------ 接口
    def load(self, path: Path | None, *, autoplay: bool = True) -> None:
        candidate = Path(path) if path else None
        if (candidate is not None and candidate == self._path and self.player is not None
                and self.player.source() == QUrl_from_local(candidate)):
            if autoplay:
                self.player.play()
            return
        self._aspect_ratio = 16 / 9
        self.stop()
        self._on_duration(0)
        self._path = Path(path) if path else None
        if self.player is None:
            return
        if self._path is None:
            self.frame_label.setText("没有教学短片")
            self.play_button.setEnabled(False)
            return
        self.play_button.setEnabled(True)
        self.frame_label.setText("加载中…")
        self.player.setSource(QUrl_from_local(self._path))
        self.player.setPosition(0)
        if autoplay:
            self.player.play()

    def stop(self) -> None:
        if self.player is not None:
            self.player.stop()
            self.player.setSource(QUrl_from_local(None))

    def toggle(self) -> None:
        if self.player is None or self._path is None:
            return
        if self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            self.player.pause()
        else:
            self.player.play()

    def is_playing(self) -> bool:
        if self.player is None:
            return False
        return self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState

    def duration(self) -> int:
        return int(self.player.duration()) if self.player is not None else 0

    # ------------------------------------------------------------------ 内部
    def _on_frame(self, frame) -> None:
        size = frame.size()
        if size.height() > 0:
            self._aspect_ratio = size.width() / size.height()
            height = max(150, min(560, round(self.width() / self._aspect_ratio)))
            if self.stage.height() != height:
                self.stage.setFixedHeight(height)
        if self.video_widget is not None:
            return
        image = frame.toImage()
        if image.isNull():
            return
        self.frame_label.setPixmap(QPixmap.fromImage(image))

    @staticmethod
    def _button(button: QToolButton, key: str, label: str, color: str = "#eef5ff") -> None:
        button.setFixedSize(30, 27)
        button.setIcon(icon(key, color, 18))
        button.setToolTip(label)
        button.setAccessibleName(label)
        button.setCursor(Qt.CursorShape.PointingHandCursor)

    def _time(self, ms: int) -> None:
        self.time_label.setText(f"{_clock(ms)} / {_clock(self.seek.maximum())}")

    def _seek(self, ms: int) -> None:
        if self.player is not None and self.seek.isEnabled():
            self.player.setPosition(ms)
            self._time(ms)

    def _on_position(self, ms: int) -> None:
        if self.seek.isSliderDown():
            return
        with QSignalBlocker(self.seek):
            self.seek.setValue(ms)
        self._time(ms)

    def _on_duration(self, ms: int) -> None:
        with QSignalBlocker(self.seek):
            self.seek.setRange(0, max(0, ms))
        self.seek.setEnabled(ms > 0)
        self.duration_changed.emit(int(ms))
        self._on_position(self.player.position() if self.player else 0)

    def _on_state(self, state) -> None:
        playing = state == QMediaPlayer.PlaybackState.PlayingState
        self._button(self.play_button, "pause" if playing else "start", "暂停" if playing else "播放")

    def _on_media_status(self, status) -> None:
        if self.player is not None and status == QMediaPlayer.MediaStatus.InvalidMedia:
            self._fail("短片无法解码")

    def _on_error(self, error, message: str) -> None:
        if self.player is not None and error != QMediaPlayer.Error.NoError:
            self._fail(message or str(error))

    def _fail(self, message: str) -> None:
        from ...safety.redaction import redact

        self.frame_label.setText("播放失败：" + redact(message))
        self.failed.emit(redact(message))

    def _on_mute(self, muted: bool) -> None:
        self._muted = muted
        self._button(self.mute_button, "muted" if muted else "sound", "取消静音" if muted else "静音")
        if self.audio is not None:
            self.audio.setMuted(muted)

    def _on_loop(self, loop: bool) -> None:
        self._loop = loop
        self._button(self.loop_button, "loop", "关闭循环" if loop else "开启循环",
                     "#49b2ff" if loop else "#eef5ff")
        if self.player is not None and hasattr(QMediaPlayer, "Loops"):
            self.player.setLoops(
                QMediaPlayer.Loops.Infinite if loop else QMediaPlayer.Loops.Once
            )

    def hideEvent(self, event) -> None:  # noqa: N802 - Qt 覆写
        self.stop()
        super().hideEvent(event)


def QUrl_from_local(path: Path | None):  # noqa: N802 - 小工具，避免到处 import
    from PySide6.QtCore import QUrl

    return QUrl.fromLocalFile(str(path.resolve())) if path else QUrl()
