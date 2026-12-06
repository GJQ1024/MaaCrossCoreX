> 权威级别：权威结论

> 日期：2026-11-26 06:20 ｜ 关联：P-211、P-168（复核 B2）、P-209

# 决策：限时贸易扫描「空白」判据（P-211）


## 结论

`scan_is_blank` 从「零白名单商品 ⇒ 页面/识别异常」收窄成 **「零白名单商品 且 零货架可读证据」**：

- 可读证据 = 本次两页 OCR 读到的 **价格条条数 + 折扣角标条数 + 售罄角标条数**，由 `scan_items`
  按页累加进调用方传入的 `stats`（键 `price_marks` / `discount_marks` / `sold_out_marks`）。
- 判据：`scan_is_blank(first_all, second_all, stats)`；`stats=None` 时退化成旧的两清单口径（兼容旧调用点）。
- 结论分三种，文案必须能分开：
  1. **整屏读不到**（零白名单商品 + 零角标）→ 识别异常：留帧 `trade_scan_blank`、`diag.fail`、
     `locate_failed=True`、`task_fail`（P-168 复核 B2 的兜底，行为不变）；
  2. **货架可读但白名单无货** → 正常无购：留帧 `trade_no_candidates`、`diag.notify(warn)`、
     `selected_total=0`、`stage="second"`，由 pipeline 的
     `限时贸易_返回第一页` → `限时贸易所购买_无可购完成`（`no_items`）收尾 —— 0 花费、任务 success；
  3. **有白名单货但没有满足策略的** → 沿用 P-209 的既有归因文案（未改动）。

星币 HUD **不算**可读证据：`COIN_BALANCE_ROI`（`LimitedTradeCoinOCR.roi` 同源）里的数字是 HUD，
货架没渲染出来时它照样读得到；若把它算成证据，P-168 B2 的兜底会被静默弄丢。

## 理由

- 实机证据（2026-11-26 06:06，0 花费，`.tmp/verify-1126/cases/limited-ONE/20261126-060616/`）：
  `film/0008_060647.png` 上货架清清楚楚，OCR 读到 53 行、10 条价格条（`120000`/`75000`/`30000`/
  `20000`/`18000`…）、2 条 `-10%` 折扣角标，但白名单是 7 个 R4 芯片箱类型（装填/精力/连击/痛击/
  扩大/重击/特防），货架上 `R5致命芯片箱`/`R4神速芯片箱`/`R4光幕芯片箱` 等一个都不在名单里。
- 旧实现只看 `scan_items` 的返回值，而它**只返回白名单命中项**（`_canonical_item` 不命中就丢），
  于是「有货但都不是白名单商品」被读成「两页整屏一个商品都没识别到」⇒ 0 花费的成功任务被判失败。
- 为什么不用「OCR 总行数」当证据：`scan_items` 拿到的 `all_results` 里混着导航栏、侧栏、
  「剩余1」「已售罄」等噪声，行数多不能证明货架区读到了；价格条是货架区特有的结构化读数。
- 为什么不用「售罄角标」单独兜底：售罄件本身也是白名单命中项（`sold_out` 分支），旧实现其实
  能识别；P-211 的漏点只在「白名单一件都没有」这一支，所以证据面要覆盖到与白名单无关的价格条。

## 实现（`agent/limited_trade.py`）

- `scan_items`：新增 `stats` 累加块（价格条排除 `COIN_BALANCE_ROI` 内的中心点）。
- 新增 `_mark_in_roi(mark, roi)`、`shelf_readable_marks(stats)` 两个模块级 helper。
- `scan_is_blank` 增加第三参 `stats`；`describe_scan` 增加 `shelf_marks` 参数与
  「货架可读（读到 N 个价格/折扣/售罄角标），但有货的商品都不是白名单商品，本轮不购买」分支。
- `scan_pages` 初始化四个 stats 键、按新判据调用、`diag.fail`/`diag.notify`/`log.error` 文案
  改成「既没读到商品也没读到价格/折扣/售罄角标」，并把 `shelf_marks` 传进 `describe_scan`。
- pipeline **零改动**：0 购买本来就靠 `限时贸易_返回第一页` → `限时贸易所购买_无可购完成` 收尾。

## 验证

- 新增 `tools/test_limited_trade_scan_blank.py`（12 例）：
  有价无白名单不 blank / 两页全空 blank / 只有售罄角标不 blank / 只有星币 HUD 仍 blank /
  白名单件必不 blank / 三种归因文案 / 0008 帧真实 OCR 切片端到端（走真实 pipeline 派发顺序，
  断言不 `diag.fail`、`selected_total=0`、最终命中 `限时贸易所购买_无可购完成`）/ 真空白仍 fail-closed。
- 绿：`python -m unittest tools.test_limited_trade_scan_blank` → 12/12 OK；
  限时贸易六套（scan_blank/scan_report/soldout/price_text/buy_guard/strategies）→ 102 例 OK；
  `python tools/test_limited_trade.py` → `LIMITED_TRADE_OK (37 tests)`。
- 红：`LIMITED_TRADE_MODULE=.tmp/red-scanblank/limited_trade_head.py`（= `git show HEAD:agent/limited_trade.py`）
  → **5 failures**（有价无白名单判 blank、售罄角标判 blank、归因文案、0008 帧端到端里的
  `diag.fail` 与证据计数），全部是语义分歧，没有一条是签名/导入错误。
- `python tools/ci/check_antipatterns.py` → 通过（新增 0）；`python tools/validate_resource.py` → PASS。

## 已知局限

- 证据只覆盖「价格条 / 折扣角标 / 售罄角标」三类。若某次货架刷新后**整个货架区既无价签也无折扣
  也无售罄**（例如刚点开还在淡入），仍会判 blank → `task_fail`（fail-closed 方向，宁可失败不静默）。
- 星币 HUD 与价格条共用「纯数字」OCR 口径，目前靠 `COIN_BALANCE_ROI` 排除；若以后 HUD 位置变了，
  要同步改 `COIN_BALANCE_ROI` 与 `LimitedTradeCoinOCR.roi`（`tools/test_limited_trade.py` 有断言守着）。
- 只在 1280x720 实机帧上验证；其他分辨率走同一套 1280 画布坐标，未见异常但未实机复跑。

## 回滚

把 `scan_is_blank` 改回 `return not first_all and not second_all`、`scan_pages` 里的
`scan_is_blank(...)` 去掉 `stats` 实参、`describe_scan` 去掉 `shelf_marks` 参数即可
（`stats` 累加块与两个 helper 可以留着无副作用），同时删掉 `tools/test_limited_trade_scan_blank.py`。
