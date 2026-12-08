"""香川大典页判据闸的离线契约测试（P-143 R7）。

背景：活动-香川大典.json 里有 8 个 DirectHit 节点各自 next >= 2，属于「盲分流器」：
命中即无条件按顺序试下一批候选，页面根本不对时也会照旧往下走（16:32 那次列表停在
困难页但 DirectHit 直接往下走，静默打了「迷途武士（困难）」）。本轮把分流搬到 8 个
真识别闸（OCR 多 expected，或 Or 引用既有真识别节点），原 DirectHit 只留单出口指向闸，
闸认不到面就 on_error → 中文 reason 的 task_fail 失败节点（B 轮询类例外：on_error 指回
原轮询链，见施工表 §5 / §9.2）。

本文件锁死整改后的形状，防止悄悄改回盲分流：
1. 8 个原节点仍是 DirectHit 快照，但真实 next 只有一个；
2. 每个闸的 recognition 必须是真识别（OCR，或 any_of 全指向真识别节点的 Or），
   OCR 的 expected / roi / threshold 逐项锁死（禁止改阈值语义去「让它过」）；
3. 每个闸必须带 focus / timeout / pre_wait_freezes，且不许用 post_delay 堆时间；
4. 闸的 next 与原盲分流器的目标集合、顺序完全一致（一个不少、顺序也不变）；
5. A 类闸的失败出口必须落在 task_fail（1~3 跳）；B 类（详情等待）不许落 task_fail，
   且原节点自己必须仍在闸 next 里，max_hit / post_delay 一字不改；
6. 活动卡 OCR 的 expected 允许别名 ["香川大典", "香大典"]（帧 171520-317 实测读作
   「香大典」0.973），其它卡名不得进表，roi 不变；
7. interface.json 的 pipeline_override 目标必须已改指闸（否则 override 直接换掉原节点
   next，闸等于没装，见施工表 §7 风险 1 / §9.5）。
8. 2026-11-22 R8 追加 8 个盲分流器（券购买面板×2 / 秘事录获得物品 / 扫荡分派 / 扫荡设次数 /
   扫荡等待 / 剧情等待 / 编队等待）的同一套契约；扫荡单轮完成 因缺帧保留 DirectHit，
   单独一条测试锁死「不造闸」，等补帧后再改。
9. 2026-11-22 R9 追加最后 5 个盲分流器（无详情面板 / 结算分派 / 胜利继续 / 回列表点击 /
   半自动_开卡）的同一套契约；战斗等待 / 战斗等待B / 结算读不到 / 半自动_点三 本轮明确不做
   （改 OCR inverse 全仓无先例 / 缺帧 / 无独立锚点），用一条锁定断言防止以后有人悄悄加闸。
"""

from __future__ import annotations

import json
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
PIPELINE = ROOT / "assets" / "resource" / "pipeline" / "base" / "活动-香川大典.json"
INTERFACE = ROOT / "assets" / "interface.json"

REAL_RECOGNITIONS = {"OCR", "TemplateMatch"}

# 原 DirectHit 节点 -> (闸, 冻结的原 next 列表, 闸 on_error 落点, 类别)
# 冻结列表刻意保留顺序与 [JumpBack] 前缀：分流搬家但不许丢分支。
CASES = {
    "香川大典_入口": (
        "香川大典_入口_闸",
        ["香川大典_已在活动首页", "香川大典_已在活动探索页", "香川大典_主界面入口",
         "香川大典_首页出击", "[JumpBack]子任务_进入首页", "香川大典_入口"],
        "香川大典_入口_未确认",
        "A",
    ),
    "香川大典_活动卡左滑": (
        "香川大典_活动卡左滑_闸",
        ["香川大典_活动卡", "香川大典_活动卡未找到"],
        "香川大典_活动探索页未确认",
        "A",
    ),
    "香川大典_祭典_模式分派": (
        "香川大典_祭典_模式分派_闸",
        ["香川大典_祭典_扫荡取关", "香川大典_返回活动首页3"],
        "香川大典_祭典_列表页未确认",
        "A",
    ),
    "香川大典_祭典_选普通": (
        "香川大典_祭典_选普通_闸",
        ["香川大典_祭典_选普通复核", "香川大典_祭典_选普通"],
        "香川大典_祭典_列表页未确认",
        "A",
    ),
    "香川大典_祭典_选困难": (
        "香川大典_祭典_选困难_闸",
        ["香川大典_祭典_选困难复核", "香川大典_祭典_选困难"],
        "香川大典_祭典_列表页未确认",
        "A",
    ),
    "香川大典_祭典_选卡": (
        "香川大典_祭典_选卡_闸",
        ["香川大典_祭典_扫卡结果", "香川大典_祭典_全部通关"],
        "香川大典_祭典_列表页未确认",
        "A",
    ),
    "香川大典_祭典_详情等待": (
        "香川大典_祭典_详情等待_闸",
        ["香川大典_祭典_详情确认", "香川大典_祭典_详情等待", "香川大典_祭典_无详情面板"],
        "香川大典_祭典_无详情面板",
        "B",
    ),
    "香川大典_祭典_开战分派": (
        "香川大典_祭典_开战分派_闸",
        ["香川大典_祭典_点开始战斗", "香川大典_祭典_点开始播放"],
        "香川大典_祭典_详情面板未确认",
        "A",
    ),
}

# Or 闸引用的四个既有真识别节点（不新造 OCR，不借它们的动作）
ENTRY_OR_REFS = [
    "香川大典_已在活动首页",
    "香川大典_已在活动探索页",
    "香川大典_主界面入口",
    "香川大典_首页出击",
]

# OCR 闸的判据逐项锁死：expected / roi / threshold（施工表 §4 实测）
GATE_OCR_SPEC = {
    "香川大典_活动卡左滑_闸": (["活动探索"], [560, 70, 240, 50], 0.2),
    "香川大典_祭典_模式分派_闸": (["普通模式", "困难模式", "排行榜"], [20, 90, 240, 330], 0.2),
    "香川大典_祭典_选普通_闸": (["普通模式"], [60, 108, 200, 50], 0.5),
    "香川大典_祭典_选困难_闸": (["困难模式"], [60, 165, 200, 55], 0.5),
    "香川大典_祭典_选卡_闸": (["普通模式", "困难模式", "排行榜"], [20, 90, 240, 330], 0.2),
    "香川大典_祭典_详情等待_闸": (["开始战斗", "开始播放", "扫荡"], [800, 510, 430, 130], 0.3),
    "香川大典_祭典_开战分派_闸": (["开始战斗", "开始播放", "扫荡"], [800, 510, 430, 130], 0.3),
}

# 本轮新造的失败节点（必须带「未认到 … 拒绝盲点」口径的中文 reason）
NEW_FAILS = {
    "香川大典_入口_未确认",
    "香川大典_活动探索页未确认",
    "香川大典_祭典_列表页未确认",
    "香川大典_祭典_详情面板未确认",
}

# 活动卡别名：帧 171520-317 实测 OCR 读作「香大典」0.973（施工表 §9.4）
CARD_NODE = "香川大典_活动卡"
CARD_EXPECTED = ["香川大典", "香大典"]
CARD_ROI = [0, 470, 1280, 64]
OTHER_CARD_NAMES = ["永境战域", "深塔计划", "历战试炼", "末日战线"]

# 详情等待是 B 轮询类：11 次轮询预算一字不改（施工表 §5 / §9.2）
POLL_NODE = "香川大典_祭典_详情等待"
POLL_GATE = "香川大典_祭典_详情等待_闸"
POLL_MAX_HIT = 11
POLL_POST_DELAY = 1500

FULL_SCREEN_ROI = [0, 0, 0, 0]


def load_pipeline() -> dict:
    return json.loads(PIPELINE.read_text(encoding="utf-8"))


def load_all_pipelines() -> dict:
    """全仓 pipeline 节点索引：跨文件引用（子任务_进入首页 / 通用_回主界面并结束 等）在别的 json 里。"""
    index = {}
    for path in sorted((ROOT / "assets" / "resource" / "pipeline").rglob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            continue
        if isinstance(data, dict):
            for name, node in data.items():
                if isinstance(node, dict):
                    index[name] = node
    return index


def rec_type(node: dict) -> str:
    """recognition 既可能是 "OCR"，也可能是 {"type": "OCR", "param": {...}} 的 v2 写法。"""
    rec = node.get("recognition")
    if isinstance(rec, dict):
        return rec.get("type") or rec.get("recognition") or ""
    return rec or ""


def action_type(node: dict) -> str:
    """action 既可能是 "Custom"，也可能是 {"type": "Custom", "param": {...}} 的 v2 写法。"""
    act = node.get("action")
    if isinstance(act, dict):
        return act.get("type") or ""
    return act or ""


def action_param(node: dict) -> dict:
    act = node.get("action")
    if isinstance(act, dict):
        return act.get("param") or {}
    return node


def custom_action(node: dict) -> str:
    return action_param(node).get("custom_action") or ""


def custom_param(node: dict) -> dict:
    return action_param(node).get("custom_action_param") or {}


def is_task_fail(node: dict) -> bool:
    return action_type(node) == "Custom" and custom_action(node) == "task_fail"


def strip_jumpback(name):
    return name[len("[JumpBack]"):] if isinstance(name, str) and name.startswith("[JumpBack]") else name


def targets(node: dict) -> list:
    raw = node.get("next") or []
    if isinstance(raw, str):
        raw = [raw]
    return [strip_jumpback(n) for n in raw]


def resolves_to_task_fail(data: dict, name: str, depth: int = 3) -> bool:
    """从 name 出发 BFS 有限深度，看是否落在 task_fail 节点上。"""
    seen = set()
    frontier = [name]
    for _ in range(depth + 1):
        nxt = []
        for cur in frontier:
            if cur in seen:
                continue
            seen.add(cur)
            node = data.get(cur)
            if not isinstance(node, dict):
                continue
            if is_task_fail(node):
                return True
            nxt.extend(targets(node))
        frontier = nxt
        if not frontier:
            break
    return False


def iter_pipeline_overrides(node, path="interface") -> list:
    """递归收集 interface.json 里所有 pipeline_override 块，返回 [(路径, override dict)]。"""
    found = []
    if isinstance(node, dict):
        override = node.get("pipeline_override")
        if isinstance(override, dict):
            found.append((path, override))
        for key, value in node.items():
            if key == "pipeline_override":
                continue
            found.extend(iter_pipeline_overrides(value, path + "." + str(key)))
    elif isinstance(node, list):
        for index, value in enumerate(node):
            found.extend(iter_pipeline_overrides(value, path + "[" + str(index) + "]"))
    return found


# ===== 2026-11-22 P-143 R8：第二批 9 个盲分流器（8 个收成闸，1 个保留 DirectHit 记「未覆盖」） =====
# 原 DirectHit 节点 -> (闸, 冻结的原 next 列表, 闸 on_error 落点, 类别)
# 冻结列表刻意保留顺序与 [JumpBack] 前缀：分流搬家不丢分支、也不重排。
R8_CASES = {
    "香川大典_券_点加号": (
        "香川大典_券_购买面板_闸",
        ["香川大典_券_加数量判定", "香川大典_券_确认购买"],
        "香川大典_券_购买面板未确认",
        "A",
    ),
    "香川大典_券_关闭面板": (
        "香川大典_券_关闭面板_闸",
        # 2026-12-01 P-271：点完 X 后面板可能已经关掉，闸「未命中」就是成功出口，
        # 因此闸的 next 只剩「再点一次 X」，回店确认改由父节点 on_error 兜住。
        ["香川大典_券_关闭面板"],
        "香川大典_券_购买面板未确认",
        "A",
    ),
    "香川大典_秘事录_获得物品": (
        "香川大典_秘事录_获得物品_闸",
        ["[JumpBack]通用-遮罩处理", "香川大典_秘事录_领取复核", "香川大典_秘事录_领取无变化"],
        "香川大典_秘事录_奖励弹窗未确认",
        "A",
    ),
    "香川大典_祭典_扫荡分派": (
        "香川大典_祭典_扫荡分派_闸",
        ["香川大典_祭典_扫荡入口确认", "香川大典_祭典_开战分派"],
        "香川大典_祭典_详情面板未确认",
        "A",
    ),
    "香川大典_祭典_扫荡设次数": (
        "香川大典_祭典_扫荡设次数_闸",
        ["香川大典_祭典_扫荡可确认", "香川大典_祭典_扫荡收尾"],
        "香川大典_祭典_扫荡弹窗未确认",
        "A",
    ),
    "香川大典_祭典_扫荡等待": (
        "香川大典_祭典_扫荡等待_闸",
        ["香川大典_祭典_点扫荡", "香川大典_祭典_扫荡等待"],
        "香川大典_祭典_扫荡等待",
        "B",
    ),
    "香川大典_祭典_剧情等待": (
        "香川大典_祭典_剧情等待_闸",
        ["香川大典_祭典_剧情跳过", "香川大典_祭典_剧情等待", "香川大典_祭典_收尾"],
        "香川大典_祭典_剧情等待",
        "B",
    ),
    "香川大典_祭典_编队等待": (
        "香川大典_祭典_编队等待_闸",
        ["香川大典_祭典_编队", "香川大典_祭典_编队跳过", "香川大典_祭典_编队等待", "香川大典_祭典_收尾"],
        "香川大典_祭典_编队等待",
        "B",
    ),
}

# OCR 闸的判据逐项锁死（expected / roi / threshold）。数字全部由本轮 ocr_screenshot.py 在真机帧上复算，
# 帧名写在闸的 focus 里：xc-05/xc-06 购买面板、171540-318 秘事录、xc-12/xc-13 扫荡、xc-17~xc-19 剧情跳过。
R8_GATE_OCR_SPEC = {
    "香川大典_券_购买面板_闸": (["最大", "购买"], [760, 400, 440, 240], 0.2),
    "香川大典_券_关闭面板_闸": (["最大", "购买"], [760, 400, 440, 240], 0.2),
    "香川大典_秘事录_获得物品_闸": (["获得物品", "任务奖励"], [40, 60, 720, 180], 0.2),
    "香川大典_祭典_扫荡分派_闸": (["开始战斗", "开始播放", "扫荡"], [800, 500, 440, 160], 0.3),
    "香川大典_祭典_扫荡设次数_闸": (["无限制次数"], [780, 492, 340, 48], 0.3),
    "香川大典_祭典_扫荡等待_闸": (["扫荡"], [770, 548, 175, 64], 0.3),
    "香川大典_祭典_剧情等待_闸": (["跳过"], [1080, 10, 190, 60], 0.3),
    "香川大典_祭典_编队等待_闸": (["开始行动"], [900, 600, 340, 100], 0.3),
}

# 本批新造的失败节点（必须带「未认到 … 拒绝盲点」口径的中文 reason）
R8_NEW_FAILS = {
    "香川大典_券_购买面板未确认",
    "香川大典_秘事录_奖励弹窗未确认",
    "香川大典_祭典_扫荡弹窗未确认",
}

# B 轮询类：max_hit / post_delay 一字不改；耗尽后必须落到确定性的收尾（不许链尾一掉就当成功）
# 剧情等待 / 编队等待 的收尾原本就是原 next 的最后候选（mh8/mh6 用尽落 收尾），改闸后搬到自身 on_error；
# 扫荡等待 原 next 没有收尾候选，改用 扫荡收尾 兜住——这一处是对原行为的收窄（报告里单列）。
# P-271（2026-12-01）：关闭面板 的成功出口变成「X 点完 → 闸未命中 → timeout → on_error 回店确认」，
# 所以它的 on_error 不再直接落 task_fail；闸自己的 on_error 仍是 task_fail。
R8_NODE_ON_ERROR_OVERRIDES = {
    "香川大典_券_关闭面板": ["香川大典_券_回店确认"],
}

R8_POLL_TERMINALS = {
    "香川大典_祭典_扫荡等待": (3, 1200, "香川大典_祭典_扫荡收尾"),
    "香川大典_祭典_剧情等待": (8, 2500, "香川大典_祭典_收尾"),
    "香川大典_祭典_编队等待": (6, 2000, "香川大典_祭典_收尾"),
}

# 2026-12-06 P-143 收尾：消除最后 5 条 DirectHit 盲分流；扫荡单轮完成 收敛为单出口至 扫荡续轮判定（不造闸），由 扫荡续轮判定.on_error 兜底收尾
R8_UNCOVERED_NODE = "香川大典_祭典_扫荡单轮完成"
R8_UNCOVERED_NEXT = ["香川大典_祭典_扫荡续轮判定"]


# ===== 2026-11-22 P-143 R9：最后一批 5 个盲分流器收成闸 + 4 个明确不做的节点 =====
# 原 DirectHit 节点 -> (闸, 冻结的原 next, 闸 on_error 落点, 类别 A=失败出口 / B=轮询出口)
# 冻结列表刻意保序、保 [JumpBack] 前缀：分流搬家不许丢分支，也不许重排优先级。
R9_CASES = {
    "香川大典_祭典_无详情面板": (
        "香川大典_祭典_无详情面板_闸",
        ["香川大典_祭典_列表复位一", "香川大典_祭典_未完成收尾"],
        "香川大典_祭典_列表页未确认",
        "A",
    ),
    "香川大典_祭典_结算分派": (
        "香川大典_祭典_结算分派_闸",
        ["香川大典_祭典_结算胜利", "香川大典_祭典_结算失败"],
        "香川大典_祭典_结算未确认",
        "A",
    ),
    "香川大典_祭典_胜利继续": (
        "香川大典_祭典_胜利继续_闸",
        [
            "香川大典_祭典_回列表",
            "香川大典_祭典_回列表处理",
            "香川大典_祭典_回列表跳过",
            "香川大典_祭典_回列表确认",
            "香川大典_祭典_回列表检查",
            "香川大典_祭典_回列表点击",
        ],
        "香川大典_祭典_结算未确认",
        "A",
    ),
    "香川大典_祭典_回列表点击": (
        "香川大典_祭典_回列表点击_闸",
        [
            "香川大典_祭典_回列表",
            "香川大典_祭典_回列表处理",
            "香川大典_祭典_回列表检查",
            "香川大典_祭典_回列表点击",
            "香川大典_祭典_收尾",
        ],
        "香川大典_祭典_回列表点击",
        "B",
    ),
    "香川大典_祭典_半自动_开卡": (
        "香川大典_祭典_半自动_开卡_闸",
        ["香川大典_祭典_半自动_开战", "香川大典_祭典_半自动_行动"],
        "香川大典_祭典_详情面板未确认",
        "A",
    ),
}

# 原节点必须保留的旧时序（max_hit / post_delay）：None = 该键必须不存在。
R9_ORIGINAL_TIMING = {
    "香川大典_祭典_无详情面板": (1, None),
    "香川大典_祭典_结算分派": (None, None),
    "香川大典_祭典_胜利继续": (None, 2000),
    "香川大典_祭典_回列表点击": (20, 1500),
    "香川大典_祭典_半自动_开卡": (2, 1500),
}

# 闸的判据逐项锁死（expected / roi / threshold）。数字全部由本轮 ocr_screenshot.py 在真机帧上复算：
# 173954-195（列表三页签 0.995/0.983/0.998）、171820-318（战斗胜利 f0.977，噪声 f0.290）、
# 171540-318（获得物品 (537,174,196,51) f0.995，box 完整落在框内）、174212-194（开始战斗 f1.000 / 扫荡 f0.999）。
R9_GATE_OCR_SPEC = {
    "香川大典_祭典_无详情面板_闸": (["普通模式", "困难模式", "排行榜"], [20, 90, 240, 330], 0.2),
    "香川大典_祭典_结算分派_闸": (["战斗胜利", "战斗失败"], [20, 30, 760, 140], 0.3),
    "香川大典_祭典_胜利继续_闸": (["战斗胜利"], [20, 30, 760, 140], 0.3),
    "香川大典_祭典_回列表点击_闸": (["获得物品"], [380, 100, 520, 180], 0.3),
    "香川大典_祭典_半自动_开卡_闸": (["开始战斗", "扫荡"], [800, 510, 430, 130], 0.3),
}

# 本批新造的失败节点只有 1 个：失败节点总数 7 -> 8，正好顶到 §9.3 的上限 8。
R9_NEW_FAILS = {"香川大典_祭典_结算未确认"}
# P-159：卖券数量读不出（气泡与 合计÷单价 都失败）时的失败终点
P159_NEW_FAILS = {"香川大典_券_数量未确认"}

# B 轮询类 回列表点击：max_hit / post_delay 一字不改；用尽后必须落在确定性收尾 香川大典_祭典_收尾
# （收尾 -> 返回活动首页3 -> ... -> 任务完成）。与 R8 的 剧情等待/编队等待 同形：
# 闸 on_error 指回原轮询节点（继续点，不判死），原节点的 on_error 才是耗尽落点。
R9_POLL_TERMINALS = {
    "香川大典_祭典_回列表点击": (20, 1500, "香川大典_祭典_收尾"),
}

# 2026-12-06 P-143 收尾：消除最后 5 条 DirectHit 盲分流（仍保留 DirectHit 且不造 _闸，但 next 收敛为单真实出口，其余分支移入 on_error）：
# - 战斗等待/战斗等待B：next 仅保留 [JumpBack]香川大典_祭典_战斗跳过 + 单真实出口 香川大典_祭典_等待结算；预算耗尽走 on_error
# - 结算读不到：next 收敛为单出口 香川大典_祭典_战斗等待，耗尽走 on_error -> 香川大典_回主界面
# - 半自动_点三：next 收敛为单出口 香川大典_祭典_半自动_开战（由开战 on_error -> 香川大典_祭典_半自动_收尾）
R9_UNTOUCHED = {
    "香川大典_祭典_战斗等待": (
        72,
        5000,
        [
            "香川大典_祭典_战斗跳过",
            "香川大典_祭典_等待结算",
        ],
    ),
    "香川大典_祭典_战斗等待B": (
        72,
        5000,
        [
            "香川大典_祭典_战斗跳过",
            "香川大典_祭典_等待结算",
        ],
    ),
    "香川大典_祭典_结算读不到": (
        3,
        None,
        ["香川大典_祭典_战斗等待"],
    ),
    "香川大典_祭典_半自动_点三": (
        None,
        5000,
        ["香川大典_祭典_半自动_开战"],
    ),
}


def reaches_terminal(data: dict, name: str, depth: int = 14) -> bool:
    """从 name 出发 BFS：有限跳内到达 task_fail 或「无 next 且无 on_error」的终点即算链会终止。"""
    seen = set()
    frontier = [strip_jumpback(name)]
    for _ in range(depth + 1):
        nxt = []
        for cur in frontier:
            if cur in seen:
                continue
            seen.add(cur)
            node = data.get(cur)
            if not isinstance(node, dict):
                continue
            if is_task_fail(node):
                return True
            outs = targets(node) + [strip_jumpback(n) for n in (node.get("on_error") or [])]
            if not outs:
                return True
            nxt.extend(outs)
        frontier = nxt
        if not frontier:
            return True
    return False


class KagawaGateTests(unittest.TestCase):
    def test_eight_blind_dispatchers_collapsed_to_single_exit(self):
        data = load_pipeline()
        self.assertEqual(len(CASES), 8)
        for node_name, (gate, _frozen, _fail, _kind) in CASES.items():
            with self.subTest(node=node_name):
                node = data[node_name]
                # 仍是 DirectHit 快照（详情等待本来也是），但不再分流
                self.assertEqual(rec_type(node), "DirectHit")
                self.assertEqual(targets(node), [gate])
                # check_antipatterns 规则 B 的判定口径：去掉 [JumpBack] 后真实 next < 2
                self.assertLess(len(targets(node)), 2)
                self.assertIn(gate, data)
                self.assertNotEqual(gate, node_name)
                # next_doc 必须写明原 next 搬进了哪个闸
                self.assertIn(gate, node.get("next_doc") or "", node_name)

    def test_gates_are_real_recognition_nodes(self):
        data = load_pipeline()
        index = load_all_pipelines()
        for node_name, (gate, _frozen, _fail, _kind) in CASES.items():
            with self.subTest(gate=gate):
                node = data[gate]
                rec = rec_type(node)
                self.assertNotEqual(rec, "DirectHit")
                if rec == "Or":
                    # 入口闸：Or 引用既有真识别节点的识别参数（不借其动作）
                    any_of = node.get("any_of") or []
                    self.assertEqual(any_of, ENTRY_OR_REFS, gate)
                    for ref in any_of:
                        self.assertIsInstance(ref, str, gate)
                        self.assertIn(ref, index, ref)
                        self.assertIn(rec_type(index[ref]), REAL_RECOGNITIONS, ref)
                else:
                    self.assertEqual(rec, "OCR", gate)
                    self.assertIn(gate, GATE_OCR_SPEC, gate)
                    expected, roi, threshold = GATE_OCR_SPEC[gate]
                    self.assertEqual(node.get("expected"), expected, gate)
                    self.assertEqual(list(node.get("roi") or []), roi, gate)
                    self.assertAlmostEqual(float(node.get("threshold")), threshold, places=6, msg=gate)
                    self.assertNotEqual(list(node.get("roi") or []), FULL_SCREEN_ROI, gate)
                self.assertEqual(action_type(node), "DoNothing", gate)
                self.assertFalse(is_task_fail(node), gate)

    def test_gates_wait_for_stable_frame_without_post_delay(self):
        data = load_pipeline()
        for node_name, (gate, _frozen, _fail, _kind) in CASES.items():
            with self.subTest(gate=gate):
                node = data[gate]
                self.assertTrue(node.get("focus"), gate)
                self.assertEqual(node.get("timeout"), 8000, gate)
                self.assertEqual(node.get("pre_wait_freezes"), {"time": 800, "threshold": 0.95}, gate)
                self.assertNotIn("post_delay", node, gate)

    def test_gate_miss_aborts_with_chinese_reason(self):
        data = load_pipeline()
        for node_name, (gate, _frozen, fail_name, kind) in CASES.items():
            with self.subTest(gate=gate):
                on_error = [strip_jumpback(n) for n in (data[gate].get("on_error") or [])]
                self.assertEqual(on_error, [fail_name], gate)
                self.assertIn(fail_name, data, gate)
                if kind == "A":
                    self.assertTrue(
                        resolves_to_task_fail(data, fail_name),
                        gate + " -> " + fail_name + " 未落在 task_fail",
                    )
                else:
                    # B 轮询类：不许接 task_fail，必须指回原轮询链
                    # 2026-11-22 R9：这里只判「直接失败出口」这一跳。轮询链末端的 香川大典_祭典_无详情面板
                    # 已被本批收成 A 类闸（它自己的 on_error -> 列表页未确认），depth=3 深挖会把 R9 的合法
                    # 收尾也算成「闸接了 task_fail」；轮询链能否终止由 test_r9_original_poll_node_* 单独证明。
                    self.assertFalse(
                        resolves_to_task_fail(data, fail_name, depth=1),
                        gate + " -> " + fail_name + " 不许落 task_fail",
                    )
                    self.assertIn(node_name, targets(data[gate]), gate)
                    # on_error 链不能一步弹回闸自己（无界回环）
                    self.assertNotIn(gate, targets(data[fail_name]), fail_name)

    def test_failure_nodes_are_final_and_clean_up(self):
        data = load_pipeline()
        index = load_all_pipelines()
        for fail_name in NEW_FAILS:
            with self.subTest(fail_name=fail_name):
                node = data[fail_name]
                self.assertEqual(rec_type(node), "DirectHit", fail_name)
                self.assertTrue(is_task_fail(node), fail_name)
                param = custom_param(node)
                self.assertEqual(param.get("cleanup_entry"), "通用_回主界面并结束", fail_name)
                self.assertIn(param["cleanup_entry"], index, fail_name)
                reason = param.get("reason") or ""
                self.assertIn("未认到", reason, fail_name)
                self.assertIn("盲点", reason, fail_name)
                self.assertEqual(node.get("timeout"), 10000, fail_name)
                self.assertEqual(node.get("next") or [], [], fail_name)
                self.assertEqual(node.get("on_error") or [], [], fail_name)
                self.assertNotIn("post_delay", node, fail_name)
                self.assertTrue(node.get("focus"), fail_name)

    def test_new_failure_nodes_all_exist_and_are_wired(self):
        data = load_pipeline()
        wired = set()
        for node_name, (gate, _frozen, _fail, kind) in CASES.items():
            if kind == "A":
                wired.add(strip_jumpback((data[gate].get("on_error") or [None])[0]))
        for name in NEW_FAILS:
            self.assertIn(name, data, name)
            self.assertIn(name, wired, name)
        self.assertEqual(len(NEW_FAILS), 4)

    def test_original_branch_sets_survive_verbatim(self):
        data = load_pipeline()
        for node_name, (gate, frozen, _fail, _kind) in CASES.items():
            with self.subTest(gate=gate):
                gate_next = data[gate]["next"]
                # 顺序也保留：搬家不是重排
                self.assertEqual(gate_next, frozen)
                # 集合相等：一个分支都不许丢（含 [JumpBack] 前缀的原始写法）
                self.assertEqual(
                    {strip_jumpback(n) for n in gate_next},
                    {strip_jumpback(n) for n in frozen},
                )

    def test_original_nodes_route_on_error_to_failure_node(self):
        data = load_pipeline()
        for node_name, (gate, _frozen, fail_name, kind) in CASES.items():
            with self.subTest(node=node_name):
                node = data[node_name]
                self.assertEqual([strip_jumpback(n) for n in (node.get("on_error") or [])], [fail_name])
                if kind == "B":
                    # 原节点自己仍在闸 next 里（自引用指回原节点）
                    self.assertIn(node_name, targets(data[gate]))

    def test_polling_gate_keeps_retry_budget(self):
        data = load_pipeline()
        node = data[POLL_NODE]
        self.assertEqual(node.get("max_hit"), POLL_MAX_HIT)
        self.assertEqual(node.get("post_delay"), POLL_POST_DELAY)
        self.assertIn(POLL_NODE, targets(data[POLL_GATE]))
        # 预算用尽后的落点仍是原 next 里的 无详情面板
        self.assertEqual(targets(data[POLL_GATE])[-1], "香川大典_祭典_无详情面板")

    def test_activity_card_accepts_alias_only(self):
        data = load_pipeline()
        node = data[CARD_NODE]
        self.assertEqual(rec_type(node), "OCR")
        self.assertEqual(node.get("expected"), CARD_EXPECTED)
        self.assertEqual(list(node.get("roi") or []), CARD_ROI)
        self.assertAlmostEqual(float(node.get("threshold")), 0.2, places=6)
        for name in OTHER_CARD_NAMES:
            self.assertNotIn(name, node["expected"], CARD_NODE)

    def test_every_gate_still_points_at_real_nodes(self):
        data = load_pipeline()
        index = load_all_pipelines()
        for node_name, (gate, _frozen, _fail, _kind) in CASES.items():
            with self.subTest(gate=gate):
                for target in targets(data[gate]):
                    self.assertIn(target, index, gate + " -> " + target)
                for err in data[gate].get("on_error") or []:
                    self.assertIn(strip_jumpback(err), index, gate + " on_error -> " + err)

    def test_no_dangling_references_in_kagawa_pipeline(self):
        data = load_pipeline()
        index = load_all_pipelines()
        for name, node in data.items():
            if not isinstance(node, dict) or name.startswith("$__mpe_config"):
                continue
            refs = list(targets(node)) + [strip_jumpback(n) for n in (node.get("on_error") or [])]
            for extra in ("interrupt",):
                for ref in node.get(extra) or []:
                    refs.append(strip_jumpback(ref))
            for ref in refs:
                self.assertIn(ref, index, name + " -> " + str(ref))

    def test_interface_overrides_target_the_gate(self):
        interface = json.loads(INTERFACE.read_text(encoding="utf-8"))
        found = iter_pipeline_overrides(interface)
        self.assertTrue(found, "interface.json 里没有找到 pipeline_override")
        mode_overrides = []
        for path, override in found:
            # 3 处改指：任何 override 都不许再直接打在原盲分流节点上
            self.assertNotIn("香川大典_祭典_模式分派", override, path)
            if "香川大典_祭典_模式分派_闸" in override:
                mode_overrides.append((path, override["香川大典_祭典_模式分派_闸"]))
        self.assertEqual(len(mode_overrides), 2, [p for p, _ in mode_overrides])
        nexts = [tuple(item.get("next") or []) for _p, item in mode_overrides]
        self.assertIn(
            ("香川大典_祭典_推关门禁", "香川大典_祭典_扫荡取关", "香川大典_返回活动首页3"),
            nexts,
        )
        self.assertIn(
            ("香川大典_祭典_半自动_开战", "香川大典_祭典_半自动_开卡"),
            nexts,
        )
        for _p, item in mode_overrides:
            self.assertEqual(list(item.keys()), ["next"])

    # ===== 2026-11-22 P-143 R8（券 / 秘事录 / 扫荡 / 剧情 / 编队 共 8 个闸 + 1 个未覆盖节点） =====

    def test_r8_eight_more_dispatchers_collapsed_to_single_exit(self):
        data = load_pipeline()
        self.assertEqual(len(R8_CASES), 8)
        for node_name, (gate, _frozen, _fail, _kind) in R8_CASES.items():
            with self.subTest(node=node_name):
                node = data[node_name]
                self.assertEqual(rec_type(node), "DirectHit", node_name)
                self.assertEqual(targets(node), [gate], node_name)
                self.assertLess(len(targets(node)), 2, node_name)
                self.assertIn(gate, data, gate)
                self.assertNotEqual(gate, node_name)
                self.assertIn(gate, node.get("next_doc") or "", node_name)

    def test_r8_gates_are_real_ocr_and_specs_locked(self):
        data = load_pipeline()
        for _node_name, (gate, _frozen, _fail, _kind) in R8_CASES.items():
            with self.subTest(gate=gate):
                node = data[gate]
                rec = rec_type(node)
                self.assertNotEqual(rec, "DirectHit", gate)
                self.assertEqual(rec, "OCR", gate)
                self.assertIn(gate, R8_GATE_OCR_SPEC, gate)
                expected, roi, threshold = R8_GATE_OCR_SPEC[gate]
                self.assertEqual(node.get("expected"), expected, gate)
                self.assertEqual(list(node.get("roi") or []), roi, gate)
                self.assertAlmostEqual(float(node.get("threshold")), threshold, places=6, msg=gate)
                self.assertNotEqual(list(node.get("roi") or []), FULL_SCREEN_ROI, gate)
                self.assertEqual(action_type(node), "DoNothing", gate)
                self.assertFalse(is_task_fail(node), gate)

    def test_r8_gates_wait_for_stable_frame_without_post_delay(self):
        data = load_pipeline()
        for _node_name, (gate, _frozen, _fail, _kind) in R8_CASES.items():
            with self.subTest(gate=gate):
                node = data[gate]
                self.assertTrue(node.get("focus"), gate)
                self.assertEqual(node.get("timeout"), 8000, gate)
                self.assertEqual(node.get("pre_wait_freezes"), {"time": 800, "threshold": 0.95}, gate)
                self.assertNotIn("post_delay", node, gate)

    def test_r8_gate_next_equals_frozen_original_next(self):
        data = load_pipeline()
        for node_name, (gate, frozen, _fail, _kind) in R8_CASES.items():
            with self.subTest(gate=gate):
                gate_next = data[gate].get("next") or []
                self.assertEqual(gate_next, frozen, gate)
                self.assertEqual(
                    {strip_jumpback(n) for n in gate_next},
                    {strip_jumpback(n) for n in frozen},
                    gate,
                )

    def test_r8_gate_on_error_targets_failure_or_poll_chain(self):
        data = load_pipeline()
        self.assertEqual(len(R8_NEW_FAILS), 3)
        for node_name, (gate, _frozen, fail_name, kind) in R8_CASES.items():
            with self.subTest(gate=gate):
                on_error = [strip_jumpback(n) for n in (data[gate].get("on_error") or [])]
                self.assertEqual(on_error, [fail_name], gate)
                self.assertIn(fail_name, data, gate)
                if kind == "A":
                    self.assertTrue(
                        resolves_to_task_fail(data, fail_name),
                        gate + " -> " + fail_name + " 未落在 task_fail",
                    )
                    self.assertIn(strip_jumpback(fail_name), R8_NEW_FAILS | NEW_FAILS, fail_name)
                else:
                    # B 轮询类：on_error 指回原轮询链（自己），不许接 task_fail
                    self.assertFalse(
                        resolves_to_task_fail(data, fail_name, depth=2),
                        gate + " -> " + fail_name + " 不许落 task_fail",
                    )
                    self.assertEqual(strip_jumpback(fail_name), node_name, gate)
                    self.assertIn(node_name, targets(data[gate]), gate)

    def test_r8_original_nodes_route_on_error_to_failure_or_terminal(self):
        data = load_pipeline()
        for node_name, (gate, _frozen, fail_name, kind) in R8_CASES.items():
            with self.subTest(node=node_name):
                node = data[node_name]
                on_error = [strip_jumpback(n) for n in (node.get("on_error") or [])]
                override = R8_NODE_ON_ERROR_OVERRIDES.get(node_name)
                if override:
                    self.assertEqual(on_error, override, node_name)
                    self.assertIn(override[0], data, node_name)
                elif kind == "A":
                    self.assertEqual(on_error, [fail_name], node_name)
                else:
                    max_hit, post_delay, terminal = R8_POLL_TERMINALS[node_name]
                    self.assertEqual(on_error, [terminal], node_name)
                    # 预算用尽后不许静默成功：耗尽落点必须在有限跳内到达终点 / task_fail
                    self.assertTrue(
                        reaches_terminal(data, on_error[0]),
                        node_name + " 的耗尽落点 " + on_error[0] + " 在 14 跳内没有到达终点",
                    )
                    # max_hit / post_delay 一字不改（§5 计时器语义）
                    self.assertEqual(node.get("max_hit"), max_hit, node_name)
                    self.assertEqual(node.get("post_delay"), post_delay, node_name)

    def test_r8_failure_nodes_are_final_and_under_budget(self):
        data = load_pipeline()
        index = load_all_pipelines()
        for fail_name in R8_NEW_FAILS:
            with self.subTest(fail_name=fail_name):
                node = data[fail_name]
                self.assertEqual(rec_type(node), "DirectHit", fail_name)
                self.assertTrue(is_task_fail(node), fail_name)
                param = custom_param(node)
                self.assertEqual(param.get("cleanup_entry"), "通用_回主界面并结束", fail_name)
                self.assertIn(param["cleanup_entry"], index, fail_name)
                reason = param.get("reason") or ""
                self.assertIn("未认到", reason, fail_name)
                self.assertIn("盲点", reason, fail_name)
                self.assertEqual(node.get("timeout"), 10000, fail_name)
                self.assertEqual(node.get("next") or [], [], fail_name)
                self.assertEqual(node.get("on_error") or [], [], fail_name)
                self.assertNotIn("post_delay", node, fail_name)
                self.assertTrue(node.get("focus"), fail_name)
        fail_nodes = sorted(n for n, v in data.items() if isinstance(v, dict) and is_task_fail(v))
        self.assertLessEqual(len(fail_nodes), 9, fail_nodes)
        self.assertEqual(len(fail_nodes), 9, fail_nodes)  # R7 四个 + R8 三个 + R9 一个 + P-159 一个（lead 已批准 8→9）
        for name in NEW_FAILS | R8_NEW_FAILS | R9_NEW_FAILS | P159_NEW_FAILS:
            self.assertIn(name, fail_nodes, name)
            self.assertTrue(name.endswith("未确认"), name)

    def test_r8_sweep_dispatch_gate_accepts_story_stage(self):
        """扫荡分派 闸必须同时接受 开始战斗/开始播放/扫荡：剧情关详情只有「开始播放」。

        interface.json 两处 override 让 香川大典_祭典_详情确认 直接进 扫荡分派，而 详情确认 的
        expected 是 ["开始战斗","开始播放"]（剧情关也放行）；若本闸只认 开始战斗/扫荡，剧情关必 miss
        → on_error 详情面板未确认(task_fail) = 把原本能走 开战分派→点开始播放 的剧情关变成硬失败。
        box 为 1280 基准、本会话 ocr_screenshot.py 在 xc-12/xc-16/xc-11 上实测。
        """
        data = load_pipeline()
        gate = data["香川大典_祭典_扫荡分派_闸"]
        expected = list(gate.get("expected") or [])
        for anchor in ("开始战斗", "开始播放", "扫荡"):
            self.assertIn(anchor, expected, "扫荡分派_闸 缺锚点 " + anchor)
        self.assertEqual(expected, ["开始战斗", "开始播放", "扫荡"], "扫荡分派_闸 expected 顺序被改")
        x, y, w, h = [int(v) for v in gate["roi"]]
        boxes = {
            "开始战斗": (1060, 574, 92, 25),   # xc-12-stage02-detail.png f0.999
            "扫荡": (811, 575, 53, 30),        # xc-12-stage02-detail.png f0.999
            "开始播放": (1023, 573, 96, 28),   # xc-16-story-stage-detail.png f0.999
        }
        for name, (bx, by, bw, bh) in boxes.items():
            self.assertTrue(
                x <= bx and y <= by and bx + bw <= x + w and by + bh <= y + h,
                "扫荡分派_闸 roi 未完整覆盖 " + name,
            )
        self.assertAlmostEqual(float(gate.get("threshold")), 0.3, places=6)

    def test_r8_sweep_round_completion_stays_directhit_with_reason(self):
        """未覆盖（缺帧）：香川大典_祭典_扫荡单轮完成 的判据需要「扫荡结算页关掉后回到详情面板」的帧。

        施工表 §4 给的候选 ["扫荡"] @ [770,548,175,64] 在帧 xc-13 上被证伪——扫荡弹窗开着时该框
        只有「入场券」f0.986、没有「扫荡」；而这恰好是 扫荡等待_闸 的判据（等弹窗关掉/等按钮回来）。
        用它判「一轮打完」等于真假两面都没有帧，故本批保留 DirectHit（custom_action 与 next 一字不动），
        不造闸、不编判据；要补这条必须先采一帧「扫荡成功结算页关闭后的详情面板」。
        """
        data = load_pipeline()
        node = data[R8_UNCOVERED_NODE]
        self.assertEqual(rec_type(node), "DirectHit", R8_UNCOVERED_NODE)
        self.assertEqual(targets(node), R8_UNCOVERED_NEXT, R8_UNCOVERED_NODE)
        self.assertEqual(custom_action(node), "kagawa_sweep_round_ok", R8_UNCOVERED_NODE)
        self.assertNotIn(R8_UNCOVERED_NODE + "_闸", data, "判据未证实时不许造闸")



    # ===== 2026-11-22 P-143 R9：最后 5 个闸 + 4 个明确不做的节点 =====

    def test_r9_five_more_dispatchers_collapsed_to_single_exit(self):
        """R9 五个原 DirectHit 分流器：识别仍是 DirectHit，next 收成唯一闸，next_doc 点名。"""
        data = load_pipeline()
        self.assertEqual(len(R9_CASES), 5)
        self.assertEqual(set(R9_CASES) & set(CASES), set())
        self.assertEqual(set(R9_CASES) & set(R8_CASES), set())
        for node_name, (gate, _frozen, _fail, _kind) in R9_CASES.items():
            with self.subTest(node=node_name):
                node = data[node_name]
                self.assertEqual(rec_type(node), "DirectHit", node_name)
                self.assertEqual(targets(node), [gate], node_name)
                self.assertLess(len(targets(node)), 2, node_name + " 只许留一条出口")
                self.assertIn(gate, data, gate)
                self.assertIn(gate, node.get("next_doc") or "", node_name + " 的 next_doc 要点名闸")
                # 原节点的旧时序一律原样（不许顺手重调 max_hit / post_delay）
                max_hit, post_delay = R9_ORIGINAL_TIMING[node_name]
                self.assertEqual(node.get("max_hit"), max_hit, node_name)
                if post_delay is None:
                    self.assertNotIn("post_delay", node, node_name)
                else:
                    self.assertEqual(node.get("post_delay"), post_delay, node_name)

    def test_r9_gates_are_real_ocr_with_timeout_and_no_post_delay(self):
        """① 五闸必须真识别（OCR + expected + 局部 roi + threshold）、DoNothing、有 timeout/pwf、无 post_delay。"""
        data = load_pipeline()
        self.assertEqual(set(R9_GATE_OCR_SPEC), {c[0] for c in R9_CASES.values()})
        for _node_name, (gate, _frozen, _fail, _kind) in R9_CASES.items():
            with self.subTest(gate=gate):
                node = data[gate]
                rec = rec_type(node)
                self.assertNotEqual(rec, "DirectHit", gate + " 不许还是 DirectHit")
                self.assertIn(rec, ("OCR", "Or"), gate)
                expected, roi, threshold = R9_GATE_OCR_SPEC[gate]
                self.assertEqual(node.get("expected"), expected, gate)
                self.assertEqual(list(node.get("roi") or []), roi, gate)
                self.assertNotEqual(list(node.get("roi") or []), FULL_SCREEN_ROI, gate + " 不许全屏 roi")
                self.assertAlmostEqual(float(node.get("threshold")), threshold, places=6, msg=gate)
                self.assertGreaterEqual(float(node.get("threshold")), 0.2, gate)
                self.assertEqual(action_type(node), "DoNothing", gate + " 闸只判不做")
                self.assertFalse(is_task_fail(node), gate)
                self.assertTrue(node.get("focus"), gate + " focus 要写判据+帧+分数")
                self.assertEqual(node.get("timeout"), 8000, gate)
                self.assertEqual(
                    node.get("pre_wait_freezes"), {"time": 800, "threshold": 0.95}, gate)
                self.assertNotIn("post_delay", node, gate + " 闸不许有 post_delay")
                self.assertIsNone(node.get("max_hit"), gate + " 闸不吃 max_hit")

    def test_r9_gate_next_equals_frozen_original_next(self):
        """② 闸.next 与搬家前的原 next 顺序 + 集合双相等。"""
        data = load_pipeline()
        for node_name, (gate, frozen, _fail, _kind) in R9_CASES.items():
            with self.subTest(gate=gate):
                got = targets(data[gate])
                self.assertEqual(got, frozen, gate + " 的 next 被改过顺序/集合")
                self.assertEqual(sorted(got), sorted(frozen), gate)
                self.assertEqual(set(got), set(frozen), gate)
                self.assertEqual(len(got), len(frozen), gate + " 不许有重复项")
                self.assertNotIn(gate, got, gate + " 闸不许自指")

    def test_r9_gate_on_error_targets_failure_or_poll_chain(self):
        """③ on_error 指向正确节点：A 类 -> 失败节点；B 类 -> 原轮询节点自己（不判死）。"""
        data = load_pipeline()
        self.assertEqual(len(R9_NEW_FAILS), 1, "本批只准新增 1 个失败节点")
        for node_name, (gate, _frozen, fail_name, kind) in R9_CASES.items():
            with self.subTest(gate=gate):
                on_error = [strip_jumpback(x) for x in (data[gate].get("on_error") or [])]
                self.assertEqual(on_error, [fail_name], gate)
                self.assertIn(fail_name, data, gate)
                if kind == "A":
                    self.assertTrue(
                        resolves_to_task_fail(data, fail_name),
                        gate + " -> " + fail_name + " 必须一步到 task_fail")
                    self.assertIn(strip_jumpback(fail_name),
                                  NEW_FAILS | R8_NEW_FAILS | R9_NEW_FAILS, fail_name)
                else:
                    self.assertEqual(strip_jumpback(fail_name), node_name, gate + " 必须指回轮询节点本身")
                    self.assertFalse(
                        resolves_to_task_fail(data, fail_name, depth=1),
                        fail_name + " 本身不是 task_fail（轮询类不许一键判死）")
                    self.assertIn(node_name, targets(data[gate]), gate + " 必须自引用回轮询节点")

    def test_r9_original_poll_node_terminates_when_exhausted(self):
        """B 轮询类：原节点 on_error 是耗尽落点，必须在有限跳内走到确定性收尾/任务完成。"""
        data = load_pipeline()
        self.assertEqual(set(R9_POLL_TERMINALS), {n for n, c in R9_CASES.items() if c[3] == "B"})
        for node_name, (max_hit, post_delay, terminal) in R9_POLL_TERMINALS.items():
            with self.subTest(node=node_name):
                node = data[node_name]
                on_error = [strip_jumpback(x) for x in (node.get("on_error") or [])]
                self.assertEqual(on_error, [terminal], node_name)
                self.assertIn(terminal, data, terminal)
                # max_hit 用尽 = 被其他节点 next 跳过，不保证触发自身 on_error；
                # 所以落点是「闸 next 末位 收尾」+「on_error -> 收尾」双保险，这里证明它确实能终止。
                self.assertTrue(reaches_terminal(data, terminal, depth=8),
                                terminal + " 必须走到终点/任务完成")
                self.assertEqual(node.get("max_hit"), max_hit, node_name)
                self.assertEqual(node.get("post_delay"), post_delay, node_name)
                self.assertIn(node_name, targets(data[node_name + "_闸"]), node_name + " 闸必须指回它继续点")

    def test_r9_untouched_nodes_stay_directhit_without_gate(self):
        """④ 锁定：本轮明确不做的 4 个节点仍是 DirectHit，且没有对应 _闸（防止以后有人悄悄加）。"""
        data = load_pipeline()
        self.assertEqual(len(R9_UNTOUCHED), 4)
        for node_name, (max_hit, post_delay, frozen_next) in R9_UNTOUCHED.items():
            with self.subTest(node=node_name):
                node = data[node_name]
                self.assertEqual(rec_type(node), "DirectHit", node_name + " 本轮保留 DirectHit")
                self.assertEqual(node.get("max_hit"), max_hit, node_name)
                if post_delay is None:
                    self.assertNotIn("post_delay", node, node_name)
                else:
                    self.assertEqual(node.get("post_delay"), post_delay, node_name)
                self.assertEqual(targets(node), frozen_next, node_name)
                self.assertNotIn(node_name + "_闸", data,
                                 "本轮明确不做，不许造闸: " + node_name)
                self.assertNotIn(node_name + "_闸", {c[0] for c in R9_CASES.values()}, node_name)

    def test_r9_new_failure_node_is_final_and_under_budget(self):
        """本批新增的唯一失败节点：字段照既有 7 个，且是终态。"""
        data = load_pipeline()
        index = load_all_pipelines()
        self.assertEqual(len(R9_NEW_FAILS), 1)
        for fail_name in R9_NEW_FAILS:
            node = data[fail_name]
            self.assertEqual(rec_type(node), "DirectHit", fail_name)
            self.assertTrue(is_task_fail(node), fail_name)
            param = custom_param(node)
            self.assertEqual(param.get("cleanup_entry"), "通用_回主界面并结束", fail_name)
            self.assertIn(param["cleanup_entry"], index, fail_name + " 的 cleanup_entry 必须存在")
            self.assertIn("未认到", param.get("reason") or "", fail_name + " reason 要点明没认到")
            self.assertIn("盲点", param.get("reason") or "", fail_name + " reason 要写明拒绝盲点")
            self.assertEqual(node.get("timeout"), 10000, fail_name)
            self.assertEqual(node.get("next") or [], [], fail_name)
            self.assertEqual(node.get("on_error") or [], [], fail_name)
            self.assertNotIn("post_delay", node, fail_name)
            self.assertTrue(node.get("focus"), fail_name)


if __name__ == "__main__":
    unittest.main()
