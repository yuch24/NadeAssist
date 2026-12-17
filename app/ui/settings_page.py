"""设置页面：媒体目录、快捷键、外部工具、GSI、诊断与维护。"""

from __future__ import annotations

import secrets
from pathlib import Path

from PySide6.QtGui import QDesktopServices
from PySide6.QtCore import QUrl, Qt
from PySide6.QtWidgets import (
    QTabWidget, QListWidget, QTableWidget, QTableWidgetItem, QHeaderView, QAbstractItemView,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFormLayout,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from ..context import AppContext
from ..domain.errors import AppError
from ..game.gsi import GSIServer
from ..game.policy import Feature, evaluate
from ..domain.enums import GameMode, JobKind
from ..services import diagnostics
from ..services.settings_service import DEFAULT_HOTKEY, export_settings
from . import theme
from .dialogs import AboutDialog, ConfirmDialog
from .widgets.common import Card
from .storage_panel import StoragePanel

HOTKEY_CHOICES = ["F8", "F7", "F9", "F10", "Ctrl+F8", "Ctrl+Shift+F8", "Alt+F8", "Ctrl+Alt+F8"]


class SettingsPage(QWidget):
    def __init__(self, ctx: AppContext, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self.settings = ctx.settings
        self.gsi_server: GSIServer | None = None

        outer = QVBoxLayout(self)
        outer.setContentsMargins(18, 16, 18, 14)
        outer.setSpacing(10)

        header = QHBoxLayout()
        title = QLabel("设置")
        title.setObjectName("PageTitle")
        header.addWidget(title)
        hint = QLabel("所有设置保存在本地数据库，不需要账号")
        hint.setObjectName("Hint")
        header.addWidget(hint)
        header.addStretch(1)
        outer.addLayout(header)

        from .widgets.visuals import icon
        self.sections = QTabWidget()
        self.sections.tabBar().hide()
        self.sections.setStyleSheet("QTabWidget::pane {background:transparent; border:none;}")
        self.section_nav = QListWidget()
        self.section_nav.setFixedWidth(156)
        self.section_nav.setSpacing(3)
        self.section_nav.setStyleSheet("QListWidget {border:none;background:transparent;} QListWidget::item {padding:12px; border-radius:6px;} QListWidget::item:selected {background:#172e45;color:white;}")
        self.section_nav.currentRowChanged.connect(self.sections.setCurrentIndex)
        self.sections.currentChanged.connect(self.section_nav.setCurrentRow)
        general = Card("常规")
        general.add(QLabel("外观：深色主题 · 跟随系统 DPI 缩放"))
        general.add(QLabel("工作区每 1.5 秒自动保存；原片始终保留。"))
        general.add(QLabel("点击左上角 N 切换导航宽度，地图封面使用本机缓存。"))
        self.compact_nav = QCheckBox("使用窄导航栏")
        self.compact_nav.toggled.connect(self._set_compact)
        general.add(self.compact_nav)
        shortcuts = Card("常用操作")
        for key, name in [("Ctrl + K", "道具库"), ("Ctrl + F", "道具库内搜索"),
                          ("Ctrl + O", "工作台打开本地视频"), ("I / O", "设置入点和出点"),
                          ("Shift + 拖动", "选择时间轴区间"), ("Ctrl + S", "保存并制作下一个（也可用 Ctrl + Enter）")]:
            row = QHBoxLayout()
            keycap = QLabel(key)
            keycap.setFixedWidth(122)
            keycap.setStyleSheet("background:#202e40; color:#cde6ff; padding:5px; border-radius:5px;")
            row.addWidget(keycap)
            row.addWidget(QLabel(name), 1)
            shortcuts.add_layout(row)
        self.storage_panel = StoragePanel(ctx)
        categories = (
            ("常规", [general, shortcuts]),
            ("地图资源", [self._build_map_resource_card()]),
            ("快捷键与插件", [self._build_hotkey_card(), self._build_break_card()]),
            ("存储", [self.storage_panel, self._build_media_card()]),
            ("游戏集成", [self._build_game_card()]),
            ("高级设置", [self._build_tools_card(), self._build_diagnostics_card()]),
            ("关于", [self._build_about_card()]),
        )
        for title, cards in categories:
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setFrameShape(QScrollArea.Shape.NoFrame)
            content = QWidget()
            section_layout = QVBoxLayout(content)
            for card in cards:
                section_layout.addWidget(card)
            section_layout.addStretch(1)
            scroll.setWidget(content)
            self.section_nav.addItem(title)
            self.section_nav.item(self.section_nav.count()-1).setIcon(icon(
                ("settings","map","list","folder","practice","edit","n")[self.section_nav.count()-1]))
            self.sections.addTab(scroll, title)
        self.section_nav.setCurrentRow(0)
        self.sections.currentChanged.connect(
            lambda index: self.storage_panel.refresh() if self.sections.tabText(index) == "存储" else None
        )
        row = QHBoxLayout()
        row.addWidget(self.section_nav)
        row.addWidget(self.sections, 1)
        outer.addLayout(row, 1)

        self._load_values()

    # ================================================================== 卡片
    def _build_map_resource_card(self) -> Card:
        """地图资源入口：导入底图、清除标记、点位词典都在这里。"""
        card = Card("地图资源")
        self.map_status_label = QLabel("")
        self.map_status_label.setWordWrap(True)
        card.add(self.map_status_label)

        auto_row = QHBoxLayout()
        self.map_auto_check = QCheckBox("启动时自动准备地图资源")
        self.map_auto_check.toggled.connect(self._apply_map_auto_settings)
        self.map_network_check = QCheckBox("允许自动联网补缺（默认关闭）")
        self.map_network_check.setToolTip(
            "来源仍需在公开发行前完成授权核查；关闭后只用缓存与本机导出图片。"
        )
        self.map_network_check.toggled.connect(self._apply_map_auto_settings)
        auto_row.addWidget(self.map_auto_check)
        auto_row.addWidget(self.map_network_check)
        auto_row.addStretch(1)
        card.add_layout(auto_row)

        local_row = QHBoxLayout()
        self.map_local_edit = QLineEdit()
        self.map_local_edit.setPlaceholderText("可选：本机已导出的地图图片目录（按 de_ 地图名建子目录）")
        self.map_local_edit.editingFinished.connect(self._apply_map_auto_settings)
        local_row.addWidget(self.map_local_edit, 1)
        local_browse = QPushButton("选择目录…")
        local_browse.clicked.connect(self._pick_map_local_dir)
        local_row.addWidget(local_browse)
        card.add_layout(local_row)

        action_row = QHBoxLayout()
        self.map_prepare_button = QPushButton("立即准备缺失地图")
        self.map_prepare_button.clicked.connect(self._prepare_maps_now)
        self.map_stop_button = QPushButton("停止准备")
        self.map_stop_button.clicked.connect(self._stop_map_prepare)
        action_row.addWidget(self.map_prepare_button)
        action_row.addWidget(self.map_stop_button)
        action_row.addStretch(1)
        card.add_layout(action_row)

        row = QHBoxLayout()
        open_manager = QPushButton("打开地图资源管理器…")
        open_manager.setObjectName("Primary")
        open_manager.clicked.connect(self._open_map_manager)
        refresh = QPushButton("刷新资源索引")
        refresh.clicked.connect(self._refresh_map_index)
        download = QPushButton("下载缺失地图")
        download.clicked.connect(self._download_missing_maps)
        detect = QPushButton("检测本机 CS2…")
        detect.clicked.connect(self._detect_cs2)
        for widget in (open_manager, refresh, download, detect):
            row.addWidget(widget)
        row.addStretch(1)
        card.add_layout(row)

        note = QLabel(
            "资源来自 CS2 游戏本体（版权归 Valve Corporation），个人使用时缓存到本地数据目录；"
            "发行版不分发，优先从本机 CS2 提取后导入。"
            "可在资源管理器导入底图、管理标记与点位词典。"
        )
        note.setObjectName("Faint")
        note.setWordWrap(True)
        card.add(note)

        guide = QLabel(
            "使用说明：\n"
            "1. 程序启动后会在后台按「已有缓存 → 本机导出图片 → 可选网络来源」补缺，"
            "状态显示在窗口底部；没有底图时仍可浏览列表和播放视频。\n"
            "2. 图片版权归 Valve 等权利人所有：本程序只把资源缓存到你的本地数据目录，"
            "不随安装包分发，也不提供提取后的图片下载。\n"
            "3. 本机已有导出的图片时，可在上方填写目录（或按 de_ 地图名建子目录），"
            "程序只读检查这些目录，不扫描整块磁盘，也不改动游戏安装目录。\n"
            "4. 网络补缺仅使用地图资源管理器的专用索引，不会把地图站点加入视频解析白名单。"
            "第三方索引未声明许可，请优先使用有权使用的本地资源。\n"
            "5. 更新与清理：底图更新只替换 mapcache 并记录版本；"
            "道具卡片与手工标记在数据库里，不会被清缓存删除。"
        )
        guide.setWordWrap(True)
        guide.setStyleSheet(f"color: {theme.TEXT_DIM}; line-height: 160%;")
        help_button = QPushButton("查看导入与更新说明")
        help_button.setCheckable(True)
        help_button.toggled.connect(guide.setVisible)
        guide.hide()
        card.add(help_button)
        card.add(guide)
        return card

    def _build_media_card(self) -> Card:
        card = Card("媒体目录与缓存上限")
        row = QHBoxLayout()
        self.media_root_edit = QLineEdit()
        self.media_root_edit.setPlaceholderText(f"默认：{self.ctx.assets.root}")
        row.addWidget(self.media_root_edit, 1)
        browse = QPushButton("选择目录…")
        browse.clicked.connect(self._pick_media_root)
        row.addWidget(browse)
        apply_button = QPushButton("应用")
        apply_button.clicked.connect(self._apply_media_root)
        row.addWidget(apply_button)
        card.add_layout(row)

        cache_row = QHBoxLayout()
        cache_row.addWidget(QLabel("缓存上限（GB）"))
        self.cache_spin = QSpinBox()
        self.cache_spin.setRange(1, 200)
        cache_row.addWidget(self.cache_spin)
        open_dir = QPushButton("打开数据目录")
        open_dir.clicked.connect(self._open_data_dir)
        cache_row.addWidget(open_dir)
        cache_row.addStretch(1)
        card.add_layout(cache_row)
        self.media_hint = QLabel("")
        self.media_hint.setObjectName("Faint")
        self.media_hint.setWordWrap(True)
        card.add(self.media_hint)
        return card

    def _build_hotkey_card(self) -> Card:
        card = Card("快捷键")
        row = QHBoxLayout()
        self.hotkey_combo = QComboBox()
        self.hotkey_combo.setEditable(True)
        self.hotkey_combo.addItems(HOTKEY_CHOICES)
        row.addWidget(QLabel("呼出道具库"))
        row.addWidget(self.hotkey_combo)
        self.hotkey_enabled_check = QCheckBox("启用全局快捷键")
        row.addWidget(self.hotkey_enabled_check)
        apply_button = QPushButton("应用快捷键")
        apply_button.clicked.connect(self._apply_hotkey)
        row.addWidget(apply_button)
        row.addStretch(1)
        card.add_layout(row)
        self.hotkey_hint = QLabel(
            "全局快捷键打开道具库，再按一次可切回原窗口。独占全屏游戏可能会最小化。"
            "被其它程序占用时会提示，并回退到窗口内 Ctrl+K。"
        )
        self.hotkey_hint.setObjectName("Faint")
        self.hotkey_hint.setWordWrap(True)
        card.add(self.hotkey_hint)
        self.binding_hint = QLabel()
        self.binding_hint.setObjectName("Hint")
        self.binding_hint.setWordWrap(True)
        card.add(self.binding_hint)
        check = QPushButton("检查本机 CS2 按键冲突")
        check.clicked.connect(self._check_binding)
        card.add(check)
        self.hotkey_combo.currentTextChanged.connect(lambda _: self.binding_hint.clear())
        return card

    def _build_break_card(self) -> Card:
        from .break_plugin import SITES
        from ..services.map_resource_service import MapResourceService

        prefs = MapResourceService(self.ctx)
        card = Card("插件管理  ·  回合休息助手")
        self.break_enable = QCheckBox("启用 Edge 手动往返")
        self.break_enable.setChecked(prefs.get_ui("break.enabled") == "1")
        card.add(self.break_enable)
        row = QHBoxLayout()
        self.break_site = QComboBox()
        self.break_site.addItems(list(SITES))
        self.break_site.setCurrentText(prefs.get_ui("break.site", "抖音"))
        self.break_key = QComboBox()
        self.break_key.addItems(["F9", "Ctrl+F9", "Ctrl+Shift+F9", "Alt+F9"])
        self.break_key.setCurrentText(prefs.get_ui("break.hotkey", "F9"))
        apply = QPushButton("应用插件设置")
        apply.clicked.connect(self._apply_break)
        row.addWidget(self.break_site)
        row.addWidget(self.break_key)
        row.addWidget(apply)
        row.addStretch(1)
        card.add_layout(row)
        hint = QLabel("按一次打开休息窗口，再按收起并尝试返回。不会识别阵亡或复活。"
                      "需要暂停视频时，在 Edge 扩展管理页使用「加载解压缩的扩展」选择下方目录。"
                      "未加载扩展时只切换窗口。")
        hint.setObjectName("Hint")
        hint.setWordWrap(True)
        card.add(hint)
        folder = QPushButton("打开 Edge 扩展目录")
        folder.clicked.connect(lambda: QDesktopServices.openUrl(
            QUrl.fromLocalFile(str(Path(__file__).with_name("edge_break")))))
        card.add(folder)
        self.break_hint = QLabel()
        self.break_hint.setWordWrap(True)
        card.add(self.break_hint)
        return card

    def _apply_break(self) -> None:
        from ..game.key_bindings import binding_status
        plugin = getattr(self.window(), "break_plugin", None)
        if plugin is None:
            return
        active = self.break_enable.isChecked()
        shortcut = self.break_key.currentText()
        error = plugin.configure(active, shortcut, self.break_site.currentText(),
                                 self.settings.hotkey if self.settings.hotkey_enabled else "")
        self.break_hint.setText(error or (f"已开启 {shortcut}。{binding_status(shortcut)}" if active else "已关闭。"))
        self.break_hint.setStyleSheet(f"color: {theme.WARN if error else theme.OK};")

    def _build_tools_card(self) -> Card:
        card = Card("外部工具（FFmpeg / FFprobe）")
        form = QFormLayout()
        self.ffmpeg_edit = QLineEdit()
        self.ffmpeg_edit.setPlaceholderText("留空则自动在 PATH 中查找")
        form.addRow("ffmpeg", self.ffmpeg_edit)
        self.ffprobe_edit = QLineEdit()
        self.ffprobe_edit.setPlaceholderText("留空则自动在 PATH 中查找")
        form.addRow("ffprobe", self.ffprobe_edit)
        card.add_layout(form)
        row = QHBoxLayout()
        pick = QPushButton("选择 ffmpeg.exe…")
        pick.clicked.connect(self._pick_ffmpeg)
        detect = QPushButton("保存并重新检测")
        detect.setObjectName("Primary")
        detect.clicked.connect(self._apply_tools)
        row.addWidget(pick)
        row.addWidget(detect)
        row.addStretch(1)
        card.add_layout(row)
        self.tools_hint = QLabel("")
        self.tools_hint.setObjectName("Faint")
        self.tools_hint.setWordWrap(True)
        card.add(self.tools_hint)
        return card

    def _build_game_card(self) -> Card:
        card = Card("游戏集成（GSI / 官方指南）")
        form = QFormLayout()
        self.cs2_edit = QLineEdit()
        self.cs2_edit.setPlaceholderText(r"例如 D:\SteamLibrary\steamapps\common\Counter-Strike Global Offensive")
        form.addRow("CS2 目录", self.cs2_edit)
        row = QHBoxLayout()
        self.gsi_port_spin = QSpinBox()
        self.gsi_port_spin.setRange(0, 65535)
        self.gsi_port_spin.setSpecialValueText("自动分配")
        row.addWidget(QLabel("GSI 端口"))
        row.addWidget(self.gsi_port_spin)
        row.addSpacing(12)
        self.gsi_token_edit = QLineEdit()
        self.gsi_token_edit.setPlaceholderText("自动生成")
        self.gsi_token_edit.setEchoMode(QLineEdit.EchoMode.Password)
        row.addWidget(QLabel("Token"))
        row.addWidget(self.gsi_token_edit, 1)
        regenerate = QPushButton("重新生成")
        regenerate.clicked.connect(self._regenerate_token)
        row.addWidget(regenerate)
        card.add_layout(row)

        row2 = QHBoxLayout()
        self.strict_check = QCheckBox("严格模式（未知环境禁用实时辅助）")
        self.strict_check.setChecked(True)
        row2.addWidget(self.strict_check)
        self.heavy_spin = QSpinBox()
        self.heavy_spin.setRange(1, 2)
        row2.addWidget(QLabel("同时重任务"))
        row2.addWidget(self.heavy_spin)
        row2.addStretch(1)
        card.add_layout(row2)

        row3 = QHBoxLayout()
        start = QPushButton("启动 GSI 接收")
        start.clicked.connect(self.start_gsi)
        stop = QPushButton("停止")
        stop.clicked.connect(self.stop_gsi)
        install = QPushButton("写入游戏 GSI 配置…")
        install.clicked.connect(self._install_gsi_cfg)
        save = QPushButton("保存游戏设置")
        save.setObjectName("Primary")
        save.clicked.connect(self._apply_game)
        for widget in (start, stop, install, save):
            row3.addWidget(widget)
        row3.addStretch(1)
        card.add_layout(row3)

        self.gsi_hint = QLabel(
            "写入前会展示目标路径并备份原文件；不会覆盖其它 gamestate 配置。"
            "GSI 只在本机回环地址监听，并校验 token。"
        )
        self.gsi_hint.setObjectName("Faint")
        self.gsi_hint.setWordWrap(True)
        card.add(self.gsi_hint)
        self.gsi_map = QLabel()
        card.add(self.gsi_map)
        self.policy_table = QTableWidget(0, 4)
        self.policy_table.setHorizontalHeaderLabels(["功能", "赛前/赛后", "本地离线练习", "正式/未知"])
        self.policy_table.verticalHeader().hide()
        self.policy_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.policy_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        self._fill_policy_table()
        self.policy_table.setMinimumHeight(330)
        self.policy_table.hide()
        toggle_policy = QPushButton("查看模式权限（默认严格模式）")
        toggle_policy.setCheckable(True)
        toggle_policy.toggled.connect(self.policy_table.setVisible)
        card.add(toggle_policy)
        card.add(self.policy_table)
        return card

    def _build_diagnostics_card(self) -> Card:
        card = Card("诊断与维护")
        row = QHBoxLayout()
        run = QPushButton("运行诊断")
        run.setObjectName("Primary")
        run.clicked.connect(self._run_diagnostics)
        export = QPushButton("导出诊断报告…")
        export.clicked.connect(self._export_diagnostics)
        backup = QPushButton("备份数据库")
        backup.clicked.connect(self._backup_db)
        export_settings_button = QPushButton("导出设置…")
        export_settings_button.clicked.connect(self._export_settings)
        for widget in (run, export, backup, export_settings_button):
            row.addWidget(widget)
        row.addStretch(1)
        card.add_layout(row)
        self.diag_output = QPlainTextEdit()
        self.diag_output.setReadOnly(True)
        self.diag_output.setPlaceholderText("点击「运行诊断」查看环境检查结果。")
        self.diag_output.setMinimumHeight(180)
        card.body().addWidget(self.diag_output)
        return card

    def _build_about_card(self) -> Card:
        from ..version import (
            PROJECT_AUTHOR,
            PROJECT_ISSUES_URL,
            PROJECT_LICENSE,
            PROJECT_NATURE,
            PROJECT_URL,
            __version__,
        )

        card = Card("关于软件")
        grid = QGridLayout()
        grid.setHorizontalSpacing(16)
        grid.setVerticalSpacing(6)
        rows = (
            ("版本", __version__),
            ("作者", PROJECT_AUTHOR or "NadeAssist contributors"),
            ("项目性质", PROJECT_NATURE),
            ("许可证", PROJECT_LICENSE),
        )
        for index, (key, value) in enumerate(rows):
            key_label = QLabel(key)
            key_label.setObjectName("Faint")
            value_label = QLabel(value)
            value_label.setWordWrap(True)
            grid.addWidget(key_label, index, 0)
            grid.addWidget(value_label, index, 1)
        card.add_layout(grid)

        links = QHBoxLayout()
        for text, url, tip in (
            ("GitHub 项目主页", PROJECT_URL, "发布前在 app/version.py 填写 PROJECT_URL"),
            ("反馈问题", PROJECT_ISSUES_URL, "发布前填写 PROJECT_ISSUES_URL"),
            (
                "检查更新",
                f"{PROJECT_URL.rstrip('/')}/releases" if PROJECT_URL else "",
                "发布前配置项目主页后可跳转版本页",
            ),
        ):
            button = QPushButton(text)
            if not url:
                continue
            button.setToolTip(tip if not url else url)
            button.clicked.connect(lambda _=False, u=url, name=text: self._open_project_link(u, name))
            links.addWidget(button)
        about = QPushButton("关于与许可…")
        about.clicked.connect(lambda: AboutDialog(self).exec())
        links.addWidget(about)
        links.addStretch(1)
        card.add_layout(links)

        card.add(QLabel("第三方组件与许可证"))
        self.component_grid = QGridLayout()
        self.component_grid.setHorizontalSpacing(14)
        self.component_grid.setVerticalSpacing(4)
        card.add_layout(self.component_grid)
        self._refresh_component_table()

        tools_row = QHBoxLayout()
        for text, handler in (
            ("刷新组件状态", self._refresh_component_table),
            ("查看第三方许可", self._open_license_doc),
            ("查看对应源码", self._open_sources_doc),
            ("打开诊断报告", self._open_diagnostics),
        ):
            button = QPushButton(text)
            button.clicked.connect(handler)
            tools_row.addWidget(button)
        tools_row.addStretch(1)
        card.add_layout(tools_row)

        note = QLabel(
            "NadeAssist 是独立非官方工具，与 Valve Corporation 无隶属或授权关系。"
            "本地功能为主；地图补缺、在线解析、手机查询需要联网。"
        )
        note.setObjectName("Faint")
        note.setWordWrap(True)
        card.add(note)
        return card

    def _refresh_component_table(self) -> None:
        if not hasattr(self, "component_grid"):
            return
        while self.component_grid.count():
            item = self.component_grid.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        headers = ("组件", "状态", "版本", "来源")
        for column, text in enumerate(headers):
            label = QLabel(text)
            label.setObjectName("Faint")
            self.component_grid.addWidget(label, 0, column)
        for row, status in enumerate(self.ctx.toolchain_manager.statuses(refresh=True), start=1):
            self.component_grid.addWidget(QLabel(status.label), row, 0)
            state = QLabel("已检测" if status.available else "未检测")
            state.setStyleSheet(f"color: {theme.OK if status.available else theme.WARN};")
            self.component_grid.addWidget(state, row, 1)
            self.component_grid.addWidget(QLabel(status.version or "—"), row, 2)
            self.component_grid.addWidget(QLabel(status.source_label), row, 3)

    def _open_project_link(self, url: str, name: str) -> None:
        if not url:
            QMessageBox.information(self, name, "尚未配置项目地址，发布前请在 app/version.py 中填写。")
            return
        QDesktopServices.openUrl(QUrl(url))

    def _open_license_doc(self) -> None:
        for path in (
            Path("licenses/NOTICE.md"),
            Path("THIRD_PARTY_NOTICES.md"),
            Path("docs/第三方组件与源码索引.md"),
        ):
            if path.is_file():
                QDesktopServices.openUrl(QUrl.fromLocalFile(str(path.resolve())))
                return
        QMessageBox.information(self, "未找到许可文档", "随包许可说明缺失，请检查 licenses 目录。")

    def _open_sources_doc(self) -> None:
        for path in (
            Path("licenses/SOURCES.md"),
            Path("docs/第三方组件与源码索引.md"),
            Path("THIRD_PARTY_NOTICES.md"),
        ):
            if path.is_file():
                QDesktopServices.openUrl(QUrl.fromLocalFile(str(path.resolve())))
                return
        QMessageBox.information(self, "未找到源码说明", "对应源码获取方式尚未随包提供。")

    def _open_diagnostics(self) -> None:
        self._run_diagnostics()

    # ================================================================== 载入
    def _load_values(self) -> None:
        settings = self.settings
        self._refresh_map_status()
        self.media_root_edit.setText(settings.media_root)
        self.cache_spin.setValue(int(settings.cache_max_gb) or 5)
        self.hotkey_combo.setCurrentText(settings.hotkey or DEFAULT_HOTKEY)
        self.hotkey_enabled_check.setChecked(settings.hotkey_enabled)
        self.ffmpeg_edit.setText(settings.ffmpeg_path)
        self.ffprobe_edit.setText(settings.ffprobe_path)
        self.cs2_edit.setText(settings.cs2_path)
        self.gsi_port_spin.setValue(settings.gsi_port)
        self.gsi_token_edit.setText(settings.gsi_token)
        self.strict_check.setChecked(settings.strict_mode)
        self.heavy_spin.setValue(settings.max_heavy_jobs)
        self.media_hint.setText(
            f"当前资产根：{self.ctx.assets.root}　·　数据库 {self.ctx.db.path}"
        )
        self._refresh_tools_hint()

    def _refresh_tools_hint(self) -> None:
        manager = self.ctx.toolchain_manager
        statuses = manager.statuses(refresh=True)
        lines = []
        for status in statuses:
            mark = "✓" if status.available else "✗"
            version = status.version or "未检测"
            lines.append(f"{mark} {status.label} {version}（{status.source_label}）")
        ffmpeg = manager.ffmpeg()
        if ffmpeg.available:
            caps = [name for name in ("libx264", "aac", "libx265") if manager.supports(name)]
            if caps:
                lines.append("编码能力：" + "、".join(caps))
        self.tools_hint.setText("\n".join(lines))
        self.tools_hint.setStyleSheet(
            f"color: {theme.OK if ffmpeg.available and manager.ffprobe().available else theme.WARN};"
        )

    def _apply_tools(self) -> None:
        statuses = self.ctx.toolchain_manager.apply_paths(
            self.ffmpeg_edit.text().strip(), self.ffprobe_edit.text().strip()
        )
        self._refresh_tools_hint()
        window = self.window()
        loader = getattr(window, "loader", None)
        if loader is not None:
            loader.update_toolchain(self.ctx.toolchain)
        self._update_status()
        missing = [status.label for status in statuses if not status.available]
        if missing:
            QMessageBox.information(
                self,
                "仍有工具未检测到",
                "以下工具不可用：" + "、".join(missing) + "\n可在上方指定路径，或安装后重试。",
            )

    # ================================================================== 动作
    def _save_settings(self) -> None:
        self.settings.media_root = self.media_root_edit.text().strip()
        self.settings.cache_max_gb = float(self.cache_spin.value())
        self.settings.ffmpeg_path = self.ffmpeg_edit.text().strip()
        self.settings.ffprobe_path = self.ffprobe_edit.text().strip()
        self.settings.cs2_path = self.cs2_edit.text().strip()
        self.settings.gsi_port = int(self.gsi_port_spin.value())
        self.settings.gsi_token = self.gsi_token_edit.text().strip()
        self.settings.strict_mode = self.strict_check.isChecked()
        self.settings.max_heavy_jobs = int(self.heavy_spin.value())
        self.settings.save(self.ctx.settings_repo)

    def _pick_media_root(self) -> None:
        path = QFileDialog.getExistingDirectory(self, "选择媒体目录")
        if path:
            self.media_root_edit.setText(path)

    def _apply_media_root(self) -> None:
        self._save_settings()
        from ..storage.assets import AssetStore
        from ..storage.paths import ensure_dir

        root = self.settings.asset_root(self.ctx.data_dir / "assets")
        ensure_dir(root)
        self.ctx.assets = AssetStore(root)
        self.storage_panel.refresh()
        self.media_hint.setText(f"已切换资产根：{root}")
        QMessageBox.information(
            self,
            "已更新",
            f"资产根已切换到：\n{root}\n\n旧素材仍留在原目录，可在文件管理器里手动整理。",
        )

    def _open_data_dir(self) -> None:
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.ctx.data_dir)))

    def _check_binding(self) -> None:
        from ..game.key_bindings import binding_status
        self.binding_hint.setText(binding_status(self.hotkey_combo.currentText()))

    def _apply_hotkey(self) -> None:
        from .hotkey import parse_hotkey
        self._check_binding()
        plugin = getattr(self.window(), "break_plugin", None)
        if (self.hotkey_enabled_check.isChecked() and plugin and plugin.enabled
                and parse_hotkey(self.hotkey_combo.currentText()) == parse_hotkey(plugin.shortcut)):
            self.hotkey_hint.setText("与休息插件快捷键冲突，请更换。")
            self.hotkey_hint.setStyleSheet(f"color: {theme.WARN};")
            return
        manager = getattr(self.window(), "hotkey", None)
        if manager is None:
            return
        key = self.hotkey_combo.currentText().strip() or DEFAULT_HOTKEY
        if not self.hotkey_enabled_check.isChecked():
            manager.unregister()
            self.settings.hotkey_enabled = False
            self.settings.hotkey = key
            self.settings.save(self.ctx.settings_repo)
            self.hotkey_hint.setText("已关闭全局快捷键。窗口内仍可用 Ctrl+K 打开道具库。")
            return
        ok = manager.register(key)
        if ok:
            self.settings.hotkey = key
            self.settings.hotkey_enabled = True
            self.settings.save(self.ctx.settings_repo)
            self.hotkey_hint.setText(f"已注册全局快捷键：{self.settings.hotkey}")
            self.hotkey_hint.setStyleSheet(f"color: {theme.OK};")
        else:
            self.hotkey_hint.setText(manager.last_error or "注册失败")
            self.hotkey_hint.setStyleSheet(f"color: {theme.WARN};")

    def _pick_ffmpeg(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "选择 ffmpeg.exe", "", "可执行文件 (*.exe)")
        if path:
            self.ffmpeg_edit.setText(path)
            guess = Path(path).with_name("ffprobe.exe")
            if guess.exists() and not self.ffprobe_edit.text().strip():
                self.ffprobe_edit.setText(str(guess))

    def _update_status(self) -> None:
        window = self.window()
        if hasattr(window, "_update_status"):
            window._update_status()

    def _regenerate_token(self) -> None:
        self.gsi_token_edit.setText(secrets.token_hex(12))

    def _apply_game(self) -> None:
        self._save_settings()
        QMessageBox.information(self, "已保存", "游戏集成设置已保存。")

    def start_gsi(self) -> None:
        if self.gsi_server is not None and self.gsi_server.running:
            return
        self._save_settings()
        token = self.settings.gsi_token or secrets.token_hex(12)
        self.gsi_token_edit.setText(token)
        self.settings.gsi_token = token
        server = GSIServer(port=int(self.settings.gsi_port), token=token)
        try:
            port = server.start()
        except OSError as exc:
            QMessageBox.warning(self, "GSI 启动失败", f"端口可能被占用：{exc}")
            return
        self.gsi_server = server
        self.gsi_port_spin.setValue(port)
        self.settings.gsi_port = port
        self.settings.save(self.ctx.settings_repo)
        self.gsi_hint.setText(
            f"GSI 已监听 127.0.0.1:{port}，token 已设置。"
            "把配置写入游戏后，在本地练习中验证字段是否出现。"
        )
        self._refresh_gsi_status()

    def stop_gsi(self) -> None:
        if self.gsi_server is not None:
            self.gsi_server.stop()
            self.gsi_server = None
        self.gsi_hint.setText("GSI 已停止。")
        self._refresh_gsi_status()

    def _install_gsi_cfg(self) -> None:
        cs2_dir = Path(self.cs2_edit.text().strip() or self.settings.cs2_path)
        if not cs2_dir.exists():
            QMessageBox.warning(self, "路径无效", "请先填写存在的 CS2 安装目录。")
            return
        if self.gsi_server is None or not self.gsi_server.running:
            self.start_gsi()
        if self.gsi_server is None:
            return
        target = GSIServer.cfg_target(cs2_dir)
        body = (
            f"将写入 GSI 配置文件：\n\n{target}\n\n"
            "如果该文件已存在，会先另存一份 .bak 备份。\n"
            "该操作只修改这一份 gamestate 配置，不影响其它配置。"
        )
        if not ConfirmDialog("写入 GSI 配置", body, self).exec():
            return
        try:
            written = self.gsi_server.install_cfg(cs2_dir, confirm=True)
        except (OSError, PermissionError) as exc:
            QMessageBox.warning(self, "写入失败", str(exc))
            return
        QMessageBox.information(self, "已写入", f"配置已写入：\n{written}\n\n重启游戏后生效。")

    def _run_diagnostics(self) -> None:
        report = diagnostics.diagnostics_report(self.ctx)
        lines = [f"生成时间：{report['generated_at']}", f"应用版本：{report['app_version']}", ""]
        for check in report["checks"]:
            lines.append(f"[{check['status'].upper():7}] {check['name']}：{check['detail']}")
            if check.get("hint"):
                lines.append(f"          → {check['hint']}")
        summary = report["summary"]
        lines.append("")
        lines.append(
            f"汇总：ok={summary['ok']} warn={summary['warn']} fail={summary['fail']} blocked={summary['blocked']}"
        )
        self.diag_output.setPlainText("\n".join(lines))

    def _export_diagnostics(self) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self, "导出诊断报告", "nadeassist-diagnostics.json", "JSON (*.json)"
        )
        if not path:
            return
        diagnostics.write_report(self.ctx, Path(path))
        QMessageBox.information(self, "已导出", path)

    def _backup_db(self) -> None:
        target = self.ctx.db.backup("manual")
        if target is None:
            QMessageBox.warning(self, "备份失败", "数据库文件不存在。")
            return
        QMessageBox.information(self, "备份完成", f"已备份到：\n{target}")

    def _export_settings(self) -> None:
        path, _ = QFileDialog.getSaveFileName(self, "导出设置", "nadeassist-settings.json", "JSON (*.json)")
        if not path:
            return
        self._save_settings()
        export_settings(self.settings, Path(path))
        QMessageBox.information(self, "已导出", path)

    def _set_compact(self, value: bool) -> None:
        toggle = getattr(self.window(), "nav_toggle", None)
        if toggle is not None:
            toggle.setChecked(value)

    def _fill_policy_table(self) -> None:
        features = list(Feature)
        self.policy_table.setRowCount(len(features))
        labels = {
            "allow": "允许",
            "allow_with_rules": "受限允许",
            "deny": "禁用",
        }
        names = {
            Feature.LIBRARY: "道具库查看",
            Feature.QUICK_WINDOW: "道具库快捷键（手动）",
            Feature.QUICK_WINDOW_AUTO_POPUP: "道具库自动弹出",
            Feature.GSI: "GSI 状态接收",
            Feature.GSI_AUTO_RECOMMEND: "GSI 自动推荐",
            Feature.MAP_GUIDES_EDIT: "地图指南编辑",
            Feature.MAP_GUIDES_IN_GAME: "游戏内官方指南",
            Feature.CONSOLE_COMMANDS: "getpos/setpos",
            Feature.SCREEN_ANALYSIS: "截图识别",
            Feature.INPUT_SIMULATION: "输入模拟",
            Feature.MEMORY_ACCESS: "内存读取",
        }
        for row, feature in enumerate(features):
            self.policy_table.setItem(row, 0, QTableWidgetItem(names.get(feature, feature.value)))
            for column, mode in enumerate(
                (GameMode.PRE_MATCH, GameMode.OFFLINE_PRACTICE, GameMode.MATCH_OR_UNKNOWN),
                start=1,
            ):
                permission = evaluate(feature, mode)
                item = QTableWidgetItem(labels[permission.decision.value])
                item.setToolTip(permission.reason)
                if permission.decision.value == "deny":
                    item.setForeground(Qt.GlobalColor.gray)
                elif permission.decision.value == "allow":
                    item.setForeground(Qt.GlobalColor.green)
                self.policy_table.setItem(row, column, item)
            self.policy_table.setRowHeight(row, 26)

    def _refresh_gsi_status(self) -> None:
        if self.gsi_server and self.gsi_server.running:
            snapshot = self.gsi_server.snapshot()
            self.gsi_map.setText(
                f"最近地图：{snapshot.get('map') or '—'}　连接：{'是' if snapshot.get('connected') else '否'}"
            )
        else:
            self.gsi_map.setText("GSI 未启动（默认关闭）")

    def on_shown(self) -> None:
        self._refresh_gsi_status()
        self._load_values()
        toggle = getattr(self.window(), "nav_toggle", None)
        if toggle is not None:
            self.compact_nav.setChecked(toggle.isChecked())
        if self.sections.tabText(self.sections.currentIndex()) == "存储":
            self.storage_panel.refresh()

    # ================================================================== 地图资源
    def open_map_resources(self) -> None:
        """外部入口（道具库「管理地图资源」按钮）。"""
        for index in range(self.sections.count()):
            if self.sections.tabText(index) == "地图资源":
                self.sections.setCurrentIndex(index)
                break
        self._refresh_map_status()
        self._open_map_manager()

    def _open_map_manager(self) -> None:
        from .map_resource_dialog import MapResourceDialog

        dialog = MapResourceDialog(self.ctx, self)
        dialog.exec()
        self._refresh_map_status()

    def _refresh_map_status(self) -> None:
        if not hasattr(self, "map_status_label"):
            return
        from ..services.map_resource_service import MapResourceService

        state = MapResourceService(self.ctx).bootstrap_state()
        if hasattr(self, "map_auto_check"):
            self.map_auto_check.blockSignals(True)
            self.map_network_check.blockSignals(True)
            self.map_local_edit.blockSignals(True)
            self.map_auto_check.setChecked(bool(getattr(self.ctx.settings, "map_auto_prepare", True)))
            self.map_network_check.setChecked(bool(getattr(self.ctx.settings, "map_auto_network", False)))
            self.map_local_edit.setText(getattr(self.ctx.settings, "map_local_dir", ""))
            self.map_auto_check.blockSignals(False)
            self.map_network_check.blockSignals(False)
            self.map_local_edit.blockSignals(False)
        index_text = (
            f"索引缓存于 {state.index_fetched_at[:19]}" if state.has_index else "索引未缓存"
        )
        missing = "、".join(state.missing[:6]) + ("…" if len(state.missing) > 6 else "")
        text = f"已就绪 {state.ready}/{state.total} 张地图 · {index_text}"
        if state.missing:
            text += f"\n缺少资源：{missing}"
        if state.cs2_dirs:
            text += f"\n检测到本机 CS2：{state.cs2_dirs[0]}"
        self.map_status_label.setText(text)
        self.map_status_label.setStyleSheet(
            f"color: {(theme.OK if state.complete else theme.WARN)};"
        )

    def _refresh_map_index(self) -> None:
        from ..services.map_resource_service import MapResourceService

        try:
            count, fetched_at = MapResourceService(self.ctx).refresh_index()
        except AppError as exc:
            QMessageBox.warning(self, "刷新失败", str(exc))
            return
        QMessageBox.information(self, "索引已更新", f"{count} 张地图（{fetched_at[:19]}）")
        self._refresh_map_status()

    def _apply_map_auto_settings(self) -> None:
        s = self.ctx.settings
        s.map_auto_prepare = self.map_auto_check.isChecked()
        s.map_auto_network = self.map_network_check.isChecked()
        s.map_local_dir = self.map_local_edit.text().strip()
        s.save(self.ctx.settings_repo)
        self._refresh_map_status()

    def _pick_map_local_dir(self) -> None:
        from PySide6.QtWidgets import QFileDialog

        path = QFileDialog.getExistingDirectory(self, "选择已导出的地图图片目录")
        if path:
            self.map_local_edit.setText(path)
            self._apply_map_auto_settings()

    def _prepare_maps_now(self) -> None:
        window = self.window()
        callback = getattr(window, "prepare_maps_now", None)
        if callable(callback):
            callback()
        else:
            self.ctx.queue.submit(JobKind.MAP_PREPARE, {"allow_network": bool(self.map_network_check.isChecked())})

    def _stop_map_prepare(self) -> None:
        window = self.window()
        callback = getattr(window, "stop_map_prepare", None)
        if callable(callback):
            callback()

    def _download_missing_maps(self) -> None:
        self._refresh_map_status()
        self._open_map_manager()

    def _detect_cs2(self) -> None:
        from ..game.map_resources import MapResourceManager

        dirs = MapResourceManager.detect_cs2_install()
        if not dirs:
            QMessageBox.information(
                self,
                "未找到 CS2",
                "没有在常见 Steam 库位置找到 CS2，可在「游戏集成」里手动填写目录。",
            )
            return
        hint = self.ctx.map_resources.local_extraction_hint(dirs[0])
        QMessageBox.information(self, "检测到 CS2", hint)
