# 参与开发

按 README 配置 Python 3.12 和 FFmpeg。请先阅读 AGENTS.md。建议先从一个可复现的安装、剪辑或练习问题入手，每次提交聚焦一件事。

```powershell
$env:QT_QPA_PLATFORM='offscreen'
$env:PYTHONUTF8='1'
.\.venv\Scripts\python.exe tools/run_tests_batched.py
```

测试使用临时目录和合成素材。界面改动请用 README 的示例目录运行 tools/screenshot_ui.py --data-dir .runtime/demo --out .runtime/screens 并检查截图。请勿提交日志、数据库、游戏图片或第三方视频。贡献的自有代码按 GPL-3.0-only 发布。
