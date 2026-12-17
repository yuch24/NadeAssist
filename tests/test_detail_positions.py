"""独立临时库验证详情和批量位置操作。"""
from __future__ import annotations

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest

from app.domain.errors import InvalidInputError
from app.domain.models import LineupDraft
from tests.test_map_points import click, marked, qt_app


def choose(view, lid: str) -> None:
    item = next(view.item(i) for i in range(view.count()) if view.item(i).data(Qt.UserRole) == lid)
    view.scrollToItem(item)
    QTest.qWait(30)
    QTest.mouseClick(view.viewport(), Qt.LeftButton, pos=view.visualItemRect(item).center())
    QTest.qWait(30)


def add(page, title: str) -> str:
    return page.ctx.lineups.create(LineupDraft(map_id=page._current_map_id, name=title, instructions="示例"))


def test_same_target_selection_and_return(marked):
    page, ids = marked
    page.cards_mode.setChecked(True)
    page.open_lineup_detail(ids[0])
    QTest.qWait(50)
    assert page.map_panel.isVisible() and page.strip_holder.isHidden() and page.toolbar.isHidden()
    assert page.related_box.isVisible() and page.related.count() == 2
    assert "同落点" in page.related_title.text()
    choose(page.related, ids[1])
    assert page._current_id == ids[1]
    assert len(page.radar._connections) == 1
    page.back.click()
    assert page.map_panel.isHidden() and page.strip_holder.isVisible()


def test_choose_existing_start_auto_advance_and_cancel(marked):
    page, ids = marked
    lid = add(page, "新卡片")
    page.focus_saved_lineup(lid)
    page.assign.click()
    QTest.qWait(60)
    click(page, .2, .8)
    assert page._annotate_marks["start"] == (.2, .8)
    assert page._annotate_role == "target"
    click(page, .42, .24)
    assert page._annotate_marks["target"] == (.42, .24)
    page.annotate_save.click()
    assert page.related.count() == 2
    page.related_switch.click()
    assert page.related.count() == 3
    page.route_buttons["target"].click()
    click(page, .56, .71)
    page.back.click()
    assert not page._annotate_mode
    assert page._marker_position(lid, "target")[:2] == (.42, .24)


def test_batch_shared_target_no_overwrite_cancel(marked):
    page, ids = marked
    page.open_lineup_detail(ids[0])
    page.batch_button.click()
    page.batch.mode.setCurrentIndex(1)
    assert page.batch.cards.count() == 1
    choose(page.batch.cards, ids[3])
    page.batch.cancel.click()
    assert page._marker_position(ids[3], "target") is None
    page.batch_button.click()
    page.batch.mode.setCurrentIndex(1)
    choose(page.batch.cards, ids[3])
    page.batch.apply.click()
    assert page._marker_position(ids[3], "target")[:2] == (.42, .24)
    assert page._marker_position(ids[3], "start")[:2] == pytest.approx((.74, .8))
    assert page.related.count() == 3 and not page._batch_active


def test_batch_both_and_continue_missing_targets(marked):
    page, ids = marked
    a, b, c = [add(page, name) for name in ("一", "二", "三")]
    page.refresh()
    page.open_lineup_detail(ids[0])
    page.batch_button.click()
    page.batch.mode.setCurrentIndex(2)
    choose(page.batch.cards, a)
    page.batch.search.setText("二")
    choose(page.batch.cards, b)
    assert "隐藏" in page.batch.count.text()
    page.batch.apply.click()
    for lid in (a, b):
        assert page._marker_position(lid, "start")[:2] == (.2, .8)
        assert page._marker_position(lid, "target")[:2] == (.42, .24)
    page.batch_button.click()
    choose(page.batch.cards, c)
    page.batch.follow.setChecked(True)
    page.batch.apply.click()
    assert page._current_id == c and page._annotate_role == "target"
    click(page, .52, .43)
    page.annotate_save.click()
    assert page._marker_position(c, "target")[:2] == pytest.approx((.52, .43), abs=.005)


def test_batch_transaction_rolls_back_both_roles(marked):
    page, ids = marked
    lid = add(page, "新卡")
    mid = page._current_map_id
    with pytest.raises(InvalidInputError):
        page.map_resources.assign_points(mid, [lid, ids[0]],
                                         {"target": ("default", .1, .2), "start": ("default", .3, .4)})
    assert not any(m["lineup_id"] == lid for m in page.map_resources.marks(mid))


def test_fresh_card_batch_pick_two_points(marked):
    page, ids = marked
    first, second = add(page, "未定位甲"), add(page, "未定位乙")
    page.focus_saved_lineup(first)
    page.batch_button.click()
    page.batch.mode.setCurrentIndex(2)
    QTest.qWait(40)
    assert page.batch.cards.marked == {first}
    choose(page.batch.cards, second)
    assert not page.batch.apply.isEnabled()
    click(page, .31, .32)
    assert not page.batch.apply.isEnabled()
    click(page, .72, .4)
    assert page.batch.apply.isEnabled()
    page.batch.apply.click()
    assert page.related.count() == 2
    for lid in (first, second):
        assert page._marker_position(lid, "start")[:2] == pytest.approx((.31, .32), abs=.005)
        assert page._marker_position(lid, "target")[:2] == (.72, .4)
    assert page._marker_position(ids[2], "target")[:2] == (.72, .4)
