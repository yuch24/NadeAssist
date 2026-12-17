"""应用上下文：把存储、媒体、任务、服务装配在一起。

界面只依赖 ``AppContext``，不自己 new 数据库或 FFmpeg，
这样测试可以传入临时目录跑完整的真实链路。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from .jobs.queue import JobQueue
from .media.ffmpeg import FFmpegRunner, Toolchain, detect_toolchain
from .media.probe import MediaProbe
from .media.render import ClipRenderer
from .services.settings_service import AppSettings
from .storage.assets import AssetStore
from .storage.db import Database
from .storage.map_resources_repo import MapResourceRepository
from .storage.paths import ensure_dir, resolve_data_dir
from .storage.repositories import (
    AssetRepository,
    CollectionRepository,
    JobRepository,
    LineupRepository,
    MapRepository,
    PracticeRepository,
    ReviewRepository,
    SettingsRepository,
    SourceRepository,
    TagRepository,
)
from .storage.seed import seed_maps


@dataclass
class AppContext:
    data_dir: Path
    db: Database
    assets: AssetStore
    maps: MapRepository
    sources: SourceRepository
    assets_repo: AssetRepository
    lineups: LineupRepository
    jobs_repo: JobRepository
    practice: PracticeRepository
    review: ReviewRepository
    tags: TagRepository
    settings_repo: SettingsRepository
    collections: CollectionRepository
    settings: AppSettings
    toolchain: Toolchain
    queue: JobQueue
    map_res_repo: MapResourceRepository
    data_dir_warning: str = ""
    logs: list[str] = field(default_factory=list)

    # ------------------------------------------------------------- 构造
    @classmethod
    def create(
        cls,
        data_dir: Path | None = None,
        *,
        start_queue: bool = True,
        max_heavy_jobs: int | None = None,
    ) -> "AppContext":
        root, warning = resolve_data_dir(Path(data_dir) if data_dir else None)
        ensure_dir(root)
        db = Database(root / "nadeassist.db", backup_dir=root / "backups")
        db.migrate()
        settings_repo = SettingsRepository(db)
        maps = MapRepository(db)
        seed_maps(maps)
        settings = AppSettings.load(settings_repo)
        asset_root = settings.asset_root(root / "assets")
        ensure_dir(asset_root)
        toolchain = detect_toolchain(settings.ffmpeg_path, settings.ffprobe_path)
        queue = JobQueue(
            db,
            max_heavy_jobs=max_heavy_jobs or settings.max_heavy_jobs,
        )
        ctx = cls(
            data_dir=root,
            db=db,
            assets=AssetStore(asset_root),
            maps=maps,
            sources=SourceRepository(db),
            assets_repo=AssetRepository(db),
            lineups=LineupRepository(db),
            jobs_repo=JobRepository(db),
            practice=PracticeRepository(db),
            review=ReviewRepository(db),
            tags=TagRepository(db),
            settings_repo=settings_repo,
            collections=CollectionRepository(db),
            settings=settings,
            toolchain=toolchain,
            queue=queue,
            map_res_repo=MapResourceRepository(db),
            data_dir_warning=warning,
        )
        if start_queue:
            queue.start()
        return ctx

    # ------------------------------------------------------------- 派生
    @property
    def map_resources(self):
        """地图资源管理器（延迟导入，避免 context 与 game 层循环依赖）。"""
        from .game.map_resources import MapResourceManager

        if getattr(self, "_map_resources", None) is None:
            self._map_resources = MapResourceManager(
                cache_root=self.data_dir / "mapcache",
                maps=self.maps,
                repo=self.map_res_repo,
            )
        return self._map_resources
    @property
    def runner(self) -> FFmpegRunner:
        return FFmpegRunner(self.toolchain)

    @property
    def probe(self) -> MediaProbe:
        return MediaProbe(self.runner)

    @property
    def renderer(self) -> ClipRenderer:
        return ClipRenderer(self.runner)

    def refresh_toolchain(self) -> Toolchain:
        self.toolchain = detect_toolchain(self.settings.ffmpeg_path, self.settings.ffprobe_path)
        # 工具链变化后，统一管理器的缓存必须失效，避免界面显示旧版本/旧路径。
        self._toolchain_manager = None
        return self.toolchain

    @property
    def toolchain_manager(self):
        """统一第三方工具探测入口（FFmpeg/FFprobe/yt-dlp/PySide6）。"""
        from .services.toolchain_manager import ToolchainManager

        if getattr(self, "_toolchain_manager", None) is None:
            self._toolchain_manager = ToolchainManager(self)
        return self._toolchain_manager

    def close(self) -> None:
        try:
            self.queue.stop()
        finally:
            self.db.close()

    def log(self, message: str) -> None:
        from .safety.redaction import redact

        self.logs.append(redact(message))
        del self.logs[:-500]
