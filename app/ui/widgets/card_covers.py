"""道具库封面。仅为进入视口的条目请求视频帧，切换地图后丢弃过期结果。"""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QObject, QPersistentModelIndex, Qt
from PySide6.QtGui import QPixmap

from ...context import AppContext
from ...domain.enums import AssetKind, MediaRole
from ...domain.errors import InvalidRegionError
from ...domain.models import Segment
from ...media.render import normalize_segments
from .frame_preview import FrameLoader, format_ms
from .visuals import cover_image

DATA = Qt.ItemDataRole.UserRole + 1
WIDTH = 440


class CardCovers(QObject):
    def __init__(self, ctx: AppContext, cards, loader: FrameLoader) -> None:
        super().__init__(cards)
        self.ctx = ctx
        self.loader = loader
        self.cards = cards
        self.pending: dict[str, list[QPersistentModelIndex]] = {}
        cards.cover_requested.connect(self._request, Qt.ConnectionType.QueuedConnection)
        loader.frame_ready.connect(self._ready)
        loader.frame_failed.connect(self._failed)

    def _request(self, index: QPersistentModelIndex) -> None:
        if not index.isValid():
            return
        data = index.data(DATA)
        if not data or data.get("cover_state") != "new":
            return
        lineup_id = index.data(Qt.ItemDataRole.UserRole)
        clip = self._video(lineup_id)
        if not clip:
            self._fallback(index)
            return
        path, ms, duration = clip
        if duration:
            data["duration"] = format_ms(duration).split(".")[0].lstrip("0") or "0"
            if data["duration"].startswith(":"):
                data["duration"] = "0" + data["duration"]
        data["cover_state"] = "loading"
        self.cards.item(index.row()).setData(DATA, data)
        if not self.loader.toolchain.complete:
            self._fallback(index)
            return
        key = self.loader.make_key(path, ms, WIDTH)
        self.pending.setdefault(key, []).append(index)
        cached = self.loader.request(path, ms, width=WIDTH)
        if cached:
            self._ready(key, cached)

    def _video(self, lineup_id: str) -> tuple[Path, int, int] | None:
        # 已生成的教学视频优先，只在尚无成片时读取剪辑区间的第一帧。
        media = self.ctx.lineups.media_for(lineup_id)
        for link in media.get(MediaRole.THROW.value, []):
            asset = self.ctx.assets_repo.get(link.asset_id)
            if asset and asset.kind == AssetKind.VIDEO and self.ctx.assets.exists(asset.relative_path):
                return self.ctx.assets.absolute(asset.relative_path), 0, asset.duration_ms or 0
        cuts = self.ctx.lineups.segment_sources(lineup_id)
        if cuts:
            first = cuts[0]
            asset = self.ctx.assets_repo.get(first["source_asset_id"])
            if asset and asset.kind == AssetKind.VIDEO and self.ctx.assets.exists(asset.relative_path):
                # 复用渲染时的时间排序和重叠区间合并，避免草稿与最终成片封面不同。
                if all(cut["source_asset_id"] == asset.id for cut in cuts):
                    segments = [Segment(cut["start_ms"], cut["end_ms"]) for cut in cuts]
                    try:
                        ordered = normalize_segments(segments, asset.duration_ms or max(s.end_ms for s in segments))
                    except InvalidRegionError:
                        return None
                    duration = sum(s.end_ms - s.start_ms for s in ordered)
                    return self.ctx.assets.absolute(asset.relative_path), ordered[0].start_ms, duration
                duration = sum(max(0, cut["end_ms"] - cut["start_ms"]) for cut in cuts)
                return self.ctx.assets.absolute(asset.relative_path), first["start_ms"], duration
        return None

    def _ready(self, key: str, payload: bytes) -> None:
        indexes = self.pending.pop(key, [])
        if not indexes:
            return
        pixmap = QPixmap()
        pixmap.loadFromData(payload)
        for index in indexes:
            if not index.isValid():
                continue
            if pixmap.isNull():
                self._fallback(index)
            else:
                self._finish(index, pixmap, "video")

    def _failed(self, key: str) -> None:
        for index in self.pending.pop(key, []):
            if index.isValid():
                self._fallback(index)

    def _fallback(self, index: QPersistentModelIndex) -> None:
        media = self.ctx.lineups.media_for(index.data(Qt.ItemDataRole.UserRole))
        for role in (MediaRole.AIM, MediaRole.STAND, MediaRole.RESULT, MediaRole.THROW):
            for link in media.get(role.value, []):
                asset = self.ctx.assets_repo.get(link.asset_id)
                if asset and asset.kind == AssetKind.IMAGE and self.ctx.assets.exists(asset.relative_path):
                    pix = cover_image(self.ctx.assets.absolute(asset.relative_path), WIDTH)
                    if not pix.isNull():
                        self._finish(index, pix, "image")
                        return
        self._finish(index, None, "missing")

    def _finish(self, index: QPersistentModelIndex, pixmap: QPixmap | None, state: str) -> None:
        data = index.data(DATA)
        data.update(thumb=pixmap, cover_state=state)
        self.cards.item(index.row()).setData(DATA, data)
