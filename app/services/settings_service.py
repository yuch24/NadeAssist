"""应用设置：SQLite 为唯一真相，JSON 文件仅作迁移/导出的副本。

默认值与取值范围集中在这里，界面只读写 key，不重复定义魔法字符串。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..storage.repositories import SettingsRepository

#: 快捷键默认值：F8 呼出道具库（文档 3.2）。
DEFAULT_HOTKEY = "F8"


@dataclass(slots=True)
class AppSettings:
    media_root: str = ""
    cache_max_gb: float = 5.0
    hotkey: str = DEFAULT_HOTKEY
    hotkey_enabled: bool = True
    ffmpeg_path: str = ""
    ffprobe_path: str = ""
    gsi_enabled: bool = False
    gsi_port: int = 0
    gsi_token: str = ""
    cs2_path: str = ""
    strict_mode: bool = True
    max_heavy_jobs: int = 1
    demo_data: bool = False
    #: 首启自动准备地图资源（缓存 → 本机导出 → 网络补缺）
    map_auto_prepare: bool = True
    #: 首次使用只查本地，已有用户沿用保存的设置
    map_auto_network: bool = False
    #: 用户显式指定的本机导出目录（包含按地图命名的子目录或图片）
    map_local_dir: str = ""
    schema_note: str = ""
    raw: dict[str, str] = field(default_factory=dict)

    # 允许写入的整数范围，防止配置被写坏导致端口冲突
    GSI_PORT_RANGE = (1024, 65535)

    @classmethod
    def load(cls, repo: SettingsRepository) -> "AppSettings":
        data = repo.all()
        settings = cls()
        settings.raw = dict(data)
        settings.media_root = data.get("media_root", "")
        settings.cache_max_gb = _float(data.get("cache_max_gb"), 5.0)
        settings.hotkey = data.get("hotkey", DEFAULT_HOTKEY) or DEFAULT_HOTKEY
        settings.hotkey_enabled = _bool(data.get("hotkey_enabled"), True)
        settings.ffmpeg_path = data.get("ffmpeg_path", "")
        settings.ffprobe_path = data.get("ffprobe_path", "")
        settings.gsi_enabled = _bool(data.get("gsi_enabled"), False)
        settings.gsi_port = int(_float(data.get("gsi_port"), 0))
        from ..game.gsi import GSIServer
        settings.gsi_token = GSIServer.read_installed_token(Path(data.get("cs2_path", ""))) if data.get("cs2_path") else ""
        # 旧版把本地鉴权 token 放入 settings；升级后仅从官方配置读取，或在会话内生成。
        if "gsi_token" in data:
            repo.delete("gsi_token")
            settings.raw.pop("gsi_token", None)
        settings.cs2_path = data.get("cs2_path", "")
        settings.strict_mode = _bool(data.get("strict_mode"), True)
        settings.max_heavy_jobs = int(_float(data.get("max_heavy_jobs"), 1))
        settings.demo_data = _bool(data.get("demo_data"), False)
        settings.map_auto_prepare = _bool(data.get("map_auto_prepare"), True)
        settings.map_auto_network = _bool(data.get("map_auto_network"), False)
        settings.map_local_dir = data.get("map_local_dir", "")
        if not (cls.GSI_PORT_RANGE[0] <= settings.gsi_port <= cls.GSI_PORT_RANGE[1]):
            settings.gsi_port = 0
        if settings.max_heavy_jobs < 1:
            settings.max_heavy_jobs = 1
        if settings.max_heavy_jobs > 2:
            settings.max_heavy_jobs = 2
        return settings

    def save(self, repo: SettingsRepository) -> None:
        values = {
            "media_root": self.media_root,
            "cache_max_gb": str(self.cache_max_gb),
            "hotkey": self.hotkey,
            "hotkey_enabled": "1" if self.hotkey_enabled else "0",
            "ffmpeg_path": self.ffmpeg_path,
            "ffprobe_path": self.ffprobe_path,
            "gsi_enabled": "1" if self.gsi_enabled else "0",
            "gsi_port": str(self.gsi_port),
            "cs2_path": self.cs2_path,
            "strict_mode": "1" if self.strict_mode else "0",
            "max_heavy_jobs": str(self.max_heavy_jobs),
            "demo_data": "1" if self.demo_data else "0",
            "map_auto_prepare": "1" if self.map_auto_prepare else "0",
            "map_auto_network": "1" if self.map_auto_network else "0",
            "map_local_dir": self.map_local_dir,
        }
        repo.delete("gsi_token")
        for key, value in values.items():
            repo.set(key, value)
        self.raw.update(values)

    def asset_root(self, default_root: Path) -> Path:
        if self.media_root.strip():
            return Path(self.media_root)
        return default_root


def _bool(value: str | None, default: bool) -> bool:
    if value is None or value == "":
        return default
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


def _float(value: str | None, default: float) -> float:
    try:
        return float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default


def export_settings(settings: AppSettings, path: Path) -> None:
    """导出为 JSON（不含凭据，仅记录凭据引用）。"""
    payload: dict[str, Any] = {
        "media_root": settings.media_root,
        "cache_max_gb": settings.cache_max_gb,
        "hotkey": settings.hotkey,
        "hotkey_enabled": settings.hotkey_enabled,
        "ffmpeg_path": settings.ffmpeg_path,
        "ffprobe_path": settings.ffprobe_path,
        "gsi_enabled": settings.gsi_enabled,
        "gsi_port": settings.gsi_port,
        "cs2_path": settings.cs2_path,
        "strict_mode": settings.strict_mode,
        "max_heavy_jobs": settings.max_heavy_jobs,
    }
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
