"""释放托管副本前核对教学短片。预览与执行分开，确认后不能扩大清理范围。"""
from __future__ import annotations

import sqlite3
from time import sleep
from dataclasses import dataclass, field
from pathlib import Path

from ..context import AppContext
from ..domain.enums import AssetKind, MediaRole
from ..domain.errors import AppError, BusyError, InvalidInputError
from ..storage.cleanup import CleanupRepository, StoredFile
from ..storage.paths import sha256_file
from .workbench_service import Material, material_catalog, material_impact


@dataclass(frozen=True)
class ReleasePlan:
    original: StoredFile
    digest: str
    cards: tuple[tuple[str, str, StoredFile, str], ...]


@dataclass
class Inventory:
    totals: dict[str, int] = field(default_factory=dict)
    originals: list[Material] = field(default_factory=list)
    disposable: dict[str, list[StoredFile]] = field(default_factory=lambda: {"cache": [], "orphan": [], "duplicate": []})
    skipped: int = 0

    def add(self, group: str, file: StoredFile) -> None:
        self.totals[group] = self.totals.get(group, 0) + file.size
        if group in self.disposable:
            self.disposable[group].append(file)


class StorageService:
    def __init__(self, ctx: AppContext) -> None:
        self.ctx = ctx
        self.repo = CleanupRepository(ctx.db, ctx.assets, ctx.data_dir)

    def _snapshot(self, entry: Material) -> ReleasePlan:
        asset = entry.asset
        if not asset or not asset.source_id or not entry.path:
            raise InvalidInputError("原素材文件或来源缺失，请先恢复原文件")
        current = self.ctx.assets_repo.get(asset.id)
        if not current or (current.relative_path, current.sha256, current.source_id) != (
                asset.relative_path, asset.sha256, asset.source_id):
            raise InvalidInputError("素材已变化，请重新检查")
        original = self.repo.inspect(asset.relative_path, asset.id)
        self.repo.check_original(original)
        cards = []
        for lid in self.repo.cards(asset.id, asset.source_id):
            card = self.ctx.lineups.get(lid)
            if not card or not card.is_ready:
                raise InvalidInputError(f"「{card.name if card else entry.title}」尚未制作完成，请先保存并生成短片")
            sources = {r["source_asset_id"] for r in self.ctx.lineups.segment_sources(lid)}
            videos = [self.ctx.assets_repo.get(m.asset_id) for m in card.media_of(MediaRole.THROW)]
            video = next((v for v in videos if v and v.kind == AssetKind.VIDEO), None)
            if (not video or video.id == asset.id or video.id in sources
                    or Path(video.relative_path).parent != Path("clip")):
                raise InvalidInputError(f"「{card.name}」没有独立教学短片，请先生成短片")
            try:
                clip = self.repo.inspect(video.relative_path, video.id)
            except AppError as exc:
                raise InvalidInputError(f"「{card.name}」教学短片缺失或不可读，请先重新生成") from exc
            cards.append((lid, card.name, clip, video.sha256))
        if not cards:
            raise InvalidInputError("未关联卡片的原素材请在素材库中单独处理")
        return ReleasePlan(original, asset.sha256, tuple(cards))

    def prepare(self, entry: Material) -> ReleasePlan:
        material_impact(self.ctx, entry)
        try:
            plan = self._snapshot(entry)
            checked = set()
            for _, name, clip, digest in plan.cards:
                if clip in checked:
                    continue
                path = self.repo.check(clip)
                try:
                    if not clip.size or sha256_file(path) != digest:
                        raise InvalidInputError("教学短片校验失败")
                    self.ctx.probe.verify_clip(path)
                except (OSError, AppError) as exc:
                    raise InvalidInputError(f"「{name}」短片未通过校验，请检查 FFmpeg 或重新生成短片") from exc
                checked.add(clip)
            if sha256_file(self.repo.check(plan.original)) != plan.digest:
                raise InvalidInputError("原素材内容已改变，已保留文件")
            return plan
        except (OSError, sqlite3.Error) as exc:
            raise InvalidInputError("无法检查素材，已保留文件") from exc

    def release(self, entry: Material, plan: ReleasePlan) -> None:
        material_impact(self.ctx, entry)
        try:
            with self.ctx.db.transaction():
                if self._snapshot(entry) != plan:
                    raise InvalidInputError("关联卡片或文件已变化，请重新检查")
                self.repo.release(plan.original)
        except (OSError, sqlite3.Error) as exc:
            raise BusyError("原素材正在使用或不可写，已保留") from exc

    def inventory(self) -> Inventory:
        result = Inventory()
        originals = {e.asset.id: e for e in material_catalog(self.ctx, {}) if e.asset and e.path}
        for asset in self.ctx.assets_repo.list_all():
            try:
                file = self.repo.inspect(asset.relative_path, asset.id)
                folder = Path(asset.relative_path).parts[0]
                if asset.id in originals and folder == "video":
                    result.add("original", file)
                    if self.repo.cards(asset.id, asset.source_id or ""):
                        result.originals.append(originals[asset.id])
                    continue
                group = self.repo.disposable_type(file)
                if not group:
                    group = "image" if asset.kind == AssetKind.IMAGE else "clip" if folder == "clip" else "other"
                result.add(group, file)
            except AppError:
                result.skipped += 1
        for file in self.repo.loose_files():
            group = self.repo.disposable_type(file)
            if group:
                result.add(group, file)
        return result

    def check_batch(self, entries: list[Material]) -> tuple[list[tuple[Material, ReleasePlan]], list[str]]:
        approved, skipped = [], []
        for entry in entries:
            try:
                approved.append((entry, self.prepare(entry)))
            except AppError as exc:
                skipped.append(f"{entry.title} · {exc.message}")
        return approved, skipped

    def duplicates(self, files: list[StoredFile]) -> list[StoredFile]:
        matches = []
        for file in files:
            try:
                if self.repo.duplicate_exists(file):
                    matches.append(file)
            except (OSError, AppError):
                continue
        return matches

    def discard(self, file: StoredFile, group: str) -> None:
        if self.ctx.queue.active_ids():
            raise BusyError("有后台任务正在运行，请等待任务完成")
        self.repo.discard(file, group)

    def release_batch(self, chosen: list[tuple[Material, ReleasePlan]]) -> tuple[list[int], list[str]]:
        done, skipped = [], []
        for entry, plan in chosen:
            for attempt in range(13):
                try:
                    self.release(entry, plan)
                    done.append(plan.original.size)
                except BusyError as exc:
                    if attempt < 12:
                        sleep(0.1)
                        continue
                    skipped.append(f"{entry.title} · {exc.message}")
                except AppError as exc:
                    skipped.append(f"{entry.title} · {exc.message}")
                break
        return done, skipped

    def discard_batch(self, chosen: list[tuple[StoredFile, str]]) -> tuple[list[int], list[str]]:
        done, skipped = [], []
        for file, group in chosen:
            try:
                self.discard(file, group)
                done.append(file.size)
            except AppError as exc:
                skipped.append(f"{file.relative} · {exc.message}")
        return done, skipped
