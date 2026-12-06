> 权威级别：权威结论

# 1.0.6.3 测试包出包记录（2026-11-30）

## 结论

- 交付小版本 **1.0.6.3**：内容 = 1.0.6.2 的全部内容 + **历战试炼（P-237 起的整条自动化）** + 活动探索轮播寻卡（P-234）+ 香川大典扫荡次数（P-235）+ 角斗场免费次数留痕（P-236）+ 历战试炼收尾还原系列修复（P-251–P-270）。
- 壳二进制仍不重编（本机无 .NET SDK，改动全在资源与 agent 层）。用户侧标识：日志「资源版本：1.0.6.3」。

## 出包方式（可复现，与 1.0.6.2 的差异已标出）

脚本 `D:/Trae-CN/MAA/.tmp/release-1063/build.py`（用 `sandbox/venv` 的 Python 跑，参数=版本号）：

1. 以 `work/release/MaaCrossCoreX-win-x64-v1.0.6.2.zip` 全量解包为**底座**（3029 文件），`config/` 沿用上一包（干净发布模板，含 `purchase_whitelist.json` / `chip_target.json`；`dist/B/config` 的本机运行态一律不带）。
2. 用仓库 `dist/B` 覆盖 `OVERLAY_DIRS = [agent, resource, scripts, tools, docs, default, plugins]`（忽略 `__pycache__`、`*.pyc`、`agent/jdc_state.json`）。
3. 显式补 `MODEL_FILES = resource/model/ocr/{det.onnx,keys.txt,rec.onnx}`（OCR 运行必需）。
4. **本轮新增** `PRUNE_GLOBS = ["tools/test_lastwar_*.py", "tools/fixtures"]`：`dist/B/tools` 里混着开发期遗留的 lastwar 测试与 fixtures（Nov 29），随包发出去是噪声，构建时删除。改后包内 tools 回到 1.0.6.2 口径的 2 个文件（`export_diagnostics.py` + `test_export_diagnostics.py`）。
5. 覆盖包根 `导出诊断包.bat`；从上一包回填 prev-only 文件 `docs/img/qq_group.png`；删 `config/instances`。
6. 包内 `interface.json` 只改 `"version"` → `1.0.6.3`（仓库四份仍是 demo 时间戳）。
7. Python `zipfile` 打包（UTF-8 名称标志）+ 写 `.zip.sha256`。

### 本轮额外修的一处隐私泄漏

`agent/characters_faction.json` 的 `about` 文本原先写着「2026-11-29 02:16-03:00 在 127.0.0.1:16416 上逐阵营…」，把本机 adb 端口随包发出去。已改成「在 MuMu 模拟器（安卓）上逐阵营…」，四副本（仓库 `agent/`、`install/`、`dist/A/`、`dist/B/`）同步；数据本体未变。

## 出包记录

- 产物 `work/release/MaaCrossCoreX-win-x64-v1.0.6.3.zip`：**3032 文件 / 299712195 B（285.83 MB）**，SHA256 `8ad2e4780b55a00506794463ad6697f910e5c4b246c65a58cd8829939445d966`，sidecar 同哈希。
- 分项：MaaAgentBinary 78、agent 64、config 6、default 1、deps 4、docs 8、libs 405、plugins 1、python 2123、resource 289、runtimes 19、scripts 5、tools 2、根 27。
- 发布说明 `work/release/MaaCrossCoreX-win-x64-v1.0.6.3-发布说明.md`（可直接贴群）。
- staging 目录 `.tmp/release-1063/pkg`（3032 文件 / 605467563 B），构建日志 `.tmp/release-1063/build.log`。

## 校验（本次实际跑过）

| 校验 | 结果 |
| --- | --- |
| 包内 `resource/` 跑 `tools/validate_resource.py --resource <pkg>/resource` | **PASS**（仅上游未迁移文件的绝对坐标 WARN，与仓库一致） |
| 包内 `agent/` 64 文件 vs `dist/B/agent` 64 | 逐文件哈希 **0 处不同**（仓库多一个 `jdc_state.json`，按 IGNORE 不带） |
| 包内 `resource/` 289 vs `dist/B/resource` 289 | 逐文件哈希 **0 处不同** |
| 包内 `scripts/` 5 vs `dist/B/scripts` 5 | 逐文件哈希 **0 处不同** |
| 包内 `tools/` 2 vs `dist/B/tools` 5 | 逐文件哈希 **0 处不同**；仅按 `PRUNE_GLOBS` 去掉 `test_lastwar_confirm_dialog.py` / `test_lastwar_team.py` / `fixtures/` |
| 包内 `plugins/`、`default/` vs `dist/B` | 逐文件哈希 **0 处不同** |
| 包内 `interface.json` | version 1.0.6.3 / task 29 / group 7 / option 103 |
| OCR 三件 | det.onnx 4731945 / keys.txt 26249 / rec.onnx 10816419，均在内 |
| `config/` | 6 项（arena_settings / chip_target / config / maa_option / orders_source.example / purchase_whitelist）；无 `instances`、无 `device_identity.json`、无 `task_memory`、无 `jdc_state.json` |
| 配置与文本泄漏扫描（json/bat/md/txt/yaml/xml/cfg/ini，关键字：用户名 / `16416` / `device_identity` / `C:\\Users\\`） | **0 命中** |
| 包内壳启动 | 日志 `pkg/logs/log-20261130.log` 读到「**资源版本：1.0.6.3**」，读到后结束进程 |

## 已知局限

- 包内不带 `tools/` 校验脚本（只发 `export_diagnostics.py` 与其测试，`agent/diagnose_export.py` 需要前者在 `<app>/tools/` 下）。
- 「历战试炼撤人认人」（P-269）仍未修：撤人后靠队伍页 5 槽 OCR 做集合 diff，真机偶发只读出 3/5 → 认不出撤掉谁 → 换队失败并可能把队伍留在 4/5。**1.0.6.3 出包时该问题未修复**，用户侧遇到时收尾还原会尝试按流水/基线补回，补不回来会明确报「收尾还原队伍失败」。
- P-270（勾选格有队员+空地时补位）只过了离线测试，真机换队分支本轮未复现（本期阵营任务已全清、计划 0 项）。
- 壳仍是 1.0.6 程序集（`libs/` 与根程序集沿用上一包）；日志「程序版本：v1.0.4」正常。
- `config/` 沿用 1.0.6.2 模板，`Instances.LastActiveName` 等字段是上一包生成时的值，属预期。
- staging 目录被壳启动过一次，会多出 `logs/`；zip 是在此之前打的，包里不含 `logs/`。

## 回滚

- 删除 `work/release/MaaCrossCoreX-win-x64-v1.0.6.3.zip` 与说明即回到 1.0.6.2，不动仓库。
- `.tmp/release-1063/` 可随时删除。

## 待定

- 1.0.6.3 是否发测试群由用户决定。
- P-269 双轨方案（详情页逐格认人 + 战力基线 fail-closed）待落地后再出 1.0.6.4。
