> 权威级别：权威结论

# 决策：芯片制造失败出口必须挂在「拥有 next 列表」的父节点上（P-177，2026-11-26）

## 结论

`芯片_费用闸`（recognition DirectHit，next ["点击建造按钮"]）补 `on_error: ["芯片_错误收尾_失败"]`。
子节点 `点击建造按钮` 上原有的 on_error 保留不动——它在「该节点被直接 post 为任务入口」时仍然生效。

## 理由（真机实测，非推断）

2026-11-26 14:32 / 14:35 两轮完整链路（entry `芯片制作任务开始`，override 把 `点击建造按钮` 的 roi 缩成空区域制造 MISSING）里：

- 节点链只报 `14:35:24 Node.PipelineNode.Failed 芯片_费用闸`，**没有任何 task_fail 日志**；
- 失败时刻距 `芯片构建` 成功 21s ≈ `点击建造按钮` 的 20s reco_timeout；
- 14:23 那轮 8×8 的 roi 还额外触发 `TemplateMatcher.cpp: templ size is too large`，失败同样记在 `芯片_费用闸` 上。

⇒ MaaFramework 把「next 列表里的节点识别超时」这一失败记在**当前节点（父节点）**上，只有父节点的 on_error 会执行；
子节点自带的 on_error 在这个位置不会触发。这与既有 pipeline 的写法一致：
`基建_主体`（next 11 个作业节点）与 `订单_交付入口` 都是把 `*_错误收尾_失败` 挂在自己身上。

## 验证

- 打上 on_error 后同条件复跑：`14:40:39 Failed 芯片_费用闸` → `14:40:39/44 Succeeded 芯片_错误收尾` → 日志
  `任务明确失败：芯片制造：建造/制作流程识别失败，收尾后判任务失败`，job False、总 44s，收尾回主页 5s。
- 离线：`tools/test_chip_manufacture_fail_exit.py` 9 例（含新增 `test_cost_gate_parent_carries_fail_exit`）全绿；
  `tools/validate_resource.py` PASS；`tools/gen_task_flow.py --check` 通过。
- 副本：`install/resource`、`dist/A/resource`、`dist/B/resource` 三份同步（sha 17a4dfaf9c9635d5），`tools/ci/check_copies.py` 一致。

## 已知局限

- 用户 2026-11-23/24 报的「芯片制造失败」原始现场无帧（日志只到 11-19），**根因未复现**；本修复只保证再失败时
  有明确 reason + 收尾回主页，不能证明该现象不再发生。
- 收尾时若已经停在主界面，`通用-返回主页` 找不到返回按钮，会白等 20s（实测 14:19 那轮）；本轮未改该节点。
- 只在 1280×720 实机验证。

## 回滚

删掉 `assets/resource/pipeline/base/芯片制造.json` 里 `芯片_费用闸` 的 `on_error` 三行，重跑四副本同步即可。
