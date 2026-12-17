"""个人选片、完整练习包与精简指南预览，共用既有指南编译器。"""

from __future__ import annotations

import uuid
from pathlib import Path

from ..context import AppContext
from ..domain.errors import InvalidInputError
from ..storage.guide_packs import GuidePackRepository
from .guide_service import GuideDocument, GuideService


class PersonalGuideService:
    def __init__(self, ctx: AppContext) -> None:
        self.ctx = ctx
        self.repo = GuidePackRepository(ctx.db)
        self.guides = GuideService(ctx)

    def packs(self) -> list[dict]:
        return self.repo.list_all()

    def save_pack(self, *, name: str, map_id: int, lineup_ids: list[str],
                  profile: str, budget: int, pack_id: str | None = None) -> dict:
        if not name.strip() or not self.ctx.maps.get(map_id):
            raise InvalidInputError("请填写道具包名称并选择地图")
        ids = self._validate_selection(map_id, lineup_ids)
        if profile not in {"practice", "compact"} or not 1 <= budget <= 200:
            raise InvalidInputError("请选择有效的指南类型和节点预算")
        pack = dict(id=pack_id or uuid.uuid4().hex, name=name.strip()[:80], map_id=map_id,
                    lineup_ids=ids, profile=profile, budget=budget)
        self.repo.save(pack)
        return pack

    def _validate_selection(self, map_id: int, lineup_ids: list[str]) -> list[str]:
        ids = list(dict.fromkeys(lineup_ids))
        if not ids:
            raise InvalidInputError("请先勾选至少一张道具卡片")
        for lid in ids:
            lineup = self.ctx.lineups.get(lid)
            if lineup is None or lineup.map_id != map_id:
                raise InvalidInputError("选择中包含已删除或其他地图的卡片，请刷新后重新选择")
        return ids

    def build(self, map_id: int, lineup_ids: list[str], *, profile: str,
              budget: int, name: str = "个人道具包") -> GuideDocument:
        ids = self._validate_selection(map_id, lineup_ids)
        if profile not in {"practice", "compact"} or not 1 <= budget <= 200:
            raise InvalidInputError("指南类型无效")
        doc = self.guides.build(map_id, lineup_ids=ids, budget=budget,
                                verified_only=profile == "compact")
        doc.extra.update({"pack_name": name, "profile": profile, "native_game_format": False,
                          "cards": []})
        for lid in ids:
            lineup = self.ctx.lineups.get(lid)
            doc.extra["cards"].append({
                "lineup_id": lid, "name": lineup.name, "instructions": lineup.instructions,
                "grenade_type": lineup.grenade_type.value,
                "start": lineup.start_area, "target": lineup.target_area,
                "verification": lineup.verification_status.value,
            })
        return doc

    def export(self, document: GuideDocument, path: Path) -> Path:
        if document.extra.get("profile") == "compact":
            if document.over_budget or not document.nodes:
                raise InvalidInputError("精简指南需要至少一个已验证的真实坐标节点，且不能超出预算")
        return self.guides.export(document, path)
