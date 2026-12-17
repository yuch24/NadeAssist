"""对话框：链接解析结果、坐标录入、关于/许可。"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QPushButton,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QVBoxLayout,
    QWidget,
)

from . import theme
from ..services.guide_service import parse_getpos
from ..services.import_service import SourcePreview
from .widgets.frame_preview import format_ms


class SourceDialog(QDialog):
    """展示解析结果，并明确区分「仅存书签」与「授权下载」。"""

    def __init__(self, preview: SourcePreview, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("素材解析结果")
        self.setMinimumWidth(560)
        self.preview = preview
        self.mode = "bookmark"
        self.part_index: int | None = None
        self.start_ms: int | None = None
        self.end_ms: int | None = None

        layout = QVBoxLayout(self)
        layout.setSpacing(10)

        title = QLabel(preview.title or "（无标题）")
        title.setObjectName("SectionTitle")
        title.setWordWrap(True)
        layout.addWidget(title)

        meta = QLabel(
            f"作者：{preview.creator or '未知'}　时长：{format_ms(preview.duration_ms)}　"
            f"编号：{preview.external_id or '—'}"
        )
        meta.setObjectName("Hint")
        meta.setWordWrap(True)
        layout.addWidget(meta)

        url_label = QLabel(preview.canonical_url)
        url_label.setObjectName("Faint")
        url_label.setWordWrap(True)
        url_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(url_label)

        form = QFormLayout()
        self.part_combo = QComboBox()
        self.part_combo.addItem("整条视频", 0)
        for part in preview.parts:
            self.part_combo.addItem(
                f"P{part.index} {part.title}（{format_ms(part.duration_ms)}）", part.index
            )
        self.part_combo.setEnabled(bool(preview.parts) or len(preview.parts) > 1)
        form.addRow("分 P", self.part_combo)

        range_row = QHBoxLayout()
        self.start_edit = QLineEdit()
        self.start_edit.setPlaceholderText("起点 mm:ss（留空即从头）")
        self.end_edit = QLineEdit()
        self.end_edit.setPlaceholderText("终点 mm:ss（留空即到结尾）")
        range_row.addWidget(self.start_edit)
        range_row.addWidget(self.end_edit)
        holder = QWidget()
        holder.setLayout(range_row)
        form.addRow("时间段", holder)
        layout.addLayout(form)

        if preview.formats:
            formats = QLabel("可用清晰度：" + "，".join(preview.formats[:8]))
            formats.setObjectName("Faint")
            formats.setWordWrap(True)
            layout.addWidget(formats)

        self.rights_note = QLabel(
            "权利不明或没有明确授权时，请只保存链接与时间位置：本程序不会下载、也不会分发视频。"
        )
        self.rights_note.setObjectName("Hint")
        self.rights_note.setWordWrap(True)
        layout.addWidget(self.rights_note)

        self.rights_check = QCheckBox("我确认拥有该素材的合法使用权，或已获得作者明确授权")
        layout.addWidget(self.rights_check)

        buttons = QDialogButtonBox()
        self.bookmark_button = buttons.addButton("仅保存书签", QDialogButtonBox.ButtonRole.AcceptRole)
        self.download_button = buttons.addButton("下载到本地", QDialogButtonBox.ButtonRole.ActionRole)
        self.download_button.setEnabled(False)
        cancel = buttons.addButton("取消", QDialogButtonBox.ButtonRole.RejectRole)
        buttons.accepted.connect(self._on_bookmark)
        buttons.rejected.connect(self.reject)
        self.download_button.clicked.connect(self._on_download)
        self.rights_check.toggled.connect(self.download_button.setEnabled)
        layout.addWidget(buttons)

    # ------------------------------------------------------------------ 事件
    def _on_bookmark(self) -> None:
        self.mode = "bookmark"
        self.part_index = self.part_combo.currentData() or None
        self.accept()

    def _on_download(self) -> None:
        if not self.rights_check.isChecked():
            QMessageBox.warning(self, "需要确认授权", "下载前必须确认你拥有该素材的合法使用权。")
            return
        start = _parse(self.start_edit.text())
        end = _parse(self.end_edit.text())
        if (start is None) != (end is None):
            QMessageBox.warning(self, "时间段不完整", "起点与终点需要同时填写，或都不填。")
            return
        if start is not None and end is not None and end <= start:
            QMessageBox.warning(self, "时间段不合法", "终点必须大于起点。")
            return
        self.mode = "download"
        self.part_index = self.part_combo.currentData() or None
        self.start_ms = start
        self.end_ms = end
        self.accept()


def _parse(text: str) -> int | None:
    from .widgets.frame_preview import parse_timecode

    if not (text or "").strip():
        return None
    return parse_timecode(text)


class CoordinateDialog(QDialog):
    """录入离线练习采集的 setpos/setang，解析失败给出明确提示。"""

    def __init__(self, parent: QWidget | None = None, initial: str = "") -> None:
        super().__init__(parent)
        self.setWindowTitle("录入坐标（本地离线练习）")
        self.setMinimumWidth(520)
        self.xyz: list[float] | None = None
        self.angles: list[float] | None = None

        layout = QVBoxLayout(self)
        hint = QLabel(
            "在本地练习中用官方控制台执行 getpos，把输出的 setpos / setang 粘贴到下面。\n"
            "本程序只解析数值，不执行任何游戏命令，也不会自动写入游戏配置。"
        )
        hint.setObjectName("Hint")
        hint.setWordWrap(True)
        layout.addWidget(hint)

        self.editor = QPlainTextEdit(initial)
        self.editor.setPlaceholderText("setpos -1234.5 678.25 -89.0; setang 12.5 -45.0 0.0")
        self.editor.setMinimumHeight(90)
        layout.addWidget(self.editor)

        self.result = QLabel("")
        self.result.setObjectName("Hint")
        self.result.setWordWrap(True)
        layout.addWidget(self.result)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self._on_ok)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _on_ok(self) -> None:
        try:
            self.xyz, self.angles = parse_getpos(self.editor.toPlainText())
        except Exception as exc:  # noqa: BLE001 - 展示给用户
            self.result.setText(f"解析失败：{exc}")
            self.result.setStyleSheet(f"color: {theme.DANGER};")
            return
        self.result.setText(
            f"坐标 {self.xyz}　视角 {self.angles if self.angles else '未提供'}"
        )
        self.accept()


class ConfirmDialog(QDialog):
    """带说明的确认框（用于 GSI 配置写入等需要展示路径的操作）。"""

    def __init__(self, title: str, body: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setMinimumWidth(520)
        layout = QVBoxLayout(self)
        label = QLabel(body)
        label.setWordWrap(True)
        layout.addWidget(label)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)


class AboutDialog(QDialog):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        from ..version import APP_DISPLAY_NAME, __version__

        self.setWindowTitle("关于与许可")
        self.setMinimumWidth(620)
        layout = QVBoxLayout(self)
        title = QLabel(f"{APP_DISPLAY_NAME} {__version__}")
        title.setObjectName("SectionTitle")
        layout.addWidget(title)
        body = QLabel(
            "<p><b>用途</b>：把合法的 CS2 道具教学视频整理成可快速回忆、可离线练习的道具卡片。</p>"
            "<p><b>不做</b>：自动瞄准、自动投掷、内存读取、DLL 注入、反作弊规避、线上实时视觉定位。</p>"
            "<p><b>软件许可</b>：自有代码采用 GPL-3.0-only。"
            "第三方组件仍按各自许可证授权，你可以替换/修改 LGPL 覆盖的库，并为调试此类修改进行必要逆向工程。"
            "详见项目根目录 <code>LICENSE</code>。</p>"
            "<p><b>第三方组件</b>：Python、Qt/PySide6、FFmpeg、yt-dlp 和 ReportLab，详见 THIRD_PARTY_NOTICES.md。</p>"
            "<p><b>地图素材</b>：底图/图标/缩略图版权归 Valve 等权利人。程序只在你本机数据目录缓存，"
            "不随安装包分发；索引来源为 MurkyYT/cs2-map-icons，其可用条款仍在核查中。</p>"
            "<p><b>联网说明</b>：软件以本地功能为主，但以下操作需要联网——地图资源补缺（可关闭）、"
            "在线解析/下载、手机查询（局域网）。除此之外不会自动上传你的数据。</p>"
            "<p><b>非官方</b>：NadeAssist 是独立工具，与 Valve Corporation 无隶属或授权关系。</p>"
        )
        body.setWordWrap(True)
        body.setTextFormat(Qt.TextFormat.RichText)
        layout.addWidget(body)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        close = buttons.button(QDialogButtonBox.StandardButton.Close)
        if close is not None:
            close.setText("关闭")
        buttons.rejected.connect(self.reject)
        buttons.accepted.connect(self.accept)
        layout.addWidget(buttons)
        open_license = QPushButton("打开随包许可说明")
        open_license.clicked.connect(self._open_bundled_license)
        layout.addWidget(open_license)

    def _open_bundled_license(self) -> None:
        """离线打开随包文档；开发环境下回退到仓库内文档。"""
        from pathlib import Path
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices

        candidates = [
            Path.cwd() / "licenses" / "NOTICE.md",
            Path.cwd() / "USE_LICENSE.txt",
            Path.cwd() / "LICENSE",
        ]
        for path in candidates:
            if path.exists():
                QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))
                return
