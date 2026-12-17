"""道具库地图封面与卡片绘制，不访问数据库。"""
from __future__ import annotations

from PySide6.QtCore import QRectF, QSize, Qt, Signal, QPersistentModelIndex
from PySide6.QtGui import QIcon, QColor, QPainter, QPixmap, QPen, QLinearGradient
from PySide6.QtWidgets import QStyledItemDelegate, QStyle, QToolButton, QListWidget
from .. import theme
from .visuals import draw_cover, icon


VIEW_CARD = "card"
VIEW_COMPACT = "compact"


# ---------------------------------------------------------------------------
# 列表绘制
# ---------------------------------------------------------------------------
class LineupDelegate(QStyledItemDelegate):
    """卡片视图 / 紧凑列表视图共用一个委托，避免两套列表状态不同步。"""

    CARD_HEIGHT = 128
    COMPACT_HEIGHT = 38

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.mode = VIEW_CARD
        self.icons = {
            "star": icon("star", theme.TEXT, 23),
            "star_on": icon("star_on", "#ffc14e", 23),
            "verified": icon("verified", "#57d69c", 17),
            "clock": icon("clock", theme.WARN, 17),
            **{key: icon(key, theme.TEXT_DIM, 18) for key in ("cloud", "sun", "grid")},
        }

    def set_mode(self, mode: str) -> None:
        self.mode = mode

    def sizeHint(self, option, index) -> QSize:  # noqa: N802 - Qt 覆写
        data = index.data(Qt.ItemDataRole.UserRole + 1) or {}
        if data.get("group"):
            return QSize(240, 34)
        if self.mode == VIEW_CARD and self.parent().gridSize().isValid():
            return self.parent().gridSize()
        height = self.CARD_HEIGHT if self.mode == VIEW_CARD else self.COMPACT_HEIGHT
        return QSize(240, height)

    def paint(self, painter: QPainter, option, index) -> None:  # noqa: N802 - Qt 覆写
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        rect = QRectF(option.rect).adjusted(3, 3, -3, -3)
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        hovered = bool(option.state & QStyle.StateFlag.State_MouseOver)

        if selected:
            background = QColor(theme.SELECTED)
            border = QColor(theme.ACCENT)
        elif hovered:
            background = QColor(theme.PANEL_HI)
            border = QColor(theme.BORDER)
        else:
            background = QColor(theme.PANEL)
            border = QColor(theme.BORDER)
        painter.setPen(QPen(border, 2 if selected else 1))
        painter.setBrush(background)
        painter.drawRoundedRect(rect, 7, 7)

        data = index.data(Qt.ItemDataRole.UserRole + 1) or {}
        if data.get("group"):
            painter.setPen(QPen(QColor(theme.BORDER), 1))
            painter.setBrush(QColor(theme.PANEL))
            painter.drawRoundedRect(rect, 5, 5)
            font = painter.font()
            font.setPointSize(9)
            font.setBold(True)
            painter.setFont(font)
            painter.setPen(QColor(theme.TEXT_DIM))
            painter.drawText(
                QRectF(rect.left() + 10, rect.top(), rect.width() - 20, rect.height()),
                int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                data.get("title", ""),
            )
            painter.restore()
            return
        title = data.get("title", "")
        meta = data.get("meta", "")
        route = data.get("route", "")
        status = data.get("status", "")
        star = ("★ " if data.get("favorite") else "")
        verified = bool(data.get("verified"))
        text_color = QColor("#ffffff" if selected else theme.TEXT)
        dim_color = QColor("#dbe7ff" if selected else theme.TEXT_DIM)
        faint = QColor("#c9d8ef" if selected else theme.TEXT_FAINT)

        if self.mode == VIEW_CARD:
            if data.get("cover_state") == "new":
                self.parent().cover_requested.emit(QPersistentModelIndex(index))
            self.icons["star_on" if data.get("favorite") else "star"].paint(
                painter, int(rect.right()-37), int(rect.top()+13), 23, 23)
            tw = min(214, rect.width() * .375)
            th = min(rect.height()-12, tw * 9/16)
            thumb = QRectF(rect.left()+7, rect.center().y()-th/2, tw, th)
            pix = data.get("thumb")
            font = painter.font()
            font.setPixelSize(13)
            painter.setFont(font)
            if isinstance(pix, QPixmap) and not pix.isNull():
                draw_cover(painter, thumb, pix, 7)
            else:
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QColor(theme.BG_ALT))
                painter.drawRoundedRect(thumb, 7, 7)
                painter.setPen(faint)
                caption = "正在加载…" if data.get("cover_state") in {"loading", "new"} else "暂无封面"
                painter.drawText(thumb, Qt.AlignmentFlag.AlignCenter, caption)
            duration = data.get("duration")
            if duration:
                font.setBold(True)
                painter.setFont(font)
                width = painter.fontMetrics().horizontalAdvance(duration) + 12
                box = QRectF(thumb.right()-width-4, thumb.bottom()-25, width, 21)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QColor(0, 0, 0, 205))
                painter.drawRoundedRect(box, 4, 4)
                painter.setPen(QColor("white"))
                painter.drawText(box, Qt.AlignmentFlag.AlignCenter, duration)
            left = int(thumb.right() + (19 if rect.width() >= 490 else 10))
            space = int(rect.right() - left - 12)
            compact = space < 222
            align = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
            font.setBold(True)
            font.setPixelSize(17 if compact else 20)
            painter.setFont(font)
            painter.setPen(text_color)
            heading = title
            painter.drawText(QRectF(left, rect.top()+13, space-32, 27), align,
                             painter.fontMetrics().elidedText(heading, Qt.TextElideMode.ElideRight, space-32))
            font.setBold(False)
            font.setPixelSize(13 if compact else 15)
            painter.setFont(font)
            painter.setPen(dim_color)
            y = int(rect.top()+62)
            glyph = {"smoke": "cloud", "flash": "sun"}.get(data.get("grenade"), "grid")
            self.icons[glyph].paint(painter, left, y-9, 18, 18)
            painter.drawText(QRectF(left+23, y-13, space-23, 26), align, meta)
            x = left + 23 + painter.fontMetrics().horizontalAdvance(meta) + 12
            painter.setPen(QPen(QColor("#556274"), 1))
            painter.drawLine(x, y-6, x, y+6)
            x += 12
            if verified or data.get("due"):
                due = data.get("due")
                self.icons["clock" if due else "verified"].paint(painter, x, y-9, 18, 18)
                x += 22
                painter.setPen(QColor(theme.WARN if due else "#57d69c"))
            else:
                painter.setPen(faint)
            room = max(0, int(rect.right()-x-7))
            painter.drawText(QRectF(x, y-13, room, 26), align,
                             painter.fontMetrics().elidedText(status, Qt.TextElideMode.ElideRight, room))
            painter.setPen(dim_color)
            painter.drawText(QRectF(left, rect.bottom()-39, space, 25), align,
                             painter.fontMetrics().elidedText(route, Qt.TextElideMode.ElideRight, space))
        else:
            font = painter.font()
            font.setPointSize(11)
            font.setBold(True)
            painter.setFont(font)
            painter.setPen(text_color)
            title_rect = QRectF(rect.left() + 10, rect.top(), rect.width() * 0.56, rect.height())
            painter.drawText(
                title_rect,
                int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                painter.fontMetrics().elidedText(star + title, Qt.TextElideMode.ElideRight, int(title_rect.width())),
            )
            font.setPointSize(9)
            font.setBold(False)
            painter.setFont(font)
            painter.setPen(QColor(theme.OK if verified else faint))
            painter.drawText(
                QRectF(rect.left() + rect.width() * 0.58, rect.top(), rect.width() * 0.4, rect.height()),
                int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter),
                painter.fontMetrics().elidedText(f"{route} · {status}", Qt.TextElideMode.ElideRight,
                                                 int(rect.width() * 0.4)),
            )
        painter.restore()


class MapIconButton(QToolButton):
    def __init__(self, map_id: int, text: str, badge, parent=None, cover=None) -> None:
        super().__init__(parent)
        self.map_id = map_id
        self.badge = badge
        self.cover = cover or QPixmap()
        self.setCheckable(True)
        self.setText(text)
        self.setFixedSize(144, 84)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def paintEvent(self, event) -> None:
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            box = QRectF(self.rect()).adjusted(1, 1, -1, -1)
            draw_cover(p, box, self.cover)
            if self.cover.isNull() and self.badge:
                QIcon(self.badge).paint(p, self.width()//2-20, 6, 40, 40)
            gradient = QLinearGradient(0, 10, 0, self.height())
            gradient.setColorAt(0, QColor(0, 0, 0, 0 if self.underMouse() else 22))
            gradient.setColorAt(1, QColor(3, 9, 17, 230))
            p.setBrush(gradient)
            p.setPen(QPen(QColor(theme.ACCENT if self.isChecked() else theme.BORDER),
                          2 if self.isChecked() else 1))
            p.drawRoundedRect(box, 7, 7)
            font = self.font()
            font.setBold(True)
            font.setPixelSize(14)
            p.setFont(font)
            p.setPen(QColor("white"))
            p.drawText(10, self.height()-10, p.fontMetrics().elidedText(
                self.text(), Qt.TextElideMode.ElideRight, self.width()-16))
            if self.isChecked():
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor(theme.ACCENT_DIM))
                p.drawEllipse(self.width()-26, 5, 21, 21)
                icon("check").paint(p, self.width()-24, 7, 17, 17)


class CardList(QListWidget):
    cover_requested = Signal(object)
    favorite_clicked = Signal(str)

    def set_grid(self, enabled: bool) -> None:
        self.setViewMode(self.ViewMode.IconMode if enabled else self.ViewMode.ListMode)
        self.setMovement(self.Movement.Static)
        self.setResizeMode(self.ResizeMode.Adjust)
        self.setWrapping(enabled)
        self._resize_cells()

    def _resize_cells(self) -> None:
        if self.viewMode() == self.ViewMode.IconMode:
            width = max(240, self.viewport().width()-12)
            size = QSize(width // max(1, width // 390), LineupDelegate.CARD_HEIGHT)
        else:
            size = QSize()
        if size != self.gridSize():
            self.setGridSize(size)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._resize_cells()

    def mousePressEvent(self, event) -> None:
        item = self.itemAt(event.pos())
        if item and event.button() == Qt.MouseButton.LeftButton:
            rect = self.visualItemRect(item)
            lid = item.data(Qt.ItemDataRole.UserRole)
            if lid and rect.height() > 70 and rect.right()-event.pos().x() < 40 and event.pos().y()-rect.y() < 44:
                self.favorite_clicked.emit(lid)
                return
        super().mousePressEvent(event)
