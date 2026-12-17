"""素材工作台的非编辑状态界面：空态、解析结果、进度、错误。

这些视图只负责展示与发出用户意图，状态切换由 WorkbenchPage 统一控制，
保证「解析成功必定进入结果态」「失败必定显示可理解原因」。
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QDesktopServices, QPixmap
from PySide6.QtCore import QUrl
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from . import theme
from .widgets.frame_preview import format_ms


class ShareLineEdit(QLineEdit):
    """单行输入框，允许整段分享文案粘贴：换行折叠为空格，而不是被吞掉。"""

    def insertFromMimeData(self, source) -> None:  # noqa: N802 - Qt 覆写
        text = source.text() if source is not None else ""
        if not text:
            return
        collapsed = " ".join(part.strip() for part in text.splitlines() if part.strip())
        self.insert(collapsed or text.strip())

    def paste(self) -> None:  # Qt 的 paste() 不一定走 Python 覆写的虚函数
        from PySide6.QtGui import QGuiApplication

        self.insertFromMimeData(QGuiApplication.clipboard().mimeData())

    def keyPressEvent(self, event) -> None:  # noqa: N802 - Qt 覆写
        from PySide6.QtGui import QGuiApplication, QKeySequence

        if event.matches(QKeySequence.StandardKey.Paste):
            self.insertFromMimeData(QGuiApplication.clipboard().mimeData())
            event.accept()
            return
        super().keyPressEvent(event)


class EmptyView(QWidget):
    resolve_requested = Signal(str)
    input_changed = Signal(str)
    local_requested = Signal()
    local_dropped = Signal(str)
    resume_requested = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setAcceptDrops(True)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addStretch(1)

        card = QFrame()
        card.setObjectName("Card")
        card.setMinimumWidth(580)
        card.setMaximumWidth(780)
        body = QVBoxLayout(card)
        body.setContentsMargins(28, 24, 28, 24)
        body.setSpacing(14)

        title = QLabel("导入素材，开始制作道具卡片")
        title.setStyleSheet("font-size: 22px; font-weight: 700;")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        body.addWidget(title)
        url_row = QHBoxLayout()
        self.url_edit = ShareLineEdit()
        self.url_edit.setPlaceholderText("粘贴 B 站链接或整段分享文案")
        self.url_edit.textEdited.connect(self._on_text_edited)
        self.url_edit.setMinimumHeight(38)
        self.url_edit.setStyleSheet("font-size: 14px;")
        self.url_edit.returnPressed.connect(self._emit_resolve)
        url_row.addWidget(self.url_edit, 1)
        self.resolve_button = QPushButton("解析视频")
        self.resolve_button.setObjectName("Primary")
        self.resolve_button.setMinimumHeight(38)
        self.resolve_button.setMinimumWidth(110)
        self.resolve_button.clicked.connect(self._emit_resolve)
        url_row.addWidget(self.resolve_button)
        body.addLayout(url_row)
        self.hint_label = QLabel("")
        self.hint_label.setWordWrap(True)
        self.hint_label.setVisible(False)
        self.hint_label.setStyleSheet("color: #ff8a8a; font-size: 12px;")
        body.addWidget(self.hint_label)

        divider = QLabel("或使用本地文件")
        divider.setObjectName("Faint")
        divider.setAlignment(Qt.AlignmentFlag.AlignCenter)
        body.addWidget(divider)

        self.drop_zone = QFrame()
        self.drop_zone.setObjectName("DropZone")
        self.drop_zone.setMinimumHeight(116)
        self.drop_zone.setStyleSheet(
            f"#DropZone {{ border: 2px dashed {theme.BORDER}; border-radius: 10px; background: {theme.BG_ALT}; }}"
        )
        drop_layout = QVBoxLayout(self.drop_zone)
        drop_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        drop_text = QLabel("拖入本地视频")
        drop_text.setObjectName("Hint")
        drop_text.setAlignment(Qt.AlignmentFlag.AlignCenter)
        drop_layout.addWidget(drop_text)
        self.pick_button = QPushButton("选择本地文件…")
        self.pick_button.setMinimumHeight(34)
        self.pick_button.clicked.connect(self.local_requested.emit)
        drop_layout.addWidget(self.pick_button, alignment=Qt.AlignmentFlag.AlignCenter)
        body.addWidget(self.drop_zone)

        recent_title = QLabel("最近编辑")
        recent_title.setStyleSheet("font-size: 13px; font-weight: 600;")
        body.addWidget(recent_title)
        self.recent_list = QListWidget()
        self.recent_list.setMaximumHeight(132)
        self.recent_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.recent_list.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        self.recent_list.itemActivated.connect(self._on_recent)
        recent_title.setText("最近编辑    ·    双击继续")
        body.addWidget(self.recent_list)
        self.recent_empty = QLabel("暂无最近编辑")
        self.recent_empty.setObjectName("Faint")
        body.addWidget(self.recent_empty)

        outer.addWidget(card, alignment=Qt.AlignmentFlag.AlignHCenter)
        outer.addStretch(1)

    # ------------------------------------------------------------------ 行为
    def _on_text_edited(self, text: str) -> None:
        self.hint_label.setVisible(False)
        self.input_changed.emit(text)

    def set_url(self, text: str) -> None:
        self.url_edit.setText(text)

    def show_hint(self, message: str) -> None:
        self.hint_label.setText(message)
        self.hint_label.setVisible(True)

    def url(self) -> str:
        return self.url_edit.text().strip()

    def _emit_resolve(self) -> None:
        if self.url():
            self.resolve_requested.emit(self.url())

    def set_recent(self, entries: list[tuple[str, str, str]]) -> None:
        """entries: [(asset_id, title, subtitle)]"""
        self.recent_list.clear()
        for asset_id, title, subtitle in entries:
            item = QListWidgetItem(f"{title}\n{subtitle}")
            item.setData(Qt.ItemDataRole.UserRole, asset_id)
            item.setToolTip(title)
            self.recent_list.addItem(item)
        self.recent_empty.setVisible(not entries)
        self.recent_list.setVisible(bool(entries))

    def _on_recent(self, item: QListWidgetItem) -> None:
        asset_id = item.data(Qt.ItemDataRole.UserRole)
        if asset_id:
            self.resume_requested.emit(str(asset_id))

    def set_busy(self, busy: bool) -> None:
        self.resolve_button.setEnabled(not busy)
        self.resolve_button.setText("解析中…" if busy else "解析视频")

    # ------------------------------------------------------------------ 拖放
    def dragEnterEvent(self, event) -> None:  # noqa: N802 - Qt 覆写
        if event.mimeData().hasUrls():
            for url in event.mimeData().urls():
                if url.isLocalFile() and url.toLocalFile().lower().endswith(
                    (".mp4", ".mkv", ".mov", ".webm", ".avi", ".m4v", ".ts")
                ):
                    event.acceptProposedAction()
                    return
        event.ignore()

    def dropEvent(self, event) -> None:  # noqa: N802 - Qt 覆写
        for url in event.mimeData().urls():
            if url.isLocalFile():
                self.local_dropped.emit(url.toLocalFile())
                event.acceptProposedAction()
                return


class ResolvedView(QWidget):
    """解析结果卡片：封面、标题、作者、时长、清晰度、分 P、授权与下载入口。"""

    download_requested = Signal()
    bookmark_requested = Signal()
    back_requested = Signal()
    open_url_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._preview = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)

        header = QHBoxLayout()
        back = QPushButton("← 换个链接")
        back.setObjectName("Ghost")
        back.clicked.connect(self.back_requested.emit)
        header.addWidget(back)
        header.addStretch(1)
        badge = self.permission_badge = QLabel("解析完成 · 请确认授权后下载")
        badge.setStyleSheet(f"color: {theme.OK}; font-size: 12px;")
        header.addWidget(badge)
        layout.addLayout(header)

        card = QFrame()
        card.setObjectName("Card")
        body = QHBoxLayout(card)
        body.setContentsMargins(18, 18, 18, 18)
        body.setSpacing(18)

        self.cover = QLabel("封面加载中…")
        self.cover.setFixedSize(288, 162)
        self.cover.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.cover.setStyleSheet(
            f"background: {theme.BG_ALT}; border: 1px solid {theme.BORDER};"
            f" border-radius: 8px; color: {theme.TEXT_FAINT};"
        )
        body.addWidget(self.cover, 0, Qt.AlignmentFlag.AlignTop)

        info = QVBoxLayout()
        info.setSpacing(8)
        self.title_label = QLabel("")
        self.title_label.setWordWrap(True)
        self.title_label.setStyleSheet("font-size: 18px; font-weight: 700;")
        info.addWidget(self.title_label)

        self.meta_label = QLabel("")
        self.meta_label.setWordWrap(True)
        self.meta_label.setStyleSheet(f"color: {theme.TEXT_DIM}; font-size: 13px;")
        info.addWidget(self.meta_label)

        self.link_label = QLabel("")
        self.link_label.setWordWrap(True)
        self.link_label.setObjectName("Faint")
        self.link_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        info.addWidget(self.link_label)

        options = QHBoxLayout()
        options.setSpacing(8)
        self.part_label = QLabel("分 P")
        options.addWidget(self.part_label)
        self.part_combo = QComboBox()
        self.part_combo.setMinimumWidth(130)
        self.part_combo.setMaximumWidth(240)
        self.part_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        options.addWidget(self.part_combo)
        options.addSpacing(10)
        options.addWidget(QLabel("清晰度"))
        self.format_combo = QComboBox()
        self.format_combo.setMinimumWidth(205)
        self.format_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        options.addWidget(self.format_combo)
        options.addStretch(1)
        info.addLayout(options)

        self.rights_check = QCheckBox("我确认拥有该素材的合法使用权，或已获得作者明确授权")
        self.rights_check.setStyleSheet("QCheckBox {padding: 8px; background: #182d42; border-radius: 6px; font-weight:600;} QCheckBox::indicator:unchecked {border: 2px solid #ffbf57; background:#111822;}")
        info.addWidget(self.rights_check)
        actions = QHBoxLayout()
        actions.setSpacing(8)
        self.download_button = QPushButton("下载并开始剪辑")
        self.download_button.setObjectName("Primary")
        self.download_button.setMinimumHeight(40)
        self.download_button.setMinimumWidth(170)
        self.download_button.setEnabled(False)
        self.download_button.clicked.connect(self.download_requested.emit)
        actions.addWidget(self.download_button)
        self.bookmark_button = QPushButton("仅保存链接")
        self.bookmark_button.setMinimumHeight(40)
        self.bookmark_button.clicked.connect(self.bookmark_requested.emit)
        actions.addWidget(self.bookmark_button)
        self.open_button = QPushButton("打开原网页")
        self.open_button.setMinimumHeight(40)
        self.open_button.clicked.connect(self.open_url_requested.emit)
        actions.addWidget(self.open_button)
        actions.addStretch(1)
        info.addLayout(actions)
        self.rights_note = QLabel()
        self.rights_note.setObjectName("Faint")
        self.rights_note.setWordWrap(True)
        info.addWidget(self.rights_note)
        self.rights_check.toggled.connect(self._rights_changed)
        self._rights_changed(False)

        body.addLayout(info, 1)
        layout.addStretch(1)
        layout.addWidget(card)
        layout.addStretch(1)

    def _rights_changed(self, checked: bool) -> None:
        self.permission_badge.setText("解析完成 · 已确认授权" if checked else "解析完成 · 请确认授权后下载")
        self.download_button.setEnabled(checked)
        self.download_button.setToolTip("" if checked else "请先确认上方的素材使用权限")
        self.rights_note.setText("已确认授权，素材仅保存在本机。" if checked else
                                 "请先勾选上方授权确认，才能下载。未获授权时可仅保存链接。")
        self.rights_note.setStyleSheet(f"color: {theme.OK if checked else theme.WARN}; font-size: 13px;")

    # ------------------------------------------------------------------ 数据
    def set_preview(self, preview) -> None:
        self._preview = preview
        self.title_label.setText(preview.title or "（无标题）")
        parts = [preview.creator or "未知作者", format_ms(preview.duration_ms)]
        if preview.external_id:
            parts.append(preview.external_id)
        self.meta_label.setText("　·　".join(parts))
        self.link_label.setText(preview.canonical_url or preview.url)
        self.part_combo.clear()
        if preview.parts:
            for part in preview.parts:
                self.part_combo.addItem(
                    f"P{part.index} {part.title}（{format_ms(part.duration_ms)}）", part.index
                )
            self.part_combo.setVisible(True)
            self.part_label.setVisible(True)
        else:
            self.part_combo.addItem("整条视频", None)
            self.part_combo.setVisible(False)
            self.part_label.setVisible(False)
        self.format_combo.clear()
        for fmt in preview.formats:
            self.format_combo.addItem(
                ("推荐 · " if fmt.recommended else "") + fmt.label, fmt.selector
            )
            if fmt.recommended:
                self.format_combo.setCurrentIndex(self.format_combo.count() - 1)
        if not preview.formats:
            self.format_combo.addItem("自动选择最佳可用清晰度", "")
        self.rights_check.setChecked(False)
        self.download_button.setEnabled(False)
        pixmap = QPixmap(preview.thumbnail_path) if preview.thumbnail_path else QPixmap()
        if not pixmap.isNull():
            self.cover.setPixmap(
                pixmap.scaled(
                    self.cover.size(),
                    Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                    Qt.TransformationMode.SmoothTransformation,
                )
            )
        else:
            self.cover.setPixmap(QPixmap())
            self.cover.setText("无封面（不影响下载）")

    def selection(self) -> tuple[int | None, str]:
        part = self.part_combo.currentData()
        selector = self.format_combo.currentData() or ""
        return (int(part) if part else None, str(selector))

    def preview(self):
        return self._preview


class ProgressView(QWidget):
    """解析 / 下载 / 加载 共用的进度态。"""

    cancel_requested = Signal()
    retry_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addStretch(1)

        card = QFrame()
        card.setObjectName("Card")
        card.setMaximumWidth(680)
        body = QVBoxLayout(card)
        body.setContentsMargins(28, 26, 28, 26)
        body.setSpacing(12)

        self.title_label = QLabel("正在解析链接…")
        self.title_label.setStyleSheet("font-size: 18px; font-weight: 700;")
        body.addWidget(self.title_label)
        self.detail_label = QLabel("")
        self.detail_label.setObjectName("Hint")
        self.detail_label.setWordWrap(True)
        body.addWidget(self.detail_label)

        self.bar = QProgressBar()
        self.bar.setRange(0, 100)
        self.bar.setValue(0)
        self.bar.setMinimumHeight(18)
        body.addWidget(self.bar)

        actions = QHBoxLayout()
        self.cancel_button = QPushButton("取消")
        self.cancel_button.clicked.connect(self.cancel_requested.emit)
        actions.addWidget(self.cancel_button)
        self.retry_button = QPushButton("重试")
        self.retry_button.setObjectName("Primary")
        self.retry_button.setVisible(False)
        self.retry_button.clicked.connect(self.retry_requested.emit)
        actions.addWidget(self.retry_button)
        actions.addStretch(1)
        body.addLayout(actions)

        layout.addWidget(card, alignment=Qt.AlignmentFlag.AlignCenter)
        layout.addStretch(1)

    def set_stage(self, title: str, detail: str = "") -> None:
        self.title_label.setText(title)
        if detail:
            self.detail_label.setText(detail)
        self.retry_button.setVisible(False)
        self.cancel_button.setVisible(True)

    def set_progress(self, fraction: float, message: str = "") -> None:
        self.bar.setValue(int(max(0.0, min(1.0, fraction)) * 100))
        if message:
            self.detail_label.setText(message)

    def set_failed(self, message: str) -> None:
        self.title_label.setText("操作失败")
        self.detail_label.setText(message)
        self.bar.setVisible(False)
        self.cancel_button.setVisible(False)
        self.retry_button.setVisible(True)


class ErrorView(QWidget):
    retry_requested = Signal()
    back_requested = Signal()
    detail_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addStretch(1)
        card = QFrame()
        card.setObjectName("Card")
        card.setMaximumWidth(680)
        body = QVBoxLayout(card)
        body.setContentsMargins(28, 26, 28, 26)
        body.setSpacing(12)
        self.title_label = QLabel("无法完成操作")
        self.title_label.setStyleSheet(f"font-size: 18px; font-weight: 700; color: {theme.DANGER};")
        body.addWidget(self.title_label)
        self.message_label = QLabel("")
        self.message_label.setWordWrap(True)
        self.message_label.setStyleSheet("font-size: 13px;")
        body.addWidget(self.message_label)
        self.detail_label = QLabel("")
        self.detail_label.setObjectName("Faint")
        self.detail_label.setWordWrap(True)
        self.detail_label.setVisible(False)
        body.addWidget(self.detail_label)

        actions = QHBoxLayout()
        self.retry_button = QPushButton("重试")
        self.retry_button.setObjectName("Primary")
        self.retry_button.clicked.connect(self.retry_requested.emit)
        actions.addWidget(self.retry_button)
        self.back_button = QPushButton("返回")
        self.back_button.clicked.connect(self.back_requested.emit)
        actions.addWidget(self.back_button)
        self.detail_button = QPushButton("显示技术细节")
        self.detail_button.setObjectName("Ghost")
        self.detail_button.clicked.connect(self._toggle_detail)
        actions.addWidget(self.detail_button)
        actions.addStretch(1)
        body.addLayout(actions)
        layout.addWidget(card, alignment=Qt.AlignmentFlag.AlignCenter)
        layout.addStretch(1)

    def set_error(self, message: str, detail: str = "", *, title: str = "无法完成操作") -> None:
        self.title_label.setText(title)
        self.message_label.setText(message)
        self.detail_label.setText(detail)
        self.detail_label.setVisible(False)
        self.detail_button.setVisible(bool(detail))
        self.detail_button.setText("显示技术细节")

    def _toggle_detail(self) -> None:
        visible = not self.detail_label.isVisible()
        self.detail_label.setVisible(visible)
        self.detail_button.setText("隐藏技术细节" if visible else "显示技术细节")
