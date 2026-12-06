> 权威级别：过程记录

# MuMu 模拟器变更时间线（<实例> 实例，可核查版）

> 生成时间：2026-11-02 傍晚。范围：从实例创建（2026-11-01 15:33）到本文生成时。
> 调查方式：**全程只读**——未 adb、未 launch、未 shutdown、未改任何 MuMu 配置
> （唯一的进程级动作是 `MuMuManager info -v all` 只读查询，manager.log 18:07/18:16 有留痕）。
> 本文不改写 `device.md`，与其结论冲突处以本文证据为准并显式标注。
>
> **证据强度**分四级：①直接配置快照 ②日志明确记录 ③日志/文件间接推断 ④无记录（推测）。
> **来源判定**：shell.log 里出现 `SettingCenterWin::saveSetting` = 有人开了实例设置界面并保存（GUI）；
> `rotate_display` 突变 = guest 内显示旋转变化（`wm size` 等 adb 命令触发）；两份轮转日志之间
> 实例处于关闭时被改的配置**不会留 shell.log 记录**，只能靠下次启动的 `calResolution` 读数反推。

---

## 关键结论（先行）

1. **竖屏不是被"改"出来的，而是实例与生俱来的。**
   <实例> 创建于 11-01 15:33:38；最早一次实机读数（11-01 17:22:57，`capture_state.json`）
   显示当时 `wm size` 已是 **Physical 720×1280 竖屏**。而所有留存的配置文件快照
   （最早 11-02 11:30）里分辨率**一直是 1280×720 横屏**——物理竖屏不在任何可编辑配置里
   （与 device.md「溯源结论」一致：VaddressDevice 运行时回退默认值）。
2. **MAA 首次接触实机时就遇到了竖屏，并用 `wm size 1280x720` Override 把它"盖住"了。**
   11-01 17:22:57，截图工具记录 `original_size=720x1280 → target_size=1280x720`，
   这是全时间线里**第一次有记录的对设备的写操作**。竖屏问题（窗口竖条）的种子在此时埋下：
   物理竖 + Override 横 → MuMu 渲染面按物理方向组织 → 竖条。
3. **第一次 MAA 运行任务本身**（11-01 17:47:55 成功）**没有引入竖屏**——竖屏在那之前 2 小时
   就已存在（创建即竖）。首跑只是第一次把它暴露出来。
4. **昨天的 pretask 全部是 `--check` 只读模式**，没有写过 `wm size`（pretask_landscape.log
   四次调用均无「已设横屏」行）。`--restore`（写 `wm size 720x1280`）逻辑 11-01 21:47 已存在于
   MFA 副本里，但**没有它被执行过的记录**。
5. 今天（11-02）下午 16:52–17:52 有一连串**实例设置界面（GUI）改动**：
   1280×720 → 1920×1080 → 720×1280(phone) → 1280×720(tablet.2)，外加 rotation force→auto
   （现值已回 force）、16:32 新建了 index 2 实例。这些与「竖屏根因」无关，
   属于根治方案 A 的手工实验，但**改物理分辨率的目的均未达成**（见 device.md 15:42 复验）。
6. **昨天的 MuMu 侧日志全部轮转丢失**（shell.log.1–.5 最早只到今天 16:51）。
   昨天发生的设备侧变更只能靠 MAA 侧产物（shots/、pretask log、maafw.log）间接推断。

---

## 时间线（升序）

| # | 时间 | 变更对象 | 改前 | 改后 | 来源 | 证据 | 证据强度 |
|---|------|---------|------|------|------|------|---------|
| 1 | 10-27 21:13:42 | 实例 <其它实例>（index 0）创建（对照，与本项目无关） | — | 实例存在 | GUI/多开器 | `MuMuManager info -v all` created_timestamp=1793106822199181 | ② |
| 2 | **11-01 15:33:38** | **实例 <实例>（index 1）创建** | — | 实例存在，物理分辨率 720×1280 竖（17:22 首次实测，见 #4） | GUI/多开器 | created_timestamp=1793518418945187 | ②（创建时刻）/ ③（创建即竖，由 #4 反推） |
| 3 | 11-01 16:43–16:45 | MAA 首次运行：**离线 verify**（输入是已有截图 screen_720p.png，非实机） | — | 无设备变更 | 脚本 | `sandbox\verify\user\debug\maafw.log` 头部 16:43:26 启动、全程 CustomControlUnit；`verify_console.txt` `resolution=(0,0)` | ② |
| 4 | **11-01 17:22:57** | **首次有记录的实机写操作**：截图工具对 127.0.0.1:<port> 记录 `original_size=720x1280@240`，产出 1280×720 帧（`target_size`）——即执行了 `wm size 1280x720` Override | wm size = 720x1280（物理竖屏原样） | Override = 1280x720 | 脚本（生成工具未入库/仓外，具体命令无源码可考） | `apps\crosscore-auto\shots\00_toolcheck\capture_state.json`（`recorded_at=2026-11-01T17:22:57`）与 manifest.json | ②（变更事实）/ ③（手段为 wm size；serial 16384 今天归属 <其它实例>，昨天归属哪个实例无记录） |
| 5 | 11-01 17:40–17:48 | 首次跑通任务链：startup_run1（空日志，失败）→ run2 成功 60.5s，帧 1280×720 | — | 无配置变更（任务只点击/截图） | 脚本 | `shots\01_ondevice\startup_run2.log` | ② |
| 6 | 11-01 18:38–19:48 | daily/freegift 多轮实机跑（02_daily、03_corrected），帧均 1280×720 | — | 无配置变更记录 | 脚本 | `shots\02_daily\`、`shots\03_corrected\` 日志与 manifest | ② |
| 7 | 11-01 18:49:20 | `tools\device_mode.py` 文件创建（内含 `wm size` 写入函数）；**昨天是否被执行过无记录** | — | 文件存在 | 脚本 | 文件 CreationTime；该文件在仓外无 git 历史 | ③（存在性直接，执行史无记录） |
| 8 | 11-01 21:37:38 / 21:40:01 | MFA pretask「自动启动 MuMu 12」两次失败（进程未能启动，未触设备） | — | 无 | MFA 壳 | `gui-eval\MFA\logs\log-20261101.log` L95/L191 | ② |
| 9 | 11-01 21:47:29 | `gui-eval\MFA\scripts\pretask_landscape.py` 落成：默认模式写 `wm size 1280x720` + `wm density 240`；`--restore` 写 `wm size 720x1280` | — | 文件存在 | 脚本 | 文件 mtime 与内容 | ②（存在性） |
| 10 | 11-01 21:51:20 / 21:51:55 | pretask **--check**（只读）：实测帧 **1024×768** ≠ 1280×720，拦截生效（exit 2）。**1024×768 这个尺寸的来源无任何记录**（疑为人工测试用 Override，待证） | — | 无（--check 不写设备） | MFA 壳 + pretask | `pretask_landscape.log` L1–L5；MFA log L288「设备预检（测试：竖屏拦截）」 | ②（读数）/ ④（1024×768 成因） |
| 11 | 11-01 21:51:55→21:56:18 | 帧从 1024×768 变为 1280×720 | 1024×768 | 1280×720 | **不确定**（GUI / 手工 adb / 其他；无日志留存） | 前后两条 pretask log 的读数差 | ③ |
| 12 | 11-01 21:56:18 / 21:56:32 | pretask **--check** 通过：1280×720 fill≈0.999（仍只读） | — | 无 | MFA 壳 + pretask | `pretask_landscape.log` L7–L8 | ② |
| 13 | 11-01 21:32–23:39 | 仓库活动：b0be90c 迁移四任务链路（21:32）、75f036d 渠道选项、9368bb6 任务记忆、e2a952d/8e02413 资源统计（23:39） | — | 代码变更，非设备变更 | git | `git log`（MCC_Framework） | ② |
| 14 | 11-01 23:24:50 | 首次已知的 MuMuNxDevice「启动 2–4 秒即崩」（0xc0000409） | — | — | — | device.md 崩溃表 / `backup\logs\windows_crash_events.txt` | ③ |
| 15 | 11-02 02:04 | c5e5c85：`pretask_landscape.py`、`run_with_restore.py` 进入 MCC_Framework（含「还原竖屏」`wm size 720x1280` 逻辑） | — | 代码入库 | git | c5e5c85 | ②（代码史；非设备事件） |
| 16 | 11-02 09:01–09:44 | 批量自动化连续 launch，8 次全部 2–4s 崩溃 | — | 无配置变更 | 脚本 | device.md 崩溃表 | ② |
| 17 | 11-02 ~10:35（时刻③） | `window_auto_rotate` true→false 写盘 | true | false | 命令行（MuMuManager setting） | device.md「早于 10:35 的配置写盘」+ 11:30 基线快照已为 false | ③ |
| 18 | 11-02 11:10:59 | shell 启动读配置：`calResolution` = **1280×720@240**（tablet.2）；rotation force | — | — | — | `backup\logs\<实例>-shell.log` L433/L447 | ② |
| 19 | 11-02 11:10:57–11:26:33 | window_auto_rotate A/B 实验（false/true × 5 轮 launch，均崩），结束后恢复 false；11:11:10 `rotate_display 0 0` → 渲染面转 portrait（竖条首次出现在日志里） | false↔true 来回 | false | 命令行 | <实例>-shell.log L2166–2171；device.md A/B 表 | ② |
| 20 | 11-02 11:30–11:34 | **基线快照**（最早留存的配置快照）：resolution_mode=tablet.2、1280/720/240、window_auto_rotate=false、shell_config 1280×720@240 vk | — | — | — | `apps\crosscore-auto\sandbox\backup\<实例>-*`（平铺 4 文件） | ① |
| 21 | 11-02 11:53:50 | 用户手动打开实例（活 400s+ 无崩溃）；实测 wm size = Physical 720x1280 + Override 1280x720，render_wnd 324×576 竖条 | — | — | GUI（手动打开） | device.md 12:04 修正节 | ③ |
| 22 | 11-02 11:59 | shell_config.json 源文件 mtime（device.md 称此刻改 tablet.2；但 #20 的 11:30 快照内容已是 1280×720，**是否发生实际值变化无法区分**） | 1280×720（快照值） | 1280×720（快照值） | 不确定 | 备份内 shell_config.json mtime=11:59 | ③（存在冲突记录，并列标注） |
| 23 | 11-02 13:22:38 / 13:22:41 | 配置快照 ×2：与 11:30 基线**零差异**（运行态未写入） | — | — | — | `backup\<实例>-20261102-1322{38,41}-resolution\` | ① |
| 24 | 11-02 15:41–15:42 | before-reset 备份；随后 shutdown→launch→restart→`wm size reset`→`wm size 1280x720` 实验：确认 CLI 改不了物理 720×1280，`wm size 1280x720` 触发 orientation 0→3 使窗口变横 | — | — | 命令行（实验，已授权） | device.md 15:42 复验节；`sandbox\backup\<实例>-20261102-154251-before-reset\`；**该时段 shell.log 已轮转丢失** | ①（快照）/ ③（实验过程转述自 device.md） |
| 25 | 11-02 15:40 / 15:43 | ffe978c 移除「还原竖屏」逻辑（run_with_restore.py 删除、pretask 去 --restore-portrait）；9b657b3 DevGui 源码入库（其当前版本无 wm size 写操作；**昨天是否生效过无 git 记录，ui/ 昨天未跟踪**） | — | 代码变更 | git | ffe978c、9b657b3 | ② |
| 26 | 11-02 16:32:02 | **新建实例 index 2「MuMu安卓设备-2」**（磁盘仅 251MB，空实例） | — | 实例存在 | GUI/多开器 | created_timestamp=1793608322742350 | ② |
| 27 | 11-02 16:51:57 | shell 启动（shell.log.5 起）：calResolution = 1280×720@240，rotation force | — | — | — | shell.log.5 L445/L237 | ② |
| 28 | **11-02 16:52:32.754** | **GUI 设置保存**（`SettingCenterWin::saveSetting`）：tablet mode = **1920:1080:280**，current = 1920:1080:280 —— 实例分辨率被改为 1920×1080@280（tablet.0） | 1280×720@240 | 1920×1080@280 | **GUI** | shell.log.5 L4033–4061 | ② |
| 29 | 11-02 16:52:35 | shell 重启（shell.log.4）确认：calResolution = 1920×1080@280 | — | — | — | shell.log.4 L433 | ② |
| 30 | 11-02 16:53:34–17:16:56（窗口期） | 分辨率被改为 **phone 720×1280@320**（实例此期间处于关闭，无 saveSetting 记录留存；下次启动读数即 phone） | 1920×1080@280 | 720×1280@320 | **GUI（推断，经多开器/设置界面）** | shell.log.3 L445 calResolution=720×1280@320；与 17:17 备份（#31）互证 | ③ |
| 31 | 11-02 17:16–17:17 | 备份 173000-before-tablet：customer_config = **phone 720:1280:320**、shell_config 720×1280@320 | — | — | — | `sandbox\backup\<实例>-20261102-173000-before-tablet\` | ① |
| 32 | **11-02 17:17:08.075** | `rotate_display 0 270` + setCanvas rotation=270 landscape —— **有人执行了 `wm size 1280x720`**（phone 物理上触发 orientation 0→3，渲染面转横；与 15:42 实验结论吻合） | orientation 0（竖） | orientation 3/270°（横） | 命令行/脚本（具体执行者不明） | shell.log.3 L1827/L2141–2144 | ②（事件）/ ③（归因 wm size） |
| 33 | 11-02 17:17:30–17:38:38（窗口期） | 分辨率改回 **tablet 1280×720@240**（GUI，实例关闭期操作无 saveSetting 留存） | 720×1280@320 | 1280×720@240 | **GUI（推断）** | shell.log.2 L433 calResolution=1280×720@240；与 17:49 备份（#34）互证 | ③ |
| 34 | 11-02 17:49:56 | 备份 174956-before-auto：tablet 1280×720@240、rotation=**force** | — | — | — | `sandbox\backup\<实例>-20261102-174956-before-auto\` | ① |
| 35 | 11-02 17:49:56–17:52:03（窗口期） | `rotation_setting.mode.choose` force → **auto** | force | auto | **GUI（推断）** | shell.log.1 L237/L2008 均为 `rotation_setting.mode.auto` | ③ |
| 36 | 11-02 17:52–18:04 | 实例以 1280×720@240 + rotation auto 运行；canvas 多为竖向 649×1154 等（窗口又被拉竖，与 #35 的 auto 一致） | — | — | — | shell.log.1 resizeCanvas 序列 | ② |
| 37 | 11-02 18:04:50 之后（时刻④） | `rotation_setting.mode.choose` auto → **force**（现值为 force；变更时刻无日志留存） | auto | force | 不确定 | 现值（#38）与 shell.log.1 读数之差 | ③ |
| 38 | 11-02 18:07:39 | 本文调查执行 `MuMuManager info -v all`（只读）：<实例> 未在运行 | — | — | 命令行（只读） | manager.log 18:07:39 | ② |

---

## 当前生效值快照（2026-11-02 18:07 前后读取，`vms\MuMuPlayer-12.0-1\configs\`）

| 文件 | 键 | 现值 |
|---|---|---|
| customer_config.json | setting.resolution.current | 1280.000000:720.000000:240.000000 |
| customer_config.json | setting.resolution.mode.choose | resolution.mode.tablet |
| customer_config.json | setting.resolution.mode.tablet | 1280.000000:720.000000:240.000000 |
| customer_config.json | setting.rotation_setting.mode.choose | rotation_setting.mode.force |
| customer_config.json | setting.player.window_landscape | 1544×971 @(-9,0) |
| customer_config.json | setting.player.window_vertical | -1×-1（未记忆） |
| shell_config.json | renderer.resolution | 1280×720 @ 240 |
| shell_config.json | player.rotation.mode | force |
| shell_config.json | renderer.platform | vk |
| （运行时，18:07 查询） | <实例> is_process_started | false（未在运行） |

即：配置层面一切正确（tablet.2 横屏），**但物理 framebuffer 仍为 720×1280 竖**
（device.md 溯源结论：VaddressDevice 运行时回退，不落任何配置文件），
需 `wm size 1280x720` Override 才能在每次启动后得到横向渲染面。

---

## 仍缺证据的环节（不要当作结论）

1. **11-01 全天无 MuMu 侧日志**（shell.log 已轮转）：实例创建时选择了什么分辨率档位、
   创建后到今天 11:30 之间配置是否被改过，全部无直接记录。昨天 21:51 的 1024×768 帧
   与 21:56 的 1280×720 帧之间的变更操作者不明。
2. **DevGui（CrossCoreAuto.DevGui）昨天是否执行过 `wm size 720x1280` 还原**：
   ui/ 目录 11-02 15:43 才入库，昨天版本无 git 记录；当前版本已无该逻辑。待证。
3. `tools\device_mode.py`（仓外）11-01 18:49 创建后当天是否被执行过。待证。
4. #30/#33/#35/#37 四次窗口期变更（phone、回 tablet、rotation auto、回 force）
   是在哪个界面点的、有没有弹「重启生效」提示，shell.log 无记录（实例当时是关的）。
5. 15:42 实验时段的 shell.log 已丢失，该实验序列转述自 device.md，未独立复核。

## 已确认与竖屏根因**无关**的变更

- `window_auto_rotate` true/false：A/B 实验证明与崩溃无关（device.md）；12:04 修正确认
  它只锁窗口方向、管不到渲染面比例，**不是竖条根因**。
- 今天下午的 1920×1080 / phone 720×1280 / 回 tablet.2 三连带 GUI 改动：物理 720×1280
  在改动前早已存在（昨天 17:22 即有读数），改动后物理依旧竖（15:42 复验）。
- renderer_mode vk→dx 实验：11:57 中断并回滚，112 键与基线一致（device.md）。

---

## 2026-11-02 18:13 根治方案（已验证，非推测）

**问题**：物理面板 720×1280（竖）+ 游戏 Activity 锁竖屏 → guest 恒上报
`rotate_display 0 0` → host 跟随渲染 9:16 竖条（上下黑边）。`rotation_setting.mode`
的 auto/force **都不控制跟随**，两者都跟 `rotate_display`。

**试过且证明无效的手段**：

| 手段 | 结果 | 证据强度 |
|------|------|---------|
| `settings put system user_rotation 1/3` | Activity 方向锁压过 settings，`mCurrentOrientation` 恒 0 | ②实测 |
| `cmd window user-rotation lock 1` | **直接把 guest 搞崩**（实例退出） | ②实测 |
| `rotation_setting.mode=force` | host 仍跟随 `rotate_display 0 0`，render_wnd 仍 9:16 | ②实测 shell.log |

**正解（三步切换）**：

```
adb shell wm size 720x1280      # 切回物理竖屏
sleep 3
adb shell wm size 1280x720      # 触发 guest 方向重算
sleep 5
adb shell wm size reset         # 清 Override，面板旋转承担横屏
```

**验证数据（18:08 启动的实例）**：

| 阶段 | wm size Override | mCurrentOrientation | render_wnd 比例 |
|------|---|---|---|
| 启动后 | 1280×720 | 0 | 0.5618 竖 |
| `720x1280` 后 | 无 | 1 | — |
| `1280x720` 后 | 1280×720 | 0 | 0.5618 竖 |
| **`reset` 后** | **无** | **1** | **1.7778 横 ✓** |

shell.log 佐证：`reset` 后 `rotate_display value 0 90`，`setCanvas rotation 90`，
`resizeCanvas w 1280 h 720 rotation 90`，截图非黑 100%。

**原理**：无 Override 时 Android 以 `orientation=1`（面板旋转 90°）呈现逻辑
1280×720 横屏，游戏拿到横屏 logicalFrame 不再锁竖屏。

**持久性**：`wm size reset` 是运行时操作，**重启后失效**（MuMu 按 config 重新施加
Override 1280×720 → 回到竖屏）。每次实例启动后需重跑切换序列。

**代码落地**：`scripts/pretask_landscape.py` 新增 `ensure_landscape_orientation()`，
连上设备后检测 `mCurrentOrientation`，竖屏时执行三步切换，失败只告警不阻断。

**待验证**：重启实例后，只执行 `wm size 1280x720`（不做先竖再横）是否也能变横？
若可以，脚本可简化为单步。当前未验证（未重启实例）。

---

## 2026-11-03 锁屏事件（非配置变更）

本段不属于 MuMu 配置变更，只记录一次被误判的设备状态，供后续排查对照。

- **现象**：11:25 与 11:40 两次，设备实际停在 **Android 锁屏**（时钟、电量、日期 `2026/11/03`、壁纸），并非游戏重启；当时被判断为「游戏反复重启 / 回到标题页」。
- **证据**：
  - `apps/crosscore-auto/sandbox/tutorial_neg/33_wake/001.png`：锁屏帧（时钟 11:25、电量 90%）
  - `apps/crosscore-auto/sandbox/tutorial_neg/_live_now.png`：锁屏帧（时钟 11:40、电量 98%）
  - `apps/crosscore-auto/sandbox/tutorial_neg/34_unlock/001.png`：解锁后回到 <昵称> 大厅
  - `apps/crosscore-auto/sandbox/tutorial_neg/36_after_official/001.png`：`run_task` 预检失败后再次解锁，仍为 <昵称> 大厅
  - `apps/crosscore-auto/sandbox/tutorial_neg/35_run_official.log`：`run_task` 因 `mCurrentOrientation=0` 两次硬中止
- **识别特征**：画面只有时间/电量/日期与壁纸，无游戏 UI；`dumpsys display` 的 `mCurrentOrientation=0`；`screencap` 得到锁屏壁纸。与游戏重启的区别：锁屏解锁后仍是原账号大厅、登录态保留；真正重启只由 `am force-stop` + `monkey` 触发。
- **处置**：`adb shell input keyevent KEYCODE_WAKEUP`，再 `adb shell input swipe 640 620 640 160 300` 上滑解锁。会话级临时操作，不改系统熄屏超时/常亮设置。
- **更正**：原文把该现象写成「游戏重启/回到标题页」的，按本段更正为锁屏；原记录保留不删。台账条目见 `docs/问题登记.md` P-012。
- **2026-11-06 二次更正（用户澄清）**：这段画面不是 Android 系统锁屏，而是**游戏自己的屏保**。依据：三帧外观与 2026-11-06 实机屏保帧同款——游戏 CG 全屏（角色/场景）+ 左下大号时钟/日期/电量 + 右下圆形刷新图标，无系统状态栏、无系统锁屏壁纸与上滑提示；实机同时刻 `mCurrentFocus` 仍是 `com.megagame.crosscore.bilibili` 的 Activity、`isKeyguardShowing=false`。原文的「Android 锁屏」「上滑解锁」表述作废，处置改为「轻点中性点 `(1200,400)` 或按一次 BACK，下一帧复核」；`KEYCODE_WAKEUP` + 上滑只留给真正的系统锁屏。判据见 `docs/项目规范.md` §8.1，台账见 `docs/问题登记.md` P-051。

---

## 2026-11-06 电源设置（唯一一处设备侧变更）

- **实例**：MuMu 实例 1（`<实例> (index 1)`），serial `127.0.0.1:<port>`，分辨率 1280×720。
- **时间**：2026-11-06 约 17:05（本会话排查邮件任务待机画面时设置）。
- **命令**：`adb -s 127.0.0.1:<port> shell svc power stayon true`
- **落值**：`settings get global stay_on_while_plugged_in` = `7`（AC|USB|无线全部常亮）；`screen_off_timeout` 仍为 `1800000`（30 分钟，本次未改）。
- **实际价值**：**挡不住游戏屏保**（那是游戏客户端自己的待机画面，与系统常亮无关）；但能阻止真正的系统熄屏/锁屏（拔掉常亮后 30 分钟系统会息屏）。因此**保留**，不新增其他电源改动。
- **可逆命令**：`adb -s 127.0.0.1:<port> shell svc power stayon false`
- **回退判定**：若后续确认 MuMu 在无操作时本来就不会触发系统熄屏（即 `screen_off_timeout` 未被使用），可回退为 `false`，不影响游戏屏保的唤醒链路。
