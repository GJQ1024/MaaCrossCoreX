<!-- markdownlint-disable MD033 MD041 -->
<p align="center">
  <img alt="LOGO" src="./docs/img/logo.png" width="256" />
</p>

<div align="center">

# 交错战线助手（MaaCrossCoreX）

</div>

本项目基于 [MaaFramework](https://github.com/MaaXYZ/MaaFramework) 提供的项目模板进行开发，面向游戏 **《交错战线》** 的自动化助手。

仓库地址：[GJQ1024/MaaCrossCoreX](https://github.com/GJQ1024/MaaCrossCoreX)
[Issues](https://github.com/GJQ1024/MaaCrossCoreX/issues) ｜ [Releases](https://github.com/GJQ1024/MaaCrossCoreX/releases)

> [!IMPORTANT]
> 本项目最早基于 [MCC_Framework](https://github.com/MAACrossCore/MCC_Framework)（MIT）起步，分叉点 `fee5492`（2026-09-23）。
> 上游已停止更新；自 2026-11 起由本仓库独立维护，任务、pipeline、agent 与工具链均以本仓库为准，不再跟随上游。

> [!IMPORTANT]
> **任务骨架与部分 pipeline 最初迁移、汉化自 [MCCA](https://github.com/MaaXYZ/MCCA)（交错战线社区助手，MIT）。**
> `assets/interface.json` 的任务列表、`assets/resource/pipeline/base/` 的日常 / 基建 / 扫荡等 pipeline，均在 MCCA 思路与资源基础上改造。
> **非常感谢 MCCA 作者与贡献者。** 本项目为独立维护仓，问题请优先在本仓库提 Issues，勿直接打扰上游。

目前以 GitHub Issues 沟通，暂无交流群。

文档索引入口见：[docs/README.md](./docs/README.md)

## 使用方式

0. 从 [Releases](https://github.com/GJQ1024/MaaCrossCoreX/releases) 下载 Windows 完整包（当前正式版为 **v1.2.7**，以 Releases 最新 tag 为准）：
   `MaaCrossCoreX-win-x64-v1.2.7.zip`
   **解压即用，无需再手动合并壳**：包内已内置 MFAAvalonia / MaaCrossCoreX 桌面壳、便携 Python（`python/`）、离线依赖（`deps/`）与完整资源。
   Releases 同时提供独立资源热更新包（`resource-pack-latest`）与全场景应用内原地升级 / 增量补丁包（`update-manifest.json`，支持 v1.0.10+ 壳在设置页一键检查更新与原地升级，并自动保护本地 `config/` 配置与统计数据）。
1. 解压压缩包（勿直接解压到盘符根目录如 `E:\`，请放入子文件夹如 `E:\MaaCrossCoreX\`）。
2. **Windows 完整包已内置便携 Python**（`python/`）和离线依赖包（`deps/`）。首次运行带 Agent 的任务时，`agent/bootstrap.py` 会从 `deps/` 自动安装 `maafw` 等依赖，**一般无需本机安装 Python**。
   若仍报错，可双击 `Install-Agent-Deps.bat` 手动重装 Agent 依赖。
3. 若使用 **订单好友**（添加 / 拉黑）：复制 `config/orders_source.example.json`（源码在 `agent/orders_source.example.json`，打包时会放到 `config/`）为 `config/orders_source.json`，填入你的订单页 URL；正文每行 `UID|类型`。面板里填写的订单链接优先于该文件的 `url`；非 rentry 的订单源（如腾讯文档）可在 `config/orders_source.json` 加可选 `converter` 钩子（样例见 `agent/orders_converter.example.py`）
4. 确认 **MuMu** 可用（可先手动开；勾选「启动游戏」时 pretask 只会自动发现模拟器 / 连接 ADB，**不会**替你开模拟器）。如使用 **PC 客户端**：先在壳里把控制器切到 **PC 客户端（Win32）**、设备选 `交错战线（PC模拟器）`，并保持游戏窗口可见、已手动下载资源进入主界面；任务起跑前会把游戏窗口客户区自动调到 1280×720（当前实例选中 PC 控制器时，壳启动阶段会自动以管理员身份重启，无需手动右键「以管理员身份运行」；PC 模式不跑 MuMu 预检，详见 `docs/pc-client.md`）
5. 运行解压目录中的 `MaaCrossCoreX.exe`（兼容旧入口 `MFAAvalonia.exe`）
6. 选择资源（**官服 / B 服**须与模拟器里安装的客户端一致）、勾选任务后开始运行

## 使用事项

> [!NOTE]
> 大部分测试基于 Windows + MuMu 模拟器。其他系统或模拟器若有问题，请提 Issues，并尽量附上程序目录下 `debug/maafw.log` / `logs` 与相关截图（也可在任务列表勾选「导出诊断包」或运行 `导出诊断包.bat`）。

0. 默认面向 Windows 用户；Linux / macOS 包当前不发布。
1. 推荐使用 [MuMu 模拟器](https://mumu.163.com/) 运行游戏，**并请关闭 MuMu 设置中的「后台应用保活」**（开启会导致游戏退后台或休眠后截图返回空帧 / `screencap` 解析失败）。
2. 模拟器建议使用 `16:9` 分辨率，例如 `1280×720`；当前主要在 1280×720 横屏下验证。
3. 应用内原地升级（`v1.0.10+` 壳）：支持进程内热更新与跨进程重启替换两种模式，支持多镜像测速回退与强制 SHA-256 校验；升级时对 `config/config.json`、`config/instances/`、`config/resource_stats/`、`config/task_memory/` 等本地数据默认保留不覆盖。若升级后看不到新任务选项，可关闭程序后检查或重置 `config/config.json`。
4. Agent 报错 / Action is null：确认解压目录完整包含 `python/`、`deps/`、`agent/`；Windows 可再跑 `Install-Agent-Deps.bat`。只下载源码仓库会缺少这些运行目录。
5. 提示 `maafw` 与 MaaFramework 版本不兼容：内置 Python 里的绑定必须和壳 / 包内原生库同号。本仓钉死 `maafw==5.14.3`（与 MaaFramework v5.14.3 对齐）；可双击 `Install-Agent-Deps.bat` 按 `deps/` 重装，不要用系统 pip 往目录里乱升 `maafw`。
6. pretask 报找不到 `python`、路径落在 `resource\\base\\...`：确认使用的是完整 Release 包，`interface.json` 里的 pretask 已由 `tools/install.py` 生成，并确认 `resource/base/` 存在。
7. 开发调试可用 MaaDebugger / MPE，说明见 [MPE 与调试页](./docs/mpe/README.md)。

## 功能说明

> [!NOTE]
> 当前 `assets/interface.json` 注册 **30** 条任务。下列任务多来自 MCCA 迁移（见上文致谢），实机表现以勾选任务为准。

| 任务 | 说明 |
|------|------|
| 启动游戏 | 入口 `进入首页`：pipeline 内 `StartApp` 开客户端 → 关公告 / 签到 → 大厅。B 服由 `resource/bilibili/pipeline/startup.json` 覆盖。pretask（`ensure_mumu`）只负责模拟器与 ADB |
| 关闭游戏 | 收尾退出 |
| 多账号切换 | `scripts/account_switch.py` + `agent/account_switch_action.py`；账号表在 `sandbox/accounts.txt`（本机生成，不入库） |
| 新手教程 | 教程流程与状态迁移（`agent/tutorial_state.py`、`scripts/migrate_tutorial_state.py`） |
| 商店购买_补给站一站式 | 合并每日免费礼包、限时贸易所、异星灰域、罕见星尘区为统一补给站任务；可购条目由 `config/purchase_whitelist.json` 控制 |
| 年终狂想曲 / 深塔计划 / 末日战线 / 阈限禁区 | 活动向任务（含 `agent/activity_pipeline.py`、`agent/kagawa_page.py`、`agent/doomsday_line.py` 等） |
| 全域巡战 | 破限巡战自动化（`agent/patrol_breaklimit.py`、`assets/resource/pipeline/base/全域巡战.json`），支持快速推关选层、自定义挑战次数（1～999）与路线偏好配置 |
| 主线刷取 | 主线关卡循环刷取（`agent/mainstory_pipeline.py`、`assets/resource/pipeline/base/主线刷取.json`） |
| 历战试炼 | 历战试炼流程与编队推进（`agent/lastwar_page.py`、`agent/lastwar_team.py`） |
| 每日探索 | 入口 `出击任务列表` → `通用-出击选择` + `通用-扫荡`；option：关卡选择、扫荡次数（按体力 / 手动）。流程示意见 [每日探索流程示意](./docs/mpe/每日探索-现行Pipeline流程示意.json) |
| 创生微粒刷取 | 每周超维跃升门票扫荡（`assets/resource/pipeline/base/创生微粒刷取.json`） |
| 碎星虚影领奖 | 「碎星虚影」BOSS 领奖（`agent/weekly_run_counter.py`）；原《周本》任务已于 2026-11-26（P-227）整链物理删除 |
| 竞技场 | `agent/arena_loop.py` / `arena_pipeline.py`，正常收尾可选内置镜像竞技商店兑换 |
| 角斗场 | `agent/jdc_*` 随机模式与自选模式（复用编队预设）选角、配队、路线推进、结算收尾与可选内置角斗场商店兑换；option 含模式选择、清空免费次数与入场时开启扫荡 |
| 芯片制造 / 芯片合成 / 芯片整理 / 录入芯片库存 / 芯片装配 | `agent/chip_*`、`tools/chip_report.py`：方案选择、合成、仓库整理、芯片库存扫描报表与配装自动装配；目标芯片在 `config/chip_target.json`（本机生成） |
| 基建 / 基建换班 / 订单 | 收菜 / 换班 / 订单交付与订单好友；option：构建票档位、经验 / 星币订单等（`agent/infra_shift.py`、`infra_order.py`）；订单好友需配置 `config/orders_source.json` |
| 领取奖励 | 邮箱、每日、通行证与免费礼包等（`agent/mail_claim.py`、`daily_chip_rewards.py`） |
| 导出诊断包 | 一键打包日志与配置用于排查反馈（`agent/diagnose_export.py`、`导出诊断包.bat`） |

### 资源统计与任务记忆

* 已支持 **5 项任务资源统计**（**邮件 / 每日探索 / 基建 / 芯片制造 / 商店**，另含启动游戏基准校验）：在任务首尾锚定采集体力 / 金币 / 粲晶，带双帧一致校验与方向/量级守卫（`agent/resource_stats.py`）。
* **按登录账号 UID 分文件存储**：优先读取当前登录 UID（`config/account_current.json`），缺省回退实例名或 `default`，记录写入 `config/resource_stats/<account>.jsonl`，并可用 `tools/export_resource_csv.py` 导出 CSV。

## 已有功能

* [x] 31 条任务的 task / option 定义（`assets/interface.json`）
* [x] 官服 / B 服资源路径（B 服见 `resource/bilibili`）
* [x] 节点名汉化（原英文 entry 已改为中文）
* [x] Agent：商店购买、基建、芯片、角斗场、活动、主线刷取、历战试炼、双生试炼、末日战线、邮箱领取、多账号切换、诊断导出
* [x] MuMu pretask（`ensure_mumu.py` / `shutdown_mumu.py`）：按 `android_id` 认设备、不写死端口；0 台或 ≥2 台时停止而不自动挑选
* [x] PC 客户端（Win32）控制器：`interface.json` 新增「PC 客户端（Win32）」（UnityWndClass + 交错战线，FramePool 截图，鼠标用 AnchoredTouch 不抢前台/光标、键盘用 Seize），MuMu 预检仅对 ADB 控制器生效；已验证抓屏、OCR 识别与「启动游戏」任务链（标题页→主界面），其余任务与资源统计图标匹配未在 PC 端验证
* [x] 活动「双生试炼」独立任务（历战试炼新版 + 走格子 + 阵营任务换队）：`resource/pipeline/base/双生试炼.json` + `agent/shuangsheng_page.py` / `shuangsheng_faction.py` / `shuangsheng_reward.py`，8 个选项（难度上限 / 连打场数 / 走格子上限 / 结束领取任务奖励 / 阵营任务 / 可换人格子 / 单轮阵营上限 / 结束还原队伍）；流程为读一次面板记录全部未完成任务 → 全跑一遍 → 查漏补缺（最多 3 轮），开面板顺手点「一键领取」（金色占比 ≥0.30 才可领）；实机验证 困难 1 场、地狱 2 场、普通 1 场、困难连打 3 场、阵营任务换队→2 场战斗→查漏补缺→收尾还原 51210 5/5 整轮 PASS（P-307 修后 2027-01-02 13:52）；亮金一键领取、地狱/普通档阵营换队、连打 5 场、挑战档解锁、第 2 战队未验证
* [x] 订单源转换器接口（`config/orders_source.json` 可选 `converter`）：stdout 每行 `UID|类型`，面板订单链接优先；真机整链（面板填腾讯文档链接→加好友→订单交付）未验证
* [x] 任务列表执行优先级（壳）：右键任务→「执行优先级」（置顶/上移/下移/置底/取消），任务名前显示执行序号徽标 `#N`；仅写实例配置 `TaskItems`，不改面板顺序与 `interface.json`；右键菜单交互与重启保留未实机验证
* [x] PC 客户端自动管理员权限启动：当前实例选中声明 `permission_required` 的控制器（PC 客户端 Win32）时，壳启动阶段自动以管理员身份重启；取消 UAC 时开始任务前提示点「重启」
* [x] PC 客户端窗口分辨率预检：任务起跑前检测并自动把游戏窗口客户区调到 1280×720（DPI 感知、最小化/最大化还原、工作区不足退 16:9 最大、1px 边框漂移微调重试、管理员 WinError 5 提示；仅对 PC 客户端（Win32）生效）
* [x] 启动前预检：设备绑定（`scripts/shell_device_binding.py`）+ 横屏校验（`scripts/pretask_landscape.py`）
* [x] Windows 含壳完整包（`MaaCrossCoreX-win-x64-v1.2.7.zip`）+ 全场景应用内原地升级（`update-manifest.json`）+ 资源热更新包（`resource-pack-latest`）
* [x] 任务记忆与 5 项资源统计（`agent/task_memory.py`、`agent/resource_stats.py`，按 UID 分文件写在 `config/` 下，本机生成）

## 待开发功能

开发前建议先开 Issue 声明要做的内容，避免重复劳动。

* [ ] 更多异常弹窗兜底与长期稳定性打磨
* [ ] 按需扩展 Agent 自定义逻辑与新活动支持

## 开发相关

源码仓库路径为 **`assets/resource/`**（不是根目录 `resource/` 镜像）。改完 pipeline / `interface.json` 后，Release 本地联调可用 `tools/install.py` 生成产物，或手动把 `assets/` 同步到解压目录。

**UI 定制不在本仓**：桌面壳基于 [GJQ1024/MaaCrossCoreX-Shell](https://github.com/GJQ1024/MaaCrossCoreX-Shell)（GPL-3.0）；改设置页 / 任务列表 / 原地升级界面等请在该仓改并打 tag，再在打包时合入。

打包与校验：

```powershell
# 模式 A：资源包（不含壳）
python tools/install.py v1.2.7 win x86_64

# 模式 B：含壳完整包（按 GPL-3.0 分发）
python tools/install.py v1.2.7 win x86_64 --with-shell --mfa-dir <壳目录>

# 生成增量补丁与 update-manifest.json
python tools/release/build_release_assets.py --help
python tools/release/verify_package.py --help

python tools/validate_resource.py        # 资源 / 节点 / 坐标校验
python tools/validate_schema.py --schema-dir deps/tools --resource-dirs assets/resource --interface-files assets/interface.json
python tools/ci/pre_publish.py           # 发布前只读全量校验
```

* [文档索引](./docs/README.md)
* [工程规范](./docs/项目规范.md)
* [跨会话协作规范](./docs/跨会话协作规范.md)
* [版本与发版约定](./docs/versioning.md)
* [文件地图](./docs/文件地图.md)

## 已知限制

* 主要在 Windows + MuMu 12 + 1280×720 横屏下验证；其他模拟器、分辨率与系统未充分验证，预检不过会直接中止。
* 游戏版本更新会导致模板图与节点漂移；部分任务只在特定活动 / 周刷新状态下可验证。
* 任务记忆 / 运行统计 / 账号表等状态文件写在本机 `config/`、`sandbox/`，不入库，换机需重新生成或手动迁移 `config/`。
* 版本号：仓库历史 tag 混有两套编号（上游继承的 `v0.5.0`～`v0.8.1` 与早期自有的 `v0.1.0`～`v0.4.3`）；自 `v1.0.0` 起按自家编号重新起算，编号不连续属正常。

## 许可

* 本项目本体源码（`GJQ1024/MaaCrossCoreX`）采用 **MIT** 许可（见根目录 `LICENSE`，保留上游版权声明 Copyright (c) 2024 MaaXYZ）。
* 桌面壳采用 **GPL-3.0** 许可，已随 [GJQ1024/MaaCrossCoreX-Shell](https://github.com/GJQ1024/MaaCrossCoreX-Shell) 公开对应源码。含壳完整包（`MaaCrossCoreX-win-x64-v*.zip`）因包含 GPL-3.0 桌面壳，整体按 **GPL-3.0** 分发，包内附完整 `LICENSE` 与 `NOTICE`（仓库内对应声明见 `THIRD-PARTY-NOTICES.txt`）。
* MaaFramework 原生运行时为 **LGPL-3.0**；OCR 模型来自 PaddleOCR（Apache-2.0），公共资产引用 `MaaXYZ/MaaCommonAssets`。

## 鸣谢

本项目由 **[MaaFramework](https://github.com/MaaXYZ/MaaFramework)** 强力驱动！

**特别感谢 [MCCA](https://github.com/MaaXYZ/MCCA)**（交错战线社区助手）：当前任务与 pipeline 结构大量参考并迁移自该项目。再次感谢作者与全体贡献者的开源工作。

同时感谢 [MCC_Framework](https://github.com/MAACrossCore/MCC_Framework)（本仓起点）与 [MFAAvalonia](https://github.com/SweetSmellFox/MFAAvalonia)（上游桌面壳）。