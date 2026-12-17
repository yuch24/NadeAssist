"""分批运行全量测试：每个进程 4 个测试文件。

原因：Windows 上单个进程跑完 240+ 个涉及 Qt 窗口/多媒体的用例时，出现过
native access violation（0xC0000005）。分批运行可避免 Qt 资源累积，
同时保证每个测试文件都被执行。任何一批失败则整体失败。
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TESTS = ROOT / "tests"


def main() -> int:
    files = sorted(TESTS.glob("test_*.py"))
    if not files:
        raise SystemExit("没有找到测试文件")
    batches = [files[i : i + 4] for i in range(0, len(files), 4)]
    failed: list[str] = []
    total = 0
    for index, batch in enumerate(batches, start=1):
        cmd = [sys.executable, "-m", "pytest", *[str(p) for p in batch], "-q"]
        print(f"[batch {index}/{len(batches)}] {', '.join(p.name for p in batch)}", flush=True)
        result = subprocess.run(cmd, cwd=ROOT, text=True, capture_output=True, errors="replace")
        tail = (result.stdout or "").strip().splitlines()[-1:] or [""]
        print(f"  {tail[0]}", flush=True)
        if result.returncode != 0:
            failed.append(f"batch {index}: {' '.join(p.name for p in batch)}")
            print(result.stdout[-4000:], flush=True)
            print(result.stderr[-2000:], flush=True)
        total += 1
    print(f"\n批次 {total} 个，失败 {len(failed)} 个")
    for item in failed:
        print("  -", item)
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
