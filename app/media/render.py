"""精确剪辑与关键帧提取。

设计要点：
* ``-ss`` 位于 ``-i`` 之前做输入定位，配合重编码保证剪切边界准确（文档 7.4）。
* ``-t`` 是**持续时间**，不是结束时间；内部统一由 start/end 换算。
* 单段走快速路径；多段用 filter_complex trim + concat，统一分辨率与编码参数。
* 无音轨：直接放弃音频映射，任务不应失败（文档 7.4）。
* 输出先写 ``.part`` 再原子改名，避免半成品被当成成品。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

from ..domain.errors import InvalidRegionError, MediaFormatError
from ..domain.models import Segment, VideoInfo
from .ffmpeg import Cancellation, FFmpegRunner, ProgressCallback


def _part_path(target: Path) -> Path:
    """生成保留原始扩展名的临时输出路径（ffmpeg 靠扩展名选封装器）。"""
    return target.with_name(f"{target.stem}.part-{uuid.uuid4().hex[:8]}{target.suffix}")


@dataclass(slots=True)
class RenderOptions:
    crf: int = 19
    preset: str = "fast"
    audio_bitrate: str = "128k"
    audio_codec: str = "aac"
    video_codec: str = "libx264"
    pix_fmt: str = "yuv420p"
    faststart: bool = True
    max_width: int | None = 1920
    crf_proxy: int = 28

    def to_dict(self) -> dict:
        return {
            "crf": self.crf,
            "preset": self.preset,
            "audio_bitrate": self.audio_bitrate,
            "video_codec": self.video_codec,
            "max_width": self.max_width,
        }

    def proxy(self) -> "RenderOptions":
        return RenderOptions(
            crf=self.crf_proxy,
            preset="veryfast",
            audio_bitrate="96k",
            audio_codec=self.audio_codec,
            video_codec=self.video_codec,
            pix_fmt=self.pix_fmt,
            faststart=True,
            max_width=960,
        )


def normalize_segments(segments: Sequence[Segment], duration_ms: int) -> list[Segment]:
    """校验并排序区间。

    规则（文档 13.1）：
    * 负数起点、反向区间 → InvalidRegionError（不得生成正式记录）。
    * 结束超过媒体时长 → 夹到末尾；起点超过时长 → 拒绝。
    * 重叠区间 → 合并，避免重复画面。
    """
    if not segments:
        raise InvalidRegionError("没有可渲染的片段，请先标记入点与出点")
    if duration_ms <= 0:
        raise InvalidRegionError("媒体时长无效，无法校验区间")
    cleaned: list[Segment] = []
    for index, seg in enumerate(segments):
        start = int(seg.start_ms)
        end = int(seg.end_ms)
        if start < 0:
            raise InvalidRegionError(f"第 {index + 1} 段起点为负数", detail=f"{start} ms")
        if end <= start:
            raise InvalidRegionError(
                f"第 {index + 1} 段结束时间必须大于起点", detail=f"{start} → {end} ms"
            )
        if start >= duration_ms:
            raise InvalidRegionError(
                f"第 {index + 1} 段起点超出视频时长", detail=f"{start} ms ≥ {duration_ms} ms"
            )
        end = min(end, duration_ms)
        cleaned.append(Segment(start_ms=start, end_ms=end, phase=seg.phase))
    cleaned.sort(key=lambda s: s.start_ms)
    merged: list[Segment] = [cleaned[0]]
    for seg in cleaned[1:]:
        last = merged[-1]
        if seg.start_ms <= last.end_ms:
            merged[-1] = Segment(
                start_ms=last.start_ms,
                end_ms=max(last.end_ms, seg.end_ms),
                phase=last.phase,
            )
        else:
            merged.append(seg)
    return merged


class ClipRenderer:
    def __init__(self, runner: FFmpegRunner) -> None:
        self.runner = runner

    # ------------------------------------------------------------------ 渲染
    def render(
        self,
        source: Path,
        segments: Sequence[Segment],
        target: Path,
        info: VideoInfo,
        *,
        options: RenderOptions | None = None,
        cancel: Cancellation | None = None,
        on_progress: ProgressCallback | None = None,
    ) -> Path:
        options = options or RenderOptions()
        source = Path(source)
        target = Path(target)
        if not source.exists():
            raise MediaFormatError("源视频不存在", detail=str(source))
        cleaned = normalize_segments(segments, info.duration_ms)
        target.parent.mkdir(parents=True, exist_ok=True)
        part = _part_path(target)
        total_ms = sum(s.duration_ms for s in cleaned)
        if on_progress:
            on_progress(0.0)

        if len(cleaned) == 1:
            self._render_single(source, cleaned[0], part, info, options, cancel, on_progress, total_ms)
        else:
            self._render_multi(source, cleaned, part, info, options, cancel, on_progress, total_ms)

        if not part.exists() or part.stat().st_size == 0:
            part.unlink(missing_ok=True)
            raise MediaFormatError("渲染没有产生有效输出")
        part.replace(target)
        if on_progress:
            on_progress(1.0)
        return target

    def _video_args(self, options: RenderOptions, *, add_scale_filter: bool = True) -> list[str]:
        args = [
            "-c:v", options.video_codec,
            "-crf", str(options.crf),
            "-preset", options.preset,
            "-pix_fmt", options.pix_fmt,
        ]
        if add_scale_filter and options.max_width:
            args += ["-vf", _scale_expr(options.max_width)]
        return args

    def _render_single(
        self,
        source: Path,
        segment: Segment,
        part: Path,
        info: VideoInfo,
        options: RenderOptions,
        cancel: Cancellation | None,
        on_progress: ProgressCallback | None,
        total_ms: int,
    ) -> None:
        args = [
            "-hide_banner", "-nostdin", "-y", "-loglevel", "info",
            "-ss", _secs(segment.start_ms),
            "-i", str(source),
            "-t", _secs(segment.duration_ms),
            "-map", "0:v:0",
        ]
        if info.has_audio:
            args += ["-map", "0:a:0?"]
        args += self._video_args(options)
        if info.has_audio:
            args += ["-c:a", options.audio_codec, "-b:a", options.audio_bitrate]
        else:
            args += ["-an"]
        if options.faststart:
            args += ["-movflags", "+faststart"]
        args += [str(part)]
        self.runner.total_duration_ms = total_ms
        self.runner.run_ffmpeg(args, cancel=cancel, on_progress=on_progress)

    def _render_multi(
        self,
        source: Path,
        segments: Sequence[Segment],
        part: Path,
        info: VideoInfo,
        options: RenderOptions,
        cancel: Cancellation | None,
        on_progress: ProgressCallback | None,
        total_ms: int,
    ) -> None:
        with_audio = info.has_audio
        filters: list[str] = []
        concat_inputs: list[str] = []
        for index, seg in enumerate(segments):
            start = _secs(seg.start_ms)
            end = _secs(seg.end_ms)
            filters.append(
                f"[0:v]trim=start={start}:end={end},setpts=PTS-STARTPTS[v{index}]"
            )
            if with_audio:
                filters.append(
                    f"[0:a]atrim=start={start}:end={end},asetpts=PTS-STARTPTS[a{index}]"
                )
            concat_inputs.append(f"[v{index}]" + (f"[a{index}]" if with_audio else ""))
        concat = "".join(concat_inputs)
        if with_audio:
            filters.append(f"{concat}concat=n={len(segments)}:v=1:a=1[vcat][acat]")
        else:
            filters.append(f"{concat}concat=n={len(segments)}:v=1:a=0[vcat]")
        # 缩放必须放进复杂滤镜图里，不能再用 -vf（两者不能同时作用于同一输出流）
        if options.max_width:
            filters.append(f"[vcat]{_scale_expr(options.max_width)}[vout]")
        else:
            filters.append("[vcat]null[vout]")
        if with_audio:
            filters.append("[acat]anull[aout]")
        args = [
            "-hide_banner", "-nostdin", "-y", "-loglevel", "info",
            "-i", str(source),
            "-filter_complex", ";".join(filters),
            "-map", "[vout]",
        ]
        if with_audio:
            args += ["-map", "[aout]"]
        args += self._video_args(options, add_scale_filter=False)
        if with_audio:
            args += ["-c:a", options.audio_codec, "-b:a", options.audio_bitrate]
        else:
            args += ["-an"]
        if options.faststart:
            args += ["-movflags", "+faststart"]
        args += [str(part)]
        self.runner.total_duration_ms = total_ms
        self.runner.run_ffmpeg(args, cancel=cancel, on_progress=on_progress)

    # ------------------------------------------------------------------ 截图
    def extract_frame(
        self,
        source: Path,
        timestamp_ms: int,
        target: Path,
        *,
        cancel: Cancellation | None = None,
        quality: int = 2,
    ) -> Path:
        """导出单帧 PNG。时间戳为整数毫秒。"""
        source = Path(source)
        target = Path(target)
        if not source.exists():
            raise MediaFormatError("源视频不存在", detail=str(source))
        if timestamp_ms < 0:
            raise InvalidRegionError("截图时间不能为负", detail=f"{timestamp_ms} ms")
        target.parent.mkdir(parents=True, exist_ok=True)
        part = _part_path(target)
        args = [
            "-hide_banner", "-nostdin", "-y", "-loglevel", "error",
            "-ss", _secs(timestamp_ms),
            "-i", str(source),
            "-frames:v", "1",
            "-q:v", str(quality),
            str(part),
        ]
        self.runner.run_ffmpeg(args, cancel=cancel)
        if not part.exists() or part.stat().st_size == 0:
            part.unlink(missing_ok=True)
            raise MediaFormatError("截图为空，可能该时间点没有画面", detail=f"{timestamp_ms} ms")
        part.replace(target)
        return target

    # ------------------------------------------------------------------ 代理
    def render_proxy(
        self,
        source: Path,
        target: Path,
        info: VideoInfo,
        *,
        cancel: Cancellation | None = None,
        on_progress: ProgressCallback | None = None,
    ) -> Path:
        """低清预览代理（文档 7.4：预览可低清代理）。"""
        return self.render(
            source,
            [Segment(0, info.duration_ms)],
            target,
            info,
            options=RenderOptions().proxy(),
            cancel=cancel,
            on_progress=on_progress,
        )


def _secs(ms: int) -> str:
    """毫秒转秒字符串，保留 3 位小数（毫秒精度）。"""
    return f"{max(0, int(ms)) / 1000:.3f}"


def _scale_expr(max_width: int) -> str:
    """等比缩放到不超过 max_width，高度自动偶数化（H.264 要求）。"""
    return f"scale='min({max_width},iw)':-2"
