"""点选与卡片封面回归，只使用临时数据库、测试底图和合成视频。"""
from __future__ import annotations

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmap
from PySide6.QtTest import QTest

from app.domain.enums import MediaRole
from app.domain.errors import InvalidInputError
from app.domain.models import LineupDraft, LineupMedia, Segment
from app.services.import_service import MediaImportService
from app.services.map_resource_service import MapResourceService
from app.services.map_service import MapService
from app.ui.main_window import MainWindow
from tests.conftest import requires_ffmpeg
from tests.test_v144 import qt_app, wait_until


@pytest.fixture
def marked(qt_app, ctx, tmp_path):
    mid = ctx.maps.find_by_name("de_dust2").id
    image = QPixmap(640, 640)
    image.fill(Qt.GlobalColor.gray)
    path = tmp_path / "test.png"
    assert image.save(str(path))
    MapService(ctx).import_radar(mid, path, authorized=True, license_note="测试用纯色图")
    ids = [ctx.lineups.create(LineupDraft(map_id=mid, name=f"示例 {i}")) for i in range(4)]
    resource = MapResourceService(ctx)
    for i, lid in enumerate(ids):
        resource.set_manual_mark(mid, lid, "start", .2+i*.18, .8)
    resource.link_point(mid, "target", "default", .42, .24, ids[:2])
    resource.set_manual_mark(mid, ids[2], "target", .72, .4)
    win = MainWindow(ctx)
    win.resize(1440, 900)
    win.show()
    page = win.library_page
    page.select_map(mid)
    QTest.qWait(50)
    yield page, ids
    win.close()


def click(page, x, y):
    radar = page.radar
    QTest.mouseClick(radar.viewport(), Qt.LeftButton, pos=radar.marker_screen_position(x, y))
    QTest.qWait(30)


def test_point_group_switch_detail_and_blank(marked):
    page, ids = marked
    assert not page.radar._connections
    assert len(page.radar._marks) == 4 and all(m["role"] == "start" for m in page.radar._marks)
    click(page, .2, .8)
    assert page._hits == ids[:1] and not page.radar._connections
    page.open_lineup_detail(ids[0])
    assert [(m["lineup_id"], m["role"]) for m in page.radar._marks] == [
        (ids[0], "start"), (ids[0], "target")]
    assert len(page.radar._connections) == 1
    page.show_list()
    assert all(m["role"] == "start" for m in page.radar._marks)
    page.mode_target_button.click()
    click(page, .42, .24)
    assert set(page._hits) == set(ids[:2])
    assert not page.radar._connections
    assert len(page.radar._marks) == 3 and all(m["role"] == "target" for m in page.radar._marks)
    assert page.mode_target_button.isChecked() and not page.mode_start_button.isChecked()
    assert page.result_stack.currentIndex() == 0
    click(page, .72, .4)
    assert page._hits == [ids[2]] and not page._detail_visible
    page.open_lineup_detail(ids[2])
    click(page, .55, .58)
    assert set(page._hits) == set(ids) and not page._detail_visible
    assert not page.radar._connections
    page.search_edit.setText("示例 0")
    click(page, .42, .24)
    click(page, .51, .3)
    assert page._hits == [ids[0]] and not page._point_keys


def test_map_zoom_buttons_follow_window(marked):
    page, _ = marked
    for width, height in ((1080, 720), (1440, 900)):
        page.window().resize(width, height)
        QTest.qWait(40)
        page.radar.zoom_in()
        page.radar.center_on(.48, .22)
        QTest.qWait(40)
        bounds = page.radar.geometry()
        toolbar = page.zoom_tools.geometry()
        assert page.zoom_tools.isVisible()
        assert toolbar.bottomRight() == bounds.bottomRight()
        assert toolbar.height() < bounds.height() and toolbar.width() < 60


def test_pin_edit_keeps_map_until_saved_or_cancelled(marked):
    page, ids = marked
    page._begin_annotate(ids[3])
    page.annotate_role_target.click()
    click(page, .6, .72)
    assert not page.map_strip.isEnabled()
    page.annotate_cancel.click()
    assert page.map_strip.isEnabled() and page._marker_position(ids[3], "target") is None
    page._begin_annotate(ids[3])
    page.annotate_role_target.click()
    click(page, .6, .72)
    page.annotate_save.click()
    assert page.map_strip.isEnabled() and page._marker_position(ids[3], "target") is not None


def test_share_existing_pin_and_preserve_other_positions(marked, ctx):
    page, ids = marked
    page.mode_target_button.click()
    click(page, .42, .24)
    assert page.link_button.isVisible()
    page.link_button.click()
    QTest.qWait(40)
    assert page._batch_active and page.batch.mode.currentData() == "target"
    items = page.batch.cards
    assert items.count() == 1
    QTest.mouseClick(items.viewport(), Qt.LeftButton, pos=items.visualItemRect(items.item(0)).center())
    page.batch.apply.click()
    assert not page._detail_visible
    assert set(page._hits) == {ids[0], ids[1], ids[3]}
    assert not page.radar._connections
    assert page._marker_position(ids[3], "target") == (.42, .24, "manual")
    assert page._marker_position(ids[2], "target") == (.72, .4, "manual")
    assert not ctx.lineups.get(ids[3]).landing_json


def test_reject_overwrite_and_rollback(marked, ctx):
    page, ids = marked
    with pytest.raises(InvalidInputError):
        page.map_resources.link_point(page._current_map_id, "target", "default", .1, .1, [ids[3], ids[2]])
    page.refresh()
    assert page._marker_position(ids[3], "target") is None
    assert page._marker_position(ids[2], "target") == (.72, .4, "manual")


@requires_ffmpeg
def test_first_frame_precedes_still_and_falls_back_to_edl(qt_app, ctx, sample_video):
    from app.services.clip_service import ClipService
    from app.media.thumbnails import grab_frame_png

    mid = ctx.maps.find_by_name("de_dust2").id
    asset, _ = MediaImportService(ctx).import_local(sample_video)
    shot = ClipService(ctx).extract_frame(asset.id, 3200, name="备选图片")
    lid = ctx.lineups.create(LineupDraft(map_id=mid, name="短片第一帧", media=[
        LineupMedia(asset_id=shot.id, role=MediaRole.AIM),
        LineupMedia(asset_id=asset.id, role=MediaRole.THROW)]))
    other = ctx.lineups.create(LineupDraft(map_id=mid, name="引用片段", segments=[Segment(2600, 3700), Segment(1500, 3600)]))
    ctx.lineups.bind_segment_source(other, asset.id)
    win = MainWindow(ctx)
    win.show()
    page = win.library_page
    page.select_map(mid)
    page.refresh()
    def data(key):
        return page.cards.item(page._row_of(key)).data(Qt.UserRole + 1)
    assert wait_until(lambda: all(data(key)["cover_state"] == "video" for key in (lid, other)))
    assert data(other)["duration"] == "0:02"
    for key, timestamp in ((lid, 0), (other, 1500)):
        expected = QPixmap()
        assert expected.loadFromData(grab_frame_png(ctx.toolchain, ctx.assets.absolute(asset.relative_path),
                                                   timestamp, width=440))
        assert data(key)["thumb"].toImage() == expected.toImage()
    win.close()


def test_hover_pin_switch_and_clear(marked):
    from app.ui.widgets.radar_marker import RadarMarker

    page, ids = marked
    radar = page.radar
    point = radar.marker_screen_position(.2, .8)
    assert radar._pinned is None and page.legend.role == "start"
    QTest.mouseMove(radar.viewport(), radar.marker_screen_position(.5, .5))
    QTest.mouseMove(radar.viewport(), point)
    assert wait_until(lambda: radar._hovered is not None, 800)
    assert radar._hovered.hover and radar._hovered.location() == "示例 0"
    assert len(page._hits) == 4 and not radar._connections
    click(page, .2, .8)
    QTest.mouseMove(radar.viewport(), radar.marker_screen_position(.6, .6))
    assert radar._hovered is None and radar._pinned.selected and radar._pinned.count == 1
    assert page._hits == [ids[0]]
    page.mode_target_button.click()
    assert radar._pinned is None and page.legend.role == "target"
    click(page, .42, .24)
    assert radar._pinned.count == 2 and radar._pinned.role == "target"
    page.open_lineup_detail(ids[0])
    markers = [item for item in radar.scene().items() if isinstance(item, RadarMarker)]
    assert radar._pinned is None and len(radar._connections) == 1
    assert {m.role: m.caption_count for m in markers} == {"start": 1, "target": 2}
    page.show_list()
    assert radar._pinned.count == 2
    click(page, .53, .51)
    assert radar._pinned is None and not radar._picked_ids


def test_badges_keep_screen_size_and_split_by_zoom(qt_app):
    from app.ui.widgets.radar_marker import RadarMarker
    from app.ui.widgets.radar_view import RadarView

    view = RadarView()
    view.resize(560, 500)
    image = QPixmap(600, 600)
    image.fill(Qt.GlobalColor.gray)
    view.show()
    view.set_sections({"default": image, "lower": image})
    marks = [dict(x=x, y=.5, role="start", lineup_id=str(i), area="T 出生点", section="default")
             for i, x in enumerate((.48, .48, .52))]
    marks.append(dict(marks[0], section="lower", lineup_id="other"))
    view.set_marks(marks, picked={"0", "1", "2"})
    def badges():
        return [item for item in view.scene().items() if isinstance(item, RadarMarker)]
    def screen_width(item):
        return item.deviceTransform(view.viewportTransform()).mapRect(item.shape().boundingRect()).width()
    assert len(badges()) == 1 and view._pinned.count == 3 and view._pinned.location() == "T 出生点"
    assert not view.grab().isNull()
    width = screen_width(view._pinned)
    view.zoom_by(2)
    assert sorted(m.count for m in badges()) == [1, 2] and view._pinned is None
    assert all(m.selected for m in badges())
    assert screen_width(next(m for m in badges() if m.count == 2)) == pytest.approx(width)
    view.zoom_by(.5)
    assert view._pinned.count == 3 and len(badges()) == 1
    view.set_section("lower")
    assert view._pinned is None and len(badges()) == 1
    # 超长名称和上边缘点位不能导致气泡裁切、遮住点击目标。
    view.set_marks([dict(marks[-1], x=.03, y=.04, area="很长的点位名称" * 10)], picked={"other"})
    assert not view.grab().isNull()
    assert view.itemAt(view.marker_screen_position(.03, .04)) is view._pinned
    view.close()
