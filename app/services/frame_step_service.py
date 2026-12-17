"""按原片 PTS 找相邻帧，不用平均帧率推算可变帧率视频。"""
from __future__ import annotations

import bisect
import json
from decimal import Decimal, InvalidOperation
from pathlib import Path

from ..domain.errors import MediaFormatError
from ..media.ffmpeg import FFmpegRunner, Toolchain


class FrameStepService:
    def __init__(self, toolchain: Toolchain) -> None:
        self.runner = FFmpegRunner(toolchain)

    def neighbor(self, path: Path, position_ms: int, direction: int) -> int:
        start = max(0, position_ms-2000)
        end = position_ms+2000
        raw = self.runner.run_ffprobe([
            "-v", "error", "-select_streams", "v:0", "-read_intervals",
            f"{start/1000:.3f}%{end/1000:.3f}", "-show_frames", "-show_entries",
            "frame=best_effort_timestamp_time", "-of", "json", str(path),
        ])
        try:
            times = sorted({int((Decimal(f["best_effort_timestamp_time"])*1000).to_integral_value()) for f in json.loads(raw).get("frames", []) if f.get("best_effort_timestamp_time") is not None})
        except (ValueError, KeyError, InvalidOperation, TypeError) as exc:
            raise MediaFormatError("无法读取原片逐帧时间戳") from exc
        if not times:
            raise MediaFormatError("该时间附近没有可用画面")
        if direction > 0:
            index = bisect.bisect_right(times, position_ms)
            return times[min(index, len(times)-1)]
        index = bisect.bisect_left(times, position_ms)-1
        return times[max(0, index)]
