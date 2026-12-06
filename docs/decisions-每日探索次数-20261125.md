> 权威级别：权威结论

# 每日探索「消耗完体力」不再点次数（P-198，2026-11-25）

## 结论

1. 「消耗完体力」模式下，扫荡弹窗的次数**一次都不点**：不再按 30 下减号归位、也不再补点 target-1 下加号。
2. 次数改为**只读反推**：同一帧读「现在」（`ROI_SWEEP_BEFORE=[730,500,80,45]`）与「扫荡后」（`ROI_SWEEP_AFTER=[730,545,80,45]`），用 `扫荡后 == 现在 − 次数 × 单次消耗` 反推 `count = (现在−扫荡后) // 单次消耗`。
3. 读数不可信一律**停手不猜**：读不到（重试 3 次后仍缺）→ False；`扫荡后 > 现在` 或 `< 0` → False；差值不是单次消耗的整数倍 → False；反推次数 > `SWEEP_COUNT_SANITY=200` → False。
4. 游戏给的次数**小于**体力上限时只写 warning，不改次数（用户口径 m10604：「按需求不改次数，直接扫荡」——少扫几次只是少收益，不会出错）。
5. `_verify_sweep_count`（含归位 30 下 + 补点）保留不动，只服务「指定次数」模式。

## 理由

- 实机证明「沿用上次次数」已不成立：2026-11-25 15:47 荒墟拾遗第 5 层，扫荡弹窗打开即 5 次（体力 189、单次 35），手动减到 3 后按返回再打开，又回到 5 次。P-066 当年记的「打开即 8（沿用上次）」是旧版本行为。
- 归位再补点本身就是**多余动作**：每次扫荡白点 30+ 次，且这 30 次的目的是「确保从 1 开始」，现在起点已经是最大值，归位反而先把它打坏再补回来。
- 只读反推把「点了多少下」这个不可观测中间态换成两个可读数字，判据与「指定次数」同源（扫荡后 = 现在 − 次数 × 单次消耗），且不依赖 OCR 读次数气泡（P-066 已证明气泡数字读不出）。

## 证据

- 实机取帧（`D:/Trae-CN/MAA/.tmp/p198/`）：`s6_sweepdialog.png` 打开即 5 次/体力 189/扫荡后 14；`s7_minus2.png` 点两次减号 → 3 次/扫荡后 84/燃料-105（证明减号点有效、旧 ROI 仍准）；`s9_reopen.png` 关掉再开又是 5 次（体力 190）。
- 实机验证（`tools/run_device_verify_daily.py --address emulator-5556`，case `.tmp/verify-daily/cases/daily/20261125-155421/`）：体力 191→16，agent.log `扫荡次数沿用弹窗默认：现在=191，扫荡后=16，单次消耗=35，次数=5，本次消耗体力=175（未点增减键）`；六项判据 `task_succeeded/log_default_count/log_says_no_keys/no_key_click_logs/count_matches_spent/zero_failed_nodes` 全 true，零 Failed 节点。
- 离线：`tools/test_daily_stamina_dialog.py` 46 passed（含 `test_dialog_default_count_is_kept_without_touching_the_keys`、`test_dialog_stamina_lower_than_plan_uses_the_dialog_count`、`test_spent_stamina_that_is_not_a_multiple_of_cost_stops`、`test_zero_selected_count_takes_the_finish_path`，全部断言 `clicks == []`）。红证：把 `git show HEAD:agent/daily_stamina_pipeline.py` 覆盖到 `.tmp/agent-pre198` 后跑同一份测试 → 12 failed / 33 passed，其中 9 条正是本次行为用例。

## 已知局限

- 只验证了 1280×720（emulator-5556）。两个 ROI 是 720p 画布坐标，按 `viewport.scale_*` 换算；16:9 其他分辨率未跑（同 P-179 口径）。
- 「次数小于体力上限」这条分支没有实机反例（这台账号每次打开都给最大值），只有单测覆盖；若真遇到，日志里会留下两个数字，便于下一轮判断是否需要恢复确定性调整。
- 反推方式假设「现在」「扫荡后」同帧可读；若某次扫荡弹窗动画未稳定导致两值来自不同帧，会因「差值不是整数倍」停手（宁可失败不乱点）。

## 回滚

单文件回滚：`git checkout HEAD~1 -- agent/daily_stamina_pipeline.py` 后同步三副本（install/、dist/A/、dist/B/），`python tools/ci/check_copies.py` 复核一致。回滚后回到「归位 30 下 + 补点」行为，功能不受损，只是每次多点 30+ 次。
