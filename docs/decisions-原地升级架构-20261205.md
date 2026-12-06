> 权威级别：权威结论

# 决策记录：MaaCrossCoreX 全场景原地升级架构（2026-12-05）

## 结论

1. **统一升级协议（`update-manifest.json`）**：
   - 每个公开 GitHub Release（`GJQ1024/MaaCrossCoreX/releases/tag/vX.Y.Z`）除完整包 `MaaCrossCoreX-win-x64-vX.Y.Z.zip` + `.sha256` + `THIRD-PARTY-NOTICES.txt` 外，同时附带：
     - `update-manifest.json`（`schema_version: 1`）：声明最新版本、发布时间、更新说明摘要、`full_package`（文件名 / URL / 大小 / SHA-256）、`patches[]`（从旧版本 `from_version` 升级的差分包 `MaaCrossCoreX-patch-vA-to-vB.zip`，含 `apply_mode`、`touches_python`、`deleted_paths[]`、SHA-256）、以及 `config_policy`（分层保护与官方规则文件历史白名单指纹）。
     - 1～3 个高频历史基线（如 `v1.0.8`、`v1.0.9`）到当前版本的增量包 `MaaCrossCoreX-patch-vA-to-vB.zip` + `.sha256`；更早版本自动回退下载 `full_package` 并在本地走同一套原地覆盖与配置保护逻辑。
   - **已发版 `v1.0.9` 兼容桥接**：保留并由发布脚本可选生成 `resource-pack-latest`（`resource-pack.json` + `resource-pack-<ver>.zip`）一次，以便尚未装上新壳的 `v1.0.9` 用户通过既有 `ResourcePackUpdater` 收到提示。

2. **国内网络加速与完整性硬门禁**：
   - 检查更新优先请求 GitHub Releases `latest` 的 `update-manifest.json` 直链（不消耗 GitHub API 60 次/小时匿名配额；直连失败自动按链路回退，API 仅作兜底）。
   - 下载链路按「用户自定义镜像前缀（若填）→ GitHub 直连/系统代理 → 内置 GitHub Release 文件加速镜像队列」自动测速回退，支持 HTTP Range 断点续传与单节点超时快速切换。
   - **强制 SHA-256 校验**：任何镜像或直连下载的 ZIP 字节流落盘后，必须与 `update-manifest.json`（或 `.sha256`）中的 SHA-256 100% 一致方可进入解压阶段；不匹配立即丢弃并切换下一节点，彻底阻断镜像投毒、HTML 报错页伪装或断流半包。

3. **双模原子应用器（免外部独立二进制）**：
   - **模式 1：进程内热升级（`apply_mode = "hot"`）**
     - 触发条件：变更集仅涉及 `resource/`、`agent/`、`scripts/`、`tools/`、`interface.json`、顶层文档（不含 `.exe` / `.dll` / `runtimes/` / `MaaAgentBinary/` / `python/`）。
     - 流程：停止所有运行中的 `MaaProcessor` 任务与 Python Agent 子进程 → 解压到 `temp/inplace_stage/` → 执行分层 `config/` 保护合并 → 将被覆盖/删除的旧文件备份到 `temp/inplace_backup/`（文件级替换，不整目录 `Directory.Move` 以防句柄占用）→ 原子替换并清理 `deleted_paths`（失败自动全量回滚）→ 刷新 `MaaProcessor.Interface = null` 并调用各实例 `InitializeData()` 热重载，无需重启界面。
   - **模式 2：跨进程重启替换（`apply_mode = "restart"`）**
     - 触发条件：变更集包含 `MaaCrossCoreX.exe`、`libs/*.dll`、`runtimes/`、`MaaAgentBinary/` 或 `python/` 等宿主运行期锁定的二进制。
     - 流程：壳进程完成下载、SHA-256 校验与解压至 `temp/inplace_stage/` → 写出 `temp/pending-update.json` 事务清单 → 拉起内嵌 Python 执行 `tools/updater_apply.py`（仅当 `touches_python = true` 时先把最小 Python 运行时复制到 `%TEMP%\mccx-up-<id>\python` 再拉起，避免自锁）→ 主程序优雅退出 → `updater_apply.py` 等待父 PID 退出后，按事务清单备份旧文件、应用新文件（含 3 层 `config/` 策略与 `deleted_paths`）、写完成标记并拉起新 `MaaCrossCoreX.exe`；任意一步异常自动从 `temp/inplace_backup/` 回滚后再拉起旧程序。
     - **启动自检兜底**：`Program.Main` 启动最早期调用 `InPlaceUpdater.RecoverPendingUpdate(AppPaths.InstallRoot)`，若发现中断遗留的 `temp/pending-update.json` 则完成回滚或收尾清理，保证永不留半残目录。

4. **用户配置与运行数据三层保护（零丢失承诺）**：
   - **Tier 1（绝不触碰）**：`config/config.json`、`config/instances/**`、`config/device_identity.json`、`config/maa_option.json`、`config/resource_stats/**`、`config/task_memory/**`、`config/job_next/**`、`config/alien_shop_week_*.json`、`config/chip_synth_filter_*.json`、`config/limited_trade_*.json`、`logs/**`、`debug/**`、用户自定义 `appsettings.json` —— 即使完整包内含同名默认文件，应用器也一律跳过，100% 保留用户本地文件。
   - **Tier 2（仅缺省补齐）**：`config/arena_settings.json`、`config/chip_target.json`、`config/orders_source.example.json` 等模板配置 —— 本地不存在时写入默认模板，本地已存在则原样保留。
   - **Tier 3（官方规则智能合并）**：`config/purchase_whitelist.json` —— 比对本地文件 SHA-256（含去 BOM/CRLF 归一化指纹）是否属于历代官方默认版本白名单；若用户未改过则平滑升级为新版规则，若用户手工定制过则保留用户文件并将新版另存为 `config/purchase_whitelist.json.new` 供对照。

5. **极简统一 UI 与版本号对齐**：
   - 根治历史壳版本（`v1.0.4`）与 `interface.json` 版本（`1.0.9`）分叉展示：对外统一展示发行版号（优先取 `interface.json` 版本，编译出包时同步对齐 `MFAAvalonia.Desktop` 版本号）。
   - 「软件更新」设置页收敛为单一清晰卡片：**当前版本展示**、**「检查更新 / 一键升级」主按钮 + 进度条**、**「启动时自动检查更新」开关**、**「自动静默完成轻量热更新」开关**、以及折叠的**「下载加速源设置（自动回退 / 自定义镜像前缀）」**；隐藏已停用的 MirrorChyan CDK、内测/公测通道下拉框及令人困惑的「资源更新 vs 软件更新」双按钮。

## 理由

- 既有 `VersionChecker.UpdateMFA` 仅打开浏览器跳转 GitHub Releases，`ResourcePackUpdater` 又因严苛的 `interface.json` 指纹锁无法覆盖 `interface.json` 变更（如 `v1.0.8 → v1.0.9`）与壳二进制升级，导致用户每次升级都需重下 ~289 MB 整包并手工搬迁 `config/`。
- 依托 GitHub Releases 静态资产 + 多镜像前缀回退 + 强制 SHA-256 校验，零服务器运维成本即可解决国内直连不稳定与安全校验问题。
- 复用包内自带的嵌入式 Python 充当跨进程替换器，无需额外维护与签名第二个 `.exe` 更新器（原 `MFAUpdater` 已废弃且为 `net8.0`）。

## 待定与维护约束

- 后续每次正式发版统一使用 `tools/release/build_release_assets.py` 一步产出完整包、差分包与 `update-manifest.json`，并由 `tools/release/verify_package.py` 校验资产哈希与配置保护契约。
- 内置加速镜像列表维护在 `InPlaceUpdateMirrorCatalog` 中，若外部公益镜像失效，用户仍可通过直连/系统代理或自定义镜像前缀完成下载，且 SHA-256 硬门禁保证任何失效镜像返回错误页时会被安全拒绝并切源。
