> 权威级别：权威结论

# 决策：资源统计读数双帧 + 方向/量级守卫（P-212，2026-11-26）

## 触发

2026-11-26 06:09 与 06:20 两次 0 花费 / 真扣 75000 的 `ShopPurchase` 都被记成假账：

| 现场 | 记账 | 真值 | 根因侧 |
|---|---|---|---|
| 06:09 | coin 379957 → 2304957，delta **+1925000**（83%） | 304957 | after 读数多吞一位 |
| 06:20 同 run | coin 2304957 → 304957，delta **-2000000**（87%） | 304957 全程不变 | before 读数错 |
| 06:20 同 run | gem 8316 → 83，delta **-8233**（99%） | 8316 全程不变 | after 读数被截断 |

用户 10:30 拍板：「P212 做」。

## 结论

1. **双帧读数**：`read_resources(context, image, read_once=None, grab=None)`（`agent/resource_stats.py:358-382`）抓两帧各读一次；`_merge_two_reads`（`:322-355`）只有「两次都成功且值相同」才采信第一帧，否则 `value=None / unstable=True / alt_raw,alt_value` 并 warning。第二帧抓帧/读数抛异常 ⇒ 退回单帧（与旧行为一致），不打断任务（P-177 口径：统计是旁路）。
2. **体力读数越界即失败**：`_ap_value_sane`（`:252-262`）把 `current>max` 或负数当识别失败，挡住「51/240 被读成 1240/240」。
3. **方向守卫**：`TASK_DIRECTIONS`（`:385-409`，覆盖全仓 `resource_stats` 用到的 6 个 task）
   - `ShopPurchase` / `ChipCraft`：coin、gem 只减
   - `DailyRewards` / `MailAttachments` / `InfraShift`：coin、gem 只增
   - `StartUp`：coin、gem 不变
   - 体力不在表内（嗑药增、扫荡减都合法），只判量级
   表与 pipeline 声明的一致性由 `test_direction_table_matches_pipeline_declarations` 扫 `assets/resource/pipeline/**/*.json` 锁死，新增 task 漏挂会红。
4. **量级守卫**：`GUARD_MAX_RATIO`（`:411-418`）金币/粲晶 `|delta| > 50% × max(|before|, |after|, 1)` 拒收；体力改用一管体力硬上限 `max(240, before.max, after.max)`（`:420-438`）。
5. **拒收的处理**：`evaluate_deltas`（`:475-505`，纯函数）返回 `(delta, rejected)`；`record_after`（`:545-580`）把被拒收的资源 `delta` 记 `null`（不写假账）、逐条 `log.warning`（含 run_id/任务/货币/before/after/delta/原因），jsonl 新增 `rejected`；`extra` 写入 `evidence_frames`（before/after 两帧路径，落 `logs/mask_fail/`）与 `unstable_frames`。
6. **兼容**：`SCHEMA_VERSION` 仍为 1；正常路径 jsonl 字段集合与旧版逐字段一致（`test_normal_record_keeps_legacy_fields` 锁定）。

## 阈值依据

- 50% 的分子分母都取自台账：三笔假账分别占余额 83% / 87% / 99%；台账里见过的**最大合法**单任务变动是限时贸易真扣 75000 / 304957 = **24.6%**。50% 给合法变动留 2 倍余量，同时把三笔假账全部挡掉。
- 用 `max(|before|,|after|)` 而不是单侧，是因为错读可能发生在任一侧（现场 1 错在 after、现场 2 错在 before）。
- 体力不能用比例：满体力一次扫荡 240→0 就是 100%，会被误杀。

## 为什么这样改（而不是别的）

- **不重读同一张截图**：同一帧读两遍只会得到同样的错（OCR 把图标当数字是确定性错误），所以第二帧是**重新截屏**。
- **不改 `format_summary`**：摘要格式被多处引用（壳表格/测试字符串），改它会扩散；拒收时摘要仍打印「识别失败」属于措辞不精确，真实原因在 jsonl `rejected` 与 warning 行。
- **拒收一律记 null 而不是记 0**：0 会被当成「没变」，等于另一种假账。

## 验证

- `tools/test_resource_stats_guard.py` 22 例绿；红证旧模块（`MCC_RESOURCE_STATS_AGENT_DIR=.tmp/red-p212/agent`）4 FAIL + 13 ERROR，4 个 FAIL 全是行为红（旧代码对假账连一行 warning 都不打）。
- 旧 `tools/test_resource_stats.py` 42 项绿；`tools/run_agent_tests.py` → 99 文件 / 1230 通过 / 0 失败 / 0 假绿。

## 已知局限

- 阈值只对着台账 3 笔假账 + 1 笔真实花费定，没有长跑校准：超过余额一半的**真实**大额消费会被拒收成 null（有 warning + 证据帧可复核），这是刻意选在保守侧。
- 双帧第二帧是新截图，动画/滚动期间可能把正常记账判成 `unstable`（delta=null），误报率未在设备上统计。
- 拒收证据帧依赖进程内 `_SESSION_FRAMES`；进程重启后走 `no_pair_before`，既无守卫也无证据对。
- 模块级 `_LAST_READ_IMAGES` 假设单实例串行（沿用现有 `_SESSION` 假设）。
- 真机未验证：真实 OCR 对图标/截断的读法、双帧在真实动画下的表现。

## 回滚

整体回滚本提交即回到「单帧 + 无守卫」。若只想关守卫保留双帧：把 `TASK_DIRECTIONS` 与 `GUARD_MAX_RATIO` 清空即可（`guard_delta` 对空表恒返回 None）。

## 追加（2026-11-26 11:20 · P-213 金币框加宽）

守卫上线后第一轮真机（10:59:46）就出现一次**误拒**：`金币 before=420957 after=2095 delta=-418862 原因=magnitude`。复核证据帧后确认守卫判得对——读数确实是错的，错在**框**：

- `RESOURCES["coin"]` 原 `ocr_offset`(37,-4,133,33) 从 690 起、`fixed_roi`(700,32,95,28) 到 795 止；六位数时数字串起点 x≈725、终点 x≈806，两侧都被切 ⇒ 只读到中间四位（`2095`）或丢末位（`42095`）。
- 改为 `ocr_offset`(67,2,140,28) / `fixed_roi`(720,30,140,28)：三帧实测（420957×2、304957）整串命中，置信 ≥0.99。

**为什么只改框、不改阈值**：把阈值放宽到能容忍 `2095`（差 99%）等于让守卫失效；加宽框是从源头消除错读，阈值保持保守侧。

**代价**：新框左边距从 690 移到 720，若某主题的星币图标右移或数字左移超过 30px 会切掉首位；用 `tools/test_resource_stats_coin_roi.py` 的常量断言（框必须覆盖真值文字框）在改框时立刻报错。

**验证**：6 例（3 常量 + 3 真 OCR）绿；红证 3 failures；fixture 是真机帧裁剪（`tools/fixtures/resource_stats/coin_420957_topbar.png`），不依赖设备。

**未验证**：七位数、不同主题描边、1080p/1440p 的等价框（当前只保证 1280×720）。


## 追加（2026-11-26 13:35 · P-214 预期支出放行）

真机 12:02 轮（`.tmp/verify-1126/cases/limited-ONE/20261126-120205`）连买两件 R5 芯片箱：108000 + 120000 = 228000，星币 420957→192957（占余额 54%）。守卫按 50% 比例判 `magnitude` 整笔拒收——拦的对象变成「合法的真实支出」，账本反而把这笔钱丢了。用户 m03236 拍板：方案 A（按预期支出放行）。

### 结论

1. **业务侧登记**：`agent/limited_trade.py` 新增 `record_confirmed_spend(price)`（`:195-216`），**只在购买确认弹窗核对通过后**把弹窗实读售价累加（读不到价时由调用方传计划价），写进 `_SESSION["expected_spend"]` 并调用 `resource_stats.set_expected_spend("ShopPurchase", total)`；`setup` 与 stats before 阶段各清一次（`limited_trade.py:1575`、`resource_stats.py` before 分支）。
2. **统计侧放行**：`agent/resource_stats.py` 新增 `_EXPECTED_SPEND`（task → 金币）与 `set_expected_spend/get_expected_spend/pop_expected_spend`，容差 `EXPECTED_SPEND_MARGIN_RATIO = 0.05` / `EXPECTED_SPEND_MARGIN_ABS = 1000`；`guard_delta(..., expected_spend=None)` 只在 `key == "coin"`、`delta < 0` 且 `|delta| <= expected * 1.05 + 1000` 时放行量级守卫。方向守卫与粲晶的比例守卫不变。
3. **生命周期**：before 清零（防上一轮串账）→ 确认购买后累加 → after 记账后 `pop`。预期支出只对一个任务的一轮有效。

### 为什么这样定

- **只做上界、不做下界**：「购买所有本商品」会因限购/售罄中途停手，实扣少于预期是合法的；要拦的异常是「花超了」。
- **必须绑预期支出**：若直接给 ShopPurchase 免掉量级守卫，P-212 的两笔假账（+1925000 / -2000000）会重新进账本；绑上预期支出后，假账只有恰好等于预期支出的巧合才能混过。
- `_EXPECTED_SPEND` 键是 task 名而不是全局单值：`ChipCraft` 同用金币，登记不能串过去（测试 `test_expectation_is_per_task` 锁死）。

### 验证

- `tools/test_resource_stats_guard.py` 新增 `ExpectedSpendTests` 9 例：注册表 set/get/pop、0/None/非法串清空、12:02 读数未登记仍拒收 / 登记后放行、边界 211000 放行与 211001 拒收、实扣少于预期放行、增加仍按 direction 拒收、粲晶大额仍拒收、按 task 隔离。该文件 31 例绿。
- 新增 `tools/test_limited_trade_expected_spend.py` 7 例：累加两件=228000、非法价不登记、登记后 12:02 读数放行、未登记仍拒、`STATS_TASK` 与 pipeline 的 task 参数一致、setup 在 `_SESSION.clear()` 之后清零、确认分支确实调用累计函数（源码契约）。7 例绿。
- 红证：HEAD 副本（`.tmp/red-p214/`）→ 守卫文件 9 errors、限时贸易文件 7 errors（旧模块无 `set_expected_spend` / `STATS_TASK`）。
- `tools/test_resource_stats.py` + `test_resource_stats_coin_roi.py` + 上述两文件合计 44 例 OK；全量 `tools/run_agent_tests.py` 结果见台账 P-214 行。

### 已知局限

- 预期支出依赖弹窗实读价：弹窗没出现（放行交给 Buyit 的 8s 超时）时本轮不登记，多件连买仍可能被比例守卫拦。
- 跨模块靠进程内全局（与既有 `_SESSION` 同一假设：单实例串行）。
- 真机未复跑（要再花约 228000 星币才复现「一次任务连买多件」）。

### 回滚

`guard_delta` 不再传 `expected_spend`（或删掉放行分支）即回到 P-212 行为；`limited_trade` 侧的登记退化为无害写入。
