"""安全测试：URL 白名单、内网拦截、脱敏、路径防护。"""

from __future__ import annotations

import pytest

from app.domain.errors import UnsupportedUrlError
from app.safety.redaction import redact, redact_mapping, redact_url
from app.safety.url_validation import validate_url, validate_redirect_chain


@pytest.mark.parametrize(
    "url",
    [
        "https://www.bilibili.com/video/BV1xx411c7mD",
        "https://bilibili.com/video/BV1xx411c7mD?p=3",
        "http://b23.tv/abc123",
        "https://m.bilibili.com/video/BV1xx411c7mD",
    ],
)
def test_accepts_bilibili(url: str) -> None:
    parsed = validate_url(url)
    assert parsed.platform.value == "bilibili"


def test_extracts_bvid_and_part() -> None:
    parsed = validate_url("https://www.bilibili.com/video/BV1xx411c7mD?p=3")
    assert parsed.external_id == "BV1xx411c7mD"
    assert parsed.part_id == "3"


@pytest.mark.parametrize(
    "url",
    [
        "file:///C:/windows/win.ini",
        "ftp://example.com/a.mp4",
        "javascript:alert(1)",
        "https://www.youtube.com/watch?v=abc",
        "http://127.0.0.1:8080/video/BV1xx411c7mD",
        "http://localhost/video.mp4",
        "http://192.168.1.10/x",
        "http://10.0.0.5/x",
        "https://evil.com.attacker.net/video/BV1xx411c7mD",
        "",
    ],
)
def test_rejects_unsafe(url: str) -> None:
    with pytest.raises(UnsupportedUrlError):
        validate_url(url)


def test_redirect_revalidation_blocks_internal() -> None:
    with pytest.raises(UnsupportedUrlError):
        validate_redirect_chain("http://127.0.0.1/admin")
    with pytest.raises(UnsupportedUrlError):
        validate_redirect_chain("https://b23.tv/abc")  # 短链不得再次进入
    ok = validate_redirect_chain("https://www.bilibili.com/video/BV1xx411c7mD")
    assert ok.external_id == "BV1xx411c7mD"


def test_redaction_hides_tokens() -> None:
    text = "GET https://cdn.example.com/v.mp4?deadline=123&upsig=abcdef SESSDATA=xxx; bili_jct=yyy"
    out = redact(text)
    assert "abcdef" not in out
    assert "SESSDATA=xxx" not in out
    assert "<redacted>" in out


def test_redact_mapping() -> None:
    data = {"token": "secret-value", "url": "https://cdn/x?v=1&sign=abc", "ok": "fine"}
    out = redact_mapping(data)
    assert out["token"] == "<redacted>"
    assert "abc" not in out["url"]
    assert out["ok"] == "fine"


def test_redact_url_drops_query() -> None:
    assert redact_url("https://www.bilibili.com/video/BV1xx?p=2&t=3") == (
        "https://www.bilibili.com/video/BV1xx"
    )
