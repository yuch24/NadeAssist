"""CS2 Game State Integration 本地接收（最小权限）。

安全约束（文档 9.1 / 13.1）：
* 只绑定 127.0.0.1，端口可随机指派。
* 必须携带 ``auth.token``，否则 401。
* 限制请求体大小（默认 128 KB），超限拒绝。
* 心跳超时（默认 10 秒）后清空状态，界面回落到「手工选择地图」。
* 日志只记录字段名与地图名，不落原始 payload。

GSI 只用于「允许获得的」地图/回合/阵营等信息，绝不用于发现敌人或实时战术情报。
"""

from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable

MAX_BODY_BYTES = 128 * 1024
HEARTBEAT_TIMEOUT_S = 10.0

#: 只保留经验证可用的最小字段；其余字段直接丢弃，不落库、不打印。
ALLOWED_KEYS = ("map", "round", "player", "provider", "previously", "added")


@dataclass(slots=True)
class GSIState:
    connected: bool = False
    map_name: str = ""
    map_mode: str = ""
    map_phase: str = ""
    round_phase: str = ""
    team_side: str = ""
    health: int = 0
    last_beat: float = 0.0
    payload_keys: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        data = {
            "connected": self.connected,
            "map": self.map_name,
            "mode": self.map_mode,
            "map_phase": self.map_phase,
            "round_phase": self.round_phase,
            "side": self.team_side,
            "health": self.health,
            "last_beat": self.last_beat,
            "payload_keys": list(self.payload_keys),
        }
        return data


def _handler_factory(server: "GSIServer"):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt: str, *args: Any) -> None:  # noqa: D401 - 静默默认日志
            return

        def _reply(self, code: int, payload: dict[str, Any] | None = None) -> None:
            body = json.dumps(payload or {}, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler 约定
            if self.path.rstrip("/") not in {"/", ""}:
                self._reply(404, {"error": "not_found"})
                return
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                self._reply(400, {"error": "bad_length"})
                return
            if length <= 0:
                self._reply(400, {"error": "empty_body"})
                return
            if length > server.max_body:
                self._reply(413, {"error": "too_large"})
                return
            raw = self.rfile.read(length)
            try:
                payload = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                self._reply(400, {"error": "bad_json"})
                return
            if not isinstance(payload, dict):
                self._reply(400, {"error": "bad_payload"})
                return
            token = ((payload.get("auth") or {}).get("token") or "").strip()
            if server.token and token != server.token:
                self._reply(401, {"error": "unauthorized"})
                return
            server.handle_payload(payload)
            self._reply(200, {"ok": True})

    return Handler


class GSIServer:
    def __init__(
        self,
        *,
        port: int = 0,
        token: str = "",
        host: str = "127.0.0.1",
        max_body: int = MAX_BODY_BYTES,
        on_update: Callable[[GSIState], None] | None = None,
    ) -> None:
        self.host = host
        self.port = port
        self.token = token
        self.max_body = max_body
        self.on_update = on_update
        self.state = GSIState()
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()

    # ------------------------------------------------------------- 生命周期
    def start(self) -> int:
        if self._server is not None:
            return self.port
        httpd = ThreadingHTTPServer((self.host, self.port), _handler_factory(self))
        httpd.daemon_threads = True
        self._server = httpd
        self.port = httpd.server_address[1]
        self._thread = threading.Thread(target=httpd.serve_forever, name="nadeassist-gsi", daemon=True)
        self._thread.start()
        return self.port

    def stop(self) -> None:
        if self._server is None:
            return
        try:
            self._server.shutdown()
            self._server.server_close()
        finally:
            self._server = None
            self._thread = None
            with self._lock:
                self.state = GSIState()

    @property
    def running(self) -> bool:
        return self._server is not None

    # ------------------------------------------------------------- 数据处理
    def handle_payload(self, payload: dict[str, Any]) -> None:
        with self._lock:
            self.state.payload_keys = sorted(k for k in payload if k in ALLOWED_KEYS)
            map_info = payload.get("map") or {}
            round_info = payload.get("round") or {}
            player = payload.get("player") or {}
            self.state.map_name = str(map_info.get("name") or "")
            self.state.map_mode = str(map_info.get("mode") or "")
            self.state.map_phase = str(map_info.get("phase") or "")
            self.state.round_phase = str(round_info.get("phase") or "")
            self.state.team_side = str((player.get("team") or "").lower())
            try:
                self.state.health = int(player.get("state", {}).get("health") or 0)
            except (TypeError, ValueError):
                self.state.health = 0
            self.state.connected = True
            self.state.last_beat = time.time()
            snapshot = self.state
        if self.on_update:
            try:
                self.on_update(snapshot)
            except Exception:
                pass

    def poll(self) -> GSIState:
        """检查心跳；超时清空状态并返回最新快照。"""
        with self._lock:
            if self.state.connected and time.time() - self.state.last_beat > HEARTBEAT_TIMEOUT_S:
                self.state.connected = False
                self.state.map_name = ""
            return self.state

    def snapshot(self) -> dict[str, Any]:
        return self.poll().to_dict()

    # ------------------------------------------------------------- 配置生成
    @staticmethod
    def render_cfg(token: str, port: int, *, uri_path: str = "/") -> str:
        return (
            '"NadeAssist GSI"\n'
            "{\n"
            '    "uri" "%s"\n'
            '    "timeout" "5.0"\n'
            '    "buffer" "0.1"\n'
            '    "throttle" "0.1"\n'
            '    "heartbeat" "5.0"\n'
            '    "auth"\n'
            "    {\n"
            '        "token" "%s"\n'
            "    }\n"
            '    "data"\n'
            "    {\n"
            '        "map"            "1"\n'
            '        "round"          "1"\n'
            '        "player_team"    "1"\n'
            '        "player_state"   "1"\n'
            '        "provider"       "1"\n'
            "    }\n"
            "}\n"
        ) % (f"http://127.0.0.1:{port}{uri_path}", token)

    @staticmethod
    def cfg_target(cs2_dir: Path) -> Path:
        return Path(cs2_dir) / "game" / "csgo" / "cfg" / "gamestate_integration_nadeassist.cfg"

    @staticmethod
    def read_installed_token(cs2_dir: Path) -> str:
        """只读用户已安装的官方配置，避免把本地鉴权 token 另存数据库。"""
        import re
        try:
            text = GSIServer.cfg_target(cs2_dir).read_text(encoding="utf-8")
        except OSError:
            return ""
        match = re.search(r'"token"\s+"([^"\r\n]{1,256})"', text)
        return match.group(1) if match else ""

    def install_cfg(self, cs2_dir: Path, *, confirm: bool = False) -> Path:
        """写入 GSI 配置；必须先展示路径并备份已有文件（文档 9.1）。"""
        if not confirm:
            raise PermissionError("安装 GSI 配置需要用户确认路径后调用")
        target = self.cfg_target(cs2_dir)
        if not target.parent.exists():
            raise FileNotFoundError(f"CS2 配置目录不存在：{target.parent}")
        if target.exists():
            backup = target.with_suffix(target.suffix + f".bak.{int(time.time())}")
            backup.write_bytes(target.read_bytes())
        target.write_text(self.render_cfg(self.token, self.port), encoding="utf-8")
        return target
