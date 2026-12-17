"""工作台控制栏和素材选择，使用离线元数据与合成媒体。"""
from __future__ import annotations

from PySide6.QtTest import QTest

from app.services.import_service import MediaImportService
from app.services.workbench_service import material_catalog, source_page
from app.ui.main_window import MainWindow
from app.ui.material_dialog import MaterialDialog
from tests.conftest import requires_ffmpeg
from tests.test_v144 import qt_app, wait_until


def test_bookmark_and_parsed_material(qt_app, ctx):
    win = MainWindow(ctx)
    win.show()
    win.nav.setCurrentRow(1)
    page = win.workbench_page
    url = "https://www.bilibili.com/video/BV1234567890?p=2&tracking=123"
    assert source_page(url) == url.split("&")[0]
    assert not source_page("file:///invalid")
    page._on_resolved(dict(url=url, title="链接测试",
                           parts=[dict(index=1, title="甲"), dict(index=2, title="乙")]))
    assert page.resolved_view.selection()[0] == 2
    page.resolved_view.rights_check.click()
    page.material_button.click()
    dialog = win.findChild(MaterialDialog)
    assert dialog.selected.category == "本次解析"
    assert dialog.player.isHidden() and not dialog.web.isHidden()
    dialog.primary.click()
    QTest.qWait(40)
    assert not page.resolved_view.rights_check.isChecked()
    assert not page.resolved_view.download_button.isEnabled()
    page.resolved_view.bookmark_button.click()
    assert len(material_catalog(ctx, page._parsed_materials)) == 1
    assert material_catalog(ctx, {})[0].category == "已存链接"
    assert not ctx.queue.active_ids()
    win.close()


@requires_ffmpeg
def test_transport_bar(qt_app, ctx, sample_video):
    asset, _ = MediaImportService(ctx).import_local(sample_video)
    win = MainWindow(ctx)
    win.resize(1280, 720)
    win.show()
    win.nav.setCurrentRow(1)
    page = win.workbench_page
    page._set_asset(asset.id)
    player = page.preview
    QTest.qWait(120)
    mid = player.play_button.mapTo(player, player.play_button.rect().center()).x()
    assert abs(mid - player.width()/2) <= 2
    player.play_button.click()
    assert wait_until(lambda: player.is_playing() and player.position() > 100)
    assert player.play_button.accessibleName() == "暂停"
    player.play_button.click()
    assert wait_until(lambda: not player.is_playing())
    player.set_position(1000)
    player.next_button.click()
    assert wait_until(lambda: player.position() > 1000)
    pos = player.position()
    player.prev_button.click()
    assert wait_until(lambda: player.position() < pos)
    player.fullscreen_button.click()
    assert win.isFullScreen()
    player.fullscreen_button.click()
    assert not win.isFullScreen()
    player.sound_button.click()
    assert player.volume_popup.isVisible()
    player.mute_button.click()
    assert player.audio.isMuted()
    player.volume.setValue(42)
    assert not player.audio.isMuted()
    player.volume_popup.hide()
    page.editor.zoom_slider.setValue(50)
    assert abs(page.editor.timeline.zoom - 10) < 0.001
    page.editor.zoom_reset_button.click()
    assert page.editor.zoom_slider.value() == 0
    win.close()


@requires_ffmpeg
def test_preview_before_switch_and_resume(qt_app, ctx, sample_video, sample_video_no_audio):
    service = MediaImportService(ctx)
    first, _ = service.import_local(sample_video, title="第一段")
    second, _ = service.import_local(sample_video_no_audio, title="第二段")
    win = MainWindow(ctx)
    win.show()
    win.nav.setCurrentRow(1)
    page = win.workbench_page
    page._set_asset(first.id)
    page.name_edit.setText("未发布草稿")
    page.set_in_point(500)
    page.set_out_point(1850)
    page._keep_range()
    page.material_button.click()
    dlg = win.findChild(MaterialDialog)
    dlg.search.setText("不存在")
    assert dlg.selected is None and dlg.primary.isHidden()
    dlg.search.setText("第二段")
    assert dlg.selected.asset.id == second.id
    assert dlg.player.current_path() == ctx.assets.absolute(second.relative_path)
    assert page.asset_id == first.id
    dlg.reject()
    QTest.qWait(50)
    assert page.name_edit.text() == "未发布草稿"
    page.material_button.click()
    dlg = win.findChild(MaterialDialog)
    dlg.search.setText("第二段")
    dlg.primary.click()
    QTest.qWait(50)
    assert page.asset_id == second.id
    page.material_button.click()
    dlg = win.findChild(MaterialDialog)
    dlg.filter.setCurrentText("可继续编辑")
    dlg.search.setText("第一段")
    dlg.primary.click()
    assert page.asset_id == first.id
    assert page.name_edit.text() == "未发布草稿" and page.segments[0].end_ms == 1850
    win.close()

def test_catalog_keeps_originals_and_excludes_rendered_outputs(ctx):
    from app.domain.enums import AssetKind, Platform, RightsStatus
    from app.domain.models import Asset, Source

    url = "https://www.bilibili.com/video/BV1234567890"
    source = ctx.sources.create(Source(id="", platform=Platform.BILIBILI, title="已下载示例",
                                       canonical_url=url, rights_status=RightsStatus.AUTHORIZED))
    MediaImportService(ctx).bookmark(url, title="同一链接")
    for index in range(10):
        ctx.assets_repo.create(Asset(id="", kind=AssetKind.VIDEO, relative_path=f"video/{index}.mp4",
                                     bytes=1, sha256=f"{index:064x}"))
    ctx.assets_repo.create(Asset(id="", kind=AssetKind.VIDEO, relative_path="clips/generated.mp4",
                                 bytes=1, sha256="e"*64, source_start_ms=0))
    path = ctx.assets.absolute("video/download.mp4")
    path.parent.mkdir(exist_ok=True, parents=True)
    path.write_bytes(b"a")
    ctx.assets_repo.create(Asset(id="", kind=AssetKind.VIDEO, relative_path="video/download.mp4",
                                 bytes=1, sha256="f"*64, source_id=source.id))
    entries = material_catalog(ctx, {})
    assert len(entries) == 11
    assert sum(e.path is None for e in entries) == 10
    assert next(e for e in entries if e.url == url).category == "已下载"


@requires_ffmpeg
def test_delete_current_requires_confirmation_and_keeps_original(qt_app, ctx, sample_video, monkeypatch):
    from PySide6.QtWidgets import QMessageBox
    from app.ui.workbench_page import WorkbenchState

    asset, _ = MediaImportService(ctx).import_local(sample_video)
    win = MainWindow(ctx)
    win.show()
    win.nav.setCurrentRow(1)
    page = win.workbench_page
    page._set_asset(asset.id)
    page.name_edit.setText("编辑进度")
    page.material_button.click()
    dlg = win.findChild(MaterialDialog)
    path = ctx.assets.absolute(asset.relative_path)
    original = sample_video.read_bytes()
    prompts = []
    responses = iter([QMessageBox.No, QMessageBox.Yes])
    monkeypatch.setattr(QMessageBox, "question", lambda *a: prompts.append(a[2]) or next(responses))
    monkeypatch.setattr(QMessageBox, "warning", lambda *a: prompts.append(a[2]))
    dlg.delete_button.click()
    assert "编辑进度" in prompts[0] and path.is_file()
    assert page.drafts.load(asset.id)["name"] == "编辑进度"
    dlg.delete_button.click()
    assert wait_until(dlg.isEnabled, 4000)
    assert dlg.items.count() == 0 and dlg.selected is None, prompts
    assert page.state == WorkbenchState.EMPTY and page.asset_id is None
    page.flush_draft()
    assert page.drafts.load(asset.id) is None and ctx.assets_repo.get(asset.id) is None
    assert not path.exists() and sample_video.read_bytes() == original
    dlg.reject()
    win.close()


@requires_ffmpeg
def test_delete_reference_guard_and_other_source(qt_app, ctx, sample_video, sample_video_no_audio, monkeypatch):
    from PySide6.QtWidgets import QMessageBox
    from app.domain.models import LineupDraft
    service = MediaImportService(ctx)
    active, _ = service.import_local(sample_video, title="正在剪辑")
    other, _ = service.import_local(sample_video_no_audio, title="第二段")
    mid = ctx.maps.find_by_name("de_mirage").id
    card = ctx.lineups.create(LineupDraft(name="已关联", map_id=mid, source_id=active.source_id))
    win = MainWindow(ctx)
    win.show()
    win.nav.setCurrentRow(1)
    page = win.workbench_page
    page._set_asset(active.id)
    page.material_button.click()
    dlg = win.findChild(MaterialDialog)
    seen = []
    monkeypatch.setattr(QMessageBox, "information", lambda *a: seen.append(a[2]))
    monkeypatch.setattr(QMessageBox, "question", lambda *a: QMessageBox.Yes)
    monkeypatch.setattr(QMessageBox, "warning", lambda *a: seen.append(a[2]))
    dlg.delete_button.click()
    assert "已关联" in seen[0] and ctx.assets.exists(active.relative_path)
    assert ctx.lineups.get(card) is not None
    dlg.search.setText("第二段")
    dlg.delete_button.click()
    assert wait_until(dlg.isEnabled, 4000)
    assert ctx.assets_repo.get(other.id) is None, seen
    assert page.asset_id == active.id and ctx.assets.exists(active.relative_path)
    dlg.reject()
    win.close()


def test_remove_bookmark_and_memory_preview(qt_app, ctx, monkeypatch):
    from PySide6.QtWidgets import QMessageBox
    win = MainWindow(ctx)
    win.show()
    win.nav.setCurrentRow(1)
    page = win.workbench_page
    monkeypatch.setattr(QMessageBox, "question", lambda *a: QMessageBox.Yes)
    for bookmark in (False, True):
        page._on_resolved(dict(url="https://www.bilibili.com/video/BV1234567890", title="视频"))
        if bookmark:
            page.resolved_view.bookmark_button.click()
        page.material_button.click()
        dlg = win.findChild(MaterialDialog)
        assert dlg.items.count() == 1
        dlg.delete_button.click()
        assert not material_catalog(ctx, page._parsed_materials) and dlg.delete_button.isHidden()
        dlg.reject()
        QTest.qWait(35)
    win.close()


@requires_ffmpeg
def test_locked_material_preserves_draft_and_video(ctx, sample_video, monkeypatch):
    from pathlib import Path
    import pytest
    from app.domain.errors import BusyError
    from app.services.workbench_service import WorkbenchDraftService, remove_material

    asset, _ = MediaImportService(ctx).import_local(sample_video)
    drafts = WorkbenchDraftService(ctx)
    drafts.save(asset.id, {"name": "未完成"})
    entry = material_catalog(ctx, {})[0]
    unlink = Path.unlink

    def locked(path, *args, **kwargs):
        if path == entry.path:
            raise PermissionError()
        return unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", locked)
    with pytest.raises(BusyError):
        remove_material(ctx, entry, {})
    assert entry.path.is_file() and ctx.assets_repo.get(asset.id)
    assert drafts.load(asset.id)["name"] == "未完成"
