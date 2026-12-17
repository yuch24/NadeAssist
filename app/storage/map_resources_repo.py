"""地图资源与界面状态的存储层（V1.3 新增，不改动既有仓库接口）。"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from .db import Database, utc_now


@dataclass(slots=True)
class MapMediaRecord:
    map_id: int
    role: str
    section: str
    relative_path: str
    sha256: str = ""
    width: int = 0
    height: int = 0
    source: str = ""
    source_url: str = ""
    resource_version: str = ""
    fetched_at: str = ""


@dataclass(slots=True)
class MapResourceRecord:
    map_id: int
    status: str = "missing"
    resource_version: str = ""
    source: str = ""
    license_note: str = ""
    radar_info_json: str | None = None
    updated_at: str = ""


class MapResourceRepository:
    """map_media / map_resources / map_resource_index / ui_state。"""

    def __init__(self, db: Database) -> None:
        self.db = db

    # ------------------------------------------------------------ 媒体
    def upsert_media(self, record: MapMediaRecord) -> None:
        self.db.execute(
            """
            INSERT INTO map_media(map_id, role, section, relative_path, sha256, width, height,
                                  source, source_url, resource_version, fetched_at)
            VALUES(?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(map_id, role, section) DO UPDATE SET
                relative_path=excluded.relative_path,
                sha256=excluded.sha256,
                width=excluded.width,
                height=excluded.height,
                source=excluded.source,
                source_url=excluded.source_url,
                resource_version=excluded.resource_version,
                fetched_at=excluded.fetched_at
            """,
            (
                record.map_id,
                record.role,
                record.section,
                record.relative_path,
                record.sha256,
                record.width,
                record.height,
                record.source,
                record.source_url,
                record.resource_version,
                record.fetched_at or utc_now(),
            ),
        )

    def media(self, map_id: int, role: str | None = None) -> list[MapMediaRecord]:
        if role:
            rows = self.db.query(
                "SELECT * FROM map_media WHERE map_id=? AND role=? ORDER BY section",
                (map_id, role),
            )
        else:
            rows = self.db.query(
                "SELECT * FROM map_media WHERE map_id=? ORDER BY role, section", (map_id,)
            )
        return [
            MapMediaRecord(
                map_id=r["map_id"],
                role=r["role"],
                section=r["section"],
                relative_path=r["relative_path"],
                sha256=r["sha256"],
                width=r["width"],
                height=r["height"],
                source=r["source"],
                source_url=r["source_url"],
                resource_version=r["resource_version"],
                fetched_at=r["fetched_at"],
            )
            for r in rows
        ]

    def media_one(self, map_id: int, role: str, section: str = "default") -> MapMediaRecord | None:
        row = self.db.query_one(
            "SELECT * FROM map_media WHERE map_id=? AND role=? AND section=?",
            (map_id, role, section),
        )
        if not row:
            return None
        return MapMediaRecord(
            map_id=row["map_id"],
            role=row["role"],
            section=row["section"],
            relative_path=row["relative_path"],
            sha256=row["sha256"],
            width=row["width"],
            height=row["height"],
            source=row["source"],
            source_url=row["source_url"],
            resource_version=row["resource_version"],
            fetched_at=row["fetched_at"],
        )

    # ------------------------------------------------------------ 汇总
    def upsert_resource(self, record: MapResourceRecord) -> None:
        self.db.execute(
            """
            INSERT INTO map_resources(map_id, status, resource_version, source, license_note,
                                      radar_info_json, updated_at)
            VALUES(?,?,?,?,?,?,?)
            ON CONFLICT(map_id) DO UPDATE SET
                status=excluded.status,
                resource_version=excluded.resource_version,
                source=excluded.source,
                license_note=excluded.license_note,
                radar_info_json=excluded.radar_info_json,
                updated_at=excluded.updated_at
            """,
            (
                record.map_id,
                record.status,
                record.resource_version,
                record.source,
                record.license_note,
                record.radar_info_json,
                record.updated_at or utc_now(),
            ),
        )

    def resource(self, map_id: int) -> MapResourceRecord | None:
        row = self.db.query_one("SELECT * FROM map_resources WHERE map_id=?", (map_id,))
        if not row:
            return None
        return MapResourceRecord(
            map_id=row["map_id"],
            status=row["status"],
            resource_version=row["resource_version"],
            source=row["source"],
            license_note=row["license_note"],
            radar_info_json=row["radar_info_json"],
            updated_at=row["updated_at"],
        )

    def all_resources(self) -> dict[int, MapResourceRecord]:
        rows = self.db.query("SELECT * FROM map_resources")
        return {
            r["map_id"]: MapResourceRecord(
                map_id=r["map_id"],
                status=r["status"],
                resource_version=r["resource_version"],
                source=r["source"],
                license_note=r["license_note"],
                radar_info_json=r["radar_info_json"],
                updated_at=r["updated_at"],
            )
            for r in rows
        }

    # ------------------------------------------------------------ 索引缓存
    def cache_index(self, cache_key: str, url: str, payload: dict) -> None:
        self.db.execute(
            """
            INSERT INTO map_resource_index(cache_key, url, payload_json, fetched_at)
            VALUES(?,?,?,?)
            ON CONFLICT(cache_key) DO UPDATE SET
                url=excluded.url, payload_json=excluded.payload_json, fetched_at=excluded.fetched_at
            """,
            (cache_key, url, json.dumps(payload, ensure_ascii=False), utc_now()),
        )

    def cached_index(self, cache_key: str) -> tuple[dict | None, str]:
        row = self.db.query_one(
            "SELECT payload_json, fetched_at FROM map_resource_index WHERE cache_key=?", (cache_key,)
        )
        if not row:
            return None, ""
        try:
            return json.loads(row["payload_json"]), row["fetched_at"]
        except (TypeError, ValueError):
            return None, row["fetched_at"]

    # ------------------------------------------------------------ UI 状态
    def set_ui(self, key: str, value: str) -> None:
        self.db.execute(
            "INSERT INTO ui_state(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value),
        )

    def get_ui(self, key: str, default: str = "") -> str:
        row = self.db.query_one("SELECT value FROM ui_state WHERE key=?", (key,))
        return row["value"] if row else default

    def get_ui_int(self, key: str, default: int = 0) -> int:
        try:
            return int(self.get_ui(key, str(default)))
        except (TypeError, ValueError):
            return default

    # ------------------------------------------------------------ 标记
    def mark_sections(self, map_id: int) -> dict[str, set[str]]:
        """返回 {lineup_id: {section, ...}}，用于按楼层过滤标记。"""
        rows = self.db.query(
            """
            SELECT m.lineup_id, m.section FROM map_marks m
            JOIN lineups l ON l.id=m.lineup_id WHERE l.map_id=?
            """,
            (map_id,),
        )
        result: dict[str, set[str]] = {}
        for row in rows:
            result.setdefault(row["lineup_id"], set()).add(row["section"] or "default")
        return result

    def update_mark(self, lineup_id: str, role: str, *, section: str, resource_version: str = "") -> None:
        self.db.execute(
            "UPDATE map_marks SET section=?, resource_version=?, updated_at=? WHERE lineup_id=? AND role=?",
            (section, resource_version, utc_now(), lineup_id, role),
        )

    def stale_marks(self, map_id: int, resource_version: str) -> int:
        """统计与当前底图版本不一致的手工标记数量（用于提示复核）。"""
        row = self.db.query_one(
            """
            SELECT COUNT(*) AS n FROM map_marks m JOIN lineups l ON l.id=m.lineup_id
            WHERE l.map_id=? AND m.resource_version != '' AND m.resource_version != ?
            """,
            (map_id, resource_version),
        )
        return int(row["n"]) if row else 0

    def delete_map(self, map_id: int) -> None:
        """清掉某地图的资源记录（文件由调用方负责删除）。"""
        with self.db.transaction() as conn:
            conn.execute("DELETE FROM map_media WHERE map_id=?", (map_id,))
            conn.execute("DELETE FROM map_resources WHERE map_id=?", (map_id,))
