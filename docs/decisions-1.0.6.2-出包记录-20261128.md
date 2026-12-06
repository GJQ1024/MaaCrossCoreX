> 权威级别：权威结论

# 1.0.6.2 测试包出包记录（2026-11-28）

## 结论

- 交付小版本 **1.0.6.2**：内容 = 1.0.6.1 的全部修复 + P-232（包名改由资源包决定，「游戏渠道」选项退役）+ P-233（官服登录页 / 3GB 资源下载页改明确中止）。
- 壳二进制仍不重编（本机无 .NET SDK，且改动全在资源与 agent 层）。用户侧标识：日志「资源版本：1.0.6.2」。

## 出包方式（可复现，与 1.0.6.1 的差异已标出）

脚本 `D:/Trae-CN/MAA/.tmp/release-1062/build.py`（用 `dist/B/python/python.exe` 跑，参数=版本号）：

1. 以 `work/release/MaaCrossCoreX-win-x64-v1.0.6.1.zip` 全量解包为**底座**（3019 文件）。**与 1.0.6.1 不同**：本轮不再从空目录生成 config，而是直接沿用上一包的 `config/`（7 项，已脱敏、已含 `purchase_whitelist.json` / `chip_target.json`）。
   理由：`dist/B/config` 里混着本机运行态（`device_identity.json`、`task_memory/`、`resource_stats/`、`alien_shop_week_*.json`、`job_next`）绝对不能随包；上一包 config 就是干净的发布模板。
2. 用仓库覆盖 `OVERLAY_DIRS = [agent, resource, scripts, tools, docs, default, plugins]`（忽略 `__pycache__`、`*.pyc`、`agent/jdc_state.json`）。
3. 显式补 `MODEL_FILES = resource/model/ocr/{det.onnx,keys.txt,rec.onnx}`。**这一步是第一版事故点**：`model` 整目录曾被 ignore，导致 OCR 模型全丢（resource 285→283，OCR 直接不可用）。现在改成整目录覆盖、但保证三个 onnx/keys 一定在内。
4. 覆盖包根 `导出诊断包.bat`。
5. 从上一包回填 prev-only 文件（`docs/img/qq_group.png`，跳过 `.gitignore`）。第二版事故点：不回填会丢群二维码图。
6. 包内 `interface.json` 只改 `"version"` → `1.0.6.2`（仓库四份仍是 demo 时间戳）。
7. Python `zipfile` 打包（UTF-8 名称标志）+ 写 `.zip.sha256`。

## 出包记录

- 产物 `work/release/MaaCrossCoreX-win-x64-v1.0.6.2.zip`：**3029 文件 / 299610888 B（285.73 MB）**，SHA256 `5a5e399c6bfcc2cf03b5a4ae29affcce7f521a5a8b8c7290616ca3d2a08eec6d`，sidecar 同哈希。
- 分项：MaaAgentBinary 78、agent 61、config 7、default 1、deps 4、docs 8、libs 405、plugins 1、python 2123、resource 288、runtimes 19、scripts 5、tools 2、根 27。
- 发布说明 `work/release/MaaCrossCoreX-win-x64-v1.0.6.2-发布说明.md`（可直接贴群，含「官服用户请这样做」三步）。
- staging 目录 `.tmp/release-1062/pkg`（3029 文件 / 605131563 B），构建日志 `.tmp/release-1062/build.log`。

## 校验（本次实际跑过）

| 校验 | 结果 |
| --- | --- |
| 包内 `resource/` 跑 `tools/validate_resource.py --resource <pkg>/resource` | PASS（仅上游未迁移文件的绝对坐标 WARN，与仓库一致） |
| 包内 `resource/pipeline` 47 文件 vs 仓库 | 逐文件哈希 **0 处不同** |
| 包内 `resource/image` 228 文件 vs 仓库 | 逐文件哈希 **0 处不同** |
| 包内 `resource/{official,bilibili}` 各 2 文件 vs 仓库 | 逐文件哈希 **0 处不同**（含新增 `official/pipeline/{startup,shutdown}.json`） |
| 包内 `agent/` 61 文件 vs 仓库 63（含 jdc_state.json/__pycache__） | 实文件逐哈希 **0 处不同** |
| 包内 `scripts/` 5 实文件 vs 仓库 | 逐文件哈希 0 处不同（差异只有 `__pycache__`） |
| 包内 `interface.json` | version 1.0.6.2 / task 29 / group 7 / option 103 |
| 配置与文本泄漏扫描（json/bat/md/txt/yaml/xml/cfg/ini） | 无用户名、无 `16416`、无 `device_identity`；仅 `README.md` 的叙述性文字含 `android_id`、`docs/{en,zh}/*外部通知*` 含示例 `127.0.0.1`（均为文档文本，非本机标识） |
| 包内壳启动 | 日志 `资源版本：1.0.6.2`（staging 目录直接起 `MaaCrossCoreX.exe`，读到该行后结束进程） |

## 已知局限

- 包内不带 `tools/` 校验脚本（只发 `tools/export_diagnostics.py`，`agent/diagnose_export.py` 需要它在 `<app>/tools/` 下）。
- `config/` 沿用 1.0.6.1 模板，`Instances.LastActiveName` 等字段是上一包生成时的值，属预期。
- 壳仍是 1.0.6 程序集（`libs/` 与根程序集沿用上一包）；日志「程序版本：v1.0.4」正常。
- staging 目录被壳启动过一次，会多出 `logs/`；zip 是在此之前打的，包里不含 `logs/`。

## 回滚

- 删除 `work/release/MaaCrossCoreX-win-x64-v1.0.6.2.zip` 与说明即回到 1.0.6.1，不动仓库。
- `.tmp/release-1062/` 可随时删除。

## 待定

- 1.0.6.2 是否发测试群由用户决定。
- 官服登录页 / 下载页的**真实中止**路径未真机验证（本机官服已登录且资源就绪，两页当天不复现），只有离线真帧 OCR 证据。
