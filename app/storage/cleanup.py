"""只处理能确认归属、路径和引用状态的应用副本。"""
from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from ..domain.errors import AppError, BusyError, InvalidInputError
from .assets import AssetStore
from .db import Database
from .paths import resolve_relative, sha256_file


@dataclass(frozen=True)
class StoredFile:
    relative: str
    size: int
    stamp: tuple[int, int, int, int]
    asset_id: str = ""
    cover: bool = False


class CleanupRepository:
    def __init__(self, db: Database, store: AssetStore, data_dir: Path) -> None:
        self.db = db
        self.store = store
        self.data_dir = data_dir

    def path(self, relative: str, cover: bool = False) -> Path:
        root = self.data_dir if cover else self.store.root
        path = resolve_relative(root, relative)
        # 禁止通过链接、目录联接或路径别名清理其他位置。
        lexical = root.resolve() / relative
        if path != lexical or ".." in Path(relative).parts or ":" in relative:
            raise InvalidInputError("文件位置异常，已跳过")
        return path

    def inspect(self, relative: str, asset_id: str = "", cover: bool = False) -> StoredFile:
        try:
            path = self.path(relative, cover)
            st = path.stat()
            if not path.is_file() or st.st_nlink != 1:
                raise InvalidInputError("文件不是独立副本")
            return StoredFile(relative, st.st_size, (st.st_dev, st.st_ino, st.st_mtime_ns, st.st_ctime_ns),
                              asset_id, cover)
        except (OSError, RuntimeError) as exc:
            raise InvalidInputError("文件缺失或不可读") from exc

    def check(self, file: StoredFile) -> Path:
        if self.inspect(file.relative, file.asset_id, file.cover) != file:
            raise InvalidInputError("文件已变更，请重新检查")
        return self.path(file.relative, file.cover)

    def _unique(self, file: StoredFile) -> bool:
        rows = self.db.query(
            "SELECT id FROM assets WHERE replace(relative_path, char(92), '/')=? COLLATE NOCASE",
            (Path(file.relative).as_posix(),))
        return [r["id"] for r in rows] == ([file.asset_id] if file.asset_id else [])

    def _used(self, aid: str, *, original: bool = False) -> bool:
        if not aid:
            return False
        # 标注预览和工作台进度通过 JSON 引用资产，不能仅检查外键。
        if self.db.query_one("""SELECT 1 FROM lineup_media WHERE asset_id=? OR instr(annotation_json,?)>0
                             UNION ALL SELECT 1 FROM maps WHERE radar_asset_id=?
                             UNION ALL SELECT 1 FROM workbench_drafts WHERE asset_id<>? AND instr(payload_json,?)>0
                             LIMIT 1""", (aid, aid, aid, aid if original else "", aid)):
            return True
        return not original and bool(self.db.query_one(
            "SELECT 1 FROM clip_segments WHERE source_asset_id=? UNION ALL "
            "SELECT 1 FROM workbench_drafts WHERE asset_id=? LIMIT 1", (aid, aid)))

    def cards(self, aid: str, source: str) -> list[str]:
        rows = self.db.query("""SELECT id FROM lineups WHERE (source_id=? AND source_id!='')
            OR id IN (SELECT lineup_id FROM clip_segments WHERE source_asset_id=?)
            OR id IN (SELECT lineup_id FROM lineup_media WHERE asset_id=?) ORDER BY id""",
            (source, aid, aid))
        return [r["id"] for r in rows]

    def check_original(self, file: StoredFile) -> None:
        if (Path(file.relative).parts[0] != "video" or not file.asset_id or file.cover
                or not self._unique(file) or self._used(file.asset_id, original=True)):
            raise InvalidInputError("原视频仍被直接使用，无法清理")

    def release(self, file: StoredFile) -> None:
        # 调用方在写事务中已核对每张卡片及成片。保留 ID、来源、区间和可恢复的工作台进度。
        self.check_original(file)
        path = self.check(file)
        cursor = self.db.execute("UPDATE assets SET released=1 WHERE id=? AND released=0 AND kind='video' "
                                 "AND relative_path=?", (file.asset_id, file.relative))
        if cursor.rowcount != 1:
            raise InvalidInputError("原素材已变化，请刷新后重试")
        path.unlink()

    def loose_files(self) -> list[StoredFile]:
        registered = {Path(row["relative_path"]).as_posix().casefold() for row in self.db.query(
            "SELECT relative_path FROM assets")}
        result = []
        # 只枚举应用使用的目录深度，不进入自定义媒体目录中的其他文件夹。
        for glob in ("cache/*", "clip/*", "image/*/*", "video/*/*", "cache/covers/*.jpg"):
            cover = glob == "cache/covers/*.jpg"
            root = self.data_dir if cover else self.store.root
            for path in root.glob(glob):
                rel = path.relative_to(root).as_posix()
                if not cover and rel.casefold() in registered:
                    continue
                try:
                    file = self.inspect(rel, cover=cover)
                    if self.disposable_type(file):
                        result.append(file)
                except AppError:
                    continue
        return result

    def disposable_type(self, file: StoredFile) -> str:
        rel = Path(file.relative).as_posix()
        if file.cover:
            return "cache" if not file.asset_id and re.fullmatch(r"cache/covers/[^/]+\.jpg", rel) else ""
        if self._used(file.asset_id) or not self._unique(file):
            return ""
        if re.fullmatch(r"cache/(proxy_[\w-]+\.mp4|annot_[0-9a-f]{10}\.png)", rel):
            return "cache"
        if file.asset_id:
            if re.fullmatch(r"(clip|image)/[^/]+\.(mp4|png|jpg|jpeg|webp)", rel, re.I):
                return "orphan"
        elif re.fullmatch(r"clip/[^/]+_(\d{8}-\d{12}\.mp4|\d+_\d{12}\.png)", rel):
            return "orphan"
        elif re.fullmatch(r"(video|image)/\d{4}-\d\d/[0-9a-f]{12}_[^/]+", rel):
            # 老版本重复导入的无登记副本，仅在有同内容的托管文件时允许清理。
            return "duplicate"
        return ""

    def duplicate_exists(self, file: StoredFile) -> bool:
        rows = self.db.query("SELECT relative_path,sha256 FROM assets WHERE bytes=? AND released=0", (file.size,))
        if not rows:
            return False
        digest = sha256_file(self.check(file))
        for row in rows:
            if row["sha256"] == digest:
                other = self.path(row["relative_path"])
                if other.is_file() and sha256_file(other) == digest:
                    return True
        return False

    def discard(self, file: StoredFile, group: str) -> None:
        try:
            with self.db.transaction() as conn:
                path = self.check(file)
                if not group or self.disposable_type(file) != group:
                    raise InvalidInputError("文件已有引用或位置改变，已跳过")
                if group == "duplicate" and not self.duplicate_exists(file):
                    raise InvalidInputError("没有可验证的相同文件，已跳过")
                if file.asset_id:
                    row = conn.execute("DELETE FROM assets WHERE id=? AND released=0", (file.asset_id,))
                    if not row.rowcount:
                        raise InvalidInputError("文件登记已变化")
                path.unlink()
        except (OSError, sqlite3.Error) as exc:
            raise BusyError("文件正在使用或不可写，已跳过") from exc
