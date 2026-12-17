"""V1.4.4 回归：详情反复打开、教学短片路径、地图查询、内联标注、工具栏精简。"""

from __future__ import annotations

import os
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import QPoint, Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from app.domain.enums import GrenadeType, MediaRole, Side  # noqa: E402
from app.domain.models import LineupDraft, Segment  # noqa: E402
from app.services.import_service import MediaImportService  # noqa: E402
from app.services.lineup_service import WorkbenchInput  # noqa: E402
from app.services.save_pipeline import SavePipeline  # noqa: E402
from app.ui.theme import apply_theme  # noqa: E402

from tests.conftest import requires_ffmpeg  # noqa: E402


@pytest.fixture(scope="module")
def qt_app():
    app = QApplication.instance() or QApplication([])
    apply_theme(app)
    return app


def wait_until(predicate, timeout_ms: int = 20000) -> bool:
    end = time.monotonic() + timeout_ms / 1000
    while time.monotonic() < end:
        QApplication.processEvents()
        if predicate():
            return True
        time.sleep(0.02)
    return predicate()


def _mirage(ctx):
    return ctx.maps.find_by_name("de_mirage")


def _make_clip_lineup(ctx, sample_video: Path, start=1000, end=2500, name="短片卡"):
    asset, _ = MediaImportService(ctx).import_local(sample_video)
    mirage = _mirage(ctx)
    segments = [Segment(start, end)]
    pipeline = SavePipeline(ctx)
    data = WorkbenchInput(
        map_id=mirage.id,
        name=name,
        grenade_type=GrenadeType.SMOKE,
        side=Side.T,
        source_asset_id=asset.id,
        segments=segments,
    )
    lineup_id = pipeline.save_draft(data)
    outcome = pipeline.render_and_publish(
        lineup_id=lineup_id, asset_id=asset.id, segments=segments, name=name
    )
    assert outcome.published, outcome.warnings
    return lineup_id, asset, outcome


# ---------------------------------------------------------------------------
# P0-1 详情反复打开
# ---------------------------------------------------------------------------
@requires_ffmpeg
def test_detail_can_be_reopened_by_clicking_same_card(qt_app, ctx, sample_video: Path) -> None:
    from app.ui.main_window import MainWindow

    lineup_id, _asset, _outcome = _make_clip_lineup(ctx, sample_video, name="反复打开")
    window = MainWindow(ctx)
    window.show()
    page = window.library_page
    page.select_map(_mirage(ctx).id)
    QApplication.processEvents()
    row = page._row_of(lineup_id)
    assert row >= 0
    item = page.cards.item(row)
    rect = page.cards.visualItemRect(item)
    point = QPoint(rect.center().x(), rect.center().y())

    # 第一次点击 → 打开详情
    QTest.mouseClick(page.cards.viewport(), Qt.MouseButton.LeftButton, pos=point)
    QApplication.processEvents()
    assert page.result_stack.currentIndex() == 1
    assert page.detail_title.text() == "反复打开"

    # 返回列表（该行仍是 currentRow，旧实现不会再次触发 currentRowChanged）
    page.show_list()
    QApplication.processEvents()
    assert page.result_stack.currentIndex() == 0

    # 再次点击同一张卡 → 必须仍能打开
    QTest.mouseClick(page.cards.viewport(), Qt.MouseButton.LeftButton, pos=point)
    QApplication.processEvents()
    assert page.result_stack.currentIndex() == 1, "返回列表后再次点击卡片没有打开详情"
    assert page.detail_title.text() == "反复打开"

    # 标题不重复：详情页只保留一个标题（教学组件 compact 模式不渲染标题）
    assert page.teaching.title is None
    window.close()


# ---------------------------------------------------------------------------
# P0-2 教学视频只播短片
# ---------------------------------------------------------------------------
@requires_ffmpeg
def test_teaching_uses_short_clip_not_source(qt_app, ctx, sample_video: Path) -> None:
    from app.ui.widgets.teaching_detail import TeachingData
    from app.ui.widgets.video_dialog import VideoDialog

    lineup_id, asset, outcome = _make_clip_lineup(
        ctx, sample_video, start=1000, end=2500, name="只播短片"
    )
    data = TeachingData.build(ctx, ctx.lineups.get(lineup_id))
    assert data.has_video is True
    clip_path = ctx.assets.absolute(ctx.assets_repo.get(outcome.clip_asset_id).relative_path)
    source_path = ctx.assets.absolute(asset.relative_path)
    assert data.clip_path == clip_path
    assert data.clip_path != source_path
    assert 1200 <= data.clip_duration_ms <= 1800, data.clip_duration_ms

    dialog = VideoDialog(ctx, lineup_id)
    QApplication.processEvents()
    assert dialog.preview._path == clip_path, "教学播放器打开的不是短片"
    assert dialog.preview.duration_ms <= 2000
    assert "完整原视频" in dialog.hint.text() or "短片" in dialog.hint.text()
    dialog.close()


@requires_ffmpeg
def test_teaching_does_not_fall_back_when_clip_missing(qt_app, ctx, sample_video: Path) -> None:
    from app.ui.widgets.teaching_detail import TeachingData
    from app.ui.widgets.video_dialog import VideoDialog

    lineup_id, _asset, _outcome = _make_clip_lineup(ctx, sample_video, name="短片缺失")
    ctx.db.execute(
        "DELETE FROM lineup_media WHERE lineup_id=? AND role=?", (lineup_id, MediaRole.THROW.value)
    )
    data = TeachingData.build(ctx, ctx.lineups.get(lineup_id))
    assert data.has_video is False
    assert data.clip_regen_possible is True
    dialog = VideoDialog(ctx, lineup_id)
    QApplication.processEvents()
    assert dialog.preview._path is None, "短片缺失时不得回退到原视频"
    assert "重新生成" in dialog.hint.text() or dialog.regen_button.isVisible()
    dialog.close()


@requires_ffmpeg
def test_clip_files_are_independent_per_lineup(qt_app, ctx, sample_video: Path) -> None:
    first, _a, first_outcome = _make_clip_lineup(ctx, sample_video, 1000, 2000, name="独立A")
    second, _b, second_outcome = _make_clip_lineup(ctx, sample_video, 3000, 5000, name="独立B")
    assert first_outcome.clip_asset_id != second_outcome.clip_asset_id
    first_asset = ctx.assets_repo.get(first_outcome.clip_asset_id)
    second_asset = ctx.assets_repo.get(second_outcome.clip_asset_id)
    assert first_asset.relative_path != second_asset.relative_path
    assert ctx.lineups.get(first).media_of(MediaRole.THROW)[0].asset_id == first_outcome.clip_asset_id
    assert ctx.lineups.get(second).media_of(MediaRole.THROW)[0].asset_id == second_outcome.clip_asset_id


# ---------------------------------------------------------------------------
# P1 地图查询
# ---------------------------------------------------------------------------
def _add_mark(ctx, lineup_id, role, x, y, section="default"):
    """测试直接写 map_marks（地图资源属于 Valve 素材，不放进仓库/夹具）。"""
    from app.storage.workspace import WorkspaceRepository

    WorkspaceRepository(ctx.db).set_mark(
        lineup_id, role, x, y, section=section, resource_version="test"
    )


def test_map_query_start_and_target_modes(qt_app, ctx) -> None:
    from app.ui.main_window import MainWindow

    mirage = _mirage(ctx)
    near_start = ctx.lineups.create(LineupDraft(map_id=mirage.id, name="起点附近"))
    near_target = ctx.lineups.create(LineupDraft(map_id=mirage.id, name="落点附近"))
    _add_mark(ctx, near_start, "start", 0.30, 0.30)
    _add_mark(ctx, near_target, "target", 0.70, 0.70)

    window = MainWindow(ctx)
    window.show()
    page = window.library_page
    page.select_map(mirage.id)
    QApplication.processEvents()

    # 点选标记才筛选；即使空白位置接近标记，也不会按距离筛选。
    page._set_query_mode("start")
    page._on_map_clicked(0.32, 0.31)
    assert set(page._hits) == {near_start, near_target}
    page._select_point([m for m in page.radar._marks if m["role"] == "start"])
    QApplication.processEvents()
    assert near_start in page._hits and near_target not in page._hits

    page._set_query_mode("target")
    page._select_point([m for m in page.radar._marks if m["role"] == "target"])
    QApplication.processEvents()
    assert near_target in page._hits and near_start not in page._hits

    page._clear_map_query()
    QApplication.processEvents()
    assert near_start in page._hits and near_target in page._hits
    window.close()


def test_map_query_does_not_cross_floors(qt_app, ctx) -> None:
    from PySide6.QtGui import QPixmap

    from app.ui.main_window import MainWindow

    mirage = _mirage(ctx)
    upper = ctx.lineups.create(LineupDraft(map_id=mirage.id, name="上层道具"))
    lower = ctx.lineups.create(LineupDraft(map_id=mirage.id, name="下层道具"))
    _add_mark(ctx, upper, "start", 0.30, 0.30, section="default")
    _add_mark(ctx, lower, "start", 0.30, 0.30, section="lower")

    window = MainWindow(ctx)
    window.show()
    page = window.library_page
    page.select_map(mirage.id)
    QApplication.processEvents()
    # 白盒注入两层底图，模拟多楼层地图
    page.radar._pixmaps = {"default": QPixmap(64, 64), "lower": QPixmap(64, 64)}
    page.radar._section = "lower"
    page.radar._pixmap = page.radar._pixmaps["lower"]

    page._set_query_mode("start")
    page._select_point(page.radar._marker_groups(64, 64)[0])
    QApplication.processEvents()
    assert lower in page._hits
    assert upper not in page._hits, "不应跨楼层匹配"
    window.close()


def test_unassigned_filter(qt_app, ctx) -> None:
    from app.ui.main_window import MainWindow

    mirage = _mirage(ctx)
    unassigned = ctx.lineups.create(LineupDraft(map_id=mirage.id, name="待分配"))
    assigned = ctx.lineups.create(LineupDraft(map_id=mirage.id, name="已分配"))
    _add_mark(ctx, assigned, "start", 0.4, 0.4)

    window = MainWindow(ctx)
    window.show()
    page = window.library_page
    page.select_map(mirage.id)
    page.unassigned_check.setChecked(True)
    QApplication.processEvents()
    assert unassigned in page._hits and assigned not in page._hits
    page.unassigned_check.setChecked(False)
    window.close()


# ---------------------------------------------------------------------------
# P1 内联地图标注（不再弹独立窗口）
# ---------------------------------------------------------------------------
def test_inline_annotate_saves_and_shows(qt_app, ctx) -> None:
    from app.storage.workspace import WorkspaceRepository
    from app.ui.main_window import MainWindow

    mirage = _mirage(ctx)
    lineup_id = ctx.lineups.create(LineupDraft(map_id=mirage.id, name="内联标注"))
    window = MainWindow(ctx)
    window.show()
    page = window.library_page
    page.select_map(mirage.id)
    page.open_lineup_detail(lineup_id)
    QApplication.processEvents()

    class _MarkStub:
        def set_manual_mark(self, map_id, lid, role, x, y, section="default"):
            from app.storage.workspace import WorkspaceRepository

            WorkspaceRepository(ctx.db).set_mark(
                lid, role, x, y, section=section, resource_version="test"
            )

    page.map_resources.set_manual_mark = _MarkStub().set_manual_mark
    page._assign_position()
    QApplication.processEvents()
    assert page._annotate_mode is True
    assert page.annotate_bar_widget.isVisibleTo(page)
    page._on_map_clicked(0.25, 0.35)  # 起点
    page._set_annotate_role("target")
    page._on_map_clicked(0.75, 0.65)  # 落点
    page._save_annotate()
    QApplication.processEvents()

    marks = {
        m["role"]: (m["x"], m["y"])
        for m in WorkspaceRepository(ctx.db).marks(mirage.id)
        if m["lineup_id"] == lineup_id
    }
    assert marks["start"] == pytest.approx((0.25, 0.35))
    assert marks["target"] == pytest.approx((0.75, 0.65))
    assert page._annotate_mode is False
    assert page.result_stack.currentIndex() == 1, "保存后应回到教学详情"
    window.close()


def test_annotate_mode_does_not_filter(qt_app, ctx) -> None:
    from app.ui.main_window import MainWindow

    mirage = _mirage(ctx)
    lineup_id = ctx.lineups.create(LineupDraft(map_id=mirage.id, name="标注不筛选"))
    window = MainWindow(ctx)
    window.show()
    page = window.library_page
    page.select_map(mirage.id)
    page.open_lineup_detail(lineup_id)
    page._assign_position()
    before = list(page._hits)
    page._on_map_clicked(0.9, 0.9)
    QApplication.processEvents()
    assert page._hits == before, "标注模式下的点击不应触发道具筛选"
    assert "0.9" in page.map_state.text() or "标注模式" in page.map_state.text()
    page._cancel_annotate()
    window.close()


# ---------------------------------------------------------------------------
# P2 工具栏精简
# ---------------------------------------------------------------------------
def test_toolbar_is_simplified(qt_app, ctx) -> None:
    from app.ui.main_window import MainWindow

    window = MainWindow(ctx)
    window.show()
    page = window.library_page
    assert not hasattr(page, "start_filter"), "起点下拉应已移除"
    assert not hasattr(page, "target_filter"), "落点下拉应已移除"
    assert page.advanced_button.menu() is not None
    assert page.advanced_button.menu().actions()
    assert page.clear_button.isHidden() is True
    page.fav_check.setChecked(True)
    QApplication.processEvents()
    assert page.clear_button.isHidden() is False
    page._clear_filters()
    QApplication.processEvents()
    assert page.clear_button.isHidden() is True
    window.close()



def test_annotate_click_on_map_sets_mark_via_real_click(qt_app, ctx) -> None:
    """回归：标注模式下必须真的能点地图设点（不是只有处理函数能用）。"""
    from PySide6.QtGui import QPixmap

    from app.ui.main_window import MainWindow

    mirage = _mirage(ctx)
    lineup_id = ctx.lineups.create(LineupDraft(map_id=mirage.id, name="真实点击标注"))
    window = MainWindow(ctx)
    window.show()
    page = window.library_page
    page.select_map(mirage.id)
    page.open_lineup_detail(lineup_id)
    QApplication.processEvents()
    page._assign_position()
    QApplication.processEvents()

    pixmap = QPixmap(512, 512)
    pixmap.fill()
    page.radar.set_sections({"default": pixmap}, "default")
    page.radar.reset_view()
    QApplication.processEvents()

    viewport = page.radar.viewport()
    QTest.mouseClick(viewport, Qt.MouseButton.LeftButton, pos=viewport.rect().center())
    QApplication.processEvents()
    assert "start" in page._annotate_marks, "标注模式下点击地图没有设置起点"
    window.close()
