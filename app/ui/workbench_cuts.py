"""工作台剪辑交互。区间预览与最终渲染使用同一个时间归并规则。"""
from __future__ import annotations

from PySide6.QtWidgets import QPushButton, QTableWidgetItem
from ..domain.models import Segment
from ..domain.enums import PhaseLabel
from ..domain.errors import AppError
from ..media.render import normalize_segments
from .widgets.frame_preview import format_ms


class CutControls:
    def _wire_cuts(self) -> None:
        editor = self.editor
        self._reset_cuts()
        editor.timeline.seek.connect(self._seek_source)
        editor.timeline.segment_edited.connect(self._edit_cut)
        editor.timeline.segment_deleted.connect(self._delete_cut)
        editor.timeline.range_finished.connect(self._finish_range)
        editor.undo_cut.clicked.connect(lambda: self._restore_cut(False))
        editor.redo_cut.clicked.connect(lambda: self._restore_cut(True))
        editor.preview_cut.toggled.connect(self._preview_cut)
        self.preview.playing_changed.connect(self._play_state)

    def _play_state(self, playing: bool) -> None:
        if not playing and self.editor.preview_cut.isChecked():
            self.editor.preview_cut.setChecked(False)

    def _seek_source(self, ms: int) -> None:
        self.editor.preview_cut.setChecked(False)
        self.preview.set_position(ms)

    def _plan(self) -> list[Segment]:
        if not self.asset_info or not self._effective_segments():
            return []
        try:
            return normalize_segments(self._effective_segments(), self.asset_info.duration_ms)
        except AppError:
            return []

    def _preview_cut(self, checked: bool) -> None:
        button = self.editor.preview_cut
        button.setText("结束预览" if checked else "预览成片")
        if checked:
            plan = self._plan()
            if not plan:
                button.setChecked(False)
                return
            self.preview.set_play_ranges([(seg.start_ms, seg.end_ms) for seg in plan])
            self.preview.play()
        else:
            self.preview.set_play_ranges([])
            self.preview.pause()

    def _cut_state(self):
        return (tuple(self.segments), self._in_point, self._out_point)

    def _reset_cuts(self) -> None:
        self.editor.preview_cut.setChecked(False)
        self.editor.timeline.selected_segment = -1
        self._undo_cuts, self._redo_cuts = [], []
        self._cut_snapshot = self._cut_state()
        self._update_cut_buttons()

    def _update_cut_buttons(self) -> None:
        self.editor.undo_cut.setEnabled(bool(self._undo_cuts))
        self.editor.redo_cut.setEnabled(bool(self._redo_cuts))

    def _checkpoint(self) -> None:
        self.editor.preview_cut.setChecked(False)
        self._undo_cuts.append(self._cut_snapshot)
        self._undo_cuts = self._undo_cuts[-60:]
        self._redo_cuts.clear()

    def _finish_range(self) -> None:
        if self._cut_state() != self._cut_snapshot:
            self._checkpoint()
            self._refresh_segments()

    def _restore_cut(self, redo: bool) -> None:
        history, target = self._undo_cuts, self._redo_cuts
        if redo:
            history, target = target, history
        if not history:
            return
        self.editor.preview_cut.setChecked(False)
        target.append(self._cut_state())
        segments, self._in_point, self._out_point = history.pop()
        self.segments = list(segments)
        self.editor.timeline.selected_segment = -1
        self._refresh_range_labels()
        self._refresh_segments()

    def _edit_cut(self, index: int, start: int, end: int) -> None:
        if 0 <= index < len(self.segments) and start < end:
            self._checkpoint()
            self.segments[index] = Segment(start, end, self.segments[index].phase)
            self._refresh_segments()

    def _delete_cut(self, index: int) -> None:
        if 0 <= index < len(self.segments):
            self._checkpoint()
            del self.segments[index]
            self.editor.timeline.selected_segment = -1
            self._refresh_segments()

    def _render_chips(self) -> None:
        layout = self.editor.chips
        while layout.count():
            layout.takeAt(0).widget().deleteLater()
        for i, seg in enumerate(self.segments):
            label = f"{i+1:02}   {format_ms(seg.start_ms)} – {format_ms(seg.end_ms)}"
            chip = QPushButton(label)
            chip.setToolTip("定位此段，可拖动蓝色边界调整，按 Delete 删除")
            chip.clicked.connect(lambda _=False, row=i: self._select_cut(row))
            chip.setStyleSheet("QPushButton {background:#152e48; border:1px solid #31638c; padding:5px 8px;} QPushButton:hover {border-color:#38a5ff;}")
            layout.addWidget(chip)
            close = QPushButton("×")
            close.setFixedWidth(26)
            close.setStyleSheet("padding: 4px;")
            close.setToolTip(f"移除第 {i+1} 段")
            close.clicked.connect(lambda _=False, row=i: self._delete_cut(row))
            layout.addWidget(close)

    def _select_cut(self, index: int) -> None:
        if 0 <= index < len(self.segments):
            self._seek_source(self.segments[index].start_ms)
            timeline = self.editor.timeline
            timeline.selected_segment = index
            timeline.setFocus()
            timeline.update()
            self.segment_table.selectRow(index)

    def _on_preview_position(self, ms: int) -> None:
        self.editor.timeline.set_position(ms)
        self.editor.timecode_label.setText(format_ms(ms))
        if not self._restoring:
            self.editor.timeline.set_range(self._in_point, self._out_point)

    def _on_timeline_range(self, start: int, end: int) -> None:
        self._in_point, self._out_point = start, end
        self._refresh_range_labels()

    def _refresh_range_labels(self) -> None:
        editor = self.editor
        if self._out_point > self._in_point:
            editor.in_label.setText("入点 " + format_ms(self._in_point))
            editor.out_label.setText("出点 " + format_ms(self._out_point))
            editor.length_label.setText("时长 " + format_ms(self._out_point - self._in_point))
        else:
            editor.in_label.setText("入点 " + format_ms(self._in_point) if self._in_point else "入点 —")
            editor.out_label.setText("出点 —")
            editor.length_label.setText("")
        editor.timeline.set_range(self._in_point, self._out_point)

    def set_in_point(self, ms: int) -> None:
        self._checkpoint()
        self._in_point = max(0, int(ms))
        self._refresh_range_labels()
        self._refresh_segments()

    def set_out_point(self, ms: int) -> None:
        self._checkpoint()
        self._out_point = max(0, int(ms))
        self._refresh_range_labels()
        self._refresh_segments()

    def _mark_in(self) -> None:
        if self.state is not type(self.state).EDITING:
            return
        self.set_in_point(self.preview.position())

    def _mark_out(self) -> None:
        if self.state is not type(self.state).EDITING:
            return
        self.set_out_point(self.preview.position())

    def _clear_range(self) -> None:
        self._checkpoint()
        self._in_point = self._out_point = 0
        self._refresh_range_labels()
        self._refresh_segments()

    def _effective_segments(self) -> list[Segment]:
        """保存/渲染真正使用的区间。

        简单模式：没有显式加入的区间时，直接用当前 I/O；
        高级模式：使用用户在列表里维护的多区间（保持顺序，用于拼接）。
        """
        if self.segments:
            return list(self.segments)
        if self._out_point > self._in_point:
            phase = PhaseLabel.parse(self.phase_combo.currentData(), PhaseLabel.KEEP)
            return [Segment(self._in_point, self._out_point, phase)]
        return []

    def _toggle_advanced_ranges(self, checked: bool) -> None:
        self.editor.segment_table.setVisible(checked)
        self.editor.segment_actions.setVisible(checked)
        self.editor.advanced_ranges_button.setText("收起拼接列表" if checked else "多区间拼接")
        self._refresh_segments()

    def _toggle_advanced(self, checked: bool) -> None:
        self.editor.advanced_panel.setVisible(checked)
        self.editor.advanced_toggle.setText("收起选项  −" if checked else "点位、投掷方式与更多选项  +")

    def _keep_range(self) -> None:
        if self._out_point <= self._in_point:
            self.status_message("先在时间轴选择第一段，再点「保留此段」；随后选择第二段并再次保留")
            return
        self._add_segment(append=True)
        self.status_message("区间已保留。继续选择下一段并保留，保存时会把列表中的各段拼合")

    def _add_segment(self, *, append: bool = False) -> None:
        if self.asset_info is None:
            self.status_message("请先导入素材")
            return
        if self._out_point <= self._in_point:
            self.status_message("请先标记入点与出点（出点必须晚于入点）")
            return
        phase = PhaseLabel.parse(self.phase_combo.currentData(), PhaseLabel.KEEP)
        self._checkpoint()
        if append or self.editor.advanced_ranges_button.isChecked():
            self.segments.append(Segment(self._in_point, self._out_point, phase))
        else:
            # 简单模式：一个道具就是一个区间，重复点击只会替换
            self.segments = [Segment(self._in_point, self._out_point, phase)]
        self._in_point = self._out_point = 0
        self._refresh_range_labels()
        self._refresh_segments()

    def _remove_segment(self) -> None:
        rows = self.segment_table.selectionModel().selectedRows() if self.segment_table.selectionModel() else []
        if not rows:
            return
        index = rows[0].row()
        self._delete_cut(index)

    def _clear_segments(self) -> None:
        self._checkpoint()
        self.segments.clear()
        self._in_point = self._out_point = 0
        self._refresh_segments()
        self._refresh_range_labels()

    def _refresh_segments(self) -> None:
        table = self.segment_table
        effective = self._effective_segments()
        table.setRowCount(len(effective))
        total = 0
        for row, segment in enumerate(effective):
            total += segment.duration_ms
            table.setItem(row, 0, QTableWidgetItem(str(row + 1)))
            table.setItem(row, 1, QTableWidgetItem(format_ms(segment.start_ms)))
            table.setItem(row, 2, QTableWidgetItem(format_ms(segment.end_ms)))
            table.setItem(
                row,
                3,
                QTableWidgetItem(f"{format_ms(segment.duration_ms)} · {segment.phase.label}"),
            )
            table.setRowHeight(row, 26)
        plan = self._plan()
        total = sum(seg.duration_ms for seg in plan)
        self.editor.preview_cut.setEnabled(bool(plan))
        if not effective:
            text = ""
        elif not plan:
            text = "区间无效，请检查起止时间"
        else:
            text = f"{len(plan)} 段 · 共 {format_ms(total)}"
            if self.segments and self._out_point > self._in_point:
                text += " · 新区间尚未保留"
        self.segment_summary.setText(text)
        self.editor.timeline.set_segments(self.segments)
        self._render_chips()
        self._cut_snapshot = self._cut_state()
        self._update_cut_buttons()
