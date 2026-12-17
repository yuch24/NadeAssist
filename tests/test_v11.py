"""V1.1 回归：真实迁移、素材引用、播放、草稿及地图双向联动。"""
from __future__ import annotations

import os
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from app.domain.enums import GrenadeType, MediaRole, Side
from app.domain.errors import InvalidInputError
from app.domain.models import LineupDraft, Segment
from app.media.ffmpeg import process_guard
from app.media.playback import FrameStream
from app.services.clip_service import ClipService
from app.services.import_service import MediaImportService
from app.services.lineup_service import LineupService, WorkbenchInput
from app.services.map_service import MapService
from app.services.search_service import SearchService
from app.storage.db import Database, utc_now
from app.storage.migrations import LATEST_VERSION, V1_STATEMENTS
from app.storage.paths import sha256_file
from app.ui.theme import apply_theme
from tests.conftest import requires_ffmpeg


@pytest.fixture(scope="module")
def app():
    application = QApplication.instance() or QApplication([])
    apply_theme(application)
    return application


def wait_until(predicate, timeout_ms: int = 8000) -> bool:
    end = time.monotonic() + timeout_ms/1000
    while time.monotonic() < end:
        QApplication.processEvents()
        if predicate():
            return True
        QTest.qWait(20)
    return False


def test_v1_database_upgrade_preserves_records_and_backup(tmp_path: Path) -> None:
    db = Database(tmp_path / "old.db")
    with db.transaction() as conn:
        for statement in V1_STATEMENTS:
            conn.execute(statement)
        conn.execute("INSERT INTO schema_migrations VALUES(1,'initial_schema',?)", (utc_now(),))
        conn.execute("INSERT INTO maps(id,game_name,display_name) VALUES(1,'old','旧地图')")
        conn.execute("INSERT INTO lineups(id,map_id,name,created_at,updated_at,favorite) VALUES('kept',1,'保留',?,?,1)", (utc_now(), utc_now()))
        conn.execute("INSERT INTO settings VALUES('hotkey','F7')")
    assert db.migrate() == LATEST_VERSION == 5
    assert db.query_one("SELECT favorite FROM lineups WHERE id='kept'")["favorite"] == 1
    assert db.query_one("SELECT value FROM settings WHERE key='hotkey'")["value"] == "F7"
    assert list(db.backup_dir.glob("*.db"))
    assert db.integrity_check() == "ok"
    db.close()


def test_alias_and_tags_are_searchable_after_dictionary_edit(ctx) -> None:
    info = ctx.maps.find_by_name("de_mirage")
    area = next(a for a in ctx.maps.areas(info.id) if a.label == "窗口")
    lid = ctx.lineups.create(LineupDraft(map_id=info.id, name="点位烟", target_area_id=area.id, tags=["自定义标签"]))
    search = SearchService(ctx)
    assert search.search("VIP")[0].lineup.id == lid
    assert search.search("自定义标签")[0].lineup.id == lid
    MapService(ctx).update_aliases(area.id, "VIP,Window,测试新别名")
    assert search.search("测试新别名")[0].lineup.id == lid


@requires_ffmpeg
def test_edl_three_cards_no_render_and_original_unchanged(ctx, sample_video: Path) -> None:
    before = sha256_file(sample_video)
    asset, _ = MediaImportService(ctx).import_local(sample_video)
    clips = ClipService(ctx)
    info = clips.probe_asset(asset.id)
    assert info.width == 320 and info.height == 240 and info.has_audio
    assert 7900 <= info.duration_ms <= 8200
    service = LineupService(ctx)
    map_id = ctx.maps.list_maps()[0].id
    ids = []
    for i in range(3):
        data = WorkbenchInput(map_id=map_id, name=f"第{i}张", grenade_type=GrenadeType.SMOKE, side=Side.T, source_asset_id=asset.id, source_time_ms=i*2000, segments=[Segment(i*2000, i*2000+1000)])
        lid = service.save(data)
        service.publish(lid)
        path, ranges = service.playback_source(lid)
        assert path == clips.asset_path(asset.id)
        assert ranges == [(i*2000, i*2000+1000)]
        ids.append(lid)
    assert len(set(ids)) == ctx.lineups.count() == 3
    assert len(ctx.assets_repo.list_all()) == 1
    assert sha256_file(sample_video) == before == sha256_file(clips.asset_path(asset.id))
    assert len(service.impact_of_source(asset.source_id)) == 3


@requires_ffmpeg
def test_stream_decodes_real_frames_and_closes_process(ctx, sample_video: Path) -> None:
    stream = FrameStream(ctx.toolchain)
    frames = stream.frames(sample_video, 1000)
    ms1, first = next(frames)
    ms2, second = next(frames)
    assert (ms1, ms2) == (1000, 1040)
    assert len(first) == len(second) == 640*360*3
    assert first != second
    stream.stop()
    frames.close()
    assert process_guard().active_count() == 0


@requires_ffmpeg
def test_map_import_permissions_marks_polygon_and_world_coordinates(ctx, sample_video: Path) -> None:
    service = MapService(ctx)
    info = ctx.maps.find_by_name("de_mirage")
    asset, _ = MediaImportService(ctx).import_local(sample_video)
    frame = ClipService(ctx).extract_frame(asset.id, 0, name="合成底图测试")
    image = ctx.assets.absolute(frame.relative_path)
    with pytest.raises(InvalidInputError):
        service.import_radar(info.id, image, authorized=False, license_note="合成测试图")
    service.import_radar(info.id, image, authorized=True, license_note="FFmpeg lavfi 合成测试图，非真实地图")
    lid = ctx.lineups.create(LineupDraft(map_id=info.id, name="测试标记"))
    service.mark(info.id, lid, "start", 0.2, 0.3)
    service.mark(info.id, lid, "target", 0.7, 0.8)
    assert len(service.repo.marks(info.id)) == 2
    assert ctx.lineups.get(lid).xyz_json is None
    with pytest.raises(InvalidInputError):
        service.mark(info.id, lid, "start", float("nan"), 0.5)
    with pytest.raises(InvalidInputError):
        service.mark(ctx.maps.find_by_name("de_dust2").id, lid, "start", 0.5, 0.5)
    area = ctx.maps.areas(info.id)[0]
    service.polygon(info.id, area.id, [[0.1,0.1],[0.2,0.2],[0.4,0.1]])
    assert len(ctx.maps.area(area.id).polygon()) == 3
    assert ctx.assets_repo.is_referenced(service.ctx.maps.get(info.id).radar_asset_id)


@requires_ffmpeg
def test_workbench_restore_update_clear_inherit_and_play(app, ctx, sample_video: Path) -> None:
    from app.ui.main_window import MainWindow
    asset, _ = MediaImportService(ctx).import_local(sample_video)
    window = MainWindow(ctx)
    window.show()
    window.nav.setCurrentRow(1)
    wb = window.workbench_page
    wb._set_asset(asset.id, "测试片")
    wb.name_edit.setText("草稿一")
    wb.set_in_point(1000)
    wb.set_out_point(2000)
    wb._add_segment()
    wb._save_card(publish=True)
    lid = wb._lineup_id
    assert lid
    wb.name_edit.setText("更新名称")
    wb._save_card(publish=False)
    assert ctx.lineups.count() == 1
    wb.flush_draft()
    wb._set_asset(asset.id)
    assert wb.name_edit.text() == "更新名称"
    assert wb._lineup_id == lid and wb.segments[0].start_ms == 1000
    # 保存空内容应能移除旧片段，而不是静默保留。
    wb._clear_segments()
    wb._save_card(publish=False)
    assert ctx.lineups.get(lid).segments == []
    assert not ctx.lineups.get(lid).media
    previous_map = wb.map_form_combo.currentData()
    wb._reset_form()
    assert wb._lineup_id is None and wb.map_form_combo.currentData() == previous_map
    assert not wb.stills and not wb.segments
    wb.preview.set_position(1000)
    wb.preview.toggle_play()
    assert wait_until(lambda: wb.preview.position() >= 1200)
    wb.preview.toggle_play()
    stopped_at = wb.preview.position()
    QTest.qWait(150)
    assert wb.preview.position() == stopped_at
    wb.preview.step_frame(1)
    assert wait_until(lambda: wb.preview.position() > stopped_at)
    assert 1 <= wb.preview.position()-stopped_at <= 45
    wb.preview.rate.setCurrentIndex(6)
    assert wb.preview.rate.currentData() == 2.0
    wb.preview.toggle_play()
    assert wait_until(lambda: wb.preview.position() > stopped_at+200)
    window.nav.setCurrentRow(0)
    assert not wb.preview.player.isPlaying()
    window.close()
    assert process_guard().active_count() == 0


def test_timeline_drag_range_zoom_and_seek(app) -> None:
    from app.ui.widgets.range_timeline import RangeTimeline
    timeline = RangeTimeline()
    timeline.resize(800, 80)
    timeline.duration = 8000
    timeline.show()
    selected = []
    timeline.range_selected.connect(lambda a,b: selected.append((a,b)))
    QTest.mousePress(timeline, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.ShiftModifier, QPoint(100,40))
    QTest.mouseMove(timeline, QPoint(300,40))
    QTest.mouseRelease(timeline, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.ShiftModifier, QPoint(300,40))
    assert selected[-1] == (1000, 3000)
    timeline.zoom = 2.0
    timeline.offset = 2000
    assert timeline.time_at(400) == 4000
    timeline.close()


def test_navigation_and_settings_compatible(app, ctx) -> None:
    from app.ui.main_window import MainWindow
    window = MainWindow(ctx)
    window.show()
    assert window.settings_page.sections.count() == 7
    assert window.settings_page.sections.currentIndex() == 0
    window.nav_toggle.setChecked(True)
    assert window.nav_panel.width() == 70
    for row in range(4):
        window.nav.setCurrentRow(row)
        QApplication.processEvents()
        assert window.stack.currentIndex() == row
    window.resize(900,640)
    window.nav.setCurrentRow(1)
    QApplication.processEvents()
    assert window.workbench_page.workspace_splitter.orientation() == Qt.Orientation.Vertical
    window.close()


@requires_ffmpeg
def test_parallel_captures_keep_roles_and_ignore_next_card(app, ctx, sample_video: Path) -> None:
    from app.ui.main_window import MainWindow
    asset, _ = MediaImportService(ctx).import_local(sample_video)
    window = MainWindow(ctx)
    wb = window.workbench_page
    wb._set_asset(asset.id)
    wb.preview.set_position(1000)
    wb._capture_frame(MediaRole.STAND)
    wb.preview.set_position(2000)
    wb._capture_frame(MediaRole.AIM)
    assert wait_until(lambda: len(wb.stills) == 2)
    assert wb.stills["stand"].source_time_ms == 1000
    assert wb.stills["aim"].source_time_ms == 2000
    wb._capture_frame(MediaRole.RESULT)
    wb._reset_form()
    assert wait_until(lambda: not ctx.queue.active_ids())
    QApplication.processEvents()
    assert not wb.stills
    window.close()


@requires_ffmpeg
def test_card_map_selection_is_bidirectional_and_no_fake_coordinates(app, ctx, sample_video: Path) -> None:
    from app.ui.main_window import MainWindow
    asset, _ = MediaImportService(ctx).import_local(sample_video)
    frame = ClipService(ctx).extract_frame(asset.id, 0, name="地图交互测试")
    info = ctx.maps.find_by_name("de_mirage")
    service = MapService(ctx)
    service.import_radar(info.id, ctx.assets.absolute(frame.relative_path), authorized=True, license_note="自产合成图，不是真实地图")
    ids = [ctx.lineups.create(LineupDraft(map_id=info.id, name=f"联动{i}")) for i in range(2)]
    for i, lid in enumerate(ids):
        service.mark(info.id, lid, "start", 0.2+i*0.5, 0.4)
    window = MainWindow(ctx)
    page = window.library_page
    page.select_map(info.id)
    page.refresh()
    page.cards.setCurrentRow(page._hits.index(ids[1]))
    assert page._current_id == page.radar._current == ids[1]
    page.radar.lineup_clicked.emit(ids[0])
    assert page._current_id == ids[0]
    assert page.cards.currentRow() == page._hits.index(ids[0])
    assert not page.radar._pixmap.isNull()
    page.select_map(ctx.maps.find_by_name("de_dust2").id)
    page.refresh()
    assert page.radar._pixmap.isNull() and not page.radar._marks
    window.close()


def test_gsi_token_is_not_saved_in_database(ctx, tmp_path: Path) -> None:
    from app.game.gsi import GSIServer
    from app.services.settings_service import AppSettings
    ctx.settings.gsi_token = "test-session-secret"
    ctx.settings.save(ctx.settings_repo)
    assert "gsi_token" not in ctx.settings_repo.all()
    cfg = GSIServer.cfg_target(tmp_path)
    cfg.parent.mkdir(parents=True)
    cfg.write_text(GSIServer.render_cfg("installed-test-secret", 22000), encoding="utf-8")
    ctx.settings.cs2_path = str(tmp_path)
    ctx.settings.save(ctx.settings_repo)
    restored = AppSettings.load(ctx.settings_repo)
    assert restored.gsi_token == "installed-test-secret"
    assert "gsi_token" not in ctx.settings_repo.all()


@requires_ffmpeg
def test_frame_step_uses_actual_variable_timestamps(ctx, tmp_path: Path) -> None:
    import subprocess
    from app.services.frame_step_service import FrameStepService
    path = tmp_path / "variable.mp4"
    subprocess.run([ctx.toolchain.ffmpeg, "-nostdin", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "testsrc=size=160x120:rate=25:duration=2", "-vf", "setpts='if(lt(N,25),N/(25*TB),(1+(N-25)/10)/TB)'", "-vsync", "vfr", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(path)], capture_output=True, check=True, timeout=30)
    service = FrameStepService(ctx.toolchain)
    assert service.neighbor(path, 400, 1) == 440
    # 后半段每两三帧间隔才有一张真实画面，不能用平均 fps 推算。
    after = service.neighbor(path, 1120, 1)
    assert after == 1200
    assert service.neighbor(path, 1200, -1) == 1080


@requires_ffmpeg
def test_video_edl_skips_gaps_and_stops_at_end(app, ctx, sample_video: Path) -> None:
    from app.ui.widgets.frame_preview import FrameLoader
    from app.ui.widgets.video_player import VideoPlayer
    loader = FrameLoader(ctx.toolchain)
    preview = VideoPlayer(loader)
    preview.set_source(sample_video, 8000)
    preview.set_play_ranges([(1000,1200),(4000,4200)])
    preview.show()
    visited = []
    preview.position_changed.connect(visited.append)
    preview.toggle_play()
    assert wait_until(lambda: preview.player.isPlaying(), 4000)
    assert wait_until(lambda: not preview.player.isPlaying(), 20000)
    assert any(4000 <= ms <= 4200 for ms in visited)
    assert not any(1300 <= ms <= 3900 for ms in visited)
    preview.shutdown()
    loader.pool.waitForDone(5000)
    preview.close()
