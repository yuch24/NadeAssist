"""内置地图与区域元数据（仅为公开地图名与社区通用报点，不含任何视频/坐标素材）。

说明：
* 这里只有**地图名、中文名、别名、区域名**，属于社区通用叫法，
  不包含雷达图、投掷坐标或任何从视频提取的数据。
* 真实的道具坐标必须由用户离线练习采集后录入，程序不会自动生成。
* 别名用于中文检索（文档 8.3），可随时在设置/数据库里增补。
"""

from __future__ import annotations

from dataclasses import dataclass

from ..storage.repositories import MapRepository


@dataclass(frozen=True, slots=True)
class AreaSeed:
    label: str
    aliases: str = ""
    floor: int = 0


@dataclass(frozen=True, slots=True)
class MapSeed:
    game_name: str
    display_name: str
    aliases: str
    areas: tuple[AreaSeed, ...] = ()


_COMMON_AREAS = (
    AreaSeed("T 出生点", "T Spawn,匪家,出生点"),
    AreaSeed("CT 出生点", "CT Spawn,警家"),
    AreaSeed("A 点", "A Site,A区,A包点"),
    AreaSeed("B 点", "B Site,B区,B包点"),
    AreaSeed("中路", "Mid,中路"),
)

MAP_SEEDS: tuple[MapSeed, ...] = (
    MapSeed(
        "de_mirage",
        "荒漠迷城",
        "Mirage,米垃圾,荒漠迷城,沙漠迷城",
        (
            AreaSeed("T 出生点", "T Spawn,匪家"),
            AreaSeed("CT 出生点", "CT Spawn,警家"),
            AreaSeed("A 点", "A Site,A区,A包点"),
            AreaSeed("B 点", "B Site,B区,B包点"),
            AreaSeed("中路", "Mid,中路"),
            AreaSeed("窗口", "Window,VIP,窗,窗口位"),
            AreaSeed("连接", "Connector,连接器,连"),
            AreaSeed("短道", "Short,A Short,短"),
            AreaSeed("警家斜坡", "CT Ramp,斜坡"),
            AreaSeed("宫殿", "Palace,宫"),
            AreaSeed("丛林", "Jungle,丛"),
            AreaSeed("公寓楼", "Apartments,公寓,A楼"),
            AreaSeed("地下通道", "Underpass,地下,通道"),
            AreaSeed("厨房", "Kitchen,厨"),
            AreaSeed("B 公寓", "B Apps,B公寓"),
            AreaSeed("梯子", "Ladder,梯"),
            AreaSeed("售票厅", "Ticket Booth,售票"),
            AreaSeed("俄罗斯方块", "Tetris,方块"),
            AreaSeed("长椅", "Bench,长凳"),
            AreaSeed("匪家斜坡", "T Ramp,T斜坡"),
        ),
    ),
    MapSeed(
        "de_inferno",
        "炼狱小镇",
        "Inferno,小镇,炼狱小镇,炼狱",
        (
            AreaSeed("T 出生点", "T Spawn,匪家"),
            AreaSeed("CT 出生点", "CT Spawn,警家"),
            AreaSeed("A 点", "A Site,A区,A包点"),
            AreaSeed("B 点", "B Site,B区,B包点"),
            AreaSeed("香蕉道", "Banana,香蕉"),
            AreaSeed("二楼", "Balcony,阳台"),
            AreaSeed("书房", "Library,书"),
            AreaSeed("拱门", "Arch,拱"),
            AreaSeed("坑", "Pit,坑位"),
            AreaSeed("阁楼", "Attic,阁"),
            AreaSeed("中路", "Mid,中路"),
            AreaSeed("匪口", "T Apps,T口"),
            AreaSeed("墓地", "Graveyard,墓"),
            AreaSeed("CT 天台", "CT Roof,天台"),
        ),
    ),
    MapSeed(
        "de_dust2",
        "炙热沙城 II",
        "Dust2,沙二,沙2,炙热沙城",
        (
            AreaSeed("T 出生点", "T Spawn,匪家"),
            AreaSeed("CT 出生点", "CT Spawn,警家"),
            AreaSeed("A 点", "A Site,A区,A包点"),
            AreaSeed("B 点", "B Site,B区,B包点"),
            AreaSeed("A 大", "Long A,A大,长道"),
            AreaSeed("A 小", "Short A,A小,小道"),
            AreaSeed("中路", "Mid,中门"),
            AreaSeed("B 洞", "B Tunnels,B洞,通道"),
            AreaSeed("B 门", "B Doors,B门"),
            AreaSeed("上坡", "Catwalk,猫道"),
            AreaSeed("A 门", "Long Doors,A门"),
            AreaSeed("汽车", "Car,车"),
        ),
    ),
    MapSeed("de_nuke", "核子危机", "Nuke,核子,核电站", _COMMON_AREAS),
    MapSeed("de_overpass", "死亡游乐园", "Overpass,游乐园", _COMMON_AREAS),
    MapSeed("de_ancient", "远古遗迹", "Ancient,遗迹", _COMMON_AREAS),
    MapSeed("de_ancient_night", "远古遗迹（夜幕）", "Ancient Night,夜幕遗迹,遗迹夜晚,ancient_night", _COMMON_AREAS),
    MapSeed("de_anubis", "阿努比斯", "Anubis,阿努", _COMMON_AREAS),
    MapSeed("de_vertigo", "殒命大厦", "Vertigo,大厦", _COMMON_AREAS),
    MapSeed("de_train", "列车停放站", "Train,列车,火车站", _COMMON_AREAS),
)

#: 1.2.0 首屏地图图标栏使用的 10 张地图（顺序即界面顺序）。
MAP_DISPLAY_ORDER: tuple[str, ...] = (
    "de_mirage",
    "de_inferno",
    "de_dust2",
    "de_nuke",
    "de_overpass",
    "de_vertigo",
    "de_train",
    "de_ancient",
    "de_ancient_night",
    "de_anubis",
)


def seed_maps(maps: MapRepository, *, only_if_empty: bool = False) -> int:
    """写入/补齐地图与区域元数据。返回处理的地图数量。

    默认是幂等 upsert：老库升级后能自动获得新地图（如 de_ancient_night）
    与修正后的中文名，同时不会删除用户已有的地图或区域。
    """
    existing = {m.game_name for m in maps.list_maps()}
    if only_if_empty and existing:
        return 0
    count = 0
    for seed in MAP_SEEDS:
        info = maps.upsert(seed.game_name, seed.display_name, aliases=seed.aliases)
        for area in seed.areas:
            maps.upsert_area(info.id, area.label, aliases=area.aliases, floor=area.floor)
        count += 1
    return count
