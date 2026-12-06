# -*- coding: utf-8 -*-
"""领奖管线契约检查（离线，不连设备）。

重点守 P-122：通行证三个领奖节点必须走 DirectHit + Custom pass_claim，
不许再回到「OCR 节点自己点 + on_error 兜底」——那种写法在按钮不在 ROI 时
会静默超时、任务照样 succeeded。
"""

from __future__ import annotations

import json
import os
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
PIPELINE = Path(os.environ.get("MCC_CLAIM_PIPELINE")
                 or (ROOT / "assets" / "resource" / "pipeline" / "base" / "领取奖励.json"))
# 红证用：MCC_CLAIM_PIPELINE 指向改动前的节点 JSON（git show HEAD:... 导出）必须红。

CLAIM_NODES = {
    "通行证_每日领奖励": ("通行证每日", "通行证_切每周", True),
    "通行证_每周领奖励": ("通行证每周", "通行证_切本期", False),
    "通行证_本期领奖励": ("通行证本期", "通行证_结束", False),
}


class ClaimPipelineTests(unittest.TestCase):
    def setUp(self):
        self.data = json.loads(PIPELINE.read_text(encoding="utf-8"))

    def test_pass_claim_nodes_use_custom_action(self):
        for name, (stage, nxt, first) in CLAIM_NODES.items():
            with self.subTest(node=name):
                node = self.data[name]
                self.assertEqual(node["recognition"], "DirectHit")
                self.assertEqual(node["action"], "Custom")
                self.assertEqual(node["custom_action"], "pass_claim")
                param = node["custom_action_param"]
                self.assertEqual(param["stage"], stage)
                self.assertEqual(set(param["labels"]), {"全部领取", "领取奖励"})
                self.assertGreaterEqual(int(param.get("max_rounds") or 0), 1)
                self.assertEqual(bool(param.get("first")), first)
                self.assertEqual(node["next"], [nxt])

    def test_pass_claim_nodes_have_no_timeout_escape_hatch(self):
        for name in CLAIM_NODES:
            with self.subTest(node=name):
                node = self.data[name]
                self.assertNotIn("on_error", node, "on_error 会把领不到吞成 succeeded（P-122）")
                self.assertNotIn("max_hit", node)
                self.assertNotIn("expected", node, "整屏找按钮由动作负责，别再写死 ROI/文案")
                self.assertNotIn("roi", node)

    def test_pass_entry_uses_pass_open_without_jumpback(self):
        """P-122：入口失败不许再 JumpBack 回启动链（那是 10 分钟死循环的成因）。"""
        node = self.data["领奖_进通行证"]
        self.assertEqual(node["recognition"], "DirectHit")
        self.assertEqual(node["action"], "Custom")
        self.assertEqual(node["custom_action"], "pass_open")
        self.assertIn("勘探指南", node["custom_action_param"]["entry"])
        self.assertEqual(node["next"], ["通行证_点任务"])
        self.assertNotIn("on_error", node)
        self.assertNotIn("roi", node)
        self.assertNotIn("expected", node)
        # 通行证段（P-122）与每日任务入口（P-200）都不许回启动链：
        # 入口认不出就回跳启动链，再回入口，形成无进展死循环。
        for name in ("领奖_确认主界面进通行证", "领奖_进通行证", "领奖_进每日任务",
                     "通行证_点任务", "通行证_每日领奖励", "通行证_每周领奖励",
                     "通行证_本期领奖励"):
            with self.subTest(node=name):
                for target in self.data[name].get("on_error") or []:
                    self.assertNotIn("子任务_进入首页", str(target),
                                     "通行证段任何节点都不许 on_error 回启动链")

    def test_pass_stages_still_chain_into_claim_nodes(self):
        pairs = {
            "通行证_每日阶段": "通行证_每日领奖励",
            "通行证_每周阶段": "通行证_每周领奖励",
            "通行证_本期阶段": "通行证_本期领奖励",
        }
        for stage_node, claim_node in pairs.items():
            with self.subTest(node=stage_node):
                self.assertEqual(self.data[stage_node]["next"][0], claim_node)

    def test_daily_entry_uses_task_open_without_jumpback(self):
        """P-200：每日任务入口与通行证入口同型 —— 动作负责找入口 + 页面复核，节点不写
        on_error。老写法（OCR roi[640,600,120,100] + [JumpBack]子任务_进入首页）在底栏被
        活动栏遮住时会 10 分钟无进展死循环。"""
        node = self.data["领奖_进每日任务"]
        self.assertEqual(node["recognition"], "DirectHit")
        self.assertEqual(node["action"], "Custom")
        self.assertEqual(node["custom_action"], "task_open")
        self.assertIn("任务", node["custom_action_param"]["entry"])
        self.assertEqual(node["next"], ["每日任务_日常页签"])
        self.assertNotIn("on_error", node)
        self.assertNotIn("roi", node)
        self.assertNotIn("expected", node)

    def test_daily_chain_still_reaches_gift_segment(self):
        """改了入口不许断链：每日领完 → 常规任务奖励 → 通行证 → 礼包。"""
        self.assertEqual(self.data["领奖_进每日任务"]["next"], ["每日任务_日常页签"])
        self.assertEqual(self.data["每日任务_结束"]["next"], ["常规任务奖励_页面判据"])
        self.assertEqual(self.data["领奖_每日完转通行证"]["next"][0], "领奖_确认主界面进通行证")
    def test_claim_chain_ends_in_finish_node(self):
        self.assertEqual(self.data["通行证_本期领奖励"]["next"], ["通行证_结束"])
        self.assertEqual(self.data["通行证_结束"]["next"], ["领奖_免费礼包段"])


if __name__ == "__main__":
    unittest.main()
