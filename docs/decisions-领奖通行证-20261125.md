> 权威级别：权威结论
>
> 2026-11-25 定案，基于 2026-11-20 事故帧离线 OCR + 2026-11-25 实机复跑

# 决策：通行证领奖（P-122）——按钮不写死 ROI、入口走动作、失败要响

## 结论

1. **领奖按钮改由动作找，不再由节点 OCR 点**：`通行证_每日/每周/本期领奖励` 三个节点改为
   `{"recognition":"DirectHit","action":"Custom","custom_action":"pass_claim"}`，动作每轮整屏 OCR
   找「全部领取 / 领取奖励」，点完用「获得物品」弹窗（`ui_common.MASK_SPECS["item_popup"]`）做阳性复核。
2. **只在行内还有可点的「领取」时才允许点常驻的「全部领取」**；行内没有就什么都不点并记
   `no_claimable / stop_after_claim`（实机：没有可领内容时点「全部领取」会直接关掉任务面板，
   后续 `通行证_切每周/切本期` 认不出页签 → 节点 Failed）。
3. **入口改由动作打开并复核**：`领奖_进通行证` 改为 `DirectHit + Custom pass_open`，
   在左栏宽 ROI 里找「勘探指南」（`PASS_OPEN_LEFT_ROI=(0,40,320,430)`），点完按 `polls` 轮询，
   用「基础勘探/高级勘探」确认页面到位。
4. **删掉 `on_error=[JumpBack]子任务_进入首页`**。通行证段任何节点都不许再回跳启动链；
   入口失败由 `pass_open` 返回 False（节点无 on_error）⇒ 任务明确判失败并留帧，不再静默死循环。
5. **没领到不许静默**：`diag.judge/fail` + `logs/ui_mask_events.jsonl` 记 `no_claimable/skip/unconfirmed/page`。

## 理由

- **ROI 真因（离线实测）**：2026-11-20 14:25 事故帧上「全部领取」box=(1130,304,91,28)，
  而旧节点 `roi=[760,190,280,330]` 右边界只到 x=1040 ⇒ 按钮整个落在 ROI 外，故 10s 恒不命中；
  改成新坐标只是把坑推到下次 UI 变更，所以按文字整屏找。
- **按钮是常驻元素**：任务行全是「已领取」时「全部领取」仍在（2026-11-16 帧同样如此），
  存在性不能证明还有可领 ⇒ 唯一阳性证据是「获得物品」弹窗。
- **入口有两个独立缺陷**：①冷启动后主界面左栏顶部多出「公告」项，`领奖_进通行证` 的
  `roi=[0,80,160,80]` 只读到 `·公告`（box [53,82,67,29] score 0.911）；②入口失败走
  `[JumpBack]子任务_进入首页` 回跳启动链，再回入口，10 分钟一轮 ~15s 的无进展死循环
  （case `.tmp/verify-claim/cases/claim/20261125-191137`）。
- **为什么不在超时时直接判任务失败**：`resource_stats` 有 before 无 after 会记「中断」、
  `task_memory` 有 daily_limit ⇒ 半路中断会让当天不能重跑。所以把「领奖」做成确定性动作，
  失败才让任务失败。

## 证据

- 离线：事故帧整屏 OCR 读到「全部领取」(1130,304,91,28)，旧 ROI 一条读不到
  （`tools/test_pass_claim_action.py` 真帧用例，缺帧时 skip 并打印原因）。
- 离线：`tools/test_pass_open_action.py` 8 例（已在页零点击 / 老 ROI 外仍能找到 / 滑动左栏 /
  非主界面才按返回 / 一直打不开返回 False / 点了入口但页面不来 / 横幅同名不点 / 点后轮询）；
  `tools/test_claim_pipeline.py` 5 例（三节点契约 + 入口节点 + 通行证段零 JumpBack）。
- 红证：`MCC_PASS_OPEN_AGENT_DIR=.tmp/agent-pre-open`（旧 `agent/ui_mask.py`）⇒ 7 failed；
  `MCC_PASS_CLAIM_AGENT_DIR=.tmp/agent-pre122fix`（选点退回「batch 优先」）⇒ 3 failed。
- 实机：`.tmp/verify-claim/cases/claim/20261125-194225`：`task_succeeded=true`、零 Failed 节点、
  四判据全 true；日志「通行证入口[领奖] 第1轮：点「勘探指南」@(115,133) box=(78,121,74,24)
  → 点后第1次轮询确认已在勘探指南页」「通行证每日/每周/本期 行内无「领取」可点 ⇒ 不点常驻「全部领取」」。
- 对照：同日 19:11 case 的 StartUp 死循环在新版下不再出现。

## 已知局限

- 只验了 1280×720（16:9）；1920×1080 未实跑，坐标均由 `pipeline_1280` 缩放约定覆盖。
- 当日三个页签都没有可领内容（`no_claimable`），本轮实机没有再次点到弹窗；
  「点出弹窗→关闭→计 1 次」由 18:53 case（每周领到 1 次）与 17 个单测覆盖。
- `pass_claim` 判据依赖「获得物品」弹窗模板；若某次奖励不发弹窗，会记 `unconfirmed` 而不是失败。
- 每日任务段 `领奖_进每日任务` 仍带 `[JumpBack]子任务_进入首页`，同型风险未消除（已登记 P-200）。

## 回滚

- 代码：`git revert` 本次提交即可（只动 `agent/ui_mask.py`、`assets/resource/pipeline/base/领取奖励.json`、
  两个测试文件与台账/决策文档）。
- 管线：把三个领奖节点恢复成原 OCR Click 版（`git show <commit>:assets/resource/pipeline/base/领取奖励.json`）。

## 待定

- 是否给 `pass_claim` 增加「按钮灰化」像素判据（现在靠「行内是否还有『领取』」）。
- `领奖_进每日任务` 是否改用同型 `pass_open` 动作（P-200）。
- 全量「通行证本期」页签的奖励文案变化（本期任务/赛季任务）是否需要额外别名。
