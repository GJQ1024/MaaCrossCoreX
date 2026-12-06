# -*- coding: utf-8 -*-
"""P-190 / P-191 异星灰域回归测试（2026-11-24 用户拍板后落地）。

P-190「剩余N 多读一位」：实机帧 OCR 把「剩余10」读成「剩余110」，
旧闸门用 need = remain * unit 判总价，remain 放大 10 倍后 need 也放大 10 倍，
余额充足时会被误判成「买不起」而本轮漏买。用户 m05556 拍板方案②：
    付费闸只看【单价 <= 余额】，余量合计超不超由游戏弹窗兜底。

P-191「商品名↔剩余绑定不稳 + 买不起时空滑 5 分钟」：OCR 常把
「破碎程式x50」读成「破碎程式 ×50」，旧实现用原文子串匹配，名字对不上
就直接判「不在可买区」，三条支路全不命中，于是反复左右横滑耗光预算。
2026-11-24 用户 m05762 批准根治：逐件分派搬进 agent/alien_shop_dispatch.py，
    · 名字匹配走归一化（NFKC + 去空白 + 小写 + ×/✕/＊ 视同 x）；
    · 一次整屏 OCR 判完全部勾选项，本地决定要不要滑、往哪滑（先左后右各 2 次），
      滑完这一页内容没变就判到底，不再把左右各 5 次全部耗光；
    · 单价 > 余额只暂缓这一件，不结束整轮，也不用 remain * unit 判总价。

跑红方式：MCC_AGENT_DIR 指向改动前的 agent 目录（或 git stash 后直接跑），
新用例会在旧实现上失败（_pick_buyable / pick_direction 都还不存在）。
"""
from __future__ import annotations

import json
import os
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch


ROOT = Path(__file__).resolve().parent.parent
AGENT_DIR = Path(os.environ.get("MCC_AGENT_DIR") or (ROOT / "agent"))
sys.path.insert(0, str(AGENT_DIR))

import alien_shop
import alien_shop_dispatch
import alien_shop_marker

assert Path(alien_shop.__file__).resolve().parent == AGENT_DIR.resolve()
assert Path(alien_shop_dispatch.__file__).resolve().parent == AGENT_DIR.resolve()


PIPELINE_PATH = ROOT / "assets" / "resource" / "pipeline" / "base" / "异星灰域购买.json"


def item(text, box):
    return SimpleNamespace(text=text, box=box)


def argv(task_id=1, box=(100, 100, 80, 30), param="{}"):
    return SimpleNamespace(
        task_detail=SimpleNamespace(task_id=task_id),
        box=box,
        custom_action_param=param,
        custom_recognition_param=param,
        roi=(0, 0, 1280, 720),
        image=object(),
    )


def buyable(price, name="进化之息", box=(100, 300, 80, 25)):
    return {"case": name, "item": name, "tier": None, "price": price,
            "box": box, "remain": 3}


class UnitGateTest(unittest.TestCase):
    """P-190：闸门只看单价，不再用 remain * unit 判总价。"""

    def setUp(self):
        alien_shop._DEFERRED_BY_TASK.clear()

    def test_bulk_beyond_balance_is_allowed_when_unit_affordable(self):
        """剩余10 x 单价50 = 500 超过代币200，但单价 50 <= 200 -> 照买（超量交游戏兜底）。"""
        picked = alien_shop_dispatch._pick_buyable([buyable(50, "破碎程式x50")], 200, argv(301))
        self.assertIsNotNone(picked, "单价买得起时不该因为余量合计超预算而整件跳过")
        self.assertEqual(picked["price"], 50)
        self.assertEqual(alien_shop.deferred_items(301), set())

    def test_unit_above_balance_is_deferred(self):
        picked = alien_shop_dispatch._pick_buyable([buyable(300, "总队长星源")], 200, argv(302))
        self.assertIsNone(picked)
        self.assertEqual(alien_shop.deferred_items(302), {"总队长星源"})

    def test_pick_skips_deferred_and_takes_first_affordable(self):
        rows = [buyable(300, "总队长星源", (100, 300, 80, 25)),
                buyable(40, "进化之息", (400, 300, 80, 25))]
        picked = alien_shop_dispatch._pick_buyable(rows, 200, argv(303))
        self.assertIsNotNone(picked)
        self.assertEqual(picked["item"], "进化之息")
        self.assertEqual(alien_shop.deferred_items(303), {"总队长星源"})

    def test_infinite_pool_still_compares_unit_price(self):
        row = buyable(40)
        row["remain"] = None
        self.assertIsNotNone(alien_shop_dispatch._pick_buyable([row], 40, argv(304)))
        self.assertIsNone(alien_shop_dispatch._pick_buyable([buyable(41)], 40, argv(305)))

    def test_no_buyable_returns_none_without_deferring(self):
        self.assertIsNone(alien_shop_dispatch._pick_buyable([], 200, argv(306)))
        self.assertEqual(alien_shop.deferred_items(306), set())


class NameMatchTest(unittest.TestCase):
    """P-191：商品名归一化匹配，避免 OCR 插空格/换乘号就整条绑不上。"""

    def test_spacing_and_multiplication_sign_variants(self):
        results = [
            item("破碎程式 ×50", (100, 300, 90, 25)),
            item("050", (105, 340, 60, 25)),
            item("剩余 12", (100, 270, 80, 20)),
        ]
        card = alien_shop._find_card(results, "破碎程式x50", "50")
        self.assertIsNotNone(card, "OCR『破碎程式 ×50』应当能匹配配置里的『破碎程式x50』")
        box, remain, unit = card
        self.assertEqual(box, (100.0, 300.0, 90.0, 25.0))
        self.assertEqual((remain, unit), (12, 50))

    def test_fullwidth_and_trailing_space(self):
        results = [
            item("家具币ｘ10  ", (400, 300, 90, 25)),
            item("010", (405, 340, 60, 25)),
        ]
        card = alien_shop._find_card(results, "家具币x10", "10")
        self.assertIsNotNone(card)
        self.assertEqual(card[2], 10)

    def test_row_state_uses_same_normalization(self):
        results = [
            item("进化之息 ", (100, 300, 80, 25)),
            item("040", (105, 340, 60, 25)),
        ]
        state, box = alien_shop._row_state(results, "进化之息", "40")
        self.assertIs(state, False)
        self.assertEqual(box, (100.0, 300.0, 80.0, 25.0))


class PagingTest(unittest.TestCase):
    """P-191：横滑方向与次数由 dispatch 本地决定，不靠 pipeline 的 max_hit 硬耗。"""

    def setUp(self):
        alien_shop_dispatch.reset_state(701)

    def tearDown(self):
        alien_shop_dispatch.reset_state(701)

    def test_unchanged_page_marks_direction_stalled(self):
        state = alien_shop_dispatch._state(701)
        page = [item("构建蓝图", (100, 300, 80, 25))]
        sig = alien_shop_dispatch.page_signature(page)
        self.assertEqual(alien_shop_dispatch.pick_direction(state), "left")
        alien_shop_dispatch._note_progress(state, sig)   # 第一次：没有上一轮记录
        state["last_dir"] = "left"
        alien_shop_dispatch._note_progress(state, sig)   # 滑完还在同一页 -> left 到底
        self.assertIn("left", state["stalled"])
        self.assertEqual(alien_shop_dispatch.pick_direction(state), "right")

    def test_changed_page_keeps_direction_available(self):
        state = alien_shop_dispatch._state(701)
        sig1 = alien_shop_dispatch.page_signature([item("构建蓝图", (100, 300, 80, 25))])
        sig2 = alien_shop_dispatch.page_signature([item("进化之息", (600, 300, 80, 25))])
        alien_shop_dispatch._note_progress(state, sig1)
        state["last_dir"] = "left"
        alien_shop_dispatch._note_progress(state, sig2)
        self.assertNotIn("left", state["stalled"])
        self.assertEqual(alien_shop_dispatch.pick_direction(state), "left")

    def test_direction_budget_is_capped(self):
        state = alien_shop_dispatch._state(701)
        state["swipes"]["left"] = alien_shop_dispatch.MAX_SWIPES_PER_DIRECTION
        self.assertEqual(alien_shop_dispatch.pick_direction(state), "right")
        state["swipes"]["right"] = alien_shop_dispatch.MAX_SWIPES_PER_DIRECTION
        self.assertIsNone(alien_shop_dispatch.pick_direction(state), "两边预算用尽 -> 收工")

    def test_stall_state_is_per_task(self):
        other = alien_shop_dispatch._state(702)
        alien_shop_dispatch._note_progress(other, "sig")
        other["last_dir"] = "left"
        alien_shop_dispatch._note_progress(other, "sig")
        self.assertIn("left", other["stalled"])
        self.assertNotIn("left", alien_shop_dispatch._state(701)["stalled"])
        alien_shop_dispatch.reset_state(702)


class PipelineWiringTest(unittest.TestCase):
    """逐件分派已搬进 agent：pipeline 里不许再留 13 套每件节点。"""

    def setUp(self):
        self.pipeline = json.loads(PIPELINE_PATH.read_text(encoding="utf-8-sig"))

    def test_per_item_nodes_are_gone(self):
        prefixes = ("异星灰域_售罄跳过_", "异星灰域_购买_", "异星灰域_买不起_",
                    "异星灰域_标记完成_", "异星灰域_左滑看更多", "异星灰域_右滑回上页")
        left = [name for name in self.pipeline if name.startswith(prefixes)]
        self.assertEqual(left, [], "逐件节点应已删除，改由 alien_shop_dispatch 统一处理")

    def test_dispatch_node_wiring(self):
        node = self.pipeline["异星灰域_购买分派"]
        self.assertEqual(node["recognition"], "DirectHit")
        self.assertEqual(node["action"], "Custom")
        self.assertEqual(node.get("custom_action"), "alien_shop_dispatch")
        self.assertGreaterEqual(node.get("max_hit", 0), 4, "一件一命中，至少够买 4 件")
        self.assertEqual(node["next"], ["异星灰域_分派结果闸"])
        gate = self.pipeline["异星灰域_分派结果闸"]
        self.assertEqual(gate["recognition"], "Or")
        self.assertEqual(gate["any_of"], [
            "异星灰域_分派已点击",
            "异星灰域_分派完成",
            "异星灰域_分派出错",
        ])
        self.assertEqual(gate["next"], [
            "异星灰域_分派已点击",
            "异星灰域_分派完成",
            "异星灰域_分派出错",
        ])
        self.assertEqual(node["on_error"], ["异星灰域_分派出错"])
        clicked = self.pipeline["异星灰域_分派已点击"]
        self.assertEqual(clicked["custom_recognition"], "alien_shop_dispatch_state")
        self.assertEqual(clicked["custom_recognition_param"], {"expected": "clicked"})
        self.assertEqual(clicked["next"], ["异星灰域_数量最大", "异星灰域_点购买"])
        done = self.pipeline["异星灰域_分派完成"]
        self.assertEqual(done["custom_recognition_param"], {"expected": "done"})
        self.assertEqual(done["next"], ["异星灰域_本周已完成", "异星灰域购买_完成"])

    def test_dispatch_error_node_is_positive_and_fails(self):
        node = self.pipeline["异星灰域_分派出错"]
        self.assertEqual(node["recognition"], "Custom")
        self.assertEqual(node["custom_recognition"], "alien_shop_dispatch_error")
        self.assertEqual(node["action"], "DoNothing")
        self.assertEqual(node["next"], ["异星灰域_购买失败"])
        fail = self.pipeline["异星灰域_购买失败"]
        self.assertEqual(fail["action"], "Custom")
        self.assertEqual(fail["custom_action"], "task_fail")
        self.assertIn("拒绝盲买", fail["custom_action_param"]["reason"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
