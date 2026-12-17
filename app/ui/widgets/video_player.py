"""真实视频播放器：QMediaPlayer + QVideoWidget，带代理回退与逐帧定位。

为什么不再用「抽帧刷新」冒充播放：
* 抽帧只能显示静帧，没有音轨、没有连续帧率，也不能算「播放器」；
* Qt Multimedia（PySide6-Addons）在 Windows 上用 FFmpeg 后端，能直接解码 H.264/AAC MP4；
* 对不支持的编码（如 10bit HEVC、部分 MKV），自动用 FFmpeg 生成 H.264 代理文件再播放，
  代理保持与原片相同的时长与时间基，因此时间戳可以直接复用。

对外接口保持与旧版 VideoPreview 兼容（set_source / toggle_play / position / step_frame /
rate / player / set_play_ranges / shutdown），避免工作台其它逻辑与回归测试失效。
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QPoint, QSize, QUrl, Qt, Signal
from PySide6.QtGui import QGuiApplication, QPixmap, QShortcut
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QMenu,
    QWidgetAction,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QSlider,
    QVBoxLayout,
    QWidget,
)

from .. import theme
from .video_surface import VideoFrameLabel
from .visuals import icon

try:  # QtMultimedia 属于 PySide6-Addons
    from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer, QVideoSink
    from PySide6.QtMultimediaWidgets import QVideoWidget

    MULTIMEDIA_AVAILABLE = True
    MULTIMEDIA_IMPORT_ERROR = ""
except Exception as exc:  # pragma: no cover - 缺依赖路径
    QMediaPlayer = None  # type: ignore
    QAudioOutput = None  # type: ignore
    QVideoSink = None  # type: ignore
    QVideoWidget = None  # type: ignore
    MULTIMEDIA_AVAILABLE = False
    MULTIMEDIA_IMPORT_ERROR = str(exc)


class _FrameStepper:
    """逐帧定位：按真实 PTS 取上一帧/下一帧（VFR 也适用）。"""

    def __init__(self, loader, owner: "VideoPlayer") -> None:
        self.loader = loader
        self.owner = owner
        self._request = 0
        self._jobs: dict[int, object] = {}

    def invalidate(self) -> None:
        self._request += 1

    def step(self, direction: int) -> None:
        path = self.owner._path
        if path is None:
            return
        from .frame_stepper import StepJob

        self._request += 1
        job = StepJob(self.loader.toolchain, path, self.owner.position(), direction, self._request)
        job.signals.ready.connect(self._ready)
        job.signals.failed.connect(self._failed)
        self._jobs[self._request] = job
        self.loader.pool.start(job, 2)

    def _ready(self, request: int, ms: int) -> None:
        self._jobs.pop(request, None)
        if request == self._request:
            self.owner.set_position(ms)

    def _failed(self, request: int, message: str) -> None:
        self._jobs.pop(request, None)
        if request == self._request:
            from ...safety.redaction import redact

            self.owner.show_message(redact(message))


class VideoPlayer(QWidget):
    position_changed = Signal(int)
    duration_changed = Signal(int)
    playing_changed = Signal(bool)
    playback_error = Signal(str)
    proxy_created = Signal(str)

    def __init__(self, loader, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.loader = loader
        self.fps = 25.0
        self.duration_ms = 0
        self._path: Path | None = None
        self._proxy_path: Path | None = None
        self._position = 0
        self._from_player = False
        self._ranges: list[tuple[int, int]] = []
        self._range_index = 0
        self._stepper = _FrameStepper(loader, self)
        self._pending_proxy = False

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(6)

        # ---- 画面
        self.stage = QFrame()
        self.stage.setObjectName("VideoStage")
        self.stage.setStyleSheet(
            f"#VideoStage {{ background: #000; border: 1px solid {theme.BORDER}; border-radius: 8px; }}"
        )
        stage_layout = QVBoxLayout(self.stage)
        stage_layout.setContentsMargins(0, 0, 0, 0)
        self.video_widget = None
        self.fallback_label = VideoFrameLabel("未载入视频")
        self.fallback_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.fallback_label.setStyleSheet(f"color: {theme.TEXT_FAINT}; font-size: 13px;")
        self.fallback_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        # 离屏/无原生视频表面时（离屏截图、部分远程桌面），QVideoWidget 无法显示画面；
        # 此时改用 QVideoSink 把解码帧画到 QLabel 上，保证截图与自动化测试能看到真实画面。
        self._use_video_widget = MULTIMEDIA_AVAILABLE and QGuiApplication.platformName() not in {
            "offscreen",
            "minimal",
        }
        self.sink = None
        if self._use_video_widget:
            self.video_widget = QVideoWidget()
            self.video_widget.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
            stage_layout.addWidget(self.video_widget)
        else:
            if MULTIMEDIA_AVAILABLE:
                self.sink = QVideoSink(self)
                self.sink.videoFrameChanged.connect(self._on_video_frame)
                self.fallback_label.setText("未载入视频")
            else:
                self.fallback_label.setText(
                    "未安装 PySide6-Addons，无法播放音视频。\n"
                    "可执行：pip install \"PySide6-Addons==6.12.1\""
                )
            stage_layout.addWidget(self.fallback_label)
        self.stage.setMinimumHeight(220)
        root.addWidget(self.stage, 1)

        # ---- 进度条（点击跳转）
        self.seek_slider = QSlider(Qt.Orientation.Horizontal)
        self.seek_slider.setRange(0, 0)
        self.seek_slider.setSingleStep(100)
        self.seek_slider.sliderMoved.connect(self._on_slider_moved)
        root.addWidget(self.seek_slider)

        # 两侧等分可用宽度，播放键始终对准画面中线。
        bar = QFrame()
        bar.setObjectName("Transport")
        bar.setStyleSheet("""
            QFrame#Transport { border-bottom: 1px solid #283545; }
            QPushButton { padding:0; border:none; background:transparent; border-radius:6px; }
            QPushButton:hover { background:#203347; }
            QPushButton:pressed { background:#294a6b; }
            QComboBox { padding:2px 5px; border-radius:5px; }
        """)
        row = QHBoxLayout(bar)
        row.setContentsMargins(6, 0, 6, 5)
        row.setSpacing(4)
        self.clock = QHBoxLayout()
        self.clock.setSpacing(5)
        self.time_label = QLabel("00:00.000 / 00:00.000")
        self.time_label.setStyleSheet("font: 14px Consolas")
        self.clock.addWidget(self.time_label)
        row.addLayout(self.clock, 1)
        self.clock.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)

        def control(key: str, tip: str, size: int = 20) -> QPushButton:
            b = QPushButton()
            b.setFixedSize(40, 36)
            b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setIconSize(QSize(size, size))
            self._set_icon(b, key, tip)
            return b

        self.prev_button = control("previous", "上一帧  ←")
        self.play_button = control("start", "播放  空格", 26)
        self.next_button = control("next", "下一帧  →")
        self.prev_button.clicked.connect(lambda: self.step_frame(-1))
        self.play_button.clicked.connect(self.toggle_play)
        self.next_button.clicked.connect(lambda: self.step_frame(1))
        self.transport = QHBoxLayout()
        for button in (self.prev_button, self.play_button, self.next_button):
            self.transport.addWidget(button)
        row.addLayout(self.transport)
        self.jump_menu = QMenu(self)
        for delta in (-5, -1, 1, 5):
            text = ("后退" if delta < 0 else "前进") + f" {abs(delta)} 秒"
            self.jump_menu.addAction(text, lambda checked=False, d=delta: self.step_ms(1000*d))
        bar.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        bar.customContextMenuRequested.connect(lambda pos: self.jump_menu.popup(bar.mapToGlobal(pos)))
        bar.setToolTip("右键跳转 1 秒或 5 秒 · Shift + ← / → 跳转 5 秒")

        side = QHBoxLayout()
        side.addStretch()
        side.setSpacing(8)
        self.rate = QComboBox()
        self.rate.setFixedSize(72, 29)
        self.rate.setAccessibleName("播放速度")
        for rate in (0.25, 0.5, 0.75, 1.0, 1.25, 1.5, 2.0):
            self.rate.addItem(f"{rate:g}×", rate)
        self.rate.setCurrentIndex(3)
        self.rate.currentIndexChanged.connect(self._set_rate)
        side.addWidget(self.rate)
        self.sound_button = control("sound", "音量与静音", 23)
        self.volume_popup = QMenu(self)
        content = QWidget()
        audio_row = QHBoxLayout(content)
        self.mute_button = control("sound", "静音")
        self.mute_button.setCheckable(True)
        self.mute_button.toggled.connect(self._toggle_mute)
        audio_row.addWidget(self.mute_button)
        self.volume = QSlider(Qt.Orientation.Horizontal)
        self.volume.setAccessibleName("音量")
        self.volume.setRange(0, 100)
        self.volume.setValue(60)
        self.volume.setFixedWidth(116)
        self.volume.valueChanged.connect(self._set_volume)
        audio_row.addWidget(self.volume)
        self.percent_label = QLabel("60%")
        self.percent_label.setMinimumWidth(40)
        audio_row.addWidget(self.percent_label)
        volume_action = QWidgetAction(self.volume_popup)
        volume_action.setDefaultWidget(content)
        self.volume_popup.addAction(volume_action)
        self.sound_button.clicked.connect(self._open_volume)
        side.addWidget(self.sound_button)
        self.fullscreen_button = control("expand", "全屏", 23)
        self.fullscreen_button.clicked.connect(self.toggle_fullscreen)
        side.addWidget(self.fullscreen_button)
        row.addLayout(side, 1)
        root.addWidget(bar)
        self.transport.setSpacing(18)
        self.exit_fullscreen = QShortcut("Esc", self)
        self.exit_fullscreen.setEnabled(False)
        self.exit_fullscreen.activated.connect(self.toggle_fullscreen)

        self.play_status = QLabel("未载入视频")
        self.play_status.setObjectName("Hint")
        self.play_status.setWordWrap(True)
        root.addWidget(self.play_status)

        # ---- 播放器
        self.player = None
        if MULTIMEDIA_AVAILABLE:
            self.player = QMediaPlayer(self)
            self.audio = QAudioOutput(self)
            self.audio.setVolume(0.6)
            self.player.setAudioOutput(self.audio)
            if self.video_widget is not None:
                self.player.setVideoOutput(self.video_widget)
            self.player.positionChanged.connect(self._on_player_position)
            self.player.durationChanged.connect(self._on_player_duration)
            self.player.playbackStateChanged.connect(self._on_player_state)
            self.player.errorOccurred.connect(self._on_player_error)
            self.player.mediaStatusChanged.connect(self._on_media_status)
            if self.sink is not None:
                self.player.setVideoSink(self.sink)
        self._fullscreen = False

    # ================================================================ 载入
    def set_source(self, path: Path | None, duration_ms: int) -> None:
        self._stepper.invalidate()  # 丢弃上一素材尚未返回的逐帧结果
        self._path = Path(path) if path else None
        self._proxy_path = None
        self._pending_proxy = False
        self.duration_ms = max(0, int(duration_ms))
        self._ranges = []
        self._range_index = 0
        self._position = 0
        self.seek_slider.setRange(0, self.duration_ms)
        self.seek_slider.setValue(0)
        if self.player is not None:
            self.player.stop()
            self.player.setSource(
                QUrl.fromLocalFile(str(self._path.resolve())) if self._path else QUrl()
            )
        for control in (self.play_button, self.prev_button, self.next_button):
            control.setEnabled(self._path is not None and MULTIMEDIA_AVAILABLE)
        if self._path is None:
            self.show_message("未载入视频")
        elif not MULTIMEDIA_AVAILABLE:
            self.show_message("缺少 QtMultimedia：安装 PySide6-Addons 后可播放音视频")
        else:
            self.play_status.hide()
            self.fallback_label.setText("")
        self._update_time_label()

    def is_ready(self) -> bool:
        return self._path is not None

    @property
    def timeline(self) -> "VideoPlayer":
        """兼容旧接口：旧版预览把时间轴作为子控件暴露（preview.timeline.duration_ms）。

        新版播放器自带进度条，直接返回自身即可满足 duration_ms / set_position 等访问。
        """
        return self

    def current_path(self) -> Path | None:
        return self._proxy_path or self._path

    def using_proxy(self) -> bool:
        return self._proxy_path is not None

    def use_proxy(self, proxy: Path) -> None:
        """播放不兼容格式时切换到 FFmpeg 生成的编辑代理（时间戳一致）。"""
        if self.player is None:
            return
        self._pending_proxy = False
        self._proxy_path = Path(proxy)
        was_playing = self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState
        position = self.position()
        self.player.setSource(QUrl.fromLocalFile(str(self._proxy_path.resolve())))
        self.player.setPosition(position)
        if was_playing:
            self.player.play()
        self.show_message("当前使用兼容代理播放（时间戳与原片一致）")
        self.proxy_created.emit(str(self._proxy_path))

    # ================================================================ 播放
    def play(self) -> None:
        if self.player is not None and self._path is not None:
            self.player.play()

    def pause(self) -> None:
        if self.player is not None:
            self.player.pause()

    def toggle_play(self) -> None:
        if self.player is None or self._path is None:
            return
        if self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            self.player.pause()
        else:
            if self._ranges:
                start, end = self._ranges[self._range_index]
                if not start <= self.position() < end:
                    self.player.setPosition(start)
            self.player.play()

    def is_playing(self) -> bool:
        if self.player is None:
            return False
        return self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState

    def position(self) -> int:
        return self._position

    def set_position(self, ms: int) -> None:
        ms = max(0, min(int(ms), self.duration_ms or int(ms)))
        self._position = ms
        if self.player is not None and self._path is not None:
            self._from_player = True
            self.player.setPosition(ms)
            self._from_player = False
        block = self.seek_slider.blockSignals(True)
        self.seek_slider.setValue(ms)
        self.seek_slider.blockSignals(block)
        self._update_time_label()
        self.position_changed.emit(ms)

    def step_ms(self, delta_ms: int) -> None:
        self.pause()
        self.set_position(self.position() + delta_ms)

    def step_frame(self, direction: int) -> None:
        self.pause()
        self._stepper.step(direction)

    def set_play_ranges(self, ranges: list[tuple[int, int]]) -> None:
        self._ranges = list(ranges or [])
        self._range_index = 0
        if self._ranges:
            self.set_position(self._ranges[0][0])

    @staticmethod
    def _set_icon(button: QPushButton, key: str, tip: str) -> None:
        button.setIcon(icon(key, size=button.iconSize().width()))
        button.setToolTip(tip)
        button.setAccessibleName(tip.split("  ")[0])

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if hasattr(self, "transport"):
            self.transport.setSpacing(24 if self.width() >= 680 else 3)

    def _open_volume(self) -> None:
        size = self.volume_popup.sizeHint()
        corner = self.sound_button.rect().topRight()
        self.volume_popup.popup(self.sound_button.mapToGlobal(corner) - QPoint(size.width(), size.height()+4))

    def toggle_fullscreen(self) -> None:
        window = self.window()
        if self._fullscreen:
            if self._was_maximized:
                window.showMaximized()
            else:
                window.showNormal()
            self._set_icon(self.fullscreen_button, "expand", "全屏")
        else:
            self._was_maximized = window.isMaximized()
            window.showFullScreen()
            self._set_icon(self.fullscreen_button, "shrink", "退出全屏  Esc")
        self._fullscreen = not self._fullscreen
        self.exit_fullscreen.setEnabled(self._fullscreen)

    def show_message(self, text: str) -> None:
        from ...safety.redaction import redact

        message = redact(text)
        self.play_status.setText(message)
        self.play_status.setVisible(bool(message))
        if self.video_widget is None:
            self.fallback_label.setText(message)

    def shutdown(self) -> None:
        self._stepper.invalidate()
        if self.player is not None:
            self.player.stop()
            self.player.setSource(QUrl())

    # ================================================================ 内部
    def _on_slider_moved(self, value: int) -> None:
        self.set_position(value)

    def _on_player_position(self, ms: int) -> None:
        if not self._from_player and ms == self._position and self.player and self.player.isPlaying():
            pass
        self._position = int(ms)
        block = self.seek_slider.blockSignals(True)
        self.seek_slider.setValue(self._position)
        self.seek_slider.blockSignals(block)
        self._update_time_label()
        self.position_changed.emit(self._position)
        if self._ranges and self.player is not None and self.player.isPlaying():
            start, end = self._ranges[self._range_index]
            if self._position >= end:
                self._range_index += 1
                if self._range_index >= len(self._ranges):
                    self._range_index = 0
                    first = self._ranges[0][0]
                    self.player.pause()
                    self.set_position(first)
                    return
                self.player.setPosition(self._ranges[self._range_index][0])

    def _on_player_duration(self, ms: int) -> None:
        if ms > 0 and abs(ms - self.duration_ms) > 50:
            self.duration_ms = int(ms)
            self.seek_slider.setRange(0, self.duration_ms)
            self._update_time_label()
            self.duration_changed.emit(self.duration_ms)

    def _on_player_state(self, state) -> None:
        playing = state == QMediaPlayer.PlaybackState.PlayingState
        self._set_icon(self.play_button, "pause" if playing else "start", "暂停  空格" if playing else "播放  空格")
        self.playing_changed.emit(playing)

    def _on_media_status(self, status) -> None:
        if self.player is None:
            return
        if status == QMediaPlayer.MediaStatus.LoadedMedia and self._path and not self.is_playing():
            # 载入后请求一帧，选择素材时保持静止，不抢播声音。
            self.player.pause()
        if status == QMediaPlayer.MediaStatus.InvalidMedia:
            self._handle_playback_failure("媒体格式不受支持")

    def _on_video_frame(self, frame) -> None:
        """离屏模式：把解码帧画到 QLabel 上（仅当没有原生视频窗口时）。"""
        if self.video_widget is not None:
            return
        image = frame.toImage()
        if image.isNull():
            return
        self.fallback_label.setPixmap(QPixmap.fromImage(image))

    def _on_player_error(self, error, message: str) -> None:
        if error == QMediaPlayer.Error.NoError:
            return
        self._handle_playback_failure(message or str(error))

    def _handle_playback_failure(self, message: str) -> None:
        self.show_message("播放失败：" + message)
        self.playback_error.emit(message)

    def _set_rate(self) -> None:
        if self.player is not None:
            self.player.setPlaybackRate(float(self.rate.currentData()))

    def _toggle_mute(self, muted: bool) -> None:
        self._set_icon(self.mute_button, "muted" if muted else "sound", "取消静音" if muted else "静音")
        self._set_icon(self.sound_button, "muted" if muted or not self.volume.value() else "sound", "音量与静音")
        if self.player is not None and hasattr(self, "audio"):
            self.audio.setMuted(muted)

    def _set_volume(self, value: int) -> None:
        self.percent_label.setText(f"{value}%")
        if value and self.mute_button.isChecked():
            self.mute_button.setChecked(False)
        self._set_icon(self.sound_button, "sound" if value else "muted", "音量与静音")
        if hasattr(self, "audio"):
            self.audio.setVolume(max(0.0, min(1.0, value / 100)))

    def _update_time_label(self) -> None:
        from .frame_preview import format_ms

        self.time_label.setText(
            f"{format_ms(self._position)} / {format_ms(self.duration_ms)}"
        )

    def hideEvent(self, event) -> None:  # noqa: N802 - Qt 覆写
        self.pause()
        super().hideEvent(event)
