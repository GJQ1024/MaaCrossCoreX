# -*- coding: utf-8 -*-
"""P-192 回归：限时贸易所买成功之后不许再把任务判失败，失败原因不许谎报。

2026-11-24 20:47 实机（.tmp/verify-shop/cases/limited/20261124-204750）：
  星币 503757 → 428757（进化之息 75000 真买到），但节点事件是
  余额充足 Succeeded → Buy_something Succeeded → Buyit Succeeded×2
  → 余额充足 **Failed** → task_fail「余额既未确认低于下限也未确认充足」，
  整个任务以失败收场。原因是本页待购清空后 item 识别直接返回 None，
  Buy_something 干等 20s 超时，失败冒泡到余额充足，走了余额未确认出口。

本测试锁定两件事：
  1) 购买分派的终态判据（完成 / 返回第一页 / 无可购完成）必须排在余额复检之前，
     不然 DirectHit 的余额复检永远先命中，终态永远到不了；
  2) 失败出口要归因：本次余额读到了就是「购买链路失败」，读不到才是「余额未确认」，
     且 coin_ok / purchase_gate_ok 都必须是阳性判据（本次读到余额）；
  3) 归因本身也要真识别，不许 DirectHit 盲分流（2026-11-24 预发布闸门
     check_antipatterns 报过「DirectHit 节点配置无条件出口」，新增 1）。
"""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "agent"))

import limited_trade  # noqa: E402

PIPELINE = ROOT / "assets/resource/pipeline/base/限时贸易.json"


class _Argv:
    def __init__(self, expected, image=object()):
        self.custom_recognition_param = '{"expected": "%s"}' % expected
        self.image = image


class PipelineContractTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.nodes = json.loads(PIPELINE.read_text(encoding="utf-8"))

    def test_terminal_states_come_before_coin_recheck(self):
        order = self.nodes["限时贸易_购买分派"]["next"]
        self.assertEqual(order[0], "限时贸易_商品定位失败")
        for terminal in (
            "限时贸易所购买_完成",
            "限时贸易_返回第一页",
            "限时贸易所购买_无可购完成",
        ):
            self.assertIn(terminal, order)
            self.assertLess(
                order.index(terminal), order.index("限时贸易_余额复检"),
                "终态判据 %s 必须排在余额复检之前，否则本页买空后会被当成失败" % terminal,
            )
        self.assertLess(
            order.index("限时贸易_余额复检"), order.index("Buy_something"),
        )

    def test_coin_gate_failure_goes_through_attribution(self):
        self.assertEqual(
            self.nodes["限时贸易_余额充足"]["on_error"], ["限时贸易_失败归因"],
        )
        attribution = self.nodes["限时贸易_失败归因"]
        # 归因节点必须是真识别（阳性判据 purchase_gate_ok），不许用 DirectHit 盲分流：
        # 盲分流会让「钱没问题」和「钱没读到」都落到第一条出口，又回到谎报的老路。
        self.assertNotEqual(
            attribution.get("recognition", "DirectHit"), "DirectHit",
            "限时贸易_失败归因 不许是 DirectHit 盲分流（反模式 B / §23 硬规则 1）",
        )
        self.assertEqual(attribution["recognition"], "Custom")
        self.assertEqual(attribution["custom_recognition"], "limited_trade_state")
        self.assertEqual(
            attribution["custom_recognition_param"], {"expected": "purchase_gate_ok"},
        )
        self.assertEqual(attribution["next"], ["限时贸易_购买链路失败"])
        self.assertEqual(attribution["on_error"], ["限时贸易_余额未确认"])
        # 两条失败路径都必须有明确 task_fail，不许静默漏过去
        self.assertEqual(
            self.nodes["限时贸易_余额未确认"]["on_error"],
            ["限时贸易_购买链路失败"],
        )

    def test_unconfirmed_is_a_positive_predicate(self):
        node = self.nodes["限时贸易_余额未确认"]
        self.assertEqual(node["recognition"], "Custom")
        self.assertEqual(node["custom_recognition"], "limited_trade_state")
        self.assertEqual(
            node["custom_recognition_param"], {"expected": "coin_unconfirmed"},
        )

    def test_purchase_chain_failure_says_what_it_is(self):
        node = self.nodes["限时贸易_购买链路失败"]
        self.assertEqual(node["action"], "Custom")
        self.assertEqual(node["custom_action"], "task_fail")
        reason = node["custom_action_param"]["reason"]
        self.assertIn("购买链路", reason)
        self.assertNotIn("余额未确认", reason)
        self.assertEqual(
            node["custom_action_param"]["cleanup_entry"], "通用_回主界面并结束",
        )

    def test_no_dangling_reference(self):
        known = set()
        for path in (ROOT / "assets/resource/pipeline/base").glob("*.json"):
            known.update(json.loads(path.read_text(encoding="utf-8")).keys())
        for name, node in self.nodes.items():
            for field in ("next", "on_error"):
                value = node.get(field)
                if not value:
                    continue
                refs = [value] if isinstance(value, str) else list(value)
                for ref in refs:
                    if ref.startswith("[") or ref == "Stop":
                        continue
                    self.assertIn(ref, known, "%s.%s 指向不存在的节点 %s" % (name, field, ref))


class RecognitionStateTest(unittest.TestCase):
    def setUp(self):
        limited_trade._SESSION.clear()

    def tearDown(self):
        limited_trade._SESSION.clear()

    def _hit(self, expected):
        return limited_trade.LimitedTradeRecognition().analyze(None, _Argv(expected))

    def test_coin_unconfirmed_hits_when_read_failed(self):
        limited_trade._SESSION.update({
            "initialized": True,
            "coin_balance": 503757,     # 历史余额还在，但本次没读到
            "coin_confirmed": False,
        })
        self.assertIsNotNone(self._hit("coin_unconfirmed"))

    def test_coin_unconfirmed_hits_when_not_initialized(self):
        self.assertIsNotNone(self._hit("coin_unconfirmed"))

    def test_coin_unconfirmed_misses_when_balance_confirmed(self):
        limited_trade._SESSION.update({
            "initialized": True,
            "coin_balance": 428757,
            "coin_confirmed": True,
            "settings": {"coin_floor": 200000},
        })
        self.assertIsNone(self._hit("coin_unconfirmed"))
        self.assertIsNotNone(self._hit("coin_ok"))

    def test_purchase_gate_ok_hits_when_money_side_is_fine(self):
        """余额充足之后仍失败 ⇒ 钱这一侧没问题，归因到购买链路失败。"""
        limited_trade._SESSION.update({
            "initialized": True,
            "coin_balance": 428757,
            "coin_confirmed": True,
            "coin_below_floor": False,
            "settings": {"coin_floor": 200000},
        })
        result = self._hit("purchase_gate_ok")
        self.assertIsNotNone(result)
        self.assertEqual(result.detail["balance"], 428757)

    def test_purchase_gate_ok_misses_when_balance_unconfirmed(self):
        limited_trade._SESSION.update({
            "initialized": True,
            "coin_balance": 503757,
            "coin_confirmed": False,
            "settings": {"coin_floor": 200000},
        })
        self.assertIsNone(self._hit("purchase_gate_ok"))
        self.assertIsNotNone(self._hit("coin_unconfirmed"))

    def test_purchase_gate_ok_misses_when_below_floor(self):
        limited_trade._SESSION.update({
            "initialized": True,
            "coin_balance": 100,
            "coin_confirmed": True,
            "coin_below_floor": True,
            "settings": {"coin_floor": 200000},
        })
        self.assertIsNone(self._hit("purchase_gate_ok"))

    def test_coin_ok_is_fail_closed_on_stale_balance(self):
        """本次没读到余额时，历史余额不许放行购买。"""
        limited_trade._SESSION.update({
            "initialized": True,
            "coin_balance": 503757,
            "coin_below_floor": False,
            "coin_confirmed": False,
            "settings": {"coin_floor": 200000},
        })
        self.assertIsNone(self._hit("coin_ok"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
