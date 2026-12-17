"""V1.1 附加存储，不改变 V1 仓库接口。"""
from __future__ import annotations

import json
import sqlite3

from ..domain.errors import BusyError, InvalidInputError, NotFoundError
from .assets import AssetStore
from datetime import datetime, timezone

from .db import Database, utc_now


class WorkspaceRepository:
    def __init__(self, db: Database) -> None:
        self.db = db

    def save_draft(self, asset_id: str, payload: dict) -> None:
        self.db.execute(
            "INSERT INTO workbench_drafts VALUES(?,?,?) ON CONFLICT(asset_id) DO UPDATE SET payload_json=excluded.payload_json,updated_at=excluded.updated_at",
            (asset_id, json.dumps(payload, ensure_ascii=False), datetime.now(timezone.utc).isoformat(timespec="microseconds")),
        )

    def draft(self, asset_id: str) -> dict | None:
        row = self.db.query_one("SELECT payload_json FROM workbench_drafts WHERE asset_id=?", (asset_id,))
        return json.loads(row["payload_json"]) if row else None

    def draft_ids(self) -> set[str]:
        return {row["asset_id"] for row in self.db.query("SELECT asset_id FROM workbench_drafts")}

    def latest_asset(self) -> str | None:
        row = self.db.query_one(
            "SELECT asset_id FROM workbench_drafts JOIN assets ON assets.id=asset_id "
            "WHERE released=0 ORDER BY updated_at DESC LIMIT 1"
        )
        return row["asset_id"] if row else None

    def material_references(self, asset_id: str, source_id: str) -> list[str]:
        rows = self.db.query(
            """SELECT name FROM lineups WHERE source_id=?
               OR id IN (SELECT lineup_id FROM clip_segments WHERE source_asset_id=?)
               OR id IN (SELECT lineup_id FROM lineup_media WHERE asset_id=?)""",
            (source_id, asset_id, asset_id),
        )
        return [r["name"] for r in rows]

    def remove_material(self, store: AssetStore, asset_id: str, source_id: str,
                        expected_path: str, draft: bool) -> None:
        # clip_segments 的外键会级联删除，在写事务中再次检查，防止确认期间卡片刚好保存。
        try:
            with self.db.transaction() as conn:
                if self.material_references(asset_id, source_id):
                    raise InvalidInputError("素材已有卡片引用，请先重新关联。")
                if asset_id:
                    row = conn.execute("SELECT * FROM assets WHERE id=?", (asset_id,)).fetchone()
                    if not row or row["released"] or row["kind"] != "video" or row["relative_path"] != expected_path or (
                            row["source_id"] or "") != source_id:
                        raise NotFoundError("素材信息已变化，请重新打开素材库")
                    if (not source_id and row["source_start_ms"] is not None) or (
                            asset_id in self.draft_ids() and not draft):
                        raise InvalidInputError("素材状态已变化，请刷新后重试")
                    if conn.execute("SELECT 1 FROM maps WHERE radar_asset_id=?", (asset_id,)).fetchone() or (
                            conn.execute("SELECT 1 FROM workbench_drafts WHERE asset_id<>? AND instr(payload_json,?)>0",
                                         (asset_id, asset_id)).fetchone()):
                        raise InvalidInputError("素材被其他项目引用，无法删除")
                    path = store.absolute(expected_path)
                    shared = conn.execute(
                        "SELECT 1 FROM assets WHERE relative_path=? COLLATE NOCASE AND id<>?",
                        (expected_path, asset_id)).fetchone()
                    if shared or (store.root / expected_path).is_symlink():
                        raise InvalidInputError("素材路径有其他引用，无法删除")
                    conn.execute("DELETE FROM assets WHERE id=?", (asset_id,))
                    # 所有引用检查通过后再清理托管副本，文件占用会回滚记录和编辑进度。
                    path.unlink(missing_ok=True)
                elif source_id:
                    removed = conn.execute(
                        "DELETE FROM sources WHERE id=? AND rights_status='bookmark_only' "
                        "AND NOT EXISTS (SELECT 1 FROM assets WHERE source_id=?)",
                        (source_id, source_id))
                    if not removed.rowcount:
                        raise InvalidInputError("链接已变更或仍被素材使用，请刷新后重试")
        except (OSError, sqlite3.Error) as exc:
            raise BusyError("删除失败，请检查素材是否被占用，稍后重试。") from exc

    def set_radar(self, map_id: int, asset_id: str, note: str) -> None:
        with self.db.transaction() as conn:
            conn.execute("UPDATE maps SET radar_asset_id=? WHERE id=?", (asset_id, map_id))
            conn.execute("INSERT INTO map_licenses VALUES(?,?) ON CONFLICT(map_id) DO UPDATE SET license_note=excluded.license_note", (map_id, note))

    def set_mark(
        self,
        lineup_id: str,
        role: str,
        x: float,
        y: float,
        *,
        section: str = "default",
        resource_version: str = "",
    ) -> None:
        self.db.execute(
            """
            INSERT INTO map_marks(lineup_id, role, x, y, section, source, resource_version, updated_at)
            VALUES(?,?,?,?,?,'manual',?,?)
            ON CONFLICT(lineup_id,role) DO UPDATE SET
                x=excluded.x, y=excluded.y, section=excluded.section,
                resource_version=excluded.resource_version, updated_at=excluded.updated_at
            """,
            (lineup_id, role, x, y, section, resource_version, utc_now()),
        )

    def marks(self, map_id: int) -> list[dict]:
        return [dict(r) for r in self.db.query("SELECT m.* FROM map_marks m JOIN lineups l ON l.id=m.lineup_id WHERE l.map_id=?", (map_id,))]

    def clear_mark(self, lineup_id: str) -> None:
        self.db.execute("DELETE FROM map_marks WHERE lineup_id=?", (lineup_id,))

    def set_polygon(self, area_id: int, points: list[list[float]]) -> None:
        self.db.execute("UPDATE areas SET polygon_json=? WHERE id=?", (json.dumps(points), area_id))

    def set_aliases(self, area_id: int, aliases: str) -> None:
        self.db.execute("UPDATE areas SET aliases=? WHERE id=?", (aliases, area_id))
