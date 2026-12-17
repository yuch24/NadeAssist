"""无 QtMultimedia 时的本地静音播放器适配器。"""
from __future__ import annotations

from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtGui import QImage, QPixmap

from ...services.playback_service import PlaybackService


class SilentPlayer(QObject):
    positionChanged = Signal(int)
    playbackStateChanged = Signal(object)
    errorOccurred = Signal(object, str)

    def __init__(self, toolchain, image, parent=None) -> None:
        super().__init__(parent)
        self.service = PlaybackService(toolchain)
        self.image = image
        self.path = None
        self._position = 0
        self.rate = 1.0
        self._playing = False
        self.timer = QTimer(self)
        self.timer.setInterval(15)
        self.timer.timeout.connect(self._tick)

    def setSource(self, url) -> None:
        from pathlib import Path
        self.stop()
        self.path = Path(url.toLocalFile()) if url.isLocalFile() else None
        self._position = 0

    def isPlaying(self) -> bool:
        return self._playing

    def position(self) -> int:
        return self._position

    def setPosition(self, ms: int) -> None:
        playing = self._playing
        self.pause()
        self._position = ms
        if playing:
            self.play()

    def play(self) -> None:
        if self.path:
            self.service.start(self.path, self._position, self.rate)
            self._playing = True
            self.timer.start()
            self.playbackStateChanged.emit(True)

    def pause(self) -> None:
        self.service.stop()
        self._playing = False
        self.timer.stop()
        self.playbackStateChanged.emit(False)

    def stop(self) -> None:
        self.pause()

    def setPlaybackRate(self, rate: float) -> None:
        playing = self._playing
        self.pause()
        self.rate = rate
        if playing:
            self.play()

    def _tick(self) -> None:
        frame = self.service.take_frame()
        if frame:
            ms, data = frame
            self.image.set_image(QPixmap.fromImage(QImage(data, 640, 360, 640*3, QImage.Format.Format_RGB888).copy()))
            self._position = ms
            self.positionChanged.emit(ms)
        if self.service.done:
            error = self.service.error
            self.pause()
            if error:
                self.errorOccurred.emit(error.code, str(error))
