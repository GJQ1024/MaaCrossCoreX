# -*- coding: utf-8 -*-
"""P-209 限时贸易「两页扫描归因」的离线回归（新文件，不动既有测试）。

背景（实机 2026-11-26 02:09，1280x720）：
- 货架上与白名单同名的只有 R4特防芯片箱，且它**已售罄**（角标 OCR 成「售馨」）。
- 旧 describe_scan 把售罄件也算进 live，且两页读到同一件各算一次 ⇒ 日志报
  「识别到 2 件商品但价格全读不到，不猜价格故不购买」。
  真因是「唯一一件白名单商品已售罄」，这句把人（和当时的事故分析）往价格识别方向带偏，
  P-208 的成因记录就是这么写歪的。
- 修复：售罄件不进可用清单；同名件按名字去重（同页多读 / 两页重叠列）。

覆盖：
① describe_scan 的四种归因分支（全售罄 / 全读不到价 / 混合 / 选中）
② 两页重叠同一件只算一件；同页/两页只要有一次读到价就算有价
③ 端到端：用 0006_020945.png 的真实 OCR 框 + 7 项 R4 芯片箱白名单复算 scan_items，
   断言只认出 1 件（R4特防芯片箱）且判为售罄，归因是「均已售罄」而不是「价格全读不到」

红证：把 LIMITED_TRADE_MODULE 指向修复前的副本（git show HEAD:agent/limited_trade.py），
  ③ 与 ①② 里的售罄分支必须 FAIL（旧实现 items=2 / 文案是「价格全读不到」）。
绿证：<venv python> -m unittest tools.test_limited_trade_scan_report -v
"""

from pathlib import Path
import importlib.util
import os
import sys
import unittest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "agent"))

_MODULE_PATH = Path(
    os.environ.get("LIMITED_TRADE_MODULE") or (ROOT / "agent" / "limited_trade.py")
)
_spec = importlib.util.spec_from_file_location("limited_trade_report_under_test", _MODULE_PATH)
_lt = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = _lt
_spec.loader.exec_module(_lt)


# --------------------------------------------------------------------------- 假设备
class _Image:
    shape = (720, 1280, 3)


IMAGE = _Image()


class _Result:
    def __init__(self, text, box):
        self.text = text
        self.box = box


class _Detail:
    def __init__(self, hits):
        self.hit = True
        self.best_result = None
        self.all_results = [_Result(text, box) for text, box in hits]


class _Context:
    def __init__(self, hits):
        self.hits = list(hits)

    def run_recognition(self, node, image, pipeline_override=None):
        return _Detail(self.hits)


# 2026-11-26 02:09:45 实机帧 .tmp/verify-1126/cases/limited-FALLBACK/20261126-020916/film/
# 0006_020945.png 的整帧 OCR（1280 基准，只保留商品名 / 价格 / 售罄角标）。
SHELF_OCR = [
    ("X已售馨", (906, 162, 92, 23)),
    ("XI已售馨", (1124, 162, 89, 23)),
    ("剩余11", (540, 277, 61, 20)),
    ("剩余|1", (321, 279, 64, 18)),
    ("剩余1", (754, 279, 63, 18)),
    ("R5收割芯片箱", (297, 299, 119, 22)),
    ("R5扩大芯片箱", (513, 299, 119, 22)),
    ("R5神威芯片箱", (729, 299, 119, 22)),
    ("R5装填芯片箱", (945, 299, 119, 22)),
    ("R4光幕芯", (1161, 299, 85, 22)),
    ("售馨", (978, 336, 54, 31)),
    ("售馨", (1196, 337, 48, 26)),
    ("120000", (541, 341, 79, 22)),
    ("120000", (337, 342, 68, 21)),
    ("120000", (770, 342, 66, 20)),
    ("XI已售馨", (688, 398, 96, 25)),
    ("X已售馨", (905, 398, 95, 25)),
    ("XI已售馨", (1122, 401, 92, 22)),
    ("剩余11", (537, 516, 64, 20)),
    ("剩余11", (322, 517, 63, 20)),
    ("R4灵巧芯片箱", (297, 537, 117, 22)),
    ("R5乘风芯片箱", (513, 537, 119, 22)),
    ("亚金合金", (965, 537, 77, 22)),
    ("R4特防芯", (1160, 537, 88, 22)),
    ("R5精力芯片箱", (730, 538, 116, 19)),
    ("售馨", (762, 574, 54, 30)),
    ("售馨", (978, 574, 52, 30)),
    ("售馨", (1194, 574, 50, 29)),
    ("@ 20000", (310, 578, 90, 24)),
    ("120000", (548, 579, 73, 23)),
]

# 本轮实机设置：只开芯片箱，类型 7 个，稀有度只勾 R4（agent.log:13 那行白名单 7 项）。
CHOICES = ["R4%s芯片箱" % t for t in ("装填", "精力", "连击", "痛击", "扩大", "重击", "特防")]


class DescribeScanTest(unittest.TestCase):
    def test_all_sold_out_is_not_reported_as_unpriced(self):
        sold = {"name": "R4特防芯片箱", "price": None, "sold_out": True}
        report = _lt.describe_scan([sold], [dict(sold)], ["R4特防芯片箱"], 0)
        self.assertEqual(report["items"], 0)
        self.assertEqual(report["sold_out"], 1)
        self.assertIn("均已售罄", report["reason"])
        self.assertNotIn("价格全读不到", report["reason"])

    def test_same_item_on_both_pages_counts_once(self):
        first = {"name": "R4连击芯片箱", "price": 20000, "sold_out": False}
        second = {"name": "R4连击芯片箱", "price": None, "sold_out": False}
        report = _lt.describe_scan([first], [second], [], 0)
        self.assertEqual(report["items"], 1)
        self.assertEqual(report["priced"], 1)  # 只要有一次读到价就按有价算

    def test_price_read_only_on_second_page_still_priced(self):
        first = {"name": "R4痛击芯片箱", "price": None, "sold_out": False}
        second = {"name": "R4痛击芯片箱", "price": 120000, "sold_out": False}
        report = _lt.describe_scan([first], [second], [], 0)
        self.assertEqual((report["items"], report["priced"], report["unpriced"]), (1, 1, 0))

    def test_all_unpriced_still_reported_as_unpriced(self):
        live = [
            {"name": "R4神威芯片箱", "price": None, "sold_out": False},
            {"name": "R4重击芯片箱", "price": None, "sold_out": False},
        ]
        report = _lt.describe_scan(live, [], [], 0)
        self.assertEqual((report["items"], report["priced"]), (2, 0))
        self.assertIn("价格全读不到", report["reason"])

    def test_blank_pages_report(self):
        blank = _lt.describe_scan([], [], [], 0)
        self.assertIn("没有识别到可用商品", blank["reason"])
        sold_only = _lt.describe_scan([], [], ["R4装填芯片箱"], 0)
        self.assertIn("均已售罄", sold_only["reason"])

    def test_mixed_and_selected_reasons_unchanged(self):
        mixed = _lt.describe_scan(
            [{"name": "a", "price": 20000}], [{"name": "b", "price": None}], ["c"], 0,
        )
        self.assertEqual(
            (mixed["items"], mixed["priced"], mixed["unpriced"], mixed["sold_out"]),
            (2, 1, 1, 1),
        )
        self.assertIn("未选中任何商品", mixed["reason"])
        selected = _lt.describe_scan([{"name": "a", "price": 20000}], [], [], 1)
        self.assertIn("选中 1 件", selected["reason"])


class RealFrameReportTest(unittest.TestCase):
    """用真实帧复算：白名单唯一活件其实是售罄件，归因必须是「均已售罄」。"""

    def _scan_both_pages(self):
        context = _Context(SHELF_OCR)
        engine = _lt.LimitedTradeEngine()
        stats = {"missing_rarity": 0}
        first = engine.scan_items(context, IMAGE, CHOICES, "first", 0, stats)
        second = engine.scan_items(
            context, IMAGE, CHOICES, "second",
            _lt.STORE_SWIPE_LEFT[0] - _lt.STORE_SWIPE_LEFT[2], stats,
        )
        return first, second, stats

    def test_only_whitelisted_item_is_the_sold_out_one(self):
        first, second, _stats = self._scan_both_pages()
        self.assertEqual([item["name"] for item in first], ["R4特防芯片箱"])
        self.assertEqual([item["name"] for item in second], ["R4特防芯片箱"])
        self.assertTrue(first[0]["sold_out"])
        self.assertIsNone(first[0]["price"])

    def test_non_whitelisted_chip_type_not_invented(self):
        """R4光幕芯 是「光幕」型，本轮白名单 7 型里没有它 ⇒ 不许当成 R4光幕芯片箱。"""
        first, _second, _stats = self._scan_both_pages()
        self.assertNotIn("R4光幕芯片箱", [item["name"] for item in first])

    def test_reason_is_sold_out_not_unpriced(self):
        first, second, _stats = self._scan_both_pages()
        sold_out = [item["name"] for item in first + second if item.get("sold_out")]
        live = [item for item in first + second if not item.get("sold_out")]
        plan = _lt.select_purchase_plan(live, [], {})
        report = _lt.describe_scan(
            first, second, sold_out, len(plan[0]) + len(plan[1]),
        )
        self.assertEqual(report["items"], 0)
        self.assertEqual(report["sold_out"], 1)
        self.assertIn("均已售罄", report["reason"])
        self.assertNotIn("价格全读不到", report["reason"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
