> 权威级别：权威结论

# 芯片整理：把合成页的筛选范围移植到仓库页（P-179 / P-197，2026-11-25）

## 结论

1. 任务显示名「芯片筛选-仓库」→ **芯片整理**（只改显示名与 doc，`entry=ChipDetailReadTask` 与两个旧 option name 一律不动，老配置不失配）。
2. 仓库页筛选用**真面板**（不是逐张详情里过滤）：新增三个 checkbox option——`芯片整理_芯片品质`（R1..R5）、`芯片整理_主技能`（37 项）、`芯片整理_主技能等级`（主技能等级1|2|3）——结果走 `selected_cases` 落盘，agent 侧 `parse_scope_options` 读同一份快照。option 总数 101 → 104。
3. 多条件是**多组 OR**：任一项都不选 = 不过滤；选中 N 组就依次「设一次范围 → 扫一遍 → 只剩空格即止」，组间切范围、不去翻页。
4. 设范围的每一步都 **fail-closed**：面板打不开 / 品质坐标点不中 / 主技能文字点不中 / 「确定」后按钮没变成金色「筛选中」 ⇒ `status=filter_failed`，一张都不处理，绝不带着不确定的筛选去读详情。
5. 进仓库的导航修成「识别『基地』+ 反算偏移」（P-197），不再用算错的固定偏移。

## 理由

- 仓库页 449/600 张时，逐张长按读详情约 4 s/张 ⇒ 近 30 分钟全花在弹窗上；筛选把待读数从「全部」降到「目标品质+技能」。用户就是要「只看我要的」，这也是他自己在游戏里做的操作（m09696 拍板做这一项）。
- 筛选按钮的**唯一可信判据是按钮文案**：点「确定」后按钮由「筛选」变金色「筛选中」，而容量读数仍是总数（449/600 不随筛选变化）。所以复核读 `WAREHOUSE_FILTER_ROI` 的 OCR，读不到「筛选中」就按「没生效」处理。
- 空结果要能正常收尾：R1 在这台账号上一张都没有，网格显示「暂无芯片 NO CHIP」。`presence` 模式下「第一格就空」即结束这一组，仍要求 `completed=True` 且零异常（否则会天天报失败）。
- 组间收尾判据用「网格出现空格」而不是容量：筛选后容量读数不可信（见上），逐格 presence 是页面当前状态的直接观测。

## 证据

- 离线：`tools/test_chip_filter_scope.py` 12 例（三维度解析、空条件不碰面板、有遗留筛选要重置、点位=品质坐标 (977,207)+「引爆」+「主技能等级2」、面板打不开 fail-closed 零点击、确定后按钮没变金 ⇒ False、filter_init 失败 status=filter_failed 且零 chip 处理、不过滤时容量 5 全读、过滤时第 4 格空即停、多组 R4→R5 时 scope_calls 两组 + top_resets=1 + pass_index=1）；`tools/test_chip_detail_read.py` 6 例（窄带补读技能名、读不到不猜、等级行 <4 拒绝、重名拒绝、`canonical_skill_name` 5 断言、三次稳定读数）。红证：`MCC_CHIP_FILTER_AGENT_DIR=D:/Trae-CN/MAA/.tmp/agent-pre179`（旧 agent）跑 12 例全红，`...pre179-read` 跑详情 2 例红。
- 实机（emulator-5556，1280×720，`tools/run_device_verify_chip_scope.py`）：①R1 ⇒ 「暂无芯片」、`completed=True`、处理 0、零异常（`.tmp/verify-chip-scope/cases/scope/20261125-145141`）；②R5+主技能「穿甲」⇒ read=12、capacity=449、计划=2（dry-run 没点锁）、九项判据 `scope_applied/filtered_scan/scope_calls_match_groups/finish_plan_is_filtered/attempted_equals_read/zero_anomalies/completed/read_positive/read_less_than_capacity` 全 true（`.tmp/verify-chip-scope/cases/scope/20261125-150911`）。
- P-197：修前 `maafw.log` 里 `芯片_主界面进仓库` OCR 命中「基地」框 `[607,667,38,21]` 却点 `[1259,120]`（右上角活动图标）⇒ 被带进「每日签到」，`芯片_寻路` 20 s 全子节点超时失败（`.tmp/verify-chip-scope/cases/scope/20261125-144121`，帧 `.tmp/p179-navfail.png`）；修后同一节点一次到位（`20261125-150911`）。

## 已知局限

- 只验了 1280×720（16:9）。筛选面板点位沿用 `agent/chip_build_select.py` 的 1920 参考坐标，运行时按 `viewport.scale_*` 换算；其它 16:9 分辨率未逐一实机验证。
- 「主技能」37 项只按**面板文字**点，不做「点完复核高亮」：复核靠最后「确定」后的按钮文案（只有全部设置成功按钮才会变金）。所以中途某一项点歪但仍点了确定 ⇒ 按钮仍会变金，此时筛选内容可能与预期不符（详情读到的技能名会与目标不符，但本任务不按技能名过滤详情，只按阈值判定）。
- 组间切换范围会重置面板（`_reset_panel` 后重设），每组约多花 5 s；组数多时可感知。
- 全量扫描（不选任何条件）仍是 4 s/张、449 张约 30 分钟——本功能不加速「全量」，只让「按条件」变快。实机全量跑到第 30 余张人工中止（Ctrl+C）。

## 回滚

单入口三文件：`assets/interface.json`（删 3 个 checkbox option 与任务上的引用）+ `agent/chip_filter_flow.py` + `agent/chip_pipeline.py`（`git revert` 对应提交），四个副本同步覆盖即可；`presence` 分支与旧路径互不干扰，回退后退化为「按容量全量扫描」。P-197 的导航修复独立于本功能，单独保留也成立。

## 待定

- 是否把「筛选后的容量读数」也做出来（游戏不更新该数字，可能要靠数格子）——本轮不做。
- 是否给「芯片整理」加「设好范围就停、不读详情」的形态（现在 `LAA_CHIP_FILTER_DRY_RUN=1` 只影响上锁/解锁，仍会读详情）。
