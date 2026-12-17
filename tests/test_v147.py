"""素材切换、多区间保存、个人道具包与练习流程的实际交互回归。"""

from __future__ import annotations

import json

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QFileDialog

from app.domain.enums import MediaRole
from app.domain.errors import InvalidInputError
from app.domain.models import LineupDraft
from app.services.guide_service import GuideService
from app.services.import_service import MediaImportService
from app.services.lineup_service import LineupService
from app.services.personal_guides import PersonalGuideService
from tests.conftest import make_video, requires_ffmpeg
from tests.test_v144 import qt_app, wait_until


@requires_ffmpeg
def test_change_source_button_preserves_separate_drafts(qt_app, ctx, sample_video, tmp_path, monkeypatch):
    from app.ui.main_window import MainWindow

    other = make_video(tmp_path / "other.mp4", seconds=4, with_audio=False)
    window = MainWindow(ctx)
    window.show()
    window.nav.setCurrentRow(1)
    page = window.workbench_page
    page._import_local_path(str(sample_video))
    assert wait_until(lambda: page.state.value == "editing")
    first_id = page.asset_id
    page.name_edit.setText("第一份草稿")
    page.instructions_edit.setPlainText("第一份说明")
    QTest.mouseClick(page.change_source_button, Qt.MouseButton.LeftButton)
    assert page.state.value == "empty"
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *a, **kw: (str(other), ""))
    QTest.mouseClick(page.empty_view.pick_button, Qt.MouseButton.LeftButton)
    assert wait_until(lambda: page.state.value == "editing" and page.asset_id != first_id)
    assert page.source_title == "other"
    assert page.instructions_edit.toPlainText() == ""
    page.name_edit.setText("第二份草稿")
    page._set_asset(first_id)
    assert page.name_edit.text() == "第一份草稿"
    assert page.instructions_edit.toPlainText() == "第一份说明"
    window.close()


@requires_ffmpeg
def test_keep_two_ranges_save_and_find_despite_old_filters(qt_app, ctx, sample_video):
    from app.ui.main_window import MainWindow

    source, _ = MediaImportService(ctx).import_local(sample_video)
    window = MainWindow(ctx)
    window.resize(1600, 1000)
    window.show()
    library = window.library_page
    library.search_edit.setText("不可能命中的旧条件")
    library.fav_check.setChecked(True)
    library.unassigned_check.setChecked(True)
    library.missing_clip_check.setChecked(True)
    window.nav.setCurrentRow(1)
    page = window.workbench_page
    page._set_asset(source.id, "双段素材")
    page.name_edit.setText("两段拼成一张卡")
    page.editor.aliases_edit.setText("two cuts")
    for start, end in ((0, 1000), (5000, 6500)):
        page.set_in_point(start)
        page.set_out_point(end)
        QTest.mouseClick(page.editor.keep_range_button, Qt.MouseButton.LeftButton)
    assert [(s.start_ms, s.end_ms) for s in page.segments] == [(0, 1000), (5000, 6500)]
    QTest.mouseClick(page.editor.save_button, Qt.MouseButton.LeftButton)
    lid = page._lineup_id
    assert lid and wait_until(lambda: page._save_job_id is None)
    assert ctx.lineups.get(lid).is_ready
    assert page._lineup_id is None and not page.editor.aliases_edit.text()
    clip, duration = LineupService(ctx).teaching_clip(lid)
    assert 2400 <= duration <= 2700
    info = ctx.probe.probe(clip)
    assert (info.width, info.height, info.has_audio) == (320, 240, True)
    assert len(ctx.lineups.get(lid).segments) == 2
    assert ctx.lineups.get(lid).aliases == "two cuts"
    assert lid in library._hits
    assert not hasattr(page, "view_saved_button")
    window.nav.setCurrentRow(0)
    assert window.nav.currentRow() == 0 and library._current_id == lid
    assert not library.search_edit.text() and not library.fav_check.isChecked()
    assert not library.missing_clip_check.isChecked()
    window.close()


def test_selected_empty_is_never_all_and_pack_round_trip(ctx):
    map_info = ctx.maps.find_by_name("de_mirage")
    lid = ctx.lineups.create(LineupDraft(map_id=map_info.id, name="文字卡", instructions="手工练习"))
    assert not GuideService(ctx).build(map_info.id, lineup_ids=[]).nodes
    service = PersonalGuideService(ctx)
    with pytest.raises(InvalidInputError):
        service.build(map_info.id, [], profile="practice", budget=30)
    pack = service.save_pack(name="A 区进攻", map_id=map_info.id, lineup_ids=[lid],
                             profile="practice", budget=30)
    assert PersonalGuideService(ctx).packs()[0] == pack
    doc = service.build(map_info.id, [lid], profile="practice", budget=30)
    assert not doc.nodes and len(doc.extra["cards"]) == 1
    assert doc.extra["native_game_format"] is False
    target = ctx.data_dir / "personal.json"
    service.export(doc, target)
    restored = GuideService(ctx).import_file(target)
    assert restored.extra["cards"][0]["lineup_id"] == lid


def test_compact_rejects_unverified_invalid_and_over_budget(ctx):
    map_id = ctx.maps.find_by_name("de_mirage").id
    ids = []
    for i in range(3):
        lid = ctx.lineups.create(LineupDraft(map_id=map_id, name=f"坐标{i}"))
        ctx.lineups.set_coordinates(lid, xyz=json.dumps({"x": i, "y": 1, "z": 2}),
                                   angles=json.dumps({"pitch": -10, "yaw": 20, "roll": 0}), landing=None)
        ids.append(lid)
    from app.services.practice_service import PracticeService
    for lid in ids[:2]:
        PracticeService(ctx).verify(lid)
    service = PersonalGuideService(ctx)
    doc = service.build(map_id, ids, profile="compact", budget=1)
    assert doc.node_count == 2 and doc.over_budget
    assert doc.nodes[0].angles == [-10, 20, 0]
    with pytest.raises(InvalidInputError):
        service.export(doc, ctx.data_dir / "over.json")
    assert not (ctx.data_dir / "over.json").exists()
    ctx.lineups.set_coordinates(ids[0], xyz='{"x":NaN,"y":1,"z":2}', angles=None, landing=None)
    doc = service.build(map_id, ids, profile="compact", budget=30)
    assert doc.node_count == 1
    assert doc.nodes[0].lineup_id == ids[1]


def test_guide_pack_selection_persists_and_starts_filtered_training(qt_app, ctx):
    from app.ui.main_window import MainWindow

    map_id = ctx.maps.find_by_name("de_mirage").id
    selected = ctx.lineups.create(LineupDraft(map_id=map_id, name="个人包道具"))
    ctx.lineups.create(LineupDraft(map_id=map_id, name="不在包内"))
    window = MainWindow(ctx)
    window.show()
    window.nav.setCurrentRow(2)
    page = window.practice_page
    window.open_packs()
    QApplication.processEvents()
    assert page.layout().itemAt(0).geometry().top() >= 0
    panel = window.guide_panel
    panel.map_combo.setCurrentIndex(panel.map_combo.findData(map_id))
    for i in range(panel.lineup_list.count()):
        item = panel.lineup_list.item(i)
        if item.data(Qt.ItemDataRole.UserRole) == selected:
            QTest.mouseClick(panel.lineup_list.viewport(), Qt.MouseButton.LeftButton,
                             pos=panel.lineup_list.visualItemRect(item).topLeft() + QPoint(10, 14))
    assert panel.selected_ids() == [selected]
    panel.name_edit.setText("个人烟雾包")
    QTest.mouseClick(panel.save_button, Qt.MouseButton.LeftButton)
    assert len(PersonalGuideService(ctx).packs()) == 1
    QTest.mouseClick(panel.new_button, Qt.MouseButton.LeftButton)
    assert not panel.selected_ids()
    panel.pack_combo.setCurrentIndex(1)
    assert panel.selected_ids() == [selected]
    assert not panel.native_button.isEnabled()
    QTest.mouseClick(panel.train_button, Qt.MouseButton.LeftButton)
    assert page.pages.currentWidget() is page.session
    assert page.queue == [selected]
    assert page._current_id == selected
    QTest.qWait(50)
    QTest.mouseClick(page.exit_session, Qt.MouseButton.LeftButton)
    assert len(page.detail.rows) == 2
    window.close()


@requires_ffmpeg
def test_old_save_finishing_after_source_switch_does_not_replace_new_editor(qt_app, ctx, sample_video, tmp_path):
    import threading
    from app.domain.enums import JobKind
    from app.ui.main_window import MainWindow

    first, _ = MediaImportService(ctx).import_local(sample_video)
    second, _ = MediaImportService(ctx).import_local(make_video(tmp_path / "next.mp4", seconds=3))
    entered, release = threading.Event(), threading.Event()
    original = ctx.queue._handlers[JobKind.SAVE_LINEUP]

    def delayed(job):
        entered.set()
        assert release.wait(10)
        return original(job)

    ctx.queue.register(JobKind.SAVE_LINEUP, delayed)
    window = MainWindow(ctx)
    window.show()
    window.nav.setCurrentRow(1)
    page = window.workbench_page
    page._set_asset(first.id)
    page.name_edit.setText("上一素材后台保存")
    page.set_in_point(0)
    page.set_out_point(1000)
    QTest.mouseClick(page.editor.save_button, Qt.MouseButton.LeftButton)
    try:
        assert wait_until(entered.is_set)
        lid = page._lineup_id
        page._set_asset(second.id)
        page.name_edit.setText("下一素材未保存")
    finally:
        release.set()
    assert wait_until(lambda: page._save_job_id is None)
    assert page.asset_id == second.id and page.name_edit.text() == "下一素材未保存"
    assert page._lineup_id is None and page.clip_media is None
    assert ctx.lineups.get(lid).review_status.value == "published"
    assert LineupService(ctx).teaching_clip(lid)
    window.close()


@requires_ffmpeg
def test_failed_save_explains_and_leaves_draft_visible(qt_app, ctx, sample_video):
    from app.domain.enums import JobKind
    from app.domain.errors import MediaFormatError
    from app.ui.main_window import MainWindow

    source, _ = MediaImportService(ctx).import_local(sample_video)

    def fail(job):
        raise MediaFormatError("测试：编码失败")

    ctx.queue.register(JobKind.SAVE_LINEUP, fail)
    window = MainWindow(ctx)
    window.show()
    window.nav.setCurrentRow(1)
    page = window.workbench_page
    page._set_asset(source.id)
    page.name_edit.setText("失败后保留的草稿")
    page.set_in_point(0)
    page.set_out_point(1000)
    QTest.mouseClick(page.editor.save_button, Qt.MouseButton.LeftButton)
    assert wait_until(lambda: page._save_job_id is None)
    assert "编辑进度已保留" in page.editor.save_banner.text()
    assert "编码失败" in page.editor.save_banner.text()
    assert page.name_edit.text() == "失败后保留的草稿" and page._out_point == 1000
    assert page.editor.save_button.isEnabled()
    assert ctx.lineups.get(page._lineup_id).review_status.value == "draft"
    assert page._lineup_id in window.library_page._hits
    assert not hasattr(page, "view_saved_button")
    window.close()

@requires_ffmpeg
def test_save_preserves_edits_while_rendering(qt_app, ctx, sample_video):
    from app.ui.main_window import MainWindow

    source, _ = MediaImportService(ctx).import_local(sample_video)
    window = MainWindow(ctx)
    window.show()
    window.nav.setCurrentRow(1)
    page = window.workbench_page
    page._set_asset(source.id)
    page.name_edit.setText("已提交的名称")
    page.set_in_point(500)
    page.set_out_point(1900)
    page.editor.save_button.click()
    lid = page._lineup_id
    page.name_edit.setText("等待期间的修改")
    assert wait_until(lambda: page._save_job_id is None)
    assert ctx.lineups.get(lid).name == "已提交的名称" and ctx.lineups.get(lid).is_ready
    assert page._lineup_id == lid and page.name_edit.text() == "等待期间的修改"
    assert page.drafts.load(source.id)["name"] == "等待期间的修改"
    window.close()
