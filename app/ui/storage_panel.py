"""存储概览、清理预览和用户确认。"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from typing import Callable, TypeVar

from PySide6.QtCore import QEventLoop, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QCheckBox, QDialog, QDialogButtonBox, QHBoxLayout, QLabel, QListWidget, QListWidgetItem,
    QMessageBox, QProgressDialog, QPushButton, QVBoxLayout, QWidget,
)

from ..context import AppContext
from ..domain.errors import AppError, BusyError, InvalidInputError
from ..services.storage_service import Inventory, StorageService
from .widgets.common import Card

T = TypeVar("T")


def size_label(size: int) -> str:
    for unit, divisor in (("GiB", 1 << 30), ("MiB", 1 << 20), ("KiB", 1 << 10)):
        if size >= divisor:
            return f"{size/divisor:.1f} {unit}"
    return f"{size} B"


def run_check(parent: QWidget, ctx: AppContext, title: str, operation: Callable[[], T]) -> T:
    # 校验和解码放在后台，主线程继续处理播放器释放句柄等事件。
    def worker() -> T:
        try:
            return operation()
        finally:
            ctx.db.close()

    progress = QProgressDialog(title, "", 0, 0, parent)
    progress.setWindowTitle("存储管理")
    progress.setWindowModality(Qt.WindowModality.ApplicationModal)
    progress.setCancelButton(None)
    progress.setMinimumDuration(300)
    progress.setWindowFlag(Qt.WindowType.WindowCloseButtonHint, False)
    loop = QEventLoop()
    timer = QTimer()
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(worker)
        timer.timeout.connect(lambda: loop.quit() if future.done() else None)
        timer.start(35)
        progress.setValue(0)
        QTimer.singleShot(300, progress, lambda: progress.show() if not future.done() else None)
        loop.exec()
        timer.stop()
        progress.reset()
        progress.deleteLater()
        try:
            return future.result()
        except AppError:
            raise
        except Exception as exc:
            raise InvalidInputError("处理失败，请刷新后检查素材状态。") from exc


class CleanupDialog(QDialog):
    def __init__(self, parent: QWidget, title: str, description: str,
                 rows: list[tuple[str, int, str]], skipped: list[str]) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setMinimumSize(540, 344)
        self.resize(640, 410)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.setSpacing(12)
        detail = QLabel(description)
        detail.setWordWrap(True)
        layout.addWidget(detail)
        self.all = QCheckBox("全选")
        self.all.setChecked(True)
        layout.addWidget(self.all)
        self.items = QListWidget()
        self.items.setSelectionMode(QListWidget.SelectionMode.NoSelection)
        self.items.setWordWrap(True)
        for name, size, note in rows:
            item = QListWidgetItem(f"{name}    ·    {size_label(size)}" + (f"\n{note}" if note else ""))
            item.setToolTip(item.text())
            item.setData(Qt.ItemDataRole.UserRole, size)
            item.setCheckState(Qt.CheckState.Checked)
            self.items.addItem(item)
        layout.addWidget(self.items, 1)
        if skipped:
            label = QLabel(f"已跳过 {len(skipped)} 项。{skipped[0]}")
            label.setWordWrap(True)
            label.setTextFormat(Qt.TextFormat.PlainText)
            label.setToolTip("\n".join(skipped))
            layout.addWidget(label)
        row = QHBoxLayout()
        self.summary = QLabel()
        row.addWidget(self.summary, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel | QDialogButtonBox.StandardButton.Ok)
        self.confirm = buttons.button(QDialogButtonBox.StandardButton.Ok)
        self.confirm.setText("确认清理")
        self.confirm.setAutoDefault(False)
        cancel = buttons.button(QDialogButtonBox.StandardButton.Cancel)
        cancel.setText("取消")
        cancel.setDefault(True)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        row.addWidget(buttons)
        layout.addLayout(row)
        self.items.itemChanged.connect(self._update)
        self.all.clicked.connect(self._select_all)
        self._update()

    def selected(self) -> list[int]:
        return [i for i in range(self.items.count()) if self.items.item(i).checkState() == Qt.CheckState.Checked]

    def _select_all(self, checked: bool) -> None:
        self.items.blockSignals(True)
        for i in range(self.items.count()):
            self.items.item(i).setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
        self.items.blockSignals(False)
        self._update()

    def _update(self) -> None:
        indices = self.selected()
        total = sum(self.items.item(i).data(Qt.ItemDataRole.UserRole) for i in indices)
        self.summary.setText(f"已选 {len(indices)} 项    ·    预计释放 {size_label(total)}")
        self.confirm.setEnabled(bool(indices))
        self.all.setChecked(len(indices) == self.items.count())


class StoragePanel(Card):
    before_scan = Signal()
    releasing = Signal(str)
    removed = Signal(object)
    failed = Signal(str)

    def __init__(self, ctx: AppContext) -> None:
        super().__init__("存储管理")
        self.ctx = ctx
        self.summary = QLabel()
        self.summary.setObjectName("Hint")
        self.add_header_widget(self.summary)
        refresh = QPushButton("刷新")
        refresh.clicked.connect(self.refresh)
        self.add_header_widget(refresh)
        self.sizes = {}
        self.actions = {}
        for key, label, action in (
            ("original", "原始视频副本", "清理已剪辑原片"),
            ("clip", "教学短片", ""),
            ("image", "教学图片", ""),
            ("cache", "临时缓存", "清理缓存"),
            ("orphan", "无关联文件", "检查并清理"),
            ("other", "其他素材", ""),
        ):
            row = QHBoxLayout()
            name = QLabel(label)
            name.setMinimumHeight(32)
            row.addWidget(name, 2)
            self.sizes[key] = QLabel("—")
            row.addWidget(self.sizes[key], 2)
            if action:
                button = QPushButton(action)
                button.setMinimumWidth(146)
                button.clicked.connect(lambda checked=False, group=key: self.cleanup(group))
                self.actions[key] = button
                row.addWidget(button)
            else:
                keep = QLabel("保留")
                keep.setAlignment(Qt.AlignmentFlag.AlignCenter)
                keep.setObjectName("Hint")
                keep.setFixedWidth(146)
                row.addWidget(keep)
            self.add_layout(row)
        self.note = QLabel("清理前会核对引用并列出文件，导入前的原文件会保留。")
        self.note.setWordWrap(True)
        self.note.setObjectName("Hint")
        self.add(self.note)

    def _inventory(self) -> Inventory:
        self.before_scan.emit()
        return run_check(self, self.ctx, "正在统计本机媒体…", StorageService(self.ctx).inventory)

    def refresh(self) -> None:
        try:
            snapshot = self._inventory()
        except (AppError, OSError):
            self.note.setText("无法读取存储信息，请检查目录权限后刷新。")
            return
        sizes = snapshot.totals
        self.summary.setText("媒体占用  " + size_label(sum(sizes.values())))
        for key, label in self.sizes.items():
            count = sizes.get(key, 0)
            if key == "orphan":
                count += sizes.get("duplicate", 0)
            label.setText(size_label(count))
        self.actions["original"].setEnabled(bool(snapshot.originals))
        self.actions["cache"].setEnabled(bool(snapshot.disposable["cache"]))
        self.actions["orphan"].setEnabled(bool(snapshot.disposable["orphan"] or snapshot.disposable["duplicate"]))
        self.note.setText("重新剪辑需导入同一原文件。清理前会列出文件，未通过检查的素材将保留。"
                          + (f" 已跳过 {snapshot.skipped} 项不可用文件。" if snapshot.skipped else ""))

    def cleanup(self, group: str) -> None:
        try:
            if self.ctx.queue.active_ids():
                raise BusyError("请等待后台任务完成后再清理。")
            inventory = self._inventory()
            service = StorageService(self.ctx)
            if group == "original":
                self._originals(service, inventory)
            else:
                self._extras(service, inventory, group)
        except AppError as exc:
            QMessageBox.warning(self, "暂时无法清理", exc.message)
        finally:
            self.refresh()

    def _originals(self, service: StorageService, inventory: Inventory) -> None:
        plans, skipped = run_check(self, self.ctx, "正在检查关联卡片和教学短片…",
                                   lambda: service.check_batch(inventory.originals))
        if not plans:
            QMessageBox.information(self, "没有可清理的原片", "\n".join(skipped[:5]) or "没有已剪辑的原片。")
            return
        rows = [(entry.title, plan.original.size,
                 f"保留 {len(plan.cards)} 张卡片 · " + "、".join(c[1] for c in plan.cards))
                for entry, plan in plans]
        dialog = CleanupDialog(self, "清理已剪辑原片",
            "仅删除应用中的完整视频副本，保留卡片、短片、截图、位置和练习记录。"
            "重新剪辑或恢复编辑进度需要重新导入相同文件。请确认仍有原片备份。", rows, skipped)
        if not dialog.exec():
            return
        chosen = [plans[i] for i in dialog.selected()]
        for entry, _ in chosen:
            self.releasing.emit(entry.asset.id)
        try:
            done, errors = run_check(self, self.ctx, "正在释放视频副本…", lambda: service.release_batch(chosen))
        finally:
            for entry, _ in chosen:
                if self.ctx.assets_repo.is_released(entry.asset.id):
                    self.removed.emit(entry)
                else:
                    self.failed.emit(entry.asset.id)
        self._report(done, skipped + errors)

    def _extras(self, service: StorageService, inventory: Inventory, group: str) -> None:
        files = [(file, group) for file in inventory.disposable[group]]
        if group == "orphan" and inventory.disposable["duplicate"]:
            matches = run_check(self, self.ctx, "正在核对重复文件…",
                                lambda: service.duplicates(inventory.disposable["duplicate"]))
            files.extend((file, "duplicate") for file in matches)
        if not files:
            QMessageBox.information(self, "存储管理", "没有通过检查的可清理文件。")
            return
        rows = [(file.relative, file.size, "重复副本" if key == "duplicate" else "") for file, key in files]
        dialog = CleanupDialog(self, "清理缓存" if group == "cache" else "清理无关联文件",
            "将永久删除勾选的文件。已关联的教学内容、标注预览、工作台进度和地图缓存会保留。", rows, [])
        if dialog.exec():
            chosen = [files[i] for i in dialog.selected()]
            self._report(*run_check(self, self.ctx, "正在清理文件…", lambda: service.discard_batch(chosen)))

    def _report(self, done: list[int], errors: list[str]) -> None:
        message = f"已清理 {len(done)} 项，释放 {size_label(sum(done))}。"
        if errors:
            message += f"\n已跳过 {len(errors)} 项。\n" + "\n".join(errors[:4])
        QMessageBox.information(self, "清理结果", message)
