"""1.5 桌面交互，离线临时库，不调用链接解析。"""
from __future__ import annotations

from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QPushButton

from app.domain.models import LineupDraft
from app.services.personal_guides import PersonalGuideService
from app.ui.main_window import MainWindow
from tests.conftest import requires_ffmpeg
from tests.test_v144 import qt_app, wait_until


def test_grid_filters_star_and_navigation(qt_app, ctx):
    mid = ctx.maps.find_by_name("de_mirage").id
    lid = ctx.lineups.create(LineupDraft(name="测试甲", map_id=mid))
    ctx.lineups.create(LineupDraft(name="测试乙", map_id=mid))
    win = MainWindow(ctx)
    win.show()
    p = win.library_page
    p.select_map(mid)
    p.cards_mode.click()
    p.search_edit.setText("测试甲")
    QTest.qWait(40)
    assert p._hits == [lid] and p.map_panel.isHidden()
    rect = p.cards.visualItemRect(p.cards.item(0))
    QTest.mouseClick(p.cards.viewport(), Qt.LeftButton, pos=rect.topRight()+QPoint(-21, 20))
    assert ctx.lineups.get(lid).favorite
    assert not p._detail_visible
    p.search_edit.clear()
    assert len(p._hits) == 2
    win.nav.setCurrentRow(3)
    win.settings_page.compact_nav.click()
    assert win.nav_panel.width() == 168
    win.nav.setCurrentRow(0)
    assert p._map_buttons[mid].isChecked()
    p.map_mode.click()
    assert not p.map_panel.isHidden()
    win.close()


def test_permission_resets_on_new_preview(qt_app, ctx):
    win = MainWindow(ctx)
    w = win.workbench_page
    view = w.resolved_view
    w._on_resolved(dict(url="离线测试", title="测试预览"))
    assert not view.download_button.isEnabled() and "勾选" in view.rights_note.text()
    view.rights_check.click()
    assert view.download_button.isEnabled() and "已确认" in w.state_label.text()
    w._on_resolved(dict(url="离线测试二", title="第二条"))
    assert not view.download_button.isEnabled()
    w._start_download()
    assert not ctx.queue.active_ids()
    win.close()


def test_practice_home_saved_pack_and_resume(qt_app, ctx):
    mid = ctx.maps.find_by_name("de_mirage").id
    ids = [ctx.lineups.create(LineupDraft(name=f"练习{i}", map_id=mid)) for i in range(2)]
    pack = PersonalGuideService(ctx).save_pack(name="个人练习组", map_id=mid, lineup_ids=ids,
                                              profile="practice", budget=30)
    win = MainWindow(ctx)
    win.show()
    win.nav.setCurrentRow(2)
    p = win.practice_page
    assert len(p.home.tiles) == 1
    win._edit_pack(pack)
    assert set(win.guide_panel.selected_ids()) == set(ids)
    win.guide_panel.train_button.click()
    p._next_card()
    previous = p._current_id
    p.on_shown()
    assert p.home.start_button.text() == "继续练习"
    p.home.start_button.click()
    assert p._current_id == previous and len(p.queue) == 2
    win.close()


def test_pack_card_and_external_add_preserve_unsaved_checks(qt_app, ctx):
    mid = ctx.maps.find_by_name("de_mirage").id
    ids = [ctx.lineups.create(LineupDraft(name=f"卡片{i}", map_id=mid)) for i in range(3)]
    service = PersonalGuideService(ctx)
    options = dict(name="个人练习组", map_id=mid, profile="practice", budget=30)
    pack = service.save_pack(lineup_ids=ids[:2], **options)
    win = MainWindow(ctx)
    win.show()
    win.nav.setCurrentRow(2)
    page = win.practice_page
    page.home.tiles[0].click()
    assert len(page.detail.rows) == 3
    win._edit_pack(pack)
    panel = win.guide_panel
    panel._populate_cards({ids[1]})
    win.nav.setCurrentRow(0)
    service.save_pack(pack_id=pack["id"], lineup_ids=ids, **options)
    win.open_packs()
    assert set(panel.selected_ids()) == set(ids[1:])
    assert panel.pack_combo.currentData()["id"] == pack["id"]
    win.close()


def test_cluster_same_floor_only(qt_app):
    from app.ui.widgets.radar_view import RadarView
    radar = RadarView()
    radar._marks = [dict(x=.5, y=.5, lineup_id=str(i), section=floor)
                    for i, floor in enumerate(("default", "default", "lower"))]
    assert [len(g) for g in radar._marker_groups(800, 800)] == [2]
    radar.editable_roles = {"start"}
    assert len(radar._marker_groups(800, 800)) == 2
    radar.close()


@requires_ffmpeg
def test_range_handles_preview_and_wave(qt_app, ctx, sample_video):
    from app.services.import_service import MediaImportService
    from app.services.lineup_service import LineupService
    source, _ = MediaImportService(ctx).import_local(sample_video)
    win = MainWindow(ctx)
    win.resize(1280, 720)
    win.show()
    win.nav.setCurrentRow(1)
    w = win.workbench_page
    w._set_asset(source.id)
    w.name_edit.setText("双段验证")
    ed = w.editor
    for start, end in [(500, 1500), (4000, 5500)]:
        w.set_in_point(start)
        w.set_out_point(end)
        ed.keep_range_button.click()
    tl = ed.timeline
    assert wait_until(lambda: not tl._wave.isNull())
    assert ed.preview_cut.mapTo(win, QPoint(0, ed.preview_cut.height())).y() <= win.height()
    before = list(w.segments)
    QTest.mousePress(tl, Qt.LeftButton, pos=QPoint(tl.x_at(1500),45))
    QTest.mouseRelease(tl, Qt.LeftButton, pos=QPoint(tl.x_at(2000),45))
    assert abs(w.segments[0].end_ms-2000) < 30
    QTest.keyClick(tl, Qt.Key.Key_Delete)
    assert len(w.segments) == 1
    ed.undo_cut.click()
    ed.undo_cut.click()
    assert w.segments == before
    ed.redo_cut.click()
    ed.preview_cut.click()
    assert len(w.preview._ranges) == 2
    ed.preview_cut.click()
    assert not w.preview._ranges
    ed.save_button.click()
    lid = w._lineup_id
    assert lid and wait_until(lambda: w._save_job_id is None)
    assert w._lineup_id is None and not ed.undo_cut.isEnabled()
    path, duration = LineupService(ctx).teaching_clip(lid)
    info = ctx.probe.probe(path)
    assert 2850 <= duration <= 3200 and (info.width, info.height, info.has_audio) == (320, 240, True)
    w._reset_form()
    assert not ed.undo_cut.isEnabled()
    win.close()
