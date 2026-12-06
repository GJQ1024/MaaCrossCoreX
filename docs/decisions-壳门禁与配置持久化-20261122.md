> 权威级别：权威结论

# 决策记录：壳侧设备门禁与配置持久化（2026-11-22）

> 对应台账 P-131（配置写入）/ P-132（设备门禁 fail-open）/ P-149（配置读坏 → 门禁 fail-open）。
> 这份文件只记「已经拍板的结论 + 理由 + 仍未定的事」。代码位置与实测数字在 `docs/device.md`「设备门禁」节、
> `docs/问题登记-已修复.md` 对应行里，不在这里重复。

## 1. 结论（已定，后续改动以此为准）

| # | 决策 | 理由 |
|---|---|---|
| 1 | 设备门禁「唯一才放行」：0 台 / ≥2 台 / 扫描结果对不上 / 目标离线，一律拒绝起跑，**没有手选旁路** | 离线快照对象会经 `CurrentDevice` setter 落进 `Processor.Config.AdbDevice` 并回写实例配置，等于把「不是设备的东西」变成下一轮真实的拨号目标；手选旁路等于把这个口子重新打开 |
| 2 | 未保存目标时，扫描**恰好 1 台**才自动选中；≥2 台必须人工选（旧的「取列表第一台」已删除） | 「取第一台」是静默赌运气；恰好 1 台时是唯一解，可以自动 |
| 3 | 扫描证据 **120 秒**保鲜期，过期先重扫再判 | 设备列表会变（模拟器重启、USB 重插），用过期快照做放行判断等于用旧事实做新决定 |
| 4 | 配置读坏 ≠ 没配置目标：`AdbDevice` 存在但解析失败时**硬失败**（headless 退出码 3 / GUI 拒绝起跑），日志必须出现「设备配置存在但无法解析…已拒绝启动」 | 「读不出来」和「没配」是两件事，混为一谈就会退化成自动选一台 |
| 5 | UInt64 标志枚举越界按 `All` 钳位并告警，**不得因此丢掉 AdbSerial** | 枚举位不认识是版本问题，身份字段丢了才是连错设备的根因 |
| 6 | 拦截点唯一：`StartTask` → `Processor.Start()` 之前；`StartupSoftware` 路径推迟到 `MaaProcessor` 里做同样的硬失败 | 两处各判一次会漂移；写在启动软件分支前面的守卫会被「没有前置任务」短路掉（原缺陷） |
| 7 | headless（`-q` / `--autostart`）被门禁拒绝 → 进程**退出码 3**；GUI 只拒绝起跑、不退出进程 | 脚本侧需要一个可判断的信号；GUI 退出会把用户窗口关掉 |
| 8 | 端口 / 序列号只允许来自运行时（`Config.AdbDevice.AdbSerial`），任何地方不得写死 16416 / 16384 | 写死端口在换设备后是「连到别的游戏」的静默事故 |
| 9 | 配置写入必须原子且失败可见：`SaveJson` 返回成功/失败、失败带文件名与异常摘要；迁移 / 重命名 / 删除实例时**写失败即中止且不删源数据**；设备设置保存失败只提示，任务启动随带的保存失败不中止 | 原来的顺序是「先删 key 再重写」，重写失败即数据丢失；失败静默会让人以为存上了 |
| 10 | 本轮**不动** launcher 与 `launch-automation.ps1`（它非原子重写 `default.json`，且 `Start-Process` 不看壳退出码） | 改它需要连带走一遍「脚本 → 壳 → 子进程」的退出码契约，属于独立一轮 |

## 2. 生效状态

- 源码：已改并在 `dist/B` 提交（`caba38da` P-131/P-132、`09ecc2e8` P-149），`dotnet test` 通过 76 例。
- **二进制未部署到 `install/`**：现网跑的仍是旧壳。退出码 3 只在受控副本里实测过（不存在的 adb 路径 + `127.0.0.1:1`）。
- 未验证：门禁通过 → 跑任务 → 退出码 0 的正例；GUI 下 `--autostart` 不带 `--quit-after-run` 不关进程（仅代码路径）；迁移中途写失败的故障注入（只做了代码级保证，没做实机复现）。

## 3. 待定

1. **launcher / `launch-automation.ps1`**：什么时候把「非原子写 default.json」和「不看壳退出码」一起改掉？改之前脚本侧看不到门禁拒绝。
2. **二进制重建与部署**：`install/` 现网目录何时换成这批改动？换之前以上 10 条对用户都不生效。
3. **手动「自定义 ADB 设备」弹窗**：当前仍可塞入未扫描过的对象，靠起跑门禁拦住。是否要在弹窗层就拒绝，取决于产品对这入口的定位。
4. **`SaveJson` 跨线程分支**：为保证拿到真实结果，已从 `Dispatcher.Post` 改成同步 `Invoke`；理论上存在「调用线程自己就是 UI 线程的等待者」死锁风险，未见实例，需要一次真实的高频保存压测才能排除。

## 4. 追加决策：壳源码仓与部署目标（2026-11-24）

| # | 决策 | 理由 |
|---|---|---|
| 11 | **壳侧改代码一律在 `dist/B` 做**；`work/MFAAvalonia`（下称 S）视为落后副本，只作参照 | S 停在 `c403d6f6`，而 `dist/B` 已在其上叠了 4 个提交（`caba38da` P-131/P-132、`09ecc2e8` P-149、`5c08e8ae` P-162/P-163、`17d8b457` P-181），且这 4 个提交**任何 remote 都不含**（`git branch -r --contains` 为空）。在 S 上改等于把 `Helper/TaskDragLogic.cs`、`TaskQueueLayoutLogic.cs`、`DeviceTargetGate.cs` 等 7 个 B 独有文件的修复踩回去 |
| 12 | 需要把改动搬到 B 时，用补丁移植 + `git apply --3way`，**不许整目录覆盖** | 2026-11-24 移植 P-181 实测 11 个文件里 6 个冲突（5 份 resx 双侧追加、`TaskQueueViewModel.cs` 起跑链路）；整目录覆盖会静默丢掉 B 的 P-132 门禁 |
| 13 | 部署目标 = `dist/B` 根（`MaaCrossCoreX.exe` + `libs/`）；`install/` 与 `dist/A` 只装资源包，没有 exe | 实测全仓 `dir /s /b MaaCrossCoreX.exe`：只有 `dist/B` 根、`dist/B/bin/**`、`work/MFAAvalonia/bin/**` 与 `.tmp/` 构建目录；`install/`、`dist/A` 根下只有 agent/resource/config/default/interface.json |

**生效状态（2026-11-24）**：P-181 已按本决策移植进 `dist/B`（`17d8b457`），`dotnet publish` 产物覆盖到 `dist/B` 根，`MaaCrossCoreX.exe` 285696 B / sha256[:16] `4723c4dd9a1eee6b`，旧二进制备份在 `.tmp/backup-shell-p181-deploy-20261124-102901/`。**该目录此前没有 exe**，所以这是这批壳改动第一次真正落地到可分发的装配目录。

## 5. 追加决策：S 与 B 合流（2026-11-24）

| # | 决策 | 理由 |
|---|---|---|
| 14 | 合流方向 **B → S**，方式 `git merge --ff-only`；**禁止 S → B** | `git -C B merge-base --is-ancestor c403d6f6 HEAD` exit 0 ⇒ S 的 HEAD 是 B 的祖先，B 在 S 之上独有 6 个提交（`5c08e8ae` P-162/163、`09ecc2e8` P-149/132、`caba38da` P-131/132、`17d8b457` P-181、`9ee37cd4` P-181 测试、`d42aaad3` P-174）。S 侧唯一「多出来的」是未提交工作树，逐一比对 B HEAD 全是旧版（`LangKeys.cs` 为例：B 是超集，多 `TaskDragRejected*`/`DeviceGate*` 6 个键） |
| 15 | S 的旧未提交 WIP **不并入**，只备份留存：stash `stash@{0}` + `.tmp/backup-S-worktree-20261124/`（`S-worktree.patch` + 9 个文件副本） | B HEAD 是这些改动的超集，硬塞回去只会把 P-132 门禁与 P-181 校验踩掉；留 patch 是为了万一发现 S 侧有独有逻辑可回查 |
| 16 | 合流前必须处理**未跟踪文件撞车**：S 的 `MFAAvalonia/Helper/TaskOptionValidation.cs`、`MFAAvalonia.OptionDefaults.Tests/TaskOptionValidationTests.cs` 未跟踪版本会阻止 ff | 这两个是 B 在 `17d8b457` 里新建的文件，S 里还留着早期手写版本（5421/5423 B vs B 的 5563/6366 B）。已备份后删除再 ff，否则 `error: The following untracked working tree files would be overwritten by merge` |

**执行结果（2026-11-24 23:20）**：S 已 fast-forward 到 `d42aaad3`，`git status` clean，`rev-list --left-right --count HEAD...d42aaad3` = `0 0`；S 的 `stash list` 保留一条 `S WIP before ff to B d42aaad3`。**从此 S 与 B 同源同版本**，「壳改在 B 做」的约束不变，S 只作参照/构建副本。

**构建与测试（2026-11-24 23:23–23:31，环境 `TEMP`/`TMP` 指 ASCII 目录、dotnet 10.0.404）**：`dotnet build MFAAvalonia.sln -c Release` **0 错误 / 42 警告 / 2m06s**；`dotnet test` 两套 —— `MFAAvalonia.Core.Tests` **118/118 通过**、`MFAAvalonia.OptionDefaults.Tests` **65/65 通过**（均 0 失败 0 跳过）。⇒ 合流后的 S 是可构建可测的，不再只是「能 ff」。

**仍未定**：这批提交何时推到 `public` remote（`GJQ1024/MaaCrossCoreX-Shell`）。

## 6. 追加决策：本地 `dist/B` 的运行前提（嵌入式 Python 运行时）（2026-11-24）

| # | 决策 | 理由 |
|---|---|---|
| 17 | 在开发机上跑 `dist/B` 的壳（含 pretask、agent）前，必须先把发布暂存的运行时拷进去：`robocopy work/publish-staging/pkg/stage/python dist/B/python /E`、`robocopy work/publish-staging/pkg/stage/MaaAgentBinary dist/B/MaaAgentBinary /E` | `dist/` 整目录被 `.gitignore:452` 忽略、只随发布 zip 带 `python/`，所以源码仓形态的 `dist/B` 天生没有解释器；壳日志表现为 `pretask failed: An error occurred trying to start process '…\dist\B\python\python.exe'`（用户 2026-11-24 23:45 截图）。`assets/interface.json` 的两条 pretask 都用 `"exec": "../../python/python.exe"`（`自动启动 MuMu 12` → `agent/ensure_mumu.py`、`设备横屏预检` → `scripts/pretask_landscape.py --apply`），`agent` 段是 `./python/python.exe -u ./agent/main.py` |
| 18 | 壳的实例配置里 `AdbDevice.ScreencapMethods` / `InputMethods` **可能是枚举名而不是位掩码整数**；任何读这两项的非壳代码都必须兼容名字，不许直接 `int()` | MFA 用 `AdbInputMethods` 枚举 + JSON 枚举名（`MFAAvalonia.Core.Tests/AdbDeviceJsonTests.cs:25` 断言写 `"InputMethods":"All"`）；现场配置实测是 `"ScreencapMethods":"EmulatorExtras"`、`"InputMethods":"Default"`。`ensure_mumu.py` 旧实现 `int(...)` 直接 ValueError 打断整条 pretask（P-193） |

**运行验证（2026-11-24 23:5x）**：补齐 `python/` 与 `MaaAgentBinary/` 后，`dist/B/python/python.exe -c "import sys,maa,numpy,PIL,packaging"` 全部导入成功；按壳的方式跑 `dist/B/resource/base> ..\..\python\python.exe ..\..\agent\ensure_mumu.py` 从 `ValueError` 变为 **EXITCODE=0**、`[3/3] MuMu 与 ADB 已就绪（不开游戏）`，实例配置被正常改写（`AdbSerial=127.0.0.1:16416`、`RememberAdb=true`、`InputMethods` 仍为 `"Default"`）。

## 7. 追加决策：任务列表的组拖拽与「顺序一变就落盘」（2026-11-25）

| # | 决策 | 理由 |
|---|---|---|
| 19 | 组标题挂在**组内第一项的同一行**（`DragDropExtensions.TryGetGroupDrag` 要求该项 `IsGroupHeader=true` 且 `QueueGroupName` 非空），拖组就是「按 `QueueGroupName` 收本组 → 从高到低 RemoveAt → 整块 Insert」；单行路径遇到 `IsGroupHeader` 直接拒绝并提示，不许当普通任务搬 | 组标题不是独立行，一旦单行路径把它连同首个子项搬进别的组，列表会同时丢一个组标题、少一项归属；2026-11-25 合成拖拽把「日常」里的「基建」拖到 index 1 就是这个形态 |
| 20 | 落点判定用**两趟扫描**（`ResolveDropTarget`）：先 `gap <= span.FirstIndex` → 插到该组之前；再 `FirstIndex < gap <= LastIndex` → 插到该组之后；都落空 → 插到最后组之后 | 单趟写法把「组尾+1」判成 after，首轮单测 130/132（缝隙 1 期望 `("B",false)` 实得 `("A",true)`）；两趟后与「拖到组标题=插到它前面」的直觉一致 |
| 21 | 顺序落盘以 **`TaskItems`** 为准（`InstanceConfiguration.SetValue` 立即写盘），`CurrentTasks` 只在 `TaskLoader.LoadTasks` 启动合并时重写；诊断时**不要只看 `CurrentTasks`** 就判断「没落盘」 | 两个键分工不同：`TaskItems` 是 interface 项快照（UI 重启后按它排序），`CurrentTasks` 是 `任务名<|||>entry` 记忆（用于增量合并/删除记忆）。2026-11-25 我一度只看 `CurrentTasks` 未变，误判「拖了不落盘」 |
| 22 | `TaskQueueViewModel` 构造期对 `TaskItemViewModels.CollectionChanged` 做**幂等订阅**（先 `-=` 再 `+=`），并在落盘后记录 `[任务顺序] 落盘 action=… count=… err=LastSaveError` | 集合实例会被整体替换（`RootView.axaml.cs:591`、`Instances.cs:725`），旧构建替换后订阅丢失 ⇒ 拖动真的不落盘（同一拖动在旧 dll 下 0 次 mtime 变化，新 dll 下 92 条落盘日志） |

**验证（2026-11-25 01:36–01:48，dist/B 提交 `5f36f022` / `8cd18437` / `db5b95a7`）**：合成鼠标事件把「周常」整组拖到「商店购买」之前 —— 日志 `[任务拖动] 开始拖动 index=21 item=创生微粒刷取 isGroup=True group=周常` → `收到 Drop` → `整组移动 group=周常 insert=15 count=3`；`TaskItems` 顺序变为 `… 阈限禁区 | 创生微粒刷取 周本 碎星虚影领奖 | 商店购买_每日免费礼包 …`；重启壳后 UIA 坐标 `商店购买` 由 y=769 变为 y=863（被整组下移 3 行）⇒ 持久化成立。构建 0 错误（34 警告存量），`MFAAvalonia.Core.Tests` **132/132**、`MFAAvalonia.OptionDefaults.Tests` **65/65**；部署产物 `libs/MFAAvalonia.Core.dll` 3695104 B / sha256[:16] `5fa2f4b74a5250f4`。`周本` 不显示是 P-172 给它加的 `resource:["隐藏"]`，与本轮无关。

**仍未做**：组的新建/改名仍写死在 `QueueGroupName` 上（P-164）；真实鼠标拖拽手感由用户 2026-11-25 确认为「可以，没问题」。

## 8. 追加决策：任务分组可自定义（P-164）（2026-11-25）

| # | 决策 | 理由 |
|---|---|---|
| 23 | 分组自定义**只动已有的「分组覆盖」通道**（`DragItemViewModel.SetQueueGroupOverride` / `GetPersistableInterfaceItem`），不新增「分组表」配置项；`assets/interface.json` 一行不改 | P-162 已经把「每个任务属于哪组」做成任务副本上的覆盖字段；再引入独立组表会与它形成两套真源，改名/删除同步必错。落盘走 `GetPersistableInterfaceItem()`（不是 `InterfaceItem`），否则覆盖直接丢 |
| 24 | 分组改动**必须自己写盘**：`PersistTaskGrouping(vm)` 直接 `SetValue(ConfigurationKeys.TaskItems, …)` | 分组只改任务副本的字段，`TaskItemViewModels` 集合本身没变 ⇒ 不触发 `CollectionChanged` 的自动落盘（P-162③ 那条只覆盖顺序变化） |
| 25 | 组名规则集中在纯逻辑 `TaskGroupNamingLogic`：长度上限 32（**超长拒绝，不截断**）、`Normalize` 折叠首尾/连续空白与全角空格、改名撞到既有组名 = 并组（不是报错）、`SameGroup` 忽略空白差异 | 纯逻辑好写单测（24 例），也避免「输入框截断成半截名字」这种用户看不见的数据变形；撞名并组符合用户「把 A 组并进 B 组」的直觉 |
| 26 | 「取消分组」= 组内任务全部退回**不分组**（`SetQueueGroupOverride(null)`），任务本身一个都不删、位置也不动 | 与右键菜单「不分组」同义；删任务属于「删除」，不能藏在分组操作里。位置不动是当前模型的自然结果——未分组的项不出表头（`TaskQueueLayoutLogic.ComputeGroupHeaders`），所以它会显示在上一组块内，**这是已知的视觉歧义**，要不要改成「移到顶部未分组区 / 渲染『未分组』表头」等用户拍板（2026-11-25 用户 m08372 拍板：渲染表头，见第 9 节） |

**实现面（dist/B，提交见下）**：新增 `MFAAvalonia/Helper/TaskGroupNamingLogic.cs`、`MFAAvalonia.Core.Tests/TaskGroupNamingLogicTests.cs`（24 例）、`MFAAvalonia/ViewModels/UsersControls/TaskGroupNameDialogViewModel.cs`、`MFAAvalonia/Views/UserControls/TaskGroupNameDialogView.axaml(.cs)`；改 `TaskQueueView.axaml`（组标题 `Border.ContextMenu` + 任务菜单插「移动到分组」）、`TaskQueueView.axaml.cs`（`TaskGroupMenu_OnOpening` / `RenameTaskGroup` / `ClearTaskGroup` / `MoveTaskToGroupTarget_OnClick` / `RebuildMoveToGroupMenu` / `PersistTaskGrouping`；`ApplyTaskMenuEnabledStates` 改实例方法并把「移动到分组」插在下标 5，断言放宽到 `Count >= 7`）、`TaskQueueViewModel.cs`（`MigrateTaskGroupExpandedState` / `ResolveTaskGroupDisplayLabel`）、`App.axaml.cs`（注册弹窗视图）、`Helper/LangKeys.cs` + 5 个 `Assets/Localization/Strings*.resx`（各 +7 键）。

**实机验证（2026-11-25 02:17–02:26，`D:/Trae-CN/MAA/.tmp/ui7.ps1` 用 UIAutomationClient 取真实矩形 + SendInput 绝对坐标，驱动 dist/B 壳）**：右键「日常」→ 菜单读出 `重命名分组 | 187,285 113x40`、`取消分组 | 187,326 113x40`；重命名成「自动化日常」后组标题立即改名、9 个日常任务仍在组内，`config/instances/default.json` 的 `TaskItems` 10 项写成 `"group":["自动化日常"]`，**重启壳后仍是「自动化日常」**；任务右键「每日探索」读到 7 项菜单含「移动到分组」（`189,543 210x40`），子菜单列出 `活动 / 商店购买 / 周常 / 账号切换 / 关闭游戏 / 新建分组… / 不分组`（当前组不列）；「新建分组…」输入「夜班」→ 保存 → 新组头出现在该任务原位、配置写 `"group":["夜班"]`；右键「夜班」→「取消分组」→ 组头消失、该任务退回不分组（配置里 `group` 字段被删）；空名保存被拒并留红字「分组名不能为空，且最多 32 个字符」。构建 `dotnet build MFAAvalonia.sln -c Release` **0 错误 / 42 警告**，`MFAAvalonia.Core.Tests` **156/156**（132 基线 + 24 新增）、`MFAAvalonia.OptionDefaults.Tests` **65/65**；部署 `dist/B/libs/MFAAvalonia.Core.dll` 3712000 B / sha256[:16] `BD0DCF6187D47EFD`（旧件留在 `.prev`）。

**仍未定**：①「取消分组」的视觉歧义（见决策 26）要不要修、修成哪种；②这批壳提交何时推到 `public` remote（`GJQ1024/MaaCrossCoreX-Shell`）。

**补充（2026-11-25 02:32 收尾时实测）**：分组归属的**真源是 `config/instances/<实例>.json` 的 `TaskItems` 快照**，不是 `interface.json`。`TaskLoader` 只在任务**首次从 interface 加入**时带上 `InterfaceItem.Group`；一旦快照里某一项没有 `group` 字段，重启后它就是「不分组」，**不会回落到 interface 的默认组**。我收尾时把 10 个日常任务的 `group` 删掉（想「还原成默认」），结果壳起来后「日常」组头整组消失、10 个任务全变不分组；补回 `"group":["日常"]` 才恢复（前后帧 `.tmp/shell-smoke/p164_restored.png` 无组头 vs `p164_restored2.png` 有组头）。**决策 27：任何批量改分组都只走壳的 UI/覆盖通道，不要手改快照字段来「还原默认」**；要回到默认组，就用「移动到分组 → 日常」。

## 9. 追加决策：未分组区渲染「未分组」表头（P-164 方案 C）+ UI 验收不抢焦点（2026-11-25）

用户 m08372 原话：「C 给未分组区渲染一个“未分组”表头」「然后你的操作可以不抢焦点吗」。

| # | 决策 | 为什么 |
|---|---|---|
| 28 | 未分组项只要是「一段连续未分组区」的第一项就出表头，文案取 `TaskGroupUngrouped`；**贴着列表顶部那一段不标** | 决策 26 遗留的歧义（取消分组后任务看起来仍属上一组）靠这个消除。顶部那一段是默认位置（启动游戏这类），标上去只是多一行噪音；而且全表都没分组时保持一条平铺列表，和以前的观感一致 |
| 29 | 「未分组」表头**不可折叠**：判据做成纯函数 `TaskQueueLayoutLogic.IsGroupCollapsible(isGroupHeader, groupName)`，XAML 的折叠箭头 `Panel` 绑 `DragItemViewModel.IsGroupCollapsible` | 折叠它会把一堆本来就没归类的任务一起藏起来；而且折叠状态按组名存，`null` 没地方存。隐藏箭头也避免「看着能折叠、点了没反应」 |
| 30 | 验收壳 UI 一律**不抢焦点**：只读用 `AutomationElement` 取矩形 + `PrintWindow(h, hdc, 2)` 截图；需要点击时优先 UIA Pattern，不再用 `SetWindowPos(HWND_TOPMOST)` / `SetForegroundWindow` + `SendInput` | 用户 2026-11-25 02:36 明确抱怨抢焦点；TOPMOST + 抢前台会打断用户手上正在做的事。启动/重启壳本身会抢一次焦点（进程行为，刹不住），要在汇报里说明 |

**实现面（dist/B，提交 `1c68bdee`）**：`MFAAvalonia/Helper/TaskQueueLayoutLogic.cs`（`ComputeGroupHeaders` 增加未分组段判定 + 新增 `IsGroupCollapsible`）、`MFAAvalonia/Helper/ValueType/DragItemViewModel.cs`（`IsGroupCollapsible` 转发纯判据；`IsGroupHeader` 变化与 `SetQueueGroupOverride` 都发通知）、`MFAAvalonia/ViewModels/Pages/TaskQueueViewModel.cs`（`RefreshTaskGroups` 给未分组表头填 `LangKeys.TaskGroupUngrouped`，不再把 `null` 当组名去查 interface）、`MFAAvalonia/Views/Pages/TaskQueueView.axaml`（箭头 `Panel` 加 `IsVisible="{Binding IsGroupCollapsible}"`）、`MFAAvalonia/Helper/LangKeys.cs` + 5 个 `Strings*.resx`（`TaskGroupUngrouped`：未分组 / Ungrouped / 未分類 / 미분류 / 未分組）。单测 `MFAAvalonia.Core.Tests/TaskQueueLayoutLogicTests.cs` +4 例。

**验证（2026-11-25 02:41，全程不抢焦点）**：起壳后 `PrintWindow` 截图 `.tmp/shell-smoke/c_00_start.png`（1936x1216）里「周常」组 3 项之后出现「未分组」标签、`主线刷取 / 历战试炼 / 新手教程` 归在它下面；UIA dump（`.tmp/c_dump1.txt`）实测「未分组」是 `Text|未分组|90|1085|518|16`，而命名组表头是 `Text|周常|110|991|498|16`、`Text|日常|110|261|498|16` —— x 少 20px、宽多 20px，正是箭头 `Panel` 隐藏后文字左移的量，证明这个表头没有折叠箭头。`dotnet build MFAAvalonia.sln -c Release` 0 错误 / 42 警告；`MFAAvalonia.Core.Tests` **160/160**（基线 156 + 4）、`MFAAvalonia.OptionDefaults.Tests` **65/65**；部署 `dist/B/libs/MFAAvalonia.Core.dll` 3713024 B / sha256[:16] `908c768aa323733f`。

**已知限制**：把某个组拖到「未分组」表头上仍按「落点在命名组之间」处理（`TaskGroupDragLogic.EnumerateSpans` 跳过空组名），不会把整组变成不分组；要取消分组请走组标题右键「取消分组」。
