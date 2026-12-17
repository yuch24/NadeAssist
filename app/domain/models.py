"""领域模型（纯 dataclass，不含 Qt / SQLite 依赖）。

设计约束：
* 时间戳统一使用整数毫秒（文档 7.2），不存浮点秒，避免累积误差。
* 媒体与卡片解耦，一个 Lineup 可以有多个片段和多个媒体角色。
* 所有模型都提供 ``to_dict``，便于写入 EDL / annotations / 测试断言。
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from typing import Any, Iterable

from .enums import (
    AssetKind,
    GrenadeType,
    MediaRole,
    PhaseLabel,
    Platform,
    ReviewStatus,
    RightsStatus,
    Side,
    ThrowMethod,
    VerificationStatus,
)


def _json(value: Any) -> str | None:
    if value is None:
        return None
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def _unjson(value: str | None, default: Any = None) -> Any:
    if not value:
        return default
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return default


@dataclass(slots=True)
class MapInfo:
    id: int
    game_name: str
    display_name: str
    aliases: str = ""
    radar_asset_id: str | None = None
    radar_transform: str | None = None
    map_revision: str | None = None
    floor_count: int = 1

    @property
    def alias_list(self) -> list[str]:
        return [a for a in (p.strip() for p in self.aliases.split(",")) if a]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class Area:
    id: int
    map_id: int
    label: str
    aliases: str = ""
    floor: int = 0
    polygon_json: str | None = None

    @property
    def alias_list(self) -> list[str]:
        return [a for a in (p.strip() for p in self.aliases.split(",")) if a]

    def polygon(self) -> list[list[float]]:
        return _unjson(self.polygon_json, []) or []

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class Source:
    """素材来源。只记录元数据，不保存 Cookie / 签名 URL（文档 6.2）。"""

    id: str
    platform: Platform
    title: str = ""
    canonical_url: str | None = None
    external_id: str | None = None
    part_id: str | None = None
    creator: str = ""
    duration_ms: int | None = None
    rights_status: RightsStatus = RightsStatus.PENDING
    rights_note: str = ""
    imported_at: str = ""

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["platform"] = self.platform.value
        data["rights_status"] = self.rights_status.value
        return data


@dataclass(slots=True)
class VideoInfo:
    """ffprobe 结果（文档 7.4）。"""

    duration_ms: int = 0
    width: int = 0
    height: int = 0
    fps: float = 0.0
    video_codec: str = ""
    audio_codec: str | None = None
    has_audio: bool = False
    rotation: int = 0
    vfr: bool = False
    container: str = ""
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class Asset:
    id: str
    kind: AssetKind
    relative_path: str
    sha256: str
    bytes: int
    width: int | None = None
    height: int | None = None
    duration_ms: int | None = None
    source_id: str | None = None
    source_start_ms: int | None = None
    created_at: str = ""

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["kind"] = self.kind.value
        return data


@dataclass(slots=True)
class Segment:
    """一个保留区间。start/end 相对于源资产起点，整数毫秒。"""

    start_ms: int
    end_ms: int
    phase: PhaseLabel = PhaseLabel.KEEP

    @property
    def duration_ms(self) -> int:
        return max(0, self.end_ms - self.start_ms)

    def to_dict(self) -> dict[str, Any]:
        return {"start_ms": self.start_ms, "end_ms": self.end_ms, "phase": self.phase.value}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Segment":
        return cls(
            start_ms=int(data.get("start_ms", 0)),
            end_ms=int(data.get("end_ms", 0)),
            phase=PhaseLabel.parse(data.get("phase", "keep"), PhaseLabel.KEEP),
        )


@dataclass(slots=True)
class LineupMedia:
    asset_id: str
    role: MediaRole
    display_order: int = 0
    source_time_ms: int | None = None
    #: 图片标注数据（JSON，含工具列表与合成预览图资产 id）；空串表示未标注
    annotation_json: str = ""


@dataclass(slots=True)
class Lineup:
    """道具卡片。review_status / verification_status 必须显式区分。"""

    id: str
    map_id: int
    name: str
    grenade_type: GrenadeType = GrenadeType.SMOKE
    side: Side = Side.T
    start_area_id: int | None = None
    target_area_id: int | None = None
    throw_method: ThrowMethod = ThrowMethod.UNKNOWN
    instructions: str = ""
    xyz_json: str | None = None
    angles_json: str | None = None
    landing_json: str | None = None
    verified_at: str | None = None
    map_revision: str | None = None
    review_status: ReviewStatus = ReviewStatus.DRAFT
    verification_status: VerificationStatus = VerificationStatus.UNVERIFIED
    source_id: str | None = None
    source_start_ms: int | None = None
    favorite: bool = False
    created_at: str = ""
    updated_at: str = ""
    # v1.4 统一模型字段
    aliases: str = ""
    preferred: bool = False
    pipeline_status: str = "draft"
    map_resource_version: str = ""
    failure_reason: str = ""
    # 以下为装配字段，不直接映射单列
    map_name: str = ""
    map_display: str = ""
    start_area: str = ""
    target_area: str = ""
    tags: list[str] = field(default_factory=list)
    media: dict[str, list[LineupMedia]] = field(default_factory=dict)
    segments: list[Segment] = field(default_factory=list)
    source_url: str | None = None
    source_title: str = ""

    def media_of(self, role: MediaRole) -> list[LineupMedia]:
        return self.media.get(role.value, [])

    @property
    def alias_list(self) -> list[str]:
        return [a.strip() for a in (self.aliases or "").split(",") if a.strip()]

    @property
    def teaching_kinds(self) -> list[str]:
        """可组合的教学方式：文字 / 图片 / 视频 / 地图。"""
        kinds: list[str] = []
        if self.instructions.strip():
            kinds.append("text")
        if any(self.media_of(role) for role in (MediaRole.STAND, MediaRole.AIM, MediaRole.RESULT)):
            kinds.append("images")
        # 出手短片既可能是渲染产物，也可能是原片区间
        if self.media_of(MediaRole.THROW) or self.segments:
            kinds.append("video")
        if self.xyz_json or self.landing_json:
            kinds.append("map")
        return kinds

    @property
    def pipeline_label(self) -> str:
        return {
            "draft": "待完善",
            "processing": "处理中",
            "ready": "已入库",
            "failed": "处理失败",
        }.get(self.pipeline_status, self.pipeline_status)

    @property
    def is_ready(self) -> bool:
        return self.pipeline_status == "ready" and self.review_status.value == "published"

    @property
    def grenade_label(self) -> str:
        return self.grenade_type.label

    @property
    def verification_label(self) -> str:
        return {
            "unverified": "未验证",
            "verified": "已验证",
            "stale": "待重验",
            "doubt": "存疑",
        }[self.verification_status.value]

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "map": self.map_name,
            "map_display": self.map_display,
            "name": self.name,
            "side": self.side.value,
            "grenade_type": self.grenade_type.value,
            "start_area": self.start_area,
            "target_area": self.target_area,
            "throw_method": self.throw_method.value,
            "instructions": self.instructions,
            "position": _unjson(self.xyz_json),
            "view_angles": _unjson(self.angles_json),
            "landing_position": _unjson(self.landing_json),
            "tags": list(self.tags),
            "media": {
                role: [m.asset_id for m in items] for role, items in self.media.items()
            },
            "segments": [s.to_dict() for s in self.segments],
            "source": {
                "platform": "local",
                "url": self.source_url,
                "title": self.source_title,
                "start_ms": self.source_start_ms,
            },
            "review_status": self.review_status.value,
            "verification_status": self.verification_status.value,
            "verified_at": self.verified_at,
            "map_revision": self.map_revision,
            "favorite": self.favorite,
            "aliases": self.alias_list,
            "preferred": self.preferred,
            "pipeline_status": self.pipeline_status,
            "teaching_kinds": self.teaching_kinds,
        }


@dataclass(slots=True)
class LineupDraft:
    """新建/编辑卡片时的输入结构，避免直接暴露 ORM 细节。"""

    map_id: int
    name: str
    grenade_type: GrenadeType = GrenadeType.SMOKE
    side: Side = Side.T
    start_area_id: int | None = None
    target_area_id: int | None = None
    throw_method: ThrowMethod = ThrowMethod.UNKNOWN
    instructions: str = ""
    source_id: str | None = None
    source_start_ms: int | None = None
    map_revision: str | None = None
    tags: list[str] = field(default_factory=list)
    segments: list[Segment] = field(default_factory=list)
    media: list[LineupMedia] = field(default_factory=list)
    aliases: str = ""
    preferred: bool = False
    pipeline_status: str = "draft"
    map_resource_version: str = ""
    id: str | None = None

    def validate(self) -> None:
        from .errors import InvalidInputError

        if not self.name.strip():
            raise InvalidInputError("道具名称不能为空")
        if len(self.name) > 80:
            raise InvalidInputError("道具名称过长（最多 80 字）")
        if self.map_id <= 0:
            raise InvalidInputError("必须选择地图")

    def to_edl_dict(self, *, source_asset_id: str, edl_version: str) -> dict[str, Any]:
        """非破坏性 EDL：保存区间即可重建短片与关键帧（文档 7.2）。"""
        return {
            "format": edl_version,
            "lineup_id": self.id,
            "name": self.name,
            "source_asset_id": source_asset_id,
            "segments": [s.to_dict() for s in self.segments],
            "media": [
                {
                    "asset_id": m.asset_id,
                    "role": m.role.value,
                    "display_order": m.display_order,
                    "source_time_ms": m.source_time_ms,
                }
                for m in self.media
            ],
        }


@dataclass(slots=True)
class ClipCandidate:
    """自动分析产生的候选区间，一律进入待审核队列（文档 7.3）。"""

    start_ms: int
    end_ms: int
    confidence: float = 0.0
    reason: str = ""
    phases: dict[str, int] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "start_ms": self.start_ms,
            "end_ms": self.end_ms,
            "confidence": round(self.confidence, 3),
            "reason": self.reason,
            "phases": dict(self.phases),
        }


@dataclass(slots=True)
class PracticeEvent:
    id: int
    lineup_id: str
    practiced_at: str
    hints_used: str = "full"
    success: bool = False
    user_rating: int = 0
    notes: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class ReviewSchedule:
    lineup_id: str
    mastery: int = 0
    next_due: str = ""
    interval_days: int = 0
    updated_at: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class JobRecord:
    id: str
    kind: str
    input_json: str
    state: str
    progress: float = 0.0
    attempts: int = 0
    error_code: str | None = None
    error_message: str | None = None
    created_at: str = ""
    updated_at: str = ""

    def input_data(self) -> dict[str, Any]:
        return _unjson(self.input_json, {}) or {}


def media_by_role(items: Iterable[LineupMedia]) -> dict[str, list[LineupMedia]]:
    grouped: dict[str, list[LineupMedia]] = {}
    for item in items:
        grouped.setdefault(item.role.value, []).append(item)
    for value in grouped.values():
        value.sort(key=lambda m: m.display_order)
    return grouped
