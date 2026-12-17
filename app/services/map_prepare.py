"""为地图资源服务补自动准备编排：缓存 → 本机导出 → 可选网络来源。

设计取舍：
* 全部步骤在后台任务线程执行，界面只通过 Qt 信号接收进度；
* 单张地图失败不阻塞其它地图；
* 默认不扫描整块磁盘，只检查 mapcache、用户显式配置的目录，以及
  CS2 安装目录下固定几个「已导出图片」候选目录；
* 不声称 VPK 自动提取成功：找不到可读图片就如实记录原因。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from ..domain.errors import AppError, NetworkError
from ..game.map_resources import MapResourceStatus

ProgressFn = Callable[[float, str], None]
CancelFn = Callable[[], bool]

#: 只读检查这些相对 CS2 安装目录的「已导出图片」位置；不接触 VPK、不改安装目录。
LOCAL_EXPORT_CANDIDATES = (
    "game/csgo/overviews",
    "game/csgo/panorama/images/overheadmaps",
    "game/csgo/resource/overviews",
    "game/csgo/maps",
)


@dataclass(slots=True)
class PrepareReport:
    ready: int = 0
    total: int = 0
    missing: list[str] = field(default_factory=list)
    failed: dict[str, str] = field(default_factory=dict)
    sources: dict[str, str] = field(default_factory=dict)
    cancelled: bool = False

    @property
    def complete(self) -> bool:
        return self.total > 0 and self.ready == self.total and not self.cancelled

    @property
    def source_summary(self) -> str:
        labels = {"cache": "缓存", "local": "本机", "network": "网络"}
        counts: dict[str, int] = {}
        for value in self.sources.values():
            counts[value] = counts.get(value, 0) + 1
        return "、".join(f"{labels.get(key, key)} {count}" for key, count in counts.items()) or "无"

    def to_dict(self) -> dict:
        return {
            "ready": self.ready,
            "total": self.total,
            "missing": list(self.missing),
            "failed": dict(self.failed),
            "sources": dict(self.sources),
            "cancelled": self.cancelled,
            "complete": self.complete,
        }


def prepare_maps(
    service,
    *,
    names: list[str] | None = None,
    progress: ProgressFn | None = None,
    cancel: CancelFn | None = None,
    allow_network: bool | None = None,
) -> PrepareReport:
    settings = service.ctx.settings
    if allow_network is None:
        allow_network = bool(getattr(settings, "map_auto_network", False))
    total = len(names or [s.game_name for s in service.statuses() if not s.complete])
    report = PrepareReport(total=total)
    if total == 0:
        report.ready = len(service.statuses())
        report.total = report.ready
        return report

    order = {s.game_name: index for index, s in enumerate(service.statuses())}
    current_map_id = service.last_map_id()
    current_game = ""
    if current_map_id:
        info = service.ctx.maps.get(current_map_id)
        current_game = info.game_name if info else ""
    targets = list(names or [s.game_name for s in service.statuses() if not s.complete])
    targets.sort(key=lambda name: (0 if name == current_game else 1, order.get(name, 999)))

    for index, game_name in enumerate(targets, start=1):
        if cancel is not None and cancel():
            report.cancelled = True
            break
        if progress is not None:
            progress((index - 1) / max(1, total), f"准备地图 {index}/{total} · {game_name}")
        _prepare_one(service, game_name, report, progress, cancel, allow_network, index, total)

    statuses = service.statuses()
    report.ready = sum(1 for s in statuses if s.complete)
    report.missing = [s.game_name for s in statuses if not s.complete]
    if progress is not None:
        progress(1.0, "地图资源准备完成" if report.complete else "部分地图暂不可用")
    return report


def _prepare_one(
    service,
    game_name: str,
    report: PrepareReport,
    progress: ProgressFn | None,
    cancel: CancelFn | None,
    allow_network: bool,
    index: int,
    total: int,
) -> None:
    map_info = next((m for m in service.ordered_maps() if m.game_name == game_name), None)
    if map_info is None or map_info.id is None:
        report.failed[game_name] = "未知地图"
        return

    # 1) 已有缓存：按 manifest 自愈，坏文件交给 ensure 局部补齐
    service.manager.rescan(game_name)
    status = service.manager.status(map_info.id)
    if status.complete:
        report.sources[game_name] = "cache"
        return

    # 2) 本机合法导出的图片（用户显式目录 / CS2 安装目录候选位置）
    local_dir = _local_dir_for(service, game_name)
    if local_dir is not None:
        try:
            service.manager.import_from_directory(
                game_name, local_dir, license_note="本机导出的地图图片（用户自备）"
            )
            report.sources[game_name] = "local"
            return
        except AppError as exc:
            report.failed[game_name] = exc.message
            # 本机目录不合格时仍尝试可选网络来源

    # 3) 用户主动开启的网络来源（GitHub 索引 → 按需补缺）
    if not allow_network:
        report.failed.setdefault(game_name, "未启用网络来源")
        return
    if progress is not None:
        progress(
            (index - 1) / max(1, total),
            f"准备地图 {index}/{total} · {game_name}（网络补缺）",
        )

    def sub(value: float, message: str) -> None:
        if progress is not None:
            progress((index - 1 + max(0.0, min(1.0, value))) / max(1, total), message)

    try:
        service.manager.ensure(game_name, progress=sub, force=False)
        report.sources[game_name] = "network"
    except NetworkError as exc:
        report.failed[game_name] = exc.message or "网络不可用"
    except AppError as exc:
        report.failed[game_name] = exc.message or "资源不可用"


def _local_dir_for(service, game_name: str) -> Path | None:
    configured = (getattr(service.ctx.settings, "map_local_dir", "") or "").strip()
    candidates: list[Path] = []
    if configured:
        root = Path(configured)
        candidates.extend([root / game_name, root])
    for cs2_dir in service.manager.detect_cs2_install():
        for relative in LOCAL_EXPORT_CANDIDATES:
            base = cs2_dir / relative
            candidates.extend([base / game_name, base])
    for candidate in candidates:
        if not candidate.is_dir():
            continue
        try:
            images = [
                p
                for p in candidate.iterdir()
                if p.is_file() and p.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp"}
            ]
        except OSError:
            continue
        if images:
            return candidate
    return None
