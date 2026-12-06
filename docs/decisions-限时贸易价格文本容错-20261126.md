> 权威级别：权威结论

> 日期：2026-11-26 02:05 ｜ 关联：P-208、P-168、P-206

# 决策：限时贸易价格文本容错（P-208）


## 结论

价格文本正则从 `^\d{1,9}$` 改为 `^[^\w]{0,3}(\d{1,9})$`，价格取第 1 个分组（`agent/limited_trade.py`）。
含义：允许数字前最多 3 个**非文字**符号（`@`、`¥`、`*`、空格等，`\w` 覆盖中文/字母/数字/下划线），
数字仍必须在结尾且 1–9 位。

## 理由

- 实机证据（2026-11-26 01:59:45 留帧 `C:\Users\吴天英\.crosscore-auto\needframes\limited_trade_trade_no_candidates_20261126_015945.png`）：
  价格条最左边是六边形星币图标，OCR 有时把图标粘成符号 —— 该帧 R4灵巧芯片箱 读成 `@ 20000`（1280 (310,578,90,24)，置信 0.860），
  同帧其他价格（`120000` 等）是干净的，说明这是**偶发**形态而不是固定前缀，不能靠 ROI 偏移解决。
- 只认纯数字的后果是双向的：DISCOUNT/FALLBACK 把整件排除在比价之外（静默少买，P-168「没买全」的一支），
  ONE 却在「价格未知」下照样买（不受价格保护）。两类错都属于「不该花的钱」。
- 收窄边界：`[^\w]` 不含中文与字母，`0–3` 个前缀上限很小，所以 `剩余1`、`R4`、`已售罄`、`12.5` 都不会被当成价格；
  这三类反例都写进了测试。

## 验证

- 新增 `tools/test_limited_trade_price_text.py`（7 例）：判定表 7 正 / 10 负 + 该帧端到端（R4灵巧=20000、售罄件照标、`剩余1` 不当价）。
- 绿：`python -m unittest tools.test_limited_trade_price_text -v` → 7/7 OK；限时贸易四套（price/soldout/buy_guard/strategies）81 例 OK。
- 红：`LIMITED_TRADE_MODULE=.tmp/red-price/limited_trade_head.py`（= 32a5394 版）→ 5 failures（`None != 20000`）。

## 已知局限

- 只在 1280x720 实机帧上验证；图标有时会被 OCR 读成数字（例如 `020000`），那种形态仍按原值解析，本轮未观测到。
- 允许 3 个前缀符号是经验值：若后续出现更长的装饰串，仍会被判「读不到价」（fail-closed，不会买错，只会少买）。
- 真机复跑尚未做：需等货架刷新后看 DISCOUNT 是否命中该类商品。

## 回滚

把 `_PRICE_TEXT_RE` 改回 `^\d{1,9}$` 并同步删掉 `scan_items` 里的 `price_match.group(1)` 取组（或直接 revert 本次提交），
同时回退 `tools/test_limited_trade_price_text.py`。
