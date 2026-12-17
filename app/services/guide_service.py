"""官方地图指南（annotations）的本地生成与往返。

重要边界（文档 9.3 / 14）：
* 未在真实 CS2 客户端中验证前，本模块**不声称**产出的文件可以直接被游戏加载。
  导出的是带格式版本号的中间格式 ``nadeassist-guide/1``，用于预览节点预算、
  留档与后续人工转换；真实游戏格式的写入/读回待用户提供离线样本后实现（见 BLOCKERS）。
* 节点只能来自用户录入并验证的坐标；缺失坐标的道具只生成卡片，不生成虚构标注。
* 节点预算按实际文件计数，不假设「每个道具 3 个节点」。
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..context import AppContext
from ..domain.errors import InvalidInputError, NotFoundError
from ..domain.models import Lineup
from ..version import GUIDE_FORMAT_VERSION

#: 已知规则基线：2026-03-18 公告提到部分模式每半场最多 30 个节点。
#: 这是**基线**而非承诺，实际以游戏自身校验为准。
DEFAULT_NODE_BUDGET = 30

_GETPOS = re.compile(
    r"setpos\s+(-?\d+(?:\.\d+)?)\s+(-?\d+(?:\.\d+)?)\s+(-?\d+(?:\.\d+)?)", re.IGNORECASE
)
_SETANG = re.compile(
    r"setang\s+(-?\d+(?:\.\d+)?)\s+(-?\d+(?:\.\d+)?)\s+(-?\d+(?:\.\d+)?)", re.IGNORECASE
)


@dataclass(slots=True)
class GuideNode:
    lineup_id: str
    name: str
    grenade_type: str
    xyz: list[float]
    angles: list[float] | None = None
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "lineup_id": self.lineup_id,
            "name": self.name,
            "grenade_type": self.grenade_type,
            "position": {"x": self.xyz[0], "y": self.xyz[1], "z": self.xyz[2]},
            "angles": (
                {"pitch": self.angles[0], "yaw": self.angles[1], "roll": self.angles[2]}
                if self.angles
                else None
            ),
            "note": self.note,
        }


@dataclass(slots=True)
class GuideDocument:
    map_name: str
    map_revision: str | None
    nodes: list[GuideNode] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    budget: int = DEFAULT_NODE_BUDGET
    extra: dict[str, Any] = field(default_factory=dict)
    format_version: str = GUIDE_FORMAT_VERSION

    @property
    def node_count(self) -> int:
        return len(self.nodes)

    @property
    def over_budget(self) -> bool:
        return self.node_count > self.budget

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "format": self.format_version,
            "map": self.map_name,
            "map_revision": self.map_revision,
            "node_count": self.node_count,
            "node_budget": self.budget,
            "over_budget": self.over_budget,
            "warnings": list(self.warnings),
            "nodes": [node.to_dict() for node in self.nodes],
        }
        payload.update(self.extra)
        return payload


def parse_getpos(text: str) -> tuple[list[float], list[float] | None]:
    """解析控制台 ``setpos ...; setang ...`` 输出。

    只接受数值，不接受任何命令执行；解析失败给出明确错误。
    """
    if not text or not text.strip():
        raise InvalidInputError("坐标文本为空")
    pos = _GETPOS.search(text)
    if not pos:
        raise InvalidInputError("未找到 setpos 坐标，请粘贴控制台 getpos 输出", detail=text[:120])
    xyz = [float(pos.group(1)), float(pos.group(2)), float(pos.group(3))]
    ang = _SETANG.search(text)
    angles = [float(ang.group(1)), float(ang.group(2)), float(ang.group(3))] if ang else None
    return xyz, angles


class GuideService:
    def __init__(self, ctx: AppContext) -> None:
        self.ctx = ctx

    # ---------------------------------------------------------------- 生成
    def build(
        self,
        map_id: int,
        *,
        lineup_ids: list[str] | None = None,
        budget: int = DEFAULT_NODE_BUDGET,
        verified_only: bool = False,
    ) -> GuideDocument:
        map_info = self.ctx.maps.get(map_id)
        if map_info is None:
            raise NotFoundError("地图不存在", detail=str(map_id))
        if lineup_ids is not None:
            lineups = [self.ctx.lineups.get(lid) for lid in dict.fromkeys(lineup_ids)]
            lineups = [l for l in lineups if l is not None and l.map_id == map_id]
        else:
            lineups = [l for l in self.ctx.lineups.list_all() if l.map_id == map_id]
        nodes: list[GuideNode] = []
        warnings: list[str] = []
        for lineup in lineups:
            if verified_only and lineup.verification_status.value != "verified":
                warnings.append(f"「{lineup.name}」尚未验证，未纳入精简指南")
                continue
            if map_info.map_revision and lineup.map_revision != map_info.map_revision:
                warnings.append(f"「{lineup.name}」地图版本未记录或不匹配，请复核")
                if verified_only:
                    continue
            node = self._node_for(lineup, warnings)
            if node is not None:
                nodes.append(node)
        doc = GuideDocument(
            map_name=map_info.game_name,
            map_revision=map_info.map_revision,
            nodes=nodes,
            warnings=warnings,
            budget=budget,
        )
        if doc.over_budget:
            doc.warnings.append(
                f"节点数 {doc.node_count} 超过预算 {budget}，游戏端可能拒绝加载；请减少道具或分批导出。"
            )
        return doc

    def _node_for(self, lineup: Lineup, warnings: list[str]) -> GuideNode | None:
        if lineup.verification_status.value not in {"verified", "unverified"}:
            warnings.append(f"「{lineup.name}」状态为 {lineup.verification_label}，未纳入节点")
            return None
        if not lineup.xyz_json:
            warnings.append(f"「{lineup.name}」没有可靠坐标，只生成卡片、不生成节点")
            return None
        try:
            data = json.loads(lineup.xyz_json)
        except (TypeError, ValueError):
            warnings.append(f"「{lineup.name}」坐标字段损坏，已跳过")
            return None
        xyz = self._coerce_xyz(data)
        if xyz is None:
            warnings.append(f"「{lineup.name}」坐标不完整，已跳过")
            return None
        angles = None
        if lineup.angles_json:
            try:
                angles = self._coerce_angles(json.loads(lineup.angles_json))
            except (TypeError, ValueError):
                angles = None
        if lineup.verification_status.value != "verified":
            warnings.append(f"「{lineup.name}」尚未验证，节点仅供预览")
        return GuideNode(
            lineup_id=lineup.id,
            name=lineup.name,
            grenade_type=lineup.grenade_type.value,
            xyz=xyz,
            angles=angles,
            note=lineup.instructions[:200],
        )

    @staticmethod
    def _coerce_xyz(value: Any) -> list[float] | None:
        if isinstance(value, dict):
            try:
                result = [float(value["x"]), float(value["y"]), float(value["z"])]
                return result if all(math.isfinite(v) for v in result) else None
            except (KeyError, TypeError, ValueError):
                return None
        if isinstance(value, (list, tuple)) and len(value) >= 3:
            try:
                result = [float(value[0]), float(value[1]), float(value[2])]
                return result if all(math.isfinite(v) for v in result) else None
            except (TypeError, ValueError):
                return None
        return None

    @staticmethod
    def _coerce_angles(value: Any) -> list[float] | None:
        if isinstance(value, dict) and "pitch" in value and "yaw" in value:
            value = [value["pitch"], value["yaw"], value.get("roll", 0)]
        return GuideService._coerce_xyz(value)

    # ---------------------------------------------------------------- 落盘
    def export(self, document: GuideDocument, path: Path) -> Path:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = document.to_dict()
        text = json.dumps(payload, ensure_ascii=False, indent=2)
        tmp = path.with_suffix(path.suffix + ".part")
        tmp.write_text(text, encoding="utf-8")
        tmp.replace(path)
        return path

    def import_file(self, path: Path) -> GuideDocument:
        """读回中间格式；保留未知字段（extra）以支持无损往返。"""
        path = Path(path)
        if not path.exists():
            raise NotFoundError("指南文件不存在", detail=str(path))
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise InvalidInputError("指南文件不是有效的 JSON", detail=str(exc)) from exc
        if not isinstance(payload, dict):
            raise InvalidInputError("指南文件结构不正确")
        fmt = payload.get("format", "")
        if fmt != GUIDE_FORMAT_VERSION:
            raise InvalidInputError(
                "不是 NadeAssist 中间格式的指南文件（当前版本 "
                f"{GUIDE_FORMAT_VERSION}）",
                detail=str(fmt),
            )
        nodes_payload = payload.get("nodes")
        if not isinstance(nodes_payload, list):
            raise InvalidInputError("指南文件缺少 nodes 数组")
        nodes: list[GuideNode] = []
        warnings: list[str] = []
        for index, raw in enumerate(nodes_payload):
            node = self._node_from_raw(raw, warnings, index)
            if node:
                nodes.append(node)
        known = {"format", "map", "map_revision", "node_count", "node_budget", "over_budget", "warnings", "nodes"}
        extra = {k: v for k, v in payload.items() if k not in known}
        return GuideDocument(
            map_name=str(payload.get("map") or ""),
            map_revision=payload.get("map_revision"),
            nodes=nodes,
            warnings=warnings,
            budget=int(payload.get("node_budget") or DEFAULT_NODE_BUDGET),
            extra=extra,
        )

    @staticmethod
    def _node_from_raw(raw: Any, warnings: list[str], index: int) -> GuideNode | None:
        if not isinstance(raw, dict):
            warnings.append(f"第 {index + 1} 个节点不是对象，已跳过")
            return None
        position = raw.get("position") or {}
        try:
            xyz = [float(position["x"]), float(position["y"]), float(position["z"])]
        except (KeyError, TypeError, ValueError):
            warnings.append(f"第 {index + 1} 个节点坐标不完整，已跳过")
            return None
        angles = raw.get("angles")
        parsed_angles = None
        if isinstance(angles, dict):
            try:
                parsed_angles = [
                    float(angles["pitch"]),
                    float(angles["yaw"]),
                    float(angles.get("roll", 0.0)),
                ]
            except (KeyError, TypeError, ValueError):
                parsed_angles = None
        return GuideNode(
            lineup_id=str(raw.get("lineup_id") or ""),
            name=str(raw.get("name") or f"节点 {index + 1}"),
            grenade_type=str(raw.get("grenade_type") or ""),
            xyz=xyz,
            angles=parsed_angles,
            note=str(raw.get("note") or ""),
        )

    # ---------------------------------------------------------------- 统计
    def estimate(self, map_id: int) -> dict[str, int]:
        doc = self.build(map_id)
        return {
            "nodes": doc.node_count,
            "budget": doc.budget,
            "remaining": max(0, doc.budget - doc.node_count),
            "warnings": len(doc.warnings),
        }
