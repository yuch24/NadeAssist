"""道具卡片服务：草稿保存、发布、媒体装配、影响面查询。

发布门槛（文档 7.3 / 8.1）：
* 至少有站位/瞄准/出手/落点中的一张图或一段短片；
* 必须记录来源与原始时间位置（能跳回原教程）；
* 未练习验证的卡片保持 ``verification_status=unverified``，界面上明确标记。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from ..context import AppContext
from ..domain.enums import GrenadeType, MediaRole, ReviewStatus, Side, ThrowMethod, VerificationStatus
from ..domain.errors import AppError, InvalidInputError, NotFoundError
from ..domain.models import Lineup, LineupDraft, LineupMedia, Segment, VideoInfo
from ..version import EDL_FORMAT_VERSION


@dataclass(slots=True)
class WorkbenchInput:
    """工作台「保存为卡片」需要的字段集合。"""

    map_id: int
    name: str
    grenade_type: GrenadeType
    side: Side
    throw_method: ThrowMethod = ThrowMethod.UNKNOWN
    instructions: str = ""
    start_area_id: int | None = None
    target_area_id: int | None = None
    source_asset_id: str | None = None
    source_time_ms: int | None = None
    segments: list[Segment] | None = None
    media: list[LineupMedia] | None = None
    tags: list[str] | None = None
    map_revision: str | None = None
    lineup_id: str | None = None
    aliases: str = ""
    pipeline_status: str = "draft"


class LineupService:
    def __init__(self, ctx: AppContext) -> None:
        self.ctx = ctx

    # ---------------------------------------------------------------- 写入
    def save(self, data: WorkbenchInput) -> str:
        source_id = None
        if data.source_asset_id:
            asset = self.ctx.assets_repo.get(data.source_asset_id)
            if asset is None:
                raise NotFoundError("源资产不存在", detail=data.source_asset_id)
            source_id = asset.source_id
        if data.segments:
            from ..media.render import normalize_segments
            if not data.source_asset_id:
                raise InvalidInputError("片段缺少原素材引用")
            from .clip_service import ClipService
            info = ClipService(self.ctx).probe_asset(data.source_asset_id)
            data.segments = normalize_segments(data.segments, info.duration_ms)
        draft = LineupDraft(
            id=data.lineup_id,
            map_id=data.map_id,
            name=data.name,
            grenade_type=data.grenade_type,
            side=data.side,
            start_area_id=data.start_area_id,
            target_area_id=data.target_area_id,
            throw_method=data.throw_method,
            instructions=data.instructions,
            source_id=source_id,
            source_start_ms=data.source_time_ms,
            map_revision=data.map_revision,
            tags=list(data.tags or []),
            segments=list(data.segments or []),
            media=list(data.media or []),
            aliases=data.aliases.strip(),
            pipeline_status=data.pipeline_status or "draft",
        )
        if data.lineup_id:
            self.ctx.lineups.update(data.lineup_id, draft, replace_content=True)
            lineup_id = data.lineup_id
        else:
            lineup_id = self.ctx.lineups.create(draft)
        if data.source_asset_id and data.segments:
            self.ctx.lineups.bind_segment_source(lineup_id, data.source_asset_id)
        return lineup_id

    def rename(self, lineup_id: str, name: str) -> None:
        card = self.get(lineup_id)
        name = name.strip()
        LineupDraft(map_id=card.map_id, name=name).validate()
        self.ctx.lineups.edit_details(lineup_id, name=name)

    def edit_instructions(self, lineup_id: str, instructions: str) -> None:
        self.ctx.lineups.edit_details(lineup_id, instructions=instructions.strip())

    def replace_image(self, lineup_id: str, role: MediaRole, path: Path) -> None:
        from .import_service import MediaImportService

        self.get(lineup_id)
        asset, _ = MediaImportService(self.ctx).import_local(path)
        if asset.kind.value != "image":
            raise InvalidInputError("请选择有效的教学图片")
        self.ctx.lineups.edit_details(lineup_id, image=LineupMedia(asset_id=asset.id, role=role))

    def teaching_clip(self, lineup_id: str) -> tuple[Path, int] | None:
        """教学播放**只**使用生成好的短片，绝不回退到完整原视频。

        返回 (短片路径, 实际时长 ms)；缺失或无法解码时返回 None，由界面提示重新生成。
        """
        lineup = self.get(lineup_id)
        for media in lineup.media_of(MediaRole.THROW):
            asset = self.ctx.assets_repo.get(media.asset_id)
            if asset is None or asset.kind.value != "video":
                continue
            path = self.ctx.assets.absolute(asset.relative_path)
            if not path.exists():
                continue
            try:
                from .clip_service import ClipService

                info = ClipService(self.ctx).probe_asset(asset.id)
            except AppError:
                continue
            if info.duration_ms > 0:
                return path, info.duration_ms
        return None

    def regenerate_clip(self, lineup_id: str, *, progress=None, cancel=None) -> tuple[Path, int]:
        """按已保存的区间重新渲染教学短片，并替换卡片上的旧短片记录。"""
        from .clip_service import ClipService

        lineup = self.get(lineup_id)
        segments = list(lineup.segments)
        if not segments:
            raise InvalidInputError("这张卡片没有保存剪辑区间，无法生成短片")
        rows = self.ctx.lineups.segment_sources(lineup_id)
        asset_id = next(
            (row.get("source_asset_id") for row in rows if row.get("source_asset_id")),
            None,
        )
        if asset_id and self.ctx.assets_repo.is_released(asset_id):
            raise InvalidInputError("已清理原素材，请先在工作台重新导入同一视频。")
        if not asset_id:
            raise InvalidInputError("找不到原始视频引用，请先重新关联原素材")
        clips = ClipService(self.ctx)
        asset = clips.render_clip(
            asset_id, segments, name=lineup.name, progress=progress, cancel=cancel
        )
        info = clips.probe_asset(asset.id)
        if info.duration_ms <= 0:
            raise InvalidInputError("短片生成后无法解码，请检查原素材")
        from ..domain.models import LineupMedia

        if cancel is not None:
            cancel.raise_if_cancelled()
        attached = self.ctx.lineups.replace_teaching_clip(
            lineup_id,
            LineupMedia(
                asset_id=asset.id,
                role=MediaRole.THROW,
                display_order=0,
                source_time_ms=segments[0].start_ms,
            ),
            source_asset_id=asset_id, segments=segments,
        )
        if not attached:
            raise InvalidInputError("渲染期间片段或原素材已改变，请重新生成")
        path = self.ctx.assets.absolute(asset.relative_path)
        return path, info.duration_ms

    def set_favorite(self, lineup_id: str, favorite: bool) -> None:
        self.ctx.lineups.set_favorite(lineup_id, favorite)

    def create_image_only(self, data: WorkbenchInput, source_id: str) -> str:
        """图文道具：没有视频资产，直接挂来源 + 图片媒体落库。"""
        draft = LineupDraft(
            map_id=data.map_id,
            name=data.name,
            grenade_type=data.grenade_type,
            side=data.side,
            start_area_id=data.start_area_id,
            target_area_id=data.target_area_id,
            throw_method=data.throw_method,
            instructions=data.instructions,
            source_id=source_id,
            source_start_ms=None,
            tags=list(data.tags or []),
            segments=[],
            media=list(data.media or []),
            aliases=data.aliases.strip(),
        )
        return self.ctx.lineups.create(draft)

    def duplicate(self, lineup_id: str, *, name_suffix: str = "（副本）") -> str:
        """复制道具：只复制数据库引用与标记，不复制素材文件（同一哈希只存一份）。"""
        source = self.get(lineup_id)
        draft = LineupDraft(
            map_id=source.map_id,
            name=(source.name + name_suffix)[:80],
            grenade_type=source.grenade_type,
            side=source.side,
            start_area_id=source.start_area_id,
            target_area_id=source.target_area_id,
            throw_method=source.throw_method,
            instructions=source.instructions,
            source_id=source.source_id,
            source_start_ms=source.source_start_ms,
            map_revision=source.map_revision,
            tags=list(source.tags),
            segments=list(source.segments),
            media=[m for items in source.media.values() for m in items],
            aliases=source.aliases,
            pipeline_status=source.pipeline_status,
        )
        new_id = self.ctx.lineups.create(draft)
        # 保留审核/验证状态与地图标记
        self.ctx.db.execute(
            "UPDATE lineups SET review_status=?, verification_status=? WHERE id=?",
            (source.review_status.value, source.verification_status.value, new_id),
        )
        from ..storage.workspace import WorkspaceRepository

        for mark in WorkspaceRepository(self.ctx.db).marks(source.map_id):
            if mark["lineup_id"] != lineup_id:
                continue
            self.ctx.db.execute(
                """
                INSERT OR REPLACE INTO map_marks(lineup_id, role, x, y, section, source,
                                                 resource_version, updated_at)
                VALUES(?,?,?,?,?,?,?,datetime('now'))
                """,
                (new_id, mark["role"], mark["x"], mark["y"], mark.get("section", "default"),
                 mark.get("source", "manual"), mark.get("resource_version", "")),
            )
        return new_id

    def relink_source(self, lineup_id: str, asset_id: str) -> None:
        """原素材丢失后重新关联（只改引用，不动已有截图与短片）。"""
        lineup = self.get(lineup_id)
        asset = self.ctx.assets_repo.get(asset_id)
        if asset is None:
            raise NotFoundError("要关联的素材不存在", detail=asset_id)
        self.ctx.db.execute(
            "UPDATE lineups SET source_id=?, updated_at=datetime('now') WHERE id=?",
            (asset.source_id, lineup_id),
        )
        if lineup.segments:
            self.ctx.lineups.bind_segment_source(lineup_id, asset_id)

    def edit_target(self, lineup_id: str) -> tuple[str, list[Segment]] | None:
        """重新编辑视频需要的（源资产 id, 区间）；没有源素材时返回 None。"""
        lineup = self.get(lineup_id)
        if not lineup.segments:
            return None
        rows = self.ctx.lineups.segment_sources(lineup_id)
        for row in rows:
            asset_id = row.get("source_asset_id")
            if not asset_id:
                continue
            asset = self.ctx.assets_repo.get(asset_id)
            if asset is not None and self.ctx.assets.exists(asset.relative_path):
                return asset_id, list(lineup.segments)
        return None

    def publish(self, lineup_id: str) -> None:
        lineup = self.ctx.lineups.get(lineup_id)
        if lineup is None:
            raise NotFoundError("道具卡片不存在", detail=lineup_id)
        total_media = sum(len(v) for v in lineup.media.values())
        has_text = bool(lineup.instructions.strip())
        if total_media == 0 and not has_text:
            try:
                self.playback_source(lineup_id)
            except NotFoundError as exc:
                raise InvalidInputError(
                    "卡片没有可用图片、视频区间或操作说明，无法保存到道具库"
                ) from exc
        if not lineup.source_id and not lineup.source_url:
            raise InvalidInputError("卡片缺少来源信息，无法追溯到原始教程")
        self.ctx.lineups.set_review_status(lineup_id, ReviewStatus.PUBLISHED)
        self.ctx.lineups.set_pipeline_status(lineup_id, "ready")
        # 记录当前地图资源版本，便于日后判断「底图更新后是否需要复核」
        try:
            manager = self.ctx.map_resources
            record = self.ctx.map_res_repo.resource(lineup.map_id)
            if record and record.resource_version:
                self.ctx.lineups.set_map_resource_version(
                    lineup_id, record.resource_version
                )
        except Exception:  # noqa: BLE001 - 版本记录失败不影响入库
            pass

    def archive(self, lineup_id: str) -> None:
        self.ctx.lineups.set_review_status(lineup_id, ReviewStatus.ARCHIVED)

    def delete(self, lineup_id: str, *, delete_media: bool = False) -> None:
        lineup = self.ctx.lineups.get(lineup_id)
        if lineup is None:
            raise NotFoundError("道具卡片不存在", detail=lineup_id)
        asset_ids = [m.asset_id for items in lineup.media.values() for m in items]
        self.ctx.lineups.delete(lineup_id)
        if delete_media:
            for asset_id in asset_ids:
                if not self.ctx.assets_repo.is_referenced(asset_id):
                    asset = self.ctx.assets_repo.get(asset_id)
                    if asset:
                        self.ctx.assets.delete_relative(asset.relative_path)
                        self.ctx.assets_repo.delete(asset_id)

    # ---------------------------------------------------------------- 读取
    def get(self, lineup_id: str) -> Lineup:
        lineup = self.ctx.lineups.get(lineup_id)
        if lineup is None:
            raise NotFoundError("道具卡片不存在", detail=lineup_id)
        return lineup

    def media_paths(self, lineup: Lineup) -> dict[str, list[Path]]:
        result: dict[str, list[Path]] = {}
        for role, items in lineup.media.items():
            paths: list[Path] = []
            for item in items:
                asset = self.ctx.assets_repo.get(item.asset_id)
                if asset is None:
                    continue
                path = self.ctx.assets.absolute(asset.relative_path)
                if path.exists():
                    paths.append(path)
            if paths:
                result[role] = paths
        return result

    def card_json(self, lineup_id: str) -> dict:
        """导出卡片 JSON（结构对齐文档 8.2 样例）。"""
        lineup = self.get(lineup_id)
        import json

        data = lineup.to_dict()
        data["grenade_label"] = lineup.grenade_type.label
        data["media_files"] = {
            role: [str(p) for p in paths] for role, paths in self.media_paths(lineup).items()
        }
        data["edl"] = {
            "format": EDL_FORMAT_VERSION,
            "segments": [s.to_dict() for s in lineup.segments],
        }
        return json.loads(json.dumps(data, ensure_ascii=False, default=str))

    # ---------------------------------------------------------------- 影响面
    def impact_of_source(self, source_id: str) -> list[str]:
        """删除源素材前展示影响范围（文档 8.1）。"""
        affected: list[str] = []
        assets = [
            a for a in self.ctx.assets_repo.list_all() if a.source_id == source_id
        ]
        asset_ids = {a.id for a in assets}
        for lineup in self.ctx.lineups.list_all():
            media_ids = {m.asset_id for items in lineup.media.values() for m in items}
            segment_ids = {s["source_asset_id"] for s in self.ctx.lineups.segment_sources(lineup.id)}
            if lineup.source_id == source_id or (media_ids | segment_ids) & asset_ids:
                affected.append(lineup.id)
        return affected

    def missing_media(self, lineup: Lineup) -> list[str]:
        """返回缺失的媒体角色，用于在卡片上显式标注「缺失」而不是留白。"""
        present = {role for role, items in lineup.media.items() if items}
        return [role.label for role in MediaRole if role.value not in present]

    def verification_summary(self) -> dict[str, int]:
        counts = {status.value: 0 for status in VerificationStatus}
        for lineup in self.ctx.lineups.list_all():
            counts[lineup.verification_status.value] = (
                counts.get(lineup.verification_status.value, 0) + 1
            )
        return counts

    def playback_source(self, lineup_id: str) -> tuple[Path, list[tuple[int, int]]]:
        lineup = self.get(lineup_id)
        from .clip_service import ClipService
        clips = ClipService(self.ctx)
        segments = self.ctx.lineups.segment_sources(lineup_id)
        if (segments and len({s["source_asset_id"] for s in segments}) == 1
                and segments[0]["source_asset_id"] and not self.ctx.assets_repo.is_released(segments[0]["source_asset_id"])):
            return clips.asset_path(segments[0]["source_asset_id"]), [(s["start_ms"], s["end_ms"]) for s in segments]
        for items in lineup.media.values():
            for media in items:
                asset = self.ctx.assets_repo.get(media.asset_id)
                if asset and asset.kind.value == "video":
                    return clips.asset_path(asset.id), []
        raise NotFoundError("卡片未关联视频；可在素材工作台保存区间或渲染短片")

    def playback_data(self, lineup_id: str) -> tuple[Path, list[tuple[int, int]], VideoInfo]:
        path, ranges = self.playback_source(lineup_id)
        return path, ranges, self.ctx.probe.probe(path)

    def mark_draft(self, lineup_id: str) -> None:
        self.get(lineup_id)
        self.ctx.lineups.set_review_status(lineup_id, ReviewStatus.DRAFT)
        self.ctx.lineups.set_pipeline_status(lineup_id, "draft")
