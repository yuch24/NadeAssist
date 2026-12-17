# NadeAssist · CS2 道具笔记

**把一段教学视频拆成几张道具卡，按地图找，按掌握程度复习。**

A local-first CS2 lineup notebook for Windows. Clip your footage, organize lineups by map and review them on desktop or phone.

[快速开始](#快速开始) · [English](README.en.md) · [参与开发](CONTRIBUTING.md) · [许可](LICENSE)

首个开源测试版 **v1.7.0-beta.1**。请先用新目录体验，升级前备份数据。[已知问题](RELEASE_NOTES.md)。目前提供源码，需安装 Python。应用从空白道具库开始，不附带游戏地图图片、教学视频或 Windows 安装包。

![道具库界面](docs/荒漠迷城起点道具库.png)

![剪辑工作台，示例视频为合成测试信号](docs/workbench.png)

## 从收藏到练会

1. **剪一段**　在工作台导入自己的录像，标出起点和终点，支持把多个片段拼成一张卡。也可以粘贴整段 B 站分享文案。未获授权的内容仅保存链接和时间戳。
2. **记位置**　保存后给卡片标记投掷位置和落点。同一位置可以放多种投法。没有底图时仍可用列表。
3. **临场回看**　按 F8 呼出道具库。独占全屏可能切换焦点，单屏玩家可在可信局域网配对手机。手机服务使用 HTTP，用完请关闭。
4. **复习与分享**　按地图查看待练道具，验证后跟踪进度。通过 `.nadepack` 交换道具包，仅分享有权再分发的内容。

![地图练习进度，使用合成测试数据](docs/practice.png)

## 快速开始

Windows 10/11 x64，建议 Python 3.12。先安装 [Python](https://www.python.org/downloads/windows/) 和 [FFmpeg](https://ffmpeg.org/download.html)，确保 ffmpeg 和 ffprobe 在 PATH 中，剪辑需要 libx264 和 AAC。下载 Code → Download ZIP 并解压，在包含本文件的目录打开 PowerShell。

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m app
```

也可以在安装 Python 后双击 `run.bat`，首次运行会联网安装依赖。首次使用时可在设置中检查媒体工具、修改快捷键。地图自动补缺默认只查缓存和本地已导出的图片，不解包游戏文件。已有用户请检查之前保存的联网偏好。

### 先用合成素材试一下

以下命令只用于新的示例目录。生成后可体验剪辑与练习，无需游戏账号。

```powershell
.\.venv\Scripts\python.exe tools/make_demo.py --dir .runtime/demo --keep
.\.venv\Scripts\python.exe -m app --data-dir .runtime/demo
```

## 使用边界与反馈

独立非官方项目，与 Valve 无隶属关系。不读取游戏内存、不注入进程、不自动投掷。请遵守平台和比赛规则。地图来源及依赖见 [第三方声明](THIRD_PARTY_NOTICES.md)。本项目自有源码采用 GPL-3.0-only。

欢迎在 Issues 告诉我你第一次在哪一步卡住了，尤其是首次安装、手机配对和独占全屏切换。请勿上传个人数据库、配对码或带签名的链接。
