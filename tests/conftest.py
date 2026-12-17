"""测试夹具：真实临时数据库、真实 FFmpeg 生成的测试视频。"""

from __future__ import annotations

import os
os.environ.setdefault("NADEASSIST_NO_AUTO_MAP", "1")

import subprocess
from pathlib import Path

import pytest

from app.context import AppContext
from app.media.ffmpeg import detect_toolchain
from app.services.tasks import register_handlers

FIXTURE_DIR = Path(__file__).parent / "fixtures"


def _have_ffmpeg() -> bool:
    return detect_toolchain().complete


requires_ffmpeg = pytest.mark.skipif(not _have_ffmpeg(), reason="需要 FFmpeg/FFprobe")


def make_video(path: Path, *, seconds: int = 8, with_audio: bool = True, size: str = "320x240") -> Path:
    """用 lavfi 合成测试视频；不依赖任何外部素材。"""
    toolchain = detect_toolchain()
    toolchain.require()
    path.parent.mkdir(parents=True, exist_ok=True)
    args = [
        toolchain.ffmpeg,
        "-hide_banner", "-nostdin", "-y", "-loglevel", "error",
        "-f", "lavfi", "-i", f"testsrc=size={size}:rate=25:duration={seconds}",
    ]
    if with_audio:
        args += ["-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}", "-c:a", "aac"]
    args += [
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast",
        "-shortest" if with_audio else "-an",
        str(path),
    ]
    subprocess.run(args, check=True, capture_output=True, timeout=180)
    return path


@pytest.fixture()
def ctx(tmp_path: Path) -> AppContext:
    context = AppContext.create(tmp_path / "appdata", start_queue=True, max_heavy_jobs=1)
    context.settings.hotkey_enabled = False
    register_handlers(context)
    yield context
    context.close()


@pytest.fixture()
def sample_video(tmp_path: Path) -> Path:
    return make_video(tmp_path / "samples" / "sample.mp4", seconds=8, with_audio=True)


@pytest.fixture()
def sample_video_no_audio(tmp_path: Path) -> Path:
    return make_video(tmp_path / "samples" / "mute.mp4", seconds=6, with_audio=False)


@pytest.fixture(scope="session")
def ffmpeg_bin() -> str:
    toolchain = detect_toolchain()
    toolchain.require()
    return toolchain.ffmpeg or ""
