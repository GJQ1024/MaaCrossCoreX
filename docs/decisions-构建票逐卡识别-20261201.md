> 权威级别：权威结论

# P-276 构建票逐卡识别定案

## 结论

构建票订单识别必须逐张处理候选图标。对每个图标，只在该卡自身的数量区域运行 OCR，并只在同一卡的交付按钮区域匹配按钮模板。仅当图标、数量与按钮三项全部通过且完整匹配候选恰好一张时，才把该卡按钮框交给既有 `infra_deliver_order`；0 张或多于 1 张完整匹配均返回未命中，不交付。

适用于构建票消耗档位 6、8、10、16、18。OCR 文本必须完整匹配所选档位的现有数量正则。所有模板阈值、ROI 偏移、交付动作与动作后的结果核验保持原契约。缺图标、数量无法确认、按钮缺失、OCR 多义或多个完整候选均 fail-closed。

## 依据

用户提供的多卡订单帧离线回放中，两张构建票图标分别以 0.941809、0.950874 命中；右卡数量区域可读 `X10`（0.920229）。现有 And 链返回了另一张卡的数量 OCR 框，导致按钮搜索基于错误卡片区域而未命中。根因是同屏多个卡片时跨子识别没有保持候选归属。截图原件作为用户提供的证据附件留存；本机物化路径和附件标识不写入仓库文档，证据位置见 `docs/问题登记.md` P-276。

## 不变量与范围

- 保留现有图标、金额及按钮模板，阈值均不下调。
- 保留每档现有数量正则及图标相对 ROI、按钮相对 ROI。
- 只对一个完整匹配卡片返回按钮识别框；交付继续经过 `infra_deliver_order` 和现有后续计数核验。
- 不更改普通/稀有星币单开关，也不自动交付星币订单。
- 本修法不属于 `docs/项目规范.md` §22 反模式 1–10：不固定设备端口、不增延时/兜底 next/放宽阈值、不把点击当成功、不依赖单帧推断、不假设固定起始页，也不改共用节点。
- 资源消费遵守 `docs/项目规范.md` §18：任何判据不完整或歧义均不执行交付。

## 验收

离线行为测试 `python tools/run_agent_tests.py --only infra_build_ticket_ocr`：18/18 通过，覆盖逐卡唯一命中、数量/按钮缺失、OCR 歧义、多张完整匹配拒绝、严格相同跨模板候选去重、相邻/高重叠异卡共用按钮仍拒绝、ROI 缩放/裁边及点击框中心；`python tools/run_agent_tests.py --only order_delivery_wiring`：6/6；`python -m py_compile agent/infra_order.py tools/test_infra_build_ticket_ocr.py` 通过。发行版 Python `dist/B/python/python.exe tools/validate_resource.py --resource assets/resource` 通过（48 pipelines / 1470 nodes，含既有坐标警告）。文档同步后复跑 `python tools/gen_open_issues.py --check` 与 `git diff --check`。`python tools/gen_task_flow.py --check` 因 4 份既有生成文档不同步而失败，本次未覆盖这些文档。

真实 Maa Custom Recognition 离线回调由 Framework 父进程 + AgentClient TCP + 独立 AgentServer 子进程对静态图片运行，控制器输入方法均设为抛错，三次探针输入记录均为空：①合成单卡（遮暗左卡、保留原右卡）期望 X10，Recognition.Succeeded，返回按钮框 `[975,335,193,35]`，DoNothing 成功；②同一合成帧期望 X8，Recognition.Failed/no box；③用户原始双卡 X10 帧，两张卡各自数量与按钮均命中，因完整匹配为两张而 Recognition.Failed/no box。原始用户截图作为证据附件留存，不在台账内记录本机物化路径或附件标识；成功正例是合成静态图，不是真实游戏帧，故只证明 callback/坐标传递的离线行为，不构成真实多卡画面覆盖或设备验收。

实机安全验收已完成（2026-12-02 21:47–21:48）：授权测试 MuMu 模拟器上运行一次订单_任务（60s，succeeded=True），构建票 10 唯一匹配并交付记账；两张普通星币单未点击，稀有星币识别两次未命中，随后安全返回主界面。截图位于 `.tmp/verify-order/p276-accept/cases/p276-accept/20261202-214735/`（01_before_order_woke.png、02_after_order.png、03_final_lobby.png）。点击成功仍不作为最终成功，须以交付后状态核验为准。

## 状态

源码实现、离线单测（行为 18/18、订单接线 6/6）、发行版资源校验（48 pipelines/1470 nodes）已有通过记录。最终去重采用严格几何三元组：仅跨模板且图标框、数量 OCR 框、按钮框完全相同才折叠；任何同按钮但非精确同卡候选均按歧义拒绝。2026-12-02 独立只读审查未发现明确误合并路径；审查认为可能保守漏掉同卡近似重复，但符合 fail-closed。`dsh_code_review` 因 Harness 内部错误 `Cannot read properties of undefined (reading 'id')` 终止，不计作成功审查。本轮重跑静态 callback 受运行库缺失阻塞：找不到 `install/runtimes/win-x64/native/MaaAgentServer.dll`（或依赖），故旧版 callback 证据不作为当前去重逻辑的新验证。设备验收于 2026-12-02 完成：普通星币单未触发交付，稀有星币识别未命中并未交付；构建票唯一命中、点击及交付记账成功，随后安全回到主界面。保留安全原则：完整唯一匹配才交付，判据缺项或存在歧义即不点击；点击后仍核对结果。资源校验使用发行版 Python 通过（48 pipelines / 1470 nodes，带既有坐标警告）。

## 2026-12-02 更新

授权测试 MuMu 模拟器实机验收（B服 v3.3.1、1280×720），按目标 android_id 唯一锁定。唤醒屏保后设置好友/访问/普通星币/经验为 No，稀有星币及构建票 6/8/10/16/18 为 Yes；运行一次订单_任务（60s，succeeded=True）。构建票 amount=10 唯一命中 `[1091,134,72,79]`，按钮 `[975,335,193,35]` 被点击，交付记账从 (8,8) 到 (7,8)；同屏两张普通星币单未点击、infra_coin_order 未触发，稀有星币识别两次未命中。随后安全滚动至底并回到主界面。证据截图见 `.tmp/verify-order/p276-accept/cases/p276-accept/20261202-214735/`。

离线修复：`agent/infra_order.py::_same_card_candidate` 改为按跨模板同卡几何重叠去重，修复 `构建票.png`（72×79）与 `构建票金色.png`（69×66）对同一卡重复命中造成的歧义；`InfraRareCoinOrderRecognition`（`infra_rare_coin_order`）及 `_is_gold_rare_card` 改用左侧金卡卡头 ROI `_card_offset_roi(icon, [-125, -48, 132, -4], image)`，修复 `frame_a_rare_and_normal.png` 误裁右侧邻卡回归。

离线探针 `.tmp/p276_verify_fix_offline.py`：status=PASS，14/14 项通过，adb_calls=0、device_actions=0；定向单测 39 passed、0 failed。实机安全验收已于 2026-12-02 完成，结论见上；保留逐卡完整匹配、歧义不点击、交付后核账原则。
