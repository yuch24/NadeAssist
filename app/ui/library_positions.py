"""详情页中的点位浏览、关联与连续补点。点位身份由地图、角色、楼层和精确图像坐标决定。"""
from __future__ import annotations

from PySide6.QtCore import Qt, QSignalBlocker

from ..domain.errors import AppError
from ..domain.models import Lineup

LABEL = {"start": "起点", "target": "落点"}
ROLES = {"start": ("start",), "target": ("target",), "both": ("start", "target")}


class LibraryPositions:
    def _detail_back(self) -> None:
        if self._batch_active:
            self._cancel_batch()
        elif self._annotate_mode:
            self._cancel_annotate()
        else:
            self.show_list()

    def _sync_detail(self) -> None:
        detail, batch, edit = self._detail_visible, self._batch_active, self._annotate_mode
        self.toolbar.setVisible(not detail)
        self.strip_holder.setVisible(not detail)
        self.detail_bar.setVisible(detail)
        self.detail_actions.setVisible(not batch and not edit)
        self.btn_edit.setVisible(not batch and not edit)
        self.back.setText("‹  返回详情" if batch or edit else "‹  返回列表")
        self.map_panel.setVisible(detail or not self.cards_mode.isChecked())
        self.map_panel.setMinimumWidth(332 if detail else 0)
        for button in (self.mode_start_button, self.mode_target_button, self.annotate_button):
            button.setVisible(not detail)
        self.assign.setVisible(detail and not edit and not batch)
        self.route_box.setVisible(detail and not edit and not batch)
        self.batch_button.setVisible(detail and not edit and not batch and self.radar.has_map())
        self.legend.setVisible(not detail)
        self.zoom_label.setVisible(not detail)
        self.manage_map.setVisible(not detail and not self.radar.has_map())
        self.batch.mode.setVisible(batch)
        self.pin_hint.setVisible(batch or edit)
        self._sync_media()
        self.map_title.setText("地图位置" if detail else self.ctx.maps.get(self._current_map_id).display_name)
        if detail and not (batch or edit):
            if not self.radar.has_map():
                self.assign.setText("导入底图")
            else:
                self.assign.setText("分配位置")
            if self.radar.has_map() and "复核" not in self._normal_map_state[0]:
                self.map_state.setText(self.ctx.maps.get(self._current_map_id).display_name)
        elif not (batch or edit):
            self.map_state.setText(self._normal_map_state[0])

    def _sync_media(self) -> None:
        gallery = self.teaching.quick_page
        data = self.teaching.data
        if data is None:
            return
        gallery.setVisible(bool(gallery.photos) and not data.has_video)
        has_row = bool(gallery.photos) and (data.has_video or len(gallery.photos) > 1)
        peers = (self._detail_visible and not self._annotate_mode and not self._batch_active
                 and self.related.count() > 1)
        tabs = has_row and peers
        self.media_tabs.setVisible(tabs)
        self.photo_tab.setText(f"教学图片  {len(gallery.photos)}")
        self.peers_tab.setText(self.related_title.text())
        gallery.row.setVisible(has_row and (not tabs or self.photo_tab.isChecked()))
        self.related_box.setVisible(peers and (not tabs or self.peers_tab.isChecked()))
        self.related_title.setVisible(not tabs)

    def _edit_point(self, role: str) -> None:
        if not self.radar.has_map():
            self._open_map_settings()
            return
        self._assign_position()
        if self._annotate_mode:
            self._set_annotate_role(role)

    def _map_cards(self) -> list[Lineup]:
        return [c for c in self.ctx.lineups.list_all() if c.map_id == self._current_map_id
                and c.review_status.value != "archived"]

    def _update_related(self, lineup: Lineup) -> None:
        # 列表筛选不能遗漏同点位的其他卡片；切换关联视频时复用本轮地图计算。
        if self._position_index is None:
            cards = self._map_cards()
            self._position_index = (cards, self._build_marks(cards))
        cards, self._detail_marks = self._position_index
        own = {m["role"]: self._point_key(m) for m in self._detail_marks if m["lineup_id"] == lineup.id}
        self._peers = {}
        for role, label in LABEL.items():
            ids = {m["lineup_id"] for m in self._detail_marks if self._point_key(m) == own.get(role)}
            self._peers[role] = [lineup] + [c for c in cards if c.id in ids and c.id != lineup.id]
            name = getattr(lineup, role + "_area")
            location = (name or "已标记") if role in own else "待分配"
            button = self.route_buttons[role]
            button.setText(f"{label}   {location[:8]}" + ("…" if len(location) > 8 else ""))
            button.setToolTip(f"{label} · {location}  点击调整")
        self._show_related()
        self.assign.setToolTip("可单独保存起点或落点，也可选择已有点位")

    def _switch_related(self) -> None:
        self._related_role = "target" if self._related_role == "start" else "start"
        self._show_related()

    def _show_related(self) -> None:
        other = "target" if self._related_role == "start" else "start"
        if len(self._peers[self._related_role]) < 2 and len(self._peers[other]) > 1:
            self._related_role, other = other, self._related_role
        cards = self._peers[self._related_role]
        self.related_title.setText(f"同{LABEL[self._related_role]}道具   {len(cards)}")
        self.related_switch.setVisible(len(self._peers[other]) > 1)
        self.related_switch.setText(f"查看同{LABEL[other]}  ·  {len(self._peers[other])}")
        self.related.populate(cards, {}, self._current_id)
        self._sync_media()

    def _start_batch(self) -> None:
        if not self._current_id or self._annotate_mode:
            return
        self.teaching.stop_playback()
        self._batch_active = True
        self._batch_from_list = False
        self._batch_points = {m["role"]: self._point_key(m)[1:] for m in self._detail_marks
                              if m["lineup_id"] == self._current_id}
        with QSignalBlocker(self.batch.mode):
            self.batch.mode.setCurrentIndex(1 if "start" not in self._batch_points
                                            and "target" in self._batch_points else 0)
        self.result_stack.setCurrentWidget(self.batch)
        self._sync_detail()
        self.radar.set_mode("browse")
        self._batch_mode_changed()

    def _batch_mode_changed(self) -> None:
        if not self._batch_active:
            return
        kind = self.batch.mode.currentData()
        roles = ROLES[kind]
        self.crumb.setText(self.ctx.maps.get(self._current_map_id).display_name + "   /   " + self.batch.mode.currentText())
        self.batch.info.setText({
            "start": "只补充缺失的起点，保留每张卡片原有的落点。",
            "target": "只补充缺失的落点，保留每张卡片原有的起点。",
            "both": "仅显示起点和落点都未分配的卡片。",
        }[kind])
        cards, labels = [], {}
        existing = set(self._manual_marks)
        other = "target" if kind == "start" else "start"
        for c in self._map_cards():
            if any((c.id, role) in existing or
                    (c.xyz_json if role == "start" else c.landing_json) for role in roles):
                continue
            cards.append(c)
            placed = (c.id, other) in existing or (c.xyz_json if other == "start" else c.landing_json)
            name = (getattr(c, other + "_area") or "已标记") if placed else "待分配"
            labels[c.id] = "起落点均待分配" if kind == "both" else f"{LABEL[other]}  ·  {name}"
        cards.sort(key=lambda c: c.id != self._current_id)
        if cards and cards[0].id == self._current_id:
            labels[self._current_id] = "当前卡片    ·    " + labels[self._current_id]
        self.batch.reset(cards, labels)
        if self._current_id in labels:
            self.batch.cards.marked.add(self._current_id)
            self.batch.update_count()
        self._batch_role = next((r for r in roles if r not in self._batch_points), roles[0])
        self._render_batch()

    def _render_batch(self) -> None:
        roles = ROLES[self.batch.mode.currentData()]
        marks = []
        used = set()
        for role in roles:
            if role in self._batch_points:
                floor, x, y = self._batch_points[role]
                marks.append(dict(role=role, section=floor, x=x, y=y, lineup_id="preview", label=LABEL[role]))
                used.add((role, floor, x, y))
        for mark in self._detail_marks:
            key = self._point_key(mark)
            if mark["role"] == self._batch_role and key not in used:
                marks.append(dict(mark, reference=True))
                used.add(key)
        self.radar.set_editable_roles(set(roles))
        self.batch.ready = all(r in self._batch_points for r in roles)
        self.radar.set_marks(marks, "preview", routes={"preview"})
        self.map_title.setText("选择" + LABEL[self._batch_role])
        self.pin_hint.setText("点击地图或已有点位选择" + LABEL[self._batch_role] +
                              "，拖动微调。仅保存二维图像标记（非世界坐标）。")
        self.batch.update_count()

    def _pick_batch(self, role: str, x: float, y: float, *, advance: bool = True) -> None:
        self._batch_points[role] = (self.radar.current_section(), x, y)
        if self.batch.mode.currentData() == "both" and advance:
            self._batch_role = "target" if role == "start" else "start"
        self._render_batch()

    def _close_batch(self) -> None:
        self._batch_active = False
        self.radar.set_editable_roles(set())
        self.radar.set_mode("browse")
        self.batch.cards.clear()
        self.batch.cards.marked.clear()

    def _cancel_batch(self) -> None:
        self._close_batch()
        if self._batch_from_list:
            self.show_list()
            self.refresh()
        else:
            self.open_lineup_detail(self._current_id)

    def _apply_batch(self) -> None:
        roles = ROLES[self.batch.mode.currentData()]
        if not self._batch_active or any(r not in self._batch_points for r in roles):
            return
        ids = [self.batch.cards.item(i).data(Qt.ItemDataRole.UserRole)
               for i in range(self.batch.cards.count())
               if self.batch.cards.item(i).data(Qt.ItemDataRole.UserRole) in self.batch.cards.marked]
        try:
            self.map_resources.assign_points(self._current_map_id, ids, {r: self._batch_points[r] for r in roles})
        except AppError as exc:
            self.batch.info.setText(exc.message)
            return
        follow = self.batch.follow.isChecked() and roles == ("start",)
        saved = self._current_id
        self._related_role = roles[0]
        self._close_batch()
        if self._batch_from_list:
            self.show_list()
        self.refresh()
        if not self._batch_from_list and self._current_id != saved:
            self.open_lineup_detail(saved)
        self.status_message(f"已为 {len(ids)} 张卡片分配位置")
        if follow:
            self._follow_ids = ids
            self._next_missing_target()

    def _next_missing_target(self) -> None:
        while self._follow_ids:
            lid = self._follow_ids.pop(0)
            card = self.ctx.lineups.get(lid)
            if card and not card.landing_json and (lid, "target") not in self._manual_marks:
                self.open_lineup_detail(lid)
                self._begin_annotate(lid)
                self._set_annotate_role("target")
                return
