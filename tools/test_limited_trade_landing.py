"""Offline contract checks for the 限时贸易 landing-page gate (P-143 R2).

背景：限时贸易_资源前 原本是 DirectHit 盲分流器，它的 next 里 Buyit / Shop1 /
time_limited 三个节点 ROI 是 [0,0,0,0]（整屏），任务一开始就可能整屏乱点。
本文件锁死整改后的形状，防止悄悄改回盲分流。
"""

from __future__ import annotations

import json
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
PIPELINE = ROOT / "assets" / "resource" / "pipeline" / "base" / "限时贸易.json"

ENTRY = "限时贸易所购买"
RESOURCE_BEFORE = "限时贸易_资源前"
GATE = "限时贸易_落地页闸"
GATE_FAIL = "限时贸易_落地页未确认"
BRANCHES = ["Buyit", "LimitedStoreReady", "time_limited", "Shop1"]

# 购买按钮实帧坐标（1280x720；E:/MAA-screenshots/2026-11-16/商店购买_限时贸易所购买/
# 113821-647.png / 113827-657.png 两帧 OCR 一致为 (852,522,56,29) 附近）
BUY_BUTTON = (852, 522, 56, 29)
FULL_SCREEN_ROI = [0, 0, 0, 0]


def load_pipeline() -> dict:
    return json.loads(PIPELINE.read_text(encoding="utf-8"))


def strip_jumpback(name):
    return name[len("[JumpBack]"):] if isinstance(name, str) and name.startswith("[JumpBack]") else name


def targets(node: dict) -> list:
    raw = node.get("next") or []
    if isinstance(raw, str):
        raw = [raw]
    return [strip_jumpback(n) for n in raw]


def is_full_screen(roi) -> bool:
    return list(roi or []) == FULL_SCREEN_ROI


def roi_contains(roi, box) -> bool:
    x, y, w, h = roi
    bx, by, bw, bh = box
    return x <= bx and y <= by and bx + bw <= x + w and by + bh <= y + h


class LimitedTradeLandingTests(unittest.TestCase):
    def test_resource_before_is_no_longer_a_blind_dispatcher(self):
        node = load_pipeline()[RESOURCE_BEFORE]
        # 快照动作本身仍然是 DirectHit（它只负责拍照），但它不再承担分流
        self.assertEqual(node["recognition"], "DirectHit")
        self.assertEqual(node["custom_action"], "resource_stats")
        self.assertEqual(targets(node), [GATE])
        # check_antipatterns 规则 B：DirectHit 的 next 真实目标必须 < 2
        self.assertLess(len(targets(node)), 2)

    def test_entry_does_not_fan_out_behind_the_direct_hit_snapshot(self):
        node = load_pipeline()[ENTRY]
        real = [n for n in node["next"] if not n.startswith("[JumpBack]")]
        self.assertEqual(real, [RESOURCE_BEFORE])
        for branch in BRANCHES:
            self.assertNotIn(branch, node["next"])
        # 公告弹窗处理保留在快照之前，否则弹窗会先把 gate 判成失败
        self.assertEqual(node["next"][0], "[JumpBack]子任务_关闭公告")

    def test_gate_is_a_real_recognition_node(self):
        gate = load_pipeline()[GATE]
        self.assertEqual(gate["recognition"], "OCR")
        self.assertNotEqual(gate["recognition"], "DirectHit")
        self.assertIn("^限时贸易所$", gate["expected"])
        self.assertIn("^万物贸易所$", gate["expected"])
        self.assertIn("^补给站$", gate["expected"])
        for anchor in ("^基地$", "^任务$", "^编队$"):
            self.assertIn(anchor, gate["expected"])
        # 锚点必须是锚定式：实测角斗场页有「前编队」，裸「编队」会误命中
        for pattern in gate["expected"]:
            self.assertTrue(pattern.startswith("^") and pattern.endswith("$"), pattern)
        self.assertFalse(is_full_screen(gate["roi"]))
        self.assertEqual(gate["action"], "DoNothing")
        # 新节点必须带 focus / timeout / 等待用 pre_wait_freezes，不许用 post_delay 堆时间
        self.assertTrue(gate.get("focus"))
        self.assertIn("timeout", gate)
        self.assertIn("pre_wait_freezes", gate)
        self.assertNotIn("post_delay", gate)

    def test_gate_miss_aborts_instead_of_guessing(self):
        data = load_pipeline()
        gate = data[GATE]
        self.assertEqual(gate["on_error"], [GATE_FAIL])
        fail = data[GATE_FAIL]
        self.assertEqual(fail["action"], "Custom")
        self.assertEqual(fail["custom_action"], "task_fail")
        self.assertIn("盲点", fail["custom_action_param"]["reason"])
        self.assertIn("未认到", fail["custom_action_param"]["reason"])
        self.assertTrue(fail["custom_action_param"]["cleanup_entry"])
        # 失败即终态：不许再兜底往下走
        self.assertEqual(fail["next"], [])
        self.assertEqual(fail["on_error"], [])
        self.assertTrue(fail.get("focus"))
        self.assertIn("timeout", fail)
        self.assertNotIn("post_delay", fail)

    def test_buyit_roi_is_measured_button_area_not_full_screen(self):
        buyit = load_pipeline()["Buyit"]
        self.assertFalse(is_full_screen(buyit["roi"]))
        self.assertTrue(roi_contains(buyit["roi"], BUY_BUTTON), buyit["roi"])
        # expected 正则保留
        self.assertEqual(buyit["expected"], ["^购买$"])

    def test_shop1_and_time_limited_rois_are_measured_too(self):
        data = load_pipeline()
        shop1 = data["Shop1"]
        self.assertFalse(is_full_screen(shop1["roi"]))
        self.assertTrue(roi_contains(shop1["roi"], (1034, 667, 60, 23)), shop1["roi"])
        time_limited = data["time_limited"]
        self.assertFalse(is_full_screen(time_limited["roi"]))
        self.assertTrue(roi_contains(time_limited["roi"], (96, 585, 92, 23)), time_limited["roi"])

    def test_branches_stay_covered_by_the_gate(self):
        gate_targets = targets(load_pipeline()[GATE])
        for branch in BRANCHES:
            self.assertIn(branch, gate_targets, branch)
        self.assertEqual(gate_targets[0], "子任务_关闭公告")
        self.assertEqual(gate_targets[-1], "子任务_进入首页")


if __name__ == "__main__":
    unittest.main()
