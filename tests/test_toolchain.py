"""V1.6.1 统一工具链管理：查找顺序、版本/能力探测、手动指定路径、关于页状态。"""

from __future__ import annotations

import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication, QPushButton  # noqa: E402

from app.services.toolchain_manager import ToolchainManager  # noqa: E402


def _touch(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"MZ")
    return path


def _fake_run_factory(version="8.1.4", encoders=("libx264", "aac")):
    def fake(cmd, timeout=8.0):
        if "-version" in cmd:
            tool = Path(cmd[0]).stem
            return f"{tool} version {version} Copyright (c) test\n"
        if "-encoders" in cmd:
            lines = [" V..... = Video", " A..... = Audio"]
            lines += [f" V....D {name} test encoder" for name in encoders]
            return "\n".join(lines)
        return ""

    return fake


def test_user_path_takes_priority(ctx, monkeypatch, tmp_path: Path) -> None:
    exe = _touch(tmp_path / "custom" / "ffmpeg.exe")
    ctx.settings.ffmpeg_path = str(exe)
    ctx.settings.ffprobe_path = str(_touch(tmp_path / "custom" / "ffprobe.exe"))
    monkeypatch.setattr("app.services.toolchain_manager._run", _fake_run_factory())
    manager = ToolchainManager(ctx)
    ffmpeg = manager.ffmpeg()
    assert ffmpeg.available and ffmpeg.source == "user"
    assert ffmpeg.path == str(exe)
    assert ffmpeg.version == "8.1.4"


def test_bundled_before_path(ctx, monkeypatch, tmp_path: Path) -> None:
    bundled = _touch(tmp_path / "bundle" / "ffmpeg" / "ffmpeg.exe")
    ctx.settings.ffmpeg_path = ""
    monkeypatch.setattr(
        ToolchainManager, "_bundled", staticmethod(lambda name: [bundled.with_name(f"{name}.exe")])
    )
    monkeypatch.setattr("app.services.toolchain_manager._run", _fake_run_factory("7.1.1"))
    status = ToolchainManager(ctx).ffmpeg()
    assert status.source == "bundled" and status.version == "7.1.1"


def test_system_path_when_no_bundled(ctx, monkeypatch, tmp_path: Path) -> None:
    binary = _touch(tmp_path / "path" / "ffmpeg.exe")
    monkeypatch.setattr(ToolchainManager, "_bundled", staticmethod(lambda name: []))
    monkeypatch.setattr(
        "app.services.toolchain_manager.shutil.which",
        lambda name: str(binary) if name == "ffmpeg" else None,
    )
    monkeypatch.setattr("app.services.toolchain_manager._run", _fake_run_factory("6.1.1"))
    status = ToolchainManager(ctx).ffmpeg()
    assert status.available and status.source == "path"


def test_missing_reports_actionable_hint(ctx, monkeypatch) -> None:
    monkeypatch.setattr(ToolchainManager, "_bundled", staticmethod(lambda name: []))
    monkeypatch.setattr("app.services.toolchain_manager.shutil.which", lambda name: None)
    manager = ToolchainManager(ctx)
    status = manager.ffmpeg()
    assert status.available is False
    assert status.source == "missing"
    assert "设置中指定路径" in status.detail


def test_broken_binary_is_unavailable(ctx, monkeypatch, tmp_path: Path) -> None:
    exe = _touch(tmp_path / "broken" / "ffmpeg.exe")
    ctx.settings.ffmpeg_path = str(exe)
    monkeypatch.setattr("app.services.toolchain_manager._run", lambda cmd, timeout=8.0: "")
    status = ToolchainManager(ctx).ffmpeg()
    assert status.available is False
    assert "版本输出异常" in status.detail


def test_encoder_capabilities(ctx, monkeypatch, tmp_path: Path) -> None:
    exe = _touch(tmp_path / "ffmpeg.exe")
    ctx.settings.ffmpeg_path = str(exe)
    monkeypatch.setattr("app.services.toolchain_manager._run", _fake_run_factory())
    manager = ToolchainManager(ctx)
    assert manager.supports("libx264")
    assert manager.supports("aac")
    assert not manager.supports("libfdk_aac")


def test_apply_paths_persists_and_refreshes(ctx, monkeypatch, tmp_path: Path) -> None:
    exe = _touch(tmp_path / "ffmpeg.exe")
    probe = _touch(tmp_path / "ffprobe.exe")
    monkeypatch.setattr("app.services.toolchain_manager._run", _fake_run_factory("8.1.4"))
    manager = ToolchainManager(ctx)
    statuses = manager.apply_paths(str(exe), str(probe))
    assert ctx.settings.ffmpeg_path == str(exe)
    assert ctx.settings.ffprobe_path == str(probe)
    assert ctx.toolchain.ffmpeg == str(exe)
    assert {item.key for item in statuses} == {"ffmpeg", "ffprobe", "ytdlp", "pyside6"}
    from app.services.settings_service import AppSettings

    assert AppSettings.load(ctx.settings_repo).ffmpeg_path == str(exe)


def test_ytdlp_and_pyside_detected(ctx) -> None:
    manager = ToolchainManager(ctx)
    ytdlp = manager.ytdlp()
    assert ytdlp.available is True and ytdlp.source == "module" and ytdlp.version
    pyside = manager.get("pyside6")
    assert pyside.available is True and pyside.version


@pytest.fixture(scope="module")
def qt_app():
    from app.ui.theme import apply_theme

    app = QApplication.instance() or QApplication([])
    apply_theme(app)
    return app


def test_about_page_lists_components_and_links(qt_app, ctx, monkeypatch) -> None:
    from app.ui.main_window import MainWindow

    monkeypatch.setattr("app.services.toolchain_manager._run", _fake_run_factory())
    window = MainWindow(ctx)
    window.show()
    page = window.settings_page
    page._refresh_component_table()
    texts = [label.text() for label in page.findChildren(type(page.map_status_label))]
    for name in ("FFmpeg", "FFprobe", "yt-dlp", "PySide6"):
        assert any(name == text for text in texts), name
    assert any("已检测" in text or "未检测" in text for text in texts)
    buttons = [button.text() for button in page.findChildren(QPushButton)]
    for label in ("查看第三方许可", "查看对应源码", "打开诊断报告", "GitHub 项目主页", "检查更新"):
        assert label in buttons, label
    # 检查公开仓库入口和目标地址
    github = next(b for b in page.findChildren(QPushButton) if b.text() == "GitHub 项目主页")
    assert github.isEnabled()
    assert github.toolTip() == "https://github.com/yuch24/NadeAssist"
    window.close()
