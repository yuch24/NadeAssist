# 第三方组件与素材

此版本以源码发布，以下依赖由用户自行安装。具体授权以安装版本、模块和构建选项为准。自有源码采用 GPL-3.0-only，该许可不授予第三方素材的使用权。

| 项目 | 用途 | 上游许可与来源 |
|---|---|---|
| Python | 运行时 | [PSF](https://docs.python.org/3/license.html) |
| PySide6 Essentials / Addons、shiboken6、Qt | 桌面界面与多媒体播放 | [Qt for Python](https://doc.qt.io/qtforpython-6/licenses.html)，LGPLv3、GPLv3 或商业条款，按模块核实，包括 Qt 插件与播放后端 |
| FFmpeg / FFprobe | 独立进程剪辑、抽帧、探测 | [FFmpeg](https://ffmpeg.org/legal.html)，启用 libx264 的构建按 GPL 核查，区别于 Qt 播放后端 |
| yt-dlp | 已授权内容解析 | [Unlicense 及依赖说明](https://github.com/yt-dlp/yt-dlp#licensing)，使用 Python 包 |
| ReportLab | 配对二维码 | [BSD](https://pypi.org/project/reportlab/) |
| pytest | 测试 | [MIT](https://docs.pytest.org/en/stable/license.html) |
| PySceneDetect | 可选镜头分析 | [BSD-3-Clause](https://github.com/Breakthrough/PySceneDetect) |

地图索引来自 [MurkyYT/cs2-map-icons](https://github.com/MurkyYT/cs2-map-icons)，未确认再分发许可。地图底图、图标和缩略图权利归 Valve 等权利人。仓库仅提供访问逻辑，不包含这些素材。建议使用获准的本地资源。README 截图使用合成素材。

link-downloader 仅作流程参考，未纳入其源码。发布 Windows 二进制包前需单独核实实际构建、许可证文本、对应源码、运行库分发资格与素材权限。
