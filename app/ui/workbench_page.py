"""素材工作台（V1.3 重构）：状态驱动的导入 → 编辑 → 保存闭环。

状态机（对应需求 §3）：

    EMPTY → RESOLVING → RESOLVED → DOWNLOADING → LOADING → EDITING
                                  ↘ ERROR ←↙

* 解析成功**必定**进入 RESOLVED 显示结果卡片，不会停在空白播放器；
* 下载、合并、校验成功后自动 LOADING → EDITING，不需要用户再选文件；
* 保存时自动渲染短片并校验产物，不需要单独点「渲染」；
* 所有失败都进入可读的 ERROR 面板，并保留草稿。
"""

from __future__ import annotations

import json
from enum import Enum
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from PySide6.QtCore import QSize, Qt, QTimer, Signal
from PySide6.QtGui import QDesktopServices, QKeySequence, QPixmap, QShortcut
from PySide6.QtCore import QUrl
from PySide6.QtWidgets import (
    QAbstractItemView,
    QMessageBox,
    QApplication,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..context import AppContext
from ..domain.enums import GrenadeType, JobKind, JobState, MediaRole, PhaseLabel, Side, ThrowMethod
from ..domain.errors import AppError, to_app_error
from ..domain.models import LineupMedia, Segment
from ..jobs.queue import JobEvent
from ..safety.redaction import redact
from ..services.clip_service import ClipService
from ..services.lineup_service import LineupService, WorkbenchInput
from ..services.save_pipeline import SavePipeline
from ..services.workbench_service import Material, WorkbenchDraftService, originals, source_page
from .material_dialog import MaterialDialog
from . import theme
from .jobbridge import JobBridge
from .widgets.frame_preview import FrameLoader, format_ms
from .workbench_editor import STILL_KEYS, STILL_ROLES, EditorView
from .workbench_views import EmptyView, ErrorView, ProgressView, ResolvedView

RECENT_LIMIT = 8


class WorkbenchState(str, Enum):
    EMPTY = "empty"
    RESOLVING = "resolving"
    RESOLVED = "resolved"
    DOWNLOADING = "downloading"
    LOADING = "loading"
    EDITING = "editing"
    ERROR = "error"


STATE_LABELS = {
    WorkbenchState.EMPTY: "未导入素材",
    WorkbenchState.RESOLVING: "正在解析链接",
    WorkbenchState.RESOLVED: "解析完成，等待确认授权",
    WorkbenchState.DOWNLOADING: "正在下载素材",
    WorkbenchState.LOADING: "正在加载本地视频",
    WorkbenchState.EDITING: "编辑中",
    WorkbenchState.ERROR: "出错",
}


from .workbench_cuts import CutControls
from .widgets.visuals import icon


class WorkbenchPage(CutControls, QWidget):
    data_changed = Signal()
    #: 保存成功后发出：lineup_id, map_id（主窗口据此把道具库切到对应地图并选中）
    lineup_saved = Signal(str, int)
    open_saved_requested = Signal(str)

    def __init__(self, ctx: AppContext, loader: FrameLoader, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self.loader = loader
        self.bridge = JobBridge(ctx.queue, self)
        self.bridge.event.connect(self._on_job_event)
        self.clips = ClipService(ctx)
        self.lineups = LineupService(ctx)
        self.pipeline = SavePipeline(ctx)
        self.drafts = WorkbenchDraftService(ctx)

        self.state = WorkbenchState.EMPTY
        self.asset_id: str | None = None
        self.asset_info = None
        self.source_title = ""
        self.segments: list[Segment] = []
        self.stills: dict[str, LineupMedia] = {}
        self.clip_media: LineupMedia | None = None
        self._in_point = 0
        self._out_point = 0
        self._lineup_id: str | None = None
        self._generation = 0
        self._restoring = False
        self._pending_preview = None
        self._parsed_materials = {}
        self._pending_url = ""
        self._job_rows: dict[str, int] = {}
        self._job_kinds: dict[str, str] = {}
        self._job_labels: dict[str, str] = {}
        self._frame_jobs: dict[str, tuple[MediaRole, int]] = {}
        self._latest_frames: dict[MediaRole, str] = {}
        self._pending_frame_role: MediaRole | None = None
        self._save_job_id: str | None = None
        self._save_snapshot: dict | None = None
        self._extra_ranges: list[Segment] = []
        self._save_generations: dict[str, int] = {}
        self._active_import_id: str | None = None
        self._source_epoch = 0
        self._job_source_epochs: dict[str, int] = {}

        root = QVBoxLayout(self)
        root.setContentsMargins(14, 10, 14, 10)
        root.setSpacing(8)

        # ================================================== 顶栏
        header = QHBoxLayout()
        title = QLabel("素材工作台")
        title.setObjectName("PageTitle")
        header.addWidget(title)
        self.state_label = QLabel(STATE_LABELS[self.state])
        self.state_label.setStyleSheet(f"color: {theme.TEXT_DIM}; font-size: 12px;")
        header.addWidget(self.state_label)
        header.addSpacing(8)
        self.asset_label = QLabel("")
        self.asset_label.setObjectName("Hint")
        self.asset_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.asset_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        header.addWidget(self.asset_label, 1)
        self.material_button = QPushButton(icon("film"), "素材库")
        self.material_button.setToolTip("查看导入视频、编辑进度与链接  Ctrl+L")
        self.material_button.clicked.connect(self._open_materials)
        header.addWidget(self.material_button)
        self.change_source_button = QPushButton("更换 / 导入素材")
        self.change_source_button.setIcon(icon("folder"))
        self.change_source_button.clicked.connect(self._choose_source)
        header.addWidget(self.change_source_button)
        self.jobs_toggle = QPushButton("后台任务 0")
        self.jobs_toggle.setIcon(icon("list"))
        self.jobs_toggle.setObjectName("Ghost")
        self.jobs_toggle.setCheckable(True)
        self.jobs_toggle.toggled.connect(self._toggle_tasks)
        header.addWidget(self.jobs_toggle)
        root.addLayout(header)

        # ================================================== 主栈
        self.stack = QStackedWidget()
        self.stack.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        self.empty_view = EmptyView()
        self.resolved_view = ResolvedView()
        self.progress_view = ProgressView()
        self.editor = EditorView(loader)
        self.error_view = ErrorView()
        for widget in (
            self.empty_view,
            self.resolved_view,
            self.progress_view,
            self.editor,
            self.error_view,
        ):
            self.stack.addWidget(widget)
        root.addWidget(self.stack, 1)

        self._build_task_drawer()

        # ================================================== 兼容属性
        self.preview = self.editor.player
        self.segment_table = self.editor.segment_table
        self.name_edit = self.editor.name_edit
        self.map_form_combo = self.editor.map_form_combo
        self.side_form_combo = self.editor.side_form_combo
        self.type_form_combo = self.editor.type_form_combo
        self.start_area_combo = self.editor.start_area_combo
        self.target_area_combo = self.editor.target_area_combo
        self.throw_combo = self.editor.throw_combo
        self.tags_edit = self.editor.tags_edit
        self.instructions_edit = self.editor.instructions_edit
        self.still_views = self.editor.still_views
        self.still_labels = self.editor.still_labels
        self.segment_summary = self.editor.segment_summary
        self.phase_combo = self.editor.phase_combo
        self.btn_render = None
        self.btn_open_clip = None
        self.btn_save_publish = self.editor.save_button
        self.btn_reset_form = self.editor.new_button
        self.workspace_splitter = self.editor.splitter
        self.tabs = None
        self.import_hint = self.editor.save_hint
        self.url_edit = self.empty_view.url_edit
        self.btn_resolve = self.empty_view.resolve_button
        self.btn_local = self.empty_view.pick_button
        self.job_table = self.task_table
        self.job_progress = self.task_progress
        self.jobs_panel = self.task_drawer

        self._wire_signals()
        self.editor.strip_toggle.toggled.connect(lambda _: QTimer.singleShot(0, self._size_stage))
        self.editor.advanced_ranges_button.toggled.connect(lambda _: QTimer.singleShot(0, self._size_stage))
        self._populate_maps()
        self.map_form_combo.currentIndexChanged.connect(self._on_map_changed)
        self._init_shortcuts()
        self._init_autosave()
        self.set_state(WorkbenchState.EMPTY)

    # ================================================================ 构建
    def _build_task_drawer(self) -> None:
        self.task_drawer = QFrame(self)
        self.task_drawer.setObjectName("Card")
        self.task_drawer.setStyleSheet(
            f"#Card {{ background: {theme.PANEL}; border: 1px solid {theme.BORDER}; border-radius: 8px; }}"
        )
        self.task_drawer.resize(440, 260)
        layout = QVBoxLayout(self.task_drawer)
        layout.setContentsMargins(10, 8, 10, 8)
        layout.setSpacing(6)
        head = QHBoxLayout()
        head.addWidget(QLabel("后台任务"))
        head.addStretch(1)
        self.task_progress = QProgressBar()
        self.task_progress.setRange(0, 100)
        self.task_progress.setFixedWidth(140)
        self.task_progress.setVisible(False)
        head.addWidget(self.task_progress)
        layout.addLayout(head)
        self.task_table = QTableWidget(0, 3)
        self.task_table.setHorizontalHeaderLabels(["任务", "状态", "说明"])
        self.task_table.verticalHeader().setVisible(False)
        self.task_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.task_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.task_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        layout.addWidget(self.task_table, 1)
        buttons = QHBoxLayout()
        self.task_cancel_button = QPushButton("取消选中")
        self.task_retry_button = QPushButton("重试")
        buttons.addWidget(self.task_cancel_button)
        buttons.addWidget(self.task_retry_button)
        buttons.addStretch(1)
        layout.addLayout(buttons)
        self.task_drawer.hide()

    def _wire_signals(self) -> None:
        self.empty_view.resolve_requested.connect(self._resolve_url_text)
        self.empty_view.input_changed.connect(self._on_input_changed)
        self.empty_view.local_requested.connect(self._pick_local)
        self.empty_view.local_dropped.connect(self._import_local_path)
        self.empty_view.resume_requested.connect(lambda aid: self._set_asset(aid))
        self.resolved_view.download_requested.connect(self._start_download)
        self.resolved_view.bookmark_requested.connect(self._bookmark_current)
        self.resolved_view.back_requested.connect(lambda: self.set_state(WorkbenchState.EMPTY))
        self.resolved_view.rights_check.toggled.connect(self._show_permission_state)
        self.resolved_view.open_url_requested.connect(self._open_resolved_url)
        self.progress_view.cancel_requested.connect(self._cancel_flow_job)
        self.progress_view.retry_requested.connect(self._retry_flow)
        self.error_view.retry_requested.connect(self._retry_flow)
        self.error_view.back_requested.connect(lambda: self.set_state(WorkbenchState.EMPTY))

        editor = self.editor
        editor.save_requested.connect(self._save_card)
        editor.new_lineup_requested.connect(self._reset_form)
        editor.zoom_image_requested.connect(self._zoom_still)
        editor.advanced_toggle.toggled.connect(self._toggle_advanced)
        editor.mark_in_button.clicked.connect(self._mark_in)
        editor.mark_out_button.clicked.connect(self._mark_out)
        editor.clear_range_button.clicked.connect(self._clear_range)
        editor.advanced_ranges_button.toggled.connect(self._toggle_advanced_ranges)
        editor.add_segment_button.clicked.connect(self._add_segment)
        editor.keep_range_button.clicked.connect(self._keep_range)
        editor.remove_segment_button.clicked.connect(self._remove_segment)
        editor.clear_segments_button.clicked.connect(self._clear_segments)
        editor.zoom_in_button.clicked.connect(lambda: editor.timeline.set_zoom(editor.timeline.zoom * 1.6))
        editor.zoom_out_button.clicked.connect(lambda: editor.timeline.set_zoom(editor.timeline.zoom / 1.6))
        editor.zoom_reset_button.clicked.connect(lambda: editor.timeline.set_zoom(1.0))
        editor.strip.itemDoubleClicked.connect(self._on_strip_activated)
        editor.play_clip_button.clicked.connect(self._open_clip)

        for role, buttons in editor.still_buttons.items():
            buttons["capture"].clicked.connect(
                lambda _=False, r=MediaRole(role): self._capture_frame(r)
            )
            buttons["replace"].clicked.connect(
                lambda _=False, r=MediaRole(role): self._capture_frame(r)
            )
            buttons["delete"].clicked.connect(
                lambda _=False, r=MediaRole(role): self._remove_still(r)
            )
            buttons["zoom"].clicked.connect(
                lambda _=False, r=role: self._zoom_still(r)
            )
        editor.coord_button.clicked.connect(self._edit_coordinates)

        self.preview.position_changed.connect(self._on_preview_position)
        self.preview.playback_error.connect(self._on_playback_error)
        self.preview.proxy_created.connect(lambda _p: self.status_message("已切换到兼容代理播放"))
        self._wire_cuts()
        editor.timeline.range_changed.connect(self._on_timeline_range)
        self.task_cancel_button.clicked.connect(self._cancel_job)
        self.task_retry_button.clicked.connect(self._retry_job)

    def _init_shortcuts(self) -> None:
        def bind(sequence: str, handler) -> None:
            shortcut = QShortcut(QKeySequence(sequence), self)
            shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            shortcut.activated.connect(handler)

        bind("Space", self._shortcut_play)
        bind("Left", lambda: self._shortcut_step(-1))
        bind("Right", lambda: self._shortcut_step(1))
        bind("Shift+Left", lambda: self._shortcut_seek(-5000))
        bind("Shift+Right", lambda: self._shortcut_seek(5000))
        bind("I", self._mark_in)
        bind("O", self._mark_out)
        bind("1", lambda: self._shortcut_capture(MediaRole.STAND))
        bind("2", lambda: self._shortcut_capture(MediaRole.AIM))
        bind("3", lambda: self._shortcut_capture(MediaRole.RESULT))
        bind("4", lambda: self._shortcut_capture(MediaRole.THROW))
        bind("Ctrl+O", self._pick_local)
        bind("Ctrl+L", self._open_materials)
        for key in ("Ctrl+S", "Ctrl+Return", "Ctrl+Enter"):
            bind(key, self._save_card)

    def _init_autosave(self) -> None:
        self._last_draft = ""
        self.autosave = QTimer(self)
        self.autosave.setInterval(1500)
        self.autosave.timeout.connect(self.flush_draft)
        self.autosave.start()

    # ================================================================ 状态
    def set_state(self, state: WorkbenchState) -> None:
        self.state = state
        index = {
            WorkbenchState.EMPTY: 0,
            WorkbenchState.RESOLVING: 2,
            WorkbenchState.RESOLVED: 1,
            WorkbenchState.DOWNLOADING: 2,
            WorkbenchState.LOADING: 2,
            WorkbenchState.EDITING: 3,
            WorkbenchState.ERROR: 4,
        }[state]
        self.stack.setCurrentIndex(index)
        self._size_stage()
        self.state_label.setText(STATE_LABELS[state])
        colour = {
            WorkbenchState.ERROR: theme.DANGER,
            WorkbenchState.EDITING: theme.OK,
            WorkbenchState.RESOLVED: theme.ACCENT,
        }.get(state, theme.TEXT_DIM)
        self.state_label.setStyleSheet(f"color: {colour}; font-size: 12px;")
        self.asset_label.setVisible(state not in (WorkbenchState.EMPTY, WorkbenchState.RESOLVING))
        self.change_source_button.setVisible(state != WorkbenchState.EMPTY)
        if state is WorkbenchState.EMPTY:
            self.empty_view.set_busy(False)
            self._refresh_recent()
        if state is WorkbenchState.EDITING:
            self.editor.setFocus()

    def _fail(self, message: str, detail: str = "", *, retry=None) -> None:
        self.error_view.set_error(redact(message), redact(detail), title="操作未能完成")
        self._retry_callback = retry
        self.set_state(WorkbenchState.ERROR)

    # ================================================================ 任务
    def _track_job(self, job_id: str, kind: JobKind, label: str) -> None:
        row = self.task_table.rowCount()
        self.task_table.insertRow(row)
        self.task_table.setItem(row, 0, QTableWidgetItem(label))
        self.task_table.setItem(row, 1, QTableWidgetItem("排队中"))
        self.task_table.setItem(row, 2, QTableWidgetItem(""))
        self.task_table.setRowHeight(row, 26)
        self._job_rows[job_id] = row
        self._job_kinds[job_id] = kind.value
        self._job_labels[job_id] = label
        self.jobs_toggle.setText(f"后台任务 {len(self.ctx.queue.active_ids())}")

    def _submit(self, kind: JobKind, data: dict, *, heavy: bool = True, label: str = "") -> str:
        job_id = self.ctx.queue.submit(kind, data, heavy=heavy)
        self._track_job(job_id, kind, label or kind.value)
        if kind in (JobKind.RESOLVE, JobKind.ACQUIRE, JobKind.IMPORT_LOCAL):
            self._job_source_epochs[job_id] = self._source_epoch
        return job_id

    def _flow_job_id(self) -> str | None:
        for job_id, kind in self._job_kinds.items():
            if (kind in (JobKind.RESOLVE.value, JobKind.ACQUIRE.value, JobKind.IMPORT_LOCAL.value)
                    and self._job_source_epochs.get(job_id, self._source_epoch) == self._source_epoch):
                record = self.ctx.jobs_repo.get(job_id)
                if record and record.state not in ("completed", "failed", "cancelled"):
                    return job_id
        return None

    def _cancel_flow_job(self) -> None:
        job_id = self._flow_job_id()
        if job_id:
            self.ctx.queue.cancel(job_id)
        self.set_state(WorkbenchState.EMPTY)

    def _retry_flow(self) -> None:
        callback = getattr(self, "_retry_callback", None)
        if callable(callback):
            callback()
        elif self._pending_url:
            self._resolve_url_text(self._pending_url)
        else:
            self.set_state(WorkbenchState.EMPTY)

    def _on_job_event(self, event: JobEvent) -> None:
        row = self._job_rows.get(event.job_id)
        if row is not None and row < self.task_table.rowCount():
            self.task_table.setItem(row, 1, QTableWidgetItem(event.state.label))
            self.task_table.setItem(row, 2, QTableWidgetItem(event.message or ""))
            if event.state is JobState.FAILED:
                item = self.task_table.item(row, 1)
                if item is not None:
                    item.setForeground(Qt.GlobalColor.red)
        active = len(self.ctx.queue.active_ids())
        self.jobs_toggle.setText(f"后台任务 {active}")
        self.jobs_toggle.setStyleSheet(
            f"color: {theme.ACCENT};" if active else f"color: {theme.TEXT_DIM};"
        )
        kind = self._job_kinds.get(event.job_id, "")
        if self._job_source_epochs.get(event.job_id, self._source_epoch) != self._source_epoch:
            if event.state.is_terminal:
                self._job_source_epochs.pop(event.job_id, None)
            return

        # 解析/下载：进度直接映射到主面板
        if kind == JobKind.RESOLVE.value and self.state is WorkbenchState.RESOLVING:
            self.progress_view.set_progress(event.progress, event.message)
        elif kind == JobKind.ACQUIRE.value and self.state is WorkbenchState.DOWNLOADING:
            self.progress_view.set_progress(event.progress, event.message)
        if event.state is JobState.FAILED:
            record = self.ctx.jobs_repo.get(event.job_id)
            message = (record.error_message if record and record.error_message else event.message) or "未知错误"
            if kind == JobKind.RESOLVE.value:
                self._fail("解析失败：" + event.message, message, retry=lambda: self._resolve_url_text(self._pending_url))
            elif kind == JobKind.ACQUIRE.value:
                self._fail("下载失败：" + event.message, message, retry=self._start_download)
            elif kind == JobKind.SAVE_LINEUP.value:
                if self._save_generations.get(event.job_id, self._generation) == self._generation:
                    if self._lineup_id:
                        self._notify_saved(self._lineup_id, published=False)
                    self._show_blocked([message], title="短片生成失败，编辑进度已保留")
                self.status_message("保存失败，编辑进度已保留：" + event.message)
            elif kind == JobKind.EXTRACT_FRAME.value:
                self.status_message("截图失败：" + event.message)
        if event.state.is_terminal:
            if event.state is not JobState.COMPLETED:
                self._save_generations.pop(event.job_id, None)
            if event.job_id == self._save_job_id:
                self._save_job_id = None
                self.editor.save_button.setEnabled(True)
            self._finalize_job(event)
            if kind == JobKind.SAVE_LINEUP.value:
                self._save_snapshot = None
            self._job_source_epochs.pop(event.job_id, None)

    def _finalize_job(self, event: JobEvent) -> None:
        if event.state is not JobState.COMPLETED:
            return
        result = self.ctx.queue.result(event.job_id)
        if not result:
            return
        kind = self._job_kinds.get(event.job_id, "")
        if kind == JobKind.RESOLVE.value:
            self._on_resolved(result)
        elif kind == JobKind.ACQUIRE.value:
            verified = bool(result.get("verified"))
            if not verified:
                self._fail(
                    "下载完成但文件校验未通过",
                    "任务返回的产物没有通过 ffprobe 校验，请重试或换清晰度。",
                    retry=self._start_download,
                )
                return
            self._load_asset(result["asset_id"], result.get("title", ""))
        elif kind == JobKind.IMPORT_LOCAL.value:
            if self._active_import_id and event.job_id != self._active_import_id:
                return
            self._load_asset(result["asset_id"], result.get("title", ""))
        elif kind == JobKind.EXTRACT_FRAME.value:
            request = self._frame_jobs.pop(event.job_id, None)
            if request and request[1] == self._generation and self._latest_frames.get(request[0]) == event.job_id:
                self._on_frame_ready(result, request[0])
        elif kind == JobKind.SAVE_LINEUP.value:
            generation = self._save_generations.pop(event.job_id, self._generation)
            if generation != self._generation or result.get("lineup_id") != self._lineup_id:
                self.data_changed.emit()
                return
            self._on_saved(result)

    def _toggle_tasks(self, visible: bool) -> None:
        if visible:
            self.task_drawer.show()
            self.task_drawer.raise_()
            self._position_drawer()
        else:
            self.task_drawer.hide()

    def _position_drawer(self) -> None:
        if not self.task_drawer.isVisible():
            return
        margin = 12
        self.task_drawer.move(
            max(margin, self.width() - self.task_drawer.width() - margin),
            max(margin, self.height() - self.task_drawer.height() - margin),
        )

    def _selected_job_id(self) -> str | None:
        rows = self.task_table.selectionModel().selectedRows() if self.task_table.selectionModel() else []
        if not rows:
            return None
        row = rows[0].row()
        for job_id, job_row in self._job_rows.items():
            if job_row == row:
                return job_id
        return None

    def _cancel_job(self) -> None:
        job_id = self._selected_job_id()
        if job_id:
            self.ctx.queue.cancel(job_id)

    def _retry_job(self) -> None:
        job_id = self._selected_job_id()
        if not job_id:
            return
        try:
            self.ctx.queue.retry(job_id)
        except Exception as exc:  # noqa: BLE001
            self.status_message(redact(str(to_app_error(exc))))

    # ================================================================ 导入
    def _on_input_changed(self, text: str) -> None:
        """输入变化即解绑旧预览与授权勾选；新结果未到前不携带旧授权。"""
        from ..safety.share_text import parse_bilibili_share_text

        try:
            parsed = parse_bilibili_share_text(text)
        except Exception:  # noqa: BLE001 - 只做 UI 解绑，不提示错误
            parsed = None
        if parsed is None or parsed.url != self._pending_url:
            self._pending_preview = None
            if self.state is WorkbenchState.RESOLVED:
                self.set_state(WorkbenchState.EMPTY)
        self.resolved_view.rights_check.setChecked(False)

    def _resolve_url(self) -> None:
        self._resolve_url_text(self.empty_view.url())

    def _resolve_url_text(self, raw: str) -> None:
        """粘贴整段分享文案：先做纯文本识别，失败时不创建任务、不改动草稿。"""
        from ..domain.errors import UnsupportedUrlError
        from ..safety.share_text import parse_bilibili_share_text

        text = raw or ""
        if not text.strip():
            self.status_message("请先粘贴视频链接或整段分享文案")
            return
        try:
            parsed = parse_bilibili_share_text(text)
        except UnsupportedUrlError as exc:
            message = exc.message or "无法识别这串分享文案"
            self.status_message(message)
            if hasattr(self.empty_view, "show_hint"):
                self.empty_view.show_hint(message)
            return

        url = parsed.url
        if self.state is WorkbenchState.RESOLVING:
            self.status_message("正在解析，请稍候")
            return
        if self.state is WorkbenchState.RESOLVED and url == self._pending_url:
            # 同一地址重复提交：不创建第二个任务，保留当前预览与勾选
            return

        if hasattr(self.empty_view, "set_url"):
            self.empty_view.set_url(url)
        self.flush_draft()
        self._source_epoch += 1
        self._pending_url = url
        self._pending_preview = None
        self.resolved_view.rights_check.setChecked(False)
        self.progress_view.bar.setVisible(True)
        self.progress_view.set_stage("正在解析链接…", url)
        self.set_state(WorkbenchState.RESOLVING)
        try:
            self._submit(JobKind.RESOLVE, {"url": url}, heavy=False, label="解析链接")
        except Exception as exc:  # noqa: BLE001
            self._fail("无法提交解析任务", redact(str(exc)))

    def _on_resolved(self, result: dict) -> None:
        from ..services.import_service import FormatInfo, PartInfo, SourcePreview

        preview = SourcePreview(
            url=result["url"],
            canonical_url=result.get("canonical_url", result["url"]),
            platform=None,  # type: ignore[arg-type]
            external_id=result.get("external_id"),
            title=result.get("title", ""),
            creator=result.get("creator", ""),
            duration_ms=result.get("duration_ms", 0),
            thumbnail=result.get("thumbnail", ""),
            thumbnail_path=result.get("thumbnail_path", ""),
            parts=[PartInfo(**p) for p in result.get("parts", [])],
            formats=[FormatInfo(**f) for f in result.get("formats", [])],
            note=result.get("note", ""),
        )
        url = source_page(preview.canonical_url) or source_page(preview.url)
        if url:
            self._parsed_materials.pop(url, None)
            self._parsed_materials[url] = preview
            if len(self._parsed_materials) > 20:
                self._parsed_materials.pop(next(iter(self._parsed_materials)))
        self._present_preview(preview)

    def _present_preview(self, preview) -> None:
        self._pending_preview = preview
        self._pending_url = preview.url
        self.resolved_view.set_preview(preview)
        page = parse_qs(urlsplit(source_page(preview.url)).query).get("p", [""])[0]
        if page.isdecimal() and len(page) <= 6:
            index = self.resolved_view.part_combo.findData(int(page))
            if index >= 0:
                self.resolved_view.part_combo.setCurrentIndex(index)
        self.asset_label.setText(preview.title)
        self.set_state(WorkbenchState.RESOLVED)

    def _show_permission_state(self, authorized: bool) -> None:
        if self.state == WorkbenchState.RESOLVED:
            self.state_label.setText("已确认，可以下载" if authorized else STATE_LABELS[self.state])

    def _start_download(self) -> None:
        if not self.resolved_view.rights_check.isChecked():
            self.set_state(WorkbenchState.RESOLVED)
            self.resolved_view.rights_check.setFocus()
            return
        preview = self._pending_preview
        if preview is None:
            self._fail("没有可下载的解析结果", "请先解析链接")
            return
        part_index, selector = self.resolved_view.selection()
        self.progress_view.bar.setVisible(True)
        self.progress_view.set_stage("正在下载素材…", "准备下载")
        self.set_state(WorkbenchState.DOWNLOADING)
        try:
            self._submit(
                JobKind.ACQUIRE,
                {
                    "url": preview.url,
                    "rights_status": "authorized",
                    "part_index": part_index,
                    "format_selector": selector,
                },
                label="下载素材",
            )
        except Exception as exc:  # noqa: BLE001
            self._fail("无法提交下载任务", redact(str(exc)), retry=self._start_download)

    def _bookmark_current(self) -> None:
        preview = self._pending_preview
        if preview is None:
            return
        from ..services.import_service import MediaImportService

        part_index, _selector = self.resolved_view.selection()
        try:
            MediaImportService(self.ctx).bookmark(
                source_page(preview.canonical_url, part_index) or source_page(preview.url, part_index),
                title=preview.title,
                part_id=str(part_index) if part_index else None,
            )
        except AppError as exc:
            self._fail("保存书签失败：" + str(exc))
            return
        self.status_message("已存入「素材库 → 链接与解析」，未下载视频")
        self._refresh_recent()

    def _open_resolved_url(self) -> None:
        preview = self._pending_preview
        if preview is None:
            return
        part, _ = self.resolved_view.selection()
        url = source_page(preview.canonical_url, part) or source_page(preview.url, part)
        if url:
            QDesktopServices.openUrl(QUrl(url))
        else:
            self.status_message("原网页地址不可用，请重新解析链接")

    def _open_materials(self) -> None:
        self.preview.pause()
        self.flush_draft()
        current = self.asset_id if self.state == WorkbenchState.EDITING else None
        dialog = MaterialDialog(self.ctx, self.loader, self._parsed_materials, current, self)
        dialog.releasing.connect(self._release_material)
        dialog.failed.connect(self._restore_material)
        dialog.removed.connect(self._material_removed)
        dialog.finished.connect(self._material_chosen)
        dialog.open()

    def _release_material(self, asset_id: str) -> None:
        if asset_id == self.asset_id:
            self.flush_draft()
            self._released_position = self.preview.position()
            self.preview.set_source(None, 0)
            self.editor.timeline.set_source(None, 0)

    def _restore_material(self, asset_id: str) -> None:
        if asset_id != self.asset_id or not self.asset_info:
            return
        asset = self.ctx.assets_repo.get(asset_id)
        if asset and self.ctx.assets.exists(asset.relative_path):
            path = self.ctx.assets.absolute(asset.relative_path)
            self.preview.set_source(path, self.asset_info.duration_ms)
            self.editor.timeline.set_source(path, self.asset_info.duration_ms, has_audio=self.asset_info.has_audio)
            self.preview.set_position(self._released_position)
            self._refresh_segments()
            self._refresh_range_labels()

    def _material_removed(self, entry: Material) -> None:
        if entry.asset and entry.asset.id == self.asset_id:
            # 先解绑，避免自动保存和关闭窗口时重建已删除的编辑进度。
            self.asset_id = None
            self.asset_info = None
            self.source_title = ""
            self._last_draft = ""
            self._reset_form()
            self._hide_banner()
            self._update_asset_label()
            self._refresh_strip()
            if self.state == WorkbenchState.EDITING:
                self.set_state(WorkbenchState.EMPTY)
        if entry.preview and entry.preview is self._pending_preview:
            self._pending_preview = None
            if self.state == WorkbenchState.RESOLVED:
                self.set_state(WorkbenchState.EMPTY)
        self._refresh_recent()
        self.data_changed.emit()
        self.status_message("素材已删除")

    def _material_chosen(self, result: int) -> None:
        dialog = self.sender()
        dialog.deleteLater()
        if not result:
            return
        entry = dialog.selected
        if dialog.action == "import":
            self._choose_source()
        elif dialog.action == "card":
            self.open_saved_requested.emit(dialog.related.currentData())
        elif dialog.action == "edit":
            if self.state != WorkbenchState.EDITING or self.asset_id != entry.asset.id:
                self._set_asset(entry.asset.id)
        elif dialog.action == "resolve":
            if entry.preview:
                self._source_epoch += 1
                self._present_preview(entry.preview)
            else:
                self._resolve_url_text(entry.url)

    def _choose_source(self) -> None:
        self._source_epoch += 1
        self.flush_draft()
        self.preview.pause()
        self._refresh_recent()
        self.set_state(WorkbenchState.EMPTY)

    def _pick_local(self) -> None:
        from PySide6.QtWidgets import QFileDialog

        path, _ = QFileDialog.getOpenFileName(
            self,
            "选择本地视频",
            "",
            "视频文件 (*.mp4 *.mkv *.mov *.webm *.avi *.m4v *.ts);;所有文件 (*)",
        )
        if path:
            self._import_local_path(path)

    def _import_local_path(self, path: str) -> None:
        candidate = Path(path)
        if not candidate.exists():
            self._fail("文件不存在", path)
            return
        self.progress_view.bar.setVisible(True)
        self.flush_draft()
        self.preview.pause()
        self._source_epoch += 1
        self.progress_view.set_stage("正在导入本地视频…", candidate.name)
        self.set_state(WorkbenchState.LOADING)
        try:
            self._active_import_id = self._submit(JobKind.IMPORT_LOCAL, {"path": str(candidate)}, label="导入本地视频")
        except Exception as exc:  # noqa: BLE001
            self._fail("无法提交导入任务", redact(str(exc)))

    # ================================================================ 载入
    def _load_asset(self, asset_id: str, title: str = "") -> None:
        self.progress_view.bar.setVisible(True)
        self.progress_view.set_stage("正在加载视频…", title or asset_id)
        self.set_state(WorkbenchState.LOADING)
        QApplication.processEvents()
        self._set_asset(asset_id, title)

    def _set_asset(self, asset_id: str, title: str = "") -> None:
        """载入本地素材并进入编辑态（同步 probe，通常 <100ms）。"""
        self.flush_draft()
        self._reset_cuts()
        self._generation += 1
        self._source_epoch += 1
        self._lineup_id = None
        self.asset_id = asset_id
        source_asset = self.ctx.assets_repo.get(asset_id)
        source = self.ctx.sources.get(source_asset.source_id) if source_asset and source_asset.source_id else None
        self.source_title = title or (source.title if source else "") or (Path(source_asset.relative_path).stem if source_asset else "")
        self.name_edit.clear()
        self.instructions_edit.clear()
        self.tags_edit.clear()
        self.editor.aliases_edit.clear()
        self._hide_banner()
        self.start_area_combo.setCurrentIndex(0)
        self.target_area_combo.setCurrentIndex(0)
        self._in_point = 0
        self._out_point = 0
        self._extra_ranges = []
        asset = self.ctx.assets_repo.get(asset_id)
        if asset is None:
            self._fail("素材不在资产库中", asset_id)
            return
        path = self.ctx.assets.absolute(asset.relative_path)
        if not path.exists():
            self._fail("素材文件已丢失", str(path))
            return
        try:
            self.asset_info = self.clips.probe_asset(asset_id)
        except AppError as exc:
            self._fail("无法读取视频信息：" + exc.message, exc.detail)
            return

        editor = self.editor
        editor.player.fps = self.asset_info.fps or 25.0
        editor.player.set_source(path, self.asset_info.duration_ms)
        editor.timeline.set_source(path, self.asset_info.duration_ms, has_audio=self.asset_info.has_audio)
        editor.timeline.set_range(0, 0)
        editor.timeline.set_segments([])
        editor.timeline.set_markers({})
        editor.duration_label.setText("/ " + format_ms(self.asset_info.duration_ms))

        self.segments.clear()
        self.stills.clear()
        self.clip_media = None
        self.editor.play_clip_button.setEnabled(False)
        self.editor.timeline.set_markers({})
        for buttons in self.editor.still_buttons.values():
            buttons["capture"].setText("截取")
        self._refresh_segments()
        self._refresh_range_labels()
        for role, _label in STILL_ROLES:
            self.still_views[role.value].clear_image()
            self.still_labels[role.value].clear()
        self._update_asset_label()
        self._refresh_strip()
        self.editor.source_info_label.setText(self._source_text(asset))
        self.set_state(WorkbenchState.EDITING)
        self._restore_draft()
        self.editor.play_clip_button.setEnabled(self.clip_media is not None)
        self._cut_snapshot = self._cut_state()
        if not self.name_edit.text().strip():
            self._suggest_from_title(self.source_title or Path(path).stem)
        if not self.name_edit.text().strip():
            self.name_edit.setText(Path(self.source_title or "新道具").stem[:40])
        if not self._lineup_id:
            self.editor.save_hint.clear()

    def _source_text(self, asset) -> str:
        source = self.ctx.sources.get(asset.source_id) if asset.source_id else None
        if source is None:
            return "来源：本地文件（未记录外部链接）"
        rights = source.rights_status.label
        if source.canonical_url:
            return f"来源：{source.title or source.id}\n{source.canonical_url}\n授权状态：{rights}"
        return f"来源：{source.title or '本地文件'}\n授权状态：{rights}"

    def _update_asset_label(self) -> None:
        if not self.asset_id or self.asset_info is None:
            self.asset_label.setText("")
            return
        info = self.asset_info
        self.asset_label.setToolTip(
            f"{self.source_title} · {format_ms(info.duration_ms)} · "
            f"{info.width}×{info.height} · {info.fps:.2f} fps"
            + (" · 含音轨" if info.has_audio else " · 无音轨")
        )
        self.asset_label.setText(self.source_title or "本地视频")

    # ================================================================ 预览
    # ================================================================ 截图
    def _capture_frame(self, role: MediaRole) -> None:
        if self.state is not WorkbenchState.EDITING or not self.asset_id:
            self.status_message("请先导入素材")
            return
        self._pending_frame_role = role
        try:
            job_id = self._submit(
                JobKind.EXTRACT_FRAME,
                {
                    "asset_id": self.asset_id,
                    "time_ms": self.preview.position(),
                    "name": f"{self.name_edit.text().strip() or 'frame'}_{role.value}",
                },
                heavy=False,
                label=f"截取{role.label}图",
            )
        except Exception as exc:  # noqa: BLE001
            self.status_message(redact(str(exc)))
            return
        self._frame_jobs[job_id] = (role, self._generation)
        self._latest_frames[role] = job_id

    def _on_frame_ready(self, result: dict, role: MediaRole = MediaRole.STAND) -> None:
        self._pending_frame_role = None
        asset = self.ctx.assets_repo.get(result["asset_id"])
        if asset is None:
            return
        media = LineupMedia(
            asset_id=asset.id,
            role=role,
            display_order=0,
            source_time_ms=result.get("source_time_ms", self.preview.position()),
        )
        self.stills[role.value] = media
        path = self.ctx.assets.absolute(asset.relative_path)
        pixmap = QPixmap(str(path))
        view = self.still_views.get(role.value)
        if view is not None:
            view.set_image(pixmap)
        label = self.still_labels.get(role.value)
        if label is not None:
            label.setText(format_ms(media.source_time_ms or 0))
        self.editor.still_buttons[role.value]["capture"].setText("重新截取")
        self.editor.timeline.set_markers(
            {key: media.source_time_ms or 0 for key, media in self.stills.items()}
        )
        self.status_message(f"{role.label}图已截取")

    def _remove_still(self, role: MediaRole) -> None:
        self.stills.pop(role.value, None)
        view = self.still_views.get(role.value)
        if view is not None:
            view.clear_image()
        self.editor.still_buttons[role.value]["capture"].setText("截取")
        label = self.still_labels.get(role.value)
        if label is not None:
            label.clear()
        self.editor.timeline.set_markers(
            {key: media.source_time_ms or 0 for key, media in self.stills.items()}
        )

    def _zoom_still(self, role: str) -> None:
        media = self.stills.get(role)
        if media is None:
            self.status_message("还没有截图")
            return
        asset = self.ctx.assets_repo.get(media.asset_id)
        if asset is None:
            return
        from .widgets.video_dialog import ImagePreviewDialog

        path = self.ctx.assets.absolute(asset.relative_path)
        ImagePreviewDialog(str(path), self).exec()

    # ================================================================ 保存
    def _collect_media(self) -> list[LineupMedia]:
        media = list(self.stills.values())
        if self.clip_media:
            media.append(self.clip_media)
        return media

    def _build_input(self) -> WorkbenchInput:
        self._complete_name()
        tags = [t.strip() for t in self.tags_edit.text().split(",") if t.strip()]
        segments = self._effective_segments()
        return WorkbenchInput(
            lineup_id=self._lineup_id,
            map_id=self.map_form_combo.currentData(),
            name=self.name_edit.text().strip(),
            grenade_type=GrenadeType.parse(self.type_form_combo.currentData(), GrenadeType.SMOKE),
            side=Side.parse(self.side_form_combo.currentData(), Side.T),
            throw_method=ThrowMethod.parse(self.throw_combo.currentData(), ThrowMethod.UNKNOWN),
            instructions=self.instructions_edit.toPlainText().strip(),
            start_area_id=self.start_area_combo.currentData(),
            target_area_id=self.target_area_combo.currentData(),
            source_asset_id=self.asset_id,
            source_time_ms=segments[0].start_ms if segments else self.preview.position(),
            segments=segments,
            media=self._collect_media(),
            tags=tags,
            aliases=self.editor.aliases_edit.text().strip(),
        )

    def _save_card(self, *, publish: bool = True) -> None:
        if self.state is not WorkbenchState.EDITING or self.asset_id is None:
            self.status_message("请先导入素材")
            return
        try:
            self._save_card_impl(publish=publish)
        except Exception as exc:  # noqa: BLE001 - 任何意外都要让用户看到
            detail = self._log_save_error(exc)
            self._show_blocked(
                [f"保存时发生未预期错误：{exc}", f"详情已写入日志：{detail}"],
                title="保存失败",
            )

    def _log_save_error(self, exc: BaseException) -> str:
        import traceback

        logs = self.ctx.data_dir / "logs"
        try:
            logs.mkdir(parents=True, exist_ok=True)
            path = logs / "workbench-save.log"
            with path.open("a", encoding="utf-8") as handle:
                handle.write(redact(f"\n[{utc_now()}] {type(exc).__name__}: {exc}\n"))
                handle.write(redact(traceback.format_exc()))
            return str(path)
        except OSError:
            return "(无法写入日志)"

    def _save_card_impl(self, *, publish: bool = True) -> None:
        if publish and self._save_job_id is not None:
            self.status_message("上一张卡片仍在保存，请等待完成；编辑进度会自动保留")
            return
        data = self._build_input()
        segments = list(data.segments or [])
        # 空卡片留在自动恢复的工作区，避免空壳混入查询结果。
        draft_problems = self.pipeline.validate(data, publish=publish)
        if draft_problems:
            self.flush_draft()
            self._show_blocked(draft_problems, title="无法保存")
            return
        self._hide_banner()
        try:
            lineup_id = self.pipeline.save_draft(data)
        except AppError as exc:
            self._show_blocked([exc.message], title="保存失败")
            return
        self._lineup_id = lineup_id
        self.editor.status_label.setText("处理中" if segments else "保存中")
        self._refresh_strip()
        self.flush_draft()
        self.data_changed.emit()

        if publish and segments:
            try:
                self._save_job_id = self._submit(
                    JobKind.SAVE_LINEUP,
                    {
                        "lineup_id": lineup_id,
                        "asset_id": self.asset_id,
                        "segments": [seg.to_dict() for seg in segments],
                        "name": data.name,
                    },
                    label="保存并渲染",
                )
                self._save_generations[self._save_job_id] = self._generation
                self._save_snapshot = self._edit_snapshot()
                self.editor.save_button.setEnabled(False)
            except Exception as exc:  # noqa: BLE001
                self._show_blocked(["渲染任务提交失败：" + redact(str(exc))], title="编辑进度已保留")
                return
            self.editor.save_hint.setText("正在后台渲染短片并校验…")
            self.status_message("正在后台渲染短片…")
        elif publish:
            # 图文道具（无视频区间）：不渲染，直接校验并发布
            try:
                outcome = self.pipeline.publish_without_video(lineup_id)
            except AppError as exc:
                self._notify_saved(lineup_id, published=False, incomplete=True)
                self._show_blocked([exc.message], title="保存未完成")
                return
            self._notify_saved(lineup_id, published=outcome.published)
            if outcome.published:
                self._prepare_next_after(lineup_id)
        else:
            self._notify_saved(lineup_id, published=False)

    # ---------------------------------------------------------------- 反馈
    def _show_blocked(self, problems: list[str], *, title: str = "还差一点才能入库") -> None:
        """把「为什么没保存」显示成一个显眼、可操作的横幅，而不是角落小字。"""
        bullet = "\n".join(f"· {item}" for item in problems)
        guide = (
            "可以这样补：在时间轴上按 I / O 标记区间；"
            "或按 1 / 2 / 3 / 4 截一张教学图片；或填写操作说明。"
            "编辑进度会自动保留。"
        )
        self.editor.save_banner.setText(f"{title}：\n{bullet}\n{guide}")
        self.editor.save_banner.setStyleSheet(
            f"background: {theme.BG_ALT}; border: 1px solid {theme.DANGER}; border-radius: 6px;"
            f" color: {theme.DANGER}; padding: 8px 10px; font-size: 13px;"
        )
        self.editor.save_banner.setVisible(True)
        self.editor.save_hint.setText("未保存：" + "；".join(problems))
        self.status_message("未保存：" + "；".join(problems))

    def _hide_banner(self) -> None:
        self.editor.save_banner.setVisible(False)

    def _notify_saved(self, lineup_id: str, *, published: bool, incomplete: bool = False) -> None:
        lineup = self.ctx.lineups.get(lineup_id)
        name = lineup.name if lineup else ""
        map_id = lineup.map_id if lineup else 0
        map_name = lineup.map_display if lineup else ""
        self.editor.status_label.setText(lineup.verification_label if lineup else "")
        self.lineup_saved.emit(lineup_id, map_id)
        if published:
            self.editor.save_banner.setText(
                f"已保存到道具库  ·  {name}"
            )
            self.editor.save_banner.setStyleSheet(
                f"background: {theme.BG_ALT}; border: 1px solid {theme.OK}; border-radius: 6px;"
                f" color: {theme.OK}; padding: 8px 10px; font-size: 13px;"
            )
            self.status_message(f"已保存到道具库：{name}（{map_name}）")
        else:
            self.editor.save_banner.setText(f"编辑进度已保留：「{name}」（{map_name}）。")
            colour, border = theme.WARN, theme.WARN
            self.editor.save_banner.setStyleSheet(
                f"background: {theme.BG_ALT}; border: 1px solid {border}; border-radius: 6px;"
                f" color: {colour}; padding: 8px 10px; font-size: 13px;"
            )
        self.editor.save_banner.setVisible(True)

    def _on_saved(self, result: dict) -> None:
        if result.get("superseded"):
            self._show_blocked(["渲染期间片段被修改，本次产物未写入"], title="未写入")
            self.status_message("渲染结果已过期（片段被修改），未写入卡片")
            return
        if not result.get("published"):
            warnings = "；".join(result.get("warnings") or [])
            self._show_blocked([warnings or "保存未完成"], title="保存未完成")
            self.status_message("编辑进度已保留")
            return
        lineup_id = str(result["lineup_id"])
        self._refresh_strip()
        self.data_changed.emit()
        self._notify_saved(lineup_id, published=True)
        # 渲染结束时只清空提交时的那份内容，不能覆盖用户等待期间的新编辑。
        if self._save_snapshot != self._edit_snapshot():
            self.editor.save_hint.setText("已保存，后续修改仍保留在编辑区")
            self._hide_banner()
            self.flush_draft()
            return
        self._prepare_next_after(lineup_id)

    def _prepare_next_after(self, lineup_id: str) -> None:
        """保存成功后沿用视频和播放位置，只重置单张卡片的内容。"""
        inherited = self.pipeline.inherit_fields(lineup_id)
        position = self.preview.position()
        self._reset_form()
        self._hide_banner()
        self.editor.status_label.setText("未验证")
        self.editor.strip.setCurrentRow(-1)
        if inherited:
            map_index = self.map_form_combo.findData(inherited.get("map_id"))
            if map_index >= 0:
                self.map_form_combo.setCurrentIndex(map_index)
            for combo, key in (
                (self.side_form_combo, "side"),
                (self.type_form_combo, "grenade_type"),
                (self.throw_combo, "throw_method"),
            ):
                index = combo.findData(inherited.get(key))
                if index >= 0:
                    combo.setCurrentIndex(index)
            start_index = self.start_area_combo.findData(inherited.get("start_area_id"))
            if start_index >= 0:
                self.start_area_combo.setCurrentIndex(start_index)
            target_index = self.target_area_combo.findData(inherited.get("target_area_id"))
            if target_index >= 0:
                self.target_area_combo.setCurrentIndex(target_index)
            self.tags_edit.setText(",".join(inherited.get("tags") or []))
        self.preview.set_position(position)
        self.editor.save_hint.setText("上一张已保存")
        self.flush_draft()

    def _reset_form(self) -> None:
        self._generation += 1
        self._lineup_id = None
        self.editor.aliases_edit.clear()
        self._in_point = self._out_point = 0
        self.name_edit.clear()
        self.instructions_edit.clear()
        self.stills.clear()
        self.clip_media = None
        self.editor.play_clip_button.setEnabled(False)
        self.editor.timeline.set_markers({})
        for buttons in self.editor.still_buttons.values():
            buttons["capture"].setText("截取")
        self.segments.clear()
        self._reset_cuts()
        self._refresh_segments()
        self._refresh_range_labels()
        for role, _label in STILL_ROLES:
            self.still_views[role.value].clear_image()
            self.still_labels[role.value].clear()
        self.editor.timeline.set_markers({})
        self.editor.save_hint.setText("")

    # ================================================================ 道具条
    def _refresh_strip(self, *, focus: str | None = None) -> None:
        if not self.asset_id:
            self.editor.set_strip([])
            return
        asset = self.ctx.assets_repo.get(self.asset_id)
        source_id = asset.source_id if asset else None
        entries: list[dict] = []
        for summary in self.ctx.lineups.list_all():
            if source_id and summary.source_id != source_id:
                continue
            if not source_id and summary.source_id:
                continue
            # list_all 只带概要，媒体与片段需要按 id 再取一次（否则缩略图永远是空的）
            lineup = self.ctx.lineups.get(summary.id) or summary
            thumb = None
            for role in (MediaRole.AIM, MediaRole.STAND, MediaRole.THROW, MediaRole.RESULT):
                for media in lineup.media_of(role):
                    media_asset = self.ctx.assets_repo.get(media.asset_id)
                    if media_asset is None or media_asset.kind.value != "image":
                        continue
                    path = self.ctx.assets.absolute(media_asset.relative_path)
                    if path.exists():
                        candidate = QPixmap(str(path))
                        if not candidate.isNull():
                            thumb = candidate.scaled(
                                112,
                                63,
                                Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                                Qt.TransformationMode.SmoothTransformation,
                            )
                            break
                if thumb is not None:
                    break
            segments = lineup.segments
            range_text = (
                f"{format_ms(segments[0].start_ms)}–{format_ms(segments[-1].end_ms)}"
                if segments
                else "未标记区间"
            )
            status = lineup.verification_label
            entries.append(
                {
                    "id": lineup.id,
                    "name": lineup.name,
                    "range_text": range_text,
                    "thumb": thumb,
                    "status": status,
                }
            )
        self.editor.set_strip(entries)
        if focus:
            for row in range(self.editor.strip.count()):
                item = self.editor.strip.item(row)
                if item.data(Qt.ItemDataRole.UserRole) == focus:
                    self.editor.strip.setCurrentRow(row)
                    break

    def _on_strip_activated(self, item) -> None:
        lineup_id = item.data(Qt.ItemDataRole.UserRole)
        if lineup_id:
            self._edit_lineup(lineup_id)

    def _edit_lineup(self, lineup_id: str) -> None:
        lineup = self.ctx.lineups.get(lineup_id)
        if lineup is None:
            return
        self._reset_cuts()
        self._generation += 1
        self._lineup_id = lineup_id
        self.stills.clear()
        self.clip_media = None
        self.editor.play_clip_button.setEnabled(False)
        self.editor.timeline.set_markers({})
        for buttons in self.editor.still_buttons.values():
            buttons["capture"].setText("截取")
        self._in_point = self._out_point = 0
        for key, view in self.still_views.items():
            view.clear_image()
            self.editor.still_buttons[key]["capture"].setText("截取")
            self.still_labels[key].clear()
        self.name_edit.setText(lineup.name)
        self.instructions_edit.setPlainText(lineup.instructions)
        self.tags_edit.setText(",".join(lineup.tags))
        for combo, value in (
            (self.map_form_combo, lineup.map_id),
            (self.side_form_combo, lineup.side.value),
            (self.type_form_combo, lineup.grenade_type.value),
            (self.throw_combo, lineup.throw_method.value),
        ):
            index = combo.findData(value)
            if index >= 0:
                combo.setCurrentIndex(index)
        for combo, area, label in ((self.start_area_combo, lineup.start_area_id, lineup.start_area),
                                   (self.target_area_combo, lineup.target_area_id, lineup.target_area)):
            index = combo.findData(area) if area else combo.findText(label or "")
            combo.setCurrentIndex(max(0, index))
        self.segments = list(lineup.segments)
        # 单段回编直接恢复可编辑区间，否则保存时旧列表会覆盖新的入点、出点。
        if len(self.segments) == 1:
            segment = self.segments.pop()
            self._in_point, self._out_point = segment.start_ms, segment.end_ms
            self.phase_combo.setCurrentIndex(max(0, self.phase_combo.findData(segment.phase.value)))
        self.editor.advanced_ranges_button.setChecked(len(self.segments) > 1)
        self._refresh_segments()
        self._refresh_range_labels()
        self._cut_snapshot = self._cut_state()
        for role, media_items in lineup.media.items():
            for media in media_items:
                asset = self.ctx.assets_repo.get(media.asset_id)
                if media.role is MediaRole.THROW and asset is not None and asset.kind.value == "video":
                    self.clip_media = media
                else:
                    self.stills[media.role.value] = media
                    asset = self.ctx.assets_repo.get(media.asset_id)
                    if asset is not None:
                        path = self.ctx.assets.absolute(asset.relative_path)
                        pixmap = QPixmap(str(path))
                        view = self.still_views.get(media.role.value)
                        if view is not None:
                            view.set_image(pixmap)
                        label = self.still_labels.get(media.role.value)
                        if label is not None:
                            label.setText(format_ms(media.source_time_ms or 0))
                        self.editor.still_buttons[media.role.value]["capture"].setText("重新截取")
        self.editor.timeline.set_markers({k: m.source_time_ms or 0 for k, m in self.stills.items()})
        self.editor.play_clip_button.setEnabled(self.clip_media is not None)
        self.editor.status_label.setText(
            lineup.verification_label
        )
        if hasattr(self.editor, "aliases_edit"):
            self.editor.aliases_edit.setText(lineup.aliases)
        self.status_message("已载入该道具，可继续编辑")

    # ================================================================ 草稿
    def _draft_payload(self) -> dict:
        return {
            "format": "nadeassist-workspace/2",
            "lineup_id": self._lineup_id,
            "asset_id": self.asset_id,
            "title": self.source_title,
            "name": self.name_edit.text(),
            "instructions": self.instructions_edit.toPlainText(),
            "tags": self.tags_edit.text(),
            "aliases": self.editor.aliases_edit.text(),
            "map": self.map_form_combo.currentData(),
            "side": self.side_form_combo.currentData(),
            "type": self.type_form_combo.currentData(),
            "throw": self.throw_combo.currentData(),
            "start": self.start_area_combo.currentData(),
            "target": self.target_area_combo.currentData(),
            "position": self.preview.position(),
            "in": self._in_point,
            "out": self._out_point,
            "segments": [seg.to_dict() for seg in self.segments],
            "media": [
                {
                    "asset_id": media.asset_id,
                    "role": media.role.value,
                    "display_order": media.display_order,
                    "source_time_ms": media.source_time_ms,
                }
                for media in self._collect_media()
            ],
        }

    def _edit_snapshot(self) -> dict:
        payload = self._draft_payload()
        # 播放自然前进不算编辑，新请求的截图在结果返回前也要受保护。
        payload.pop("position")
        payload["captures"] = self._latest_frames.copy()
        return payload

    def flush_draft(self) -> None:
        if not getattr(self, "drafts", None) or not self.asset_id or self._restoring:
            return
        payload = self._draft_payload()
        signature = json.dumps(payload, ensure_ascii=False, sort_keys=True)
        if signature == self._last_draft:
            return
        try:
            self.drafts.save(self.asset_id, payload)
        except AppError as exc:
            self.editor.save_hint.setText("自动保存失败：" + exc.message)
            return
        self._last_draft = signature
        if self.state == WorkbenchState.EDITING:
            self.state_label.setText("进度已自动保存")

    def _restore_draft(self) -> None:
        data = self.drafts.load(self.asset_id) if self.asset_id else None
        self._last_draft = ""
        self._restoring = True
        try:
            if not data:
                return
            self.source_title = data.get("title", self.source_title)
            lineup_id = data.get("lineup_id")
            self._lineup_id = lineup_id if lineup_id and self.ctx.lineups.get(lineup_id) else None
            for combo, key in (
                (self.map_form_combo, "map"),
                (self.side_form_combo, "side"),
                (self.type_form_combo, "type"),
                (self.throw_combo, "throw"),
                (self.start_area_combo, "start"),
                (self.target_area_combo, "target"),
            ):
                index = combo.findData(data.get(key))
                if index >= 0:
                    combo.setCurrentIndex(index)
            self.name_edit.setText(data.get("name", ""))
            self.tags_edit.setText(data.get("tags", ""))
            self.editor.aliases_edit.setText(data.get("aliases", ""))
            self.instructions_edit.setPlainText(data.get("instructions", ""))
            self.segments = [Segment.from_dict(seg) for seg in data.get("segments", [])]
            if len(self.segments) > 1:
                self.editor.advanced_ranges_button.setChecked(False)
            for raw in data.get("media", []):
                media = LineupMedia(
                    asset_id=raw["asset_id"],
                    role=MediaRole(raw["role"]),
                    display_order=raw.get("display_order", 0),
                    source_time_ms=raw.get("source_time_ms"),
                )
                asset = self.ctx.assets_repo.get(media.asset_id)
                if asset is not None and asset.kind.value == "video":
                    self.clip_media = media
                elif asset is not None:
                    self._on_frame_ready(
                        {"asset_id": asset.id, "source_time_ms": media.source_time_ms}, media.role
                    )
            self._in_point = int(data.get("in", 0))
            self._out_point = int(data.get("out", 0))
            self._refresh_range_labels()
            self._refresh_segments()
            self.preview.set_position(int(data.get("position", 0)))
            self.status_message("已恢复上次的编辑进度")
        finally:
            self._restoring = False

    def _refresh_recent(self) -> None:
        entries: list[tuple[str, str, str]] = []
        for asset in originals(self.ctx):
            if not self.ctx.assets.exists(asset.relative_path):
                continue
            source = self.ctx.sources.get(asset.source_id) if asset.source_id else None
            title = source.title if source else asset.relative_path.split("/")[-1]
            draft = self.drafts.load(asset.id)
            subtitle = "可继续编辑" if draft else "最近导入"
            entries.append((asset.id, title or "本地视频", subtitle))
            if len(entries) >= RECENT_LIMIT:
                break
        self.empty_view.set_recent(entries)

    # ================================================================ 联动编辑
    def open_lineup_for_edit(self, lineup_id: str) -> None:
        """从道具库「重新编辑视频」进入：恢复原素材、区间与关键帧。"""
        lineup = self.ctx.lineups.get(lineup_id)
        if lineup is None:
            return
        asset_id = None
        for row in self.ctx.lineups.segment_sources(lineup_id):
            candidate = row.get("source_asset_id")
            if candidate and self.ctx.assets_repo.is_released(candidate):
                QMessageBox.information(self, "需要原素材", "已清理完整视频。请重新导入相同文件，再编辑原有区间。")
                return
            if candidate and self.ctx.assets_repo.get(candidate):
                asset_id = candidate
                break
        if asset_id is None:
            for items in lineup.media.values():
                for media in items:
                    asset = self.ctx.assets_repo.get(media.asset_id)
                    if asset is not None and asset.kind.value == "video":
                        asset_id = asset.id
                        break
                if asset_id:
                    break
        if asset_id:
            self._set_asset(asset_id, lineup.source_title or "")
        self._edit_lineup(lineup_id)
        self.editor.editor_scroll.ensureWidgetVisible(self.editor.basic_card)

    def _suggest_from_title(self, title: str) -> None:
        """根据视频标题/文件名推荐地图与名称（只填空字段，不覆盖用户输入）。"""
        text = (title or "").lower()
        if not text:
            return
        if not self.map_form_combo.currentData():
            return
        map_info = self.ctx.maps.get(self.map_combo_current_id())
        if map_info is not None:
            names = [map_info.display_name, map_info.game_name, *map_info.alias_list]
            if not any(name.lower() in text for name in names if name):
                for candidate in self.ctx.maps.list_maps():
                    pool = [candidate.display_name, candidate.game_name, *candidate.alias_list]
                    if any(name.lower() in text for name in pool if name):
                        index = self.map_form_combo.findData(candidate.id)
                        if index >= 0:
                            self.map_form_combo.setCurrentIndex(index)
                            map_info = candidate
                        break
        if map_info is None:
            return
        matched_area = None
        for area in self.ctx.maps.areas(map_info.id):
            pool = [area.label, *area.alias_list]
            if any(name.lower() in text for name in pool if name):
                matched_area = area
                break
        if matched_area is not None:
            index = self.target_area_combo.findData(matched_area.id)
            if index >= 0 and not self.target_area_combo.currentData():
                self.target_area_combo.setCurrentIndex(index)
        if not self.name_edit.text().strip():
            self._complete_name()

    def map_combo_current_id(self) -> int | None:
        return self.map_form_combo.currentData()
    # ================================================================ 其他
    def _complete_name(self) -> None:
        if self.name_edit.text().strip():
            return
        start = self.start_area_combo.currentText().replace("（未指定）", "")
        target = self.target_area_combo.currentText().replace("（未指定）", "")
        if start or target:
            self.name_edit.setText(
                (start + (" → " if start and target else "") + target + self.type_form_combo.currentText())[:80]
            )

    def _populate_maps(self) -> None:
        previous = self.map_form_combo.currentData()
        self.map_form_combo.blockSignals(True)
        self.map_form_combo.clear()
        for map_info in self.ctx.maps.list_maps():
            self.map_form_combo.addItem(map_info.display_name, map_info.id)
        self.map_form_combo.setCurrentIndex(max(0, self.map_form_combo.findData(previous)))
        self.map_form_combo.blockSignals(False)
        self._on_map_changed()

    def _on_map_changed(self) -> None:
        map_id = self.map_form_combo.currentData()
        start_id, target_id = self.start_area_combo.currentData(), self.target_area_combo.currentData()
        self.start_area_combo.clear()
        self.target_area_combo.clear()
        self.start_area_combo.addItem("（未指定）", None)
        self.target_area_combo.addItem("（未指定）", None)
        if not map_id:
            return
        for area in self.ctx.maps.areas(map_id):
            self.start_area_combo.addItem(area.label, area.id)
            self.target_area_combo.addItem(area.label, area.id)
        self.start_area_combo.setCurrentIndex(max(0, self.start_area_combo.findData(start_id)))
        self.target_area_combo.setCurrentIndex(max(0, self.target_area_combo.findData(target_id)))

    def _edit_coordinates(self) -> None:
        if not self._lineup_id:
            self.status_message("请先保存道具再录入坐标")
            return
        from .dialogs import CoordinateDialog

        lineup = self.ctx.lineups.get(self._lineup_id)
        if lineup is None:
            return
        dialog = CoordinateDialog(self, lineup.xyz_json or "")
        if dialog.exec() and dialog.xyz:
            self.ctx.lineups.set_coordinates(
                self._lineup_id,
                xyz=json.dumps({"x": dialog.xyz[0], "y": dialog.xyz[1], "z": dialog.xyz[2]}),
                angles=(
                    json.dumps(
                        {"pitch": dialog.angles[0], "yaw": dialog.angles[1], "roll": dialog.angles[2]}
                    )
                    if dialog.angles
                    else None
                ),
                landing=None,
            )
            self.status_message("坐标已保存")

    def _open_clip(self) -> None:
        if not self.clip_media:
            return
        asset = self.ctx.assets_repo.get(self.clip_media.asset_id)
        if asset is None:
            return
        path = self.ctx.assets.absolute(asset.relative_path)
        if path.exists():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(path.parent)))

    def _on_playback_error(self, message: str) -> None:
        """播放失败时尝试生成兼容代理（H.264/AAC，时间戳一致）。"""
        if self.asset_id is None or self.preview.using_proxy():
            self.status_message("播放失败：" + message)
            return
        self.status_message("当前格式无法直接播放，正在生成兼容代理…")
        try:
            self._submit(
                JobKind.PROXY,
                {"asset_id": self.asset_id},
                label="生成兼容代理",
            )
        except Exception as exc:  # noqa: BLE001
            self.status_message("生成代理失败：" + redact(str(exc)))

    def _shortcut_play(self) -> None:
        if self.state is not WorkbenchState.EDITING:
            return
        if isinstance(QApplication.focusWidget(), (QLineEdit, QPlainTextEdit)):
            return
        self.preview.toggle_play()

    def _shortcut_step(self, direction: int) -> None:
        if self.state is not WorkbenchState.EDITING:
            return
        if isinstance(QApplication.focusWidget(), (QLineEdit, QPlainTextEdit)):
            return
        self.preview.step_frame(direction)

    def _shortcut_seek(self, delta: int) -> None:
        if self.state is not WorkbenchState.EDITING:
            return
        self.preview.set_position(self.preview.position() + delta)

    def _shortcut_capture(self, role: MediaRole) -> None:
        if self.state is not WorkbenchState.EDITING:
            return
        if isinstance(QApplication.focusWidget(), (QLineEdit, QPlainTextEdit)):
            return
        self._capture_frame(role)

    def status_message(self, text: str) -> None:
        window = self.window()
        if hasattr(window, "statusBar"):
            window.statusBar().showMessage(text, 6000)
        self.state_label.setToolTip(text)

    def on_shown(self) -> None:
        self.flush_draft()
        self._populate_maps()
        if self.state is WorkbenchState.EMPTY:
            self._refresh_recent()
            latest = self.drafts.latest_asset()
            if latest:
                self._set_asset(latest)

    def heightForWidth(self, width: int) -> int:
        # 播放区按剩余空间缩放，不能让隐藏的导入页或视频原始高度撑开整个工作台。
        return self.minimumSizeHint().height()

    def _size_stage(self) -> None:
        current = self.stack.currentWidget()
        if current is not None:
            self.stack.setMinimumHeight(max(320, current.minimumSizeHint().height()))
            self.stack.setMinimumWidth(current.minimumSizeHint().width())

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt 覆写
        super().resizeEvent(event)
        self._position_drawer()
        if hasattr(self, "editor") and hasattr(self.editor, "splitter"):
            # 页面本身可能被外层滚动区撑宽，窗口宽度更能代表实际可用空间
            window = self.window()
            available = min(self.width(), window.width() if window is not None else self.width())
            self.editor.player.stage.setMinimumHeight(158 if available < 1000 else 218)
            direction = Qt.Orientation.Vertical if available < 1000 else Qt.Orientation.Horizontal
            if self.editor.splitter.orientation() != direction:
                self.editor.editor_scroll.setMinimumHeight(170 if available < 1000 else 80)
                self.editor.splitter.setOrientation(direction)
                self.editor.splitter.setSizes(
                    [360, 260] if direction == Qt.Orientation.Vertical else [790, 450]
                )
                self._size_stage()

    # 兼容旧属性访问 ------------------------------------------------------
    @property
    def stills_editor_page(self):
        return self.editor

    @property
    def card_editor_page(self):
        return self.editor

    @property
    def editor_scroll(self):
        return self.editor.editor_scroll

    @property
    def advanced_toggle(self):
        return self.editor.advanced_toggle

    @property
    def source_info_label(self):
        return self.editor.source_info_label

    @property
    def source_time_label(self):
        return self.editor.timecode_label
