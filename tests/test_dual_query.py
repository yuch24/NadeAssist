"""真实回环 HTTP、临时数据库及合成素材，不需要 Steam、手机或外部服务器。"""
from __future__ import annotations

import json
import os
from http.client import HTTPConnection
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from app.domain.enums import MediaRole, ReviewStatus
from app.domain.errors import InvalidInputError
from app.domain.models import LineupDraft, LineupMedia, Segment
from app.game.key_bindings import binding_status
from app.services.clip_service import ClipService
from app.services.import_service import MediaImportService
from app.services.map_resource_service import MapResourceService
from app.services.mobile_query import MobileQuery, byte_range, is_lan
from app.services.personal_guides import PersonalGuideService
from app.services.quick_lookup import QuickLookup
from app.ui.mobile_dialog import phone_pages, qr_image
from tests.conftest import requires_ffmpeg
from tests.test_v12 import imported_map


@pytest.fixture()
def phone(ctx):
    svc = MobileQuery(ctx, phone_pages())
    svc.start("127.0.0.1")
    try:
        yield svc
    finally:
        svc.stop()


def request(svc, path, cookie="", code="", **headers):
    conn = HTTPConnection("127.0.0.1", svc.server.server_port, timeout=4)
    try:
        if code:
            headers["X-Nade-Pair"] = "1"
        if cookie:
            headers["Cookie"] = cookie
        conn.request("POST" if code else "GET", path, body=code or None, headers=headers)
        resp = conn.getresponse()
        return resp.status, dict(resp.getheaders()), resp.read()
    finally:
        conn.close()


def pair(svc) -> str:
    pin = svc.code
    status, headers, _ = request(svc, "/pair", code=pin)
    assert status == 204 and not svc.code
    assert request(svc, "/pair", code=pin)[0] == 403
    assert "HttpOnly" in headers["Set-Cookie"]
    return headers["Set-Cookie"].split(";")[0]


def test_local_only(ctx, tmp_path: Path):
    assert all(is_lan(ip) for ip in ("192.168.0.1", "10.0.0.2", "172.31.1.1"))
    for ip in ("0.0.0.0", "8.8.8.8", "172.32.0.1", "::", "bad"):
        with pytest.raises(InvalidInputError):
            MobileQuery(ctx, {}).start(ip)
    with pytest.raises(InvalidInputError):
        ctx.map_resources.absolute("../mapcache_elsewhere/x")
    f = tmp_path / "userdata/123/730/local/cfg/cs2_user_keys_0_slot0.vcfg"
    f.parent.mkdir(parents=True)
    f.write_text('"F10" "test"\n"F8" ""', encoding="utf-8")
    assert "已绑定" in binding_status("f10", [tmp_path])
    assert "未发现" in binding_status("F8", [tmp_path])


def test_pairing_and_revocation(phone):
    assert request(phone, "/")[0] == request(phone, "/mobile.js")[0] == 200
    assert request(phone, "/catalog")[0] == 401
    assert request(phone, "/pair", code=phone.code, Origin="http://example.org")[0] == 403
    assert request(phone, "/catalog", Host="example.org")[0] == 403
    cookie = pair(phone)
    assert request(phone, "/catalog", cookie)[0] == 200
    assert request(phone, "/../nadeassist.db", cookie)[0] == 404
    assert request(phone, "/media?id=../../&role=clip", cookie)[0] == 404
    phone.deadline = 0
    assert request(phone, "/catalog", cookie)[0] == 401
    phone.start("127.0.0.1")
    assert request(phone, "/catalog", cookie)[0] == 401
    phone.stop()
    assert not phone.server and not phone.session and not phone.code


def test_pairing_attempt_limit(phone):
    code = phone.code
    for _ in range(6):
        assert request(phone, "/pair", code="12345678" if code != "12345678" else "87654321")[0] == 403
    assert request(phone, "/pair", code=code)[0] == 403


def test_published_only_and_changes(ctx, phone):
    mid = ctx.maps.find_by_name("de_mirage").id
    draft = ctx.lineups.create(LineupDraft(map_id=mid, name="草稿"))
    card = ctx.lineups.create(LineupDraft(map_id=mid, name="测试卡片", instructions="说明", tags=["测试"]))
    ctx.lineups.set_review_status(card, ReviewStatus.PUBLISHED)
    ctx.lineups.set_favorite(card, True)
    pack = PersonalGuideService(ctx).save_pack(name="常用", map_id=mid, lineup_ids=[draft, card],
                                               profile="practice", budget=8)
    assert len(QuickLookup(ctx).cards(mid, favorite=True, pack=pack["id"])) == 1
    cookie = pair(phone)
    body = request(phone, f"/list?id={mid}", cookie)[2]
    assert draft.encode() not in body and b"source" not in body
    data = json.loads(body)
    assert len(data["cards"]) == 1 and data["packs"][0]["ids"] == [card]
    assert not data["floors"]
    assert request(phone, "/detail?id=" + draft, cookie)[0] == 404
    assert json.loads(request(phone, "/detail?id=" + card, cookie)[2])["instructions"] == "说明"
    ctx.lineups.set_review_status(card, ReviewStatus.ARCHIVED)
    assert request(phone, "/detail?id=" + card, cookie)[0] == 404
    assert not json.loads(request(phone, "/catalog", cookie)[2])["maps"]


@requires_ffmpeg
def test_map_and_hotkeys(ctx, phone, imported_map):
    from app.ui.main_window import MainWindow
    app = QApplication.instance() or QApplication([])
    service, info, _ = imported_map
    ids = []
    for i in range(2):
        lid = ctx.lineups.create(LineupDraft(map_id=info.id, name=f"查询{i}"))
        ctx.lineups.set_review_status(lid, ReviewStatus.PUBLISHED)
        service.set_manual_mark(info.id, lid, "start", .3, .4)
        service.set_manual_mark(info.id, lid, "target", .6, .6, "lower")
        ids.append(lid)
    ctx.lineups.set_favorite(ids[0], True)
    cookie = pair(phone)
    data = json.loads(request(phone, f"/list?id={info.id}", cookie)[2])
    assert set(data["floors"]) == {"default", "lower"} and len(data["points"]) == 4
    assert request(phone, f"/radar?id={info.id}&floor=lower", cookie)[2].startswith(b"\x89PNG")
    assert request(phone, f"/radar?id={info.id}&floor=bogus", cookie)[0] == 404
    window = MainWindow(ctx)
    window.show()
    w = window.library_page
    w.select_map(info.id)
    window.nav.setCurrentRow(1)
    window.hotkey.activated.emit()
    app.processEvents()
    assert window.nav.currentRow() == 0 and w.radar.has_map() and w.cards.count() == 2
    assert {m["role"] for m in w.radar._marks} == {"start"}
    w.mode_target_button.click()
    w._switch_floor("lower")
    assert w.radar.current_section() == "lower" and w.cards.count() == 2
    w.fav_check.click()
    assert w._hits == ids[:1]
    w.cards_mode.click()
    assert w.map_panel.isHidden()
    window.show_library()
    assert w.map_panel.isVisible() and w.cards.count() == 2 and w.mode_start_button.isChecked()
    window.close()


@requires_ffmpeg
def test_real_mobile_clip_and_range(ctx, phone, sample_video, tmp_path):
    source, _ = MediaImportService(ctx).import_local(sample_video)
    clip = ClipService(ctx).render_clip(source.id, [Segment(500, 2500)], name="教学")
    mid = ctx.maps.find_by_name("de_mirage").id
    lid = ctx.lineups.create(LineupDraft(map_id=mid, name="短片",
        media=[LineupMedia(source.id, MediaRole.THROW, 0), LineupMedia(clip.id, MediaRole.THROW, 1)]))
    ctx.lineups.set_review_status(lid, ReviewStatus.PUBLISHED)
    cookie = pair(phone)
    path = "/media?id=" + lid + "&role=clip"
    status, headers, body = request(phone, path, cookie)
    assert status == 200 and headers["Content-Type"] == "video/mp4"
    assert body == ctx.assets.absolute(clip.relative_path).read_bytes()
    received = tmp_path / "mobile.mp4"
    received.write_bytes(body)
    info = ctx.probe.probe(received)
    assert 1850 <= info.duration_ms <= 2150 and info.has_audio and (info.width, info.height) == (320, 240)
    code, head, part = request(phone, path, cookie, Range="bytes=4-20")
    assert code == 206 and part == body[4:21] and head["Content-Range"] == f"bytes 4-20/{len(body)}"
    assert request(phone, path, cookie, Range="bytes=999999999-")[0] == 416
    assert byte_range("bytes=-8", 30) == (22, 29)
    ctx.lineups.set_review_status(lid, ReviewStatus.DRAFT)
    assert request(phone, path, cookie)[0] == 404


def test_mobile_entry_and_shutdown(ctx):
    from app.ui.main_window import MainWindow
    app = QApplication.instance() or QApplication([])
    w = MainWindow(ctx)
    w.show()
    app.processEvents()
    assert not hasattr(w, "quick_button")
    w.nav.setCurrentRow(2)
    w.show_library()
    assert w.library_page.isVisible()
    w.phone_button.click()
    dlg = w.mobile_dialog
    assert dlg.service.server is None
    dlg.interfaces.clear()
    dlg.interfaces.addItem("仅回环测试", "127.0.0.1")
    dlg.toggle()
    assert dlg.service.code and dlg.service.remaining()
    pair(dlg.service)
    dlg.tick()
    assert dlg.pin.isHidden() and not dlg.pin.text()
    w.close()
    assert dlg.service.server is None and not dlg.service.session


def test_break_shortcut_and_settings(ctx, monkeypatch):
    from app.ui import break_plugin
    from app.ui.main_window import MainWindow
    app = QApplication.instance() or QApplication([])
    window = MainWindow(ctx)
    app.processEvents()
    plugin = window.break_plugin
    assert not plugin.enabled and not plugin.browser
    assert "冲突" in plugin.configure(True, "F8", "抖音", "f8")
    monkeypatch.setattr(break_plugin, "_edge_path", lambda: Path("msedge.exe"))
    monkeypatch.setattr(plugin.key, "register", lambda s, hotkey_id: hotkey_id == 2)
    assert not plugin.configure(True, "F9", "哔哩哔哩", "F8")
    assert plugin.enabled and plugin.site == "哔哩哔哩"
    settings = window.settings_page
    settings.hotkey_enabled_check.setChecked(True)
    settings.hotkey_combo.setCurrentText("F9")
    settings._apply_hotkey()
    assert "冲突" in settings.hotkey_hint.text()
    assert not plugin.configure(False, "F9", "抖音", "F8")
    assert not plugin.enabled
    window.close()


def test_optional_qr():
    app = QApplication.instance() or QApplication([])
    pix = qr_image("http://127.0.0.1:15555/#12345678")
    if pix is not None:
        assert not pix.isNull() and pix.width() == pix.height() and pix.width() >= 160



@requires_ffmpeg
def test_missing_floor_does_not_show_other_floor(ctx, imported_map):
    _, info, _ = imported_map
    lookup = QuickLookup(ctx)
    floors = lookup.floors(info.id)
    assert "lower" in floors and "default" in floors
    floors["lower"].unlink()  # 临时测试生成的第二层色块
    assert set(lookup.floors(info.id)) == {"default"}


@pytest.mark.skipif(os.name != "nt", reason="Windows 热键接口")
def test_hotkey_conflict_preserves_old_registration(monkeypatch):
    from app.ui import hotkey
    app = QApplication.instance() or QApplication([])
    calls = []
    class Keys:
        def RegisterHotKey(self, hwnd, ident, flags, vk):
            calls.append(("register",ident))
            return vk != 0x78

        def UnregisterHotKey(self, hwnd, ident):
            calls.append(("release",ident))
            return True

    monkeypatch.setattr(hotkey.ctypes, "WinDLL", lambda *a, **kw: Keys())
    mgr = hotkey.HotkeyManager()
    assert mgr.register("F8")
    assert not mgr.register("F9")
    assert mgr._registered == [1] and ("release",1) not in calls
    mgr.unregister()
    assert calls[-1] == ("release",1)
