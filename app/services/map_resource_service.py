"""地图资源的业务封装：初始化引导、状态汇总、标记写入。

与 ``MapResourceManager`` 的分工：
* Manager 负责「文件与索引」；
* 本服务负责「什么时候该下载/导入、给界面什么状态、标记怎么落到数据库」。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from ..context import AppContext
from ..domain.errors import AppError, InvalidInputError, NetworkError
from ..game.map_resources import (
    SOURCE_REPO,
    VALVE_NOTE,
    EnsureResult,
    MapResourceManager,
    MapResourceStatus,
)
from ..game.radar_geometry import RadarInfo, RadarTransform
from ..storage.db import utc_now
from ..storage.seed import MAP_DISPLAY_ORDER


@dataclass(slots=True)
class BootstrapState:
    """首屏初始化状态。"""

    ready: int = 0
    total: int = 0
    missing: list[str] = None  # type: ignore[assignment]
    cs2_dirs: list[Path] = None  # type: ignore[assignment]
    has_index: bool = False
    index_fetched_at: str = ""

    def __post_init__(self) -> None:
        self.missing = self.missing or []
        self.cs2_dirs = self.cs2_dirs or []

    @property
    def complete(self) -> bool:
        return self.total > 0 and self.ready == self.total


class MapResourceService:
    def __init__(self, ctx: AppContext, *, local_only: bool = False) -> None:
        self.local_only = local_only
        self.ctx = ctx
        self.manager: MapResourceManager = ctx.map_resources
        self.repo = ctx.map_res_repo

    # ================================================================ 状态
    def ordered_maps(self):
        """按界面顺序返回地图（未列出的地图排在最后）。"""
        maps = self.ctx.maps.list_maps()
        order = {name: index for index, name in enumerate(MAP_DISPLAY_ORDER)}
        return sorted(maps, key=lambda m: (order.get(m.game_name, 999), m.display_name))

    def statuses(self) -> list[MapResourceStatus]:
        return [self.manager.status(map_info.id) for map_info in self.ordered_maps()]

    def bootstrap_state(self) -> BootstrapState:
        statuses = self.statuses()
        # 自愈：文件在、记录没了（换机/恢复备份/重建 DB）时按 manifest 重新登记
        missing = [s.game_name for s in statuses if not s.complete]
        if missing:
            healed = 0
            for name in missing:
                directory = self.manager.maps_root / name
                if (directory / "manifest.json").exists():
                    healed += self.manager.rescan(name)
            if healed:
                statuses = self.statuses()
        _, fetched_at = self.repo.cached_index("cs2-map-icons")
        return BootstrapState(
            ready=sum(1 for s in statuses if s.complete),
            total=len(statuses),
            missing=[s.game_name for s in statuses if not s.complete],
            cs2_dirs=MapResourceManager.detect_cs2_install(),
            has_index=bool(fetched_at),
            index_fetched_at=fetched_at,
        )

    def license_text(self) -> str:
        return (
            f"{VALVE_NOTE}\n"
            f"资源索引与提取：{SOURCE_REPO}（自动从 CS2 游戏 depot 提取）。\n"
            "个人使用：由本程序缓存到本地数据目录 mapcache/，可离线浏览。\n"
            "发行版：优先从用户本机 CS2 提取后导入，不打包、不再分发受保护素材。"
        )

    # ================================================================ 获取
    def ensure_map(
        self,
        game_name: str,
        *,
        progress: Callable[[float, str], None] | None = None,
        force: bool = False,
    ) -> EnsureResult:
        try:
            return self.manager.ensure(game_name, progress=progress, force=force)
        except NetworkError:
            raise
        except AppError:
            raise

    def ensure_missing(
        self,
        progress: Callable[[float, str], None] | None = None,
        *,
        names: list[str] | None = None,
    ) -> list[EnsureResult]:
        targets = names or [s.game_name for s in self.statuses() if not s.complete]
        return self.manager.ensure_all(targets, progress=progress)

    def import_local(self, game_name: str, directory: Path, *, note: str = "") -> EnsureResult:
        if not note.strip():
            raise InvalidInputError("请填写资源来源与许可说明（例如：本人从本机 CS2 提取）")
        return self.manager.import_from_directory(game_name, directory, license_note=note.strip())

    def refresh_index(self) -> tuple[int, str]:
        payload, fetched_at = self.manager.refresh_index()
        return int(payload.get("count") or len(payload.get("maps") or {})), fetched_at

    def clear(self, map_id: int | None = None) -> int:
        return self.manager.clear(map_id)

    # ================================================================ 几何
    def radar_info(self, game_name: str) -> RadarInfo | None:
        return self.manager.radar_info(game_name, allow_network=not self.local_only and self.ctx.settings.map_auto_network)

    def transform(self, map_id: int) -> RadarTransform | None:
        map_info = self.ctx.maps.get(map_id)
        if map_info is None:
            return None
        info = self.radar_info(map_info.game_name)
        if info is None:
            return None
        path = self.manager.radar_path(map_id)
        size = 1024
        if path is not None:
            from ..game.map_resources import _png_size

            width, _height = _png_size(path)
            if width > 0:
                size = width
        return info.transform(image_size=size)

    def world_marker(self, map_id: int, lineup_id: str, role: str) -> tuple[float, float] | None:
        """把道具的真实世界坐标换算成归一化图像坐标（仅当存在真实坐标时）。"""
        transform = self.transform(map_id)
        if transform is None:
            return None
        lineup = self.ctx.lineups.get(lineup_id)
        if lineup is None or role not in {"start", "target"}:
            return None
        import json
        import math

        raw = lineup.xyz_json if role == "start" else lineup.landing_json
        if not raw:
            return None
        try:
            data = json.loads(raw)
            x, y = float(data["x"]), float(data["y"])
            if not math.isfinite(x) or not math.isfinite(y):
                return None
        except (TypeError, ValueError, KeyError):
            return None
        nx, ny = transform.world_to_norm(x, y)
        if not (0.0 <= nx <= 1.0 and 0.0 <= ny <= 1.0):
            return None
        return nx, ny

    def marker_section(self, map_id: int, lineup_id: str, role: str) -> str | None:
        """有真实高度时按 overview 判层，否则保留该角色的二维标记楼层。"""
        import json
        import math

        lineup = self.ctx.lineups.get(lineup_id)
        map_info = self.ctx.maps.get(map_id)
        info = self.radar_info(map_info.game_name) if map_info else None
        if lineup is not None and info is not None and self.world_marker(map_id, lineup_id, role):
            raw = lineup.xyz_json if role == "start" else lineup.landing_json
            try:
                z = float(json.loads(raw)["z"])
                if math.isfinite(z):
                    return info.section_for_altitude(z)
            except (TypeError, ValueError, KeyError):
                pass
        for mark in self.marks(map_id):
            if mark["lineup_id"] == lineup_id and mark["role"] == role:
                return mark.get("section") or "default"
        return None

    def link_point(self, map_id: int, role: str, section: str, x: float, y: float,
                   lineup_ids: list[str]) -> None:
        """给多张卡片共用一个二维标记，不覆盖任一已有标记或世界坐标。"""
        self.assign_points(map_id, lineup_ids, {role: (section, x, y)})

    def assign_points(
        self, map_id: int, lineup_ids: list[str], points: dict[str, tuple[str, float, float]]
    ) -> None:
        """一次批量仅补空位。事务内复查，防止选择期间其他窗口刚保存的点被覆盖。"""
        if not points or not lineup_ids or not points.keys() <= {"start", "target"}:
            raise InvalidInputError("请选择点位和关联卡片")
        with self.ctx.db.transaction():
            used = {(m["lineup_id"], m["role"]) for m in self.marks(map_id)}
            for lid in dict.fromkeys(lineup_ids):
                entry = self.ctx.lineups.get(lid)
                if not entry or entry.map_id != map_id:
                    raise InvalidInputError("卡片已删除或移至其他地图，请刷新后重试")
                for role, (section, x, y) in points.items():
                    if (lid, role) in used or (entry.xyz_json if role == "start" else entry.landing_json):
                        raise InvalidInputError("卡片已有该位置，请在卡片标注中单独修改")
                    self.set_manual_mark(map_id, lid, role, x, y, section)

    def save_manual_marks(self, map_id: int, lineup_id: str, marks: list[dict]) -> None:
        """多个角色在同一事务中保存，未传入的标记及其旧版本保持不变。"""
        with self.ctx.db.transaction():
            for mark in marks:
                self.set_manual_mark(map_id, lineup_id, mark["role"], mark["x"], mark["y"],
                                     section=mark["section"])

    # ================================================================ 标记
    def set_manual_mark(
        self, map_id: int, lineup_id: str, role: str, x: float, y: float, section: str = "default"
    ) -> None:
        from .map_service import MapService

        MapService(self.ctx).mark(map_id, lineup_id, role, x, y)
        version = self._current_version(map_id)
        self.repo.update_mark(lineup_id, role, section=section, resource_version=version)

    def marks(self, map_id: int) -> list[dict]:
        from .map_service import MapService

        marks = MapService(self.ctx).marks(map_id)
        for mark in marks:
            mark["sections"] = {mark.get("section", "default")}
            mark.setdefault("source", "manual")
        return marks

    def clear_marks(self, lineup_id: str) -> None:
        from .map_service import MapService

        MapService(self.ctx).clear_marks(lineup_id)

    def _current_version(self, map_id: int) -> str:
        record = self.repo.resource(map_id)
        return record.resource_version if record else ""

    def stale_mark_count(self, map_id: int) -> int:
        return self.repo.stale_marks(map_id, self._current_version(map_id))

    # ================================================================ 点位词典
    def areas(self, map_id: int):
        return self.ctx.maps.areas(map_id)

    def update_area_aliases(self, area_id: int, aliases: str) -> None:
        area = self.ctx.maps.area(area_id)
        if area is None:
            raise InvalidInputError("点位不存在")
        if len(aliases) > 500:
            raise InvalidInputError("别名过长（最多 500 字）")
        self.ctx.db.execute("UPDATE areas SET aliases=? WHERE id=?", (aliases.strip(), area_id))

    def rename_area(self, area_id: int, label: str) -> None:
        area = self.ctx.maps.area(area_id)
        if area is None:
            raise InvalidInputError("点位不存在")
        label = label.strip()
        if not label:
            raise InvalidInputError("点位名称不能为空")
        self.ctx.db.execute("UPDATE areas SET label=? WHERE id=?", (label, area_id))

    def add_area(self, map_id: int, label: str, aliases: str = "") -> int:
        label = label.strip()
        if not label:
            raise InvalidInputError("点位名称不能为空")
        area = self.ctx.maps.upsert_area(map_id, label, aliases=aliases.strip())
        return area.id

    def delete_area(self, area_id: int) -> None:
        self.ctx.db.execute("DELETE FROM areas WHERE id=?", (area_id,))

    # ================================================================ 界面状态
    def last_map_id(self) -> int | None:
        value = self.repo.get_ui_int("library.last_map_id", 0)
        if value and self.ctx.maps.get(value) is not None:
            return value
        mirage = self.ctx.maps.find_by_name("de_mirage")
        return mirage.id if mirage else None

    def remember_map(self, map_id: int) -> None:
        self.repo.set_ui("library.last_map_id", str(map_id))

    def get_ui(self, key: str, default: str = "") -> str:
        return self.repo.get_ui(key, default)

    def set_ui(self, key: str, value: str) -> None:
        self.repo.set_ui(key, value)

    def touch(self) -> None:
        self.repo.set_ui("map_resources.updated_at", utc_now())
