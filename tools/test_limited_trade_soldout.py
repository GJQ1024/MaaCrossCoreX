# -*- coding: utf-8 -*-
"""P-206 限时贸易「已售罄」角标识别的离线回归（新文件，不动既有测试）。

背景（实机证据，2026-11-26 01:23:32 帧，1280x720）：
- .tmp/verify-1126/cases/limited-DISCOUNT/20261126-012246/film/0009_012334.png
  整帧 OCR 53 条里 **0 条字面「售罄」**：角标全被认成「售馨」「已售馨」「X 已售馨」。
- 旧实现 agent/limited_trade.py 逐字面 \`if "售罄" in text:\` ⇒ sold_out_boxes 恒空 ⇒
  product_is_sold_out 全 False ⇒ 售罄件变成「price=None 的普通商品」：
  ONE/ALL 仍把它选进计划（点上去必然失败），FALLBACK 也只按「读不到价」排除，
  DISCOUNT 的「本轮 0 购买」结论因此不可信。
- 同一口径 agent/alien_shop.py 早有 _SOLDOUT_CHARS = ("罄", "馨") + _is_soldout_text，
  限时贸易这边没移植。

覆盖：
① is_soldout_text 的判定（售罄 / 售馨 / 已售馨 / X 已售馨 命中；售卖、商品名不误命中）
② product_is_sold_out 把角标绑到上方商品（dx<=100、dy 8..100）
③ scan_items 端到端：用 0009_012334.png 的真实 OCR 框，4 件售罄全部标出、在售件照绑价格

红证：把 LIMITED_TRADE_MODULE 指向修复前的副本（git show HEAD:agent/limited_trade.py），
  同一批用例必须 FAIL（售罄 0 命中）。
绿证：<venv python> -m unittest tools.test_limited_trade_soldout -v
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
_spec = importlib.util.spec_from_file_location("limited_trade_soldout_under_test", _MODULE_PATH)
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
    """整屏 OCR 只认 LimitedTradeProductOCR；返回预置的真实帧文本。"""

    def __init__(self, hits):
        self.hits = list(hits)
        self.calls = []

    def run_recognition(self, node, image, pipeline_override=None):
        self.calls.append(node)
        return _Detail(self.hits)


# 0009_012334.png 实机 OCR（1280 基准，只保留商品名 / 价格 / 售罄角标）
SHELF_OCR = [
    ("X已售馨", (830, 162, 90, 23)),
    ("X已售馨", (1044, 162, 93, 23)),
    ("剩余1", (674, 277, 66, 20)),
    ("收割芯片箱", (249, 299, 89, 22)),
    ("R4灵巧芯片箱", (434, 299, 120, 22)),
    ("R5乘风芯片箱", (652, 299, 118, 22)),
    ("R5精力芯片箱", (868, 299, 118, 22)),
    ("R4光幕芯片箱", (1082, 299, 120, 22)),
    ("20000", (446, 336, 94, 30)),
    ("售馨", (900, 336, 56, 31)),
    ("售馨", (1117, 336, 53, 30)),
    ("120000", (662, 341, 96, 24)),
    ("120000", (262, 342, 64, 20)),
    ("X已售馨", (829, 401, 91, 22)),
    ("X已售馨", (1045, 402, 91, 18)),
    ("剩余1", (250, 517, 58, 19)),
    ("装填芯片箱", (249, 537, 88, 22)),
    ("R5扩大芯片箱", (436, 537, 117, 22)),
    ("R5神威芯片箱", (652, 537, 117, 22)),
    ("亚金合金", (888, 537, 77, 22)),
    ("R4特防芯片箱", (1082, 537, 119, 22)),
    ("售馨", (900, 574, 54, 30)),
    ("售馨", (1117, 574, 52, 30)),
    ("120000", (472, 579, 70, 23)),
    ("120000", (686, 579, 74, 23)),
    ("120000", (262, 581, 64, 19)),
]

# 白名单：第 4 列的 3 个 R4 箱 + 1 个材料（R5 与本轮的 30 项候选一致，不在白名单里）
CHOICES = ["R4灵巧芯片箱", "R4光幕芯片箱", "R4特防芯片箱", "亚金合金"]


class SoldoutTextTest(unittest.TestCase):
    def test_literal_soldout_matches(self):
        self.assertTrue(_lt.is_soldout_text("售罄"))

    def test_ocr_confused_chars_match(self):
        for text in ("售馨", "已售馨", "X已售馨", "X 已售馨", "已售馨 "):
            self.assertTrue(_lt.is_soldout_text(text), text)

    def test_non_soldout_text_does_not_match(self):
        for text in ("", None, "售卖", "R4特防芯片箱", "剩余1", "120000", "限时贸易所"):
            self.assertFalse(_lt.is_soldout_text(text), text)


class SoldoutBindingTest(unittest.TestCase):
    def test_label_below_product_binds(self):
        product = (1082, 537, 119, 22)
        label = (1117, 574, 52, 30)
        self.assertTrue(_lt.product_is_sold_out(product, [label]))

    def test_label_above_product_does_not_bind(self):
        product = (1082, 299, 120, 22)
        label = (1044, 162, 93, 23)   # 「X 已售馨」在卡片顶部，不在商品名下方
        self.assertFalse(_lt.product_is_sold_out(product, [label]))

    def test_far_label_does_not_bind(self):
        product = (434, 299, 120, 22)
        label = (900, 336, 56, 31)
        self.assertFalse(_lt.product_is_sold_out(product, [label]))


class ScanItemsSoldoutTest(unittest.TestCase):
    """.tmp/verify-1126/cases/limited-DISCOUNT/20261126-012246/film/0009_012334.png 复算。"""

    def setUp(self):
        self.engine = _lt.LimitedTradeEngine()
        self.context = _Context(SHELF_OCR)
        self.items = self.engine.scan_items(self.context, IMAGE, CHOICES, "second", 0, stats={})

    def _by_name(self):
        return {item["name"]: item for item in self.items}

    def test_soldout_markers_are_counted(self):
        # 帧里 4 条「X已售馨」+ 4 条「售馨」全部要进 sold_out_boxes
        self.assertEqual(self.engine.sold_out_marker_count, 8)

    def test_all_whitelisted_items_are_bound(self):
        self.assertEqual(
            [item["name"] for item in self.items],
            ["R4灵巧芯片箱", "R4光幕芯片箱", "亚金合金", "R4特防芯片箱"],
        )

    def test_soldout_items_flagged_not_priced(self):
        by_name = self._by_name()
        for name in ("R4光幕芯片箱", "亚金合金", "R4特防芯片箱"):
            self.assertTrue(by_name[name]["sold_out"], name)
            self.assertIsNone(by_name[name]["price"], name)

    def test_on_sale_item_keeps_price(self):
        item = self._by_name()["R4灵巧芯片箱"]
        self.assertFalse(item["sold_out"])
        self.assertEqual(item["price"], 20000)


if __name__ == "__main__":
    unittest.main()
