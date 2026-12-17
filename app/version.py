"""NadeAssist 版本信息。

版本号采用语义化版本；SDK/格式版本单独维护，避免把应用版本和
地图指南格式版本混为一谈。
"""

from __future__ import annotations

APP_NAME = "NadeAssist"
APP_DISPLAY_NAME = "NadeAssist — CS2 智能道具助手"
__version__ = "1.7.0b1"
RELEASE_CHANNEL = "1.7.0b1（首个开源测试版）"

#: 数据库 schema 版本，需与 app/storage/migrations.py 中的迁移号一致。
SCHEMA_VERSION = 5

#: 地图资源格式版本（本地缓存 manifest 的 schema）。
MAP_RESOURCE_FORMAT_VERSION = 1

#: 地图指南（annotations）导出格式版本。
GUIDE_FORMAT_VERSION = "nadeassist-guide/1"

#: EDL（剪辑决策表）格式版本，非破坏性编辑依赖它做幂等重建。
EDL_FORMAT_VERSION = "nadeassist-edl/1"

#: 自动分析算法版本，用于任务幂等键。
ANALYZER_ALGORITHM_VERSION = "candidates-1"

#: 用户数据目录名（位于 %LOCALAPPDATA% 下）。
USER_DATA_DIRNAME = APP_NAME


#: 项目对外信息。发布前由作者填写；为空时隐藏相关链接，不虚构链接。
PROJECT_AUTHOR = "yuch24"
PROJECT_URL = "https://github.com/yuch24/NadeAssist"
PROJECT_ISSUES_URL = f"{PROJECT_URL}/issues" if PROJECT_URL else ""
PROJECT_NATURE = "免费开源软件"
PROJECT_LICENSE = "GPL-3.0-only"
