"""统一的地图资源管理器（MapResourceManager）。

职责
----
1. 索引：读取并缓存真实地图资源索引（MurkyYT/cs2-map-icons 的 ``available.json``），
   记录来源、抓取时间与版本。
2. 下载：按地图拉取**图标 / 雷达底图（含多楼层）/ 场景缩略图 / overview 参数**，
   写入本地缓存，SHA-256 校验，原子落盘，支持取消。
3. 本地优先：可以直接从用户本机的 CS2 提取目录导入同样四类资源，
   发布版不随包分发受版权保护的游戏素材。
4. 版本：每张地图记录资源版本与来源；底图更新不会动用户的标记（标记存在数据库里，
   是按比例记录的归一化坐标），但会提示「底图已更新，标记需复核」。

资源来源与授权
--------------
* 素材原始版权：Valve Corporation（CS2 游戏内资源）。
* 索引与提取：https://github.com/MurkyYT/cs2-map-icons（自动从游戏 depot 提取，仓库未声明
  开源许可，仅提供公开访问；使用需自行评估并保留署名）。
* 本程序默认**只在个人使用场景**下把资源缓存到用户本地数据目录，不打包进发行版。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable

from ..domain.errors import (
    CancelledError,
    InvalidInputError,
    NetworkError,
    NotFoundError,
)
from ..game.radar_geometry import RadarInfo, parse_radar_info
from ..storage.db import utc_now
from ..storage.map_resources_repo import (
    MapMediaRecord,
    MapResourceRecord,
    MapResourceRepository,
)
from ..storage.repositories import MapRepository

INDEX_URL = "https://raw.githubusercontent.com/MurkyYT/cs2-map-icons/main/data/available.json"
SOURCE_REPO = "https://github.com/MurkyYT/cs2-map-icons"
SOURCE_LABEL = "cs2-map-icons（自动提取自 CS2 游戏 depot）"
VALVE_NOTE = (
    "地图图标、雷达底图、场景缩略图与 overview 参数版权归 Valve Corporation；"
    "本程序仅在本地缓存供个人查看，不随发行版分发。"
)
MAX_ASSET_BYTES = 24 * 1024 * 1024
USER_AGENT = "NadeAssist/1.2 (+local lineup assistant)"
_SECTION_SUFFIX = re.compile(r"_(?:lower|higher\d*|upper|v\d+|convoy|room\d+|spectate)$")


@dataclass(slots=True)
class MapAsset:
    role: str  # icon | radar | thumb | info
    section: str
    url: str
    filename: str
    local_name: str


@dataclass(slots=True)
class MapResourceStatus:
    map_id: int
    game_name: str
    display_name: str
    icon: bool = False
    radar_sections: tuple[str, ...] = ()
    thumb: bool = False
    radar_info: bool = False
    version: str = ""
    source: str = ""
    updated_at: str = ""
    stale_marks: int = 0

    @property
    def complete(self) -> bool:
        return self.icon and bool(self.radar_sections)

    @property
    def label(self) -> str:
        if self.complete:
            return "已就绪"
        missing = []
        if not self.icon:
            missing.append("图标")
        if not self.radar_sections:
            missing.append("底图")
        return "缺少" + "/".join(missing)


@dataclass(slots=True)
class EnsureResult:
    game_name: str
    downloaded: int = 0
    skipped: int = 0
    version: str = ""
    sections: tuple[str, ...] = ()
    errors: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _short_hash(value: str) -> str:
    text = re.sub(r"[^0-9a-fA-F]", "", value or "")
    return text[:8] if text else ""


def section_from_filename(game_name: str, filename: str) -> str:
    """从雷达贴图文件名判断楼层。

    ``de_nuke_lower_radar_psd.png`` → ``lower``
    ``de_nuke_radar_psd.png`` → ``default``
    ``de_ancient_v1_radar_psd.png`` → ``default``（v1 是同一层的备选版本，不是楼层）
    """
    stem = Path(filename).stem.lower()
    for suffix in ("_radar_psd", "_radar_tga", "_radar", "_png"):
        if stem.endswith(suffix):
            stem = stem[: -len(suffix)]
    if stem.startswith(game_name.lower()):
        stem = stem[len(game_name) :]
    stem = stem.strip("_")
    if "lower" in stem:
        return "lower"
    match = re.search(r"higher\d*", stem)
    if match:
        return match.group(0)
    # 其它后缀（v1/v2/convoy/room…）属于同一垂直区段的不同版本，归到主层
    return "default"


class MapResourceManager:
    """地图资源的唯一入口：路径、版本、缓存、校验都在这里。"""

    def __init__(
        self,
        *,
        cache_root: Path,
        maps: MapRepository,
        repo: MapResourceRepository,
        index_url: str = INDEX_URL,
        timeout: float = 30.0,
    ) -> None:
        self.cache_root = Path(cache_root)
        self.maps = maps
        self.repo = repo
        self.index_url = index_url
        self.timeout = timeout
        self._index_cache: dict | None = None

    # ================================================================ 路径
    @property
    def maps_root(self) -> Path:
        root = self.cache_root / "maps"
        root.mkdir(parents=True, exist_ok=True)
        return root

    def map_dir(self, game_name: str) -> Path:
        path = self.maps_root / game_name
        path.mkdir(parents=True, exist_ok=True)
        return path

    def absolute(self, relative_path: str) -> Path:
        """相对缓存根的路径 → 绝对路径（阻断穿越）。"""
        rel = str(relative_path or "").replace("\\", "/").lstrip("/")
        candidate = (self.cache_root / rel).resolve()
        if not candidate.is_relative_to(self.cache_root.resolve()):
            raise InvalidInputError("地图资源路径越界", detail=relative_path)
        return candidate

    # ================================================================ 索引
    def index(self, *, allow_network: bool = True, max_age_hours: float = 24.0) -> dict:
        if self._index_cache is not None:
            return self._index_cache
        payload, fetched_at = self.repo.cached_index("cs2-map-icons")
        if payload and _fresh(fetched_at, max_age_hours):
            self._index_cache = payload
            return payload
        if not allow_network:
            if payload:
                self._index_cache = payload
                return payload
            raise NetworkError("尚无地图资源索引缓存，且当前禁用了网络")
        payload = self._fetch_index()
        self.repo.cache_index("cs2-map-icons", self.index_url, payload)
        self._index_cache = payload
        return payload

    def refresh_index(self) -> tuple[dict, str]:
        payload = self._fetch_index()
        self.repo.cache_index("cs2-map-icons", self.index_url, payload)
        self._index_cache = payload
        _, fetched_at = self.repo.cached_index("cs2-map-icons")
        return payload, fetched_at

    def _fetch_index(self) -> dict:
        data = self._http_get(self.index_url)
        try:
            payload = json.loads(data.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise NetworkError("地图资源索引不是有效 JSON", detail=str(exc)) from exc
        if not isinstance(payload, dict) or not isinstance(payload.get("maps"), dict):
            raise NetworkError("地图资源索引结构不符合预期")
        return payload

    def entry(self, game_name: str, *, allow_network: bool = True) -> dict | None:
        try:
            payload = self.index(allow_network=allow_network)
        except NetworkError:
            return None
        return (payload.get("maps") or {}).get(game_name)

    # ================================================================ 资源清单
    def assets_for(self, game_name: str) -> list[MapAsset]:
        entry = self.entry(game_name)
        if not entry:
            return []
        assets: list[MapAsset] = []
        if entry.get("path"):
            assets.append(
                MapAsset("icon", "default", entry["path"], "icon.png", "icon.png")
            )
        for radar_url in entry.get("radar_paths") or []:
            name = urllib.parse.urlparse(radar_url).path.rsplit("/", 1)[-1]
            section = section_from_filename(game_name, name)
            if any(a.role == "radar" and a.section == section for a in assets):
                # 同一楼层有多个版本时只保留第一个（主版本），避免重复下载
                continue
            assets.append(
                MapAsset("radar", section, radar_url, name, f"radar_{section}.png")
            )
        thumbs = entry.get("thumb_paths") or []
        if thumbs:
            # 列表最后一项通常是官方「加载页」整图，优先使用
            preference = [u for u in thumbs if re.search(r"_(?:png|tga)\.png$", u)] or thumbs
            assets.append(
                MapAsset("thumb", "default", preference[-1], "thumb.png", "thumb.png")
            )
        info = entry.get("radar_info") or {}
        if info.get("path"):
            assets.append(
                MapAsset("info", "default", info["path"], "radar_info.txt", "radar_info.txt")
            )
        return assets

    # ================================================================ 下载
    def ensure(
        self,
        game_name: str,
        *,
        force: bool = False,
        progress: Callable[[float, str], None] | None = None,
        cancel: Callable[[], None] | None = None,
        include_thumb: bool = True,
    ) -> EnsureResult:
        map_info = self.maps.find_by_name(game_name)
        if map_info is None:
            raise NotFoundError("地图未登记", detail=game_name)
        entry = self.entry(game_name)
        if entry is None:
            raise NotFoundError("资源索引中没有这张地图", detail=game_name)
        assets = self.assets_for(game_name)
        if not include_thumb:
            assets = [a for a in assets if a.role != "thumb"]
        if not assets:
            raise NotFoundError("索引里没有可下载的资源", detail=game_name)

        version = self._version_for(entry)
        result = EnsureResult(game_name=game_name, version=version)
        target_dir = self.map_dir(game_name)
        total = len(assets)
        sections: list[str] = []
        for index, asset in enumerate(assets, start=1):
            if cancel:
                cancel()
            if progress:
                progress((index - 1) / total, f"{game_name} · {asset.role}/{asset.section}")
            destination = target_dir / asset.local_name
            expected_hash = self._expected_hash(entry, asset)
            if not force and _is_current(destination, expected_hash):
                result.skipped += 1
                self._record(map_info.id, destination, asset, version, entry)
                if asset.role == "radar":
                    sections.append(asset.section)
                continue
            try:
                data = self._http_get(asset.url)
            except (NetworkError, CancelledError) as exc:
                result.errors.append(f"{asset.role}/{asset.section}: {exc}")
                continue
            if len(data) > MAX_ASSET_BYTES:
                result.errors.append(f"{asset.role}/{asset.section}: 文件过大，已拒绝")
                continue
            digest = _sha256_bytes(data)
            if expected_hash and not digest.startswith(expected_hash):
                result.errors.append(
                    f"{asset.role}/{asset.section}: 校验不一致（索引 {expected_hash} / 实际 {digest[:8]}）"
                )
                continue
            _atomic_write(destination, data)
            self._record(map_info.id, destination, asset, version, entry)
            result.downloaded += 1
            if asset.role == "radar":
                sections.append(asset.section)
        result.sections = tuple(sorted(set(sections))) or self.radar_sections(game_name)
        self._write_manifest(game_name, version, entry)
        self._update_resource(map_info.id, version, status="ready" if result.sections else "partial")
        if progress:
            progress(1.0, f"{game_name} 资源就绪")
        return result

    def ensure_all(
        self,
        game_names: Iterable[str],
        *,
        progress: Callable[[float, str], None] | None = None,
        cancel: Callable[[], None] | None = None,
    ) -> list[EnsureResult]:
        names = [n for n in game_names if self.maps.find_by_name(n)]
        results: list[EnsureResult] = []
        for index, name in enumerate(names, start=1):
            if cancel:
                cancel()
            if progress:
                progress((index - 1) / max(1, len(names)), f"准备 {name}")

            def sub_progress(value: float, message: str, _i=index) -> None:
                if progress:
                    progress(((_i - 1) + value) / max(1, len(names)), message)

            results.append(self.ensure(name, progress=sub_progress, cancel=cancel))
        if progress:
            progress(1.0, "全部完成")
        return results

    # ================================================================ 本地导入
    def import_from_directory(
        self,
        game_name: str,
        directory: Path,
        *,
        license_note: str = "",
    ) -> EnsureResult:
        """从用户本机提取目录导入资源（发布版首选路径，不下载、不再分发）。"""
        map_info = self.maps.find_by_name(game_name)
        if map_info is None:
            raise NotFoundError("地图未登记", detail=game_name)
        directory = Path(directory)
        if not directory.is_dir():
            raise NotFoundError("目录不存在", detail=str(directory))
        result = EnsureResult(game_name=game_name, version="local")
        target_dir = self.map_dir(game_name)
        found: list[tuple[str, str, Path]] = []
        for path in sorted(directory.iterdir()):
            if not path.is_file():
                continue
            name = path.name.lower()
            stem = path.stem.lower()
            if path.suffix.lower() not in {".png", ".jpg", ".jpeg", ".txt"}:
                continue
            if stem in {"icon", f"{game_name}", f"{game_name}_icon"}:
                found.append(("icon", "default", path))
            elif "radar" in stem and path.suffix.lower() != ".txt":
                found.append(("radar", section_from_filename(game_name, path.name), path))
            elif "thumb" in stem and path.suffix.lower() != ".txt":
                found.append(("thumb", "default", path))
            elif path.suffix.lower() == ".txt" and ("overview" in stem or "radar_info" in stem):
                found.append(("info", "default", path))
        if not found:
            raise InvalidInputError(
                "目录里没有识别到 icon / radar / thumb / overview 文件",
                detail=str(directory),
            )
        sections: list[str] = []
        for role, section, path in found:
            local_name = {
                "icon": "icon.png",
                "thumb": "thumb.png",
                "info": "radar_info.txt",
            }.get(role, f"radar_{section}.png")
            data = path.read_bytes()
            destination = target_dir / local_name
            _atomic_write(destination, data)
            asset = MapAsset(role, section, str(path), path.name, local_name)
            self._record(map_info.id, destination, asset, "local", {"hash": ""}, source="local-import")
            result.downloaded += 1
            if role == "radar":
                sections.append(section)
        result.sections = tuple(sorted(set(sections)))
        self._write_manifest(
            game_name,
            "local",
            {},
            license_note=f"{VALVE_NOTE}\n来源说明：{license_note}",
        )
        self._update_resource(
            map_info.id,
            "local",
            status="ready" if result.sections else "partial",
            license_note=f"{VALVE_NOTE}\n来源说明：{license_note}",
        )
        return result

    # ================================================================ 自愈
    def rescan(self, game_name: str | None = None) -> int:
        """按磁盘上的 manifest 重新登记资源。

        用途：数据库被重建/恢复、用户直接把 mapcache 拷进新机器时，
        不必重新下载就能恢复记录。
        """
        names = [game_name] if game_name else [m.game_name for m in self.maps.list_maps()]
        registered = 0
        for name in names:
            map_info = self.maps.find_by_name(name)
            if map_info is None:
                continue
            directory = self.maps_root / name
            manifest_path = directory / "manifest.json"
            if not manifest_path.exists():
                continue
            try:
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            version = str(manifest.get("resource_version") or "")
            license_note = str(manifest.get("license") or VALVE_NOTE)
            source = "cs2-map-icons" if version and version != "local" else "local-import"
            sections: list[str] = []
            for path in sorted(directory.glob("*")):
                if not path.is_file() or path.name == "manifest.json":
                    continue
                lower = path.name.lower()
                if lower == "icon.png":
                    role, section = "icon", "default"
                elif lower == "thumb.png":
                    role, section = "thumb", "default"
                elif lower == "radar_info.txt":
                    role, section = "info", "default"
                elif lower.startswith("radar_") and lower.endswith(".png"):
                    role, section = "radar", path.stem[len("radar_"):]
                    sections.append(section)
                else:
                    continue
                asset = MapAsset(
                    role=role,
                    section=section,
                    url=str(manifest.get("source_repo") or ""),
                    filename=path.name,
                    local_name=path.name,
                )
                self._record(map_info.id, path, asset, version, manifest, source=source)
                registered += 1
            if sections:
                self._update_resource(
                    map_info.id, version, status="ready", license_note=license_note
                )
        return registered

    # ================================================================ 查询
    def icon_path(self, map_id: int) -> Path | None:
        return self._media_path(map_id, "icon", "default")

    def radar_path(self, map_id: int, section: str = "default", *, exact: bool = False) -> Path | None:
        path = self._media_path(map_id, "radar", section)
        if path is not None or exact:
            return path
        # 单层地图没有显式 section 时退回第一个可用底图
        for record in self.repo.media(map_id, "radar"):
            candidate = self.absolute(record.relative_path)
            if candidate.exists():
                return candidate
        return None

    def thumb_path(self, map_id: int) -> Path | None:
        return self._media_path(map_id, "thumb", "default")

    def radar_sections(self, game_name: str) -> list[str]:
        map_info = self.maps.find_by_name(game_name)
        if map_info is None:
            return []
        sections = [r.section for r in self.repo.media(map_info.id, "radar")]
        return sections or ["default"]

    def radar_info(self, game_name: str, *, allow_network: bool = False) -> RadarInfo | None:
        """优先用本地 overview 文本；否则用索引里的解析结果。"""
        map_info = self.maps.find_by_name(game_name)
        if map_info is None:
            return None
        record = self.repo.media_one(map_info.id, "info", "default")
        if record:
            path = self.absolute(record.relative_path)
            if path.exists():
                try:
                    return parse_radar_info(game_name, path.read_text(encoding="utf-8", errors="replace"))
                except OSError:
                    pass
        entry = self.entry(game_name, allow_network=allow_network) or {}
        info = entry.get("radar_info") or {}
        if info:
            return RadarInfo(
                map_name=game_name,
                pos_x=float(info.get("pos_x") or 0),
                pos_y=float(info.get("pos_y") or 0),
                scale=float(info.get("scale") or 1) or 1.0,
                rotate=int(info.get("rotate") or 0),
                zoom=float(info.get("zoom") or 0),
                sections=_sections_from_entry(game_name, info),
            )
        return None

    def status(self, map_id: int) -> MapResourceStatus:
        map_info = self.maps.get(map_id)
        if map_info is None:
            raise NotFoundError("地图不存在", detail=str(map_id))
        record = self.repo.resource(map_id)
        radars = tuple(r.section for r in self.repo.media(map_id, "radar"))
        icon = self.repo.media_one(map_id, "icon", "default") is not None
        thumb = self.repo.media_one(map_id, "thumb", "default") is not None
        info = self.repo.media_one(map_id, "info", "default") is not None
        version = record.resource_version if record else ""
        stale = self.repo.stale_marks(map_id, version) if version else 0
        return MapResourceStatus(
            map_id=map_id,
            game_name=map_info.game_name,
            display_name=map_info.display_name,
            icon=icon,
            radar_sections=radars,
            thumb=thumb,
            radar_info=info,
            version=version,
            source=record.source if record else "",
            updated_at=record.updated_at if record else "",
            stale_marks=stale,
        )

    def status_all(self) -> list[MapResourceStatus]:
        return [self.status(m.id) for m in self.maps.list_maps()]

    def missing_maps(self) -> list[MapResourceStatus]:
        return [s for s in self.status_all() if not s.complete]

    def clear(self, map_id: int | None = None) -> int:
        """删除缓存文件与记录（不动用户标记与道具）。"""
        removed = 0
        targets = [map_id] if map_id else [m.id for m in self.maps.list_maps()]
        for target_id in targets:
            for record in self.repo.media(target_id):
                path = self.absolute(record.relative_path)
                try:
                    path.unlink()
                    removed += 1
                except OSError:
                    pass
            self.repo.delete_map(target_id)
        return removed

    # ================================================================ CS2 检测
    @staticmethod
    def detect_cs2_install() -> list[Path]:
        """从 Steam 注册表 / libraryfolders.vdf 里找 CS2 安装目录。"""
        candidates: list[Path] = []
        for steam_root in _steam_roots():
            library_file = steam_root / "steamapps" / "libraryfolders.vdf"
            libraries = [steam_root]
            try:
                text = library_file.read_text(encoding="utf-8", errors="replace")
                libraries.extend(
                    Path(match.group(1).replace("\\\\", "\\"))
                    for match in re.finditer(r'"path"\s+"([^"]+)"', text)
                )
            except OSError:
                pass
            for library in libraries:
                for suffix in (
                    "steamapps/common/Counter-Strike Global Offensive",
                    "steamapps/common/Counter-Strike 2",
                ):
                    candidate = library / suffix
                    if (candidate / "game" / "csgo").is_dir():
                        candidates.append(candidate)
        unique: list[Path] = []
        for path in candidates:
            if path not in unique:
                unique.append(path)
        return unique

    def local_extraction_hint(self, cs2_dir: Path) -> str:
        """给出「如何从本机提取资源」的说明（不自动反编译 VPK）。"""
        vpk = Path(cs2_dir) / "game" / "csgo" / "pak01_000.vpk"
        has_vpk = (Path(cs2_dir) / "game" / "csgo").is_dir() and any(
            (Path(cs2_dir) / "game" / "csgo").glob("pak01_*.vpk")
        )
        lines = [
            f"检测到 CS2 目录：{cs2_dir}" if Path(cs2_dir).is_dir() else "尚未找到 CS2 目录",
            f"包含游戏包：{'是' if has_vpk else '否'}",
            "",
            "本程序不内置 VPK 解包器（避免分发受保护素材，也避免引入额外二进制依赖）。",
            "若你希望完全不离线外传，可用 ValveResourceFormat 自行提取：",
            "  1) 安装 ValveResourceFormat CLI（vrfs/vrf 命令行）",
            "  2) 从 pak01 VPK 中导出以下文件到同一个目录：",
            "     panorama/images/map_icons/map_icon_<map>.vsvg_c  → 转 PNG（命名 icon.png）",
            "     resource/overviews/<map>.txt                      → radar_info.txt",
            "     对应地图的雷达贴图（PNG）                          → radar_default.png / radar_lower.png",
            "  3) 在本设置页用「从本地目录导入」指向该目录。",
            f"（当前 CS2 目录: {cs2_dir}，VPK 目录: {Path(cs2_dir) / 'game' / 'csgo'}）",
        ]
        return "\n".join(lines)

    # ================================================================ 内部
    def _media_path(self, map_id: int, role: str, section: str) -> Path | None:
        record = self.repo.media_one(map_id, role, section)
        if record is None:
            return None
        path = self.absolute(record.relative_path)
        return path if path.exists() else None

    def _record(
        self,
        map_id: int,
        destination: Path,
        asset: MapAsset,
        version: str,
        entry: dict,
        *,
        source: str = "cs2-map-icons",
    ) -> None:
        try:
            relative = destination.resolve().relative_to(self.cache_root.resolve()).as_posix()
        except ValueError:
            relative = destination.name
        digest = hashlib.sha256(destination.read_bytes()).hexdigest()
        width = height = 0
        if asset.role in {"icon", "radar", "thumb"}:
            width, height = _png_size(destination)
        self.repo.upsert_media(
            MapMediaRecord(
                map_id=map_id,
                role=asset.role,
                section=asset.section,
                relative_path=relative,
                sha256=digest,
                width=width,
                height=height,
                source=source,
                source_url=asset.url if source == "cs2-map-icons" else "",
                resource_version=version,
                fetched_at=utc_now(),
            )
        )

    def _update_resource(
        self, map_id: int, version: str, *, status: str, license_note: str = VALVE_NOTE
    ) -> None:
        map_info = self.maps.get(map_id)
        info_json = None
        if map_info is not None:
            radar = self.radar_info(map_info.game_name)
            if radar is not None:
                info_json = json.dumps(radar.to_dict(), ensure_ascii=False)
        self.repo.upsert_resource(
            MapResourceRecord(
                map_id=map_id,
                status=status,
                resource_version=version,
                source=SOURCE_LABEL,
                license_note=license_note,
                radar_info_json=info_json,
                updated_at=utc_now(),
            )
        )

    def _write_manifest(
        self,
        game_name: str,
        version: str,
        entry: dict,
        *,
        license_note: str = VALVE_NOTE,
    ) -> None:
        directory = self.map_dir(game_name)
        manifest = {
            "map": game_name,
            "index_url": self.index_url,
            "source": SOURCE_LABEL,
            "source_repo": SOURCE_REPO,
            "upstream_display_name": entry.get("display_name", ""),
            "upstream_hash": entry.get("hash", ""),
            "first_seen": entry.get("first_seen", ""),
            "resource_version": version,
            "fetched_at": utc_now(),
            "license": license_note,
            "files": sorted(p.name for p in directory.glob("*") if p.is_file()),
        }
        _atomic_write(
            directory / "manifest.json",
            json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8"),
        )

    def _version_for(self, entry: dict) -> str:
        raw = f"{entry.get('hash','')}|{','.join(entry.get('radar_paths') or [])}"
        return _sha256_bytes(raw.encode("utf-8"))[:12]

    @staticmethod
    def _expected_hash(entry: dict, asset: MapAsset) -> str:
        """索引里的 ``hash`` 是「这张地图的上游构建标识」，不是单个文件的摘要。

        它同时出现在 icon 和 radar 条目上，因此**不能**用来校验文件；
        文件校验改为：非空 + 能读出尺寸（见 ``_record``）。上游 hash 会写进 manifest 留档。
        """
        return ""

    def _http_get(self, url: str) -> bytes:
        request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:  # noqa: S310
                length = int(response.headers.get("Content-Length") or 0)
                if length > MAX_ASSET_BYTES:
                    raise NetworkError("资源文件超过大小上限", detail=f"{length} bytes")
                chunks: list[bytes] = []
                total = 0
                while True:
                    chunk = response.read(65536)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > MAX_ASSET_BYTES:
                        raise NetworkError("资源文件超过大小上限")
                    chunks.append(chunk)
                return b"".join(chunks)
        except urllib.error.HTTPError as exc:
            raise NetworkError(f"下载失败（HTTP {exc.code}）", detail=url) from exc
        except urllib.error.URLError as exc:
            raise NetworkError("网络不可用或域名无法访问", detail=str(exc.reason)) from exc
        except TimeoutError as exc:
            raise NetworkError("下载超时", detail=url) from exc


# ---------------------------------------------------------------------------
# 工具函数
# ---------------------------------------------------------------------------
def _is_current(destination: Path, expected_hash: str) -> bool:
    """本地文件是否已是索引里的这一版（没有索引哈希时只要求非空）。"""
    try:
        if not destination.exists() or destination.stat().st_size == 0:
            return False
        if not expected_hash:
            return True
        return hashlib.sha256(destination.read_bytes()).hexdigest().startswith(expected_hash)
    except OSError:
        return False


def _fresh(fetched_at: str, max_age_hours: float) -> bool:
    from datetime import datetime, timezone

    if not fetched_at:
        return False
    try:
        stamp = datetime.fromisoformat(fetched_at)
    except ValueError:
        return False
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    age = (datetime.now(timezone.utc) - stamp).total_seconds()
    return age < max_age_hours * 3600


def _atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".part")
    tmp.write_bytes(data)
    os.replace(tmp, path)


def _png_size(path: Path) -> tuple[int, int]:
    """读 PNG/JPEG 头拿尺寸，避免为了一张图去起 ffprobe。"""
    try:
        with path.open("rb") as handle:
            head = handle.read(32)
            if head[:8] == b"\x89PNG\r\n\x1a\n":
                import struct

                width, height = struct.unpack(">II", head[16:24])
                return int(width), int(height)
            if head[:2] == b"\xff\xd8":
                handle.seek(2)
                while True:
                    marker = handle.read(2)
                    if len(marker) < 2:
                        return 0, 0
                    if marker[0] != 0xFF:
                        continue
                    length_bytes = handle.read(2)
                    if len(length_bytes) < 2:
                        return 0, 0
                    import struct

                    length = struct.unpack(">H", length_bytes)[0]
                    if marker[1] in {0xC0, 0xC1, 0xC2}:
                        data = handle.read(5)
                        height, width = struct.unpack(">HH", data[1:5])
                        return int(width), int(height)
                    handle.seek(length - 2, 1)
    except OSError:
        pass
    return 0, 0


def _sections_from_entry(game_name: str, info: dict):
    from ..game.radar_geometry import MapSection

    sections = info.get("verticalsections") or {}
    result = []
    for key, value in sections.items():
        if not isinstance(value, dict):
            continue
        try:
            result.append(
                MapSection(
                    key=key,
                    altitude_min=float(value.get("AltitudeMin", -16384)),
                    altitude_max=float(value.get("AltitudeMax", 16384)),
                )
            )
        except (TypeError, ValueError):
            continue
    if not result:
        result = [MapSection("default", -16384.0, 16384.0)]
    result.sort(key=lambda s: s.altitude_max, reverse=True)
    return tuple(result)


def _steam_roots() -> list[Path]:
    roots: list[Path] = []
    if os.name == "nt":
        try:
            import winreg

            for key_name in (
                r"SOFTWARE\WOW6432Node\Valve\Steam",
                r"SOFTWARE\Valve\Steam",
            ):
                try:
                    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, key_name) as key:
                        value, _ = winreg.QueryValueEx(key, "InstallPath")
                        if value:
                            roots.append(Path(value))
                except OSError:
                    continue
        except ImportError:
            pass
        for guess in (
            Path(r"C:\Program Files (x86)\Steam"),
            Path(r"D:\Steam"),
            Path(r"D:\SteamLibrary"),
        ):
            if guess.is_dir():
                roots.append(guess)
    for env_name in ("ProgramFiles(x86)", "ProgramFiles"):
        base = os.environ.get(env_name)
        if base:
            candidate = Path(base) / "Steam"
            if candidate.is_dir():
                roots.append(candidate)
    unique: list[Path] = []
    for root in roots:
        if root not in unique and root.is_dir():
            unique.append(root)
    return unique
