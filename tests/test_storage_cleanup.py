"""离线验证释放副本、恢复原片和缓存引用保护。"""
from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from PySide6.QtWidgets import QDialog, QMessageBox

from app.domain.enums import AssetKind, GrenadeType, MediaRole, Side
from app.domain.errors import AppError, BusyError
from app.domain.models import Asset, LineupDraft, LineupMedia, PracticeEvent, Segment
from app.services.clip_service import ClipService
from app.services.import_service import MediaImportService
from app.services.lineup_service import LineupService, WorkbenchInput
from app.services.save_pipeline import SavePipeline
from app.services.storage_service import StorageService
from app.services.workbench_service import WorkbenchDraftService, material_catalog
from app.storage.paths import sha256_file
from app.storage.workspace import WorkspaceRepository
from app.ui.main_window import MainWindow
from app.ui.material_dialog import MaterialDialog
from app.ui.storage_panel import CleanupDialog
from tests.conftest import requires_ffmpeg
from tests.test_v144 import qt_app, wait_until

pytestmark = requires_ffmpeg


def prepared(ctx, video, name="第一张", start=300):
    original, _ = MediaImportService(ctx).import_local(video)
    frame = ClipService(ctx).extract_frame(original.id, start, name="截图")
    pipeline = SavePipeline(ctx)
    segments = [Segment(start, start + 1500)]
    data = WorkbenchInput(map_id=ctx.maps.find_by_name("de_mirage").id, name=name,
                          grenade_type=GrenadeType.SMOKE, side=Side.T, source_asset_id=original.id,
                          segments=segments, media=[LineupMedia(frame.id, MediaRole.STAND)])
    lid = pipeline.save_draft(data)
    outcome = pipeline.render_and_publish(lineup_id=lid, asset_id=original.id, segments=segments, name=name)
    assert outcome.ok
    return lid, original, ClipService(ctx).asset_path(outcome.clip_asset_id)


def test_release_two_cards_and_restore(ctx, sample_video):
    lid, original, clip = prepared(ctx, sample_video)
    second, _, clip2 = prepared(ctx, sample_video, "第二张", 2600)
    store = StorageService(ctx)
    assert len(list((ctx.assets.root / "video").rglob("*.mp4"))) == 1
    state = WorkspaceRepository(ctx.db)
    state.set_mark(lid, "start", .1, .5)
    ctx.practice.add(PracticeEvent(0, lid, "", success=True))
    ctx.lineups.set_favorite(lid, True)
    drafts = WorkbenchDraftService(ctx)
    drafts.save(original.id, {"name": "编辑中"})
    entry = store.inventory().originals[0]
    plan = store.prepare(entry)
    assert len(plan.cards) == 2 and plan.original.size == sample_video.stat().st_size
    store.release(entry, plan)
    assert not entry.path.exists() and sample_video.exists() and not material_catalog(ctx, {})
    assert drafts.latest_asset() is None and ctx.assets_repo.get(original.id) is None
    assert ctx.lineups.get(lid).favorite and ctx.practice.for_lineup(lid)[0].success
    assert state.marks(ctx.lineups.get(lid).map_id)[0]["x"] == .1
    service = LineupService(ctx)
    for key, path in [(lid, clip), (second, clip2)]:
        assert service.teaching_clip(key)[0] == path == service.playback_source(key)[0]
        assert service.media_paths(ctx.lineups.get(key))["stand"][0].is_file()
        info = ctx.probe.probe(path)
        assert 1350 < info.duration_ms < 1700 and info.has_audio and (info.width, info.height) == (320, 240)
    with pytest.raises(AppError, match="重新导入"):
        service.regenerate_clip(lid)
    restored, _ = MediaImportService(ctx).import_local(sample_video)
    assert restored.id == original.id == drafts.latest_asset()
    assert drafts.load(restored.id)["name"] == "编辑中"
    assert service.edit_target(second)[1][0].start_ms == 2600
    assert service.regenerate_clip(second)[0].is_file()


def test_recheck_and_lock(ctx, sample_video, monkeypatch):
    lid, original, clip = prepared(ctx, sample_video)
    service = StorageService(ctx)
    entry = service.inventory().originals[0]
    plan = service.prepare(entry)
    with monkeypatch.context() as m:
        m.setattr(Path, "unlink", lambda *a, **kw: (_ for _ in ()).throw(PermissionError()))
        with pytest.raises(BusyError):
            service.release(entry, plan)
    assert ctx.assets_repo.get(original.id) and entry.path.is_file()
    second = ctx.lineups.create(LineupDraft(map_id=ctx.lineups.get(lid).map_id, name="未完成",
                                            source_id=original.source_id))
    with pytest.raises(AppError, match="未完成"):
        service.release(entry, plan)
    ctx.lineups.delete(second)
    clip.write_bytes(b"invalid")
    with pytest.raises(AppError):
        service.release(entry, plan)
    with pytest.raises(AppError):
        service.prepare(entry)
    clip.unlink()
    assert not service.check_batch([entry])[0] and entry.path.is_file()


def test_orphans_and_annotation_protection(ctx, sample_video):
    lid, original, clip = prepared(ctx, sample_video)
    service = StorageService(ctx)
    path = ctx.assets.absolute(original.relative_path)
    extra = path.with_name("123456789abc_copy.mp4")
    shutil.copyfile(path, extra)
    foreign = path.with_name("my-video.mp4")
    shutil.copyfile(path, foreign)
    preview = ctx.assets.cache_dir / "annot_1234567890.png"
    preview.write_bytes(b"annotated")
    asset = ctx.assets_repo.create(Asset("", AssetKind.IMAGE, ctx.assets.relative(preview),
                                         sha256_file(preview), preview.stat().st_size))
    proxy = ctx.assets.cache_dir / "proxy_test.mp4"
    proxy.write_bytes(b"cached")
    other = ctx.assets.cache_dir / "personal.txt"
    other.write_bytes(b"leave")
    old = ClipService(ctx).extract_frame(original.id, 3900, name="过期")
    inventory = service.inventory()
    candidate = next(f for f in inventory.disposable["cache"] if f.asset_id == asset.id)
    frame = next(f for f in inventory.disposable["orphan"] if f.asset_id == old.id)
    image = ctx.lineups.get(lid).media_of(MediaRole.STAND)[0]
    image.annotation_json = '{"preview_asset_id":"' + asset.id + '"}'
    ctx.lineups.edit_details(lid, image=image)
    with pytest.raises(AppError):
        service.discard(candidate, "cache")
    WorkbenchDraftService(ctx).save(original.id, {"frame": old.id})
    with pytest.raises(AppError):
        service.discard(frame, "orphan")
    inventory = service.inventory()
    assert candidate not in inventory.disposable["cache"]
    assert frame not in inventory.disposable["orphan"]
    files = service.duplicates(inventory.disposable["duplicate"])
    assert len(files) == 1
    service.discard(files[0], "duplicate")
    service.discard(inventory.disposable["cache"][0], "cache")
    assert not proxy.exists() and not extra.exists()
    assert all(file.exists() for file in [path, foreign, other, preview, clip, sample_video])


@pytest.mark.parametrize("batch", [False, True])
def test_release_from_ui_and_cancel(qt_app, ctx, sample_video, monkeypatch, batch):
    lid, original, clip = prepared(ctx, sample_video)
    window = MainWindow(ctx)
    window.show()
    window.nav.setCurrentRow(1)
    page = window.workbench_page
    page._set_asset(original.id)
    page.name_edit.setText("保留进度")
    path = ctx.assets.absolute(original.relative_path)
    notices = []
    monkeypatch.setattr(QMessageBox, "information", lambda *a: notices.append(a[2]))
    monkeypatch.setattr(QMessageBox, "warning", lambda *a: notices.append(a[2]))
    if batch:
        window.nav.setCurrentRow(3)
        settings = window.settings_page
        settings.sections.setCurrentIndex(3)
        panel = settings.storage_panel
        assert panel.actions["original"].isEnabled()
        results = iter([QDialog.Rejected, QDialog.Accepted])
        def choose(dialog):
            assert "第一张" in dialog.items.item(0).text()
            dialog.all.click()
            assert not dialog.confirm.isEnabled()
            dialog.all.click()
            return next(results)
        monkeypatch.setattr(CleanupDialog, "exec", choose)
        button = panel.actions["original"]
    else:
        page.material_button.click()
        dialog = window.findChild(MaterialDialog)
        button = dialog.delete_button
        answers = iter([QMessageBox.No, QMessageBox.Yes])
        monkeypatch.setattr(QMessageBox, "question", lambda *a: notices.append(a[2]) or next(answers))
    button.click()
    assert path.is_file()
    button.click()
    assert wait_until(lambda: page.asset_id is None, 3500), notices
    assert not path.exists() and clip.exists() and ctx.lineups.get(lid).is_ready
    assert page.drafts.load(original.id)["name"] == "保留进度"
    if not batch:
        dialog.reject()
    window.close()


def test_prevent_duplicate_video_and_picture_before_copy(ctx, sample_video, monkeypatch):
    imports = MediaImportService(ctx)
    video, _ = imports.import_local(sample_video)
    image = ClipService(ctx).extract_frame(video.id, 500, name="画面")
    path = ctx.assets.absolute(image.relative_path)
    def reject_copy(*args, **kwargs):
        pytest.fail("不应复制已存在的文件")
    monkeypatch.setattr(ctx.assets, "import_file", reject_copy)
    assert imports.import_local(sample_video)[0].id == video.id
    assert imports.import_picture(path).id == image.id


def test_only_original_no_active_file_links(ctx, sample_video):
    lid, original, _ = prepared(ctx, sample_video)
    store = StorageService(ctx)
    entry = store.inventory().originals[0]
    plan = store.prepare(entry)
    ctx.lineups.add_media(lid, LineupMedia(original.id, MediaRole.RESULT))
    with pytest.raises(AppError, match="直接使用"):
        store.release(entry, plan)
    assert entry.path.exists()
