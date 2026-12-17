"""从主窗口打开的临时手机连接。关闭对话框保留连接，退出程序撤销。"""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPainter, QPixmap
from PySide6.QtNetwork import QNetworkInterface
from PySide6.QtWidgets import QComboBox, QDialog, QHBoxLayout, QLabel, QPushButton, QVBoxLayout

from ..context import AppContext
from ..domain.errors import AppError, DependencyMissingError
from ..services.mobile_query import MobileQuery, is_lan
from . import theme


def phone_pages() -> dict[str, tuple[str, bytes]]:
    folder = Path(__file__).with_name("mobile")
    try:
        return {"/": ("text/html; charset=utf-8", (folder / "index.html").read_bytes()),
                "/mobile.js": ("text/javascript; charset=utf-8", (folder / "mobile.js").read_bytes())}
    except OSError as exc:
        raise DependencyMissingError("缺少手机查询页面，请检查安装文件。") from exc


def qr_image(value: str) -> QPixmap | None:
    try:
        from reportlab.graphics.barcode.qrencoder import QRCode, QRErrorCorrectLevel
    except (ImportError, OSError):
        return None
    code = QRCode(None, QRErrorCorrectLevel.M)
    code.addData(value)
    code.make()
    n = code.getModuleCount()
    scale = 222 // (n + 8)
    size = scale * (n + 8)
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.white)
    painter = QPainter(pixmap)
    for y in range(n):
        for x in range(n):
            if code.isDark(y, x):
                painter.fillRect((x + 4) * scale, (y + 4) * scale, scale, scale, QColor("#08121d"))
    painter.end()
    return pixmap


class MobileDialog(QDialog):
    state_changed = Signal(str)

    def __init__(self, ctx: AppContext, parent=None) -> None:
        super().__init__(parent)
        self.service = MobileQuery(ctx, phone_pages())
        self.setWindowTitle("手机查询")
        self.setMinimumWidth(420)
        box = QVBoxLayout(self)
        box.setContentsMargins(22, 20, 22, 20)
        box.setSpacing(12)
        title = QLabel("手机查询")
        title.setObjectName("SectionTitle")
        box.addWidget(title)
        desc = QLabel("手机和电脑连接同一可信局域网。仅共享已保存完成的卡片、关联教学素材和本机底图。HTTP 传输未加密，请勿在公共网络开启。")
        desc.setObjectName("Hint")
        desc.setWordWrap(True)
        box.addWidget(desc)
        row = QHBoxLayout()
        self.interfaces = QComboBox()
        row.addWidget(self.interfaces, 1)
        self.refresh = QPushButton("刷新网卡")
        self.refresh.clicked.connect(self.scan)
        row.addWidget(self.refresh)
        box.addLayout(row)
        self.qr = QLabel()
        self.qr.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.qr.setVisible(False)
        box.addWidget(self.qr)
        self.address = QLabel()
        self.address.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.address.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.address.setVisible(False)
        box.addWidget(self.address)
        self.pin = QLabel()
        self.pin.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.pin.setStyleSheet(f"font-size:24px;font-weight:bold;color:{theme.ACCENT};")
        self.pin.setVisible(False)
        box.addWidget(self.pin)
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.status.setObjectName("Hint")
        box.addWidget(self.status)
        bottom = QHBoxLayout()
        self.action = QPushButton("开启手机查询")
        self.action.setObjectName("Primary")
        self.action.clicked.connect(self.toggle)
        bottom.addWidget(self.action, 1)
        close = QPushButton("收起")
        close.clicked.connect(self.hide)
        bottom.addWidget(close)
        box.addLayout(bottom)
        self.timer = QTimer(self)
        self.timer.setInterval(500)
        self.timer.timeout.connect(self.tick)
        self.scan()

    def scan(self) -> None:
        self.interfaces.clear()
        candidates = []
        for network in QNetworkInterface.allInterfaces():
            if not network.flags() & QNetworkInterface.InterfaceFlag.IsRunning:
                continue
            for entry in network.addressEntries():
                host = entry.ip().toString()
                if is_lan(host):
                    name = network.humanReadableName()
                    weight = 0 if "wlan" in name.lower() or "wi-fi" in name.lower() else 1
                    if any(k in name.lower() for k in ("vpn", "virtual", "vethernet", "wsl")):
                        weight = 2
                    candidates.append((weight, name, host))
        for _, name, host in sorted(candidates):
            self.interfaces.addItem(f"{name}  ·  {host}", host)
        self.action.setEnabled(bool(candidates))
        self.status.setText("优先选择与手机同网的 WLAN 或以太网。默认关闭，每次仅配对一台手机。"
                            if candidates else "未找到局域网地址。请连接 Wi-Fi 或以太网并刷新。")

    def toggle(self) -> None:
        if self.service.server:
            self.stop()
            return
        try:
            self.service.start(self.interfaces.currentData())
        except AppError as exc:
            self.status.setText(exc.message)
            return
        self.interfaces.setEnabled(False)
        self.refresh.setEnabled(False)
        self.action.setText("停止并断开")
        self.address.setText(self.service.url)
        self.address.show()
        self.pin.setText(self.service.code)
        self.pin.show()
        pix = qr_image(self.service.url + "/#" + self.service.code)
        if pix:
            self.qr.setPixmap(pix)
            self.qr.show()
        self.state_changed.emit("待配对")
        self.timer.start()
        self.tick()
        self.adjustSize()

    def tick(self) -> None:
        left = self.service.remaining()
        if not left:
            self.stop()
            self.status.setText("连接已到期或配对错误次数过多，请重新开启。")
        elif self.service.peer:
            if not self.pin.isHidden():
                self.clear_pairing()
                self.state_changed.emit("已配对")
                self.adjustSize()
            self.status.setText(f"已配对 {self.service.peer}，剩余 {(left + 59999)//60000} 分钟。"
                                "收起后保持运行，停止或退出应用后断开。")
        else:
            hint = "手机扫码，或" if not self.qr.isHidden() else "未安装二维码组件，请"
            self.status.setText(f"{hint}在浏览器输入上方地址和配对码。{(left+999)//1000} 秒后失效。")

    def clear_pairing(self) -> None:
        for label in (self.qr, self.address, self.pin):
            label.clear()
            label.hide()

    def stop(self) -> None:
        self.timer.stop()
        self.service.stop()
        self.clear_pairing()
        self.interfaces.setEnabled(True)
        self.refresh.setEnabled(True)
        self.action.setText("开启手机查询")
        self.status.setText("服务已停止。再次开启将生成新的配对码。")
        self.state_changed.emit("")
        self.adjustSize()
