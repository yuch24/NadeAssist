"""真机（Windows 平台插件）启动冒烟检查。

与离屏截图不同，这里使用真实的 windows 平台插件，验证：
* 主窗口能在真实窗口系统中创建并显示；
* 全局快捷键 F8 能真正注册成功（或给出明确失败原因）；
* 关闭时任务队列、GSI、热键都能干净释放，进程能退出。

用法::

    python tools/smoke_launch.py --data-dir .runtime/demo --seconds 3
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from PySide6.QtCore import QTimer  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from app.context import AppContext  # noqa: E402
from app.services.tasks import register_handlers  # noqa: E402
from app.ui import theme  # noqa: E402
from app.ui.main_window import MainWindow  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--data-dir", default=str(ROOT / ".runtime" / "demo"))
    parser.add_argument("--seconds", type=float, default=3.0)
    args = parser.parse_args()

    app = QApplication([sys.argv[0]])
    theme.apply_theme(app)
    ctx = AppContext.create(Path(args.data_dir), start_queue=True)
    register_handlers(ctx)
    window = MainWindow(ctx)
    window.resize(1200, 800)
    window.show()

    result = {"code": 0}

    def finish() -> None:
        hotkey = window.hotkey
        print(f"平台插件：{app.platformName()}")
        print(f"窗口可见：{window.isVisible()}，尺寸：{window.size().width()}x{window.size().height()}")
        print(f"全局快捷键已注册：{bool(hotkey._registered)}，错误：{hotkey.last_error or '无'}")
        print(f"页面数：{window.stack.count()}，道具数：{ctx.lineups.count()}")
        try:
            window.close()
        except Exception as exc:  # noqa: BLE001
            print(f"关闭异常：{exc}")
            result["code"] = 1
        app.quit()

    QTimer.singleShot(int(args.seconds * 1000), finish)
    app.exec()
    print(f"退出码：{result['code']}")
    return result["code"]


if __name__ == "__main__":
    raise SystemExit(main())
