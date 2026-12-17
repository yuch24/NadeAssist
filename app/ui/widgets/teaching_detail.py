"""统一教学详情：视频优先（自动静音循环播放），下面是关键图片与操作说明。

设计原则（V1.4.4）：
* **只播放剪辑好的教学短片**，绝不回退到完整原视频；
* 没有视频就不显示视频区，图文/纯文字道具不出现大块空白；
* 道具库、练习模块共用这一份数据与组件；
* 标题只在详情顶部出现一次（compact 模式下不渲染标题，避免重复）。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QScrollArea,
    QToolButton,
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ...domain.enums import MediaRole
from ...domain.models import Lineup
from .. import theme
from .clip_player import MULTIMEDIA_AVAILABLE, ClipPlayer
from .teaching_photos import PhotoViewer, TeachingPhotos
from .frame_preview import format_ms

ROLE_LABELS = {
    MediaRole.STAND: "站位图",
    MediaRole.AIM: "瞄准图",
    MediaRole.THROW: "出手图",
    MediaRole.RESULT: "落点图",
}


@dataclass(slots=True)
class TeachingData:
    lineup_id: str
    name: str
    map_display: str
    meta: str
    instructions: str = ""
    images: dict[str, Path] = field(default_factory=dict)
    clip_path: Path | None = None
    clip_duration_ms: int = 0
    clip_regen_possible: bool = False
    start_label: str = ""
    target_label: str = ""
    has_map: bool = False
    source_title: str = ""
    source_time_ms: int | None = None
    teaching_kinds: list[str] = field(default_factory=list)

    @property
    def has_video(self) -> bool:
        return self.clip_path is not None

    @property
    def has_quick(self) -> bool:
        return bool(self.images or self.instructions.strip())

    @property
    def has_map_tab(self) -> bool:
        return bool(self.start_label or self.target_label or self.has_map)

    @classmethod
    def build(cls, ctx, lineup: Lineup) -> "TeachingData":
        from ...services.lineup_service import LineupService

        service = LineupService(ctx)
        images: dict[str, Path] = {}
        for role in (MediaRole.STAND, MediaRole.AIM, MediaRole.RESULT, MediaRole.THROW):
            for media in lineup.media_of(role):
                preview = _annotation_preview(ctx, media)
                candidate = preview
                if candidate is None:
                    asset = ctx.assets_repo.get(media.asset_id)
                    if asset is not None and asset.kind.value == "image":
                        candidate = ctx.assets.absolute(asset.relative_path)
                if candidate is not None and candidate.exists():
                    images[role.value] = candidate
                    break

        clip_path, clip_ms = None, 0
        clip = service.teaching_clip(lineup.id)
        if clip is not None:
            clip_path, clip_ms = clip
        regen_possible = bool(lineup.segments)
        meta_parts = [
            lineup.map_display,
            lineup.side.label,
            lineup.grenade_type.label,
            lineup.throw_method.label,
        ]
        if lineup.start_area or lineup.target_area:
            meta_parts.append(f"{lineup.start_area or '—'} → {lineup.target_area or '—'}")
        return cls(
            lineup_id=lineup.id,
            name=lineup.name,
            map_display=lineup.map_display,
            meta="　·　".join(meta_parts),
            instructions=lineup.instructions,
            images=images,
            clip_path=clip_path,
            clip_duration_ms=clip_ms,
            clip_regen_possible=regen_possible,
            start_label=lineup.start_area or "",
            target_label=lineup.target_area or "",
            has_map=bool(lineup.xyz_json or lineup.landing_json),
            source_title=lineup.source_title,
            source_time_ms=lineup.source_start_ms,
            teaching_kinds=lineup.teaching_kinds,
        )


def _annotation_preview(ctx, media) -> Path | None:
    if not media.annotation_json:
        return None
    try:
        payload = json.loads(media.annotation_json)
    except (TypeError, ValueError):
        return None
    preview_id = payload.get("preview_asset_id")
    if not preview_id:
        return None
    asset = ctx.assets_repo.get(preview_id)
    if asset is None:
        return None
    path = ctx.assets.absolute(asset.relative_path)
    return path if path.exists() else None


class TeachingDetailWidget(QWidget):
    open_map_requested = Signal(str)
    edit_requested = Signal(str)
    clip_regenerated = Signal(str)

    def __init__(self, ctx, *, compact: bool = False, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self.compact = compact
        self.data: TeachingData | None = None

        from ..jobbridge import JobBridge
        self._regen_jobs: dict[str, str] = {}
        self.bridge = JobBridge(ctx.queue, self)
        self.bridge.event.connect(self._on_regen_event)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(0, 0, 6, 0)
        layout.setSpacing(10)
        layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.scroll.setWidget(content)
        outer.addWidget(self.scroll)

        if not compact:
            self.title = QLabel("")
            self.title.setWordWrap(True)
            self.title.setStyleSheet("font-size: 19px; font-weight: 700;")
            layout.addWidget(self.title)
            self.meta = QLabel("")
            self.meta.setObjectName("Hint")
            self.meta.setWordWrap(True)
            layout.addWidget(self.meta)
        else:
            self.title = None
            self.meta = None

        # ---------------- 视频（优先）
        self.video_section = QWidget()
        video_layout = QVBoxLayout(self.video_section)
        video_layout.setContentsMargins(0, 0, 0, 0)
        video_layout.setSpacing(4)
        self.player = ClipPlayer()
        self.player.failed.connect(self._on_clip_failed)
        video_layout.addWidget(self.player, 1)
        self.video_hint = QLabel("")
        self.video_hint.setObjectName("Faint")
        self.video_hint.setWordWrap(True)
        video_layout.addWidget(self.video_hint)
        regen_row = QHBoxLayout()
        regen_row.addStretch(1)
        self.regen_button = QPushButton("重新生成教学短片")
        self.regen_button.setVisible(False)
        self.regen_button.clicked.connect(self._regenerate_clip)
        regen_row.addWidget(self.regen_button)
        video_layout.addLayout(regen_row)
        self.video_section.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)
        layout.addWidget(self.video_section)

        self.quick_page = TeachingPhotos()
        self.quick_page.requested.connect(self._zoom_image)
        layout.addWidget(self.quick_page)

        self.instructions = QLabel("")
        self.instructions.setWordWrap(True)
        self.instructions.setStyleSheet("font-size: 13px; line-height: 155%;")
        layout.addWidget(self.instructions)

        # ---------------- 地图/来源信息（一行，不再单独选项卡）
        self.map_page = QWidget()
        map_layout = QHBoxLayout(self.map_page)
        map_layout.setContentsMargins(0, 0, 0, 0)
        map_layout.setSpacing(8)
        self.map_info = QLabel("")
        self.map_info.setWordWrap(True)
        self.map_info.setObjectName("Hint")
        map_layout.addWidget(self.map_info, 1)
        self.open_map_button = QPushButton("在地图上查看")
        self.open_map_button.setMaximumWidth(140)
        self.open_map_button.clicked.connect(self._emit_map)
        map_layout.addWidget(self.open_map_button)
        layout.addWidget(self.map_page)

        self.source_label = QLabel("")
        self.source_label.setObjectName("Faint")
        self.source_label.setWordWrap(True)
        self.source_toggle = QToolButton()
        self.source_toggle.setText("来源与原视频时间  ›")
        self.source_toggle.setCheckable(True)
        self.source_toggle.toggled.connect(self.source_label.setVisible)
        layout.addWidget(self.source_toggle)
        layout.addWidget(self.source_label)
        self.source_label.hide()

    # ------------------------------------------------------------------ 数据
    def set_lineup(self, lineup: Lineup) -> None:
        self.set_data(TeachingData.build(self.ctx, lineup))

    def set_data(self, data: TeachingData) -> None:
        self.data = data
        if self.title is not None:
            self.title.setText(data.name)
        if self.meta is not None:
            self.meta.setText(data.meta)

        # 视频：有短片才显示；有区间但短片缺失时给出重新生成
        self.video_section.setVisible(data.has_video or data.clip_regen_possible)
        self.video_hint.setVisible(not data.has_video or not MULTIMEDIA_AVAILABLE)
        self.player.setVisible(data.has_video)
        self.regen_button.setVisible(bool(data.clip_regen_possible and not data.has_video))
        self.regen_button.setEnabled(data.lineup_id not in self._regen_jobs.values())
        if data.has_video:
            self.player.load(data.clip_path, autoplay=True)
            self.video_hint.setText(
                f"教学短片 {format_ms(data.clip_duration_ms)} · 静音循环"
            )
        else:
            self.player.stop()
            self.video_hint.setText(
                "这张卡片还没有教学短片。"
                if not data.clip_regen_possible
                else "短片文件缺失或无效，可重新生成。"
            )
        if not MULTIMEDIA_AVAILABLE:
            self.video_hint.setText("缺少 QtMultimedia，无法播放短片（可安装 PySide6-Addons）")

        self.quick_page.set_photos(
            [(ROLE_LABELS[role], data.images[role.value]) for role in MediaRole if role.value in data.images],
            has_video=data.has_video,
        )

        self.instructions.setText(data.instructions or "（未填写操作说明）")
        self.instructions.setVisible(bool(data.instructions.strip()))

        if data.has_map_tab:
            parts = []
            if data.start_label:
                parts.append(f"起点：{data.start_label}")
            if data.target_label:
                parts.append(f"落点：{data.target_label}")
            parts.append("坐标来源：本地离线采集的真实坐标" if data.has_map else "仅二维图像标记（非世界坐标）")
            self.map_info.setText("　·　".join(parts))
        self.map_page.setVisible(data.has_map_tab)
        self.open_map_button.setVisible(data.has_map_tab)

        source = ""
        if data.source_title:
            source = f"来源：{data.source_title}"
            if data.source_time_ms:
                source += f"　原视频 {format_ms(data.source_time_ms)}"
        self.source_label.setText(source)
        self.source_toggle.setVisible(bool(source))
        self.source_label.setVisible(bool(source) and self.source_toggle.isChecked())
        self.scroll.verticalScrollBar().setValue(0)

    # ------------------------------------------------------------------ 动作
    def _zoom_image(self, index: int) -> None:
        if not 0 <= index < len(self.quick_page.photos):
            return
        # 放大图片时暂停，关闭后只恢复原先正在播放的那条短片。
        original = self.data
        resume = self.player.is_playing()
        if resume:
            self.player.player.pause()
        viewer = PhotoViewer(self.quick_page.photos, index, self)
        viewer.exec()
        viewer.deleteLater()
        if resume and self.isVisible() and self.data is original:
            self.player.player.play()

    def _emit_map(self) -> None:
        if self.data is not None:
            self.open_map_requested.emit(self.data.lineup_id)

    def _on_clip_failed(self, message: str) -> None:
        if self.data is None:
            return
        self.video_hint.show()
        self.video_hint.setText("短片播放失败：" + message + "，可重新生成。")
        self.regen_button.setVisible(bool(self.data.clip_regen_possible))

    def _regenerate_clip(self) -> None:
        if self.data is None or self.data.lineup_id in self._regen_jobs.values():
            return
        from ...domain.enums import JobKind

        lineup_id = self.data.lineup_id
        self.regen_button.setEnabled(False)
        self.video_section.show()
        self.video_hint.setText("正在后台重新生成短片，可继续浏览其他道具…")
        job_id = self.ctx.queue.submit(JobKind.REGENERATE_CLIP, {"lineup_id": lineup_id}, heavy=True)
        self._regen_jobs[job_id] = lineup_id

    def _on_regen_event(self, event) -> None:
        if event.job_id not in self._regen_jobs or not event.state.is_terminal:
            return
        lineup_id = self._regen_jobs.pop(event.job_id)
        from ...domain.enums import JobState

        if event.state == JobState.COMPLETED:
            if self.data and self.data.lineup_id == lineup_id:
                lineup = self.ctx.lineups.get(lineup_id)
                if lineup is not None:
                    self.set_lineup(lineup)
            self.clip_regenerated.emit(lineup_id)
        elif self.data and self.data.lineup_id == lineup_id:
            self.video_hint.setText("短片生成未完成：" + event.message)
            self.regen_button.show()
            self.regen_button.setEnabled(True)

    def stop_playback(self) -> None:
        self.player.stop()

    def hideEvent(self, event) -> None:  # noqa: N802 - Qt 覆写
        self.player.stop()
        super().hideEvent(event)


class TeachingDetailDialog(QDialog):
    """把教学详情包成弹窗，供练习页等复用。"""

    def __init__(self, ctx, lineup_id: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        lineup = ctx.lineups.get(lineup_id)
        if lineup is None:
            raise ValueError("道具不存在")
        self.setWindowTitle(f"教学详情 · {lineup.name}")
        self.resize(880, 700)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        self.detail = TeachingDetailWidget(ctx, compact=False)
        self.detail.set_lineup(lineup)
        layout.addWidget(self.detail, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        close = buttons.button(QDialogButtonBox.StandardButton.Close)
        if close is not None:
            close.setText("关闭")
        buttons.rejected.connect(self.reject)
        buttons.accepted.connect(self.accept)
        layout.addWidget(buttons)
        self.finished.connect(lambda _r: self.detail.stop_playback())


__all__ = ["TeachingData", "TeachingDetailWidget", "TeachingDetailDialog"]
