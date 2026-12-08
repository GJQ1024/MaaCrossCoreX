"""离线契约检查：独立任务「商店购买_每日免费礼包」（P-166）。

背景（已取证）：1.0.5 把原本独立的「商店购买_每日免费礼包」并成了《领取奖励》的内部
步骤，壳里就没有这一行了。两条丢失路径都会让用户当天领不到每日免费礼包：

1. `领奖_记忆门禁`（task_memory_gate DailyRewards）当天已记完成 → 整个《领取奖励》
   早退，礼包段随之不跑；
2. 礼包段自己失败 → `领奖_免费礼包跳过`（task_skip）静默继续，没人知道没领到。

本文件锁定把这一行拆回独立任务的三件事，只读文件、不连模拟器、不跑引擎：

1. 独立入口：新 pipeline 文件里 5 个只属于本任务的节点，记忆键用 `FreeGift`，
   绝不碰《领取奖励》的 `DailyRewards`（在独立任务里写 DailyRewards 会越权把
   「领取奖励」标记成已完成，用户当天再跑领取奖励会被门禁直接早退）；
2. interface.json 里新增的 task 与三条改道，外加 option 一个都不许少；
3. 付费闸仍然是「只判不点」的两个 DoNothing 闸（`礼包_价格闸` 否定 / `礼包_售价免费` 阳性），
   新链路里没有任何按价格点击的动作。闸门的具体 expected 转义与 ROI 像素由
   tools/test_gift_price_gate.py 锁定（P-217：裸 `$` 是正则行尾锚点，会把价格闸变成恒真）。
"""

from __future__ import annotations

import functools
import json
import subprocess
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
PIPELINE_DIR = ROOT / "assets" / "resource" / "pipeline"
BASE_DIR = PIPELINE_DIR / "base"
NEW_PIPELINE = BASE_DIR / "商店购买-每日免费礼包.json"
CLAIM_PIPELINE = BASE_DIR / "领取奖励.json"
INTERFACE = ROOT / "assets" / "interface.json"

TASK_NAME = "商店购买_每日免费礼包"
ENTRY = "礼包_任务"
GATE = "礼包_记忆门禁"
ALREADY_DONE = "礼包_今日已领"
TASK_DONE = "礼包_任务完成"
INCOMPLETE = "礼包_未完成"
CLEANUP = "通用_回主界面并结束"
NEW_NODES = (ENTRY, GATE, ALREADY_DONE, TASK_DONE, INCOMPLETE)

# 改道：原本都指向 领奖_记忆完成（task_memory_complete DailyRewards），
# 在独立任务里必须改道到本任务自己的收尾，否则会越权标记领取奖励的每日记忆。
# P-217 起多两条：礼包_价格闸（售价要钱）与 礼包_已领取（今天已领）也必须落到
# 礼包_未完成，否则没买到也会被记成完成 —— 这正是用户反馈「还是没领」的假成功。
OVERRIDES = {
    "礼包_退出": {"next": [TASK_DONE]},
    "礼包_价格闸": {"next": [INCOMPLETE]},
    "礼包_已领取": {"next": [INCOMPLETE]},
    "礼包_未确认免费": {"next": [INCOMPLETE]},
    "领奖_免费礼包跳过": {"next": [INCOMPLETE]},
}

DAILY_MEMORY_NODE = "领奖_记忆完成"
DAILY_MEMORY_KEY = "DailyRewards"
FREE_GIFT_KEY = "FreeGift"
PAID_GATE_NODES = ("礼包_价格闸", "礼包_售价免费")
# 新链路只允许「什么都不做」或「走自定义动作」；出现点击就等于给付费闸开口子。
ALLOWED_ACTIONS = {"", "DoNothing", "Custom"}

TASK_DOC = "领商店『礼包』页的每日免费礼包（只领免费，付费礼包一次都不点）。\n每天一次，领过就跳过。"


# 基准提交：1.0.5 反馈修复批次的回档点（2026-11-24）。**不要改回 HEAD**——
# HEAD 会随每次提交前移，基准一变这里就假红（2026-11-24 已发生过一次：
# 界面批次提交后任务从 29 变 30，断言 len(baseline["task"]) == 29 直接失败）。
BASELINE_REF = "3ce0025"

# 基准之后被**有意**移除/改名的任务与选项（每加一项都要写清原因，别拿来消红）：
# 2026-11-24 用户 m06606：邮箱附件并入「领取奖励」，任务名去掉括号后缀，
# 于是「领取奖励(邮箱+每日+通行证)」改名、「邮件附件领取」被删、开关「是否领取邮箱内容」一并删除。
RENAMED_TASKS = {"领取奖励(邮箱+每日+通行证)": "领取奖励"}
# 2026-11-26 P-227：任务「周本」及其 BOSS 挑战链整链物理删除（台账 P-151/P-227），
# 周本独占的 option「周本关卡选择」一并删除。这两项都属**有意**删除，不是本任务改动带来的缩水。
REMOVED_TASKS = {"邮件附件领取", "周本"}
REMOVED_OPTIONS = {"是否领取邮箱内容", "周本关卡选择"}
REMOVED_OPTIONS_AFTER_BASELINE = {"战术难度选择", "是否挑战战术", "周本关卡选择", "芯片合成_执行模式"}


def _git_show(relative_path: str) -> str:
    """取回档点（BASELINE_REF）里的文件原文，作为「改前」基准。"""
    result = subprocess.run(
        ["git", "show", BASELINE_REF + ":" + relative_path],
        cwd=str(ROOT),
        capture_output=True,
        check=True,
    )
    return result.stdout.decode("utf-8")


def _new_pipeline() -> dict:
    if not NEW_PIPELINE.is_file():
        raise AssertionError("缺少新 pipeline 文件：" + str(NEW_PIPELINE))
    return json.loads(NEW_PIPELINE.read_text(encoding="utf-8"))


def _interface() -> dict:
    return json.loads(INTERFACE.read_text(encoding="utf-8"))


def _free_gift_task() -> dict:
    for task in _interface()["task"]:
        if task.get("name") == TASK_NAME:
            return task
    raise AssertionError("interface.json 里没有 name == " + TASK_NAME + " 的 task")


@functools.lru_cache(maxsize=1)
def _global_node_bodies() -> dict:
    """全量解析 assets/resource/pipeline 下所有 pipeline 文件的节点定义（不写死清单）。"""
    bodies: dict = {}
    for path in sorted(PIPELINE_DIR.rglob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        for key, value in data.items():
            if key.startswith("$") or not isinstance(value, dict):
                continue
            bodies.setdefault(key, value)
    return bodies


def _global_nodes() -> dict:
    """节点名 -> 节点定义，用来判断「引用的节点是否真的存在」。"""
    return _global_node_bodies()


def _strip_jumpback(target: object) -> str:
    text = str(target or "").strip()
    prefix = "[JumpBack]"
    if text.startswith(prefix):
        text = text[len(prefix):].strip()
    return text


def _real_exits(node: dict) -> list:
    """剥掉 [JumpBack] 前缀后的真实 next 列表（on_error 不算分流）。"""
    return [t for t in (_strip_jumpback(x) for x in (node.get("next") or [])) if t]


def _iter_strings(value):
    """递归取出 JSON 里所有字符串，用来查有没有偷偷引用某个节点/记忆键。"""
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for key, item in value.items():
            yield str(key)
            yield from _iter_strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _iter_strings(item)


class FreeGiftTaskTests(unittest.TestCase):
    """P-166：独立「商店购买_每日免费礼包」任务的离线契约。"""

    # 1. interface 里存在独立任务，入口与分组正确。
    def test_interface_exposes_independent_task(self):
        task = _free_gift_task()
        self.assertEqual(task.get("entry"), ENTRY)
        self.assertIn("商店购买", task.get("group") or [])
        self.assertEqual(task.get("doc"), TASK_DOC)

    # 2. 改道逐字一致，且不多不少正好这几条。
    def test_pipeline_override_reroutes_not_bought_exits(self):
        override = _free_gift_task().get("pipeline_override") or {}
        self.assertEqual(sorted(override), sorted(OVERRIDES))
        for node, expected in OVERRIDES.items():
            self.assertEqual(override.get(node), expected, "改道不一致：" + node)

    # 3. 五个节点存在，记忆键是 FreeGift 而不是 DailyRewards。
    def test_new_pipeline_nodes_and_free_gift_memory_key(self):
        data = _new_pipeline()
        for node in NEW_NODES:
            self.assertIn(node, data, "缺少节点：" + node)
            self.assertIsInstance(data[node], dict)
        gate = data[GATE]
        self.assertEqual(gate.get("action"), "Custom")
        self.assertEqual(gate.get("custom_action"), "task_memory_gate")
        gate_param = gate.get("custom_action_param") or {}
        self.assertEqual(gate_param.get("task"), FREE_GIFT_KEY)
        self.assertEqual(gate_param.get("daily_limit"), 1)
        self.assertEqual(gate_param.get("refresh_hour"), 5)
        done = data[TASK_DONE]
        self.assertEqual(done.get("custom_action"), "task_memory_complete")
        self.assertEqual((done.get("custom_action_param") or {}).get("task"), FREE_GIFT_KEY)
        for node in NEW_NODES:
            params = data[node].get("custom_action_param") or {}
            self.assertNotEqual(params.get("task"), DAILY_MEMORY_KEY, "越权使用 DailyRewards：" + node)

    # 4. 新文件任何地方都不许引用 领奖_记忆完成 / DailyRewards。
    def test_never_touches_daily_rewards_memory(self):
        text = NEW_PIPELINE.read_text(encoding="utf-8")
        self.assertNotIn(DAILY_MEMORY_NODE, text)
        self.assertNotIn(DAILY_MEMORY_KEY, text)
        data = json.loads(text)
        hits = [s for s in _iter_strings(data) if DAILY_MEMORY_KEY in s or DAILY_MEMORY_NODE in s]
        self.assertEqual(hits, [])

    # 5. 所有 next / on_error 指向的节点都真实存在（本文件内或全仓 pipeline 里）。
    def test_all_exits_resolve_to_real_nodes(self):
        data = _new_pipeline()
        known = _global_nodes()
        missing = []
        for name, node in data.items():
            if not isinstance(node, dict):
                continue
            for field in ("next", "on_error"):
                for target in node.get(field) or []:
                    real = _strip_jumpback(target)
                    if not real:
                        continue
                    if real in data or real in known:
                        continue
                    missing.append(name + "." + field + " -> " + real)
        self.assertEqual(missing, [], "指向了不存在的节点")
        self.assertEqual(_real_exits(data[ENTRY]), [GATE])
        self.assertEqual(_real_exits(data[GATE]), ["领奖_免费礼包段"])
        self.assertIn("领奖_免费礼包段", known)
        self.assertEqual([_strip_jumpback(x) for x in (data[GATE].get("on_error") or [])], [ALREADY_DONE])
        self.assertEqual(_real_exits(data[ALREADY_DONE]), [])
        self.assertEqual(_real_exits(data[TASK_DONE]), [CLEANUP])
        self.assertEqual(_real_exits(data[INCOMPLETE]), [CLEANUP])
        self.assertEqual(_real_exits(data[INCOMPLETE]), [_strip_jumpback(x) for x in (data[INCOMPLETE].get("next") or [])])
        self.assertIn(CLEANUP, known)
        self.assertEqual(_real_exits(data[INCOMPLETE]), _real_exits(data[TASK_DONE]))

    # 6. 不许新造盲分流器：DirectHit（含 recognition 缺省）只能有 <= 1 个真实出口。
    def test_no_new_blind_branching_nodes(self):
        data = _new_pipeline()
        branching = []
        for name, node in data.items():
            if not isinstance(node, dict):
                continue
            if node.get("recognition", "DirectHit") != "DirectHit":
                continue
            exits = _real_exits(node)
            if len(exits) > 1:
                branching.append(name + " -> " + repr(exits))
        self.assertEqual(branching, [], "新造了盲分流器（会被 check_antipatterns 记红）")

    # 7. 付费闸仍是两个 DoNothing 闸（只判不点），转义与 ROI 见 test_gift_price_gate.py。
    def test_paid_gate_still_judges_without_clicking(self):
        current = json.loads(CLAIM_PIPELINE.read_text(encoding="utf-8"))
        for node in PAID_GATE_NODES:
            self.assertIn(node, current, "缺付费闸节点：" + node)
            self.assertEqual(current[node].get("recognition"), "OCR")
            self.assertEqual(current[node].get("action"), "DoNothing", "付费闸出现点击动作：" + node)
        # 价格否定闸：直方字面量必须是转义后的 \$ —— 裸 $ 是正则行尾锚点，对任意文本恒真
        negative = current["礼包_价格闸"]["expected"]
        # P-229：游戏内 ¥ 被 MaaFW OCR 读成全角 ￥（U+FFE5），补上该码位；半角 ¥ 保留。
        self.assertEqual(negative, ["¥", "￥", "\\$", "元", "充值"])
        self.assertNotIn("$", negative)
        self.assertEqual(current["礼包_售价免费"]["expected"], ["免费"])
        # 两闸共用售价行 ROI（1280×720 实测：售价文字 y 227-248），不是购买按钮区 y480
        self.assertEqual(current["礼包_价格闸"]["roi"], [706, 216, 342, 48])
        self.assertEqual(current["礼包_售价免费"]["roi"], [706, 216, 342, 48])
        # 旧节点已被吸收，不许再留孤儿
        self.assertNotIn("礼包_免费确认", current)
        for name, node in _new_pipeline().items():
            if not isinstance(node, dict):
                continue
            self.assertIn(node.get("action") or "", ALLOWED_ACTIONS, "新链路出现点击动作：" + name)

    # 8. tasks 29（基准 3ce0025 的 29 条 −2 删除 −1 改名 +1 改名 +1 本任务）；本任务不加 option，也没有 option 被误删。
    def test_interface_counts_and_options_preserved(self):
        current = _interface()
        baseline = json.loads(_git_show("assets/interface.json"))
        self.assertEqual(len(baseline["task"]), 29)
        # P-227（2026-11-26）周本任务整链物理删除 → 29 - 1 = 28；
        # P-231（2026-11-27）新增独立任务「导出诊断包」→ 28 + 1 = 29；
        # 新增「能力测验」「编队预设」两个独立任务 → 29 + 2 = 31。
        self.assertEqual(len(current["task"]), 31)
        # 回档点（HEAD）的 option 是 98 个；工作区这份基线在同一次未提交的「活动/周本」重写里
        # 把 5 个旧芯片品名换成 8 个新的，净 +3 → 101。本任务一个 option 都不加（下一行钉住）。
        self.assertEqual(len(baseline["option"]), 98)
        # P-178 新增「芯片制造_获取途径」，工作区 option 101 → 102；2026-11-24 邮件并入后
        # 删掉「是否领取邮箱内容」→ 101；P-179 给「芯片整理」加三个筛选范围 option
        # （芯片整理_芯片品质 / _主技能 / _主技能等级）→ 104；P-182 限时贸易白名单按获取来源
        # 收窄到 7 个芯片，删掉 8 个被排除芯片的品质 option（征服/钝化/神速/乘风/光幕/蓄能/屏障/神威）、
        # 新增 5 个（精力/连击/扩大/重击/特防）→ 101；P-176（2026-11-26）订单任务新增开关
        # 「兑换普通星币订单」（默认 No，Yes 才把 基建_星币_普通_可交付 置 enabled）→ 102
        # P-141（2026-11-26）角斗场新增开关「角斗场_战斗失败处理」（默认 No = 失败继续打，
        # Yes = 战斗失败即 task_fail 结束任务）→ 103；P-224（2026-11-26）限时贸易新增开关
        # 「限时贸易_旧实例策略兼容」（存量实例的旧购买策略要不要迁到新版默认）→ 104（本任务仍不加 option）
        # P-227 删除「周本关卡选择」与「是否挑战战术」，再移除「芯片合成_执行模式」后 option 数为 105；
        # P-278（9eafe6c）清理孤儿 option「第几层（1-4）」后 option 数为 104；
        # P-187（d5a1f33）清理 11 个孤儿 option 后 option 数为 93；
        # 新增「能力测验」「编队预设」4 个 option（能力测验_挑战次数 / 能力测验_编队来源 /
        # 能力测验_通关保存存档 / 编队预设_保存槽位）后 option 数为 93 + 4 = 97。
        self.assertEqual(len(current["option"]), 97)
        self.assertNotIn("option", _free_gift_task(), "本任务不该声明 option")
        renamed_away = sorted(set(baseline["option"]) - set(current["option"]))
        self.assertTrue({"是否领取邮箱内容"} <= set(renamed_away), "邮件开关没删：" + repr(renamed_away))
        expected_removed = {
            "是否领取邮箱内容",
            "周本关卡选择",
            "挑战难度选择",
            "是否打挑战难度",
            "芯片合成_执行模式",
            "第几层（1-4）",
            # P-187（d5a1f33）清理的 11 个孤儿 option
            "周本_挑战次数",
            "基建_换班预设覆盖",
            "手动次数",
            "活动体力药数量",
            "活动体力药类型",
            "活动使用体力药-消耗完",
            "活动使用体力药-自定",
            "活动掉落加成",
            "活动票兑换方式",
            "活动自定兑换次数",
            "通用队伍选择",
        }
        self.assertEqual(set(renamed_away), expected_removed, "option 移除清单与已知变更不符")
        chip_away = [name for name in renamed_away if name not in expected_removed]
        # P-182（2026-11-25）：白名单按获取来源收窄到 7 个芯片，删掉的 8 个品质 option 都是基准
        # 3ce0025 之后才加的（不在基线里），基线那批旧芯片品名要么还在 kept 名单内、要么早已改名
        # ⇒ 除邮箱开关外，基线里的 option 一个都不许少（早期这里写死 5，是那批改名芯片的计数）。
        self.assertEqual(chip_away, [], "除已登记移除项外存在 option 缩减：" + repr(renamed_away))
        referenced = set()
        for task in current["task"]:
            referenced.update(task.get("option") or [])
        self.assertEqual(sorted(referenced - set(current["option"])), [], "引用了不存在的 option")
        current_names = [task.get("name") for task in current["task"]]
        self.assertEqual(len(current_names), len(set(current_names)))
        expected_names = set()
        for name in (task.get("name") for task in baseline["task"]):
            if name in REMOVED_TASKS:
                continue
            expected_names.add(RENAMED_TASKS.get(name, name))
        expected_names.add(TASK_NAME)
        # P-231（2026-11-27）新增的独立任务「导出诊断包」以及后续新增的「能力测验」「编队预设」
        # 不在本测试的基准集合里，逐一显式放过（不放松对其余任务的精确比对）。
        expected_names.update({"导出诊断包", "能力测验", "编队预设"})
        self.assertEqual(set(current_names), expected_names)

    # 9. 每个新节点都写清判据（focus）与合理超时（8000-15000）。
    def test_new_nodes_declare_focus_and_timeout(self):
        for node, body in _new_pipeline().items():
            focus = body.get("focus")
            self.assertIsInstance(focus, str, "缺 focus：" + node)
            self.assertTrue(focus.strip(), "focus 为空：" + node)
            timeout = body.get("timeout")
            self.assertIsInstance(timeout, int, "缺 timeout：" + node)
            self.assertGreaterEqual(timeout, 8000, "timeout 过短：" + node)
            self.assertLessEqual(timeout, 15000, "timeout 过长：" + node)

    # 10. 从本任务入口出发，整条链路都走得到，但走不到《领取奖励》的每日记忆完成。
    def test_chain_reaches_cleanup_but_never_daily_memory(self):
        task = _free_gift_task()
        merged = {name: dict(body) for name, body in _global_node_bodies().items()}
        for name, body in _new_pipeline().items():
            merged.setdefault(name, {}).update(body)
        for node, override in (task.get("pipeline_override") or {}).items():
            merged.setdefault(node, {}).update(override)
        start = task.get("entry")
        seen = set()
        stack = [start]
        while stack:
            node = stack.pop()
            if node in seen or node not in merged:
                continue
            seen.add(node)
            for field in ("next", "on_error"):
                for target in merged[node].get(field) or []:
                    real = _strip_jumpback(target)
                    if real:
                        stack.append(real)
        for needed in (
            ENTRY, GATE, "领奖_免费礼包段", "礼包_每日免费", "礼包_免费",
            "礼包_价格闸", "礼包_售价免费", "礼包_购买", "礼包_退出",
            "礼包_未确认免费", TASK_DONE, INCOMPLETE, CLEANUP, ALREADY_DONE,
        ):
            self.assertIn(needed, seen, "链路断了，走不到：" + needed)
        self.assertNotIn(DAILY_MEMORY_NODE, seen, "本任务越权会走到《领取奖励》的每日记忆完成")
        self.assertNotIn("领奖_资源前", seen)


if __name__ == "__main__":
    unittest.main()
