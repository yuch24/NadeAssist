"""SQLite schema 迁移定义。

约定：
* 迁移只追加，不修改已发布的迁移（版本号一经写入即冻结）。
* 每条迁移在一个事务里执行，失败回滚并抛出，避免留下半个 schema。
* 迁移前自动备份数据库文件（由 ``db.connect`` 负责）。
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Migration:
    version: int
    name: str
    statements: tuple[str, ...]


V1_STATEMENTS: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS maps (
        id INTEGER PRIMARY KEY,
        game_name TEXT NOT NULL UNIQUE,
        display_name TEXT NOT NULL,
        aliases TEXT NOT NULL DEFAULT '',
        radar_asset_id TEXT,
        radar_transform TEXT,
        map_revision TEXT,
        floor_count INTEGER NOT NULL DEFAULT 1
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS areas (
        id INTEGER PRIMARY KEY,
        map_id INTEGER NOT NULL REFERENCES maps(id) ON DELETE CASCADE,
        label TEXT NOT NULL,
        aliases TEXT NOT NULL DEFAULT '',
        floor INTEGER NOT NULL DEFAULT 0,
        polygon_json TEXT,
        UNIQUE(map_id, label)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS sources (
        id TEXT PRIMARY KEY,
        platform TEXT NOT NULL,
        canonical_url TEXT,
        external_id TEXT,
        part_id TEXT,
        creator TEXT NOT NULL DEFAULT '',
        title TEXT NOT NULL DEFAULT '',
        duration_ms INTEGER,
        rights_status TEXT NOT NULL DEFAULT 'pending',
        rights_note TEXT NOT NULL DEFAULT '',
        imported_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS assets (
        id TEXT PRIMARY KEY,
        kind TEXT NOT NULL,
        relative_path TEXT NOT NULL,
        sha256 TEXT NOT NULL,
        bytes INTEGER NOT NULL DEFAULT 0,
        width INTEGER,
        height INTEGER,
        duration_ms INTEGER,
        source_id TEXT REFERENCES sources(id) ON DELETE SET NULL,
        source_start_ms INTEGER,
        created_at TEXT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_assets_sha ON assets(sha256)",
    "CREATE INDEX IF NOT EXISTS idx_assets_source ON assets(source_id)",
    """
    CREATE TABLE IF NOT EXISTS lineups (
        id TEXT PRIMARY KEY,
        map_id INTEGER NOT NULL REFERENCES maps(id) ON DELETE RESTRICT,
        side TEXT NOT NULL DEFAULT 't',
        grenade_type TEXT NOT NULL DEFAULT 'smoke',
        start_area_id INTEGER REFERENCES areas(id) ON DELETE SET NULL,
        target_area_id INTEGER REFERENCES areas(id) ON DELETE SET NULL,
        name TEXT NOT NULL,
        throw_method TEXT NOT NULL DEFAULT 'unknown',
        instructions TEXT NOT NULL DEFAULT '',
        xyz_json TEXT,
        angles_json TEXT,
        landing_json TEXT,
        verified_at TEXT,
        map_revision TEXT,
        review_status TEXT NOT NULL DEFAULT 'draft',
        verification_status TEXT NOT NULL DEFAULT 'unverified',
        source_id TEXT REFERENCES sources(id) ON DELETE SET NULL,
        source_start_ms INTEGER,
        favorite INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_lineups_map ON lineups(map_id)",
    "CREATE INDEX IF NOT EXISTS idx_lineups_status ON lineups(review_status, verification_status)",
    """
    CREATE TABLE IF NOT EXISTS lineup_media (
        lineup_id TEXT NOT NULL REFERENCES lineups(id) ON DELETE CASCADE,
        asset_id TEXT NOT NULL REFERENCES assets(id) ON DELETE CASCADE,
        role TEXT NOT NULL,
        display_order INTEGER NOT NULL DEFAULT 0,
        source_time_ms INTEGER,
        PRIMARY KEY (lineup_id, asset_id, role)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS clip_segments (
        id INTEGER PRIMARY KEY,
        lineup_id TEXT REFERENCES lineups(id) ON DELETE CASCADE,
        order_index INTEGER NOT NULL,
        source_asset_id TEXT REFERENCES assets(id) ON DELETE CASCADE,
        start_ms INTEGER NOT NULL,
        end_ms INTEGER NOT NULL,
        phase_label TEXT NOT NULL DEFAULT 'keep'
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_segments_lineup ON clip_segments(lineup_id, order_index)",
    """
    CREATE TABLE IF NOT EXISTS annotations (
        id INTEGER PRIMARY KEY,
        lineup_id TEXT REFERENCES lineups(id) ON DELETE CASCADE,
        format_version TEXT NOT NULL,
        source TEXT NOT NULL DEFAULT 'manual',
        nodes_json TEXT NOT NULL,
        validation_status TEXT NOT NULL DEFAULT 'unvalidated',
        payload_json TEXT
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS collections (
        id TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        description TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS collection_items (
        collection_id TEXT NOT NULL REFERENCES collections(id) ON DELETE CASCADE,
        lineup_id TEXT NOT NULL REFERENCES lineups(id) ON DELETE CASCADE,
        added_at TEXT NOT NULL,
        PRIMARY KEY (collection_id, lineup_id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS jobs (
        id TEXT PRIMARY KEY,
        kind TEXT NOT NULL,
        input_json TEXT NOT NULL DEFAULT '{}',
        state TEXT NOT NULL,
        progress REAL NOT NULL DEFAULT 0,
        attempts INTEGER NOT NULL DEFAULT 0,
        error_code TEXT,
        error_message TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_jobs_state ON jobs(state, updated_at)",
    """
    CREATE TABLE IF NOT EXISTS practice_events (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        lineup_id TEXT NOT NULL REFERENCES lineups(id) ON DELETE CASCADE,
        practiced_at TEXT NOT NULL,
        hints_used TEXT NOT NULL DEFAULT 'full',
        success INTEGER NOT NULL DEFAULT 0,
        user_rating INTEGER NOT NULL DEFAULT 0,
        notes TEXT NOT NULL DEFAULT ''
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_practice_lineup ON practice_events(lineup_id, practiced_at)",
    """
    CREATE TABLE IF NOT EXISTS review_schedule (
        lineup_id TEXT PRIMARY KEY REFERENCES lineups(id) ON DELETE CASCADE,
        mastery INTEGER NOT NULL DEFAULT 0,
        next_due TEXT NOT NULL DEFAULT '',
        interval_days INTEGER NOT NULL DEFAULT 0,
        updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS tags (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL UNIQUE
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS lineup_tags (
        lineup_id TEXT NOT NULL REFERENCES lineups(id) ON DELETE CASCADE,
        tag_id INTEGER NOT NULL REFERENCES tags(id) ON DELETE CASCADE,
        PRIMARY KEY (lineup_id, tag_id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS settings (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS schema_migrations (
        version INTEGER PRIMARY KEY,
        name TEXT NOT NULL,
        applied_at TEXT NOT NULL
    )
    """,
)


V3_STATEMENTS: tuple[str, ...] = (
    # 地图资源（图标 / 雷达底图 / 缩略图 / overview 参数）与版本记录。
    # 资源本体存在数据目录的 mapcache 下，这里只记录引用与来源，避免把游戏素材塞进数据库。
    """
    CREATE TABLE IF NOT EXISTS map_media (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        map_id INTEGER NOT NULL REFERENCES maps(id) ON DELETE CASCADE,
        role TEXT NOT NULL,
        section TEXT NOT NULL DEFAULT 'default',
        relative_path TEXT NOT NULL,
        sha256 TEXT NOT NULL DEFAULT '',
        width INTEGER NOT NULL DEFAULT 0,
        height INTEGER NOT NULL DEFAULT 0,
        source TEXT NOT NULL DEFAULT '',
        source_url TEXT NOT NULL DEFAULT '',
        resource_version TEXT NOT NULL DEFAULT '',
        fetched_at TEXT NOT NULL
    )
    """,
    "CREATE UNIQUE INDEX IF NOT EXISTS idx_map_media_unique ON map_media(map_id, role, section)",
    """
    CREATE TABLE IF NOT EXISTS map_resources (
        map_id INTEGER PRIMARY KEY REFERENCES maps(id) ON DELETE CASCADE,
        status TEXT NOT NULL DEFAULT 'missing',
        resource_version TEXT NOT NULL DEFAULT '',
        source TEXT NOT NULL DEFAULT '',
        license_note TEXT NOT NULL DEFAULT '',
        radar_info_json TEXT,
        updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS map_resource_index (
        cache_key TEXT PRIMARY KEY,
        url TEXT NOT NULL DEFAULT '',
        payload_json TEXT NOT NULL,
        fetched_at TEXT NOT NULL
    )
    """,
    # 手工二维标记补充楼层与资源版本；坐标仍是归一化图像坐标，不伪造世界坐标。
    "ALTER TABLE map_marks ADD COLUMN section TEXT NOT NULL DEFAULT 'default'",
    "ALTER TABLE map_marks ADD COLUMN source TEXT NOT NULL DEFAULT 'manual'",
    "ALTER TABLE map_marks ADD COLUMN resource_version TEXT NOT NULL DEFAULT ''",
    "ALTER TABLE map_marks ADD COLUMN updated_at TEXT NOT NULL DEFAULT ''",
    # 界面状态：上次浏览的地图、视图模式、分栏比例。
    """
    CREATE TABLE IF NOT EXISTS ui_state (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL
    )
    """,
)


V4_STATEMENTS: tuple[str, ...] = (
    # 统一道具模型：别名、首选方案、处理状态、地图资源版本、失败原因
    "ALTER TABLE lineups ADD COLUMN aliases TEXT NOT NULL DEFAULT ''",
    "ALTER TABLE lineups ADD COLUMN preferred INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE lineups ADD COLUMN pipeline_status TEXT NOT NULL DEFAULT 'draft'",
    "ALTER TABLE lineups ADD COLUMN map_resource_version TEXT NOT NULL DEFAULT ''",
    "ALTER TABLE lineups ADD COLUMN failure_reason TEXT NOT NULL DEFAULT ''",
    # 关键图片的独立标注数据（JSON）与合成预览图（资产 id 记在 JSON 里）
    "ALTER TABLE lineup_media ADD COLUMN annotation_json TEXT NOT NULL DEFAULT ''",
    "CREATE INDEX IF NOT EXISTS idx_lineups_target ON lineups(map_id, target_area_id)",
    "CREATE INDEX IF NOT EXISTS idx_lineups_start ON lineups(map_id, start_area_id)",
    # 2D 标记：楼层直接存 section，另记录来源版本；补一个按地图的查询索引
    "CREATE INDEX IF NOT EXISTS idx_marks_lineup ON map_marks(lineup_id)",
)


MIGRATIONS: tuple[Migration, ...] = (
    Migration(version=1, name="initial_schema", statements=V1_STATEMENTS),
    Migration(version=2, name="map_marks_and_workbench_drafts", statements=(
        "CREATE TABLE map_marks (lineup_id TEXT NOT NULL REFERENCES lineups(id) ON DELETE CASCADE, role TEXT NOT NULL CHECK(role IN ('start','target')), x REAL NOT NULL CHECK(x BETWEEN 0 AND 1), y REAL NOT NULL CHECK(y BETWEEN 0 AND 1), PRIMARY KEY(lineup_id,role))",
        "CREATE TABLE workbench_drafts (asset_id TEXT PRIMARY KEY REFERENCES assets(id) ON DELETE CASCADE, payload_json TEXT NOT NULL, updated_at TEXT NOT NULL)",
        "CREATE TABLE map_licenses (map_id INTEGER PRIMARY KEY REFERENCES maps(id), license_note TEXT NOT NULL)",
    )),
    Migration(version=3, name="map_resources_and_ui_state", statements=V3_STATEMENTS),
    Migration(version=4, name="unified_lineup_model", statements=V4_STATEMENTS),
    # 保留原素材 ID，避免级联删除剪辑区间。重新导入相同内容时可恢复关联。
    Migration(version=5, name="released_originals", statements=(
        "ALTER TABLE assets ADD COLUMN released INTEGER NOT NULL DEFAULT 0 CHECK(released IN (0,1))",
    )),
)

LATEST_VERSION = max(m.version for m in MIGRATIONS)
