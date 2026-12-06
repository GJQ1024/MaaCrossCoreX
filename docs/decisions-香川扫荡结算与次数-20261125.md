> 权威级别：权威结论

# 香川大典扫荡：结算页判据与次数复核（2026-11-25）

## 结论

1. **结算页判据必须 fail-closed**：只有 ROI `(15,10,430,135)` 里真的读到标题「扫荡成功」（允许 4 字错 1 字，相似度 ≥ 0.75）才算结算页；主界面（`勘探指南/鹏/UID:…`）、祭典页（`普通模式`）一律不算。旧写法「ROI 里有任意文字就算可见」会把主界面当结算页，一路按 BACK 按出「确认退出？」，收尾报「结算页未关掉」。
2. **次数没复核到目标，绝不许按弹窗默认值扫**。先用确认按钮「入场券-N」独立复核（`N == 目标 × 单价` 才算到位）；复核不上就压到最小 1 次、每轮重开弹窗确认；连 1 次都复核不到就 `set=0` + 写明 reason，让 `香川大典_祭典_扫荡可确认`（`kagawa_sweep_ready` 要求 `set>0`）拦下，不再点确认。
3. 次数气泡（`SWEEP_COUNT_ROI`，斜体 10×14px）在本机 OCR 恒读不出，属既有已知限制（P-158）。降级路径必须留痕：`diag.notify` + `diag.stage(result=skip)`，日志固定串「改为每轮只扫 1 次」「降级单次」。
4. runner `tools/run_device_verify_kagawa.py` 的降级证据正则同步更新（旧串「次数气泡 OCR 读不到」已不再输出），并保留 `no overspend` 语义：`--count 1` 时 `swept_total` 必须等于 1。

## 理由

- 2026-11-25 21:44 实机（`.tmp/verify-kagawa/cases/kagawa/20261125-214911`）：第 1 次 BACK 后 ROI 读 `['扫荡成功','普通','阶段']`（真结算页），第 2 次后读 `['普通模式']`（祭典页）却仍判可见；收尾三次把主界面 `['勘探指南','鹏','UID:1003884']` 判成结算页并探到「确认退出？」(587,288,96,24) ⇒ 用「有任意文字」做可见判据不具备区分度。
- 同一台设备 21:50 实机（`20261125-214911` 之后）：runner 传「次数=1」，弹窗默认 8，日志 `读数核对通过（次数=8…）` → `本次设定 8 次` → `实际扫荡 8 次（目标=1）`，白花 7 张入场券。真因是 `_adjust_count` 每次按「−」后读不到次数就 `break` 返回旧读数 8，而 `_set_sweep_count` 只兜 `final is None`。
- 修复后 21:55 实机（`.tmp/verify-kagawa/cases/kagawa/20261125-215452`）：气泡仍读不出 → 确认按钮「入场券-1」→ 降级单次 → `扫荡完成：实际扫荡 1 次（目标=1，降级=True）`，零 Failed 节点、任务 succeeded，实耗入场券 1 张。

## 证据

- case `.tmp/verify-kagawa/cases/kagawa/20261125-215452`：`result.json` checks `{task_succeeded, zero_failed_nodes, sweep_done, count_evidence, count_matches_want}` 全 true（离线复评，降级正则更新后）。
- 失败帧：`logs/mask_fail/kagawa_settle_press1_20261125_214411.png`（真结算页）、`kagawa_settle_press2_20261125_214415.png`（已回祭典页却判可见）、`kagawa_settle_press1_20261125_214423.png`（主界面被判可见）。
- 单测：`tools/test_kagawa_settle_title.py` 7 例（标题判据/反例/抖动）；`tools/test_kagawa_sweep_count_guard.py` 5 例（目标到位、stale 降级、按钮旁证认账、连 1 次都复核不到则 set=0、用完票上限）；`tools/test_kagawa_exit_mask.py` 14 例（BACK 预算 3 次 + 稳定读数门）。
- 红证：`.tmp/kagawa-pre-settletitle/agent`（HEAD 版 `kagawa_page.py` 58697 B）⇒ 结算页判据用例 5 failed；`.tmp/kagawa-prefix-settletitle/agent`（只把 `_settle_title_hit` 退回 truthy）⇒ 次数守卫 2 failed。

## 已知局限

- 只验 1280×720。结算页 ROI、按钮「入场券-N」坐标都按 1280 宽写死，换 16:9 分辨率需整批复测（P-122 起已登记：用户说 1920×1080「之后一起跑」）。
- 气泡读数通路仍未打通（不打算再试放大/二值化）；本轮只保证「读不到时不会多扫」。
- `香川大典_祭典_点扫荡` 在剧情关（阶段 01）没有 `扫荡` 按钮时仍靠超时失败，未补 `on_error` → `扫荡不可用` 的显式归因（本轮未动管线）。

## 回滚

`git revert` 本次提交即可回到旧行为（旧行为会按弹窗默认值扫，务必同时回滚 runner 的降级正则，否则 `count_evidence` 会一直 false）。

## 待定

- 是否给 `香川大典_祭典_点扫荡` 补 on_error → 扫荡不可用（需要管线改动 + 流程图重生，单独一次提交）。
- 1920×1080 批量复测（与 P-122/P-179/P-198 runner 一并跑）。
