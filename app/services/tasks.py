"""任务处理器注册：把服务层接到后台任务队列上。

幂等性（文档 11）：任务输入包含「资产 SHA + 参数 + 算法版本」，
重复提交不会重复创建正式卡片——渲染产物按 SHA 去重，
业务记录的创建始终由用户在审核后显式完成。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
from ..analysis.candidates import CandidateService
from ..context import AppContext
from ..domain.enums import JobKind, RightsStatus
from ..domain.errors import InvalidInputError
from ..domain.models import Segment
from ..jobs.queue import JobContext
from .clip_service import ClipService
from .import_service import AcquireRequest, MediaImportService
from .lineup_service import LineupService


def _segments(payload: list[dict[str, Any]] | None) -> list[Segment]:
    return [Segment.from_dict(item) for item in (payload or [])]


def register_handlers(ctx: AppContext) -> None:
    imports = MediaImportService(ctx)
    clips = ClipService(ctx)
    lineups = LineupService(ctx)
    candidates = CandidateService(ctx)

    def resolve(job: JobContext) -> dict[str, Any]:
        url = str(job.data.get("url") or "")
        job.progress(0.2, "解析链接")
        preview = imports.resolve(url)
        if not preview.title:
            raise InvalidInputError("解析结果缺少标题，可能是链接不受支持或页面结构变化")
        job.progress(1.0, "解析完成")
        return {
            "url": preview.url,
            "canonical_url": preview.canonical_url,
            "title": preview.title,
            "creator": preview.creator,
            "duration_ms": preview.duration_ms,
            "thumbnail": preview.thumbnail,
            "thumbnail_path": preview.thumbnail_path,
            "parts": [
                {"index": p.index, "title": p.title, "duration_ms": p.duration_ms}
                for p in preview.parts
            ],
            "formats": [fmt.to_dict() for fmt in preview.formats],
            "external_id": preview.external_id,
            "note": preview.note,
        }

    def import_local(job: JobContext) -> dict[str, Any]:
        path = Path(str(job.data.get("path") or ""))
        if not path.exists():
            raise InvalidInputError("要导入的文件不存在", detail=str(path))
        job.progress(0.05, "开始导入")
        asset, source = imports.import_local(
            path,
            title=str(job.data.get("title") or ""),
            progress=lambda p, m="": job.progress(0.05 + p * 0.8, m),
            move=bool(job.data.get("move")),
        )
        job.check_cancel()
        job.progress(0.9, "读取媒体信息")
        info = clips.probe_asset(asset.id)
        job.progress(1.0, "导入完成")
        return {
            "asset_id": asset.id,
            "source_id": source.id,
            "title": source.title,
            "duration_ms": info.duration_ms,
            "width": info.width,
            "height": info.height,
            "fps": info.fps,
            "vfr": info.vfr,
            "has_audio": info.has_audio,
        }

    def acquire(job: JobContext) -> dict[str, Any]:
        request = AcquireRequest(
            url=str(job.data.get("url") or ""),
            rights_status=RightsStatus.parse(job.data.get("rights_status"), RightsStatus.PENDING),
            part_index=job.data.get("part_index"),
            start_ms=job.data.get("start_ms"),
            end_ms=job.data.get("end_ms"),
            format_selector=str(job.data.get("format_selector") or ""),
        )
        result = imports.acquire(
            request,
            progress=lambda p, m="": job.progress(p, m),
            cancel_check=job.check_cancel,
        )
        return {
            "asset_id": result.asset.id,
            "source_id": result.source.id,
            "title": result.source.title,
            "duration_ms": result.duration_ms,
            "width": result.width,
            "height": result.height,
            "has_audio": result.has_audio,
            "bytes": result.bytes,
            "verified": result.verified,
            "path": result.path,
        }

    def save_lineup(job: JobContext) -> dict[str, Any]:
        """保存即渲染：一次任务完成 渲染 → 校验 → 挂媒体 → 发布。

        失败时草稿保留，并把卡片标成「处理失败 + 原因」，绝不写坏的正式记录。
        没有视频片段（图文道具）时不强制渲染，直接发布。
        """
        from .save_pipeline import SavePipeline

        pipeline = SavePipeline(ctx)
        lineup_id = str(job.data.get("lineup_id") or "")
        asset_id = str(job.data.get("asset_id") or "")
        segments = _segments(job.data.get("segments"))
        if not lineup_id:
            raise InvalidInputError("保存任务缺少卡片 id")

        def on_progress(value: float, message: str) -> None:
            job.check_cancel()
            job.progress(value, message)

        try:
            if not segments:
                outcome = pipeline.publish_without_video(lineup_id)
            else:
                if not asset_id:
                    raise InvalidInputError("保存任务缺少素材 id")
                outcome = pipeline.render_and_publish(
                    lineup_id=lineup_id,
                    asset_id=asset_id,
                    segments=segments,
                    name=str(job.data.get("name") or "clip"),
                    progress=on_progress,
                    cancel=job.cancel_token,  # type: ignore[arg-type]
                )
        except Exception as exc:  # noqa: BLE001 - 标记失败后再交给队列分类
            ctx.lineups.set_pipeline_status(lineup_id, "failed", str(exc)[:500])
            raise
        return {
            "lineup_id": outcome.lineup_id,
            "clip_asset_id": outcome.clip_asset_id,
            "duration_ms": outcome.duration_ms,
            "width": outcome.width,
            "height": outcome.height,
            "bytes": outcome.bytes,
            "published": outcome.published,
            "superseded": outcome.superseded,
            "warnings": outcome.warnings,
        }

    def probe(job: JobContext) -> dict[str, Any]:
        asset_id = str(job.data.get("asset_id") or "")
        job.progress(0.2, "读取媒体信息")
        info = clips.probe_asset(asset_id)
        job.progress(1.0, "完成")
        return {
            "asset_id": asset_id,
            "duration_ms": info.duration_ms,
            "width": info.width,
            "height": info.height,
            "fps": info.fps,
            "vfr": info.vfr,
            "has_audio": info.has_audio,
            "video_codec": info.video_codec,
        }

    def render_clip(job: JobContext) -> dict[str, Any]:
        asset_id = str(job.data.get("asset_id") or "")
        segments = _segments(job.data.get("segments"))
        if not segments:
            raise InvalidInputError("没有片段可渲染")
        # CancelToken 与 media.ffmpeg.Cancellation 接口一致（cancel/cancelled/raise_if_cancelled），
        # 直接复用同一个令牌，保证界面取消能立刻杀掉 ffmpeg 子进程。
        token = job.cancel_token

        def on_progress(value: float) -> None:
            job.progress(min(0.99, value), "渲染中")
            job.check_cancel()

        asset = clips.render_clip(
            asset_id,
            segments,
            name=str(job.data.get("name") or "clip"),
            options=None,
            cancel=token,  # type: ignore[arg-type]
            progress=on_progress,
        )
        job.progress(1.0, "渲染完成")
        info = clips.probe_asset(asset.id)
        return {
            "asset_id": asset.id,
            "duration_ms": info.duration_ms,
            "width": info.width,
            "height": info.height,
            "path": asset.relative_path,
        }

    def regenerate_clip(job: JobContext) -> dict[str, Any]:
        lineup_id = str(job.data.get("lineup_id") or "")
        _, duration = lineups.regenerate_clip(
            lineup_id, cancel=job.cancel_token,
            progress=lambda p: job.progress(p, "重新生成教学短片"),
        )
        return {"lineup_id": lineup_id, "duration_ms": duration}

    def extract_frame(job: JobContext) -> dict[str, Any]:
        asset_id = str(job.data.get("asset_id") or "")
        timestamp_ms = int(job.data.get("time_ms") or 0)
        job.progress(0.3, "截取关键帧")
        asset = clips.extract_frame(
            asset_id,
            timestamp_ms,
            name=str(job.data.get("name") or "frame"),
        )
        job.progress(1.0, "完成")
        return {
            "asset_id": asset.id,
            "path": asset.relative_path,
            "width": asset.width,
            "height": asset.height,
            "source_time_ms": timestamp_ms,
        }

    def analyze(job: JobContext) -> dict[str, Any]:
        asset_id = str(job.data.get("asset_id") or "")
        text = str(job.data.get("text") or "")
        info = clips.probe_asset(asset_id)
        job.progress(0.4, "生成文本候选")
        found = candidates.from_keywords(text, duration_ms=info.duration_ms)
        job.progress(1.0, f"生成 {len(found)} 个候选（待人工审核）")
        return {
            "asset_id": asset_id,
            "algorithm_version": candidates.algorithm_version,
            "candidates": [c.to_dict() for c in found],
        }

    def proxy(job: JobContext) -> dict[str, Any]:
        asset_id = str(job.data.get("asset_id") or "")
        job.progress(0.2, "生成预览代理")
        asset = clips.render_proxy(
            asset_id, progress=lambda p: job.progress(0.2 + p * 0.75, "生成代理")
        )
        job.progress(1.0, "完成")
        return {"asset_id": asset.id, "path": asset.relative_path}

    def backup(job: JobContext) -> dict[str, Any]:
        target = ctx.db.backup("manual")
        return {"backup": str(target) if target else ""}

    ctx.queue.register(JobKind.RESOLVE, resolve)
    ctx.queue.register(JobKind.IMPORT_LOCAL, import_local)
    ctx.queue.register(JobKind.ACQUIRE, acquire)
    ctx.queue.register(JobKind.SAVE_LINEUP, save_lineup)
    ctx.queue.register(JobKind.PROBE, probe)
    ctx.queue.register(JobKind.RENDER_CLIP, render_clip)
    ctx.queue.register(JobKind.REGENERATE_CLIP, regenerate_clip)
    ctx.queue.register(JobKind.EXTRACT_FRAME, extract_frame)
    ctx.queue.register(JobKind.ANALYZE, analyze)
    ctx.queue.register(JobKind.PROXY, proxy)
    ctx.queue.register(JobKind.BACKUP, backup)
    def map_prepare(job: JobContext) -> dict[str, Any]:
        from .map_prepare import prepare_maps

        names = job.data.get("names")
        from .map_resource_service import MapResourceService

        report = prepare_maps(
            MapResourceService(ctx),
            names=list(names) if names else None,
            progress=lambda value, message: job.progress(value, message),
            cancel=job.check_cancel,
            allow_network=job.data.get("allow_network"),
        )
        return report.to_dict()

    ctx.queue.register(JobKind.MAP_PREPARE, map_prepare)
