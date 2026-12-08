"""末日战线页判据闸的离线契约测试（P-143 R4）。

背景：末日战线.json 里原有 9 个 DirectHit 节点各自 next ≥ 2，属于「盲分流器」：
命中即无条件按顺序试下一批候选，页面根本不对时也会照旧往下走。本轮把分流搬到
9 个真识别闸（OCR 多 expected，或 Or 引用既有真识别节点的识别参数），原 DirectHit
只留单出口指向闸，闸认不到面就 on_error → 中文 reason 的 task_fail 失败节点。

本文件锁死整改后的形状，防止悄悄改回盲分流：
1. 9 个原节点仍是 DirectHit 快照，但真实 next 只有一个；
2. 每个闸的 recognition 必须是真识别（OCR / TemplateMatch，或 any_of 全指向真识别节点的 Or）；
3. 每个闸必须带 focus / timeout / pre_wait_freezes，且不许用 post_delay 堆时间；
4. 闸的失败出口必须落在 task_fail（允许 1~3 跳，例：已击败_失败 → 已击败_报错）；
5. 闸的 next 与原盲分流器的目标集合完全一致（一个不少、顺序也不变）。
"""

from __future__ import annotations

import json
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
PIPELINE = ROOT / "assets" / "resource" / "pipeline" / "base" / "末日战线.json"

REAL_RECOGNITIONS = {"OCR", "TemplateMatch"}

# 原 DirectHit 节点 -> (闸, 冻结的原 next 列表, 原节点整改后的 timeout)
# 冻结列表刻意保留顺序与 [JumpBack] 前缀：分流搬家但不许丢分支。
CASES = {
    "末日战线_入口": (
        "末日战线_入口_页闸",
        ["末日战线_已在页", "末日战线_已在活动页", "末日战线_首页出击", "末日战线_回主页",
         "[JumpBack]子任务_进入首页", "末日战线_入口"],
        3000,
    ),
    "末日战线_判据": (
        "末日战线_判据_页闸",
        ["末日战线_卡片", "末日战线_首屏锚点", "末日战线_无进度退出"],
        3000,
    ),
    "末日战线_判据二次": (
        "末日战线_判据二次_页闸",
        ["末日战线_卡片", "末日战线_无进度退出"],
        3000,
    ),
    "末日战线_无进度退出": (
        "末日战线_无进度_返回闸",
        ["通用-返回主页", "[JumpBack]子任务_点击返回", "末日战线_无进度退出"],
        3000,
    ),
    "末日战线_页判据": (
        "末日战线_页闸",
        ["末日战线_已击败", "末日战线_次数判据", "末日战线_无次数", "末日战线_页标题"],
        3000,
    ),
    "末日战线_已击败_再判": (
        "末日战线_已击败_再判闸",
        ["末日战线_已击败_领取弹窗", "末日战线_已击败_复核"],
        3000,
    ),
    "末日战线_战前页": (
        "末日战线_战前页_闸",
        ["末日战线_队伍就绪", "末日战线_空编队停止", "末日战线_战前未知"],
        3000,
    ),
    "末日战线_战后判据": (
        "末日战线_战后判据_闸",
        ["末日战线_战斗失败", "末日战线_战斗结束", "末日战线_战后已回页", "末日战线_战后未知"],
        3000,
    ),
    "末日战线_领取再判": (
        "末日战线_领取再判闸",
        ["末日战线_领取弹窗", "末日战线_记忆完成"],
        3000,
    ),
}

# 闸自己认页时的锚点（2026-11-20 帧库实测，见各闸 next_doc）
GATE_ANCHORS = {
    "末日战线_判据_页闸": "^活动探索$",
    "末日战线_判据二次_页闸": "^活动探索$",
    "末日战线_页闸": "^暴虐$",
    "末日战线_已击败_再判闸": "任务奖励",
    "末日战线_战前页_闸": "^第1战队$",
    "末日战线_战后判据_闸": "^战斗结束$",
    "末日战线_领取再判闸": "任务奖励",
}

# 本轮新造的失败节点（必须带「未认到 … 拒绝盲点」口径的中文 reason）
NEW_FAILS = {
    "末日战线_入口_未确认",
    "末日战线_判据_未确认",
    "末日战线_无进度_未确认",
    "末日战线_战前页_未确认",
    "末日战线_战后判据_未确认",
    "末日战线_领取再判_未确认",
}

FULL_SCREEN_ROI = [0, 0, 0, 0]


def load_pipeline() -> dict:
    return json.loads(PIPELINE.read_text(encoding="utf-8"))


def load_all_pipelines() -> dict:
    """全仓 pipeline 节点索引：跨文件引用（子任务_进入首页 / 通用-返回主页 等）在别的 json 里。"""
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


class MorizhanxianGateTests(unittest.TestCase):
    def test_all_nine_blind_dispatchers_collapsed_to_single_exit(self):
        data = load_pipeline()
        self.assertEqual(len(CASES), 9)
        for node_name, (gate, frozen, timeout) in CASES.items():
            with self.subTest(node=node_name):
                node = data[node_name]
                # 仍是 DirectHit 快照，但不再分流
                self.assertEqual(rec_type(node), "DirectHit")
                self.assertEqual(targets(node), [gate])
                # check_antipatterns 规则 B 的判定口径：去掉 [JumpBack] 后真实 next < 2
                self.assertLess(len(targets(node)), 2)
                self.assertEqual(node.get("timeout"), timeout)
                self.assertIn(gate, data)

    def test_gates_are_real_recognition_nodes(self):
        data = load_pipeline()
        index = load_all_pipelines()
        for node_name, (gate, _frozen, _timeout) in CASES.items():
            with self.subTest(gate=gate):
                node = data[gate]
                rec = rec_type(node)
                self.assertNotEqual(rec, "DirectHit")
                if rec == "Or":
                    # 入口 / 无进度 两闸：Or 引用既有真识别节点的识别参数（不借其动作）
                    any_of = node.get("any_of") or []
                    self.assertTrue(any_of, gate)
                    for ref in any_of:
                        self.assertIsInstance(ref, str, gate)
                        self.assertIn(ref, index, ref)
                        self.assertIn(rec_type(index[ref]), REAL_RECOGNITIONS, ref)
                else:
                    self.assertIn(rec, REAL_RECOGNITIONS, gate)
                    self.assertTrue(node.get("expected"), gate)
                    for pattern in node["expected"]:
                        # 除「任务奖励」闸外（2026-12-06 实机误识为「显任务奖励」，改为子串匹配），其余保持锚定式避免长文案误命中
                        if gate in ("末日战线_已击败_再判闸", "末日战线_领取再判闸"):
                            self.assertEqual(pattern, "任务奖励", pattern)
                        else:
                            self.assertTrue(pattern.startswith("^") and pattern.endswith("$"), pattern)
                    self.assertNotEqual(list(node.get("roi") or []), FULL_SCREEN_ROI, gate)
                anchor = GATE_ANCHORS.get(gate)
                if anchor:
                    self.assertIn(anchor, node["expected"], gate)
                self.assertEqual(node.get("action"), "DoNothing", gate)

    def test_gates_wait_for_stable_frame_without_post_delay(self):
        data = load_pipeline()
        for node_name, (gate, _frozen, _timeout) in CASES.items():
            with self.subTest(gate=gate):
                node = data[gate]
                self.assertTrue(node.get("focus"), gate)
                self.assertIn("timeout", node, gate)
                self.assertGreater(node["timeout"], 0, gate)
                self.assertIn("pre_wait_freezes", node, gate)
                self.assertNotIn("post_delay", node, gate)

    def test_gate_miss_aborts_with_chinese_reason(self):
        data = load_pipeline()
        for node_name, (gate, _frozen, _timeout) in CASES.items():
            with self.subTest(gate=gate):
                on_error = data[gate].get("on_error") or []
                self.assertEqual(len(on_error), 1, gate)
                fail_name = strip_jumpback(on_error[0])
                self.assertIn(fail_name, data, gate)
                self.assertTrue(resolves_to_task_fail(data, fail_name), f"{gate} -> {fail_name} 未落在 task_fail")

    def test_failure_nodes_are_final_and_clean_up(self):
        data = load_pipeline()
        for node_name, (gate, _frozen, _timeout) in CASES.items():
            with self.subTest(gate=gate):
                fail_name = strip_jumpback((data[gate].get("on_error") or [None])[0])
                node = data[fail_name]
                if not is_task_fail(node):
                    return_hop = targets(node)
                    self.assertEqual(len(return_hop), 1, fail_name)
                    node = data[return_hop[0]]
                    self.assertTrue(is_task_fail(node), fail_name)
                    fail_name = return_hop[0]
                self.assertTrue(custom_param(node).get("cleanup_entry"), fail_name)
                self.assertEqual(custom_param(node)["cleanup_entry"], "通用_回主界面并结束", fail_name)
                self.assertEqual(node.get("next") or [], [], fail_name)
                self.assertEqual(node.get("on_error") or [], [], fail_name)
                self.assertNotIn("post_delay", node, fail_name)
                if fail_name in NEW_FAILS:
                    reason = custom_param(node)["reason"]
                    self.assertIn("未认到", reason, fail_name)
                    self.assertIn("盲点", reason, fail_name)

    def test_new_failure_nodes_all_exist_and_are_wired(self):
        data = load_pipeline()
        wired = {strip_jumpback((data[g].get("on_error") or [None])[0]) for g, _f, _t in CASES.values()}
        for name in NEW_FAILS:
            self.assertIn(name, data, name)
            self.assertIn(name, wired, name)

    def test_original_branch_sets_survive_verbatim(self):
        data = load_pipeline()
        for node_name, (gate, frozen, _timeout) in CASES.items():
            with self.subTest(gate=gate):
                gate_next = data[gate]["next"]
                # 顺序也保留：搬家不是重排
                self.assertEqual(gate_next, frozen)
                # 集合相等：一个分支都不许丢（含 [JumpBack] 前缀的原始写法）
                self.assertEqual(
                    {strip_jumpback(n) for n in gate_next},
                    {strip_jumpback(n) for n in frozen},
                )
                self.assertEqual(sorted(set(gate_next)), sorted(set(frozen)))

    def test_every_gate_still_points_at_real_nodes(self):
        data = load_pipeline()
        index = load_all_pipelines()
        for node_name, (gate, _frozen, _timeout) in CASES.items():
            with self.subTest(gate=gate):
                for target in targets(data[gate]):
                    self.assertIn(target, index, f"{gate} -> {target}")

    def test_shared_failure_reuse_keeps_original_semantics(self):
        data = load_pipeline()
        # 页判据沿用既有失败出口（页识别失败），不新造节点
        self.assertEqual(data["末日战线_页闸"]["on_error"], ["末日战线_页识别失败"])
        self.assertTrue(is_task_fail(data["末日战线_页识别失败"]))
        # 已击败_再判沿用既有 已击败_失败 链，末端必须是 task_fail
        self.assertEqual(data["末日战线_已击败_再判闸"]["on_error"], ["末日战线_已击败_失败"])
        self.assertTrue(resolves_to_task_fail(data, "末日战线_已击败_失败"))


if __name__ == "__main__":
    unittest.main()
