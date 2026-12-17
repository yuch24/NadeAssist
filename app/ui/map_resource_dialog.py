"""设置 → 地图资源：下载/导入/校验/清理，以及点位词典编辑。

设计原则：
* 资源来自 CS2 游戏本体，**不随发行版分发**；个人使用缓存到本地数据目录。
* 需要用户确认的只有「从本地 CS2 提取目录导入」这一条路（发布版首选），
  公开索引下载作为个人使用的快捷方式，界面上明确标注版权归属。
* 所有操作都只影响 mapcache/，不会碰用户的道具卡片与标记。
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QThread, Qt, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtCore import QUrl
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..context import AppContext
from ..domain.errors import AppError
from ..game.map_resources import SOURCE_REPO, VALVE_NOTE
from ..game.radar_geometry import section_label
from ..services.map_resource_service import MapResourceService
from . import theme
from .widgets.common import Card

MAP_ORDER = (
    "de_train", "de_nuke", "de_overpass", "de_vertigo", "de_dust2",
    "de_inferno", "de_mirage", "de_ancient", "de_ancient_night", "de_anubis",
)


class _ResourceWorker(QThread):
    progress = Signal(float, str)
    finished_ok = Signal(list)
    failed = Signal(str)

    def __init__(self, service: MapResourceService, names: list[str], parent=None) -> None:
        super().__init__(parent)
        self.service = service
        self.names = names

    def run(self) -> None:  # pragma: no cover - 线程内执行
        try:
            results = []
            for index, name in enumerate(self.names, start=1):
                def sub(value: float, message: str, _i=index) -> None:
                    self.progress.emit((_i - 1 + value) / max(1, len(self.names)), message)

                result = self.service.ensure_map(name, progress=sub)
                results.append({"map": name, "errors": list(result.errors),
                                "downloaded": result.downloaded, "skipped": result.skipped})
            self.finished_ok.emit(results)
        except Exception as exc:  # noqa: BLE001 - 统一转成界面提示
            self.failed.emit(str(exc))


class MapResourceDialog(QDialog):
    """地图资源管理（独立对话框，避免设置页过长）。"""

    def __init__(self, ctx: AppContext, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self.service = MapResourceService(ctx)
        self.worker: _ResourceWorker | None = None
        self.setWindowTitle("地图资源管理")
        self.resize(980, 680)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(10)

        title = QLabel("地图资源")
        title.setStyleSheet("font-size: 17px; font-weight: 700;")
        layout.addWidget(title)

        notice = QLabel(
            f"雷达底图 / 图标 / 缩略图 / overview 参数来自 CS2 游戏本体，版权归 Valve Corporation；"
            f"本程序只在本地缓存供个人查看，发行版不分发。索引来源：{SOURCE_REPO}"
        )
        notice.setWordWrap(True)
        notice.setObjectName("Hint")
        layout.addWidget(notice)

        info_row = QHBoxLayout()
        self.index_label = QLabel("索引：未缓存")
        self.index_label.setObjectName("Hint")
        info_row.addWidget(self.index_label)
        info_row.addStretch(1)
        self.refresh_button = QPushButton("刷新资源索引")
        self.refresh_button.clicked.connect(self._refresh_index)
        self.download_all = QPushButton("下载缺失地图")
        self.download_all.setObjectName("Primary")
        self.download_all.clicked.connect(self._download_missing)
        self.detect_button = QPushButton("检测本机 CS2…")
        self.detect_button.clicked.connect(self._detect_cs2)
        for widget in (self.refresh_button, self.download_all, self.detect_button):
            info_row.addWidget(widget)
        layout.addLayout(info_row)

        self.table = QTableWidget(0, 7)
        self.table.setHorizontalHeaderLabels(
            ["地图", "中文名", "图标", "底图楼层", "缩略图", "版本", "标记待复核"]
        )
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        for column in range(2, 7):
            self.table.horizontalHeader().setSectionResizeMode(
                column, QHeaderView.ResizeMode.ResizeToContents
            )
        self.table.itemSelectionChanged.connect(self._update_actions)
        layout.addWidget(self.table, 1)

        actions = QHBoxLayout()
        self.btn_download = QPushButton("下载/更新选中地图")
        self.btn_download.clicked.connect(self._download_selected)
        self.btn_import = QPushButton("从本地目录导入…")
        self.btn_import.clicked.connect(self._import_local)
        self.btn_areas = QPushButton("编辑点位词典…")
        self.btn_areas.clicked.connect(self._edit_areas)
        self.btn_clear = QPushButton("清除选中地图缓存")
        self.btn_clear.clicked.connect(self._clear_selected)
        self.btn_open = QPushButton("打开缓存目录")
        self.btn_open.clicked.connect(self._open_cache)
        for widget in (
            self.btn_download,
            self.btn_import,
            self.btn_areas,
            self.btn_clear,
            self.btn_open,
        ):
            actions.addWidget(widget)
        actions.addStretch(1)
        layout.addLayout(actions)

        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.progress.setVisible(False)
        layout.addWidget(self.progress)

        self.status = QLabel("")
        self.status.setObjectName("Hint")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)

        license_box = QPlainTextEdit()
        license_box.setReadOnly(True)
        license_box.setMaximumHeight(96)
        license_box.setPlainText(self.service.license_text())
        layout.addWidget(license_box)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        close_button = buttons.button(QDialogButtonBox.StandardButton.Close)
        if close_button is not None:
            close_button.setText("关闭")
        buttons.rejected.connect(self.reject)
        buttons.accepted.connect(self.accept)
        layout.addWidget(buttons)

        self.reload()

    # ================================================================ 数据
    def reload(self) -> None:
        raw, fetched_at = self.ctx.map_res_repo.cached_index("cs2-map-icons")
        if raw:
            count = len((raw or {}).get("maps") or {})
            when = fetched_at[:19] if fetched_at else "时间未记录"
            self.index_label.setText(f"索引：{count} 张地图（缓存于 {when}）")
        else:
            self.index_label.setText("索引：未缓存（点击「刷新资源索引」从网络获取，或从本地目录导入）")
        statuses = {s.game_name: s for s in self.service.statuses()}
        maps = {m.game_name: m for m in self.service.ordered_maps()}
        ordered = [name for name in MAP_ORDER if name in maps]
        ordered += [name for name in maps if name not in ordered]
        self.table.setRowCount(len(ordered))
        for row, name in enumerate(ordered):
            map_info = maps[name]
            status = statuses.get(name)
            self.table.setItem(row, 0, QTableWidgetItem(name))
            item = QTableWidgetItem(map_info.display_name)
            item.setData(Qt.ItemDataRole.UserRole, map_info.id)
            self.table.setItem(row, 1, item)
            icon_text = "有" if status and status.icon else "—"
            sections = "、".join(
                section_label(sec, name) for sec in (status.radar_sections if status else ())
            ) or "—"
            self.table.setItem(row, 2, QTableWidgetItem(icon_text))
            self.table.setItem(row, 3, QTableWidgetItem(sections))
            self.table.setItem(row, 4, QTableWidgetItem("有" if status and status.thumb else "—"))
            self.table.setItem(row, 5, QTableWidgetItem(status.version if status else ""))
            stale = status.stale_marks if status else 0
            stale_item = QTableWidgetItem(str(stale) if stale else "")
            if stale:
                stale_item.setForeground(Qt.GlobalColor.yellow)
            self.table.setItem(row, 6, stale_item)
            for column in (2, 4):
                cell = self.table.item(row, column)
                if cell is not None:
                    cell.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self.table.setRowHeight(row, 28)
        if self.table.rowCount() and self.table.currentRow() < 0:
            self.table.selectRow(0)
        self._update_actions()
        ready = sum(1 for s in statuses.values() if s.complete)
        self.status.setText(f"已就绪 {ready}/{len(maps)} 张地图。缓存目录：{self.service.manager.cache_root}")

    def _selected_map(self) -> tuple[str, int] | None:
        rows = self.table.selectionModel().selectedRows() if self.table.selectionModel() else []
        if not rows:
            return None
        row = rows[0].row()
        name_item = self.table.item(row, 0)
        id_item = self.table.item(row, 1)
        if name_item is None or id_item is None:
            return None
        return name_item.text(), int(id_item.data(Qt.ItemDataRole.UserRole) or 0)

    def _update_actions(self) -> None:
        selected = self._selected_map() is not None
        for button in (self.btn_download, self.btn_import, self.btn_clear, self.btn_areas):
            button.setEnabled(selected)

    # ================================================================ 动作
    def _refresh_index(self) -> None:
        try:
            count, fetched_at = self.service.refresh_index()
        except AppError as exc:
            QMessageBox.warning(self, "刷新失败", str(exc))
            return
        self.status.setText(f"索引已更新：{count} 张地图（{fetched_at[:19]}）")
        self.reload()

    def _download_missing(self) -> None:
        names = [s.game_name for s in self.service.statuses() if not s.complete]
        if not names:
            QMessageBox.information(self, "无需下载", "所有地图资源都已就绪。")
            return
        self._start_download(names)

    def _download_selected(self) -> None:
        selected = self._selected_map()
        if selected is None:
            return
        self._start_download([selected[0]], force=True)

    def _start_download(self, names: list[str], *, force: bool = False) -> None:
        if self.worker is not None and self.worker.isRunning():
            return
        try:
            if not self.ctx.map_res_repo.cached_index("cs2-map-icons")[0]:
                self.service.refresh_index()
        except AppError as exc:
            QMessageBox.warning(
                self,
                "没有资源索引",
                f"无法获取索引：{exc}\n\n可以改用「从本地目录导入」。",
            )
            return
        self.progress.setVisible(True)
        self.progress.setValue(0)
        self.download_all.setEnabled(False)
        self.refresh_button.setEnabled(False)
        self.worker = _ResourceWorker(self.service, names, self)
        self.worker.progress.connect(self._on_progress)
        self.worker.finished_ok.connect(self._on_finished)
        self.worker.failed.connect(self._on_failed)
        self.worker.start()

    def _on_progress(self, value: float, message: str) -> None:
        self.progress.setValue(int(max(0.0, min(1.0, value)) * 100))
        self.status.setText(message)

    def _on_finished(self, results: list) -> None:
        self.progress.setVisible(False)
        self.download_all.setEnabled(True)
        self.refresh_button.setEnabled(True)
        self.worker = None
        errors = [f"{r['map']}: {e}" for r in results for e in r.get("errors", [])]
        self.reload()
        if errors:
            QMessageBox.warning(
                self,
                "部分资源未完成",
                "以下资源下载失败（可能是网络或索引变动）：\n\n" + "\n".join(errors[:12]),
            )
        else:
            self.status.setText("下载完成，地图资源已就绪（可离线浏览）。")

    def _on_failed(self, message: str) -> None:
        self.progress.setVisible(False)
        self.download_all.setEnabled(True)
        self.refresh_button.setEnabled(True)
        self.worker = None
        QMessageBox.warning(self, "下载失败", message)

    def _import_local(self) -> None:
        selected = self._selected_map()
        if selected is None:
            return
        directory = QFileDialog.getExistingDirectory(self, "选择已提取的地图资源目录")
        if not directory:
            return
        note, ok = QInputDialog.getText(
            self,
            "来源与许可",
            "请说明资源来源（例如：本人从本机 CS2 用 ValveResourceFormat 提取）：",
        )
        if not ok or not note.strip():
            return
        try:
            result = self.service.import_local(selected[0], Path(directory), note=note)
        except AppError as exc:
            QMessageBox.warning(self, "导入失败", str(exc))
            return
        self.reload()
        QMessageBox.information(
            self,
            "已导入",
            f"{selected[0]}：导入 {result.downloaded} 个文件\n楼层：{', '.join(result.sections) or '—'}",
        )

    def _clear_selected(self) -> None:
        selected = self._selected_map()
        if selected is None:
            return
        name, map_id = selected
        if QMessageBox.question(
            self,
            "清除缓存",
            f"将删除 {name} 的本地缓存文件（道具卡片与标记不受影响）。继续？",
        ) != QMessageBox.StandardButton.Yes:
            return
        removed = self.service.clear(map_id)
        self.reload()
        self.status.setText(f"已删除 {removed} 个缓存文件。")

    def _open_cache(self) -> None:
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.service.manager.cache_root)))

    def _detect_cs2(self) -> None:
        dirs = self.service.bootstrap_state().cs2_dirs
        if not dirs:
            QMessageBox.information(
                self,
                "未找到 CS2",
                "没有在常见 Steam 库位置找到 CS2。\n可以在「设置 → 游戏集成」里手动填写目录。",
            )
            return
        hint = self.ctx.map_resources.local_extraction_hint(dirs[0])
        QMessageBox.information(self, "检测到 CS2", hint)

    def _edit_areas(self) -> None:
        selected = self._selected_map()
        if selected is None:
            return
        AreaDictionaryDialog(self.ctx, selected[1], self).exec()


class AreaDictionaryDialog(QDialog):
    """点位词典：区域名与中英文别名的增删改。"""

    def __init__(self, ctx: AppContext, map_id: int, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self.map_id = map_id
        self.service = MapResourceService(ctx)
        map_info = ctx.maps.get(map_id)
        self.setWindowTitle(f"点位词典 · {map_info.display_name if map_info else map_id}")
        self.resize(640, 520)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(8)
        hint = QLabel("区域名用于筛选与地图标注；别名（逗号分隔）用于中文/英文检索。")
        hint.setObjectName("Hint")
        hint.setWordWrap(True)
        layout.addWidget(hint)

        self.table = QTableWidget(0, 2)
        self.table.setHorizontalHeaderLabels(["区域名", "别名"])
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        layout.addWidget(self.table, 1)

        row = QHBoxLayout()
        add = QPushButton("新增区域")
        add.clicked.connect(self._add)
        edit = QPushButton("编辑选中")
        edit.clicked.connect(self._edit)
        delete = QPushButton("删除选中")
        delete.clicked.connect(self._delete)
        row.addWidget(add)
        row.addWidget(edit)
        row.addWidget(delete)
        row.addStretch(1)
        layout.addLayout(row)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        close_button = buttons.button(QDialogButtonBox.StandardButton.Close)
        if close_button is not None:
            close_button.setText("关闭")
        buttons.rejected.connect(self.reject)
        buttons.accepted.connect(self.accept)
        layout.addWidget(buttons)
        self.reload()

    def reload(self) -> None:
        areas = self.service.areas(self.map_id)
        self.table.setRowCount(len(areas))
        for row, area in enumerate(areas):
            name_item = QTableWidgetItem(area.label)
            name_item.setData(Qt.ItemDataRole.UserRole, area.id)
            self.table.setItem(row, 0, name_item)
            self.table.setItem(row, 1, QTableWidgetItem(area.aliases))
            self.table.setRowHeight(row, 26)

    def _selected(self):
        rows = self.table.selectionModel().selectedRows() if self.table.selectionModel() else []
        if not rows:
            return None
        row = rows[0].row()
        item = self.table.item(row, 0)
        if item is None:
            return None
        return int(item.data(Qt.ItemDataRole.UserRole) or 0), item.text()

    def _add(self) -> None:
        label, ok = QInputDialog.getText(self, "新增区域", "区域名：")
        if not ok or not label.strip():
            return
        aliases, ok = QInputDialog.getText(self, "新增区域", "别名（逗号分隔，可留空）：")
        if not ok:
            aliases = ""
        try:
            self.service.add_area(self.map_id, label, aliases)
        except AppError as exc:
            QMessageBox.warning(self, "保存失败", str(exc))
            return
        self.reload()

    def _edit(self) -> None:
        selected = self._selected()
        if selected is None:
            return
        area_id, label = selected
        new_label, ok = QInputDialog.getText(self, "重命名区域", "区域名：", text=label)
        if not ok or not new_label.strip():
            return
        area = self.ctx.maps.area(area_id)
        aliases, ok = QInputDialog.getText(
            self, "别名", "别名（逗号分隔）：", text=area.aliases if area else ""
        )
        if not ok:
            return
        try:
            if new_label.strip() != label:
                self.service.rename_area(area_id, new_label)
            self.service.update_area_aliases(area_id, aliases)
        except AppError as exc:
            QMessageBox.warning(self, "保存失败", str(exc))
            return
        self.reload()

    def _delete(self) -> None:
        selected = self._selected()
        if selected is None:
            return
        area_id, label = selected
        if QMessageBox.question(self, "删除区域", f"删除「{label}」？引用它的道具不会被删除。") != QMessageBox.StandardButton.Yes:
            return
        self.service.delete_area(area_id)
        self.reload()
