> 权威级别：过程记录

# 资源统计 MVP

实现位置：`agent/resource_stats.py`（已注册于 `agent/main.py`）。
验证：`python tools/test_resource_stats.py`（26 项单元测试）+ `python tools/verify_resource_stats.py`（真实截图端到端）。

## 范围

只做四件事，不扩展成仪表盘：

1. **采集**：主界面顶栏三项资源（体力 / 金币 / 粲晶），用**图标锚定 ROI**做 OCR。
2. **收益口径**：任务开始前、结束后各抓一次，差值 = after − before。
3. **存储**：JSON Lines，按账号分文件。
4. **输出**：任务结束日志打一行摘要 + 导出 CSV。

## 核心原则

- **图标锚定**：先 `TemplateMatch` 定位资源图标，再以图标边界 + 固定偏移计算 OCR 区域。
  不同界面资源条位置会漂移，固定整屏坐标不可靠。
- **识别失败不写 0**：OCR 无结果、置信度低于阈值（0.85）、或数字解析失败时，
  该资源记 `null`，差值也为 `null`，绝不把失败当成 0 拉低曲线。
- **差值独立配对**：每次任务 `run_id` 独立配对 before/after，不复用上一任务的余量。

## 坐标基准

**统一使用 1280×720 归一化画布**（与全项目一致，见 `docs/coords.md` §1）。

- `ocr_offset`、TemplateMatch 的 `roi`、OCR 的 `roi` 均为 1280×720 画布坐标。
- MaaFramework 的 `run_recognition` 在 `pipeline_override` 中收到的 `roi` 按 1280×720 解释，
  运行时自动映射到实际截图分辨率，**不调用 `viewport.scale_roi`**（那是 1920 基准的遗留换算）。
- 不混用两套基准：换分辨率时由框架统一映射，避免 1.5 倍偏差。

## 资源定义

`RESOURCES` 字典（1280×720 画布坐标）：

| key | label | template | ocr_offset (dx, dy, w, h) | parser |
| --- | --- | --- | --- | --- |
| `ap` | 体力 | `HomeResourceAp.png` | (58, -6, 120, 40) | `parse_ap` |
| `coin` | 金币 | `HomeResourceCoin.png` | (67, 2, 140, 28) | `parse_int` |
| `gem` | 粲晶 | `HomeResourceGem.png` | (35, -6, 120, 40) | `parse_int` |

（2026-11-26 校对：本表此前有漂移，`ap`/`gem` 两行停留在旧值；现已与 `agent/resource_stats.py` 的 `RESOURCES` 对齐，`coin` 行含 P-213 加宽。）

- `ocr_offset` 是相对于图标左上角的 OCR 区域偏移（1280×720 画布）。
- `parse_ap` 解析 `current/max`（兼容全角斜杠 `／`），`parse_int` 解析纯数字（去逗号/空格）。

## 动作

| 动作 | 用途 | 行为 |
| --- | --- | --- |
| `resource_stats` (phase=before) | 任务链首 | 抓截图读数，写 before 快照，生成 `run_id` 存入会话 |
| `resource_stats` (phase=after) | 任务链尾 | 抓截图读数，按同任务名匹配最近 before，算差值写 after，打摘要 |

custom_action_param：

```json
{"task": "DailyRewards", "phase": "before"}
```

- `account` 可显式传入；缺省优先取 `config/account_current.json` 中的 `uid`（支持 `ACCOUNT_CURRENT_PATH` 覆盖，且 `instance` 为空或匹配当前实例），再回退 `MAA_INSTANCE_CONFIG` 文件名或 `MFA_INSTANCE_ID`，最终缺省 `default`；写入记录的 `record["account"]` 与 `.jsonl` 文件名 stem 严格一致。
- after 若找不到可配对的 before，返回 False，不写假记录。

## 数据存储

- 目录：`config/resource_stats/<account>.jsonl`（可用环境变量 `RESOURCE_STATS_DIR` 覆盖）。
- 该目录在 `.gitignore` 中（`config` 已忽略），不入库。
- 每行一条记录，`phase` 为 `before` 或 `after`。

### before 记录

```json
{
  "schema": 1,
  "ts": "2026-11-01T23:18:11",
  "account": "<实例>",
  "task": "DailyRewards",
  "run_id": "20261101231811123",
  "phase": "before",
  "resources": {
    "ap": {"resource": "ap", "label": "体力", "value": {"current": 201, "max": 240}, "raw": "201/240", "confidence": 0.998, "success": true, "icon_box": [468, 28, 52, 52], "ocr_box": [542, 34, 77, 18]},
    "coin": {"resource": "coin", "label": "金币", "value": 1091740, "raw": "1091740", "confidence": 0.999, "success": true, "icon_box": [653, 28, 52, 52], "ocr_box": [728, 34, 78, 18]},
    "gem": {"resource": "gem", "label": "粲晶", "value": 5816, "raw": "5816", "confidence": 0.999, "success": true, "icon_box": [853, 28, 52, 52], "ocr_box": [924, 34, 49, 19]}
  }
}
```

### after 记录（多 delta 与 before_ts）

```json
{
  "schema": 1,
  "ts": "2026-11-01T23:18:12",
  "account": "<实例>",
  "task": "DailyRewards",
  "run_id": "20261101231811123",
  "phase": "after",
  "resources": { "...": "同 before 结构" },
  "delta": {"ap": -1, "coin": 0, "gem": 0},
  "before_ts": "2026-11-01T23:18:11"
}
```

- 任一资源 before 或 after 失败，其 `delta` 为 `null`。
- 体力 `delta` 取 `current` 的差值。

## 日志摘要

after 阶段写入后打一行：

```
[资源统计] 本次 DailyRewards：体力 201→200，金币 +1240，粲晶 +3
```

某项识别失败时显示 `体力 识别失败`。

## CSV 导出

```bash
python tools/export_resource_csv.py [account] [--date YYYY-MM-DD|all] [--out path.csv]
```

- `account` 缺省为 `default`（或 `MFA_INSTANCE_ID`）。
- `--date` 缺省今天，传 `all` 导出全部。
- 输出缺省 `config/resource_stats/<account>_<date>.csv`，UTF-8 BOM（Excel 可直接打开）。

字段：`ts, account, task, run_id, phase, ap_before, ap_after, ap_delta, coin_before, coin_after, coin_delta, gem_before, gem_after, gem_delta`。

识别失败的资源在 before/after/delta 列留空（不写 0）。

## 注册到 AgentServer

已在 `agent/main.py` 注册（`9368bb6` 之后追加，未改动任务记忆注册行）：

```python
from resource_stats import ResourceStatsAction
AgentServer.custom_action("resource_stats")(ResourceStatsAction)
```

## 如何在 pipeline 里挂节点

在需要统计的任务**首尾各插一个** `resource_stats` custom action 节点。

任务首节点（进入任务前）：

```json
{
  "your_task_before": {
    "action": "CustomAction",
    "custom_action": "resource_stats",
    "custom_action_param": "{\"task\": \"DailyRewards\", \"phase\": \"before\"}",
    "next": ["your_task_main"]
  }
}
```

任务尾节点（任务完成后）：

```json
{
  "your_task_after": {
    "action": "CustomAction",
    "custom_action": "resource_stats",
    "custom_action_param": "{\"task\": \"DailyRewards\", \"phase\": \"after\"}",
    "next": []
  }
}
```

param 字段说明：

| 字段 | 必填 | 说明 |
| --- | --- | --- |
| `task` | 是 | 任务名，before/after 必须一致才能配对；建议与 `task_memory` 同名 |
| `phase` | 是 | `before` 或 `after` |
| `account` | 否 | 账号标识；缺省取 `MAA_INSTANCE_CONFIG` 文件名或 `MFA_INSTANCE_ID`，再缺省 `default` |

注意：
- `custom_action_param` 经 pipeline 下发时会被双重 JSON 编码，动作内已兼容解析。
- after 阶段按同 `task` 名匹配最近一条 before；若找不到可配对的 before，返回 False，不写假记录。
- 建议接入的任务：`StartUp`、`DailyRewards`、`FreeGift`、每日探索、周本等。

## 数据清理方式

数据位于 `config/resource_stats/`（已被 `.gitignore` 忽略，不入库）。

- **删除某账号全部数据**：删除 `config/resource_stats/<account>.jsonl`。
- **删除某账号指定日期**：编辑 `<account>.jsonl`，删除对应 `ts` 开头的行（JSONL 每行独立，可直接删行）。
- **清空全部数据**：删除整个 `config/resource_stats/` 目录（下次运行自动重建）。
- **CSV 导出文件**：`config/resource_stats/<account>_<date>.csv` 可直接删除，不影响原始 JSONL。
- 数据损坏时：JSONL 按行解析，单行损坏不影响其他行；导出脚本会跳过解析失败的行。

## 前置依赖（迁移会话负责）

以下资源由迁移会话添加，本模块不改动 `assets/`：

1. 三个图标模板，放 `assets/resource/image/`：
   - `HomeResourceAp.png`（体力图标）
   - `HomeResourceCoin.png`（金币图标）
   - `HomeResourceGem.png`（粲晶图标）
2. 在需要统计的任务首尾各插一个 `resource_stats` 节点：
   - 任务首节点：`{"task": "<任务名>", "phase": "before"}`
   - 任务尾节点：`{"task": "<任务名>", "phase": "after"}`

## 挂接顺序（2026-11-02 迁移会话定稿，固定约定）

与 `task_memory` 同链接入时，节点顺序固定为：`门禁(gate) → 资源前(before) → 任务链 → 记忆完成(complete) → 回主界面 → 资源后(after)`。

- **before 在 gate 之后**：门禁拦截时不产生孤儿 before（after 按同任务名配最近 before，孤儿会污染下一次配对）。
- **complete 在回主界面之前**：记忆完成在任务业务终点（如《通行证_结束》《礼包_退出》《首页标志1》）即写入，避免被后续回主界面导航的偶发失败污染。
- **after 必须在主界面**：资源统计 OCR 顶栏，任务链尾（如《通行证_结束》）往往仍在深层页读不到顶栏，必须在「回到主界面并确认」之后触发 after。实机 2026-11-02 证据：挂在《通行证_结束》后三项全识别失败，移到回主界面后三项全 success。
- **共享出口注意**：`启动游戏` 的成功出口《首页标志1》同时被各任务的回主界面导航经过。导航流触发的 `启动_资源后` 因会话中无配对 before 会返回 False（不写 JSONL），节点 `on_error=[启动_记忆完成]` 兜底，导航任务不受影响。
- 已接入任务与挂点：
  - `启动游戏`：`启动_资源前`（entry，主界面就在）/ `启动_资源后` 挂《首页标志1》后（启动成功出口=主界面）
  - `每日免费礼包`：`礼包_资源前` 挂门禁后 / `礼包_资源后` 挂《礼包_退出》后
  - `领取奖励`：`领奖_资源前` 挂门禁后 / `领奖_资源后` 挂《领奖_回主界面 → 领奖_确认主界面读资源》后（任务尾在通行证深层页，需先回主界面）

## 2026-11-15 采集扩容（五条任务）

按「只在任务前后打点」口径，在下列任务上**只新增节点**（entry 名不变，定时键不变）。before 一律在 entry 首个 `next`；after 一律在「回主界面确认」之后触发，确认节点识别失败也照样读一次（读不到记 null，计入识别失败）。

| 任务键 | 文件 | entry | 新增节点 |
| --- | --- | --- | --- |
| `MailAttachments` | `邮件附件领取.json` | 无独立任务（2026-11-24 起并入「领取奖励」，由 `领奖_锚点检查` → `邮件领取_门禁` 进入） | `邮件_资源前` / `邮件_回主界面` / `邮件_确认主界面读资源` / `邮件_资源后` |
| `InfraShift` | `基建.json` | `基建_换班入口` | `基建_资源前` / `基建_回主界面` / `基建_确认主界面读资源` / `基建_资源后`（after 挂《基建_退出》后） |
| `ChipCraft` | `芯片制造.json` | `芯片制作任务开始` | `芯片_资源前` / `芯片_回主界面` / `芯片_确认主界面读资源` / `芯片_资源后`（after 挂《任务结束》后） |
| `ShopPurchase` | `罕见星尘购买.json` | `罕见星尘购买` | `罕见星尘_资源前` / `罕见星尘_回主界面` / `罕见星尘_确认主界面读资源` / `罕见星尘_资源后` |
| `ShopPurchase` | `限时贸易.json` | `限时贸易所购买` | `限时贸易_资源前` / `限时贸易_回主界面` / `限时贸易_确认主界面读资源` / `限时贸易_资源后`（三个正常终点都接回主界面） |
| `ShopPurchase` | `异星灰域购买.json` | `异星灰域购买` | `异星灰域_资源前` / `异星灰域_回主界面` / `异星灰域_确认主界面读资源` / `异星灰域_资源后` |
| `ShopPurchase` | `角斗场商店购买.json` | `角斗场商店购买` | `角斗场商店_资源前` / `角斗场商店_回主界面` / `角斗场商店_确认主界面读资源` / `角斗场商店_资源后` |
| `ShopPurchase` | `镜像竞技商店购买.json` | `镜像竞技商店购买` | `镜像_资源前` / `镜像_回主界面` / `镜像_确认主界面读资源` / `镜像_资源后` |

- 商店系五个 pipeline 的 `task` 统一写 `ShopPurchase`，统计页与 CSV 归到「商店购买」一行。
- 补给站/商店界面读不到顶栏资源（证据：`FreeGift` 2026-11-11/11-12 的 after 三项全失败），所以 after 前必须先回主界面并确认，不能直接挂在商店终点。
- `每日探索` 本轮**未接入**：入口 `出击任务列表` 与终点（`扫荡结束` → `通用-返回主页` / `进入首页`）都在共享文件里，且 `关卡选择` 的芯片方案会把《扫荡结束》的 `next` 整体覆盖为 `[进入首页]`，静态改点会被绕过，需要单独方案后再接。
- 四个非独占终点（基建、限时贸易多终点、异星灰域等）在非目标任务里也会走到 after；此时没有配对 before，`resource_stats` 返回失败，节点 `on_error` 一律兜底到原收尾，不阻断、不写假记录。

## 外壳统计页（MCCX 壳侧，2026-11-15）

- 位置：侧边栏一级页签「统计」（定时与监控之间），只读页面，任何按钮都不触发任务、不消耗资源。
- 数据目录：`<dist>/config/resource_stats/*.jsonl`，按文件名分账号。
- 口径：按 `run_id` 配对 before/after；运行次数=成对数；成功=三项 delta 均非 null；识别失败=成对但任一 delta 为 null；中断=有 before 无 after。产出/消耗取 delta 正/负向合计，无有效 delta 显示「—」而非 0。
- 时间范围：今天 / 近 7 天（默认）/ 全部。
- 导出 CSV：`<dist>/config/resource_stats/<account>_<范围>.csv`，列与 `tools/export_resource_csv.py` 完全一致，UTF-8 BOM。
- 数据为空时页面显示「暂无数据：所选范围内没有任务记录（统计只在任务前后打点，没有任务就没有数据）」。


## 商店页货币与刷新倒计时（P-174 / P-175，2026-11-24）

> 与上面的「任务前后三项资源」是两条独立数据链：这里不对比 before/after，只记录每次进店时本页能读到的货币与刷新倒计时。

### 手动入口（P-175：只做手动，不做周期）

商店系五个任务本身就是「点一次 = 立即购买一轮」，没有定时器、没有后台常驻：

| 任务（interface） | pipeline 入口 | 统计页名（key） |
|---|---|---|
| 商店购买_限时贸易所购买 | 限时贸易.json | 限时贸易所 |
| 商店购买_异星灰域购买 | 异星灰域购买.json | 异星灰域 |
| 商店购买_罕见星尘区 | 罕见星尘购买.json | 罕见星尘区 |
| 商店购买_镜像竞技兑换 | 镜像竞技商店购买.json | 镜像竞技 |
| 商店购买_角斗场兑换 | 角斗场商店购买.json | 角斗场 |

- 接线：各 pipeline 的「就绪」节点（`LimitedStoreReady` / `异星灰域_页面就绪` / `罕见星尘_就绪` / `镜像_就绪` / `角斗场商店_就绪`）的 `next` 先指向新增的 `*_商店统计` 节点，该节点保留原 `next` 列表，所以购买链路不变。
- `*_商店统计` 的识别沿用就绪节点的页面锚点（OCR 页签名），不新增 `DirectHit + next` 盲分流（§23 硬规则 1 / check_antipatterns 规则 B）。

### 记录文件

- 路径：`config/resource_stats/shop_pages-<account>.jsonl`（`RESOURCE_STATS_DIR` 可覆盖目录，测试用）。
- 每进店一次写一行，字段：
  - `schema` / `ts` / `account` / `task` / `page`
  - `currencies`: `[{index, value, raw, confidence, box}]`，按 OCR 框中心 x 排序，`index` 从 0 起
  - `currency_missing`: 读不到时为 `no_currency_text`，否则 `null`
  - `refresh`: `{raw, seconds, next_at, source, box}`
  - `stats_missing`: 缺失项列表（`no_currency_text` / `refresh_unreadable`），全读到则不写
  - `frame`: 有缺失时留帧的绝对路径（`logs/mask_fail/`）
- 货币 key 就是页面名，不按货币中文名硬编码；一页多个读数（如芯片合成页 27 + 7079）都记，靠 `index` 区分。

### 刷新时间口径（P-175）

- 优先读游戏内文本：`刷新剩余时间: 01:56:20` 或 `刷新剩余时间: 5天 10:53:09`，ROI `[140,630,780,90]`，兼容全角冒号与空格。
- 读到 → `source=game`，`next_at = 当前时刻 + 剩余秒数`（绝对时刻，写日志/面板）。
- 读不到 → 先沿用过本页上一条仍有效的 `next_at`（`source=cache`）；再退回本地已知周期（`source=estimate`）；都没有 → `source=unavailable` 并留帧。
- 本地已知周期只登记有帧依据的两页：`限时贸易所` 6 小时轮换、`异星灰域` 每周一 03:00；其余页面不猜。
- 报告行形如：`[商店统计] 限时贸易所：本轮货币 #0=503757；下次刷新 2026-11-24 17:59:40（来源=游戏倒计时，剩余=刷新剩余时间：01：56：20）`，其中「来源=推算 / 本地记录」会明写，不把推算当读到。

### 缺失与不阻断

- 货币或刷新读不到：`stats_missing` 记录、留帧、`diag.notify(..., "warn")`，Custom action 仍然 `return True`，购买流程继续（统计是旁路）。
- 壳侧「统计」页的 `ap/coin/gem` 三列 CSV 与本节商店页 jsonl 是两套数据；壳侧 2026-11-24 已加「商店页读数」卡片直接读本节 jsonl（`MFAAvalonia/Helper/ShopPageStatsStore.cs`，见 P-174）。

## 商店统计节点一览（2026-11-24，P-174/P-175）

进店统计节点命名统一为「<页面名>_商店统计」，调用方按页面名拼节点名即可：

| 页面（`custom_action_param.page`） | pipeline 文件 | 节点名 |
|---|---|---|
| 限时贸易所 | `assets/resource/pipeline/base/限时贸易.json` | `限时贸易_商店统计` |
| 异星灰域 | `assets/resource/pipeline/base/异星灰域购买.json` | `异星灰域_商店统计` |
| 罕见星尘区 | `assets/resource/pipeline/base/罕见星尘购买.json` | `罕见星尘_商店统计` |
| 镜像竞技 | `assets/resource/pipeline/base/镜像竞技商店购买.json` | `镜像竞技_商店统计` |
| 角斗场 | `assets/resource/pipeline/base/角斗场商店购买.json` | `角斗场_商店统计` |

注意：页面名 ≠ 节点名（页面前缀「商店购买」/「镜像」「角斗场商店」是历史遗留，2026-11-24 已统一成「<页面名>_商店统计」）。
runtime 用 `post_task` 直接给不存在的节点名时，MaaFramework 侧会「凭空造节点并 Succeeded、一条记录都不写」——调用方必须先确认节点存在
（`tools/run_device_verify.py` 的 `_pipeline_has_node()` 就是为此加的 fail-closed 检查）。

### 壳侧界面冒烟（2026-11-24 20:05）

- 目的：确认「商店页读数」卡片在真壳里能渲染 `shop_pages-<account>.jsonl` 的真实读数（P-174 的界面侧）。
- 做法：把仓库里 `config/resource_stats/shop_pages-default.jsonl`（2026-11-24 17:56–17:59 实机采集的 5 页）拷到 `dist/B/config/resource_stats/`，从 `dist/B` 直接起 `MaaCrossCoreX.exe`，点侧边栏「统计」后截图；冒烟结束删除拷贝、还原 `config.json`。
- 结果（`D:/Trae-CN/MAA/.tmp/shell-smoke/smoke5_01_stats_max.png`）：卡片 5 行齐全，采集时间/读数/下次刷新/缺失四列按 jsonl 渲染——限时贸易所 17:56 `#0=503757` → `2026-11-24 17:59 · 游戏倒计时`；罕见星尘区 17:57 `#0=2720` → `2026-12-01 03:00`；异星灰域 17:57 `#0=10` → `2026-11-30 02:59`；镜像竞技 17:58 `#0=1394` → `2026-11-30 02:59`；角斗场 17:59 `#0=200`、下次刷新「未读到」、缺失列 `refresh_unreadable`。
- 同页「任务前后三项资源」表在这份环境里显示「无运行记录」是正确的：仓库里 `default.jsonl` 的数据是 2026-11-02 的，落在默认「近 7 天」范围之外。
- 环境限制（不是缺陷）：本机 `dist/B` 没有 `python/`（`dist/` 整目录在 `.gitignore`，嵌入式运行时只在发布 zip 里），壳启动时自动跑队列的话 pretask 必然失败（`Win32Exception (2) ... dist\B\python\python.exe`）。界面冒烟只点侧边栏，不点「开始任务」。

### 时间字段口径（2026-11-24 定）

`agent/shop_meta.py` 的 `_now()` 是 `datetime.now()`（本地时间、无时区），`build_record` 里 `ts`、`next_at` 都是 `isoformat(timespec="seconds")` 的**本地 naive 时间**。
因此壳侧解析必须按本机本地时间解释、不做时区换算；写成 UTC 会差 8 小时（P-174 壳侧实现已按本地解析）。

## 2026-11-26 读数守卫（P-212）

问题现场：2026-11-26 06:09 / 06:20 两轮 `ShopPurchase` 被记成假账（coin +1925000 / -2000000 / gem -8233），根因是顶栏 OCR 多吞一位或被截断，而 `record_after` 直接 `delta = after - before`。

现在的流程（全部在 `agent/resource_stats.py`）：

1. **双帧读数**：`read_resources()` 抓两帧各读一次；`_merge_two_reads()` 只有「两次都成功且值相同」才采信。否则该资源记 `value=None / unstable=True`，`alt_raw`/`alt_value` 留在记录里，并 warning 一行。第二帧抓帧或读数抛异常时退回单帧（与旧行为一致），不打断任务。
2. **体力越界**：`current > max` 或负数按识别失败处理（挡「51/240 被读成 1240/240」）。
3. **方向守卫**（`TASK_DIRECTIONS`）：`ShopPurchase` / `ChipCraft` 金币与粲晶只减；`DailyRewards` / `MailAttachments` / `InfraShift` 只增；`StartUp` 不变。体力不判方向（嗑药增、扫荡减都合法）。表必须覆盖 pipeline 里所有 `resource_stats` 的 task 参数，测试会扫 `assets/resource/pipeline/**/*.json` 校验。
4. **量级守卫**：金币/粲晶 `|delta| > 50% × max(|before|, |after|, 1)` 拒收（依据：三笔假账分别是余额的 83%/87%/99%，见过最大合法单任务变动 24.6%）；体力改用一管体力上限 `max(240, before.max, after.max)`。
5. **拒收 = 不记账**：被拒收的资源 `delta` 记 `null`，jsonl after 记录新增 `rejected: {key: {reason, before, after, delta}}`，并逐条 `log.warning`（含 run_id / 任务 / 货币 / 两次读数 / 原因人话）。**不写 0、不写假数**。
6. **证据帧**：被拒收时把 before/after 两帧落 `logs/mask_fail/`（标签 `资源统计_拒收_<货币>_<run_id>_before|after`），读数不稳定时落 `资源统计_读数不稳定_<run_id>_first|second`；路径写进 after 记录的 `evidence_frames` / `unstable_frames`。

兼容性：`SCHEMA_VERSION` 仍为 1；正常路径（两次读数一致且通过守卫）的 jsonl 字段集合与旧版逐字段一致，`rejected` / `evidence_frames` / `unstable_frames` / `unstable` / `alt_raw` / `alt_value` 只在异常路径出现。

## 2026-11-26 金币框加宽（P-213）

真机 2026-11-26 10:59:46（case `cases/limited-ONE/20261126-105818`）出现一次**守卫误拒**：
`拒收读数 run_id=20261126105845026588 任务=ShopPurchase 金币 before=420957 after=2095 delta=-418862 原因=magnitude`。
证据帧的顶栏真值是 420957（整帧 OCR 在 (725,31,81,23)，置信 0.995），是**读数框太窄**读成了 2095：

| 框 | 实际区域 | 该帧读数 |
| --- | --- | --- |
| 旧 `ocr_offset` (37,-4,133,33) / `fixed_roi` (700,32,95,28) | (690,24)-(823,57) / (700,32)-(795,60) | `2095` / `42095`（丢末位） |
| 新 `ocr_offset` (67,2,140,28) / `fixed_roi` (720,30,140,28) | (720,30)-(860,58) | `420957`（置信 0.999） |

定因：六位数时数字串起始 x≈725，旧框从 690 起把左边的星币图标边缘圈进来、右边界 823 又切掉末位，OCR 输出的框 (736,38,55,11) 只覆盖中间四位。

验证（`tools/test_resource_stats_coin_roi.py`，6 例）：fixture `tools/fixtures/resource_stats/coin_420957_topbar.png` 是真机该帧 (700,18)-(880,62) 的裁剪，贴回 1280×720 黑底原位后用真 OCR 复算——新框读 `420957`、旧框读 `12095`/`42095`，红证（`MCC_RESOURCE_STATS_AGENT_DIR` 指向 HEAD 版）3 failures。同一新框在另外两帧（before 帧 420957、`cases/limited-ONE/20261126-060814/film/0025_060930.png` 304957）也整串命中。

已知局限：只在本机 1280×720 上验证；七位数或不同主题描边未取样。守卫本身不改——它这次判得对（读数确实错），加宽后不再误拒。

已知局限：阈值未用长跑校准（超过余额一半的**真实**大额消费会被拒收成 null，需人工看证据帧复核）；双帧第二帧是**重新截屏**，动画期间可能把正常记账判成 unstable（保守失败）；`format_summary` 的措辞未改，拒收时摘要仍打印「识别失败」，真实原因看 jsonl `rejected` 与 warning 行。


## 2026-11-26 预期支出放行（P-214）

真机 12:02 轮连买两件 R5 芯片箱（108000 + 120000 = 228000，星币 420957→192957，占余额 54%）被 50% 比例守卫整笔拒收——扣的是真钱，账本却记成 null。用户 m03236 拍板按预期支出放行：

1. **登记**：`agent/limited_trade.py:record_confirmed_spend()` 只在购买确认弹窗核对通过后累计实读售价，写 `_SESSION["expected_spend"]` 并 `set_expected_spend("ShopPurchase", 累计)`；`setup` 与 stats before 各清一次。
2. **放行**：`guard_delta(..., expected_spend=...)` 只在金币、`delta<0`、`|delta| <= 预期 × 1.05 + 1000` 时放行量级守卫；方向守卫与粲晶守卫不变。
3. **生命周期**：before 清零 → 确认购买累加 → after 记账后取走，预期支出只对一个任务的一轮有效。

因此「一次任务连买多件」的合法扣款不再被误拒，而 P-212 的两笔假账（+1925000 / -2000000）仍会被拦：它们要么方向不对，要么远超登记值。
