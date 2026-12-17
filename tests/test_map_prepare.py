"""V1.6.1 模块二：地图资源自动准备（缓存 → 本机 → 网络）编排测试。"""

from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication  # noqa: E402

from app.domain.enums import JobKind  # noqa: E402
from app.domain.errors import NetworkError  # noqa: E402
from app.game.map_resources import EnsureResult, MapResourceStatus  # noqa: E402
from app.services.map_prepare import PrepareReport, prepare_maps  # noqa: E402
from app.services.map_resource_service import MapResourceService  # noqa: E402


def _statuses(ctx, complete: bool = False):
    return [
        MapResourceStatus(
            map_id=info.id,
            game_name=info.game_name,
            display_name=info.display_name,
            icon=complete,
            radar_sections=("default",) if complete else (),
            thumb=complete,
            radar_info=complete,
            version="test" if complete else "",
            source="cache" if complete else "",
        )
        for info in ctx.maps.list_maps()
    ]


def test_no_missing_maps_makes_no_calls(ctx, monkeypatch) -> None:
    service = MapResourceService(ctx)
    calls: list[str] = []
    monkeypatch.setattr(service, "statuses", lambda: _statuses(ctx, complete=True))
    monkeypatch.setattr(service.manager, "ensure", lambda *a, **k: calls.append("ensure"))
    report = prepare_maps(service)
    assert report.complete is True
    assert calls == []
    assert report.ready == len(_statuses(ctx))


def test_cache_hit_uses_cache_without_network(ctx, monkeypatch) -> None:
    service = MapResourceService(ctx)
    monkeypatch.setattr(service, "statuses", lambda: _statuses(ctx, complete=False))
    monkeypatch.setattr(service.manager, "rescan", lambda name=None: 0)
    monkeypatch.setattr(service.manager, "status", lambda map_id: _statuses(ctx, complete=True)[0])
    called: list[str] = []
    monkeypatch.setattr(service.manager, "ensure", lambda *a, **k: called.append("ensure"))
    report = prepare_maps(service)
    assert called == []
    assert report.sources and all(value == "cache" for value in report.sources.values())


def test_network_fallback_and_partial_failure_isolated(ctx, monkeypatch) -> None:
    service = MapResourceService(ctx)
    monkeypatch.setattr(service, "statuses", lambda: _statuses(ctx, complete=False))
    monkeypatch.setattr(service.manager, "rescan", lambda name=None: 0)
    monkeypatch.setattr(service.manager, "status", lambda map_id: _statuses(ctx, complete=False)[0])
    seen: list[str] = []

    def fake_ensure(game_name, progress=None, force=False):
        seen.append(game_name)
        if len(seen) == 1:
            raise NetworkError("模拟断网")
        return EnsureResult(game_name=game_name, downloaded=1)

    monkeypatch.setattr(service.manager, "ensure", fake_ensure)
    report = prepare_maps(service, allow_network=True)
    assert len(seen) >= 2, "单张失败后应继续其它地图"
    assert report.failed, report
    assert len(report.failed) == 1


def test_allow_network_false_skips_network(ctx, monkeypatch) -> None:
    service = MapResourceService(ctx)
    monkeypatch.setattr(service, "statuses", lambda: _statuses(ctx, complete=False))
    monkeypatch.setattr(service.manager, "rescan", lambda name=None: 0)
    monkeypatch.setattr(service.manager, "status", lambda map_id: _statuses(ctx, complete=False)[0])
    called: list[str] = []
    monkeypatch.setattr(service.manager, "ensure", lambda *a, **k: called.append("ensure"))
    assert ctx.settings.map_auto_network is False
    report = prepare_maps(service)
    assert called == []
    assert report.failed and all("网络来源" in msg for msg in report.failed.values())


def test_local_export_directory_is_preferred(ctx, monkeypatch, tmp_path: Path) -> None:
    service = MapResourceService(ctx)
    monkeypatch.setattr(service, "statuses", lambda: _statuses(ctx, complete=False))
    monkeypatch.setattr(service.manager, "rescan", lambda name=None: 0)
    monkeypatch.setattr(service.manager, "status", lambda map_id: _statuses(ctx, complete=False)[0])
    imported: list[tuple[str, Path]] = []
    monkeypatch.setattr(
        service.manager,
        "import_from_directory",
        lambda game_name, directory, license_note="": imported.append((game_name, directory)),
    )
    called: list[str] = []
    monkeypatch.setattr(service.manager, "ensure", lambda *a, **k: called.append("ensure"))
    ctx.settings.map_auto_network = True
    ctx.settings.map_local_dir = str(tmp_path)
    (tmp_path / "de_mirage").mkdir()
    (tmp_path / "de_mirage" / "radar.png").write_bytes(b"fake")

    report = prepare_maps(service)
    assert imported and imported[0][0] == "de_mirage"
    assert report.sources.get("de_mirage") == "local"
    assert called, "其余地图仍应继续尝试网络来源"


def test_cancel_stops_remaining_maps(ctx, monkeypatch) -> None:
    service = MapResourceService(ctx)
    monkeypatch.setattr(service, "statuses", lambda: _statuses(ctx, complete=False))
    monkeypatch.setattr(service.manager, "rescan", lambda name=None: 0)
    monkeypatch.setattr(service.manager, "status", lambda map_id: _statuses(ctx, complete=False)[0])
    monkeypatch.setattr(service.manager, "ensure", lambda *a, **k: EnsureResult(game_name="x"))
    report = prepare_maps(service, cancel=lambda: True)
    assert report.cancelled is True


def test_prepare_job_handler_returns_report(ctx, monkeypatch) -> None:
    from app.jobs.queue import JobContext  # noqa: F401  (类型仅为可读性)
    from app.services.tasks import register_handlers

    register_handlers(ctx)
    monkeypatch.setattr(
        MapResourceService, "statuses", lambda self: _statuses(ctx, complete=True)
    )
    job_id = ctx.queue.submit(JobKind.MAP_PREPARE, {"allow_network": False})
    assert ctx.queue.wait_idle(20000)
    record = ctx.jobs_repo.get(job_id)
    assert record.state == "completed", record.error_message
    result = ctx.queue.result(job_id)
    assert result["complete"] is True
    assert "ready" in result and "missing" in result


def test_settings_toggle_persists(ctx) -> None:
    s = ctx.settings
    s.map_auto_prepare = False
    s.map_auto_network = False
    s.save(ctx.settings_repo)
    from app.services.settings_service import AppSettings

    loaded = AppSettings.load(ctx.settings_repo)
    assert loaded.map_auto_prepare is False
    assert loaded.map_auto_network is False


@pytest.fixture(scope="module")
def qt_app():
    from app.ui.theme import apply_theme

    app = QApplication.instance() or QApplication([])
    apply_theme(app)
    return app


def test_main_window_skips_prepare_when_disabled(qt_app, ctx, monkeypatch) -> None:
    from app.ui.main_window import MainWindow

    ctx.settings.map_auto_prepare = False
    submitted: list[tuple] = []
    monkeypatch.setattr(ctx.queue, "submit", lambda kind, data=None, heavy=True: submitted.append((kind, data)) or "job")
    window = MainWindow(ctx)
    window._maybe_prepare_maps()
    assert submitted == []
    window.close()


def test_main_window_submits_prepare_when_enabled(qt_app, ctx, monkeypatch) -> None:
    from app.ui.main_window import MainWindow

    ctx.settings.map_auto_prepare = True
    ctx.settings.map_auto_network = True
    monkeypatch.delenv("NADEASSIST_NO_AUTO_MAP", raising=False)
    submitted: list[tuple] = []

    def fake_submit(kind, data=None, heavy=True, **kwargs):
        submitted.append((kind, dict(data or {}), heavy))
        return "job_fake"

    monkeypatch.setattr(ctx.queue, "submit", fake_submit)
    monkeypatch.setattr(ctx.jobs_repo, "get", lambda job_id: None)
    window = MainWindow(ctx)
    window._maybe_prepare_maps()
    assert submitted and submitted[0][0] is JobKind.MAP_PREPARE
    assert submitted[0][1]["allow_network"] is True
    window.close()


def test_status_message_on_partial_failure(qt_app, ctx) -> None:
    from app.ui.main_window import MainWindow

    window = MainWindow(ctx)
    event = SimpleNamespace(
        job_id="job_x",
        state=SimpleNamespace(value="completed"),
        message="",
    )
    ctx.jobs_repo.get = lambda job_id: SimpleNamespace(kind=JobKind.MAP_PREPARE.value)  # type: ignore[assignment]
    ctx.queue.result = lambda job_id: {  # type: ignore[assignment]
        "ready": 3,
        "total": 10,
        "complete": False,
        "failed": {"de_mirage": "断网"},
    }
    window._on_job_event(event)
    assert "部分地图" in window.statusBar().currentMessage()
    window.close()
