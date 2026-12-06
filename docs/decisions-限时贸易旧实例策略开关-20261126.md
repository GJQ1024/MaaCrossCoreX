> 权威级别：权威结论
> 本文是 P-224 的落地口径（2026-11-26）。首行级别标记供 `tools/ci/check_docs_index.py` 机器识别，解释文字从本行起写。

# 决策：限时贸易「旧实例策略兼容」开关（P-224，2026-11-26）

## 现象

- 存量实例 `dist/B/config/instances/default.json` 里，`限时贸易_素材购买策略.index=2`（当没有其他满足要求商品时购买本商品）、`限时贸易_芯片箱购买策略.index=0`（购买所有本商品），即旧版默认值。
- 新版界面默认是「仅购买一个本商品」（`agent/limited_trade.py` 的 `DEFAULT_SETTINGS["strategies"]`，四个分类同值）。打开界面看到的新默认与实例实际执行的行为不一致：界面显示「仅购买一个」，实际按实例里的 index 2/0 跑（素材兜底、芯片箱全买）。

## 根因

- 实例文件存的是 **index**（`TaskItems[].option[].sub_options[].index`），`agent/limited_trade.py` 的 `load_settings` 用 `_select_case(item, PURCHASE_STRATEGIES, default)` 先看 `selected_case` 再看 `int(index)`；`PURCHASE_STRATEGIES` 顺序固定为（购买所有本商品, 仅购买一个本商品, 当没有其他满足要求商品时购买本商品, 只购买特价商品）。
- 改 `assets/interface.json` 的 `default_case` 只影响**新建**实例/未落盘的项，不会回写已有实例里的 index ⇒ 旧实例不会自动跟随新默认。

## 结论

新增界面选项 `限时贸易_旧实例策略兼容`（task `限时贸易所购买` 的 option 末尾），两个 case 固定为：

1. `迁移到新版默认（素材/芯片箱仅购买一个）` —— **默认值**。素材、芯片箱中**值仍等于旧默认值**的项改按「仅购买一个本商品」执行。
2. `沿用旧版默认（素材兜底、芯片箱全买）` —— 实例里存什么就按什么执行，一个值都不改。

- **为什么默认迁移**：延续 2026-11-26 的拍板（存量实例的素材/芯片箱应落到「仅购买一个本商品」），见 `docs/decisions-实例购买策略-20261126.md`。默认迁移让「打开界面什么都不动」的人得到与新默认一致的行为；想保持旧行为的人自己切到「沿用旧版默认」。
- **为什么不动技能书与模块**：技能书的「只购买特价」是用户显式选择（index 3），模块的兜底同样是既有决定；本开关只解决「素材/芯片箱的旧默认值要不要重新解释」，不替用户改这两类的意图。`LEGACY_STRATEGY_DEFAULTS` 因此只有 materials / chip_boxes 两项。
- **为什么只在「值等于旧默认」时才改**：只能按值猜意图。把「素材=兜底 / 芯片箱=全买」当作「没选过、沿用旧默认」的证据，值一旦不是旧默认（例如只买特价、仅购买一个）就说明用户显式选过，必须原样保留 —— 这也让开关在迁移模式下是幂等的（迁移一次后再读不会二次变形）。
- 实现位置：`agent/limited_trade.py` 常量 `STRATEGY_COMPAT_OPTION` / `STRATEGY_COMPAT_MIGRATE` / `STRATEGY_COMPAT_LEGACY` / `STRATEGY_COMPAT_CASES` / `LEGACY_STRATEGY_DEFAULTS`；`load_settings` 在四个策略读完**之后**读取该选项（`_select_case(..., STRATEGY_COMPAT_CASES, STRATEGY_COMPAT_MIGRATE)`，缺省/读不到一律按迁移），逐项改写并各打一条 `log.info`。`training`/`modules` 的读取与 `_select_case`/`_switch_enabled` 语义、扫描/购买逻辑均未改动。

## 验证

- 新增 `tools/test_limited_trade_legacy_compat.py`（17 例，unittest，`load_settings(显式路径)` + tempfile 造实例，不依赖 `dist/B` 真实实例）：选项缺失按迁移、显式迁移、显式沿用、选项 index 0/1 两种形式、素材=只买特价不被改写、芯片箱=仅购买一个不被改写且无迁移日志、技能书/模块两种模式都不变、缺 task/坏 JSON/缺文件回落 `DEFAULT_SETTINGS`、策略用 `selected_case` 字符串也生效、常量契约、`interface.json` 选项与 task option 列表接线。
- 红证（实现前）：`./dist/B/python/python.exe tools/test_limited_trade_legacy_compat.py -v` → `Ran 17 tests ... FAILED (failures=2, errors=12)`，退出码 1（新常量不存在 ⇒ `AttributeError`；行为断言 `'当没有其他满足要求商品时购买本商品' != '仅购买一个本商品'`）。完整输出留在 `.tmp/ledger/p224-red.log`。
- 绿证（实现后）：同命令 `Ran 17 tests ... OK`。
- 真实实例只读复核：`load_settings("dist/B/config/instances/default.json")` → `strategies={"materials":"仅购买一个本商品","training":"只购买特价商品","modules":"当没有其他满足要求商品时购买本商品","chip_boxes":"仅购买一个本商品"}`（选项缺失 ⇒ 按迁移；技能书/模块保持原值）。
- 同级回归与副本一致性见 `.tmp/ledger/p224.md`。

## 已知局限

- **按值猜意图**：用户在界面上显式把素材选成「当没有其他满足要求商品时购买本商品」、或把芯片箱选成「购买所有本商品」时，值恰好等于旧默认值，迁移模式下会被当成「沿用了旧默认」而改写。想保留这两个显式选择，必须把开关切到「沿用旧版默认」。
- 开关只作用在 `load_settings` 读取之后（内存里的 `settings["strategies"]`），**不写回**实例文件；所以每次加载都要靠这个开关重新解释，实例文件里的 index 始终保持原样（这是刻意的：那份实例是「要被解释的数据」，改动它会丢掉回滚依据）。
- 旧版 GUI/其它工具若不认识该选项，读到的仍是实例里的 index 原值；行为差异只出现在 agent 侧。

## 回滚

- 首选：删掉 `assets/interface.json` 里的 `限时贸易_旧实例策略兼容` 选项定义，并把它从 task `限时贸易所购买` 的 option 列表里去掉（同步 `install/`、`dist/A/`、`dist/B/` 三份副本）。界面不再出现该开关，实例文件里存的 index 重新成为唯一依据。
- 只做上一步时，**agent 侧缺省仍是迁移**（`_select_case` 的 default 是 `STRATEGY_COMPAT_MIGRATE`），所以没有记录该选项的实例仍会被迁移。要完全回到 P-224 之前「照旧执行」的行为，再移除 `agent/limited_trade.py` 里的兼容逻辑（`STRATEGY_COMPAT_*` / `LEGACY_STRATEGY_DEFAULTS` 常量与 `load_settings` 中的 `compat` 分支），并同步三份 agent 副本。
- 实例文件 `dist/B/config/instances/default.json` 本次**未改动**（保持 index 2/0/3/2），回滚不需要恢复数据。

## 相关

- `docs/decisions-实例购买策略-20261126.md`（存量实例现值与用户拍板口径）
- `tools/test_limited_trade_strategies.py`（购买策略语义）
