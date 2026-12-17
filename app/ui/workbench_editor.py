"""素材工作台的编辑态界面：左侧播放器+时间轴、右侧道具表单、底部道具条。

布局比例由 QSplitter 控制（左 65–75% / 右 25–35%），用户可拖动并记忆。
"""

from __future__ import annotations

import math

from PySide6.QtCore import QSize, Qt, Signal, QSignalBlocker
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFormLayout,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QPushButton,
    QSizePolicy,
    QSlider,
    QSplitter,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from . import theme
from .widgets.visuals import icon
from ..domain.enums import GrenadeType, MediaRole, Side, ThrowMethod
from .widgets.common import Card, ImageView
from .widgets.thumbnail_timeline import ThumbnailTimeline
from .widgets.video_player import MULTIMEDIA_AVAILABLE, VideoPlayer

STILL_ROLES = (
    (MediaRole.STAND, "站位图"),
    (MediaRole.AIM, "瞄准图"),
    (MediaRole.THROW, "出手图"),
    (MediaRole.RESULT, "落点图"),
)
STILL_KEYS = {
    MediaRole.STAND: "1",
    MediaRole.AIM: "2",
    MediaRole.RESULT: "3",
    MediaRole.THROW: "4",
}


class EditorView(QWidget):
    save_requested = Signal()
    new_lineup_requested = Signal()
    zoom_image_requested = Signal(str)  # role value

    def __init__(self, loader, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(8)
        # 保存布局在滚动区之外，避免矮窗口把主操作挤出可见区域。
        self.bottom_bar = QGridLayout()
        self.bottom_bar.setContentsMargins(8, 0, 0, 0)

        # ================================================== 主分栏
        self.splitter = QSplitter(Qt.Orientation.Horizontal)
        self.splitter.setChildrenCollapsible(False)

        # ---------- 左：播放器 + 时间轴
        left = QWidget()
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(0, 0, 8, 0)
        left_layout.setSpacing(6)
        self.player = VideoPlayer(loader)
        self.player.seek_slider.hide()
        self.player.time_label.hide()
        left_layout.addWidget(self.player, 1)

        cut = QVBoxLayout()
        cut.setSpacing(5)
        timeline_header = QHBoxLayout()
        caption = QLabel("剪辑时间轴")
        caption.setObjectName("SectionTitle")
        timeline_header.addWidget(caption)
        self.undo_cut = QToolButton()
        self.redo_cut = QToolButton()
        for btn, key, tip in ((self.undo_cut, "undo", "撤销区间修改"), (self.redo_cut, "redo", "重做区间修改")):
            btn.setIcon(icon(key))
            btn.setToolTip(tip)
            btn.setAccessibleName(tip)
            btn.setEnabled(False)
            timeline_header.addWidget(btn)
        timeline_header.addSpacing(12)
        timeline_header.setSpacing(6)
        self.timecode_label = QLabel("00:00.000")
        self.timecode_label.setStyleSheet(
            f"font-family: Consolas; font-size: 14px; color: {theme.TEXT};"
        )
        self.player.clock.addWidget(self.timecode_label)
        self.duration_label = QLabel("/ 00:00.000")
        self.duration_label.setObjectName("Hint")
        self.duration_label.setStyleSheet(f"font: 14px Consolas; color: {theme.TEXT_DIM};")
        self.player.clock.addWidget(self.duration_label)
        self.player.clock.addStretch()
        timeline_header.addSpacing(12)
        timeline_header.addStretch()
        self.mark_in_button = QPushButton("入点  I")
        self.mark_out_button = QPushButton("出点  O")
        self.keep_range_button = QPushButton("＋ 保留此段")
        self.keep_range_button.setToolTip("用 I / O 或 Shift 拖动选择区间，逐段保留后按源时间顺序拼接")
        for button in (self.mark_in_button, self.mark_out_button, self.keep_range_button):
            timeline_header.addWidget(button)
        timeline_header.addStretch()
        self.zoom_out_button = QToolButton()
        self.zoom_out_button.setText("－")
        self.zoom_out_button.setToolTip("缩小时间轴")
        timeline_header.addWidget(self.zoom_out_button)
        self.zoom_slider = QSlider(Qt.Orientation.Horizontal)
        self.zoom_slider.setRange(0, 100)
        self.zoom_slider.setMaximumWidth(145)
        self.zoom_slider.setAccessibleName("时间轴缩放")
        self.zoom_slider.setToolTip("缩放时间轴 · 滚轮缩放 · 中键平移")
        timeline_header.addWidget(self.zoom_slider)
        self.zoom_in_button = QToolButton()
        self.zoom_in_button.setText("＋")
        self.zoom_in_button.setToolTip("放大时间轴")
        timeline_header.addWidget(self.zoom_in_button)
        self.zoom_reset_button = QToolButton()
        self.zoom_reset_button.setText("适配")
        timeline_header.addWidget(self.zoom_reset_button)
        cut.addLayout(timeline_header)

        self.timeline = ThumbnailTimeline(loader)
        self.zoom_slider.valueChanged.connect(lambda x: self.timeline.set_zoom(100 ** (x / 100)))
        self.timeline.zoom_changed.connect(self._reflect_zoom)
        cut.addWidget(self.timeline)

        range_row = QHBoxLayout()
        range_row.setSpacing(6)
        self.in_label = QLabel("入点 —")
        self.in_label.setStyleSheet(f"color: {theme.OK}; font-family: Consolas;")
        range_row.addWidget(self.in_label)
        self.out_label = QLabel("出点 —")
        self.out_label.setStyleSheet(f"color: {theme.WARN}; font-family: Consolas;")
        range_row.addWidget(self.out_label)
        self.length_label = QLabel("")
        self.length_label.setObjectName("Hint")
        range_row.addWidget(self.length_label)
        range_row.addStretch(1)
        self.clear_range_button = QPushButton("清除选择")
        self.advanced_ranges_button = QToolButton()
        self.advanced_ranges_button.setText("多区间拼接")
        self.advanced_ranges_button.setCheckable(True)
        self.advanced_ranges_button.setToolTip("高级模式：保留多个区间并按顺序拼接")
        range_row.addWidget(self.clear_range_button)
        range_row.addWidget(self.advanced_ranges_button)
        cut.addLayout(range_row)

        # 多区间高级表格（默认隐藏）
        from PySide6.QtWidgets import QAbstractItemView, QHeaderView, QTableWidget, QTableWidgetItem

        self.segment_table = QTableWidget(0, 4)
        self.segment_table.setHorizontalHeaderLabels(["#", "起点", "终点", "时长 / 阶段"])
        self.segment_table.verticalHeader().setVisible(False)
        self.segment_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.segment_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.segment_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.segment_table.setMaximumHeight(112)
        self.segment_table.setVisible(False)
        cut.addWidget(self.segment_table)
        advanced_rows = QHBoxLayout()
        self.phase_combo = QComboBox()
        from ..domain.enums import PhaseLabel

        for phase in PhaseLabel:
            self.phase_combo.addItem(phase.label, phase.value)
        self.add_segment_button = QPushButton("＋ 加入当前区间")
        self.remove_segment_button = QPushButton("删除选中")
        self.clear_segments_button = QPushButton("清空列表")
        self.segment_summary = QLabel("尚未标记区间")
        self.segment_summary.setObjectName("Hint")
        advanced_rows.addWidget(self.phase_combo)
        for widget in (
            self.add_segment_button,
            self.remove_segment_button,
            self.clear_segments_button,
        ):
            advanced_rows.addWidget(widget)
        advanced_rows.addStretch(1)
        self.segment_actions = QWidget()
        self.segment_actions.setLayout(advanced_rows)
        self.segment_actions.setVisible(False)
        cut.addWidget(self.segment_actions)
        from PySide6.QtWidgets import QScrollArea
        self.chip_scroll = QScrollArea()
        self.chip_scroll.setWidgetResizable(True)
        self.chip_scroll.setFixedHeight(44)
        self.chip_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        chips = QWidget()
        self.chips = QHBoxLayout(chips)
        self.chips.setContentsMargins(0, 0, 0, 0)
        self.chips.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self.chip_scroll.setWidget(chips)
        self.preview_cut = QPushButton("预览成片")
        self.preview_cut.setIcon(icon("play"))
        self.preview_cut.setEnabled(False)
        self.preview_cut.setCheckable(True)
        self.preview_cut.setToolTip("按成片顺序预览，重叠区间自动合并")
        self.segment_summary.setToolTip("Shift 拖动选择区间，也可用 I / O")
        self.segment_summary.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self.segment_summary.setMinimumWidth(0)
        self.segment_summary.setWordWrap(True)
        self.keep_range_button.setObjectName("Primary")
        self.timeline.setFixedHeight(96)
        self.splitter.addWidget(left)

        # ---------- 右：道具编辑
        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(8, 0, 0, 0)
        right_layout.setSpacing(8)

        basic = Card("道具卡片")
        self.basic_card = basic
        basic.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
        form = QFormLayout()
        form.setFormAlignment(Qt.AlignmentFlag.AlignTop)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        form.setHorizontalSpacing(10)
        form.setVerticalSpacing(5)
        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText("例如：匪家窗口烟（未验证）")
        self.name_edit.setMinimumHeight(32)
        form.addRow("名称", self.name_edit)
        self.map_form_combo = QComboBox()
        form.addRow("地图", self.map_form_combo)
        side_row = QHBoxLayout()
        side_row.setContentsMargins(0, 0, 0, 0)
        self.side_form_combo = QComboBox()
        self.side_form_combo.addItem("匪", Side.T.value)
        self.side_form_combo.addItem("警", Side.CT.value)
        self.type_form_combo = QComboBox()
        for grenade in GrenadeType:
            self.type_form_combo.addItem(grenade.label, grenade.value)
        side_row.addWidget(self.side_form_combo)
        side_row.addWidget(self.type_form_combo)
        side_holder = QWidget()
        side_holder.setLayout(side_row)
        form.addRow("阵营/类型", side_holder)
        area_row = QHBoxLayout()
        area_row.setContentsMargins(0, 0, 0, 0)
        self.start_area_combo = QComboBox()
        self.target_area_combo = QComboBox()
        area_row.addWidget(self.start_area_combo)
        area_row.addWidget(QLabel("→"))
        area_row.addWidget(self.target_area_combo)
        area_holder = QWidget()
        area_holder.setLayout(area_row)

        self.throw_combo = QComboBox()
        for method in ThrowMethod:
            self.throw_combo.addItem(method.label, method.value)

        basic.add_layout(form)
        for combo in (
            self.map_form_combo,
            self.side_form_combo,
            self.type_form_combo,
            self.start_area_combo,
            self.target_area_combo,
            self.throw_combo,
        ):
            combo.setMinimumWidth(0)
            combo.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.name_edit.setMinimumWidth(0)
        self.name_edit.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.aliases_edit = QLineEdit()
        self.aliases_edit.setPlaceholderText("中英文别名，逗号分隔（用于检索）")


        # 高级字段默认折叠
        self.advanced_toggle = QToolButton()
        self.advanced_toggle.setText("点位、投掷方式与更多选项  +")
        self.advanced_toggle.setCheckable(True)
        self.advanced_toggle.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        self.advanced_toggle.setMaximumHeight(24)
        self.advanced_toggle.setStyleSheet(
            f"QToolButton {{ border: none; color: {theme.TEXT_DIM}; padding: 4px 0; }}"
        )
        basic.add(self.advanced_toggle)
        basic.body().setSpacing(5)
        basic.body().setContentsMargins(10, 8, 10, 8)
        self.advanced_panel = QWidget()
        advanced_form = QFormLayout(self.advanced_panel)
        advanced_form.setContentsMargins(0, 0, 0, 0)
        advanced_form.setVerticalSpacing(5)
        advanced_form.addRow("起点和落点", area_holder)
        advanced_form.addRow("投掷方式", self.throw_combo)
        advanced_form.addRow("别名", self.aliases_edit)
        self.tags_edit = QLineEdit()
        self.tags_edit.setPlaceholderText("逗号分隔，例如：常用,窗口,跳投")
        advanced_form.addRow("标签", self.tags_edit)
        self.instructions_edit = QPlainTextEdit()
        self.instructions_edit.setPlaceholderText(
            "选填"
        )
        self.instructions_edit.setFixedHeight(48)
        form.addRow("操作说明", self.instructions_edit)
        self.source_info_label = QLabel("来源：—")
        self.source_info_label.setObjectName("Faint")
        self.source_info_label.setWordWrap(True)
        advanced_form.addRow("来源/授权", self.source_info_label)
        coord_row = QHBoxLayout()
        self.coord_edit = QLineEdit()
        self.coord_edit.setPlaceholderText("getpos 坐标（可选，离线练习采集）")
        self.coord_button = QPushButton("录入")
        coord_row.addWidget(self.coord_edit)
        coord_row.addWidget(self.coord_button)
        coord_holder = QWidget()
        coord_holder.setLayout(coord_row)
        advanced_form.addRow("地图坐标", coord_holder)
        self.status_label = QLabel("未验证")
        self.status_label.setObjectName("Faint")
        advanced_form.addRow("验证状态", self.status_label)
        basic.add(self.advanced_panel)
        self.advanced_panel.setVisible(False)
        right_layout.addWidget(basic)

        # 关键画面
        stills_card = Card("关键画面")
        self.stills_card = stills_card
        stills_card.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
        stills_grid = QGridLayout()
        stills_grid.setSpacing(6)
        self.still_views: dict[str, ImageView] = {}
        self.still_labels: dict[str, QLabel] = {}
        self.still_buttons: dict[str, dict[str, QPushButton]] = {}
        from PySide6.QtWidgets import QMenu
        for index, (role, label) in enumerate(sorted(STILL_ROLES, key=lambda r: STILL_KEYS[r[0]])):
            holder = QFrame()
            holder.setStyleSheet(
                f"QFrame {{ border: none; background: {theme.BG_ALT}; }}"
            )
            holder_layout = QVBoxLayout(holder)
            holder_layout.setContentsMargins(3, 3, 3, 3)
            holder_layout.setSpacing(4)
            title_row = QHBoxLayout()
            title = QLabel(label)
            title.setStyleSheet("font-size: 12px; font-weight: 600;")
            title_row.addWidget(title)
            shortcut = QLabel(f"[{STILL_KEYS[role]}]")
            shortcut.setObjectName("Faint")
            title_row.addWidget(shortcut)
            title_row.addStretch(1)
            holder_layout.addLayout(title_row)
            view = ImageView("", min_height=44)
            view.setFixedHeight(58)
            view.setMinimumWidth(30)
            view.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
            self.still_views[role.value] = view
            holder_layout.addWidget(view)
            buttons = QGridLayout()
            buttons.setSpacing(4)
            capture = QPushButton("截取")
            capture.setToolTip(f"截取当前画面作为{label}（快捷键 {STILL_KEYS[role]}）")
            replace = QPushButton("替换")
            delete = QPushButton("删除")
            zoom = QPushButton("放大")
            for hidden in (replace, delete, zoom):
                hidden.setParent(holder)
                hidden.hide()
            menu = QMenu(holder)
            menu.addAction("放大图片", zoom.click)
            menu.addAction("替换为当前帧", replace.click)
            menu.addAction("移除图片", delete.click)
            more = QToolButton()
            more.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
            more.setMenu(menu)
            more.setToolTip("放大、替换或移除")
            more.setText("···")
            more.setFixedWidth(24)
            more.setStyleSheet("padding: 0;")
            capture.setStyleSheet("padding: 3px 0; font-size:11px;")
            capture.setMinimumWidth(36)
            capture.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
            buttons.addWidget(capture, 0, 0)
            buttons.addWidget(more, 0, 1)
            status = QLabel()
            status.setObjectName("Faint")
            status.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
            holder_layout.addLayout(buttons)
            holder_layout.addWidget(status)
            self.still_labels[role.value] = status
            self.still_buttons[role.value] = {
                "capture": capture,
                "replace": replace,
                "delete": delete,
                "zoom": zoom,
            }
            stills_grid.addWidget(holder, 0, index)
            stills_grid.setColumnStretch(index, 1)
        stills_card.body().setContentsMargins(8, 8, 8, 8)
        stills_card.body().addLayout(stills_grid)
        right_layout.addWidget(stills_card)

        # 保存动作
        actions = self.bottom_bar
        actions.setSpacing(8)
        self.save_button = QPushButton("保存并制作下一个")
        self.save_button.setObjectName("Primary")
        self.save_button.setMinimumHeight(32)
        self.save_button.setToolTip("保存到道具库，沿用当前视频、地图和阵营继续制作  Ctrl+S / Ctrl+Enter")
        self.new_button = QPushButton("新建道具")
        self.new_button.setToolTip("清空当前卡片，直接新建，不保存本次修改")
        actions.setColumnStretch(0, 2)
        actions.setColumnStretch(1, 1)
        actions.addWidget(self.save_button, 0, 0)
        actions.addWidget(self.new_button, 0, 1)
        self.save_button.clicked.connect(self.save_requested.emit)
        self.new_button.clicked.connect(self.new_lineup_requested.emit)
        self.save_hint = QLabel()
        self.save_hint.setObjectName("Faint")
        self.save_hint.setWordWrap(True)
        actions.addWidget(self.save_hint, 1, 0, 1, 2)
        right_layout.addStretch(1)

        from PySide6.QtWidgets import QScrollArea

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        scroll.setWidget(right)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setMinimumWidth(344)
        self.editor_scroll = scroll
        right_shell = QWidget()
        shell_layout = QVBoxLayout(right_shell)
        shell_layout.setContentsMargins(0, 0, 0, 0)
        shell_layout.setSpacing(8)
        shell_layout.addWidget(scroll, 1)
        save_panel = QWidget()
        save_panel.setLayout(actions)
        shell_layout.addWidget(save_panel)
        self.save_panel = save_panel
        self.splitter.addWidget(right_shell)
        self.splitter.setStretchFactor(0, 66)
        self.splitter.setStretchFactor(1, 34)
        self.splitter.setSizes([820, 420])
        root.addWidget(self.splitter, 1)
        root.addLayout(cut)
        self.save_banner = QLabel("")
        self.save_banner.setWordWrap(True)
        self.save_banner.setVisible(False)
        self.save_banner.setStyleSheet(
            f"background: {theme.BG_ALT}; border: 1px solid {theme.DANGER}; border-radius: 6px;"
            f" color: {theme.DANGER}; padding: 8px 10px; font-size: 13px;"
        )
        root.addWidget(self.save_banner)
        # ================================================== 底部道具条
        strip_header = QHBoxLayout()
        strip_title = QToolButton()
        self._auto_strip = True
        self.strip_toggle = strip_title
        self.strip_toggle.clicked.connect(self._manual_strip)
        strip_title.setText("本视频卡片")
        strip_title.setCheckable(True)
        strip_title.setChecked(True)
        strip_title.setStyleSheet("font-size: 13px; font-weight: 600;")
        strip_header.addWidget(strip_title)
        self.strip_count = QLabel("0 条")
        self.strip_count.setObjectName("Hint")
        strip_header.addWidget(self.strip_count)
        strip_header.addWidget(self.chip_scroll, 1)
        strip_header.addWidget(self.segment_summary)
        strip_header.addWidget(self.preview_cut)
        self.play_clip_button = QPushButton("播放当前卡片短片")
        self.play_clip_button.setEnabled(False)
        strip_header.addWidget(self.play_clip_button)
        root.addLayout(strip_header)

        self.strip = QListWidget()
        self.strip.setViewMode(QListWidget.ViewMode.IconMode)
        self.strip.setFlow(QListWidget.Flow.LeftToRight)
        self.strip.setWrapping(False)
        self.strip.setResizeMode(QListWidget.ResizeMode.Adjust)
        self.strip.setMovement(QListWidget.Movement.Static)
        self.strip.setIconSize(QSize(84, 47))
        self.strip.setGridSize(QSize(190, 84))
        self.strip.setFixedHeight(94)
        self.strip.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.strip.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        root.addWidget(self.strip)
        strip_title.toggled.connect(self.strip.setVisible)
        strip_title.setToolTip("展开或收起本视频已制作的卡片")

    def _reflect_zoom(self, zoom: float) -> None:
        with QSignalBlocker(self.zoom_slider):
            self.zoom_slider.setValue(round(100 * math.log(zoom, 100)))

    def _manual_strip(self) -> None:
        self._auto_strip = False

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.zoom_slider.setVisible(self.width() >= 810)
        if self._auto_strip:
            self.strip_toggle.setChecked(self.window().height() >= 880)
            self.strip.setVisible(self.strip_toggle.isChecked() and bool(self.strip.count()))

    # ------------------------------------------------------------------ 助手
    def set_multimedia_hint(self) -> None:
        if not MULTIMEDIA_AVAILABLE:
            self.player.show_message(
                "缺少 QtMultimedia：当前只能逐帧查看。安装 PySide6-Addons 后可播放音视频。"
            )

    def set_strip(self, lineups: list[dict]) -> None:
        """lineups: [{id, name, range_text, thumb(QPixmap|None), status}]"""
        from PySide6.QtGui import QIcon

        self.strip.clear()
        for entry in lineups:
            item = QListWidgetItem(
                f"{entry['name']}\n{entry['range_text']} · {entry['status']}"
            )
            item.setData(Qt.ItemDataRole.UserRole, entry["id"])
            thumb = entry.get("thumb")
            if thumb is not None and not thumb.isNull():
                item.setIcon(QIcon(thumb))
            item.setToolTip(entry["name"])
            self.strip.addItem(item)
        self.strip_count.setText(f"{len(lineups)} 条")
        self.strip.setVisible(bool(lineups) and self.strip_toggle.isChecked())
