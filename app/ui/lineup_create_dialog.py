"""直接创建「图文道具」：不依赖视频，导入本地教学图片 + 填字段即可入库。

用途：用户手里只有截图/外部教程图片时，不必先准备视频；也用于把已有图片
补进道具库。视频道具仍走素材工作台。
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ..context import AppContext
from ..domain.enums import GrenadeType, MediaRole, Platform, RightsStatus, Side, ThrowMethod
from ..domain.errors import AppError
from ..domain.models import LineupMedia, Source
from ..services.lineup_service import LineupService, WorkbenchInput
from ..services.import_service import MediaImportService
from ..storage.db import utc_now
from . import theme

ROLE_ORDER = (MediaRole.STAND, MediaRole.AIM, MediaRole.THROW, MediaRole.RESULT)


class ImageOnlyLineupDialog(QDialog):
    def __init__(self, ctx: AppContext, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self.lineups = LineupService(ctx)
        self.lineup_id: str | None = None
        self._images: list[tuple[Path, MediaRole]] = []
        self.setWindowTitle("新建图文道具")
        self.resize(720, 640)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(10)
        hint = QLabel(
            "没有视频也能建卡片：导入站位/瞄准/出手/落点截图并填写信息即可。"
            "图片会复制进本地资产库，原始文件不改动。"
        )
        hint.setObjectName("Hint")
        hint.setWordWrap(True)
        layout.addWidget(hint)

        form = QFormLayout()
        form.setVerticalSpacing(8)
        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText("例如：米垃圾 窗口烟")
        form.addRow("名称", self.name_edit)
        self.aliases_edit = QLineEdit()
        self.aliases_edit.setPlaceholderText("逗号分隔，可留空")
        form.addRow("别名", self.aliases_edit)
        self.map_combo = QComboBox()
        for map_info in self.ctx.maps.list_maps():
            self.map_combo.addItem(map_info.display_name, map_info.id)
        self.map_combo.currentIndexChanged.connect(self._reload_areas)
        form.addRow("地图", self.map_combo)
        row = QHBoxLayout()
        self.side_combo = QComboBox()
        self.side_combo.addItem("匪", Side.T.value)
        self.side_combo.addItem("警", Side.CT.value)
        self.type_combo = QComboBox()
        for grenade in GrenadeType:
            self.type_combo.addItem(grenade.label, grenade.value)
        row.addWidget(self.side_combo)
        row.addWidget(self.type_combo)
        holder = QWidget()
        holder.setLayout(row)
        form.addRow("阵营/类型", holder)
        area_row = QHBoxLayout()
        self.start_combo = QComboBox()
        self.target_combo = QComboBox()
        area_row.addWidget(self.start_combo)
        area_row.addWidget(QLabel("→"))
        area_row.addWidget(self.target_combo)
        area_holder = QWidget()
        area_holder.setLayout(area_row)
        form.addRow("起点→落点", area_holder)
        self.throw_combo = QComboBox()
        for method in ThrowMethod:
            self.throw_combo.addItem(method.label, method.value)
        form.addRow("投掷方式", self.throw_combo)
        self.instructions_edit = QPlainTextEdit()
        self.instructions_edit.setPlaceholderText("站位参照、准星地标、按键顺序…")
        self.instructions_edit.setMinimumHeight(90)
        form.addRow("操作说明", self.instructions_edit)
        self.tags_edit = QLineEdit()
        self.tags_edit.setPlaceholderText("逗号分隔，可留空")
        form.addRow("标签", self.tags_edit)
        layout.addLayout(form)

        layout.addWidget(QLabel("教学图片"))
        self.image_list = QListWidget()
        self.image_list.setMaximumHeight(130)
        layout.addWidget(self.image_list)
        buttons = QHBoxLayout()
        add = QPushButton("添加图片…")
        add.clicked.connect(self._add_images)
        remove = QPushButton("移除选中")
        remove.clicked.connect(self._remove_image)
        buttons.addWidget(add)
        buttons.addWidget(remove)
        buttons.addStretch(1)
        layout.addLayout(buttons)

        dialog_buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        dialog_buttons.button(QDialogButtonBox.StandardButton.Save).setText("保存到道具库")
        dialog_buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        dialog_buttons.accepted.connect(self._save)
        dialog_buttons.rejected.connect(self.reject)
        layout.addWidget(dialog_buttons)

        self._reload_areas()

    # ------------------------------------------------------------------ 图片
    def _add_images(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(
            self, "选择教学图片", "", "图片 (*.png *.jpg *.jpeg *.webp *.bmp)"
        )
        for raw in paths:
            role = ROLE_ORDER[min(len(self._images), len(ROLE_ORDER) - 1)]
            path = Path(raw)
            self._images.append((path, role))
            item = QListWidgetItem(f"{role.label}图 · {path.name}")
            thumb = QPixmap(str(path))
            if not thumb.isNull():
                item.setIcon(thumb.scaled(96, 54, Qt.AspectRatioMode.KeepAspectRatio))
            item.setData(Qt.ItemDataRole.UserRole, len(self._images) - 1)
            self.image_list.addItem(item)

    def _remove_image(self) -> None:
        row = self.image_list.currentRow()
        if row < 0:
            return
        index = self.image_list.item(row).data(Qt.ItemDataRole.UserRole)
        self.image_list.takeItem(row)
        if isinstance(index, int) and 0 <= index < len(self._images):
            self._images.pop(index)
        # 重新编号
        for row in range(self.image_list.count()):
            item = self.image_list.item(row)
            item.setData(Qt.ItemDataRole.UserRole, row)

    # ------------------------------------------------------------------ 其他
    def _reload_areas(self) -> None:
        map_id = self.map_combo.currentData()
        for combo in (self.start_combo, self.target_combo):
            combo.clear()
            combo.addItem("（未指定）", None)
        if not map_id:
            return
        for area in self.ctx.maps.areas(map_id):
            self.start_combo.addItem(area.label, area.id)
            self.target_combo.addItem(area.label, area.id)

    def _save(self) -> None:
        if not self.name_edit.text().strip():
            QMessageBox.information(self, "缺少名称", "请填写道具名称")
            return
        if not self._images:
            QMessageBox.information(self, "缺少图片", "至少添加一张教学图片")
            return
        try:
            media: list[LineupMedia] = []
            imports = MediaImportService(self.ctx)
            for path, role in self._images:
                asset = imports.import_picture(path)
                media.append(LineupMedia(asset_id=asset.id, role=role, display_order=0))
            source = self.ctx.sources.create(
                Source(
                    id="",
                    platform=Platform.LOCAL,
                    title=f"{self.name_edit.text().strip()}（本地图片）",
                    rights_status=RightsStatus.AUTHORIZED,
                    rights_note="用户本地导入的教学图片",
                    imported_at=utc_now(),
                )
            )
            data = WorkbenchInput(
                map_id=self.map_combo.currentData(),
                name=self.name_edit.text().strip(),
                grenade_type=GrenadeType.parse(self.type_combo.currentData(), GrenadeType.SMOKE),
                side=Side.parse(self.side_combo.currentData(), Side.T),
                throw_method=ThrowMethod.parse(self.throw_combo.currentData(), ThrowMethod.UNKNOWN),
                instructions=self.instructions_edit.toPlainText().strip(),
                start_area_id=self.start_combo.currentData(),
                target_area_id=self.target_combo.currentData(),
                source_asset_id=None,
                segments=[],
                media=media,
                tags=[t.strip() for t in self.tags_edit.text().split(",") if t.strip()],
                aliases=self.aliases_edit.text().strip(),
            )
            # 图文道具没有视频资产：直接用来源 id 落库
            lineup_id = self.lineups.create_image_only(data, source.id)
            self.lineups.publish(lineup_id)
            self.lineup_id = lineup_id
        except AppError as exc:
            QMessageBox.warning(self, "保存失败", str(exc))
            return
        self.accept()
