"""真实 FFmpeg 端到端测试：导入 → 探测 → 剪辑 → 截图。

这不是 mock：所有断言都基于真实生成的文件与 ffprobe 读回的时长。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from app.domain.enums import MediaRole
from app.domain.errors import InvalidRegionError
from app.domain.models import Segment
from app.media.render import normalize_segments
from app.services.clip_service import ClipService
from app.services.import_service import MediaImportService
from tests.conftest import requires_ffmpeg

pytestmark = requires_ffmpeg


def test_probe_reports_real_metadata(ctx, sample_video: Path) -> None:
    imports = MediaImportService(ctx)
    asset, _ = imports.import_local(sample_video)
    clips = ClipService(ctx)
    info = clips.probe_asset(asset.id)
    assert 7900 <= info.duration_ms <= 8200
    assert info.width == 320 and info.height == 240
    assert info.has_audio is True
    assert info.fps > 20


def test_render_single_segment_duration(ctx, sample_video: Path) -> None:
    imports = MediaImportService(ctx)
    asset, _ = imports.import_local(sample_video)
    clips = ClipService(ctx)
    produced = clips.render_clip(
        asset.id,
        [Segment(1000, 4000)],
        name="unit-single",
    )
    info = clips.probe_asset(produced.id)
    # 重编码到帧边界，允许约一帧误差
    assert 2900 <= info.duration_ms <= 3120, info.duration_ms
    assert info.has_audio is True


def test_render_multi_segment_concat(ctx, sample_video: Path) -> None:
    imports = MediaImportService(ctx)
    asset, _ = imports.import_local(sample_video)
    clips = ClipService(ctx)
    produced = clips.render_clip(
        asset.id,
        [Segment(500, 1500), Segment(4000, 5500)],
        name="unit-multi",
    )
    info = clips.probe_asset(produced.id)
    # 2 * 1000ms（第二段 1500ms）=> 2500ms
    assert 2350 <= info.duration_ms <= 2650, info.duration_ms


def test_render_without_audio_track(ctx, sample_video_no_audio: Path) -> None:
    imports = MediaImportService(ctx)
    asset, _ = imports.import_local(sample_video_no_audio)
    clips = ClipService(ctx)
    info = clips.probe_asset(asset.id)
    assert info.has_audio is False
    produced = clips.render_clip(asset.id, [Segment(0, 2000)], name="unit-mute")
    out = clips.probe_asset(produced.id)
    assert 1850 <= out.duration_ms <= 2150
    assert out.has_audio is False


def test_extract_frame_is_image(ctx, sample_video: Path) -> None:
    imports = MediaImportService(ctx)
    asset, _ = imports.import_local(sample_video)
    clips = ClipService(ctx)
    frame = clips.extract_frame(asset.id, 3000, name="unit-aim")
    path = ctx.assets.absolute(frame.relative_path)
    assert path.exists() and path.stat().st_size > 1000
    assert path.suffix == ".png"
    assert frame.width == 320 and frame.height == 240
    media = clips.make_media(frame.id, MediaRole.AIM, source_time_ms=3000)
    assert media.role is MediaRole.AIM


def test_segment_validation_rules() -> None:
    with pytest.raises(InvalidRegionError):
        normalize_segments([Segment(0, 0)], 5000)
    with pytest.raises(InvalidRegionError):
        normalize_segments([Segment(3000, 1000)], 5000)
    with pytest.raises(InvalidRegionError):
        normalize_segments([Segment(-5, 1000)], 5000)
    with pytest.raises(InvalidRegionError):
        normalize_segments([Segment(6000, 7000)], 5000)
    with pytest.raises(InvalidRegionError):
        normalize_segments([], 5000)
    clamped = normalize_segments([Segment(4000, 9000)], 5000)
    assert clamped[0].end_ms == 5000
    merged = normalize_segments([Segment(0, 1000), Segment(500, 2000), Segment(3000, 3500)], 5000)
    assert len(merged) == 2
    assert merged[0].start_ms == 0 and merged[0].end_ms == 2000


def test_job_queue_renders_clip(ctx, sample_video: Path) -> None:
    from app.domain.enums import JobKind

    imports = MediaImportService(ctx)
    asset, _ = imports.import_local(sample_video)
    job_id = ctx.queue.submit(
        JobKind.PROBE, {"asset_id": asset.id}, heavy=False
    )
    assert ctx.queue.wait_idle(60)
    result = ctx.queue.result(job_id)
    assert result is not None
    assert result["duration_ms"] > 7000
    record = ctx.jobs_repo.get(job_id)
    assert record is not None and record.state == "completed"
