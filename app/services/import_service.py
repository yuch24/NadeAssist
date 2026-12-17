"""素材导入服务：解析与获取分离（文档 6.2）。

三条入口：
1. ``bookmark`` —— 只保存链接与时间戳，权利不明时的默认路径。
2. ``resolve`` + ``acquire`` —— 仅在有明确授权时下载；解析不触发下载。
3. ``import_local`` —— 本地文件，完全离线。

所有网络调用都经过 URL 白名单校验；下载失败按错误分类上抛，
不静默降级、不绕过访问控制。
"""

from __future__ import annotations

import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from ..context import AppContext
from ..domain.enums import AssetKind, Platform, RightsStatus
from ..domain.errors import (
    AppError,
    DependencyMissingError,
    InvalidInputError,
    MediaFormatError,
    NetworkError,
    NotFoundError,
    RightsBlockedError,
    UnsupportedUrlError,
)
from ..domain.models import Asset, Source
from ..safety.redaction import redact
from ..safety.url_validation import canonical_video_url, validate_redirect_chain, validate_url
from ..storage.db import utc_now
from ..storage.paths import ensure_free_space, safe_filename, sha256_file
from ..storage.assets import detect_kind

try:  # yt-dlp 为可选依赖：缺失时书签与本地导入仍然可用
    import yt_dlp  # type: ignore
    from yt_dlp.utils import DownloadError  # type: ignore

    YTDLP_AVAILABLE = True
except Exception:  # pragma: no cover - 依赖缺失路径
    yt_dlp = None  # type: ignore
    DownloadError = Exception  # type: ignore
    YTDLP_AVAILABLE = False


@dataclass(slots=True)
class PartInfo:
    index: int
    title: str
    duration_ms: int = 0


@dataclass(slots=True)
class FormatInfo:
    """一个可选的清晰度选项（已按高度聚合）。"""

    selector: str
    label: str
    height: int = 0
    fps: float = 0.0
    filesize_bytes: int = 0
    vcodec: str = ""
    note: str = ""
    recommended: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "selector": self.selector,
            "label": self.label,
            "height": self.height,
            "fps": self.fps,
            "filesize_bytes": self.filesize_bytes,
            "vcodec": self.vcodec,
            "note": self.note,
            "recommended": self.recommended,
        }


@dataclass(slots=True)
class SourcePreview:
    url: str
    canonical_url: str
    platform: Platform
    external_id: str | None
    title: str
    creator: str = ""
    duration_ms: int = 0
    thumbnail: str = ""
    thumbnail_path: str = ""
    parts: list[PartInfo] = field(default_factory=list)
    formats: list[FormatInfo] = field(default_factory=list)
    note: str = ""

    @property
    def recommended(self) -> FormatInfo | None:
        for fmt in self.formats:
            if fmt.recommended:
                return fmt
        return self.formats[0] if self.formats else None


@dataclass(slots=True)
class AcquireRequest:
    url: str
    rights_status: RightsStatus
    part_index: int | None = None
    start_ms: int | None = None
    end_ms: int | None = None
    max_height: int = 1080
    prefer_codec: str = "avc1"
    format_selector: str = ""


@dataclass(slots=True)
class AcquireResult:
    asset: Asset
    source: Source
    verified: bool = False
    duration_ms: int = 0
    width: int = 0
    height: int = 0
    has_audio: bool = False
    bytes: int = 0
    path: str = ""
    verification_note: str = ""


ProgressFn = Callable[[float, str], None]


class MediaImportService:
    def __init__(self, ctx: AppContext) -> None:
        self.ctx = ctx

    # ------------------------------------------------------------------ 解析
    def resolve(self, url: str) -> SourcePreview:
        parsed = validate_url(url)
        if not YTDLP_AVAILABLE:
            raise DependencyMissingError(
                "未安装 yt-dlp，无法在线解析链接；仍可使用「仅保存书签」和本地文件导入。"
            )
        if parsed.is_short_link:
            resolved = self._expand_short_link(parsed.url)
            parsed = validate_url(resolved, allow_short_link=False)
        target_url = canonical_video_url(parsed)
        opts = {
            "quiet": True,
            "no_warnings": True,
            "skip_download": True,
            "noplaylist": True,
            "extract_flat": False,
        }
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:  # type: ignore[union-attr]
                info = ydl.extract_info(target_url, download=False)
        except DownloadError as exc:  # type: ignore[misc]
            raise NetworkError("解析失败（链接失效、网络不通或站点限制）", detail=redact(str(exc))) from exc
        except Exception as exc:  # noqa: BLE001
            raise NetworkError("解析失败", detail=redact(str(exc))) from exc
        if not isinstance(info, dict):
            raise NetworkError("解析结果为空")
        return self._preview_from_info(parsed.url, info, parsed.external_id, parsed.part_id)

    def _preview_from_info(
        self, url: str, info: dict[str, Any], external_id: str | None, part_id: str | None
    ) -> SourcePreview:
        entries = info.get("entries") or []
        parts = [
            PartInfo(
                index=index + 1,
                title=str(entry.get("title") or f"P{index + 1}"),
                duration_ms=int((entry.get("duration") or 0) * 1000),
            )
            for index, entry in enumerate(entries)
            if isinstance(entry, dict)
        ]
        formats = self._build_formats(info, max_height=1080)
        duration = info.get("duration") or 0
        try:
            duration_ms = int(float(duration) * 1000)
        except (TypeError, ValueError):
            duration_ms = 0
        thumbnail = str(info.get("thumbnail") or "")
        return SourcePreview(
            url=url,
            canonical_url=canonical_video_url(validate_url(url), part_id),
            platform=Platform.BILIBILI,
            external_id=info.get("id") or external_id,
            title=str(info.get("title") or ""),
            creator=str(info.get("uploader") or info.get("creator") or ""),
            duration_ms=duration_ms,
            thumbnail=thumbnail,
            thumbnail_path=self._download_cover(thumbnail, info.get("id") or external_id or ""),
            parts=parts,
            formats=formats,
            note=f"分 P 数：{len(parts)}" if parts else "",
        )

    def _build_formats(self, info: dict[str, Any], *, max_height: int = 1080) -> list[FormatInfo]:
        """把 yt-dlp 的 formats 聚合为「按高度」的清晰度选项。

        B 站等站点通常把音视频分成两条流，因此选项的 selector 采用
        ``bv*[height=H][vcodec^=avc1]+ba`` 的合并写法；推荐值是 1080p H.264，
        与教学视频的清晰度/体积平衡最好。
        """
        video_formats = [
            fmt for fmt in (info.get("formats") or [])
            if isinstance(fmt, dict) and fmt.get("vcodec") not in (None, "none")
        ]
        best_audio_bytes = max(
            (
                int(fmt.get("filesize") or fmt.get("filesize_approx") or 0)
                for fmt in (info.get("formats") or [])
                if isinstance(fmt, dict) and (fmt.get("acodec") not in (None, "none")) and (fmt.get("vcodec") in (None, "none"))
            ),
            default=0,
        )
        by_height: dict[int, dict[str, Any]] = {}
        for fmt in video_formats:
            height = int(fmt.get("height") or 0)
            if height <= 0:
                continue
            current = by_height.get(height)
            # 同一高度优先 H.264（兼容性最好），其次码率更高者
            score = (str(fmt.get("vcodec", "")).startswith("avc1"), int(fmt.get("fps") or 0), int(fmt.get("tbr") or 0))
            if current is None or score > current["score"]:
                by_height[height] = {"fmt": fmt, "score": score}
        options: list[FormatInfo] = []
        for height in sorted(by_height, reverse=True):
            fmt = by_height[height]["fmt"]
            filesize = int(fmt.get("filesize") or fmt.get("filesize_approx") or 0)
            has_audio = fmt.get("acodec") not in (None, "none")
            total = filesize + (0 if has_audio else best_audio_bytes)
            fps = float(fmt.get("fps") or 0)
            vcodec = str(fmt.get("vcodec") or "")
            selector = f"bv*[height={height}][vcodec^=avc1]+ba/b[height={height}]/b[height<={height}]/b"
            if has_audio:
                selector = f"b[height={height}]/b[height<={height}]/b"
            note = "H.264" if vcodec.startswith("avc1") else ("HEVC" if vcodec.startswith(("hev", "hvc")) else (vcodec or "未知编码"))
            label = f"{height}p" + (f" {fps:g}fps" if fps else "") + f" · {note}"
            if total:
                label += f" · 约 {total / (1024 * 1024):.0f} MB"
            options.append(
                FormatInfo(
                    selector=selector,
                    label=label,
                    height=height,
                    fps=fps,
                    filesize_bytes=total,
                    vcodec=vcodec,
                    note=note,
                )
            )
        if options:
            preferred = next((opt for opt in options if opt.height == 1080), None)
            if preferred is None:
                below = [opt for opt in options if opt.height <= 1080]
                preferred = below[0] if below else options[-1]
            preferred.recommended = True
        return options[:12]

    def _download_cover(self, url: str, key: str) -> str:
        """尽力下载封面到本地缓存；失败不影响解析（仅少一张图）。"""
        if not url:
            return ""
        try:
            from ..safety.url_validation import validate_media_asset_url

            url = validate_media_asset_url(url)
        except AppError:
            return ""
        cache = self.ctx.data_dir / "cache" / "covers"
        try:
            cache.mkdir(parents=True, exist_ok=True)
        except OSError:
            return ""
        target = cache / f"{safe_filename(key or 'cover', fallback='cover')}.jpg"
        if target.exists() and target.stat().st_size > 0:
            return str(target)
        import urllib.request

        request = urllib.request.Request(url, headers={"User-Agent": "NadeAssist/1.3"})
        try:
            with urllib.request.urlopen(request, timeout=20) as response:  # noqa: S310 - 已校验域名
                data = response.read(3 * 1024 * 1024)
        except Exception:  # noqa: BLE001 - 封面属于锦上添花
            return ""
        if len(data) < 512:
            return ""
        try:
            tmp = target.with_suffix(".part")
            tmp.write_bytes(data)
            tmp.replace(target)
        except OSError:
            return ""
        return str(target)

    def _expand_short_link(self, url: str) -> str:
        """受控展开 b23.tv 短链：逐跳校验、限制跳数、拒绝跨源/私网/循环。

        不依赖 urllib 自动跟跳（那样会在校验前访问禁止目标）。
        """
        import urllib.error
        import urllib.request
        from urllib.parse import urljoin, urlparse

        from ..safety.url_validation import resolve_public_ip

        current = url
        seen: set[str] = set()
        opener = _no_redirect_opener()
        for _hop in range(5):
            if current in seen:
                raise UnsupportedUrlError("短链出现循环跳转")
            seen.add(current)
            parsed = validate_url(current, allow_short_link=True)
            host = urlparse(current).hostname or ""
            if not host or not resolve_public_ip(host):
                raise UnsupportedUrlError("短链目标不是可访问的公网地址", detail=host)
            request = urllib.request.Request(
                current, method="GET", headers={"User-Agent": "NadeAssist/1.0"}
            )
            try:
                with opener.open(request, timeout=15) as response:  # noqa: S310 - 已逐跳校验
                    final = response.geturl()
                    break
            except urllib.error.HTTPError as exc:
                if exc.code not in (301, 302, 303, 307, 308):
                    raise NetworkError("短链解析失败", detail=f"HTTP {exc.code}") from exc
                location = exc.headers.get("Location") if exc.headers else None
                if not location:
                    raise UnsupportedUrlError("短链跳转缺少目标地址")
                target = urljoin(current, location)
                if not target.lower().startswith("https://"):
                    raise UnsupportedUrlError("短链只允许跳转到 HTTPS 地址", detail=target[:80])
                try:
                    target_parsed = validate_url(target, allow_short_link=True)
                except UnsupportedUrlError as exc2:
                    raise UnsupportedUrlError("短链跳转到未允许的地址", detail=exc2.message) from exc2
                if target_parsed.is_short_link:
                    raise UnsupportedUrlError("短链连续跳转，已拒绝")
                # 目标已通过白名单校验：直接返回，不再自动访问下一跳
                return target
            except Exception as exc:  # noqa: BLE001
                raise NetworkError("短链解析失败", detail=redact(str(exc))) from exc
        else:
            raise UnsupportedUrlError("短链跳转次数过多，已停止")
        if not final:
            raise UnsupportedUrlError("短链没有返回有效地址")
        final_parsed = validate_redirect_chain(final)
        if final_parsed.is_short_link:
            raise UnsupportedUrlError("短链最终仍指向短链，已拒绝")
        return final

    # ------------------------------------------------------------------ 书签
    def bookmark(
        self,
        url: str,
        *,
        title: str = "",
        part_id: str | None = None,
        start_ms: int | None = None,
        note: str = "",
    ) -> Source:
        parsed = validate_url(url)
        source = Source(
            id="",
            platform=parsed.platform,
            title=title or (parsed.external_id or "B 站素材"),
            canonical_url=canonical_video_url(parsed, part_id or parsed.part_id),
            external_id=parsed.external_id,
            part_id=part_id or parsed.part_id,
            rights_status=RightsStatus.BOOKMARK_ONLY,
            rights_note=note or "仅保存链接，未下载视频",
            imported_at=utc_now(),
        )
        if start_ms is not None:
            source.rights_note = f"{source.rights_note}；起点 {start_ms} ms"
        return self.ctx.sources.create(source)

    # ------------------------------------------------------------------ 获取
    def acquire(
        self,
        request: AcquireRequest,
        *,
        progress: ProgressFn | None = None,
        cancel_check: Callable[[], None] | None = None,
    ) -> tuple[Asset, Source]:
        if request.rights_status != RightsStatus.AUTHORIZED:
            raise RightsBlockedError(
                "该素材权利状态不是「已获授权」，只能保存链接。请确认拥有合法权利后再下载。"
            )
        parsed = validate_url(request.url)
        target_url = canonical_video_url(parsed, request.part_index or parsed.part_id)
        if not YTDLP_AVAILABLE:
            raise DependencyMissingError("未安装 yt-dlp，无法下载在线素材")
        start_ms, end_ms = self._validate_range(request.start_ms, request.end_ms)

        target_dir = self.ctx.assets.root / "video" / time.strftime("%Y-%m")
        target_dir.mkdir(parents=True, exist_ok=True)
        ensure_free_space(target_dir, 800 * 1024 * 1024)
        stem = safe_filename(f"{parsed.external_id or 'bili'}_{int(time.time())}", fallback="bili")
        outtmpl = str(target_dir / f"{stem}.%(ext)s")

        def hook(payload: dict[str, Any]) -> None:
            if cancel_check:
                cancel_check()
            if progress is None:
                return
            status = payload.get("status")
            if status == "downloading":
                total = payload.get("total_bytes") or payload.get("total_bytes_estimate") or 0
                done = payload.get("downloaded_bytes") or 0
                speed = float(payload.get("speed") or 0)
                speed_text = f"{speed / 1024 / 1024:.1f} MB/s" if speed else "—"
                eta = payload.get("eta")
                eta_text = f"，剩余 {int(eta)}s" if isinstance(eta, (int, float)) else ""
                if total:
                    progress(
                        min(0.97, done / total),
                        f"下载中 {done / 1024 / 1024:.1f}/{total / 1024 / 1024:.1f} MB · {speed_text}{eta_text}",
                    )
                else:
                    progress(0.3, f"下载中 {done / 1024 / 1024:.1f} MB · {speed_text}")
            elif status == "finished":
                progress(0.98, "下载完成，正在调用 FFmpeg 合并音视频…")

        toolchain = self.ctx.toolchain
        selector = request.format_selector or (
            f"bv*[height<={request.max_height}][vcodec^={request.prefer_codec}]+ba/"
            f"b[height<={request.max_height}]/b"
        )
        opts: dict[str, Any] = {
            "quiet": True,
            "no_warnings": True,
            "noplaylist": True,
            "outtmpl": outtmpl,
            "format": selector,
            "merge_output_format": "mp4",
            "progress_hooks": [hook],
            "overwrites": False,
            "continuedl": True,
            "retries": 3,
            "fragment_retries": 3,
            "concurrent_fragment_downloads": 1,
        }
        if toolchain.ffmpeg:
            # 显式指定，避免 GUI 进程 PATH 与终端不一致导致「音视频合并没有执行」
            opts["ffmpeg_location"] = str(Path(toolchain.ffmpeg).parent)
        if request.part_index:
            opts["playlist_items"] = str(request.part_index)
        if start_ms is not None and end_ms is not None:
            # 上游片段下载能力；失败时由调用方决定是否整段下载后本地剪辑
            opts["download_ranges"] = _range_factory(start_ms, end_ms)
            opts["force_keyframes_at_cuts"] = True

        try:
            with yt_dlp.YoutubeDL(opts) as ydl:  # type: ignore[union-attr]
                info = ydl.extract_info(target_url, download=True)
        except DownloadError as exc:  # type: ignore[misc]
            raise NetworkError("下载失败（网络、权限或站点限制）", detail=redact(str(exc))) from exc
        except AppError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise NetworkError("下载失败", detail=redact(str(exc))) from exc

        produced = self._find_downloaded(target_dir, stem)
        if produced is None:
            raise NetworkError("下载结束但没有找到输出文件")
        if progress:
            progress(0.99, "校验输出文件…")

        # 关键：不能只信「任务状态成功」。真正 probe 一遍，确认有视频流且时长有效。
        info_probe = None
        try:
            info_probe = self.ctx.probe.probe(produced)
        except AppError as exc:
            produced.unlink(missing_ok=True)
            raise MediaFormatError(
                "下载完成但文件无法解码，已删除损坏文件；请重试或换清晰度",
                detail=str(exc),
            ) from exc

        source = Source(
            id="",
            platform=Platform.BILIBILI,
            title=str((info or {}).get("title") or ""),
            canonical_url=canonical_video_url(parsed, request.part_index or parsed.part_id),
            external_id=parsed.external_id,
            part_id=str(request.part_index) if request.part_index else parsed.part_id,
            creator=str((info or {}).get("uploader") or ""),
            duration_ms=int(((info or {}).get("duration") or 0) * 1000) or None,
            rights_status=RightsStatus.AUTHORIZED,
            rights_note="用户确认已获授权后下载",
            imported_at=utc_now(),
        )
        self.ctx.sources.create(source)
        asset = self._register_asset(produced, source_id=source.id, source_start_ms=start_ms)
        if progress:
            progress(1.0, f"下载完成：{info_probe.width}×{info_probe.height} · {info_probe.duration_ms} ms")
        return AcquireResult(
            asset=asset,
            source=source,
            verified=True,
            duration_ms=info_probe.duration_ms,
            width=info_probe.width,
            height=info_probe.height,
            has_audio=info_probe.has_audio,
            bytes=produced.stat().st_size,
            path=str(produced),
            verification_note="ffprobe 校验通过（含视频流）",
        )

    @staticmethod
    def _validate_range(start_ms: int | None, end_ms: int | None) -> tuple[int | None, int | None]:
        if start_ms is None and end_ms is None:
            return None, None
        if start_ms is None or end_ms is None:
            raise InvalidInputError("时间段必须同时给出起点与终点")
        if start_ms < 0 or end_ms <= start_ms:
            raise InvalidInputError("时间段不合法：需要 0 ≤ 起点 < 终点")
        return start_ms, end_ms

    @staticmethod
    def _find_downloaded(directory: Path, stem: str) -> Path | None:
        candidates = [
            p
            for p in directory.glob(f"{stem}.*")
            if p.is_file() and p.suffix.lower() not in {".part", ".ytdl", ".temp"}
        ]
        if not candidates:
            return None
        candidates.sort(key=lambda p: p.stat().st_size, reverse=True)
        return candidates[0]

    # ------------------------------------------------------------------ 本地
    def import_local(
        self,
        path: Path,
        *,
        title: str = "",
        progress: ProgressFn | None = None,
        move: bool = False,
    ) -> tuple[Asset, Source]:
        path = Path(path)
        if not path.is_file():
            raise NotFoundError("文件不存在", detail=str(path))
        if progress:
            progress(0.05, "检查相同素材")
        try:
            digest = sha256_file(path)
            # 同一应用内并发导入时，查询和登记之间不能插入第二份相同素材。
            with self.ctx.assets.import_lock:
                return self._import_checked(path, title, digest, move, progress)
        except OSError as exc:
            raise InvalidInputError("无法读取或复制素材，请检查权限及可用空间") from exc

    def _import_checked(self, path: Path, title: str, digest: str, move: bool,
                        progress: ProgressFn | None) -> tuple[Asset, Source]:
        repo = self.ctx.assets_repo
        store = self.ctx.assets
        kind = detect_kind(path)
        released = repo.released_match(digest) if kind == AssetKind.VIDEO else None
        for asset in repo.find_by_sha(digest):
            if asset.kind != kind or not store.exists(asset.relative_path):
                continue
            if kind == AssetKind.VIDEO and Path(asset.relative_path).parts[0] != "video":
                continue
            source = self.ctx.sources.get(asset.source_id)
            if (source or kind == AssetKind.IMAGE) and sha256_file(store.absolute(asset.relative_path)) == digest:
                if not source:
                    source = self.ctx.sources.create(Source(
                        id="", platform=Platform.LOCAL, title=title or path.stem,
                        rights_status=RightsStatus.AUTHORIZED, rights_note="本地图片", imported_at=utc_now(),
                    ))
                if progress:
                    progress(1.0, "已复用相同素材")
                return asset, source
        if progress:
            progress(0.2, "复制到素材库")
        target, _, size, _ = store.import_file(path, preferred_name=title or path.stem,
                                                move=move, digest=digest)
        try:
            if sha256_file(target) != digest:
                raise InvalidInputError("导入期间文件内容发生变化，请重试")
            source = self.ctx.sources.get(released.source_id) if released else None
            if released and source:
                asset = repo.restore_copy(released, store.relative(target), size)
            else:
                source = self.ctx.sources.create(Source(
                    id="", platform=Platform.LOCAL, title=title or path.stem,
                    rights_status=RightsStatus.AUTHORIZED, rights_note="本地文件导入（用户自有或已获授权）",
                    imported_at=utc_now(),
                ))
                asset = self._register_asset(target, source_id=source.id, source_start_ms=None, digest=digest)
        except Exception:
            if not move:
                store.delete_relative(store.relative(target))
            raise
        if progress:
            progress(1.0, "导入完成")
        return asset, source

    def import_picture(self, path: Path) -> Asset:
        """图文卡片单独保存来源，重复图片在写文件前复用。"""
        if detect_kind(path) != AssetKind.IMAGE:
            raise InvalidInputError("请选择有效的图片文件")
        try:
            digest = sha256_file(path)
            with self.ctx.assets.import_lock:
                for asset in self.ctx.assets_repo.find_by_sha(digest):
                    if asset.kind == AssetKind.IMAGE and self.ctx.assets.exists(asset.relative_path):
                        existing = self.ctx.assets.absolute(asset.relative_path)
                        if sha256_file(existing) == digest:
                            return asset
                target, _, _, _ = self.ctx.assets.import_file(path, digest=digest)
                return self._register_asset(target, source_id=None, source_start_ms=None, digest=digest)
        except OSError as exc:
            raise InvalidInputError("无法读取图片，请检查文件和权限") from exc

    def _register_asset(self, path: Path, *, source_id: str | None, source_start_ms: int | None,
                        digest: str | None = None) -> Asset:
        kind = detect_kind(path)
        digest = digest or sha256_file(path)
        width = height = None
        duration_ms = None
        if kind == AssetKind.IMAGE:
            try:
                width, height = self.ctx.probe.probe_image(path)
            except AppError:
                width, height = None, None
        elif kind == AssetKind.VIDEO:
            try:
                info = self.ctx.probe.probe(path)
                width, height, duration_ms = info.width, info.height, info.duration_ms
            except AppError:
                info = None
        asset = Asset(
            id="",
            kind=kind,
            relative_path=self.ctx.assets.relative(path),
            sha256=digest,
            bytes=path.stat().st_size,
            width=width,
            height=height,
            duration_ms=duration_ms,
            source_id=source_id,
            source_start_ms=source_start_ms,
            created_at=utc_now(),
        )
        return self.ctx.assets_repo.create(asset)

    # ------------------------------------------------------------------ 诊断
    def ytdlp_version(self) -> str:
        if not YTDLP_AVAILABLE:
            return ""
        try:
            return str(getattr(yt_dlp.version, "__version__", ""))
        except Exception:  # pragma: no cover
            return ""


def _no_redirect_opener():
    """返回不自动跟跳的 opener，便于逐跳校验 Location。"""
    import urllib.request

    class _NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001
            return None

    return urllib.request.build_opener(_NoRedirect)


def _range_factory(start_ms: int, end_ms: int):
    """构造 yt-dlp 的 download_ranges 回调。"""

    def _factory(info_dict, ydl):  # noqa: ANN001, ARG001
        return [{"start_time": start_ms / 1000.0, "end_time": end_ms / 1000.0}]

    return _factory


def ytdlp_cli_version() -> str:
    """供诊断工具使用的 CLI 版本探测。"""
    try:
        out = subprocess.run(
            ["yt-dlp", "--version"], capture_output=True, text=True, timeout=20
        )
        return (out.stdout or "").strip()
    except (OSError, subprocess.SubprocessError):
        return ""
