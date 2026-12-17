"""练习首页、地图详情和单次练习队列。"""
from __future__ import annotations

import json

from PySide6.QtCore import Qt, Signal, QSignalBlocker
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QGridLayout, QHBoxLayout, QHeaderView,
    QLabel, QLineEdit, QMessageBox, QPushButton, QScrollArea, QStackedWidget,
    QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from ..context import AppContext
from ..domain.enums import MediaRole
from ..domain.errors import AppError
from ..services.practice_service import HINT_LEVELS, MAX_MASTERY, PracticeService, hint_level
from . import theme
from .practice_home import PracticeHome
from .practice_detail import PracticeDetail
from .widgets.common import Card, ImageView


class PracticePage(QWidget):
    data_changed = Signal()

    def __init__(self, ctx: AppContext, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self.practice = PracticeService(ctx)
        self._current_id: str | None = None
        self._hint_step = 0
        self._revealed: set[str] = set()
        self.queue: list[str] = []
        self.position = 0
        self.home = PracticeHome(self.practice)
        self.detail = PracticeDetail(self.practice, self.home.maps)
        self.home.opened.connect(self.open_map)
        self.home.resume.connect(self.resume)
        self.detail.back.connect(self.on_shown)
        self.detail.train.connect(self.start)
        self.detail.changed.connect(self.data_changed)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 16, 22, 12)
        self.pages = QStackedWidget()
        layout.addWidget(self.pages)
        self.pages.addWidget(self.home)
        self.pages.addWidget(self.detail)
        self.session = QWidget()
        body = QVBoxLayout(self.session)
        body.setContentsMargins(0, 0, 0, 0)
        header = QHBoxLayout()
        self.exit_session = QPushButton("‹  返回进度")
        self.exit_session.clicked.connect(self._return_to_map)
        header.addWidget(self.exit_session)
        self.counter = QLabel()
        header.addWidget(self.counter)
        header.addStretch()
        self.learned_button = QPushButton("标记已掌握")
        self.learned_button.clicked.connect(self._learned)
        header.addWidget(self.learned_button)
        body.addLayout(header)
        self.training_scroll = QScrollArea()
        self.training_scroll.setWidgetResizable(True)
        self.training_scroll.setWidget(self._build_training_tab())
        body.addWidget(self.training_scroll, 1)
        self.pages.addWidget(self.session)

    def on_shown(self) -> None:
        self.pages.setCurrentWidget(self.home)
        self.home.refresh()

    def open_map(self, mid: int) -> None:
        self.pages.setCurrentWidget(self.detail)
        self.detail.open_map(mid)

    def _return_to_map(self) -> None:
        if self.detail.group is None:
            self.on_shown()
            return
        self.pages.setCurrentWidget(self.detail)
        self.detail.open_map(self.detail.group.map_id, reset=False)

    def resume(self) -> None:
        prefs = self.home.maps
        last = prefs.get_ui("practice.last_card")
        group = next((g for g in self.practice.maps() if any(c.id == last for c in g.cards)), None)
        if not group:
            self.on_shown()
            return
        self.open_map(group.map_id)
        try:
            # 旧版仅保存最后一张卡；空数组表示新版已完成整轮。
            raw = prefs.get_ui("practice.queue")
            saved = json.loads(raw) if raw else group.pending()
        except ValueError:
            saved = []
        valid = {c.id for c in group.cards}
        ids = [lid for lid in saved if isinstance(lid, str) and lid in valid] if isinstance(saved, list) else []
        if last in ids:
            self.start(ids, last)
        elif group.pending():
            self.start(group.pending())

    def start(self, ids: list[str], current: str = "") -> None:
        if not ids:
            return
        self.queue = list(dict.fromkeys(ids))
        self.position = self.queue.index(current) if current in self.queue else 0
        self.home.maps.set_ui("practice.queue", json.dumps(self.queue))
        self.pages.setCurrentWidget(self.session)
        self._show_card()

    def _show_card(self) -> None:
        while self.position < len(self.queue):
            lid = self.queue[self.position]
            card = self.ctx.lineups.get(lid)
            if card is not None:
                self._current_id = lid
                self.home.maps.set_ui("practice.last_card", lid)
                self._hint_step = 0
                self._revealed.clear()
                self.notes_edit.clear()
                with QSignalBlocker(self.history_toggle):
                    self.history_toggle.setChecked(False)
                self.counter.setText(f"{card.map_display}    ·    {self.position+1} / {len(self.queue)}")
                self.next_card_button.setText("下一张" if self.position+1 < len(self.queue) else "结束练习")
                self._refresh_training_view()
                self.training_scroll.verticalScrollBar().setValue(0)
                return
            self.position += 1
        self.home.maps.set_ui("practice.queue", "[]")
        self._return_to_map()

    def _next_card(self) -> None:
        self.position += 1
        self._show_card()

    def _learned(self) -> None:
        if not self._current_id:
            return
        try:
            self.practice.set_learned(self._current_id, True)
        except AppError as exc:
            QMessageBox.warning(self, "更新失败", exc.message)
            return
        self.data_changed.emit()
        self._next_card()

    def _build_training_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(10)
        layout.setAlignment(Qt.AlignmentFlag.AlignTop)

        top = QHBoxLayout()
        top.addWidget(QLabel("提示档位"))
        self.hint_combo = QComboBox()
        for level in HINT_LEVELS:
            self.hint_combo.addItem(level.label, level.key)
        self.hint_combo.currentIndexChanged.connect(self._refresh_training_view)
        top.addWidget(self.hint_combo)
        next_hint = QPushButton("逐步提示")
        self.next_hint_button = next_hint
        next_hint.clicked.connect(self._next_hint)
        top.addWidget(next_hint)
        self.btn_teaching = QPushButton("查看教学")
        self.btn_teaching.clicked.connect(self._open_teaching_detail)
        top.addWidget(self.btn_teaching)
        top.addStretch(1)
        self.next_card_button = QPushButton("下一张")
        self.next_card_button.clicked.connect(self._next_card)
        top.addWidget(self.next_card_button)
        self.train_title = QLabel("未选择卡片")
        self.train_title.setObjectName("SectionTitle")
        self.train_title.setWordWrap(True)
        layout.addWidget(self.train_title)
        layout.addLayout(top)

        self.training_empty = QLabel("请返回地图选择道具。")
        self.training_empty.setWordWrap(True)
        self.training_empty.setObjectName("Hint")
        layout.addWidget(self.training_empty)
        images = QGridLayout()
        images.setSpacing(8)
        self.train_stand = ImageView("站位图（缺失）", min_height=120)
        self.train_aim = ImageView("瞄准图（缺失）", min_height=120)
        self.train_result = ImageView("落点图（缺失）", min_height=120)
        for index, (label, view) in enumerate(
            (("站位", self.train_stand), ("瞄准", self.train_aim), ("落点", self.train_result))
        ):
            holder = Card(label)
            holder.body().addWidget(view, 1)
            view.setCursor(Qt.CursorShape.PointingHandCursor)
            view.mouseDoubleClickEvent = lambda event, role=(MediaRole.STAND, MediaRole.AIM, MediaRole.RESULT)[index]: self._zoom_role(role)
            view.setMaximumHeight(270)
            holder.setMaximumHeight(330)
            images.addWidget(holder, 0, index)
        layout.addLayout(images)

        self.train_instructions = QLabel("")
        self.train_instructions.setWordWrap(True)
        self.train_instructions.setStyleSheet(f"color: {theme.TEXT}; padding: 6px;")
        layout.addWidget(self.train_instructions)

        record_row = QHBoxLayout()
        self.notes_edit = QLineEdit()
        self.notes_edit.setPlaceholderText("本次练习备注（可选）")
        self.btn_success = QPushButton("本次复现成功")
        self.btn_success.setObjectName("Primary")
        self.btn_success.clicked.connect(lambda: self._record(True))
        self.btn_fail = QPushButton("失败 / 需修正")
        self.btn_fail.clicked.connect(lambda: self._record(False))
        record_row.addWidget(self.notes_edit, 1)
        record_row.addWidget(self.btn_success)
        record_row.addWidget(self.btn_fail)
        layout.addLayout(record_row)

        self.train_status = QLabel(
            "提示：先在本地离线练习中投掷，再如实记录成功与否；程序不提供自动投掷或读取游戏数据的能力。"
        )
        self.train_status.setObjectName("Hint")
        self.train_status.setWordWrap(True)
        layout.addWidget(self.train_status)
        self.history_toggle = QPushButton("展开练习记录")
        self.history_toggle.setCheckable(True)
        self.history_toggle.toggled.connect(self._toggle_history)
        layout.addWidget(self.history_toggle)
        self.history_table = QTableWidget(0, 4)
        self.history_table.setHorizontalHeaderLabels(["练习时间", "结果", "提示", "备注"])
        self.history_table.verticalHeader().hide()
        self.history_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.history_table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.history_table.setMinimumHeight(110)
        self.history_table.setMaximumHeight(200)
        self.history_table.hide()
        layout.addWidget(self.history_table)
        layout.addStretch(1)
        return page

    def _toggle_history(self, checked: bool) -> None:
        count = self.history_table.rowCount()
        self.history_toggle.setText(f"{'收起' if checked else '展开'}练习记录 · {count} 条")
        self.history_table.setVisible(checked and bool(count))

    def _refresh_training_view(self) -> None:
        self.training_empty.setVisible(not bool(self._current_id))
        for button in (self.btn_success, self.btn_fail, self.btn_teaching, self.next_card_button):
            button.setEnabled(bool(self._current_id))
        if not self._current_id:
            self.train_title.setText("未选择卡片")
            return
        lineup = self.ctx.lineups.get(self._current_id)
        if lineup is None:
            return
        level = hint_level(self.hint_combo.currentData())
        self._revealed.update(role for role, shown in (
            ("stand", level.show_stand), ("aim", level.show_aim),
            ("result", level.show_result), ("instructions", level.show_throw_text)) if shown)
        self.train_title.setText(lineup.name)
        self._fill_image(self.train_stand, lineup, MediaRole.STAND, level.show_stand)
        self._fill_image(self.train_aim, lineup, MediaRole.AIM, level.show_aim)
        self._fill_image(self.train_result, lineup, MediaRole.RESULT, level.show_result)
        if level.show_throw_text:
            text = lineup.instructions or "（本卡片未填写投掷说明）"
        else:
            text = "（当前档位隐藏投掷说明）"
        self.train_instructions.setText(f"{lineup.throw_method.label}　·　{text}")
        stats = self.practice.stats(lineup.id)
        schedule = self.practice.schedule_for(lineup.id)
        self.learned_button.setEnabled(not schedule or schedule.mastery < MAX_MASTERY)
        self.learned_button.setText("标记已掌握" if self.learned_button.isEnabled() else "已掌握")
        info = f"历史：成功 {stats['success']}/{stats['total']}"
        if schedule:
            info += f"　·　熟练度 {schedule.mastery}　·　下次复习 {schedule.next_due[:10]}（{schedule.interval_days} 天）"
        events = self.ctx.practice.for_lineup(lineup.id, limit=20)
        self.history_table.setRowCount(len(events))
        self._toggle_history(self.history_toggle.isChecked())
        for row, event in enumerate(events):
            values = (event.practiced_at[:16].replace("T", " "), "成功" if event.success else "失败", hint_level(event.hints_used).label, event.notes)
            for column, value in enumerate(values):
                self.history_table.setItem(row, column, QTableWidgetItem(value))
        self.train_status.setText(info)

    def _fill_image(self, view: ImageView, lineup, role: MediaRole, visible: bool) -> None:
        if not visible:
            view.set_image(None)
            view.placeholder = "（当前档位隐藏）"
            view.set_image(None)
            return
        view.placeholder = f"{role.label}图（缺失）"
        for media in lineup.media_of(role):
            asset = self.ctx.assets_repo.get(media.asset_id)
            if asset is None:
                continue
            path = self.ctx.assets.absolute(asset.relative_path)
            if path.exists() and path.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp"}:
                pixmap = QPixmap(str(path))
                if not pixmap.isNull():
                    view.set_image(pixmap)
                    return
        view.set_image(None)

    def _open_teaching_detail(self) -> None:
        if not self._current_id:
            QMessageBox.information(self, "未选择卡片", "请先选择一张卡片。")
            return
        from .widgets.teaching_detail import TeachingDetailDialog

        self._revealed.update({"stand", "aim", "result", "instructions"})
        viewer = TeachingDetailDialog(self.ctx, self._current_id, self)
        viewer.exec()
        viewer.deleteLater()

    def _record(self, success: bool) -> None:
        if not self._current_id:
            QMessageBox.information(self, "未选择卡片", "请先选择一张卡片。")
            return
        try:
            self.practice.record(
                self._current_id,
                success=success,
                hints=("none" if not self._revealed else "stand_only" if self._revealed <= {"stand"} else "target_only" if self._revealed <= {"result"} else "full"),
                notes=self.notes_edit.text().strip(),
            )
        except AppError as exc:
            QMessageBox.warning(self, "记录失败", str(exc))
            return
        self.data_changed.emit()
        self._next_card()

    def _zoom_role(self, role: MediaRole) -> None:
        if not self._current_id:
            return
        from .widgets.teaching_detail import TeachingData
        from .widgets.video_dialog import ImagePreviewDialog

        lineup = self.ctx.lineups.get(self._current_id)
        if lineup:
            path = TeachingData.build(self.ctx, lineup).images.get(role.value)
            if path:
                self._revealed.add(role.value)
                ImagePreviewDialog(str(path), self).exec()

    def _next_hint(self) -> None:
        self._hint_step = (self._hint_step + 1) % 5
        if not self._current_id:
            return
        lineup = self.ctx.lineups.get(self._current_id)
        if not lineup:
            return
        self._revealed.update(("stand", "aim", "instructions", "result")[:self._hint_step])
        self._fill_image(self.train_stand, lineup, MediaRole.STAND, self._hint_step >= 1)
        self._fill_image(self.train_aim, lineup, MediaRole.AIM, self._hint_step >= 2)
        self._fill_image(self.train_result, lineup, MediaRole.RESULT, self._hint_step >= 4)
        self.train_instructions.setText(lineup.instructions if self._hint_step >= 3 else "点击逐步提示：站位 → 瞄准 → 操作 → 落点 → 隐藏")
        self.train_status.setText(f"逐步提示 {self._hint_step}/4 · 记录时按已用提示保存")
