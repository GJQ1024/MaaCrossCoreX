> 权威级别：权威结论

# 目标设备（实机核对唯一对象）

- MuMu 实例：**<实例>**（MuMuManager index 1）
- ADB serial：**不写死**（端口随实例重启漂移，实测 <port> → <其它端口> → <port>）；
  运行时按 `ADB_SERIAL` → `MuMuManager info -v 1` 的 `adb_port` → `adb devices` 的顺序解析。
  手工查询：见下文「ADB 序列号的获取方式」。
- 包名：**由实例「资源」选择决定**（壳左上角「资源」下拉框）——官服 = `com.megagame.crosscore`，
  B 服 = `com.megagame.crosscore.bilibili`。包名只写在资源 overlay 里
  （`resource/official/pipeline/`、`resource/bilibili/pipeline/`），任务选项「游戏渠道」已废弃、不再影响包名，
  见 [`docs/decisions-官服渠道-20261128.md`](decisions-官服渠道-20261128.md)。
  - 实例身份判据见 [`docs/跨会话协作规范.md`](跨会话协作规范.md) §11：**认包不认端口**；
    官服 `com.megagame.crosscore` 与 B 服 `com.megagame.crosscore.bilibili` 都算命中；
    端口仅参考，命中 0 个报错、多个交人工。
- adb 路径：**不写死**，由 `agent/mumu_locator.py` 解析（`ADB_PATH`/`MUMU_ADB` → 实例配置里的
  `AdbPath`/`SoftwarePath` → 运行中的模拟器进程 → 注册表 → 常见安装目录 → 外部
  platform-tools → PATH），详见下文「ADB 路径的获取方式」。
- 显示策略（2026-11-02 用户裁定）：**只切横屏、永不还原竖屏**。自动化跑完保持 1280x720 @ 240 横屏。
  还原竖屏的逻辑已整体移除：`scripts/run_with_restore.py` 已删除，`pretask_landscape.py --restore-portrait` 已移除。
- 横屏切换与预检：`scripts/pretask_landscape.py`（默认设 1280x720@240 + 帧级预检；`--check` 仅预检不改设备）

## 横屏机制与画面有效性预检（2026-11-01 固化）

### 实例级配置（MuMuManager 查询结果，勿改）

`MuMuManager setting -v 1 --all`：

- `resolution_mode=tablet.2` → 实例原生 **1280×720 @ 240**（横屏）（2026-11-02 实测读数；
  tablet.2 在该机器上对应 1280×720，与 `resolution_width/height` 读数一致）
- `window_auto_rotate=false` → **2026-11-02 由 true 改为 false**（见下节「窗口级预检」：
  true 时安卓桌面/B服 SDK 登录页等竖屏内容会把渲染面转成竖条，游戏被压成横带；
  改 false 后窗口锁定横屏）

### 窗口级预检：adb 帧通过 ≠ 窗口正确（2026-11-02 新增）

**事件与根因**：用户截图发现 MuMu 窗口整体是竖的、游戏画面被压成中间一条横带
（上下大黑边）。排查：`window_auto_rotate=true` 时渲染面跟随**竖屏内容**旋转——
安卓桌面 / B服 SDK 登录页都是竖屏，把渲染子窗 `nemudisplay` 转成 **324×576
（9:16 竖条）**挂在 1030×619 的横窗中央（Win32 EnumChildWindows 实测）；
而 adb 帧始终是 1280×720 横图，帧级预检三条判据（尺寸/宽高比/覆盖率）全过，
天生看不见宿主窗口形状问题。修复：`window_auto_rotate` 改 false（见上节）。

**借鉴来源（AzurPilot，本地稀疏克隆 `experiments/AzurPilot-ref/`）**：AP（ALAS 分支）
的朝向判定全部在 **adb 帧层**，没有宿主窗口检查：

- `module/device/connection.py::get_orientation`：`adb shell dumpsys display`
  解析 `DisplayViewport{... orientation=N, deviceWidth=...}` 取安卓侧朝向；
- `module/device/screenshot.py::screenshot`：帧 w<h 时按 orientation 旋转；
  横图 ≠ 1280×720 时 `resize_screenshot_to_720p`（cubic 下采样 + 高斯模糊
  0.90/0.10 混合）。

AP 的判据对「MuMu 窗口被手动改竖 / 渲染面被竖屏内容转竖」**无效**（帧层看不见
宿主窗口）。故只借鉴其「三态判定 + 用户可读报错」的结构；窗口形状测量改用
Win32 `GetWindowRect`——`MuMuManager info -v <idx>` 报告 `render_wnd`（纯渲染面）
/ `main_wnd`（含标题栏外框）句柄，只读、不抢焦点、不动用户窗口布局。
（注：`PrintWindow` 对 MuMu 的 Qt/DirectX 窗口三种 flag 全部失败，不可用；
`CopyFromScreen` 按矩形截屏会被遮挡窗口污染，取证需临时置前再截。）

**三态判据**（`tools/device_mode.py::check_host_window`，阈值常量见源码）：

| 宿主窗口宽高比 w/h | 判定 | 实测锚点 |
|---|---|---|
| < 0.95 | **竖窗**：游戏画面被压成中间横带 | 竖渲染面 324×576 = 0.5625 |
| [0.95,1.45) 或 > 2.20 | **非 16:9**：拉伸 / 信箱黑边 | 16:9 = 1.778 |
| [1.45, 2.20] | **正常横向**（≈16:9 满屏） | main_wnd 含标题栏 1.664、render_wnd 1.778 |

- 提示文案写成用户能懂的话（2026-11-02 起为**警告，不阻断**）：「检测到模拟器窗口为竖屏
  （…），画面会有黑边，不影响任务执行；建议在 MuMu 设置中把实例分辨率改为 1280×720
  横屏后重启实例」；
- `render_wnd` 优先（比例最准），句柄失效退回 `main_wnd`；句柄随实例重启失效，
  每次检查重新查询不缓存；下限 1.45 是给 main_wnd 标题栏/侧边工具条留的余量；
- 实例未运行时直接报「MuMu 实例 N 未在运行（先启动实例再跑任务）」，已实测。

**接入点与判据分层（2026-11-02 产品决策，取代原「两层都过才放行」）**：

- **帧级 = 硬闸门（exit 2）**：尺寸非 1280×720、整帧全黑、非黑 bbox 覆盖率 < 0.88、
  bbox 宽高比偏离 16:9 > 8% —— 这些会让模板匹配/OCR 真的失准，必须中止。
  **三条帧判据阈值原样保留，没有放宽。**
- **窗口级 = 警告放行**：`render_wnd` 竖条 / 窗口比例非 16:9 / 句柄无效，只记录
  `window_warning` 并继续执行，在 `device_mode.preflight()` 返回值、`run_task` 的日志
  与最终摘要、`pretask_landscape.log` 里留痕，便于事后追溯。
- 理由：帧决定识别可靠性；窗口形状只影响观感与桌面截图取证。2026-11-02 实跑证明
  竖窗（`render_wnd` 324×576）下 adb 帧仍是正常 1280×720，免费礼包任务 22.1 s 成功。
- 落地：`tools/device_mode.py::preflight`（本地工具，仓外）与
  `scripts/pretask_landscape.py::host_window_warning`（生产 pretask，仓内）。

**2026-11-02 12:04 修正（推翻上面的根因判定）**：用户手动打开实例后实测仍是竖条——
`main_wnd` = **1030×619（1.664，横）**、`render_wnd` = **324×576（0.562，竖）**；
同时 `adb shell wm size` 报 `Physical size: 720x1280` / `Override size: 1280x720`。
即**安卓物理帧缓冲是竖屏 720×1280，自动化用 `wm size` 覆盖成 1280×720**，MuMu 渲染面
跟随物理方向 → 竖条；外层窗口是横的。`window_auto_rotate` 只锁窗口方向、管不到渲染面
比例，**不是根因**（此前"改 false 即修复"的结论不成立）。真正的修法是让**实例物理分辨率
本身为横屏**（`resolution_mode=tablet.2`(1280×720) 生效并重启实例），或彻底去掉 `wm size`
覆盖；两条都待验证，未执行。**推荐方案（2026-11-02，今天不执行）**：由用户在 MuMu 设置里
把该实例分辨率改为 **1280×720 横屏**，然后**手动重启实例**；自动化不自行改分辨率、
也不 launch 去验证。

### 切换机制（device_mode.py 实际实现）

- **仍是 `adb shell wm size` / `wm density`**，不是 MuMuManager 实例级修改。
- 之所以不再信箱化：实例原生就是 1280×720 横屏。**2026-11-02 起 `window_auto_rotate=false`**，
  窗口方向固定横向，`wm size 1280x720` 与窗口一致 → 真全屏；
  （历史上 true 时代：wm 切竖 + 窗口跟随转竖也曾真全屏，但引入了竖窗压条问题，已弃用。）
- 旧失败原因：窗口停在竖屏方向而 wm 已是横屏（或反之），方向不一致 → 信箱化/压扁。
- **依赖条件**：本机制成立的前提是 `window_auto_rotate=false`（窗口锁定横向）且实例原生
  分辨率为 1280×720。换机器/换实例时必须先用 `MuMuManager setting -v <idx> --all` 确认这两项，
  否则可能出现竖窗压条 —— 窗口级预检只作警告（`host_window_warning`），不阻断任务（帧级判据以文末 2026-11-03 口径为准）。

### 预检判定逻辑（device_mode.preflight / capture.check_letterbox，两者一致）

> **本节第 2/3 条已被 2026-11-03「判据口径（不要再变）」取代**：帧级只判「尺寸非 1280×720」与「整帧暗像素 > 95%」，并禁止用非黑包围盒宽高比推断方向或判失败。第 2/3 条仅作 11-02 及以前的历史排查参考。

对 screencap 帧依次判定，任一不满足即非零退出（exit 2）：

1. 尺寸必须恰为 **1280×720**；
2. 非黑区域包围盒的宽高比与 16:9 相对偏差 **≤ 8%**（内容没有被压扁/拉伸）；
3. 非黑包围盒覆盖率（bbox 面积 / 画面面积）**≥ 0.88**（内容没有被压成一条，即信箱化/压条）。

**fill（非黑像素亮度占比）只作为诊断信息记录，不参与判定、不退出。**
原因：游戏本身就有暗界面（加载页、登录页），用亮度当门槛会产生系统性误报——
2026-11-02 实测登录/加载页 fill 掉到 0.613 / 0.085，而画面本身是正常的满屏 16:9。
信箱化/压扁由 2/3 两条覆盖：信箱化时内容只出现在中间一条（bbox 覆盖率显著 < 0.88），
压扁时内容还在但宽高比偏离 16:9（见下方「回归验证」）。

### 实测基线（2026-11-01，10 张关键截图全部 PASS）

| 页面 | 填充率 | bbox(x,y,w,h) | bbox 占比 w/h |
|---|---|---|---|
| 主界面 | 0.9973 | (1,0,1278,720) | 0.998/1.000 |
| 邮件页 | 0.9964 | (1,0,1278,720) | 0.998/1.000 |
| 每日任务页 | 0.9554 | (1,0,1278,720) | 0.998/1.000 |
| 通行证任务页 | 0.9972 | (1,0,1278,720) | 0.998/1.000 |
| 补给站礼包页 | 0.9949 | (1,0,1278,720) | 0.998/1.000 |

（bbox 左缘恒有 1px 黑边，为 MuMu 渲染伪影，忽略；fill 列是历史诊断数据，
新判据里 fill 只记录不判定。）
- 另一实例 `<其它实例>`（127.0.0.1:<port>）**不属于本项目，禁止操作**。

### 判据回归验证（2026-11-02，合成帧 + 实机帧）

用 `preflight_once` 对合成 1280×720 帧回归：

| 场景 | 结果 | 判据 |
|---|---|---|
| 压扁成竖条（内容 1024×576 居中） | FAIL | 覆盖率 0.640 < 0.88（内容被压成一条） |
| 信箱化（内容 1280×500，上下黑边） | FAIL | 宽高比 2.560 偏离 16:9 |
| 正常满屏（内容 1278×720） | PASS | 覆盖率 0.998，宽高比 1.775 |
| 暗色登录页（满屏但亮度低） | PASS | fill 只记录不判定，覆盖率/宽高比正常 |
| 整帧全黑 | FAIL | 整帧全黑，未取到有效画面 |

实机帧（<实例> 横屏，fill=0.574 的暗场景）按新判据 `exit 0`。

## ADB 序列号的获取方式（不硬编码端口）

MuMu 每次重启实例都会重新分配 adb 端口（实测 <port> → <其它端口> → <port>，2026-11-02 两次），因此任何脚本都不应写死端口。
`scripts/pretask_landscape.py` 与 `tools/device_common.py` 按下列顺序解析，前一步成功就不再往下走：

1. 环境变量 `ADB_SERIAL`（多实例或临时排查时显式指定，最高优先级）；
2. `MuMuManager info -v <ADB_VM_INDEX>`（默认 `1`，即 <实例>）输出里的
   `adb_host_ip` + `adb_port`，拼成 `127.0.0.1:<port>`；
   实测该命令偶发返回精简 JSON（缺 `adb_port`），此时自动退回 `info -v all` 里
   对应 index 的条目（稳定含完整字段）；
3. `adb devices` 里第一个状态为 `device` 的序列号（仅兜底）。

### ADB 路径的获取方式（2026-11-18 修订）

v1.0.4 在**非默认安装目录**（如 `D:\YXCrossCore-12.0`，模拟器被改过名/换过盘）上定位不到 adb：
旧实现要求安装根下必须有 `nx_main\MuMuManager.exe` 才继续找 adb，且候选根按目录名
（`MuMu*`/`Netease*`）过滤，`SoftwarePath=...\shell\MuMuPlayer.exe` 又被归一到 `...\shell`
而不是安装根。任一条不满足就整链失败。

现行实现（`agent/mumu_locator.py`）按 MaaToolkit 的思路改成「先找锚点，再在锚点目录内按布局/深度搜」：

1. 显式入口：`ADB_PATH` / `MUMU_ADB`（adb.exe 完整路径）、`MUMU_HOME`/`MUMU_ROOT`（安装根目录）；
2. 实例配置：`AdbDevice.AdbPath`、`AdbDevice.Name`（`<serial>-<adb 路径>`）、`SoftwarePath`
   （`shell\MuMuPlayer.exe`、`nx_main\MuMuManager.exe`、`nx_device\<ver>\shell\MuMuNxDevice.exe`
   都归一到安装根；取最外层命中项）；
3. 运行中的模拟器进程：`MuMuPlayer.exe` / `MuMuNxDevice.exe` / `MuMuManager.exe` 的 exe 路径；
4. 注册表：卸载项（`DisplayName` 命中 mumu/网易模拟器**或**路径本身带真实布局）、
   `App Paths`、`Software\Netease`；
5. 布局扫描：各盘符一级目录 + `Program Files*` 子目录（不依赖目录名，只认布局标记）；
6. 外部 platform-tools：`ANDROID_HOME` / `ANDROID_SDK_ROOT` / `%LOCALAPPDATA%\Android\Sdk`；
7. 最后才用 PATH 里的 `adb`（仍是绝对路径）。

布局候选（`shell`、`nx_main`、`nx_device\*\shell`、安装根、`platform-tools`、`tools` 等）与
目录名无关；锚点目录内再按深度 ≤4、文件数 ≤20000 做有界搜索（跳过 `vms`/缓存/日志）。

**adb 定位失败时不再中止任务链**：`automation_start_mumu` 与「设备横屏预检」只记警告并跳过，
退出码 0；日志会列出已检查的位置，并直接给出「Adb路径」/`MUMU_ADB`/`MUMU_HOME` 的填法。
只有用户显式跑 `pretask_landscape.py --check` 时才以非零码报告（供排查）。
**不会**回落到裸 `adb` 名称，也不会擅自替换成其他版本的 adb（避免把定位问题变成版本不匹配）。

回归用例：`tools/test_mumu_locator.py`（覆盖 adb 在 `nx_main` 并列目录、外部 platform-tools、
只有模拟器主体 exe 无 adb、`MUMU_HOME`/`MUMU_ADB` 显式入口、软跳过退出码）。

手工查询当前端口：

```powershell
& "D:\Program Files\Netease\MuMu\nx_main\MuMuManager.exe" info -v 1 | Select-String "adb_port"
```

## 设备身份与壳指纹形状（2026-11-09，P-094）

**身份认什么**：只认「装了 `com.megagame.crosscore.bilibili`」+ `android_id=<android_id>`
（目标实例 <实例>）。端口/序列号只是**连接地址**，MuMu 重启会重分端口（<port> → <其它端口> → <port>），
`is_main` 也会变化，二者都不能当身份。16384 那台只有 `com.bilibili.azurlane`、
`android_id=<其它设备 android_id>`，无论其游戏是否在运行都据此排除。

**壳指纹形状三要素**（`scripts/shell_device_binding.py`、`agent/ensure_mumu.py` 写 `AdbDevice` 时必须一致）：

| 字段 | 必须值 | 原因 |
|---|---|---|
| `Name` | `<serial>-<adb 完整路径>`（正斜杠），如 `127.0.0.1:<port>-D:/Program Files/Netease/MuMu/nx_device/12.0/shell/adb.exe` | 与 `MaaToolkit.AdbDevice.Find()` 枚举名逐字一致 |
| `AdbPath` | `"adb"` | 壳在 `TaskQueueViewModel` 中用 `AdbPath != "adb"` 判定「需要强制重新检测」，会绕过指纹分支 |
| `Config` | `"{}"` | 带 `extras.mumu.index` 时枚举侧 `Index=-1`，与保存侧 index 不等 |

配套键：`RememberAdb=true`、`UseFingerprintMatching=true`；不保留 `InfoHandle`。
这样 `MatchesFingerprint` 稳定得到 Name+Address+Port = 3/3，**不依赖 `MuMuManager` 的实例号**。

**为什么必须这样**：`MuMuManager info -v all` 有假阴性——两台运行中实例都报
`is_android_started=false`（`player_state=start_finished`）。此时若保存的是
`Name=MuMu（实例 1）|Index=1`，枚举侧 `Index=-1`，可比字段只剩 Address+Port=2 < 3 →
「按指纹匹配到的设备数量：0」→ 壳兜底按 adb 顺序取 `devices[0]`（本次即 16384）。

**注意（壳会回写）**：壳连接成功后把自己的枚举形状整份写回 `AdbDevice`（实测 21:59:23 变回
`Name=MuMu（实例 1）` + 完整 `AdbPath`）。因此壳必须经 `boot_shell.ps1` 启动（先跑 binder 重写形状），
**不得直接 `Start-Process MFAAvalonia.exe`**；下方「已知限制」中
「持久化的 `AdbDevice` 不会被 autostart 复用」的旧结论已被本节取代。

**0 台 / ≥2 台**：binder 与 ensure_mumu 一律退出码 3 并打印候选与查包结果，
**不允许按 adb 顺序或实例编号挑一台**。只有显式 `AUTO_LAUNCH=1` 且存在明确已知实例号时，
才允许启动该明确实例一次后重新按 `android_id` 解析；仍不唯一即停。

## 设备门禁：唯一才放行（2026-11-22，P-132 固化）

> 本条是壳侧「能不能起跑」的唯一判据。证据与实现细节见 [`docs/问题登记-已修复.md`](问题登记-已修复.md) P-132；台账未关闭项见 [`docs/问题登记.md`](问题登记.md)。

1. **唯一才放行**：本次要连的目标必须出现在**最近一次真实 `adb devices` 扫描结果**里，且按指纹/序列号判定**唯一命中**。0 台、≥2 台、目标离线一律拒绝启动，**不提供「手选一台」旁路**。
2. **未保存目标时不得猜身份**：扫描结果恰好 1 台才允许自动选中；≥2 台必须由人先选目标（旧实现「按列表顺序取第一台」已删除）。
3. **扫描证据有保鲜期**：超过 120 秒的扫描结果不再算「在线证据」，判定前先重扫一次；重扫仍不中即拒绝。
4. **离线快照不是设备**：保存的目标、离线对象只用于下次匹配，**绝不发布成「本次可跑」的设备**；门禁放行后当前目标改为扫描结果里的那一台。
5. **拦截点唯一**：手动启动、全局启动、命令行自启都经 `TaskQueueViewModel.StartTask()` → `Processor.Start()` 前的同一处门禁；`StartupSoftware` 前置任务把判定推迟到 `MaaProcessor` 的 W9 兜底，仍未确认就 throw → 红字 + 中止队列（硬失败，不是跳过）。
6. **退出码**：headless（`-q` / `--autostart`）被门禁拒绝时进程以 **退出码 3** 结束（`AppRuntime.RequestedExitCode`）；GUI 只拒绝起跑，不退出进程。
7. **端口/序列号仍不写死**：门禁只判「在线 / 唯一」，身份来源仍按本文「ADB 序列号的获取方式」与 §实例身份判据；端口只能取自运行时解析结果。
8. **配置读坏 ≠ 没配置目标**（P-149，2026-11-22）：实例配置里 `AdbDevice` 反序列化失败时必须**硬失败**（headless 退出码 3、GUI 拒绝起跑），不得退化成「用户没保存过目标」再走「扫描恰好 1 台自动选中」。判据：`ConfigReadStatus.Corrupt`；日志必须出现「设备配置存在但无法解析（键=AdbDevice），为防连错目标已拒绝启动」。UInt64 标志位越界（历史脏值 `18446744073709552000`）按 `All` 处理并告警，保住 `AdbSerial` 身份，不许整条 `AdbDevice` 读坏。
9. **本节描述的是「已构建且单测覆盖」的源码行为**：改动顺序固定为 先改代码 → `dotnet test`（当前基线 76 例）→ 回来更新本节；二进制部署状态见下方「部署与实测进度」。

**部署与实测进度（2026-11-22）**：壳二进制已重建——`dotnet build MFAAvalonia/MFAAvalonia.csproj` exit 0、`dotnet test MFAAvalonia.Core.Tests` 76/76 通过（P-149 后基线 54→76）、`dotnet publish MFAAvalonia.Desktop -c Release -r win-x64` exit 0（产物 `MaaCrossCoreX.exe` 285,696 B）。退出码 3 已实测：受控布局 `D:/Trae-CN/MAA/.tmp/shell-build-p131p132/run4`（`AdbPath` 指向不存在的 `no-such-adb/adb.exe`、`AdbSerial=127.0.0.1:1`、`UseFingerprintMatching=false`）跑 `MaaCrossCoreX.exe --autostart --quit-after-run` 得 **exit 3**（子代理两次 8.4s / 15.6s；我本人复跑 12.39s），末行「命令行自启结束：退出码=3」，日志与 stdout 中 `16416`/`16384`/`adb connect` 计数均为 0；`--identify`、`--help`、`--identify --autostart` 均 exit 0。仍未验证：门禁通过→跑完任务→exit 0 的正例（需在线设备）、120s 重扫时序、StartupSoftware 推迟路径、GUI 下 `--autostart` 无 `--quit-after-run` 不关进程（仅代码路径确认）。

## 已知限制：多实例场景下无法锁定 adb 序列号

- **现状**：MFA 壳的 `RefreshDevices` 走通用的设备发现（`find_emulators`，依赖进程 PATH
  里的 adb），选中**第一个**在线设备；实例文件里持久化的 `AdbDevice` 不会被 autostart
  复用。壳也没有把「自己选中的设备」传给 pretask 的机制，pretask 只能独立解析序列号。
- **后果**：同一台机器上开着多个 MuMu 实例（本项目 <实例> + 其他项目实例）时，壳选中的设备
  与 pretask 解析到的设备可能不是同一台；此时必须靠**外部过滤**对齐：启动壳前把目标实例的
  adb 放进 PATH 首位，并设置 `ADB_SERIAL`（以及需要时的 `ADB_VM_INDEX`）。
  实测可行做法：`$env:PATH = "<adhoc adb 目录>;$env:PATH"`、`$env:ADB_SERIAL="127.0.0.1:<port>"`（端口以当时 `MuMuManager info -v 1` 实测为准，本例为当前值）。
- **生产单实例不受影响**：用户机器上只有一个 <实例> 实例时，壳选首个设备 = pretask 解析到的
  设备，无需任何外部过滤。
- **不要在脚本里"猜"第二个设备**：`adb devices` 列表里还有别的项目实例（如 <其它实例>），
  按序号取设备会误操作别人的实例。

## 已知问题（未解决）：MuMu 窗口进程崩溃 `0xc0000409 @0xa4ace`（2026-11-02）

**现象**：`MuMuManager control -v 1 launch` 返回 `errcode 0`，但实例起不来——窗口进程
`MuMuNxDevice.exe`（`nx_device/12.0/shell/`）在启动后约 **3 秒**崩溃退出，
`info -v 1` 回到 `is_process_started=false / is_android_started=false`，adb 列表随之清空。
偶发有"起来但约 1 分钟内再死"的软性版本（11:10:57 → 11:11:13 android started → 随后消失）。

**崩溃签名（每次完全一致，Windows 应用日志 Application Error 1000）**：

- 出错应用程序：`MuMuNxDevice.exe`（`D:\Program Files\Netease\MuMu\nx_device\12.0\shell\`）
- 出错模块：`ucrtbase.dll` 10.0.26100.5074
- 异常代码：**`0xc0000409`**（FAST_FAIL，栈缓冲溢出/abort 类）
- 错误偏移：**恒定 `0x00000000000a4ace`**
- 近 7 天累计 **22 次**（11-01 23 时 1 次、11-02 09 时 8 次、10 时 5 次、11 时 5 次、
  A/B 期间再 3 次）。今天 A/B 三次崩溃时刻：11:19:35 / 11:23:04 / 11:26:33，
  各自对应 launch 后 3 秒。

**已排除的因素**：

- 显示驱动 TDR（System 日志 4101/4102/41）：近 4 小时 **0 条**，不是驱动重置；
- 宿主内存：启动前可用 6.1 GB，崩溃后仍在 4.9–6.2 GB，远高于 OOM 阈值；
- `window_auto_rotate`：**A/B 已证伪**（见下表），不是根因。

**A/B 实验（2026-11-02，`window_auto_rotate` 对照，每轮观察 180 秒）**：

| 轮次 | `window_auto_rotate` | launch | 结果 |
|---|---|---|---|
| R1 | false | 11:10:57 | 11:11:13 android started（15s），约 1 分钟内崩溃 |
| R2 | false | 11:12:37 | 11:12:40 崩溃（+3s），90s 内未起来 |
| A1 | true | 11:19:32 | 11:19:35 崩溃（+3s），未起来 |
| A2 | true | 11:23:01 | 11:23:04 崩溃（+3s），未起来 |
| A3 | true | 11:26:30 | 11:26:33 崩溃（+3s），未起来 |

**结论：与 `window_auto_rotate` 无关**（true/false 都崩），且崩溃从 11-01 23:00 起、
今早 09 时段已密集出现（早于 10:35 的配置写盘）。A/B 结束后 `window_auto_rotate` 已恢复为 `false`。

**与 launch 方式的关联（2026-11-02 12:00 追加，修正"MuMu 本体崩溃"的初步判断）**：

- 用 Application Error 里的「出错应用程序开始时间」换算每次崩溃进程的存活时长：
  **21/22 次存活仅 2–4 秒**（唯一例外 10:24:00 那次存活 2229 秒 = 37 分钟）。
  即每次崩溃都紧接一次**新进程创建**，与一次 launch 尝试一一对应；
  本会话可核对的时间点（11:07:16/11:07:42/11:08:41/11:09:56、11:12:40、11:19:35、
  11:23:04、11:26:33）全部落在我们的 `MuMuManager control -v 1 launch` 之后。
- **用户手动打开**（11:53:50 起）同一实例：`MuMuNxDevice.exe` 存活 **400 秒以上**，
  `is_process_started=true`、`player_state=start_finished`、adb `127.0.0.1:<port> device`、
  游戏 Activity（`com.megagame.crosscore.bilibili/MJUnityActivity`）在前台，无崩溃。
- 差异分析：我们的 launch **全部发生在上一轮崩溃后的残留 VM/半退出状态下，且多为
  30–60 秒内连续重试**（09:01–09:08 六次、11:07–11:09 四次、11:19–11:26 三次）；
  手动打开是干净的单次操作。最可疑的是「残留 VM + 短间隔重复 launch」竞态，
  但 11:10:57 那次在类似残留状态下却成功起来（15 秒 Android started、活约 1 分钟），
  **机制尚未确证**——既不能断言"launch 本身必崩"，也不能断言"MuMu 本体必崩"。
- 另有 1 次例外（10:24:00 崩溃、进程已存活 37 分钟）说明还存在「长期运行中被杀」的
  第二种模式，与 launch 无关。

**22 次崩溃的进程存活时长（按崩溃时刻倒序；存活 = 崩溃时刻 − 进程创建时刻，
FILETIME 为 UTC，已加 +08:00 换算）**：

| 崩溃时刻 | 进程存活 | 与我们的 launch 关系 |
|---|---|---|
| 11-02 11:26:33 | 2 s | A/B R3，launch 11:26:30 后 3 s（有记录） |
| 11-02 11:23:04 | 2 s | A/B A2，launch 11:23:01 后 3 s（有记录） |
| 11-02 11:19:35 | 2 s | A/B A1，launch 11:19:32 后 3 s（有记录） |
| 11-02 11:12:40 | 3 s | A/B R2，launch 11:12:37 后 3 s（有记录） |
| 11-02 11:09:56 | 4 s | 本会话连续 launch（有记录） |
| 11-02 11:08:41 | 2 s | 本会话连续 launch（有记录） |
| 11-02 11:07:42 | 2 s | 本会话连续 launch（有记录） |
| 11-02 11:07:16 | 2 s | 本会话连续 launch（有记录） |
| 11-02 10:51:44 | 2 s | 同一「启动 2–4 秒即崩」模式（未留存命令时间戳，推断） |
| 11-02 10:47:00 | 2 s | 同上（推断） |
| 11-02 10:43:06 | 4 s | 同上（推断） |
| 11-02 10:35:37 | 3 s | 同上（推断） |
| 11-02 10:24:00 | **2229 s** | 例外：存活 37 分钟后被 `Qt5Core.dll @0x20588` 击杀 |
| 11-02 09:44:46 | 2 s | 09 时段批量自动化连续 launch（有记录） |
| 11-02 09:40:06 | 3 s | 同上（有记录） |
| 11-02 09:08:48 | 3 s | 09:01–09:08 六连 launch（有记录） |
| 11-02 09:07:05 | 2 s | 同上（有记录） |
| 11-02 09:06:12 | 3 s | 同上（有记录） |
| 11-02 09:05:08 | 2 s | 同上（有记录） |
| 11-02 09:04:10 | 3 s | 同上（有记录） |
| 11-02 09:01:56 | 2 s | 同上（有记录） |
| 11-01 23:24:50 | 4 s | 同一模式（未留存记录，推断） |

统计：**21/22 次进程只存活 2–4 秒**（崩溃紧接一次新进程创建）；唯一例外存活 2229 秒。

**新默认策略：只连接、不启动（2026-11-02 决定）**：

- 自动化**不再自己 launch 实例**；检测到 `is_process_started=false` 时直接给出用户可读
  提示（"请先手动打开 MuMu 里的 <实例> 实例"），由用户手动打开。
- 落地位置：`agent/ensure_mumu.py`
  - `runtime_settings()` 默认 `auto_start=False`，**只有环境变量 `AUTO_LAUNCH=1`**
    （且实例配置「模拟器自动启动」未设为关闭）才允许尝试；
  - 未运行时写日志「请先手动打开 MuMu 中的「<实例>」实例…」并返回非零，
    MFA 侧表现为 pretask 失败（明确原因，不静默重试）；
  - `launch_blockers()` 前置检查：`is_process_started`/`is_android_started` 均为 false、
    无残留 `MuMuVMMHeadless.exe` 进程、目标 adb 端口未被监听；任一不满足即**不 launch**；
  - launch 调用本身只有一次，失败直接返回，**没有短间隔重试**。
- `is_android_started` 有**假阴性**（手动打开的实例报 false，但 `boot_completed=1`、
  游戏在前台），不可单独用它判定"没起来"；`ensure_android()` 已接受
  `player_state=start_finished` 提前交给 ADB 实测，不再空等 150 秒。
- 渲染实验记录：`renderer_mode` `vk→dx` 已于 11:57 中断（未得出结论、期间无新增崩溃），
  已回滚为 `vk`，112 键与 baseline 完全一致；**不作为任何结论依据**。

**影响（未解决期间）**：

- 窗口形状**仍未修复**：用户手动打开后实测 `render_wnd` = 324×576（竖，比例 0.562），
  详见「窗口级预检」一节的 12:04 修正；根因是安卓物理分辨率 720×1280 叠加 `wm size` 横屏覆盖。
  但自 2026-11-02 判据分层后**不再阻塞任务**（只告警）。
- **短任务已验证可跑**：2026-11-02 竖窗（324×576）下用「只连接」方式跑 `每日免费礼包`，
  22.1 s 成功、10 个节点全部 completed（命中 `礼包_已领取`，走「今日已领」合法短路径），
  结束时回到主界面；说明窗口竖条**没有让识别变差**（adb 帧仍为 1280×720）。
- 竞技场复验、关闭结算等仍**未复验**（不是被窗口阻断，是还没跑）。
- **不得在崩溃后用 adb 仍在线当"可跑任务"依据**（实测崩溃后 Android 侧曾短暂
  `boot_completed=1`、adb 可连，但窗口进程已死，不可靠）。

**待决方案（需人工决定，勿擅自执行）**：

| 方案 | 做法 | 风险 |
|---|---|---|
| 换渲染后端 | `renderer_mode` `vk→dx`（**实例级键**，非全局） | 2026-11-02 试到一半经指令叫停，期间无新增崩溃；已回滚 `vk`；结论未定 |
| 克隆实例 | `MuMuManager clone -v 1` 新实例跑自动化，规避当前 shell 配置损坏 | 占额外磁盘（~18 GB）；需重新绑定 adb/序列号；游戏数据随克隆 |
| 官方诊断 | `MuMuManager log` / 客户端「问题诊断」导出崩溃日志交官方 | 只是取证，不解决；且需用户配合上报 |
| 不重装/不升降 | — | 明确禁止项，除非用户另行批准 |

## 运行前提与已知环境限制（2026-11-02）

- **宿主内存**：可用内存过低（实测约 0.6 GB）时 OpenCV 初始化 OOM，Python 进程
  exit **-1073740791**（0xC0000417）崩溃；内存恢复后自愈，无需改代码。跑任务前确认宿主内存充裕。
- **PowerShell 传中文参数会被编码破坏**（2026-11-02 实测）：在 PS 命令行里直接给
  Python 脚本传中文 argv（如 `--entry 启动游戏`），受系统 ANSI 代码页（GBK）影响，
  argv 到达进程时可能已乱码，节点名匹配失败。规避：中文参数一律走**环境变量**
  （Python 端 `os.environ` 读取）或改用**不含中文的 ID**，或用 `sandbox\run_*_once.py`
  这类在文件内构造 `sys.argv` 的 wrapper（源码 UTF-8，不受代码页影响）。
- **禁止用 `svc wifi disable` / `svc data disable` 做断网注入**（2026-11-02 实测）：
  这两条命令会把 MuMu Android 子系统直接弄宕（`is_android_started=false`），adb 随之断连，
  `kill-server`/`connect` 无法恢复；只能 `MuMuManager control -v 1 shutdown` + `launch`
  重启实例（且重启后 adb 端口再次漂移）。断网期间设置会持久化（重启后 `wifi_on=0`），
  需手动 `svc wifi enable` 恢复。失败注入请改用 pipeline_override（改包名 / 改成功闸门口径）。

## 物理分辨率根治：720×1280 竖 → 1280×720 横（2026-11-02，待用户手动重启生效）

**合法取值（`MuMuManager setting -v 1 --key resolution_mode --info` 实测）**：
`option_values = ["tablet", "phone", "widescreen", "custom"]`，取值格式为 `$mode$.$index$`
（desc 示例 `tablet.1`）。实例 112 键里各档位定义：

| 取值 | 分辨率 / DPI |
|---|---|
| `tablet.0` | 1920×1080 @280 |
| `tablet.1` | 1600×900 @240 |
| **`tablet.2`（当前值）** | **1280×720 @240** |
| `tablet.3` | 960×540 @220 |
| `phone.0` | 1080×1920 @480 |
| `phone.1` | 900×1600 @320 |
| `phone.2` | 720×1280 @320 |
| `phone.3` | 540×960 @240 |
| `widescreen.0` | 3440×1440 @480 |
| `widescreen.1` | 2560×1080 @360 |
| `widescreen.2` | 1920×864 @240 |
| `widescreen.3` | 1680×720 @240 |
| `custom` | 1280×720 @240（`resolution_width/height/dpi` 单独可写，范围 380–4096） |

**1280×720 横屏对应 `tablet.2`**（依据：上表档位定义 + `resolution_width=1280 / height=720 / dpi=240`），
不是猜的。

**根因（实测证据链）**：

- 配置文件其实已经是横屏：`shell_config.json` 的 `renderer.resolution = 1280×720@240`、
  `customer_config.json` 的 `setting.resolution.current = 1280:720:240`、
  `resolution_mode = tablet.2`，112 键里也是 1280/720/240。
- 但 `adb shell wm size` 报 **`Physical size: 720x1280` / `Override size: 1280x720`**：
  实例 11:53 启动时是竖屏形态（配置 11:59 才改成 tablet.2），改档位只对运行中的 Android
  生效为 `wm size` 覆盖，**物理分辨率仍是 720×1280**。
- MuMu 外壳按物理（竖）尺寸算窗口 → `GetWindowRect(render_wnd)` = **323×575（比例 0.5617，竖条）**；
  adb 帧因 wm 覆盖仍是 1280×720，所以识别不坏、但窗口竖条。

**正确做法（根治，不再用 wm size 强压）**：

1. 确认 `resolution_mode = tablet.2`（1280×720@240）落到 `shell_config.json` /
   `customer_config.json`——当前已满足，除该键外 111 键与 baseline 零差异。
2. **完整重启实例**（用户在 MuMu 界面关闭再打开，或 `MuMuManager control -v 1 stop` 后手动打开）；
   **不要**自动 launch。重启后引导阶段才按 1280×720 设置物理分辨率。
3. 重启后执行 `adb -s 127.0.0.1:<port> shell wm size`：
   - 期望只有 `Physical size: 1280x720`，**没有 Override 行**；
   - 若仍有 `Override size: 1280x720`，执行 `adb shell wm size reset` 移除覆盖，让画面自然满屏。
4. 再用 `GetWindowRect` 量 `render_wnd`，宽高比应接近 **1.7778（16:9）**；
   MuMu 日志里的期望窗口是 1024×576（`ShellWindow::calResolution` 实测值）。
5. 之后所有自动化脚本**不得再调用 `wm size`**（本仓 `sandbox/run_arena_once.py` 的 `set_mode`
   已加 `ARENA_SKIP_SET_MODE=1` 跳过；根治后应永久移除该步骤）。

**本轮状态（2026-11-02 13:22–13:30）**：

- 备份：`apps/crosscore-auto/sandbox/backup/<实例>-20261102-132241-resolution/`
  （`shell_config.json` SHA256 `869A5648…257C16D3`、
  `customer_config.json` `3572225E…47954620`、
  `vm_config.json` `8FEC0D8E…0C0C5B8B`、`setting_all-baseline.json` `A9083A62…EDFC187`；
  上一版 `<实例>-*-` 备份保留）。
- 运行状态下**未写入**：安全策略拒绝持久改实例设置（且目标值已在配置中，写入无意义）；
  回读 112 键与 baseline **零差异**，`resolution_mode=tablet.2` 已成立。
- **未 launch、未 stop、未动 `renderer_mode`（仍 vk）**；**待用户手动重启实例**后按上面第 3–5 步复验。
- 残留风险：若重启后 `wm size` 的 Physical 仍是 720×1280，说明物理分辨率固化在 guest 数据，
  只能改走 MuMu 客户端图形界面的分辨率切换（触发重配），**不可再用 `wm size` 硬压**。

### 2026-11-02 15:42 复验结论：MuMuManager CLI 无法改变物理分辨率，orientation 旋转是关键

**实验步骤**：shutdown → 等 30s → launch → 等 60s → restart → 等 65s → `wm size reset` → `wm size 1280x720`

**核心数据链**：

| 指标 | 改前（15:42 启动前） | shutdown+launch 后 | restart 后 | wm size reset 后 | wm size 1280x720 后 |
|------|---|---|---|---|---|
| render_wnd size | 246×439 **0.5604 竖条** | 246×439 0.5604 | 246×439 0.5604 | 246×439 0.5604 | **1544×869 1.7768 16:9 ✓** |
| main_wnd size | 773×482 1.60 横窗 | 159×27 (最小化) | 497×914 0.54 竖窗 | 497×914 0.54 竖窗 | **1550×974 1.59 横窗 ✓** |
| dumpsys orientation | 0 | 0 | 0 | 0 | **3 ✓** |
| dumpsys deviceWidth×Height | 720×1280 | 720×1280 | 720×1280 | 720×1280 | **1280×720 ✓** |
| wm size Physical | 720x1280 | 720x1280 | 720x1280 | 720x1280 | 720x1280 |
| wm size Override | 1280x720 | 1280x720 | 1280x720 | （清掉了） | 1280x720 |
| resolution_mode | tablet.2 | tablet.2 | tablet.2 | tablet.2 | tablet.2 |
| window_auto_rotate | false | false | false | false | false |

**关键发现**：

1. **MuMuManager CLI 改配置 + shutdown/launch/restart 均无法改变 guest 系统的物理 framebuffer**。
   `resolution_mode=tablet.2`、`resolution_width=1280`、`resolution_height=720` 全对，但
   每次重启后 `wm size Physical` 仍是 720x1280。**这个 VM 实例创建时物理分辨率固化为
   720×1280 竖屏，CLI 级别的任何操作都不能改变它。**

2. **但 `adb shell wm size 1280x720` 会触发 `dumpsys display` 的 orientation 从 0 → 3
   （270° 旋转）**，让 guest 系统按横屏方向组织渲染面。orientation=3 时 render_wnd
   变成完美的 16:9 横屏（1.7768 ≈ 1.7778），main_wnd 也恢复横窗形状。

3. **`wm size Override` 不是独立因素**——reset 后再设 Override 时，Android 会自动选择
   使 `deviceWidth >= deviceHeight` 的 orientation 值（3 表示"横屏优先"）。

4. **`adb exec-out screencap -p` 返回的是物理 framebuffer 原始内容（720×1280）**，
   不跟随 orientation 旋转。需手动 `Image.rotate(270, expand=True)` 才能得到 1280×720
   满屏画面（bbox coverage=1.0，ratio=1.7778）。

**对自动化脚本的影响**：

- `scripts/pretask_landscape.py` 里的 `wm size 1280x720` 不仅是设置 Override，
  更重要的是**触发 orientation 从 0 → 3**，让 render_wnd 变成横屏。之前以为它只是
  硬压画面，现在确认它同时修正了渲染面方向。
- 实例重启后 orientation 会回到 0，每次启动后都需要执行 `wm size 1280x720`。
- `wm size reset` 会清掉 Override 但 orientation 也会回到 0，两者必须配对使用：
  先 reset 再设正确值。

**根治方向（未实施）**：

- 通过 MuMu 客户端 GUI 打开 <实例> 实例设置 → 分辨率 → 改为 1280×720 横屏 → 保存。
  GUI 操作可能触发 VM 硬件重配（删除旧 framebuffer 配置、重建），而 CLI 不会。
  若成功，物理分辨率将变为 1280×720，orientation 默认就是 0（横屏），
  届时 `wm size 1280x720` 可能不再触发 orientation 变化。
- 备份：`apps/crosscore-auto/sandbox/backup/<实例>-20261102-154251-before-reset/`

### 2026-11-02 溯源结论：物理 720×1280 不在任何可编辑配置文件里

**排查范围**（全部只读，未启动实例）：`vms/MuMuPlayer-12.0-1/` 全目录、
system.vdi（只读系统镜像）、data.vdi（可写数据分区）、MuMu 安装目录模板。

**排除的真源**：

| 文件 | 分辨率配置 | 结论 |
|------|-----------|------|
| `configs/shell_config.json` | renderer.resolution = 1280×720@240 | 正确，非真源 |
| `configs/customer_config.json` | resolution.mode.tablet = 1280:720:240，current = 1280:720:240 | 正确，非真源 |
| `configs/vm_config.json` | 无分辨率字段 | 非真源 |
| `MuMuPlayer-12.0-1.nemu`（VBox XML） | `<Hardware>` 节无 `<Display>` 子节 | 非真源 |
| `system.vdi` build.prop | `ro.sf.lcd_density=240`，无 width/height | 非真源 |
| `data.vdi` persistent_properties | `persist.sys.sf.native_mode` 无值（未持久化） | 非真源 |
| `data.raw` / `header_info.bin` | 720 命中均为递增序列或内存映射表 | 非真源 |

**关键证据**：

1. **MuMuManager.exe 硬编码分辨率预设表**：`1600:900:240`、`1280:720:240`、
   `900:1600:320`、`720:1280:320`、`1680:720:240`。<实例> 配置走 `tablet.2=1280:720:240`，
   但物理帧却是 `720:1280:320`（竖屏预设）。
2. **VaddressDevice.dll 是 MuMu 自研虚拟显示驱动**（`.nemu` 里注册为 PCIDeviceNo=9），
   不走标准 VirtualBox Display 配置。物理分辨率由它在运行时决定。
3. **data.vdi 里 system_server 崩溃日志**：`DisplayDeviceConfig: requesting nits when no mapping exists`、
   `HWC returned no active mode`——VaddressDevice 的 HWC 没有提供正确的显示模式。
4. **data.vdi 应用统计上报**：`deviceResolution=720x1280`、`__screen_size=360x640`、
   `__screen_dpi=320`——guest 实际报告的是竖屏。

**最可能的真源**（证据强度：高）：

MuMuManager 启动实例时应将 `customer_config.json` 的分辨率（1280:720:240）通过 IPC 传给
VaddressDevice.dll。对 <实例> 实例该传递失效，VaddressDevice 回退到默认值 720×1280（对应
`720:1280:320` 预设）。回退值不在任何持久化文件里，是 VaddressDevice 的运行时默认行为。

**定点修改方案**（未实施，等用户批准）：

- **方案 A（零文件修改，推荐）**：MuMu GUI 里对 <实例> 实例切换一次分辨率
  （phone → tablet 1280×720），触发 MuMuManager 重新生成并传递 VaddressDevice 配置。
  风险极低，GUI 操作可随时回退。
- **方案 B（运行时临时，已验证）**：启动后 `adb shell wm size 1280x720` 触发
  orientation 0→3，窗口变横屏。不持久化，每次启动需重执行。
- **方案 C（需启动验证）**：`getprop | grep -i sf` + `dumpsys SurfaceFlinger` 确认
  SurfaceFlinger 收到的显示模式，定位 VaddressDevice 回退原因。

### 2026-11-02 18:13 根治结论：`rotation_setting.mode` 不控制跟随，`wm size reset` 才是正解

**背景**：此前尝试把 `rotation_setting.mode` 从 `auto` 改 `force`，期望 host 忽略
guest 的 `rotate_display`。实测 **auto 和 force 都跟随 guest**——游戏 Activity
（`com.megagame.crosscore.bilibili/MJUnityActivity`）锁竖屏，guest 永远上报
`rotate_display 0 0`，host 必然 `setCanvas rotation 0 portrait`。`rotation_setting.mode`
不是"跟随/不跟随"开关，改它无用（已回滚为 force 但无效果，配置层面不影响）。

**试过的无效手段**（均有证据，勿再尝试）：

| 手段 | 结果 |
|------|------|
| `settings put system user_rotation 1/3` | 游戏 Activity 方向锁压过 settings，`mCurrentOrientation` 恒为 0 |
| `cmd window user-rotation lock 1` | **直接把 guest 搞崩**（实例退出），同路径的 `wm user-rotation lock` 也禁 |
| `rotation_setting.mode=force` | host 仍跟随 `rotate_display 0 0`，render_wnd 仍 9:16 竖条 |

**正解：`wm size` 竖→横切换 + `reset`**

```
adb shell wm size 720x1280      # 先切回物理竖屏（清掉横屏 Override 的副作用）
sleep 3
adb shell wm size 1280x720      # 再设横屏 Override，触发 guest 重新上报方向
sleep 5
adb shell wm size reset         # 清掉 Override，让 guest 以面板旋转(orientation=1)呈现 1280x720
```

**实测数据链（18:08 启动的实例，force 模式）**：

| 阶段 | wm size Override | mCurrentOrientation | render_wnd (W×H / ratio) |
|------|------------------|---------------------|---------------------------|
| 启动后（Override 1280×720） | 1280x720 | 0 | 523×931 / **0.5618 竖** |
| `wm size 720x1280` 后 | （无） | 1 | — |
| `wm size 1280x720` 后 | 1280x720 | 0 | 523×931 / 0.5618 竖 |
| **`wm size reset` 后** | **（无）** | **1** | **1544×869 / 1.7768 ≈16:9 ✓** |

**shell.log 佐证**：
```
18:12:42  rotate_display value 0 90   ← 切换触发 guest 上报横屏
18:12:42  setCanvas rotation 90 landscape
18:12:46  rotate_display value 0 0    ← 游戏又锁回竖屏
18:13:30  rotate_display value 0 90   ← reset 后 guest 稳定横屏，再无 0 0
18:13:30  resizeCanvas w 1930 h 1086 rotation 90
```

**原理**：物理面板是 720×1280（竖），`wm size reset` 后无 Override，Android 以
`orientation=1`（面板旋转 90°）呈现逻辑 1280×720 横屏；游戏拿到的是横屏 logicalFrame，
不再触发竖屏方向锁，guest 持续上报 `rotate_display 0 90`，host 渲染面保持 16:9。

**持久性**：`wm size reset` 是运行时操作，**重启后失效**。MuMu 启动时会按
`customer_config.json` 的 `resolution.current=1280:720:240` 重新施加 Override，
guest 回到 orientation=0（竖屏）。因此**每次实例启动后都需要重跑 `wm size` 切换序列**。

**对 pretask 的影响（已落地）**：`scripts/pretask_landscape.py` 新增
`ensure_landscape_orientation()`，连上设备后检测 `mCurrentOrientation`，
竖屏时执行三步切换（`720x1280` → `1280x720` → `reset`），失败只告警不阻断。
旧的 `set_mode(1280x720)`（只设 Override，触发竖屏）已替换。

**待验证问题（未重启实例，暂不验证）**：
重启实例后，只执行一次 `wm size 1280x720`（不做"先竖再横"那两步）是否也能变横？
还是必须"720x1280 → 1280x720 → reset"三步？此结论决定 pretask 脚本写几行。
当前脚本按三步实现（保守），验证后可简化。

## 真机使用协议（2026-11-02 起，排他调度）

设备由用户统一分配，自动化不得自行占用。

**硬规则**：

1. **任何实机操作前必须先申请**：adb 连接、截图、跑任务、改实例设置、读窗口、force-stop
   都算实机操作。申请时说明：要做什么、预计占用多久、需要消耗什么（模拟次数/体力）、
   预期结束状态。
2. **未获准不得触碰设备**，包括「先 `adb devices` 看一眼」这类只读操作；
   未获准期间只能做代码、pipeline、文档。
3. **单次占用上限 25 分钟**；到 20 分钟先回报进度，由用户决定续用还是让给别人。
4. **交还标准**：任务结束后回主界面、保持横屏（不要还原竖屏）、不 launch、
   记录本次耗时与结束状态。少一条不算交还。
5. **优先级**：用户本人操作 > 有次数/体力成本的结算验证 > 新链路实机验证 > 取证截图。

**申请格式**：

```
申请：<要做什么>
预计占用：<X 分钟>
消耗：<模拟次数 / 体力 / 无>
预期结束状态：<回主界面 / 停在哪个页面>
```

**交还清单**：

```
交还：<HH:mm>
耗时：<X 分钟>
消耗：<模拟 N 次 / 体力 N / 无>
结束状态：主界面 / 横屏 / 未 launch
证据：<截图路径>
```

**当前状态记录（2026-11-02 13:51）**：竞技场第 2 场授权已用尽——
`run_arena_once.py` 两次唤醒检查均失败（各 200s/次，未进入战斗、未消耗挑战次数），
设备已回到主界面、保持横屏（wm 覆盖 1280×720，物理仍竖）、未 launch；等待下一次授权。

## 2026-11-03 朝向/黑边权威结论（像素测量 + 日志取证）

**现象**：竖长画布里游戏画面被压成中间一条横带，上下大面积全黑（锁屏 23:39）。

**像素测量**（截图 1920×1200；判定阈值：任一通道 > 16 记为非黑）：
- 灰底 (28,33,39) 是截图工具外框，不属于设备画面；
- 黑色画布 675×1200，宽高比 0.5625 = 9:16（对应物理面板 720×1280）；
- 内容区 675×380，宽高比 1.7763 ≈ 16:9；满宽、上下各 409/411px（精确居中）；
- 内容区内部暗像素仅 0.28%，边界 2px 内亮度 0→26→86 阶跃 → 等比缩小摆放，非裁切；
- 同一时刻 guest 帧（adb screencap）为 1280×720、fill=99.7%、**无黑边**。

**机理（结论）**：`wm size 1280x720` Override 把逻辑显示改成 16:9，物理帧仍是
720×1280（9:16），呈现时按比例缩放居中 → 上下黑边。不是转屏转错，而是
**逻辑帧比例与渲染面形状不一致**，且只由 Override 造成。11:09:00 走完
"竖→横→reset"后（orientation=1、无 Override）帧 fill=99.45%、窗口 16:9、无黑边，
说明三连折腾**仍然必要**，`reset` 是治本那一步；23:08:44 / 23:40:54 两次
dist 旧副本只写 `wm size 1280x720` 且从不 reset，才是"打开工具就变形"的直接原因。

**判据口径（不要再变）**：
1. 方向唯一读 `dumpsys display` 的 `mCurrentOrientation`（0/2 竖，1/3 横）；
2. 帧级只判"尺寸非 1280×720"与"整帧暗像素 > 95%"；
3. **禁止**用非黑包围盒宽高比推断方向或判失败：本机帧 fill=99.7% 时黑边只存在于
   宿主窗口；反面案例是弹窗黑背景把 bbox 挤成 1232×539（2.286）而误报"压扁"；
4. 宿主窗口 0.56 竖条只作警告（`host_window_warning`），不阻断任务。
5. 任何 `wm size` / `wm density` 写入前必须 `read_wm_state()` 存原值，失败按原值
   回滚（无 Override 则 reset），见 `device_judge.ensure_landscape_orientation`。
6. 2026-11-04 起 pretask **默认只读**（只检测、不写设备），写设备需显式 `--apply`
   （`interface.json` 的「设备横屏预检」已带该参数）；`--apply` 在已是横屏时同样
   **只读跳过、不写设备**（`device_judge.py:153-155`）。

**回滚验证范围（勿超范围引用）**：失败回滚只**实测**了"第 3 步 `wm reset` 返回非零"
这一条路径（受控注入，设备按原值 `1000x600` 回滚后再清理）。第 1/2 步失败与中途异常
走的是同一段 `_restore_wm`，代码同源，但**未逐一实机重放**，不能当作全量验证。

## 实机使用授权与边界（2026-11-22，用户明确授权）

用户指示：「该用实机的时候直接用就行」。默认不再要求「先离线、禁连设备」；需要真机证据时直接连目标设备取证，但下列边界不变：

1. **允许**：`adb`（`D:/Program Files/Netease/MuMu/nx_device/12.0/shell/adb.exe`）连 `127.0.0.1:16416`（本项目游戏，1280×720）做点击、截图、OCR。截图存 `E:/MAA-screenshots/<日期>/<任务>/` 并追加 `index.csv`（time,task,frame,result,note,session）。
2. **禁止**：任何充值/抽卡/买体力等付费动作；触发付费闸一律 fail-closed。不许连 `127.0.0.1:16384`（碧蓝航线，非本项目）。
3. **消耗型动作先声明**：会消耗游戏次数/体力的完整任务链、进战、扫荡、领奖，执行前先说明这一步消耗什么；单个判据验证优先只读（截图/OCR），必须点一次才能取证时只做一次。
4. **不许为凑目标改门禁**：0 台/≥2 台/配置读坏必须硬失败；端口与序列号仍只能来自 `Config.AdbDevice.AdbSerial`，不得写死。
5. **壳的实机试验放受控副本**：`D:/Trae-CN/MAA/.tmp/` 下的 publish 布局 + 独立 `config/instances`，不要拿 `install/` 现网目录试；验证完写清「哪一次、什么配置、退出码、日志行」。
