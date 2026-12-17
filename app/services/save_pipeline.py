"""「保存道具」流水线：校验 → 草稿 → 渲染 → 校验产物 → 入库 → 发布。

为什么单独抽出来：
* 界面、后台任务、测试需要完全一致的行为；
* 保存是多步操作，任何一步失败都必须保留草稿、不把卡片标成已完成；
* 渲染是耗时任务，必须能在后台跑，并且用快照判断「渲染期间用户是否已经改了片段」，
  避免把过期结果挂到新内容上（对应需求 §7「独立 ID 与临时目录」）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Sequence

from ..context import AppContext
from ..domain.enums import MediaRole, ReviewStatus
from ..domain.errors import AppError, InvalidInputError, MediaFormatError
from ..domain.models import LineupMedia, Segment
from .clip_service import ClipService
from .lineup_service import LineupService, WorkbenchInput

MIN_CLIP_BYTES = 2048
MIN_CLIP_MS = 250


@dataclass(slots=True)
class SaveOutcome:
    lineup_id: str
    clip_asset_id: str = ""
    duration_ms: int = 0
    width: int = 0
    height: int = 0
    bytes: int = 0
    published: bool = False
    superseded: bool = False
    draft_kept: bool = True
    warnings: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.published and not self.superseded


def segments_signature(segments: Sequence[Segment]) -> tuple[tuple[int, int, str], ...]:
    return tuple((s.start_ms, s.end_ms, s.phase.value) for s in segments)


class SavePipeline:
    def __init__(self, ctx: AppContext) -> None:
        self.ctx = ctx
        self.clips = ClipService(ctx)
        self.lineups = LineupService(ctx)

    # ---------------------------------------------------------------- 校验
    def validate(self, data: WorkbenchInput, *, publish: bool = True) -> list[str]:
        problems: list[str] = []
        if not data.name.strip():
            problems.append("请填写道具名称")
        if not data.map_id:
            problems.append("请选择地图")
        segments = list(data.segments or [])
        if publish and segments and not data.source_asset_id:
            problems.append("片段缺少原素材引用")
        duration = 0
        if data.source_asset_id:
            asset = self.ctx.assets_repo.get(data.source_asset_id)
            if asset is None:
                problems.append("源视频已不在资产库中")
            elif asset.duration_ms:
                duration = asset.duration_ms
        for index, segment in enumerate(segments, start=1):
            if segment.end_ms <= segment.start_ms:
                problems.append(f"第 {index} 段的结束时间必须大于起点")
            elif segment.start_ms < 0:
                problems.append(f"第 {index} 段起点为负数")
            elif duration and segment.start_ms >= duration:
                problems.append(f"第 {index} 段起点超出视频时长")
        if publish and not (data.media or segments or data.instructions.strip()):
            problems.append("至少需要一张教学图片、一段视频区间或操作说明")
        return problems

    # ---------------------------------------------------------------- 草稿
    def save_draft(self, data: WorkbenchInput) -> str:
        return self.lineups.save(data)

    # ---------------------------------------------------------------- 渲染并入库
    def publish_without_video(self, lineup_id: str) -> SaveOutcome:
        """图文道具：没有视频片段时不强制渲染，直接校验并发布。"""
        lineup = self.ctx.lineups.get(lineup_id)
        if lineup is None:
            raise InvalidInputError("道具卡片不存在", detail=lineup_id)
        self.ctx.lineups.set_pipeline_status(lineup_id, "processing")
        try:
            self.lineups.publish(lineup_id)
        except AppError as exc:
            self.ctx.lineups.set_pipeline_status(lineup_id, "failed", str(exc))
            raise
        return SaveOutcome(lineup_id=lineup_id, published=True, draft_kept=False)

    def render_and_publish(
        self,
        *,
        lineup_id: str,
        asset_id: str,
        segments: Sequence[Segment],
        name: str,
        progress: Callable[[float, str], None] | None = None,
        cancel=None,
    ) -> SaveOutcome:
        segments = list(segments)
        if not segments:
            raise InvalidInputError("没有可渲染的片段")
        self.ctx.lineups.set_pipeline_status(lineup_id, "processing")
        source = self.clips.asset_path(asset_id)
        if not self.clips.ctx.assets.exists(self.clips.ctx.assets_repo.get(asset_id).relative_path):
            raise MediaFormatError("源视频文件已丢失，无法渲染", detail=str(source))

        def on_progress(value: float) -> None:
            if progress:
                progress(min(0.95, value), "渲染短片")

        clip = self.clips.render_clip(
            asset_id,
            segments,
            name=name or "clip",
            cancel=cancel,
            progress=on_progress,
        )
        clip_path: Path = self.clips.asset_path(clip.id)
        # 关键：渲染「成功」不足以说明产物可用，必须重新 probe。
        info = self.clips.probe_asset(clip.id)
        size = clip_path.stat().st_size if clip_path.exists() else 0
        if size < MIN_CLIP_BYTES or info.duration_ms < MIN_CLIP_MS:
            raise MediaFormatError(
                "短片渲染结果无效（文件过小或时长异常），编辑进度已保留",
                detail=f"{size} bytes / {info.duration_ms} ms",
            )

        lineup = self.ctx.lineups.get(lineup_id)
        if lineup is None:
            raise InvalidInputError("道具卡片不存在，可能是保存过程中被删除", detail=lineup_id)
        if segments_signature(lineup.segments) != segments_signature(segments):
            # 渲染期间用户改了片段：这是旧结果，不能挂到新内容上
            return SaveOutcome(
                lineup_id=lineup_id,
                clip_asset_id=clip.id,
                duration_ms=info.duration_ms,
                superseded=True,
                published=False,
                warnings=["渲染期间片段已改变，本次产物未写入卡片"],
            )

        if cancel is not None:
            cancel.raise_if_cancelled()
        attached = self.ctx.lineups.replace_teaching_clip(
            lineup_id,
            LineupMedia(
                asset_id=clip.id,
                role=MediaRole.THROW,
                display_order=0,
                source_time_ms=segments[0].start_ms,
            ),
            source_asset_id=asset_id, segments=segments,
        )
        if not attached:
            return SaveOutcome(lineup_id=lineup_id, clip_asset_id=clip.id, superseded=True,
                               warnings=["片段或原素材已改变，本次产物未写入卡片"])
        try:
            self.lineups.publish(lineup_id)
            published = True
        except AppError as exc:
            published = False
            return SaveOutcome(
                lineup_id=lineup_id,
                clip_asset_id=clip.id,
                duration_ms=info.duration_ms,
                width=info.width,
                height=info.height,
                bytes=size,
                published=False,
                warnings=[f"编辑进度已保留：{exc}"],
            )
        if progress:
            progress(1.0, "已保存并渲染完成")
        return SaveOutcome(
            lineup_id=lineup_id,
            clip_asset_id=clip.id,
            duration_ms=info.duration_ms,
            width=info.width,
            height=info.height,
            bytes=size,
            published=published,
            draft_kept=False,
        )

    # ---------------------------------------------------------------- 辅助
    def inherit_fields(self, lineup_id: str) -> dict:
        """「保存并制作下一个」时继承的字段（不含名称/截图/片段/坐标）。"""
        lineup = self.ctx.lineups.get(lineup_id)
        if lineup is None:
            return {}
        return {
            "map_id": lineup.map_id,
            "side": lineup.side.value,
            "grenade_type": lineup.grenade_type.value,
            "throw_method": lineup.throw_method.value,
            "start_area_id": lineup.start_area_id,
            "target_area_id": lineup.target_area_id,
            "tags": list(lineup.tags),
        }

    def review_status(self, lineup_id: str) -> ReviewStatus | None:
        lineup = self.ctx.lineups.get(lineup_id)
        return lineup.review_status if lineup else None
