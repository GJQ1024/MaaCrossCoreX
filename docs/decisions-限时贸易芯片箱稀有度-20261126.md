> 权威级别：权威结论

# 决策：限时贸易芯片箱稀有度放开与观测性（P-210，2026-11-26）

## 用户拍板

2026-11-26 10:30（m02518）：「商店可以放开」= 允许把 R5 芯片箱（单价 120000）纳入限时贸易所购买范围。

## 结论

1. **稀有度的唯一事实来源落到配置**：`config/purchase_whitelist.json` 的 `stores.limited_trade.chip_rarities`。
   `agent/limited_trade.py:88-124 _discover_chip_rarities()` 读它，`:128 CHIP_RARITIES` 用它。
   - 缺文件 / 缺键 / 内容全非法 ⇒ 退回 `("R4","R5")`（= 旧行为，避免升级后静默改变购买范围）
   - 声明成 `["R4"]` ⇒ 白名单永远不含 R5（fail-closed：不买 120000 的贵货）
2. **运行期只能更窄，不能更宽**：GUI 每型芯片箱的「品质」勾选（实例配置 `限时贸易_<型>芯片箱品质.selected_cases`）只能在 `chip_rarities` 之内再收窄。
   setup 时 `_log_rarity_scope`（`agent/limited_trade.py:369-399`，调用点 `:1543`）若发现收窄就 warning 一行，写明每型实际放行哪些稀有度——这是「白名单只有 7 项 R4」能被追查的唯一途径。
3. **未归一化芯片箱要点名**：`looks_like_chip_box_name`（`:454-473`，只判断「像不像 R4/R5 芯片箱」，**不参与选品**）+ `scan_items` 收集（`:1028-1038`）与页末 warning（`:1061-1079`）+ `describe_scan` 尾部补一句（`:1284-1285,1330,1365`）。
   `scan_is_blank` 与 `describe_scan` 的分支判定**一行未改**（新增计数只进日志与文案），由 `test_blank_verdict_and_failure_path_unchanged` 锁定。
4. **实例配置同步放开**：`dist/B/config/instances/default.json` 与 `.tmp/verify-1126/instances/default.json` 里 7 型（装填/精力/连击/痛击/扩大/重击/特防）的 `selected_cases` 由 `["R4"]` 改为 `["R4","R5"]`；备份在 `.tmp/backup-instance-r5-20261126/`。

## 理由

- R5 芯片箱是本白名单里最贵的单品（120000，R4 只要 20000），「放开」必须是显式配置而不是默认静默放开；反过来默认值又必须等于旧行为（`("R4","R5")`），否则升级会悄悄改变老实例的购买范围。
- 旧日志在「货架能读、但都不是白名单商品」时只说这一句，用户无法区分「白名单窄」和「真售罄」，P-210 现场（02:23）货架上明明有 R5扩大/R5收割/R5神威/R5装填 四件在售。
- 命名只做观测不做决策：一旦让「像芯片箱」参与选品，截断名（`R5扩大`、`R4光幕芯`）就可能把没勾选的稀有度/类型买进来，代价是 120000。

## 验证

- `tools/test_limited_trade_r5_whitelist.py` 27 例绿；红证（`git show HEAD:agent/limited_trade.py` → `.tmp/red-p210/limited_trade_head.py`，`LIMITED_TRADE_MODULE` 指过去）2 FAIL + 7 ERROR。
- 既有六套全绿：scan_blank 12 / scan_report 9 / soldout 10 / price_text 7 / buy_guard 31 / strategies 33；老脚本 `tools/test_limited_trade.py` 37 项 OK（它用源码字符串锁「购买路径只看白名单商品」，本次把取串挪进 if 分支、原行原样保留，该守卫仍通过）。
- `dist/B` 实例改动后，`load_settings` + `build_whitelist` 实跑：`CHIP_RARITIES=('R4','R5')`、7 型 × 2 = 14 项（R4+R5），其余 23 素材/3 训练/2 模块逐字不变。

## 已知局限

- 连 R 前缀都被裁掉的截断名（如「收割芯片箱」）不进点名口径；它既可能是 R4 也可能是 R5，且「收割」不在 `chip_types` 里，白名单本就不收。
- 点名日志每页一行（first / second 各一行），不合并成一行。
- `tools/install.py --clean` 会重建 `dist/B/config/instances`，重装后需重勾 R5（或重放本次备份）。
- 真机尚未验证：R5 命中、120000 价格绑定、确认弹窗名字核对。

## 回滚

- 只想不买 R5：把 `chip_rarities` 改成 `["R4"]`（配置层，无需改代码），或把 7 型「品质」的 R5 去掉（实例层）。
- 整体回滚本提交即可（配置与代码同一次提交）。
