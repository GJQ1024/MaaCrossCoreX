> 权威级别：权威结论

# 决策：壳层播报——pretask 失败绝不许播「任务已全部完成」（P-048）

> 日期：2026-11-26 · 适用范围：`work/MFAAvalonia`（壳，分支 `feat/shell-scheduler-stats`）· 关联台账：P-048

## 结论

1. `MaaProcessor.DisplayTaskCompletionMessage` 的结束语不再由 `status == FAILED` 一个条件直接决定，改为走纯函数 `TaskCompletionAnnouncementResolver.Resolve(TaskRunStatus, pretaskFailedThisRun)`：
   - 非终态（`NOT_STARTED` / `STOPPING`）→ 按「已停止」收口，**永不**播「全部完成」；
   - `FAILED` → 失败；
   - `SUCCEEDED` 且本次运行 pretask 失败过 → **失败**；
   - 其余 `SUCCEEDED` → 完成。
2. `MaaProcessor` 新增字段 `_pretaskFailedThisRun`（0/1）：pretask 的 catch 里只在 `_isTaskRunActive != 0`（确实处于任务运行上下文）时置位；`StartTask` 开头复位。
3. 因此：本次运行只要 pretask 失败过，无论上层把队列状态收敛成什么，播报都不可能是「任务已全部完成」。

## 为什么要改：当前源码仍可假成功的唯一路径

登记里写的主任务链（普通队列跑任务时 pretask 失败）**当前已不可达假成功**：

- 普通任务：`HandleDeviceConnectionAsync`（`MaaProcessor.cs:4651`）在 `tuple.Item2 == true` 时抛 `ConnectionFailedAfterAllRetriesMessage` → `MFATask.cs:135-141` 捕获 → `FAILED` → `ExecuteTasks:4098-4108` 把 Status 记 `FAILED` → 播失败。且 `tuple.Item2 == true` 时 `:4649` 不会再调 `HandleConnectionFailureAsync`，不会先抢 `_stopCompletionMessageHandled`。
- `MaaTasker == null` 的核心任务：`Invalid` → `MFATask.Run:92-114` hasFailed + `CreateMaaFWTask:4961` 的 `ContinueOnError` 默认 true → `:4112` `completedWithFailures` → `FAILED`。

真正漏网的是 **`onlyStart` 的「连接检测」启动自连**：

1. `Views/Windows/RootView.axaml.cs:487-494`：非 V3、未配 auto-start 时预入队 `Name = "连接检测"` 的 `MFATask`（`Action = vm.Processor.TestConnecting()`），随后 `vm.Processor.Start(true, checkUpdate: false)`。
2. `StartTask`（`:3998`，`onlyStart=true`）跳过 `InitializeConnectionTasksAsync` / `AddCoreTasksAsync`（`:4028-4037`），`AddPostTasksAsync(true, …)` 不再加任何任务 ⇒ 队列里只有这条「连接检测」。
3. `ExecuteTasks`（`:4088`）取出它 → `task.Run` → `TestConnecting`（`:3762`）→ `await GetTaskerAsync(token)`（`:3778`，token 为 `default`）→ `InitializeMaaTasker` → `RunPreTasksAsync` → 非零退出抛 `InvalidOperationException` → catch `:1973-1981` 记日志后 `return (null, true, false)`。
4. `TestConnecting` **忽略**这个 null（`:3780` `MaaTasker?.Controller?.LinkStart()` 短路，不抛），该 `MFATask` 记 `SUCCEEDED`（`MFATask.cs:116-117`）。
5. `ExecuteTasks` 走完循环时 Status 仍 `NOT_STARTED` → `:4111-4116` 收敛成 `SUCCEEDED` → `Stop(SUCCEEDED, …)` → `DisplayTaskCompletionMessage` 落原 else ⇒ 日志「任务已全部完成！(用时 …)」，而一条任务都没提交给 MaaFW。

与用户 1.0.5 日志现象（先「执行 PI pretask 失败」、紧接着 2 秒内「全部完成」）逐条吻合。

## 落地文件

| 文件 | 改动 |
|---|---|
| `MFAAvalonia/Helper/TaskCompletionAnnouncement.cs`（新增） | `enum TaskCompletionAnnouncement { Failed, Stopped, Completed }`、`enum TaskRunStatus`（`MFATaskStatus` 的纯逻辑镜像，测试工程链接不了 `MFATask.cs`）、`static TaskCompletionAnnouncementResolver.Resolve(TaskRunStatus status, bool pretaskFailedThisRun)`；纯函数、无 Avalonia 依赖 |
| `MFAAvalonia/Extensions/MaaFW/MaaProcessor.cs` | `:1373` 新增 `_pretaskFailedThisRun`；`:1976-1981` pretask catch 里在任务运行上下文置位（`Volatile.Read(ref _isTaskRunActive) != 0`）；`:4004-4005` `StartTask` 开头复位；`:5176-5181` 播报改用 resolver（分支体未改，只收窄 else「全部完成」的语义）；`:5242-5257` 新增 `ToRunStatus` 显式 switch（故意不用强转，新增状态编译期报错） |
| `MFAAvalonia.Core.Tests/MFAAvalonia.Core.Tests.csproj` | `:27` 把新纯函数以 `Link` 方式编进测试工程（测试工程不含 `MaaProcessor.cs`） |
| `MFAAvalonia.Core.Tests/TaskCompletionAnnouncementTests.cs`（新增） | 15 例：pretask 失败 + SUCCEEDED → 失败、失败+FAILED → 失败、成功+SUCCEEDED → 完成、`Stopped/NotStarted/Stopping` 组合、以及「pretask 失败时任何状态都不得播完成」 |

## 验证

| 项目 | 结果 |
|---|---|
| 红证（我复跑） | 把 resolver 的 `Succeeded + pretaskFailed` 分支改成直接返回 `Completed` ⇒ `dotnet test --filter TaskCompletionAnnouncementTests` **2 失败 / 13 通过**；还原后文件 sha256 与改前一致（`c77a152b…`） |
| 绿测（我复跑） | `dotnet test MFAAvalonia.Core.Tests` **175/175 通过**`（在 e3fa2f69 树上重跑，含 P-164 与「保留界面素材」开关的既有用例）` |
| 构建 | Core.Tests 0 错误；`dotnet publish MFAAvalonia.Desktop -c Release -r win-x64` exit 0（MaaCrossCoreX.dll 261632 B、libs/MFAAvalonia.Core.dll 3716608 B（与 dist/B 现有件同尺寸）） |
| 覆盖范围 | 普通任务 pretask 失败、`MaaTasker==null` 核心任务 Invalid、用户单独点「连接」（不在运行上下文，`_isTaskRunActive==0` 不被污染）三条路径的播报均按上表；pretask 成功路径零行为变化 |

## 提交与部署

| 项目 | 事实 |
|---|---|
| 壳源码权威位置 | `dist/B` 内嵌的 git 仓库（分支 `feat/shell-scheduler-stats`，HEAD `e3fa2f69`）；`work/MFAAvalonia` 是停在 `d42aaad3` 的过期克隆（缺 P-164 之后的 `e3fa2f69` 等提交），其中的 `aa75850` 是同一改动的重复提交，不用于发布 |
| 本轮提交 | `ffd6d5a5`（`dist/B` 仓库，分支 `fix/p048-announce`，基于 `e3fa2f69`，4 文件 +179/−2） |
| 构建产物 | `.tmp/pub-shellfix/`：`MaaCrossCoreX.dll` 261632 B、`libs/MFAAvalonia.Core.dll` 3716608 B（与 dist/B 现有件同尺寸，仅内容含修复） |
| 部署状态 | **未完成**：`dist/B` 的壳进程（PID 26380）正在运行，`libs/MFAAvalonia.Core.dll` 被占用（复制报 PermissionError）。关闭壳后只需覆盖 `dist/B/libs/MFAAvalonia.Core.dll` 一个文件（`MaaProcessor.cs` 编进 `MFAAvalonia.Core.dll`，`MaaCrossCoreX.dll`/exe 无逻辑变化）；覆盖前备份到 `.tmp/backup-shell-p048-*` |

## 未验证 / 已知局限

- **未真机复现**：本机没有 1.0.5 那份 `dist/B/logs/log-20261106.log`，也没有以 pretask 失败启动的设备环境；「修复生效」= 纯函数 15 例 + 读码确认接线 + 编译通过，**不是**运行时实测。
- 行为变化（有意）：`onlyStart` 启动时若 pretask 失败，原本只往日志播「全部完成」，现在会走失败分支（失败 toast + 失败日志 + 外部通知）。宁可多播一次失败，不许假报成功；若反馈打扰，可退化为「仅记日志」（一行 `if (!onlyStart)`）。
- 壳二进制已 publish，但 `dist/B` 部署与版本发布未包含在本决策内（见台账待办）。

## 回滚

`work/MFAAvalonia` 里 `git revert aa75850`；播报回到 `status == FAILED` 单条件判定（假成功路径随回滚恢复）。

## 待定

- 是否把「`onlyStart` 启动自连失败」本身升级为可见的启动失败提示（目前只体现在结束语与 `SetConnected(false)`）。
- 同类假成功是否还有其它 `onlyStart` 变体（如 `--autostart` 命令行路径）——本轮只按源码穷举到「连接检测」这一条可达链。
