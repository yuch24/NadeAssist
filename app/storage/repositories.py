"""数据仓库层：把 SQL 与领域模型隔开。

原则：
* 每个方法一个小事务，调用方可以组合。
* 读方法返回领域模型，不返回 sqlite3.Row，界面层不接触 SQL。
* 所有写入都经过显式字段校验，避免把 UI 里的任意 dict 直接落库。
"""

from __future__ import annotations

import sqlite3
import uuid
from typing import Any, Iterable, Sequence

from ..domain.enums import (
    GrenadeType,
    JobState,
    MediaRole,
    PhaseLabel,
    Platform,
    ReviewStatus,
    RightsStatus,
    Side,
    ThrowMethod,
    VerificationStatus,
)
from ..domain.models import (
    Area,
    Asset,
    JobRecord,
    Lineup,
    LineupDraft,
    LineupMedia,
    MapInfo,
    PracticeEvent,
    ReviewSchedule,
    Segment,
    Source,
    media_by_role,
)
from .db import Database, utc_now
from .assets import asset_from_row


def new_id(prefix: str = "") -> str:
    raw = uuid.uuid4().hex[:16]
    return f"{prefix}{raw}" if prefix else raw


# ---------------------------------------------------------------------------
# 地图 / 区域
# ---------------------------------------------------------------------------
class MapRepository:
    def __init__(self, db: Database) -> None:
        self.db = db

    def list_maps(self) -> list[MapInfo]:
        rows = self.db.query("SELECT * FROM maps ORDER BY display_name")
        return [self._map(row) for row in rows]

    def get(self, map_id: int) -> MapInfo | None:
        row = self.db.query_one("SELECT * FROM maps WHERE id=?", (map_id,))
        return self._map(row) if row else None

    def find_by_name(self, game_name: str) -> MapInfo | None:
        row = self.db.query_one("SELECT * FROM maps WHERE game_name=?", (game_name,))
        return self._map(row) if row else None

    def upsert(self, game_name: str, display_name: str, *, aliases: str = "", floor_count: int = 1) -> MapInfo:
        self.db.execute(
            """
            INSERT INTO maps(game_name, display_name, aliases, floor_count)
            VALUES(?,?,?,?)
            ON CONFLICT(game_name) DO UPDATE SET
                display_name=excluded.display_name,
                aliases=excluded.aliases,
                floor_count=excluded.floor_count
            """,
            (game_name, display_name, aliases, floor_count),
        )
        found = self.find_by_name(game_name)
        assert found is not None
        return found

    def set_revision(self, map_id: int, revision: str) -> None:
        self.db.execute("UPDATE maps SET map_revision=? WHERE id=?", (revision, map_id))

    def areas(self, map_id: int) -> list[Area]:
        rows = self.db.query(
            "SELECT * FROM areas WHERE map_id=? ORDER BY floor, label", (map_id,)
        )
        return [self._area(row) for row in rows]

    def area(self, area_id: int | None) -> Area | None:
        if not area_id:
            return None
        row = self.db.query_one("SELECT * FROM areas WHERE id=?", (area_id,))
        return self._area(row) if row else None

    def upsert_area(self, map_id: int, label: str, *, aliases: str = "", floor: int = 0) -> Area:
        self.db.execute(
            """
            INSERT INTO areas(map_id, label, aliases, floor) VALUES(?,?,?,?)
            ON CONFLICT(map_id, label) DO UPDATE SET aliases=excluded.aliases, floor=excluded.floor
            """,
            (map_id, label, aliases, floor),
        )
        row = self.db.query_one("SELECT * FROM areas WHERE map_id=? AND label=?", (map_id, label))
        assert row is not None
        return self._area(row)

    @staticmethod
    def _map(row) -> MapInfo:
        return MapInfo(
            id=row["id"],
            game_name=row["game_name"],
            display_name=row["display_name"],
            aliases=row["aliases"],
            radar_asset_id=row["radar_asset_id"],
            radar_transform=row["radar_transform"],
            map_revision=row["map_revision"],
            floor_count=int(row["floor_count"] or 1),
        )

    @staticmethod
    def _area(row) -> Area:
        return Area(
            id=row["id"],
            map_id=row["map_id"],
            label=row["label"],
            aliases=row["aliases"],
            floor=int(row["floor"] or 0),
            polygon_json=row["polygon_json"],
        )


# ---------------------------------------------------------------------------
# 来源 / 资产
# ---------------------------------------------------------------------------
class SourceRepository:
    def __init__(self, db: Database) -> None:
        self.db = db

    def create(self, source: Source) -> Source:
        if not source.id:
            source.id = new_id("src_")
        self.db.execute(
            """
            INSERT INTO sources(id, platform, canonical_url, external_id, part_id,
                                creator, title, duration_ms, rights_status, rights_note, imported_at)
            VALUES(?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                source.id,
                source.platform.value,
                source.canonical_url,
                source.external_id,
                source.part_id,
                source.creator,
                source.title,
                source.duration_ms,
                source.rights_status.value,
                source.rights_note,
                source.imported_at or utc_now(),
            ),
        )
        return source

    def get(self, source_id: str | None) -> Source | None:
        if not source_id:
            return None
        row = self.db.query_one("SELECT * FROM sources WHERE id=?", (source_id,))
        return self._row(row) if row else None

    def update_rights(self, source_id: str, status: RightsStatus, note: str = "") -> None:
        self.db.execute(
            "UPDATE sources SET rights_status=?, rights_note=? WHERE id=?",
            (status.value, note, source_id),
        )

    def list_all(self) -> list[Source]:
        rows = self.db.query("SELECT * FROM sources ORDER BY imported_at DESC")
        return [self._row(row) for row in rows]

    @staticmethod
    def _row(row) -> Source:
        return Source(
            id=row["id"],
            platform=Platform.parse(row["platform"], Platform.OTHER),
            canonical_url=row["canonical_url"],
            external_id=row["external_id"],
            part_id=row["part_id"],
            creator=row["creator"] or "",
            title=row["title"] or "",
            duration_ms=row["duration_ms"],
            rights_status=RightsStatus.parse(row["rights_status"], RightsStatus.PENDING),
            rights_note=row["rights_note"] or "",
            imported_at=row["imported_at"],
        )


class AssetRepository:
    def __init__(self, db: Database) -> None:
        self.db = db

    def create(self, asset: Asset) -> Asset:
        if not asset.id:
            asset.id = new_id("ast_")
        self.db.execute(
            """
            INSERT INTO assets(id, kind, relative_path, sha256, bytes, width, height,
                               duration_ms, source_id, source_start_ms, created_at)
            VALUES(?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                asset.id,
                asset.kind.value,
                asset.relative_path,
                asset.sha256,
                asset.bytes,
                asset.width,
                asset.height,
                asset.duration_ms,
                asset.source_id,
                asset.source_start_ms,
                asset.created_at or utc_now(),
            ),
        )
        return asset

    def get(self, asset_id: str | None) -> Asset | None:
        if not asset_id:
            return None
        row = self.db.query_one("SELECT * FROM assets WHERE id=? AND released=0", (asset_id,))
        return asset_from_row(row) if row else None

    def released_match(self, digest: str) -> Asset | None:
        row = self.db.query_one("SELECT * FROM assets WHERE sha256=? AND released=1 AND kind='video'", (digest,))
        return asset_from_row(row) if row else None

    def is_released(self, asset_id: str) -> bool:
        return bool(self.db.query_one("SELECT 1 FROM assets WHERE id=? AND released=1", (asset_id,)))

    def restore_copy(self, asset: Asset, relative: str, size: int) -> Asset:
        from ..domain.errors import InvalidInputError
        with self.db.transaction() as conn:
            result = conn.execute(
                "UPDATE assets SET relative_path=?,bytes=?,released=0 WHERE id=? AND sha256=? AND released=1",
                (relative, size, asset.id, asset.sha256),
            )
            if not result.rowcount:
                raise InvalidInputError("原素材已变化，请重新导入")
            return self.get(asset.id)

    def find_by_sha(self, sha256: str) -> list[Asset]:
        rows = self.db.query("SELECT * FROM assets WHERE sha256=? AND released=0", (sha256,))
        return [asset_from_row(row) for row in rows]

    def update_media_info(self, asset_id: str, *, width: int, height: int, duration_ms: int) -> None:
        self.db.execute(
            "UPDATE assets SET width=?, height=?, duration_ms=? WHERE id=?",
            (width, height, duration_ms, asset_id),
        )

    def list_all(self) -> list[Asset]:
        rows = self.db.query("SELECT * FROM assets WHERE released=0 ORDER BY created_at DESC")
        return [asset_from_row(row) for row in rows]

    def delete(self, asset_id: str) -> None:
        self.db.execute("DELETE FROM assets WHERE id=?", (asset_id,))

    def is_referenced(self, asset_id: str) -> bool:
        for sql in ("SELECT 1 FROM maps WHERE radar_asset_id=?", "SELECT 1 FROM workbench_drafts WHERE asset_id=?"):
            if self.db.query_one(sql, (asset_id,)):
                return True
        row = self.db.query_one(
            "SELECT COUNT(*) AS n FROM lineup_media WHERE asset_id=?", (asset_id,)
        )
        if row and row["n"]:
            return True
        row = self.db.query_one(
            "SELECT COUNT(*) AS n FROM clip_segments WHERE source_asset_id=?", (asset_id,)
        )
        return bool(row and row["n"])


# ---------------------------------------------------------------------------
# 道具卡片
# ---------------------------------------------------------------------------
_LINEUP_SELECT = """
SELECT l.*,
       m.game_name AS map_game_name,
       m.display_name AS map_display_name,
       sa.label AS start_area_label,
       ta.label AS target_area_label,
       s.canonical_url AS source_url,
       s.title AS source_title,
       s.platform AS source_platform
FROM lineups l
JOIN maps m ON m.id = l.map_id
LEFT JOIN areas sa ON sa.id = l.start_area_id
LEFT JOIN areas ta ON ta.id = l.target_area_id
LEFT JOIN sources s ON s.id = l.source_id
"""


class LineupRepository:
    def __init__(self, db: Database) -> None:
        self.db = db

    # -------------------------------------------------------------- 写
    def create(self, draft: LineupDraft) -> str:
        draft.validate()
        lineup_id = draft.id or new_id("lin_")
        now = utc_now()
        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO lineups(id, map_id, side, grenade_type, start_area_id, target_area_id,
                                    name, throw_method, instructions, review_status,
                                    verification_status, source_id, source_start_ms,
                                    map_revision, favorite, aliases, preferred, pipeline_status,
                                    created_at, updated_at)
                VALUES(?,?,?,?,?,?,?,?,?,'draft','unverified',?,?,?,0,?,?,?,?,?)
                """,
                (
                    lineup_id,
                    draft.map_id,
                    draft.side.value,
                    draft.grenade_type.value,
                    draft.start_area_id,
                    draft.target_area_id,
                    draft.name.strip(),
                    draft.throw_method.value,
                    draft.instructions,
                    draft.source_id,
                    draft.source_start_ms,
                    draft.map_revision,
                    draft.aliases,
                    1 if draft.preferred else 0,
                    draft.pipeline_status or "draft",
                    now,
                    now,
                ),
            )
            self._write_media(conn, lineup_id, draft.media)
            self._write_segments(conn, lineup_id, draft.segments)
            self._write_tags(conn, lineup_id, draft.tags)
        return lineup_id

    def update(self, lineup_id: str, draft: LineupDraft, *, replace_content: bool = False) -> None:
        draft.validate()
        with self.db.transaction() as conn:
            cur = conn.execute(
                """
                UPDATE lineups SET map_id=?, side=?, grenade_type=?, start_area_id=?,
                       target_area_id=?, name=?, throw_method=?, instructions=?,
                       source_id=?, source_start_ms=?, map_revision=?, updated_at=?,
                       aliases=?, preferred=?
                WHERE id=?
                """,
                (
                    draft.map_id,
                    draft.side.value,
                    draft.grenade_type.value,
                    draft.start_area_id,
                    draft.target_area_id,
                    draft.name.strip(),
                    draft.throw_method.value,
                    draft.instructions,
                    draft.source_id,
                    draft.source_start_ms,
                    draft.map_revision,
                    utc_now(),
                    draft.aliases,
                    1 if draft.preferred else 0,
                    lineup_id,
                ),
            )
            if cur.rowcount == 0:
                from ..domain.errors import NotFoundError

                raise NotFoundError("道具卡片不存在", detail=lineup_id)
            if draft.media or replace_content:
                conn.execute("DELETE FROM lineup_media WHERE lineup_id=?", (lineup_id,))
                self._write_media(conn, lineup_id, draft.media)
            if draft.segments or replace_content:
                conn.execute("DELETE FROM clip_segments WHERE lineup_id=?", (lineup_id,))
                self._write_segments(conn, lineup_id, draft.segments)
            if draft.tags is not None:
                conn.execute("DELETE FROM lineup_tags WHERE lineup_id=?", (lineup_id,))
                self._write_tags(conn, lineup_id, draft.tags)

    def edit_details(self, lineup_id: str, *, name: str | None = None,
                     instructions: str | None = None, image: LineupMedia | None = None) -> None:
        """详情修改不重建剪辑区间，也不回写可能已过期的整卡快照。"""
        from ..domain.errors import BusyError, NotFoundError
        try:
            with self.db.transaction() as conn:
                cur = conn.execute(
                    "UPDATE lineups SET name=COALESCE(?,name), instructions=COALESCE(?,instructions), "
                    "updated_at=? WHERE id=?", (name, instructions, utc_now(), lineup_id),
                )
                if not cur.rowcount:
                    raise NotFoundError("道具卡片不存在")
                if image:
                    # 出手图和教学视频共用一个角色，替换图片不能解除视频关联。
                    conn.execute(
                        "DELETE FROM lineup_media WHERE lineup_id=? AND role=? "
                        "AND asset_id IN (SELECT id FROM assets WHERE kind='image')",
                        (lineup_id, image.role.value),
                    )
                    self._write_media(conn, lineup_id, [image])
        except sqlite3.Error as exc:
            raise BusyError("未能保存修改，请检查道具库是否可写后重试") from exc

    def set_review_status(self, lineup_id: str, status: ReviewStatus) -> None:
        self.db.execute(
            "UPDATE lineups SET review_status=?, updated_at=? WHERE id=?",
            (status.value, utc_now(), lineup_id),
        )

    def set_favorite(self, lineup_id: str, favorite: bool) -> None:
        self.db.execute(
            "UPDATE lineups SET favorite=?, updated_at=? WHERE id=?",
            (1 if favorite else 0, utc_now(), lineup_id),
        )

    def set_pipeline_status(self, lineup_id: str, status: str, reason: str = "") -> None:
        self.db.execute(
            "UPDATE lineups SET pipeline_status=?, failure_reason=?, updated_at=? WHERE id=?",
            (status, reason, utc_now(), lineup_id),
        )

    def set_map_resource_version(self, lineup_id: str, version: str) -> None:
        self.db.execute(
            "UPDATE lineups SET map_resource_version=? WHERE id=?", (version, lineup_id)
        )

    def find_by_source(self, source_id: str) -> list[Lineup]:
        rows = self.db.query(
            _LINEUP_SELECT + " WHERE l.source_id=? ORDER BY l.created_at DESC", (source_id,)
        )
        return [self._row(row) for row in rows]

    def mark_verified(self, lineup_id: str, *, map_revision: str | None = None) -> None:
        now = utc_now()
        self.db.execute(
            """
            UPDATE lineups SET verification_status='verified', verified_at=?,
                   map_revision=COALESCE(?, map_revision), updated_at=?
            WHERE id=?
            """,
            (now, map_revision, now, lineup_id),
        )

    def mark_stale(self, lineup_id: str, reason_status: VerificationStatus = VerificationStatus.STALE) -> None:
        self.db.execute(
            "UPDATE lineups SET verification_status=?, updated_at=? WHERE id=?",
            (reason_status.value, utc_now(), lineup_id),
        )

    def set_coordinates(self, lineup_id: str, *, xyz: str | None, angles: str | None, landing: str | None) -> None:
        self.db.execute(
            "UPDATE lineups SET xyz_json=?, angles_json=?, landing_json=?, updated_at=? WHERE id=?",
            (xyz, angles, landing, utc_now(), lineup_id),
        )

    def add_media(self, lineup_id: str, media: LineupMedia) -> None:
        with self.db.transaction() as conn:
            self._write_media(conn, lineup_id, [media])

    def replace_teaching_clip(
        self, lineup_id: str, media: LineupMedia, *,
        source_asset_id: str, segments: Sequence[Segment],
    ) -> bool:
        """原子核对 EDL/源引用并替换视频引用；旧文件和出手图片保留。"""
        expected = [(source_asset_id, s.start_ms, s.end_ms, s.phase.value) for s in segments]
        with self.db.transaction() as conn:
            rows = conn.execute(
                "SELECT source_asset_id,start_ms,end_ms,phase_label FROM clip_segments "
                "WHERE lineup_id=? ORDER BY order_index", (lineup_id,),
            ).fetchall()
            if [tuple(row) for row in rows] != expected:
                return False
            conn.execute(
                "DELETE FROM lineup_media WHERE lineup_id=? AND role=? "
                "AND asset_id IN (SELECT id FROM assets WHERE kind='video')",
                (lineup_id, MediaRole.THROW.value),
            )
            self._write_media(conn, lineup_id, [media])
            return True

    def bind_segment_source(self, lineup_id: str, source_asset_id: str) -> None:
        """把已有片段的源资产回填成真实资产 id（渲染前必须完成）。"""
        self.db.execute(
            "UPDATE clip_segments SET source_asset_id=? WHERE lineup_id=?",
            (source_asset_id, lineup_id),
        )

    def segment_sources(self, lineup_id: str) -> list[dict]:
        return [dict(row) for row in self.db.query("SELECT source_asset_id,start_ms,end_ms FROM clip_segments WHERE lineup_id=? ORDER BY order_index", (lineup_id,))]

    def delete(self, lineup_id: str) -> None:
        self.db.execute("DELETE FROM lineups WHERE id=?", (lineup_id,))

    # -------------------------------------------------------------- 读
    def get(self, lineup_id: str) -> Lineup | None:
        row = self.db.query_one(_LINEUP_SELECT + " WHERE l.id=?", (lineup_id,))
        if not row:
            return None
        lineup = self._row(row)
        lineup.media = self.media_for(lineup_id)
        lineup.segments = self.segments_for(lineup_id)
        lineup.tags = self.tags_for(lineup_id)
        return lineup

    def list_all(self) -> list[Lineup]:
        rows = self.db.query(_LINEUP_SELECT + " ORDER BY l.updated_at DESC")
        return [self._row(r) for r in rows]

    def media_for(self, lineup_id: str) -> dict[str, list[LineupMedia]]:
        rows = self.db.query(
            "SELECT * FROM lineup_media WHERE lineup_id=? ORDER BY role, display_order",
            (lineup_id,),
        )
        items = [
            LineupMedia(
                asset_id=r["asset_id"],
                role=MediaRole.parse(r["role"], MediaRole.STAND),
                display_order=int(r["display_order"] or 0),
                source_time_ms=r["source_time_ms"],
                annotation_json=r["annotation_json"] or "",
            )
            for r in rows
        ]
        return media_by_role(items)

    def segments_for(self, lineup_id: str) -> list[Segment]:
        rows = self.db.query(
            "SELECT * FROM clip_segments WHERE lineup_id=? ORDER BY order_index",
            (lineup_id,),
        )
        return [
            Segment(
                start_ms=int(r["start_ms"]),
                end_ms=int(r["end_ms"]),
                phase=PhaseLabel.parse(r["phase_label"], PhaseLabel.KEEP),
            )
            for r in rows
        ]

    def tags_for(self, lineup_id: str) -> list[str]:
        rows = self.db.query(
            """
            SELECT t.name FROM lineup_tags lt JOIN tags t ON t.id=lt.tag_id
            WHERE lt.lineup_id=? ORDER BY t.name
            """,
            (lineup_id,),
        )
        return [r["name"] for r in rows]

    def count(self) -> int:
        row = self.db.query_one("SELECT COUNT(*) AS n FROM lineups")
        return int(row["n"]) if row else 0

    # -------------------------------------------------------------- 内部
    def _write_media(self, conn, lineup_id: str, media: Iterable[LineupMedia]) -> None:
        rows = [
            (
                lineup_id,
                m.asset_id,
                m.role.value,
                m.display_order,
                m.source_time_ms,
                m.annotation_json or "",
            )
            for m in media
        ]
        if rows:
            conn.executemany(
                """
                INSERT OR REPLACE INTO lineup_media(lineup_id, asset_id, role, display_order,
                                                    source_time_ms, annotation_json)
                VALUES(?,?,?,?,?,?)
                """,
                rows,
            )

    def _write_segments(self, conn, lineup_id: str, segments: Iterable[Segment]) -> None:
        rows = [
            (lineup_id, index, s.start_ms, s.end_ms, s.phase.value)
            for index, s in enumerate(segments)
        ]
        if rows:
            # source_asset_id 先留空（NULL），由 clip_service 在渲染时回填真实源资产；
            # 空字符串会破坏外键检查，因此显式写 NULL 而不是 ""。
            conn.executemany(
                """
                INSERT INTO clip_segments(lineup_id, order_index, source_asset_id, start_ms, end_ms, phase_label)
                VALUES(?,?,NULL,?,?,?)
                """,
                rows,
            )

    def _write_tags(self, conn, lineup_id: str, tags: Sequence[str]) -> None:
        for tag in {t.strip() for t in tags if t and t.strip()}:
            conn.execute("INSERT OR IGNORE INTO tags(name) VALUES(?)", (tag,))
            row = conn.execute("SELECT id FROM tags WHERE name=?", (tag,)).fetchone()
            if row:
                conn.execute(
                    "INSERT OR IGNORE INTO lineup_tags(lineup_id, tag_id) VALUES(?,?)",
                    (lineup_id, row["id"]),
                )

    @staticmethod
    def _row(row) -> Lineup:
        return Lineup(
            id=row["id"],
            map_id=row["map_id"],
            name=row["name"],
            grenade_type=GrenadeType.parse(row["grenade_type"], GrenadeType.SMOKE),
            side=Side.parse(row["side"], Side.T),
            start_area_id=row["start_area_id"],
            target_area_id=row["target_area_id"],
            throw_method=ThrowMethod.parse(row["throw_method"], ThrowMethod.UNKNOWN),
            instructions=row["instructions"] or "",
            xyz_json=row["xyz_json"],
            angles_json=row["angles_json"],
            landing_json=row["landing_json"],
            verified_at=row["verified_at"],
            map_revision=row["map_revision"],
            review_status=ReviewStatus.parse(row["review_status"], ReviewStatus.DRAFT),
            verification_status=VerificationStatus.parse(
                row["verification_status"], VerificationStatus.UNVERIFIED
            ),
            source_id=row["source_id"],
            source_start_ms=row["source_start_ms"],
            favorite=bool(row["favorite"]),
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            aliases=row["aliases"] or "",
            preferred=bool(row["preferred"]),
            pipeline_status=row["pipeline_status"] or "draft",
            map_resource_version=row["map_resource_version"] or "",
            failure_reason=row["failure_reason"] or "",
            map_name=row["map_game_name"],
            map_display=row["map_display_name"],
            start_area=row["start_area_label"] or "",
            target_area=row["target_area_label"] or "",
            source_url=row["source_url"],
            source_title=row["source_title"] or "",
        )


# ---------------------------------------------------------------------------
# 任务
# ---------------------------------------------------------------------------
class JobRepository:
    def __init__(self, db: Database) -> None:
        self.db = db

    def create(self, kind: str, input_json: str, *, job_id: str | None = None) -> JobRecord:
        job_id = job_id or new_id("job_")
        now = utc_now()
        self.db.execute(
            """
            INSERT INTO jobs(id, kind, input_json, state, progress, attempts, created_at, updated_at)
            VALUES(?,?,?,?,0,0,?,?)
            """,
            (job_id, kind, input_json, JobState.QUEUED.value, now, now),
        )
        record = self.get(job_id)
        assert record is not None
        return record

    def get(self, job_id: str) -> JobRecord | None:
        row = self.db.query_one("SELECT * FROM jobs WHERE id=?", (job_id,))
        return self._row(row) if row else None

    def update(
        self,
        job_id: str,
        *,
        state: JobState | None = None,
        progress: float | None = None,
        attempts: int | None = None,
        error_code: str | None = None,
        error_message: str | None = None,
    ) -> None:
        sets: list[str] = ["updated_at=?"]
        params: list[Any] = [utc_now()]
        if state is not None:
            sets.append("state=?")
            params.append(state.value)
        if progress is not None:
            sets.append("progress=?")
            params.append(max(0.0, min(1.0, float(progress))))
        if attempts is not None:
            sets.append("attempts=?")
            params.append(int(attempts))
        if error_code is not None:
            sets.append("error_code=?")
            params.append(error_code)
        if error_message is not None:
            sets.append("error_message=?")
            params.append(error_message)
        params.append(job_id)
        self.db.execute(f"UPDATE jobs SET {', '.join(sets)} WHERE id=?", params)

    def recent(self, limit: int = 50) -> list[JobRecord]:
        rows = self.db.query("SELECT * FROM jobs ORDER BY created_at DESC LIMIT ?", (limit,))
        return [self._row(r) for r in rows]

    def unfinished(self) -> list[JobRecord]:
        terminal = (JobState.COMPLETED.value, JobState.FAILED.value, JobState.CANCELLED.value)
        rows = self.db.query(
            "SELECT * FROM jobs WHERE state NOT IN (?,?,?) ORDER BY created_at",
            terminal,
        )
        return [self._row(r) for r in rows]

    def prune(self, keep: int = 200) -> int:
        row = self.db.query_one("SELECT COUNT(*) AS n FROM jobs")
        total = int(row["n"]) if row else 0
        if total <= keep:
            return 0
        self.db.execute(
            """
            DELETE FROM jobs WHERE id IN (
                SELECT id FROM jobs ORDER BY created_at DESC LIMIT -1 OFFSET ?
            )
            """,
            (keep,),
        )
        return total - keep

    @staticmethod
    def _row(row) -> JobRecord:
        return JobRecord(
            id=row["id"],
            kind=row["kind"],
            input_json=row["input_json"],
            state=row["state"],
            progress=float(row["progress"] or 0),
            attempts=int(row["attempts"] or 0),
            error_code=row["error_code"],
            error_message=row["error_message"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )


# ---------------------------------------------------------------------------
# 练习 / 复习
# ---------------------------------------------------------------------------
class PracticeRepository:
    def __init__(self, db: Database) -> None:
        self.db = db

    def add(self, event: PracticeEvent) -> int:
        with self.db.transaction() as conn:
            cur = conn.execute(
                """
                INSERT INTO practice_events(lineup_id, practiced_at, hints_used, success, user_rating, notes)
                VALUES(?,?,?,?,?,?)
                """,
                (
                    event.lineup_id,
                    event.practiced_at or utc_now(),
                    event.hints_used,
                    1 if event.success else 0,
                    int(event.user_rating),
                    event.notes,
                ),
            )
            return int(cur.lastrowid or 0)

    def for_lineup(self, lineup_id: str, limit: int = 50) -> list[PracticeEvent]:
        rows = self.db.query(
            "SELECT * FROM practice_events WHERE lineup_id=? ORDER BY practiced_at DESC, id DESC LIMIT ?",
            (lineup_id, limit),
        )
        return [self._row(r) for r in rows]

    def recent(self, limit: int = 100) -> list[PracticeEvent]:
        rows = self.db.query(
            "SELECT * FROM practice_events ORDER BY practiced_at DESC, id DESC LIMIT ?", (limit,)
        )
        return [self._row(r) for r in rows]

    def images_by_map(self, map_id: int) -> dict[str, list[str]]:
        """卡片列表不装配媒体，用一次查询批量取出缩略图候选。"""
        rows = self.db.query(
            """
            SELECT m.lineup_id, a.relative_path
            FROM lineup_media m JOIN assets a ON a.id=m.asset_id
            JOIN lineups l ON l.id=m.lineup_id
            WHERE l.map_id=? AND a.kind='image'
            ORDER BY CASE m.role WHEN 'stand' THEN 0 WHEN 'aim' THEN 1 ELSE 2 END, m.display_order
            """, (map_id,),
        )
        paths: dict[str, list[str]] = {}
        for row in rows:
            paths.setdefault(row["lineup_id"], []).append(row["relative_path"])
        return paths

    def recent_by_map(self, map_id: int) -> dict[str, list[bool]]:
        """同秒连续记录用自增 id 排序，每张卡仅取最后五次结果。"""
        rows = self.db.query(
            """
            SELECT lineup_id, success FROM (
                SELECT e.lineup_id, e.success, ROW_NUMBER() OVER (
                    PARTITION BY e.lineup_id ORDER BY e.practiced_at DESC, e.id DESC
                ) AS seq
                FROM practice_events e JOIN lineups l ON l.id=e.lineup_id WHERE l.map_id=?
            ) WHERE seq<=5 ORDER BY lineup_id, seq DESC
            """, (map_id,),
        )
        results: dict[str, list[bool]] = {}
        for row in rows:
            results.setdefault(row["lineup_id"], []).append(bool(row["success"]))
        return results

    def success_rate(self, lineup_id: str) -> tuple[int, int]:
        row = self.db.query_one(
            """
            SELECT COUNT(*) AS total, COALESCE(SUM(success),0) AS ok
            FROM practice_events WHERE lineup_id=?
            """,
            (lineup_id,),
        )
        if not row:
            return 0, 0
        return int(row["ok"]), int(row["total"])

    @staticmethod
    def _row(row) -> PracticeEvent:
        return PracticeEvent(
            id=int(row["id"]),
            lineup_id=row["lineup_id"],
            practiced_at=row["practiced_at"],
            hints_used=row["hints_used"],
            success=bool(row["success"]),
            user_rating=int(row["user_rating"] or 0),
            notes=row["notes"] or "",
        )


class ReviewRepository:
    def __init__(self, db: Database) -> None:
        self.db = db

    def upsert(self, schedule: ReviewSchedule) -> None:
        self.db.execute(
            """
            INSERT INTO review_schedule(lineup_id, mastery, next_due, interval_days, updated_at)
            VALUES(?,?,?,?,?)
            ON CONFLICT(lineup_id) DO UPDATE SET
                mastery=excluded.mastery, next_due=excluded.next_due,
                interval_days=excluded.interval_days, updated_at=excluded.updated_at
            """,
            (
                schedule.lineup_id,
                schedule.mastery,
                schedule.next_due,
                schedule.interval_days,
                schedule.updated_at or utc_now(),
            ),
        )

    def get(self, lineup_id: str) -> ReviewSchedule | None:
        row = self.db.query_one("SELECT * FROM review_schedule WHERE lineup_id=?", (lineup_id,))
        return self._row(row) if row else None

    def due(self, now_iso: str | None = None, limit: int = 100) -> list[ReviewSchedule]:
        now_iso = now_iso or utc_now()
        rows = self.db.query(
            """
            SELECT * FROM review_schedule WHERE next_due != '' AND next_due <= ?
            ORDER BY next_due LIMIT ?
            """,
            (now_iso, limit),
        )
        return [self._row(r) for r in rows]

    def all(self) -> list[ReviewSchedule]:
        rows = self.db.query("SELECT * FROM review_schedule ORDER BY next_due")
        return [self._row(r) for r in rows]

    @staticmethod
    def _row(row) -> ReviewSchedule:
        return ReviewSchedule(
            lineup_id=row["lineup_id"],
            mastery=int(row["mastery"] or 0),
            next_due=row["next_due"] or "",
            interval_days=int(row["interval_days"] or 0),
            updated_at=row["updated_at"] or "",
        )


# ---------------------------------------------------------------------------
# 标签 / 设置 / 集合
# ---------------------------------------------------------------------------
class TagRepository:
    def __init__(self, db: Database) -> None:
        self.db = db

    def all_names(self) -> list[str]:
        return [r["name"] for r in self.db.query("SELECT name FROM tags ORDER BY name")]


class SettingsRepository:
    def __init__(self, db: Database) -> None:
        self.db = db

    def get(self, key: str, default: str = "") -> str:
        row = self.db.query_one("SELECT value FROM settings WHERE key=?", (key,))
        return row["value"] if row else default

    def set(self, key: str, value: str) -> None:
        self.db.execute(
            "INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value),
        )

    def delete(self, key: str) -> None:
        self.db.execute("DELETE FROM settings WHERE key=?", (key,))

    def all(self) -> dict[str, str]:
        return {r["key"]: r["value"] for r in self.db.query("SELECT key,value FROM settings")}


class CollectionRepository:
    def __init__(self, db: Database) -> None:
        self.db = db

    def create(self, name: str, description: str = "") -> str:
        cid = new_id("col_")
        self.db.execute(
            "INSERT INTO collections(id,name,description,created_at) VALUES(?,?,?,?)",
            (cid, name.strip(), description, utc_now()),
        )
        return cid

    def list_all(self) -> list[dict[str, Any]]:
        rows = self.db.query(
            """
            SELECT c.*, COUNT(ci.lineup_id) AS n FROM collections c
            LEFT JOIN collection_items ci ON ci.collection_id=c.id
            GROUP BY c.id ORDER BY c.created_at DESC
            """
        )
        return [dict(r) for r in rows]

    def add_item(self, collection_id: str, lineup_id: str) -> None:
        self.db.execute(
            "INSERT OR IGNORE INTO collection_items(collection_id,lineup_id,added_at) VALUES(?,?,?)",
            (collection_id, lineup_id, utc_now()),
        )

    def items(self, collection_id: str) -> list[str]:
        rows = self.db.query(
            "SELECT lineup_id FROM collection_items WHERE collection_id=?", (collection_id,)
        )
        return [r["lineup_id"] for r in rows]
