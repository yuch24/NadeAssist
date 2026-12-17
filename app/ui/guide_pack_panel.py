"""个人道具包编辑与指南校验，避免继续扩大练习页主类。"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QComboBox, QFileDialog, QHBoxLayout, QLabel, QLineEdit, QListWidget,
    QListWidgetItem, QPlainTextEdit, QProgressBar, QPushButton, QSplitter,
    QSpinBox, QVBoxLayout, QWidget, QMessageBox, QInputDialog,
)

from ..context import AppContext
from ..domain.errors import AppError
from ..services.guide_service import DEFAULT_NODE_BUDGET, GuideService
from ..services.personal_guides import PersonalGuideService
from ..safety.redaction import redact
from .widgets.common import Card


class GuidePackPanel(QWidget):
    training_requested = Signal(list)
    pack_imported = Signal(dict)

    def __init__(self, ctx: AppContext, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self.service = PersonalGuideService(ctx)
        self._pack_id: str | None = None
        self._loading = False
        self.document = None
        root = QVBoxLayout(self)
        root.setContentsMargins(10, 10, 10, 10)
        root.setSpacing(10)
        notice = QLabel("分享请使用 .nadepack，可附带有权再分发的图片和短片。JSON 仅供指南预览。")
        notice.setWordWrap(True)
        notice.setObjectName("Hint")
        root.addWidget(notice)
        row = QHBoxLayout()
        self.map_combo = QComboBox()
        for info in ctx.maps.list_maps():
            self.map_combo.addItem(info.display_name, info.id)
        row.addWidget(self.map_combo)
        self.pack_combo = QComboBox()
        row.addWidget(self.pack_combo, 1)
        self.new_button = QPushButton("新建道具包")
        row.addWidget(self.new_button)
        self.receive = QPushButton("导入分享包")
        self.receive.clicked.connect(self.receive_pack)
        row.addWidget(self.receive)
        root.addLayout(row)
        row = QHBoxLayout()
        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText("例如：Mirage 个人 A 区进攻包")
        row.addWidget(self.name_edit, 1)
        self.save_button = QPushButton("保存道具包")
        row.addWidget(self.save_button)
        self.share = QPushButton("分享已保存的包")
        self.share.clicked.connect(self.share_pack)
        row.addWidget(self.share)
        root.addLayout(row)

        split = QSplitter(Qt.Orientation.Horizontal)
        split.setChildrenCollapsible(False)
        select_card = Card("1  选择我的道具")
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("搜索名称、起点、落点…")
        select_card.add(self.search_edit)
        buttons = QHBoxLayout()
        self.all_button = QPushButton("全选")
        self.favorite_button = QPushButton("仅选收藏")
        self.clear_button = QPushButton("清空选择")
        for button in (self.all_button, self.favorite_button, self.clear_button):
            buttons.addWidget(button)
        select_card.add_layout(buttons)
        self.lineup_list = QListWidget()
        select_card.body().addWidget(self.lineup_list, 1)
        self.selection_label = QLabel("")
        select_card.add(self.selection_label)
        self.train_button = QPushButton("练习已选道具")
        self.train_button.setObjectName("Primary")
        select_card.add(self.train_button)
        split.addWidget(select_card)

        check_card = Card("2  校验与导出")
        row = QHBoxLayout()
        self.profile_combo = QComboBox()
        self.profile_combo.addItem("完整练习包 · 保留所有选中卡片", "practice")
        self.profile_combo.addItem("精简指南 · 已验证坐标节点", "compact")
        row.addWidget(self.profile_combo, 1)
        row.addWidget(QLabel("节点预算"))
        self.budget_spin = QSpinBox()
        self.budget_spin.setRange(1, 200)
        self.budget_spin.setValue(DEFAULT_NODE_BUDGET)
        self.budget_spin.setToolTip("个人规划预算，不代表游戏所有模式的统一限制；以客户端校验为准")
        row.addWidget(self.budget_spin)
        check_card.add_layout(row)
        self.summary = QLabel("先勾选道具卡片")
        self.summary.setWordWrap(True)
        check_card.add(self.summary)
        self.budget_bar = QProgressBar()
        check_card.add(self.budget_bar)
        self.output = QPlainTextEdit()
        self.output.setReadOnly(True)
        check_card.body().addWidget(self.output, 1)
        self.export_button = QPushButton("导出练习包 JSON…")
        self.export_button.setObjectName("Primary")
        check_card.add(self.export_button)
        self.native_button = QPushButton("游戏原生 Map Guide · 待格式验证")
        self.native_button.setEnabled(False)
        self.native_button.setToolTip("需要官方离线导出的真实文件验证格式；目前不会生成可直接加载游戏的文件")
        check_card.add(self.native_button)
        self.import_button = QPushButton("查看已有指南 JSON…")
        check_card.add(self.import_button)
        split.addWidget(check_card)
        split.setSizes([520, 620])
        root.addWidget(split, 1)
        self.status = QLabel("")
        self.status.setWordWrap(True)
        root.addWidget(self.status)

        self.map_combo.currentIndexChanged.connect(self._map_changed)
        self.pack_combo.currentIndexChanged.connect(self._load_pack)
        self.new_button.clicked.connect(self._new_pack)
        self.save_button.clicked.connect(self._save_pack)
        self.lineup_list.itemChanged.connect(self.preview)
        self.search_edit.textChanged.connect(self._filter)
        self.all_button.clicked.connect(lambda: self._select("all"))
        self.favorite_button.clicked.connect(lambda: self._select("favorite"))
        self.clear_button.clicked.connect(lambda: self._select("none"))
        self.profile_combo.currentIndexChanged.connect(self.preview)
        self.budget_spin.valueChanged.connect(self.preview)
        self.name_edit.textChanged.connect(self.preview)
        self.train_button.clicked.connect(lambda: self.training_requested.emit(self.selected_ids()))
        self.export_button.clicked.connect(self._export)
        self.import_button.clicked.connect(self._import)
        available = {card.map_id for card in ctx.lineups.list_all()}
        for index in range(self.map_combo.count()):
            if self.map_combo.itemData(index) in available:
                self.map_combo.setCurrentIndex(index)
                break
        self._map_changed()

    def selected_ids(self) -> list[str]:
        return [self.lineup_list.item(i).data(Qt.ItemDataRole.UserRole)
                for i in range(self.lineup_list.count())
                if self.lineup_list.item(i).checkState() == Qt.CheckState.Checked]

    def refresh(self) -> None:
        # 在道具库中追加卡片后，保留编辑器中尚未保存的勾选变动。
        selected = set(self.selected_ids())
        previous = self.pack_combo.currentData()
        self._reload_packs()
        if previous and previous["id"] == self._pack_id:
            for row in range(1, self.pack_combo.count()):
                current = self.pack_combo.itemData(row)
                if current["id"] != self._pack_id:
                    continue
                self.pack_combo.blockSignals(True)
                self.pack_combo.setCurrentIndex(row)
                self.pack_combo.blockSignals(False)
                before = set(previous["lineup_ids"])
                after = set(current["lineup_ids"])
                selected = (selected - (before - after)) | (after - before)
                break
        self._populate_cards(selected)
        self.preview()

    def _reload_packs(self) -> None:
        self.pack_combo.blockSignals(True)
        self.pack_combo.clear()
        self.pack_combo.addItem("选择已保存的道具包…", None)
        for pack in self.service.packs():
            if pack["map_id"] == self.map_combo.currentData():
                self.pack_combo.addItem(pack["name"], pack)
        self.pack_combo.blockSignals(False)

    def _map_changed(self) -> None:
        self._reload_packs()
        self._new_pack()

    def _new_pack(self) -> None:
        self._pack_id = None
        self.pack_combo.blockSignals(True)
        self.pack_combo.setCurrentIndex(0)
        self.pack_combo.blockSignals(False)
        self.name_edit.setText(self.map_combo.currentText() + "个人道具包")
        self._populate_cards(set())
        self.preview()

    def _populate_cards(self, selected: set[str]) -> None:
        self.lineup_list.blockSignals(True)
        self.lineup_list.clear()
        for lineup in self.ctx.lineups.list_all():
            if lineup.map_id != self.map_combo.currentData():
                continue
            has_position = bool(lineup.xyz_json)
            item = QListWidgetItem(f"{lineup.name}\n{lineup.start_area or '未指定起点'} → {lineup.target_area or '未指定落点'} · {lineup.verification_label} · {'已录入坐标，待校验' if has_position else '无真实坐标'}")
            item.setData(Qt.ItemDataRole.UserRole, lineup.id)
            item.setData(Qt.ItemDataRole.UserRole + 1, lineup.favorite)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked if lineup.id in selected else Qt.CheckState.Unchecked)
            self.lineup_list.addItem(item)
        self.lineup_list.blockSignals(False)
        self._filter()

    def _filter(self) -> None:
        query = self.search_edit.text().strip().lower()
        for i in range(self.lineup_list.count()):
            item = self.lineup_list.item(i)
            item.setHidden(bool(query) and query not in item.text().lower())

    def _select(self, mode: str) -> None:
        self.lineup_list.blockSignals(True)
        for i in range(self.lineup_list.count()):
            item = self.lineup_list.item(i)
            checked = mode == "all" or (mode == "favorite" and item.data(Qt.ItemDataRole.UserRole + 1))
            item.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
        self.lineup_list.blockSignals(False)
        self.preview()

    def _load_pack(self) -> None:
        pack = self.pack_combo.currentData()
        if not pack:
            return
        self._loading = True
        self._pack_id = pack["id"]
        self.name_edit.setText(pack["name"])
        self.profile_combo.setCurrentIndex(max(0, self.profile_combo.findData(pack["profile"])))
        self.budget_spin.setValue(pack["budget"])
        self._populate_cards(set(pack["lineup_ids"]))
        self._loading = False
        missing = set(pack["lineup_ids"]) - set(self.selected_ids())
        self.status.setText(f"已恢复道具包；{len(missing)} 张卡片已删除或移至其他地图" if missing else "已恢复道具包")
        self.preview()

    def _save_pack(self) -> None:
        try:
            pack = self.service.save_pack(name=self.name_edit.text(), map_id=self.map_combo.currentData(),
                lineup_ids=self.selected_ids(), profile=self.profile_combo.currentData(),
                budget=self.budget_spin.value(), pack_id=self._pack_id)
        except AppError as exc:
            self.status.setText(exc.message)
            return
        self._pack_id = pack["id"]
        self._reload_packs()
        for row in range(1, self.pack_combo.count()):
            if self.pack_combo.itemData(row)["id"] == self._pack_id:
                self.pack_combo.setCurrentIndex(row)
                break
        self.status.setText("已保存道具包：" + pack["name"])

    def preview(self, *_args) -> None:
        if self._loading:
            return
        ids = self.selected_ids()
        self.selection_label.setText(f"已选 {len(ids)} 张 / 当前地图 {self.lineup_list.count()} 张")
        self.train_button.setEnabled(bool(ids))
        self.document = None
        self.export_button.setEnabled(False)
        budget = self.budget_spin.value()
        self.budget_bar.setRange(0, budget)
        if not ids:
            self.budget_bar.setFormat(f"0 / {budget}")
            self.summary.setText("勾选左侧卡片后显示节点占用与校验结果" if self.lineup_list.count() else "当前地图暂无卡片，请切换地图或从道具库添加")
            self.output.clear()
            self.budget_bar.setValue(0)
            return
        profile = self.profile_combo.currentData()
        try:
            doc = self.service.build(self.map_combo.currentData(), ids, profile=profile,
                                     budget=budget, name=self.name_edit.text())
        except AppError as exc:
            self.summary.setText(exc.message)
            return
        self.document = doc
        self.summary.setText(f"已选 {len(ids)} 张 · 可生成 {doc.node_count} 个坐标节点 / 预算 {budget}" + (" · 超出预算" if doc.over_budget else ""))
        self.budget_bar.setValue(min(doc.node_count, budget))
        self.budget_bar.setFormat(f"{doc.node_count} / {budget}")
        lines = [f"地图版本：{doc.map_revision or '未记录，需要人工确认'}",
                 "二维图像标记不会转换成虚构的游戏坐标。"]
        lines += doc.warnings or ["坐标校验未发现问题；仍需在离线练习中人工复核。"]
        lines += ["", "节点预览："] + [f"• {node.name}" for node in doc.nodes]
        self.output.setPlainText("\n".join(lines))
        self.export_button.setText("导出练习包 JSON…" if profile == "practice" else "导出精简指南 JSON…")
        self.export_button.setEnabled(profile == "practice" or (bool(doc.nodes) and not doc.over_budget))

    def _export(self) -> None:
        self.preview()
        if self.document is None or not self.export_button.isEnabled():
            return
        path, _ = QFileDialog.getSaveFileName(self, "导出 NadeAssist 道具包", self.document.map_name + "_pack.json", "JSON (*.json)")
        if not path:
            return
        try:
            self.service.export(self.document, Path(path))
        except (AppError, OSError) as exc:
            self.status.setText("导出失败：" + redact(str(exc)))
            return
        self.status.setText("已导出 NadeAssist JSON（不是游戏原生文件）：" + Path(path).name)

    def _import(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "查看 NadeAssist 指南", "", "JSON (*.json)")
        if not path:
            return
        try:
            doc = GuideService(self.ctx).import_file(Path(path))
        except AppError as exc:
            self.status.setText(exc.message)
            return
        self.output.setPlainText(f"导入预览：{doc.map_name} · {doc.node_count} 个节点\n" + "\n".join(doc.warnings))
        self.status.setText("仅查看导入文件；导出始终使用当前勾选结果，避免导出旧预览。")

    def share_pack(self) -> None:
        from ..services.pack_exchange import PackExchange

        saved = self.pack_combo.currentData()
        if (not saved or set(saved["lineup_ids"]) != set(self.selected_ids())
                or saved["name"] != self.name_edit.text().strip()):
            self.status.setText("请先保存道具包，再导出当前选择。")
            return
        modes = ["轻量版 · 文字与二维标记", "图文版 · 附教学图片", "完整版 · 附教学图片与短片"]
        label, ok = QInputDialog.getItem(self, "分享道具包", "仅分享已完成的卡片，不含地图底图和原始视频。", modes, 1, False)
        if not ok:
            return
        mode = ("text", "images", "full")[modes.index(label)]
        if mode != "text" and QMessageBox.question(
                self, "确认再分发权", "仅纳入来源已授权的媒体。你是否拥有这些图片和短片的再分发权？"
                "\n若仅有个人学习权限，请取消后改用轻量版。",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return
        author, ok = QInputDialog.getText(self, "作者署名", "作者昵称（可留空）")
        if not ok:
            return
        path, _ = QFileDialog.getSaveFileName(self, "另存为新分享包", "分享.nadepack", "分享包 (*.nadepack)")
        if not path:
            return
        try:
            count = PackExchange(self.ctx).export(Path(path), saved["id"], mode,
                allow_redistribution=mode != "text", author=author)
            self.status.setText(f"已导出 {len(saved['lineup_ids'])} 张卡片和 {count} 个媒体文件。未授权素材未打包。")
        except AppError as exc:
            self.status.setText(exc.message)

    def receive_pack(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "导入分享包", "", "分享包 (*.nadepack)")
        if path:
            self.import_path(Path(path))

    def import_path(self, path: Path) -> None:
        from ..services.pack_exchange import PackExchange

        exchange = PackExchange(self.ctx)
        try:
            plan = exchange.preview(path)
            doc = plan["doc"]
            actions = list(plan["actions"].values())
            text = (f"{doc['name']}   ·   第 {doc['version']} 版\n"
                    f"{doc['author'] or '未署名'}   ·   {self.ctx.maps.get(plan['mid']).display_name}"
                    f"   ·   {len(plan['names'])} 个媒体文件\n\n"
                    f"新增 {actions.count('new')}    重复 {actions.count('same')}    "
                    f"更新 {actions.count('update')}    保留本地 {actions.count('keep')}\n\n"
                    "请只导入可信来源。确认后将保存到本地道具库，已配对的手机也可查询。"
                    "本地改动及收藏保留，旧版与冲突跳过。")
            if QMessageBox.question(self, "确认导入分享包", text,
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
                return
            pack = exchange.apply(path, plan["signature"])
            self.pack_imported.emit(pack)
            self.status.setText("分享包已入库，可返回道具库查看。")
        except AppError as exc:
            self.status.setText(exc.message)
            QMessageBox.warning(self, "未导入分享包", exc.message)
