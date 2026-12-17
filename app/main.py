"""应用入口。

用法::

    python -m app            # 启动图形界面
    python -m app --diagnose # 打印环境诊断
"""

from __future__ import annotations

import argparse
import sys


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="nadeassist", description="NadeAssist — CS2 智能道具助手")
    parser.add_argument("--import-pack", help="预览并确认导入 .nadepack")
    parser.add_argument("--diagnose", action="store_true", help="打印环境诊断后退出")
    parser.add_argument("--data-dir", default="", help="覆盖用户数据目录（调试用）")
    parser.add_argument("--offscreen", action="store_true", help="以 Qt offscreen 模式启动（自动化测试）")
    args, qt_args = parser.parse_known_args(argv)

    if args.data_dir:
        import os

        os.environ["NADEASSIST_DATA_DIR"] = args.data_dir

    if args.diagnose:
        from .services.diagnostics import diagnostics_report

        report = diagnostics_report()
        for check in report["checks"]:
            print(f"[{check['status']:7}] {check['name']}：{check['detail']}")
            if check.get("hint"):
                print(f"          → {check['hint']}")
        summary = report["summary"]
        print(f"\n汇总：ok={summary['ok']} warn={summary['warn']} fail={summary['fail']} blocked={summary['blocked']}")
        return 0 if summary["fail"] == 0 else 2

    if args.offscreen:
        import os

        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

    from .ui.main_window import create_app

    app, window = create_app([sys.argv[0], *qt_args])
    window.show()
    if args.import_pack:
        from pathlib import Path
        from PySide6.QtCore import QTimer
        QTimer.singleShot(0, lambda: window.import_pack(Path(args.import_pack)))
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
