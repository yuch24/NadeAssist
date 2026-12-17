"""V1.2 回归：地图资源管理、坐标换算、多层楼、道具库重构。

不依赖网络：用本地生成的图片 + 合成 overview 文本模拟「从本机 CS2 导入」，
另外用合成的 overview 参数校验世界坐标 ↔ 像素换算。
"""

from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from app.domain.errors import InvalidInputError, NotFoundError  # noqa: E402
from app.domain.models import LineupDraft  # noqa: E402
from app.game.map_resources import MapResourceManager, section_from_filename  # noqa: E402
from app.game.radar_geometry import parse_overview_kv, parse_radar_info  # noqa: E402
from app.services.map_resource_service import MapResourceService  # noqa: E402
from app.storage.db import Database  # noqa: E402
from app.storage.migrations import MIGRATIONS, V1_STATEMENTS  # noqa: E402
from app.ui.theme import apply_theme  # noqa: E402

MIRAGE_OVERVIEW = '''
"de_mirage"
{
	"material"	"overviews/de_mirage"
	"pos_x"		"-2500"
	"pos_y"		"2000"
	"scale"		"5.00"
	"rotate"	"0"
	"zoom"		"0"
	"CTSpawn_x"	"0.32"
	"CTSpawn_y"	"0.67"
	"TSpawn_x"	"0.81"
	"TSpawn_y"	"0.34"
	"bombA_x"	"0.51"
	"bombA_y"	"0.79"
	"bombB_x"	"0.21"
	"bombB_y"	"0.32"
}
'''

NUKE_OVERVIEW = '''
"de_nuke"
{
	"pos_x"		"-3000"
	"pos_y"		"3000"
	"scale"		"7"
	"verticalsections"
	{
		"default"
		{
			"AltitudeMax"	"10000"
			"AltitudeMin"	"-600"
		}
		"lower"
		{
			"AltitudeMax"	"-600"
			"AltitudeMin"	"-10000"
		}
	}
}
'''


# ---------------------------------------------------------------------------
# 几何与解析
# ---------------------------------------------------------------------------
def test_parse_overview_and_sections() -> None:
    info = parse_radar_info("de_mirage", MIRAGE_OVERVIEW)
    assert info.pos_x == -2500 and info.pos_y == 2000 and info.scale == 5
    assert info.spawns["tspawn"] == (0.81, 0.34)
    assert info.multi_floor is False
    nuke = parse_radar_info("de_nuke", NUKE_OVERVIEW)
    assert nuke.multi_floor is True
    assert [s.key for s in nuke.sections] == ["default", "lower"]
    assert nuke.section_for_altitude(-200) == "default"
    assert nuke.section_for_altitude(-2000) == "lower"
    assert nuke.section_label("lower") == "地下"


def test_world_to_pixel_matches_overview_landmarks() -> None:
    """用合成 overview 里的地标坐标反算，像素位置必须落在对应区域。"""
    info = parse_radar_info("de_mirage", MIRAGE_OVERVIEW)
    transform = info.transform(image_size=1024)
    for key, expected in (
        ("tspawn", (0.81 * 1024, 0.34 * 1024)),
        ("ctspawn", (0.32 * 1024, 0.67 * 1024)),
        ("bomba", (0.51 * 1024, 0.79 * 1024)),
        ("bombb", (0.21 * 1024, 0.32 * 1024)),
    ):
        nx, ny = info.spawns[key]
        world = transform.norm_to_world(nx, ny)
        px, py = transform.world_to_pixel(*world)
        assert abs(px - expected[0]) < 1.0, key
        assert abs(py - expected[1]) < 1.0, key


def test_transform_roundtrip_and_bounds() -> None:
    info = parse_radar_info("de_mirage", MIRAGE_OVERVIEW)
    transform = info.transform(image_size=2048)
    px, py = transform.world_to_pixel(-1000, 500)
    x, y = transform.pixel_to_world(px, py)
    assert abs(x + 1000) < 0.01 and abs(y - 500) < 0.01
    assert transform.in_bounds(px, py)
    assert not transform.in_bounds(-50, py, margin=0)


def test_section_from_filename() -> None:
    assert section_from_filename("de_nuke", "de_nuke_radar_psd.png") == "default"
    assert section_from_filename("de_nuke", "de_nuke_lower_radar_psd.png") == "lower"
    assert section_from_filename("de_train", "de_train_lower_radar_psd.png") == "lower"
    assert section_from_filename("de_vertigo", "de_vertigo_lower_radar_psd.png") == "lower"
    # v1 是同一层的备选版本，不是楼层
    assert section_from_filename("de_ancient", "de_ancient_v1_radar_psd.png") == "default"
    assert section_from_filename("de_boulder", "de_boulder_higher1_radar_tga.png") == "higher1"


def test_overview_kv_ignores_comments() -> None:
    data = parse_overview_kv('"pos_x" "-10" // 注释\n"scale" "2"\n')
    assert data == {"pos_x": "-10", "scale": "2"}


# ---------------------------------------------------------------------------
# 迁移
# ---------------------------------------------------------------------------
def test_migration_v3_tables_and_preserves_marks(tmp_path: Path) -> None:
    db = Database(tmp_path / "old.db")
    with db.transaction() as conn:
        for statement in V1_STATEMENTS:
            conn.execute(statement)
        conn.execute("INSERT INTO schema_migrations VALUES(1,'initial_schema','2026-01-01')")
        conn.execute("INSERT INTO schema_migrations VALUES(2,'v2','2026-01-02')")
        conn.execute("CREATE TABLE map_marks (lineup_id TEXT NOT NULL, role TEXT NOT NULL, x REAL NOT NULL, y REAL NOT NULL, PRIMARY KEY(lineup_id,role))")
        conn.execute("INSERT INTO maps(id,game_name,display_name) VALUES(1,'de_mirage','荒漠迷城')")
        conn.execute("INSERT INTO lineups(id,map_id,name,created_at,updated_at,favorite) VALUES('l1',1,'旧卡片','x','x',0)")
        conn.execute("INSERT INTO map_marks VALUES('l1','start',0.25,0.5)")
    assert db.migrate() == MIGRATIONS[-1].version == 5
    row = db.query_one("SELECT * FROM map_marks WHERE lineup_id='l1'")
    assert row["x"] == 0.25 and row["section"] == "default" and row["source"] == "manual"
    tables = {r["name"] for r in db.query("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"map_media", "map_resources", "map_resource_index", "ui_state"} <= tables
    assert db.integrity_check() == "ok"
    db.close()


# ---------------------------------------------------------------------------
# 资源管理器（本地导入，不联网）
# ---------------------------------------------------------------------------
def _make_png(path: Path, size: str = "1024x1024", color: str = "0x2a3340") -> None:
    from app.media.ffmpeg import detect_toolchain

    toolchain = detect_toolchain()
    toolchain.require()
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            toolchain.ffmpeg, "-hide_banner", "-nostdin", "-y", "-loglevel", "error",
            "-f", "lavfi", "-i", f"color=c={color}:s={size}:d=1",
            "-frames:v", "1", str(path),
        ],
        check=True,
        capture_output=True,
        timeout=60,
    )


@pytest.fixture()
def imported_map(ctx, tmp_path: Path):
    """在临时目录造一份「本机提取」的地图资源并导入。"""
    from tests.conftest import requires_ffmpeg  # noqa: F401  (标记语义说明)

    source = tmp_path / "extracted"
    _make_png(source / "icon.png", "512x512", "0x4aa3ff")
    _make_png(source / "radar_default.png", "1024x1024", "0x33403a")
    _make_png(source / "radar_lower.png", "1024x1024", "0x3a3330")
    (source / "radar_info.txt").write_text(MIRAGE_OVERVIEW, encoding="utf-8")
    service = MapResourceService(ctx)
    mirage = ctx.maps.find_by_name("de_mirage")
    result = service.import_local("de_mirage", source, note="单元测试生成图，非真实地图素材")
    return service, mirage, result


def test_import_local_records_versions_and_floors(ctx, imported_map) -> None:
    service, mirage, result = imported_map
    assert result.downloaded >= 4
    status = service.statuses()[0] if False else service.manager.status(mirage.id)
    assert status.icon is True
    assert set(status.radar_sections) == {"default", "lower"}
    assert status.version == "local"
    assert service.manager.icon_path(mirage.id) is not None
    assert service.manager.radar_path(mirage.id, "lower") is not None
    info = service.manager.radar_info("de_mirage")
    assert info is not None and info.scale == 5
    # manifest 记录来源与版权说明
    manifest = service.manager.map_dir("de_mirage") / "manifest.json"
    assert manifest.exists()
    text = manifest.read_text(encoding="utf-8")
    assert "Valve" in text and "resource_version" in text


def test_import_requires_license_note(ctx, tmp_path: Path) -> None:
    service = MapResourceService(ctx)
    source = tmp_path / "x"
    _make_png(source / "icon.png", "64x64")
    with pytest.raises(InvalidInputError):
        service.import_local("de_mirage", source, note="   ")


def test_import_rejects_empty_directory(ctx, tmp_path: Path) -> None:
    service = MapResourceService(ctx)
    empty = tmp_path / "empty"
    empty.mkdir()
    with pytest.raises(InvalidInputError):
        service.import_local("de_mirage", empty, note="测试")


def test_rescan_registers_from_manifest(ctx, imported_map) -> None:
    service, mirage, _ = imported_map
    # 模拟「数据库记录丢了但文件还在」
    ctx.map_res_repo.delete_map(mirage.id)
    assert service.manager.status(mirage.id).icon is False
    assert service.manager.rescan("de_mirage") > 0
    status = service.manager.status(mirage.id)
    assert status.icon is True and status.radar_sections


def test_clear_cache_keeps_lineups_and_marks(ctx, imported_map) -> None:
    service, mirage, _ = imported_map
    lineup_id = ctx.lineups.create(LineupDraft(map_id=mirage.id, name="清缓存测试"))
    service.set_manual_mark(mirage.id, lineup_id, "start", 0.3, 0.4)
    removed = service.clear(mirage.id)
    assert removed >= 4
    assert ctx.lineups.get(lineup_id) is not None
    assert len(service.marks(mirage.id)) == 1
    assert service.manager.status(mirage.id).icon is False


def test_manual_mark_version_tracking(ctx, imported_map) -> None:
    service, mirage, _ = imported_map
    lineup_id = ctx.lineups.create(LineupDraft(map_id=mirage.id, name="版本追踪"))
    service.set_manual_mark(mirage.id, lineup_id, "start", 0.2, 0.3, section="default")
    assert service.stale_mark_count(mirage.id) == 0
    # 换一版底图（版本变了）→ 标记需要复核
    ctx.map_res_repo.upsert_resource(
        __import__("app.storage.map_resources_repo", fromlist=["MapResourceRecord"]).MapResourceRecord(
            map_id=mirage.id, status="ready", resource_version="newver", source="test"
        )
    )
    assert service.stale_mark_count(mirage.id) == 1


def test_world_marker_uses_landing_for_target(ctx, imported_map) -> None:
    service, mirage, _ = imported_map
    import json

    lineup_id = ctx.lineups.create(LineupDraft(map_id=mirage.id, name="真实坐标"))
    ctx.lineups.set_coordinates(
        lineup_id,
        xyz=json.dumps({"x": -2500.0, "y": 2000.0, "z": 0.0}),
        angles=None,
        landing=json.dumps({"x": 2620.0, "y": -3120.0, "z": 0.0}),
    )
    start = service.world_marker(mirage.id, lineup_id, "start")
    target = service.world_marker(mirage.id, lineup_id, "target")
    assert start is not None and target is not None
    assert abs(start[0] - 0.0) < 0.01 and abs(start[1] - 0.0) < 0.01
    assert 0.9 < target[0] <= 1.0 and 0.9 < target[1] <= 1.0


def test_world_marker_absent_without_coordinates(ctx, imported_map) -> None:
    service, mirage, _ = imported_map
    lineup_id = ctx.lineups.create(LineupDraft(map_id=mirage.id, name="无坐标"))
    assert service.world_marker(mirage.id, lineup_id, "start") is None


def test_manager_rejects_unknown_map(ctx) -> None:
    manager: MapResourceManager = ctx.map_resources
    with pytest.raises(NotFoundError):
        manager.ensure("de_not_a_map")


# ---------------------------------------------------------------------------
# 界面
# ---------------------------------------------------------------------------
@pytest.fixture(scope="module")
def qt_app():
    app = QApplication.instance() or QApplication([])
    apply_theme(app)
    return app


def wait_until(predicate, timeout_ms: int = 4000) -> bool:
    end = time.monotonic() + timeout_ms / 1000
    while time.monotonic() < end:
        QApplication.processEvents()
        if predicate():
            return True
        time.sleep(0.02)
    return False


def test_library_has_icon_strip_and_no_map_combo(qt_app, ctx, imported_map) -> None:
    from app.ui.main_window import MainWindow

    service, mirage, _ = imported_map
    lineup_id = ctx.lineups.create(LineupDraft(map_id=mirage.id, name="条带测试"))
    window = MainWindow(ctx)
    window.show()
    page = window.library_page
    page.select_map(mirage.id)
    QApplication.processEvents()
    assert len(page._map_buttons) >= 5
    assert page._current_map_id == mirage.id
    assert page.map_title.text() == "荒漠迷城"
    # 下拉框已删除
    assert "map_combo" not in page.__dict__
    with pytest.raises(AttributeError):
        _ = page.map_combo
    # 当前地图的道具在列表里
    titles = [
        (page.cards.item(i).data(Qt.ItemDataRole.UserRole + 1) or {}).get("title", "")
        for i in range(page.cards.count())
    ]
    assert "条带测试" in titles
    window.close()


def test_library_view_toggle_persists(qt_app, ctx, imported_map) -> None:
    from app.ui.main_window import MainWindow

    service, mirage, _ = imported_map
    ctx.lineups.create(LineupDraft(map_id=mirage.id, name="视图测试"))
    window = MainWindow(ctx)
    page = window.library_page
    page.select_map(mirage.id)
    mode = page._view_mode
    page._toggle_view()
    QApplication.processEvents()
    assert page._view_mode != mode
    saved = ctx.map_res_repo.get_ui("library.view")
    assert saved == page._view_mode
    page._toggle_view()
    window.close()


def test_library_detail_replaces_list_and_back(qt_app, ctx, imported_map) -> None:
    from app.ui.main_window import MainWindow

    service, mirage, _ = imported_map
    lineup_id = ctx.lineups.create(LineupDraft(map_id=mirage.id, name="详情切换"))
    window = MainWindow(ctx)
    page = window.library_page
    page.select_map(mirage.id)
    page.select_lineup(lineup_id)
    QApplication.processEvents()
    assert page.result_stack.currentIndex() == 1
    assert page.detail_title.text() == "详情切换"
    page.show_list()
    assert page.result_stack.currentIndex() == 0
    window.close()


def test_library_floor_switching_updates_radar(qt_app, ctx, imported_map) -> None:
    from app.ui.main_window import MainWindow

    service, mirage, _ = imported_map
    window = MainWindow(ctx)
    page = window.library_page
    page.select_map(mirage.id)
    QApplication.processEvents()
    sections = page.radar.sections()
    assert "lower" in sections
    page._switch_floor("lower")
    QApplication.processEvents()
    assert page.radar.current_section() == "lower"
    page._switch_floor("default")
    assert page.radar.current_section() == "default"
    window.close()


def test_marker_click_opens_detail(qt_app, ctx, imported_map) -> None:
    from app.ui.main_window import MainWindow

    service, mirage, _ = imported_map
    lineup_id = ctx.lineups.create(LineupDraft(map_id=mirage.id, name="点标记"))
    service.set_manual_mark(mirage.id, lineup_id, "start", 0.4, 0.4)
    window = MainWindow(ctx)
    page = window.library_page
    page.select_map(mirage.id)
    QApplication.processEvents()
    markers = page.radar._marks
    assert markers and all(0 <= m["x"] <= 1 for m in markers)
    page._on_marker_clicked(lineup_id)
    QApplication.processEvents()
    assert page._current_id == lineup_id
    assert page.result_stack.currentIndex() == 1
    window.close()


def test_library_layout_at_1080p_and_2k(qt_app, ctx, imported_map) -> None:
    """1080P / 2K 下主界面不出现挤压或超出窗口。"""
    from app.ui.main_window import MainWindow

    service, mirage, _ = imported_map
    ctx.lineups.create(LineupDraft(map_id=mirage.id, name="分辨率测试"))
    window = MainWindow(ctx)
    window.show()
    page = window.library_page
    page.select_map(mirage.id)
    QApplication.processEvents()
    for width, height in ((1920, 1080), (2560, 1440)):
        window.resize(width, height)
        wait_until(lambda: page.radar.width() > 400, 2000)
        sizes = page.splitter.sizes()
        assert len(sizes) == 2 and all(size > 300 for size in sizes), (width, sizes)
        ratio = sizes[0] / sum(sizes)
        assert 0.45 <= ratio <= 0.68, (width, ratio)
        assert page.radar.width() > 400 and page.radar.height() > 300
        assert page.search_edit.width() > 200
        # 工具栏不超出窗口右边界
        right = page.result_label.mapTo(window, page.result_label.rect().topRight()).x()
        assert right < width
    window.close()


def test_settings_map_resource_tab_and_dictionary(qt_app, ctx, imported_map) -> None:
    from app.ui.main_window import MainWindow
    from app.ui.map_resource_dialog import AreaDictionaryDialog

    service, mirage, _ = imported_map
    window = MainWindow(ctx)
    settings = window.settings_page
    titles = [settings.sections.tabText(i) for i in range(settings.sections.count())]
    assert "地图资源" in titles
    settings._refresh_map_status()
    assert "10" in settings.map_status_label.text() or "已就绪" in settings.map_status_label.text()
    # 点位词典：新增 → 改名 → 删
    dialog = AreaDictionaryDialog(ctx, mirage.id, window)
    before = len(service.areas(mirage.id))
    area_id = service.add_area(mirage.id, "测试点位", "testpoint")
    service.rename_area(area_id, "测试点位2")
    service.update_area_aliases(area_id, "别名A,aliasA")
    assert len(service.areas(mirage.id)) == before + 1
    assert ctx.maps.area(area_id).label == "测试点位2"
    service.delete_area(area_id)
    assert len(service.areas(mirage.id)) == before
    dialog.close()
    window.close()
