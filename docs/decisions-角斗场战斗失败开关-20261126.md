> 权威级别：权威结论

# 角斗场战斗失败：做成界面开关（P-141，2026-11-26 定案）

## 结论

角斗场的战斗失败不再只有「继续」一种结局，改为界面开关 **「战斗失败即结束角斗场任务」**（option 名 `角斗场_战斗失败处理`，任务「角斗场」）：

| 开关 | 行为 |
| --- | --- |
| **No（默认）** | 与修复前逐字一致：失败页 `模拟军演_角斗场_战斗失败` 点完「继续」后仍走 `next: [模拟军演_角斗场_编队入口, 模拟军演_角斗场_全部领取]`，即继续推下一关。 |
| **Yes** | 把该节点的 `next` 整体覆盖成 `[模拟军演_角斗场_战斗失败_结束]`；该节点 `custom_action: task_fail`、`cleanup_entry: 通用_回主界面并结束`，任务立即以失败结束并回主页。 |

**没有实现「失败回退该回合重打一次」**：用户 2026-11-26 拍板只要这两种结局（失败继续打 / 失败结束任务），不做自动重打 —— 重打会重复消耗入场次数与体力，且失败页点「继续」后界面落点不固定（编队页/结算页都可能），回退该回合的成本远高于收益。

## 理由

- P-141 原状：`agent/jdc_route_push.py:1684-1692` 在**入战前**就把回合写进 `last_round`，失败页 `assets/resource/pipeline/base/角斗场.json:461-483` 只有回编队/领取两个出口、无回滚 ⇒ 一旦打输，再推关直接跳下一回合，本回合永久丢失。用户看到的现象是「越打越往后推」，但没有任何提示。
- 为什么不改 agent 代码：回合推进发生在进入战斗之前，属于「先记后打」的固有设计；要在失败后回退需要重新定位关卡列表并识别当前回合，属于新的识别链路，风险远大于收益。做成开关只增加一个可选出口，不动既有链路。
- 为什么默认 Must be No：关闭即零 `pipeline_override`（默认行为与修复前完全等价），这是本次唯一能保证「不改变老用户行为」的写法；`tools/test_arena_fail_switch.py` 用 `test_default_case_does_not_override_anything` 钉住这一条。
- 为什么结束节点自身 `next`/`on_error` 必须为空：P-177 实测结论 —— task_fail 收尾后若还能继续走链路，任务会被判成功，失败就白记了。

## 落地

- `assets/resource/pipeline/base/角斗场.json`：新增节点 `模拟军演_角斗场_战斗失败_结束`（DirectHit + Custom task_fail；`reason` = 「角斗场：战斗失败，按界面开关结束本次角斗场任务」；`cleanup_entry` = `通用_回主界面并结束`；`next`/`on_error` 为空）。插在 `模拟军演_角斗场_测试版` 之前。
- `assets/interface.json`：新增 option `角斗场_战斗失败处理`（type=switch，`default_case: No`，cases = No / Yes），并在任务「角斗场」的 `option` 数组登记。
- `tools/test_arena_fail_switch.py`：8 例离线回归（结束节点契约 / 无出边 / 全仓节点名唯一 / 无悬空引用 / switch 形状 / No 零 override 且原 next 未动 / Yes 只覆盖 next / 任务已登记）。
- 四副本同步：`install/`、`dist/A/`、`dist/B/` 的 `角斗场.json` 与 `interface.json`（`dist/B` 是壳实际读取目录）。
- 流程图重新生成：`docs/流程图/00-索引.md`、`角斗场.md`。

## 验证（离线）

| 项 | 结果 |
| --- | --- |
| `python -m unittest tools.test_arena_fail_switch` | 8/8 OK |
| 红证（`.tmp/red_arena_switch.py`：删掉任务登记 + 给结束节点加一条 next） | 2 failures，退出码 1；还原后文件 sha256 与改前一致、重跑 8/8 OK |
| `tools/validate_resource.py --resource assets/resource` | PASS（WARN 仅既有「阀限禁区」绝对坐标） |
| `tools/gen_task_flow.py --check` | 通过 |
| `tools/ci/check_copies.py` | 缺失 0 / 额外 0 / 内容不一致 0 |
| `tools/ci/check_antipatterns.py` | 通过（规则 B 存量 111、新增 0 —— 结束节点 next 为空，不进 baseline） |

## 未验证 / 已知局限

- **未实机**：开关 Yes 的真机触发（真打输一局 → 失败页 → 结束并回主页）尚未跑；失败页识别框 `[406,54,451,116]`、`target_offset [34,580,0,0]` 未改，失败文案改版会先让识别失效再影响本开关。
- 结束时机：`pre_delay 3000` + `post_delay 3000` 仍在（失败页先等 3 秒、点完继续再等 3 秒才进 task_fail），所以「立即结束」实际会有约 6 秒延迟；不值得为 3 秒改既有节点。
- 不覆盖「战斗胜利但结算卡住」这类非失败路径（仍由 `模拟军演_角斗场_全部领取` 收尾）。

## 回滚

`git revert` 本提交即可：只新增一个节点 + 一个 switch option + 一条任务登记行，不改任何既有节点的识别/动作参数。
