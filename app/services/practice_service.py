"""练习与间隔复习（文档 10）。

首版规则保持简单可解释：
* 四档提示：完整 / 只看站位 / 只看目标 / 无提示。
* 成功后按 1、3、7、14、30 天逐级提高；失败降一级并回到 1 天。
* 熟练度与「道具有效性」分开管理：地图更新或用户存疑时进入待重验，
  不因为复习熟练就当作仍然有效。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from ..context import AppContext
from ..domain.enums import MediaRole, ReviewStatus, VerificationStatus
from ..domain.errors import NotFoundError
from ..domain.models import Lineup, PracticeEvent, ReviewSchedule
from ..storage.db import utc_now

INTERVAL_LADDER: tuple[int, ...] = (1, 3, 7, 14, 30)
MAX_MASTERY = len(INTERVAL_LADDER)


@dataclass(frozen=True, slots=True)
class HintLevel:
    key: str
    label: str
    show_stand: bool
    show_aim: bool
    show_throw_text: bool
    show_result: bool


HINT_LEVELS: tuple[HintLevel, ...] = (
    HintLevel("full", "完整提示", True, True, True, True),
    HintLevel("stand_only", "只看站位", True, False, False, False),
    HintLevel("target_only", "只看目标", False, False, False, True),
    HintLevel("none", "无提示", False, False, False, False),
)


def hint_level(key: str) -> HintLevel:
    for level in HINT_LEVELS:
        if level.key == key:
            return level
    return HINT_LEVELS[0]


def next_interval_days(mastery: int, success: bool) -> tuple[int, int]:
    """返回 (新熟练度, 间隔天数)。"""
    if success:
        new_mastery = min(MAX_MASTERY, max(0, mastery) + 1)
        interval = INTERVAL_LADDER[max(0, new_mastery - 1)]
    else:
        new_mastery = max(0, mastery - 1)
        interval = INTERVAL_LADDER[0]
    return new_mastery, interval


@dataclass(slots=True)
class MapPractice:
    map_id: int
    name: str
    cards: list[Lineup]
    schedules: dict[str, ReviewSchedule]

    def state(self, lid: str) -> str:
        schedule = self.schedules.get(lid)
        if schedule is None:
            return "未练习"
        return "已掌握" if schedule.mastery >= MAX_MASTERY else "还不熟"

    @property
    def learned(self) -> int:
        return sum(self.state(c.id) == "已掌握" for c in self.cards)

    def pending(self) -> list[str]:
        return [c.id for c in self.cards if self.state(c.id) != "已掌握"]


class PracticeService:
    def __init__(self, ctx: AppContext) -> None:
        self.ctx = ctx

    def maps(self) -> list[MapPractice]:
        """直接按库中地图分组，不因加入多个分享包而重复计数。"""
        schedules = {row.lineup_id: row for row in self.ctx.review.all()}
        groups: dict[int, MapPractice] = {}
        for card in self.ctx.lineups.list_all():
            if card.review_status == ReviewStatus.ARCHIVED:
                continue
            if card.map_id not in groups:
                groups[card.map_id] = MapPractice(card.map_id, card.map_display, [], {})
            group = groups[card.map_id]
            group.cards.append(card)
            if card.id in schedules:
                group.schedules[card.id] = schedules[card.id]
        now = utc_now()

        def order(card: Lineup) -> tuple[int, str]:
            plan = schedules.get(card.id)
            if not plan:
                return (2, "")
            return (0 if plan.next_due <= now else 1, plan.next_due)

        for group in groups.values():
            group.cards.sort(key=order)
        return sorted(groups.values(), key=lambda g: g.map_id)

    def set_learned(self, lineup_id: str, learned: bool) -> None:
        """自评只变更复习计划，不能虚构一次练习或改动验证状态。"""
        if self.ctx.lineups.get(lineup_id) is None:
            raise NotFoundError("道具卡片不存在")
        days = INTERVAL_LADDER[-1] if learned else 1
        due = datetime.now(timezone.utc) + timedelta(days=days)
        self.ctx.review.upsert(ReviewSchedule(
            lineup_id=lineup_id, mastery=MAX_MASTERY if learned else 0,
            next_due=due.replace(microsecond=0).isoformat(), interval_days=days,
            updated_at=utc_now(),
        ))

    def record(
        self,
        lineup_id: str,
        *,
        success: bool,
        hints: str = "full",
        rating: int = 0,
        notes: str = "",
        practiced_at: str | None = None,
    ) -> ReviewSchedule:
        lineup = self.ctx.lineups.get(lineup_id)
        if lineup is None:
            raise NotFoundError("道具卡片不存在", detail=lineup_id)
        event = PracticeEvent(
            id=0,
            lineup_id=lineup_id,
            practiced_at=practiced_at or utc_now(),
            hints_used=hints,
            success=success,
            user_rating=max(0, min(5, int(rating))),
            notes=notes,
        )
        self.ctx.practice.add(event)
        previous = self.ctx.review.get(lineup_id) or ReviewSchedule(lineup_id=lineup_id)
        mastery, interval = next_interval_days(previous.mastery, success)
        due = datetime.now(timezone.utc) + timedelta(days=interval)
        schedule = ReviewSchedule(
            lineup_id=lineup_id,
            mastery=mastery,
            next_due=due.replace(microsecond=0).isoformat(),
            interval_days=interval,
            updated_at=utc_now(),
        )
        self.ctx.review.upsert(schedule)
        if success and lineup.review_status.value == "draft":
            # 练习成功不代表审核通过：只提示用户可发布
            pass
        return schedule

    def schedule_for(self, lineup_id: str) -> ReviewSchedule | None:
        return self.ctx.review.get(lineup_id)

    def due(self, limit: int = 50) -> list[tuple[Lineup, ReviewSchedule]]:
        result: list[tuple[Lineup, ReviewSchedule]] = []
        for schedule in self.ctx.review.due(utc_now(), limit):
            lineup = self.ctx.lineups.get(schedule.lineup_id)
            if lineup:
                result.append((lineup, schedule))
        return result

    def stats(self, lineup_id: str) -> dict[str, int]:
        ok, total = self.ctx.practice.success_rate(lineup_id)
        return {"success": ok, "total": total, "rate": int(round(100 * ok / total)) if total else 0}

    def history(self, lineup_id: str, limit: int = 20) -> list[PracticeEvent]:
        return self.ctx.practice.for_lineup(lineup_id, limit)

    def verify(self, lineup_id: str, *, map_revision: str = "") -> None:
        """用户在本机离线练习复现成功后标记验证。"""
        lineup = self.ctx.lineups.get(lineup_id)
        if lineup is None:
            raise NotFoundError("道具卡片不存在", detail=lineup_id)
        self.ctx.lineups.mark_verified(lineup_id, map_revision=map_revision or lineup.map_revision)

    def mark_doubt(self, lineup_id: str) -> None:
        self.ctx.lineups.mark_stale(lineup_id, VerificationStatus.DOUBT)

    def training_assets(self, lineup: Lineup, level: HintLevel) -> dict[str, list[str]]:
        """按提示档位决定展示哪些媒体。"""
        showing: dict[str, list[str]] = {}
        if level.show_stand:
            showing[MediaRole.STAND.value] = [m.asset_id for m in lineup.media_of(MediaRole.STAND)]
        if level.show_aim:
            showing[MediaRole.AIM.value] = [m.asset_id for m in lineup.media_of(MediaRole.AIM)]
        if level.show_result:
            showing[MediaRole.RESULT.value] = [m.asset_id for m in lineup.media_of(MediaRole.RESULT)]
        if level.show_throw_text:
            showing["instructions"] = [lineup.instructions] if lineup.instructions else []
        return showing
