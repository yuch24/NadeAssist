"""统一编辑布局、短片替换与地图角色元数据的行为回归。"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from app.domain.enums import MediaRole
from app.domain.errors import MediaFormatError
from app.domain.models import LineupDraft, LineupMedia, Segment
from app.services.clip_service import ClipService
from app.services.lineup_service import LineupService
from app.services.map_resource_service import MapResourceService
from app.storage.workspace import WorkspaceRepository
from tests.conftest import requires_ffmpeg
from tests.test_v12 import NUKE_OVERVIEW
from tests.test_v144 import _make_clip_lineup, qt_app, wait_until


@requires_ffmpeg
def test_regeneration_replaces_video_keeps_image_and_original(ctx, sample_video: Path):
    lid, source, old = _make_clip_lineup(ctx, sample_video, start=1000, end=2000)
    clips = ClipService(ctx)
    source_path = clips.asset_path(source.id)
    digest = hashlib.sha256(source_path.read_bytes()).hexdigest()
    image = clips.extract_frame(source.id, 1200, name="出手截图")
    ctx.lineups.add_media(lid, LineupMedia(image.id, MediaRole.THROW))
    lineup = ctx.lineups.get(lid)
    ctx.lineups.update(lid, LineupDraft(
        map_id=lineup.map_id, name=lineup.name, segments=[Segment(1000, 3500)]))
    ctx.lineups.bind_segment_source(lid, source.id)
    path, duration = LineupService(ctx).regenerate_clip(lid)
    assert 2400 <= duration <= 2650
    info = ctx.probe.probe(path)
    assert (info.width, info.height, info.has_audio) == (320, 240, True)
    assert LineupService(ctx).teaching_clip(lid)[0] == path
    media_ids = {m.asset_id for m in ctx.lineups.get(lid).media_of(MediaRole.THROW)}
    assert image.id in media_ids and old.clip_asset_id not in media_ids
    assert len(media_ids) == 2
    assert clips.asset_path(old.clip_asset_id).exists()
    assert hashlib.sha256(source_path.read_bytes()).hexdigest() == digest


@requires_ffmpeg
def test_invalid_clip_probe_returns_missing_state(ctx, sample_video, monkeypatch):
    lid, _, _ = _make_clip_lineup(ctx, sample_video)

    def invalid(*args):
        raise MediaFormatError("测试损坏文件")

    monkeypatch.setattr(ClipService, "probe_asset", invalid)
    assert LineupService(ctx).teaching_clip(lid) is None


@pytest.fixture
def synthetic_map(ctx, tmp_path, qt_app):
    directory = tmp_path / "synthetic-map"
    directory.mkdir()
    for filename in ("radar.png", "radar_lower.png"):
        image = QImage(256, 256, QImage.Format.Format_RGB32)
        image.fill(Qt.GlobalColor.darkGray)
        assert image.save(str(directory / filename))
    (directory / "radar_info.txt").write_text(NUKE_OVERVIEW, encoding="utf-8")
    service = MapResourceService(ctx)
    service.import_local("de_nuke", directory, note="程序生成的纯色测试图片，非地图素材")
    return service, ctx.maps.find_by_name("de_nuke")


def test_target_never_falls_back_to_start(ctx, synthetic_map):
    service, map_info = synthetic_map
    lid = ctx.lineups.create(LineupDraft(map_id=map_info.id, name="仅起点"))
    ctx.lineups.set_coordinates(lid, xyz=json.dumps({"x": 0, "y": 0, "z": -1000}),
                               angles=None, landing=None)
    assert service.world_marker(map_info.id, lid, "start") is not None
    assert service.marker_section(map_info.id, lid, "start") == "lower"
    assert service.world_marker(map_info.id, lid, "target") is None
    for raw in ('{}', '{"x": "bad", "y": 1}', '{"x": NaN, "y": 0}'):
        ctx.lineups.set_coordinates(lid, xyz=json.dumps({"x": 0, "y": 0, "z": 0}),
                                   angles=None, landing=raw)
        assert service.world_marker(map_info.id, lid, "target") is None


def test_editing_one_floor_preserves_other_role_and_version(qt_app, ctx, synthetic_map):
    from app.ui.main_window import MainWindow

    service, map_info = synthetic_map
    lid = ctx.lineups.create(LineupDraft(map_id=map_info.id, name="跨层道具"))
    repo = WorkspaceRepository(ctx.db)
    repo.set_mark(lid, "start", .2, .3, section="default", resource_version="old-start")
    repo.set_mark(lid, "target", .7, .8, section="lower", resource_version="old-target")
    window = MainWindow(ctx)
    window.show()
    page = window.library_page
    page.select_map(map_info.id)
    page.open_lineup_detail(lid)
    page._assign_position()
    page._switch_floor("lower")
    page._set_annotate_role("target")
    page._on_map_clicked(.6, .65)
    QTest.mouseClick(page.annotate_save, Qt.MouseButton.LeftButton)
    marks = {m["role"]: m for m in service.marks(map_info.id)}
    assert (marks["start"]["x"], marks["start"]["section"],
            marks["start"]["resource_version"]) == (.2, "default", "old-start")
    assert (marks["target"]["x"], marks["target"]["section"]) == (.6, "lower")
    assert marks["target"]["resource_version"] != "old-target"
    window.close()


def test_detail_navigation_and_browse_restore(qt_app, ctx):
    from app.ui.main_window import MainWindow

    map_id = ctx.maps.find_by_name("de_mirage").id
    for i in range(3):
        ctx.lineups.create(LineupDraft(map_id=map_id, name=f"教学{i}", instructions="站稳后投掷"))
    window = MainWindow(ctx)
    window.resize(1440, 900)
    window.show()
    page = window.library_page
    page.select_map(map_id)
    QApplication.processEvents()
    page.splitter.setSizes([700, 540])
    page._remember_split()
    before = page.splitter.sizes()
    page.open_lineup_detail(page._hits[0])
    QApplication.processEvents()
    assert page.splitter.sizes()[0] < before[0]
    QTest.mouseClick(page.next_button, Qt.MouseButton.LeftButton)
    assert page._current_id == page._hits[1]
    assert page.detail_position.text() == "2 / 3"
    assert not hasattr(page, "focus_button")
    assert not page.map_panel.isHidden()
    page.show_list()
    QApplication.processEvents()
    assert abs(page.splitter.sizes()[0] - before[0]) <= 2
    window.close()


@requires_ffmpeg
def test_regeneration_queue_does_not_reopen_previous_card(qt_app, ctx, sample_video):
    from app.ui.main_window import MainWindow

    lid, _, _ = _make_clip_lineup(ctx, sample_video)
    other = ctx.lineups.create(LineupDraft(map_id=ctx.lineups.get(lid).map_id,
                                          name="继续浏览", instructions="文字教学"))
    window = MainWindow(ctx)
    window.show()
    page = window.library_page
    page.open_lineup_detail(lid)
    page._regen_clip()
    assert page.teaching._regen_jobs
    page.open_lineup_detail(other)
    assert wait_until(lambda: not page.teaching._regen_jobs)
    assert page.teaching.data.lineup_id == other
    assert page._current_id == other
    assert LineupService(ctx).teaching_clip(lid) is not None
    window.close()


@requires_ffmpeg
def test_decoded_video_shrinks_with_window(qt_app, ctx, sample_video):
    from app.ui.main_window import MainWindow

    lid, _, _ = _make_clip_lineup(ctx, sample_video)
    window = MainWindow(ctx)
    window.resize(1440, 900)
    window.show()
    page = window.library_page
    page.open_lineup_detail(lid)
    player = page.teaching.player
    assert wait_until(lambda: player.frame_label.pixmap() is not None
                      and not player.frame_label.pixmap().isNull())
    for width in (1280, 1440, 1280):
        window.resize(width, 800)
        QApplication.processEvents()
        assert player.width() <= page.teaching.scroll.viewport().width()
        assert abs(player.stage.height() - min(560, round(player.width() / (320 / 240)))) <= 2
    window.close()


@requires_ffmpeg
def test_three_cards_from_one_video_using_save_next(qt_app, ctx, sample_video):
    from app.services.import_service import MediaImportService
    from app.ui.main_window import MainWindow

    source, _ = MediaImportService(ctx).import_local(sample_video)
    window = MainWindow(ctx)
    window.resize(1440, 900)
    window.show()
    window.nav.setCurrentRow(1)
    page = window.workbench_page
    page._set_asset(source.id, "来源完整标题保留")
    editor = page.editor
    map_id = page.map_form_combo.currentData()
    for index in range(3):
        page.name_edit.setText(f"连续道具{index}")
        page.set_in_point(index * 2000)
        page.set_out_point(index * 2000 + 1200)
        QApplication.processEvents()
        assert editor.save_button.isVisibleTo(page)
        if index == 0:
            QTest.mouseClick(editor.save_button, Qt.MouseButton.LeftButton)
        else:
            key = Qt.Key.Key_S if index == 1 else Qt.Key.Key_Return
            QTest.keyClick(page.name_edit, key, Qt.KeyboardModifier.ControlModifier)
        assert wait_until(lambda: page._save_job_id is None and page._lineup_id is None
                          and ctx.lineups.count() == index + 1)
        assert page.asset_id == source.id
        assert page.map_form_combo.currentData() == map_id
        assert not page.name_edit.text()
    cards = ctx.lineups.list_all()
    assert len(cards) == 3 and len({c.id for c in cards}) == 3
    assert all(c.review_status.value == "published" for c in cards)
    assert all(LineupService(ctx).teaching_clip(c.id) for c in cards)
    QTest.mouseClick(editor.strip_toggle, Qt.MouseButton.LeftButton)
    assert editor.strip.isHidden()
    assert editor.save_button.isVisibleTo(page)
    window.close()
