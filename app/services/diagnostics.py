"""环境诊断（P0-01）。

输出结构化检查项，供设置页展示与 ``tools/diagnose.py`` 打印。
每项都带 ``status``（ok / warn / fail / blocked），不伪造结果。
"""

from __future__ import annotations

import json
import platform
import shutil
import sys
from dataclasses import asdict, dataclass
from pathlib import Path

from ..context import AppContext
from ..media.ffmpeg import detect_toolchain, process_guard
from ..storage.db import utc_now
from ..version import APP_NAME, __version__


@dataclass(slots=True)
class Check:
    name: str
    status: str
    detail: str = ""
    hint: str = ""

    def to_dict(self) -> dict[str, str]:
        return asdict(self)


def _ok(name: str, detail: str = "") -> Check:
    return Check(name, "ok", detail)


def _warn(name: str, detail: str, hint: str = "") -> Check:
    return Check(name, "warn", detail, hint)


def _fail(name: str, detail: str, hint: str = "") -> Check:
    return Check(name, "fail", detail, hint)


def _blocked(name: str, detail: str, hint: str = "") -> Check:
    return Check(name, "blocked", detail, hint)


def run_diagnostics(ctx: AppContext | None = None) -> list[Check]:
    checks: list[Check] = []
    checks.append(
        _ok(
            "运行平台",
            f"{platform.system()} {platform.release()} / {platform.machine()} / Python {sys.version.split()[0]}",
        )
    )
    checks.append(_ok("NadeAssist 版本", f"{__version__}（{APP_NAME}）"))

    # ---- Qt
    try:
        import PySide6  # noqa: F401

        qt_version = getattr(PySide6, "__version__", "unknown")
        checks.append(_ok("PySide6", f"Qt {qt_version}"))
    except Exception as exc:  # noqa: BLE001
        checks.append(_fail("PySide6", f"导入失败：{exc}", "重新安装 PySide6-Essentials"))

    # ---- Qt Multimedia（视频播放）
    try:
        from PySide6.QtMultimedia import QMediaPlayer  # noqa: F401

        checks.append(_ok("QtMultimedia", "QMediaPlayer / QAudioOutput 可用（可播放音视频）"))
    except Exception as exc:  # noqa: BLE001
        checks.append(
            _fail(
                "QtMultimedia",
                f"不可用：{exc}",
                '安装同版本 PySide6-Addons：pip install "PySide6-Addons==6.12.1"',
            )
        )

    # ---- FFmpeg
    toolchain = ctx.toolchain if ctx else detect_toolchain()
    if toolchain.complete:
        from ..media.ffmpeg import FFmpegRunner

        runner = FFmpegRunner(toolchain)
        version = runner.version_string("ffmpeg")
        encoders = runner.encoders()
        checks.append(_ok("FFmpeg", f"{toolchain.ffmpeg}\n{version}"))
        checks.append(_ok("FFprobe", str(toolchain.ffprobe)))
        required = {"libx264", "aac"}
        missing = required - encoders
        if missing:
            checks.append(
                _warn(
                    "编码器",
                    f"缺少：{', '.join(sorted(missing))}（已有 {len(encoders)} 个）",
                    "换用带 libx264/aac 的 FFmpeg 构建，否则剪辑会失败",
                )
            )
        else:
            checks.append(_ok("编码器", "libx264 / aac 可用"))
    else:
        checks.append(
            _fail(
                "FFmpeg",
                f"ffmpeg={toolchain.ffmpeg or '未找到'} / ffprobe={toolchain.ffprobe or '未找到'}",
                "安装 FFmpeg 或在设置中指定路径",
            )
        )

    # ---- yt-dlp
    try:
        import yt_dlp  # type: ignore

        version = getattr(getattr(yt_dlp, "version", None), "__version__", "unknown")
        checks.append(_ok("yt-dlp", str(version)))
    except Exception:  # noqa: BLE001
        checks.append(
            _warn("yt-dlp", "未安装：在线解析/下载不可用", "只影响在线素材；本地导入与书签功能正常")
        )

    # ---- 数据目录
    from ..storage.paths import is_writable_dir, resolve_data_dir

    if ctx is not None:
        data_dir = ctx.data_dir
        warning = ctx.data_dir_warning
    else:
        try:
            data_dir, warning = resolve_data_dir()
        except OSError as exc:
            data_dir, warning = None, str(exc)
    if data_dir is None:
        checks.append(_fail("数据目录", warning or "不可用", "设置 NADEASSIST_DATA_DIR 指向可写目录"))
    elif warning:
        checks.append(_warn("数据目录（已回退）", f"{data_dir}\n{warning}", "如需固定位置，设置环境变量 NADEASSIST_DATA_DIR"))
    elif not is_writable_dir(data_dir):
        checks.append(_fail("数据目录不可写", str(data_dir), "换一个有写权限的数据目录"))
    else:
        checks.append(_ok("数据目录可写", str(data_dir)))

    # ---- 磁盘
    if ctx is not None:
        try:
            usage = shutil.disk_usage(str(ctx.assets.root))
            free_gb = usage.free / (1024**3)
            if free_gb > 5:
                checks.append(_ok("资产盘剩余空间", f"{free_gb:.1f} GB 可用（{ctx.assets.root}）"))
            else:
                checks.append(
                    _warn(
                        "资产盘剩余空间",
                        f"{free_gb:.1f} GB 可用（{ctx.assets.root}）",
                        "清理缓存或更换媒体目录",
                    )
                )
        except OSError as exc:
            checks.append(_warn("磁盘信息", str(exc)))

    # ---- 数据库
    if ctx is not None:
        try:
            integrity = ctx.db.integrity_check()
            version = ctx.db.current_version()
            status = _ok if integrity == "ok" else _fail
            checks.append(status("数据库", f"schema v{version}，完整性 {integrity}"))
        except Exception as exc:  # noqa: BLE001
            checks.append(_fail("数据库", str(exc)))

    # ---- 地图资源
    if ctx is not None:
        try:
            from .map_resource_service import MapResourceService

            state = MapResourceService(ctx).bootstrap_state()
            if state.total == 0:
                checks.append(_warn("地图资源", "没有登记地图"))
            elif state.complete:
                checks.append(
                    _ok("地图资源", f"{state.ready}/{state.total} 张地图就绪（可离线浏览）")
                )
            else:
                checks.append(
                    _warn(
                        "地图资源",
                        f"{state.ready}/{state.total} 张就绪，缺少：{', '.join(state.missing[:5])}",
                        "设置 → 地图资源 → 刷新索引并下载缺失地图，或从本地 CS2 目录导入",
                    )
                )
        except Exception as exc:  # noqa: BLE001
            checks.append(_warn("地图资源", str(exc)))

    # ---- 残留进程
    active = process_guard().active_count()
    checks.append(_ok("后台媒体进程", f"{active} 个在运行（退出时会自动清理）"))

    # ---- 需要用户/真实环境才能验证的项
    checks.append(
        _blocked(
            "官方地图指南真实格式",
            "尚未用真实 CS2 导出的指南样本验证；当前只导出 NadeAssist 中间格式",
            "在离线练习中导出一份官方指南放入 docs/samples 供比对（见 BLOCKERS.md）",
        )
    )
    checks.append(
        _blocked(
            "GSI 实际字段",
            "本地回环接收服务已实现，字段需在真实对局/练习中记录确认",
            "按 docs/gsi_probe.md 步骤采集一次 payload",
        )
    )
    checks.append(
        _blocked(
            "B 站授权下载",
            "未使用真实授权素材做端到端下载验证",
            "用户提供有合法权利的链接后执行 P0-04",
        )
    )
    return checks


def diagnostics_report(ctx: AppContext | None = None) -> dict:
    checks = run_diagnostics(ctx)
    return {
        "generated_at": utc_now(),
        "app_version": __version__,
        "platform": {
            "system": platform.system(),
            "release": platform.release(),
            "python": sys.version.split()[0],
            "executable": sys.executable,
        },
        "checks": [c.to_dict() for c in checks],
        "summary": {
            "ok": sum(1 for c in checks if c.status == "ok"),
            "warn": sum(1 for c in checks if c.status == "warn"),
            "fail": sum(1 for c in checks if c.status == "fail"),
            "blocked": sum(1 for c in checks if c.status == "blocked"),
        },
    }


def write_report(ctx: AppContext | None, path: Path) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(diagnostics_report(ctx), ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return path
