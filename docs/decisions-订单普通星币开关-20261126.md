> 权威级别：权威结论

# 决策：普通（一般）星币订单默认不兑换——做成默认关闭的界面开关（P-176 补充，2026-11-26）

## 结论

`assets/resource/pipeline/base/基建.json` 的节点 `基建_星币_普通_可交付`（自定义识别
`infra_coin_order` + 动作 `infra_deliver_order kind=coin variant=normal`）**默认 `enabled: false`**，
并在 `assets/interface.json` 的「订单」任务里新增开关：

| 开关 | 默认 | Yes 覆盖 | No 覆盖 |
|---|---|---|---|
| `兑换普通星币订单` | **No** | `基建_星币_普通_可交付.enabled = true` | `.enabled = false` |

既有的 `兑换星币订单`（稀有星币）与 `兑换经验订单` 保持默认 `Yes`、节点不关。

## 为什么这么判

- 用户口径（2026-11-25/26 反馈）：**一般星币订单仍在被购买**——用户想换的是稀有星币订单，
  普通单被自动交付掉属于「多做了不该做的事」。这是 P-176（订单任务没跑）修好之后的第二个问题：
  链路能跑了，于是以前跑不到的普通单也开始被交付。
- 不删节点、不改判据：还有账号愿意收普通单，且 `variant=normal` 的识别（卡头无「稀有」标 +
  同帧交付按钮）本身没有错。用「默认关闭 + 显式开启」把选择权交给用户，与 `兑换经验订单` /
  `兑换星币订单` 完全同一模式（`type: switch` + `pipeline_override.enabled`）。
- 稀有语义不受影响：稀有卡由 `基建_星币_可交付` 用稀有卡头模板先行处理，普通节点遇到稀有卡返回未命中。

## 影响面

- `基建_他人交付`（`base/基建.json`）与 `基建_自己交付` 以 `[JumpBack]` 引用该节点；
  节点 `enabled: false` 时不会被匹配，链路继续走后面的 next，不会卡住。
- `docs/流程图/订单.md`、`基建.md`、`基建换班.md` 由 `tools/gen_task_flow.py` 重生成，
  该节点现在标「（禁用）」；`--check` 已与 pipeline 一致。

## 已知局限（明确记录，不当成已验证）

- 只改了默认值与开关；**没有实机跑一遍订单任务确认「关掉后普通单不被交付、稀有单仍被交付」**。
  验证需要一次订单任务实跑（自己的库 + 好友库），本轮未做。
- 关闭对**已经在跑的任务实例**无回溯作用（下次启动才生效），符合 pipeline 语义。

## 验证

- `tools/validate_resource.py --resource assets/resource` → `PASS`（退出码 0）。
- `tools/test_infra_coin_order_switch.py` 5 例绿：节点默认关 / 开关存在且默认 No 且两个 case 覆盖同一节点 /
  稀有关与经验关仍默认 Yes 且节点没被关 / 订单任务挂上三个开关 / 节点识别与动作契约未变。
- 红对照（改前）：`git show HEAD:assets/interface.json | grep -c 兑换普通星币订单` → `0`；
  `git show HEAD:assets/resource/pipeline/base/基建.json` 里该节点**没有 `enabled` 字段**（默认开）。
- `tools/gen_task_flow.py --check` → 通过（文档与 pipeline 一致）。

## 回滚

删掉 interface.json 里 `兑换普通星币订单` 的 option 定义与订单任务的引用，并删掉
`基建_星币_普通_可交付` 的 `"enabled": false` 一行；重跑 `tools/gen_task_flow.py`、`validate_resource.py`。
`tools/test_infra_coin_order_switch.py` 会同时红，可作回滚校验。
