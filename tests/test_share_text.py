"""V1.6.1 模块三：B 站整段分享文案识别（纯函数 + 工作台联动）。"""

from __future__ import annotations

import os
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication  # noqa: E402

from app.domain.errors import UnsupportedUrlError  # noqa: E402
from app.safety.share_text import parse_bilibili_share_text  # noqa: E402
from app.safety.url_validation import canonical_video_url, validate_url  # noqa: E402

U = "https://www.bilibili.com/video/BV1jnQrBrEVb"
DEMO_TEXT = (
    "【禁止干拉！炙热沙城Dust2最新全图必学道具！从新手到魔王全覆盖！】"
    "https://www.bilibili.com/video/BV1jnQrBrEVb?vd_source=DEMO"
)


def _err(fn, *args) -> str:
    with pytest.raises(UnsupportedUrlError) as info:
        fn(*args)
    return info.value.message


# ---------------------------------------------------------------------------
# 纯文本识别
# ---------------------------------------------------------------------------
def test_b01_full_share_text_with_title() -> None:
    parsed = parse_bilibili_share_text(DEMO_TEXT)
    assert parsed.url == U
    assert parsed.external_id == "BV1jnQrBrEVb"


def test_b02_plain_urls_and_trailing_punctuation() -> None:
    for text in (
        U,
        U + "。",
        U + "，复制后打开",
        U.replace("www.", "m."),
        U.replace("https://", "http://"),
        "复制后打开：" + U,
    ):
        assert parse_bilibili_share_text(text).url == U, text


def test_b03_multiline_part_and_tracking() -> None:
    text = "标题第一行\n" + U + "?p=3&vd_source=DEMO 复制后打开"
    parsed = parse_bilibili_share_text(text)
    assert parsed.url == U + "?p=3"
    assert parsed.part_id == "3"


def test_b04_short_link_between_punctuation() -> None:
    parsed = parse_bilibili_share_text("【示例】https://b23.tv/AbC123，复制后打开")
    assert parsed.url == "https://b23.tv/AbC123"
    assert parsed.is_short_link is True


def test_b05_chat_escaped_url() -> None:
    text = "https\\://www\\.bilibili\\.com/video/BV1jnQrBrEVb?vd_source=DEMO"
    assert parse_bilibili_share_text(text).url == U


def test_b06_markdown_and_duplicate_tracking_links() -> None:
    text = f"[点击观看]({U}?vd_source=A) 和 {U}?vd_source=B 是同一个视频"
    parsed = parse_bilibili_share_text(text)
    assert parsed.url == U


def test_b07_multiple_videos_or_parts_rejected() -> None:
    other = "https://www.bilibili.com/video/BV1xx411c7mD"
    assert "多个链接" in _err(parse_bilibili_share_text, f"{U} 和 {other}")
    assert "多个链接" in _err(parse_bilibili_share_text, f"{U}?p=1 {U}?p=2")


def test_b08_bad_inputs_rejected_without_network() -> None:
    assert "没有找到" in _err(parse_bilibili_share_text, "【只有中文标题】")
    assert "请先粘贴" in _err(parse_bilibili_share_text, "   ")
    assert "过长" in _err(parse_bilibili_share_text, "x" * 9000)
    assert "编号" in _err(parse_bilibili_share_text, "https://www.bilibili.com/video/BV123")
    assert "分 P" in _err(parse_bilibili_share_text, U + "?p=abc")
    assert "分 P" in _err(parse_bilibili_share_text, U + "?p=0")


def test_b09_security_boundaries() -> None:
    assert "B 站" in _err(parse_bilibili_share_text, "https://evil.com/video/BV1jnQrBrEVb")
    assert "内网" in _err(parse_bilibili_share_text, "http://127.0.0.1/video/BV1jnQrBrEVb")
    assert "用户信息" in _err(parse_bilibili_share_text, "https://u:p@www.bilibili.com/video/BV1jnQrBrEVb")
    assert "端口" in _err(parse_bilibili_share_text, "https://www.bilibili.com:8443/video/BV1jnQrBrEVb")
    assert "B 站" in _err(parse_bilibili_share_text, "ftp://www.bilibili.com/video/BV1jnQrBrEVb")
    # 外站参数里嵌目标地址，不能被当作有效视频
    assert "B 站" in _err(
        parse_bilibili_share_text, "https://evil.com/?u=https://www.bilibili.com/video/BV1jnQrBrEVb"
    )


def test_b13_legacy_av_and_player_bvid() -> None:
    av = parse_bilibili_share_text("https://www.bilibili.com/video/av170001")
    assert av.external_id == "av170001"
    player = parse_bilibili_share_text(
        "https://player.bilibili.com/player.html?bvid=BV1jnQrBrEVb&page=2"
    )
    assert player.external_id == "BV1jnQrBrEVb"
    # 标题里出现 BV 号但没有链接，不应被当作视频
    assert "没有找到" in _err(parse_bilibili_share_text, "推荐 BV1jnQrBrEVb 这个视频")


def test_canonical_video_url_drops_tracking() -> None:
    parsed = validate_url(U + "?vd_source=x&spm_id_from=333&share_source=copy")
    assert canonical_video_url(parsed) == U
    parsed_p = validate_url(U + "?p=02")
    assert canonical_video_url(parsed_p) == U + "?p=2"


# ---------------------------------------------------------------------------
# 短链受控展开
# ---------------------------------------------------------------------------
class _FakeResponse:
    def __init__(self, url: str) -> None:
        self._url = url

    def geturl(self) -> str:
        return self._url

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _make_opener(responses):
    import urllib.error

    class _Opener:
        def __init__(self, items):
            self.items = list(items)

        def open(self, request, timeout=15):
            item = self.items.pop(0)
            if isinstance(item, tuple):
                code, location = item
                raise urllib.error.HTTPError(
                    request.full_url, code, "redirect", {"Location": location}, None
                )
            return _FakeResponse(item)

    return _Opener(responses)


def _service(ctx):
    from app.services.import_service import MediaImportService

    return MediaImportService(ctx)


def test_b04_short_link_expands_to_canonical(ctx, monkeypatch) -> None:
    monkeypatch.setattr("app.safety.url_validation.resolve_public_ip", lambda host: True)
    monkeypatch.setattr(
        "app.services.import_service._no_redirect_opener",
        lambda: _make_opener([(302, U + "?p=2&vd_source=DEMO")]),
    )
    final = _service(ctx)._expand_short_link("https://b23.tv/AbC123")
    assert final.startswith(U + "?p=2")


def test_b10_short_link_blocks_forbidden_target(ctx, monkeypatch) -> None:
    monkeypatch.setattr("app.safety.url_validation.resolve_public_ip", lambda host: True)
    with pytest.raises(UnsupportedUrlError) as info:
        monkeypatch.setattr(
            "app.services.import_service._no_redirect_opener",
            lambda: _make_opener([(302, "https://evil.com/steal")]),
        )
        _service(ctx)._expand_short_link("https://b23.tv/AbC123")
    assert "未允许" in info.value.message or "B 站" in info.value.message


def test_b10_short_link_loop_and_hop_limit(ctx, monkeypatch) -> None:
    monkeypatch.setattr("app.safety.url_validation.resolve_public_ip", lambda host: True)
    monkeypatch.setattr(
        "app.services.import_service._no_redirect_opener",
        lambda: _make_opener([(302, "https://b23.tv/AbC123")]),
    )
    with pytest.raises(UnsupportedUrlError) as info:
        _service(ctx)._expand_short_link("https://b23.tv/AbC123")
    assert "连续" in info.value.message

    # 有效目标只校验一次即返回，不会自动访问后续地址
    monkeypatch.setattr(
        "app.services.import_service._no_redirect_opener",
        lambda: _make_opener([(302, U + "?p=2")]),
    )
    assert _service(ctx)._expand_short_link("https://b23.tv/AbC123").startswith(U)


# ---------------------------------------------------------------------------
# 工作台联动
# ---------------------------------------------------------------------------
@pytest.fixture(scope="module")
def qt_app():
    from app.ui.theme import apply_theme

    app = QApplication.instance() or QApplication([])
    apply_theme(app)
    return app


def _window(ctx):
    from app.ui.main_window import MainWindow

    window = MainWindow(ctx)
    window.show()
    QApplication.processEvents()
    return window


def test_workbench_accepts_full_share_text(qt_app, ctx) -> None:
    window = _window(ctx)
    page = window.workbench_page
    submitted: list[tuple] = []
    page._submit = lambda kind, data, heavy=True, label="": (  # type: ignore[assignment]
        submitted.append((kind, dict(data))) or "job_test"
    )
    page._resolve_url_text(DEMO_TEXT)
    assert len(submitted) == 1
    kind, data = submitted[0]
    assert data["url"] == U
    assert "vd_source" not in data["url"]
    # 输入框回填规范地址
    assert page.empty_view.url() == U
    window.close()


def test_workbench_multilink_does_not_submit(qt_app, ctx) -> None:
    window = _window(ctx)
    page = window.workbench_page
    submitted: list[tuple] = []
    page._submit = lambda kind, data, heavy=True, label="": submitted.append((kind, data)) or "job"  # type: ignore[assignment]
    before = page.state
    page._resolve_url_text(f"{U} 和 https://www.bilibili.com/video/BV1xx411c7mD")
    assert submitted == []
    assert page.state == before
    assert "多个链接" in page.empty_view.hint_label.text()
    window.close()


def test_workbench_bad_text_keeps_draft_and_state(qt_app, ctx) -> None:
    window = _window(ctx)
    page = window.workbench_page
    submitted: list[tuple] = []
    page._submit = lambda kind, data, heavy=True, label="": submitted.append((kind, data)) or "job"  # type: ignore[assignment]
    epoch = page._source_epoch
    page._resolve_url_text("【只有标题，没有链接】")
    assert submitted == []
    assert page._source_epoch == epoch
    assert page.state.value == "empty"
    window.close()


def test_workbench_input_change_unchecks_rights_and_preview(qt_app, ctx) -> None:
    window = _window(ctx)
    page = window.workbench_page
    page.resolved_view.rights_check.setChecked(True)
    page._on_input_changed("https://www.bilibili.com/video/BV1xx411c7mD")
    assert page.resolved_view.rights_check.isChecked() is False
    window.close()


def test_paste_multiline_into_single_line_edit(qt_app, ctx) -> None:
    window = _window(ctx)
    page = window.workbench_page
    edit = page.empty_view.url_edit
    edit.setFocus()
    QApplication.processEvents()
    # 模拟带换行的粘贴：换行应折叠为空格，而不是只取第一行。
    # 用 clipboard().setText 让 Qt 持有数据，避免 Python 持有的 QMimeData 在退出时崩溃。
    from PySide6.QtGui import QGuiApplication

    QGuiApplication.clipboard().setText("标题\n" + U + "?vd_source=DEMO\n复制后打开")
    edit.clear()
    edit.paste()
    assert U in edit.text()
    assert "\n" not in edit.text()
    window.close()


def test_bookmark_stores_canonical_without_tracking(qt_app, ctx) -> None:
    from app.services.import_service import MediaImportService

    source = MediaImportService(ctx).bookmark(
        U + "?vd_source=SECRET_TRACKING&share_source=copy", title="书签"
    )
    assert source.canonical_url == U
    assert "SECRET_TRACKING" not in source.canonical_url
