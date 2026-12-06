# -*- coding: utf-8 -*-
"""P-189 回归：详情弹窗「是否已关闭」的判定不能被栅格 OCR 碎片骗成正例。

2026-11-24 实机（.tmp/verify-chip184/20261124-192538）：
  关闭详情后，四行区 [455,210,380,210] 落在下方芯片栅格上，OCR 把卡片花纹读成
  「1」；parse_detail_level_cluster("1") == 1，于是旧的 _detail_visible 仍判
  「弹窗还在」，_close_detail 连点 3 次全失败 → _probe_card 记 stuck →
  整个「芯片合成」选卡 0 张中止（日志「详情弹窗关不掉，停止扫描」）。
本测试锁定新判据 _detail_gone：标题带无字 + 四行区不足 2 行等级，两条件同时成立才算关。
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "agent"))

import chip_synth  # noqa: E402

TITLE_WIDE = tuple(chip_synth.DETAIL_TITLE_WIDE_ROI)
ROWS = tuple(chip_synth.DETAIL_OCR_ROI)


class _Job:
    def wait(self):
        return self


class _Controller:
    def __init__(self):
        self.clicks = []

    def post_click(self, x, y):
        self.clicks.append([int(x), int(y)])
        return _Job()


class _Context:
    def __init__(self):
        self.controller = _Controller()
        self.tasker = type("TaskerStub", (), {"controller": self.controller})()


class DetailGoneTest(unittest.TestCase):
    def setUp(self):
        self._orig_shot = chip_synth._shot
        self._orig_ocr = chip_synth._ocr
        self.ocr = {}
        chip_synth._shot = lambda context: "IMAGE"
        chip_synth._ocr = lambda context, image, roi: list(self.ocr.get(tuple(roi), []))

    def tearDown(self):
        chip_synth._shot = self._orig_shot
        chip_synth._ocr = self._orig_ocr

    def _context(self):
        return _Context()

    # ---- 关闭态（实机样本）-------------------------------------------------
    def test_closed_page_grid_noise_is_gone(self):
        """实机样本：标题带无字 + 四行区只有「1」和「二X」两段栅格碎片。"""
        self.ocr = {
            TITLE_WIDE: [],
            ROWS: [("1", (498, 232, 8, 8)), ("二X", (480, 253, 51, 121))],
        }
        self.assertTrue(chip_synth._detail_gone(self._context()))

    def test_close_detail_stops_after_first_click(self):
        self.ocr = {
            TITLE_WIDE: [],
            ROWS: [("1", (498, 232, 8, 8)), ("二X", (480, 253, 51, 121))],
        }
        context = self._context()
        self.assertTrue(chip_synth._close_detail(context))
        self.assertEqual(len(context.controller.clicks), 1)

    def test_blank_page_is_gone(self):
        self.ocr = {TITLE_WIDE: [], ROWS: []}
        self.assertTrue(chip_synth._detail_gone(self._context()))

    # ---- 打开态 ------------------------------------------------------------
    def test_open_detail_title_band_is_not_gone(self):
        """实机打开态：标题带读出「B5引爆控制范片」（R5引爆控制芯片的 OCR）。"""
        self.ocr = {
            TITLE_WIDE: [("B5引爆控制范片", (550, 105, 320, 45))],
            ROWS: [("引爆", (470, 232, 60, 30)), ("等级", (700, 232, 40, 30)), ("1", (745, 232, 12, 30))],
        }
        self.assertFalse(chip_synth._detail_gone(self._context()))

    def test_open_detail_with_unreadable_title_but_four_rows_is_not_gone(self):
        self.ocr = {
            TITLE_WIDE: [],
            ROWS: [
                ("神威", (470, 232, 60, 30)), ("等级", (700, 232, 40, 30)), ("1", (745, 232, 12, 30)),
                ("坚韧", (470, 285, 60, 30)), ("等级", (700, 285, 40, 30)), ("2", (745, 285, 12, 30)),
                ("防御", (470, 338, 60, 30)), ("等级", (700, 338, 40, 30)), ("1", (745, 338, 12, 30)),
                ("耐久", (470, 391, 60, 30)), ("等级", (700, 391, 40, 30)), ("3", (745, 391, 12, 30)),
            ],
        }
        self.assertFalse(chip_synth._detail_gone(self._context()))

    def test_two_level_rows_are_enough_to_count_as_open(self):
        self.ocr = {
            TITLE_WIDE: [],
            ROWS: [
                ("神威", (470, 232, 60, 30)), ("等级", (700, 232, 40, 30)), ("1", (745, 232, 12, 30)),
                ("坚韧", (470, 285, 60, 30)), ("等级", (700, 285, 40, 30)), ("2", (745, 285, 12, 30)),
            ],
        }
        self.assertFalse(chip_synth._detail_gone(self._context()))

    def test_single_stray_row_is_not_enough_to_count_as_open(self):
        """只有 1 行碎片（栅格噪声的典型形态）不算打开，否则关闭判定永远失败。"""
        self.ocr = {
            TITLE_WIDE: [],
            ROWS: [("1", (498, 232, 8, 8))],
        }
        self.assertTrue(chip_synth._detail_gone(self._context()))

    def test_close_detail_keeps_trying_when_still_open(self):
        self.ocr = {
            TITLE_WIDE: [("R5神威控制芯片", (550, 105, 320, 45))],
            ROWS: [("神威", (470, 232, 60, 30))],
        }
        context = self._context()
        self.assertFalse(chip_synth._close_detail(context))
        self.assertEqual(len(context.controller.clicks), 3)


class DetailOpenTest(unittest.TestCase):
    """正向判定 _detail_open：弹窗没打开时不能被栅格碎片骗成「已打开」。"""

    def setUp(self):
        self._orig_shot = chip_synth._shot
        self._orig_ocr = chip_synth._ocr
        self._orig_press = chip_synth._press
        self._orig_time = chip_synth.time
        self.ocr = {}
        chip_synth._shot = lambda context: "IMAGE"
        chip_synth._ocr = lambda context, image, roi: list(self.ocr.get(tuple(roi), []))

    def tearDown(self):
        chip_synth._shot = self._orig_shot
        chip_synth._ocr = self._orig_ocr
        chip_synth._press = self._orig_press
        chip_synth.time = self._orig_time

    def test_closed_page_noise_is_not_open(self):
        """实机关闭态样本：标题带无字、四行区只有「1」和「二X」碎片。"""
        self.ocr = {
            TITLE_WIDE: [],
            ROWS: [("1", (498, 232, 8, 8)), ("二X", (480, 253, 51, 121))],
        }
        self.assertFalse(chip_synth._detail_open(_Context()))

    def test_title_band_is_open(self):
        self.ocr = {TITLE_WIDE: [("B5引爆控制范片", (550, 105, 320, 45))], ROWS: []}
        self.assertTrue(chip_synth._detail_open(_Context()))

    def test_four_rows_without_title_is_open(self):
        self.ocr = {
            TITLE_WIDE: [],
            ROWS: [
                ("神威", (470, 232, 60, 30)), ("等级", (700, 232, 40, 30)), ("1", (745, 232, 12, 30)),
                ("坚韧", (470, 285, 60, 30)), ("等级", (700, 285, 40, 30)), ("2", (745, 285, 12, 30)),
                ("防御", (470, 338, 60, 30)), ("等级", (700, 338, 40, 30)), ("1", (745, 338, 12, 30)),
                ("耐久", (470, 391, 60, 30)), ("等级", (700, 391, 40, 30)), ("3", (745, 391, 12, 30)),
            ],
        }
        self.assertTrue(chip_synth._detail_open(_Context()))

    def test_single_stray_row_is_not_open(self):
        self.ocr = {TITLE_WIDE: [], ROWS: [("1", (498, 232, 8, 8))]}
        self.assertFalse(chip_synth._detail_open(_Context()))

    def test_open_detail_gives_up_after_deadline_with_noise(self):
        """长按没打开、页面上只有栅格碎片：两次尝试都判未打开（返回 False + 留证）。"""
        self.ocr = {
            TITLE_WIDE: [],
            ROWS: [("1", (498, 232, 8, 8)), ("二X", (480, 253, 51, 121))],
        }
        ticks = iter([i * 0.6 for i in range(1000)])
        chip_synth.time = type("TimeStub", (), {
            "sleep": staticmethod(lambda *_a, **_k: None),
            "monotonic": staticmethod(lambda: next(ticks)),
            "strftime": staticmethod(lambda *_a, **_k: "20261124_000000"),
        })()
        chip_synth._press = lambda context, point, duration, dx, dy: None
        evidence = {}
        self.assertFalse(chip_synth._open_detail(_Context(), (254, 228), evidence))
        self.assertIn("fail_ocr", evidence)
        self.assertEqual(evidence["fail_ocr"]["title"], [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
