"""授权底图、手工图像标注和词典。图像坐标绝不用于游戏世界坐标。"""
from __future__ import annotations

import math
from pathlib import Path

from ..context import AppContext
from ..domain.enums import AssetKind
from ..domain.errors import InvalidInputError
from ..domain.models import Asset
from ..storage.workspace import WorkspaceRepository
from ..safety.redaction import redact


class MapService:
    def __init__(self, ctx: AppContext) -> None:
        self.ctx = ctx
        self.repo = WorkspaceRepository(ctx.db)

    def import_radar(self, map_id: int, path: Path, *, authorized: bool, license_note: str) -> None:
        if not authorized or not license_note.strip():
            raise InvalidInputError("请确认地图使用权并填写来源及许可说明")
        if self.ctx.maps.get(map_id) is None:
            raise InvalidInputError("请先选择地图")
        if path.suffix.lower() not in {".png", ".jpg", ".jpeg", ".webp", ".bmp"}:
            raise InvalidInputError("请选择 PNG、JPEG、WebP 或 BMP 底图")
        width, height = self.ctx.probe.probe_image(path)
        if width <= 0 or height <= 0 or width * height > 40_000_000:
            raise InvalidInputError("底图尺寸无效或超过四千万像素")
        target, sha, size, kind = self.ctx.assets.import_file(path, kind=AssetKind.IMAGE)
        asset = self.ctx.assets_repo.create(Asset(id="", kind=kind, relative_path=self.ctx.assets.relative(target), sha256=sha, bytes=size, width=width, height=height))
        self.repo.set_radar(map_id, asset.id, redact(license_note.strip()))

    def radar_path(self, map_id: int) -> Path | None:
        info = self.ctx.maps.get(map_id)
        asset = self.ctx.assets_repo.get(info.radar_asset_id) if info and info.radar_asset_id else None
        if asset and self.ctx.assets.exists(asset.relative_path):
            return self.ctx.assets.absolute(asset.relative_path)
        return None

    def has_radar(self, map_id: int) -> bool:
        """手工标记要求「有底图可点」：既可以是用户导入的单张图，
        也可以是 1.2 的托管地图资源（mapcache 里的雷达底图）。"""
        if self.radar_path(map_id) is not None:
            return True
        manager = getattr(self.ctx, "map_resources", None)
        if manager is None:
            return False
        return manager.radar_path(map_id) is not None

    @staticmethod
    def validate_point(x: float, y: float) -> None:
        if not all(math.isfinite(v) and 0 <= v <= 1 for v in (x, y)):
            raise InvalidInputError("标记必须位于底图范围内")

    def mark(self, map_id: int, lineup_id: str, role: str, x: float, y: float) -> None:
        lineup = self.ctx.lineups.get(lineup_id)
        if not lineup or lineup.map_id != map_id or role not in {"start", "target"}:
            raise InvalidInputError("请选择当前地图的道具和标记类型")
        if not self.has_radar(map_id):
            raise InvalidInputError("请先导入合法底图")
        self.validate_point(x, y)
        self.repo.set_mark(lineup_id, role, x, y)

    def polygon(self, map_id: int, area_id: int, points: list[list[float]]) -> None:
        area = self.ctx.maps.area(area_id)
        if not area or area.map_id != map_id or len(points) < 3 or len(points) > 1000:
            raise InvalidInputError("请选择当前地图区域，并绘制至少三个顶点")
        if not self.radar_path(map_id):
            raise InvalidInputError("请先导入合法底图")
        for x, y in points:
            self.validate_point(x, y)
        self.repo.set_polygon(area_id, points)

    def update_aliases(self, area_id: int, aliases: str) -> None:
        if not self.ctx.maps.area(area_id) or len(aliases) > 500:
            raise InvalidInputError("点位不存在或别名过长")
        self.repo.set_aliases(area_id, aliases.strip())

    def marks(self, map_id: int) -> list[dict]:
        return self.repo.marks(map_id)

    def clear_marks(self, lineup_id: str) -> None:
        self.repo.clear_mark(lineup_id)
