"""跨库导入、重复更新、恶意归档和媒体校验。"""
from __future__ import annotations

import zipfile
from pathlib import Path

import pytest

from app.context import AppContext
from app.domain.enums import MediaRole, Platform, ReviewStatus, RightsStatus
from app.domain.errors import AppError, RightsBlockedError
from app.domain.models import LineupDraft, LineupMedia, Segment, Source
from app.services.clip_service import ClipService
from app.services.import_service import MediaImportService
from app.services.pack_exchange import PackExchange
from app.services.personal_guides import PersonalGuideService
from app.services.quick_lookup import QuickLookup
from app.storage.workspace import WorkspaceRepository
from tests.conftest import requires_ffmpeg


@pytest.fixture
def receiver(tmp_path):
    ctx = AppContext.create(tmp_path / "other", start_queue=False)
    yield ctx
    ctx.close()


def make_pack(ctx, source=None, media=None):
    mid = ctx.maps.find_by_name("de_mirage").id
    if not source:
        source = ctx.sources.create(Source("", Platform.LOCAL, title="私有源", rights_status=RightsStatus.AUTHORIZED)).id
    draft = LineupDraft(map_id=mid, name="测试卡片", instructions="第一版", source_id=source,
                        media=media or [], tags=["自用"])
    lid = ctx.lineups.create(draft)
    ctx.lineups.set_review_status(lid, ReviewStatus.PUBLISHED)
    WorkspaceRepository(ctx.db).set_mark(lid, "start", .2, .4, section="lower", resource_version="old")
    p = PersonalGuideService(ctx).save_pack(name="跨库测试", map_id=mid, lineup_ids=[lid], profile="practice",budget=80)
    return p["id"], lid, draft


def test_exchange_versions_and_personal_edits(ctx, receiver, tmp_path):
    pid, lid, draft = make_pack(ctx)
    sender, recipient = PackExchange(ctx), PackExchange(receiver)
    v1, v2, v3 = [tmp_path / f"{i}.nadepack" for i in range(3)]
    sender.export(v1, pid, author="作者")
    plan = recipient.preview(v1)
    assert plan["actions"][lid] == "new"
    assert "私有源".encode() not in v1.read_bytes()
    pack = recipient.apply(v1, plan["signature"])
    key = pack["lineup_ids"][0]
    assert key != lid and recipient.preview(v1)["actions"][lid] == "same"
    assert recipient.lookup.maps.marks(pack["map_id"])[0]["resource_version"] == "old"
    receiver.lineups.set_favorite(key, True)
    draft.instructions = "第二版"
    ctx.lineups.update(lid, draft)
    sender.export(v2, pid)
    plan = recipient.preview(v2)
    assert plan["actions"][lid] == "update"
    recipient.apply(v2, plan["signature"])
    assert receiver.lineups.get(key).favorite and receiver.lineups.get(key).instructions == "第二版"
    assert recipient.preview(v1)["actions"][lid] == "keep"
    draft.instructions = "第三版"
    ctx.lineups.update(lid, draft)
    sender.export(v3, pid)
    sig = recipient.preview(v3)["signature"]
    receiver.lineups.update(key, LineupDraft(map_id=pack["map_id"], name="个人改动", instructions="保留"))
    with pytest.raises(AppError):
        recipient.apply(v3, sig)
    plan = recipient.preview(v3)
    assert plan["actions"][lid] == "keep"
    recipient.apply(v3,plan["signature"])
    assert receiver.lineups.count() == 1 and receiver.lineups.get(key).instructions == "保留"


def test_refuse_unexpected_files_and_media(ctx, tmp_path):
    pid, _, _ = make_pack(ctx)
    target = tmp_path / "bad.nadepack"
    with pytest.raises(RightsBlockedError):
        PackExchange(ctx).export(target, pid, "full")
    PackExchange(ctx).export(target, pid)
    with zipfile.ZipFile(target, "a") as z:
        z.writestr("../escape.py", "unknown")
    with pytest.raises(AppError):
        PackExchange(ctx).preview(target)


@requires_ffmpeg
def test_clip_roundtrip_and_tampering(ctx, receiver, tmp_path, sample_video):
    asset, _ = MediaImportService(ctx).import_local(sample_video)
    clip = ClipService(ctx).render_clip(asset.id, [Segment(0,1600)], name="示例")
    pid, _, _ = make_pack(ctx, asset.source_id, [LineupMedia(clip.id, MediaRole.THROW)])
    file = tmp_path / "demo.nadepack"
    assert PackExchange(ctx).export(file, pid, "full", allow_redistribution=True) == 1
    target = PackExchange(receiver)
    bad = tmp_path / "invalid.nadepack"
    with zipfile.ZipFile(file) as z, zipfile.ZipFile(bad, "w") as other:
        for name in z.namelist():
            body = z.read(name)
            other.writestr(name, body + b"x" if name.endswith(".mp4") else body)
    with pytest.raises(AppError):
        target.apply(bad, target.preview(bad)["signature"])
    assert not receiver.lineups.count() and not receiver.assets_repo.list_all()
    pack = target.apply(file, target.preview(file)["signature"])
    path = QuickLookup(receiver).file(pack["lineup_ids"][0], "clip")
    info = receiver.probe.probe(path)
    assert 1450 < info.duration_ms < 1800 and info.has_audio and (info.width,info.height)==(320,240)
    assert len(receiver.assets_repo.list_all()) == 1


def test_drop_confirmation_and_quick_access(ctx, receiver, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QApplication, QMessageBox
    from app.ui.main_window import MainWindow
    app = QApplication.instance() or QApplication([])
    pid, _, _ = make_pack(ctx)
    path = tmp_path / "shared.nadepack"
    PackExchange(ctx).export(path, pid)
    receiver.settings.hotkey_enabled = False
    w = MainWindow(receiver)
    w.show()
    app.processEvents()
    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.StandardButton.No)
    w.import_pack(path)
    assert receiver.lineups.count() == 0
    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.StandardButton.Yes)
    w.import_pack(path)
    assert receiver.lineups.count() == 1
    panel = w.guide_panel
    assert panel.pack_combo.currentText() == "跨库测试"
    w.show_library()
    w.library_page.select_map(panel.map_combo.currentData())
    assert w.library_page.cards.count() == 1
    assert QuickLookup(receiver).catalog()["maps"][0]["count"] == 1
    w.close()


@requires_ffmpeg
@pytest.mark.parametrize("mode,slots", [("text", set()), ("images", {"stand"}), ("full", {"stand", "clip"})])
def test_three_sharing_modes(ctx, receiver, tmp_path, sample_video, mode, slots):
    original, _ = MediaImportService(ctx).import_local(sample_video)
    service = ClipService(ctx)
    photo = service.extract_frame(original.id, 450, name="测试图")
    clip = service.render_clip(original.id, [Segment(300, 2100)], name="测试片")
    pid, lid, _ = make_pack(ctx, original.source_id, [
        LineupMedia(photo.id, MediaRole.STAND), LineupMedia(clip.id, MediaRole.THROW)])
    WorkspaceRepository(ctx.db).set_mark(lid, "target", .6, .8, section="lower")
    path = tmp_path / f"{mode}.nadepack"
    assert PackExchange(ctx).export(path, pid, mode, allow_redistribution=mode != "text") == len(slots)
    exchange = PackExchange(receiver)
    preview = exchange.preview(path)
    assert receiver.lineups.count() == 0
    received = exchange.apply(path, preview["signature"])
    copied = receiver.lineups.get(received["lineup_ids"][0])
    assert copied.instructions == "第一版" and copied.tags == ["自用"]
    assert set(exchange.lookup.media(copied)) == slots
    assert len(receiver.assets_repo.list_all()) == len(slots)
    assert {m["role"] for m in exchange.lookup.maps.marks(copied.map_id)} == {"start", "target"}
    assert exchange.preview(path)["actions"][lid] == "same"
