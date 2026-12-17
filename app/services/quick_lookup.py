"""两端只读查询。手机端从已发布卡片实时构造白名单，不提供任意资产访问。"""
from __future__ import annotations

import json
from pathlib import Path

from ..context import AppContext
from ..domain.enums import AssetKind, MediaRole, ReviewStatus
from ..domain.errors import InvalidInputError, NotFoundError
from ..domain.models import Lineup
from .map_resource_service import MapResourceService
from .personal_guides import PersonalGuideService
from .search_service import SearchFilters, SearchService


class QuickLookup:
    def __init__(self, ctx: AppContext) -> None:
        self.ctx = ctx
        self.maps = MapResourceService(ctx, local_only=True)
        self.search = SearchService(ctx)
        self.packs = PersonalGuideService(ctx)

    def cards(self, map_id: int, query: str = "", *, favorite: bool = False,
              published: bool = False, pack: str = "") -> list[Lineup]:
        filters = SearchFilters(map_id=map_id, favorite_only=favorite)
        ids = None
        if pack:
            ids = next((set(p["lineup_ids"]) for p in self.packs.packs()
                        if p["id"] == pack and p["map_id"] == map_id), set())
        return [h.lineup for h in self.search.search(query, filters, limit=None)
                if h.lineup.review_status != ReviewStatus.ARCHIVED
                and (not published or h.lineup.review_status == ReviewStatus.PUBLISHED)
                and (ids is None or h.lineup.id in ids)]

    def floors(self, map_id: int) -> dict[str, Path]:
        info = self.ctx.maps.get(map_id)
        if not info:
            raise NotFoundError("地图不存在")
        manager = self.maps.manager
        return {s: path for s in manager.radar_sections(info.game_name)
                if (path := manager.radar_path(map_id, s, exact=True)) and path.is_file()}

    def points(self, map_id: int, cards: list[Lineup]) -> list[dict]:
        manual = {(m["lineup_id"], m["role"]): m for m in self.maps.marks(map_id)}
        marks = []
        record = self.ctx.map_res_repo.resource(map_id)
        version = record.resource_version if record else ""
        for card in cards:
            for role, raw in (("start", card.xyz_json), ("target", card.landing_json)):
                pos = self.maps.world_marker(map_id, card.id, role) if raw else None
                m = manual.get((card.id, role))
                if pos is not None:
                    x, y = pos
                    section = self.maps.marker_section(map_id, card.id, role)
                elif m:
                    x, y = m["x"], m["y"]
                    section = m["section"]
                else:
                    continue
                stale = bool(not pos and m and m["resource_version"] and m["resource_version"] != version)
                marks.append(dict(lineup_id=card.id, role=role, section=section or "default",
                                  x=x, y=y, source="world" if pos else "manual",
                                  label=card.name, stale=stale))
        return marks

    def catalog(self) -> dict:
        counts: dict[int, int] = {}
        for c in self.ctx.lineups.list_all():
            if c.review_status == ReviewStatus.PUBLISHED:
                counts[c.map_id] = counts.get(c.map_id, 0) + 1
        return dict(maps=[dict(id=m.id, name=m.display_name, count=counts[m.id])
                          for m in self.maps.ordered_maps() if m.id in counts],
                    selected=self.maps.last_map_id())

    def mobile_list(self, map_id: int, query: str) -> dict:
        cards = self.cards(map_id, query, published=True)
        floors = self.floors(map_id)
        ids = {c.id for c in cards}
        return dict(cards=[dict(id=c.id, name=c.name, side=c.side.value,
                                kind=c.grenade_type.label, favorite=c.favorite,
                                start=c.start_area, target=c.target_area) for c in cards],
                    packs=[dict(id=p['id'], name=p["name"], ids=[i for i in p["lineup_ids"] if i in ids])
                           for p in self.packs.packs()
                           if p["map_id"] == map_id and ids.intersection(p["lineup_ids"])],
                    floors=list(floors), points=self.points(map_id, cards) if floors else [])

    def published_card(self, key: str) -> Lineup:
        c = self.ctx.lineups.get(key)
        if not c or c.review_status != ReviewStatus.PUBLISHED:
            raise NotFoundError("卡片未发布或已移除")
        return c

    def media(self, card: Lineup) -> dict[str, Path]:
        result = {}
        originals = {s.get('source_asset_id') for s in self.ctx.lineups.segment_sources(card.id)}
        for role in MediaRole:
            for media in card.media_of(role):
                asset = self.ctx.assets_repo.get(media.asset_id)
                if not asset:
                    continue
                if asset.kind == AssetKind.IMAGE:
                    try:
                        preview = json.loads(media.annotation_json or "{}")
                        key = preview.get("preview_asset_id") if isinstance(preview, dict) else None
                        annotated = self.ctx.assets_repo.get(key) if isinstance(key, str) else None
                        if annotated and annotated.kind == AssetKind.IMAGE and self.ctx.assets.exists(annotated.relative_path):
                            asset = annotated
                    except (TypeError, ValueError, InvalidInputError):
                        pass
                    slot = role.value
                elif (role == MediaRole.THROW and asset.kind == AssetKind.VIDEO
                      and asset.id not in originals and Path(asset.relative_path).parts[:1] == ('clip',)):
                    slot = "clip"
                else:
                    continue
                path = self.ctx.assets.absolute(asset.relative_path)
                if path.is_file():
                    result.setdefault(slot, path)
        return result

    def detail(self, key: str) -> dict:
        c = self.published_card(key)
        return dict(name=c.name, meta=" · ".join([c.map_display, c.side.label, c.grenade_type.label,
                    c.throw_method.label, c.verification_label]), instructions=c.instructions,
                    media=list(self.media(c)))

    def file(self, key: str, slot: str) -> Path:
        path = self.media(self.published_card(key)).get(slot)
        if not path:
            raise NotFoundError("没有对应的教学素材")
        return path
