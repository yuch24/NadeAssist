# AGENTS.md — 给后续开发者/代理的工作约定

## 1. 目录边界

| 目录 | 只能做 | 禁止 |
|---|---|---|
| `app/domain/` | 枚举、错误协议、纯 dataclass 模型 | 引入 Qt、SQLite、subprocess |
| `app/storage/` | SQL、迁移、资产落盘、路径安全 | 直接操作 Qt 控件；保存绝对路径或凭据 |
| `app/media/` | FFmpeg/FFprobe 调用、渲染、抽帧 | 拼接 shell 字符串；覆盖原始素材 |
| `app/jobs/` | 状态机、线程池、取消/重试 | 在任务线程里碰 Qt 控件 |
| `app/services/` | 业务编排 | 让界面绕过服务层直接写库 |
| `app/safety/` | URL 校验、脱敏 | 放宽白名单以“方便测试” |
| `app/game/` | GSI、官方指南、模式权限、地图资源、雷达几何 | 读取游戏内存、模拟输入、实时画面识别 |
| `app/ui/` | Qt 界面与交互 | 直接写 SQL、直接调 ffmpeg、自己拼地图路径 |
| `tests/` | 单元 + 集成 + 离屏 UI | 依赖真实游戏或未授权素材 |
| `tools/` | 演示数据、截图、诊断、资源预取 | 写入用户真实数据目录（用 `--data-dir` 显式指定） |

## 2. 地图资源约定（v1.2 新增）

* 地图素材（雷达底图 / 图标 / 缩略图 / overview）是 **Valve 版权资源**：
  只能缓存到用户数据目录的 `mapcache/`，**不得**提交进仓库、打入发行包或写死在测试夹具里。
* 一切资源访问走 `app/game/map_resources.py::MapResourceManager`：
  路径、版本、校验、manifest、数据库登记都在这一个地方；界面层禁止自己拼路径或下载。
* 新增资源类型时同步更新：`map_media` 表、`manifest.json` 字段、设置页表格列、测试。
* 坐标换算只允许用 `app/game/radar_geometry.py`：世界坐标来自用户离线采集的 getpos；
  没有真实坐标就只做**二维图像标记**，界面标注「非世界坐标」，不得伪造 z 值。
* 底图版本变化必须保留旧记录并提示复核（`map_marks.resource_version`），
  绝不为了「看起来一致」而批量重写用户标记。
* 底图更新、清理缓存只能动 `mapcache/`；道具卡片、标记、练习记录在数据库里，不得一并删除。

## 3. 编码规范

* Python 3.11+ 语法；公共函数写类型注解；模块顶部 `from __future__ import annotations`。
* 时间统一用**整数毫秒**，禁止浮点秒在层间传递。
* 所有可预期失败抛 `app.domain.errors.AppError` 子类（带 `ErrorCode`），
  不允许把裸异常抛给界面或让任务静默失败。
* 中文注释解释**为什么**这样做（尤其合规与安全取舍），不复述代码。
* UI 文本用简体中文；标识符用英文；日志与错误信息经过 `safety.redaction` 脱敏。
* 新增依赖前先确认许可证（见 THIRD_PARTY_NOTICES.md），并评估是否可降级为可选依赖。

## 4. 测试命令

```powershell
$env:PYTHONPATH='.'
$env:QT_QPA_PLATFORM='offscreen'      # 无显示器/CI 时
.\.venv\Scripts\python.exe -m pytest tests -q
```

* 媒体测试用 FFmpeg `lavfi` 合成素材，不提交二进制视频到仓库。
* 新增播放/剪辑相关功能，必须补一条**真实文件**的断言（时长、尺寸、音轨），不允许只 mock。
* 地图相关改动要跑 `tests/test_v12.py`（几何换算、资源导入、楼层、联动、分辨率适配）。
* 界面改动后运行 `tools/screenshot_ui.py`，人工确认截图无明显破版。

## 5. 安全红线（不可协商）

1. 不实现也不预留：自动瞄准、自动投掷、自动移动、内存读取、DLL 注入、反作弊规避、
   输入模拟、线上实时屏幕识别、自行绘制世界空间标注。
2. 下载/解析只接受白名单域名（B 站、b23.tv），短链重定向后必须二次校验；
   拒绝 `file:`/`ftp:`/`javascript:` 与私有地址。
3. 凭据（Cookie/token/签名 URL）不写入数据库、日志、异常消息或诊断报告。
4. 权利状态不是「已获授权」时，只允许保存链接与时间戳，不得下载。
5. 未知游戏环境一律按严格模式（`GameMode.MATCH_OR_UNKNOWN`）处理；
   官方地图指南不得声称“可突破节点限制”或“一定能在正式对局加载”。
6. 删除素材前必须展示影响范围；原始素材不得覆盖，剪辑只允许非破坏性 EDL。

## 6. 许可约定

* 上游 `link-downloader` 为 GPL-3.0：**默认不复用其源码**。若确需复用，
  必须先取得许可决策，并在 THIRD_PARTY_NOTICES.md 记录文件、版本、修改与义务。
* 本项目当前实现对上游为「接口与流程参考，代码独立实现」。
* 地图素材索引来自 `MurkyYT/cs2-map-icons`（仓库未声明许可，素材版权归 Valve）。
  引用时保留署名、来源链接与版权说明；发行版不得内置素材。
* 引入新第三方资源（地图、图标、模型、字体）前确认许可，并在 NOTICES 中登记。
