# -*- coding: utf-8 -*-
"""P-214 回归：限时贸易把「本轮确认购买的花费」登记给资源统计，放行连买多件的合法扣款。

背景（实机证据 .tmp/verify-1126/cases/limited-ONE/20261126-120205）：
12:02–12:03 连买 R5扩大 108000 + R5连击 120000 = 228000，星币 420957→192957（占余额 54%），
P-212 的 50% 比例守卫把这条合法扣款判成 magnitude 拒收（裸 delta 无法核销）。
修法（用户 m03236 拍板 A）：limited_trade 在购买确认弹窗核对通过后累计实读售价并登记给
resource_stats，量级守卫在 |delta| <= 预期支出*(1+5%)+1000 时放行；方向守卫、粲晶比例守卫不动。

覆盖：
① record_confirmed_spend 累加实读售价、非法价格不登记
② 登记后 12:02 那条读数能过守卫，未登记仍拒收
③ STATS_TASK 与 pipeline 里 resource_stats 的 task 参数一致
④ setup 清空登记、确认分支确实调用累计函数（源码契约，防接线被删）

绿证：<venv python> -m unittest tools.test_limited_trade_expected_spend -v
红证：把 agent/resource_stats.py 换回 HEAD 版（无 set_expected_spend）后本文件必须变红。
"""

from pathlib import Path
import importlib.util
import inspect
import json
import os
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "agent"))
os.environ.setdefault("RESOURCE_STATS_DIR", tempfile.mkdtemp(prefix="p214_expected_spend_"))

import resource_stats as rs  # noqa: E402

_MODULE_PATH = Path(
    os.environ.get("LIMITED_TRADE_MODULE") or (ROOT / "agent" / "limited_trade.py")
)
_spec = importlib.util.spec_from_file_location("limited_trade_expected_spend_under_test", _MODULE_PATH)
_lt = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = _lt
_spec.loader.exec_module(_lt)

PIPELINE = ROOT / "assets" / "resource" / "pipeline" / "base" / "限时贸易.json"


def _reading(key, value):
    label = rs.RESOURCES[key]["label"]
    return rs.ResourceReading(key, label, value, str(value), 0.99, success=True)


class ConfirmedSpendTests(unittest.TestCase):
    def setUp(self):
        _lt._SESSION.clear()
        rs.set_expected_spend(_lt.STATS_TASK, 0)

    def tearDown(self):
        _lt._SESSION.clear()
        rs.set_expected_spend(_lt.STATS_TASK, 0)

    def test_accumulates_confirmed_prices(self):
        self.assertEqual(_lt.record_confirmed_spend(108000), 108000)
        self.assertEqual(rs.get_expected_spend("ShopPurchase"), 108000)
        self.assertEqual(_lt.record_confirmed_spend(120000), 228000)
        self.assertEqual(rs.get_expected_spend("ShopPurchase"), 228000)
        self.assertEqual(_lt._SESSION["expected_spend"], 228000)

    def test_unknown_price_ignored(self):
        for value in (None, "", "abc", 0, -1, 0.0):
            self.assertEqual(_lt.record_confirmed_spend(value), 0)
        self.assertIsNone(rs.get_expected_spend("ShopPurchase"))
        self.assertEqual(_lt._SESSION.get("expected_spend", 0), 0)

    def test_registered_amount_releases_live_case(self):
        """12:02 真机：420957→192957（-228000，54%）登记后必须放行。"""
        _lt.record_confirmed_spend(108000)
        _lt.record_confirmed_spend(120000)
        delta, rejected = rs.evaluate_deltas(
            "ShopPurchase",
            {"coin": {"value": 420957}, "gem": {"value": 8316}},
            {"coin": _reading("coin", 192957), "gem": _reading("gem", 8316)},
        )
        self.assertEqual(delta["coin"], -228000)
        self.assertNotIn("coin", rejected)

    def test_unregistered_live_case_still_rejected(self):
        delta, rejected = rs.evaluate_deltas(
            "ShopPurchase",
            {"coin": {"value": 420957}, "gem": {"value": 8316}},
            {"coin": _reading("coin", 192957), "gem": _reading("gem", 8316)},
        )
        self.assertIsNone(delta["coin"])
        self.assertEqual(rejected["coin"]["reason"], "magnitude")

    def test_stats_task_matches_pipeline(self):
        data = json.loads(PIPELINE.read_text(encoding="utf-8"))
        tasks = {
            str((node.get("custom_action_param") or {}).get("task"))
            for node in data.values()
            if node.get("custom_action") == "resource_stats"
        }
        self.assertIn(_lt.STATS_TASK, tasks)

    def test_setup_clears_registration(self):
        _lt.record_confirmed_spend(108000)
        source = inspect.getsource(_lt.LimitedTradeSetupAction.run)
        self.assertIn("set_expected_spend(STATS_TASK, 0)", source)
        self.assertLess(
            source.index("_SESSION.clear()"),
            source.index("set_expected_spend(STATS_TASK, 0)"),
            "清空登记必须发生在 _SESSION.clear() 之后",
        )

    def test_confirm_path_wires_accumulation(self):
        source = inspect.getsource(_lt.LimitedTradeSetupAction._verify_purchase_confirm)
        self.assertIn("record_confirmed_spend(", source)
        # 只在核对通过分支里累计：取消分支不得登记（否则会放行没花的钱）
        ok_at = source.index('verdict["ok"]')
        self.assertGreater(source.index("record_confirmed_spend("), ok_at)


if __name__ == "__main__":
    unittest.main()
