# -*- coding: utf-8 -*-
"""P-192 回归：限时贸易所「重新定位待购商品」不能只看 best_result。

2026-11-24 实机（.tmp/verify-shop/cases/limited/20261124-204429）：
  页面明明有「进化之息」（帧 rec_item_1.png，1280 基准 box (455,299,76,22)），
  但 old 实现只把 detail.best_result 交给 _canonical_item，而 best_result 是
  高分数字「剩余1」，于是连续 5 次 miss → locate_failed → task_fail，
  任务一个字都没买。扫描阶段能找到商品、购买阶段找不到，就是这个原因。
本测试锁定：候选商品要从全部 OCR 结果里找，按空间序取第一件。
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "agent"))

import limited_trade  # noqa: E402


class _Result:
    def __init__(self, text, box, score=0.9):
        self.text = text
        self.box = box
        self.score = score


class _Detail:
    def __init__(self, results, best=None):
        self.hit = bool(results)
        self.all_results = list(results)
        self.best_result = best


class _Argv:
    def __init__(self, expected, image=object()):
        self.custom_recognition_param = '{"expected": "%s"}' % expected
        self.image = image


class RelocateTest(unittest.TestCase):
    def setUp(self):
        self._orig_recognize = limited_trade.LimitedTradeEngine.recognize
        self._orig_image_size = limited_trade.image_size
        limited_trade.image_size = lambda image: (1280, 720)
        self.detail = None
        limited_trade.LimitedTradeEngine.recognize = (
            lambda engine, context, image: self.detail
        )
        limited_trade._SESSION.clear()
        limited_trade._SESSION.update({
            "initialized": True,
            "stage": "second",
            "pending": ["进化之息"],
            "first_pending": [],
            "second_pending": ["进化之息"],
            "attempted": [],
            "ocr_misses": 0,
            "locate_failed": False,
            "coin_balance": 503757,
            "coin_below_floor": False,
            "settings": {"coin_floor": 200000},
        })

    def tearDown(self):
        limited_trade.LimitedTradeEngine.recognize = self._orig_recognize
        limited_trade.image_size = self._orig_image_size
        limited_trade._SESSION.clear()

    def _page(self):
        """2026-11-24 20:44 实拍限时贸易所页（rec_item_1.png）的真实 OCR 结果。"""
        return [
            _Result("收割芯片箱", (250, 299, 87, 22), 0.987),
            _Result("进化之息", (455, 299, 76, 22), 0.997),
            _Result("R4腐蚀芯片箱", (651, 298, 117, 24), 0.994),
            _Result("R4重伤芯片箱", (868, 300, 117, 21), 0.994),
            _Result("剩余1", (682, 289, 57, 18), 0.999),
            _Result("84000", (257, 341, 66, 22), 0.996),
            _Result("75000", (479, 341, 59, 22), 0.998),
        ]

    def test_best_result_is_a_number_still_finds_the_item(self):
        """best_result=「剩余1」时，仍要找到「进化之息」并点它的框。"""
        results = self._page()
        self.detail = _Detail(results, best=_Result("剩余1", (682, 289, 57, 18), 0.999))
        hit = limited_trade.LimitedTradeRecognition().analyze(None, _Argv("item"))
        self.assertIsNotNone(hit, "整屏有「进化之息」却判定位失败")
        self.assertEqual(hit.detail["item"], "进化之息")
        self.assertEqual(tuple(hit.box), (455, 299, 76, 22))

    def test_best_result_is_the_item_still_works(self):
        results = self._page()
        self.detail = _Detail(results, best=results[1])
        hit = limited_trade.LimitedTradeRecognition().analyze(None, _Argv("item"))
        self.assertIsNotNone(hit)
        self.assertEqual(hit.detail["item"], "进化之息")

    def test_picks_spatially_first_when_several_pending(self):
        limited_trade._SESSION["pending"] = ["R4重伤芯片箱", "收割芯片箱"]
        self.detail = _Detail(self._page())
        hit = limited_trade.LimitedTradeRecognition().analyze(None, _Argv("item"))
        self.assertIsNotNone(hit)
        self.assertEqual(hit.detail["item"], "收割芯片箱")

    def test_item_not_on_screen_returns_none_and_counts_miss(self):
        self.detail = _Detail([_Result("剩余1", (682, 289, 57, 18), 0.999)])
        hit = limited_trade.LimitedTradeRecognition().analyze(None, _Argv("item"))
        self.assertIsNone(hit)
        self.assertEqual(limited_trade._SESSION["ocr_misses"], 1)
        self.assertFalse(limited_trade._SESSION["locate_failed"])

    def test_no_pending_returns_none(self):
        limited_trade._SESSION["pending"] = []
        self.detail = _Detail(self._page())
        hit = limited_trade.LimitedTradeRecognition().analyze(None, _Argv("item"))
        self.assertIsNone(hit)


if __name__ == "__main__":
    unittest.main(verbosity=2)
