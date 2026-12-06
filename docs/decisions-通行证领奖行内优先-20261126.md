> 权威级别：权威结论
>
> 2026-11-26 定案，基于 2026-11-26 17:32:42 实机 run + 17:34:03/17:34:07 两帧离线 OCR

# 决策：通行证领奖「行内优先」+ 任务抽屉右边界护栏（P-221）

## 结论

1. **行内优先**（改 `agent/ui_mask.py` 的 `_pass_claim_choice`）：行内「领取/领取奖励」存在时**只点行内**，
   不再优先常驻「全部领取」。旧代码 `box, text = (batch_box, batch_text) if batch_box is not None else (row_box, row_text)`
   在两者同存时选 batch，正是 17:34 穿透事故的落点。
2. **抽屉右边界护栏**：抽屉（阶段页签所在面板）可见且 batch 命中点的 x 大于抽屉右边界时，该 batch 命中作废，
   reason 记 `batch_outside`。边界`_pass_claim_panel_right()`优先用抽屉内部可读元素（页签 + 「领取/已领取/领取奖励」类行内件，
   排除常驻「全部领取」自己）的最右缘推导，再与实测常量 `PASS_CLAIM_PANEL_RIGHT=1122` 取小；一个锚点都读不到时退回该常量。
3. **`run()` 的保守策略保留**：行内无可点目标时仍然什么都不点（19:06 修法、旧决策 §2），`no_claimable / stop_after_claim`
   保持不变，只是把 `reason=row/batch/batch_outside/none` 写进日志与 `logs/ui_mask_events.jsonl`，便于归因。
4. 本轮**不动** assets 下任何 pipeline JSON，也不动旧决策文档 `docs/decisions-领奖通行证-20261125.md`。

## 理由

- **「全部领取」肉眼就在抽屉外**：17:34:03 帧（抽屉打开）离线 OCR 实测：抽屉占 x≈168–1122，
  抽屉内可读元素最右是行按钮右缘 1032（四行「领取奖励」box x=940–941 起，右缘 ≈1032）；
  等级页右栏从 x≈1116 起，「全部领取」box=(1130,304,91,28)，点击点 (1175,318) 落在抽屉外。
  抽屉内部**没有**「全部领取」，只有行内「领取奖励」⇒ 行内优先是这个 UI 的唯一正解。
- **为什么边界不写成魔数**：纯魔数会在 UI 改版/分辨率变化时静默失效；但纯推导也不稳（抽屉内全是「已领取」时只剩页签可读，
  推导值会显著偏小）。故「推导值 ∩ 实测常量取小」：宁可判窄多拦一次常驻按钮，也不许点穿到抽屉外。
  常量来源写死在代码注释里（帧路径 + 两侧实测 box），改版后按新帧更新即可。
- **为什么保留「没有行内目标就不点」**：旧决策 §2 与 2026-11-25 19:06 事故共同确定——没有可领内容时点常驻按钮会关掉任务抽屉，
  后续 `通行证_切每周/切本期` 认不出页签 ⇒ 节点 Failed。本轮只改「谁优先」，不改「敢不敢点」。

## 与旧决策的冲突（只记录，不改旧文档）

`docs/decisions-领奖通行证-20261125.md:12-14` 字面写「只在行内还有可点的『领取』时才允许点常驻的『全部领取』」——
按字面可以理解成「行内有点时点常驻按钮」。本 UI 实测证明该读法会点穿关抽屉，故 11-26 定案为：**行内有点时点行内，永远不点常驻按钮**。
旧文档保留原样，以本文为准。

## 证据

- 失败任务：`dist/B/logs/task_runs/20261126_173242_026_领奖_记忆门禁_failed.json` ⇒
  `failure_reason: reco_timeout:通行证_每日领奖励`（20087ms），`unmet actual:"通行证_切每周：十时：26天9时25分(0.938)"`。
- 日志：`dist/B/logs/agent-20261126.log:652` `17:34:06,767 [领奖] 通行证每日 第1轮：点「全部领取」@(1175,318) box=(1130,304,91,28)`；
  :653 `17:34:08 点后无弹窗（no_claimable）`。
- 帧（抽屉打开，17:34:03）：[173403-218.png](file:///D:/Trae-CN/MAA/apps/crosscore-auto/third_party/MCC_Framework/dist/B/screenshots/2026-11-26/领取奖励/173403-218.png)
- 帧（抽屉已被点关，17:34:07，等级页残留「全部领取」x≈1132）：[173407-218.png](file:///D:/Trae-CN/MAA/apps/crosscore-auto/third_party/MCC_Framework/dist/B/screenshots/2026-11-26/领取奖励/173407-218.png)
- 红证（改前，venv python 有 maa）：`tools/test_pass_claim_choice.py` ⇒ `Ran 12 tests, FAILED (failures=2, errors=7)`，
  其中 `test_row_wins_when_row_and_persistent_batch_coexist` 报 `Lists differ: [(1175, 318)] != [(986, 212)]`（旧代码点的就是事故落点）。
- 绿证（改后）：`tools/test_pass_claim_choice.py` ⇒ `Ran 12 tests, OK`；`tools/test_pass_claim_action.py` ⇒ `Ran 13 tests, OK`。
- 旧红证场景仍红：`MCC_PASS_CLAIM_AGENT_DIR=.tmp/agent-pre122fix`（batch 优先版本）⇒ `Ran 13 tests, FAILED (failures=4)`。
- 资源校验：`python tools/validate_resource.py`（需带 maa 的 venv）⇒ `[validate] PASS: 资源加载成功，引用/模板/锚点/坐标规范全部通过`。

## 待定 / 已知局限

- 行内按钮文案是「领取奖励」时，`_pass_claim_pending` 因把「领取奖励」列入 exclude 而恒为 False，
  于是「点后无弹窗」只能记 `no_claimable`（不是 `unconfirmed`）。属既有缺陷，本轮未动。
- 1280×720 之外的渲染未实跑；`PASS_CLAIM_PANEL_RIGHT` 是按 1280 帧测的，换分辨率要重测。
- 本轮无实机复跑（未 adb）：修复只到「离线复现帧 + 单测」这一层，实机待下一轮 run 验证。

## 回滚

`git checkout -- agent/ui_mask.py`（新增 `tools/test_pass_claim_choice.py` 与本文可留可删）；
旧行为 = 行内/常驻同存时优先常驻按钮，即 P-221 的 bug 本身。
