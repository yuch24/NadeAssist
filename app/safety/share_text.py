r"""从用户粘贴的整段分享文案中提取唯一的 B 站视频地址。

只做纯文本解析，**不发起任何网络请求**：

* 接受整段复制的中文分享文案（标题 + 链接 + 跟踪参数 + 说明）；
* 兼容 Markdown 链接、`<https://…>` 自动链接、聊天工具产生的 `https\://` 转义；
* 只保留唯一的规范视频地址（保留合法分 P，丢弃 vd_source 等跟踪参数）；
* 多个不同视频/分 P、外站地址、私网地址、危险协议一律拒绝。

真正的长链校验仍由 :func:`app.safety.url_validation.validate_url` 负责，
本模块只负责「把文案切成一个干净候选」，避免把安全边界做成任意文本搜索。
"""

from __future__ import annotations

import re
import unicodedata

from ..domain.errors import UnsupportedUrlError
from .url_validation import ParsedSourceUrl, validate_url

#: 整段分享文案允许的最大长度（标题 + 链接 + 说明）。
MAX_SHARE_TEXT = 8192
#: 单个链接的长度上限，与 validate_url 保持一致。
MAX_URL_LENGTH = 2000

#: 候选链接：http(s) URL，允许聊天转义形式 `https\://`，遇到空白/引号/中文标点即结束。
_CANDIDATE_RE = re.compile(
    r"https?\\?://[^\s<>\"“”‘’《》【】，。；：！？、（）\u4e00-\u9fff]+",
    re.IGNORECASE,
)
#: Markdown 链接：[显示文字](https://…)
_MARKDOWN_RE = re.compile(r"\[[^\]]*\]\(\s*(https?\\?://[^)\s]+)\s*\)", re.IGNORECASE)
#: 自动链接：<https://…>
_ANGLE_RE = re.compile(r"<\s*(https?\\?://[^>\s]+)\s*>", re.IGNORECASE)

#: 中文/全角句末标点，只在候选边界清理，不修改 URL 内部字符。
_TRAILING = "。，、；：！？）】》」』”’….,;:!?)<>\"'`"
_LEADING = "（(【[《<\"'“‘"

#: 零宽字符与 BOM：只从边界剔除，避免被当作 URL 的一部分。
_ZERO_WIDTH = "\u200b\u200c\u200d\u2060\ufeff"


def _clean_boundaries(value: str) -> str:
    value = value.strip()
    value = value.strip(_ZERO_WIDTH)
    value = value.lstrip(_LEADING)
    value = value.rstrip(_TRAILING + _ZERO_WIDTH)
    return value.strip()


def _unescape_chat_url(value: str) -> str:
    r"""只解除聊天工具明确产生的 `\:` 与 `\.` 转义，不做任意反斜杠替换。"""
    value = value.replace("\\:", ":").replace("\\.", ".")
    return value


def _canonical(parsed: ParsedSourceUrl) -> tuple[str, str, str | None]:
    """把解析结果归一为 (identity, url, part)。

    短链保持原样交给后台展开；长链重建规范视频页并只保留合法分 P。
    """
    if parsed.is_short_link:
        token = parsed.url.rsplit("/", 1)[-1].split("?")[0]
        return ("short", token.lower(), None), parsed.url, None
    video_id = parsed.external_id or ""
    page = parsed.part_id or ""
    if page and not page.isdecimal():
        page = ""
    if page == "0":
        page = ""
    suffix = f"?p={page}" if page else ""
    url = f"https://www.bilibili.com/video/{video_id}{suffix}"
    return ("video", video_id, page or None), url, (page or None)


def _looks_like_bilibili(candidate: str) -> bool:
    host = re.sub(r"^https?://", "", candidate, flags=re.IGNORECASE).split("/", 1)[0]
    host = host.split("@")[-1].split(":")[0].lower()
    return host == "b23.tv" or host == "bilibili.com" or host.endswith(".bilibili.com")


def parse_bilibili_share_text(raw: str) -> ParsedSourceUrl:
    """把整段分享文案转成唯一的规范 B 站地址。不联网、不写日志。"""
    text = (raw or "").strip()
    if not text:
        raise UnsupportedUrlError("请先粘贴视频链接或整段分享文案")
    if len(text) > MAX_SHARE_TEXT:
        raise UnsupportedUrlError("分享文案过长，请只保留标题和链接")

    # 全角空格/不换行空格/制表/换行统一成普通空格，便于切分候选。
    normalized = unicodedata.normalize("NFKC", text)
    normalized = normalized.replace("\u00a0", " ").replace("\u3000", " ")
    normalized = re.sub(r"[\t\r\n]+", " ", normalized)

    candidates: list[str] = []
    for regex in (_MARKDOWN_RE, _ANGLE_RE, _CANDIDATE_RE):
        for match in regex.finditer(normalized):
            candidates.append(match.group(1) if match.groups() else match.group(0))

    cleaned: list[str] = []
    for candidate in candidates:
        value = _clean_boundaries(_unescape_chat_url(candidate))
        if value and value not in cleaned:
            cleaned.append(value)

    if not cleaned:
        raise UnsupportedUrlError("没有找到 B 站视频链接，请粘贴链接或整段分享文案")

    parsed_items: list[ParsedSourceUrl] = []
    for value in cleaned:
        if len(value) > MAX_URL_LENGTH:
            raise UnsupportedUrlError("链接过长，请只保留标题和链接")
        try:
            parsed_items.append(validate_url(value))
        except UnsupportedUrlError as exc:
            raise UnsupportedUrlError(exc.message) from exc

    identities: list[tuple[str, str, str | None]] = []
    canonical_urls: list[str] = []
    short_tokens: list[str] = []
    for parsed in parsed_items:
        identity, url, _page = _canonical(parsed)
        if identity not in identities:
            identities.append(identity)
            canonical_urls.append(url)
            if identity[0] == "short":
                # 保持用户粘贴的原始大小写（b23 token 区分大小写）
                short_tokens.append(parsed.url.rsplit("/", 1)[-1].split("?")[0])

    if len(identities) > 1:
        raise UnsupportedUrlError(
            "检测到多个链接，请只保留一个视频链接"
        )

    value = canonical_urls[0]
    if identities[0][0] == "short":
        token = short_tokens[0] if short_tokens else identities[0][1]
        if not re.fullmatch(r"[0-9A-Za-z]{4,20}", token):
            raise UnsupportedUrlError("短链格式不正确", detail=token)
        return ParsedSourceUrl(url=f"https://b23.tv/{token}", platform=validate_url(value).platform)

    parsed = validate_url(value)
    return ParsedSourceUrl(
        url=value,
        platform=parsed.platform,
        external_id=parsed.external_id,
        part_id=parsed.part_id,
    )
