> 权威级别：权威结论

# 诊断包导出定案（2026-11-27）

## 结论

测试群反馈问题不再发整个 `logs/`（实测 30MB 上下）。产物两条入口，共用同一份实现：

- 包根双击 `导出诊断包.bat` → 调 `python\python.exe tools/export_diagnostics.py`；
- 壳里任务「诊断」→「导出诊断包」（pipeline `assets/resource/pipeline/base/诊断.json` 的 `诊断_导出`，
  DirectHit，不依赖设备）→ agent 动作 `export_diagnostics` → 调 `tools/export_diagnostics.py` 的
  `export(app_dir, out=None, frames=3, max_mb=40)`。

两者都产出 `logs/diagnose/MCCX-diagnose-YYYYMMDD-HHMMSS.zip`，默认 3 张失败帧、上限 40MB，
命令行结束时打印 `DIAGNOSE_EXPORT_OK <path>`（失败 `DIAGNOSE_EXPORT_FAIL <reason>` 且退出码 1）。

## 为什么是这三样

1.0.6 实机日志里验证过的最小可定位集合：

- `logs/task_failures.log`：每个失败一行（任务、节点、error 帧路径、耗时）。几千字节就能看出
  「哪一步挂、挂在哪个节点」，是定位的入口文件，整份收。
- `debug/on_error/` 最新 3 张帧：MaaFramework 只在判定失败时存帧，帧名带时间与节点名。
  3 张足够覆盖「一次跑挂几个任务」的常见情形；再多只是重复同一节点的连续失败。
- `logs/agent-<日期>.log`：agent 侧阶段记录（`diag.stage` / `diag.notify`）、自定义动作的判据读数，
  解释「为什么这个节点判失败」。只取最新一份，因为任务链通常是连续跑完的。

额外补的四类都是低成本高收益：`logs/log-<日期>.log`（壳侧资源版本、控制器、pretask 是否成功）、
`logs/task_runs/*.json` 最新 8 个（每任务的结构化结果，比读日志快）、`config/instances/*.json`
（任务顺序与选项，缺了无法复现「他勾了什么」）、`interface.json` 的 `version` 字段（对齐版本号；
整份 interface 有几百 KB 且含全部任务定义，没必要带）。

不收集的东西：`logs/maafw_archive/`（几十 MB 的原始流）、`logs/task_steps.jsonl`（逐节点流水，
体积大且可从 task_runs 反推）、`config/device_identity.json`（含 `android_id`，定位不需要）。

## 为什么脱敏这些字段

zip 直接发测试群（等于发给所有拿到包的人），三类信息必须处理，且**只改副本不改原文件**：

- `C:\Users\<名>\` → `C:\Users\<user>\`：日志与配置里大量出现本机路径，用户名属个人信息。
  注意配置是 JSON，路径里的反斜杠是转义后的双反斜杠，正则必须同时吃双反斜杠与 `/` 两种写法。
- `AdbSerial` / `ADB地址` 形如 `127.0.0.1:16416`：**保留端口**（端口用于判断模拟器实例与转发规则是否被改），
  只把 IP 后两段打码成 `127.0.*.*`。真机/内网 IP 同理。
- `android_id`（16 位十六进制）：保留前 4 位便于区分「同一台设备的不同轮次」，
  其余打码成 `****`，避免设备指纹外泄。

保留不动的：用户截图目录里的绝对路径（`MuMu共享文件夹`）原样保留——失败帧路径就指向那里，
抹掉后无法让人在本机复现同一张帧；这属诊断必需信息，接收方也是同一个测试群。

## 大小上限与丢弃顺序

默认上限 40MB（`--max-mb` 可改）。超预算时按「帧 → 大日志」顺序减少，绝不因为超限直接失败：

1. 丢弃失败帧：按 mtime **从最旧开始**丢，最新的留下（最新帧最可能对应这次报告的失败）。
2. 收紧日志尾部：`agent` / `log` 日志尾部分档从 4MB → 2MB → 1MB → 512KB → 256KB。
3. 截断 `task_runs`：单个从 1MB → 512KB → 256KB → 128KB → 64KB。
4. 整份丢 `task_runs`（最旧先），再丢壳日志，最后丢 agent 日志。

每一次丢弃/截断都写进 `diagnose/meta.json` 的 `dropped` / `truncated` 并写清原因；
宁可少收，也不让「包太大发不出去」变成新的反馈成本。

## 为什么用 bat 而不是壳内按钮

壳（MaaCrossCoreX）是 C#/.NET，本机没有 .NET SDK，壳代码改动**无法构建**，改了也发不出去。
bat 是包根一个纯文本文件，双击即走打包版 `python\python.exe`：不需要 SDK、不需要改壳、
不需要重新出包壳二进制。脚本只用标准库（打包版 `python\python.exe` 实测 3.12.10），
在 `install/`、`dist/A/` 这类没有 `python/` 的目录里会给出明确提示而不是静默失败。

## 为什么还加壳内任务

测试群多数人不会去安装目录翻 `tools/`，他们会直接开壳勾任务。pipeline 任务同样**不碰 C#**：
壳按 interface 渲染任务列表、按 pipeline 执行节点；`诊断_导出` 用 `DirectHit` 不需要截图或设备，
`action` 走 `Custom` 在 agent 侧注册 `export_diagnostics`（Python），因此没有 SDK 也能发。
两条入口共用 `export()` 一份实现（agent 用 `importlib` 加载 `tools/export_diagnostics.py`），
不存在「bat 修好了、壳里那份还是旧逻辑」的漂移。

## 验证与产物

- `tools/test_export_diagnostics.py`：22 个 unittest 用例（缺文件、latest N 选取、日期选取、截断标记、
  三类脱敏、预算触发 dropped、zip 结构、CLI 退出码与 OK/FAIL 行），打包版 python 全绿。
- 红线：只读原始日志，除输出 zip 外不写任何文件；不 commit/push、不跑 `tools/install.py`。
- 端到端冒烟：`dist/B/python/python.exe tools/export_diagnostics.py --app-dir dist/B` 产出 zip 并打印
  `DIAGNOSE_EXPORT_OK`。

## 回滚

删除 `tools/export_diagnostics.py`、`tools/test_export_diagnostics.py`、`导出诊断包.bat`、
`agent/diagnose_export.py`、`assets/resource/pipeline/base/诊断.json`，撤掉 `agent/main.py` 的两行
（import 与 `custom_action("export_diagnostics")`）、`assets/interface.json` 的「诊断」group 与
「导出诊断包」task，再 `git checkout -- docs/流程图/00-索引.md` 并删 `docs/流程图/导出诊断包.md`，
四副本同步删同名文件即可；不影响任何既有任务。
