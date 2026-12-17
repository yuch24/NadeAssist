"""界面冒烟测试（Qt offscreen）：验证窗口能构建、页面能切换、控件逻辑正确。

不是像素级回归，只保证「点了不会崩、状态会变」。
"""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from pathlib import Path  # noqa: E402

import pytest  # noqa: E402

pytest.importorskip("PySide6")

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from app.domain.enums import GrenadeType, Side  # noqa: E402
from app.domain.models import LineupDraft  # noqa: E402
from app.ui.hotkey import MOD_NOREPEAT, parse_hotkey  # noqa: E402
from app.ui.theme import apply_theme  # noqa: E402

from tests.conftest import requires_ffmpeg  # noqa: E402


@pytest.fixture(scope="module")
def qt_app():
    app = QApplication.instance() or QApplication([])
    apply_theme(app)
    yield app


def test_hotkey_parsing() -> None:
    modifiers, vk = parse_hotkey("F8")
    assert modifiers == MOD_NOREPEAT
    assert vk == 0x77
    modifiers, vk = parse_hotkey("Ctrl+Alt+f8")
    assert modifiers & 0x0002 and modifiers & 0x0001
    assert vk == 0x77
    assert parse_hotkey("Ctrl+") is None
    assert parse_hotkey("NotAKey") is None
    assert parse_hotkey("") is None


def test_main_window_builds_all_pages(qt_app, ctx) -> None:
    from app.ui.main_window import MainWindow

    mirage = ctx.maps.find_by_name("de_mirage")
    lineup_id = ctx.lineups.create(
        LineupDraft(
            map_id=mirage.id,
            name="界面测试烟",
            grenade_type=GrenadeType.SMOKE,
            side=Side.T,
        )
    )
    ctx.lineups.set_favorite(lineup_id, True)

    window = MainWindow(ctx)
    window.show()
    assert window.nav.count() == 4
    assert window.stack.count() == 4

    for row in range(4):
        window.nav.setCurrentRow(row)
        QApplication.processEvents()
        assert window.stack.currentIndex() == row

    library = window.library_page
    assert library.cards.count() >= 1
    titles = [
        (library.cards.item(row).data(Qt.ItemDataRole.UserRole + 1) or {}).get("title", "")
        for row in range(library.cards.count())
    ]
    assert any("界面测试烟" in title for title in titles)

    pixmap = window.grab()
    assert not pixmap.isNull()
    assert pixmap.width() > 800

    window.show_library()
    library.search_edit.setText("米垃圾 烟")
    QApplication.processEvents()
    assert library.cards.count() >= 1 and library.isVisible()

    window.close()


@requires_ffmpeg
def test_workbench_segment_and_still_logic(qt_app, ctx, sample_video: Path) -> None:
    from app.ui.main_window import MainWindow
    from app.services.import_service import MediaImportService

    asset, _ = MediaImportService(ctx).import_local(sample_video, title="工作台测试素材")
    window = MainWindow(ctx)
    workbench = window.workbench_page
    window.nav.setCurrentRow(1)
    workbench._set_asset(asset.id, "工作台测试素材")
    QApplication.processEvents()
    assert workbench.asset_info is not None
    assert workbench.preview.timeline.duration_ms > 7000

    workbench.set_in_point(1_000)
    workbench.set_out_point(2_500)
    workbench._add_segment()
    assert len(workbench.segments) == 1
    assert workbench.segment_table.rowCount() == 1
    assert workbench.segments[0].start_ms == 1000

    # 反向区间不应加入
    workbench.set_in_point(3_000)
    workbench.set_out_point(2_000)
    workbench._add_segment()
    assert len(workbench.segments) == 1

    window.close()


def test_shortcut_returns_to_previous_window(qt_app, ctx, monkeypatch) -> None:
    from PySide6.QtTest import QTest
    from app.ui.main_window import MainWindow

    returned = []
    monkeypatch.setattr("app.ui.main_window.restore", lambda handle: returned.append(handle) or True)
    window = MainWindow(ctx)
    window.show()
    window.nav.setCurrentRow(1)
    window.showMinimized()
    monkeypatch.setattr("app.ui.main_window.foreground", lambda: 104)
    monkeypatch.setattr(window, "isActiveWindow", lambda: False)
    window.hotkey.activated.emit()
    assert window.nav.currentRow() == 0 and not window.isMinimized()
    assert window.return_handle == 104
    monkeypatch.setattr(window, "isActiveWindow", lambda: True)
    window.hotkey.activated.emit()
    assert returned == [104] and not window.return_handle
    returned.clear()
    window.return_handle = 104
    QTest.keyClick(window, Qt.Key_Escape)
    assert returned == [104] and not window.return_handle
    window.close()


def test_parse_timecode_roundtrip() -> None:
    from app.ui.widgets.frame_preview import format_ms, parse_timecode

    assert parse_timecode("01:02.500") == 62_500
    assert parse_timecode("1:02:03.004") == 3_723_004
    assert parse_timecode("12.5") == 12_500
    assert parse_timecode("bad") is None
    assert format_ms(62_500) == "01:02.500"
    assert format_ms(3_723_004) == "1:02:03.004"
