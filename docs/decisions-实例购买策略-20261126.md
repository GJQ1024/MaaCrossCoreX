> 权威级别：权威结论

# 决策：实例购买策略的落地口径（2026-11-26）

## 结论

- **配置 1** `dist/B/config/instances/default.json`（InstanceName「配置 1」）现值为：素材=仅购买一个本商品、芯片箱=仅购买一个本商品、技能书=只购买特价商品、模块=当没有其他满足要求商品时购买本商品。这与用户 2026-11-26 的拍板（只迁芯片箱与素材，技能书保持只买特价）一致，**不再改动**。
- **配置 2** `dist/B/config/instances/c5fe2ff2.json` 保持四类全「仅购买一个本商品」**不动**：它原本就是这个语义，用户拍板针对的是配置 1 的迁移。

## 理由

- 用户 11-26 拍板原文口径：芯片箱从「购买所有本商品」(index 0) → 「仅购买一个本商品」(index 1)、素材从「当没有其他满足要求商品时购买」(index 2) → 「仅购买一个本商品」(index 1)；技能书「只买特价」(index 3) 保持。
- 现值与目标一致来自 11-26 01:18–02:17 三轮实机验证（C-1 素材 ONE、C-2 芯片箱 ONE、02:17 DISCOUNT 复跑）写回实例文件的残留，**不是显式迁移脚本**；因值已正确，不额外改文件，避免把已正确的配置再动一次。
- 配置 2 若改成技能书 DISCOUNT，等于替用户改另一套配置的意图；用户只要求迁移既有选择，未要求统一两套配置。

## 验证

- `dist/B` 下用真实产物加载：`load_settings()` → `strategies={'materials':'仅购买一个本商品','training':'只购买特价商品','modules':'当没有其他满足要求商品时购买本商品','chip_boxes':'仅购买一个本商品'}`，`enabled={'materials':True,'training':True,'modules':False,'chip_boxes':True}`，`chip_types` 7 项（装填/精力/连击/痛击/扩大/重击/特防）。
- 索引解析链路：`agent/limited_trade.py` 的 `load_settings` 从 `TaskItems[].sub_options[].index` 取名（`限时贸易_素材购买策略` 等），`PURCHASE_STRATEGIES` 顺序 = [购买所有本商品, 仅购买一个本商品, 当没有其他满足要求商品时购买本商品, 只购买特价商品]。

## 已知局限

- `dist/` 与 `install/` 的实例配置**不在 git 里**，`tools/install.py` 全量重建（`--clean`）会清掉 `dist/B/config/instances` ⇒ 重建后必须重新落这两份配置，否则回到界面默认。
- 本次未做「迁移脚本」；若以后要让新装机也默认这套策略，应改 `assets/interface.json` 的 `default_case` 而不是改实例文件。

## 回滚

无代码改动；如需回滚，把配置 1 的芯片箱 `index` 改回 0、素材改回 2（原值），即回到 11-26 之前的语义。
