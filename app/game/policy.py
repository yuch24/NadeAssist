"""模式权限表（文档 9.2）。

默认严格模式：无法可靠辨认环境时，一律按「正式/未知模式」处理，
练习专属能力（GSI 推荐、截图识别、快捷窗口自动弹出）全部关闭。
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from ..domain.enums import GameMode


class Feature(str, Enum):
    LIBRARY = "library"
    QUICK_WINDOW = "quick_window"
    QUICK_WINDOW_AUTO_POPUP = "quick_window_auto_popup"
    GSI = "gsi"
    GSI_AUTO_RECOMMEND = "gsi_auto_recommend"
    MAP_GUIDES_EDIT = "map_guides_edit"
    MAP_GUIDES_IN_GAME = "map_guides_in_game"
    CONSOLE_COMMANDS = "console_commands"
    SCREEN_ANALYSIS = "screen_analysis"
    INPUT_SIMULATION = "input_simulation"
    MEMORY_ACCESS = "memory_access"


class Decision(str, Enum):
    ALLOW = "allow"
    ALLOW_WITH_RULES = "allow_with_rules"
    DENY = "deny"


_TABLE: dict[Feature, dict[GameMode, Decision]] = {
    Feature.LIBRARY: {
        GameMode.PRE_MATCH: Decision.ALLOW,
        GameMode.OFFLINE_PRACTICE: Decision.ALLOW,
        GameMode.MATCH_OR_UNKNOWN: Decision.DENY,  # 默认不主动弹出，由用户显式打开
    },
    Feature.QUICK_WINDOW: {
        GameMode.PRE_MATCH: Decision.ALLOW,
        GameMode.OFFLINE_PRACTICE: Decision.ALLOW,
        GameMode.MATCH_OR_UNKNOWN: Decision.ALLOW_WITH_RULES,
    },
    Feature.QUICK_WINDOW_AUTO_POPUP: {
        GameMode.PRE_MATCH: Decision.ALLOW,
        GameMode.OFFLINE_PRACTICE: Decision.ALLOW,
        GameMode.MATCH_OR_UNKNOWN: Decision.DENY,
    },
    Feature.GSI: {
        GameMode.PRE_MATCH: Decision.ALLOW_WITH_RULES,
        GameMode.OFFLINE_PRACTICE: Decision.ALLOW_WITH_RULES,
        GameMode.MATCH_OR_UNKNOWN: Decision.DENY,
    },
    Feature.GSI_AUTO_RECOMMEND: {
        GameMode.PRE_MATCH: Decision.ALLOW,
        GameMode.OFFLINE_PRACTICE: Decision.ALLOW_WITH_RULES,
        GameMode.MATCH_OR_UNKNOWN: Decision.DENY,
    },
    Feature.MAP_GUIDES_EDIT: {
        GameMode.PRE_MATCH: Decision.ALLOW,
        GameMode.OFFLINE_PRACTICE: Decision.ALLOW,
        GameMode.MATCH_OR_UNKNOWN: Decision.ALLOW_WITH_RULES,
    },
    Feature.MAP_GUIDES_IN_GAME: {
        GameMode.PRE_MATCH: Decision.ALLOW_WITH_RULES,
        GameMode.OFFLINE_PRACTICE: Decision.ALLOW_WITH_RULES,
        GameMode.MATCH_OR_UNKNOWN: Decision.ALLOW_WITH_RULES,
    },
    Feature.CONSOLE_COMMANDS: {
        GameMode.PRE_MATCH: Decision.DENY,
        GameMode.OFFLINE_PRACTICE: Decision.ALLOW,
        GameMode.MATCH_OR_UNKNOWN: Decision.DENY,
    },
    Feature.SCREEN_ANALYSIS: {
        GameMode.PRE_MATCH: Decision.DENY,
        GameMode.OFFLINE_PRACTICE: Decision.ALLOW,
        GameMode.MATCH_OR_UNKNOWN: Decision.DENY,
    },
    Feature.INPUT_SIMULATION: {
        GameMode.PRE_MATCH: Decision.DENY,
        GameMode.OFFLINE_PRACTICE: Decision.DENY,
        GameMode.MATCH_OR_UNKNOWN: Decision.DENY,
    },
    Feature.MEMORY_ACCESS: {
        GameMode.PRE_MATCH: Decision.DENY,
        GameMode.OFFLINE_PRACTICE: Decision.DENY,
        GameMode.MATCH_OR_UNKNOWN: Decision.DENY,
    },
}


@dataclass(frozen=True, slots=True)
class Permission:
    feature: Feature
    mode: GameMode
    decision: Decision
    reason: str

    @property
    def allowed(self) -> bool:
        return self.decision is not Decision.DENY


_REASONS = {
    Feature.LIBRARY: "正式/未知对局中默认不主动弹出，用户可手动打开；平台规则优先",
    Feature.QUICK_WINDOW: "手动切换到道具库查看本地资料，独占全屏游戏可能最小化",
    Feature.QUICK_WINDOW_AUTO_POPUP: "自动弹出会抢占游戏焦点，正式对局默认关闭",
    Feature.GSI: "GSI 只接收规则允许的字段，且需用户显式开启",
    Feature.GSI_AUTO_RECOMMEND: "自动推荐属于实时辅助，正式/未知模式关闭",
    Feature.MAP_GUIDES_EDIT: "编辑与预览随时可用",
    Feature.MAP_GUIDES_IN_GAME: "节点数量与可用模式由游戏自身决定，不绕过限制",
    Feature.CONSOLE_COMMANDS: "getpos/setpos 只在本地离线练习中使用",
    Feature.SCREEN_ANALYSIS: "只分析已录制的合法文件；线上实时画面禁用",
    Feature.INPUT_SIMULATION: "任何模式下都不模拟输入",
    Feature.MEMORY_ACCESS: "任何模式下都不读写游戏内存",
}


def evaluate(feature: Feature, mode: GameMode, *, strict_mode: bool = True) -> Permission:
    if not strict_mode and mode is GameMode.MATCH_OR_UNKNOWN:
        # 非严格模式只放开「本地资料查看」，其余仍拒绝
        if feature in {Feature.LIBRARY, Feature.QUICK_WINDOW}:
            return Permission(feature, mode, Decision.ALLOW_WITH_RULES, "非严格模式：仅允许本地资料查看")
    table = _TABLE.get(feature, {})
    decision = table.get(mode, Decision.DENY)
    return Permission(feature, mode, decision, _REASONS.get(feature, "未定义，按拒绝处理"))


def mode_from_gsi(snapshot: dict | None, *, practice_hint: bool = False) -> GameMode:
    """从 GSI 快照推断模式；无法确认时按最严格处理。

    注意：GSI 缺少字段**不能**推断出「这是离线练习」（文档 9.1）。
    """
    if practice_hint:
        return GameMode.OFFLINE_PRACTICE
    if not snapshot:
        return GameMode.MATCH_OR_UNKNOWN
    mode_info = snapshot.get("map") or {}
    if mode_info.get("mode") == "offline":
        return GameMode.OFFLINE_PRACTICE
    return GameMode.MATCH_OR_UNKNOWN
