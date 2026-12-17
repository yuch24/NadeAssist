"""诊断 CLI：把环境检查结果打印/导出为 JSON，便于反馈问题。

用法::

    python tools/diagnose.py
    python tools/diagnose.py --out .runtime/diagnostics.json
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.services.diagnostics import diagnostics_report, write_report  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="NadeAssist 环境诊断")
    parser.add_argument("--out", default="", help="把完整 JSON 报告写到该路径")
    parser.add_argument("--data-dir", default="", help="使用指定数据目录进行检查")
    args = parser.parse_args()

    ctx = None
    if args.data_dir:
        from app.context import AppContext

        ctx = AppContext.create(Path(args.data_dir), start_queue=False)

    report = diagnostics_report(ctx)
    for check in report["checks"]:
        print(f"[{check['status']:7}] {check['name']}：{check['detail']}")
        if check.get("hint"):
            print(f"          → {check['hint']}")
    summary = report["summary"]
    print(
        f"\n汇总：ok={summary['ok']} warn={summary['warn']} "
        f"fail={summary['fail']} blocked={summary['blocked']}"
    )

    if args.out:
        path = write_report(ctx, Path(args.out))
        print(f"报告已写入：{path}")
    elif ctx is not None:
        print(json.dumps(report, ensure_ascii=False, indent=2)[:1200])

    if ctx is not None:
        ctx.close()
    return 0 if summary["fail"] == 0 else 2


if __name__ == "__main__":
    raise SystemExit(main())
