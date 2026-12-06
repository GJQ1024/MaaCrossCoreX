> 权威级别：权威结论

# 竞技场看门狗阈值与撤退链结算页守卫（P-218，2026-11-26）

## 1. 结论

1. `agent/arena_pipeline.py` 的 `BATTLE_WATCHDOG_SEC` 由 60 改为 **120**，并新增
   `ARENA_BATTLE_WATCHDOG_SEC` 环境变量覆盖（只接受正数，空/非数字/`<=0` 一律回落默认值）。
2. `_retreat_battle()` 增加两处**结算页守卫**（入口一次、进 `_retreat_abort` 前复核一次）：
   当前帧已是胜利 / 失败 / 奖励结算页时不点暂停、不重启游戏，而是解除看门狗
   （`watchdog_armed=False`、`battle_deadline=None`）并置 `decision=evaluate`，
   把出口交回 Pipeline 的结算链（`竞技场_页面接续` → 接续胜利/接续奖励）。
3. 撤退链仍不盲点；abort 的 reason 与 `_SESSION["retreat_diag"]` 写清
   「两次点暂停均未出现暂停菜单（不盲点；撤退前已复核当前帧非结算页：victory/defeat/reward 均未命中）」。

## 2. 为什么（实机证据，2026-11-26 17:16:35 run）

- `dist/B/logs/agent-20261126.log:49` 17:18:28.866：`战斗超时看门狗触发：HUD 首现（338897.031）后超过 60 秒仍未结算，第 1/2 次主动撤退`；
  `:52` 点暂停 (1215,53)；`:53` `撤退：暂停菜单未确认（画面仍在变化），重试第 2 次`；
  `:56` `撤退链走完仍退不出去：两次点暂停均未出现暂停菜单（不盲点）`。
- `dist/B/screenshots/2026-11-26/竞技场/171832-254.png` 是 **17:18:32 的「战斗胜利」结算页**，
  只比看门狗晚 3.4s ⇒ 这场战斗其实打赢了。撤退链是在**胜利页上**找暂停菜单，两次必然不命中，
  于是 abort 重启游戏，最终 `dist/B/logs/task_runs/20261126_171635_003_ArenaTask_failed.json`
  报 `failure_reason: node_failed:竞技场_结算超时`（hit `竞技场_决策超时撤退`，Custom success:false）。

两个独立缺陷：

| # | 缺陷 | 机理 |
|---|---|---|
| 1 | 阈值低于正常战斗时长 | 看门狗本意是兜「超过回合上限卡死不出结算」；实测一场 60–90s，阈值 60s 必然在**正常战斗**中途触发，与「卡死」不可区分 |
| 2 | 撤退链没有结算页前置判据 | 撤退链假设「当前还在战斗页」，只判了 `_is_arena_list`（P-059）。结算页上暂停按钮 (1215,53) 无效，两次点不中即 abort |

## 3. 为什么「改成 120s」不算 §22 反模式 3（放宽阈值让任务通过）

`docs/项目规范.md` §22 第 3 类否决的是「用加延时/放宽阈值掩盖症状」。本条不在此列：

- **主修法是新增判据，不是调大阈值**：真正的修复是结算页守卫（缺陷 2）——即使看门狗仍然触发，
  也不会再在胜利/失败页上撤退、也不会因此重启游戏。阈值改动只是把缺陷 1 校准到
  「必须大于正常战斗时长」这一本该成立的语义。
- 阈值仍然是**单一常量 + 可观测**（无「失败就再睡 20s」的重试堆叠）；120s < `BATTLE_SETTLE_TIMEOUT_SEC`(180s)，
  两者层级不变。
- 反向验证：把阈值留在 60s，守卫也能救回本场（入口帧已是胜利页 → 不撤退），但守卫挡不住
  「60s 时还没出结算、70s 才出」的正常战斗——它会被当成卡死而触发撤退，白白消耗
  `MAX_RETREATS_PER_ROUND`(2) 额度。所以两项都要改。

## 4. 判据复用（不另造识别）

`_settlement_page_kind()` 直接调 `engine._is_victory_page / _is_defeat_page / _is_reward_page`，
与 Pipeline 侧 `page:victory` / `page:defeat` / `page:reward` 同一套判据
（也就是 `page:battle_complete` 里 `pending_result` 的来源）；奖励页传
`allow_color_fallback=_SESSION["victory_seen"]`，与 `page:reward` 的调用方式一致。

## 5. 验证（离线红→绿）

- 新增 `tools/test_arena_watchdog.py`（7 用例，假 context/假 engine/假时间，离线无需 maa）：
  ①默认看门狗 ≥120 + deadline 计算；②环境变量覆盖与非法值回落；③结算页帧（victory/defeat/reward）
  不点暂停、不 abort、只抓 1 帧、`decision=evaluate`；④对手列表仍跳过（P-059 既有行为）；
  ⑤非结算页仍点 2 次暂停并 abort；⑥abort 前的那一帧确实在最后一次点击之后取、且已成胜利页时不重启；
  ⑦diag 文案含「非结算页」。
- 改前红证：`Ran 7 tests ... FAILED (failures=7, errors=1)`（结算页抓 5 帧、abort 前不复核、无 diag 文案）。
- 改后：`python tools/test_arena_watchdog.py` → `Ran 7 tests ... OK`；
  `python tools/run_agent_tests.py --only arena` → `test_arena_fail_switch.py passed=8`、
  `test_arena_watchdog.py passed=7`，仅 `test_arena_logic.py` 因本机无 `maa` 模块
  `ModuleNotFoundError`（既有环境限制，非本次回归）。

## 6. 待定 / 未做到

1. **实机未跑**：等下一轮 `ArenaTask` 实跑，核对日志出现
   `撤退跳过：入口已是「胜利」结算页……` 或看门狗在 120s 后才触发，且任务不再出现
   `navigation 竞技场_结算超时` 失败。
2. **反模式 #3 的豁免需要总管认可**（本节已按 §22 要求显式声明，但阈值类改动的最终裁决权在总管）。
3. 抢跑若仍发生，看门狗触发时已经把 `_SESSION["retreats"]` 加过一次；结算页守卫放行时
   **不回滚**这一次计数（本轮最多 2 次）。当前判断是有意保守：只在真的卡死时才允许连续两次。
   若实机发现「120s 仍偏紧」，应改用「连续 N 秒画面无变化」之类的战斗活跃度判据，而不是继续加秒数。
4. 文档同步：`docs/arena.md`（§「60s 看门狗」章节、第 236 行待验证项）与 `docs/README.md`
   索引里仍写「60s 看门狗」。本次未改这两处，避免与其它子代理在权威文档上并发编辑冲突，
   由总管统一更新为 120s 并补 P-218 结论。

## 8. 总管裁决（2026-11-26 lead）

**通过。** 不算 §22 反模式 3「放宽阈值让失败变通过」，理由三条：

1. 本次的主修法是**新增判据**（结算页入口守卫 + abort 前复核），阈值对齐是次要改动：
   两处判据独立成立——把 `BATTLE_WATCHDOG_SEC` 改回 60 再跑 `test_arena_watchdog.py`
   的③⑥⑦仍会因「结算页不点暂停 / abort 前不复核 / 无 diag」而红，说明修复不是靠加秒数换来的。
2. 60s 本身就低于被测对象（实机一场 60–90s），属**阈值定义错**而非「判据太严」：原值会让
   看门狗在正常战斗中途开火，即使有结算页守卫也照样把进行中的好局面撤退掉——这条只能靠改数值。
3. 层级没被抹平：120 < `BATTLE_SETTLE_TIMEOUT_SEC` 180 的硬上限仍在，看门狗仍是「超回合卡死」
   的唯一兜底，且 `ARENA_BATTLE_WATCHDOG_SEC` 非法值一律回落 120（不允许被配置关掉）。

**约束**：待定项 3 的口径照办——若实机 120s 仍偏紧，下一次改「画面活跃度判据」，**不再加秒数**。

## 7. 回滚

只动了一个文件：`agent/arena_pipeline.py`（+ 新增测试文件 `tools/test_arena_watchdog.py`，
+ 本决策文档与 `docs/README.md` 的一行索引）。回滚 = `git checkout -- agent/arena_pipeline.py`，
删除测试与本文档即可；无 pipeline JSON、无四副本、无接口开关变动。
