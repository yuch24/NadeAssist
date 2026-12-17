"""存储层测试：迁移、外键、资产去重、路径穿越防护。"""

from __future__ import annotations

from pathlib import Path

import pytest

from app.domain.enums import GrenadeType, Side
from app.domain.errors import InvalidInputError
from app.domain.models import LineupDraft
from app.storage.db import Database
from app.storage.migrations import LATEST_VERSION
from app.storage.paths import resolve_relative, safe_filename


def test_migrate_sets_latest_version(tmp_path: Path) -> None:
    db = Database(tmp_path / "t.db")
    version = db.migrate()
    assert version == LATEST_VERSION
    assert db.current_version() == LATEST_VERSION
    assert db.integrity_check() == "ok"
    db.close()


def test_migrate_is_idempotent(tmp_path: Path) -> None:
    db = Database(tmp_path / "t.db")
    db.migrate()
    db.migrate()
    assert db.current_version() == LATEST_VERSION
    db.close()


def test_seed_maps_and_areas(ctx) -> None:
    maps = ctx.maps.list_maps()
    assert len(maps) >= 5
    mirage = ctx.maps.find_by_name("de_mirage")
    assert mirage is not None
    assert mirage.display_name == "荒漠迷城"
    assert "米垃圾" in mirage.aliases
    areas = ctx.maps.areas(mirage.id)
    assert any(a.label == "窗口" for a in areas)
    window = next(a for a in areas if a.label == "窗口")
    assert "VIP" in window.alias_list


def test_lineup_create_and_relations(ctx) -> None:
    mirage = ctx.maps.find_by_name("de_mirage")
    assert mirage is not None
    window = next(a for a in ctx.maps.areas(mirage.id) if a.label == "窗口")
    draft = LineupDraft(
        map_id=mirage.id,
        name="测试烟",
        grenade_type=GrenadeType.SMOKE,
        side=Side.T,
        target_area_id=window.id,
        tags=["测试", "窗口"],
    )
    lineup_id = ctx.lineups.create(draft)
    loaded = ctx.lineups.get(lineup_id)
    assert loaded is not None
    assert loaded.name == "测试烟"
    assert loaded.tags == ["测试", "窗口"]
    assert loaded.map_name == "de_mirage"
    assert loaded.verification_status.value == "unverified"


def test_favorite_and_verify(ctx) -> None:
    mirage = ctx.maps.find_by_name("de_mirage")
    lineup_id = ctx.lineups.create(LineupDraft(map_id=mirage.id, name="收藏测试"))
    ctx.lineups.set_favorite(lineup_id, True)
    ctx.lineups.mark_verified(lineup_id, map_revision="1.0.0")
    loaded = ctx.lineups.get(lineup_id)
    assert loaded.favorite is True
    assert loaded.verification_status.value == "verified"
    assert loaded.verified_at


def test_asset_sha_dedup(ctx, sample_video) -> None:
    from app.services.import_service import MediaImportService

    service = MediaImportService(ctx)
    asset1, source1 = service.import_local(sample_video)
    asset2, source2 = service.import_local(sample_video)
    assert asset1.id == asset2.id, "相同文件应 SHA-256 去重"
    assert asset1.sha256 == asset2.sha256
    assert source1.id == source2.id
    assert ctx.assets.absolute(asset1.relative_path).exists()


def test_safe_filename_rejects_traversal() -> None:
    assert "/" not in safe_filename("../../etc/passwd")
    assert "\\" not in safe_filename("C:\\windows\\system32\\cmd.exe")
    assert safe_filename("CON").startswith("_")
    assert safe_filename("   ") == "file"


def test_resolve_relative_blocks_escape(tmp_path: Path) -> None:
    root = tmp_path / "assets"
    root.mkdir()
    assert resolve_relative(root, "video/a.mp4").name == "a.mp4"
    with pytest.raises(InvalidInputError):
        resolve_relative(root, "../secret.txt")
    with pytest.raises(InvalidInputError):
        resolve_relative(root, "C:/windows/win.ini")
    with pytest.raises(InvalidInputError):
        resolve_relative(root, "")


def test_upgrade_v4_keeps_existing_clips_and_edits(tmp_path: Path) -> None:
    from app.storage.migrations import MIGRATIONS
    from app.storage.repositories import AssetRepository
    from app.storage.workspace import WorkspaceRepository
    from app.version import SCHEMA_VERSION
    db = Database(tmp_path / "v4.db")
    with db.transaction() as conn:
        for migration in MIGRATIONS[:4]:
            for statement in migration.statements:
                conn.execute(statement)
            conn.execute("INSERT INTO schema_migrations VALUES(?,?,'old')", (migration.version, migration.name))
        conn.execute("INSERT INTO maps(id,game_name,display_name) VALUES(1,'map','地图')")
        conn.execute("INSERT INTO lineups(id,map_id,name,created_at,updated_at) VALUES('a',1,'卡片','x','x')")
        conn.execute("INSERT INTO assets(id,kind,relative_path,sha256,created_at) "
                     "VALUES('src','video','video/src.mp4','sha','x')")
        conn.execute("INSERT INTO workbench_drafts VALUES('src','{}','x')")
        conn.execute("INSERT INTO clip_segments(lineup_id,order_index,source_asset_id,start_ms,end_ms) "
                     "VALUES('a',0,'src',200,1800)")
    assert db.migrate() == LATEST_VERSION == SCHEMA_VERSION
    assert WorkspaceRepository(db).latest_asset() == "src"
    assert AssetRepository(db).get("src").relative_path == "video/src.mp4"
    assert db.query_one("SELECT start_ms FROM clip_segments WHERE lineup_id='a'")["start_ms"] == 200
    assert db.integrity_check() == "ok" and list(db.backup_dir.glob("*pre_migrate_v5.db"))
    db.close()
