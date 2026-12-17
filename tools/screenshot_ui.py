"""离屏渲染界面截图（自动化验证 UI 能真实构建与绘制）。

用法::

    python tools/screenshot_ui.py --data-dir .runtime/demo --out .runtime/screenshots

离屏平台默认没有字体，中文会渲染成方块，所以这里显式加载系统字体；
真实桌面环境不需要这一步。
"""

from __future__ import annotations

import argparse
import os
import time
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QCoreApplication, QEventLoop, QTimer  # noqa: E402
from PySide6.QtGui import QFont, QFontDatabase  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from app.context import AppContext  # noqa: E402
from app.domain.enums import MediaRole  # noqa: E402
from app.services.tasks import register_handlers  # noqa: E402
from app.ui import theme  # noqa: E402
from app.ui.main_window import MainWindow  # noqa: E402

FONT_CANDIDATES = (
    r"C:\Windows\Fonts\msyh.ttc",
    r"C:\Windows\Fonts\msyhbd.ttc",
    r"C:\Windows\Fonts\simhei.ttf",
    r"C:\Windows\Fonts\segoeui.ttf",
)


def load_system_fonts() -> list[str]:
    loaded: list[str] = []
    for path in FONT_CANDIDATES:
        if Path(path).exists():
            font_id = QFontDatabase.addApplicationFont(path)
            if font_id >= 0:
                loaded.extend(QFontDatabase.applicationFontFamilies(font_id))
    return loaded


def wait(ms: int) -> None:
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


def grab(window, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    QCoreApplication.processEvents()
    window.repaint()
    wait(160)
    pixmap = window.grab()
    pixmap.save(str(path))
    print(f"saved {path} ({pixmap.width()}x{pixmap.height()})")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--data-dir", default=str(ROOT / ".runtime" / "demo"))
    parser.add_argument("--out", default=str(ROOT / ".runtime" / "screenshots"))
    parser.add_argument("--online", action="store_true", help="允许尝试真实链接解析，默认仅本地")
    args = parser.parse_args()

    data_dir = Path(args.data_dir)
    if not data_dir.exists():
        print(f"数据目录不存在：{data_dir}，先运行 tools/make_demo.py", file=sys.stderr)
        return 2

    app = QApplication([sys.argv[0]])
    families = load_system_fonts()
    if families:
        print(f"已加载字体：{', '.join(families[:2])}")
    theme.apply_theme(app)
    if families:
        app.setFont(QFont(families[0], 10))

    ctx = AppContext.create(data_dir, start_queue=True)
    register_handlers(ctx)
    # 离屏截图不抢全局热键：同时开着的其它实例可能已经占用 F8。
    ctx.settings.hotkey_enabled = False
    window = MainWindow(ctx)
    window.resize(1440, 900)
    window.show()
    wait(400)

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    library = window.library_page
    window.nav.setCurrentRow(0)

    mirage = ctx.maps.find_by_name("de_mirage")
    nuke = ctx.maps.find_by_name("de_nuke")
    library.select_map(mirage.id)
    wait(500)
    if library.cards.count():
        library.cards.setCurrentRow(0)
    wait(200)
    grab(window, out / "01-library.png")
    if library.radar.has_map():
        radar = library.radar
        groups = radar._marker_groups(radar._pixmap.width(), radar._pixmap.height())
        if groups:
            library._select_point(max(groups, key=len))
            wait(150)
            grab(window, out / "01-library-selected.png")
            library._clear_map_query()
    library.cards_mode.click()
    grab(window, out / "01-library-cards.png")
    library.map_mode.click()

    # 详情页（列表被教学详情替换，带返回按钮）
    if library._hits:
        library._show_detail(library._hits[0])
        wait(250)
        grab(window, out / "02-library-detail.png")
        library.show_list()

    # 紧凑列表视图
    if library._view_mode != "compact":
        library._toggle_view()
    wait(250)
    grab(window, out / "03-library-compact.png")
    if library._view_mode != "card":
        library._toggle_view()

    # 多楼层：Nuke 地上 / 地下
    library.select_map(nuke.id)
    wait(350)
    grab(window, out / "04-library-nuke-floor-default.png")
    if len(library.radar.sections()) > 1:
        for section in library.radar.sections():
            if section != "default":
                library._switch_floor(section)
                break
        wait(300)
        grab(window, out / "05-library-nuke-floor-lower.png")

    # 工作台
    library.select_map(mirage.id)
    window.nav.setCurrentRow(1)
    workbench = window.workbench_page
    assets = [a for a in ctx.assets_repo.list_all() if a.kind.value == "video"]
    if assets:
        target = next((a for a in assets if "demo" in a.relative_path), assets[0])
        workbench._set_asset(target.id, "示例素材（测试图案）")
        workbench.preview.set_position(3_500)
        wait(2200)
    grab(window, out / "06-workbench.png")
    from app.ui.material_dialog import MaterialDialog

    workbench.material_button.click()
    wait(400)
    materials = window.findChild(MaterialDialog)
    grab(materials, out / "06-material-library.png")
    materials.reject()
    wait(100)

    # 练习与指南
    window.nav.setCurrentRow(2)
    practice = window.practice_page
    wait(300)
    grab(window, out / "07-home.png")
    if practice.home.tiles:
        practice.home.tiles[0].click()
        wait(200)
        grab(window, out / "07-practice.png")
        practice.detail.start.click()
        wait(200)
        grab(window, out / "07-session.png")

    # 设置 → 地图资源
    window.nav.setCurrentRow(3)
    settings = window.settings_page
    for index in range(settings.sections.count()):
        if settings.sections.tabText(index) == "地图资源":
            settings.sections.setCurrentIndex(index)
            break
    settings._refresh_map_status()
    wait(300)
    grab(window, out / "08-settings-map-resources.png")
    settings.sections.setCurrentIndex(3)
    wait(250)
    grab(window, out / "08-storage.png")

    # 地图资源管理器对话框
    from app.ui.map_resource_dialog import MapResourceDialog

    dialog = MapResourceDialog(ctx, window)
    dialog.resize(1000, 640)
    dialog.show()
    wait(400)
    grab(dialog, out / "09-map-resource-dialog.png")
    dialog.close()

    # 通过快捷入口回到主窗口的地图列表
    window.show_library()
    wait(350)
    grab(window, out / "10-library-shortcut.png")

    # 1080P / 2K 适配（需求 §六 验收项）
    window.nav.setCurrentRow(0)
    library.select_map(mirage.id)
    for size, name in (((1920, 1080), "11-library-1080p.png"), ((2560, 1440), "12-library-2k.png")):
        window.resize(*size)
        wait(400)
        grab(window, out / name)

    # ============================================== 素材工作台各状态
    window.resize(1440, 900)
    window.nav.setCurrentRow(1)
    workbench = window.workbench_page

    # EMPTY
    workbench.set_state(__import__("app.ui.workbench_page", fromlist=["WorkbenchState"]).WorkbenchState.EMPTY)
    workbench.empty_view.set_recent([])
    wait(250)
    grab(window, out / "13-workbench-empty.png")

    # RESOLVED：真实解析（网络不可用则跳过，不伪造结果）
    if args.online:
        resolved_ok = False
        try:
            workbench._resolve_url_text("https://www.bilibili.com/video/BV1GJ411x7h7")
            deadline = time.time() + 25
            while time.time() < deadline:
                wait(200)
                if workbench.state.value == "resolved":
                    resolved_ok = True
                    break
                if workbench.state.value == "error":
                    break
            if resolved_ok:
                wait(600)
                grab(window, out / "14-workbench-resolved.png")
        except Exception as exc:  # noqa: BLE001
            print(f"解析截图跳过：{exc}")

    # EDITING：本地真实视频 + 缩略帧
    videos = [a for a in ctx.assets_repo.list_all() if a.kind.value == "video"]
    if videos:
        # 选源视频（时长最长），不要选到已渲染的短片
        target = max(videos, key=lambda a: a.duration_ms or 0)
        workbench._set_asset(target.id, "示例素材（测试图案）")
        wait(500)
        workbench.set_in_point(2_000)
        workbench.set_out_point(9_000)
        workbench.preview.set_position(5_500)
        workbench.name_edit.setText("【示例】匪家窗口烟")
        # 离屏模式用 QVideoSink 渲染帧到 QLabel，需要短暂播放才能出画面
        workbench.preview.toggle_play()
        wait(1200)
        workbench.preview.toggle_play()
        workbench.preview.set_position(5_500)
        deadline = time.time() + 15
        while time.time() < deadline and len(workbench.editor.timeline._thumbs) < 6:
            wait(200)
        wait(400)
        grab(window, out / "15-workbench-editing.png")

    # ERROR：非法链接，真实失败
    workbench._resolve_url_text("https://www.youtube.com/watch?v=unsupported")
    deadline = time.time() + 20
    while time.time() < deadline and workbench.state.value != "error":
        wait(150)
    wait(250)
    grab(window, out / "16-workbench-error.png")

    # ============================================== v1.4：三选项卡 / 标注 / 分组
    window.resize(1440, 900)
    window.nav.setCurrentRow(1)
    if videos:
        workbench._set_asset(target.id, "示例素材（测试图案）")
        wait(400)
        # 统一编辑区顶部
        workbench.editor.editor_scroll.ensureWidgetVisible(workbench.editor.basic_card)
        workbench.editor.aliases_edit.setText("window smoke,窗口烟")
        wait(250)
        grab(window, out / "17-workbench-fields.png")
        # 统一编辑区关键画面
        workbench.editor.editor_scroll.ensureWidgetVisible(workbench.editor.stills_card)
        wait(250)
        grab(window, out / "18-workbench-stills.png")
        # 保存反馈（缺内容时）

        # 保存被拦截时的提示（缺区间/截图/说明）
        workbench.editor.editor_scroll.ensureWidgetVisible(workbench.editor.basic_card)
        workbench._clear_range()
        workbench.stills.clear()
        workbench._save_card(publish=True)
        wait(300)
        grab(window, out / "23-save-feedback.png")
        # 截图用的这张草稿不留在演示库里
        if workbench._lineup_id:
            try:
                ctx.lineups.delete(workbench._lineup_id)
                workbench._lineup_id = None
            except Exception:  # noqa: BLE001
                pass

    # 图片标注编辑（真实站位图）
    from app.ui.image_annotator import AnnotationItem, ImageAnnotatorDialog

    annot_target = None
    for lineup_summary in ctx.lineups.list_all():
        full = ctx.lineups.get(lineup_summary.id)
        if full is not None and full.media_of(MediaRole.STAND):
            annot_target = full
            break
    if annot_target is not None:
        media = annot_target.media_of(MediaRole.STAND)[0]
        editor = ImageAnnotatorDialog(ctx, annot_target.id, media)
        editor.resize(1040, 780)
        editor.show()
        editor.items = [
            AnnotationItem("arrow", 90, 120, 330, 260),
            AnnotationItem("circle", 360, 150, 560, 320),
            AnnotationItem("cross", 640, 220, 660, 220),
            AnnotationItem("text", 120, 380, 120, 380, "准星对准窗口左边缘"),
        ]
        editor._refresh_canvas()
        wait(400)
        grab(editor, out / "21-image-annotator.png")
        editor.close()

    # 道具库：按落点分组 + 首选 + 连线
    window.nav.setCurrentRow(0)
    library.select_map(mirage.id)
    library.group_check.setChecked(True)
    wait(400)
    if library.cards.count():
        library.cards.setCurrentRow(0)
    wait(300)
    grab(window, out / "22-library-grouped.png")
    library.group_check.setChecked(False)

    # v1.4.4：统一教学详情（视频优先）
    layout_target = None
    for summary in ctx.lineups.list_all():
        full = ctx.lineups.get(summary.id)
        if full is not None and full.media_of(MediaRole.THROW):
            layout_target = full
            break
    if layout_target is None:
        for summary in ctx.lineups.list_all():
            full = ctx.lineups.get(summary.id)
            if full is not None:
                layout_target = full
                break
    if layout_target is not None:
        library.open_lineup_detail(layout_target.id)
        wait(900)
        grab(window, out / "24-teaching-detail.png")

    # 地图查询（我在这里 / 我要投这里）
    library.show_list()
    library.select_map(mirage.id)
    wait(300)
    library._set_query_mode("start")
    library._on_map_clicked(0.30, 0.45)
    wait(400)
    grab(window, out / "25-map-query.png")

    # 内联标注（不再弹独立窗口）
    library._clear_map_query()
    wait(200)
    if library.cards.count():
        library.cards.setCurrentRow(0)
    library._assign_position()
    wait(200)
    library._on_map_clicked(0.32, 0.40)
    library._set_annotate_role("target")
    library._on_map_clicked(0.58, 0.66)
    wait(400)
    grab(window, out / "26-inline-annotate.png")
    library._cancel_annotate()

    # v1.4.6：核对统一编辑区、固定保存栏及教学专注模式。
    library.show_list()
    if layout_target is not None:
        library.open_lineup_detail(layout_target.id)
        window.resize(1280, 800)
        wait(300)
        grab(window, out / "28-teaching-1280.png")
    window.nav.setCurrentRow(1)
    if videos:
        workbench._set_asset(target.id, "示例素材（测试图案）")
        workbench._hide_banner()
        workbench.preview.toggle_play()
        wait(600)
        workbench.preview.pause()
        workbench.name_edit.setText("示例道具 · 截图与表单同屏")
        workbench.set_in_point(2_000)
        workbench.set_out_point(5_000)
        for width, height, label in ((1280, 800, "1280"), (1920, 1080, "1080p")):
            window.resize(width, height)
            workbench.editor.editor_scroll.verticalScrollBar().setValue(0)
            wait(400)
            grab(window, out / f"29-workbench-unified-{label}.png")

    # v1.4.7：个人道具包与可见多区间拼接入口。
    window.resize(1440, 900)
    window.nav.setCurrentRow(2)
    practice = window.practice_page
    window.open_packs()
    pack_panel = window.guide_panel
    pack_panel.map_combo.setCurrentIndex(pack_panel.map_combo.findData(mirage.id))
    pack_panel.refresh()
    pack_panel.name_edit.setText("示例 · Mirage 个人进攻道具包")
    pack_panel.all_button.click()
    wait(300)
    grab(window, out / "30-personal-guide-pack.png")
    pack_panel.profile_combo.setCurrentIndex(1)
    wait(200)
    grab(window, out / "31-compact-guide-check.png")
    pack_panel.train_button.click()
    wait(200)
    grab(window, out / "32-practice-selected-pack.png")
    window.nav.setCurrentRow(1)
    if videos:
        workbench._set_asset(target.id, "示例素材（测试图案）")
        workbench.name_edit.setText("示例 · 两段拼接")
        workbench._hide_banner()
        workbench._clear_segments()
        for start, end in ((1000, 2500), (7000, 9000)):
            workbench.set_in_point(start)
            workbench.set_out_point(end)
            workbench.editor.keep_range_button.click()
        workbench.preview.toggle_play()
        wait(500)
        workbench.preview.pause()
        wait(200)
        grab(window, out / "33-workbench-two-ranges.png")
        workbench.change_source_button.click()
        wait(200)
        grab(window, out / "34-change-source.png")

    window.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
