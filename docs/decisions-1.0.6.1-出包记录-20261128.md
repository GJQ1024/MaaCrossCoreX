> 权威级别：权威结论

# 1.0.6.1 测试包出包记录（2026-11-28）

## 结论

- 交付小版本 **1.0.6.1**：内容 = 1.0.6 的全部修复 + P-230（角斗场编队落位/抓取重拖/失败收尾/前置页守卫）+ P-231（星贸凭证促销弹窗双锚点遮罩）+ 新增任务「导出诊断包」。
- **壳二进制不重编、不替换**：包内 `libs/` 与根目录的壳程序集沿用 1.0.6 发布件。理由：`dist/B` 已被裁剪（缺发布版 `libs/` 里的 .NET 运行时程序集、且多出 `.prev/.pdb` 开发产物），直接按 `dist/B` 打会得到布局不一致的壳；本轮改动全在资源与 agent 层，与壳无关。
- 用户侧可见标识：界面/日志「资源版本：1.0.6.1」；「程序版本：v1.0.4」是壳程序集版本，属正常（与 1.0.6 相同）。

## 出包方式（可复现）

1. 以 `work/release/MaaCrossCoreX-win-x64-v1.0.6.zip` 为基线解包（它自带发布版 `libs/`、`deps/`、`MaaAgentBinary/`、`python/`、`runtimes/`）。
2. 用仓库 `dist/B` 覆盖 **agent / resource / scripts / python / runtimes / default / docs/img** 中「内容不同」与「新增」的文件；跳过 `__pycache__`、`*.pyc`、`agent/jdc_state.json`（运行期状态）、`resource/model/ocr/{README.md,models.sha256}`（开发文档/哈希清单，1.0.6 未随发）、`docs/en|zh/*.md`（开发文档）、根目录 `*练习*.bat`（开发残留）。
3. 补发新功能文件：`agent/diagnose_export.py`、`resource/pipeline/base/诊断.json`、`tools/export_diagnostics.py`、包根 `导出诊断包.bat`；根 `MaaAgentBinary/`（78 文件）从 `libs/MaaAgentBinary/` 复制（与 1.0.6 包内两者逐文件哈希相同）。
4. `interface.json` 只改 `"version"` → `1.0.6.1`。仓库四份 interface.json 的 version 自 2026-11-28 起统一为 **demo 时间戳**（`demo-YYYYMMDD-HHMM`，由 `tools/ci/stamp_demo_version.py` 统一改写，四份必须一致），出包时才改写为正式版本号；开发副本启动后面板/日志显示的例子：`资源版本：demo-20261128-0143`。
5. 删掉基线里的 `config/`，用包内壳在空目录启动一次来自动生成 `config/instances/default.json`（29 个任务，含「导出诊断包」）；再补 4 个默认配置 `chip_target.json`（仓库）、`purchase_whitelist.json`（仓库）、`arena_settings.json`、`orders_source.example.json`（`dist/B/config`，与 1.0.6 包内同哈希）。随后删除 `logs/`、`debug/`、`screenshots/`、`temp/`、`backup/`。
6. 用 Python `zipfile`（UTF-8 文件名标志）打包；不写入空目录条目。

## 出包记录

- 产物 `work/release/MaaCrossCoreX-win-x64-v1.0.6.1.zip`：**3019 文件 / 299588599 B（285.71 MB）**，SHA256 `e6178b5337fa4842d3c96b5bd0101e7927bb61f8da1806177d2718eda6122ec8`，sidecar `…zip.sha256` 同哈希。
- 发布说明 `work/release/MaaCrossCoreX-win-x64-v1.0.6.1-发布说明.md`（可直接贴群）。

## 校验（本次实际跑过）

| 校验 | 结果 |
| --- | --- |
| 包内 `resource/` 跑 `tools/validate_resource.py --resource <pkg>/resource` | PASS（仅上游未迁移文件的绝对坐标 WARN，与仓库一致） |
| 包内 `resource/` 285 文件 vs 仓库 286 | 逐文件哈希 **0 处不同**；包内多 `model/.gitignore`，仓库多 `model/ocr/{README.md,models.sha256}`（按 1.0.6 口径不随发） |
| 包内 `agent/` 61 文件 vs 仓库 62 | 逐文件哈希 **0 处不同**；仓库多 `jdc_state.json`（运行期状态） |
| 包内 `scripts/` 5 文件 | 逐文件哈希 0 处不同 |
| 包内 agent 冒烟 | `chip_types=7`；白名单 6 键（gift_daily_free/gladiator_shop/limited_trade/mirror_shop/wtrade_alien/wtrade_rare）；四类策略均为「仅购买一个本商品」；`STRATEGY_COMPAT_OPTION` 存在；`JDC_CLEAR_STAMP_SAFE_RIGHT=1130`、`JDC_STAR_TOTAL=27`、`JDC_PUSH_EXHAUST_MAX_CORRECT=2` 均在 |
| 包内 `interface.json` | version 1.0.6.1 / tasks 29 / groups 7 / options 103；含「导出诊断包」 |
| 包内配置泄漏扫描 | `config/` 全目录：`C:\Users\`、`16416`、`emulator-`、`android_id` 命中 **0**；实例文件无 `AdbSerial` 键、TaskItems 29 |
| 包内壳启动（解包目录跑 `MaaCrossCoreX.exe`） | 日志 `资源版本：1.0.6.1`、MaaFramework v5.14.3、.NET 10.0.15、pretask 连接 127.0.0.1:16416 成功、无 ERR |

## 已知局限

- 包内没有 `tools/` 的校验脚本（只发 `tools/export_diagnostics.py` 一个文件），因为 `agent/diagnose_export.py` 需要它在 `<app>/tools/` 下。
- 壳仍是 1.0.6 的程序集；若要改壳 UI（例如把「导出诊断包」做成按钮），需先装 .NET SDK 再重编，本机当前没有。
- 实例配置由「包内壳启动一次」生成，因此 `Instances.LastActiveName` 等字段是生成时的默认值，属预期。

## 回滚

- 发布件在 `work/release/` 下独立存放，删除 `…v1.0.6.1.zip` 与说明即可回到 1.0.6，不动仓库。
- 打包临时目录 `.tmp/pkg1061/`、验证解包目录 `.tmp/verify1061/` 都可随时删除。

## 待定

- 1.0.6.1 是否发测试群由用户决定（本记录只负责出包与校验）。
- 深塔计划仍随包发出，下个版本再定（见 `docs/decisions-1.0.6-随发范围-20261127.md`）。
