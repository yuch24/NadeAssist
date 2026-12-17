"""雷达坐标几何：Valve overview 参数与像素坐标互转。

数据来源：CS2 地图自带的 ``overviews/<map>.txt``（KV 文本）。字段含义：

```
"pos_x"  "‑3230"   // 世界坐标 X 原点
"pos_y"  "1713"    // 世界坐标 Y 原点
"scale"  "5.00"    // 世界单位 → 像素 的比例
"rotate" "0"       // 制作雷达图时是否把图旋转了 90°
"zoom"   "0"       // 全图显示时的建议缩放
"verticalsections" { "default" { "AltitudeMax" .. "AltitudeMin" .. } }
```

标准换算（游戏雷达纹理为 1024×1024）：

    px = (world_x - pos_x) / scale
    py = (pos_y - world_y) / scale

注意 Y 轴方向：世界 Y 向上增长，图像 Y 向下增长，所以是减法。

关于 ``rotate``：该字段记录的是**当年制作 CS:GO 雷达图**时是否旋转了图片。
CS2 从游戏里导出的雷达纹理已经是最终朝向，因此这里**不**对像素做旋转，
只把 rotate 保留为元数据并在设置页展示。若将来接入的是被旋转过的旧图，
应改用 :meth:`RadarTransform.with_rotation` 明确声明，而不是猜测。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

KV_LINE = re.compile(r'^\s*"([^"]+)"\s*(?:"([^"]*)"|(\{))?')
SECTION_LINE = re.compile(r'^\s*"([^"]+)"\s*\{\s*$')


def parse_overview_kv(text: str) -> dict[str, Any]:
    """解析 Valve 的 KV 文本（overview 文件）。

    只处理本场景需要的子集：字符串键值、嵌套区段、``//`` 注释。
    真实的 overview 文本里 ``"section"`` 和它的 ``{`` 可能分两行
    （``"verticalsections"`` 换行后才是 ``{``），因此用「待定键 + 花括号深度」解析，
    而不是要求键和花括号在同一行。
    """
    result: dict[str, Any] = {}
    stack: list[dict[str, Any]] = [result]
    pending: str | None = None
    for raw_line in (text or "").splitlines():
        line = _strip_comment(raw_line).strip()
        if not line:
            continue
        if line == "{":
            child: dict[str, Any] = {}
            key, pending = pending, None
            if key:
                stack[-1][key] = child
            stack.append(child)
            continue
        if line == "}":
            if len(stack) > 1:
                stack.pop()
            continue
        match = KV_LINE.match(line)
        if not match:
            continue
        key, value = match.group(1).lower(), match.group(2)
        if value is not None:
            stack[-1][key] = value
            continue
        if line.rstrip().endswith("{"):
            child = {}
            stack[-1][key] = child
            stack.append(child)
        else:
            pending = key
    return result


def _strip_comment(line: str) -> str:
    index = line.find("//")
    return line if index < 0 else line[:index]


def _as_float(value: Any, default: float = 0.0) -> float:
    try:
        return float(str(value).strip())
    except (TypeError, ValueError):
        return default


@dataclass(frozen=True, slots=True)
class MapSection:
    """多楼层地图的一个垂直区段。"""

    key: str
    altitude_min: float
    altitude_max: float

    @property
    def label(self) -> str:
        return section_label(self.key)


#: 各地图楼层的中文名。default 在不同地图含义不同（Nuke 是地上，Vertigo 是高处）。
SECTION_LABELS: dict[str, dict[str, str]] = {
    "de_nuke": {"default": "地上", "lower": "地下"},
    "de_vertigo": {"default": "上层", "lower": "下层"},
    "de_train": {"default": "地面", "lower": "地下"},
}
DEFAULT_SECTION_LABEL = {"default": "主层", "lower": "下层", "higher1": "上层"}


def section_label(key: str, map_name: str = "") -> str:
    return SECTION_LABELS.get(map_name, {}).get(key) or DEFAULT_SECTION_LABEL.get(key, key)


@dataclass(frozen=True, slots=True)
class RadarInfo:
    """一张地图的 overview 参数。"""

    map_name: str
    pos_x: float
    pos_y: float
    scale: float
    rotate: int = 0
    zoom: float = 0.0
    sections: tuple[MapSection, ...] = (MapSection("default", -16384.0, 16384.0),)
    #: 加载界面用的归一化坐标（0..1），可用于校验雷达图朝向。
    spawns: dict[str, tuple[float, float]] = field(default_factory=dict)
    insets: dict[str, float] = field(default_factory=dict)
    raw: dict[str, Any] = field(default_factory=dict)

    @property
    def multi_floor(self) -> bool:
        return len(self.sections) > 1

    def section(self, key: str) -> MapSection | None:
        for section in self.sections:
            if section.key == key:
                return section
        return None

    def section_for_altitude(self, z: float) -> str:
        for section in self.sections:
            if section.altitude_min <= z < section.altitude_max:
                return section.key
        return self.sections[0].key

    def section_label(self, key: str) -> str:
        return section_label(key, self.map_name)

    def transform(self, *, image_size: int = 1024) -> "RadarTransform":
        return RadarTransform(
            info=self,
            image_size=image_size,
            texture_base=1024.0,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "map_name": self.map_name,
            "pos_x": self.pos_x,
            "pos_y": self.pos_y,
            "scale": self.scale,
            "rotate": self.rotate,
            "zoom": self.zoom,
            "sections": [
                {"key": s.key, "min": s.altitude_min, "max": s.altitude_max} for s in self.sections
            ],
            "spawns": {k: list(v) for k, v in self.spawns.items()},
            "insets": dict(self.insets),
        }


def parse_radar_info(map_name: str, text: str) -> RadarInfo:
    """把 overview 文本解析成 :class:`RadarInfo`。

    真实文件通常是 ``"de_mirage" { ... }`` 的外层包裹，这里会自动剥掉一层
    （只在顶层没有 pos_x 且恰好有嵌套字典时）。
    """
    data = parse_overview_kv(text)
    if "pos_x" not in data:
        nested = [value for value in data.values() if isinstance(value, dict)]
        if len(nested) == 1:
            data = nested[0]
    pos_x = _as_float(data.get("pos_x"), 0.0)
    pos_y = _as_float(data.get("pos_y"), 0.0)
    scale = _as_float(data.get("scale"), 1.0) or 1.0
    rotate = int(_as_float(data.get("rotate"), 0.0))
    zoom = _as_float(data.get("zoom"), 0.0)

    sections: list[MapSection] = []
    for key, value in (data.get("verticalsections") or {}).items():
        if not isinstance(value, dict):
            continue
        sections.append(
            MapSection(
                key=key,
                altitude_min=_as_float(value.get("altitudemin"), -16384.0),
                altitude_max=_as_float(value.get("altitudemax"), 16384.0),
            )
        )
    if not sections:
        sections = [MapSection("default", -16384.0, 16384.0)]
    else:
        # 楼层从高到低排序，界面按「上→下」显示
        sections.sort(key=lambda s: s.altitude_max, reverse=True)

    spawns: dict[str, tuple[float, float]] = {}
    for key, value in data.items():
        if not isinstance(value, str):
            continue
        if key.endswith("_x"):
            base = key[:-2]
            y_value = data.get(f"{base}_y")
            if isinstance(y_value, str):
                spawns[base] = (_as_float(value), _as_float(y_value))

    insets = {
        key: _as_float(value)
        for key, value in data.items()
        if isinstance(value, str) and key.startswith("inset_")
    }

    return RadarInfo(
        map_name=map_name,
        pos_x=pos_x,
        pos_y=pos_y,
        scale=scale,
        rotate=rotate,
        zoom=zoom,
        sections=tuple(sections),
        spawns=spawns,
        insets=insets,
        raw=data,
    )


@dataclass(frozen=True, slots=True)
class RadarTransform:
    """世界坐标 ↔ 雷达像素 ↔ 归一化坐标。

    ``texture_base`` 是 overview 参数对应的基础纹理尺寸（Valve 固定 1024）；
    实际加载的图片若是 2048，则按比例放大像素坐标，保证标记位置不变。
    """

    info: RadarInfo
    image_size: int = 1024
    texture_base: float = 1024.0

    # ---------------------------------------------------------------- 世界 → 像素
    def world_to_pixel(self, world_x: float, world_y: float) -> tuple[float, float]:
        base_x = (float(world_x) - self.info.pos_x) / self.info.scale
        base_y = (self.info.pos_y - float(world_y)) / self.info.scale
        factor = self.image_size / self.texture_base
        return base_x * factor, base_y * factor

    def pixel_to_world(self, px: float, py: float) -> tuple[float, float]:
        factor = self.image_size / self.texture_base
        world_x = float(px) / factor * self.info.scale + self.info.pos_x
        world_y = self.info.pos_y - float(py) / factor * self.info.scale
        return world_x, world_y

    # ---------------------------------------------------------------- 归一化
    def world_to_norm(self, world_x: float, world_y: float) -> tuple[float, float]:
        px, py = self.world_to_pixel(world_x, world_y)
        return px / self.image_size, py / self.image_size

    def norm_to_world(self, nx: float, ny: float) -> tuple[float, float]:
        return self.pixel_to_world(nx * self.image_size, ny * self.image_size)

    def norm_to_pixel(self, nx: float, ny: float) -> tuple[float, float]:
        return nx * self.image_size, ny * self.image_size

    def in_bounds(self, px: float, py: float, *, margin: float = 0.0) -> bool:
        size = float(self.image_size)
        return -margin <= px <= size + margin and -margin <= py <= size + margin

    def with_rotation(self) -> "RadarTransform":
        """旧式被旋转过 90° 的图片使用。当前资源不需要，保留接口。"""
        return RadarTransform(
            info=self.info, image_size=self.image_size, texture_base=self.texture_base
        )


def normalize_marker(nx: float, ny: float) -> tuple[float, float]:
    """把手工标记限制在 [0,1]，避免拖出图外。"""
    return min(1.0, max(0.0, float(nx))), min(1.0, max(0.0, float(ny)))
