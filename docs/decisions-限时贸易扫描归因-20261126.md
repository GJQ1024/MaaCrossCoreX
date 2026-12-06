> 权威级别：权威结论

# 决策：两页商品扫描的归因口径（P-209）

- 日期：2026-11-26
- 范围：`agent/limited_trade.py` 的 `describe_scan`（日志/面板里的「未执行购买」原因）
- 触发：P-208 的成因记录被这句日志带偏（见 `docs/问题登记.md` P-208/P-209）

## 结论

1. **售罄件不进「可用商品」清单**：`describe_scan` 在拼 `live` 时跳过 `sold_out=True` 的条目；售罄单独按名字去重后计入 `sold_out`。
2. **同名件按名字去重**：一页里同件多读、或两页重叠列读到同一件，只算一件；任一次读到价就按「有价」算（价格是加分信息，不因另一页漏读而丢）。
3. **文案优先级**：无可用件且有售罄 → 「两页商品均已售罄（N 件）」；无可用件 → 「两页都没有识别到可用商品」；有可用件但全读不到价 → 「识别到 N 件商品但价格全读不到，不猜价格故不购买」；其余保持不变。

## 理由

- 旧实现把售罄件算进 `live`，于是 `not live and sold` 这条分支**永远不可达**，售罄场景只能落到「价格全读不到」上 —— 文案描述了错误的原因。
- 两页重叠是常态（货架拖动 260 px、列宽约 216 px，重叠一列多），同一件被两页各读一次就会把件数翻倍；01:59 帧的「4 件」正是 2 件 × 2 页。
- 归因文案直接决定排查方向：P-208 当时按「价格读不到」去查价格正则，实际现场是「唯一白名单件已售罄」。这类误导比少买一件更贵。

## 验证

- 新增 `tools/test_limited_trade_scan_report.py` 9 例：四个分支 + 去重/取有价 + 真实帧 `0006_020945.png` 端到端（两页各只认出 R4特防芯片箱 1 件且售罄，旧实现报 2 件「价格全读不到」）。
- 绿证：`-m unittest tools.test_limited_trade_scan_report` → 9/9 OK。
- 红证：`LIMITED_TRADE_MODULE=.tmp/red-scan/limited_trade_head.py`（= 8e9346e 版）→ 4 failures。
- 回归：限时贸易六套 `test_limited_trade / scan_report / soldout / price_text / buy_guard / strategies` → 90 例 OK。
- 离线复算 01:59 帧 `.tmp/verify-1126/nd_015945.png`：旧文案「4 件」= 亚金合金 + R4特防芯片箱 各两页重复、全售罄。

## 已知局限

- `items` 语义从「两页识别到的条目数（含售罄、含重复）」变成「去重后的可用件数」，与 `priced/unpriced` 同一集合；若有外部读者按旧语义理解日志，需要以本条为准。
- 去重按商品名：同型不同稀有度（R4/R5 同名）本来就靠 `_canonical_item` 的稀有度守卫区分，名字不同不会互相吞。
- 只在 1280x720 实机帧上验证过；1080p/1440p 的 OCR 行布局未复核（同 P-207）。

## 回滚

单文件：`agent/limited_trade.py` 的 `describe_scan` 恢复「`live = first_all + second_all`、`sold = len(sold_out)`」两行即可；测试 `tools/test_limited_trade_scan_report.py` 随之作废（红证路径也一并失效）。

## 待定

- 真机复跑一次「白名单件全售罄」的货架，确认新文案出现在 `agent.log`（P-209 的「待实机」项）。
- 是否把「同件两页重复」也在 `_SESSION["first"]/["second"]` 层面去重（目前只影响归因文案，不影响购买计划：计划走 `select_purchase_plan` 的 `merge_page_items` 已去重）。
