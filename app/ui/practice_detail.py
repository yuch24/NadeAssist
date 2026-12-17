"""地图进度、最近五次结果和可直接操作的练习清单。"""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, QRectF, Signal, QSignalBlocker
from PySide6.QtGui import QPainter, QColor, QPixmap, QLinearGradient, QPainterPath
from PySide6.QtWidgets import (
    QAbstractButton, QComboBox, QHBoxLayout, QLabel, QLineEdit, QMenu, QMessageBox,
    QPushButton, QScrollArea, QSizePolicy, QVBoxLayout, QWidget,
)

from ..domain.errors import AppError
from ..domain.models import Lineup
from ..services.map_resource_service import MapResourceService
from ..services.practice_service import PracticeService, MapPractice
from . import theme
from .practice_home import MINT, AMBER, COLORS, backdrop, label, progress
from .widgets.visuals import cover_image, draw_cover, icon


class Summary(QWidget):
    filtered = Signal(str)

    def __init__(self) -> None:
        super().__init__()
        self.setFixedHeight(152)
        self.group = None
        self.filters = {}
        for i, (name, color) in enumerate(COLORS.items()):
            button = QPushButton(self)
            button.setGeometry(16+i*123, 109, 115, 32)
            button.setCheckable(True)
            button.setCursor(Qt.PointingHandCursor)
            button.setStyleSheet(f"QPushButton{{border:none;background:transparent;color:{color};"
                                 "text-align:left;padding:4px 7px;font-size:14px;}"
                                 "QPushButton:hover,QPushButton:checked{background:#283a4f;}")
            button.clicked.connect(lambda checked, key=name: self.filtered.emit(key if checked else ""))
            self.filters[name] = button

    def load(self, group: MapPractice, maps: MapResourceService) -> None:
        self.group = group
        self.cover = cover_image(maps.manager.thumb_path(group.map_id), 1400)
        self.badge = cover_image(maps.manager.icon_path(group.map_id), 120)
        for state, button in self.filters.items():
            count = sum(group.state(c.id) == state for c in group.cards)
            button.setText(f"●  {state}  {count}")
            button.setToolTip("点击筛选，再次点击恢复全部")
        self.update()

    def paintEvent(self, event) -> None:
        if not self.group:
            return
        w = self.width()
        with QPainter(self) as p:
            p.setRenderHint(QPainter.Antialiasing)
            path = QPainterPath()
            path.addRoundedRect(QRectF(self.rect()), 11, 11)
            p.setClipPath(path)
            backdrop(p, QRectF(w*.35, 0, w*.65, self.height()), self.cover, self.badge, self.group.map_id)
            gradient = QLinearGradient(0, 0, w, 0)
            gradient.setColorAt(.36, QColor("#142030"))
            gradient.setColorAt(.51, QColor(20, 32, 48, 215))
            gradient.setColorAt(.86, QColor(20, 32, 48, 0))
            p.fillRect(self.rect(), gradient)
            total, done = len(self.group.cards), self.group.learned
            label(p, QRectF(24, 12, 180, 24), "掌握进度", 16, bold=True)
            label(p, QRectF(23, 34, 218, 50), f"{done} / {total}", 32, bold=True)
            x = 50+p.fontMetrics().horizontalAdvance(f"{done} / {total}")
            remaining = f"还差 {total-done} 个" if total > done else "全部掌握"
            label(p, QRectF(x, 40, 180, 42), remaining, 17)
            progress(p, QRectF(24, 92, max(340, w*.43), 10), self.group, True)


class PracticeRow(QAbstractButton):
    def __init__(self, card: Lineup, state: str, history: list[bool], images: list[Path]) -> None:
        super().__init__()
        self.card, self.state, self.history = card, state, history
        self.images = images
        self.thumb = QPixmap()
        self.check = icon("check", "#10202b", 14)
        self.setCursor(Qt.PointingHandCursor)
        self.setAccessibleName(card.name + "，" + state)
        self.setToolTip(card.name + " · 点击查看教学详情")
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.setFixedHeight(64)
        self.setAttribute(Qt.WA_Hover)
        self.status = QPushButton(f"●   {state}  ", self)
        self.status.setLayoutDirection(Qt.RightToLeft)
        self.status.setIcon(icon("down", COLORS[state], 14))
        self.status.setCursor(Qt.PointingHandCursor)
        self.status.setToolTip("手动调整掌握情况，不会新增成功记录")
        self.status.setStyleSheet(f"QPushButton{{color:{COLORS[state]};background:transparent;"
                                  "border:none;text-align:left;padding:4px;font-size:14px;}"
                                  "QPushButton:hover{background:#253447;}")

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.status.setGeometry(int(self.width()*.51)-4, 15, 115, 34)

    def paintEvent(self, event) -> None:
        w = self.width()
        with QPainter(self) as p:
            p.setRenderHint(QPainter.Antialiasing)
            if self.underMouse() or self.hasFocus():
                p.fillRect(self.rect(), QColor("#192538"))
            p.fillRect(0, 63, w, 1, QColor("#273243"))
            thumb = QRectF(6, 6, 103, 51)
            # 仅解码进入视口的缩略图，折叠分组不预加载原图。
            if self.images:
                for path in self.images:
                    self.thumb = cover_image(path, 228)
                    if not self.thumb.isNull():
                        break
                self.images = []
            draw_cover(p, thumb, self.thumb, 6)
            if self.thumb.isNull():
                label(p, thumb, self.card.grenade_type.label, 13, theme.TEXT_DIM, align=Qt.AlignHCenter)
            label(p, QRectF(127, 0, w*.51-138, 63), self.card.name, 16, bold=True)
            for i in range(5):
                dot = QRectF(w*.70+i*29, 22, 18, 18)
                if i >= len(self.history):
                    label(p, dot, "—", 13, theme.TEXT_FAINT, align=Qt.AlignHCenter)
                    continue
                ok = self.history[i]
                p.setBrush(QColor(MINT if ok else AMBER))
                p.setPen(Qt.NoPen)
                p.drawEllipse(dot)
                if ok:
                    self.check.paint(p, dot.toRect().adjusted(2, 2, -2, -2))
                else:
                    label(p, dot, "×", 13, "#10202b", True, Qt.AlignHCenter)
            label(p, QRectF(w-30, 0, 20, 60), "›", 28, theme.TEXT_DIM)


class PracticeDetail(QWidget):
    back = Signal()
    train = Signal(list)
    changed = Signal()

    def __init__(self, practice: PracticeService, maps: MapResourceService) -> None:
        super().__init__()
        self.practice, self.maps = practice, maps
        self.group: MapPractice | None = None
        self.state = ""
        self.rows: list[PracticeRow] = []
        self.queue: list[str] = []
        layout = QVBoxLayout(self)
        layout.setContentsMargins(5, 0, 5, 0)
        layout.setSpacing(10)
        head = QHBoxLayout()
        self.back_button = QPushButton("‹  全部地图")
        self.back_button.clicked.connect(self.back)
        head.addWidget(self.back_button)
        self.combo = QComboBox()
        self.combo.setMinimumWidth(168)
        self.combo.currentIndexChanged.connect(lambda: self.open_map(self.combo.currentData()))
        head.addWidget(self.combo)
        head.addStretch()
        self.search = QLineEdit()
        self.search.setClearButtonEnabled(True)
        self.search.addAction(icon("search", theme.TEXT_DIM), QLineEdit.LeadingPosition)
        self.search.setPlaceholderText("搜索道具")
        self.search.setFixedWidth(245)
        self.search.textChanged.connect(self._filter)
        head.addWidget(self.search)
        layout.addLayout(head)
        self.summary = Summary()
        self.summary.filtered.connect(self._choose)
        layout.addWidget(self.summary)
        controls = QHBoxLayout()
        self.heading = QLabel()
        self.heading.setObjectName("SectionTitle")
        controls.addWidget(self.heading)
        controls.addStretch()
        self.start = QPushButton("开始练习")
        self.start.setObjectName("Primary")
        self.start.setIcon(icon("start"))
        self.start.setFixedSize(136, 35)
        self.start.clicked.connect(lambda: self.train.emit(self.queue.copy()))
        controls.addWidget(self.start)
        layout.addLayout(controls)
        columns = QHBoxLayout()
        columns.setContentsMargins(0, 0, 12, 0)
        columns.setSpacing(0)
        for text, width in (("  道具", 51), ("掌握情况", 19), ("最近 5 次", 30)):
            title = QLabel(text)
            title.setObjectName("Hint")
            if width == 30:
                title.setToolTip("由左至右，从最早到最近")
            columns.addWidget(title, width)
        layout.addLayout(columns)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QScrollArea.NoFrame)
        content = QWidget()
        self.list_layout = QVBoxLayout(content)
        self.list_layout.setContentsMargins(0, 0, 0, 0)
        self.list_layout.setSpacing(0)
        self.list_layout.setAlignment(Qt.AlignTop)
        self.scroll.setWidget(content)
        layout.addWidget(self.scroll, 1)
        self.fold = QPushButton()
        self.fold.setCheckable(True)
        self.fold.setIcon(icon("verified", MINT, 16))
        self.fold.setFixedHeight(42)
        self.fold.setStyleSheet("text-align:left;padding-left:14px;color:#72dfb8;font-weight:600;")
        self.fold.toggled.connect(self._filter)
        self.empty = QLabel()
        self.empty.setAlignment(Qt.AlignCenter)
        self.empty.setMinimumHeight(70)
        self.empty.setObjectName("Hint")
        self.list_layout.addWidget(self.empty)
        self.list_layout.addWidget(self.fold)

    def open_map(self, mid: int, reset: bool = True) -> None:
        groups = self.practice.maps()
        group = next((g for g in groups if g.map_id == mid), None)
        if not group:
            self.back.emit()
            return
        self.group = group
        with QSignalBlocker(self.combo):
            self.combo.clear()
            for g in groups:
                self.combo.addItem(g.name, g.map_id)
            self.combo.setCurrentIndex(self.combo.findData(mid))
        if reset:
            self.state = ""
            with QSignalBlocker(self.search), QSignalBlocker(self.fold):
                self.search.clear()
                self.fold.setChecked(False)
            self.scroll.verticalScrollBar().setValue(0)
        self.summary.load(group, self.maps)
        for row in self.rows:
            self.list_layout.removeWidget(row)
            row.hide()
            row.deleteLater()
        self.rows.clear()
        history = self.practice.ctx.practice.recent_by_map(mid)
        images = self.practice.ctx.practice.images_by_map(mid)
        ordered = sorted(group.cards, key=lambda c: group.state(c.id) == "已掌握")
        for card in ordered:
            state = group.state(card.id)
            files = [self.practice.ctx.assets.absolute(path) for path in images.get(card.id, [])]
            row = PracticeRow(card, state, history.get(card.id, []), files)
            row.clicked.connect(lambda _, lid=card.id: self._view(lid))
            row.status.clicked.connect(lambda _, item=row: self._status_menu(item))
            row.setContextMenuPolicy(Qt.CustomContextMenu)
            row.customContextMenuRequested.connect(lambda _, item=row: self._status_menu(item))
            self.rows.append(row)
            if state == "已掌握":
                self.list_layout.addWidget(row)
            else:
                self.list_layout.insertWidget(self.list_layout.indexOf(self.fold), row)
        self._filter()

    def _choose(self, state: str) -> None:
        self.state = state
        self.scroll.verticalScrollBar().setValue(0)
        self._filter()

    def _filter(self) -> None:
        if not self.group:
            return
        for state, button in self.summary.filters.items():
            button.setChecked(self.state == state)
        query = self.search.text().strip().casefold()
        folded = not self.state and not query
        self.queue = []
        matching = 0
        for row in self.rows:
            c = row.card
            hit = (not self.state or row.state == self.state) and query in (
                f"{c.name} {c.start_area} {c.target_area} {c.grenade_type.label}").casefold()
            learned = row.state == "已掌握"
            row.setVisible(hit and (not folded or not learned or self.fold.isChecked()))
            if hit:
                matching += 1
                if not folded or not learned:
                    self.queue.append(c.id)
        done = self.group.learned
        self.fold.setVisible(folded and done > 0)
        self.fold.setText(("−" if self.fold.isChecked() else "›") + f"    已掌握   {done}")
        complete = folded and done == len(self.rows)
        self.empty.setVisible(not matching or (complete and not self.fold.isChecked()))
        self.empty.setText("这张地图已全部掌握" if complete else "没有匹配的道具")
        self.heading.setText(f"{self.state or ('待练习' if folded else '搜索结果')}   {len(self.queue)}")
        if complete:
            self.queue = [r.card.id for r in self.rows]
        review = complete or self.state == "已掌握"
        self.start.setText("再次练习" if review else "开始练习")
        self.start.setEnabled(bool(self.queue))

    def _status_menu(self, row: PracticeRow) -> None:
        menu = QMenu(self)
        learned = row.state != "已掌握"
        menu.addAction("标记已掌握" if learned else "移回待练习",
                       lambda: self.set_learned(row.card.id, learned))
        menu.addAction("单独练习", lambda: self.train.emit([row.card.id]))
        menu.aboutToHide.connect(menu.deleteLater)
        menu.popup(row.status.mapToGlobal(row.status.rect().bottomLeft()))

    def set_learned(self, lid: str, learned: bool) -> None:
        try:
            self.practice.set_learned(lid, learned)
        except AppError as exc:
            QMessageBox.warning(self, "更新失败", exc.message)
            return
        self.open_map(self.group.map_id, reset=False)
        self.changed.emit()

    def _view(self, lid: str) -> None:
        from .widgets.teaching_detail import TeachingDetailDialog

        if self.practice.ctx.lineups.get(lid) is None:
            self.open_map(self.group.map_id, reset=False)
            return
        viewer = TeachingDetailDialog(self.practice.ctx, lid, self)
        viewer.exec()
        viewer.deleteLater()
