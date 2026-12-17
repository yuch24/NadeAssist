"""缩略图/关键帧快速抽取：直接通过管道拿 PNG，不落中间文件。

为什么不用 ffmpeg 写文件：预览拖动会高频触发，落盘+读取会产生大量
临时文件；管道方式只把内存里的 PNG 交给 QImage。
"""

from __future__ import annotations

import subprocess
from pathlib import Path

from ..media.ffmpeg import Toolchain, _no_window_flags


def grab_frame_png(
    toolchain: Toolchain,
    path: Path,
    time_ms: int,
    *,
    width: int | None = 640,
    timeout: float = 30.0,
) -> bytes:
    """抽取单帧并返回 PNG 字节；失败返回 b""。"""
    if not toolchain.ffmpeg:
        return b""
    path = Path(path)
    if not path.exists():
        return b""
    seconds = max(0, int(time_ms)) / 1000.0
    args = [
        toolchain.ffmpeg,
        "-hide_banner",
        "-nostdin",
        "-loglevel", "error",
        "-ss", f"{seconds:.3f}",
        "-i", str(path),
        "-frames:v", "1",
    ]
    if width:
        args += ["-vf", f"scale='min({width},iw)':-2"]
    args += ["-f", "image2pipe", "-vcodec", "png", "-"]
    try:
        completed = subprocess.run(
            args,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=timeout,
            creationflags=_no_window_flags(),
        )
    except (OSError, subprocess.SubprocessError):
        return b""
    if completed.returncode != 0:
        return b""
    return completed.stdout or b""


def probe_size(toolchain: Toolchain, path: Path) -> tuple[int, int]:
    """读取图片尺寸（失败返回 0,0）。"""
    if not toolchain.ffprobe:
        return 0, 0
    try:
        completed = subprocess.run(
            [
                toolchain.ffprobe,
                "-v", "error",
                "-select_streams", "v:0",
                "-show_entries", "stream=width,height",
                "-of", "csv=p=0",
                str(path),
            ],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=20,
            creationflags=_no_window_flags(),
        )
    except (OSError, subprocess.SubprocessError):
        return 0, 0
    text = (completed.stdout or "").strip().splitlines()
    if not text:
        return 0, 0
    parts = text[0].split(",")
    try:
        return int(parts[0]), int(parts[1])
    except (ValueError, IndexError):
        return 0, 0


def audio_waveform_png(toolchain: Toolchain, path: Path, duration_ms: int) -> bytes:
    """生成单声道概览。限制采样率、时长与运行时间，失败时仅隐藏波形。"""
    if not toolchain.ffmpeg or not path.is_file() or not 0 < duration_ms <= 3_600_000:
        return b""
    args = [toolchain.ffmpeg, "-hide_banner", "-nostdin", "-loglevel", "error",
            "-i", str(path), "-filter_complex",
            "[0:a:0]aresample=4000,aformat=channel_layouts=mono,showwavespic=s=2048x40:colors=0x84b2df:scale=sqrt[wave]",
            "-map", "[wave]", "-frames:v", "1", "-f", "image2pipe", "-vcodec", "png", "-"]
    try:
        completed = subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True,
                                   timeout=12, creationflags=_no_window_flags())
    except (OSError, subprocess.SubprocessError):
        return b""
    return completed.stdout if completed.returncode == 0 else b""
