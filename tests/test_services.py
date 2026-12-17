"""检索、复习、指南、模式权限、任务状态机测试。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from app.domain.enums import GameMode, GrenadeType, Side, VerificationStatus
from app.domain.errors import InvalidInputError
from app.domain.models import LineupDraft
from app.game.policy import Feature, evaluate
from app.services.guide_service import GuideService, parse_getpos
from app.services.practice_service import PracticeService, next_interval_days
from app.services.search_service import SearchFilters, SearchService


def _seed_lineups(ctx) -> dict[str, str]:
    mirage = ctx.maps.find_by_name("de_mirage")
    dust2 = ctx.maps.find_by_name("de_dust2")
    areas = {a.label: a for a in ctx.maps.areas(mirage.id)}
    window = areas["窗口"]
    ids = {}
    ids["vip_smoke"] = ctx.lineups.create(
        LineupDraft(
            map_id=mirage.id,
            name="匪家窗口烟",
            grenade_type=GrenadeType.SMOKE,
            side=Side.T,
            target_area_id=window.id,
            instructions="贴住箱子右上角，跳投",
            tags=["常用"],
        )
    )
    ids["b_flash"] = ctx.lineups.create(
        LineupDraft(
            map_id=mirage.id,
            name="B点闪",
            grenade_type=GrenadeType.FLASH,
            side=Side.CT,
            instructions="蹲投，出闪两秒",
        )
    )
    ids["long_smoke"] = ctx.lineups.create(
        LineupDraft(
            map_id=dust2.id,
            name="A大烟",
            grenade_type=GrenadeType.SMOKE,
            side=Side.T,
        )
    )
    return ids


def test_search_chinese_alias(ctx) -> None:
    _seed_lineups(ctx)
    search = SearchService(ctx)
    hits = search.search("米垃圾 窗口 烟")
    assert hits, "应能通过中文别名+类型搜索到窗口烟"
    assert hits[0].lineup.name == "匪家窗口烟"
    assert hits[0].lineup.verification_status is VerificationStatus.UNVERIFIED


def test_search_english_alias(ctx) -> None:
    _seed_lineups(ctx)
    search = SearchService(ctx)
    hits = search.search("mirage smoke")
    names = [h.lineup.name for h in hits]
    assert "匪家窗口烟" in names


def test_search_filters(ctx) -> None:
    _seed_lineups(ctx)
    search = SearchService(ctx)
    mirage = ctx.maps.find_by_name("de_mirage")
    hits = search.search("", SearchFilters(map_id=mirage.id, grenade_type=GrenadeType.FLASH))
    assert len(hits) == 1
    assert hits[0].lineup.name == "B点闪"
    hits = search.search("", SearchFilters(side=Side.CT))
    assert len(hits) == 1


def test_search_ranking_prefers_verified_and_favorite(ctx) -> None:
    ids = _seed_lineups(ctx)
    ctx.lineups.set_favorite(ids["b_flash"], True)
    ctx.lineups.mark_verified(ids["b_flash"])
    search = SearchService(ctx)
    hits = search.search("")
    assert hits[0].lineup.id == ids["b_flash"]


def test_search_suggest(ctx) -> None:
    _seed_lineups(ctx)
    search = SearchService(ctx)
    suggestions = search.suggest("窗口")
    assert any("窗口" in s for s in suggestions)


def test_review_intervals() -> None:
    assert next_interval_days(0, True) == (1, 1)
    assert next_interval_days(1, True) == (2, 3)
    assert next_interval_days(2, True) == (3, 7)
    assert next_interval_days(3, True) == (4, 14)
    assert next_interval_days(4, True) == (5, 30)
    assert next_interval_days(5, True) == (5, 30)
    assert next_interval_days(3, False) == (2, 1)
    assert next_interval_days(0, False) == (0, 1)


def test_practice_record_creates_schedule(ctx) -> None:
    ids = _seed_lineups(ctx)
    service = PracticeService(ctx)
    schedule = service.record(ids["vip_smoke"], success=True, hints="stand_only", rating=4)
    assert schedule.mastery == 1 and schedule.interval_days == 1
    assert service.stats(ids["vip_smoke"])["total"] == 1
    second = service.record(ids["vip_smoke"], success=True)
    assert second.interval_days == 3
    failed = service.record(ids["vip_smoke"], success=False)
    assert failed.interval_days == 1
    # 间隔 1 天 → 今天不应到期
    assert service.due() == []
    # 手动把一个计划改为已过期，验证 due() 的筛选
    from app.domain.models import ReviewSchedule

    past = (datetime.now(timezone.utc) - timedelta(days=1)).replace(microsecond=0).isoformat()
    ctx.review.upsert(
        ReviewSchedule(
            lineup_id=ids["vip_smoke"],
            mastery=1,
            next_due=past,
            interval_days=1,
            updated_at=past,
        )
    )
    due = service.due()
    assert any(lineup.id == ids["vip_smoke"] for lineup, _ in due)


def test_hint_levels_control_media(ctx) -> None:
    from app.services.practice_service import hint_level

    ids = _seed_lineups(ctx)
    lineup = ctx.lineups.get(ids["vip_smoke"])
    full = hint_level("full")
    assert full.show_stand and full.show_aim
    none = hint_level("none")
    assert not none.show_stand and not none.show_aim


def test_parse_getpos() -> None:
    xyz, angles = parse_getpos("setpos -1234.5 678.25 -89.0; setang 12.5 -45.0 0.0")
    assert xyz == [-1234.5, 678.25, -89.0]
    assert angles == [12.5, -45.0, 0.0]
    xyz2, angles2 = parse_getpos("setpos 1 2 3")
    assert xyz2 == [1.0, 2.0, 3.0]
    assert angles2 is None
    with pytest.raises(InvalidInputError):
        parse_getpos("随便写点什么")


def test_guide_export_counts_nodes_and_skips_missing_coordinates(ctx) -> None:
    ids = _seed_lineups(ctx)
    mirage = ctx.maps.find_by_name("de_mirage")
    # 没有坐标 → 不生成节点，只给警告
    doc = GuideService(ctx).build(mirage.id)
    assert doc.node_count == 0
    assert any("没有可靠坐标" in w for w in doc.warnings)
    # 补上坐标 → 生成节点
    ctx.lineups.set_coordinates(ids["vip_smoke"], xyz='{"x": -100.0, "y": 200.0, "z": 0.0}', angles=None, landing=None)
    doc2 = GuideService(ctx).build(mirage.id)
    assert doc2.node_count == 1
    assert doc2.over_budget is False


def test_guide_budget_warning(ctx) -> None:
    mirage = ctx.maps.find_by_name("de_mirage")
    for index in range(3):
        lid = ctx.lineups.create(LineupDraft(map_id=mirage.id, name=f"节点{index}"))
        ctx.lineups.set_coordinates(lid, xyz=f'{{"x": {index}, "y": 0, "z": 0}}', angles=None, landing=None)
    doc = GuideService(ctx).build(mirage.id, budget=2)
    assert doc.node_count == 3
    assert doc.over_budget is True
    assert any("超过预算" in w for w in doc.warnings)


def test_guide_roundtrip_preserves_unknown_fields(ctx, tmp_path: Path) -> None:
    ids = _seed_lineups(ctx)
    mirage = ctx.maps.find_by_name("de_mirage")
    ctx.lineups.set_coordinates(ids["vip_smoke"], xyz='{"x": 1.0, "y": 2.0, "z": 3.0}', angles=None, landing=None)
    service = GuideService(ctx)
    doc = service.build(mirage.id)
    doc.extra["future_field"] = {"keep": True}
    target = tmp_path / "guide.json"
    service.export(doc, target)
    back = service.import_file(target)
    assert back.node_count == doc.node_count
    assert back.extra == {"future_field": {"keep": True}}
    assert back.nodes[0].xyz == [1.0, 2.0, 3.0]


def test_guide_import_rejects_foreign_format(tmp_path: Path) -> None:
    path = tmp_path / "bad.json"
    path.write_text('{"format": "other/1", "nodes": []}', encoding="utf-8")
    with pytest.raises(InvalidInputError):
        GuideService(None).import_file(path)  # type: ignore[arg-type]


def test_policy_strict_mode_denies_live_assist() -> None:
    assert evaluate(Feature.CONSOLE_COMMANDS, GameMode.MATCH_OR_UNKNOWN).allowed is False
    assert evaluate(Feature.INPUT_SIMULATION, GameMode.OFFLINE_PRACTICE).allowed is False
    assert evaluate(Feature.MEMORY_ACCESS, GameMode.OFFLINE_PRACTICE).allowed is False
    assert evaluate(Feature.SCREEN_ANALYSIS, GameMode.OFFLINE_PRACTICE).allowed is True
    assert evaluate(Feature.SCREEN_ANALYSIS, GameMode.MATCH_OR_UNKNOWN).allowed is False
    assert evaluate(Feature.QUICK_WINDOW_AUTO_POPUP, GameMode.MATCH_OR_UNKNOWN).allowed is False
    assert evaluate(Feature.GSI, GameMode.MATCH_OR_UNKNOWN).allowed is False


def test_job_transition_rules() -> None:
    from app.domain.enums import JobState
    from app.jobs.state import assert_transition, can_transition
    from app.jobs.state import InvalidTransition

    assert can_transition(JobState.QUEUED, JobState.RESOLVING)
    assert can_transition(JobState.RENDERING, JobState.COMPLETED)
    assert not can_transition(JobState.COMPLETED, JobState.RENDERING)
    with pytest.raises(InvalidTransition):
        assert_transition(JobState.COMPLETED, JobState.FAILED)


def test_candidate_service_from_text() -> None:
    from app.analysis.candidates import CandidateService

    text = "00:10 这里是窗口烟\n00:12 瞄准点\n00:40 另一个点火"
    candidates = CandidateService().from_keywords(text, duration_ms=120_000)
    assert candidates, "应产生候选"
    assert all(c.end_ms > c.start_ms for c in candidates)
    assert 0.0 < candidates[0].confidence <= 0.95
