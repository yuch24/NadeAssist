"""检索服务：中文别名、子串匹配、筛选与排序。

为什么不直接用 SQLite FTS5：
* FTS5 的默认分词器不切中文，中文查询只能靠整词匹配，容易漏；
* 道具库规模（1,000 条量级）用内存索引 + 归一化子串匹配即可满足
  P95 < 200ms 的目标（文档 13.2），且行为可预测、可单测。

归一化：NFKC + 小写 + 去标点空白。查询按空白切词，要求**全部**命中（AND）。
排序优先级：已验证 > 收藏 > 匹配权重 > 最近更新。
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from typing import Sequence

from ..context import AppContext
from ..domain.enums import GrenadeType, Side, VerificationStatus
from ..domain.models import Lineup, MapInfo

_PUNCT = re.compile(r"[\s\-_/\\.,:;!?，。、；：！？“”‘’（）()\[\]【】{}<>《》|~`@#$%^&*+=]+")

#: 道具类型的中英文别名，用于「烟」「闪」这类口语查询。
GRENADE_ALIASES: dict[GrenadeType, tuple[str, ...]] = {
    GrenadeType.SMOKE: ("烟", "烟雾", "烟雾弹", "smoke", "smk", "s"),
    GrenadeType.FLASH: ("闪", "闪光", "闪光弹", "flash", "fls", "f"),
    GrenadeType.MOLOTOV: ("火", "燃烧", "燃烧弹", "烧", "molotov", "molly", "incendiary", "inc"),
    GrenadeType.HE: ("雷", "手雷", "高爆", "he", "grenade"),
    GrenadeType.DECOY: ("诱饵", "诱饵弹", "decoy"),
    GrenadeType.OTHER: ("其他", "other"),
}


def normalize(text: str) -> str:
    if not text:
        return ""
    folded = unicodedata.normalize("NFKC", str(text)).lower()
    return _PUNCT.sub("", folded)


@dataclass(slots=True)
class SearchFilters:
    map_id: int | None = None
    side: Side | None = None
    grenade_type: GrenadeType | None = None
    start_area_id: int | None = None
    target_area_id: int | None = None
    favorite_only: bool = False
    verified_only: bool = False
    include_drafts: bool = True
    tag: str | None = None


@dataclass(slots=True)
class SearchHit:
    lineup: Lineup
    score: float = 0.0
    matched: list[str] = field(default_factory=list)


@dataclass(slots=True)
class _Doc:
    lineup: Lineup
    normalized_name: str
    normalized_areas: str
    normalized_map: str
    normalized_tags: str
    normalized_aliases: str
    normalized_instructions: str
    normalized_grenade: str


class SearchService:
    def __init__(self, ctx: AppContext) -> None:
        self.ctx = ctx
        self._hash = ""
        self._docs: list[_Doc] = []

    # ---------------------------------------------------------------- 索引
    def _build_index(self) -> None:
        import hashlib

        lineups = self.ctx.lineups.list_all()
        areas = {a.id: a for m in self.ctx.maps.list_maps() for a in self.ctx.maps.areas(m.id)}
        # 同一秒内可连续改名、改说明，旧时间戳可能与修改前相同。
        cards = [(l.id, l.updated_at, l.name, l.instructions, l.favorite, l.verification_status.value)
                 for l in lineups]
        aliases = [(a.id, a.aliases) for a in areas.values()]
        signature = hashlib.sha256(repr((cards, aliases)).encode()).hexdigest()
        if signature == self._hash:
            return
        maps = {m.id: m for m in self.ctx.maps.list_maps()}
        docs: list[_Doc] = []
        for lineup in lineups:
            info = maps.get(lineup.map_id)
            lineup.tags = self.ctx.lineups.tags_for(lineup.id)
            area_aliases = " ".join(areas[i].aliases for i in (lineup.start_area_id, lineup.target_area_id) if i in areas)
            map_text = " ".join(
                filter(
                    None,
                    [
                        lineup.map_display,
                        lineup.map_name,
                        info.aliases if info else "",
                    ],
                )
            )
            grenade_aliases = " ".join(GRENADE_ALIASES.get(lineup.grenade_type, ()))
            docs.append(
                _Doc(
                    lineup=lineup,
                    normalized_name=normalize(lineup.name),
                    normalized_areas=normalize(f"{lineup.start_area} {lineup.target_area} {area_aliases}"),
                    normalized_map=normalize(map_text),
                    normalized_tags=normalize(" ".join(lineup.tags)),
                    normalized_aliases=normalize(lineup.aliases),
                    normalized_instructions=normalize(lineup.instructions)[:400],
                    normalized_grenade=normalize(
                        f"{lineup.grenade_type.label} {lineup.grenade_type.value} {grenade_aliases}"
                    ),
                )
            )
        self._docs = docs
        self._hash = signature

    def invalidate(self) -> None:
        self._hash = ""

    # ---------------------------------------------------------------- 查询
    def search(
        self,
        query: str = "",
        filters: SearchFilters | None = None,
        *,
        limit: int | None = 200,
        sort: str = "smart",
    ) -> list[SearchHit]:
        self._build_index()
        filters = filters or SearchFilters()
        tokens = [normalize(t) for t in re.split(r"\s+", (query or "").strip()) if normalize(t)]
        hits: list[SearchHit] = []
        for doc in self._docs:
            lineup = doc.lineup
            if not self._passes(lineup, filters):
                continue
            if tokens:
                score, matched = self._score(doc, tokens)
                if score <= 0:
                    continue
            else:
                score, matched = 0.0, []
            hits.append(SearchHit(lineup=lineup, score=score, matched=matched))
        if sort == "recent":
            hits.sort(key=lambda h: h.lineup.updated_at, reverse=True)
        else:
            hits.sort(key=self._sort_key)
        return hits if limit is None else hits[:limit]

    def _passes(self, lineup: Lineup, filters: SearchFilters) -> bool:
        if filters.map_id and lineup.map_id != filters.map_id:
            return False
        if filters.side and lineup.side != filters.side and lineup.side != Side.BOTH:
            return False
        if filters.grenade_type and lineup.grenade_type != filters.grenade_type:
            return False
        if filters.start_area_id and lineup.start_area_id != filters.start_area_id:
            return False
        if filters.target_area_id and lineup.target_area_id != filters.target_area_id:
            return False
        if filters.favorite_only and not lineup.favorite:
            return False
        if filters.verified_only and lineup.verification_status != VerificationStatus.VERIFIED:
            return False
        if not filters.include_drafts and lineup.review_status.value == "draft":
            return False
        if filters.tag and filters.tag not in lineup.tags:
            return False
        return True

    def _score(self, doc: _Doc, tokens: Sequence[str]) -> tuple[float, list[str]]:
        score = 0.0
        matched: list[str] = []
        for token in tokens:
            token_score = 0.0
            if token in doc.normalized_name:
                token_score += 10.0
                matched.append("名称")
            if token in doc.normalized_areas:
                token_score += 6.0
                matched.append("点位")
            if token in doc.normalized_map:
                token_score += 5.0
                matched.append("地图")
            if token in doc.normalized_grenade:
                token_score += 4.0
                matched.append("类型")
            if token in doc.normalized_aliases:
                token_score += 8.0
                matched.append("别名")
            if token in doc.normalized_tags:
                token_score += 3.0
                matched.append("标签")
            if token in doc.normalized_instructions:
                token_score += 1.0
                matched.append("说明")
            if token_score <= 0:
                return 0.0, []
            score += token_score
        return score, sorted(set(matched))

    @staticmethod
    def _sort_key(hit: SearchHit):
        lineup = hit.lineup
        verified = 1 if lineup.verification_status == VerificationStatus.VERIFIED else 0
        return (
            -verified,
            -int(lineup.favorite),
            -hit.score,
            lineup.updated_at[::-1],
        )

    def group_by_target(self, hits: Sequence[SearchHit]) -> list[tuple[str, list[SearchHit]]]:
        """按目标落点分组（没有落点的归入「未指定落点」），组内保持排序。"""
        groups: dict[str, list[SearchHit]] = {}
        for hit in hits:
            key = hit.lineup.target_area or "（未指定落点）"
            groups.setdefault(key, []).append(hit)
        ordered = sorted(groups.items(), key=lambda item: (-len(item[1]), item[0]))
        return ordered

    def related_by_target(self, lineup_id: str) -> list[SearchHit]:
        """同一地图 + 同一落点的其他方案（用于详情页「同目标方案」）。"""
        lineup = self.ctx.lineups.get(lineup_id)
        if lineup is None:
            return []
        hits = self.search(
            "", SearchFilters(map_id=lineup.map_id, target_area_id=lineup.target_area_id)
        )
        return [hit for hit in hits if hit.lineup.id != lineup_id]

    # ---------------------------------------------------------------- 辅助
    def maps(self) -> list[MapInfo]:
        return self.ctx.maps.list_maps()

    def suggest(self, prefix: str, limit: int = 8) -> list[str]:
        """给快捷窗口的输入补全：从名称、区域、标签中提取以 prefix 开头的词。"""
        self._build_index()
        token = normalize(prefix)
        if not token:
            return []
        names: list[str] = []
        seen: set[str] = set()
        for doc in self._docs:
            for candidate in [doc.lineup.name, doc.lineup.start_area, doc.lineup.target_area, *doc.lineup.tags]:
                if candidate and normalize(candidate).startswith(token) and candidate not in seen:
                    seen.add(candidate)
                    names.append(candidate)
        return names[:limit]

    def count(self) -> int:
        return self.ctx.lineups.count()

    def due_review_count(self) -> int:
        from ..storage.db import utc_now

        return len(self.ctx.review.due(utc_now()))
