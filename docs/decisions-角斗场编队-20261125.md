> 权威级别：权威结论

# 决策：角斗场编队「已满员且摆位与本次计划一致就不动队伍」（P-160 A1，2026-11-25）

## 结论

`agent/jdc_build_team.py` 的 `run()` 在编队前读 `(count, cap)` 后分两条路：

1. `team_complete(count, cap)` 为真（两者都读到且 `count >= cap`）时，调用新增的
   `team_already_as_planned(context, list_roi, formation_roi)`：把棋盘实际占格
   （`read_board_occupancy` → `board_occupied_cells`）与本次计划占格
   （`build_final_team` + `build_placement` → `plan_board_cells`，按 `placement_cells` 展开多格角色）比较。
   - 相等 → `diag.done("上阵=N/M 且摆位与本次计划一致，本轮不动作")`，`save_route_plan(planned_team)` 后直接 `return True`，**不点清空、不点任何卡**。
   - 不相等、棋盘读不到、名单不足、方案为空 → 走原来的「清空后重摆」。
2. 其余情况（未满员、计数读不到）→ 与改前一致，照旧清空重摆。

`save_route_plan(team)` 是新抽出的函数（原来写在 `run()` 末尾的 TAG 段）：算出 TAG 路线并写
`jdc_route_scores / jdc_route_tags / jdc_route_names / jdc_phase=JDC_PHASE_ROUTE` 后落盘。
跳过清空时也必须调用它，否则后续推关拿不到路线优先级。

## 为什么这么判

- 改前的破坏性：只要「上阵 > 0」就先 `clear_team`，每轮都把一整队清空重摆；清空过程中任何一步读不到
  （候选扫不稳、计数读不到）都会把本来正确的队伍白清掉，且 `run()` 直接失败——这是用户 P-160 反馈的
  主要伤害来源。
- 用户口径（m02921-A1）：**先看是不是 5/5，再决定清不清**。满员且与方案一致就不该动；不一致才清。
- 判据只加强不放宽：`team_complete` 一字未改（count/cap 任一为 None 仍不算满员），跳过路径也用
  fail-closed 语义——**读不到就不跳过**（返回 None → 走清空重摆）。
  > 2026-11-26 补充（§A2）：cap 读不到但上阵已达目标 5 人时改判「到目标」，理由与边界见文末 A2；
  > 几何比对仍是跳过的硬门槛，本条「读不到就不跳过」只对**棋盘占格读不到**继续成立。

## 已知局限（明确记录，不当成已修好）

- 棋盘上不显示角色名，`team_already_as_planned` 只比**占格几何**。若玩家手动换上了另一套
  「占格形状完全相同」的队伍，会被判为「一致」而跳过重摆。要消除这个局限需要棋盘 OCR 角色名，
  当前帧不具备该信息。
- P-160 的 B（名单只取当前可见 6 张、无滚动翻页）与本决策无关，仍未修；C 的多格落点复核已在
  2026-11-24 的落位偏移采纳里覆盖一半。

## 验证

- 单测：`tools/test_jdc_skip_complete_team.py` 8 例（满员一致跳过 / 满员不一致仍清空 / 棋盘读不到回清空 /
  未满员不判定 / 计数读不到不判定 / `plan_board_cells` / `board_occupied_cells` / `save_route_plan`），
  当前代码 8/8 绿。
- 红对照：`git show HEAD:agent/jdc_build_team.py` 导出后用 `JDC_BUILD_TEAM_SRC` 指向它跑同一份测试 →
  `failures=3 errors=3`，关键日志 `[角斗场] 编队前上阵=5，先清空队伍`、断言 `clear_team 被调用了` 失败。
- 回归：`test_jdc_no_destructive_clear` / `test_jdc_placement_eviction` / `test_jdc_clear_team` /
  `test_jdc_diag_batch1..3` / `test_jdc_enter_stage` / `test_jdc_pipeline_nodes` 共 8 文件 131 例全绿。
- 未做：真机「5/5 后重跑一次」的端到端确认（需要角斗场编队页开一次），本条仍留在未关闭台账。

## 回滚

删除三处即可回到改前行为：`run()` 里的 `team_complete`+`team_already_as_planned` 分支、
三个纯函数（`plan_board_cells` / `board_occupied_cells` / `team_already_as_planned`）、
以及 `save_route_plan` 的抽取（把 TAG 段原样贴回 `run()` 末尾）。单测会同时红，可作回滚校验。

## A2（2026-11-26）：容量读不到时按目标人数判，不再清空重摆

## 结论

新增纯函数 `team_at_target(count, cap, target=None)`（`agent/jdc_build_team.py`）：

| 输入 | 判据 |
|---|---|
| `count is None` | `False`（fail-closed，与改前一致） |
| `cap` 读得到 | `count >= cap`（与 `team_complete` 同义） |
| `cap is None`、`target` 有值 | `count >= target`（`JDC_TEAM_SIZE`=5） |
| `cap is None`、`target is None` | `False` |

它只替换两处判据：`run()` 编队前的「要不要清空重摆」（原 `team_complete(count_now, cap_now)`）
与最终 `success`（原 `team_complete(count_final, cap_final)`）。`team_complete` 本体**一字未改**，
仍是「cap 未知不许冒充满员」的唯一实现；需要严格「两者都读到」的地方继续用它。

## 为什么这么判

- 2026-11-25 23:58 实机（`dist/B/logs/agent-20261125.log`）：进编队页时棋盘为空、6 张候选都在，
  agent 摆好 5 人后读成「上阵：5/None」——**左半边数字稳定、右半边容量被 OCR 丢**。
  A1 的跳过分支以 `team_complete` 为前置，于是 A1 在这台机器上等于没生效：每轮判「编队不符合」
  → 清空 6 次重摆 → 放弃。用户看到的是「上阵 5/5 了还清空队伍、反复拖列表」。
- 5 是产品的固定编队人数（`JDC_TEAM_SIZE`），不是从这帧推出来的；因此「cap 读不到时按 5 判」
  不是在放宽阈值，而是换了一个**已知的**上界，且仍要求 `count` 真的读出来。
- 跳过路径仍必须过 `team_already_as_planned()` 几何比对：几何不一致照样清空重摆，
  所以这条改动不会把「该清空的队」留住。

## 已知局限（明确记录）

- 若某账号编队容量上限 > 5（游戏后期扩编），cap 读不到时 5 人会被判「到目标」→ 少上一人。
  只影响「满编」，不会破坏队伍，也不会误清空。要消除需先证明容量上限的可读性来源。
- 真机上「5/None 后重跑一次」的端到端确认**还没做**；本条在 `docs/问题登记.md` P-160 里留在未关闭表。

## 验证

- 单测：`tools/test_jdc_cap_none_complete.py` 9 例全绿——纯函数 5 例（cap 已知同义于 `team_complete` /
  cap 读不到按 target / count 读不到 fail-closed / 无 cap 无 target fail-closed / `team_complete` 未被改）；
  行为 4 例（5/None 且摆位一致 → 不清空、return True / 5/None 摆位不一致 → 仍清空 / 4/None → 不许当满员 /
  一路摆满 5 人且 cap 始终读不到 → 最终判成功、不再清空）。
- 红对照：`git show HEAD:agent/jdc_build_team.py` 导到 `.tmp/red86/`，`JDC_BUILD_TEAM_SRC` 指向它跑同一文件 →
  `test_full_team_with_unreadable_cap_skips_clear` FAIL，`AssertionError: Lists differ: [] != [((47, 544, 87, 80), [700, 108, 580, 500])]`。
- 回归：`tools/run_agent_tests.py --only test_jdc` → 10 文件 148 例全绿。

## 回滚

把 `run()` 两处 `team_at_target(...)` 换回 `team_complete(count, cap)`，删掉
成功分支里的「容量读不到……按完成处理」日志与 `team_at_target` 函数；`tools/test_jdc_cap_none_complete.py`
会同时红（纯函数用例 + 行为用例），可作回滚校验。
