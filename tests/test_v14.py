"""V1.4 回归：统一道具模型、工作台三选项卡、地图/图片标注、联动与双向编辑。"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from app.domain.enums import GrenadeType, MediaRole, Side, ThrowMethod  # noqa: E402
from app.domain.models import LineupDraft, LineupMedia, Segment  # noqa: E402
from app.services.clip_service import ClipService  # noqa: E402
from app.services.import_service import MediaImportService  # noqa: E402
from app.services.lineup_service import LineupService, WorkbenchInput  # noqa: E402
from app.services.save_pipeline import SavePipeline  # noqa: E402
from app.services.search_service import SearchFilters, SearchService  # noqa: E402
from app.storage.migrations import LATEST_VERSION  # noqa: E402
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


# ---------------------------------------------------------------------------
# 数据模型
# ---------------------------------------------------------------------------
def test_v4_schema_adds_unified_fields(ctx) -> None:
    assert ctx.db.current_version() == LATEST_VERSION == 5
    row = ctx.db.query_one("SELECT * FROM lineups LIMIT 1")
    columns = {r["name"] for r in ctx.db.query("PRAGMA table_info(lineups)")}
    assert {"aliases", "preferred", "pipeline_status", "map_resource_version", "failure_reason"} <= columns
    media_columns = {r["name"] for r in ctx.db.query("PRAGMA table_info(lineup_media)")}
    assert "annotation_json" in media_columns
    assert row is None  # 空库


def test_aliases_participate_in_search(ctx) -> None:
    mirage = ctx.maps.find_by_name("de_mirage")
    lineup_id = ctx.lineups.create(
        LineupDraft(
            map_id=mirage.id,
            name="窗口烟",
            aliases="VIP smoke,window smoke,窗口封锁",
        )
    )
    search = SearchService(ctx)
    assert search.search("窗口封锁")[0].lineup.id == lineup_id
    assert search.search("vipsmoke")[0].lineup.id == lineup_id  # 归一化后匹配
    lineup = ctx.lineups.get(lineup_id)
    assert lineup.alias_list == ["VIP smoke", "window smoke", "窗口封锁"]


def test_legacy_preference_does_not_outrank_favorite(ctx) -> None:
    mirage = ctx.maps.find_by_name("de_mirage")
    target = next(a for a in ctx.maps.areas(mirage.id) if a.label == "窗口")
    first = ctx.lineups.create(LineupDraft(map_id=mirage.id, name="方案A", target_area_id=target.id))
    second = ctx.lineups.create(LineupDraft(map_id=mirage.id, name="方案B", target_area_id=target.id))
    other = ctx.lineups.create(LineupDraft(map_id=mirage.id, name="别处", target_area_id=None))
    # 旧库保留字段兼容，但该字段不再参与排序。
    ctx.db.execute("UPDATE lineups SET preferred=1 WHERE id=?", (second,))
    ctx.lineups.set_favorite(first, True)
    hits = SearchService(ctx).search("", SearchFilters(map_id=mirage.id, target_area_id=target.id))
    assert hits[0].lineup.id == first


def test_duplicate_copies_media_and_marks_without_affecting_original(ctx) -> None:
    mirage = ctx.maps.find_by_name("de_mirage")
    lineup_id = ctx.lineups.create(
        LineupDraft(map_id=mirage.id, name="复制源", aliases="alias1", tags=["x"])
    )
    from app.storage.workspace import WorkspaceRepository

    repo = WorkspaceRepository(ctx.db)
    repo.set_mark(lineup_id, "start", 0.2, 0.3)
    repo.set_mark(lineup_id, "target", 0.7, 0.8)
    new_id = LineupService(ctx).duplicate(lineup_id)
    assert new_id != lineup_id
    assert ctx.lineups.get(lineup_id) is not None
    copied = ctx.lineups.get(new_id)
    assert "副本" in copied.name
    assert copied.aliases == "alias1"
    marks = {m["role"]: (m["x"], m["y"]) for m in repo.marks(mirage.id) if m["lineup_id"] == new_id}
    assert marks == {"start": (0.2, 0.3), "target": (0.7, 0.8)}
    # 删除副本不影响原卡片
    LineupService(ctx).delete(new_id)
    assert ctx.lineups.get(lineup_id) is not None


def test_image_only_lineup_publishes_without_video(ctx, tmp_path: Path) -> None:
    mirage = ctx.maps.find_by_name("de_mirage")
    image = tmp_path / "aim.png"
    from tests.test_v12 import _make_png

    _make_png(image, "320x180", "0x2a3340")
    target, digest, size, kind = ctx.assets.import_file(image)
    from app.domain.models import Asset

    asset = ctx.assets_repo.create(
        Asset(id="", kind=kind, relative_path=ctx.assets.relative(target), sha256=digest, bytes=size)
    )
    source = ctx.sources.create(
        __import__("app.domain.models", fromlist=["Source"]).Source(
            id="", platform=__import__("app.domain.enums", fromlist=["Platform"]).Platform.LOCAL,
            title="图片来源", rights_status=__import__("app.domain.enums", fromlist=["RightsStatus"]).RightsStatus.AUTHORIZED,
        )
    )
    service = LineupService(ctx)
    data = WorkbenchInput(
        map_id=mirage.id,
        name="图文道具",
        grenade_type=GrenadeType.SMOKE,
        side=Side.T,
        instructions="站在 A 点长椅，准星对屋檐。",
        media=[LineupMedia(asset_id=asset.id, role=MediaRole.AIM, display_order=0)],
        tags=["图文"],
    )
    lineup_id = service.create_image_only(data, source.id)
    pipeline = SavePipeline(ctx)
    assert pipeline.validate(data) == []
    outcome = pipeline.publish_without_video(lineup_id)
    assert outcome.published is True
    saved = ctx.lineups.get(lineup_id)
    assert saved.review_status.value == "published"
    assert saved.pipeline_status == "ready"
    assert "images" in saved.teaching_kinds and "text" in saved.teaching_kinds
    assert "video" not in saved.teaching_kinds


@requires_ffmpeg
def test_render_failure_marks_pipeline_failed_and_keeps_draft(ctx, sample_video: Path) -> None:
    from app.domain.enums import JobKind

    asset, _ = MediaImportService(ctx).import_local(sample_video)
    mirage = ctx.maps.find_by_name("de_mirage")
    data = WorkbenchInput(
        map_id=mirage.id,
        name="失败渲染",
        grenade_type=GrenadeType.SMOKE,
        side=Side.T,
        source_asset_id=asset.id,
        segments=[Segment(1000, 3000)],
    )
    lineup_id = SavePipeline(ctx).save_draft(data)
    job_id = ctx.queue.submit(
        JobKind.SAVE_LINEUP,
        {
            "lineup_id": lineup_id,
            "asset_id": asset.id,
            "segments": [{"start_ms": 3000, "end_ms": 1000}],  # 反向区间 → 渲染失败
            "name": "失败渲染",
        },
    )
    assert ctx.queue.wait_idle(30000)
    record = ctx.jobs_repo.get(job_id)
    assert record.state == "failed"
    lineup = ctx.lineups.get(lineup_id)
    assert lineup is not None
    assert lineup.pipeline_status == "failed"
    assert lineup.failure_reason
    assert lineup.review_status.value == "draft"
    assert not lineup.media_of(MediaRole.THROW)


# ---------------------------------------------------------------------------
# 工作台统一编辑区与联动编辑
# ---------------------------------------------------------------------------
def test_workbench_unified_editor_and_fields(qt_app, ctx) -> None:
    from app.ui.main_window import MainWindow

    window = MainWindow(ctx)
    page = window.workbench_page
    assert page.editor.basic_card.parent() == page.editor.stills_card.parent()
    assert page.editor.player.seek_slider.isHidden()
    assert page.editor.player.time_label.isHidden()
    assert hasattr(page.editor, "aliases_edit")
    assert not hasattr(page.editor, "preferred_check")
    # 右侧保存区保留核心操作
    texts = [
        page.editor.bottom_bar.itemAt(i).widget().text()
        for i in range(page.editor.bottom_bar.count())
        if page.editor.bottom_bar.itemAt(i).widget() is not None
    ]
    assert [t for t in texts if "保存" in t] == ["保存并制作下一个"]
    assert not hasattr(page.editor, "save_next_button")
    assert "新建道具" in texts
    window.close()


@requires_ffmpeg
def test_workbench_open_lineup_for_edit_restores_source_and_range(qt_app, ctx, sample_video: Path) -> None:
    from app.ui.main_window import MainWindow

    asset, _ = MediaImportService(ctx).import_local(sample_video)
    mirage = ctx.maps.find_by_name("de_mirage")
    service = LineupService(ctx)
    lineup_id = service.save(
        WorkbenchInput(
            map_id=mirage.id,
            name="可回编",
            grenade_type=GrenadeType.SMOKE,
            side=Side.T,
            source_asset_id=asset.id,
            segments=[Segment(1000, 2500)],
        )
    )
    window = MainWindow(ctx)
    page = window.workbench_page
    page.open_lineup_for_edit(lineup_id)
    QApplication.processEvents()
    assert page._lineup_id == lineup_id
    assert page.asset_id == asset.id
    assert [s.start_ms for s in page.segments] == [1000] or page._in_point == 1000
    assert page._in_point == 1000 and page._out_point == 2500
    assert page.name_edit.text() == "可回编"
    window.close()


# ---------------------------------------------------------------------------
# 图片标注
# ---------------------------------------------------------------------------
@requires_ffmpeg
def test_image_annotator_saves_json_and_preview(qt_app, ctx, tmp_path: Path) -> None:
    from tests.test_v12 import _make_png
    from app.ui.image_annotator import AnnotationItem, ImageAnnotatorDialog

    mirage = ctx.maps.find_by_name("de_mirage")
    image_path = tmp_path / "stand.png"
    _make_png(image_path, "640x360", "0x33403a")
    target, digest, size, kind = ctx.assets.import_file(image_path)
    from app.domain.models import Asset

    asset = ctx.assets_repo.create(
        Asset(id="", kind=kind, relative_path=ctx.assets.relative(target), sha256=digest, bytes=size)
    )
    lineup_id = ctx.lineups.create(
        LineupDraft(
            map_id=mirage.id,
            name="标注卡",
            media=[LineupMedia(asset_id=asset.id, role=MediaRole.STAND, display_order=0)],
        )
    )
    media = ctx.lineups.get(lineup_id).media_of(MediaRole.STAND)[0]
    dialog = ImageAnnotatorDialog(ctx, lineup_id, media)
    dialog.items = [
        AnnotationItem("arrow", 50, 50, 200, 120),
        AnnotationItem("circle", 220, 80, 320, 180),
        AnnotationItem("text", 30, 300, 30, 300, "测试标注"),
    ]
    dialog._save()
    saved = ctx.lineups.get(lineup_id).media_of(MediaRole.STAND)[0]
    payload = json.loads(saved.annotation_json)
    assert payload["format"] == "nadeassist-annotations/1"
    assert len(payload["items"]) == 3
    preview = ctx.assets_repo.get(payload["preview_asset_id"])
    assert preview is not None and ctx.assets.exists(preview.relative_path)
    dialog.close()


# ---------------------------------------------------------------------------
# 教学详情组件
# ---------------------------------------------------------------------------
def test_teaching_detail_hides_empty_tabs(qt_app, ctx) -> None:
    from app.ui.widgets.teaching_detail import TeachingData, TeachingDetailWidget

    widget = TeachingDetailWidget(ctx)
    mirage = ctx.maps.find_by_name("de_mirage")
    lineup_id = ctx.lineups.create(
        LineupDraft(map_id=mirage.id, name="纯文字", instructions="按左键直接投")
    )
    widget.set_lineup(ctx.lineups.get(lineup_id))
    assert widget.video_section.isHidden() is True, '没有短片时不应显示视频区'
    assert widget.player.is_playing() is False
    widget.close()


def test_hotkey_uses_library_teaching(qt_app, ctx) -> None:
    from app.ui.main_window import MainWindow

    mirage = ctx.maps.find_by_name("de_mirage")
    lid = ctx.lineups.create(LineupDraft(map_id=mirage.id, name="快捷查询卡片"))
    main = MainWindow(ctx)
    main.show_library()
    window = main.library_page
    window.open_lineup_detail(lid)
    assert window.teaching.data.lineup_id == lid
    assert window.teaching.video_section is not None
    main.close()


# ---------------------------------------------------------------------------
# 道具库联动
# ---------------------------------------------------------------------------
def test_library_add_menu_and_simplified_detail(qt_app, ctx) -> None:
    from app.ui.main_window import MainWindow

    mirage = ctx.maps.find_by_name("de_mirage")
    lineup_id = ctx.lineups.create(LineupDraft(map_id=mirage.id, name="首选测试"))
    window = MainWindow(ctx)
    page = window.library_page
    page.select_map(mirage.id)
    page.select_lineup(lineup_id)
    QApplication.processEvents()
    assert page.add_button.menu() is not None and page.add_button.menu().actions()
    assert len(page.add_button.menu().actions()) == 2
    assert not hasattr(page, "btn_more")
    assert [a.text() for a in page.btn_verify.menu().actions()] == ["标记已验证", "标记存疑"]
    assert page.btn_delete.text() == "删除"
    assert not hasattr(page, "btn_practice") and not hasattr(page, "badge_review")
    assert page.badge_verification.text() == "未验证"
    window.close()


def test_library_draws_connection_for_selected_lineup(qt_app, ctx) -> None:
    from app.ui.main_window import MainWindow
    from app.storage.workspace import WorkspaceRepository

    mirage = ctx.maps.find_by_name("de_mirage")
    lineup_id = ctx.lineups.create(LineupDraft(map_id=mirage.id, name="连线测试"))
    repo = WorkspaceRepository(ctx.db)
    repo.set_mark(lineup_id, "start", 0.2, 0.2)
    repo.set_mark(lineup_id, "target", 0.8, 0.8)
    window = MainWindow(ctx)
    page = window.library_page
    page.select_map(mirage.id)
    page.select_lineup(lineup_id)
    QApplication.processEvents()
    assert page.radar._connection is not None
    window.close()


# ---------------------------------------------------------------------------
# 保存反馈与入库联动（v1.4.1 修复）
# ---------------------------------------------------------------------------
@requires_ffmpeg
def test_empty_save_keeps_workbench_progress(qt_app, ctx, sample_video: Path) -> None:
    """没有可教学内容时只保存工作区，避免空卡片污染道具库。"""
    from app.ui.main_window import MainWindow
    from app.ui.workbench_page import WorkbenchState

    window = MainWindow(ctx)
    page = window.workbench_page
    window.nav.setCurrentRow(1)
    page._import_local_path(str(sample_video))
    assert wait_until(lambda: page.state is WorkbenchState.EDITING)
    page.name_edit.setText("空内容道具")
    before = ctx.lineups.count()
    page._save_card(publish=True)
    QApplication.processEvents()
    assert ctx.lineups.count() == before
    assert page.drafts.load(page.asset_id)["name"] == "空内容道具"
    assert page.editor.save_banner.isHidden() is False
    text = page.editor.save_banner.text()
    assert "编辑进度" in text and ("教学图片" in text or "操作说明" in text)
    window.close()


@requires_ffmpeg
def test_save_draft_allows_empty_and_appears_in_library(qt_app, ctx, sample_video: Path) -> None:
    from app.ui.main_window import MainWindow
    from app.ui.workbench_page import WorkbenchState

    window = MainWindow(ctx)
    page = window.workbench_page
    library = window.library_page
    window.nav.setCurrentRow(1)
    page._import_local_path(str(sample_video))
    assert wait_until(lambda: page.state is WorkbenchState.EDITING)
    page.name_edit.setText("空草稿道具")
    saved: list[tuple[str, int]] = []
    page.lineup_saved.connect(lambda lid, mid: saved.append((lid, mid)))
    page._save_card(publish=False)
    QApplication.processEvents()
    lineup = ctx.lineups.get(page._lineup_id)
    assert lineup is not None and lineup.review_status.value == "draft"
    assert saved and saved[0][0] == lineup.id
    assert "编辑进度已保留" in page.editor.save_banner.text()
    # 道具库能切到该地图并选中这张草稿
    library.focus_saved_lineup(lineup.id, lineup.map_id)
    QApplication.processEvents()
    assert page.editor.strip.count() >= 1
    assert library._current_map_id == lineup.map_id
    window.close()


@requires_ffmpeg
def test_save_with_instructions_only_publishes_and_focuses_library(
    qt_app, ctx, sample_video: Path
) -> None:
    from app.ui.main_window import MainWindow
    from app.ui.workbench_page import WorkbenchState

    window = MainWindow(ctx)
    page = window.workbench_page
    library = window.library_page
    window.nav.setCurrentRow(1)
    page._import_local_path(str(sample_video))
    assert wait_until(lambda: page.state is WorkbenchState.EDITING)
    page.name_edit.setText("纯说明道具")
    page.instructions_edit.setPlainText("站在 A 点长椅，准星对准屋檐，按左键投。")
    focus_calls: list[tuple[str, int]] = []
    page.lineup_saved.connect(lambda lid, mid: focus_calls.append((lid, mid)))
    page.editor.save_button.click()
    QApplication.processEvents()
    assert len(focus_calls) == 1
    assert page._lineup_id is None and not page.name_edit.text()
    assert not page.instructions_edit.toPlainText()
    lineup = ctx.lineups.get(focus_calls[0][0])
    assert lineup is not None
    assert lineup.review_status.value == "published", lineup.failure_reason
    assert lineup.pipeline_status == "ready"
    assert focus_calls and focus_calls[0][1] == lineup.map_id
    assert "已保存到道具库" in page.editor.save_banner.text()
    window.close()


# ---------------------------------------------------------------------------
# 按钮接线回归（v1.4 重构底栏时曾丢失 clicked 连接）
# ---------------------------------------------------------------------------
@requires_ffmpeg
def test_save_buttons_are_actually_wired(qt_app, ctx, sample_video: Path) -> None:
    from PySide6.QtTest import QTest

    from app.ui.main_window import MainWindow
    from app.ui.workbench_page import WorkbenchState

    window = MainWindow(ctx)
    window.show()
    page = window.workbench_page
    window.nav.setCurrentRow(1)
    page._import_local_path(str(sample_video))
    assert wait_until(lambda: page.state is WorkbenchState.EDITING, 20000)
    page.name_edit.setText("按钮接线验证")
    before = ctx.lineups.count()

    assert not hasattr(page.editor, "save_draft_button")
    # 唯一保存按钮先渲染入库，成功后再开始下一张。
    page.set_in_point(1000)
    page.set_out_point(2500)
    QTest.mouseClick(page.editor.save_button, Qt.MouseButton.LeftButton)
    lid = page._lineup_id
    assert lid and not page.editor.save_button.isEnabled()
    assert wait_until(lambda: page._save_job_id is None, 30000)
    assert ctx.lineups.count() == before + 1
    assert page._lineup_id is None and page.editor.save_button.isEnabled()
    assert not page.name_edit.text() and not page.stills and not page.segments
    assert page._in_point == page._out_point == 0
    assert page.drafts.load(page.asset_id)["lineup_id"] is None
    lineup = ctx.lineups.get(lid)
    assert lineup is not None
    assert lineup.review_status.value == "published"
    window.close()


@requires_ffmpeg
def test_save_button_rejects_empty_card(qt_app, ctx, sample_video: Path) -> None:
    from PySide6.QtTest import QTest

    from app.ui.main_window import MainWindow
    from app.ui.workbench_page import WorkbenchState

    window = MainWindow(ctx)
    window.show()
    page = window.workbench_page
    window.nav.setCurrentRow(1)
    page._import_local_path(str(sample_video))
    assert wait_until(lambda: page.state is WorkbenchState.EDITING, 20000)
    page.name_edit.setText("无内容也可先存")
    before = ctx.lineups.count()
    QTest.mouseClick(page.editor.save_button, Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    assert ctx.lineups.count() == before
    assert "编辑进度" in page.editor.save_banner.text()
    assert page.editor.save_banner.isHidden() is False
    window.close()
