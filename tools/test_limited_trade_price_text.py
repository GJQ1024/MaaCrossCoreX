# -*- coding: utf-8 -*-
"""P-208 限时贸易「价格被 OCR 粘上货币图标」的离线回归（新文件，不动既有测试）。

背景（实机证据，2026-11-26 01:59:45 帧，1280x720）：
- .tmp/verify-1126/nd_015945.png（= needframes/limited_trade_trade_no_candidates_20261126_015945.png）
  下排左数第一件 R4灵巧芯片箱 的价格条被整帧 OCR 读成 "@ 20000"（1280 (310,578,90,24)），
  价格条前面是六边形星币图标，被一起粘进了文本。
- 旧实现 digits = text.replace(",", "") 后 _PRICE_TEXT_RE = ^\d{1,9}$ 不匹配 ⇒ price=None：
  DISCOUNT/FALLBACK 把整件排除在比价之外，ONE 又在「价格未知」下照样买 ——
  与 P-168「没买全」同源。
- 2026-11-26 02:00 的实机复跑因此报出「识别到 4 件商品但价格全读不到，不猜价格故不购买」。

覆盖：
① 价格文本判定表：允许数字前最多 3 个非文字符号；中文/字母/下划线一律不放过
② scan_items 端到端：喂该帧真实 OCR 框，R4灵巧芯片箱 的价格必须绑到 20000（旧码是 None），
   同时售罄件（P-206 修复）照旧被标出
③ 反例：「剩余1」出现在价格条位置时不许被当成价格

红证：LIMITED_TRADE_MODULE=.tmp/red-price/limited_trade_head.py（32a5394 版）→ 价格用必须 FAIL。
绿证：<venv python> -m unittest tools.test_limited_trade_price_text -v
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
_spec = importlib.util.spec_from_file_location("limited_trade_price_under_test", _MODULE_PATH)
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


class _NoStats(dict):
    pass


# nd_015945.png 实机整帧 OCR（1280 基准，只保留本用例用到的行）
SHELF_OCR = [
    ("R5收割芯片箱", (297, 299, 119, 22)),
    ("120000", (337, 342, 68, 21)),
    ("R4光幕芯", (1161, 299, 85, 22)),
    ("售馨", (1196, 337, 48, 26)),
    ("R4灵巧芯片箱", (297, 537, 117, 22)),
    ("@ 20000", (310, 578, 90, 24)),
    ("R5精力芯片箱", (730, 538, 115, 19)),
    ("售馨", (762, 574, 54, 30)),
    ("亚金合金", (965, 537, 77, 22)),
    ("售馨", (978, 574, 52, 30)),
    ("R4特防芯", (1160, 537, 88, 22)),
    ("售馨", (1193, 573, 52, 31)),
]
CHOICES = ["R4灵巧芯片箱", "R4光幕芯片箱", "R4特防芯片箱", "亚金合金"]


def _scan(hits, choices=None):
    engine = _lt.LimitedTradeEngine()
    return engine.scan_items(_Context(hits), IMAGE, list(choices or CHOICES), "second", 0, stats={})


def _price_of(items, name):
    for item in items:
        if item["name"] == name:
            return item["price"]
    return "MISSING"


# --------------------------------------------------------------------------- 用例
class PriceTextTest(unittest.TestCase):
    """① 价格文本判定表。"""

    OK = ["20000", "120000", "@20000", "@ 20000", "¥20000", "*120000", " 20000 "]
    BAD = ["剩余1", "剩余11", "R4", "R4特防", "已售罄", "售馨", "120000星币", "12.5", "", "1.2万"]

    def test_accepts_plain_digits(self):
        for text in self.OK:
            with self.subTest(text=text):
                joined = "".join(text.split())
                self.assertTrue(self._match(joined), joined)

    def test_rejects_chinese_letters_and_decimals(self):
        for text in self.BAD:
            with self.subTest(text=text):
                joined = "".join(text.split())
                self.assertFalse(self._match(joined), joined)

    def test_rejects_more_than_three_glyph_prefix(self):
        self.assertFalse(self._match("@@@@20000"))

    @staticmethod
    def _match(joined):
        regex = _lt._PRICE_TEXT_RE
        return bool(regex.match(joined))


class ScanItemsPriceTest(unittest.TestCase):
    """② 端到端：实机帧里「@ 20000」必须绑成价格。"""

    def test_icon_glued_price_is_bound(self):
        items = _scan(SHELF_OCR)
        self.assertEqual(_price_of(items, "R4灵巧芯片箱"), 20000)

    def test_clean_price_still_bound(self):
        items = _scan(SHELF_OCR)
        self.assertEqual(_price_of(items, "R5收割芯片箱"), "MISSING")  # R5 不在 choices
        # 换一组含 R5 的 choices，确认纯数字照常绑
        items = _scan(SHELF_OCR, ["R5收割芯片箱"])
        self.assertEqual(_price_of(items, "R5收割芯片箱"), 120000)

    def test_soldout_still_marked(self):
        items = _scan(SHELF_OCR)
        sold = {item["name"] for item in items if item["sold_out"]}
        self.assertEqual(sold, {"亚金合金", "R4特防芯片箱", "R4光幕芯片箱"})
        # 售罄件的价格必须是 None（角标占位处没有价格）
        self.assertIsNone(_price_of(items, "亚金合金"))

    def test_countdown_text_not_a_price(self):
        hits = [
            ("R4灵巧芯片箱", (297, 537, 117, 22)),
            ("剩余1", (310, 578, 63, 18)),
        ]
        items = _scan(hits)
        self.assertEqual(len(items), 1)
        self.assertIsNone(items[0]["price"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
