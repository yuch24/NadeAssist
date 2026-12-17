"""ffprobe 封装：读取真实媒体时长、流、时间基准与编码。

文档 7.4 要求用 ffprobe 读实际信息，而不是假设帧率；
``vfr`` 标记用于提醒剪辑容差（13.1 必测 VFR）。
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from ..domain.errors import InvalidInputError, MediaFormatError, NotFoundError
from ..domain.models import VideoInfo
from .ffmpeg import FFmpegRunner

_FRACTION = re.compile(r"^(\d+)/(\d+)$")


def _parse_rate(value: str | None) -> float:
    if not value:
        return 0.0
    text = str(value).strip()
    if text in {"0/0", "N/A", ""}:
        return 0.0
    match = _FRACTION.match(text)
    if match:
        num, den = int(match.group(1)), int(match.group(2))
        if den == 0:
            return 0.0
        return num / den
    try:
        return float(text)
    except ValueError:
        return 0.0


def _rotation(stream: dict) -> int:
    for side in stream.get("side_data_list") or []:
        if "rotation" in side:
            try:
                return int(float(side["rotation"]))
            except (TypeError, ValueError):
                pass
    tags = stream.get("tags") or {}
    if "rotate" in tags:
        try:
            return int(float(tags["rotate"]))
        except (TypeError, ValueError):
            pass
    return 0


class MediaProbe:
    def __init__(self, runner: FFmpegRunner) -> None:
        self.runner = runner

    def verify_clip(self, path: Path) -> None:
        # 清理原片前检查完整视频流，避免只有文件头可读的截断短片通过检查。
        info = self.probe(path)
        if min(info.width, info.height, info.duration_ms) <= 0:
            raise MediaFormatError("教学短片没有有效画面")
        self.runner.run_ffmpeg([
            "-nostdin", "-v", "error", "-xerror", "-i", str(path),
            "-map", "0:v:0", "-map", "0:a?", "-f", "null", "-",
        ])

    def probe(self, path: Path) -> VideoInfo:
        path = Path(path)
        if not path.exists():
            raise NotFoundError("媒体文件不存在", detail=str(path))
        if path.stat().st_size == 0:
            raise MediaFormatError("媒体文件为空", detail=str(path))
        raw = self.runner.run_ffprobe(
            [
                "-v", "error",
                "-print_format", "json",
                "-show_format",
                "-show_streams",
                str(path),
            ]
        )
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise MediaFormatError("ffprobe 输出无法解析", detail=str(exc)) from exc
        streams = data.get("streams") or []
        video = next((s for s in streams if s.get("codec_type") == "video"), None)
        audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
        if video is None:
            raise MediaFormatError("文件中没有视频流（纯音频文件请改用本地素材导入）", detail=str(path))

        fmt = data.get("format") or {}
        duration_ms = _ms(fmt.get("duration"))
        if duration_ms <= 0:
            duration_ms = _ms(video.get("duration"))
        if duration_ms <= 0:
            raise MediaFormatError("无法读取媒体时长", detail=str(path))

        r_rate = _parse_rate(video.get("r_frame_rate"))
        avg_rate = _parse_rate(video.get("avg_frame_rate"))
        vfr = bool(r_rate and avg_rate and abs(r_rate - avg_rate) / max(r_rate, 0.001) > 0.01)

        return VideoInfo(
            duration_ms=duration_ms,
            width=int(video.get("width") or 0),
            height=int(video.get("height") or 0),
            fps=round(avg_rate or r_rate, 3),
            video_codec=str(video.get("codec_name") or ""),
            audio_codec=str(audio.get("codec_name") or "") if audio else None,
            has_audio=audio is not None,
            rotation=_rotation(video),
            vfr=vfr,
            container=str(fmt.get("format_name") or ""),
            raw=data,
        )

    def probe_image(self, path: Path) -> tuple[int, int]:
        path = Path(path)
        if not path.exists():
            raise NotFoundError("图片不存在", detail=str(path))
        raw = self.runner.run_ffprobe(
            ["-v", "error", "-print_format", "json", "-show_streams", str(path)]
        )
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise MediaFormatError("ffprobe 输出无法解析", detail=str(exc)) from exc
        stream = next(
            (s for s in (data.get("streams") or []) if s.get("codec_type") == "video"), None
        )
        if stream is None:
            raise MediaFormatError("无法识别图片尺寸", detail=str(path))
        return int(stream.get("width") or 0), int(stream.get("height") or 0)


def _ms(value) -> int:
    try:
        return int(round(float(value) * 1000))
    except (TypeError, ValueError):
        return 0


def validate_path(path: Path) -> None:
    if not Path(path).exists():
        raise NotFoundError("文件不存在", detail=str(path))
    if Path(path).suffix.lower() not in {".mp4", ".mkv", ".mov", ".webm", ".avi", ".m4v", ".ts", ".flv"}:
        raise InvalidInputError("不支持的视频扩展名", detail=str(path))
