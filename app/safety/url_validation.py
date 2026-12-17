"""URL 安全校验。

规则（文档 6.2 / 13.1 安全测试项）：
* 只允许 http/https，且仅接受 B 站域名及其短链域名。
* 短链重定向后**再次**校验，禁止跳到内网、回环或其它站点。
* 禁止 file://、ftp://、javascript:、data: 等协议。
* 解析到私有/保留地址的域名一律拒绝（DNS 层可选，默认只做字面校验）。
"""

from __future__ import annotations

import ipaddress
import re
import socket
from dataclasses import dataclass
from urllib.parse import parse_qs, urlparse

from ..domain.enums import Platform
from ..domain.errors import UnsupportedUrlError

_ALLOWED_HOSTS = {
    "bilibili.com",
    "www.bilibili.com",
    "m.bilibili.com",
    "player.bilibili.com",
    "b23.tv",
}
_ALLOWED_HOST_SUFFIXES = (".bilibili.com",)
_BV_PATTERN = re.compile(r"(BV[0-9A-Za-z]{10})")
_AV_PATTERN = re.compile(r"av(\d+)", re.IGNORECASE)


def _is_private_host(host: str) -> bool:
    host = (host or "").strip().lower().strip("[]")
    if not host:
        return True
    if host in {"localhost", "localhost.localdomain"} or host.endswith(".local"):
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return bool(
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )


@dataclass(frozen=True, slots=True)
class ParsedSourceUrl:
    url: str
    platform: Platform
    external_id: str | None = None
    part_id: str | None = None

    @property
    def is_short_link(self) -> bool:
        return urlparse(self.url).netloc.lower().endswith("b23.tv")


def _host_allowed(host: str) -> bool:
    host = host.lower()
    if host in _ALLOWED_HOSTS:
        return True
    return any(host.endswith(suffix) for suffix in _ALLOWED_HOST_SUFFIXES)


def validate_url(raw: str, *, allow_short_link: bool = True) -> ParsedSourceUrl:
    """校验并解析 B 站链接。不发起网络请求。"""
    text = (raw or "").strip()
    if not text:
        raise UnsupportedUrlError("链接为空")
    if len(text) > 2000:
        raise UnsupportedUrlError("链接过长")
    if not re.match(r"^https?://", text, re.IGNORECASE):
        raise UnsupportedUrlError("只接受 http/https 链接", detail=text.split(":")[0])
    try:
        parsed = urlparse(text)
    except ValueError as exc:
        raise UnsupportedUrlError("链接格式无法解析", detail=str(exc)) from exc
    if parsed.username or parsed.password:
        raise UnsupportedUrlError("链接不能包含用户信息", detail=parsed.hostname or "")
    try:
        port = parsed.port
    except ValueError as exc:
        raise UnsupportedUrlError("链接端口不合法") from exc
    if port not in (None, 80, 443):
        raise UnsupportedUrlError("只接受标准 HTTP(S) 端口")
    host = parsed.hostname or ""
    if _is_private_host(host):
        raise UnsupportedUrlError("拒绝访问内网或本机地址", detail=host)
    if not _host_allowed(host):
        raise UnsupportedUrlError(
            "目前只支持 B 站链接（bilibili.com / b23.tv）", detail=host
        )
    if host.lower().endswith("b23.tv"):
        if not allow_short_link:
            raise UnsupportedUrlError("短链需要先重定向解析", detail=host)
        token = parsed.path.strip("/").split("/")[0]
        if not re.fullmatch(r"[0-9A-Za-z]{4,20}", token or ""):
            raise UnsupportedUrlError("短链格式不正确", detail=token)
        return ParsedSourceUrl(url=f"https://b23.tv/{token}", platform=Platform.BILIBILI)

    query = parse_qs(parsed.query)
    # 编号只从真实视频页路径或 B 站播放器的 bvid 参数中取，
    # 不在标题、锚点、其它查询参数或整段文本里「捡」编号。
    bvid = None
    av = None
    path = parsed.path or ""
    video_path = re.match(r"^/video/(BV[0-9A-Za-z]{10}|av\d+)(?:/|$)", path, re.IGNORECASE)
    if video_path:
        found = video_path.group(1)
        if found.lower().startswith("av"):
            av = found.lower()
        else:
            bvid = found
    elif host.lower() == "player.bilibili.com":
        for value in query.get("bvid", []):
            if re.fullmatch(_BV_PATTERN, value or ""):
                bvid = value
                break
    else:
        # 兼容 bangumi 等页面上的 /video/BV… 子路径，但仍要求路径结构明确。
        match = re.search(r"/video/(BV[0-9A-Za-z]{10}|av\d+)(?:/|$)", path, re.IGNORECASE)
        if match:
            found = match.group(1)
            if found.lower().startswith("av"):
                av = found.lower()
            else:
                bvid = found
    page = (query.get("p") or [None])[0]
    if page is not None:
        if not page.isdecimal() or int(page) <= 0:
            raise UnsupportedUrlError("分 P 参数不合法", detail=str(page))
        page = str(int(page))
    if bvid is None and av is None:
        raise UnsupportedUrlError("无法识别视频编号（需要 BV 号或 av 号）", detail=host)
    return ParsedSourceUrl(
        url=text,
        platform=Platform.BILIBILI,
        external_id=bvid or av,
        part_id=page,
    )


def canonical_video_url(parsed: ParsedSourceUrl, part: str | int | None = None) -> str:
    """由已校验的编号重建规范视频页，丢弃跟踪参数；短链原样返回。"""
    if parsed.is_short_link:
        return parsed.url
    page = str(part if part is not None else (parsed.part_id or "")).strip()
    if not page.isdecimal() or int(page) <= 0:
        page = ""
    else:
        page = str(int(page))
    suffix = f"?p={page}" if page else ""
    return f"https://www.bilibili.com/video/{parsed.external_id}{suffix}"


def validate_redirect_chain(final_url: str) -> ParsedSourceUrl:
    """短链解析完成后的二次校验（文档 6.2：重定向后再校验域名）。"""
    return validate_url(final_url, allow_short_link=False)


#: 视频页面引用的图片/CDN 域名（封面等）。只用于下载「随页面公开的图片」，
#: 不能用于解析或下载视频流；同样做私网地址拦截。
_MEDIA_ASSET_HOSTS = {
    "hdslb.com",
    "biliimg.com",
    "bilibili.com",
    "bilivideo.com",
    "biliapi.net",
}
_MEDIA_ASSET_SUFFIXES = tuple(f".{host}" for host in _MEDIA_ASSET_HOSTS)


def validate_media_asset_url(raw: str) -> str:
    """校验封面/图片类资源 URL，返回可安全请求的 URL。

    只允许 B 站图片/CDN 域名且必须是公网地址。B 站接口有时返回 http 链接，
    这里统一升级为 https（同一 CDN 支持 https），避免明文下载。
    """
    text = (raw or "").strip()
    if not text:
        raise UnsupportedUrlError("图片地址为空")
    if len(text) > 2000:
        raise UnsupportedUrlError("图片地址过长")
    if text.lower().startswith("http://"):
        text = "https://" + text[len("http://"):]
    if not re.match(r"^https://", text, re.IGNORECASE):
        raise UnsupportedUrlError("只接受 http(s) 图片地址", detail=text.split(":")[0])
    try:
        parsed = urlparse(text)
    except ValueError as exc:
        raise UnsupportedUrlError("图片地址无法解析", detail=str(exc)) from exc
    host = (parsed.hostname or "").lower()
    if _is_private_host(host):
        raise UnsupportedUrlError("拒绝访问内网或本机地址", detail=host)
    if host not in _MEDIA_ASSET_HOSTS and not host.endswith(_MEDIA_ASSET_SUFFIXES):
        raise UnsupportedUrlError("不是 B 站图片域名", detail=host)
    return text


def resolve_public_ip(host: str) -> bool:
    """可选的 DNS 层校验：域名解析结果不得是私网地址。

    默认不在主流程调用（避免离线环境卡住），供诊断工具使用。
    """
    try:
        infos = socket.getaddrinfo(host, None)
    except OSError:
        return False
    for info in infos:
        address = info[4][0]
        if _is_private_host(address):
            return False
    return True
