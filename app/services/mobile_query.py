"""单台手机、临时会话。只监听显式选择的局域网接口，不代理任何外部 URL。"""
from __future__ import annotations

import hmac
import ipaddress
import json
import re
import secrets
import threading
import time
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from ..context import AppContext
from ..domain.errors import AppError, InvalidInputError, NetworkError, NotFoundError
from .quick_lookup import QuickLookup

_NETWORKS = tuple(map(ipaddress.IPv4Network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")))
_TYPES = {".png": "image/png", ".webp": "image/webp", ".jpg": "image/jpeg",
          ".jpeg": "image/jpeg", ".mp4": "video/mp4", ".webm": "video/webm"}
PAIR_MS = 180_000
SESSION_MS = 4 * 60 * 60 * 1000


def is_lan(host: str) -> bool:
    try:
        address = ipaddress.IPv4Address(host)
    except ValueError:
        return False
    return any(address in network for network in _NETWORKS)


def _now() -> int:
    return time.monotonic_ns() // 1_000_000


class MobileQuery:
    def __init__(self, ctx: AppContext, pages: dict[str, tuple[str, bytes]]) -> None:
        self.ctx = ctx
        self.pages = pages
        self.server: _Server | None = None
        self.lock = threading.Lock()
        self.code = self.session = self.peer = self.url = ""
        self.deadline = self.attempts = 0
        # 主线程预先创建资源管理器，HTTP 线程只走只读服务。
        self.ctx.map_resources

    def start(self, host: str) -> None:
        if host != "127.0.0.1" and not is_lan(host):
            raise InvalidInputError("请使用本机局域网 IPv4 地址")
        self.stop()
        try:
            server = _Server((host, 0), _Handler)
        except OSError as exc:
            raise NetworkError("无法在所选网卡开启服务，请检查网络连接或选择其他网卡") from exc
        server.owner = self
        self.url = f"http://{host}:{server.server_port}"
        self.cookie = f"na_{server.server_port}"
        self.code = f"{secrets.randbelow(100_000_000):08d}"
        self.deadline = _now() + PAIR_MS
        self.attempts = 0
        self.server = server
        self.worker = threading.Thread(target=server.serve_forever, args=(0.08,), daemon=True)
        self.worker.start()

    def stop(self) -> None:
        with self.lock:
            server, self.server = self.server, None
            self.session = self.code = self.url = self.peer = ""
            self.deadline = 0
        if server:
            server.shutdown()
            server.server_close()
            self.worker.join(timeout=1)

    def pair(self, server: _Server, code: str, peer: str) -> str:
        with self.lock:
            if server is not self.server or not self.code or _now() >= self.deadline:
                return ""
            if not hmac.compare_digest(code, self.code):
                self.attempts += 1
                if self.attempts >= 6:
                    self.deadline = 0
                    self.code = ""
                return ""
            self.code = ""
            self.session = secrets.token_urlsafe(32)
            self.peer = peer
            self.deadline = _now() + SESSION_MS
            return self.session

    def remaining(self) -> int:
        return max(0, self.deadline - _now())

    def authorized(self, server: _Server, session: str, peer: str) -> bool:
        with self.lock:
            return (self.server is server and self.remaining() > 0 and self.peer == peer
                    and bool(self.session) and session.isascii() and hmac.compare_digest(self.session, session))


class _Server(ThreadingHTTPServer):
    owner: MobileQuery
    allow_reuse_address = False
    daemon_threads = True

    def __init__(self, address: tuple[str, int], handler: type) -> None:
        self.slots = threading.BoundedSemaphore(12)
        super().__init__(address, handler)

    def verify_request(self, request, client_address) -> bool:
        host = client_address[0]
        return host == "127.0.0.1" or is_lan(host)

    def process_request(self, request, client_address) -> None:
        if not self.slots.acquire(False):
            self.shutdown_request(request)
            return
        super().process_request(request, client_address)

    def process_request_thread(self, request, client_address) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.owner.ctx.db.close()
            self.slots.release()


def byte_range(header: str, size: int) -> tuple[int, int]:
    match = re.fullmatch(r"bytes=(\d{0,16})-(\d{0,16})", header)
    if match and any(match.groups()):
        a, b = match.groups()
        start = int(a) if a else max(0, size - int(b))
        end = min(size - 1, int(b)) if a and b else size - 1
        if start <= end:
            return start, end
    raise InvalidInputError("无效的播放区间")


class _Handler(BaseHTTPRequestHandler):
    server: _Server
    timeout = 6
    server_version = "NadeAssist"
    sys_version = ""

    def log_message(self, format: str, *args) -> None:
        # URL 可能含用户搜索词；不记录访问明细、配对码或 Cookie。
        pass

    def end_headers(self) -> None:
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'self' 'unsafe-inline'; "
                         "object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'")
        super().end_headers()

    def _reply(self, status: int, data: bytes = b"", mime: str = "text/plain",
               cookie: str = "") -> None:
        self.send_response(status)
        if cookie:
            self.send_header("Set-Cookie", cookie)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Content-Type", mime)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def _file(self, path: Path | None) -> None:
        if path is None or path.suffix.lower() not in _TYPES:
            raise NotFoundError("文件不存在")
        size = path.stat().st_size
        header = self.headers.get("Range")
        try:
            a, b = byte_range(header, size) if header else (0, size - 1)
        except InvalidInputError:
            self.send_response(416)
            self.send_header("Content-Range", f"bytes */{size}")
            self.end_headers()
            return
        with path.open("rb") as source:
            self.send_response(206 if header else 200)
            self.send_header("Content-Type", _TYPES[path.suffix.lower()])
            self.send_header("Content-Length", str(b - a + 1))
            self.send_header("Accept-Ranges", "bytes")
            if header:
                self.send_header("Content-Range", f"bytes {a}-{b}/{size}")
            self.end_headers()
            if self.command == "HEAD":
                return
            source.seek(a)
            left = b - a + 1
            while left and self.server.owner.authorized(self.server, self.session, self.client_address[0]):
                chunk = source.read(min(65536, left))
                if not chunk:
                    break
                self.wfile.write(chunk)
                left -= len(chunk)

    def _route(self) -> None:
        owner = self.server.owner
        peer = self.client_address[0]
        if ("http://" + self.headers.get("Host", "") != owner.url or
                self.headers.get("Origin", owner.url) != owner.url or
                self.headers.get("Sec-Fetch-Site", "none") not in ("same-origin", "none")):
            self._reply(403)
            return
        if self.command == "POST":
            if (self.path != "/pair" or self.headers.get("Content-Length") != "8" or
                    self.headers.get("X-Nade-Pair") != "1" or "Transfer-Encoding" in self.headers):
                self._reply(400)
                return
            code = self.rfile.read(8).decode("ascii")
            token = owner.pair(self.server, code, peer)
            if not token:
                self._reply(403)
                return
            self._reply(204, cookie=f"{owner.cookie}={token}; Path=/; HttpOnly; SameSite=Strict")
            return
        if self.path in owner.pages:
            mime, body = owner.pages[self.path]
            self._reply(200, body, mime)
            return
        cookie = SimpleCookie(self.headers.get("Cookie", ""))
        self.session = cookie[owner.cookie].value if owner.cookie in cookie else ""
        if not owner.authorized(self.server, self.session, peer):
            self._reply(401)
            return
        url = urlsplit(self.path)
        args = parse_qs(url.query, max_num_fields=5)
        key = args.get("id", [""])[0]
        service = QuickLookup(owner.ctx)
        if url.path == "/catalog":
            data = service.catalog()
        elif url.path == "/list":
            data = service.mobile_list(int(key), args.get("q", [""])[0][:100])
        elif url.path == "/detail":
            data = service.detail(key)
        elif url.path == "/radar":
            self._file(service.floors(int(key)).get(args.get("floor", ["default"])[0]))
            return
        elif url.path == "/media":
            self._file(service.file(key, args.get("role", [""])[0]))
            return
        else:
            self._reply(404)
            return
        self._reply(200, json.dumps(data, ensure_ascii=False, allow_nan=False).encode(), "application/json")

    def do_GET(self) -> None:
        try:
            self._route()
        except (ConnectionError, TimeoutError):
            return
        except (ValueError, CookieError, OverflowError):
            self._reply(400)
        except (AppError, OSError):
            self._reply(404)

    do_HEAD = do_GET
    do_POST = do_GET
