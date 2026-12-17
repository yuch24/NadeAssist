"""资产库：把外部文件纳入项目资产根，按 SHA-256 去重。"""

from __future__ import annotations

import shutil
import uuid
from threading import RLock
from datetime import datetime
from pathlib import Path

from ..domain.enums import AssetKind
from ..domain.errors import DiskSpaceError, InvalidInputError, NotFoundError
from ..domain.models import Asset
from .paths import (
    ensure_dir,
    ensure_free_space,
    resolve_relative,
    safe_filename,
    sha256_file,
    to_relative,
)

_IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"}
_VIDEO_SUFFIXES = {".mp4", ".mkv", ".mov", ".webm", ".avi", ".flv", ".m4v", ".ts"}
_AUDIO_SUFFIXES = {".mp3", ".m4a", ".aac", ".wav", ".flac", ".ogg"}


def detect_kind(path: Path) -> AssetKind:
    suffix = path.suffix.lower()
    if suffix in _IMAGE_SUFFIXES:
        return AssetKind.IMAGE
    if suffix in _VIDEO_SUFFIXES:
        return AssetKind.VIDEO
    if suffix in _AUDIO_SUFFIXES:
        return AssetKind.AUDIO
    return AssetKind.OTHER


def _kind_dir(kind: AssetKind) -> str:
    return {
        AssetKind.VIDEO: "video",
        AssetKind.IMAGE: "image",
        AssetKind.AUDIO: "audio",
        AssetKind.OTHER: "other",
    }[kind]


class AssetStore:
    """资产根下的文件管理。

    目录结构::

        <assets_root>/video/<yyyy-mm>/<uuid>_<safe-name>.mp4
        <assets_root>/image/<yyyy-mm>/<uuid>.png
        <assets_root>/thumb/...
    """

    def __init__(self, root: Path) -> None:
        self.root = Path(root)
        self.import_lock = RLock()
        ensure_dir(self.root)

    # ------------------------------------------------------------ 查询
    def absolute(self, relative_path: str) -> Path:
        return resolve_relative(self.root, relative_path)

    def exists(self, relative_path: str) -> bool:
        try:
            return self.absolute(relative_path).exists()
        except InvalidInputError:
            return False

    # ------------------------------------------------------------ 写入
    def import_file(
        self,
        source: Path,
        *,
        kind: AssetKind | None = None,
        preferred_name: str | None = None,
        move: bool = False,
        digest: str | None = None,
    ) -> tuple[Path, str, int, AssetKind]:
        """把文件复制进资产根，返回 (目标路径, sha256, 字节数, kind)。"""
        source = Path(source)
        if not source.exists():
            raise NotFoundError("源文件不存在", detail=str(source))
        if not source.is_file():
            raise InvalidInputError("只支持导入普通文件", detail=str(source))
        kind = kind or detect_kind(source)
        size = source.stat().st_size
        ensure_free_space(self.root, size)
        digest = digest or sha256_file(source)
        rel_dir = Path(_kind_dir(kind)) / datetime.now().strftime("%Y-%m")
        target_dir = ensure_dir(self.root / rel_dir)
        stem = safe_filename(preferred_name or source.stem, fallback="asset")
        target = target_dir / f"{uuid.uuid4().hex[:12]}_{stem}{source.suffix.lower()}"
        part = target.with_suffix(target.suffix + ".part")
        try:
            if move:
                shutil.move(str(source), str(part))
            else:
                shutil.copyfile(source, part)
            part.replace(target)
        except OSError as exc:
            part.unlink(missing_ok=True)
            raise DiskSpaceError("导入文件失败", detail=str(exc)) from exc
        return target, digest, size, kind

    def import_bytes(self, data: bytes, *, suffix: str, kind: AssetKind, stem: str = "generated") -> Path:
        target_dir = ensure_dir(self.root / _kind_dir(kind) / datetime.now().strftime("%Y-%m"))
        target = target_dir / f"{uuid.uuid4().hex[:12]}_{safe_filename(stem)}{suffix}"
        target.write_bytes(data)
        return target

    def relative(self, path: Path) -> str:
        return to_relative(self.root, path)

    def delete_relative(self, relative_path: str) -> bool:
        try:
            path = self.absolute(relative_path)
        except InvalidInputError:
            return False
        try:
            path.unlink()
            return True
        except OSError:
            return False

    # ------------------------------------------------------------ 缓存目录
    @property
    def cache_dir(self) -> Path:
        return ensure_dir(self.root / "cache")

    @property
    def render_dir(self) -> Path:
        return ensure_dir(self.root / "clip")


def asset_from_row(row) -> Asset:
    return Asset(
        id=row["id"],
        kind=AssetKind.parse(row["kind"], AssetKind.OTHER),
        relative_path=row["relative_path"],
        sha256=row["sha256"],
        bytes=int(row["bytes"] or 0),
        width=row["width"],
        height=row["height"],
        duration_ms=row["duration_ms"],
        source_id=row["source_id"],
        source_start_ms=row["source_start_ms"],
        created_at=row["created_at"],
    )
