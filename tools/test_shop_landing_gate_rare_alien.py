"""Offline contract checks for the 异星灰域 / 罕见星尘 landing-page gates (P-143 R3).

背景：这两个购买任务的 `*_资源前` 原本是 DirectHit 盲分流器 —— 一个页面锚点都
没认，就按顺序把「本周已完成 / 关闭公告 / 点页签 / 点万物贸易所 / 进补给站」全试
一遍，任务一开始就可能整屏乱点。R3 把分流整体搬到任务私有的真识别闸上，本文件
锁死整改后的形状，防止悄悄改回盲分流。
"""

from __future__ import annotations

import json
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
PIPELINE_DIR = ROOT / "assets" / "resource" / "pipeline" / "base"

FULL_SCREEN_ROI = [0, 0, 0, 0]
CLEANUP_ENTRY = "通用_回主界面并结束"
ANCHORS = ["^万物贸易所$", "^限时贸易所$", "^基地$", "^补给站$"]
# 底栏带实测：x=40..1240 / y=560..720（1280x720）
GATE_ROI = [40, 560, 1200, 160]

SPECS = [
    {
        "file": "异星灰域购买.json",
        "entry": "异星灰域购买",
        "before": "异星灰域_资源前",
        "gate": "异星灰域_落地页闸",
        "fail": "异星灰域_落地页未确认",
        "branches": [
            "异星灰域_本周已完成",
            "子任务_关闭公告",
            "子任务_获得物品",
            "异星灰域_点异星灰域页签",
            "异星灰域_点万物贸易所",
            "异星灰域_进补给站",
            "子任务_进入首页",
        ],
    },
    {
        "file": "罕见星尘购买.json",
        "entry": "罕见星尘购买",
        "before": "罕见星尘_资源前",
        "gate": "罕见星尘_落地页闸",
        "fail": "罕见星尘_落地页未确认",
        "branches": [
            "罕见星尘_点页签",
            "罕见星尘_滑页签",
            "罕见星尘_点万物贸易所",
            "罕见星尘_进补给站",
            "子任务_进入首页",
        ],
    },
]


def load_pipeline(filename: str) -> dict:
    return json.loads((PIPELINE_DIR / filename).read_text(encoding="utf-8"))


def strip_jumpback(name):
    if isinstance(name, str) and name.startswith("[JumpBack]"):
        return name[len("[JumpBack]"):]
    return name


def targets(node: dict) -> list:
    raw = node.get("next") or []
    if isinstance(raw, str):
        raw = [raw]
    return [strip_jumpback(n) for n in raw]


def on_error(node: dict) -> list:
    raw = node.get("on_error") or []
    if isinstance(raw, str):
        raw = [raw]
    return [strip_jumpback(n) for n in raw]


def is_full_screen(roi) -> bool:
    return list(roi or []) == FULL_SCREEN_ROI


def has_chinese(text: str) -> bool:
    return any("\u4e00" <= ch <= "\u9fff" for ch in text)


class ShopLandingGateTests(unittest.TestCase):
    def test_before_node_keeps_a_single_real_exit(self):
        for spec in SPECS:
            with self.subTest(file=spec["file"]):
                node = load_pipeline(spec["file"])[spec["before"]]
                # 快照动作本身仍是 DirectHit（只负责拍照），但不再承担分流
                self.assertEqual(node["recognition"], "DirectHit")
                self.assertEqual(node["custom_action"], "resource_stats")
                self.assertEqual(targets(node), [spec["gate"]])
                # check_antipatterns 规则 B：DirectHit 的 next 真实目标必须 < 2
                self.assertLess(len(targets(node)), 2)
                # 闸自己 MISS（扫不到任何真识别）也要有中文失败出口，不能静默返回 False
                self.assertEqual(on_error(node), [spec["fail"]])

    def test_gate_is_a_real_recognition_node(self):
        for spec in SPECS:
            with self.subTest(file=spec["file"]):
                gate = load_pipeline(spec["file"])[spec["gate"]]
                self.assertEqual(gate["recognition"], "OCR")
                self.assertNotEqual(gate["recognition"], "DirectHit")
                self.assertEqual(gate["expected"], ANCHORS)
                # 锚定式：编队页有「前编队」、角斗场带内有独立「编队」，任务页有「任务」
                for pattern in gate["expected"]:
                    self.assertTrue(pattern.startswith("^") and pattern.endswith("$"), pattern)
                self.assertNotIn("^编队$", gate["expected"])
                self.assertNotIn("^任务$", gate["expected"])
                self.assertEqual(gate["roi"], GATE_ROI)
                self.assertFalse(is_full_screen(gate["roi"]))
                self.assertEqual(gate["action"], "DoNothing")
                # 新节点必须带 focus / timeout / 等待用 pre_wait_freezes，不许用 post_delay 堆时间
                self.assertTrue(gate.get("focus"))
                self.assertIn("timeout", gate)
                freeze = gate.get("pre_wait_freezes")
                self.assertIsInstance(freeze, dict)
                self.assertIn("time", freeze)
                self.assertIn("threshold", freeze)
                self.assertNotIn("post_delay", gate)

    def test_gate_failure_is_a_terminal_task_fail(self):
        for spec in SPECS:
            with self.subTest(file=spec["file"]):
                data = load_pipeline(spec["file"])
                gate = data[spec["gate"]]
                self.assertEqual(on_error(gate), [spec["fail"]])
                fail = data[spec["fail"]]
                self.assertEqual(fail["action"], "Custom")
                self.assertEqual(fail["custom_action"], "task_fail")
                param = fail["custom_action_param"]
                self.assertIn("拒绝盲点", param["reason"])
                self.assertIn("未认到", param["reason"])
                self.assertTrue(has_chinese(param["reason"]))
                self.assertEqual(param["cleanup_entry"], CLEANUP_ENTRY)
                # 失败即终态：不许再兜底往下走
                self.assertEqual(fail["next"], [])
                self.assertEqual(fail["on_error"], [])
                self.assertTrue(fail.get("focus"))
                self.assertIn("timeout", fail)
                self.assertNotIn("post_delay", fail)

    def test_gate_covers_every_former_branch(self):
        for spec in SPECS:
            with self.subTest(file=spec["file"]):
                gate_targets = targets(load_pipeline(spec["file"])[spec["gate"]])
                for branch in spec["branches"]:
                    self.assertIn(branch, gate_targets, branch)
                self.assertEqual(len(gate_targets), len(set(gate_targets)))
                # 盲分流的原顺序保留：回首页永远排最后
                self.assertEqual(gate_targets[-1], "子任务_进入首页")
                self.assertEqual(spec["gate"], targets(load_pipeline(spec["file"])[spec["before"]])[0])

    def test_entry_still_reaches_the_snapshot_first(self):
        for spec in SPECS:
            with self.subTest(file=spec["file"]):
                entry = load_pipeline(spec["file"])[spec["entry"]]
                # 入口真实出口只剩快照节点（[JumpBack] 回跳不算分流），< 2 条
                real = [n for n in entry["next"] if not n.startswith("[JumpBack]")]
                self.assertEqual(real, [spec["before"]])
                self.assertLess(len(real), 2)
                self.assertIn("[JumpBack]子任务_进入首页", entry["next"])
                # 入口不直连任何盲分流分支，分支只在闸后面
                for branch in spec["branches"]:
                    self.assertNotIn(branch, entry["next"], branch)

    def test_gate_nodes_are_task_private(self):
        """闸与失败节点是本任务私有节点：别的 pipeline 文件不许引用它们。"""
        for spec in SPECS:
            with self.subTest(file=spec["file"]):
                for other in PIPELINE_DIR.rglob("*.json"):
                    if other.name == spec["file"]:
                        continue
                    text = other.read_text(encoding="utf-8")
                    self.assertNotIn(spec["gate"], text, other.name)
                    self.assertNotIn(spec["fail"], text, other.name)


if __name__ == "__main__":
    unittest.main()
