"""详情页同点位预览和批量选择共用按需加载的卡片封面。"""
from __future__ import annotations

from PySide6.QtCore import Qt, QRect, QSize, QPersistentModelIndex, Signal
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QHBoxLayout, QLabel, QLineEdit,
    QListWidget, QListWidgetItem, QPushButton, QStyledItemDelegate, QVBoxLayout, QWidget,
)

from ...domain.models import Lineup
from .card_covers import CardCovers, DATA

USER = Qt.ItemDataRole.UserRole
ALIGN = Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft


class _PreviewDelegate(QStyledItemDelegate):
    def sizeHint(self, option, index) -> QSize:
        view = self.parent()
        if view.batch:
            return QSize(220, 88)
        width = max(145, min(260, view.viewport().width() // 3))
        return QSize(width, (width - 12) * 9 // 16 + 34)

    def paint(self, painter: QPainter, option, index) -> None:
        view = self.parent()
        data = index.data(DATA)
        if not data:
            return
        if data.get("cover_state") == "new":
            view.cover_requested.emit(QPersistentModelIndex(index))
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        row = option.rect.adjusted(1, 4, -8, -4)
        active = index.data(USER) in view.marked
        accent = QColor("#48adff")
        text = QColor("#eef5ff")
        if view.batch:
            painter.setPen(QPen(QColor("#285585" if active else "#273748"), 1))
            painter.setBrush(QColor("#142943" if active else "#101923"))
            painter.drawRoundedRect(row, 8, 8)
            box = QRect(row.x()+14, row.center().y()-9, 18, 18)
            painter.setPen(QPen(accent if active else QColor("#889db2"), 1))
            painter.setBrush(QColor("#137fea" if active else "#121c27"))
            painter.drawRoundedRect(box, 4, 4)
            if active:
                painter.setPen(QPen(text, 2))
                painter.drawLine(box.x()+4, box.y()+9, box.x()+8, box.y()+13)
                painter.drawLine(box.x()+8, box.y()+13, box.x()+15, box.y()+5)
            thumb = QRect(row.x()+46, row.y()+9, 110, 62)
            caption = row.adjusted(172, 12, -8, -42)
        else:
            thumb = row.adjusted(2, 0, -2, -26)
            caption = QRect(thumb.left(), thumb.bottom()+3, thumb.width(), 24)
        path = QPainterPath()
        path.addRoundedRect(thumb, 6, 6)
        painter.save()
        painter.setClipPath(path)
        pix = data.get("thumb")
        if pix and not pix.isNull():
            scaled = pix.scaled(thumb.size(), Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                                Qt.TransformationMode.SmoothTransformation)
            painter.drawPixmap(thumb.center()-scaled.rect().center(), scaled)
        else:
            painter.fillRect(thumb, QColor("#203348"))
            painter.setPen(QColor("#a5bdd5"))
            painter.drawText(thumb, Qt.AlignmentFlag.AlignCenter, data["kind"])
        if data.get("duration"):
            badge = QRect(thumb.right()-48, thumb.bottom()-23, 45, 20)
            painter.fillRect(badge, QColor(0, 0, 0, 180))
            painter.setPen(text)
            painter.drawText(badge, Qt.AlignmentFlag.AlignCenter, data["duration"])
        painter.restore()
        if active and not view.batch:
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(accent, 2))
            painter.drawPath(path)
        painter.setPen(accent if active and not view.batch else text)
        fm = painter.fontMetrics()
        painter.drawText(caption, ALIGN, fm.elidedText(data["title"], Qt.TextElideMode.ElideRight, caption.width()))
        if view.batch:
            painter.setPen(QColor("#9db1c6"))
            painter.drawText(caption.translated(0, 26), ALIGN,
                             fm.elidedText(data["meta"], Qt.TextElideMode.ElideRight, caption.width()))
        painter.restore()


class PositionCards(QListWidget):
    cover_requested = Signal(QPersistentModelIndex)
    changed = Signal()
    chosen = Signal(str)

    def __init__(self, ctx, loader, *, batch: bool = False) -> None:
        super().__init__()
        self.batch = batch
        self.marked: set[str] = set()
        self.covers = CardCovers(ctx, self, loader)
        self.setItemDelegate(_PreviewDelegate(self))
        self.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.setStyleSheet("QListWidget {border:0; background:transparent; outline:0;}")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        if not batch:
            self.setFlow(QListWidget.Flow.LeftToRight)
            self.setWrapping(False)
            self.setResizeMode(QListWidget.ResizeMode.Adjust)
            self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.itemClicked.connect(self._choose)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if not self.batch:
            self.setFixedHeight(self.itemDelegate().sizeHint(None, None).height() + 14)

    def keyPressEvent(self, event) -> None:
        if event.key() in (Qt.Key.Key_Space, Qt.Key.Key_Return) and self.currentItem():
            self._choose(self.currentItem())
        else:
            super().keyPressEvent(event)

    def _choose(self, item: QListWidgetItem) -> None:
        lid = item.data(USER)
        if self.batch:
            self.marked.symmetric_difference_update({lid})
            self.viewport().update()
            self.changed.emit()
        else:
            self.chosen.emit(lid)

    def populate(self, cards: list[Lineup], labels: dict[str, str], current: str = "") -> None:
        self.clear()
        self.marked = {current} if current else set()
        for card in cards:
            item = QListWidgetItem()
            item.setData(USER, card.id)
            item.setData(DATA, dict(title=card.name, meta=labels.get(card.id, ""),
                                    kind=card.grenade_type.label, cover_state="new"))
            item.setToolTip(card.name)
            item.setData(Qt.ItemDataRole.AccessibleTextRole, card.name)
            self.addItem(item)
            if card.id == current:
                self.setCurrentItem(item)
        self.scrollToTop()
        self.horizontalScrollBar().setValue(0)


class BatchPanel(QWidget):
    def __init__(self, ctx, loader) -> None:
        super().__init__()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 0, 0, 0)
        layout.setSpacing(12)
        title = QHBoxLayout()
        heading = QLabel("选择关联卡片")
        heading.setStyleSheet("font-size:20px; font-weight:700")
        title.addWidget(heading)
        title.addStretch()
        self.ready = False
        self.count = QLabel()
        self.count.setStyleSheet("color:#48adff")
        title.addWidget(self.count)
        layout.addLayout(title)
        self.info = QLabel()
        self.info.setObjectName("Hint")
        self.info.setWordWrap(True)
        layout.addWidget(self.info)
        self.search = QLineEdit()
        self.search.setPlaceholderText("搜索道具名称或点位")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._filter)
        layout.addWidget(self.search)
        self.cards = PositionCards(ctx, loader, batch=True)
        self.cards.changed.connect(self.update_count)
        layout.addWidget(self.cards, 1)
        self.empty = QLabel("没有可关联的卡片")
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty.setObjectName("Hint")
        self.empty.setWordWrap(True)
        layout.addWidget(self.empty, 1)
        actions = QHBoxLayout()
        self.follow = QCheckBox("继续分配落点")
        actions.addWidget(self.follow)
        actions.addStretch()
        self.cancel = QPushButton("取消")
        self.apply = QPushButton()
        self.apply.setObjectName("Primary")
        actions.addWidget(self.cancel)
        actions.addWidget(self.apply)
        layout.addLayout(actions)
        self.mode = QComboBox()
        for label, value in (("批量分配起点", "start"), ("批量分配落点", "target"), ("批量分配起落点", "both")):
            self.mode.addItem(label, value)

    def reset(self, cards: list[Lineup], labels: dict[str, str]) -> None:
        self.cards.populate(cards, labels)
        self.search.clear()
        self.follow.setChecked(False)
        self.follow.setVisible(self.mode.currentData() == "start")
        self._filter("")

    def _filter(self, text: str) -> None:
        visible = 0
        for i in range(self.cards.count()):
            item = self.cards.item(i)
            data = item.data(DATA)
            show = text.strip().casefold() in (data["title"] + data["meta"]).casefold()
            item.setHidden(not show)
            visible += int(show)
        self.empty.setText("没有匹配的卡片" if self.cards.count() else "这张地图没有缺少所选位置的其他卡片。\n如需调整已有位置，请打开对应卡片单独修改。")
        self.empty.setVisible(not visible)
        self.cards.setVisible(bool(visible))
        self.update_count()

    def update_count(self) -> None:
        count = len(self.cards.marked)
        hidden = sum(self.cards.item(i).isHidden() and self.cards.item(i).data(USER) in self.cards.marked
                     for i in range(self.cards.count()))
        self.count.setText(f"已选 {count} 条" + (f"（含隐藏的 {hidden} 条）" if hidden else ""))
        self.apply.setEnabled(bool(count) and self.ready)
        self.apply.setText(f"应用到 {count} 张卡片" if count else "请选择卡片")
