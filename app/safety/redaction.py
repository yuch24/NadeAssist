"""日志与错误信息脱敏。

原则（文档 6.3）：
* Cookie、token、签名 URL、DPAPI 密文一律不落日志、不进数据库。
* 视频直链常带 ``deadline`` / ``upsig`` / ``sign`` 等参数，必须截断。
"""

from __future__ import annotations

import re

_SENSITIVE_KEYS = (
    "cookie",
    "set-cookie",
    "authorization",
    "token",
    "access_token",
    "refresh_token",
    "csrf",
    "bili_jct",
    "sessdata",
    "buvid3",
    "deadline",
    "upsig",
    "uparams",
    "sign",
    "signature",
    "auth",
    "password",
    "secret",
)

_URL_WITH_QUERY = re.compile(r"(https?://[^\s?#]+)\?[^\s#]*")
_KV = re.compile(r"(?i)\b(" + "|".join(re.escape(k) for k in _SENSITIVE_KEYS) + r")=([^\s&;\"']+)")


def redact(text: str, *, max_length: int = 2000) -> str:
    """把敏感键值与带查询串的 URL 换成占位符。"""
    if not text:
        return ""
    result = _URL_WITH_QUERY.sub(r"\1?<redacted>", str(text))
    result = _KV.sub(lambda m: f"{m.group(1)}=<redacted>", result)
    if len(result) > max_length:
        result = result[:max_length] + "…"
    return result


def redact_mapping(data: dict) -> dict:
    out: dict = {}
    for key, value in (data or {}).items():
        if str(key).lower() in _SENSITIVE_KEYS:
            out[key] = "<redacted>"
        elif isinstance(value, str):
            out[key] = redact(value)
        elif isinstance(value, dict):
            out[key] = redact_mapping(value)
        else:
            out[key] = value
    return out


def redact_url(url: str | None) -> str | None:
    """仅保留 scheme+host+path，丢弃所有查询参数。"""
    if not url:
        return None
    from urllib.parse import urlparse

    try:
        parsed = urlparse(url)
    except ValueError:
        return "<invalid-url>"
    if not parsed.scheme:
        return redact(url)
    return f"{parsed.scheme}://{parsed.netloc}{parsed.path}"
