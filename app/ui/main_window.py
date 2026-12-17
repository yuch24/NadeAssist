"""主窗口：左侧四个导航入口 + 内容栈 + 状态栏 + 全局快捷键。"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QSize, Qt, QTimer
from PySide6.QtGui import QCloseEvent, QIcon, QPixmap, QShortcut, QKeySequence
from PySide6.QtWidgets import (
    QApplication, QScrollArea, QPushButton, QToolButton, QMessageBox,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from ..context import AppContext
from ..domain.enums import JobKind
from ..version import APP_DISPLAY_NAME, __version__
from . import theme
from .widgets.visuals import Navigation, icon
from ..services.map_resource_service import MapResourceService
from .hotkey import HotkeyManager
from .break_plugin import BreakPlugin, foreground, restore
from .jobbridge import JobBridge
from .library_page import LibraryPage
from .practice_page import PracticePage
from .settings_page import SettingsPage
from .widgets.frame_preview import FrameLoader
from .workbench_page import WorkbenchPage

NAV_ITEMS = (
    ("道具库", "搜索、筛选与查看道具卡片"),
    ("素材工作台", "导入视频、切分片段、生成卡片"),
    ("练习", "按地图查看掌握进度、继续练习"),
    ("设置", "媒体目录、快捷键、GSI、诊断"),
)


def make_app_icon() -> QIcon:
    return icon("n", theme.ACCENT, 48)


class MainWindow(QMainWindow):
    def __init__(self, ctx: AppContext) -> None:
        super().__init__()
        self.ctx = ctx
        self.setAcceptDrops(True)
        self.setWindowTitle(f"{APP_DISPLAY_NAME} {__version__}")
        self.setWindowIcon(make_app_icon())
        self.resize(1280, 820)
        self.setMinimumSize(QSize(900, 640))

        self.bridge = JobBridge(ctx.queue, self)
        self.loader = FrameLoader(ctx.toolchain, self)
        self.hotkey = HotkeyManager(self)
        self.hotkey.activated.connect(self.toggle_library)
        self.return_handle = 0
        self.break_plugin = BreakPlugin(ctx, self)
        self.break_plugin.notice.connect(lambda text: self.statusBar().showMessage(text, 8000))
        self._hotkey_error = ""

        central = QWidget()
        root = QHBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # ---- 左侧导航
        nav_panel = QWidget()
        nav_panel.setObjectName("NavPanel")
        self.nav_panel = nav_panel
        nav_panel.setFixedWidth(168)
        nav_layout = QVBoxLayout(nav_panel)
        nav_layout.setContentsMargins(0, 0, 0, 0)
        nav_layout.setSpacing(0)

        self.prefs = MapResourceService(ctx)
        self.nav_toggle = QPushButton()
        self.nav_toggle.setObjectName("Brand")
        self.nav_toggle.setIcon(make_app_icon())
        self.nav_toggle.setIconSize(QSize(32, 32))
        self.nav_toggle.setFixedHeight(62)
        self.nav_toggle.setCheckable(True)
        nav_layout.addWidget(self.nav_toggle)
        self.nav = Navigation(NAV_ITEMS)
        nav_layout.addWidget(self.nav, 1)
        self.mobile_dialog = None
        self.phone_button = QToolButton()
        self.phone_button.setObjectName("Rail")
        self.phone_button.setText("手机")
        self.phone_button.setIcon(icon("phone"))
        self.phone_button.setIconSize(QSize(22, 22))
        self.phone_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.phone_button.clicked.connect(self.show_mobile)
        self.phone_button.setToolTip("手机查询 · 扫码连接")
        rail = self.nav.layout()
        rail.insertWidget(4, self.phone_button)
        self.nav.currentRowChanged.connect(self._on_nav)
        compact = self.prefs.get_ui("nav.compact", "1") == "1"
        self.nav_toggle.setChecked(compact)
        self._collapse_nav(compact)
        self.nav_toggle.toggled.connect(self._collapse_nav)
        self.nav_toggle.toggled.connect(lambda value: self.prefs.set_ui("nav.compact", str(int(value))))
        root.addWidget(nav_panel)

        # ---- 页面栈
        self.stack = QStackedWidget()
        self.library_page = LibraryPage(ctx, self.loader, self)
        self.workbench_page = WorkbenchPage(ctx, self.loader, self)
        self.practice_page = PracticePage(ctx, self)
        self.settings_page = SettingsPage(ctx, self)
        storage = self.settings_page.storage_panel
        storage.before_scan.connect(self.workbench_page.flush_draft)
        storage.releasing.connect(self.workbench_page._release_material)
        storage.failed.connect(self.workbench_page._restore_material)
        storage.removed.connect(self.workbench_page._material_removed)
        self.nav_toggle.toggled.connect(self.settings_page.compact_nav.setChecked)
        # 道具库自己管理分栏与地图画布：外面再套 QScrollArea 会产生双滚动条并压缩地图高度。
        from .guide_pack_panel import GuidePackPanel

        self.library_stack = QStackedWidget()
        self.library_stack.addWidget(self.library_page)
        editor = QWidget()
        editor_layout = QVBoxLayout(editor)
        editor_header = QHBoxLayout()
        self.close_packs = QPushButton("‹  返回道具库")
        self.close_packs.clicked.connect(self._close_packs)
        editor_header.addWidget(self.close_packs)
        editor_header.addWidget(QLabel("个人道具包"))
        editor_header.addStretch()
        editor_layout.addLayout(editor_header)
        self.guide_panel = GuidePackPanel(ctx)
        editor_layout.addWidget(self.guide_panel, 1)
        self.library_stack.addWidget(editor)
        self.stack.addWidget(self.library_stack)
        self.library_page.pack_button.clicked.connect(self.open_packs)
        self.guide_panel.pack_imported.connect(self._edit_pack)
        self.guide_panel.pack_imported.connect(lambda _: self._on_data_changed())
        self.guide_panel.training_requested.connect(self._train_selection)
        for page in (self.workbench_page, self.practice_page, self.settings_page):
            if page is self.practice_page:
                # 训练页已有内部滚动区，避免外层随焦点滚动而遮住页标题。
                self.stack.addWidget(page)
                continue
            wrapper = QScrollArea()
            wrapper.setWidgetResizable(True)
            wrapper.setFrameShape(QScrollArea.Shape.NoFrame)
            wrapper.setWidget(page)
            self.stack.addWidget(wrapper)
        root.addWidget(self.stack, 1)
        self.setCentralWidget(central)

        # ---- 状态栏
        self.status_toolchain = QLabel()
        self.status_counts = QLabel()
        self.statusBar().addWidget(self.status_toolchain)
        self.statusBar().addPermanentWidget(self.status_counts)
        self.statusBar().messageChanged.connect(lambda _: self._status_visibility())
        self._update_status()

        self.bridge.event.connect(self._on_job_event)
        self.workbench_page.data_changed.connect(self._on_data_changed)
        self.workbench_page.lineup_saved.connect(self.library_page.focus_saved_lineup)
        self.workbench_page.open_saved_requested.connect(self._open_lineup)
        self.practice_page.data_changed.connect(self._on_data_changed)

        self.local_quick = QShortcut(QKeySequence("Ctrl+K"), self)
        self.local_quick.activated.connect(self.show_library)
        self._map_prepare_job: str | None = None
        QTimer.singleShot(0, self._post_start)

    def dragEnterEvent(self, event) -> None:
        urls = event.mimeData().urls()
        if len(urls) == 1 and urls[0].isLocalFile() and urls[0].toLocalFile().lower().endswith(".nadepack"):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event) -> None:
        urls = event.mimeData().urls()
        if len(urls) != 1 or not urls[0].isLocalFile():
            return
        path = Path(urls[0].toLocalFile())
        if path.suffix.lower() == ".nadepack":
            event.setDropAction(Qt.DropAction.CopyAction)
            event.accept()
            self.import_pack(path)

    def open_packs(self) -> None:
        self.nav.setCurrentRow(0)
        self.guide_panel.refresh()
        self.library_stack.setCurrentIndex(1)

    def _close_packs(self) -> None:
        self.library_stack.setCurrentIndex(0)
        self.library_page.refresh()

    def _train_selection(self, ids: list[str]) -> None:
        if not ids:
            return
        self.nav.setCurrentRow(2)
        self.practice_page.open_map(self.guide_panel.map_combo.currentData())
        self.practice_page.start(ids)

    def import_pack(self, path: Path) -> None:
        self.open_packs()
        self.guide_panel.import_path(path)

    def _edit_pack(self, pack: dict) -> None:
        self.open_packs()
        panel = self.guide_panel
        panel.search_edit.clear()
        if pack:
            panel.map_combo.setCurrentIndex(panel.map_combo.findData(pack["map_id"]))
        panel._reload_packs()
        panel._new_pack()
        if pack.get("id"):
            for row in range(1, panel.pack_combo.count()):
                if panel.pack_combo.itemData(row)["id"] == pack["id"]:
                    panel.pack_combo.setCurrentIndex(row)
                    break
        elif pack:
            panel._populate_cards(set(pack["lineup_ids"]))
            panel.preview()

    def _collapse_nav(self, collapsed: bool) -> None:
        self.nav_panel.setFixedWidth(70 if collapsed else 168)
        self.nav.set_compact(collapsed)
        self.phone_button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextUnderIcon if collapsed
                                             else Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.phone_button.setFixedSize(57 if collapsed else 155, 54 if collapsed else 46)
        self._phone_state(getattr(self, "_phone_status", ""))
        self.nav_toggle.setText("" if collapsed else "  NadeAssist")
        self.nav_toggle.setToolTip("展开导航" if collapsed else "收起导航")
        self.nav_toggle.setAccessibleName(self.nav_toggle.toolTip())

    def _open_lineup(self, lineup_id: str) -> None:
        self.nav.setCurrentRow(0)
        self.library_stack.setCurrentIndex(0)
        self.library_page._clear_filters()
        self.library_page.select_lineup(lineup_id)

    # ------------------------------------------------------------------ 启动
    def _post_start(self) -> None:
        plugin = self.break_plugin
        if plugin.enabled:
            error = plugin.configure(True, plugin.shortcut, plugin.site,
                                     self.ctx.settings.hotkey if self.ctx.settings.hotkey_enabled else "")
            if error:
                self.settings_page.break_hint.setText(error)
        if self.ctx.settings.hotkey_enabled:
            ok = self.hotkey.register(self.ctx.settings.hotkey)
            if not ok:
                self._hotkey_error = self.hotkey.last_error
                self.statusBar().showMessage(self._hotkey_error, 8000)
        self.library_page.refresh()
        self._update_status()
        QTimer.singleShot(400, self._maybe_prepare_maps)

    # ------------------------------------------------------------------ 地图自动准备
    def _maybe_prepare_maps(self) -> None:
        """首屏显示后调度一次：缓存 → 本机导出 → 可选网络来源。"""
        import os

        if os.environ.get("NADEASSIST_NO_AUTO_MAP") == "1":
            return
        if not getattr(self.ctx.settings, "map_auto_prepare", True):
            return
        if self._map_prepare_job and self.ctx.jobs_repo.get(self._map_prepare_job):
            record = self.ctx.jobs_repo.get(self._map_prepare_job)
            if record and record.state not in ("completed", "failed", "cancelled"):
                return
        try:
            self._map_prepare_job = self.ctx.queue.submit(
                JobKind.MAP_PREPARE,
                {"allow_network": bool(getattr(self.ctx.settings, "map_auto_network", False))},
                heavy=False,
            )
        except Exception:  # noqa: BLE001 - 地图准备失败不应影响启动
            self._map_prepare_job = None
            return
        self.statusBar().showMessage("正在准备地图资源…", 0)

    def prepare_maps_now(self) -> None:
        """设置页「立即准备」：清掉去重标记后重新提交。"""
        self._map_prepare_job = None
        self._maybe_prepare_maps()

    def stop_map_prepare(self) -> None:
        job_id = self._map_prepare_job
        if not job_id:
            return
        try:
            self.ctx.queue.cancel(job_id)
        except Exception:  # noqa: BLE001
            pass
        self._map_prepare_job = None
        self.statusBar().showMessage("已停止地图准备", 5000)

    # ------------------------------------------------------------------ 导航
    def _on_nav(self, row: int) -> None:
        if row < 0:
            return
        if row != 0:
            self.return_handle = 0
        self.stack.setCurrentIndex(row)
        page = self.stack.currentWidget()
        if page is self.library_stack:
            self.library_stack.setCurrentIndex(0)
            page = self.library_page
        refresh = getattr(page.widget() if isinstance(page, QScrollArea) else page, "on_shown", None)
        if callable(refresh):
            refresh()

    # ------------------------------------------------------------------ 联动
    def _on_data_changed(self) -> None:
        self.library_page.refresh()
        self._update_status()

    def _on_job_event(self, event) -> None:
        self._update_status()
        record = self.ctx.jobs_repo.get(event.job_id)
        if record is None or record.kind != JobKind.MAP_PREPARE.value:
            return
        if event.state.value == "failed":
            self.statusBar().showMessage("部分地图暂不可用，仍可查看列表", 8000)
            return
        if event.state.value == "cancelled":
            self.statusBar().showMessage("地图准备已停止", 5000)
            return
        if event.state.value != "completed":
            message = event.message or "正在准备地图…"
            self.statusBar().showMessage(message, 0)
            return
        result = self.ctx.queue.result(event.job_id) or {}
        ready = result.get("ready", 0)
        total = result.get("total", 0)
        if result.get("complete"):
            self.statusBar().showMessage(f"地图资源已就绪（{ready}/{total}）", 6000)
        else:
            self.statusBar().showMessage(
                f"部分地图暂不可用（{ready}/{total}），仍可查看列表", 8000
            )
        self._map_prepare_job = None
        try:
            self.library_page.refresh()
        except Exception:  # noqa: BLE001
            pass

    def _update_status(self) -> None:
        chain = self.ctx.toolchain
        if chain.complete:
            self.status_toolchain.clear()
        else:
            self.status_toolchain.setText("未找到 FFmpeg：视频剪辑不可用（设置里可指定路径）")
            self.status_toolchain.setStyleSheet(f"color: {theme.WARN};")
        active = len(self.ctx.queue.active_ids())
        due = len(self.ctx.review.due())
        self.status_counts.setText(f"后台任务 {active}　·　待复习 {due}" if active else "")
        self._status_visibility()

    def _status_visibility(self) -> None:
        bar = self.statusBar()
        bar.setVisible(bool(bar.currentMessage() or self.status_counts.text() or self.status_toolchain.text()))

    # ------------------------------------------------------------------ 手机查询与道具库快捷键
    def _phone_state(self, state: str) -> None:
        self._phone_status = state
        self.phone_button.setText(state or ("手机" if self.nav_toggle.isChecked() else "手机查询"))
        self.phone_button.setIcon(icon("phone", theme.OK if state else theme.TEXT))
        self.phone_button.setToolTip("手机查询 · " + (state or "扫码连接"))

    def show_mobile(self) -> None:
        from ..domain.errors import AppError
        from .mobile_dialog import MobileDialog

        if self.mobile_dialog is None:
            try:
                self.mobile_dialog = MobileDialog(self.ctx, self)
            except AppError as exc:
                QMessageBox.warning(self, "手机查询", exc.message)
                return
            self.mobile_dialog.state_changed.connect(self._phone_state)
        self.mobile_dialog.show()
        self.mobile_dialog.raise_()
        self.mobile_dialog.activateWindow()

    def show_library(self) -> None:
        if QApplication.activeModalWidget() is not None:
            return
        self.nav.setCurrentRow(0)
        self.library_stack.setCurrentIndex(0)
        if self.isMinimized():
            self.setWindowState(self.windowState() & ~Qt.WindowState.WindowMinimized)
        self.show()
        self.raise_()
        self.activateWindow()
        self.library_page.open_from_shortcut()

    def toggle_library(self) -> None:
        if QApplication.activeModalWidget() is not None:
            return
        if self.return_handle and self.isActiveWindow() and self.library_page.isVisible():
            self._return_to_previous()
            return
        if not self.isActiveWindow():
            self.return_handle = foreground()
        self.show_library()

    def _return_to_previous(self) -> None:
        previous, self.return_handle = self.return_handle, 0
        self.library_page.teaching.stop_playback()
        if previous and not restore(previous):
            self.statusBar().showMessage("请手动切回原窗口。", 3000)

    def keyPressEvent(self, event) -> None:
        if (event.key() == Qt.Key.Key_Escape and self.return_handle and
                self.library_page.isVisible() and not self.library_page._annotate_mode
                and not self.library_page._batch_active):
            self._return_to_previous()
            event.accept()
            return
        super().keyPressEvent(event)

    # ------------------------------------------------------------------ 关闭
    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802 - Qt 覆写
        if self.mobile_dialog is not None:
            self.mobile_dialog.stop()
            self.mobile_dialog.close()
        self.workbench_page.flush_draft()
        self.workbench_page.autosave.stop()
        self.workbench_page.preview.shutdown()
        self.workbench_page.editor.timeline.shutdown()
        self.loader.pool.waitForDone(5000)
        self.break_plugin.shutdown()
        self.hotkey.unregister()
        try:
            if self.settings_page.gsi_server is not None:
                self.settings_page.gsi_server.stop()
        finally:
            self.ctx.close()
        super().closeEvent(event)


def create_app(argv: list[str] | None = None) -> tuple[QApplication, MainWindow]:
    from ..context import AppContext
    from ..services.tasks import register_handlers

    app = QApplication(argv or [])
    app.setApplicationName("NadeAssist")
    theme.apply_theme(app)
    ctx = AppContext.create()
    register_handlers(ctx)
    window = MainWindow(ctx)
    return app, window
