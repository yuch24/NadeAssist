"""工作台素材库。仅在用户明确选择继续剪辑时才替换正在编辑的源。"""
from __future__ import annotations

from PySide6.QtCore import Signal, QSize, Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices, QIcon, QPixmap, QShortcut
from PySide6.QtWidgets import (
    QMessageBox, QComboBox, QDialog, QFrame, QHBoxLayout, QLabel, QLineEdit, QListWidget,
    QListWidgetItem, QPushButton, QSizePolicy, QVBoxLayout, QWidget,
)

from ..context import AppContext
from ..domain.errors import AppError, BusyError
from ..services.workbench_service import Material, material_catalog, material_impact, remove_material
from ..services.storage_service import ReleasePlan, StorageService
from .storage_panel import run_check, size_label
from .widgets.frame_preview import FrameLoader, format_ms
from .widgets.video_player import VideoPlayer
from .widgets.visuals import icon


class MaterialDialog(QDialog):
    releasing = Signal(str)
    removed = Signal(object)
    failed = Signal(str)

    def __init__(self, ctx: AppContext, loader: FrameLoader, previews: dict,
                 current_id: str | None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.ctx, self.loader = ctx, loader
        self.setWindowTitle("素材库")
        self.resize(1040, 650)
        self.setMinimumSize(810, 490)
        self.previews = previews
        self.entries = material_catalog(ctx, previews)
        self.current_id = current_id
        self.selected: Material | None = None
        self.action = ""
        self._thumbs = {}
        self._video_icon = icon("film", size=34)
        self._link_icon = icon("link", size=30)
        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 16)
        root.setSpacing(12)
        header = QHBoxLayout()
        title = QLabel("素材库")
        title.setObjectName("PageTitle")
        header.addWidget(title)
        self.total = QLabel()
        self.total.setObjectName("Hint")
        header.addWidget(self.total)
        header.addStretch()
        self.search = QLineEdit()
        self.search.setPlaceholderText("搜索标题、作者或视频编号")
        self.search.setClearButtonEnabled(True)
        self.search.setMinimumWidth(240)
        header.addWidget(self.search)
        self.filter = QComboBox()
        self.filter.addItems(["全部素材", "本地导入", "已下载", "可继续编辑", "链接与解析"])
        header.addWidget(self.filter)
        add = QPushButton(icon("folder"), "导入新素材")
        add.clicked.connect(lambda: self._finish("import"))
        header.addWidget(add)
        root.addLayout(header)
        body = QHBoxLayout()
        body.setSpacing(14)
        self.items = QListWidget()
        self.items.setMinimumWidth(230)
        self.items.setMaximumWidth(354)
        self.items.setIconSize(QSize(84, 48))
        self.items.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.items.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.items.setStyleSheet("QListWidget::item {padding:9px 6px; border-radius:6px;}")
        body.addWidget(self.items, 2)
        detail = QFrame()
        detail.setObjectName("Card")
        right = QVBoxLayout(detail)
        right.setContentsMargins(14, 14, 14, 14)
        right.setSpacing(10)
        self.title = QLabel()
        self.title.setTextFormat(Qt.TextFormat.PlainText)
        self.title.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.title.setStyleSheet("font-size:17px; font-weight:600;")
        right.addWidget(self.title)
        self.meta = QLabel()
        self.meta.setTextFormat(Qt.TextFormat.PlainText)
        self.meta.setObjectName("Hint")
        self.meta.setWordWrap(True)
        right.addWidget(self.meta)
        self.player = VideoPlayer(loader)
        self.player.stage.setMinimumHeight(158)
        right.addWidget(self.player, 1)
        self.poster = QLabel()
        self.poster.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.poster.setStyleSheet("background:#0d141f; border-radius:7px; color:#b6c3d5;")
        self.poster.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        right.addWidget(self.poster, 1)
        self.note = QLabel()
        self.note.setObjectName("Hint")
        self.note.setWordWrap(True)
        right.addWidget(self.note)
        self.related = QComboBox()
        self.related.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.related.activated.connect(self._card)
        right.addWidget(self.related)
        buttons = QHBoxLayout()
        self.folder = QPushButton(icon("folder"), "所在文件夹")
        self.folder.clicked.connect(self._folder)
        buttons.addWidget(self.folder)
        self.web = QPushButton("打开原网页")
        self.web.clicked.connect(self._web)
        buttons.addWidget(self.web)
        self.delete_button = QPushButton(icon("trash", "#f58c89"), "删除")
        self.delete_button.setStyleSheet("color:#f58c89")
        self.delete_button.clicked.connect(self._delete)
        buttons.addWidget(self.delete_button)
        buttons.addStretch()
        cancel = QPushButton("返回")
        cancel.clicked.connect(self.reject)
        buttons.addWidget(cancel)
        self.primary = QPushButton()
        self.primary.setObjectName("Primary")
        self.primary.clicked.connect(self._open)
        buttons.addWidget(self.primary)
        for b in self.findChildren(QPushButton):
            b.setAutoDefault(False)
        right.addLayout(buttons)
        body.addWidget(detail, 4)
        root.addLayout(body, 1)
        self.search.textChanged.connect(self._filter)
        self.filter.currentIndexChanged.connect(self._filter)
        self.items.currentRowChanged.connect(self._select)
        self.items.itemDoubleClicked.connect(self._open)
        self.finished.connect(lambda: self.player.shutdown())
        self.loader.frame_ready.connect(self._thumbnail)
        self._scroll = QTimer(self)
        self._scroll.setSingleShot(True)
        self._scroll.timeout.connect(self._visible_thumbs)
        self.items.verticalScrollBar().valueChanged.connect(lambda: self._scroll.start(100))
        self.space = QShortcut("Space", self.player)
        self.space.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self.space.activated.connect(self.player.toggle_play)
        self._filter()

    def _filter(self) -> None:
        query = self.search.text().strip().casefold()
        mode = self.filter.currentIndex()
        focus = self.selected
        self.items.blockSignals(True)
        self.items.clear()
        self._thumbs.clear()
        self.visible_entries = []
        index = 0
        for entry in self.entries:
            if mode in (1, 2) and self.filter.currentText() != entry.category:
                continue
            if (mode == 3 and not entry.draft) or (mode == 4 and entry.asset):
                continue
            creator = getattr(entry.preview or entry.source, "creator", "")
            if query not in f"{entry.title} {creator} {entry.url}".casefold():
                continue
            active = entry.asset and entry.asset.id == self.current_id
            if entry is focus or (not focus and active):
                index = len(self.visible_entries)
            self.visible_entries.append(entry)
            status = [entry.category]
            if active:
                status.append("当前")
            if entry.asset and not entry.path:
                status.append("文件缺失")
            elif entry.draft:
                status.append("可继续编辑")
            subtitle = " · ".join(status)
            item = QListWidgetItem(self._video_icon if entry.asset else self._link_icon,
                                   f"{entry.title}\n{subtitle}")
            item.setToolTip(entry.title)
            item.setSizeHint(QSize(0, 72))
            self.items.addItem(item)
        self.items.blockSignals(False)
        self.total.setText(f"{self.items.count()} 项")
        if self.visible_entries:
            self.items.setCurrentRow(index)
        else:
            self._select(-1)
        self._scroll.start(80)

    def _visible_thumbs(self) -> None:
        viewport = self.items.viewport().rect()
        first = max(0, self.items.indexAt(viewport.topLeft()).row())
        for row in range(first, min(len(self.visible_entries), first + viewport.height()//72 + 2)):
            entry = self.visible_entries[row]
            item = self.items.item(row)
            if entry.path:
                key = self.loader.make_key(entry.path, 0, 168)
                self._thumbs[key] = item
                data = self.loader.request(entry.path, 0, width=168)
                if data:
                    self._thumbnail(key, data)
            elif entry.preview and entry.preview.thumbnail_path:
                item.setIcon(QIcon(entry.preview.thumbnail_path))

    def _thumbnail(self, key: str, data: bytes) -> None:
        item = self._thumbs.pop(key, None)
        pix = QPixmap()
        if item is not None and pix.loadFromData(data):
            item.setIcon(QIcon(pix))

    def _select(self, row: int) -> None:
        entry = self.visible_entries[row] if row >= 0 else None
        playable = bool(entry and entry.path)
        if entry is not None and self.selected is entry:
            return
        self.selected = entry
        self.player.setVisible(playable)
        self.poster.setVisible(not playable)
        self.folder.setVisible(playable)
        self.web.setVisible(bool(entry and entry.url))
        self.related.clear()
        self.related.hide()
        self.delete_button.setVisible(bool(entry))
        self.note.setVisible(not playable)
        self.primary.setVisible(bool(entry))
        self.primary.setEnabled(playable or bool(entry and entry.url))
        if not playable:
            self.player.set_source(None, 0)
        if entry is None:
            self.title.setText("没有匹配的素材" if self.entries else "还没有素材")
            self.meta.clear()
            self.poster.setText("更换筛选条件或导入视频")
            self.note.hide()
            return
        self.title.setText(entry.title)
        self.title.setToolTip(entry.title)
        info = entry.asset or entry.preview or entry.source
        meta = [entry.category]
        if info.duration_ms:
            meta.append(format_ms(info.duration_ms))
        if entry.asset:
            if entry.asset.width and entry.asset.height:
                meta.append(f"{entry.asset.width} × {entry.asset.height}")
            meta.append(f"{entry.asset.bytes/1048576:.1f} MB")
            if entry.asset.source_id:
                cards = self.ctx.lineups.find_by_source(entry.asset.source_id)
                self.related.addItem(f"查看关联卡片 · {len(cards)} 张")
                for card in cards:
                    self.related.addItem(card.name, card.id)
                self.related.setVisible(bool(cards))
        who = getattr(entry.preview or entry.source, "creator", "")
        if who:
            meta.append(who)
        self.meta.setText("   ·   ".join(meta))
        if playable:
            self.player.set_source(entry.path, entry.asset.duration_ms or 0)
            self.primary.setText("继续剪辑" if entry.draft else "开始剪辑")
        elif entry.asset:
            self.poster.setText("本地视频文件已丢失")
            self.note.setText("请重新导入原文件，已有卡片与编辑进度仍保留。")
            self.primary.setText("重新解析" if entry.url else "文件缺失")
        else:
            preview = entry.preview
            cover = QPixmap(preview.thumbnail_path) if preview and preview.thumbnail_path else QPixmap()
            if cover.isNull():
                self.poster.setText("尚未下载视频，可打开原网页查看" if preview else "已保存链接，可打开原网页查看")
            else:
                self.poster.setPixmap(cover.scaled(480, 270, Qt.KeepAspectRatio, Qt.SmoothTransformation))
            self.primary.setText("查看解析结果" if preview else "重新解析")
            self.note.hide()

    def _delete(self) -> None:
        entry = self.selected
        if entry is None:
            return
        try:
            cards = material_impact(self.ctx, entry)
        except AppError as exc:
            QMessageBox.warning(self, "暂时无法删除", exc.message)
            return
        plan = None
        if cards:
            names = "、".join(cards[:4]) + ("…" if len(cards) > 4 else "")
            try:
                plan = run_check(self, self.ctx, "正在验证教学短片…", lambda: StorageService(self.ctx).prepare(entry))
            except AppError as exc:
                QMessageBox.information(self, "已保留原素材",
                    f"关联 {len(cards)} 张道具卡片（{names}）。\n{exc.message}")
                return
            scope = (f"预计释放 {size_label(plan.original.size)}。保留 {len(plan.cards)} 张卡片（{names}）、"
                     "教学短片、截图、地图位置和练习记录。\n\n仅删除应用中的完整视频副本。"
                     "如要重新剪辑或恢复进度，需重新导入相同文件。请确认仍有原片备份。")
        elif entry.asset:
            scope = "将删除素材库中的视频副本" if entry.path else "将移除这条失效记录"
            if entry.draft:
                scope += "和该素材的编辑进度"
            scope += "。不会删除导入前的原文件。"
        elif entry.source:
            scope = "将删除保存的链接和本次解析记录。不会删除视频文件。"
        else:
            scope = "仅移除本次解析记录。"
        title = "仅删除原始素材" if plan else "删除素材"
        suffix = "" if plan else "\n关联道具卡片 0 张。"
        answer = QMessageBox.question(self, title,
            f"{title}「{entry.title}」？\n\n{scope}{suffix}",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if answer != QMessageBox.Yes:
            return
        asset_id = entry.asset.id if entry.asset else ""
        if asset_id:
            self.player.set_source(None, 0)
            self.releasing.emit(asset_id)
            self._scroll.stop()
            self.setEnabled(False)
        self._remove_confirmed(entry, 12 if asset_id else 0, plan)

    def _remove_confirmed(self, entry: Material, retries: int, plan: ReleasePlan | None) -> None:
        asset_id = entry.asset.id if entry.asset else ""
        try:
            if plan:
                StorageService(self.ctx).release(entry, plan)
                self.previews.pop(entry.url, None)
            else:
                remove_material(self.ctx, entry, self.previews)
        except AppError as exc:
            # Windows 播放器和缩略图解码会延迟释放句柄，交还事件循环后重新核对引用。
            if retries and isinstance(exc, BusyError):
                QTimer.singleShot(100, self, lambda: self._remove_confirmed(entry, retries - 1, plan))
                return
            self.setEnabled(True)
            if asset_id:
                self.failed.emit(asset_id)
                if entry.path:
                    self.player.set_source(entry.path, entry.asset.duration_ms or 0)
            QMessageBox.warning(self, "未删除素材", exc.message)
            return
        self.setEnabled(True)
        if asset_id == self.current_id:
            self.current_id = None
        self.removed.emit(entry)
        self.selected = None
        self.entries = material_catalog(self.ctx, self.previews)
        self._filter()

    def _finish(self, action: str) -> None:
        self.action = action
        self.accept()

    def _open(self) -> None:
        if self.selected and self.primary.isEnabled():
            self._finish("edit" if self.selected.path else "resolve")

    def _card(self, index: int) -> None:
        if index > 0:
            self._finish("card")

    def _folder(self) -> None:
        if self.selected and self.selected.path:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.selected.path.parent)))

    def _web(self) -> None:
        if self.selected and self.selected.url:
            QDesktopServices.openUrl(QUrl(self.selected.url))
