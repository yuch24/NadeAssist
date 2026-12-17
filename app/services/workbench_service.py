"""工作区自动保存独立于正式卡片，不产生重复道具记录。"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from ..context import AppContext
from ..domain.enums import AssetKind, Platform, RightsStatus
from ..domain.errors import AppError, InvalidInputError
from ..domain.models import Asset, Source
from ..safety.url_validation import validate_url
from ..storage.workspace import WorkspaceRepository
from .import_service import SourcePreview


class WorkbenchDraftService:
    def __init__(self, ctx: AppContext) -> None:
        self.ctx = ctx
        self.repo = WorkspaceRepository(ctx.db)

    def save(self, asset_id: str, payload: dict) -> None:
        if not self.ctx.assets_repo.get(asset_id):
            raise InvalidInputError("编辑进度引用的素材不存在")
        self.repo.save_draft(asset_id, payload)

    def load(self, asset_id: str) -> dict | None:
        return self.repo.draft(asset_id)

    def latest_asset(self) -> str | None:
        return self.repo.latest_asset()


def source_page(url: str | None, part: str | int | None = None) -> str:
    """只重建公开页面地址，避免把临时媒体链接或鉴权参数带进历史列表。"""
    try:
        parsed = validate_url(url or "")
        if parsed.is_short_link:
            token = urlsplit(parsed.url).path.strip("/")
            return f"https://b23.tv/{token}" if token.isalnum() else ""
        page = str(part or parsed.part_id or "")
        suffix = f"?p={page}" if page.isdecimal() else ""
        return f"https://www.bilibili.com/video/{parsed.external_id}{suffix}"
    except (AppError, ValueError):
        return ""


@dataclass
class Material:
    title: str
    category: str
    url: str = ""
    asset: Asset | None = None
    path: Path | None = None
    source: Source | None = None
    preview: SourcePreview | None = None
    draft: bool = False


def originals(ctx: AppContext) -> list[Asset]:
    # 剪辑服务生成的短片和代理没有来源记录，并带有起始时间。
    return [a for a in ctx.assets_repo.list_all() if a.kind == AssetKind.VIDEO
            and Path(a.relative_path).parts[:1] == ("video",)
            and (a.source_id or a.source_start_ms is None)]


def material_catalog(ctx: AppContext, previews: dict[str, SourcePreview]) -> list[Material]:
    sources = {source.id: source for source in ctx.sources.list_all()}
    drafts = WorkspaceRepository(ctx.db).draft_ids()
    videos = []
    links = {}
    downloaded = set()
    for asset in originals(ctx):
        source = sources.get(asset.source_id)
        remote = source is not None and source.platform == Platform.BILIBILI
        url = source_page(source.canonical_url, source.part_id) if remote else ""
        title = (source.title if source else "") or Path(asset.relative_path).stem
        path = ctx.assets.absolute(asset.relative_path) if ctx.assets.exists(asset.relative_path) else None
        if url and path:
            downloaded.add(url)
        videos.append(Material(title, "已下载" if remote else "本地导入", url, asset, path,
                               source, draft=asset.id in drafts))
    for source in sources.values():
        if source.rights_status != RightsStatus.BOOKMARK_ONLY:
            continue
        url = source_page(source.canonical_url, source.part_id)
        if url and url not in downloaded and url not in links:
            links[url] = Material(source.title, "已存链接", url, source=source, preview=previews.get(url))
    for url, preview in reversed(previews.items()):
        if url not in downloaded and url not in links:
            links[url] = Material(preview.title, "本次解析", url, preview=preview)
    return videos + list(links.values())


def material_impact(ctx: AppContext, entry: Material) -> list[str]:
    asset_id = entry.asset.id if entry.asset else ""
    source_id = (entry.asset.source_id if entry.asset else entry.source.id if entry.source else "") or ""
    if asset_id:
        for job_id in ctx.queue.active_ids():
            job = ctx.jobs_repo.get(job_id)
            if job and (asset_id in job.input_json or entry.asset.relative_path in job.input_json):
                raise InvalidInputError("后台任务正在使用这个素材，请等待任务完成。")
    return WorkspaceRepository(ctx.db).material_references(asset_id, source_id)


def remove_material(ctx: AppContext, entry: Material, previews: dict[str, SourcePreview]) -> None:
    if material_impact(ctx, entry):
        raise InvalidInputError("该素材仍被道具卡片引用。")
    asset = entry.asset
    if asset or entry.source:
        WorkspaceRepository(ctx.db).remove_material(
            ctx.assets, asset.id if asset else "",
            (asset.source_id or "") if asset else entry.source.id,
            asset.relative_path if asset else "", entry.draft,
        )
    if entry.url:
        previews.pop(entry.url, None)
