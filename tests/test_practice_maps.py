"""练习卡包与练习队列的离线回归，不依赖游戏及外部素材。"""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmap
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from app.domain.enums import MediaRole
from app.domain.models import LineupDraft
from app.services.lineup_service import LineupService
from app.services.practice_service import PracticeService, MAX_MASTERY
from app.ui.main_window import MainWindow
from app.ui.practice_page import PracticePage
from tests.test_v144 import qt_app


def _new(ctx, name: str, game: str = "de_mirage") -> str:
    return ctx.lineups.create(LineupDraft(map_id=ctx.maps.find_by_name(game).id, name=name))


def _page(ctx) -> PracticePage:
    page = PracticePage(ctx)
    page.resize(1080, 710)
    page.show()
    page.on_shown()
    QApplication.processEvents()
    return page


def test_group_sync_empty_and_last(qt_app, ctx) -> None:
    page = _page(ctx)
    assert page.home.empty.isVisible() and not page.home.start_button.isVisible()
    first = _new(ctx, "甲")
    last = _new(ctx, "乙", "de_nuke")
    lid = _new(ctx, "丙", "de_inferno")
    LineupService(ctx).archive(lid)
    page.home.maps.set_ui("practice.last_card", last)
    page.on_shown()
    assert len(page.home.tiles) == 2
    assert page.home.tiles[0].group.cards[0].id == last
    assert page.home.tiles[0].last
    page.home.start_button.click()
    assert page._current_id == last
    LineupService(ctx).delete(last)
    page.on_shown()
    assert len(page.home.tiles) == 1 and not page.home.start_button.isVisible()
    assert page.home.tiles[0].group.cards[0].id == first
    page.close()


def test_history_tie_order_and_self_rating(ctx) -> None:
    lid = _new(ctx, "已练")
    mid = ctx.lineups.get(lid).map_id
    service = PracticeService(ctx)
    before = ctx.lineups.get(lid).verification_status
    results = [True, False, False, True, True, False, True]
    for ok in results:
        service.record(lid, success=ok, practiced_at="2026-12-14T00:00:00+00:00")
    assert ctx.practice.recent_by_map(mid)[lid] == results[-5:]
    assert service.maps()[0].state(lid) == "还不熟"
    service.set_learned(lid, True)
    assert service.maps()[0].learned == 1
    assert ctx.lineups.get(lid).verification_status == before
    assert service.stats(lid)["total"] == len(results)
    service.set_learned(lid, False)
    assert service.maps()[0].state(lid) == "还不熟"
    for _ in range(MAX_MASTERY):
        service.record(lid, success=True)
    assert service.maps()[0].learned == 1


def test_filters_thumbs_fold_and_status(qt_app, ctx, tmp_path) -> None:
    done, weak, fresh = (_new(ctx, name) for name in ("完成", "练过", "全新"))
    service = PracticeService(ctx)
    service.record(weak, success=False)
    service.set_learned(done, True)
    pic = QPixmap(120, 70)
    pic.fill(Qt.blue)
    assert pic.save(str(tmp_path / "test.png"))
    LineupService(ctx).replace_image(weak, MediaRole.AIM, tmp_path / "test.png")
    page = _page(ctx)
    page.home.tiles[0].click()
    detail = page.detail
    QTest.qWait(50)
    assert detail.queue == [weak, fresh]
    assert not detail.rows[0].thumb.isNull()
    assert detail.rows[-1].isHidden()
    detail.fold.click()
    assert detail.rows[-1].isVisible()
    detail.summary.filters["已掌握"].click()
    assert detail.queue == [done]
    detail.summary.filters["还不熟"].click()
    assert detail.queue == [weak]
    detail.summary.filters["还不熟"].click()
    detail.search.setText("完成")
    assert detail.queue == [done]
    detail.search.setText("不存在")
    assert not detail.start.isEnabled()
    detail.search.clear()
    detail.rows[0].status.click()
    popup = QApplication.activePopupWidget()
    assert popup is not None
    popup.actions()[0].trigger()
    popup.close()
    assert detail.group.learned == 2 and detail.queue == [fresh]
    detail.set_learned(fresh, True)
    assert detail.start.text() == "再次练习" and len(detail.queue) == 3
    page.close()


def test_session_resume_subset_and_complete(qt_app, ctx) -> None:
    ids = [_new(ctx, "练习" + str(i)) for i in range(3)]
    _new(ctx, "其他")
    page = _page(ctx)
    page.home.tiles[0].click()
    page.detail.search.setText("练习")
    page.detail.start.click()
    queue = page.queue.copy()
    assert set(queue) == set(ids)
    page.btn_success.click()
    assert page._current_id == queue[1]
    assert page.practice.stats(queue[0])["success"] == 1
    page.close()
    second = _page(ctx)
    second.home.start_button.click()
    assert second.queue == queue and second._current_id == queue[1]
    second.learned_button.click()
    assert second.practice.stats(queue[1])["total"] == 0
    second.btn_fail.click()
    assert second.pages.currentWidget() == second.detail
    assert second.detail.group.learned == 1
    assert second.practice.stats(queue[2])["total"] == 1
    second.on_shown()
    second.home.start_button.click()
    assert second.position == 0 and queue[1] not in second.queue
    second.close()


def test_pack_entry_and_game_settings(qt_app, ctx) -> None:
    _new(ctx, "卡片")
    win = MainWindow(ctx)
    win.show()
    win.library_page.pack_button.click()
    assert win.guide_panel.isVisible() and win.nav.currentRow() == 0
    win.close_packs.click()
    assert win.library_page.isVisible()
    win.nav.setCurrentRow(3)
    win.settings_page.section_nav.setCurrentRow(4)
    assert win.settings_page.gsi_map.isVisible()
    assert win.settings_page.policy_table.rowCount() > 0
    win.close()
