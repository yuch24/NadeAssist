"""详情编辑保留剪辑关系，播放器与教学图片交互回归。"""
from __future__ import annotations

from pathlib import Path

import pytest

pytest.importorskip("PySide6")
from PySide6.QtCore import QPoint, Qt, QTimer
from PySide6.QtGui import QPixmap
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QInputDialog, QMessageBox

from app.domain.enums import MediaRole
from app.ui.main_window import MainWindow
from app.ui.widgets.teaching_detail import TeachingData, TeachingDetailWidget
from app.ui.widgets.teaching_photos import PhotoViewer
from tests.conftest import requires_ffmpeg
from tests.test_v144 import _make_clip_lineup, qt_app, wait_until


def _photo(folder: Path, color: str) -> Path:
    path = folder / (color + ".png")
    pic = QPixmap(320, 180)
    pic.fill(color)
    assert pic.save(str(path))
    return path


@requires_ffmpeg
def test_rename_segmented_card(qt_app, ctx, sample_video, monkeypatch, tmp_path) -> None:
    lid, _, outcome = _make_clip_lineup(ctx, sample_video)
    window = MainWindow(ctx)
    page = window.library_page
    page.lineups.set_favorite(lid, True)
    from app.services.search_service import SearchService

    other_search = SearchService(ctx)
    before = page.lineups.get(lid)
    assert other_search.search(before.name)
    monkeypatch.setattr("app.storage.repositories.utc_now", lambda: before.updated_at)
    sources = ctx.lineups.segment_sources(lid)
    assert sources
    answers = iter([("  新名称 ", True), ("   ", True), ("再次修改", True)])
    warnings = []
    monkeypatch.setattr(QInputDialog, "getText", lambda *a, **kw: next(answers))
    monkeypatch.setattr(QMessageBox, "warning", lambda *a: warnings.append(a[2]))
    try:
        window.show()
        page.focus_saved_lineup(lid)
        assert "加入个人道具包…" in [a.text() for a in page.detail_title.actions()]
        page.btn_edit.menu().actions()[0].trigger()
        assert page.detail_title.text() == "新名称"
        assert other_search.search("新名称")[0].lineup.id == lid
        assert page.cards.item(page._row_of(lid)).data(Qt.UserRole + 1)["title"] == "新名称"
        QTest.mouseDClick(page.detail_title, Qt.LeftButton)
        assert warnings and page.lineups.get(lid).name == "新名称"
        QTest.mouseDClick(page.detail_title, Qt.LeftButton)
        page.lineups.edit_instructions(lid, "说明")
        page.lineups.replace_image(lid, MediaRole.THROW, _photo(tmp_path, "green"))
        after = page.lineups.get(lid)
        assert after.name == "再次修改" and after.instructions == "说明"
        assert after.favorite and after.tags == before.tags
        assert after.verification_status == before.verification_status
        assert after.source_id == before.source_id
        assert ctx.lineups.segment_sources(lid) == sources
        assert any(m.asset_id == outcome.clip_asset_id for m in after.media_of(MediaRole.THROW))
        path, _ = page.lineups.teaching_clip(lid)
        info = ctx.probe.probe(path)
        assert 1300 <= info.duration_ms <= 1700
        assert (info.width, info.height) == (320, 240) and info.has_audio
    finally:
        window.close()


def _view_photo(widget, index: int) -> None:
    states = []

    def inspect() -> None:
        viewer = QApplication.activeModalWidget()
        if viewer is None:
            return
        try:
            if isinstance(viewer, PhotoViewer):
                states.append((viewer.index, widget.player.is_playing()))
                QTest.keyClick(viewer, Qt.Key_Right)
                states.append(viewer.index)
        finally:
            viewer.close()

    QTimer.singleShot(60, inspect)
    widget.quick_page.buttons[index].click()
    assert states == [(index, False), (index + 1) % 2]


@requires_ffmpeg
def test_clip_controls_and_photos(qt_app, ctx, sample_video, tmp_path) -> None:
    lid, _, _ = _make_clip_lineup(ctx, sample_video, start=500, end=5000)
    window = MainWindow(ctx)
    page = window.library_page
    page.lineups.replace_image(lid, MediaRole.STAND, _photo(tmp_path, "green"))
    page.lineups.replace_image(lid, MediaRole.AIM, _photo(tmp_path, "red"))
    try:
        window.resize(1280, 800)
        window.show()
        page.focus_saved_lineup(lid)
        pl = page.teaching.player
        assert wait_until(lambda: pl.seek.isEnabled() and pl.is_playing())
        assert page.teaching.quick_page.row.isVisible()
        assert not page.teaching.quick_page.primary.isVisible()
        _view_photo(page.teaching, 0)
        assert wait_until(pl.is_playing)
        pl.play_button.click()
        assert not pl.is_playing()
        slider = pl.seek
        mid = QPoint(slider.width() // 2, 6)
        QTest.mouseClick(slider, Qt.LeftButton, pos=mid)
        assert abs(pl.player.position() - pl.player.duration() // 2) < 150
        end = QPoint(slider.width() * 3 // 4, 6)
        QTest.mousePress(slider, Qt.LeftButton, pos=mid)
        QTest.mouseMove(slider, end)
        QTest.mouseRelease(slider, Qt.LeftButton, pos=end)
        assert abs(pl.player.position() - pl.player.duration() * 3 // 4) < 150
        _view_photo(page.teaching, 1)
        assert not pl.is_playing()
        assert pl.audio.isMuted()
        pl.mute_button.click()
        pl.loop_button.click()
        assert not pl.audio.isMuted() and pl.player.loops() == 1
    finally:
        window.close()


def test_image_only_card(qt_app, ctx, tmp_path) -> None:
    widget = TeachingDetailWidget(ctx, compact=True)
    widget.show()
    try:
        images = {"stand": _photo(tmp_path, "green")}
        widget.set_data(TeachingData("test", "图文", "", "", images=images))
        assert widget.quick_page.primary.isVisible()
        assert not widget.quick_page.row.isVisible() and not widget.player.isVisible()
        images["aim"] = _photo(tmp_path, "blue")
        widget.set_data(TeachingData("test", "图文", "", "", images=images))
        assert widget.quick_page.row.isVisible()
        _view_photo(widget, 1)
    finally:
        widget.close()
