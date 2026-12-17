"""道具库页面（V1.3 重构）。

布局要点（对应 1.2.0 需求）：
* 顶部地图图标栏：点击即切图，不再有地图下拉框。
* 主体左右分栏：地图约 55%、道具约 45%，可拖动。
* 右侧只有一个区域：列表 ↔ 教学详情互相切换（返回按钮回到列表），没有底部固定详情条。
* 地图支持滚轮缩放、拖动平移、适合窗口、多楼层切换。
* 资源管理（导入底图 / 清除标记 / 点位词典）统一移到「设置 → 地图资源」。
"""

from __future__ import annotations

import json
from pathlib import Path

from PySide6.QtCore import QSize, Qt, Signal, QSignalBlocker, QUrl
from PySide6.QtGui import QDesktopServices, QIcon, QPixmap
from PySide6.QtWidgets import (
    QMenu,
    QToolButton,
    QAbstractItemView,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSplitter,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from ..context import AppContext
from ..domain.enums import GrenadeType, MediaRole, Side, VerificationStatus
from ..domain.errors import AppError
from ..domain.models import Lineup
from ..safety.url_validation import validate_url
from ..services.lineup_service import LineupService
from ..services.map_resource_service import MapResourceService
from ..services.map_service import MapService
from ..services.practice_service import PracticeService
from ..services.search_service import SearchFilters, SearchService
from . import theme
from .library_positions import LibraryPositions
from .dialogs import CoordinateDialog
from .widgets.common import Badge
from .widgets.teaching_detail import TeachingDetailWidget
from .widgets.frame_preview import FrameLoader
from .widgets.radar_view import RadarView
from .widgets.radar_marker import RadarLegend, marker_icon

from .widgets.position_cards import BatchPanel, PositionCards
from .widgets.card_covers import CardCovers
from .widgets.library_cards import CardList, LineupDelegate, MapIconButton, VIEW_CARD, VIEW_COMPACT
from .widgets.visuals import cover_image, icon


class LibraryPage(LibraryPositions, QWidget):
    data_changed = Signal()

    def __init__(self, ctx: AppContext, loader: FrameLoader, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self.loader = loader
        self.search = SearchService(ctx)
        self.maps_service = MapService(ctx)
        self.map_resources = MapResourceService(ctx)
        self.lineups = LineupService(ctx)
        self.practice = PracticeService(ctx)

        self._hits: list[str] = []
        self._current_id: str | None = None
        self._current_map_id: int | None = None
        self._area_filter: int | None = None
        self._query_mode = "start"
        self._point_keys: set[tuple] = set()
        self._overview_marks: list[dict] = []
        self._detail_marks: list[dict] = []
        self._peers: dict[str, list[Lineup]] = {}
        self._manual_marks: dict[tuple, dict] = {}
        self._annotate_mode = False
        self._annotate_role = "start"
        self._annotate_marks: dict[str, tuple[float, float]] = {}
        self._annotate_lineup: str | None = None
        self._map_buttons: dict[int, MapIconButton] = {}
        self._icon_cache: dict[int, QPixmap] = {}
        self._view_mode = self.map_resources.get_ui("library.view", VIEW_CARD)
        self._detail_visible = False
        self._changing_split = False
        self._world_cache: dict[tuple[int, str, str], tuple[float, float] | None] = {}

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 10, 14, 10)
        layout.setSpacing(8)

        self._batch_active = False
        self._follow_ids: list[str] = []
        self._related_role = "start"
        self._position_index = None
        self.toolbar = QWidget()
        bar = self._build_toolbar()
        bar.setContentsMargins(0, 0, 0, 0)
        self.toolbar.setLayout(bar)
        layout.addWidget(self.toolbar)
        self.detail_bar = QWidget()
        layout.addWidget(self.detail_bar)
        self.detail_bar.hide()
        self.batch = BatchPanel(ctx, loader)
        self.batch.cancel.clicked.connect(self._cancel_batch)
        self.batch.apply.clicked.connect(self._apply_batch)
        self.batch.mode.currentIndexChanged.connect(self._batch_mode_changed)
        self.strip_holder = self._build_map_strip()
        layout.addWidget(self.strip_holder)

        self.splitter = QSplitter(Qt.Orientation.Horizontal)
        self.splitter.setChildrenCollapsible(False)
        self.map_panel = self._build_map_panel()
        self.splitter.addWidget(self.map_panel)
        self.splitter.addWidget(self._build_list_panel())
        self.splitter.setStretchFactor(0, 55)
        self.splitter.setStretchFactor(1, 45)
        self.splitter.setSizes([720, 560])
        saved = self.map_resources.get_ui("library.split", "")
        if saved:
            try:
                sizes = [int(part) for part in saved.split(",")]
                if len(sizes) == 2 and all(s > 80 for s in sizes):
                    self.splitter.setSizes(sizes)
            except ValueError:
                pass
        self.splitter.splitterMoved.connect(self._remember_split)
        self.splitter.setHandleWidth(16)
        self.splitter.setStyleSheet("QSplitter::handle{background: transparent;}")
        layout.addWidget(self.splitter, 1)

        self._populate_map_strip()
        self._restore_map()
        if self.map_resources.get_ui("library.layout", "map") == "cards":
            self.cards_mode.setChecked(True)

    # ================================================================ 构建
    def _build_map_strip(self) -> QWidget:
        holder = QWidget()
        row = QHBoxLayout(holder)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(0)
        self.map_strip = QScrollArea()
        self.map_strip.setWidgetResizable(True)
        self.map_strip.setFrameShape(QFrame.Shape.NoFrame)
        self.map_strip.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.map_strip.setFixedHeight(96)
        self.map_strip.setStyleSheet("QScrollBar:horizontal {height:5px;}")
        inner = QWidget()
        self.icon_layout = QHBoxLayout(inner)
        self.icon_layout.setContentsMargins(2, 2, 2, 2)
        self.icon_layout.setSpacing(8)
        self.icon_layout.addStretch(1)
        self.map_strip.setWidget(inner)
        row.addWidget(self.map_strip, 1)
        self.map_button_group = QButtonGroup(self)
        self.map_button_group.setExclusive(True)
        return holder

    def _build_toolbar(self) -> QHBoxLayout:
        bar = QHBoxLayout()
        bar.setSpacing(8)
        title = QLabel("道具库")
        title.setObjectName("PageTitle")
        bar.addWidget(title)
        bar.addSpacing(18)
        self.search_edit = QLineEdit()
        self.search_edit.addAction(icon("search", theme.TEXT_DIM), QLineEdit.ActionPosition.LeadingPosition)
        from PySide6.QtGui import QShortcut
        shortcut = QShortcut("Ctrl+F", self)
        shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        shortcut.activated.connect(self.search_edit.setFocus)
        self.search_edit.setPlaceholderText("搜索地图、点位或标签     Ctrl+F")
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.setMinimumHeight(34)
        self.search_edit.setStyleSheet("font-size: 13px;")
        self.search_edit.textChanged.connect(self._on_query_changed)
        bar.addWidget(self.search_edit, 1)

        self.side_combo = QComboBox()
        self.side_combo.addItem("双方", None)
        self.side_combo.addItem("匪", Side.T.value)
        self.side_combo.addItem("警", Side.CT.value)
        self.type_combo = QComboBox()
        self.type_combo.addItem("全部道具", None)
        for grenade in GrenadeType:
            self.type_combo.addItem(grenade.label, grenade.value)
        self.fav_check = QCheckBox("收藏")
        # 低频筛选收进「高级筛选」弹层（v1.4.4：顶部只保留高频项）
        self.verified_check = QCheckBox("仅已验证")
        self.group_check = QCheckBox("按落点分组")
        self.unassigned_check = QCheckBox("仅待分配位置")
        self.missing_clip_check = QCheckBox("仅缺少教学短片")
        advanced_panel = QWidget()
        advanced_layout = QVBoxLayout(advanced_panel)
        advanced_layout.setContentsMargins(10, 8, 10, 8)
        advanced_layout.setSpacing(6)
        for widget in (
            self.verified_check,
            self.group_check,
            self.unassigned_check,
            self.missing_clip_check,
        ):
            widget.toggled.connect(self.refresh)
            advanced_layout.addWidget(widget)
        advanced_panel.setMinimumWidth(190)
        self.advanced_button = QToolButton()
        self.advanced_button.setText("高级筛选")
        self.advanced_button.setMinimumHeight(32)
        self.advanced_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        advanced_menu = QMenu(self.advanced_button)
        from PySide6.QtWidgets import QWidgetAction

        action = QWidgetAction(advanced_menu)
        action.setDefaultWidget(advanced_panel)
        advanced_menu.addAction(action)
        self.advanced_button.setMenu(advanced_menu)

        self.filters = QHBoxLayout()
        self.filters.setSpacing(8)
        for widget in (self.type_combo, self.side_combo):
            widget.setMinimumHeight(32)
            widget.currentIndexChanged.connect(self.refresh)
            self.filters.addWidget(widget)
        self.fav_check.toggled.connect(self.refresh)
        self.filters.addStretch()
        self.filters.addWidget(self.fav_check)
        self.filters.addWidget(self.advanced_button)
        self.layout_group = QButtonGroup(self)
        self.map_mode, self.cards_mode = QPushButton("地图"), QPushButton("卡片")
        for button, key in ((self.map_mode, "map"), (self.cards_mode, "grid")):
            button.setCheckable(True)
            button.setIcon(icon(key))
            self.layout_group.addButton(button)
            bar.addWidget(button)
        self.map_mode.setChecked(True)
        self.cards_mode.toggled.connect(self._layout_changed)

        self.result_label = QLabel("")
        self.result_label.setObjectName("Hint")
        self.result_label.hide()

        self.add_button = QToolButton()
        self.add_button.setObjectName("Primary")
        self.add_button.setText("＋ 新增")
        self.add_button.setMinimumHeight(32)
        self.add_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        add_menu = QMenu(self.add_button)
        add_menu.addAction("新建图文道具…", self._add_image_only_lineup)
        add_menu.addAction("导入视频（打开工作台）", self._open_workbench_import)
        self.add_button.setMenu(add_menu)
        self.pack_button = QPushButton("道具包")
        self.pack_button.setIcon(icon("folder"))
        self.pack_button.setToolTip("管理、导入和分享个人道具包")
        bar.addWidget(self.pack_button)
        bar.addWidget(self.add_button)

        self.view_toggle = QToolButton()
        self.view_toggle.setText("紧凑列表" if self._view_mode == VIEW_CARD else "卡片视图")
        self.view_toggle.setToolTip("切换卡片 / 紧凑列表视图")
        self.view_toggle.setMinimumHeight(32)
        self.view_toggle.clicked.connect(self._toggle_view)


        self.clear_button = QPushButton("重置筛选")
        self.clear_button.setObjectName("Ghost")
        self.clear_button.setMinimumHeight(32)
        self.clear_button.setToolTip("只在有生效筛选时显示")
        self.clear_button.clicked.connect(self._clear_filters)
        self.clear_button.setVisible(False)
        bar.addWidget(self.clear_button)
        return bar

    def _build_map_panel(self) -> QWidget:
        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 0, 6, 0)
        layout.setSpacing(6)

        header = QHBoxLayout()
        header.setSpacing(6)
        self.map_title = QLabel("地图")
        self.map_title.setStyleSheet("font-size: 20px; font-weight: 700;")
        header.addWidget(self.map_title)
        self.map_state = QLabel("")
        self.map_state.setObjectName("Faint")
        self.map_state.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        header.addWidget(self.map_state, 1)

        self.floor_bar = QWidget()
        self.floor_layout = QHBoxLayout(self.floor_bar)
        self.floor_layout.setContentsMargins(0, 0, 0, 0)
        self.floor_layout.setSpacing(4)
        self.floor_group = QButtonGroup(self)
        self.floor_group.setExclusive(True)

        self.mode_start_button = QToolButton()
        self.mode_target_button = QToolButton()
        for button, mode, text in ((self.mode_start_button, "start", "按起点"),
                                   (self.mode_target_button, "target", "按落点")):
            button.setText(text)
            button.setCheckable(True)
            button.setMinimumSize(64, 32)
            button.setStyleSheet("QToolButton:checked {background:#135894;border:1px solid #47afff;}")
            button.setChecked(mode == self._query_mode)
            button.setToolTip("仅显示" + text[1:])
            button.clicked.connect(lambda checked=False, role=mode: self._set_query_mode(role))
            header.addWidget(button)
        self.query_clear_button = QToolButton()
        self.query_clear_button.clicked.connect(self._clear_map_query)
        self.query_clear_button.hide()
        self.link_button = QToolButton()
        self.link_button.setText("关联卡片")
        self.link_button.setIcon(icon("link"))
        self.link_button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.link_button.clicked.connect(self._link_cards)
        self.link_button.hide()
        self.annotate_button = QToolButton()
        self.annotate_button.setIcon(icon("edit"))
        self.annotate_button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.annotate_button.setText("分配位置")
        self.annotate_button.setCheckable(True)
        self.annotate_button.setToolTip("给当前道具分配投掷起点/落点")
        self.annotate_button.toggled.connect(self._toggle_annotate)
        header.addWidget(self.annotate_button)

        self.assign = QPushButton("分配位置")
        self.assign.setObjectName("Primary")
        self.assign.setIcon(icon("edit"))
        self.assign.clicked.connect(lambda: self._assign_position() if self.radar.has_map() else self._open_map_settings())
        self.assign.hide()
        header.addWidget(self.assign)
        header.addWidget(self.batch.mode)
        self.batch.mode.hide()
        layout.addLayout(header)
        self.radar = RadarView()
        # 将缩放工具作为画布的同级控件，避免平移或缩放时跟随 viewport 滚动。
        self.zoom_tools = QWidget()
        zoom = QVBoxLayout(self.zoom_tools)
        zoom.setContentsMargins(0, 0, 9, 8)
        zoom.setSpacing(5)
        for text, callback, tip in (
            ("", self._fit_map, "适合窗口"),
            ("＋", self.radar.zoom_in, "放大"),
            ("－", self.radar.zoom_out, "缩小"),
        ):
            button = QToolButton()
            if text:
                button.setText(text)
            else:
                button.setIcon(icon("expand"))
            button.setToolTip(tip)
            button.setAccessibleName(tip)
            button.setFixedSize(34, 34)
            button.setStyleSheet("QToolButton {background:#111923; font-size:17px; padding:0;} QToolButton:hover {background:#25374b;}")
            button.clicked.connect(callback)
            zoom.addWidget(button, alignment=Qt.AlignmentFlag.AlignRight)
        self.radar.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.radar.area_clicked.connect(self._on_area_clicked)
        self.radar.cleared.connect(self._clear_map_query)
        self.radar.point_selected.connect(self._select_point)
        self.radar.lineup_clicked.connect(self._on_marker_clicked)
        self.radar.zoom_changed.connect(self._on_zoom_changed)
        self.radar.map_clicked.connect(self._on_map_clicked)
        self.radar.point_marked.connect(self._on_map_clicked)
        self.radar.marker_dragged.connect(self._on_marker_dragged)
        annotate_bar = QHBoxLayout()
        annotate_bar.setSpacing(6)
        self.annotate_hint = QLabel("点击设置，拖动微调")
        self.annotate_hint.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.annotate_hint.setObjectName("Hint")
        annotate_bar.addWidget(self.annotate_hint)
        annotate_bar.setContentsMargins(0, 0, 0, 0)
        annotate_bar.setStretch(0, 1)
        self.annotate_role_start = QToolButton()
        self.annotate_role_start.setText("起点")
        self.annotate_role_start.setCheckable(True)
        self.annotate_role_start.setChecked(True)
        self.annotate_role_start.clicked.connect(lambda: self._set_annotate_role("start"))
        annotate_bar.addWidget(self.annotate_role_start)
        self.annotate_role_target = QToolButton()
        self.annotate_role_target.setText("落点")
        self.annotate_role_target.setCheckable(True)
        self.annotate_role_target.clicked.connect(lambda: self._set_annotate_role("target"))
        annotate_bar.addWidget(self.annotate_role_target)
        self.annotate_save = QPushButton("保存位置")
        self.annotate_save.setObjectName("Primary")
        self.annotate_save.clicked.connect(self._save_annotate)
        annotate_bar.addWidget(self.annotate_save)
        self.annotate_cancel = QPushButton("取消")
        self.annotate_cancel.clicked.connect(self._cancel_annotate)
        annotate_bar.addWidget(self.annotate_cancel)
        self.annotate_bar_widget = QWidget()
        self.annotate_bar_widget.setLayout(annotate_bar)
        self.annotate_bar_widget.setVisible(False)
        for widget in (
            self.annotate_hint,
            self.annotate_role_start,
            self.annotate_role_target,
            self.annotate_save,
            self.annotate_cancel,
        ):
            widget.setVisible(False)
        layout.addWidget(self.annotate_bar_widget)
        canvas = QGridLayout()
        canvas.setContentsMargins(0, 0, 0, 0)
        canvas.addWidget(self.radar, 0, 0)
        canvas.addWidget(self.zoom_tools, 0, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignBottom)
        layout.addLayout(canvas, 1)

        footer = QHBoxLayout()
        footer.setSpacing(8)
        self.legend = RadarLegend()
        footer.addWidget(self.legend)
        footer.addWidget(self.floor_bar)
        footer.addStretch(1)
        self.zoom_label = QLabel("")
        self.zoom_label.setObjectName("Faint")
        footer.addWidget(self.zoom_label)
        manage = QPushButton("管理地图资源")
        manage.setObjectName("Ghost")
        manage.clicked.connect(self._open_map_settings)
        self.manage_map = manage
        footer.addWidget(manage)
        layout.addLayout(footer)
        self.route_box = QWidget()
        route = QHBoxLayout(self.route_box)
        route.setContentsMargins(0, 0, 0, 0)
        self.route_buttons = {}
        for role, label, color in (("start", "起点", "#46acff"), ("target", "落点", "#ffbb43")):
            if role == "target":
                route.addWidget(QLabel("→"))
            button = QPushButton(label)
            button.setIcon(QIcon(marker_icon(role)))
            button.setStyleSheet(
                "QPushButton{background:#131e2b;border:1px solid #26384b;padding:11px 4px;"
                f"color:{color};font-weight:600;border-radius:7px}}"
                "QPushButton:hover{background:#203449;}")
            button.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
            button.clicked.connect(lambda _=False, r=role: self._edit_point(r))
            route.addWidget(button, 1)
            self.route_buttons[role] = button
        layout.addWidget(self.route_box)
        self.route_box.hide()
        self.batch_button = QPushButton("批量分配位置")
        self.batch_button.setObjectName("Ghost")
        self.batch_button.setIcon(icon("link", "#51adff"))
        self.batch_button.setStyleSheet("color:#58b5ff; text-align:left; padding:6px;")
        self.batch_button.clicked.connect(self._start_batch)
        self.batch_button.hide()
        layout.addWidget(self.batch_button)
        self.pin_hint = QLabel()
        self.pin_hint.setObjectName("Hint")
        self.pin_hint.setWordWrap(True)
        self.pin_hint.hide()
        layout.addWidget(self.pin_hint)
        return panel

    def _build_list_panel(self) -> QWidget:
        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self.result_stack = QStackedWidget()

        # ---- 列表页
        list_page = QWidget()
        list_layout = QVBoxLayout(list_page)
        list_layout.setContentsMargins(10, 0, 0, 0)
        list_layout.setSpacing(6)

        list_header = QHBoxLayout()
        self.list_title = QLabel("道具")
        self.list_title.setStyleSheet("font-size: 19px; font-weight: 700;")
        list_header.addWidget(self.list_title)
        self.result_label.setStyleSheet("background:#242e3a; font-size:13px; font-weight:600; padding:3px 10px; border-radius:10px;")
        self.result_label.show()
        list_header.addWidget(self.result_label)
        self.list_hint = QLabel("")
        self.list_hint.setObjectName("Faint")
        self.list_hint.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        list_header.addWidget(self.list_hint, 1)
        self.query_clear_button.setText("返回全部")
        self.query_clear_button.setToolTip("点击地图空白处也可返回全部")
        list_header.addWidget(self.link_button)
        list_header.addWidget(self.query_clear_button)
        self.sort_order = QComboBox()
        self.sort_order.addItems(["默认排序", "最近更新", "按名称"])
        self.sort_order.currentIndexChanged.connect(self.refresh)
        list_header.addWidget(self.sort_order)
        list_header.addWidget(self.view_toggle)
        list_layout.addLayout(list_header)
        list_layout.addLayout(self.filters)

        self.cards = CardList()
        self.covers = CardCovers(self.ctx, self.cards, self.loader)
        self.cards.favorite_clicked.connect(self._favorite_from_list)
        self.cards.setUniformItemSizes(False)
        self.cards.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.cards.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.cards.setMouseTracking(True)
        self.cards.setSpacing(0)
        self.cards.setStyleSheet("QListWidget { background: transparent; border: none; }")
        self.delegate = LineupDelegate(self.cards)
        self.delegate.set_mode(self._view_mode)
        self.cards.setItemDelegate(self.delegate)
        self.cards.currentRowChanged.connect(self._on_selection)
        # 同一行再次单击也必须能打开详情（currentRowChanged 不会重复触发）
        self.cards.itemClicked.connect(self._on_card_clicked)
        list_layout.addWidget(self.cards, 1)

        self.empty_hint = QLabel(
            "这张地图还没有道具。\n切到「素材工作台」导入视频并保存第一张卡片，或清除筛选条件。"
        )
        self.empty_hint.setObjectName("Hint")
        self.empty_hint.setWordWrap(True)
        self.empty_hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_hint.setVisible(False)
        list_layout.addWidget(self.empty_hint, 1)
        self.result_stack.addWidget(list_page)

        # ---- 详情页
        self.result_stack.addWidget(self._build_detail())
        self.result_stack.addWidget(self.batch)
        layout.addWidget(self.result_stack, 1)
        return panel

    def _build_detail(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)

        head = QHBoxLayout(self.detail_bar)
        head.setContentsMargins(0, 0, 0, 6)
        self.back = QPushButton("‹  返回列表")
        self.back.setObjectName("Ghost")
        self.back.clicked.connect(self._detail_back)
        head.addWidget(self.back)
        self.crumb = QLabel()
        self.crumb.setObjectName("Hint")
        head.addWidget(self.crumb, 1)
        self.detail_actions = QWidget()
        actions = QHBoxLayout(self.detail_actions)
        actions.setContentsMargins(0, 0, 0, 0)
        head.addWidget(self.detail_actions)
        self.previous_button = QToolButton()
        self.next_button = QToolButton()
        self.detail_position = QLabel()
        for btn, label, step in ((self.previous_button, "‹", -1), (self.next_button, "›", 1)):
            btn.setText(label)
            btn.setStyleSheet("font-size:20px; border:none; padding:2px 9px;")
            btn.setToolTip("上一条" if step < 0 else "下一条")
            btn.clicked.connect(lambda _, offset=step: self._step_detail(offset))
        actions.addWidget(self.previous_button)
        actions.addWidget(self.detail_position)
        actions.addWidget(self.next_button)
        self.detail_title = QLabel()
        self.detail_title.setTextFormat(Qt.TextFormat.PlainText)
        self.detail_title.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Preferred)
        self.detail_title.setWordWrap(True)
        self.detail_title.setStyleSheet("font-size:21px; font-weight:700;")
        self.badge_verification = Badge("未验证", "unverified")
        title_row = QHBoxLayout()
        title_row.addWidget(self.detail_title)
        title_row.addWidget(self.badge_verification)
        title_row.addStretch()
        layout.addLayout(title_row)

        self.detail_meta = QLabel("")
        self.detail_meta.setWordWrap(True)
        self.detail_meta.setStyleSheet(f"font-size: 12px; color: {theme.TEXT_DIM};")
        layout.addWidget(self.detail_meta)

        # 统一教学详情组件：快速教学 / 视频教学 / 地图教学（缺素材自动隐藏选项卡）
        self.teaching = TeachingDetailWidget(self.ctx, compact=True)
        self.teaching.open_map_requested.connect(self._focus_on_map)
        layout.addWidget(self.teaching, 1)
        self.related_box = QWidget()
        related = QVBoxLayout(self.related_box)
        related.setContentsMargins(0, 4, 0, 0)
        related.setSpacing(4)
        row = QHBoxLayout()
        self.related_title = QLabel()
        self.related_title.setStyleSheet("font-size:16px; font-weight:600;")
        row.addWidget(self.related_title, 1)
        self.related_switch = QPushButton()
        self.related_switch.setObjectName("Ghost")
        self.related_switch.clicked.connect(self._switch_related)
        row.addWidget(self.related_switch)
        related.addLayout(row)
        self.related = PositionCards(self.ctx, self.loader)
        self.related.chosen.connect(self.open_lineup_detail)
        related.addWidget(self.related)
        content = self.teaching.scroll.widget().layout()
        # 图片和同点位卡片共用一行，避免在短屏幕上把关联道具挤到第二屏。
        self.media_tabs = QWidget()
        tabs = QHBoxLayout(self.media_tabs)
        tabs.setContentsMargins(0, 0, 0, 0)
        self.photo_tab = QPushButton("教学图片")
        self.peers_tab = QPushButton("同点位道具")
        self.tab_group = QButtonGroup(self)
        for button in (self.photo_tab, self.peers_tab):
            button.setCheckable(True)
            button.setStyleSheet("QPushButton{border:0;background:transparent;color:#9cb1c6;"
                                 "border-radius:0;padding:5px 6px;font-weight:600;}"
                                 "QPushButton:checked{border-bottom:2px solid #38a5ff;color:#67bdff;}"
                                 "QPushButton:hover{color:white;}")
            self.tab_group.addButton(button)
            tabs.addWidget(button)
        tabs.addStretch()
        self.photo_tab.setChecked(True)
        self.tab_group.buttonClicked.connect(self._sync_media)
        pos = content.indexOf(self.teaching.instructions)
        content.insertWidget(pos, self.media_tabs)
        content.insertWidget(pos+1, self.teaching.quick_page.row)
        content.insertWidget(pos+2, self.related_box)
        self.teaching.clip_regenerated.connect(self._sync_media)

        self.btn_edit = QToolButton()
        self.btn_edit.setIcon(icon("edit", theme.TEXT_DIM, 17))
        self.btn_edit.setToolTip("编辑 · 双击标题可直接改名")
        self.btn_edit.setAccessibleName("编辑")
        self.btn_edit.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        edit_menu = QMenu(self.btn_edit)
        edit_menu.addAction("修改名称…", self._rename_current)
        edit_menu.addAction("编辑投掷说明…", self._edit_instructions)
        edit_menu.addAction("编辑教学图片…", self._replace_image)
        edit_menu.addAction("重新剪辑视频", self._edit_video)
        edit_menu.addAction("录入精确坐标…", self._edit_coordinates)
        self.btn_edit.setMenu(edit_menu)
        title_row.insertWidget(2, self.btn_edit)
        self.detail_title.setToolTip("双击修改名称 · 右键查看道具包和素材操作")
        # 保留分享和素材维护的入口，不占用播放区和顶部工具栏。
        self.detail_title.setContextMenuPolicy(Qt.ContextMenuPolicy.ActionsContextMenu)
        self.detail_title.addAction("加入个人道具包…", self._add_to_pack)
        self.detail_title.addAction("复制道具", self._duplicate_current)
        self.detail_title.addAction("打开来源链接", self._open_source)
        self.detail_title.addAction("标注教学图片…", lambda: self._annotate_image(self._current_id or ""))
        self.detail_title.addAction("重新关联原素材…", self._relink_source)
        self.detail_title.addAction("重新生成教学短片", self._regen_clip)
        self.detail_title.mouseDoubleClickEvent = lambda event: self._rename_current()
        self.btn_verify = QToolButton()
        self.btn_verify.setText("验证")
        self.btn_verify.setIcon(icon("verified"))
        self.btn_verify.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.btn_verify.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        verify = QMenu(self.btn_verify)
        verify.addAction("标记已验证", self._mark_verified)
        verify.addAction("标记存疑", self._mark_doubt)
        self.btn_verify.setMenu(verify)
        self.btn_delete = QPushButton("删除")
        self.btn_delete.setIcon(icon("trash", "#ed9292", 17))
        self.btn_delete.clicked.connect(self._delete_current)
        actions.addSpacing(12)
        actions.addWidget(self.btn_verify)
        actions.addWidget(self.btn_delete)
        for button in (self.btn_edit, self.btn_verify, self.btn_delete):
            button.setMinimumHeight(32)
            button.setStyleSheet("QPushButton,QToolButton{border:none;background:transparent;padding:5px 9px}"
                                 "QToolButton:hover,QPushButton:hover{background:#25354a;}"
                                 "QToolButton::menu-indicator{image:none;}")
        return page

    # ================================================================ 地图栏
    def _populate_map_strip(self) -> None:
        for button in self._map_buttons.values():
            self.map_button_group.removeButton(button)
            self.icon_layout.removeWidget(button)
            button.deleteLater()
        self._map_buttons.clear()
        statuses = {s.map_id: s for s in self.map_resources.statuses()}
        for map_info in self.map_resources.ordered_maps():
            status = statuses.get(map_info.id)
            icon = self._load_icon(map_info.id)
            cover = cover_image(self.map_resources.manager.thumb_path(map_info.id))
            button = MapIconButton(map_info.id, map_info.display_name, icon, self, cover)
            tip = f"{map_info.display_name}（{map_info.game_name}）"
            if status and not status.complete:
                tip += " · 资源未就绪"
            if status and status.stale_marks:
                tip += f" · {status.stale_marks} 个标记待复核"
            button.setToolTip(tip)
            button.clicked.connect(lambda _checked=False, mid=map_info.id: self.select_map(mid))
            self.map_button_group.addButton(button)
            self.icon_layout.insertWidget(self.icon_layout.count() - 1, button)
            self._map_buttons[map_info.id] = button

    def _load_icon(self, map_id: int) -> QPixmap | None:
        if map_id in self._icon_cache:
            return self._icon_cache[map_id]
        path = self.map_resources.manager.icon_path(map_id)
        if path is None:
            return None
        pixmap = QPixmap(str(path))
        if pixmap.isNull():
            return None
        self._icon_cache[map_id] = pixmap
        return pixmap

    def select_map(self, map_id: int, *, remember: bool = True) -> None:
        if map_id == self._current_map_id:
            # 重复点击同一张地图图标 = 刷新（新卡片、新标记要能立刻看到）
            self.refresh()
            return
        if self._detail_visible:
            self.show_list()
        if self._annotate_mode:
            self._end_annotate()
        self._point_keys.clear()
        self._prefer_role("start")
        self._current_map_id = map_id
        self._area_filter = None
        self.radar.set_selected(None)
        button = self._map_buttons.get(map_id)
        if button is not None and not button.isChecked():
            button.setChecked(True)
        if button:
            self.map_strip.ensureWidgetVisible(button, 8, 0)
        if remember:
            self.map_resources.remember_map(map_id)
        self._load_map_assets()
        self.refresh()

    def _restore_map(self) -> None:
        map_id = self.map_resources.last_map_id()
        if map_id is None:
            maps = self.map_resources.ordered_maps()
            map_id = maps[0].id if maps else None
        if map_id is None:
            return
        self._current_map_id = None
        self.select_map(map_id, remember=False)

    def _load_map_assets(self) -> None:
        if not self._current_map_id:
            return
        map_info = self.ctx.maps.get(self._current_map_id)
        if map_info is None:
            return
        manager = self.map_resources.manager
        sections = manager.radar_sections(map_info.game_name)
        pixmaps: dict[str, QPixmap] = {}
        for section in sections:
            path = manager.radar_path(self._current_map_id, section)
            if path is not None:
                pixmap = QPixmap(str(path))
                if not pixmap.isNull():
                    pixmaps[section] = pixmap
        # 兼容 1.1 的「导入合法底图」：托管资源缺失时回退到用户导入的单张底图
        if not pixmaps:
            legacy = self.maps_service.radar_path(self._current_map_id)
            if legacy is not None:
                pixmap = QPixmap(str(legacy))
                if not pixmap.isNull():
                    pixmaps = {"default": pixmap}
                    sections = ["default"]
        info = manager.radar_info(map_info.game_name)
        self.radar.set_map(map_info.game_name, map_info.display_name)
        floor = self.radar.current_section()
        self.radar.set_sections(pixmaps, floor if floor in pixmaps else (sections[0] if sections else "default"))
        self.map_title.setText(map_info.display_name)
        status = manager.status(self._current_map_id)
        if pixmaps:
            version = (status.version or "")[:8] or "—"
            extra = f" · {status.stale_marks} 个标记待复核" if status.stale_marks else ""
            floors = "" if len(sections) <= 1 else f" · {len(sections)} 层"
            self.map_state.setToolTip(f"{map_info.game_name} · 资源 v{version}")
            english = map_info.game_name.removeprefix("de_").replace("_", " ").title()
            self.map_state.setText((floors + extra).strip(" ·") or english)
            self.map_state.setStyleSheet(f"color: {theme.WARN if extra else theme.TEXT_FAINT}; font-size: 14px;")
        else:
            self.map_state.setToolTip(map_info.game_name)
            self.map_state.setText("尚无底图 · 请导入合法资源")
            self.map_state.setStyleSheet(f"color: {theme.WARN}; font-size: 11px;")
        self._normal_map_state = (self.map_state.text(), self.map_state.styleSheet())
        self.manage_map.setVisible(not pixmaps and not self._detail_visible)
        self._rebuild_floor_bar(sections, info)
        self._populate_area_filters(map_info.id)
        self.zoom_label.setText("")

    def _populate_area_filters(self, map_id: int) -> None:
        """v1.4.4：起点/落点下拉已移除，改由地图点击查询；这里保留空实现以兼容调用。"""
        return

    def _rebuild_floor_bar(self, sections: list[str], info) -> None:
        for button in self.floor_group.buttons():
            self.floor_group.removeButton(button)
            self.floor_layout.removeWidget(button)
            button.deleteLater()
        if len(sections) <= 1:
            self.floor_bar.setVisible(False)
            return
        self.floor_bar.setVisible(True)
        labels = {}
        for section in sorted(sections):
            label = info.section_label(section) if info is not None else section
            labels[section] = label
            button = QToolButton()
            button.setText(label)
            button.setCheckable(True)
            button.setMinimumHeight(28)
            button.setChecked(section == self.radar.current_section())
            button.clicked.connect(lambda _c=False, key=section: self._switch_floor(key))
            self.floor_group.addButton(button)
            self.floor_layout.addWidget(button)

    def _switch_floor(self, section: str) -> None:
        self.radar.set_section(section)
        self._point_keys.clear()
        if self._batch_active:
            self._render_batch()
        elif self._annotate_mode:
            self._render_annotate()
        else:
            self.refresh()

    def _fit_map(self) -> None:
        self.radar.reset_view()

    def _on_zoom_changed(self, ratio: float) -> None:
        if self.radar.has_map():
            self.zoom_label.setText(f"缩放 {int(ratio * 100)}%")

    def _open_map_settings(self) -> None:
        window = self.window()
        settings_page = getattr(window, "settings_page", None)
        if settings_page is None:
            return
        if hasattr(settings_page, "open_map_resources"):
            settings_page.open_map_resources()
        self._load_map_assets()
        self.refresh()

    # ================================================================ 数据
    def on_shown(self) -> None:
        self._icon_cache.clear()
        self._populate_map_strip()
        if self._current_map_id is None:
            self._restore_map()
        else:
            if button := self._map_buttons.get(self._current_map_id):
                button.setChecked(True)
                self.map_strip.ensureWidgetVisible(button, 8, 0)
            if not self._batch_active and not self._annotate_mode:
                self._load_map_assets()
        self.refresh()

    def refresh(self) -> None:
        if self._batch_active or self._annotate_mode:
            return
        if self._current_map_id is None:
            self._restore_map()
            return
        filters = SearchFilters(
            map_id=self._current_map_id,
            side=Side.parse(self.side_combo.currentData(), None),
            grenade_type=GrenadeType.parse(self.type_combo.currentData(), None),
            favorite_only=self.fav_check.isChecked(),
            verified_only=self.verified_check.isChecked() if hasattr(self, "verified_check") else False,
        )
        hits = self.search.search(self.search_edit.text(), filters, limit=None)
        self._manual_marks = {(m["lineup_id"], m["role"]): m
                              for m in self.maps_service.marks(self._current_map_id)}
        self._world_cache.clear()
        self._position_index = None
        if self._area_filter:
            hits = [
                h for h in hits
                if self._area_filter in (h.lineup.start_area_id, h.lineup.target_area_id)
            ]
        if getattr(self, "unassigned_check", None) is not None and self.unassigned_check.isChecked():
            hits = [h for h in hits if not self._has_position(h.lineup.id)]
        if getattr(self, "missing_clip_check", None) is not None and self.missing_clip_check.isChecked():
            hits = [h for h in hits if h.lineup.review_status.value == "published" and not self._has_clip(h.lineup.id)]
        # 地图使用点选前的候选集，右侧只列出命中该点的卡片。
        self._overview_marks = self._build_marks([hit.lineup for hit in hits])
        if self._point_keys:
            ids = {mark["lineup_id"] for mark in self._overview_marks if self._point_key(mark) in self._point_keys}
            if ids:
                hits = [hit for hit in hits if hit.lineup.id in ids]
            else:
                self._point_keys.clear()
        self._sync_point_controls()

        if self.sort_order.currentIndex() == 1:
            hits.sort(key=lambda h: h.lineup.updated_at, reverse=True)
        elif self.sort_order.currentIndex() == 2:
            hits.sort(key=lambda h: h.lineup.name.casefold())
        if self.group_check.isChecked():
            hits.sort(key=lambda h: h.lineup.target_area or "")
        self._due_ids = {entry.lineup_id for entry in self.ctx.review.due(limit=-1)}
        self.cards.blockSignals(True)
        self.cards.clear()
        self._hits = [hit.lineup.id for hit in hits]
        self._row_ids: list[str | None] = []
        grouping = self.group_check.isChecked() if hasattr(self, "group_check") else False
        self.cards.set_grid(self.cards_mode.isChecked() and self._view_mode == VIEW_CARD and not grouping)
        last_group = None
        for hit in hits:
            if grouping:
                key = hit.lineup.target_area or "（未指定落点）"
                if key != last_group:
                    self._add_group_header(key)
                    last_group = key
            self._add_card_row(hit.lineup)
        self.cards.blockSignals(False)

        self.result_label.setText(str(len(hits)))
        self.list_title.setText("相关道具")
        has_filter = bool(
            self.search_edit.text().strip()
            or self.side_combo.currentData()
            or self.type_combo.currentData()
            or self.fav_check.isChecked()
            or self.verified_check.isChecked()
            or self.unassigned_check.isChecked()
            or self.missing_clip_check.isChecked()
            or self.group_check.isChecked()
            or self._point_keys
            or self._area_filter is not None
        )
        self.clear_button.setVisible(has_filter)
        point_label = ""
        if self._point_keys:
            role = next(iter(self._point_keys))[0]
            names = {getattr(hit.lineup, role + "_area") for hit in hits}
            name = next(iter(names)) if len(names) == 1 else ""
            point_label = ("起点" if role == "start" else "落点") + (f" · {name}" if name else "已选")
        self.list_hint.setText("区域筛选" if self._area_filter and not point_label else "")
        self.result_label.setToolTip(point_label)
        self._refresh_area_counts([hit.lineup for hit in hits])
        if self._detail_visible and self._current_id not in self._hits:
            self.show_list()
        self.cards.setVisible(bool(hits))
        self.empty_hint.setVisible(not hits)
        if not hits:
            if self.unassigned_check.isChecked():
                self.empty_hint.setText("没有待分配位置的道具。\n点任意卡片 →「分配位置」。")
            else:
                self.empty_hint.setText(
                    "这张地图还没有道具。\n"
                    "切到「素材工作台」导入视频并保存第一张卡片，或清除筛选条件。"
                )
        if hits:
            if self._current_id not in self._hits:
                self._current_id = self._hits[0]
            with QSignalBlocker(self.cards):
                self.cards.setCurrentRow(self._row_of(self._current_id))
            if self._detail_visible:
                self._show_detail(self._current_id)
            else:
                self._refresh_markers()
        else:
            self._current_id = None
            self._refresh_markers()

    def _add_card_row(self, lineup: Lineup) -> None:
        item = QListWidgetItem()
        item.setToolTip(f"{lineup.name}\n{lineup.side.label} · {lineup.grenade_type.label} · {lineup.throw_method.label}")
        item.setData(Qt.ItemDataRole.UserRole, lineup.id)
        item.setData(
            Qt.ItemDataRole.UserRole + 1,
            {
                "title": lineup.name,
                "duration": "",
                "cover_state": "new",
                "meta": lineup.grenade_type.label,
                "route": f"{lineup.start_area or '—'} → {lineup.target_area or '—'}",
                "status": "待复习" if lineup.id in self._due_ids else self._status_text(lineup),
                "due": lineup.id in self._due_ids,
                "favorite": lineup.favorite,
                "grenade": lineup.grenade_type.value,
                "verified": lineup.verification_status is VerificationStatus.VERIFIED,
                "thumb": None,
            },
        )
        height = (
            LineupDelegate.CARD_HEIGHT
            if self._view_mode == VIEW_CARD
            else LineupDelegate.COMPACT_HEIGHT
        )
        item.setSizeHint(QSize(240, height))
        self.cards.addItem(item)
        if hasattr(self, "_row_ids"):
            self._row_ids.append(lineup.id)

    def _add_group_header(self, title: str) -> None:
        item = QListWidgetItem()
        item.setFlags(Qt.ItemFlag.NoItemFlags)
        item.setData(Qt.ItemDataRole.UserRole, None)
        item.setData(Qt.ItemDataRole.UserRole + 1, {"group": True, "title": title})
        item.setSizeHint(QSize(240, 30))
        self.cards.addItem(item)
        self._row_ids.append(None)

    def _row_of(self, lineup_id: str) -> int:
        rows = getattr(self, "_row_ids", [])
        if lineup_id in rows:
            return rows.index(lineup_id)
        return self._hits.index(lineup_id) if lineup_id in self._hits else -1

    def _status_text(self, lineup: Lineup) -> str:
        return lineup.verification_label

    # ================================================================ 标记
    @staticmethod
    def _point_key(mark: dict) -> tuple:
        return mark["role"], mark["section"], mark["x"], mark["y"]

    def _build_marks(self, lineups: list[Lineup]) -> list[dict]:
        marks = []
        for card in lineups:
            for role in ("start", "target"):
                raw = card.xyz_json if role == "start" else card.landing_json
                if not raw:
                    self._world_cache[(self._current_map_id, card.id, role)] = None
                pos = self._marker_position(card.id, role)
                if not pos:
                    continue
                x, y, source = pos
                if source == "manual":
                    floor = self._manual_marks[(card.id, role)].get("section")
                else:
                    floor = self._mark_section(card.id, role)
                marks.append(dict(lineup_id=card.id, role=role, section=floor or "default",
                                  x=x, y=y, source=source, label=card.name,
                                  area=card.start_area if role == "start" else card.target_area))
        return marks

    def _refresh_markers(self) -> None:
        if self._annotate_mode:
            self._render_annotate()
            return
        if self._batch_active:
            self._render_batch()
            return
        if self._detail_visible and self._current_id:
            own = [dict(m, peers=len(self._peers.get(m["role"], ())))
                   for m in self._detail_marks if m["lineup_id"] == self._current_id]
            self.radar.set_marks(own, self._current_id, routes={self._current_id})
            return
        # 聚合点只筛选右栏，避免列表首行或一次多选在地图上自动画出多条路线。
        visible = [m for m in self._overview_marks if m["role"] == self._query_mode]
        picked = {m["lineup_id"] for m in visible if self._point_key(m) in self._point_keys}
        self.radar.set_marks(visible, self._current_id, picked=picked)
        self.legend.set_role(self._query_mode)

    def _marker_position(self, lineup_id: str, role: str) -> tuple[float, float, str] | None:
        key = (self._current_map_id or 0, lineup_id, role)
        # 只缓存「真实坐标换算」的结果；没有真实坐标时每次都要回落到手工标记，
        # 否则缓存 Nil 会把手动标记一起吞掉。
        if key not in self._world_cache:
            self._world_cache[key] = self.map_resources.world_marker(
                self._current_map_id or 0, lineup_id, role
            )
        world = self._world_cache[key]
        if world is not None:
            return world[0], world[1], "world"
        mark = self._manual_marks.get((lineup_id, role))
        if mark:
            return float(mark["x"]), float(mark["y"]), "manual"
        return None

    def _refresh_area_counts(self, lineups: list[Lineup]) -> None:
        if self._current_map_id is None:
            return
        counts: dict[int, int] = {}
        for lineup in lineups:
            for area_id in (lineup.start_area_id, lineup.target_area_id):
                if area_id:
                    counts[area_id] = counts.get(area_id, 0) + 1
        self.radar.set_areas(self.ctx.maps.areas(self._current_map_id), counts)

    # ================================================================ 交互
    def _on_query_changed(self) -> None:
        self.refresh()

    def open_from_shortcut(self) -> None:
        # 尚未提交的位置分配留在原处，避免快捷键清掉用户正在编辑的点。
        if self._batch_active or self._annotate_mode:
            return
        if self._detail_visible:
            self.show_list()
        self.map_mode.setChecked(True)
        self._prefer_role("start")
        self._clear_filters()
        self.cards.scrollToTop()
        self.search_edit.setFocus()

    def _clear_filters(self) -> None:
        self.search_edit.clear()
        self.side_combo.setCurrentIndex(0)
        self.type_combo.setCurrentIndex(0)
        self.fav_check.setChecked(False)
        self.verified_check.setChecked(False)
        self.unassigned_check.setChecked(False)
        self.missing_clip_check.setChecked(False)
        self._area_filter = None
        self._point_keys.clear()
        self.radar.set_selected(None)
        self.refresh()

    def _on_area_clicked(self, area_id: int) -> None:
        self._area_filter = area_id
        self._point_keys.clear()
        self.radar.set_selected(area_id)
        self.refresh()

    def _on_marker_clicked(self, lineup_id: str) -> None:
        if self._annotate_mode:
            return
        # 兼容显式按卡片 ID 打开详情的外部调用。画布点选使用 _select_point。
        self.open_lineup_detail(lineup_id)

    def _on_selection(self, row: int) -> None:
        rows = getattr(self, "_row_ids", [])
        if 0 <= row < len(rows):
            lineup_id = rows[row]
            if lineup_id is None:
                return
        elif row < 0 or row >= len(self._hits):
            return
        else:
            lineup_id = self._hits[row]
        self._current_id = lineup_id
        self._refresh_markers()
        if self._detail_visible:
            self._show_detail(lineup_id)

    def focus_saved_lineup(self, lineup_id: str, map_id: int = 0) -> None:
        """工作台保存后调用：切到卡片所在地图、刷新并打开它的教学详情。"""
        if self._batch_active or self._annotate_mode:
            self.status_message("新卡片已保存，完成当前的位置分配后可在列表查看")
            return
        self._clear_filters()
        if map_id and map_id != self._current_map_id:
            self.select_map(map_id)
        else:
            self.refresh()
        self.open_lineup_detail(lineup_id)

    def select_lineup(self, lineup_id: str) -> None:
        self.open_lineup_detail(lineup_id)

    def show_list(self) -> None:
        if self._batch_active:
            self._close_batch()
        if self._annotate_mode:
            self._cancel_annotate()
        self.teaching.stop_playback()
        self._detail_visible = False
        self.result_stack.setCurrentIndex(0)
        self._sync_detail()
        self._apply_split("browse")
        self._refresh_markers()

    def _show_detail(self, lineup_id: str) -> None:
        lineup = self.ctx.lineups.get(lineup_id)
        if lineup is None:
            self.show_list()
            return
        entering = not self._detail_visible or self.result_stack.currentIndex() != 1
        self._detail_visible = True
        self.result_stack.setCurrentIndex(1)
        self._sync_detail()
        if entering:
            self._apply_split("detail")
        self._current_id = lineup_id
        index = self._hits.index(lineup_id) if lineup_id in self._hits else -1
        self.detail_position.setText(f"{index + 1} / {len(self._hits)}" if index >= 0 else "筛选外")
        self.previous_button.setEnabled(index > 0)
        self.next_button.setEnabled(0 <= index < len(self._hits) - 1)
        self.detail_title.setMinimumWidth(min(340, self.detail_title.fontMetrics().horizontalAdvance(lineup.name) + 6))
        self.detail_title.setText(lineup.name)
        self.badge_verification.set_state(
            lineup.verification_status.value, lineup.verification_label
        )
        self.crumb.setText(f"{lineup.map_display}   /   道具详情")
        self.detail_meta.setText("   ·   ".join((lineup.side.label, lineup.grenade_type.label, lineup.throw_method.label)))
        self.detail_meta.setToolTip(f"验证于 {lineup.verified_at[:10]}" if lineup.verified_at else "")
        if entering:
            self.photo_tab.setChecked(True)
        self.teaching.set_lineup(lineup)
        self.teaching.map_page.hide()
        self._update_related(lineup)
        self._sync_detail()
        self._refresh_markers()

    def _favorite_from_list(self, lid: str) -> None:
        lineup = self.ctx.lineups.get(lid)
        if lineup:
            self.lineups.set_favorite(lid, not lineup.favorite)
            self.refresh()
            self.data_changed.emit()

    def _layout_changed(self, cards: bool) -> None:
        if cards and self._annotate_mode:
            self.map_mode.setChecked(True)
            self.status_message("请先保存或取消地图标注")
            return
        self.map_resources.set_ui("library.layout", "cards" if cards else "map")
        self.map_panel.setVisible(not cards)
        self.cards.set_grid(cards and self._view_mode == VIEW_CARD and not self.group_check.isChecked())
        self.show_list()

    def _toggle_view(self) -> None:
        self._view_mode = VIEW_COMPACT if self._view_mode == VIEW_CARD else VIEW_CARD
        self.map_resources.set_ui("library.view", self._view_mode)
        self.delegate.set_mode(self._view_mode)
        self.view_toggle.setText("紧凑列表" if self._view_mode == VIEW_CARD else "卡片视图")
        height = LineupDelegate.CARD_HEIGHT if self._view_mode == VIEW_CARD else LineupDelegate.COMPACT_HEIGHT
        for row in range(self.cards.count()):
            self.cards.item(row).setSizeHint(QSize(240, height))
        self.cards.set_grid(self.cards_mode.isChecked() and self._view_mode == VIEW_CARD and not self.group_check.isChecked())
        self.cards.doItemsLayout()

    def _apply_split(self, mode: str) -> None:
        defaults = "510,770" if mode == "detail" else "700,580"
        raw = self.map_resources.get_ui(f"library.split.{mode}", defaults)
        try:
            sizes = [int(part) for part in raw.split(",")]
            if len(sizes) != 2 or min(sizes) < 80:
                return
        except ValueError:
            return
        self._changing_split = True
        self.splitter.setSizes(sizes)
        self._changing_split = False

    def _remember_split(self, *_args) -> None:
        if self._changing_split or not self.map_panel.isVisible():
            return
        sizes = self.splitter.sizes()
        if len(sizes) == 2 and min(sizes) > 80:
            mode = "detail" if self._detail_visible else "browse"
            self.map_resources.set_ui(f"library.split.{mode}", f"{sizes[0]},{sizes[1]}")
            if mode == "browse":
                self.map_resources.set_ui("library.split", f"{sizes[0]},{sizes[1]}")

    def _step_detail(self, offset: int) -> None:
        if self._current_id not in self._hits:
            return
        index = self._hits.index(self._current_id) + offset
        if 0 <= index < len(self._hits):
            self.open_lineup_detail(self._hits[index])

    # ================================================================ 动作
    def _locate_on_map(self) -> None:
        if not self._current_id:
            return
        position = self._marker_position(self._current_id, "start") or self._marker_position(
            self._current_id, "target"
        )
        if position is None:
            if self.map_resources.manager.radar_path(self._current_map_id):
                self._begin_annotate(self._current_id)
                self.status_message("尚无位置，选择起点或落点，在地图上点击后保存")
            else:
                self._open_map_settings()
            return
        if self.cards_mode.isChecked():
            self.map_mode.setChecked(True)
        self.radar.center_on(position[0], position[1])

    def _toggle_favorite(self) -> None:
        if not self._current_id:
            return
        lineup = self.ctx.lineups.get(self._current_id)
        if lineup is None:
            return
        self.lineups.set_favorite(self._current_id, not lineup.favorite)
        current = self._current_id
        self.refresh()
        self._show_detail(current)
        self.data_changed.emit()

    def _mark_verified(self) -> None:
        if not self._current_id:
            return
        lineup = self.ctx.lineups.get(self._current_id)
        if lineup is None:
            return
        map_info = self.ctx.maps.get(lineup.map_id)
        revision = map_info.map_revision if map_info else ""
        self.practice.verify(self._current_id, map_revision=revision or "")
        current = self._current_id
        self.refresh()
        self._show_detail(current)
        self.data_changed.emit()

    def _mark_doubt(self) -> None:
        if not self._current_id:
            return
        self.practice.mark_doubt(self._current_id)
        current = self._current_id
        self.refresh()
        self._show_detail(current)

    def _edit_coordinates(self) -> None:
        if not self._current_id:
            return
        lineup = self.ctx.lineups.get(self._current_id)
        if lineup is None:
            return
        dialog = CoordinateDialog(self, lineup.xyz_json or "")
        if not dialog.exec() or not dialog.xyz:
            return
        self.ctx.lineups.set_coordinates(
            self._current_id,
            xyz=json.dumps({"x": dialog.xyz[0], "y": dialog.xyz[1], "z": dialog.xyz[2]}),
            angles=(
                json.dumps({"pitch": dialog.angles[0], "yaw": dialog.angles[1], "roll": dialog.angles[2]})
                if dialog.angles
                else None
            ),
            landing=None,
        )
        self._world_cache.clear()
        current = self._current_id
        self.refresh()
        self._show_detail(current)

    def _open_source(self) -> None:
        if not self._current_id:
            return
        lineup = self.ctx.lineups.get(self._current_id)
        if lineup is None or not lineup.source_url:
            QMessageBox.information(self, "没有原链接", "这条卡片没有记录原视频链接。")
            return
        try:
            parsed = validate_url(lineup.source_url)
        except AppError as exc:
            QMessageBox.warning(self, "链接不可用", str(exc))
            return
        QDesktopServices.openUrl(QUrl(parsed.url))

    def _add_to_pack(self) -> None:
        window = self.window()
        if not self._current_id or not hasattr(window, "_edit_pack"):
            return
        from ..services.personal_guides import PersonalGuideService
        from PySide6.QtWidgets import QInputDialog
        service = PersonalGuideService(self.ctx)
        packs = [pack for pack in service.packs() if pack["map_id"] == self._current_map_id]
        options = ["新建道具包…"] + [f"{i+1}. {p['name']}" for i, p in enumerate(packs)]
        selected, ok = QInputDialog.getItem(self, "加入个人道具包", "选择同一地图的道具包", options, 0, False)
        if not ok:
            return
        index = options.index(selected)
        if not index:
            window._edit_pack(dict(id="", map_id=self._current_map_id, lineup_ids=[self._current_id]))
            return
        pack = packs[index-1]
        try:
            service.save_pack(name=pack["name"], map_id=pack["map_id"], pack_id=pack["id"],
                              lineup_ids=[*pack["lineup_ids"], self._current_id],
                              budget=pack["budget"], profile=pack["profile"])
        except AppError as exc:
            QMessageBox.warning(self, "无法加入", exc.message)
            return
        self.status_message("已加入 " + pack["name"])

    def _watch_video(self, lineup_id: str | None = None) -> None:
        target = lineup_id or self._current_id
        if not target:
            return
        from .widgets.video_dialog import VideoDialog

        try:
            VideoDialog(self.ctx, target, self).exec()
        except AppError as exc:
            QMessageBox.information(self, "视频不可用", str(exc))

    def _focus_on_map(self, lineup_id: str) -> None:
        """地图教学：回到列表并在地图上高亮这条道具。"""
        self.map_mode.setChecked(True)
        self.show_list()
        if lineup_id in self._hits:
            self.cards.setCurrentRow(self._hits.index(lineup_id))
            self._on_selection(self._hits.index(lineup_id))
        position = self._marker_position(lineup_id, "start") or self._marker_position(lineup_id, "target")
        if position is not None:
            self.radar.center_on(position[0], position[1])

    # ================================================================ v1.4 联动动作
    def _duplicate_current(self) -> None:
        if not self._current_id:
            return
        try:
            new_id = self.lineups.duplicate(self._current_id)
        except AppError as exc:
            QMessageBox.warning(self, "复制失败", str(exc))
            return
        self.refresh()
        self.select_lineup(new_id)
        self.status_message("已复制道具（素材文件复用同一份）")

    def _delete_current(self) -> None:
        if not self._current_id:
            return
        lineup = self.ctx.lineups.get(self._current_id)
        if lineup is None:
            return
        answer = QMessageBox.question(
            self,
            "删除道具",
            f"删除「{lineup.name}」？\n只删除这条记录，不会删除原始视频；"
            "同一素材下的其它道具不受影响。",
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            self.lineups.delete(self._current_id, delete_media=False)
        except AppError as exc:
            QMessageBox.warning(self, "删除失败", str(exc))
            return
        self._current_id = None
        self.show_list()
        self.refresh()
        self.data_changed.emit()

    def _edit_video(self) -> None:
        if not self._current_id:
            return
        target = self.lineups.edit_target(self._current_id)
        if target is None:
            if QMessageBox.question(
                self,
                "原素材缺失",
                "这条道具没有可用的原视频（可能是图文道具或素材已丢失）。\n要现在重新关联一段视频吗？",
            ) == QMessageBox.StandardButton.Yes:
                self._relink_source()
            return
        window = self.window()
        workbench = getattr(window, "workbench_page", None)
        if workbench is None:
            return
        workbench.open_lineup_for_edit(self._current_id)
        if hasattr(window, "nav"):
            window.nav.setCurrentRow(1)

    def _relink_source(self) -> None:
        if not self._current_id:
            return
        from PySide6.QtWidgets import QFileDialog

        path, _ = QFileDialog.getOpenFileName(
            self, "选择要关联的视频", "", "视频文件 (*.mp4 *.mkv *.mov *.webm *.avi)"
        )
        if not path:
            return
        from ..services.import_service import MediaImportService

        try:
            asset, _source = MediaImportService(self.ctx).import_local(Path(path))
            self.lineups.relink_source(self._current_id, asset.id)
        except AppError as exc:
            QMessageBox.warning(self, "关联失败", str(exc))
            return
        self._show_detail(self._current_id)
        self.status_message("已重新关联原素材")

    def _annotate_image(self, lineup_id: str) -> None:
        if not lineup_id:
            return
        lineup = self.ctx.lineups.get(lineup_id)
        if lineup is None:
            return
        choices = []
        for role in MediaRole:
            for media in lineup.media_of(role):
                asset = self.ctx.assets_repo.get(media.asset_id)
                if asset and asset.kind.value == "image":
                    choices.append((role, media))
                    break
        if not choices:
            QMessageBox.information(self, "没有图片", "这条道具还没有教学图片。")
            return
        from PySide6.QtWidgets import QInputDialog

        labels = [f"{role.label}图" for role, _items in choices]
        label, ok = QInputDialog.getItem(self, "选择要标注的图片", "图片", labels, 0, False)
        if not ok:
            return
        media = choices[labels.index(label)][1]
        from .image_annotator import ImageAnnotatorDialog

        dialog = ImageAnnotatorDialog(self.ctx, lineup_id, media, self)
        if dialog.exec():
            self._show_detail(lineup_id)

    def _open_workbench_import(self) -> None:
        window = self.window()
        if hasattr(window, "nav"):
            window.nav.setCurrentRow(1)

    def _add_image_only_lineup(self) -> None:
        from .lineup_create_dialog import ImageOnlyLineupDialog

        dialog = ImageOnlyLineupDialog(self.ctx, self)
        if dialog.exec():
            self.refresh()
            if dialog.lineup_id:
                self.select_lineup(dialog.lineup_id)
            self.data_changed.emit()

    def _annotate_current_on_map(self) -> None:
        if not self._current_id:
            return
        from .map_annotate_dialog import MapAnnotateDialog

        lineup = self.ctx.lineups.get(self._current_id)
        if lineup is None:
            return
        dialog = MapAnnotateDialog(self.ctx, lineup, self)
        if dialog.exec():
            self.refresh()

    # ================================================================ v1.4.4 地图查询
    def _prefer_role(self, mode: str) -> None:
        self._query_mode = mode
        self.radar.preferred_role = mode
        self.mode_start_button.setChecked(mode == "start")
        self.mode_target_button.setChecked(mode == "target")

    def _set_query_mode(self, mode: str) -> None:
        self._prefer_role(mode)
        if self._point_keys:
            self._clear_map_query()
        else:
            self._refresh_markers()

    def _sync_point_controls(self) -> None:
        self.query_clear_button.setVisible(bool(self._point_keys))
        unique = len(self._point_keys) == 1
        self.link_button.setVisible(bool(self._point_keys) and not self._annotate_mode)
        self.link_button.setEnabled(unique)
        self.link_button.setToolTip("将这个点位用作其他卡片的同类标记" if unique else "请放大地图，选中一个具体点位后再关联")
        self.mode_start_button.setEnabled(not self._annotate_mode)
        self.mode_target_button.setEnabled(not self._annotate_mode)

    def _select_point(self, group: list[dict]) -> None:
        if not group:
            return
        if self._batch_active or self._annotate_mode:
            mark = group[0]
            if mark.get("reference"):
                self._on_map_clicked(mark["x"], mark["y"])
            return
        if self._detail_visible:
            self.show_list()
        self._prefer_role(group[0]["role"])
        self._point_keys = {self._point_key(m) for m in group}
        self.refresh()
        self.status_message("点击卡片查看教学，点击地图空白处恢复全部点位")
        self.cards.scrollToTop()

    def _on_map_clicked(self, x: float, y: float) -> None:
        if self._batch_active:
            self._pick_batch(self._batch_role, x, y)
        elif self._annotate_mode:
            self._set_annotate_mark(self._annotate_role, x, y)
            if self._annotate_role == "start" and "target" not in self._annotate_marks:
                self._set_annotate_role("target")
        else:
            self._clear_map_query()

    def _clear_map_query(self) -> None:
        if self._annotate_mode or self._batch_active:
            return
        if self._detail_visible:
            self.show_list()
        self._point_keys.clear()
        self._area_filter = None
        self.radar.set_selected(None)
        self.refresh()
        self.cards.scrollToTop()

    def _link_cards(self) -> None:
        if len(self._point_keys) != 1 or self._annotate_mode:
            return
        role = next(iter(self._point_keys))[0]
        lid = next((m["lineup_id"] for m in self._overview_marks if self._point_key(m) in self._point_keys), None)
        if not lid:
            return
        self.open_lineup_detail(lid)
        self._start_batch()
        self._batch_from_list = True
        self.back.setText("‹  返回列表")
        self.batch.mode.setCurrentIndex(0 if role == "start" else 1)

    def _mark_section(self, lineup_id: str, role: str) -> str | None:
        return self.map_resources.marker_section(self._current_map_id or 0, lineup_id, role)

    def _has_position(self, lineup_id: str) -> bool:
        return (
            self._marker_position(lineup_id, "start") is not None
            or self._marker_position(lineup_id, "target") is not None
        )

    def _has_clip(self, lineup_id: str) -> bool:
        try:
            return self.lineups.teaching_clip(lineup_id) is not None
        except Exception:  # noqa: BLE001
            return False

    # ================================================================ v1.4.4 地图标注
    def _toggle_annotate(self, enabled: bool) -> None:
        if not enabled:
            self._end_annotate(discard=True)
            return
        target = self._current_id or (self._hits[0] if self._hits else None)
        if not target:
            self.annotate_button.setChecked(False)
            self.status_message("请先选择一张道具，再标注位置")
            return
        self._begin_annotate(target)

    def _assign_position(self) -> None:
        if not self._current_id:
            return
        self._begin_annotate(self._current_id)

    def _begin_annotate(self, lineup_id: str) -> None:
        if not self._detail_visible or self._current_id != lineup_id:
            self.open_lineup_detail(lineup_id)
        lineup = self.ctx.lineups.get(lineup_id)
        if lineup is None:
            return
        if lineup.map_id != self._current_map_id:
            self.select_map(lineup.map_id)
            lineup = self.ctx.lineups.get(lineup_id)
        self._annotate_mode = True
        self._sync_detail()
        self._locked_roles = {r for r, value in (("start", lineup.xyz_json), ("target", lineup.landing_json)) if value}
        with QSignalBlocker(self.annotate_button):
            self.annotate_button.setChecked(True)
        self._annotate_lineup = lineup_id
        self._annotate_role = "start"
        own = [m for m in self._detail_marks if m["lineup_id"] == lineup_id]
        self._annotate_marks = {m["role"]: (m["x"], m["y"]) for m in own}
        self._annotate_sections = {m["role"]: m["section"] for m in own}
        self._annotate_dirty: set[str] = set()
        self._sync_point_controls()
        # 用 browse 模式（可拖动）+ 可编辑标记：空白处点击由 map_clicked 处理
        self.radar.set_mode("browse")
        self.radar.set_editable_roles({"start", "target"})
        self.radar.setCursor(Qt.CursorShape.CrossCursor)
        self.annotate_bar_widget.setVisible(True)
        for widget in (
            self.annotate_hint,
            self.annotate_role_start,
            self.annotate_role_target,
            self.annotate_save,
            self.annotate_cancel,
        ):
            widget.setVisible(True)
        self.annotate_role_start.setEnabled("start" not in self._locked_roles)
        self.annotate_role_target.setEnabled("target" not in self._locked_roles)
        editable = [r for r in ("start", "target") if r not in self._locked_roles]
        self._set_annotate_role(next((r for r in editable if r not in self._annotate_marks),
                                     editable[0] if editable else "start"))
        self.status_message("可只保存起点或落点")

    def _end_annotate(self, *, discard: bool = True) -> None:
        self._annotate_mode = False
        if not discard:
            self._point_keys.clear()
        self._sync_detail()
        self.map_strip.setEnabled(True)
        self._annotate_lineup = None
        self._annotate_marks = {}
        with QSignalBlocker(self.annotate_button):
            self.annotate_button.setChecked(False)
        self.radar.set_editable_roles(set())
        self.radar.set_connection(None, None)
        self.radar.set_mode("browse")
        self.annotate_bar_widget.setVisible(False)
        self.map_state.setText(self._normal_map_state[0])
        self.map_state.setStyleSheet(self._normal_map_state[1])
        for widget in (
            self.annotate_hint,
            self.annotate_save,
            self.annotate_cancel,
            self.annotate_role_start,
            self.annotate_role_target,
        ):
            widget.setVisible(False)
        self.refresh()

    def _set_annotate_role(self, role: str) -> None:
        self._annotate_role = role
        self.annotate_role_start.setChecked(role == "start")
        self.annotate_role_target.setChecked(role == "target")
        self._render_annotate()

    def _set_annotate_mark(self, role: str, x: float, y: float) -> None:
        if role in self._locked_roles:
            self.status_message("已有精确坐标，请在编辑菜单中调整")
            return
        self._annotate_marks[role] = (x, y)
        self._annotate_sections[role] = self.radar.current_section()
        self._annotate_dirty.add(role)
        self.map_strip.setEnabled(False)
        self._render_annotate()

    def _on_marker_dragged(self, role: str, x: float, y: float) -> None:
        if self._batch_active:
            self._pick_batch(role, x, y, advance=False)
        elif self._annotate_mode:
            self._set_annotate_mark(role, x, y)

    def _render_annotate(self) -> None:
        if not self._annotate_lineup:
            return
        marks = [
            {
                "lineup_id": self._annotate_lineup,
                "role": role,
                "x": pos[0],
                "y": pos[1],
                "section": self._annotate_sections.get(role, "default"),
                "source": "manual",
                "label": "标注中",
            }
            for role, pos in self._annotate_marks.items()
        ]
        # 参考点只响应复用，不能被拖动；同一位置只显示一次。
        keys = {self._point_key(m) for m in marks}
        for mark in self._detail_marks:
            key = self._point_key(mark)
            if mark["role"] == self._annotate_role and key not in keys:
                marks.append(dict(mark, reference=True))
                keys.add(key)
        self.radar.set_marks(marks, self._annotate_lineup)
        visible = {role: pos for role, pos in self._annotate_marks.items()
                   if self._annotate_sections.get(role, "default") == self.radar.current_section()}
        self.radar.set_connection(visible.get("start"), visible.get("target"))
        start = "已设" if "start" in self._annotate_marks else "未设"
        target = "已设" if "target" in self._annotate_marks else "未设"
        current = "起点" if self._annotate_role == "start" else "落点"
        self.annotate_save.setEnabled(bool(self._annotate_dirty))
        self.annotate_hint.setText(f"选{current}")
        self.pin_hint.setText(f"起点{start}  ·  落点{target}    点击地图或已有点位选择{current}，拖动微调。"
                              "仅保存二维图像标记（非世界坐标）。"
                              + (" 已有精确坐标的位置已锁定。" if self._locked_roles else "")
                              + (f"  后续还有 {len(self._follow_ids)} 张。" if self._follow_ids else ""))
        self.map_state.setText("标注模式")
        self.map_state.setStyleSheet(f"color: {theme.WARN}; font-size: 11px;")

    def _save_annotate(self) -> None:
        if not self._annotate_lineup or not self._annotate_marks:
            self.status_message("还没有标记可保存")
            return
        lineup = self.ctx.lineups.get(self._annotate_lineup)
        if lineup is None:
            return
        try:
            self.map_resources.save_manual_marks(lineup.map_id, lineup.id, [
                {"role": role, "x": self._annotate_marks[role][0],
                 "y": self._annotate_marks[role][1], "section": self._annotate_sections[role]}
                for role in self._annotate_dirty
            ])
        except AppError as exc:
            self.status_message("保存失败：" + exc.message)
            return
        saved = self._annotate_lineup
        self._end_annotate(discard=False)
        if not self._detail_visible or self._current_id != saved:
            self.open_lineup_detail(saved)
        self.status_message("位置已保存")
        self._next_missing_target()

    def _cancel_annotate(self) -> None:
        self._follow_ids.clear()
        self._end_annotate(discard=True)
        self.status_message("已取消标注")

    # ================================================================ v1.4.4 统一详情入口
    def open_lineup_detail(self, lineup_id: str) -> None:
        """唯一的详情打开入口：保存完成、列表点击、地图查询都走这里。"""
        lineup = self.ctx.lineups.get(lineup_id)
        if lineup is None:
            return
        if lineup.map_id != self._current_map_id:
            self.select_map(lineup.map_id)
        if self._batch_active or self._annotate_mode:
            self.show_list()
        if not self._detail_visible:
            self._related_role = "start"
        self._current_id = lineup_id
        self._show_detail(lineup_id)
        row = self._row_of(lineup_id)
        if row >= 0:
            self.cards.blockSignals(True)
            self.cards.setCurrentRow(row)
            self.cards.blockSignals(False)

    def _on_card_clicked(self, item) -> None:
        lineup_id = item.data(Qt.ItemDataRole.UserRole)
        if lineup_id:
            self.open_lineup_detail(str(lineup_id))

    # ================================================================ v1.4.4 详情编辑动作
    def _rename_current(self) -> None:
        if not self._current_id:
            return
        lineup = self.ctx.lineups.get(self._current_id)
        if lineup is None:
            return
        from PySide6.QtWidgets import QInputDialog

        name, ok = QInputDialog.getText(self, "修改名称", "道具名称：", text=lineup.name)
        if not ok:
            return
        try:
            self.lineups.rename(lineup.id, name)
        except AppError as exc:
            QMessageBox.warning(self, "修改名称失败", exc.message)
            return
        self._edited(lineup.id, "名称已修改")

    def _edited(self, lineup_id: str, message: str) -> None:
        self.search.invalidate()
        self.refresh()
        # 原搜索词可能因改名而失配，依然显示刚修改的卡片。
        if not self._detail_visible or self._current_id != lineup_id:
            self.open_lineup_detail(lineup_id)
        self.status_message(message)
        self.data_changed.emit()

    def _edit_instructions(self) -> None:
        if not self._current_id:
            return
        lineup = self.ctx.lineups.get(self._current_id)
        if lineup is None:
            return
        from PySide6.QtWidgets import QInputDialog

        text, ok = QInputDialog.getMultiLineText(
            self, "编辑投掷说明", "操作说明：", lineup.instructions
        )
        if not ok:
            return
        try:
            self.lineups.edit_instructions(lineup.id, text)
        except AppError as exc:
            QMessageBox.warning(self, "修改说明失败", exc.message)
            return
        self._edited(lineup.id, "说明已修改")

    def _replace_image(self) -> None:
        if not self._current_id:
            return
        lineup = self.ctx.lineups.get(self._current_id)
        if lineup is None:
            return
        from PySide6.QtWidgets import QFileDialog, QInputDialog

        roles = list(MediaRole)
        label, ok = QInputDialog.getItem(
            self, "替换教学图片", "要替换的图片", [r.label for r in roles], 0, False
        )
        if not ok:
            return
        role = roles[["%s" % r.label for r in roles].index(label)]
        path, _ = QFileDialog.getOpenFileName(self, "选择图片", "", "图片 (*.png *.jpg *.jpeg *.webp)")
        if not path:
            return
        try:
            self.lineups.replace_image(lineup.id, role, Path(path))
        except AppError as exc:
            QMessageBox.warning(self, "替换失败", exc.message)
            return
        self._edited(lineup.id, "教学图片已更新")

    def _regen_clip(self) -> None:
        if self._current_id:
            self.teaching._regenerate_clip()

    # ================================================================ 兼容层
    def status_message(self, text: str) -> None:
        window = self.window()
        if hasattr(window, "statusBar"):
            window.statusBar().showMessage(text, 6000)

    @property
    def map_combo(self):  # pragma: no cover - 仅为旧测试/脚本兼容
        raise AttributeError("地图下拉已移除，请使用 select_map(map_id)")


class _IndexShim:
    """给 delegate.sizeHint 传一个最小 index 替身（只为拿高度）。"""

    def __init__(self, role: int) -> None:
        self._role = role

    def data(self, role: int):  # noqa: D401 - Qt 接口形状
        return None
