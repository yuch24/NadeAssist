"""领域枚举。

所有枚举值都会直接写入 SQLite，因此使用稳定的小写字符串，
不使用 Python 枚举的自动序号，避免后续重排破坏历史数据。
"""

from __future__ import annotations

from enum import Enum


class _StrEnum(str, Enum):
    """兼容 3.11+ 的字符串枚举基类（本项目最低支持 3.11）。"""

    def __str__(self) -> str:  # pragma: no cover - 仅用于展示
        return str(self.value)

    @classmethod
    def parse(cls, value: str | "Enum", default: "Enum | None" = None):
        """宽容解析：未知值返回 default，不抛异常，保证旧数据可读。"""
        if isinstance(value, cls):
            return value
        text = str(value or "").strip().lower()
        for member in cls:
            if member.value == text:
                return member
        return default


class Side(_StrEnum):
    T = "t"
    CT = "ct"
    BOTH = "both"

    @property
    def label(self) -> str:
        return {"t": "匪", "ct": "警", "both": "通用"}[self.value]


class GrenadeType(_StrEnum):
    SMOKE = "smoke"
    FLASH = "flash"
    MOLOTOV = "molotov"
    HE = "he"
    DECOY = "decoy"
    OTHER = "other"

    @property
    def label(self) -> str:
        return {
            "smoke": "烟雾弹",
            "flash": "闪光弹",
            "molotov": "燃烧弹",
            "he": "高爆手雷",
            "decoy": "诱饵弹",
            "other": "其他",
        }[self.value]


class ThrowMethod(_StrEnum):
    UNKNOWN = "unknown"
    STAND = "stand"
    JUMP = "jump"
    RUN = "run"
    CROUCH = "crouch"
    WALK = "walk"
    LEFT_CLICK = "left_click"
    RIGHT_CLICK = "right_click"
    JUMPTHROW = "jumpthrow"
    RUNTHROW = "runthrow"

    @property
    def label(self) -> str:
        return {
            "unknown": "未标注",
            "stand": "站立投",
            "jump": "跳投",
            "run": "跑投",
            "crouch": "蹲投",
            "walk": "走投",
            "left_click": "左键投",
            "right_click": "右键投",
            "jumpthrow": "跳投（跳跃+投掷）",
            "runthrow": "跑投（移动+投掷）",
        }[self.value]


class ReviewStatus(_StrEnum):
    DRAFT = "draft"
    PUBLISHED = "published"
    ARCHIVED = "archived"


class VerificationStatus(_StrEnum):
    UNVERIFIED = "unverified"
    VERIFIED = "verified"
    STALE = "stale"
    DOUBT = "doubt"


class RightsStatus(_StrEnum):
    PENDING = "pending"
    AUTHORIZED = "authorized"
    BOOKMARK_ONLY = "bookmark_only"

    @property
    def label(self) -> str:
        return {
            "pending": "权利不明（仅保存链接）",
            "authorized": "已获授权，可下载剪辑",
            "bookmark_only": "仅书签",
        }[self.value]


class MediaRole(_StrEnum):
    STAND = "stand"
    AIM = "aim"
    THROW = "throw"
    RESULT = "result"

    @property
    def label(self) -> str:
        return {"stand": "站位", "aim": "瞄准", "throw": "出手", "result": "落点"}[self.value]


class PhaseLabel(_StrEnum):
    """片段阶段标注，四类关键阶段 + 通用保留。"""

    KEEP = "keep"
    STAND = "stand"
    AIM = "aim"
    THROW = "throw"
    RESULT = "result"

    @property
    def label(self) -> str:
        return {
            "keep": "保留",
            "stand": "站位",
            "aim": "瞄准",
            "throw": "出手",
            "result": "落点",
        }[self.value]


class AssetKind(_StrEnum):
    VIDEO = "video"
    IMAGE = "image"
    AUDIO = "audio"
    OTHER = "other"


class Platform(_StrEnum):
    LOCAL = "local"
    BILIBILI = "bilibili"
    OTHER = "other"


class JobState(_StrEnum):
    QUEUED = "queued"
    RESOLVING = "resolving"
    ACQUIRING = "acquiring"
    PROBING = "probing"
    ANALYZING = "analyzing"
    REVIEW_PENDING = "review_pending"
    RENDERING = "rendering"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    PAUSED = "paused"

    @property
    def is_terminal(self) -> bool:
        return self in {JobState.COMPLETED, JobState.FAILED, JobState.CANCELLED}

    @property
    def label(self) -> str:
        return {
            "queued": "排队中",
            "resolving": "解析链接",
            "acquiring": "获取素材",
            "probing": "读取媒体信息",
            "analyzing": "分析候选",
            "review_pending": "待人工审核",
            "rendering": "渲染输出",
            "completed": "已完成",
            "failed": "失败",
            "cancelled": "已取消",
            "paused": "已暂停",
        }[self.value]


class JobKind(_StrEnum):
    RESOLVE = "resolve"
    ACQUIRE = "acquire"
    SAVE_LINEUP = "save_lineup"
    IMPORT_LOCAL = "import_local"
    PROBE = "probe"
    RENDER_CLIP = "render_clip"
    REGENERATE_CLIP = "regenerate_clip"
    EXTRACT_FRAME = "extract_frame"
    ANALYZE = "analyze"
    PROXY = "proxy"
    BACKUP = "backup"
    MAP_PREPARE = "map_prepare"


class ErrorCode(_StrEnum):
    """可操作错误分类（文档 6.2 要求区分网络/权限/格式/空间/依赖/取消）。"""

    NETWORK = "network"
    PERMISSION = "permission"
    FORMAT = "format"
    DISK_SPACE = "disk_space"
    DEPENDENCY_MISSING = "dependency_missing"
    CANCELLED = "cancelled"
    INVALID_INPUT = "invalid_input"
    INVALID_REGION = "invalid_region"
    NOT_FOUND = "not_found"
    RIGHTS_BLOCKED = "rights_blocked"
    BUSY = "busy"
    UNKNOWN = "unknown"

    @property
    def label(self) -> str:
        return {
            "network": "网络错误",
            "permission": "权限或授权不足",
            "format": "媒体格式不支持或文件损坏",
            "disk_space": "磁盘空间不足",
            "dependency_missing": "缺少依赖（FFmpeg / yt-dlp）",
            "cancelled": "用户已取消",
            "invalid_input": "输入不合法",
            "invalid_region": "时间区间不合法",
            "not_found": "未找到对象",
            "rights_blocked": "素材权利状态不允许该操作",
            "busy": "已有重任务在执行",
            "unknown": "未知错误",
        }[self.value]


class GameMode(_StrEnum):
    """模式权限判定结果。未知一律按严格模式处理（文档 9.2）。"""

    PRE_MATCH = "pre_match"
    OFFLINE_PRACTICE = "offline_practice"
    MATCH_OR_UNKNOWN = "match_or_unknown"
