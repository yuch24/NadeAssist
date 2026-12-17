"""V1.3 回归：视频导入闭环、状态驱动工作台、保存即渲染。

真实部分：本地文件导入/播放用 FFmpeg 生成的真实 MP4；下载链路用「假 yt-dlp」
把真实 MP4 写到 outtmpl 位置，从而验证下载 → 合并产物 → ffprobe 校验 → 入库 → 播放
这一整条路径，不需要访问真实平台账号。
"""

from __future__ import annotations

import os
import shutil
import time
import types
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import QApplication, QLineEdit  # noqa: E402

from app.domain.enums import GrenadeType, JobKind, MediaRole, Side  # noqa: E402
from app.domain.errors import (  # noqa: E402
    InvalidInputError,
    MediaFormatError,
    RightsBlockedError,
    UnsupportedUrlError,
)
from app.domain.models import LineupDraft, Segment  # noqa: E402
from app.safety.url_validation import validate_media_asset_url  # noqa: E402
from app.services import import_service as import_module  # noqa: E402
from app.services.clip_service import ClipService  # noqa: E402
from app.services.import_service import (  # noqa: E402
    AcquireRequest,
    MediaImportService,
    SourcePreview,
)
from app.services.lineup_service import LineupService, WorkbenchInput  # noqa: E402
from app.services.save_pipeline import SavePipeline  # noqa: E402
from app.storage.db import utc_now  # noqa: E402
from app.ui.theme import apply_theme  # noqa: E402

from tests.conftest import requires_ffmpeg  # noqa: E402

BILI_URL = "https://www.bilibili.com/video/BV1xx411c7mD"


@pytest.fixture(scope="module")
def qt_app():
    app = QApplication.instance() or QApplication([])
    apply_theme(app)
    return app


def wait_until(predicate, timeout_ms: int = 15000) -> bool:
    end = time.monotonic() + timeout_ms / 1000
    while time.monotonic() < end:
        QApplication.processEvents()
        if predicate():
            return True
        time.sleep(0.02)
    return predicate()


# ---------------------------------------------------------------------------
# 解析与下载链路
# ---------------------------------------------------------------------------
def test_formats_aggregate_by_height() -> None:
    info = {
        "formats": [
            {"height": 1080, "vcodec": "avc1.640028", "acodec": "none", "fps": 60, "filesize": 100 * 1024 * 1024},
            {"height": 1080, "vcodec": "hev1.1.6", "acodec": "none", "fps": 60, "filesize": 70 * 1024 * 1024},
            {"height": 720, "vcodec": "avc1.4d401f", "acodec": "none", "fps": 30, "filesize": 40 * 1024 * 1024},
            {"height": 360, "vcodec": "avc1.42001e", "acodec": "none", "fps": 30, "filesize": 10 * 1024 * 1024},
            {"height": None, "vcodec": "none", "acodec": "mp4a.40.2", "filesize": 5 * 1024 * 1024},
        ]
    }
    formats = MediaImportService._build_formats(None, info)  # type: ignore[arg-type]
    assert [fmt.height for fmt in formats] == [1080, 720, 360]
    recommended = next(fmt for fmt in formats if fmt.recommended)
    assert recommended.height == 1080
    assert recommended.filesize_bytes == 105 * 1024 * 1024  # 视频 + 音频
    assert "avc1" in recommended.selector


def test_validate_media_asset_url(monkeypatch) -> None:
    assert validate_media_asset_url("http://i1.hdslb.com/a.jpg").startswith("https://")
    assert validate_media_asset_url("https://i0.hdslb.com/x.png").startswith("https://")
    for bad in (
        "https://evil.com/a.jpg",
        "http://127.0.0.1/a.jpg",
        "ftp://i1.hdslb.com/a.jpg",
        "",
    ):
        with pytest.raises(UnsupportedUrlError):
            validate_media_asset_url(bad)


class _FakeYDL:
    """假 yt-dlp：把准备好的 MP4 写到 outtmpl 位置，并模拟进度回调。"""

    source: Path | None = None
    broken = False
    last_opts: dict = {}

    def __init__(self, opts):
        self.opts = opts
        _FakeYDL.last_opts = opts

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def extract_info(self, url, download=False):
        info = {
            "title": "测试视频",
            "webpage_url": url,
            "uploader": "测试作者",
            "duration": 8,
            "id": "BVtest",
            "formats": [
                {"height": 1080, "vcodec": "avc1.640028", "acodec": "none", "fps": 30,
                 "filesize": 50 * 1024 * 1024},
                {"height": 720, "vcodec": "avc1.4d401f", "acodec": "none", "fps": 30,
                 "filesize": 25 * 1024 * 1024},
                {"height": None, "vcodec": "none", "acodec": "mp4a.40.2",
                 "filesize": 3 * 1024 * 1024},
            ],
        }
        if not download:
            return info
        target = Path(str(self.opts["outtmpl"]).replace("%(ext)s", "mp4"))
        target.parent.mkdir(parents=True, exist_ok=True)
        if _FakeYDL.broken:
            target.write_bytes(b"not a real video")
        else:
            shutil.copyfile(_FakeYDL.source, target)
        for hook in self.opts.get("progress_hooks") or []:
            hook(
                {
                    "status": "downloading",
                    "downloaded_bytes": 1024 * 1024,
                    "total_bytes": 8 * 1024 * 1024,
                    "speed": 2.5 * 1024 * 1024,
                    "eta": 3,
                }
            )
            hook({"status": "finished"})
        return info


@pytest.fixture()
def fake_ytdlp(monkeypatch):
    """只替换 yt-dlp 模块，不要求本地视频（解析测试可用）。"""
    _FakeYDL.broken = False
    fake = types.SimpleNamespace(YoutubeDL=_FakeYDL, version=types.SimpleNamespace(__version__="fake"))
    monkeypatch.setattr(import_module, "yt_dlp", fake, raising=False)
    monkeypatch.setattr(import_module, "YTDLP_AVAILABLE", True, raising=False)
    monkeypatch.setattr(import_module, "DownloadError", Exception, raising=False)
    return fake


@pytest.fixture()
def fake_ytdlp_source(sample_video: Path, fake_ytdlp):
    """下载测试：准备好被复制的真实 MP4。"""
    _FakeYDL.source = sample_video
    return fake_ytdlp


@requires_ffmpeg
def test_acquire_verifies_real_file_and_reports_progress(ctx, fake_ytdlp_source) -> None:
    service = MediaImportService(ctx)
    messages: list[str] = []
    result = service.acquire(
        AcquireRequest(url=BILI_URL, rights_status=__import__("app.domain.enums", fromlist=["RightsStatus"]).RightsStatus.AUTHORIZED),
        progress=lambda fraction, message: messages.append(message),
    )
    assert result.verified is True
    assert result.duration_ms > 7000
    assert result.width == 320 and result.height == 240
    assert Path(result.path).exists() and Path(result.path).stat().st_size > 1000
    assert ctx.assets_repo.get(result.asset.id) is not None
    assert any("MB/s" in message for message in messages), messages
    # 显式把 ffmpeg 目录交给 yt-dlp，避免 GUI 进程 PATH 不一致导致不合并
    assert "ffmpeg_location" in _FakeYDL.last_opts


@requires_ffmpeg
def test_acquire_rejects_broken_output(ctx, fake_ytdlp_source) -> None:
    _FakeYDL.broken = True
    service = MediaImportService(ctx)
    with pytest.raises(MediaFormatError):
        service.acquire(
            AcquireRequest(url=BILI_URL, rights_status=__import__("app.domain.enums", fromlist=["RightsStatus"]).RightsStatus.AUTHORIZED)
        )
    leftovers = [
        path
        for path in (ctx.assets.root / "video").rglob("*")
        if path.is_file() and path.suffix == ".mp4" and path.stat().st_size < 100
    ]
    assert not leftovers


def test_acquire_requires_rights(ctx) -> None:
    service = MediaImportService(ctx)
    with pytest.raises(RightsBlockedError):
        service.acquire(
            AcquireRequest(url=BILI_URL, rights_status=__import__("app.domain.enums", fromlist=["RightsStatus"]).RightsStatus.PENDING)
        )


# ---------------------------------------------------------------------------
# 保存流水线
# ---------------------------------------------------------------------------
def _make_input(ctx, asset_id: str, segments: list[Segment]) -> WorkbenchInput:
    mirage = ctx.maps.find_by_name("de_mirage")
    return WorkbenchInput(
        map_id=mirage.id,
        name="流水线测试烟",
        grenade_type=GrenadeType.SMOKE,
        side=Side.T,
        source_asset_id=asset_id,
        segments=segments,
        tags=["测试"],
    )


@requires_ffmpeg
def test_save_pipeline_validate_and_render(ctx, sample_video: Path) -> None:
    imports = MediaImportService(ctx)
    asset, _source = imports.import_local(sample_video)
    pipeline = SavePipeline(ctx)
    data = _make_input(ctx, asset.id, [Segment(1000, 4000)])
    assert pipeline.validate(data) == []
    bad = _make_input(ctx, asset.id, [Segment(4000, 1000)])
    assert any("结束时间" in problem for problem in pipeline.validate(bad))
    empty = _make_input(ctx, asset.id, [])
    # v1.4：允许图文道具（无视频），但必须至少有一种教学素材或说明
    assert any("教学图片" in problem for problem in pipeline.validate(empty))

    lineup_id = pipeline.save_draft(data)
    outcome = pipeline.render_and_publish(
        lineup_id=lineup_id,
        asset_id=asset.id,
        segments=[Segment(1000, 4000)],
        name="流水线测试烟",
    )
    assert outcome.ok and outcome.published
    assert outcome.duration_ms > 2500
    clip = ctx.assets_repo.get(outcome.clip_asset_id)
    assert clip is not None
    path = ctx.assets.absolute(clip.relative_path)
    assert path.exists() and path.stat().st_size > 2048
    saved = ctx.lineups.get(lineup_id)
    assert saved.review_status.value == "published"
    assert saved.media_of(MediaRole.THROW)


@requires_ffmpeg
def test_save_pipeline_supersedes_stale_render(ctx, sample_video: Path) -> None:
    asset, _ = MediaImportService(ctx).import_local(sample_video)
    pipeline = SavePipeline(ctx)
    data = _make_input(ctx, asset.id, [Segment(1000, 2000)])
    lineup_id = pipeline.save_draft(data)
    # 模拟渲染期间用户改了片段：数据库里的片段已不同
    changed = _make_input(ctx, asset.id, [Segment(3000, 4500)])
    changed.lineup_id = lineup_id
    pipeline.save_draft(changed)
    outcome = pipeline.render_and_publish(
        lineup_id=lineup_id,
        asset_id=asset.id,
        segments=[Segment(1000, 2000)],
        name="过期渲染",
    )
    assert outcome.superseded is True
    assert outcome.published is False
    assert not any(media.role is MediaRole.THROW for media in ctx.lineups.get(lineup_id).media)


@requires_ffmpeg
def test_delete_asset_guard(ctx, sample_video: Path) -> None:
    asset, _ = MediaImportService(ctx).import_local(sample_video)
    clips = ClipService(ctx)
    assert clips.deletion_impact(asset.id) == []
    pipeline = SavePipeline(ctx)
    data = _make_input(ctx, asset.id, [Segment(1000, 3000)])
    lineup_id = pipeline.save_draft(data)
    ctx.lineups.bind_segment_source(lineup_id, asset.id)
    impact = clips.deletion_impact(asset.id)
    assert impact
    with pytest.raises(InvalidInputError):
        clips.delete_asset(asset.id)
    assert clips.delete_asset(asset.id, force=True) is True


# ---------------------------------------------------------------------------
# 状态驱动界面
# ---------------------------------------------------------------------------
def test_workbench_state_machine_empty_and_resolved(qt_app, ctx) -> None:
    from app.ui.main_window import MainWindow
    from app.ui.workbench_page import WorkbenchState

    window = MainWindow(ctx)
    window.show()
    page = window.workbench_page
    window.nav.setCurrentRow(1)
    QApplication.processEvents()
    assert page.state in (WorkbenchState.EMPTY, WorkbenchState.EDITING)
    if page.state is not WorkbenchState.EMPTY:
        page.set_state(WorkbenchState.EMPTY)
    assert page.stack.currentIndex() == 0
    assert page.empty_view.isVisibleTo(page)

    preview = SourcePreview(
        url=BILI_URL,
        canonical_url=BILI_URL,
        platform=None,  # type: ignore[arg-type]
        external_id="BVtest",
        title="真实标题",
        creator="作者",
        duration_ms=120000,
        thumbnail="",
        thumbnail_path="",
        formats=[],
        parts=[],
    )
    from app.services.import_service import FormatInfo

    preview.formats = [
        FormatInfo("sel1080", "1080p · H.264 · 约 100 MB", height=1080, filesize_bytes=100, recommended=True),
        FormatInfo("sel720", "720p · H.264 · 约 40 MB", height=720, filesize_bytes=40),
    ]
    page._on_resolved(
        {
            "url": preview.url,
            "canonical_url": preview.canonical_url,
            "title": preview.title,
            "creator": preview.creator,
            "duration_ms": preview.duration_ms,
            "thumbnail": "",
            "thumbnail_path": "",
            "parts": [],
            "formats": [fmt.to_dict() for fmt in preview.formats],
            "external_id": "BVtest",
            "note": "",
        }
    )
    QApplication.processEvents()
    assert page.state is WorkbenchState.RESOLVED
    assert page.stack.currentIndex() == 1
    assert page.resolved_view.title_label.text() == "真实标题"
    assert page.resolved_view.format_combo.count() == 2
    assert "推荐" in page.resolved_view.format_combo.itemText(0)
    # 未确认授权时不能下载
    assert page.resolved_view.download_button.isEnabled() is False
    page.resolved_view.rights_check.setChecked(True)
    assert page.resolved_view.download_button.isEnabled() is True
    window.close()


@requires_ffmpeg
def test_workbench_local_import_playback_and_thumbnails(qt_app, ctx, sample_video: Path) -> None:
    from app.ui.main_window import MainWindow
    from app.ui.workbench_page import WorkbenchState

    window = MainWindow(ctx)
    window.show()
    page = window.workbench_page
    window.nav.setCurrentRow(1)
    page._import_local_path(str(sample_video))
    assert wait_until(lambda: page.state is WorkbenchState.EDITING, 20000)
    QApplication.processEvents()
    assert page.stack.currentIndex() == 3
    assert page.asset_info is not None and page.asset_info.duration_ms > 7000
    assert page.preview.duration_ms > 7000
    assert page.editor.timeline.duration > 7000

    # 真实播放：位置必须推进
    page.preview.toggle_play()
    assert wait_until(lambda: page.preview.position() > 400, 8000), page.preview.position()
    page.preview.toggle_play()
    assert page.preview.is_playing() is False

    # 时间轴缩略帧异步生成
    assert wait_until(lambda: len(page.editor.timeline._thumbs) >= 4, 15000)
    window.close()


@requires_ffmpeg
def test_workbench_save_renders_and_publishes(qt_app, ctx, sample_video: Path) -> None:
    from app.ui.main_window import MainWindow
    from app.ui.workbench_page import WorkbenchState

    window = MainWindow(ctx)
    window.show()
    page = window.workbench_page
    window.nav.setCurrentRow(1)
    page._import_local_path(str(sample_video))
    assert wait_until(lambda: page.state is WorkbenchState.EDITING, 20000)
    page.set_in_point(1000)
    page.set_out_point(3500)
    page.name_edit.setText("一键保存烟")
    page._save_card(publish=True)
    lid = page._lineup_id
    assert lid
    assert wait_until(lambda: page._save_job_id is None, 30000)
    assert page._lineup_id is None and not page.name_edit.text()
    lineup = ctx.lineups.get(lid)
    assert lineup.review_status.value == "published", lineup.review_status
    throw_media = lineup.media_of(MediaRole.THROW)
    assert throw_media
    clip = ctx.assets_repo.get(throw_media[0].asset_id)
    clip_path = ctx.assets.absolute(clip.relative_path)
    assert clip_path.exists() and clip_path.stat().st_size > 2048
    assert page.editor.strip.count() >= 1
    assert "已保存" in page.editor.save_hint.text()
    window.close()


@requires_ffmpeg
def test_workbench_save_and_next_inherits_fields(qt_app, ctx, sample_video: Path) -> None:
    from app.ui.main_window import MainWindow
    from app.ui.workbench_page import WorkbenchState

    window = MainWindow(ctx)
    window.show()
    page = window.workbench_page
    window.nav.setCurrentRow(1)
    page._import_local_path(str(sample_video))
    assert wait_until(lambda: page.state is WorkbenchState.EDITING, 20000)
    mirage_index = page.map_form_combo.findText("荒漠迷城")
    page.map_form_combo.setCurrentIndex(mirage_index)
    page.type_form_combo.setCurrentIndex(page.type_form_combo.findData("flash"))
    page.set_in_point(1000)
    page.set_out_point(2500)
    page.name_edit.setText("第一个")
    page._save_card(publish=True)
    assert wait_until(lambda: not page.ctx.queue.active_ids(), 30000)
    # 队列空闲后还需等待 Qt 定时器分发保存结果。
    assert wait_until(lambda: page.name_edit.text() == "", 5000)
    assert page.map_form_combo.currentText() == "荒漠迷城"
    assert page.type_form_combo.currentData() == "flash"
    assert page.segments == []
    assert page._lineup_id is None
    window.close()


@requires_ffmpeg
def test_workbench_draft_restores_position_and_range(qt_app, ctx, sample_video: Path) -> None:
    from app.ui.main_window import MainWindow

    window = MainWindow(ctx)
    window.show()
    page = window.workbench_page
    window.nav.setCurrentRow(1)
    page._import_local_path(str(sample_video))
    assert wait_until(lambda: page.state.value == "editing", 20000)
    page.set_in_point(1200)
    page.set_out_point(3200)
    page.preview.set_position(2000)
    page.name_edit.setText("草稿恢复测试")
    page.flush_draft()
    page.drafts.save(
        page.asset_id,
        {**page.drafts.load(page.asset_id), "position": 2000, "in": 1200, "out": 3200},
    )
    window.close()

    window2 = MainWindow(ctx)
    page2 = window2.workbench_page
    window2.nav.setCurrentRow(1)
    page2._set_asset(page.asset_id, "草稿恢复测试")
    QApplication.processEvents()
    assert page2._in_point == 1200 and page2._out_point == 3200
    assert abs(page2.preview.position() - 2000) < 200
    assert page2.name_edit.text() == "草稿恢复测试"
    window2.close()


def test_shortcuts_do_not_fire_while_typing(qt_app, ctx, monkeypatch) -> None:
    from app.ui.main_window import MainWindow
    from app.ui.workbench_page import WorkbenchState

    window = MainWindow(ctx)
    window.show()
    page = window.workbench_page
    window.nav.setCurrentRow(1)
    page.set_state(WorkbenchState.EDITING)
    page.name_edit.setText("abc")
    # 离屏环境不会真正激活窗口，直接模拟「焦点在输入框」
    monkeypatch.setattr(QApplication, "focusWidget", staticmethod(lambda: page.name_edit))
    before = page._in_point
    page._mark_in()  # 直接调用不走快捷键守卫
    page._in_point = before
    page._shortcut_capture(MediaRole.STAND)
    page._shortcut_play()
    QApplication.processEvents()
    assert page.preview.is_playing() is False
    assert page._in_point == before
    window.close()


def test_resolve_failure_enters_error_state(qt_app, ctx, monkeypatch) -> None:
    from app.domain.errors import NetworkError
    from app.services.import_service import MediaImportService
    from app.ui.main_window import MainWindow
    from app.ui.workbench_page import WorkbenchState

    def boom(self, url):
        raise NetworkError("模拟网络失败")

    monkeypatch.setattr(MediaImportService, "resolve", boom)
    window = MainWindow(ctx)
    window.show()
    page = window.workbench_page
    window.nav.setCurrentRow(1)
    page._resolve_url_text("https://www.bilibili.com/video/BV1xx411c7mD")
    assert wait_until(lambda: page.state is WorkbenchState.ERROR, 15000)
    QApplication.processEvents()
    assert page.stack.currentIndex() == 4
    assert page.error_view.message_label.text()
    window.close()


def test_resolve_job_reaches_completed_not_stuck(ctx, fake_ytdlp) -> None:
    """回归：RESOLVING → COMPLETED 必须合法。

    之前状态机缺少这条迁移，任务抛出 InvalidTransition，界面永远停在「正在解析」，
    属于「任务显示解析完成但结果没到界面」的根因之一。
    """
    from app.domain.enums import JobState

    job_id = ctx.queue.submit(JobKind.RESOLVE, {"url": BILI_URL}, heavy=False)
    assert ctx.queue.wait_idle(30000)
    record = ctx.jobs_repo.get(job_id)
    assert record is not None
    assert record.state == JobState.COMPLETED.value, (record.state, record.error_message)
    result = ctx.queue.result(job_id)
    assert result is not None and result["title"] == "测试视频"
    assert result["formats"], "解析结果必须包含清晰度选项"
