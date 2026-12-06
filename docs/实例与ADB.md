> 权威级别：过程记录

# 实例与 ADB 通道对照（唯一目标：<实例>）

> 采集时间：2026-11-02 20:46（全程只读：`MuMuManager info -v all`、`adb devices -l`、`adb shell wm size/density`、`dumpsys display`、`pm list packages`）
> 背景：抓图会话曾连到错误的模拟器实例。本文把「实例名 ↔ ADB 通道 ↔ 用途」钉死，后续一律按此文执行。

## 结论（先读这一节）

- **本项目唯一该连的实例：`<实例>`（MuMuManager index 1）→ `127.0.0.1:<port>`。**
- **不要连：`<其它实例>`（index 0，16384）——它属于 AzurPilot，里面没有本游戏。**
- 不要连：`MuMu安卓设备-2`（index 2，未运行、空实例）。
- 不要连：`<实例>-1`（已删除的旧副本，端口已不存在，连它只会超时并误导排查）。
- 端口不是固定规律，**唯一权威来源是 `MuMuManager info -v <index>` 的 `adb_port`**（见文末「ADB 端口从哪来」）。
- adb 可执行文件的路径不是固定值（非默认盘符/自定义目录/改名发行版都有），统一由
  `agent/mumu_locator.py` 解析，规则与失败修法见 [`docs/device.md`](device.md) §「ADB 路径的获取方式」。
- **启动器已改为“认包不认端口”**：`apps/crosscore-auto/launcher/launch-automation.ps1` 枚举 MuMu 实例并逐台扫 `com.megagame.crosscore.bilibili`，只有恰好 1 台物理设备命中才写 `AdbSerial`；0 台或多台都报错且不写（保留旧值）。

## 实例总表

| index | 实例名 | adb_port | 连接地址 | 分辨率（配置 / 运行态） | 用途 | 状态 |
|---|---|---|---|---|---|---|
| 0 | <其它实例> | 16384 | `127.0.0.1:<port>` | 配置 tablet 1280×720@240；`wm size` Physical 720×1280 无 Override；orientation=1，logical 1280×720 | 另一项目 AzurPilot 的挂机实例；**无 `com.megagame.crosscore.bilibili`**，型号 DCO-AL00 | 运行中（`is_main=true`） |
| 1 | <实例> | <port> | `127.0.0.1:<port>` | 配置 tablet 1280×720@240、rotation force；`wm size` Physical 720×1280 无 Override；orientation=1，logical 1280×720 | **本项目（交错战线 B服）唯一目标**；游戏进程 pid 2675 | 运行中 |
| 2 | MuMu安卓设备-2 | 未分配（未运行，info 无 `adb_port`） | — | 配置 tablet 1280×720@240、rotation force；从未启动 | 空实例（磁盘 251 MB），未安装游戏 | 未启动（**端口未验证**：`adb devices -l` 无对应序列号） |
| 3–9 | — | — | — | — | — | 不存在（`info -v 3` → `errcode=-200`） |
| — | <实例>-1 | — | — | — | 用户提及的旧副本 | **已废弃/已删**：`vms` 目录只有 `MuMuPlayer-12.0-0/1/2`，manager 日志无删除记录可查 |

**端口与序列号逐条比对**（不是照抄 info）：`info` 里 index 0 的 16384 在 `adb devices -l` 中存在且型号 DCO_AL00；index 1 的 <port> 存在且型号 <真机型号>。index 2 未运行，`adb devices -l` 中没有第三个序列号，故标「端口未验证」。下表是在线两条的对应关系：

```text
127.0.0.1:<port>  device  product:Draco   model:DCO_AL00  → index 0 <其它实例>
127.0.0.1:<port>  device  product:PD2284  model:<真机型号>    → index 1 <实例>
```

游戏包与进程实测：

```text
16384 → pm list packages | grep crosscore → 无；pidof com.megagame.crosscore.bilibili → 空
<port> → package:com.megagame.crosscore.bilibili；pidof → 2675
```

## 当前项目默认目标

**`<实例>`（index 1） / `127.0.0.1:<port>`**，判定依据（全部为实证，不是印象）：

1. 唯一安装了 `com.megagame.crosscore.bilibili`（B服）的实例；
2. 唯一当前在跑游戏进程的实例（pid 2675）；
3. 横屏已治本：无 `wm size` Override，`mCurrentOrientation=1`，`physicalFrame=1280×720`（见 `docs/device.md` 2026-11-02 18:13 结论）；
4. 本项目的实例级产物都叫 <实例>：`config/task_memory/<实例>.json`、`config/resource_stats/<实例>.jsonl`，以及 `sandbox/backup/<实例>-*` 配置备份目录；
5. 项目文档的实机验证记录（`docs/arena.md`、`docs/交接-四任务迁移实机验证.md`）均标注 <实例> / <port>。

下命令时优先用能自动解析端口的方式（`scripts/pretask_landscape.py`、`tools/device_common.py`），
需要手写时先查：

```powershell
& 'D:\Program Files\Netease\MuMu\nx_main\MuMuManager.exe' info -v 1
# 取返回 JSON 的 adb_host_ip + adb_port，拼成 127.0.0.1:<port>
```

## 废弃 / 危险目标

| 目标 | 为什么不能连 |
|---|---|
| `<其它实例>`（index 0，16384） | 别的项目（AzurPilot）在用；没有本游戏包，所有截图/识别都会指向错误画面。**并且它 `is_main=true`**：`agent/ensure_mumu.py` 的「自动」实例选择在多个实例都在运行时，最终会落到 `is_main` 分支，正好选中它——这就是本次抓图连错的直接原因。 |
| `MuMu安卓设备-2`（index 2） | 空实例（251 MB），未启动、无 `adb_port`、未装游戏；连它只会报连接失败。 |
| `<实例>-1`（已删除） | 实例已不存在：`vms` 无对应目录，`info -v 3` 返回 `errcode=-200`；旧端口也已释放。任何脚本/文档里残留的 `<实例>-1` 都应视为过期信息。 |
| 任意 `adb devices` 的第一条 | 顺序不保证；当前第一条就是 16384（<其它实例>）。把「第一条在线设备」当默认目标会静默连错。 |

## ADB 端口从哪来

- 端口由 **MuMu 自动分配**，按实例启动情况变化，**不是固定规律**。
  历史上同一实例出现过 `<port> → <其它端口> → <port>` 的漂移（`docs/device.md` 已记录），
  因此不要把 `16384 + 32 × index` 之类的算式当依据，也不要照抄文档里的旧端口。
- **唯一权威查询**：

  ```powershell
  & 'D:\Program Files\Netease\MuMu\nx_main\MuMuManager.exe' info -v all
  ```

  每条实例的 `adb_host_ip`（通常是 `127.0.0.1`）+ `adb_port` 才是当前可用通道；
  未运行的实例不会返回 `adb_port`。
- 实例未运行时**没有**可连接端口，不要用旧端口硬连；先确认 `is_process_started=true`。
- `adb devices` 只能证明「某端口在线」，**不能证明它属于哪个实例**；对应关系必须回查 `info`。

## 代码 / 配置里的端口核对（只登记，本次未修改）

| 文件:行 | 当前值 | 与实际目标 <port> | 说明 |
|---|---|---|---|
| `scripts/pretask_landscape.py:125` | `ADB_VM_INDEX` 默认 `"1"` | 一致 | 不硬编码端口，按 `MuMuManager info` 解析 |
| `scripts/pretask_landscape.py:163-177` | 兜底取 `adb devices` 第一条 | **风险** | 当前第一条是 16384（<其它实例>） |
| `apps/crosscore-auto/tools/device_common.py:66` | `ADB_VM_INDEX` 默认 `"1"` | 一致 | 同上 |
| `apps/crosscore-auto/tools/device_common.py:101-111` | 兜底取第一条在线设备 | **风险** | 同上 |
| `apps/crosscore-auto/tools/device_common.py:117` | `127.0.0.1:<port>` | 一致（兜底常量） | 端口漂移时失效 |
| `apps/crosscore-auto/tools/capture.py:9,10` | 示例 `<port>`；`--serial` 默认取 `SERIAL` | 一致 | 文档示例 |
| `third_party/gui-eval/MFA/scripts/pretask_landscape.py:35` | `DEFAULT_SERIAL = "127.0.0.1:<port>"` | 一致 | 旧副本写死 |
| `install/config/instances/default.json:564` | `"AdbSerial": "127.0.0.1:<port>"` | **不一致** | 过期端口；连接失败后会触发自动发现 |
| `install/config/instances/default.json:563` | `AdbPath` = `third_party/gui-eval/adhoc/adb.exe` | 路径存在 | 非 MuMu 自带 adb |
| `install/config/instances/default.json:567` | `Config.extras.mumu.index = null` | 根因 | 配合「自动」模式退化为 `is_main` 选择 |
| `assets/interface.json:1103-1140` | 「MuMu实例」默认「自动」 | 根因 | 多实例时自动模式会选 `is_main`(index 0) |
| `ui/CrossCoreAuto.DevGui/Models/AppConfig.cs:12` | `127.0.0.1:<port>` | 一致 | 运行时配置也是 <port> |
| `ui/CrossCoreAuto.DevGui/MainWindow.axaml:57` | 水印 `<port>` | 一致 | 仅提示 |
| `apps/crosscore-auto-desktop/Models/AppConfig.cs:12` | `127.0.0.1:<port>` | 一致 | 旧桌面壳 |
| `apps/crosscore-auto-desktop/MainWindow.axaml:52` | 水印 `<port>` | 一致 | 仅提示 |
| `third_party/MCC_Framework/tools/test_ensure_mumu.py:95,108,174` | `<port>` | 一致 | 测试夹具 |
| `tools/run_limited_trade_chip_reward_test.py:31`、`run_chip_preview.py:38`、`run_arena_test.py:36` | 默认 `<port>` | 一致 | 调试脚本 |
| `third_party/MCC_Framework/tools/capture_screen.py:11,91` | `<port>` | 一致 | 文档 / 参数 |
| `docs/用户安装.md:42,69` | `<port>` / `<port> → <port>` 示例 | **不一致（文档）** | 过期示例 |
| `intro/environment.md:19,64` | 把 `127.0.0.1:<port>` 当在线设备 | **不一致（文档）** | 指向 <其它实例> |
| `work/MaaFramework-5.12.3/tools/ImageCropper/main.py:14` | `# 127.0.0.1:<port>`（已注释） | 无影响 | 注释 |
| `sandbox/ap_emulator_windows.py:357` | `16384 + 32 * id` 推算 | 参考实现 | AzurPilot 参考脚本，非本项目运行时 |

**结论：运行时真正会连错的只有三处**——`default.json` 的 <port>、`ensure_mumu.py::choose_instance` 的 `is_main` 回退、两个脚本的「`adb devices` 第一条」兜底。本次按要求只登记，不修改。
