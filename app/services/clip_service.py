"""剪辑服务：探测、渲染短片、提取关键帧、生成代理。

所有产物都登记进 assets 表，卡片只引用资产 id，便于追溯与去重
（文档 7.2：原始素材不覆盖，编辑保存为非破坏性 EDL）。
"""

from __future__ import annotations

from pathlib import Path
from typing import Sequence

from ..context import AppContext
from ..domain.enums import AssetKind, MediaRole, PhaseLabel
from ..domain.errors import InvalidInputError, MediaFormatError, NotFoundError
from ..domain.models import Asset, LineupMedia, Segment, VideoInfo
from ..media.ffmpeg import Cancellation
from ..media.render import RenderOptions, normalize_segments
from ..storage.db import utc_now
from ..storage.paths import safe_filename, sha256_file


class ClipService:
    def __init__(self, ctx: AppContext) -> None:
        self.ctx = ctx

    # ---------------------------------------------------------------- 读取
    def asset_path(self, asset_id: str) -> Path:
        asset = self.ctx.assets_repo.get(asset_id)
        if asset is None:
            raise NotFoundError("资产不存在", detail=asset_id)
        path = self.ctx.assets.absolute(asset.relative_path)
        if not path.exists():
            raise NotFoundError("资产文件已丢失，请重新链接素材", detail=asset.relative_path)
        return path

    def probe_asset(self, asset_id: str) -> VideoInfo:
        path = self.asset_path(asset_id)
        info = self.ctx.probe.probe(path)
        self.ctx.assets_repo.update_media_info(
            asset_id, width=info.width, height=info.height, duration_ms=info.duration_ms
        )
        return info

    # ---------------------------------------------------------------- 渲染
    def render_clip(
        self,
        source_asset_id: str,
        segments: Sequence[Segment],
        *,
        name: str,
        info: VideoInfo | None = None,
        options: RenderOptions | None = None,
        cancel: Cancellation | None = None,
        progress=None,
    ) -> Asset:
        source = self.asset_path(source_asset_id)
        info = info or self.probe_asset(source_asset_id)
        cleaned = normalize_segments(segments, info.duration_ms)
        total_ms = sum(s.duration_ms for s in cleaned)
        if total_ms < 300:
            raise InvalidInputError("片段总时长过短（<0.3 秒），请扩大区间")
        # 使用时间戳保证同名多次渲染不覆盖，便于回溯
        from datetime import datetime

        target = self.ctx.assets.render_dir / (
            f"{safe_filename(name, fallback='clip')}_{datetime.now().strftime('%Y%m%d-%H%M%S%f')}.mp4"
        )
        self.ctx.renderer.render(
            source,
            cleaned,
            target,
            info,
            options=options,
            cancel=cancel,
            on_progress=progress,
        )
        return self._register(target, AssetKind.VIDEO, source_id=None, source_start_ms=cleaned[0].start_ms,
                              duration_ms=total_ms)

    def extract_frame(
        self,
        source_asset_id: str,
        timestamp_ms: int,
        *,
        name: str,
        cancel: Cancellation | None = None,
    ) -> Asset:
        source = self.asset_path(source_asset_id)
        from datetime import datetime

        target = self.ctx.assets.render_dir / (
            f"{safe_filename(name, fallback='frame')}_{int(timestamp_ms)}_{datetime.now().strftime('%H%M%S%f')}.png"
        )
        self.ctx.renderer.extract_frame(source, timestamp_ms, target, cancel=cancel)
        width, height = 0, 0
        try:
            width, height = self.ctx.probe.probe_image(target)
        except MediaFormatError:
            pass
        return self._register(
            target, AssetKind.IMAGE, source_id=None, source_start_ms=timestamp_ms,
            duration_ms=None, width=width or None, height=height or None,
        )

    def make_media(
        self, asset_id: str, role: MediaRole, *, source_time_ms: int | None, order: int = 0
    ) -> LineupMedia:
        if self.ctx.assets_repo.get(asset_id) is None:
            raise NotFoundError("资产不存在", detail=asset_id)
        return LineupMedia(asset_id=asset_id, role=role, display_order=order, source_time_ms=source_time_ms)

    def render_proxy(self, source_asset_id: str, *, cancel: Cancellation | None = None, progress=None) -> Asset:
        source = self.asset_path(source_asset_id)
        info = self.probe_asset(source_asset_id)
        target = self.ctx.assets.cache_dir / f"proxy_{source_asset_id}.mp4"
        self.ctx.renderer.render_proxy(source, target, info, cancel=cancel, on_progress=progress)
        return self._register(target, AssetKind.VIDEO, source_id=None, source_start_ms=0,
                              duration_ms=info.duration_ms)

    # ---------------------------------------------------------------- 内部
    def _register(
        self,
        path: Path,
        kind: AssetKind,
        *,
        source_id: str | None,
        source_start_ms: int | None,
        duration_ms: int | None,
        width: int | None = None,
        height: int | None = None,
    ) -> Asset:
        digest = sha256_file(path)
        # 成片只能复用同目录的独立成片，不能把原片或缓存代理挂到卡片上。
        for existing in self.ctx.assets_repo.find_by_sha(digest):
            other = self.ctx.assets.absolute(existing.relative_path)
            if (existing.kind == kind and other.parent == path.parent.resolve()
                    and other.is_file() and sha256_file(other) == digest):
                if other != path.resolve() and path.parent == self.ctx.assets.render_dir:
                    self.ctx.assets.delete_relative(self.ctx.assets.relative(path))
                return existing
        asset = Asset(
            id="",
            kind=kind,
            relative_path=self.ctx.assets.relative(path),
            sha256=digest,
            bytes=path.stat().st_size,
            width=width,
            height=height,
            duration_ms=duration_ms,
            source_id=source_id,
            source_start_ms=source_start_ms,
            created_at=utc_now(),
        )
        return self.ctx.assets_repo.create(asset)

    # ---------------------------------------------------------------- 删除保护
    def deletion_impact(self, asset_id: str) -> list[str]:
        """删除源视频前的影响面：引用它的道具卡片、编辑进度、片段。

        返回人类可读的原因列表；空列表表示可以安全删除。
        """
        reasons: list[str] = []
        asset = self.ctx.assets_repo.get(asset_id)
        if asset is None:
            return ["资产不存在"]
        if self.ctx.assets_repo.is_referenced(asset_id):
            reasons.append("仍被道具卡片或片段引用")
        source_id = asset.source_id
        if source_id:
            affected = [
                lineup.name
                for lineup in self.ctx.lineups.list_all()
                if lineup.source_id == source_id
            ]
            if affected:
                reasons.append("同一来源下还有 " + str(len(affected)) + " 张卡片")
        row = self.ctx.db.query_one(
            "SELECT COUNT(*) AS n FROM workbench_drafts WHERE payload_json LIKE ?",
            (f"%{asset_id}%",),
        )
        if row and int(row["n"] or 0) > 0:
            reasons.append("存在未完成的工作区编辑进度")
        return reasons

    def delete_asset(self, asset_id: str, *, force: bool = False) -> bool:
        """删除源素材；默认拒绝删除仍被引用的文件（避免道具变砖）。"""
        impact = self.deletion_impact(asset_id)
        if impact and not force:
            raise InvalidInputError("不能删除：" + "；".join(impact))
        asset = self.ctx.assets_repo.get(asset_id)
        if asset is None:
            raise NotFoundError("资产不存在", detail=asset_id)
        self.ctx.assets.delete_relative(asset.relative_path)
        self.ctx.assets_repo.delete(asset_id)
        return True

    # ---------------------------------------------------------------- 工具
    @staticmethod
    def phase_from_key(key: str) -> PhaseLabel:
        return PhaseLabel.parse(key, PhaseLabel.KEEP)
