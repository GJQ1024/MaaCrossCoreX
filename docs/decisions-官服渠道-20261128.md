> 权威级别：权威结论

# 官服渠道启动错包（P-232）定案：包名只由资源包决定

> 落地：2026-11-28 · 代码改动与本文件的实机证据来自主会话；本轮补测试、文档、门禁（交接见 `.tmp/ledger/p232.md`）

## 结论

1. **包名只有一个来源：实例「资源」（官服 / B 服）。** 资源 path 末尾叠加的 overlay 目录（`resource/official` 或 `resource/bilibili`）决定 `启动游戏` 与 `关闭游戏` / `关闭游戏_停止` 的 `package`。
2. **任务选项「游戏渠道」退役**：定义保留（旧配置里的选择项仍能解析），但所有 case 的 `pipeline_override` 全部删除，改它不再影响任何节点；label 改为「游戏渠道（已废弃，请用左上角资源选择官服/B 服）」。
3. 官服 overlay 补齐两个文件：`启动游戏`（StartApp `com.megagame.crosscore`）与 `关闭游戏` / `关闭游戏_停止`（StopApp 同包名，post_delay 2000）。B 服 overlay 补齐 `关闭游戏_停止`（StopApp `com.megagame.crosscore.bilibili`）。
4. base pipeline 的 `启动游戏.package` 保留 bilibili 作兜底（`resource/bilibili/pipeline/startup.json` 也再声明一次）；**官服包名只出现在 `resource/official/` 下**，由 `tools/test_channel_resource_bundle.py` 的 test_11 全仓扫描锁死。

## 为什么

- **根因是两套开关同时决定同一件事。** 资源（官服 / B 服）决定是否加载 overlay，任务选项「游戏渠道」则直接给 `启动游戏` / `关闭游戏_停止` 下发 `pipeline_override.package`。用户只切资源、选项仍停在 B服 时，任务级 override 覆盖了资源侧的一切，StartApp 起的就是 `com.megagame.crosscore.bilibili`。
- **为什么选「资源 = 单一事实源」而不是「资源变化时同步改写选项」**：同步需要持久化回配置并在每次切换时重写另一个字段，两套状态依旧并存，任何一条路径漏同步就复现；overlay 是 MaaFramework 原生的资源叠加机制，包名跟着资源走，不存在第二次写入。
- **为什么保留选项而不删除**：已发布的 `interface.json` 里用户配置存着 `游戏渠道` 的 case 名，直接删定义会让旧配置解析失败；保留定义、清空 override 是唯一能同时满足「旧配置不炸」与「选项不再能改包名」的做法。`tools/test_channel_resource_bundle.py` 的 test_03/test_04 分别锁「case 里不许再有 override」与「任务不再摊开这个选项」。
- **为什么 base 里仍写 bilibili**：base 是 B 服的历史兜底值，改动它等于把「未加载 overlay」的情形从 B 服改成官服，反而制造新的默认错包；官服靠 overlay 覆盖即可。base 只改了 `next_doc` 说明，节点行为未动。

## 改动清单

| # | 文件 | 改动 |
|---|---|---|
| 1 | `assets/resource/official/pipeline/startup.json` | **新增**：`{"启动游戏":{"action":"StartApp","package":"com.megagame.crosscore"}}` |
| 2 | `assets/resource/official/pipeline/shutdown.json` | **新增**：`关闭游戏`、`关闭游戏_停止` 均 StopApp `com.megagame.crosscore`，`关闭游戏_停止` 带 `post_delay: 2000`，两者 next 均为 `["关闭游戏_并关闭模拟器","关闭游戏_仅关闭游戏"]` |
| 3 | `assets/resource/bilibili/pipeline/shutdown.json` | **增补** `关闭游戏_停止`（StopApp `com.megagame.crosscore.bilibili`，post_delay 2000，同 next）；原 `关闭游戏` 覆盖保留 |
| 4 | `assets/interface.json` | 官服 资源 path 改为 `["{PROJECT_DIR}/resource","{PROJECT_DIR}/resource/official"]`；任务「启动游戏」option 删掉「游戏渠道」；「游戏渠道」选项定义保留但 pipeline_override 全删、label/doc 改为已废弃、cases 只剩 name |
| 5 | `assets/resource/pipeline/base/启动游戏.json`、`assets/resource/pipeline/base/关闭游戏.json` | 仅改 `next_doc`（写明包名由 overlay 决定、base 的 bilibili 是 B服兜底），节点字段未动 |
| 6 | `install/`、`dist/A/`、`dist/B/` | 上述 1–5 逐字节同步（`tools/ci/check_copies.py` 校验） |

本轮补充（不含行为改动）：

| 文件 | 作用 |
|---|---|
| `tools/test_channel_resource_bundle.py` | 12 例离线回归锁（资源 path / override 防复辟 / overlay 包名 / next / base 兜底 / 副本一致性） |
| `docs/decisions-官服渠道-20261128.md`（本文件） | 定案 |
| `docs/device.md`、`docs/用户安装.md` | 包名口径与「官服 / B 服怎么选」 |
| `docs/流程图/` | `tools/gen_task_flow.py` 重生成 |

## 验证

### 实机（主会话实测，两向）

| 资源选择 | 壳日志 / 观测 | topResumedActivity |
|---|---|---|
| 官服（配置里旧的 `游戏渠道 index=0`=B服 仍在） | `[任务管线合并] 任务#1 名称=[启动游戏] 入口=[启动_资源前] 参数=[ {} ]`（不再出现 package=bilibili）；`资源路径：…\resource,…\resource\official` | 24s 后 `com.megagame.crosscore/com.mjsdk.app.MJUnityActivity` |
| B 服 | 同样流程 | `com.megagame.crosscore.bilibili/com.mjsdk.app.MJUnityActivity` |

关键点：第一条是「旧选项仍写着 B服」的配置 —— 修复前正是这个组合起错包，修复后日志里任务参数为空、包名来自资源。

### 离线门禁

| 命令 | 结果 |
|---|---|
| `tools/test_channel_resource_bundle.py` | **Ran 12 tests OK**（绿） |
| 同一脚本对改造前快照（`MCC_BUNDLE_ROOT=.tmp/redproof-232/old`） | **FAILED (failures=11)**（红；只有 test_02 B 服 path 通过 —— 它改造前就是对的） |
| `tools/run_agent_tests.py --only channel` | 文件 1 / 通过 12 / 失败 0 / 假绿 0 |
| `tools/validate_resource.py`（`dist/B/python/python.exe`） | PASS：pipeline 47 文件 / 节点 1427 / 任务 29（WARN 为存量 target 迁移提示） |
| `tools/gen_task_flow.py` + `--check` | 重生成后 `--check 通过：文档与 pipeline 一致` |
| `tools/ci/check_copies.py` | 缺失 0 / 额外 0 / 不一致 0 |
| `tools/ci/check_docs_index.py` | 通过（无问题） |

## 回滚

```bash
# 1) 还原四个被改的资产文件（新增的 official overlay 目录直接删）
git checkout -- assets/interface.json \
  assets/resource/bilibili/pipeline/shutdown.json \
  assets/resource/pipeline/base/启动游戏.json \
  assets/resource/pipeline/base/关闭游戏.json
rm -rf assets/resource/official

# 2) 重拷副本（install/ 与 dist/ 不入库，必须按复制口径重新同步）
#    直接用 tools/install.py 的出包流程，或按 tools/ci/check_copies.py 的映射手工复制
```

再跑 `tools/ci/check_copies.py` 确认四副本一致；`tools/test_channel_resource_bundle.py` 在回滚后应当失败（这正是它存在的意义）。

## 待定

- **多账号切换仍写死 B 服包名**：`scripts/account_switch.py:98` `GAME_PACKAGE = "com.megagame.crosscore.bilibili"`，:378 `am force-stop`、:380 `monkey -p` 都用它 ⇒ 官服实例上切号会停/起错包。是否改成读资源或加 `--package` 参数，等官服切号需求确认。
- **官服首启的 3GB 更新页**：`assets/resource/pipeline/base/启动游戏.json` 的 `下载资源` `max_hit: 150`（next_doc 自述约 3–5 分钟预算），官服首次更新远超该预算，会判失败；需实机量测后调整或换判据。
- **未实机**：`关闭游戏` / `关闭游戏_停止` 的官服收尾只有静态锁（overlay 包名 + next + post_delay），本轮实机只验了启动方向；`关闭游戏_停止` 的 post_delay 2000 是否足够等退干净未单独计时。
- **未逐字段证实**：overlay 与 base 的字段级合并（base 的 `post_delay: 5000` / `max_hit: 5` 是否在官服节点上仍生效）只有「实机能起官服包」的旁证，未做运行时节点 dump。
